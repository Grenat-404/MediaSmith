import re

from .errors import MediaError


LANGUAGE_CODES = {
    "ar": "ara", "cs": "ces", "de": "deu", "el": "ell", "en": "eng", "es": "spa",
    "fr": "fra", "he": "heb", "hi": "hin", "it": "ita", "ja": "jpn", "ko": "kor",
    "nl": "nld", "pl": "pol", "pt": "por", "ru": "rus", "sv": "swe", "tr": "tur",
    "uk": "ukr", "vi": "vie", "zh": "zho",
}
ALIASES = {"chi": "zho", "cze": "ces", "dut": "nld", "fre": "fra", "ger": "deu", "gre": "ell"}
MULTIPLE = {"mkv", "mp4", "mov", "webm", "mka"}


def language(value):
    value = str(value or "").lower().strip().replace("_", "-")
    return value if re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", value) and value != "und" else ""


def language_key(value):
    code = language(value).split("-")[0]
    return LANGUAGE_CODES.get(code, ALIASES.get(code, code))


def local_track(stream, number):
    tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
    return {
        "id": str(stream["index"]), "index": stream["index"], "number": number,
        "language": language(tags.get("language")), "title": str(tags.get("title") or "")[:160],
        "codec": stream.get("codec_name"), "channels": stream.get("channels"),
        "duration": stream.get("duration"), "sample_rate": stream.get("sample_rate"),
        "default": bool(stream.get("disposition", {}).get("default")),
    }


def default_track(tracks):
    return next((track for track in tracks if track.get("default")), tracks[0] if tracks else None)


def choose(tracks, raw, *, multiple=False):
    ids = raw.get("audio_tracks")
    if ids is None:
        track = default_track(tracks)
        return [track] if track else [], track["id"] if track else None
    available = {track["id"]: track for track in tracks}
    if (not isinstance(ids, list) or not ids or len(ids) > 16 or (len(ids) > 1 and not multiple)
            or any(not isinstance(identity, str) or identity not in available for identity in ids)
            or len(set(ids)) != len(ids)):
        raise MediaError("Choisissez des pistes audio disponibles pour ce format.")
    default = raw.get("audio_default")
    if default is not None and default not in ids:
        raise MediaError("La piste audio par défaut doit être conservée dans la sortie.")
    return [available[identity] for identity in ids], default or default_track([available[identity] for identity in ids])["id"]


def mux_flags(tracks, default, output):
    flags = []
    for index, track in enumerate(tracks):
        language_code = track.get("language")
        if language_code:
            language_code = language_key(language_code)
            flags += [f"-metadata:s:a:{index}", f"language={language_code}"]
        if track.get("title"):
            flags += [f"-metadata:s:a:{index}", f"title={track['title']}"]
            if output in {"mp4", "mov", "m4a"}:
                flags += [f"-metadata:s:a:{index}", f"handler_name={track['title']}"]
        flags += [f"-disposition:a:{index}", "default" if track["id"] == default else "0"]
    return flags
