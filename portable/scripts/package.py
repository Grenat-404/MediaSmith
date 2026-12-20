"""Assemble from verified distributions, never from an installed environment."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile

PORTABLE = Path(__file__).resolve().parents[1]
ROOT = PORTABLE.parent
CACHE = ROOT / ".portable-build"
# Exact unmodified executable in the hashed deno 2.9.9 win_amd64 wheel.
DENO_SHA256 = "0c4af03c7512cd49fb3133539a75d4df13359ea4dc60fbf0029c8303ec061b88"
ASSETS = {
    "python.zip": ("https://www.python.org/ftp/python/3.14.7/python-3.14.7-embed-amd64.zip",
                   "d297e5ff019966817ad8502465176139f2d3d840fa4ed84b13bed399a6ab1f15"),
    "ffmpeg-gpl91.zip": (
        "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-12-20-12-53/"
        "ffmpeg-n9.1-55-g7b14643730-win64-gpl-9.1.zip",
        "96d5444d9ee28e366c02bbfcba3ef29d4301cc4913a03f5c9d4acb560cc4185f"),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archived_engines(target):
    # The upstream daily build expires. Recover only the exact reviewed
    # files from this release, never execute a downloaded wrapper.
    url = ("https://github.com/Grenat-404/MediaSmith/releases/download/"
           "portable-v0.1.0-alpha.1/MediaSmith-Portable-Windows-x64.zip")
    members = {
        "runtime/ffmpeg/ffmpeg.exe": "372c52a26f87f7f8d74516f4db24e40d1a6812541e4709bb89e9a9b1391359eb",
        "runtime/ffmpeg/ffprobe.exe": "59caf26954705079c3dbb87d4fe0cb00291f7f643d3584ac1f9bc101683f8c3c",
        "LICENSES/FFmpeg/LICENSE.txt": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
    }
    cached = CACHE / "cache/alpha1-engines.zip"
    if not cached.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            archive = Path(tmp) / "portable.zip"
            with urllib.request.urlopen(url, timeout=180) as source, archive.open("xb") as f:
                if not source.url.startswith("https://"):
                    raise ValueError("Insecure redirect")
                shutil.copyfileobj(source, f, 1024**2)
            copy(archive, cached)
    with zipfile.ZipFile(cached) as z:
        for path, checksum in members.items():
            dest = target / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open("MediaSmith-Portable-Windows-x64/" + path) as f, dest.open("xb") as out:
                shutil.copyfileobj(f, out, 1024**2)
            if digest(dest) != checksum:
                raise ValueError("Incorrect release engine or license")


def asset(name):
    target = CACHE / "cache" / name
    target.parent.mkdir(exist_ok=True, parents=True)
    url, expected = ASSETS[name]
    if not target.is_file():
        with urllib.request.urlopen(url, timeout=180) as source, tempfile.NamedTemporaryFile(
                dir=target.parent, delete=False) as download:
            if not source.url.startswith("https://"):
                raise ValueError("Insecure redirect")
            shutil.copyfileobj(source, download, 1024**2)
        if digest(Path(download.name)) != expected:
            raise ValueError("Invalid archive checksum for " + name)
        Path(download.name).replace(target)
    if digest(target) != expected:
        raise ValueError("Invalid cached archive " + name)
    return zipfile.ZipFile(target)


def copy(source, destination):
    destination.parent.mkdir(exist_ok=True, parents=True)
    if source.is_symlink() or source.is_junction():
        raise ValueError(source.name)
    shutil.copyfile(source, destination)


def libraries(output):
    dependencies = output / "runtime/dependencies"
    licenses = output / "LICENSES"
    lock = PORTABLE / "requirements-portable.txt"
    copy(lock, licenses / lock.name)
    wheels = CACHE / "wheels"
    for line in lock.read_text().splitlines():
        name, version, expected = re.fullmatch(r"([\w.-]+)==([\w.]+) --hash=sha256:([a-f0-9]{64})", line).groups()
        candidates = [p for p in wheels.glob(f"{name}-{version}-*.whl") if digest(p) == expected]
        if len(candidates) != 1:
            raise ValueError("Missing or modified wheel for " + name)
        with zipfile.ZipFile(candidates[0]) as z:
            notices = 0
            for key in z.namelist():
                if key.endswith("/"):
                    continue
                if ".data/" in key:
                    if key.endswith("/scripts/deno.exe"):
                        with z.open(key) as data, (output / "runtime/deno.exe").open("xb") as file:
                            shutil.copyfileobj(data, file, 1024**2)
                    continue
                path = Path(z.extract(key, dependencies))
                if re.match(r"^(LICENSE|COPYING|NOTICE|AUTHORS)", path.name, re.I):
                    copy(path, licenses / name / key)
                    notices += 1
            if not notices:
                raise ValueError("Missing license for " + name)


def assemble(output):
    output.mkdir(parents=True, exist_ok=False)
    for name in ("config", "Downloads", "data", "LICENSES", "runtime/ffmpeg"):
        (output / name).mkdir(parents=True)
    copy(PORTABLE / "resources/README.txt", output / "README.txt")
    copy(PORTABLE / "resources/NOTICE.txt", output / "LICENSES/NOTICE.txt")
    python = output / "runtime/python"
    with asset("python.zip") as z:
        z.extractall(python)
    copy(python / "LICENSE.txt", output / "LICENSES/Python.txt")
    (python / "python314._pth").write_text("python314.zip\n.\n../dependencies\n../../application\n", encoding="ascii")
    try:
        if (CACHE / "cache/alpha1-engines.zip").is_file() and not (CACHE / "cache/ffmpeg-gpl91.zip").exists():
            archived_engines(output)
            engines = None
        else:
            engines = asset("ffmpeg-gpl91.zip")
    except urllib.error.HTTPError as error:
        if error.code not in (404, 410):
            raise
        archived_engines(output)
        engines = None
    if engines:
        with engines as z:
            for name in ["bin/ffmpeg.exe", "bin/ffprobe.exe", "LICENSE.txt"]:
                directory = "runtime/ffmpeg" if name.endswith(".exe") else "LICENSES/FFmpeg"
                path = output / directory / Path(name).name
                path.parent.mkdir(exist_ok=True, parents=True)
                with z.open("ffmpeg-n9.1-55-g7b14643730-win64-gpl-9.1/" + name) as source, path.open("xb") as dest:
                    shutil.copyfileobj(source, dest, 1024**2)
    for tool in ("ffmpeg", "ffprobe"):
        version = subprocess.check_output([output / f"runtime/ffmpeg/{tool}.exe", "-version"])
        if (b"7b14643730" not in version or b"--enable-gpl" not in version
                or b"--enable-version3" not in version or b"--enable-nonfree" in version):
            raise ValueError(f"Unreviewed build of {tool}")
        (output / f"LICENSES/FFmpeg/{tool}.txt").write_bytes(version)
    if os.getenv("MS_RELEASE_NOTICES"):
        notices = Path(os.environ["MS_RELEASE_NOTICES"])
        with zipfile.ZipFile(notices) as z:
            if z.testzip() or "manifest.txt" not in z.namelist():
                raise ValueError("Invalid license bundle")
        copy(notices, output / "LICENSES/FFmpeg/THIRD-PARTY.zip")
    libraries(output)
    app = output / "application"
    copy(ROOT / "manage.py", app / "manage.py")
    copy(PORTABLE / "config/defaults.json", app / "defaults.json")
    for path in (PORTABLE / "host").glob("*.py"):
        copy(path, app / "portable_host" / path.name)
    # Only tracked application code and public resources are eligible.
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "mediasmith"], cwd=ROOT)
    for raw in tracked.decode("utf-8").split("\0"):
        if not raw or Path(raw).suffix not in {".py", ".js", ".css", ".svg", ".woff2", ".html", ".mo", ".txt"}:
            continue
        copy(ROOT / raw, app / raw)
        if raw.endswith("OFL.txt"):
            copy(ROOT / raw, output / "LICENSES/fonts" / Path(raw).name)
    with tempfile.TemporaryDirectory(dir=CACHE) as temporary:
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC") if k in os.environ}
        env.update(MEDIASMITH_DATA=temporary, TEMP=temporary, TMP=temporary,
                   MEDIASMITH_STATIC_ROOT=str(app / "static"), DEBUG="0")
        subprocess.run([python / "python.exe", "-B", "-X", "utf8", app / "manage.py", "collectstatic",
                        "--noinput", "--verbosity", "0"], env=env, cwd=app, check=True)
    # Preserve the entry script URL when using manifest-based static storage.
    if not (app / "static/mediasmith/portable-entry.js").is_file():
        raise ValueError("Missing portable assets")
    icon = CACHE / "mark.ico"
    create_icon(icon, python / "python.exe")
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    sources = sorted((PORTABLE / "launcher").glob("*.cs"))
    subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/debug-",
                    "/codepage:65001", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    "/r:System.Web.Extensions.dll", "/win32icon:" + str(icon),
                    "/win32manifest:" + str(PORTABLE / "launcher/portable.manifest"),
                    "/out:" + str(output / "MediaSmith.exe"), *sources], check=True)


def create_icon(path, python):
    subprocess.run([python, "-B", "-c", """
