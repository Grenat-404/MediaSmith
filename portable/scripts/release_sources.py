"""Assemble source and license companions from pinned public inputs, without executing them."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tomllib
import zipfile

BASE = Path(__file__).resolve().parents[1]
CACHE = BASE.parent / ".portable-build/cache"
WORK = BASE.parent / ".portable-build/sources"
OUT = BASE.parent / "dist/sources"
FFMPEG = "7b146437302f8fa39c94e26a088cc1b9ca0483fc"
RECIPE = "0b392d468c422feddf541738819e53fcc5a857c4"
# Public download-cache from FFmpeg-Builds run 50622935363 (the publisher
# expires this artifact). The SHA-256 is from the GitHub artifact API.
DOWNLOADS = "17364279707"
DIGEST = "1f53a3508a933bbebb11a0651fc89d43a49e6e1063400fbf5c1cc0a0119cdf33"
NOTICE = re.compile(r"(?:licen[cs]e|copying|notice|copyright|patents?|authors)(?:[._-].*)?$", re.I)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(url, expected, target):
    if not target.is_file():
        temp = target.with_suffix(target.suffix + ".part")
        subprocess.run(["curl.exe" if shutil.which("curl.exe") else "curl", "--proto", "=https",
                        "--proto-redir", "=https", "-fsSL", "--retry", "3", "--max-time", "1800",
                        "-o", str(temp), url], check=True)
        if sha(temp) != expected:
            raise ValueError(f"Bad download hash for {target.name}")
        temp.replace(target)
    elif sha(target) != expected:
        raise ValueError(f"Bad cache hash for {target.name}")
    return target


def python_packages():
    pins = json.loads((BASE / "python-sources.json").read_text())
    lines = (BASE / "requirements-portable.txt").read_text().splitlines()
    if set(pins) != {line.partition("==")[0] for line in lines}:
        raise ValueError("Review Python source pins")

    def get(line):
        name, version = line.split()[0].split("==")
        url, digest = pins[name]
        file = url.rsplit("/", 1)[1]
        if not url.startswith("https://files.pythonhosted.org/") or not file.endswith(f"-{version}.tar.gz"):
            raise ValueError(name)
        return fetch(url, digest, CACHE / file)

    with ThreadPoolExecutor(5) as pool, zipfile.ZipFile(OUT / "Python-packages-source.zip", "x") as z:
        for path in pool.map(get, lines):
            z.write(path, path.name)
        z.write(BASE / "python-sources.json", "python-sources.json")


def upstream():
    code = fetch(f"https://codeload.github.com/FFmpeg/FFmpeg/tar.gz/{FFMPEG}",
                 "af45dfc68d3d1c63fdbe2822210ff13ddcd929072caf61d7cdfc14f0b8605a77",
                 CACHE / "FFmpeg.tar.gz")
    recipe = fetch(f"https://codeload.github.com/FFmpeg-Builds/FFmpeg-Builds/tar.gz/{RECIPE}",
                   "5e8636cc19ce71e1c162d25173250302a458b9ea6d0a919836f70da569340540",
                   CACHE / "FFmpeg-Builds-stable.tar.gz")
    with zipfile.ZipFile(OUT / "FFmpeg-source.zip", "x") as z:
        z.write(code, "FFmpeg.tar.gz")
        z.write(recipe, "FFmpeg-Builds.tar.gz")
        z.write(BASE / "ffmpeg-sources.txt", "ffmpeg-sources.txt")
        z.write(BASE / "resources/SOURCES.txt", "SOURCES.txt")
    with tarfile.open(code) as tar:
        return tar.extractfile(f"FFmpeg-{FFMPEG}/COPYING.GPLv3").read()


def collect(archive, wanted):
    # Only the concrete win64 gpl 9.1 stages. Never unpack arbitrary paths,
    # links, other targets or the upstream nonfree variant.
    with zipfile.ZipFile(archive) as z, z.open("cache.tar.gz") as stream, \
            tarfile.open(fileobj=stream, mode="r|gz", bufsize=1024**2) as tar:
        for m in tar:
            name = PurePosixPath(m.name).name
            if m.isfile() and name in wanted:
                with (WORK / name).open("xb") as dest:
                    shutil.copyfileobj(tar.extractfile(m), dest, 1024**2)
                wanted.remove(name)
    if wanted:
        raise ValueError(f"Missing library sources: {sorted(wanted)}")


def clean(name):
    """Keep upstream file contents and executable bits, omit VCS state."""
    src = WORK / name
    stage = name.split("_")[0]
    notices = WORK / stage
    notices.mkdir()
    dest = WORK / "clean" / name
    with tarfile.open(src, "r|xz", bufsize=1024**2) as tar, tarfile.open(dest, "x:xz", preset=1) as out:
        for m in tar:
            path = PurePosixPath(m.name)
            if set(path.parts) & {".git", ".svn", ".hg"}:
                continue
            if path.is_absolute() or ".." in path.parts or not (m.isfile() or m.isdir() or m.issym() or m.islnk()):
                raise ValueError(f"Invalid tar entry in {stage}")
            m.uid = m.gid = 0
            m.uname = m.gname = ""
            m.pax_headers = {}
            f = tar.extractfile(m) if m.isfile() else None
            # NVIDIA keeps the MIT terms in each SDK header, not a LICENSE file.
            inline = stage == "50-ffnvcodec" and path.suffix == ".h" and path.parts[0] == "ffnvcodec"
            if f and (inline or NOTICE.fullmatch(path.name) or (stage == "50-rav1e" and path.as_posix() == "Cargo.lock")):
                data = f.read()
                if path.name == "Cargo.lock":
                    (WORK / "rav1e.lock").write_bytes(data)
                elif data and b"\x00" not in data:
                    text = data.partition(b"*/")[0] + b"*/" if inline and data.startswith(b"/*") else data
                    (notices / (hashlib.sha256(text).hexdigest() + ".txt")).write_bytes(text)
                f = io.BytesIO(data)
            out.addfile(m, f)
    return stage, sha(dest)


def rust_sources():
    # The Rust SVG stage already vendors its dependencies. Include rav1e's
    # Cargo.lock dependencies separately, including the build-time packages.
    crates = tomllib.loads((WORK / "rav1e.lock").read_text())["package"]

    def get(crate):
        name = crate["name"]
        file = f"{name}-{crate['version']}.crate"
        if not re.fullmatch(r"[a-zA-Z0-9._+-]+", file):
            raise ValueError("Unexpected crate")
        return fetch(f"https://static.crates.io/crates/{name}/{file}", crate["checksum"], CACHE / file)

    notices = WORK / "rav1e-crates"
    notices.mkdir()
    with ThreadPoolExecutor(6) as pool, zipfile.ZipFile(OUT / "rav1e-crates-source.zip", "x") as z:
        for path in pool.map(get, (c for c in crates if "source" in c)):
            z.write(path, path.name)
            with tarfile.open(path) as tar:
                for m in tar:
                    if m.isfile() and NOTICE.fullmatch(PurePosixPath(m.name).name):
                        data = tar.extractfile(m).read()
                        if data and b"\0" not in data:
                            (notices / (path.stem + "-" + hashlib.sha256(data).hexdigest() + ".txt")).write_bytes(data)


def bundle(names, gpl):
    z = None
    part = 0
    manifest = []
    try:
        for name in names:
            path = WORK / "clean" / name
            if not z or z.fp.tell() + path.stat().st_size > 1_700_000_000:
                if z:
                    z.close()
                part += 1
                z = zipfile.ZipFile(OUT / f"FFmpeg-libraries-{part:02}.zip", "x")
            z.write(path, f"downloads/{name}")
            manifest.append(f"{sha(path)}  downloads/{name}\n")
    finally:
        if z:
            z.close()
    with zipfile.ZipFile(OUT / "THIRD-PARTY.zip", "x", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.txt", "".join(manifest))
        z.writestr("FFmpeg/COPYING.GPLv3", gpl)
        for folder in [name.split("_")[0] for name in names] + ["rav1e-crates"]:
            files = sorted((WORK / folder).glob("*.txt"))
            if not files:
                raise ValueError(f"No notices at {folder}, check the source headers")
            if folder == "50-ffnvcodec" and not all(
                    b"Permission is hereby granted" in file.read_bytes() for file in files):
                raise ValueError("Check NVIDIA header licenses")
            for path in files:
                z.write(path, folder + "/" + path.name)
    shutil.copyfile(BASE / "resources/SOURCES.txt", OUT / "SOURCES.txt")
    for path in sorted(OUT.iterdir()):
        if path.stat().st_size >= 2**31:
            raise ValueError("Release asset too large")
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as z:
                if z.testzip():
                    raise ValueError("Bad CRC")
        print(sha(path), path.name, path.stat().st_size, flush=True)


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    (WORK / "clean").mkdir(parents=True)
    OUT.mkdir(parents=True)
    names = sorted((BASE / "ffmpeg-sources.txt").read_text().splitlines())
    if (len(set(names)) != 103 or any(not re.fullmatch(r"[\w-]+_[a-f0-9]{64}\.tar\.xz", n)
                                     or "fdk-aac" in n for n in names)):
        raise ValueError("Unreviewed source list")
    archive = fetch(f"https://nightly.link/FFmpeg-Builds/FFmpeg-Builds/actions/artifacts/{DOWNLOADS}.zip",
                    DIGEST, CACHE / f"ff-sources-{DOWNLOADS}.zip")
    print("Source cache digest verified", flush=True)
    gpl = upstream()
    python_packages()
    collect(archive, set(names))
    print("All 103 expected archives present", flush=True)
    with ProcessPoolExecutor(3) as pool:
        for stage, digest in pool.map(clean, names):
            print("Source", stage, digest, flush=True)
    rust_sources()
    bundle(names, gpl)


if __name__ == "__main__":
    main()
