"""Launcher-selected paths and per-run, disposable work areas on Windows."""
import ctypes
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "application"
DATA = ROOT / "data"
CONFIG = ROOT / "config"
SETTINGS = CONFIG / "settings.json"
MIB = 1024**2
FAT_MAX = 2**32 - 1


def filesystem(path):
    drive = ctypes.create_unicode_buffer(32768)
    name = ctypes.create_unicode_buffer(128)
    kernel = ctypes.windll.kernel32
    if kernel.GetVolumePathNameW(str(path), drive, len(drive)):
        if kernel.GetVolumeInformationW(drive.value, None, 0, None, None, None, name, len(name)):
            return name.value.upper()
    return "?"


def bound(limit, kind):
    return min(limit, FAT_MAX) if kind in {"FAT", "FAT32"} else limit


def local(path):
    path = Path(path)
    if not path.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", path.drive) or ".." in path.parts:
        raise ValueError("local")
    if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
        raise ValueError("drive")
    for parent in (*reversed(path.parents), path):
        if parent.is_symlink() or parent.is_junction():
            raise ValueError("link")
    return path


def writable(path):
    path = local(path)
    if not path.is_dir():
        raise ValueError("directory")
    with tempfile.TemporaryFile(dir=path) as stream:
        stream.write(b"MS")
        stream.flush()
    return path


def defaults():
    return json.loads((APP / "defaults.json").read_text(encoding="utf-8"))


def persist(values):
    tmp = CONFIG / ("settings-" + secrets.token_hex(8) + ".tmp")
    with tmp.open("x", encoding="utf-8") as file:
        json.dump(values, file, ensure_ascii=False, indent=2)
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(SETTINGS)


def folder(value):
    path = Path(value)
    if not value or ((path.root or path.drive) and not path.is_absolute()):
        raise ValueError("directory")
    path = writable(path if path.is_absolute() else ROOT / path)
    if any(path.is_relative_to(private) for private in (APP, DATA, ROOT / "runtime", CONFIG)):
        raise ValueError("reserved")
    if path == ROOT or any(p.startswith(".mediasmith-") for p in path.parts):
        raise ValueError("reserved")
    return path


def validate(values):
    result = defaults()
    for key, default in result.items():
        value = values.get(key, default)
        if type(value) is not type(default):
            raise ValueError(key)
        result[key] = value
    if not result["output"]:
        raise ValueError("directory")
    if result["language"] not in ("fr", "en"):
        raise ValueError("language")
    for key, (low, high) in {"limit": (1, 15360), "reserve": (64, 65536),
                              "workers": (1, 4), "transfers": (1, 4)}.items():
        if not low <= result[key] <= high:
            raise ValueError(key)
    for key in ("output", "temporary"):
        if result[key]:
            path = folder(result[key])
            result[key] = str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)
    return result


def load():
    for path in (DATA, CONFIG, ROOT / "Downloads"):
        local(path).mkdir(exist_ok=True)
        writable(path)
    warning = False
    values = defaults()
    if SETTINGS.exists():
        try:
            saved = json.loads(local(SETTINGS).read_text(encoding="utf-8-sig"))
            # A missing destination on another PC must not discard unrelated choices.
            for key in ("output", "temporary"):
                if saved.get(key):
                    try:
                        folder(saved[key])
                    except (ValueError, OSError, TypeError):
                        saved[key] = values[key]
                        if key == "temporary":
                            saved["performance"] = False
                        warning = True
            values = validate(saved)
        except (ValueError, AttributeError, OSError, TypeError):
            warning = True
    if not SETTINGS.exists() or warning:
        persist(values)
    return values, warning


def erase_owned(directory, identity):
    # Never follow user-selected folders, junctions or links during cleanup.
    if not re.fullmatch(r"run-[0-9a-f]{32}", directory.name) or not directory.exists():
        return
    local(directory)
    marker = local(directory / ".owner")
    if not marker.is_file() or marker.read_text(encoding="ascii") != identity:
        return
    for root, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs + files:
            if (Path(root) / name).lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("link")
    shutil.rmtree(directory)


def workspace(values):
    identity_path = local(CONFIG / "instance")
    if not identity_path.exists():
        identity_path.write_text(secrets.token_hex(16), encoding="ascii")
    identity = identity_path.read_text(encoding="ascii")
    if not re.fullmatch(r"[0-9a-f]{32}", identity):
        raise ValueError("identity")
    if values["performance"]:
        base = folder(values["temporary"] or os.environ["LOCALAPPDATA"])
        base = local(base / (".mediasmith-" + identity))
    else:
        base = local(DATA / "temporary")
    base.mkdir(exist_ok=True)
    writable(base)
    for directory in base.glob("run-*"):
        erase_owned(directory, identity)
    if shutil.disk_usage(base).free < (values["reserve"] + 64) * MIB:
        raise OSError("storage")
    directory = base / ("run-" + secrets.token_hex(16))
    directory.mkdir(mode=0o700)
    (directory / ".owner").write_text(identity, encoding="ascii")
    return directory, identity


def save_result(source, size, name, directory, reserve, progress):
    folder_path = writable(directory)
    if size > bound(size, filesystem(folder_path)) or shutil.disk_usage(folder_path).free < size + reserve:
        raise OSError("storage")
    # The source name comes from a validated result, never from a browser path.
    if Path(name).name != name or os.path.isreserved(name) or name in (".", ".."):
        raise ValueError("filename")
    path = Path(name)
    if path.suffix.lower() not in {".mp4", ".mov", ".avi", ".mkv", ".webm", ".mp3", ".wav", ".m4a",
            ".mka", ".ogg", ".opus", ".flac", ".aiff", ".aif", ".aac", ".jpg", ".jpeg", ".tif", ".tiff",
            ".png", ".webp", ".avif", ".ico", ".bmp", ".vtt", ".srt", ".zip"}:
        raise ValueError("format")
    partial = folder_path / (".mediasmith-" + secrets.token_hex(16) + ".part")
    with partial.open("xb") as target:
        try:
            written = 0
            while chunk := source.read(MIB):
                if written % (16*MIB) == 0 and shutil.disk_usage(folder_path).free < reserve + size - written:
                    raise OSError("storage")
                written += target.write(chunk)
                progress(written)
            if written != size:
                raise OSError("size")
            target.flush()
            os.fsync(target.fileno())
        except BaseException:
            target.close()
            partial.unlink(missing_ok=True)
            raise
    try:
        # Windows rename refuses an existing target, including concurrent saves.
        for index in range(10000):
            candidate = name if not index else f"{path.stem} ({index}){path.suffix}"
            try:
                partial.rename(folder_path / candidate)
                return candidate
            except FileExistsError:
                continue
        raise OSError("names")
    finally:
        partial.unlink(missing_ok=True)
