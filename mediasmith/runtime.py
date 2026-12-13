import json
import os
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings

from .errors import MediaError

WORKER_MAX_AGE = 30
APPROVAL_MAX_AGE = 600
APPROVAL_FILE = Path("/run/mediasmith-egress/approval.json")
WORKER_MESSAGE = "Traitements indisponibles. Le worker doit confirmer le confinement des moteurs."
EGRESS_MESSAGE = "Imports distants suspendus. Le filtrage sortant doit être validé pour ce worker."
YOUTUBE_MESSAGE = "YouTube indisponible. Le runtime Deno n’a pas passé son contrôle de confinement."


def boot_id():
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return ""
    return value if re.fullmatch(r"[a-f0-9-]{36}", value) else ""


def read_record(path):
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        with path.open(encoding="utf-8") as file:
            data = json.loads(file.read(4096))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def recent(value, maximum):
    return type(value) in (int, float) and 0 <= time.time() - value < maximum


def read_worker():
    record = read_record(settings.JOBS / ".worker-status.json")
    boot = boot_id()
    if boot and record.get("boot") == boot and recent(record.get("updated"), WORKER_MAX_AGE):
        return record
    return {}


def read_approval(instance, boot):
    try:
        info = APPROVAL_FILE.lstat()
    except OSError:
        return {}
    if info.st_uid != 0 or info.st_mode & 0o222:
        return {}
    approval = read_record(APPROVAL_FILE)
    digest = approval.get("firewall")
    if (boot and instance and approval.get("boot") == boot and approval.get("worker") == instance
            and recent(approval.get("issued"), APPROVAL_MAX_AGE)
            and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)):
        return approval
    return {}


def egress_approved(instance, boot):
    return bool(read_approval(instance, boot))


def media_ready(record=None):
    return (not settings.REQUIRE_MEDIA_READY
            or (read_worker() if record is None else record).get("ready") is True)


def egress_ready(record=None):
    if not settings.REQUIRE_MEDIA_READY:
        return True
    instance = os.environ.get("_MEDIASMITH_WORKER_INSTANCE")
    if instance:
        return egress_approved(instance, boot_id())
    state = read_worker() if record is None else record
    return (state.get("ready") is True and state.get("egress") is True
            and recent(state.get("approval_issued"), APPROVAL_MAX_AGE))


def require_media_ready():
    if not media_ready():
        raise MediaError(WORKER_MESSAGE)


def youtube_ready(record=None):
    return (not settings.REQUIRE_MEDIA_READY
            or (read_worker() if record is None else record).get("youtube") is True)


def publish_worker(instance, boot, *, ready=False, cleanup=None, youtube=False):
    if not boot:
        return
    approval = read_approval(instance, boot) if ready else {}
    record = {
        "worker": instance, "boot": boot, "ready": ready, "updated": time.time(), "youtube": youtube,
        "cleanup": cleanup, "egress": bool(approval), "approval_issued": approval.get("issued"),
        "approval_firewall": approval.get("firewall"),
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".worker-status-", dir=settings.JOBS,
                            delete=False) as file:
        path = Path(file.name)
        try:
            json.dump(record, file)
            file.close()
            path.replace(settings.JOBS / ".worker-status.json")
        finally:
            path.unlink(missing_ok=True)
