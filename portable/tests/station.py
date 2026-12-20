"""Run against the distribution using a disposable folder and Chromium profile."""
import argparse
import json
import os
import queue
import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import sync_playwright, expect


def clean_env():
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC", "LOCALAPPDATA", "APPDATA",
                                      "TEMP", "TMP", "USERPROFILE", "SystemDrive") if k in os.environ}
    env["PATH"] = str(Path(env["SystemRoot"]) / "System32")
    return env


class Host:
    def __init__(self, path):
        self.events = queue.Queue()
        self.process = subprocess.Popen([path / "runtime/python/python.exe", "-B", "-X", "utf8", "-m", "portable_host"],
                                        cwd=path.parent, env=clean_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        self.process.stdin.write(b"MediaSmith Portable\n")
        self.process.stdin.flush()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.process.stdout:
            self.events.put(json.loads(line))
        self.events.put({"event": "exit"})

    def event(self, expected):
        for _ in range(60):
            data = self.events.get(timeout=70)
            if data["event"] == expected:
                return data
            if data["event"] in ("error", "exit"):
                raise AssertionError((expected, data.get("kind"), data.get("reason")))
        raise TimeoutError(expected)

    def send(self, action, **data):
        self.process.stdin.write((json.dumps({"action": action, **data}) + "\n").encode())
        self.process.stdin.flush()

    def stop(self):
        if self.process.poll() is None:
            self.send("cancel")
            self.event("stopped")
        assert self.process.wait(timeout=45) == 0


def fixture(root, folder):
    ffmpeg = root / "runtime/ffmpeg/ffmpeg.exe"
    source, audio, image = folder / "signal été.mp4", folder / "test.wav", folder / "ciel.png"
    for path, args in [(source, ["-f", "lavfi", "-i", "testsrc2=size=480x270:rate=25", "-f", "lavfi",
                                 "-i", "sine=frequency=440", "-c:v", "libx264", "-c:a", "aac"]),
                       (audio, ["-f", "lavfi", "-i", "sine=frequency=880"])]:
        subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", *args, "-t", "4", path], check=True, env=clean_env())
    Image.new("RGB", (240, 156), "violet").save(image)
    return source, audio, image


def streams(root, output):
    payload = subprocess.check_output([root / "runtime/ffmpeg/ffprobe.exe", "-v", "error",
                                       "-show_entries", "stream=codec_name", "-of", "json", output], env=clean_env())
    return [s["codec_name"] for s in json.loads(payload)["streams"]]


def upload(page, file):
    page.locator("#media-file").set_input_files(file)
    expect(page.locator("#media-title")).to_have_text(file.name, timeout=60000)


def launch(page, fmt, cancel=False):
    page.locator("#output-format").select_option(fmt)
    with page.expect_response("**/launch/") as response:
        page.locator("#convert-launch").click()
    identity = response.value.json()["id"]
    row = page.locator('[data-job="' + identity + '"]')
    if cancel:
        row.locator(".task-cancel").click()
        expect(row).to_have_attribute("data-state", "cancelled", timeout=25000)
        return
    expect(row).to_have_attribute("data-state", "done", timeout=90000)
    with page.expect_response("**/portable/save/") as saved:
        row.locator("[data-output-name]").first.click()
    assert saved.value.status == 200
    return saved.value.json()["name"]


def open_station(page, host, url):
    # Only the private channel receives the one-time fragment. Do not log it.
    handoff = host.event("open")["url"]
    assert handoff.startswith(url + "/portable/start/#")
    try:
        page.goto(handoff, wait_until="commit")
    except Exception:
        raise AssertionError("Browser handoff failed") from None
    # The tab is already in the HTML before the deferred app script activates it.
    expect(page.locator("#tab-convert")).to_have_attribute("aria-selected", "true", timeout=25000)
    assert page.url == url + "/#convertir"
    return handoff.split("#")[1]


def exercise(root, folder, host, url):
    video, audio, image = fixture(root, folder)
    out = root / "Downloads"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
        token = open_station(page, host, url)
        assert browser.new_page().request.get(url + "/api/jobs/").status == 401
        assert page.request.post(url + "/portable/save/", data={}).status == 403
        assert page.evaluate("""async token => (await fetch('/portable/exchange/', {method:'POST',
            headers:{'X-CSRFToken':document.querySelector('[name=csrf-token]').content,
                     'X-Station-Ticket':token}})).status""", token) == 403
        page.locator("#tab-convert").click()
        expect(page.locator("#output-directory")).to_have_text("MediaSmith / Downloads")
        upload(page, video)
        expect(page.locator("#media-preview")).to_be_visible()
        # No string evaluation in the station. Keep its restrictive CSP enabled.
        preview = page.locator("#media-preview")
        expect(preview).not_to_have_js_property("naturalWidth", 0, timeout=30000)
        assert preview.evaluate("img => img.naturalWidth") > 0
        page.locator('.language-switch [lang="en"]').click()
        expect(page.locator("#media-title")).to_have_text(video.name)
        expect(page.locator("#portable-import")).to_have_text("Select directly in Windows")
        page.locator('.language-switch [lang="fr"]').click()
        launch(page, "webm", cancel=True)
        form = page.locator("#convert-options")
        form.get_by_text("Compresser vers une taille cible", exact=True).first.click()
        form.get_by_role("switch", name="Activer la compression ciblée").check()
        form.get_by_label("Plafond par fichier").select_option("10")
        output = out / launch(page, "webm")
        assert streams(root, output) == ["vp9", "opus"] and output.stat().st_size <= 10*1024**2
        form.get_by_role("switch", name="Activer la compression ciblée").uncheck()
        assert streams(root, out / launch(page, "mp3")) == ["mp3"]
        # Simulate the native dialog response only. The request, server copy,
        # analysis, encoding, and write to the chosen directory are real.
        page.locator("#portable-import").click()
        selection = host.event("dialog")
        assert selection["kind"] == "select"
        host.send("dialog", id=selection["id"], path=str(audio))
        expect(page.locator("#media-title")).to_have_text(audio.name, timeout=60000)
        custom = folder / "Dossier choisi"
        custom.mkdir()
        page.locator("#output-choose").click()
        destination = host.event("dialog")
        assert destination["kind"] == "folder"
        host.send("dialog", id=destination["id"], path=str(custom))
        expect(page.locator("#output-directory")).to_have_text(custom.name)
        assert streams(root, custom / launch(page, "mp3")) == ["mp3"]
        page.locator("#output-reset").click()
        expect(page.locator("#output-directory")).to_have_text("MediaSmith / Downloads")
        upload(page, image)
        page.locator("#output-format").select_option("webp")
        page.get_by_role("button", name="Prévisualiser le résultat").first.click()
        expect(page.locator('[data-sample="comparison"]')).to_be_visible(timeout=60000)
        exported = out / launch(page, "webp")
        with Image.open(exported) as result:
            assert result.size == (240, 156) and result.format == "WEBP"
        duplicate = out / launch(page, "webp")
        assert duplicate != exported and duplicate.read_bytes() == exported.read_bytes()
        page.locator("#tab-batch").click()
        page.locator("#batch-files").set_input_files([audio, image])
        expect(page.locator("#batch-launch")).to_have_text("Convertir 2 fichiers", timeout=45000)
        page.locator("#batch-launch").click()
        expect(page.locator("#batch-counts")).to_contain_text("2 sur 2 terminés", timeout=60000)
        with page.expect_response("**/portable/save/", timeout=60000) as archive:
            page.locator("#batch-archive").click()
        with ZipFile(out / archive.value.json()["name"]) as z:
            assert len(z.namelist()) == 2 and z.testzip() is None
        page.reload(wait_until="networkidle")
        expect(page.locator("#tasks")).to_be_hidden()
        page.set_viewport_size({"width":360,"height":800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        browser.close()
        assert host.process.poll() is None
    print("Portable browser: one-time session, CSRF, FR/EN, thumbnails, cancellation, audio/video/image, target, preview, ZIP, F5 OK")
    return video


def performance_export(root, host, info, work, source, destination):
    """Use a separate workspace and output, restricting browser requests to this station."""
    assert info["values"]["performance"] and not info["values"]["openBrowser"]
    assert not info["values"]["youtube"] and not info["values"]["direct"]
    url = info["origin"]
    outside = []

    def local_only(route):
        if route.request.url.startswith(url + "/"):
            return route.continue_()
        outside.append(route.request.resource_type)
        route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        page = browser.new_page(service_workers="block")
        page.route("**/*", local_only)
        host.send("open")
        open_station(page, host, url)
        expect(page.locator("#tasks")).to_be_hidden()
        upload(page, source)
        expect(page.locator("#output-directory")).to_have_text(destination.name)
        assert any(work.glob("jobs/*/source.bin"))
        assert not list((root / "data/temporary").glob("run-*"))
        result = destination / launch(page, "mp3")
        assert streams(root, result) == ["mp3"]
        assert not outside
        browser.close()
    return result


def run(root, folder):
    host = Host(root)
    try:
        info = host.event("ready")
        print("Portable host ready", info["fs"], "with isolated PATH", flush=True)
        assert info["origin"] != "http://127.0.0.1:8765"
        source = exercise(root, folder, host, info["origin"])
        destination = folder / "Exports après déplacement"
        destination.mkdir()
        host.send("preferences", values={"performance": True, "temporary": str(folder),
                                         "openBrowser": False, "output": str(destination)})
        # Skip any earlier language or folder acknowledgements from the browser.
        for _ in range(10):
            if host.event("preferences")["values"]["performance"]:
                break
        else:
            raise AssertionError("Performance settings were not acknowledged")
    finally:
        host.stop()
    assert not list((root / "data/temporary").glob("run-*"))
    assert socket.socket().connect_ex(("127.0.0.1", int(info["origin"].split(":")[-1]))) != 0
    moved = root.rename(folder / "移动 Un autre répertoire")
    before = {p.name: p.stat().st_size for p in (moved / "Downloads").iterdir()}
    second = Host(moved)
    try:
        info = second.event("ready")
        work, = folder.glob(".mediasmith-*/run-*")
        result = performance_export(moved, second, info, work, source, destination)
    finally:
        second.stop()
    assert not list(folder.glob(".mediasmith-*/run-*"))
    assert result.is_file() and result.stat().st_size and source.is_file()
    assert before and before == {p.name: p.stat().st_size for p in (moved / "Downloads").iterdir()}
    print("Portable move, Unicode, performance export with local-only browser traffic, port release, cleanup and exports OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("distribution", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work, socket.socket() as busy:
        try:
            busy.bind(("127.0.0.1", 8765))
            busy.listen()
        except OSError:
            pass
        folder = Path(work)
        root = folder / "Clé amovible été"
        shutil.copytree(args.distribution, root, ignore=shutil.ignore_patterns("data", "Downloads", "config"))
        run(root, folder)
