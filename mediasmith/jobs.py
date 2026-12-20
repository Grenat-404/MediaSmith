import logging
import re
import shutil
import time
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.sessions.models import Session
from django.utils import timezone

from . import exporting, media, metadata, previews, private_files, quota, remote, subtitles, youtube
from .errors import MediaError
from .models import Job, LoginAttempt

logger = logging.getLogger(__name__)


def set_job(job, **fields):
    if fields.get("state") in (Job.READY, Job.DONE, Job.ERROR):
        fields["reserved_bytes"] = 0
        fields["metrics"] = {}
    return Job.objects.filter(pk=job.pk, state__in=(Job.QUEUED, Job.RUNNING)).update(updated=timezone.now(), **fields)


def clear_job(job, keep=()):
    if job.folder.is_symlink() or job.folder.is_junction():
        return
    if job.folder.is_dir():
        for path in job.folder.iterdir():
            if path.name in keep and path.is_file() and not path.is_symlink():
                continue
            if path.is_junction():
                path.rmdir()
            elif path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)


def local_source(job):
    return job.kind == "inspect" and not job.payload.get("url")


def request_cancellation(job):
    if job is None:
        raise MediaError("Cette tâche n’est plus disponible.")
    current = Job.objects.filter(pk=job.pk)
    # Change queued jobs out of the runnable state before touching their files. If
    # the worker claims one first, it owns the process and cleans up after stopping it.
    if current.filter(state=Job.QUEUED).update(state=Job.CANCELLING, stage=Job.CANCELLING,
                                               updated=timezone.now(), progress=None):
        finish_cancellation(job)
    else:
        current.filter(state=Job.RUNNING).update(state=Job.CANCELLING, stage=Job.CANCELLING,
                                                  updated=timezone.now(), progress=None)
    job.refresh_from_db()
    return job


def finish_cancellation(job):
    pending = Job.objects.filter(pk=job.pk, state=Job.CANCELLING)
    if pending.exists():
        try:
            clear_job(job, keep=("source.bin",) if local_source(job) else ())
        except OSError:
            logger.warning("Nettoyage à réessayer après l’annulation de %s", job.pk, exc_info=True)
            return
        pending.update(state=Job.CANCELLED, stage=Job.CANCELLED, updated=timezone.now(), reserved_bytes=0)


def fail(job, error):
    last_stage = Job.objects.filter(pk=job.pk, state__in=(Job.QUEUED, Job.RUNNING)).values_list("stage", flat=True).first()
    if last_stage is None:
        return False
    diagnostic = {"stage": last_stage}
    if settings.PRODUCTION or getattr(settings, "PORTABLE", False):
        logger.info("Moteur en échec pour la tâche %s, étape %s", job.pk, last_stage)
    else:
        try:
            with private_files.open_file(job.folder / "engine.log") as stream:
                stream.seek(max(0, stream.seek(0, 2) - 1600))
                diagnostic["engine"] = stream.read().decode("utf-8", errors="replace").strip()
        except OSError:
            pass
    if not set_job(job, state=Job.ERROR, stage=Job.ERROR, error=error, progress=None,
                   payload={**job.payload, "diagnostic": diagnostic}):
        return False
    keep = ("source.bin",) if local_source(job) and job.payload.get("batch") else ()
    clear_job(job, keep=keep)
    return True


class Reporter:
    def __init__(self, job):
        self.job = job
        self.last = (None, None, {})
        self.at = 0
        self.started = self.stage_start = time.monotonic()
        self.eta = None
        self.attempt = None

    def __call__(self, stage, progress=None):
        if self.last[0] != stage:
            self.attempt = None
        metrics = progress.copy() if isinstance(progress, dict) else {}
        percent = metrics.pop("percent", None) if isinstance(progress, dict) else progress
        new_attempt = "attempt" in metrics
        if new_attempt:
            self.attempt = metrics["attempt"]
        if self.attempt:
            metrics["attempt"] = self.attempt
        now = time.monotonic()
        if self.last == (stage, percent, metrics) or (not new_attempt and percent != 100
                and self.last[0] == stage and now - self.at < 0.4):
            return
        if self.last[0] != stage or new_attempt:
            self.stage_start, self.eta = now, None
        self.at = now
        self.last = (stage, percent, metrics.copy())
        metrics["wall"] = round(now - self.started, 2)
        eta = metrics.pop("eta", None)
        if metrics.get("factor") and metrics.get("duration") and metrics.get("elapsed"):
            eta = (metrics["duration"] - metrics["elapsed"]) / metrics["factor"]
        elif metrics.get("speed") and metrics.get("total_bytes"):
            eta = (metrics["total_bytes"] - metrics.get("bytes", 0)) / metrics["speed"]
        elif metrics.get("bytes") and metrics.get("total_bytes") and now - self.stage_start >= 1.5:
            metrics["speed"] = metrics["bytes"] / (now - self.stage_start)
            eta = (metrics["total_bytes"] - metrics["bytes"]) / metrics["speed"]
        if eta and eta > 0 and now - self.stage_start >= 1.5 and percent != 100:
            self.eta = eta if self.eta is None else 0.65 * self.eta + 0.35 * eta
            metrics["eta"] = round(self.eta)
        set_job(self.job, stage=stage, progress=percent, metrics=metrics)


