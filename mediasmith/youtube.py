import re
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from . import audio_tracks, metadata, quota, remote, subtitles
from .errors import MediaError
from .media import can_mux, checked_duration, clean_name, encoders, ffmpeg_output
from .models import Job
from .yt_network import ProtectedYoutubeDL

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
H264 = {"avc1", "avc3", "h264"}
AAC = {"mp4a", "aac"}
TRACK_PROTOCOLS = {"http", "https", "m3u8_native", "http_dash_segments"}


def canonical_url(value):
    try:
        url = urlsplit(value.strip())
        host = url.hostname
        if (url.scheme not in {"https", "http"} or host not in YOUTUBE_HOSTS
                or url.username is not None or url.port is not None):
            raise ValueError
        parts = url.path.strip("/").split("/")
        if host in {"youtu.be", "www.youtu.be"} and len(parts) == 1:
            video = parts[0]
        elif parts == ["watch"]:
            video = parse_qs(url.query).get("v", [""])[0]
        elif len(parts) == 2 and parts[0] in {"shorts", "embed", "live"}:
            video = parts[1]
        else:
            raise ValueError
        if not VIDEO_ID.fullmatch(video):
            raise ValueError
    except (ValueError, AttributeError):
        raise MediaError("Collez un lien valide vers une vidéo YouTube.") from None
    return f"https://www.youtube.com/watch?v={video}"


class QuietLogger:
    def debug(self, message):
        pass

    info = debug
    warning = debug
    error = debug


def downloader(**options):
    remote.require_source("youtube")
    protected = settings.PRODUCTION or getattr(settings, "PORTABLE", False)
    downloader_class = ProtectedYoutubeDL if protected else YoutubeDL
    restricted = {
        "js_runtimes": {"deno": {"path": getattr(settings, "PORTABLE_DENO", str(settings.BASE / "mediasmith" / "production-deno"))}},
        "external_downloader": "native", "ffmpeg_location": str(settings.BASE / "no-external-engines"),
        "remote_components": [], "enable_file_urls": False, "concurrent_fragment_downloads": 1,
    } if protected else {}
    return downloader_class({
        "quiet": True, "logger": QuietLogger(), "noplaylist": True, "cachedir": False,
        "socket_timeout": settings.NETWORK_TIMEOUT, "retries": 1, "fragment_retries": 1,
        "allowed_extractors": ["youtube"], "js_runtimes": {"deno": {}}, "proxy": "",
        "max_filesize": settings.MAX_INPUT_BYTES, "hls_prefer_native": True,
        "skip_unavailable_fragments": False, **options, **restricted,
    })


def friendly_error(exc):
    message = str(exc).lower()
    if "private" in message or "members-only" in message or "premium" in message:
        return "Cette vidéo est privée ou réservée à des membres."
    if any(term in message for term in ("sign in", "age-restricted", "not a bot", "403", "429", "not available in your country")):
        return "YouTube restreint l’accès à cette vidéo depuis ce serveur."
    if any(term in message for term in ("timed out", "connection", "resolve", "network")):
        return "Le serveur ne parvient pas à joindre YouTube."
    return "Cette vidéo est indisponible ou aucune piste téléchargeable n’est accessible."


def extract(ydl, url):
    if isinstance(ydl, ProtectedYoutubeDL):
        ydl.limit_transfer(settings.MAX_YOUTUBE_METADATA_BYTES)
    try:
        info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        raise MediaError(friendly_error(exc)) from None
    if not info or info.get("availability") in {"private", "premium_only", "subscriber_only", "needs_auth"}:
        raise MediaError("Cette vidéo est soumise à une restriction d’accès.")
    if info.get("live_status") in {"is_live", "is_upcoming", "post_live"}:
        raise MediaError("Attendez la mise à disposition de la rediffusion de ce direct.")
    info["duration"] = checked_duration(info.get("duration"), required=True, video=True)
    return info


