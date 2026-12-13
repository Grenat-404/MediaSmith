import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from html import unescape
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

from django.conf import settings

from . import media, remote
from .errors import MediaError

UPLOAD_LIMIT = 256 * 1024
TRACK_LIMIT = 2 * 1024 * 1024
MAX_TRACKS = 4
MAX_CUES = 20000
SOFT_CODECS = {"mp4": "mov_text", "mov": "mov_text", "mkv": "srt", "webm": "webvtt"}
DEMUXERS = {".srt": "srt", ".vtt": "webvtt"}
TEXT_CODECS = {"subrip", "webvtt", "mov_text", "ass", "ssa", "text", "microdvd", "sami", "subviewer",
               "subviewer1", "mpl2", "jacosub", "realtext", "stl", "srt"}
LANGUAGE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}")
LANGUAGE_CODES = dict(
    af="afr", ar="ara", bg="bul", bn="ben", ca="cat", cs="ces", da="dan", de="deu", el="ell", en="eng",
    es="spa", et="est", eu="eus", fa="fas", fi="fin", fr="fra", he="heb", hi="hin", hr="hrv", hu="hun",
    id="ind", it="ita", ja="jpn", ko="kor", lt="lit", lv="lav", ms="msa", nl="nld", no="nor",
    pl="pol", pt="por", ro="ron", ru="rus", sk="slk", sl="slv", sr="srp", sv="swe", ta="tam", th="tha",
    tr="tur", uk="ukr", ur="urd", vi="vie", zh="zho",
)
LANGUAGE_CODES["is"] = "isl"
TIMESTAMP = r"(?:\d{1,4}:)?\d{2}:\d{2}[,.]\d{3}"
TIMELINE = re.compile(rf"^(?P<start>{TIMESTAMP})[ \t]+-->[ \t]+(?P<end>{TIMESTAMP})(?:[ \t]+.*)?$")
CUE_MARKUP = re.compile(
    r"</?(?:[ibu]|ruby|rt|c(?:\.[^\s>]+)*|(?:font|v|lang)(?:\s+[^>]*)?)>|<\d{2}:\d{2}(?::\d{2})?\.\d{3}>",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Cue:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class PreparedSubtitle:
    path: Path
    language: str
    label: str


def language_code(value):
    return value.lower() if isinstance(value, str) and LANGUAGE.fullmatch(value) else "und"


def local_tracks(streams):
    return [
        {
            "id": f"local:{item['index']}", "index": item["index"], "origin": "source",
            "language": language_code(item.get("tags", {}).get("language")),
            "default_label": not item.get("tags", {}).get("title"),
            "label": media.clean_name(item.get("tags", {}).get("title") or f"Piste {item['index']}"),
            "codec": item.get("codec_name", ""),
            "supported": item.get("codec_name") in TEXT_CODECS,
        }
        for item in streams if item.get("codec_type") == "subtitle" and type(item.get("index")) is int
    ]


def youtube_tracks(info):
    tracks = []
    for key, origin, origin_label in (
        ("subtitles", "creator", "créateur"), ("automatic_captions", "automatic", "automatique"),
    ):
        for language, entries in (info.get(key) or {}).items():
            if not isinstance(language, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", language):
                continue
            track = next((entry for entry in entries if entry.get("ext") in {"vtt", "srt"} and entry.get("url")), None)
            if track is not None:
                # yt-dlp suffixe parfois la langue originale avec « -orig ».
                readable = language.removesuffix("-orig")
                tracks.append({
                    "id": f"yt:{origin}:{language}", "origin": origin, "language": language_code(readable),
                    "display_name": str(track.get("name") or readable)[:100],
                    "label": f"{track.get('name') or readable} ({origin_label})"[:100],
                    "supported": True,
                })
    return tracks


def milliseconds(value):
    clock, fraction = re.split("[,.]", value)
    parts = [int(part) for part in clock.split(":")]
    hours, minutes, seconds = ([0] + parts if len(parts) == 2 else parts)
    if minutes > 59 or seconds > 59:
        raise MediaError("Un horodatage de sous-titre est invalide. Vérifiez le format SRT ou VTT.")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + int(fraction)


def parse(text):
    if not isinstance(text, str) or "\x00" in text:
        raise MediaError("Le fichier de sous-titres doit être du texte SRT ou VTT.")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = re.split(r"\n[ \t]*\n", text)
    cues = []
    for block in blocks:
        lines = block.splitlines()
        if not lines or re.match(r"^(WEBVTT(?:\s|$)|NOTE(?:\s|$)|STYLE$|REGION$)", lines[0]):
            continue
        timing_line = 0 if "-->" in lines[0] else 1
        timeline = TIMELINE.fullmatch(lines[timing_line].strip()) if len(lines) > timing_line else None
        if not timeline:
            raise MediaError("Horodatage de sous-titre illisible. Importez un fichier SRT ou VTT valide.")
        start = milliseconds(timeline["start"])
        end = milliseconds(timeline["end"])
        if end <= start:
            raise MediaError("Un sous-titre se termine avant son début. Corrigez le fichier SRT ou VTT.")
        content = "\n".join(lines[timing_line + 1:])
        if content.strip():
            cues.append(Cue(start, end, content))
        if len(cues) > MAX_CUES:
            raise MediaError("Cette piste contient trop de répliques. Scindez le fichier de sous-titres.")
    return sorted(cues, key=lambda cue: (cue.start, cue.end))


def read_text(path):
    if path.stat().st_size > TRACK_LIMIT:
        raise MediaError("Cette piste de sous-titres dépasse 2 Mio. Scindez le fichier.")
    data = path.read_bytes()
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise MediaError("Enregistrez le fichier de sous-titres en UTF-8 ou UTF-16.") from None


def clipped(cues, trim):
    if trim is None:
        return cues
    start, end = [round(value * 1000) for value in trim]
    return [
        Cue(max(cue.start, start) - start, min(cue.end, end) - start, cue.text)
        for cue in cues if cue.start < end and start < cue.end
    ]


def timestamp(milliseconds, fmt):
    hours, remainder = divmod(milliseconds, 3600000)
    minutes, remainder = divmod(remainder, 60000)
    seconds, fraction = divmod(remainder, 1000)
    punctuation = "," if fmt == "srt" else "."
    return f"{hours:02}:{minutes:02}:{seconds:02}{punctuation}{fraction:03}"


def serialize(cues, fmt):
    blocks = ["WEBVTT"] if fmt == "vtt" else []
    for index, cue in enumerate(cues, 1):
        prefix = f"{index}\n" if fmt == "srt" else ""
        timeline = f"{timestamp(cue.start, fmt)} --> {timestamp(cue.end, fmt)}"
        # Le texte reste un texte de sous-titre après passage d’un format à l’autre.
        lines = (unescape(line).replace("\n", " ").replace("\r", " ") for line in CUE_MARKUP.sub("", cue.text).splitlines())
        text = "\n".join(line for line in lines if line.strip())
        if fmt == "vtt":
            text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        blocks.append(f"{prefix}{timeline}\n{text}")
    return "\n\n".join(blocks) + "\n\n"


@lru_cache(maxsize=1)
def can_burn():
    return "subtitles" in media.ffmpeg_capabilities("-filters", r"^\s*[TSC.]{2,3}\s+(\S+)")


def validate(raw, info, output, video=True):
    if raw in (None, {}, {"mode": "none"}):
        return None
    if not isinstance(raw, dict):
        raise MediaError("Vérifiez les réglages de sous-titres.")
    mode, fmt = raw.get("mode"), raw.get("format", "srt")
    if mode == "none":
        return None
    if mode not in ("sidecar", "soft", "burn") or fmt not in ("srt", "vtt"):
        raise MediaError("Choisissez une sortie de sous-titres valide.")
    if info.get("type") not in {"video", "youtube"} or (mode != "sidecar" and not video):
        raise MediaError("Sélectionnez une sortie vidéo ou exportez les sous-titres en fichier séparé.")
    if mode == "soft" and output not in SOFT_CODECS:
        raise MediaError("Ce format ne peut pas contenir de piste de sous-titres. Choisissez MP4, MOV, MKV ou WebM.")
    if mode == "soft" and SOFT_CODECS[output] not in media.encoders():
        raise MediaError("L’encodeur de sous-titres est indisponible. Choisissez un fichier séparé.")
    if mode == "burn" and not can_burn():
        raise MediaError("Ce moteur FFmpeg ne permet pas l’incrustation. Choisissez une piste activable ou un fichier séparé.")
    tracks, files = raw.get("tracks", []), raw.get("files", [])
    if not isinstance(tracks, list) or not isinstance(files, list) or not 1 <= len(tracks) + len(files) <= MAX_TRACKS:
        raise MediaError(f"Sélectionnez une à {MAX_TRACKS} pistes de sous-titres.")
    if mode == "burn" and len(tracks) + len(files) != 1:
        raise MediaError("Sélectionnez une seule piste pour l’incrustation.")
    detected = {track["id"]: track for track in info.get("subtitles", [])}
    if any(not isinstance(key, str) or key not in detected or not detected[key]["supported"] for key in tracks):
        raise MediaError("Une piste n’est plus disponible ou son codec ne permet pas l’export texte. Importez un fichier SRT ou VTT.")
    if len(set(tracks)) != len(tracks):
        raise MediaError("Une piste de sous-titres a été sélectionnée plusieurs fois.")
    normalized_files = []
    for item in files:
        if not isinstance(item, dict):
            raise MediaError("Le fichier de sous-titres est invalide.")
        name, text, language = item.get("name"), item.get("text"), item.get("language", "und")
        if (not isinstance(name, str) or not name.lower().endswith((".srt", ".vtt"))
                or not isinstance(text, str) or not isinstance(language, str)):
            raise MediaError("Importez un fichier SRT ou VTT et renseignez sa langue.")
        try:
            if len(text.encode("utf-8")) > UPLOAD_LIMIT:
                raise MediaError("Le fichier de sous-titres dépasse 256 Kio. Scindez-le avant l’import.")
        except UnicodeError:
            raise MediaError("Le fichier de sous-titres contient du texte invalide.") from None
        if not parse(text):
            raise MediaError("Le fichier de sous-titres ne contient aucune réplique.")
        normalized_files.append({"name": media.clean_name(name), "text": text, "language": language_code(language)})
    return {"mode": mode, "format": fmt, "tracks": [detected[key] for key in tracks], "files": normalized_files}


def extract_local(source, track, target):
    try:
        result = subprocess.run(
            [*media.engine(settings.FFMPEG, work=target.parent), "-hide_banner", "-nostdin", "-v", "error", "-y", *media.LOCAL_INPUT,
             "-i", str(source), "-map", f"0:{track['index']}", "-c:s", "srt",
             "-fs", str(TRACK_LIMIT + 1), str(target)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise MediaError("Le moteur n’a pas pu lire cette piste de sous-titres. Importez un fichier SRT ou VTT.") from None
    if result.returncode or not target.is_file():
        raise MediaError("Cette piste ne peut pas être extraite en texte. Importez un fichier SRT ou VTT.")
    return read_text(target)


def fetch_youtube(url):
    remote.require_source("youtube")
    for _ in range(5):
        parsed, host, port = remote.youtube_target(url)
        connection, response = remote.open_http(parsed, host, port, remote.public_addresses(host, port))
        try:
            if response.status in remote.REDIRECTS and response.getheader("Location"):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise MediaError("YouTube n’a pas fourni cette piste. Réanalysez le lien ou importez un fichier SRT/VTT.")
            data = response.read(TRACK_LIMIT + 1)
            if len(data) > TRACK_LIMIT:
                raise MediaError("Cette piste de sous-titres dépasse 2 Mio. Choisissez une autre piste.")
            return data.decode("utf-8-sig")
        finally:
            response.close()
            connection.close()
    raise MediaError("La piste YouTube comporte trop de redirections.")


def youtube_track_url(info, track):
    _, origin, language = track["id"].split(":", 2)
    key = "subtitles" if origin == "creator" else "automatic_captions"
    entries = (info.get(key) or {}).get(language, [])
    for fmt in ("vtt", "srt"):
        url = next((item.get("url") for item in entries if item.get("ext") == fmt and item.get("url")), None)
        if url:
            return url
    return None


def read_youtube_url(url):
    if not url:
        raise MediaError("La piste YouTube a changé. Réanalysez le lien avant de relancer l’export.")
    try:
        return fetch_youtube(url)
    except (OSError, UnicodeError, HTTPException):
        raise MediaError("La piste YouTube est inaccessible. Réanalysez le lien ou importez un fichier SRT/VTT.") from None


def read_youtube(info, track):
    return read_youtube_url(youtube_track_url(info, track))


def preview_youtube_url(url):
    return serialize(parse(read_youtube_url(url)), "vtt")


def prepare(options, folder, *, source=None, youtube_info=None, trim=None):
    if not options:
        return []
    fmt = options["format"] if options["mode"] == "sidecar" else "srt"
    items = []
    sources = options["tracks"] + options["files"]
    for index, track in enumerate(sources, 1):
        name = f"subtitles-{index}.{fmt}"
        if "text" in track:
            text, label = track["text"], track["name"]
        elif track["origin"] == "source":
            if source is None:
                raise MediaError("Le fichier contenant la piste de sous-titres est indisponible.")
            text = extract_local(source, track, folder / f"source-subtitles-{index}.srt")
            label = track["label"]
        else:
            if youtube_info is None:
                raise MediaError("La vidéo contenant la piste de sous-titres est indisponible.")
            text = read_youtube(youtube_info, track)
            label = track["label"]
        cues = clipped(parse(text), trim)
        if not cues and options["mode"] == "soft":
            raise MediaError("Aucune réplique ne chevauche l’extrait. Changez de piste, élargissez l’extrait ou exportez le fichier séparément.")
        if not cues and options["mode"] == "burn":
            continue
        path = folder / name
        path.write_text(serialize(cues, fmt), encoding="utf-8", newline="\n")
        items.append(PreparedSubtitle(path, track["language"], label))
    return items


def soft_flags(output, items, first_input):
    flags = []
    for index, item in enumerate(items):
        primary = item.language.split("-")[0]
        language = LANGUAGE_CODES.get(primary, primary if len(primary) == 3 else "und")
        flags += [
            "-map", f"{first_input + index}:s:0",
            f"-metadata:s:s:{index}", f"language={language}",
            f"-metadata:s:s:{index}", f"title={item.label}",
            f"-disposition:s:{index}", "0",
        ]
    return flags + ["-c:s", SOFT_CODECS[output]] if flags else []


def burn_filter(item):
    return f"subtitles=filename={item.path.name}:charenc=UTF-8"


def preview_vtt(track, *, source=None, youtube_info=None, work=None):
    if "text" in track:
        return serialize(parse(track["text"]), "vtt")
    if youtube_info is not None:
        return serialize(parse(read_youtube(youtube_info, track)), "vtt")
    if source is None or track.get("origin") != "source" or not track.get("supported"):
        raise MediaError("Aucun aperçu texte n’est disponible pour cette piste.")
    if work is not None:
        return serialize(parse(extract_local(source, track, work / "preview.srt")), "vtt")
    with TemporaryDirectory() as work:
        return serialize(parse(extract_local(source, track, Path(work) / "preview.srt")), "vtt")
