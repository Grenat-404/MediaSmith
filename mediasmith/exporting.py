import math
import re
from pathlib import Path

from django.conf import settings

from . import audio_tracks, media, metadata, subtitles
from .errors import MediaError

MIB = 1024 ** 2
LOSSY_AUDIO = {"mp3", "m4a", "ogg", "opus", "webm", "mka"}
LOSSY_IMAGE = {"jpg", "webp", "avif"}
CODECS = {
    "libx264": "H.264", "libvpx-vp9": "VP9", "mpeg4": "MPEG-4", "aac": "AAC",
    "libmp3lame": "MP3", "libopus": "Opus", "libvorbis": "Vorbis", "flac": "FLAC",
    "pcm_s16le": "PCM", "pcm_s16be": "PCM",
}


def timestamp(value):
    if isinstance(value, str) and re.fullmatch(r"\d{1,5}(?::\d{1,2}){0,2}(?:[.,]\d{1,3})?", value.strip()):
        parts = value.strip().replace(",", ".").split(":")
        if all(float(part) < 60 for part in parts[1:]):
            return sum(float(part) * 60 ** n for n, part in enumerate(reversed(parts)))
    raise MediaError("Saisissez les temps en secondes ou au format hh:mm:ss,mmm.")


def trim_bounds(raw, duration):
    if raw is None:
        return None
    if not duration or not isinstance(raw, dict):
        raise MediaError("Attendez une analyse avec une durée connue pour définir l’extrait.")
    start, end = timestamp(raw.get("start")), timestamp(raw.get("end"))
    if not 0 <= start < end <= math.ceil(duration * 1000) / 1000:
        raise MediaError("Choisissez une fin après le début, dans la durée du média.")
    end = min(end, duration)
    if end - start < 0.02:
        raise MediaError("Sélectionnez un extrait d’au moins 20 millisecondes.")
    return [start, end]


def target_size(raw):
    if raw in (None, ""):
        return None
    if type(raw) not in (float, int) or not 0.01 <= raw <= settings.MAX_OUTPUT_BYTES / MIB:
        raise MediaError("Saisissez une taille de 0,01 Mio minimum, dans la limite du serveur.")
    return int(raw * MIB)