def tracks(info):
    result = []
    for item in reversed(info.get("formats") or []):
        if (item.get("has_drm") or item.get("protocol") not in TRACK_PROTOCOLS
                or not re.fullmatch(r"[a-z0-9_.-]{1,60}", item.get("format_id", ""), re.I)):
            continue
        video = item.get("vcodec", "none")
        audio = item.get("acodec", "none")
        video = video if video not in {None, "none"} else ""
        audio = audio if audio not in {None, "none"} else ""
        if video or audio:
            language = audio_tracks.language(item.get("language"))
            descriptive = language.endswith("-desc")
            language = re.sub(r"-(?:desc|orig)$", "", language)
            note = (item.get("format_note") or "").lower()
            preference = item.get("language_preference") or 0
            version = ("desc" if descriptive else "original" if preference == 10 else "dubbed" if "dubbed" in note else "")
            result.append({
                "id": item["format_id"], "video": video, "audio": audio, "height": item.get("height"),
                "fps": item.get("fps"), "width": item.get("width"), "ext": item.get("ext", ""),
                "size": item.get("filesize") or item.get("filesize_approx"),
                "audio_rate": item.get("abr"), "sample_rate": item.get("asr"), "channels": item.get("audio_channels"),
                "language": language, "audio_group": f"yt:{language or 'und'}{':desc' if descriptive else ''}",
                "audio_title": {"desc": "Audiodescription", "original": "Version originale",
                                "dubbed": "Version doublée"}.get(version, ""),
                "audio_version": version,
                "audio_default": "(default)" in note or preference == 5,
                "audio_original": preference == 10,
            })
    by_language = {}
    for track in result:
        if track["audio"] and track["audio_version"] in {"original", "dubbed"}:
            by_language.setdefault(track["language"], set()).add(track["audio_version"])
    for track in result:
        if by_language.get(track["language"]) == {"original", "dubbed"} and track["audio_version"] == "dubbed":
            track["audio_group"] += ":dubbed"
    return result


def audio_groups(available):
    groups = {}
    for item in (track for track in available if track["audio"]):
        identity = item.get("audio_group", "yt:und")
        if identity not in groups:
            groups[identity] = {"id": identity, "number": len(groups) + 1, "language": item.get("language", ""),
                                "title": item.get("audio_title", ""), "default": False, "original": False,
                                "channels": item.get("channels"), "codecs": set()}
        group = groups[identity]
        group["codecs"].add(codec(item, "audio"))
        group["default"] |= bool(item.get("audio_default"))
        group["original"] |= bool(item.get("audio_original"))
        if item.get("audio_title"):
            group["title"] = item["audio_title"]
    if groups and not any(group["default"] for group in groups.values()):
        next((group for group in groups.values() if group["original"]), next(iter(groups.values())))["default"] = True
    for group in groups.values():
        group["codec"] = " / ".join(sorted(group.pop("codecs")))
    return list(groups.values())


def analyse(url):
    with downloader() as ydl:
        data = extract(ydl, url)
    available = tracks(data)
    if not available:
        raise MediaError("YouTube ne propose aucune piste téléchargeable à ce serveur.")
    video_id = data["id"]
    qualities = sorted({t["height"] for t in available if t["video"] and t["height"]}, reverse=True)
    captions = subtitles.youtube_tracks(data)[:256]
    return {
        "title": clean_name(data.get("title") or "YouTube"), "type": "youtube",
        "duration": data["duration"], "_thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "qualities": qualities, "video": any(t["video"] for t in available), "audio": any(t["audio"] for t in available),
        "audio_tracks": audio_groups(available),
        "mp3": "libmp3lame" in encoders() and can_mux("mp3"),
        "subtitles": captions,
        "_caption_sources": {track["id"]: subtitles.youtube_track_url(data, track) for track in captions},
        "tags": {key: str(value)[:500] for key, value in {
            "title": data.get("title"), "artist": data.get("artist"), "album": data.get("album"),
            "track": data.get("track_number"), "genre": data.get("genre"),
        }.items() if value},
        "_tracks": available,
    }


def save_thumbnail(info, folder):
    url = info.pop("_thumbnail", None)
    if not url:
        return
    source = folder / "thumbnail.tmp"
    try:
        remote.fetch(url, source, lambda progress: None, limit=2 * 1024**2, target=remote.youtube_target)
        metadata.prepare_cover_file(source, folder / "thumbnail.jpg")
        info["preview"] = "youtube"
    except (MediaError, OSError):
        pass  # A thumbnail failure must not discard an otherwise usable analysis.
    finally:
        source.unlink(missing_ok=True)


def codec(track, kind):
    return track[kind].split(".")[0] if track else ""


