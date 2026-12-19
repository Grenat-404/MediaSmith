import json
import os
import stat
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from mediasmith import runtime


def private_path(path, *, directory=False, optional=False, secret=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return optional
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode):
        return False
    if secret:
        return (not info.st_mode & 0o007 and not info.st_mode & 0o022 and os.access(path, os.R_OK)
                and (info.st_uid == os.getuid() or info.st_gid == os.getgid()))
    return info.st_uid == os.getuid() and not info.st_mode & 0o077


def processes():
    seen = 0
    confined = True
    for path in Path("/proc").glob("[0-9]*/status"):
        try:
            fields = dict(line.split(":", 1) for line in path.read_text().splitlines() if ":" in line)
        except FileNotFoundError:
            continue
        seen += 1
        confined &= fields.get("Uid", "").split() == ["10001"] * 4
        confined &= fields.get("Gid", "").split() == ["10001"] * 4
        confined &= fields.get("NoNewPrivs", "").strip() == "1" and fields.get("Seccomp", "").strip() == "2"
        for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
            confined &= fields.get(field, "").strip() == "0000000000000000"
    return {"count": seen, "confined": bool(seen and confined)}


def policy_status():
    database = settings.DATABASES["default"]
    sqlite = database["ENGINE"] == "django.db.backends.sqlite3"
    secret_file = os.environ.get("SECRET_KEY_FILE")
    files = {name: private_path(path, directory=True) for name, path in (
        ("données", settings.DATA), ("tâches", settings.JOBS), ("envois", settings.UPLOAD_TEMP),
    )}
    if sqlite:
        name = str(database["NAME"])
        files["base SQLite"] = private_path(Path(name))
        files["journaux SQLite"] = all(private_path(Path(name + suffix), optional=True) for suffix in ("-wal", "-shm"))
    if secret_file:
        files["clé montée"] = private_path(Path(secret_file), secret=True)
    return {
        "processes": processes(),
        "files": files,
        "production": {
            "profile": settings.PRODUCTION and settings.REQUIRE_MEDIA_READY,
            "login": settings.REQUIRE_LOGIN and not settings.DEBUG,
            "https": settings.SECURE_SSL_REDIRECT and settings.PUBLIC_URL in settings.CSRF_TRUSTED_ORIGINS,
            "cookies": all((settings.SESSION_COOKIE_SECURE, settings.CSRF_COOKIE_SECURE,
                            settings.SESSION_COOKIE_HTTPONLY, settings.CSRF_COOKIE_HTTPONLY,
                            settings.SESSION_COOKIE_SAMESITE == settings.CSRF_COOKIE_SAMESITE == "Lax")),
            "headers": settings.SECURE_CONTENT_TYPE_NOSNIFF and settings.X_FRAME_OPTIONS == "DENY",
            "database": sqlite or database["OPTIONS"].get("sslmode") == "verify-full",
        },
        "proxy": {
            "origin": settings.PUBLIC_URL,
            "trusted": settings.TRUST_PROXY,
            "peers": [str(network) for network in settings.TRUSTED_PROXY_NETWORKS],
        },
        "database": "sqlite" if sqlite else "postgresql",
        "requested": {"upload": settings.ALLOW_UPLOADS, "direct": settings.ALLOW_DIRECT_URLS,
                      "youtube": settings.ALLOW_YOUTUBE, "plaintext": settings.ALLOW_PLAINTEXT_HTTP},
        "limits": {name: getattr(settings, name) for name in (
            "MAX_INPUT_BYTES", "MAX_OUTPUT_BYTES", "MAX_BATCH_BYTES", "MAX_BATCH_FILES", "MAX_BATCH_ITEMS_PER_USER",
            "MAX_STORAGE_BYTES", "MIN_FREE_BYTES", "MAX_QUEUE_PER_SESSION", "MAX_QUEUE_TOTAL",
            "MAX_MEDIA_SECONDS", "JOB_TIMEOUT_SECONDS", "MAX_UPLOAD_SECONDS", "MAX_UPLOADS_TOTAL",
            "MAX_UPLOADS_PER_USER", "UPLOAD_CHUNK_BYTES", "UPLOAD_PARALLEL",
            "MAX_REQUESTS_PER_IP", "MAX_REQUESTS_PER_USER", "MAX_LOGIN_ATTEMPTS", "WORKER_CONCURRENCY",
            "RETENTION_SECONDS", "NETWORK_TIMEOUT", "MAX_YOUTUBE_REQUESTS",
        )},
        "worker": runtime.read_worker(),
    }


class Command(BaseCommand):
    help = "Affiche un diagnostic local sans secrets et vérifie l’état du worker."

    def add_arguments(self, parser):
        parser.add_argument("--health", action="store_true")

    def handle(self, *args, **options):
        if options["health"]:
            state = runtime.read_worker()
            if state.get("ready") is not True:
                raise CommandError(runtime.WORKER_MESSAGE)
            return
        self.stdout.write(json.dumps(policy_status(), ensure_ascii=True))