def budget(target, duration, output, video, audio, height, fps, audio_preference, track_count=1, fixed=0):
    if output in media.IMAGE_FORMATS:
        if output not in LOSSY_IMAGE:
            raise MediaError("Ce format ne permet pas de viser une taille par réglage de la qualité. Choisissez JPEG, WebP ou AVIF.")
        return {}, "La qualité de l’image pourra être réduite. Les dimensions sont conservées."
    if not duration:
        raise MediaError("La compression nécessite une durée connue. Essayez un fichier avec une durée détectable.")
    if not video and output not in LOSSY_AUDIO:
        raise MediaError("Ce format audio ne permet pas de régler le débit. Choisissez MP3, Opus ou M4A.")
    total = int((target * 0.90 - 8192) * 8 / duration / 1000)

    def too_small(minimum_rate):
        minimum = math.ceil(((minimum_rate * 1000 * duration / 8 + 8192) / .90 + fixed) * 100 / MIB) / 100
        if minimum * MIB > settings.MAX_OUTPUT_BYTES:
            raise MediaError("La durée et les pistes dépassent le budget disponible. Raccourcissez l’extrait ou retirez des pistes.")
        limit = f"{minimum:.2f}".replace(".", ",")
        raise MediaError(f"Budget insuffisant. Augmentez la taille à au moins {limit} Mio ou raccourcissez l’extrait.")

    if video:
        audio_rate = min(audio_preference or 128, max(32, total // (5 * track_count))) if audio else 0
        rate = total - audio_rate * track_count
        if rate < 48:
            too_small(48 + 32 * track_count if audio else 48)
        warning = ""
        if height and rate < (height ** 2) * (fps or 25) * 0.038 / 1000:
            warning = "Le débit vidéo est faible pour cette résolution. La qualité peut baisser sensiblement. Réduisez la résolution ou augmentez le plafond."
        practical = max(1000, int((height or 1080) ** 2 * (fps or 30) * 0.5 / 1000))
        return {"video": min(rate, practical), "audio": audio_rate}, warning
    if total < 32:
        too_small(32)
    return {"audio": min(total, audio_preference or 320)}, ""


def make_plan(info, raw, youtube=None, cover_bytes=0):
    options = media.conversion_options(raw, info) if youtube is None else {"format": youtube["format"]}
    output = options["format"]
    image = output in media.IMAGE_FORMATS
    video = bool(youtube["video_id"]) if youtube else output in media.VIDEO_FORMATS
    audio = bool(youtube["audio_id"]) if youtube else not image and info.get("audio", False)
    selected, default_audio = [], None
    if audio and youtube:
        selected, default_audio = youtube.get("audio_tracks", []), youtube.get("audio_default")
    elif audio:
        tracks = info.get("audio_tracks") or [
            {**track, "id": str(track["index"])} for track in info.get("_av_tracks", []) if track["kind"] == "audio"
        ] or [{"id": "0", "index": None, "codec": info.get("audio_codec"), "channels": info.get("channels")}]
        selected, default_audio = audio_tracks.choose(tracks, raw, multiple=output in audio_tracks.MULTIPLE and video)
    preferred = next((track for track in selected if track["id"] == default_audio), {})
    duration = info.get("duration")
    if not video and youtube is None:
        audio_duration = media.finite_number(preferred.get("duration")) or (info.get("audio_duration") if "audio_tracks" not in info else None)
        if audio_duration:
            duration = min(duration or math.inf, audio_duration)
    trim = trim_bounds(raw.get("trim"), duration)
    duration = round(trim[1] - trim[0], 3) if trim else duration
    target = target_size(raw.get("target_mb"))
    options.update(metadata.validate(raw, info, output))
    caption = subtitles.validate(raw.get("subtitles"), info, output, video=video)
    options.update(trim=trim, duration=duration, target=target, subtitles=caption,
                   audio_selected=selected, audio_default=default_audio)

    height = (options.get("height") or info.get("height")) if youtube is None else youtube["height"]
    width = info.get("width") if youtube is None else youtube.get("width")
    source_height = info.get("height") if youtube is None else youtube["height"]
    if image:
        if options["ratio"] and (options.get("width") or options.get("height")):
            ratio = min(options.get("width", math.inf) / width, options.get("height", math.inf) / source_height)
            width, height = max(1, round(width * ratio)), max(1, round(source_height * ratio))
        else:
            width, height = options.get("width", width), options.get("height", height)
        if output == "ico" and width and height:
            width = height = min(256, max(width, height))
    fps = (options.get("fps") or info.get("fps")) if youtube is None else youtube["fps"]
    if trim and video:
        rates = [rate for rate in (fps, info.get("fps")) if rate]
        if rates and trim[1] - trim[0] + 0.000001 < 1 / min(rates):
            raise MediaError("L’extrait est plus court qu’une image vidéo. Écartez les bornes ou choisissez une sortie audio.")
    reencode = trim is not None or target is not None or (caption and caption["mode"] == "burn")
    adjusted = any(options.get(key) for key in ("height", "fps", "bitrate"))
    options["copy"] = bool(youtube is None and not image and not reencode and not adjusted
                           and metadata.copy_compatible({**info, "audio_codec": preferred.get("codec", info.get("audio_codec"))}, output))
    if options["copy"] and video:
        tracks = info.get("_av_tracks", [])
        compatible = all(
            metadata.copy_compatible(
                {"video_codec": track["codec"] if track["kind"] == "video" else info["video_codec"],
                 "audio_codec": track["codec"] if track["kind"] == "audio" else None}, output)
            for track in [*(t for t in tracks if t["kind"] == "video"),
                          *({**t, "kind": "audio"} for t in selected)]
        )
        options["copy"] = compatible
        if compatible and tracks:
            options["copy_tracks"] = [track for track in tracks if track["kind"] == "video"]
    if youtube:
        vcodec, acodec = youtube["vencode"], youtube["aencode"]
    else:
        vcodec, acodec = (media.VIDEO_FORMATS[output][1:] if video else
                          ("", media.AUDIO_FORMATS[output][1] if audio else ""))
    if video and reencode:
        _, vcodec, acodec = media.VIDEO_FORMATS[output]
    if audio and not video and reencode:
        acodec = media.AUDIO_FORMATS.get(output, ("", "libopus"))[1]
    if options["copy"]:
        vcodec = acodec = ""
    if not audio:
        acodec = ""
    if video and vcodec and height:
        height = max(2, height // 2 * 2)
        if width and source_height:
            width = max(2, round(width * height / source_height / 2) * 2 if options.get("height") else width // 2 * 2)
    options.update(video_encoder=vcodec, audio_encoder=acodec, has_video=video, has_audio=audio)
    if youtube and any(encoder and encoder not in media.encoders() for encoder in (vcodec, acodec)):
        raise MediaError("Le moteur installé ne propose pas l’encodeur nécessaire à cet export.")
    warning = ""
    estimated = youtube["estimated_size"] if youtube and not reencode else (
        info.get("size") if options["copy"] else None
    )
    if options["copy"] and not video and info.get("video_codec"):
        rate = preferred.get("bitrate") or info.get("audio_rate")
        estimated = int(rate * 1000 * duration / 8) if rate and duration else None
    if target:
        count = max(1, len(selected))
        options["rates"], warning = budget(target - cover_bytes, duration, output, video, audio, height, fps, options.get("bitrate"), count, fixed=cover_bytes)
        rates = options["rates"].get("video", 0) + options["rates"].get("audio", 0) * count
        estimated = int(rates * 1000 * duration / 8 + cover_bytes + target * 0.04) if rates else None
    source = {
        "width": info.get("width") if youtube is None else youtube.get("width"),
        "height": info.get("height") if youtube is None else youtube["height"],
        "fps": info.get("fps") if youtube is None else youtube["fps"],
        "video_codec": info.get("video_codec") if youtube is None else youtube.get("source_video_codec"),
        "audio_codec": preferred.get("codec", info.get("audio_codec")) if youtube is None else youtube.get("source_audio_codec"),
        "sample_rate": preferred.get("sample_rate") or (info.get("sample_rate") if youtube is None else youtube.get("sample_rate")),
        "channels": preferred.get("channels") or (info.get("channels") if youtube is None else youtube.get("channels")),
        "audio_rate": info.get("audio_rate") if youtube is None else youtube.get("audio_rate"),
        "format": info.get("format"),
    }
    if image:
        operation = "Conversion de l’image"
    elif vcodec or acodec:
        operation = "Réencodage pour une coupe précise" if trim else "Réencodage"
    elif youtube and len(youtube["inputs"]) > 1:
        operation = "Assemblage des pistes sans réencodage"
    else:
        operation = "Conservation des pistes sans réencodage"
    return options, {
        "source": source, "format": output, "duration": duration,
        "width": width if image or video else None, "height": height if image or video else None,
        "fps": fps if video else None, "audio": audio,
        "audio_tracks": selected, "audio_default": default_audio,
        "video_codec": (CODECS.get(vcodec) or source["video_codec"]) if video else None,
        "audio_codec": (CODECS.get(acodec) or source["audio_codec"]) if audio else None,
        "subtitle_mode": caption and caption["mode"], "target_bytes": target,
        "estimated_size": estimated, "rates": options.get("rates", {}), "operation": operation, "warning": warning,
        "metadata": metadata.summary(info, options, output), "tag_capabilities": metadata.capabilities(output),
    }


def encoder_flags(video, audio, filters, options, factor):
    rates = options.get("rates", {})
    flags = []
    if video:
        flags += ["-pix_fmt:v:0", "yuv420p"]
        if video == "libx264":
            flags += ["-preset", "veryfast"]
        elif video == "libvpx-vp9":
            flags += ["-deadline", "good", "-cpu-used", "4", "-row-mt", "1"]
        if rates.get("video"):
            rate = max(16, int(rates["video"] * factor))
            flags += ["-b:v:0", f"{rate}k", "-maxrate:v:0", f"{rate}k", "-bufsize:v:0", f"{rate * 2}k"]
        elif video == "h264_nvenc":
            flags += ["-rc", "vbr", "-cq", "20", "-b:v", "0"]
        elif video == "h264_qsv":
            flags += ["-global_quality", "20"]
        elif video == "h264_amf":
            flags += ["-rc", "cqp", "-qp_i", "20", "-qp_p", "20"]
        elif video == "mpeg4":
            flags += ["-q:v:0", "4"]
        else:
            flags += ["-crf", "20" if video == "libx264" else "31"]
            if video == "libvpx-vp9":
                flags += ["-b:v:0", "0"]
    if filters:
        flags += ["-filter:v:0", ",".join(filters)]
    if audio in {"aac", "libmp3lame", "libvorbis", "libopus"}:
        rate = max(24, int(rates["audio"] * factor)) if rates.get("audio") else options.get("bitrate", 128 if audio == "libopus" else 160)
        flags += ["-b:a", f"{rate}k"]
    return flags


def check_target(destination, options, sidecars):
    return destination.stat().st_size + sum(item.path.stat().st_size for item in sidecars)


def run_image(path, destination, job, options):
    ceiling = options.get("target")
    highest = options.get("quality", 85)
    for level in dict.fromkeys((highest, min(65, highest), min(45, highest), min(25, highest), min(8, highest), 1)):
        media.convert_image(path, destination, {**options, "quality": level} if ceiling else options,
                            max_bytes=getattr(job, "payload", {}).get("output_limit"))
        if not ceiling or destination.stat().st_size <= ceiling:
            return finalize(destination, job, options, [])
    raise MediaError("L’image dépasse encore la taille maximale. Réduisez ses dimensions ou augmentez le plafond.")


def export_stage(options, info):
    if options.get("target"):
        return "compressing"
    if not options.get("has_video") and options.get("has_audio") and (info.get("video") or info.get("video_codec")):
        return "extracting"
    if options.get("copy") or ("video_encoder" in options and not options["video_encoder"]
                               and not options["audio_encoder"] and info.get("type") != "image"):
        return "assembling"
    return "converting"


def run_av(destination, job, options, primary, video_map, audio_map, progress, fresh=None, *, detailed=False,
           stage_callback=None):
    forced = options.get("trim")
    caption = options.get("subtitles")
    if stage_callback and caption:
        stage_callback("subtitles")
    items = subtitles.prepare(caption, job.folder, source=primary[0], youtube_info=fresh, trim=forced) if caption else []
    if stage_callback and caption:
        stage_callback(export_stage(options, job.info))
    sidecars = items if caption and caption["mode"] == "sidecar" else []
    paths = []
    decode_trim = set()
    for index, path in enumerate(primary):
        flags = list(media.LOCAL_INPUT)
        if forced:
            container = media.probe(path).get("format", {}).get("format_name", "")
            if "mpegts" in container.split(","):
                # Segments concaténés sans index de recherche. La lecture séquentielle conserve les premières images.
                decode_trim.add(index)
            else:
                flags += ["-ss", f"{forced[0]:.6f}"]
        paths.append((path, flags))
    output = options["format"]
    video, audio = options.get("video_encoder"), options.get("audio_encoder")
    maps = audio_map if isinstance(audio_map, list) else [audio_map] if audio_map else []
    flags = []
    # Opt-in and verified by a real trial encode at portable startup.
    hardware = getattr(settings, "PORTABLE_ENCODER", "")
    if hardware and video == "libx264" and not options.get("target"):
        video = hardware
    preserve = options.get("copy_tracks", [])
    if preserve:
        flags += ["-c:v", "copy", "-c:a", "copy"]
        counts = {"video": 0, "audio": 0}
        for track in preserve:
            kind = track["kind"]
            flags += ["-map", f"0:{track['index']}"]
            if track.get("language"):
                flags += [f"-metadata:s:{kind[0]}:{counts[kind]}", f"language={track['language']}"]
            counts[kind] += 1
        video_count = counts["video"]
    else:
        video_count = int(bool(video_map))
    if video_map and not preserve:
        flags += ["-map", video_map, "-c:v", video or "copy"]
    if maps and (not preserve or "audio_selected" in options):
        flags += ["-c:a", audio or "copy"]
        for mapping in maps:
            flags += ["-map", mapping]
        flags += audio_tracks.mux_flags(options.get("audio_selected", []), options.get("audio_default"), output)
    if forced:
        flags += ["-t", f"{forced[1] - forced[0]:.6f}"]
    if output in {"mp4", "m4a", "mov"}:
        flags += ["-movflags", "+faststart"]
    filters = []
    if video:
        if int(video_map.split(":", 1)[0]) in decode_trim:
            start = f"{forced[0]:.6f}"
            filters.extend([f"trim=start={start}", f"setpts=PTS-{start}/TB"])
        height = options.get("height")
        filters.append(f"scale=-2:{height // 2 * 2}" if height else "scale=trunc(iw/2)*2:trunc(ih/2)*2")
        if options.get("fps"):
            filters.append(f"fps={options['fps']}")
    for index, mapping in enumerate(maps):
        if audio and int(mapping.split(":", 1)[0]) in decode_trim:
            start = f"{forced[0]:.6f}"
            flags += [f"-filter:a:{index}", f"atrim=start={start},asetpts=PTS-{start}/TB"]
    if caption and caption["mode"] == "burn" and items:
        filters.append(subtitles.burn_filter(items[0]))
    if caption and caption["mode"] == "soft":
        flags += subtitles.soft_flags(output, items, len(paths))
        paths += [(item.path, ["-f", "webvtt" if item.path.suffix == ".vtt" else "srt"]) for item in items]
    cover_index = None
    if options["cover"]["action"] == "set":
        cover_index = len(paths)
        paths.append((job.folder / "cover.jpg", ["-f", "image2"]))
    elif options["cover"]["action"] == "keep" and options["privacy"] != "keep" and job.info.get("cover") and metadata.capabilities(output)["cover"]:
        cover = job.folder / "clean-cover.jpg"
        metadata.clean_source_cover(primary[0], job.info, cover)
        cover_index = len(paths)
        paths.append((cover, ["-f", "image2"]))
    flags += metadata.av_flags(job.info, options, output, video_count, cover_index=cover_index)
    target = options.get("target")
    factor = 1.0
    for attempt in range(3 if target else 1):
        if attempt and detailed:
            progress({"attempt": attempt + 1})
        # A new attempt replaces the previous file. The sidecars and cover remain fixed.
        media.ffmpeg_output(destination, paths, flags + encoder_flags(video, audio, filters, options, factor),
                            options["duration"], progress, max_bytes=getattr(job, "payload", {}).get("output_limit"),
                            detailed=detailed)
        actual = check_target(destination, options, sidecars)
        if not target or actual <= target:
            if stage_callback:
                stage_callback("finalizing")
            return finalize(destination, job, options, sidecars)
        factor *= min(0.85, 0.88 * target / actual)
    raise MediaError("Le résultat dépasse encore le plafond après trois essais. Augmentez la taille, réduisez la résolution ou raccourcissez l’extrait.")


def finalize(destination, job, options, sidecars):
    result = media.result_info(destination, job.info["title"])
    if not result["size"] or result["size"] > settings.MAX_OUTPUT_BYTES:
        raise MediaError("Le résultat est vide ou dépasse la limite de taille autorisée.")
    if options.get("target"):
        result.update(target_bytes=options["target"], verified_size=check_target(destination, options, sidecars))
    if sidecars:
        stem = Path(result["name"]).stem
        result["attachments"] = [
            {"file": item.path.name, "name": f"{stem}.{item.language or 'und'}.{n}{item.path.suffix}",
             "language": item.language, "size": item.path.stat().st_size}
            for n, item in enumerate(sidecars, 1)
        ]
    result["verification"] = metadata.verify(destination, job.info, options, options["format"])
    return result
