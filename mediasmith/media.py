import json
import math
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryFile

from django.conf import settings
from PIL import Image, ImageOps, UnidentifiedImageError

from . import audio_tracks, metadata
from .errors import MediaError

Image.MAX_IMAGE_PIXELS = 32_000_000
IMAGE_INPUTS = ["JPEG", "PNG", "GIF", "WEBP", "AVIF", "TIFF", "BMP", "ICO", "JPEG2000", "PPM"]
IMAGE_FORMATS = {
    "jpg": ("JPEG", "JPEG"), "png": ("PNG", "PNG"), "webp": ("WebP", "WEBP"),
    "avif": ("AVIF", "AVIF"), "tiff": ("TIFF", "TIFF"), "bmp": ("BMP", "BMP"), "ico": ("ICO", "ICO"),
}
VIDEO_FORMATS = {
    "mp4": ("MP4", "libx264", "aac"), "mkv": ("MKV", "libx264", "aac"),
    "webm": ("WebM", "libvpx-vp9", "libopus"), "mov": ("MOV", "libx264", "aac"),
    "avi": ("AVI", "mpeg4", "libmp3lame"),
}
AUDIO_FORMATS = {
    "mp3": ("MP3", "libmp3lame"), "wav": ("WAV", "pcm_s16le"), "flac": ("FLAC", "flac"),
    "m4a": ("M4A", "aac"), "ogg": ("Ogg Vorbis", "libvorbis"), "opus": ("Opus", "libopus"),
    "aiff": ("AIFF", "pcm_s16be"),
}
DEMUXERS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mp3,wav,flac,ogg,aiff,aac,mpegts,mpeg,asf,flv,ac3,ape,wv,amr,rm,au"
LOCAL_INPUT = ["-protocol_whitelist", "file", "-format_whitelist", DEMUXERS]


def engine(executable, maximum=None, *, work=None, app_code=False):
    if not settings.PRODUCTION:
        return [executable]
    if sys.platform != "linux":
        raise MediaError("Le profil de production exige le confinement des moteurs Linux.")
    if work is not None and (work.parent != settings.JOBS or work.resolve() != work or not work.is_dir()):
        raise MediaError("L’espace privé du moteur est indisponible.")
    maximum = settings.MAX_AUX_BYTES if maximum is None else maximum
    code = str(Path(__file__).parent) if app_code else ""
    return [sys.executable, str(Path(__file__).with_name("engine_guard.py")),
            str(maximum), str(os.getpid()), str(work or ""), code, executable]


def image_operation(action, work, paths, *, options=None, maximum=None):
    command = [*engine(sys.executable, maximum, work=work, app_code=True), "-I", "-B",
               str(Path(__file__).with_name("image_engine.py")), action, *map(str, paths)]
    try:
        with TemporaryFile(dir=work) as output:
            result = subprocess.run(command, input=json.dumps(options or {}).encode(), stdout=output,
                                    stderr=subprocess.DEVNULL, timeout=settings.JOB_TIMEOUT_SECONDS, check=False)
            output.seek(0)
            data = json.loads(output.read(1024**2)) if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        data = None
    if not isinstance(data, dict):
        raise MediaError("Le moteur d’image isolé n’a pas pu lire ou produire ce fichier.")
    if data.get("error"):
        raise MediaError(data["error"])
    return data["result"]


@lru_cache(maxsize=1)
def encoders():
    return ffmpeg_capabilities("-encoders", r"^\s*[VAS][A-Z.]{5}\s+(\S+)")


@lru_cache(maxsize=1)
def muxers():
    return ffmpeg_capabilities("-muxers", r"^\s*E\s+(\S+)")


