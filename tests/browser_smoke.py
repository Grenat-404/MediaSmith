"""Vérification des fichiers livrés par l’interface avec Playwright et ffprobe."""
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

BASE = os.getenv("TEST_BASE_URL", "http://127.0.0.1:8000")
FFMPEG = os.getenv("FFMPEG_BINARY", "ffmpeg")
FFPROBE = os.getenv("FFPROBE_BINARY", "ffprobe")


def create_samples(folder):
    with_audio = folder / "test-avec-son.mp4"
    without_audio = folder / "test-silencieux.mp4"
    sound = folder / "test-audio.wav"
    picture = folder / "test-transparent.dat"
    test_image = Image.new("RGBA", (144, 96))
    ImageDraw.Draw(test_image).rectangle((26, 22, 118, 74), fill=(240, 240, 240, 255))
    test_image.save(picture, "PNG")
    for path, inputs, outputs in [
        (with_audio, ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-f", "lavfi", "-i", "sine=frequency=440"],
         ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-c:a", "aac"]),
        (without_audio, ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24"], ["-c:v", "libx264", "-an"]),
        (sound, ["-f", "lavfi", "-i", "sine=frequency=392"], ["-c:a", "pcm_s16le"]),
    ]:
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", *inputs, "-t", "4", *outputs, str(path)], check=True)
    return with_audio, without_audio, sound, picture


def streams(path):
    output = subprocess.check_output([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json", str(path)])
    return {entry["codec_type"]: entry["codec_name"] for entry in json.loads(output)["streams"]}


def upload(page, fixture):
    with page.expect_response("**/api/source/upload/") as response:
        page.locator("#media-file").set_input_files(fixture)
    assert response.value.status == 202, response.value.text()
    job = response.value.json()
    expect(page.locator("#media-title")).to_have_text(fixture.name, timeout=30000)
    details = page.request.get(f"{BASE}/api/jobs/{job['id']}/").json()
    assert details["state"] == "ready", details


def complete(page, output, folder):
    page.get_by_label("Format de sortie").select_option(output)
    with page.expect_response("**/launch/") as response:
        page.get_by_role("button", name="Convertir le média").click()
    assert response.value.status == 202, response.value.text()
    task = response.value.json()
    assert task["state"] == "queued"
    row = page.locator(f'[data-job="{task["id"]}"]')
    status = row.locator(".task-state")
    expect(status).to_have_text("Terminé", timeout=60000)
    link = row.get_by_role("link", name="Télécharger")
    basename = link.get_attribute("href").split("/")[-3]
    assert basename == task["id"]
    with page.expect_download() as downloaded:
        link.click()
    file = folder / downloaded.value.suggested_filename
    downloaded.value.save_as(file)
    result = page.request.get(f"{BASE}/api/jobs/{task['id']}/").json()["result"]
    assert file.stat().st_size == result["size"] > 0
    assert result["format"].lower() == output
    return file, task


def axe_check(page):
    axe = os.getenv("AXE_SCRIPT")
    if not axe:
        return
    page.evaluate(Path(axe).read_text(encoding="utf-8-sig"))
    violations = page.evaluate("""async () => (await axe.run(document, {runOnly: {
        type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']
    }})).violations.map(v => ({id: v.id, nodes: v.nodes.map(n => n.target)}))""")
    assert violations == [], violations


def remote_import(page, url):
    details = page.get_by_text("Importer depuis une URL directe", exact=True)
    if page.locator("#panel-convert .direct").get_attribute("open") is None:
        details.click()
    page.get_by_label("URL du fichier").fill(url)
    with page.expect_response("**/api/source/url/") as response:
        page.get_by_role("button", name="Importer", exact=True).click()
    assert response.value.status == 202, response.value.text()
    return response.value.json()


def browser_test(folder):
    with_audio, without_audio, sound, picture = create_samples(folder)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE, wait_until="networkidle")
        expect(page.get_by_role("heading", level=1)).to_have_text("Station multimédia")
        expect(page.get_by_role("tab", name="YouTube")).to_have_attribute("aria-selected", "true")
        artifacts = os.getenv("TEST_SCREENSHOTS")
        if artifacts:
            page.screenshot(path=str(Path(artifacts) / "desktop.png"), full_page=True)
        axe_check(page)
        page.get_by_label("Lien YouTube").fill("https://example.org/not-youtube")
        page.get_by_role("button", name="Analyser").click()
        expect(page.locator("#youtube-error")).to_contain_text("lien valide")
        expect(page.get_by_label("Lien YouTube")).to_be_focused()
        page.get_by_role("tab", name="YouTube").focus()
        page.keyboard.press("ArrowRight")
        expect(page.get_by_role("tab", name="Convertir")).to_be_focused()
        assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle") == "solid"
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="Choisir un fichier")).to_be_focused()
        page.keyboard.press("Space")
        # Chrome headless n’ouvre pas d’interface native de sélection visible.
        page.locator("#media-file").set_input_files([])

        upload(page, with_audio)
        webm, restored = complete(page, "webm", folder)
        assert streams(webm) == {"video": "vp9", "audio": "opus"}
        extracted, _ = complete(page, "mp3", folder)
        assert streams(extracted) == {"audio": "mp3"}
        upload(page, without_audio)
        silent, _ = complete(page, "mkv", folder)
        assert streams(silent) == {"video": "h264"}
        upload(page, sound)
        expect(page.locator("#waveform")).to_be_visible(timeout=10000)
        expect(page.locator("#scope")).to_contain_text("Spectre")
        mp3, _ = complete(page, "mp3", folder)
        assert streams(mp3) == {"audio": "mp3"}
        upload(page, picture)
        expect(page.locator("#waveform")).to_be_hidden()
        expect(page.locator("#scope")).to_contain_text("Luminance")
        page.get_by_label("Format de sortie").select_option("jpg")
        expect(page.get_by_label("Fond JPEG")).to_be_visible()
        page.get_by_label("Fond JPEG").fill("#334b79")
        assert page.locator("#monitor").evaluate("(node) => getComputedStyle(node).backgroundColor") == "rgb(51, 75, 121)"
        axe_check(page)
        jpg, _ = complete(page, "jpg", folder)
        with Image.open(jpg) as result:
            assert result.mode == "RGB" and result.format == "JPEG"
            assert max(abs(value - expected) for value, expected in zip(result.getpixel((4, 4)), (51, 75, 121))) <= 4
        print("Fichiers locaux : vidéo avec audio, vidéo silencieuse, extraction MP3, WAV vers MP3 et PNG vers JPEG.")

        maximum = int(page.locator("body").get_attribute("data-max-mb"))
        assert maximum <= 8, "Lancez l’instance de test avec MAX_INPUT_MB=2."
        oversized = b"x" * (maximum * 1048576 + 1)
        page.locator("#media-file").set_input_files({"name": "grand.png", "mimeType": "image/png", "buffer": oversized})
        expect(page.locator("#convert-error")).to_contain_text(f"limite de {maximum} Mio")
        too_big = page.request.post(
            f"{BASE}/api/source/upload/",
            headers={"X-CSRFToken": next(c["value"] for c in page.context.cookies() if c["name"] == "csrftoken")},
            multipart={"file": {"name": "grand.png", "mimeType": "image/png", "buffer": oversized}},
        )
        assert too_big.status == 413, (too_big.status, too_big.text())
        outsider = browser.new_context()
        assert outsider.request.get(f"{BASE}/api/jobs/{restored['id']}/download/").status == 404
        outsider.close()

        remote_import(page, "http://127.0.0.1/private")
        expect(page.locator("#convert-error")).to_contain_text("adresses locales")
        direct = os.getenv("TEST_DIRECT_URL")
        if direct:
            remote_job = remote_import(page, direct)
            expect(page.locator("#monitor-status")).to_have_text("Source analysée", timeout=30000)
            assert page.request.get(f"{BASE}/api/jobs/{remote_job['id']}/").json()["info"]["type"] == "image"
            remote_file, _ = complete(page, "png", folder)
            with Image.open(remote_file) as image:
                assert image.format == "PNG"
            print("URL directe : image publique importée, convertie et téléchargée.")
        print("Cas d’erreur : lien YouTube invalide, adresse interne, fichier trop volumineux et accès intersession refusés.")

        mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=1)
        mobile.goto(BASE, wait_until="networkidle")
        if artifacts:
            mobile.screenshot(path=str(Path(artifacts) / "mobile.png"), full_page=True)
        mobile.get_by_role("tab", name="Convertir").tap()
        assert mobile.evaluate("document.documentElement.scrollWidth === innerWidth")
        left = mobile.locator(".workspace-grid .work-panel").bounding_box()
        right = mobile.locator(".preview-panel").bounding_box()
        assert right["y"] >= left["y"] + left["height"]
        expect(mobile.get_by_role("button", name="Choisir un fichier")).to_be_visible()
        axe_check(mobile)
        print("Bureau et mobile : onglets, clavier, focus, ordre des zones et audit axe.")
        assert not errors, errors
        browser.close()


@contextmanager
def managed_services():
    processes = []
    try:
        if os.getenv("TEST_MANAGE_SERVER") == "1":
            address = urlsplit(BASE)
            host, port = address.hostname, address.port
            with socket.socket() as check:
                # Vérifie qu’un autre serveur n’occupe pas le port de test.
                check.bind((host, port))
            server = subprocess.Popen([sys.executable, "manage.py", "runserver", f"{host}:{port}", "--noreload"])
            processes.append(server)
            deadline = time.monotonic() + 20
            while True:
                try:
                    with socket.create_connection((host, port), timeout=0.25):
                        break
                except OSError:
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Le serveur de test ne démarre pas.") from None
                    time.sleep(0.1)
        if os.getenv("TEST_MANAGE_WORKER") == "1":
            processes.append(subprocess.Popen([sys.executable, "manage.py", "media_worker"]))
        yield
    finally:
        for process in reversed(processes):
            process.terminate()
            process.wait(timeout=20)


if __name__ == "__main__":
    with TemporaryDirectory() as temporary, managed_services():
        browser_test(Path(temporary))
