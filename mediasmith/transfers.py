"""Resumable imports. Only a sealed source can be claimed by the worker."""

import hashlib
import re
import shutil
import uuid
from contextlib import contextmanager, nullcontext

from django.conf import settings
from django.db import transaction
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_POST
from filelock import FileLock, Timeout

from . import batch, private_files, quota, remote, runtime, views
from .errors import MediaError
from .media import clean_name
from .models import BatchItem, Job, UploadLease

EMPTY = bytes(32).hex()
DAMAGED = "Le fichier reçu est incomplet ou altéré. Importez-le à nouveau."


def advance(chain, digest):
    return hashlib.sha256(bytes.fromhex(chain) + digest).hexdigest()


def verify(job, report):
    """Repeat the hash chain on disk, including the final, possibly short, block."""
    chain, read = EMPTY, 0
    with private_files.open_file(job.folder / "source.bin") as stream:
        while block := stream.read(job.payload["block"]):
            chain = advance(chain, hashlib.sha256(block).digest())
            read += len(block)
            report("verifying", {"percent": min(100, read * 100 // job.input_bytes),
                                 "bytes": read, "total_bytes": job.input_bytes})
    if read != job.input_bytes or chain != job.payload["chain"]:
        raise MediaError(DAMAGED)


def binding(request):
    page = request.headers.get("X-Transfer-Page", "")
    if not re.fullmatch("[a-f0-9]{32}", page):
        raise Http404
    return salted_hmac("media-transfer", f"{request.session.session_key}:{views.owner(request)}:{page}",
                       algorithm="sha256").hexdigest()


def session_job(request, identity):
    job = views.owned(request, identity)
    if not job.payload.get("chunked") or job.payload["binding"] != binding(request):
        raise Http404
    return job


@contextmanager
def locked(identity, *, grouped=False):
    # Fixed number of locks. Never hold one while reading from the network.
    try:
        batch_lock = FileLock(str(settings.JOBS / ".batch.lock"), timeout=15) if grouped else nullcontext()
        with batch_lock, FileLock(str(settings.JOBS / f".transfer-{identity.hex[:2]}.lock"), timeout=15):
            yield
    except Timeout:
        raise quota.Busy("Le stockage est occupé. Réessayez dans quelques instants.") from None


def acknowledgement(job):
    return JsonResponse({"id": str(job.pk), "offset": job.payload["offset"], "block": job.payload["block"],
                         "chain": job.payload["chain"]})


@require_POST
@views.api
def begin(request):
    remote.require_source("upload")
    runtime.require_media_ready()
    data = views.read_json(request)
    size, name, token = data.get("size"), data.get("name"), data.get("token")
    if type(size) is not int or size <= 0 or not isinstance(name, str) or not name or len(name) > 1024:
        raise MediaError("Choisissez un fichier non vide.")
    if size > settings.MAX_INPUT_BYTES:
        return JsonResponse({"error": "Le fichier dépasse la limite de taille autorisée."}, status=413)
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
        raise MediaError("Identifiant de transfert invalide.")
    page = batch.batch_page(request)
    if page and page != request.headers.get("X-Transfer-Page"):
        raise Http404
    owner, key = views.owner(request), binding(request)
    identity = uuid.UUID(salted_hmac("media-transfer-id", key + token, algorithm="sha256").hexdigest()[:32])
    relative = batch.normal_path(data.get("relative_path")) if page else ""
    payload = {"name": clean_name(name), "chunked": True, "binding": key, "block": settings.UPLOAD_CHUNK_BYTES,
               "batch": bool(page), "batch_page": page, "relative_path": relative, "offset": 0, "chain": EMPTY}
    with locked(identity, grouped=bool(page)), quota.admission_lock():
        if Job.objects.filter(pk=identity).exists():
            job = session_job(request, identity)
            if job.input_bytes != size or job.payload["name"] != payload["name"] or job.state != Job.STAGING:
                raise MediaError("Ce transfert est déjà terminé ou ne correspond plus au fichier.")
            return acknowledgement(job)
        quota.upload_slot(owner)
        if page:
            batch.require_room(request, batch.items(request).count())
            pending = UploadLease.objects.filter(owner=owner, page=page).values_list("size", flat=True)
            if size + sum(pending) > quota.batch_remaining(owner, page, ())[0]:
                raise MediaError("Ce fichier ferait dépasser la limite de taille du lot.")
        job = Job(id=identity, owner=owner, kind="inspect", state=Job.STAGING, stage="uploading", payload=payload)
        quota.reserve_job(job, size)
        job.folder.mkdir(mode=0o700)
        try:
            (job.folder / "source.bin").touch(mode=0o600, exist_ok=False)
            job.save(force_insert=True)
        except Exception:
            shutil.rmtree(job.folder, ignore_errors=True)
            raise
    return acknowledgement(job)


@require_POST
@views.api
def chunk(request, identity):
    remote.require_source("upload")
    job = session_job(request, identity)
    start = request.headers.get("X-Offset", "")
    length = request.META.get("CONTENT_LENGTH", "")
    if (job.state != Job.STAGING or request.content_type != "application/octet-stream"
            or not re.fullmatch("[0-9]{1,18}", start) or not length.isdecimal()):
        raise MediaError("Position ou taille du morceau invalide.")
    offset, size = int(start), min(job.payload["block"], job.input_bytes - int(start))
    if size <= 0 or length != str(size) or job.input_bytes > settings.MAX_INPUT_BYTES:
        raise MediaError("Position ou taille du morceau invalide.")
    data = request.read(size)
    digest = hashlib.sha256(data).digest()
    if len(data) != size or digest.hex() != request.headers.get("X-Checksum"):
        return JsonResponse({"error": DAMAGED}, status=422)
    with locked(identity):
        job = session_job(request, identity)
        payload = job.payload
        if job.state != Job.STAGING:
            raise Http404
        if payload["offset"] == offset + size and payload.get("last") == digest.hex():
            return acknowledgement(job)  # Lost response, same block. Never append it twice.
        if payload["offset"] != offset:
            raise MediaError("Position ou taille du morceau invalide.")
        quota.free_space(job.folder, size)
        try:
            with private_files.open_file(job.folder / "source.bin", writable=True) as stream:
                if stream.seek(0, 2) < offset:
                    raise MediaError(DAMAGED)
                stream.seek(offset)
                stream.write(data)
                stream.truncate()
        except OSError:
            raise MediaError(quota.SPACE_ERROR) from None
        payload.update(offset=offset + size, chain=advance(payload["chain"], digest), last=digest.hex())
        if not Job.objects.filter(pk=identity, state=Job.STAGING).update(payload=payload, updated=timezone.now()):
            raise Http404
        return acknowledgement(job)


def finish(request, *, grouped):
    data = views.read_json(request)
    try:
        identity = uuid.UUID(str(data.get("transfer")))
    except ValueError:
        raise Http404 from None
    with locked(identity, grouped=grouped), quota.admission_lock():
        job = session_job(request, identity)
        payload = job.payload
        if grouped != payload["batch"] or payload["batch_page"] != batch.batch_page(request):
            raise Http404
        if data.get("chain") != payload["chain"] or payload["offset"] != job.input_bytes:
            raise MediaError(DAMAGED)
        if job.state == Job.STAGING:
            if private_files.size(job.folder / "source.bin") != job.input_bytes or job.input_bytes > settings.MAX_INPUT_BYTES:
                raise MediaError(DAMAGED)
            with transaction.atomic():
                if not Job.objects.filter(pk=identity, state=Job.STAGING).update(
                        state=Job.QUEUED, stage=Job.QUEUED, updated=timezone.now()):
                    raise Http404
                job.state = job.stage = Job.QUEUED
                if grouped:
                    item = BatchItem.objects.create(owner=job.owner, page=payload["batch_page"], name=payload["name"],
                                                    relative_path=payload["relative_path"], source_kind="file", source_job=job)
                    # Sort by admission, not by which of the parallel transfers finished first.
                    BatchItem.objects.filter(pk=item.pk).update(created=job.created)
    if grouped:
        entry = batch.items(request).filter(source_job=job).first()
        if not entry:
            raise Http404
        return JsonResponse({"item": batch.item_data(entry)}, status=202)
    return JsonResponse(views.job_data(job), status=202)


@require_POST
@views.api
def cancel(request, identity):
    with locked(identity):
        job = session_job(request, identity)
        if job.state != Job.STAGING:
            if "abandon" in request.GET:
                return JsonResponse({"state": job.state})
            from .jobs import request_cancellation
            return JsonResponse(views.job_data(request_cancellation(job)))
        try:
            shutil.rmtree(job.folder)
        except OSError:
            raise MediaError("Nettoyage différé. Le transfert expirera sur le serveur.") from None
        job.delete()
        return JsonResponse({"state": Job.CANCELLED})
