"""Run the main Django suite without reading an existing local profile."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as work:
    env = {key: value for key, value in os.environ.items() if key in {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "LOCALAPPDATA", "APPDATA",
        "TEMP", "TMP", "USERPROFILE", "PATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
    }}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", MEDIASMITH_DATA=work,
               MEDIASMITH_STATIC_ROOT=str(root / "application/static"), MEDIASMITH_REQUIRE_LOGIN="1",
               MEDIASMITH_PRODUCTION="0", FFMPEG_BINARY=str(root / "runtime/ffmpeg/ffmpeg.exe"),
               FFPROBE_BINARY=str(root / "runtime/ffmpeg/ffprobe.exe"), DEBUG="1")
    subprocess.run([sys.executable, "manage.py", "test", "--noinput"], env=env, check=True)