def plan(info, raw, available=None):
    checked_duration(info.get("duration"), required=True, video=True)
    mode, profile, audio_format = raw.get("mode"), raw.get("profile"), raw.get("audio_format")
    height = raw.get("height")
    if (mode not in ("both", "video", "audio") or profile not in ("max", "mp4")
            or audio_format not in ("original", "mp3")
            or (height is not None and (type(height) is not int or height not in info["qualities"]))):
        raise MediaError("Vérifiez les réglages de téléchargement.")
    available = info["_tracks"] if available is None else available
    video = None
    audio = None
    audio_formats = []
    chosen_audio = []
    default_audio = None
    if mode != "audio":
        video = next((t for t in available if t["video"] and (height is None or t["height"] and t["height"] <= height)), None)
        if video is None:
            raise MediaError("Aucune piste vidéo ne correspond à cette résolution.")
        if profile == "mp4":
            video = next((t for t in available if codec(t, "video") in H264
                          and t["height"] == video["height"] and t["fps"] == video["fps"]), video)
    if mode != "video":
        chosen_audio, default_audio = audio_tracks.choose(audio_groups(available), raw, multiple=mode == "both")
        if not chosen_audio:
            raise MediaError("Cette vidéo ne propose aucune piste audio.")
        for track in chosen_audio:
            encoded = max((t for t in available if t["audio"] and t.get("audio_group", "yt:und") == track["id"]),
                          key=lambda t: (profile == "mp4" and video is not None and codec(t, "audio") in AAC,
                                         t["audio_rate"] or 0, t["sample_rate"] or 0, not t["video"]))
            audio_formats.append(encoded)
            track.update(format_id=encoded["id"], channels=encoded.get("channels"), codec=codec(encoded, "audio"))
            if track["id"] == default_audio:
                audio = encoded
    vcodec, acodec = codec(video, "video"), codec(audio, "audio")
    vencode = aencode = ""
    if video and profile == "mp4":
        extension = "mp4"
        vencode = "libx264" if vcodec not in H264 else ""
        aencode = "aac" if any(codec(track, "audio") not in AAC for track in audio_formats) else ""
    elif video:
        if len(audio_formats) > 1:
            extension = "mkv"
        elif vcodec in {"avc1", "h264", "avc3", "hev1", "hvc1", "av01"} and acodec in {"", "mp4a", "aac"}:
            extension = "mp4"
        elif vcodec in {"vp8", "vp9", "vp09", "av01"} and acodec in {"", "opus", "vorbis"}:
            extension = "webm"
        else:
            extension = "mkv"
    elif audio_format == "mp3":
        extension = "mp3"
        aencode = "libmp3lame" if acodec != "mp3" else ""
    elif acodec in {"mp4a", "aac", "alac"}:
        extension = "m4a"
    elif acodec in {"opus", "vorbis"}:
        extension = "webm"
    elif acodec in {"mp3", "flac"}:
        extension = acodec
    else:
        extension = "mka"
    if any(encoder and encoder not in encoders() for encoder in (vencode, aencode)):
        raise MediaError("Le moteur installé ne propose pas l’encodeur nécessaire à ce profil.")
    if not can_mux(extension):
        raise MediaError("Le moteur installé ne peut pas produire ce conteneur.")
    selected = list({track["id"]: track for track in [video, *audio_formats] if track}.values())
    whole_tracks = all(
        t["size"] and (not t["video"] or t is video) and (not t["audio"] or t in audio_formats)
        for t in selected
    )
    return {
        "format": extension, "video_id": video["id"] if video else None, "audio_id": audio["id"] if audio else None,
        "video_codec": "H.264" if vencode else vcodec, "audio_codec": {"aac": "AAC", "libmp3lame": "MP3"}.get(aencode, acodec),
        "height": video and video["height"], "fps": video and video["fps"],
        "width": video and video.get("width"), "source_video_codec": vcodec, "source_audio_codec": acodec,
        "sample_rate": audio and audio.get("sample_rate"), "channels": audio and audio.get("channels"),
        "audio_rate": audio and audio.get("audio_rate"),
        "vencode": vencode, "aencode": aencode, "reencode": bool(vencode or aencode),
        "estimated_size": sum(t["size"] for t in selected) if not (vencode or aencode) and whole_tracks else None,
        "inputs": selected,
        "audio_tracks": chosen_audio, "audio_default": default_audio,
    }


