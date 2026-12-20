import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import uuid
from functools import wraps

from django.conf import settings
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import SuspiciousOperation
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import exporting, jobs, media, metadata, previews, private_files, quota, remote, runtime, subtitles, youtube
from .errors import MediaError
from .models import Job


def script_revision():
    # Production static assets already have filenames hashed by WhiteNoise.
    if not settings.DEBUG:
        return ""
    folder = settings.BASE / "mediasmith" / "static" / "mediasmith"
    digest = hashlib.sha256()
    for name in ("i18n.js", "transfers.js", "scope.js", "export.js", "output.js", "preview.js", "app.js", "batch.js"):
        digest.update((folder / name).read_bytes())
    return digest.hexdigest()[:16]


def api(action):
    @wraps(action)
    def wrapped(request, *args, **kwargs):
        try:
            return action(request, *args, **kwargs)
        except quota.Busy as exc:
            if not request.path.startswith("/api/transfers/"):
                return JsonResponse({"error": str(exc)}, status=400)
            return JsonResponse({"error": str(exc)}, status=429, headers={"Retry-After": "2"})
        except MediaError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except SuspiciousOperation:
            return JsonResponse({"error": "La requête est invalide ou trop volumineuse."}, status=413)
        except (Http404, FileNotFoundError):
            return JsonResponse({"error": "Cette tâche a expiré ou appartient à une autre session."}, status=404)
    return never_cache(wrapped)


def read_json(request):
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise ValueError
        return body
    except (ValueError, UnicodeError):
        raise MediaError("La requête est illisible.") from None


def value_url(body):
    value = body.get("url")
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        raise MediaError("Saisissez une URL valide.")
    return value.strip()


def owner(request):
    if request.user.is_authenticated:
        return f"account:{request.user.pk}"
    if "owner" not in request.session:
        request.session["owner"] = secrets.token_urlsafe(24)
    return request.session["owner"]


def owned(request, identity):
    try:
        return Job.objects.get(pk=identity, owner=owner(request))
    except Job.DoesNotExist:
        raise Http404 from None


def public_diagnostic(job):
    diagnostic = job.payload.get("diagnostic") if job else None
    if diagnostic and (settings.PRODUCTION or getattr(settings, "PORTABLE", False)):
        return {"stage": diagnostic.get("stage")}
    return diagnostic


def progress_metrics(job):
    if not job or job.state != Job.RUNNING:
        return {}
    # Use the server clock. Even a silent engine has a measured elapsed time.
    since = max(0, (timezone.now() - job.updated).total_seconds())
    data = {**job.metrics, "wall": int(job.metrics.get("wall", 0) + since)}
    if since > 5:
        for key in ("eta", "speed", "factor", "fps"):
            data.pop(key, None)
    return data


def job_data(job):
    info = {key: value for key, value in job.info.items() if not key.startswith("_")}
    if info.get("preview") and job.kind == "inspect":
        info["preview_url"] = f"/api/jobs/{job.pk}/preview/"
    info.pop("thumbnail", None)
    if job.kind == "youtube" and info.get("preview") == "youtube":
        info["thumbnail"] = f"/api/jobs/{job.pk}/preview/"
    if info.get("playback_mime") and job.kind == "inspect":
        info["playback_url"] = f"/api/jobs/{job.pk}/playback/"
    if job.state == Job.READY:
        outputs = [item["id"] for item in info.get("outputs", [])] if job.kind == "inspect" else ["mp4", "webm", "mkv", "mp3", "m4a", "mka", "flac"]
        info["tag_formats"] = {output: metadata.capabilities(output) for output in outputs}
    result = {key: value for key, value in job.result.items() if key != "file"}
    if result:
        result["url"] = f"/api/jobs/{job.pk}/{'playback' if job.kind == 'playback' else 'download'}/"
        result["attachments"] = [
            {**{k: v for k, v in item.items() if k != "file"}, "url": f"/api/jobs/{job.pk}/attachments/{index}/"}
            for index, item in enumerate(result.get("attachments", []))
        ]
        if job.kind == "preview":
            result["play_url"] = f"/api/jobs/{job.pk}/sample/result/"
            if result.get("comparison"):
                result.update(before_url=f"/api/jobs/{job.pk}/sample/before/",
                              after_url=f"/api/jobs/{job.pk}/sample/after/")
    fallback = "Lien YouTube" if job.kind in ("youtube", "download") else "Fichier source"
    title = job.payload.get("name")
    if title and job.payload.get("url"):
        title = remote.parse_url(job.payload["url"])[1]
    return {
        "id": str(job.pk), "kind": job.kind, "state": job.state, "stage": job.stage,
        "planned": job.payload.get("planned", {}),
        "progress": job.progress, "metrics": progress_metrics(job),
        "info": info, "result": result, "error": job.error,
        "diagnostic": public_diagnostic(job),
        "title": info.get("title") or title or fallback,
        "generated_title": not info.get("title") and (not title or job.kind in {"archive", "cover", "caption"}),
    }


