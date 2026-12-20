import os
import signal
import subprocess
import sys
import time
import uuid
from contextlib import suppress

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from filelock import FileLock, Timeout

from mediasmith.jobs import expire, fail, finish_cancellation, work_limit_exceeded
from mediasmith import quota, runtime
from mediasmith.errors import MediaError
from mediasmith.models import Job


def kill_process_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=10)
        if process.poll() is None:
            process.kill()
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def process_exited(process):
    if os.name == "posix":
        # Keep the group leader's PID reserved until kill_process_tree has cleaned up.
        return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    return process.poll() is not None


def settle(job, error):
    if not fail(job, error):
        finish_cancellation(job)


class Command(BaseCommand):
    help = "Traite la file d’attente MediaSmith et purge les résultats expirés."

    def handle(self, *args, **options):
        self.stop = False
        if getattr(settings, "PORTABLE", False):
            from threading import Thread
            Thread(target=self.watch_launcher, daemon=True).start()
        signal.signal(signal.SIGTERM, self.stop_worker)
        signal.signal(signal.SIGINT, self.stop_worker)
        try:
            with FileLock(str(settings.JOBS / ".worker.lock"), timeout=0):
                if not settings.PRODUCTION:
                    return self.run_worker()
                boot = runtime.boot_id()
                if not boot:
                    raise CommandError("Identifiant de démarrage Linux indisponible. Traitements bloqués.")
                instance = uuid.uuid4().hex
                os.environ["_MEDIASMITH_WORKER_INSTANCE"] = instance
                runtime.publish_worker(instance, boot)
                try:
                    call_command("check_media_engines", media_only=True, stdout=self.stdout)
                    youtube_ready = False
                    if settings.ALLOW_YOUTUBE:
                        try:
                            call_command("check_media_engines", deno_only=True, stdout=self.stdout)
                            youtube_ready = True
                        except CommandError:
                            self.stderr.write(runtime.YOUTUBE_MESSAGE)
                    self.run_worker(instance, boot, youtube_ready)
                finally:
                    runtime.publish_worker(instance, boot)
                    os.environ.pop("_MEDIASMITH_WORKER_INSTANCE", None)
        except Timeout:
            raise CommandError("Un worker MediaSmith utilise déjà ce dossier de données.") from None

    def watch_launcher(self):
        sys.stdin.buffer.readline()
        self.stop_worker()

    def stop_worker(self, *_):
        self.stop = True

    def run_worker(self, instance=None, boot=None, youtube_ready=False):
        for job in Job.objects.filter(state__in=(Job.RUNNING, Job.CANCELLING)).iterator():
            settle(job, "Le service a été interrompu pendant le traitement. Relancez la tâche.")
        active = {}
        next_cleanup = 0
        next_report = 0
        last_cleanup = None
        self.stdout.write(f"MediaSmith · worker actif ({settings.WORKER_CONCURRENCY} traitement(s))")
        if getattr(settings, "PORTABLE", False):
            self.stdout.write("PORTABLE_READY")
            self.stdout.flush()
        try:
            while not self.stop:
                now = time.monotonic()
                remote_enabled = not instance or runtime.egress_approved(instance, boot)
                try:
                    quota.free_space(settings.JOBS)
                    disk_low = False
                except MediaError:
                    disk_low = True
                for key, (job, process, deadline) in list(active.items()):
                    if process_exited(process):
                        if os.name == "posix":
                            kill_process_tree(process)
                        settle(job, "Le moteur s’est arrêté avant la fin du traitement.")
                        active.pop(key)
                    elif Job.objects.filter(pk=key, state=Job.CANCELLING).exists():
                        kill_process_tree(process)
                        finish_cancellation(job)
                        active.pop(key)
                    elif not remote_enabled and (job.payload.get("url") or job.payload.get("caption_url")):
                        kill_process_tree(process)
                        settle(job, runtime.EGRESS_MESSAGE)
                        active.pop(key)
                    elif disk_low or now >= deadline or work_limit_exceeded(job):
                        kill_process_tree(process)
                        message = (quota.SPACE_ERROR if disk_low else "Le traitement a dépassé le temps autorisé." if now >= deadline
                                   else "Le traitement a dépassé la limite de taille autorisée.")
                        settle(job, message)
                        active.pop(key)
                if now >= next_cleanup:
                    for job in Job.objects.filter(state=Job.CANCELLING).exclude(pk__in=active):
                        finish_cancellation(job)
                    expire()
                    last_cleanup = time.time()
                    next_cleanup = now + min(60, settings.RETENTION_SECONDS)
                if instance and now >= next_report:
                    runtime.publish_worker(instance, boot, ready=True, cleanup=last_cleanup, youtube=youtube_ready)
                    next_report = now + 5
                slots = 0 if disk_low else settings.WORKER_CONCURRENCY - len(active)
                queued = Job.objects.filter(state=Job.QUEUED).order_by("created")[:slots]
                for job in queued:
                    if not remote_enabled and (job.payload.get("url") or job.payload.get("caption_url")):
                        settle(job, runtime.EGRESS_MESSAGE)
                        continue
                    claimed = Job.objects.filter(pk=job.pk, state=Job.QUEUED).update(
                        state=Job.RUNNING, updated=timezone.now(),
                    )
                    if not claimed:
                        continue
                    process = subprocess.Popen(
                        [sys.executable, str(settings.BASE / "manage.py"), "process_media", str(job.pk), "--parent", str(os.getpid())],
                        start_new_session=os.name != "nt",
                    )
                    active[job.pk] = (job, process, time.monotonic() + settings.JOB_TIMEOUT_SECONDS)
                time.sleep(0.35)
        finally:
            for job, process, _ in active.values():
                if os.name == "posix" or process.poll() is None:
                    kill_process_tree(process)
                settle(job, "Le service a été interrompu pendant le traitement. Relancez la tâche.")