from PIL import Image, ImageDraw
import sys
im = Image.new('RGBA',(224,224))
d = ImageDraw.Draw(im)
for color, shape in [('#c2ff00', [(0,0),(56,0),(56,39),(47,48),(0,48)]),
        ('#08090a',[(7,34),(7,14),(11,14),(18,22),(25,14),(29,14),(29,34),(24,34),(24,23),(18,30),(12,23),(12,34)]),
        ('#08090a',[(32,34),(32,29),(44,29),(44,26),(32,26),(32,14),(49,14),(49,19),(37,19),(37,21),(49,21),(49,34)])]:
    d.polygon([(x*4,16+y*4) for x,y in shape],fill=color)
im.save(sys.argv[1],sizes=[(n,n) for n in (16,24,32,48,64,128,224)])
""", path], check=True)


def private_markers(name, path):
    home = Path.home()
    hosted_deno = False
    private = [str(ROOT), ROOT.as_posix()]
    if name == "runtime/deno.exe":
        if digest(path) != DENO_SHA256:
            raise ValueError("Unexpected Deno executable")
        # This specific PyPI binary already contains its upstream CI home.
        # Only the generic hosted runner may match it. Keep checking both
        # workspace spellings, all other files and every local user profile.
        hosted_deno = (os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
                       and home.name.casefold() == "runneradmin")
    if not hosted_deno:
        private.extend([str(home), home.as_posix()])
    return [value.encode(codec).lower() for value in private for codec in ("utf-8", "utf-16le")]


def archive(root):
    output = root.with_suffix(".zip")
    forbidden = re.compile(r"(^|/)(\.env|\.git|__pycache__)(/|$)|\.(?:sqlite3?|db|log|key|pem\.key|pyc|pdb)$", re.I)
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root).as_posix()
            if path.is_symlink() or path.is_junction() or forbidden.search(name):
                raise ValueError("Unexpected file " + name)
            if path.is_dir():
                z.write(path, root.name + "/" + name)
                continue
            if name.split("/")[0] in {"Downloads", "data", "config"}:
                raise ValueError("Not a clean distribution")
            patterns = private_markers(name, path)
            with path.open("rb") as handle:
                tail = b""
                while block := handle.read(1024**2):
                    data = tail + block.lower()
                    if any(value in data for value in patterns):
                        raise ValueError("Private build path in " + name)
                    tail = data[-1024:]
            z.write(path, root.name + "/" + name)
    with zipfile.ZipFile(output) as z:
        if z.testzip():
            raise ValueError("CRC")
    checksum = digest(output)
    Path(str(output) + ".sha256").write_text(f"{checksum}  {output.name}\n", encoding="ascii")
    print("Folder bytes", sum(p.stat().st_size for p in root.rglob("*") if p.is_file()))
    print("ZIP bytes", output.stat().st_size, "SHA-256", checksum)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("assemble", "archive"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    {"assemble": assemble, "archive": archive}[args.action](args.directory.resolve())