def create_job(request, kind, payload, info=None):
    return Job(owner=owner(request), kind=kind, payload=payload, info=info or {})


def store_job(job, upload=None, source=None, cover=None, replacing=()):
    runtime.require_media_ready()
    try:
        source_size = upload.size if upload else private_files.size(source) if source else 0
    except FileNotFoundError:
        raise MediaError("Le fichier source a expiré. Importez-le à nouveau.") from None
    with quota.admission_lock():
        if job.kind == "cover" and Job.objects.filter(
            owner=job.owner, kind="cover", payload__source_id=job.payload["source_id"], state__in=(*Job.ACTIVE, Job.DONE),
        ).count() >= 16:
            raise MediaError("Cette source a atteint sa limite de pochettes. Importez-la de nouveau.")
        if job.kind == "caption":
            existing = caption_job(job.owner, job.payload["source_id"], job.payload["track"]["id"])
            if existing is not None:
                return JsonResponse(job_data(existing), status=200)
        quota.reserve_job(job, source_size, replacing)
        if source:
            job.payload["source_reference"] = (source.parent.name, source.name)
        if cover:
            job.payload["cover_reference"] = (cover.parent.name, cover.name)
        job.state = Job.STAGING
        job.save(force_insert=True)
    try:
        job.folder.mkdir(mode=0o700)
        target = job.folder / "source.bin"
        if upload:
            with target.open("xb") as stream:
                for chunk in upload.chunks(chunk_size=1024**2):
                    quota.free_space(job.folder, len(chunk))
                    stream.write(chunk)
        if not Job.objects.filter(pk=job.pk, state=Job.STAGING).update(state=Job.QUEUED, updated=timezone.now()):
            raise MediaError("La préparation a expiré. Importez de nouveau le média.")
        job.state = Job.QUEUED
    except BaseException:
        shutil.rmtree(job.folder, ignore_errors=True)
        job.delete()
        raise
    return JsonResponse(job_data(job), status=202)


@ensure_csrf_cookie
@never_cache
@require_GET
def index(request):
    if settings.REQUIRE_LOGIN and not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    owner(request)
    state = runtime.read_worker() if settings.REQUIRE_MEDIA_READY else {}
    ready = runtime.media_ready(state)
    remote_ready = runtime.egress_ready(state)
    youtube_ready = runtime.youtube_ready(state)
    message = ""
    if not ready:
        message = runtime.WORKER_MESSAGE
    elif not remote_ready and (settings.ALLOW_DIRECT_URLS or settings.ALLOW_YOUTUBE):
        message = runtime.EGRESS_MESSAGE
    elif settings.ALLOW_YOUTUBE and not youtube_ready:
        message = runtime.YOUTUBE_MESSAGE
    return render(request, "index.html", {"portable": getattr(settings, "PORTABLE", False), "max_mb": settings.MAX_INPUT_MB, "max_bytes": settings.MAX_INPUT_BYTES,
                                          "max_batch": settings.MAX_BATCH_FILES, "parallel": settings.UPLOAD_PARALLEL,
                                          "page": uuid.uuid4().hex, "script_revision": script_revision(),
                                          "allow_upload": ready and settings.ALLOW_UPLOADS,
                                          "allow_direct": ready and remote_ready and settings.ALLOW_DIRECT_URLS,
                                          "allow_youtube": ready and remote_ready and youtube_ready and settings.ALLOW_YOUTUBE,
                                          "protection_message": message})


def csrf_failure(request, reason=""):
    return JsonResponse({"error": "La session a expiré. Rechargez la page, puis réessayez."}, status=403)


