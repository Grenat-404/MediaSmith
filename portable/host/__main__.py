"""Waitress supervisor. Communication is exclusively over inherited private pipes."""
import http.client
import json
import logging
import os
import queue
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

from . import storage as disk


def emit(event, **attributes):
    with writer:
        print(json.dumps({"event": event, **attributes}, ensure_ascii=True), flush=True)


writer = threading.Lock()
phase = "profile"


def configure(values, work):
    global phase
    phase = "engines"
    binary = disk.ROOT / "runtime" / "ffmpeg"
    deno = disk.ROOT / "runtime" / "deno.exe"
    python = disk.ROOT / "runtime" / "python"
    if not deno.is_file() or not (disk.APP / "static" / "staticfiles.json").is_file():
        raise FileNotFoundError
    for name in list(os.environ):
        if name.startswith(("MEDIASMITH_", "DJANGO_", "MAX_", "MS_", "PYTHON")) or name in {
                "DATABASE_URL", "SECRET_KEY", "SECRET_KEY_FILE", "TRUST_PROXY", "SECURE_COOKIES",
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "FFREPORT"}:
            os.environ.pop(name)
    os.environ.update(PATH=os.pathsep.join(map(str, (python, binary, deno.parent, os.path.join(os.environ["SystemRoot"], "System32")))),
                      TEMP=str(work), TMP=str(work), TMPDIR=str(work), DENO_DIR=str(work / "deno"),
                      DENO_NO_UPDATE_CHECK="1", DENO_NO_PROMPT="1", PYTHONDONTWRITEBYTECODE="1",
                      MS_DENO=str(deno), MS_PROFILE="portable", MS_RUN=secrets.token_hex(8),
                      MS_FS=disk.filesystem(work), DJANGO_SETTINGS_MODULE="portable_host.settings",
                      MEDIASMITH_PRODUCTION="0", MEDIASMITH_REQUIRE_LOGIN="1", DEBUG="0",
                      MEDIASMITH_DATA=str(disk.local(disk.DATA / "database")),
                      MEDIASMITH_STATIC_ROOT=str(disk.APP / "static"),
                      MEDIASMITH_JOBS=str(work / "jobs"), MEDIASMITH_UPLOAD_TEMP=str(work / "uploads"),
                      MEDIASMITH_ALLOW_DIRECT_URLS=str(int(values["direct"])),
                      MEDIASMITH_ALLOW_YOUTUBE=str(int(values["youtube"])),
                      MEDIASMITH_ALLOW_PLAINTEXT_HTTP="0", RETENTION_SECONDS="3600" if values["cleanup"] else "86400",
                      MAX_INPUT_MB=str(values["limit"]), MIN_FREE_MB=str(values["reserve"]),
                      MAX_STORAGE_MB=str(120 * 1024), MAX_MEDIA_SECONDS="36000",
                      WORKER_CONCURRENCY=str(values["workers"]), UPLOAD_PARALLEL=str(values["transfers"]),
                      MAX_UPLOADS_PER_USER=str(values["transfers"]),
                      FFMPEG_BINARY=str(binary / "ffmpeg.exe"), FFPROBE_BINARY=str(binary / "ffprobe.exe"))
    tempfile.tempdir = str(work)
    if disk.filesystem(work) in ("FAT", "FAT32"):
        os.environ["MAX_INPUT_MB"] = str(min(values["limit"], 4095))
    for executable in (binary / "ffmpeg.exe", binary / "ffprobe.exe", deno):
        subprocess.run([executable, "--version" if executable == deno else "-version"], check=True,
                       timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if values["hardware"]:
        for encoder in ("h264_nvenc", "h264_qsv", "h264_amf"):
            try:
                trial = subprocess.run([binary / "ffmpeg.exe", "-nostdin", "-f", "lavfi", "-i", "color=s=1280x720",
                                        "-frames:v", "3", "-c:v", encoder, "-f", "null", "-"],
                                       timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if trial.returncode == 0:
                    os.environ["MS_ENCODER"] = encoder
                    break
            except subprocess.TimeoutExpired:
                continue


class Station:
    emit = staticmethod(emit)

    def __init__(self, values, work):
        self.values = values
        self.work = work
        self.output = disk.folder(values["output"])
        self.ticket = ""
        self.until = 0
        self.lock = threading.Lock()
        self.requests = 0
        self.writes = {}
        self.stopping = False
        self.dialogs = {}
        self.commands = queue.Queue()

    def update(self, changes):
        with self.lock:
            values = disk.validate({**self.values, **changes})
            disk.persist(values)
            self.output = disk.folder(values["output"])
            self.values = values
            emit("preferences", values=values, output=str(self.output))

    def open(self):
        with self.lock:
            if self.stopping:
                return
            self.ticket = secrets.token_urlsafe(32)
            self.until = time.monotonic() + 45
            emit("open", url=self.origin + "/portable/start/#" + self.ticket)

    def dialog(self, kind):
        identity = secrets.token_hex(12)
        replies = self.dialogs[identity] = queue.Queue(maxsize=1)
        try:
            emit("dialog", kind=kind, id=identity)
            return replies.get(timeout=180)
        finally:
            del self.dialogs[identity]

    def read(self):
        try:
            # A blocked buffered reader cannot be finalized during shutdown.
            pending = b""
            while block := os.read(sys.stdin.fileno(), 65536):
                pending += block
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    self.commands.put(json.loads(line))
        finally:
            self.commands.put({"action": "cancel"})

    def loop(self, server, worker):
        from mediasmith.models import Job
        from mediasmith.jobs import request_cancellation
        from django.db import close_old_connections
        threading.Thread(target=self.read, daemon=True).start()
        cancelling = False
        last = None
        while True:
            if worker.poll() is not None or not server.is_alive():
                raise RuntimeError("service")
            close_old_connections()
            jobs = Job.objects.filter(state__in=Job.ACTIVE)
            count = jobs.count() + len(self.writes)
            if self.stopping and not self.requests:
                if cancelling:
                    for job in jobs.exclude(state=Job.STAGING):
                        request_cancellation(job)
                if not jobs.exclude(state=Job.STAGING).exists():
                    break
            free = shutil.disk_usage(self.work).free // disk.MIB
            status = (count, free, self.stopping)
            if last != status:
                emit("status", count=count, free=free, stopping=self.stopping)
                last = status
            try:
                command = self.commands.get(timeout=.5 if self.stopping or count else 1.5)
            except queue.Empty:
                continue
            action = command.get("action")
            if action == "dialog":
                reply = self.dialogs.get(command["id"])
                if reply and not reply.full():
                    reply.put(command.get("path"))
            elif action in ("stop", "cancel"):
                with self.lock:
                    self.stopping = True
                    cancelling |= action == "cancel"
                for reply in self.dialogs.copy().values():
                    if not reply.full():
                        reply.put(None)
            elif action == "open":
                self.open()
            elif action == "preferences":
                try:
                    self.update(command["values"])
                except (ValueError, OSError):
                    emit("warning", kind="profile")


def purge():
    from django.contrib.sessions.models import Session
    from mediasmith.models import Job, BatchItem, UploadLease, LoginAttempt
    for model in (BatchItem, Job, UploadLease, LoginAttempt, Session):
        model.objects.all().delete()


def serve(station):
    global phase
    phase = "database"
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.contrib.auth import get_user_model
    from django.db import connections
    from waitress import create_server
    from waitress.wasyncore import close_all
    from . import web
    from PIL import Image
    import yt_dlp
    Image.init()
    application = get_wsgi_application()
    call_command("migrate", interactive=False, verbosity=0)
    purge()
    user, created = get_user_model().objects.get_or_create(username="portable")
    if created:
        user.set_unusable_password()
        user.save()
    if user.is_staff or user.is_superuser or not user.is_active or user.has_usable_password():
        raise RuntimeError("profile")
    connections.close_all()
    phase = "worker"
    worker = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(disk.APP / "manage.py"), "media_worker"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    server = None
    sockets = {}
    try:
        ready = threading.Event()

        def watch():
            for line in worker.stdout:
                if line.strip() == b"PORTABLE_READY":
                    ready.set()
        threading.Thread(target=watch, daemon=True).start()
        for _ in range(600):
            if worker.poll() is not None:
                raise RuntimeError("worker")
            if ready.wait(.1):
                break
        if not ready.is_set():
            raise TimeoutError
        phase = "web"
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", 8765))
        except OSError:
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        station.host = f"127.0.0.1:{port}"
        station.origin = "http://" + station.host
        web.state = station
        server = create_server(application, sockets=[listener], map=sockets, threads=6,
                               max_request_body_size=18*disk.MIB, expose_tracebacks=False, channel_timeout=200)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        connection.request("GET", "/portable/start/")
        response = connection.getresponse()
        if response.status != 200 or b"portable-entry.js" not in response.read():
            raise RuntimeError("health")
        connection.close()
        phase = "runtime"
        emit("ready", origin=station.origin, values=station.values, defaults=disk.defaults(),
             free=shutil.disk_usage(station.work).free // disk.MIB, fs=os.environ["MS_FS"],
             output=str(station.output), encoder=os.environ.get("MS_ENCODER", "CPU"))
        if station.values["openBrowser"]:
            station.open()
        station.loop(thread, worker)
    finally:
        if server:
            server.task_dispatcher.shutdown(timeout=20)
            close_all(sockets, ignore_all=True)
            thread.join(3)
        worker.stdin.close()
        worker.wait(timeout=30)
        worker.stdout.close()
        purge()
        connections.close_all()


def main():
    global phase
    if os.name != "nt" or sys.stdin.buffer.readline().strip() != b"MediaSmith Portable":
        raise RuntimeError("launcher")
    logging.disable(logging.CRITICAL)
    values, warning = disk.load()
    if warning:
        emit("warning", kind="profile")
    phase = "storage"
    try:
        work, identity = disk.workspace(values)
    except (ValueError, OSError):
        if not values["performance"]:
            raise
        values.update(temporary="", performance=False)
        disk.persist(values)
        emit("warning", kind="profile")
        work, identity = disk.workspace(values)
    try:
        configure(values, work)
        phase = "dependencies"
        import django
        django.setup()
        serve(Station(values, work))
    finally:
        disk.erase_owned(work, identity)
    emit("stopped")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        emit("error", kind=phase, reason=type(error).__name__)
        raise SystemExit(1) from None
