import os
import shutil
import stat
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from filelock import FileLock, Timeout

from .errors import MediaError
from .models import BatchItem, Job, UploadLease

SPACE_ERROR = "L’espace de stockage disponible est insuffisant. Réessayez après le nettoyage des fichiers."


@contextmanager
def admission_lock():
    try:
        with FileLock(str(settings.JOBS / ".quota.lock"), timeout=15):
            yield
    except Timeout:
        raise MediaError("Le stockage est occupé. Réessayez dans quelques instants.") from None


def workspace_size(path):
    total = 0
    for root, directories, names in os.walk(path):
        directories[:] = [name for name in directories if not (Path(root) / name).is_junction()]
        for name in names:
            total += regular_file_size(Path(root) / name)
    return total


def regular_file_size(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def free_space(path, additional=0):
    remaining = shutil.disk_usage(path).free - settings.MIN_FREE_BYTES - additional
    if remaining < 0:
        raise MediaError(SPACE_ERROR)
    return remaining


def check_storage(additional, path):
    reservations = {identity.hex: size for identity, size in Job.objects.filter(reserved_bytes__gt=0, state__in=Job.ACTIVE)
                    .values_list("id", "reserved_bytes")}
    total = job_pending = upload_pending = 0
    if settings.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
        name = str(settings.DATABASES["default"]["NAME"])
        total += sum(regular_file_size(Path(name + suffix)) for suffix in ("", "-wal", "-shm"))
    for folder in settings.JOBS.iterdir():
        if folder.is_dir() and not folder.is_symlink() and not folder.is_junction():
            actual = workspace_size(folder)
            reserved = reservations.pop(folder.name, 0)
            total += max(actual, reserved)
            job_pending += max(0, reserved - actual)
    unstarted = sum(reservations.values())
    total += unstarted
    job_pending += unstarted
    leases = UploadLease.objects.all()
    reserved_uploads = {filename: size for filename, size in leases.values_list("filename", "size") if filename}
    upload_dir = Path(settings.FILE_UPLOAD_TEMP_DIR)
    for uploaded in upload_dir.glob("*.upload*"):
        actual = regular_file_size(uploaded)
        reserved = reserved_uploads.pop(uploaded.name, 0)
        total += max(actual, reserved)
        upload_pending += max(0, reserved - actual)
    unopened = sum(reserved_uploads.values()) + sum(leases.filter(filename="").values_list("size", flat=True))
    total += unopened
    upload_pending += unopened
    if total + additional > settings.MAX_STORAGE_BYTES:
        raise MediaError(SPACE_ERROR)
    device = path.stat().st_dev
    if settings.JOBS.stat().st_dev == device:
        additional += job_pending
    if upload_dir.stat().st_dev == device:
        additional += upload_pending
    remaining = free_space(path, additional)
    return min(settings.MAX_STORAGE_BYTES - total, remaining)


class Busy(MediaError):
    """Retry after another transfer or job releases its reservation."""


def transfers(owner=None):
    pending = Job.objects.filter(state=Job.STAGING, payload__chunked=True)
    return pending if owner is None else pending.filter(owner=owner)


def upload_slot(owner):
    if UploadLease.objects.count() + transfers().count() >= settings.MAX_UPLOADS_TOTAL:
        raise Busy("Le serveur traite déjà trop d’envois. Réessayez dans quelques instants.")
    if UploadLease.objects.filter(owner=owner).count() + transfers(owner).count() >= settings.MAX_UPLOADS_PER_USER:
        raise Busy("Trop d’envois simultanés. Attendez la fin d’un envoi.")


def reserve_upload(size, owner, page=None):
    with admission_lock():
        upload_slot(owner)
        leases = UploadLease.objects.filter(owner=owner)
        if page is not None:
            incoming, _ = batch_remaining(owner, page, ())
            reserved = sum(leases.filter(page=page).values_list("size", flat=True))
            size = min(size, incoming - reserved)
        if size <= 0:
            raise MediaError("Le lot a atteint sa limite de taille pour les sources.")
        check_storage(size, Path(settings.FILE_UPLOAD_TEMP_DIR))
        return UploadLease.objects.create(size=size, owner=owner, page="standalone" if page is None else page,
                                          expires=timezone.now() + timedelta(seconds=settings.MAX_UPLOAD_SECONDS))


def check_queue(owner):
    active = Job.objects.filter(state__in=Job.ACTIVE)
    if active.filter(owner=owner).count() >= settings.MAX_QUEUE_PER_SESSION:
        raise Busy("Votre file de traitements est pleine. Attendez la fin d’une tâche.")
    if active.count() >= settings.MAX_QUEUE_TOTAL:
        raise Busy("La file du serveur est pleine. Réessayez dans quelques instants.")


def batch_remaining(owner, page, replacing):
    remaining_input = remaining_output = settings.MAX_BATCH_BYTES
    if page is None:
        return remaining_input, remaining_output
    pending = transfers(owner).filter(payload__batch=True, payload__batch_page=page)
    remaining_input -= sum(pending.values_list("input_bytes", flat=True))
    for item in BatchItem.objects.filter(owner=owner, page=page).select_related("source_job", "export_job"):
        source, export = item.source_job, item.export_job
        if source and source.pk not in replacing and (source.state in (*Job.ACTIVE, Job.READY) or item.source_kind == "file"):
            remaining_input -= max(source.input_bytes, source.info.get("size") or 0)
        if export and export.pk not in replacing:
            if export.state in Job.ACTIVE:
                remaining_input -= export.input_bytes
                remaining_output -= export.payload.get("output_limit", 0)
            elif export.state == Job.DONE:
                remaining_input -= export.input_bytes
                remaining_output -= result_bytes(export.result)
    return remaining_input, remaining_output


def result_bytes(result):
    return (result.get("size") or 0) + sum(item.get("size", 0) for item in result.get("attachments", []))


def reserve_job(job, source_size, replacing=()):
    check_queue(job.owner)
    incoming, outgoing = batch_remaining(job.owner, job.payload.get("batch_page"), replacing) if job.payload.get("batch") else (settings.MAX_INPUT_BYTES, settings.MAX_OUTPUT_BYTES)
    downloads = job.kind == "download" or job.kind in ("playback", "preview") and bool(job.payload.get("url"))
    remote_source = job.kind == "inspect" and bool(job.payload.get("url"))
    if downloads or remote_source:
        limit = min(settings.MAX_INPUT_BYTES, incoming)
        if limit <= 0:
            if Job.objects.filter(owner=job.owner, state__in=Job.ACTIVE, kind__in=("inspect", "download"),
                                  payload__batch_page=job.payload.get("batch_page"), payload__url__isnull=False).exists():
                raise Busy("En attente de la libération du budget du lot.")
            raise MediaError("Le lot a atteint sa limite de taille pour les sources.")
        job.payload["input_limit"] = limit
        job.input_bytes = limit if job.payload.get("batch") else 0
        source_size = limit
    elif job.kind in ("inspect", "cover"):
        if source_size > incoming:
            raise MediaError("Ce fichier ferait dépasser la limite de taille du lot.")
        job.input_bytes = source_size

    output = 0
    if job.kind in ("convert", "download", "playback", "preview", "cover", "caption"):
        output = min(settings.MAX_OUTPUT_BYTES, outgoing)
        if output <= 0:
            if Job.objects.filter(owner=job.owner, state__in=Job.ACTIVE, kind__in=("convert", "download"),
                                  payload__batch_page=job.payload.get("batch_page")).exists():
                raise Busy("En attente de la libération du budget du lot.")
            raise MediaError("Le lot a atteint sa limite de taille pour les résultats.")
        job.payload["output_limit"] = output
    elif job.kind == "archive":
        output = job.payload["total_bytes"] + 4096 * len(job.payload["members"]) + 4096
        job.payload["output_limit"] = output
    if getattr(settings, "PORTABLE", False) and (output or remote_source):
        # The desktop has a second destination (possibly a different volume).
        available = check_storage(0, settings.JOBS) - settings.MAX_AUX_BYTES
        source_size, output = settings.PORTABLE_BUDGET(job, source_size, output, available)
    job.reserved_bytes = source_size + output + settings.MAX_AUX_BYTES
    check_storage(job.reserved_bytes, settings.JOBS)


def expired_uploads(cutoff):
    folder = Path(settings.FILE_UPLOAD_TEMP_DIR)
    for lease in UploadLease.objects.filter(expires__lte=cutoff):
        if lease.filename:
            try:
                (folder / lease.filename).unlink(missing_ok=True)
            except OSError:
                continue
        lease.delete()