@require_POST
@api
def inspect_upload(request):
    remote.require_source("upload")
    if request.content_type == "application/json":
        from .transfers import finish
        return finish(request, grouped=False)
    upload = request.FILES.get("file")
    if getattr(request, "upload_storage_error", None):
        return JsonResponse({"error": request.upload_storage_error}, status=507)
    if getattr(request, "upload_limit_exceeded", False) or (upload and upload.size > settings.MAX_INPUT_BYTES):
        return JsonResponse({"error": "Le fichier dépasse la limite de taille autorisée."}, status=413)
    if not upload or upload.size == 0:
        raise MediaError("Choisissez un fichier non vide.")
    return store_job(create_job(request, "inspect", {"name": media.clean_name(upload.name)}), upload=upload)


@require_POST
@api
def inspect_remote(request):
    remote.require_source("url")
    url = value_url(read_json(request))
    remote.parse_url(url)
    return store_job(create_job(request, "inspect", {"url": url}))


@require_POST
@api
def inspect_youtube(request):
    remote.require_source("youtube")
    url = youtube.canonical_url(value_url(read_json(request)))
    return store_job(create_job(request, "youtube", {"url": url}))


@require_GET
@api
def list_jobs(request):
    jobs = Job.objects.filter(owner=owner(request)).exclude(state=Job.STAGING).exclude(kind="playback").order_by("-created")
    if "ids" in request.GET:
        raw = request.GET["ids"].split(",")
        if len(raw) > 40:
            raise MediaError("Suivez jusqu’à 40 tâches par requête.")
        try:
            identities = [uuid.UUID(value) for value in raw if value]
        except ValueError:
            raise MediaError("Identifiant de tâche invalide.") from None
        jobs = jobs.filter(pk__in=identities)
    else:
        jobs = jobs.filter(Q(payload__batch__isnull=True) | Q(payload__batch=False))[:30]
    return JsonResponse({"jobs": [job_data(job) for job in jobs]})


@require_GET
@api
def job_status(request, identity):
    return JsonResponse(job_data(owned(request, identity)))


@require_POST
@api
def cancel_job(request, identity):
    return JsonResponse(job_data(jobs.request_cancellation(owned(request, identity))))


@require_POST
@api
def export_plan_view(request, identity):
    _, summary, _ = export_plan(owned(request, identity), read_json(request))
    return JsonResponse(summary)


def cover_asset(source, raw):
    cover = raw.get("cover")
    if not isinstance(cover, dict) or cover.get("action") != "set":
        return None
    identity = cover.get("asset")
    if not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{32}", identity):
        raise MediaError("Choisissez une image pour remplacer la pochette.")
    cover_job = Job.objects.filter(pk=identity, owner=source.owner, kind="cover", state=Job.DONE,
                                   payload__source_id=str(source.pk)).first()
    path = cover_job.folder / "result.jpg" if cover_job else source.folder / f"asset-{identity}.jpg"
    try:
        private_files.size(path)
    except FileNotFoundError:
        raise MediaError("La pochette n’est plus disponible. Importez-la à nouveau.")
    return path


def export_plan(source, raw):
    if source.state != Job.READY or source.kind not in {"inspect", "youtube"}:
        raise MediaError("Attendez la fin de l’analyse de la source.")
    base = youtube.plan(source.info, raw) if source.kind == "youtube" else None
    cover = cover_asset(source, raw)
    options, summary = exporting.make_plan(source.info, raw, base, private_files.size(cover) if cover else 0)
    return options, summary, base


@require_POST
@api
def launch(request, identity):
    return queue_export(request, owned(request, identity), read_json(request))


def queue_export(request, source, data, batch_page=None, replacing=(), output_name=None):
    options, summary, base = export_plan(source, data)
    cover = cover_asset(source, data)
    info = {key: value for key, value in source.info.items() if key not in {"preview", "outputs", "_tracks"}}
    planned = {k: summary.get(k) for k in ("format", "width", "height", "fps", "video_codec", "audio_codec", "estimated_size")}
    payload = {"options": options, "batch": batch_page is not None, "planned": planned, "output_name": output_name}
    if batch_page is not None:
        payload["batch_page"] = batch_page
    if source.kind == "inspect":
        return store_job(create_job(request, "convert", payload, info),
                         source=source.folder / "source.bin", cover=cover, replacing=replacing)
    remote.require_source("youtube")
    payload.update(youtube_payload(source, data, base))
    return store_job(create_job(request, "download", payload, info), cover=cover, replacing=replacing)