def save_youtube(job, stage):
    metadata = job.payload["metadata"]
    selection = job.payload["selection"]
    stage("downloading")
    with downloader() as ydl:
        fresh = extract(ydl, job.payload["url"])
        refreshed = plan(metadata, selection, tracks(fresh))
        paths = download_tracks(job, stage, ydl, fresh, refreshed)
    if "options" in job.payload:
        from .exporting import export_stage, run_av

        options = job.payload["options"]
        keys = list(paths)
        video_map = f"{keys.index(refreshed['video_id'])}:v:0" if refreshed["video_id"] else None
        audio_maps = [f"{keys.index(track['format_id'])}:a:0" for track in refreshed["audio_tracks"]]
        current_stage = export_stage(options, metadata)
        stage(current_stage)
        output = job.folder / f"result.{options['format']}"
        return run_av(output, job, options, list(paths.values()), video_map, audio_maps,
                      lambda value: stage(current_stage, value), fresh, detailed=True, stage_callback=stage)
    current_stage = "converting" if refreshed["reencode"] else "assembling"
    stage(current_stage)
    keys = list(paths)
    flags = []
    if refreshed["video_id"]:
        flags += ["-map", f"{keys.index(refreshed['video_id'])}:v:0", "-c:v", refreshed["vencode"] or "copy"]
    if refreshed["audio_id"]:
        flags += ["-map", f"{keys.index(refreshed['audio_id'])}:a:0", "-c:a", refreshed["aencode"] or "copy"]
    if refreshed["vencode"]:
        flags += ["-preset", "veryfast", "-crf", "20", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p"]
    if refreshed["aencode"]:
        flags += ["-b:a", "192k"]
    if refreshed["format"] in {"mp4", "m4a"}:
        flags += ["-movflags", "+faststart"]
    output = job.folder / f"result.{refreshed['format']}"
    ffmpeg_output(output, paths.values(), flags, metadata.get("duration"), lambda value: stage(current_stage, value),
                  max_bytes=job.payload.get("output_limit"), detailed=True)
    return output


def playback_inputs(job, stage):
    base = job.payload["plan"]
    stage("downloading")
    with downloader() as ydl:
        fresh = extract(ydl, job.payload["url"])
        refreshed = plan(job.payload["metadata"], job.payload["selection"], tracks(fresh))
        paths = download_tracks(job, stage, ydl, fresh, refreshed)
    keys = list(paths)
    video = f"{keys.index(base['video_id'])}:v:0" if base["video_id"] else None
    audio = f"{keys.index(base['audio_id'])}:a:0" if base["audio_id"] else None
    return list(paths.values()), video, audio


def download_tracks(job, stage, ydl, fresh, refreshed):
    expected = job.payload["plan"]
    if any(expected[key] != refreshed[key] for key in ("video_id", "audio_id", "format", "vencode", "aencode")):
        raise MediaError("Les pistes ont changé sur YouTube. Relancez l’analyse pour actualiser les options.")
    if "audio_tracks" in expected and ([track["format_id"] for track in expected["audio_tracks"]]
                                       != [track["format_id"] for track in refreshed["audio_tracks"]]):
        raise MediaError("Les pistes audio ont changé sur YouTube. Relancez l’analyse.")
    formats_by_id = {item["format_id"]: item for item in fresh["formats"]}
    paths = {}
    source_bytes = 0
    limit = job.payload.get("input_limit", settings.MAX_INPUT_BYTES)
    inputs = refreshed["inputs"]
    exact_sizes = [formats_by_id[t["id"]].get("filesize") for t in inputs]
    total = sum(exact_sizes) if all(exact_sizes) else None
    if total and total > limit:
        raise MediaError("Les pistes dépassent la limite de taille autorisée.")
    if isinstance(ydl, ProtectedYoutubeDL):
        ydl.limit_transfer(limit)

    def report(event):
        downloaded = source_bytes + (event.get("downloaded_bytes") or 0)
        if downloaded > limit:
            raise MediaError("Les pistes dépassent la limite de taille autorisée.")
        quota.free_space(job.folder)
        speed = event.get("speed")
        known_speed = speed if isinstance(speed, (int, float)) and 0 < speed < 10**12 else None
        details = {"percent": min(100, downloaded * 100 // total) if total else None,
                   "bytes": downloaded, "total_bytes": total, "speed": known_speed}
        if known_speed and total and len(inputs) == 1 and 0 < downloaded < total and event.get("eta") is not None:
            details["eta"] = round((total - downloaded) / known_speed)
        stage("downloading", details)

    ydl.add_progress_hook(report)
    for index, item in enumerate(inputs):
        file_info = {**formats_by_id[item["id"]], "id": fresh["id"]}
        target = job.folder / f"track-{index}.bin"
        try:
            success, _ = ydl.dl(str(target), file_info)
        except DownloadError as exc:
            raise MediaError(friendly_error(exc)) from None
        if not success or not target.is_file():
            raise MediaError("La piste est devenue inaccessible au téléchargement.")
        source_bytes += target.stat().st_size
        if source_bytes > limit:
            raise MediaError("Les pistes dépassent la limite de taille autorisée.")
        paths[item["id"]] = target
    if getattr(job, "pk", None):
        Job.objects.filter(pk=job.pk, state=Job.RUNNING).update(input_bytes=source_bytes)
    return paths
