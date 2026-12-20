"""Control only WinForms windows owned by our two disposable test processes."""
import argparse
import ctypes
from ctypes import wintypes
import json
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from station import clean_env

ui = ctypes.WinDLL("user32")
visitor = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
ui.EnumWindows.argtypes = [visitor, wintypes.LPARAM]
ui.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
ui.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
ui.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
ui.FindWindowExW.restype = wintypes.HWND
ui.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def window(process, pattern, seconds=100):
    found = []

    @visitor
    def callback(hwnd, unused):
        pid = wintypes.DWORD()
        ui.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid:
            caption = ctypes.create_unicode_buffer(256)
            ui.GetWindowTextW(hwnd, caption, len(caption))
            hit = re.fullmatch(pattern, caption.value)
            if hit and (pattern != "MediaSmith" or ui.FindWindowExW(hwnd, None, "Button", None)):
                found.append((hwnd, hit))
                return False
        return True

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert process.poll() is None, "Launcher ended prematurely"
        ui.EnumWindows(callback, 0)
        if found:
            return found[0]
        time.sleep(.2)
    raise AssertionError("Expected launcher state was not reached")


def reachable(port):
    with socket.socket() as sock:
        sock.settimeout(.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def start(root):
    return subprocess.Popen([root / "MediaSmith.exe"], cwd=root.parent, env=clean_env())


def check(root, crash):
    process = start(root)
    try:
        hwnd, match = window(process, r"MediaSmith Portable — http://127\.0\.0\.1:(\d+)")
        port = int(match[1])
        assert reachable(port)
        runs = list((root / "data/temporary").glob("run-*"))
        assert len(runs) == 1
        if crash:
            second = start(root)
            try:
                assert second.wait(timeout=10) == 0
            finally:
                if second.poll() is None:
                    second.kill()
                    second.wait()
            assert process.poll() is None and reachable(port)
            assert list((root / "data/temporary").glob("run-*")) == runs
            (runs[0] / "abandoned.txt").write_text("test")
            process.kill()  # only this disposable launcher, never an arbitrary Python/FFmpeg process
        else:
            assert ui.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            dialog, _ = window(process, "MediaSmith", seconds=50)
            time.sleep(.4)
            assert ui.PostMessageW(ui.FindWindowExW(dialog, None, "Button", None), 0x00F5, 0, 0)  # BM_CLICK the OK button
        code = process.wait(timeout=15)
        assert crash or code == 0
        for _ in range(50):
            if not reachable(port):
                break
            time.sleep(.1)
        assert not reachable(port), "Port still bound"
        return runs[0]
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("distribution", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "Station locale à tester"
        shutil.copytree(args.distribution, root, ignore=shutil.ignore_patterns("data", "Downloads", "config"))
        (root / "config").mkdir()
        settings = json.loads((root / "application/defaults.json").read_text())
        settings.update(openBrowser=False, tray=False)
        (root / "config/settings.json").write_text(json.dumps(settings))
        older = check(root, crash=True)
        assert older.exists()
        keep = root / "Downloads/keep.txt"
        keep.write_text("test")
        current = check(root, crash=False)
        assert not older.exists() and not current.exists() and keep.read_text() == "test"
        root.rename(Path(work) / "Closed")
        print("WinForms: single instance, abrupt stop, recovery, normal stop, port and files released OK")