def queue_sample(request, source, raw, start, listen=None, batch_page=None):
    if batch_page is not None and Job.objects.filter(owner=source.owner, kind="preview",
            payload__preview_page=batch_page, state__in=Job.ACTIVE).exists():
        raise MediaError("Attendez la fin de l’aperçu en cours dans le lot.")
    if listen is not None:
        track = next((track for track in source.info.get("audio_tracks", []) if track["id"] == listen), None)
        if not isinstance(listen, str) or not track:
            raise MediaError("Choisissez une piste audio détectée.")
        raw = {**raw, "format": "m4a", "mode": "audio", "profile": "max", "audio_format": "original", "height": None,
               "audio_tracks": [listen], "audio_default": listen, "subtitles": None, "target_mb": None,
               "cover": {"action": "remove"},
               "tags": {}}
        trim = raw.get("trim")
        options, _, base = export_plan(source, {**raw, "trim": None})
        options["trim"] = exporting.trim_bounds(trim, source.info.get("duration"))
    else:
        options, _, base = export_plan(source, raw)
    options = previews.clip_options(source.info, options, start, listen=listen is not None)
    info = {key: value for key, value in source.info.items() if key not in {"preview", "outputs", "_tracks"}}
    payload = {"options": options, "source_id": str(source.pk)}
    if listen is not None:
        payload["listen_number"] = track.get("number")
    if batch_page is not None:
        payload["preview_page"] = batch_page
    if source.kind == "youtube":
        remote.require_source("youtube")
        payload.update(youtube_payload(source, raw, base))
    return store_job(create_job(request, "preview", payload, info),
                     source=source.folder / "source.bin" if source.kind == "inspect" else None)


@require_POST
@api
def queue_preview(request, identity):
    source = owned(request, identity)
    raw = read_json(request)
    return queue_sample(request, source, raw, exporting.timestamp(raw.get("start", "0")), raw.get("listen"))


