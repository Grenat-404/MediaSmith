"""Separate Windows profile. Never imported by the hosted application."""
import os
import secrets
import sys
import subprocess

if os.name != "nt" or os.environ.get("MS_PROFILE") != "portable" or os.environ.get("MEDIASMITH_PRODUCTION") != "0":
    raise RuntimeError("Start MediaSmith.exe")

# Even grandchildren such as ffprobe must not create visible consoles.
sys.dont_write_bytecode = True


class BackgroundProcess(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        super().__init__(*args, **kwargs)


subprocess.Popen = BackgroundProcess
os.environ["SECRET_KEY"] = secrets.token_urlsafe(64)
from mediasmith.settings import *  # noqa: E402,F403

os.environ.pop("SECRET_KEY")
PORTABLE = True
DEBUG = False
REQUIRE_LOGIN = True
TRUST_PROXY = False
ALLOWED_HOSTS = ["127.0.0.1"]
CSRF_TRUSTED_ORIGINS = []
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Strict"
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_NAME = "ms_session_" + os.environ["MS_RUN"]
CSRF_COOKIE_NAME = "ms_csrf_" + os.environ["MS_RUN"]
LANGUAGE_COOKIE_NAME = "ms_language_" + os.environ["MS_RUN"]
ROOT_URLCONF = "portable_host.web"
MIDDLEWARE.insert(0, "portable_host.web.LocalOnly")
PORTABLE_ENCODER = os.environ.get("MS_ENCODER", "")
PORTABLE_DENO = os.environ["MS_DENO"]
PORTABLE_FS = os.environ["MS_FS"]
if PORTABLE_FS in ("FAT", "FAT32"):
    MAX_INPUT_BYTES = MAX_OUTPUT_BYTES = min(MAX_INPUT_BYTES, 2**32-1)


def PORTABLE_BUDGET(job, source_size, output, available):
    from . import storage, web
    from mediasmith.quota import SPACE_ERROR, MediaError
    import shutil

    if "input_limit" in job.payload:
        # Remote jobs may need space for both the original and the final mux.
        source_size = min(source_size, available // 2 if output else available)
        if source_size <= 0 or (job.payload.get("plan", {}).get("estimated_size") or 0) > source_size:
            raise MediaError(SPACE_ERROR)
        job.payload["input_limit"] = source_size
        if job.payload.get("batch"):
            job.input_bytes = source_size
    if not output:
        return source_size, output
    budget = min(output, available - source_size)
    estimate = job.payload.get("planned", {}).get("estimated_size") or 0
    if job.kind == "archive":
        estimate = output
    if estimate > budget or budget <= 0 or storage.bound(estimate, PORTABLE_FS) < estimate:
        raise MediaError(SPACE_ERROR)
    if estimate and job.kind in ("convert", "download", "archive"):
        try:
            target = web.state.output
            if storage.bound(estimate, storage.filesystem(target)) < estimate:
                raise MediaError("FAT32 · Maximum 4 Gio moins un octet. Préférez exFAT ou NTFS.")
            # A download is an independent, atomic copy. Account for both files
            # when the working directory and the destination share a drive.
            shared = target.stat().st_dev == JOBS.stat().st_dev
            if shutil.disk_usage(target).free - MIN_FREE_BYTES < estimate or (
                    shared and available - source_size < 2 * estimate):
                raise MediaError(SPACE_ERROR)
        except OSError:
            raise MediaError(SPACE_ERROR) from None
    job.payload["output_limit"] = budget
    return source_size, budget