def process_job(job):
    report = Reporter(job)
    path = job.folder / "source.bin"
    try:
        if job.folder.is_symlink() or job.folder.is_junction() or not job.folder.is_dir():
            raise MediaError("L’espace privé de cette tâche est indisponible.")
        for key, target in (("source_reference", path), ("cover_reference", job.folder / "cover.jpg")):
            reference = job.payload.get(key)
            if reference:
                report("preparing")
                folder, name = reference
                if not re.fullmatch(r"[a-f0-9]{32}", folder) or not Job.objects.filter(pk=folder, owner=job.owner).exists():
                    raise MediaError("La source appartient à une autre session ou a expiré.")
                try:
                    private_files.copy(settings.JOBS / folder / name, target)
                except FileNotFoundError:
                    raise MediaError("La source de ce traitement a expiré. Importez-la à nouveau.") from None
        if job.kind == "youtube":
            report("analysing")
            info = youtube.analyse(job.payload["url"])
            report("thumbnail")
            youtube.save_thumbnail(info, job.folder)
            set_job(job, state=Job.READY, stage=Job.READY, info=info, progress=None)
            return
        if job.kind == "inspect":
            name = job.payload.get("name")
            if job.payload.get("url"):
                remote.require_source("url")
                report("downloading")
                name = remote.fetch(job.payload["url"], path, lambda p: report("downloading", p),
                                    limit=job.payload.get("input_limit"), detailed=True)
            if job.payload.get("chunked"):
                from .transfers import verify
                verify(job, report)
            report("analysing")
            info = media.inspect_media(path, name, job.folder, report)
            set_job(job, state=Job.READY, stage=Job.READY, info=info, progress=None, input_bytes=path.stat().st_size)
            return
        if job.kind == "archive":
            from .batch import write_archive

            result = write_archive(job, report)
        elif job.kind == "cover":
            report("converting")
            output = job.folder / "result.jpg"
            metadata.prepare_cover_file(path, output)
            result = {**media.result_info(output, "Pochette"), "asset": job.pk.hex}
        elif job.kind == "caption":
            caption_url = job.payload.get("caption_url")
            if "caption_url" in job.payload:
                report("downloading")
                text = subtitles.preview_youtube_url(caption_url)
            else:
                report("converting")
                text = subtitles.preview_vtt(job.payload["track"], source=path, work=job.folder)
            output = job.folder / "result.vtt"
            output.write_text(text, encoding="utf-8")
            result = media.result_info(output, "Sous-titres")
        elif job.kind == "playback":
            result = render_playback(job, report, path)
        elif job.kind == "download" or job.kind == "preview" and job.payload.get("url"):
            output = youtube.save_youtube(job, report)
            result = output if isinstance(output, dict) else media.result_info(output, job.info["title"])
        else:
            options = job.payload["options"]
            stage = exporting.export_stage(options, job.info)
            report(stage)
            output = job.folder / f"result.{options['format']}"
            if "video_encoder" not in options:
                # Jobs queued by an earlier release retain their original export settings.
                if job.info["type"] == "image":
                    media.convert_image(path, output, options)
                else:
                    media.convert_av(path, output, job.info, options, lambda p: report("converting", p))
                result = media.result_info(output, job.info["title"])
            elif job.info["type"] == "image":
                result = exporting.run_image(path, output, job, options)
            else:
                video_map = f"0:{job.info['video_index']}" if options["format"] in media.VIDEO_FORMATS else None
                audio_map = [f"0:{track['index']}" if track.get("index") is not None else "0:a:0"
                             for track in options["audio_selected"]] if "audio_selected" in options else (
                                 "0:a:0" if job.info.get("audio") else None)
                result = exporting.run_av(output, job, options, [path], video_map, audio_map, lambda p: report(stage, p),
                                          detailed=True, stage_callback=report)
        report("finalizing")
        if job.payload.get("output_name"):
            result["name"] = job.payload["output_name"]
        keep = [result["file"], *(item["file"] for item in result.get("attachments", []))]
        if job.kind == "preview":
            options = job.payload["options"]
            original = Path(result["name"])
            tag = f"piste {job.payload['listen_number']}" if job.payload.get("listen_number") else "aperçu"
            result["name"] = f"{original.stem} - {tag}{original.suffix}"
            if job.info["type"] == "image":
                paths = (path, job.folder / result["file"], job.folder)
                result.update(media.image_operation("comparison", job.folder, paths)
                              if settings.PRODUCTION else previews.comparison(*paths))
                keep += ["before.png", "after.png"]
            else:
                result.update(video=options["has_video"], start=options["trim"][0], duration=options["duration"],
                              reencoded=options["preview_reencoded"])
        if not result["size"] or quota.result_bytes(result) > job.payload.get("output_limit", settings.MAX_OUTPUT_BYTES):
            raise MediaError("Le résultat est vide ou dépasse la limite de taille autorisée.")
        clear_job(job, keep=keep)
        set_job(job, state=Job.DONE, stage=Job.DONE, result=result, progress=None)
    except MediaError as exc:
        fail(job, str(exc))
    except Exception:
        logger.exception("Échec du traitement %s", job.pk)
        fail(job, "Le moteur n’a pas pu traiter ce média. Vérifiez le fichier et réessayez.")