@require_GET
@api
def sample(request, identity, version):
    job = owned(request, identity)
    if job.kind != "preview" or job.state != Job.DONE:
        raise Http404
    if version in ("before", "after") and job.result.get("comparison"):
        return serve(job.folder / f"{version}.png", f"{version}.png", attachment=False)
    if version != "result":
        raise Http404
    path = job.folder / job.result["file"]
    mime = {"m4a": "audio/mp4", "ogg": "audio/ogg", "opus": "audio/ogg",
            "webm": "video/webm" if job.result.get("video") else "audio/webm"}.get(job.result["format"].lower())
    return streaming_media(request, path, mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream")


def youtube_payload(source, data, base):
    return {
        "selection": {key: data.get(key) for key in ("mode", "profile", "audio_format", "height", "audio_tracks", "audio_default")},
        "url": source.payload["url"],
        "metadata": {"duration": source.info["duration"], "qualities": source.info["qualities"]},
        "plan": base,
    }


@require_POST
@api
def upload_cover(request, identity):
    remote.require_source("upload")
    source = owned(request, identity)
    file = request.FILES.get("file")
    if getattr(request, "upload_storage_error", None):
        return JsonResponse({"error": request.upload_storage_error}, status=507)
    if source.state != Job.READY or not file or not 0 < file.size <= 5 * exporting.MIB:
        raise MediaError("Choisissez une pochette JPEG ou PNG de 5 Mio maximum.")
    return store_job(create_job(request, "cover", {"source_id": str(identity), "name": "Pochette"}), upload=file)


@require_POST
@api
def queue_playback(request, identity):
    source = owned(request, identity)
    if source.state != Job.READY or source.info.get("type") == "image" or not source.info.get("duration"):
        raise MediaError("Un média audio ou vidéo d’une durée connue est nécessaire.")
    existing = Job.objects.filter(owner=source.owner, kind="playback", payload__source_id=str(identity),
                                  state__in=(*Job.ACTIVE, Job.DONE)).order_by("-created").first()
    if existing:
        return JsonResponse(job_data(existing))
    payload = {"source_id": str(identity)}
    info = {key: value for key, value in source.info.items() if key not in {"preview", "outputs", "_tracks"}}
    if source.kind == "youtube":
        remote.require_source("youtube")
        qualities = source.info["qualities"]
        height = max((value for value in qualities if value <= 360), default=min(qualities, default=None))
        mode = "both" if source.info["video"] and source.info["audio"] else "video" if source.info["video"] else "audio"
        selection = {"mode": mode, "profile": "mp4", "audio_format": "original", "height": height}
        payload.update(youtube_payload(source, selection, youtube.plan(source.info, selection)))
        return store_job(create_job(request, "playback", payload, info))
    return store_job(create_job(request, "playback", payload, info), source=source.folder / "source.bin")


@require_GET
@api
def playback(request, identity):
    job = owned(request, identity)
    if job.state == Job.READY and job.kind == "inspect" and job.info.get("playback_mime"):
        return streaming_media(request, job.folder / "source.bin", job.info["playback_mime"])
    if job.state == Job.DONE and job.kind == "playback":
        name = job.result["file"]
        return streaming_media(request, job.folder / name, "video/mp4" if name.endswith(".mp4") else "audio/mp4")
    raise Http404


class ByteRange:
    def __init__(self, stream, start, length):
        self.stream = stream
        self.stream.seek(start)
        self.pending = length

    def read(self, size):
        chunk = self.stream.read(min(size, self.pending))
        self.pending -= len(chunk)
        return chunk

    def close(self):
        self.stream.close()


def streaming_media(request, path, mime):
    try:
        stream = private_files.open_file(path)
    except FileNotFoundError:
        raise Http404 from None
    total = os.fstat(stream.fileno()).st_size
    header = request.headers.get("Range")
    if not header:
        response = FileResponse(stream, content_type=mime)
    else:
        match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", header)
        if not match or not any(match.groups()):
            stream.close()
            return HttpResponse(status=416, headers={"Content-Range": f"bytes */{total}"})
        first, last = match.groups()
        start = int(first) if first else max(0, total - int(last))
        end = min(total - 1, int(last)) if first and last else total - 1
        if start > end:
            stream.close()
            return HttpResponse(status=416, headers={"Content-Range": f"bytes */{total}"})

        response = FileResponse(ByteRange(stream, start, end - start + 1), status=206, content_type=mime)
        response["Content-Range"] = f"bytes {start}-{end}/{total}"
        response["Content-Length"] = end - start + 1
    response["Accept-Ranges"] = "bytes"
    return response


def caption_job(owner, source_id, track_id):
    return Job.objects.filter(owner=owner, kind="caption", payload__source_id=source_id, payload__track__id=track_id,
                              state__in=(*Job.ACTIVE, Job.DONE)).order_by("-created").first()


@require_http_methods(["GET", "POST"])
@api
def caption_preview(request, identity):
    job = owned(request, identity)
    track_id = request.GET.get("track") if request.method == "GET" else read_json(request).get("track")
    track = next((item for item in job.info.get("subtitles", []) if item["id"] == track_id), None)
    if job.state != Job.READY or not track or not track.get("supported", True):
        raise Http404
    ready = caption_job(job.owner, str(identity), track_id)
    if request.method == "GET":
        if not ready or ready.state != Job.DONE:
            raise Http404
        return serve(ready.folder / "result.vtt", "sous-titres.vtt", attachment=False, mime="text/vtt; charset=utf-8")
    if ready:
        return JsonResponse(job_data(ready))
    payload = {"source_id": str(identity), "track": track, "name": "Aperçu des sous-titres"}
    if job.kind == "youtube":
        remote.require_source("youtube")
        payload["caption_url"] = job.info.get("_caption_sources", {}).get(track_id)
    return store_job(create_job(request, "caption", payload), source=job.folder / "source.bin" if job.kind == "inspect" else None)


@require_GET
@api
def preview(request, identity):
    job = owned(request, identity)
    if job.state == Job.READY and job.kind == "youtube" and job.info.get("preview") == "youtube":
        return serve(job.folder / "thumbnail.jpg", "miniature.jpg", attachment=False)
    if job.state != Job.READY or job.kind != "inspect" or not job.info.get("preview"):
        raise Http404
    filename = {"image": "preview.png", "video": "preview.jpg", "audio": "preview.wav"}[job.info["type"]]
    return serve(job.folder / filename, filename, attachment=False)


@require_GET
@api
def download(request, identity):
    job = owned(request, identity)
    if job.state != Job.DONE:
        raise Http404
    return serve(job.folder / job.result["file"], job.result["name"], attachment=True)


@require_GET
@api
def attachment(request, identity, index):
    job = owned(request, identity)
    items = job.result.get("attachments", [])
    if job.state != Job.DONE or index >= len(items):
        raise Http404
    item = items[index]
    return serve(job.folder / item["file"], item["name"], attachment=True)


def serve(path, name, attachment, *, mime=None):
    try:
        stream = private_files.open_file(path)
    except FileNotFoundError:
        raise Http404 from None
    mime = mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(stream, content_type=mime, as_attachment=attachment, filename=name)