def ffmpeg_capabilities(flag, pattern):
    try:
        result = subprocess.run([*engine(settings.FFMPEG), "-hide_banner", flag], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return set(re.findall(pattern, result.stdout, re.M))


def can_mux(output):
    return {"mkv": "matroska", "mka": "matroska", "m4a": "ipod"}.get(output, output) in muxers()


def formats(info):
    kind = info["type"]
    options = []
    if kind == "image":
        Image.init()
        return [{"id": key, "label": name, "group": "Image"} for key, (name, encoder) in IMAGE_FORMATS.items() if encoder in Image.SAVE]
    installed = encoders()
    if kind == "video":
        options += [{"id": key, "label": label, "group": "Vidéo"} for key, (label, video, audio) in VIDEO_FORMATS.items()
                    if video in installed and (not info["audio"] or audio in installed) and can_mux(key)]
    if kind == "audio" or info["audio"]:
        group = "Extraire l’audio" if kind == "video" else "Audio"
        options += [{"id": key, "label": label, "group": group} for key, (label, encoder) in AUDIO_FORMATS.items()
                    if encoder in installed and can_mux(key)]
    return options


def clean_name(value, default="source"):
    value = re.split(r"[/\\]", value)[-1]
    value = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", value).strip(" .")[:160].rstrip(" .")
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", value.partition(".")[0].rstrip(), re.IGNORECASE):
        value = "_" + value[:159]
    return value or default


def finite_number(value):
    try:
        number = float(value)
        if math.isfinite(number) and number > 0:
            return number
    except (ValueError, TypeError):
        pass
    return None


def duration_label(seconds):
    whole = int(seconds)
    carry, milliseconds = divmod(round((seconds - whole) * 1000), 1000)
    whole += carry
    hours, remainder = divmod(whole, 3600)
    minutes, seconds = divmod(remainder, 60)
    fraction = f",{milliseconds:03}".rstrip("0") if milliseconds else ""
    return f"{hours} h {minutes:02} min {seconds:02}{fraction} s"


def checked_duration(value, *, required=False, video=False):
    duration = finite_number(value)
    if duration is None and required:
        raise MediaError("MediaSmith n’a pas pu déterminer la durée de ce média. Essayez un autre lien.")
    limit = settings.MAX_MEDIA_SECONDS
    if duration is not None and duration > limit:
        if video:
            limit_label = f"{limit // 3600} h" if limit % 3600 == 0 else duration_label(limit)
            raise MediaError(f"Cette vidéo dure {duration_label(duration)}. La limite est de {limit_label}.")
        raise MediaError(f"La durée détectée ({duration_label(duration)}) dépasse la limite autorisée ({duration_label(limit)}).")
    return duration


def open_image(path):
    Image.init()
    return Image.open(path, formats=[name for name in IMAGE_INPUTS if name in Image.OPEN])


def probe(path):
    try:
        command = [*engine(settings.FFPROBE, 4 * 1024**2, work=path.parent), "-v", "error", *LOCAL_INPUT,
                   "-show_format", "-show_streams", "-of", "json", str(path)]
        with TemporaryFile(dir=path.parent) as output:
            result = subprocess.run(command, stdout=output, stderr=subprocess.DEVNULL, timeout=30, check=False)
            if result.returncode:
                raise MediaError("Le fichier est endommagé ou son format n’est pas pris en charge.")
            output.seek(0)
            data = json.loads(output.read(4 * 1024**2))
    except FileNotFoundError:
        raise MediaError("ffprobe est introuvable. Installez FFmpeg avec ffprobe ou configurez FFPROBE_BINARY.") from None
    except subprocess.TimeoutExpired:
        raise MediaError("ffprobe a dépassé le temps accordé à l’analyse du fichier.") from None
    except (ValueError, RecursionError):
        raise MediaError("Les propriétés du fichier sont invalides ou dépassent la limite autorisée.") from None
    if len(data.get("streams", [])) > 128:
        raise MediaError("Ce fichier contient plus de 128 pistes.")
    return data


def inspect_image(path, preview):
    try:
        with open_image(path) as source:
            if source.width * source.height > Image.MAX_IMAGE_PIXELS:
                raise MediaError("L’image dépasse la limite de 32 mégapixels.")
            image = ImageOps.exif_transpose(source)
            alpha = "A" in image.getbands() or "transparency" in image.info
            info = {"type": "image", "format": source.format, "width": image.width, "height": image.height,
                    "alpha": alpha, "frames": source.n_frames if hasattr(source, "n_frames") else 1}
            info.update(metadata.image_info(source))
            image.thumbnail((960, 640))
            image.convert("RGBA" if alpha else "RGB").save(preview)
            info["preview"] = "image"
            return info
    except (Image.DecompressionBombError, MemoryError):
        raise MediaError("L’image est trop grande pour être traitée.") from None
    except UnidentifiedImageError:
        return None
    except (ValueError, OSError):
        raise MediaError("L’image est endommagée ou illisible.") from None


def inspect_media(path, name, folder, report=None):
    size = path.stat().st_size
    if not size:
        raise MediaError("Le fichier est vide.")
    preview = folder / "preview.png"
    info = image_operation("inspect", folder, (path, preview)) if settings.PRODUCTION else inspect_image(path, preview)
    info = info or inspect_av(path, folder, report)
    return {**info, "title": clean_name(name), "size": size, "outputs": formats(info)}


def inspect_av(path, folder, report=None):
    from . import subtitles

    data = probe(path)
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    audio_streams = [stream for stream in streams if stream["codec_type"] == "audio"]
    tracks = [audio_tracks.local_track(stream, number) for number, stream in enumerate(audio_streams, 1)]
    preferred = audio_tracks.default_track(tracks)
    audio = next((stream for stream in audio_streams if stream["index"] == preferred["index"]), None) if preferred else None
    if not (video or audio):
        raise MediaError("Aucune piste vidéo ou audio exploitable n’a été détectée.")
    container = data.get("format", {})
    duration = checked_duration(container.get("duration"))
    info = {"type": "video" if video else "audio", "format": container.get("format_name", "").split(",")[0].upper(),
            "duration": duration, "audio": bool(audio), "audio_tracks": tracks}
    brand = container.get("tags", {}).get("major_brand", "").strip().lower()
    if info["format"] == "MOV" and (brand in {"isom", "m4a", "m4v", "avc1"} or brand.startswith(("mp4", "iso"))):
        info["container"] = "MP4" if video else "M4A"
    info.update(metadata.av_info(data))
    info["subtitles"] = subtitles.local_tracks(streams) if video else []
    info["_av_tracks"] = [
        {"index": stream["index"], "kind": stream["codec_type"], "codec": stream.get("codec_name"),
         "language": stream.get("tags", {}).get("language", "")}
        for stream in streams if stream["codec_type"] in {"audio", "video"}
        and not stream.get("disposition", {}).get("attached_pic")
    ]
    if audio:
        audio_duration = finite_number(audio.get("duration"))
        info.update(audio_codec=audio.get("codec_name"), sample_rate=audio.get("sample_rate"),
                    channels=audio.get("channels"), audio_duration=audio_duration,
                    audio_rate=(int(audio["bit_rate"]) // 1000 if str(audio.get("bit_rate", "")).isdigit() else None))
    if report:
        report("thumbnail")
    if video:
        fps = video.get("avg_frame_rate", "0/1").split("/")
        rate = finite_number(fps[0])
        divisor = finite_number(fps[-1])
        width, height = video.get("width"), video.get("height")
        for side in video.get("side_data_list", []):
            if side.get("rotation", 0) % 180:
                width, height = height, width
                break
        info.update(width=width, height=height, fps=round(rate / divisor, 2) if rate and divisor else None,
                    video_codec=video.get("codec_name"), video_index=video["index"])
        preview = folder / "preview.jpg"
        run_preview(path, ["-map", f"0:{video['index']}", "-vf", "scale=640:480:force_original_aspect_ratio=decrease",
                           "-frames:v", "1", "-threads", "1", "-update", "1"], preview)
        if preview.is_file():
            info["preview"] = "image"
    else:
        preview = folder / "preview.wav"
        run_preview(path, ["-map", f"0:{audio['index']}", "-vn", "-t", "20", "-ar", "22050", "-ac", "1"], preview)
        if preview.is_file():
            info["preview"] = "audio"
    info["playback_mime"] = playback_mime(info)
    return info


def playback_mime(info):
    kind, container = info["type"], info["format"]
    if kind == "video":
        if container == "MOV" and info["video_codec"] in {"h264", "av1"} and info.get("audio_codec") in {None, "aac", "mp3"}:
            return "video/mp4"
        if container == "MATROSKA" and info["video_codec"] in {"vp8", "vp9", "av1"} and info.get("audio_codec") in {None, "opus", "vorbis"}:
            return "video/webm"
        return None
    return {"MP3": "audio/mpeg", "WAV": "audio/wav", "FLAC": "audio/flac", "OGG": "audio/ogg",
            "MOV": "audio/mp4"}.get(container)


def run_preview(path, options, destination):
    try:
        result = subprocess.run(
            [*engine(settings.FFMPEG, work=destination.parent), "-nostdin", "-v", "error", "-y", *LOCAL_INPUT, "-threads", str(settings.FFMPEG_THREADS),
             "-i", str(path), *options, str(destination)],
            capture_output=True, timeout=20,
        )
        if result.returncode:
            destination.unlink(missing_ok=True)
    except FileNotFoundError:
        raise MediaError("FFmpeg est introuvable. Installez-le ou configurez FFMPEG_BINARY.") from None
    except subprocess.TimeoutExpired:
        destination.unlink(missing_ok=True)


def conversion_options(raw, info):
    output = raw.get("format")
    if not isinstance(output, str) or output not in {item["id"] for item in info["outputs"]}:
        raise MediaError("Choisissez un format de sortie disponible.")
    options = {"format": output}

    def integer(key, minimum, maximum):
        value = raw.get(key)
        if value in ("", None):
            return
        if type(value) is not int or not minimum <= value <= maximum:
            raise MediaError("Vérifiez les valeurs des options avancées.")
        options[key] = value

    if output in VIDEO_FORMATS:
        integer("height", 2, min(info.get("height") or 8192, 8192))
        integer("fps", 1, 120)
    if output in {"mp3", "m4a", "ogg", "opus"}:
        integer("bitrate", 32, 320)
    if output in IMAGE_FORMATS:
        integer("width", 1, 8192)
        integer("height", 1, 8192)
        if output in {"jpg", "webp", "avif", "png", "tiff"}:
            integer("quality", 1, 100)
        options["ratio"] = raw.get("ratio") is not False
        background = raw.get("background", "#ffffff")
        if not isinstance(background, str) or not re.fullmatch(r"#[\da-fA-F]{6}", background):
            raise MediaError("Choisissez une couleur de fond valide.")
        options["background"] = background
    return options


def convert_image(path, destination, options, *, max_bytes=None):
    if settings.PRODUCTION:
        return image_operation("convert", destination.parent, (path, destination), options=options,
                               maximum=max_bytes or settings.MAX_OUTPUT_BYTES)
    return write_image(path, destination, options)


def write_image(path, destination, options):
    output = options["format"]
    with open_image(path) as source:
        oriented = ImageOps.exif_transpose(source)
        save = metadata.image_save_options(oriented, output, options)
        image = oriented.convert("RGBA")
    width, height = options.get("width"), options.get("height")
    if options["ratio"] and (width or height):
        ratio = min(width / image.width if width else math.inf, height / image.height if height else math.inf)
        width, height = max(1, round(image.width * ratio)), max(1, round(image.height * ratio))
    else:
        width, height = width or image.width, height or image.height
    if width * height > Image.MAX_IMAGE_PIXELS:
        raise MediaError("Les dimensions de sortie dépassent 32 mégapixels.")
    if output == "ico":
        ratio = min(1, 256 / max(width, height))
        width, height = max(1, round(width * ratio)), max(1, round(height * ratio))
    if (width, height) != image.size:
        image = image.resize((width, height), Image.Resampling.LANCZOS)
    quality = options.get("quality")
    if output in {"jpg", "bmp"}:
        background = Image.new("RGB", image.size, options["background"] if output == "jpg" else "white")
        background.paste(image, mask=image.getchannel("A"))
        image = background
    if output in {"jpg", "webp", "avif"}:
        save["quality"] = quality or 85
    if output == "png":
        save["compress_level"] = round((quality or 65) * 9 / 100)
    if output == "tiff":
        save["compression"] = "raw" if quality is not None and quality < 50 else "tiff_deflate"
    if output == "ico":
        side = max(width, height)
        square = Image.new("RGBA", (side, side))
        square.paste(image, ((side - width) // 2, (side - height) // 2))
        image = square
        save["sizes"] = [image.size]
    image.info.clear()
    image.save(destination, IMAGE_FORMATS[output][1], **save)


def ffmpeg_output(destination, paths, flags, duration, progress, *, max_bytes=None, detailed=False):
    executable = os.path.abspath(settings.FFMPEG) if os.path.dirname(settings.FFMPEG) else settings.FFMPEG
    command = [*engine(executable, max_bytes or settings.MAX_OUTPUT_BYTES, work=destination.parent),
               "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-filter_threads", str(settings.FFMPEG_THREADS), "-progress", "pipe:1", "-nostats"]
    for item in paths:
        path, input_flags = item if isinstance(item, tuple) else (item, LOCAL_INPUT)
        protocols = [] if "-protocol_whitelist" in input_flags else ["-protocol_whitelist", "file"]
        command += [*protocols, *input_flags, "-threads", str(settings.FFMPEG_THREADS), "-i", str(path.resolve())]
    command += ["-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1", *flags,
                "-threads", str(settings.FFMPEG_THREADS), str(destination.resolve())]
    with (destination.parent / "engine.log").open("wb") as errors:
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8",
                                       errors="replace", cwd=destination.parent)
        except FileNotFoundError:
            raise MediaError("FFmpeg est introuvable. Installez-le ou configurez FFMPEG_BINARY.") from None
        with process:
            block = {}
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key != "progress":
                    block[key] = value.strip()
                    continue
                stamp = finite_number(block.get("out_time_us"))
                metrics = {}
                if stamp is not None and stamp >= 0:
                    position = stamp / 1e6
                    metrics.update(elapsed=round(min(position, duration) if duration else position, 2), duration=duration)
                    if duration:
                        metrics["percent"] = min(100, int(position * 100 / duration))
                for field in ("frame", "fps", "speed", "total_size"):
                    number = finite_number(block.get(field, "").rstrip("x"))
                    if number is not None and number > 0:
                        metrics["factor" if field == "speed" else field] = number
                if detailed:
                    progress(metrics)
                elif "percent" in metrics:
                    progress(metrics["percent"])
                block.clear()
            if process.wait():
                raise MediaError("FFmpeg n’a pas pu produire le fichier avec ces réglages.")


def convert_av(path, destination, info, options, progress):
    output = options["format"]
    if output in VIDEO_FORMATS:
        _, video, audio = VIDEO_FORMATS[output]
        flags = ["-map", f"0:{info['video_index']}", "-map", "0:a:0?", "-c:v", video, "-c:a", audio, "-pix_fmt", "yuv420p"]
        filters = [f"scale=-2:{options['height'] // 2 * 2}"] if options.get("height") else ["scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        if options.get("fps"):
            filters.append(f"fps={options['fps']}")
        flags += ["-vf", ",".join(filters)]
        if video == "libx264":
            flags += ["-preset", "veryfast", "-crf", "20"]
        if video == "libvpx-vp9":
            flags += ["-crf", "31", "-b:v", "0", "-deadline", "good", "-cpu-used", "4", "-row-mt", "1"]
        if video == "mpeg4":
            flags += ["-q:v", "4"]
        if output in {"mp4", "mov"}:
            flags += ["-movflags", "+faststart"]
    else:
        _, audio = AUDIO_FORMATS[output]
        flags = ["-map", "0:a:0", "-vn", "-c:a", audio]
        if output in {"mp3", "m4a", "ogg", "opus"}:
            rate = options.get("bitrate", 160 if output != "opus" else 128)
            flags += ["-b:a", f"{rate}k"]
    duration = info.get("audio_duration") if output in AUDIO_FORMATS and info["type"] == "video" else info.get("duration")
    ffmpeg_output(destination, [path], flags, duration, progress)


def result_info(path, title):
    return {"name": f"{Path(clean_name(title)).stem}.{path.suffix[1:]}",
            "format": path.suffix[1:].upper(), "size": path.stat().st_size, "file": path.name}