def render_playback(job, report, path):
    if job.payload.get("url"):
        paths, video, audio = youtube.playback_inputs(job, report)
    else:
        paths = [path]
        video = f"0:{job.info['video_index']}" if job.info.get("type") == "video" else None
        audio = "0:a:0" if job.info.get("audio") else None
    flags = []
    if video:
        flags += ["-map", video, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                  "-vf", "scale=-2:min(360\\,trunc(ih/2)*2)", "-pix_fmt", "yuv420p"]
    if audio:
        flags += ["-map", audio, "-c:a", "aac", "-b:a", "96k"]
    output = job.folder / ("result.mp4" if video else "result.m4a")
    report("converting")
    media.ffmpeg_output(output, paths, [*flags, "-movflags", "+faststart"], job.info.get("duration"),
                        lambda p: report("converting", p), max_bytes=job.payload.get("output_limit"), detailed=True)
    return media.result_info(output, job.info["title"])


def work_limit_exceeded(job):
    if job.folder.is_symlink() or job.folder.is_junction():
        return True
    if not job.folder.is_dir():
        return False
    inputs = 0
    output_limit = job.payload.get("output_limit", settings.MAX_OUTPUT_BYTES)
    for path in job.folder.iterdir():
        size = quota.regular_file_size(path)
        if path.name == "source.bin" or (path.name.startswith("track-") and path.name.endswith((".bin", ".bin.part"))):
            inputs += size
        if path.name.startswith("result.") and size > output_limit:
            return True
    return (inputs > job.payload.get("input_limit", settings.MAX_INPUT_BYTES)
            or bool(job.reserved_bytes and quota.workspace_size(job.folder) > job.reserved_bytes))


def expire():
    now = time.time()
    cutoff = timezone.now() - timedelta(seconds=settings.RETENTION_SECONDS)
    Job.objects.filter(state=Job.STAGING, updated__lt=timezone.now() - timedelta(seconds=settings.MAX_UPLOAD_SECONDS)).update(
        state=Job.ERROR, stage=Job.ERROR, error="L’envoi du média a été interrompu.", updated=cutoff, reserved_bytes=0)
    expired = Job.objects.filter(state__in=[Job.READY, Job.DONE, Job.ERROR, Job.CANCELLED], updated__lte=cutoff)
    for job in expired[:1000]:
        folder = job.folder
        job.delete()
        shutil.rmtree(folder, ignore_errors=True)
    from .models import BatchItem

    BatchItem.objects.filter(source_job__isnull=True, export_job__isnull=True, updated__lt=cutoff).delete()
    LoginAttempt.objects.filter(expires__lte=timezone.now()).delete()
    Session.objects.filter(expire_date__lte=timezone.now()).delete()
    quota.expired_uploads(timezone.now())
    for path in settings.JOBS.iterdir():
        if (path.is_dir() and not path.is_symlink() and not path.is_junction() and re.fullmatch(r"[a-f0-9]{32}", path.name)
                and now - path.lstat().st_mtime > max(settings.RETENTION_SECONDS, settings.JOB_TIMEOUT_SECONDS)
                and not Job.objects.filter(pk=path.name).exists()):
            shutil.rmtree(path, ignore_errors=True)
    for path in settings.UPLOAD_TEMP.glob("*.upload*"):
        try:
            if now - path.lstat().st_mtime > settings.RETENTION_SECONDS + settings.JOB_TIMEOUT_SECONDS:
                path.unlink()
        except (FileNotFoundError, PermissionError):
            continue
