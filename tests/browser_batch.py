"""Vérifie le lot et les fichiers téléchargés depuis Chromium."""
import io
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, FFMPEG, FFPROBE, managed_services, streams


def smoke(folder):
    directory = folder / "Dossier"
    nested = directory / "Sous-dossier"
    nested.mkdir(parents=True)
    for path in (nested / "meme.png", folder / "meme.png", folder / "Autre" / "meme.png"):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (36, 24), "purple").save(path)
    video = folder / "banc.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=128x72:rate=24",
                    "-t", "1", "-c:v", "libx264", str(video)], check=True)
    public = os.getenv("TEST_DIRECT_URL")
    links = ["http://127.0.0.1/fichier", "lien incorrect"]
    if public:
        links += [public, f"{public}#doublon"]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 1280, "height": 800}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE, wait_until="networkidle")
        page.get_by_role("tab", name="Convertir").focus()
        page.keyboard.press("ArrowRight")
        expect(page.get_by_role("tab", name="Traitement par lot")).to_be_focused()
        assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle") == "solid"
        expect(page.get_by_role("heading", name="Composer le lot")).to_be_visible()
        rows = page.locator("#batch-items > li")
        page.locator("#batch-folder").set_input_files(directory)
        expect(rows).to_have_count(1, timeout=10000)
        expect(rows.first).to_contain_text("Dossier/Sous-dossier/meme.png")
        expect(page.locator("#batch-files-button")).to_be_enabled()
        page.locator("#batch-files").set_input_files([folder / "meme.png", folder / "Autre" / "meme.png", video])
        for _ in range(2):
            page.get_by_role("button", name="Conserver les deux").first.click(timeout=10000)
        expect(rows).to_have_count(4, timeout=10000)
        page.get_by_text("Coller des liens", exact=True).click()
        page.get_by_role("textbox", name="Une adresse YouTube ou directe par ligne").fill("\n".join(links))
        page.get_by_role("button", name="Ajouter les liens").click()
        expect(rows).to_have_count(4 + len(links), timeout=10000)
        ready = 5 if public else 4
        launch = page.get_by_role("button", name=f"Convertir {ready} fichiers")
        expect(launch).to_be_enabled(timeout=40000)
        expect(rows.filter(has_text="une URL HTTP ou HTTPS")).to_have_count(1)
        expect(rows.filter(has_text="127.0.0.1")).to_contain_text("adresses locales")
        if public:
            expect(rows.filter(has_text="Lien en double")).to_have_count(1)
        page.locator("#batch-common-format").select_option("mp4")
        page.locator("#batch-apply").get_by_label("Artiste").fill("Artiste commun")
        page.locator("#batch-apply").get_by_label("Album").fill("Album commun")
        page.get_by_role("button", name="Appliquer à tous les éléments compatibles").click()
        expect(page.locator("#batch-apply button")).to_be_enabled()
        expect(rows.filter(has_text="banc.mp4")).to_contain_text("MP4")
        expect(rows.filter(has_text="meme.png").first).to_contain_text("WebP")
        launch.click()
        page.get_by_role("tab", name="YouTube").click()
        page.get_by_role("tab", name="Traitement par lot").click()
        expect(page.get_by_role("tab", name="Traitement par lot")).to_have_attribute("aria-selected", "true")
        expect(rows.get_by_role("link", name="Télécharger", exact=True)).to_have_count(ready, timeout=50000)
        expect(rows.filter(has_text="127.0.0.1").get_by_role("button", name="Relancer")).to_be_enabled()

        with page.expect_download() as downloaded:
            rows.filter(has_text="banc.mp4").get_by_role("link", name="Télécharger", exact=True).click()
        output = folder / "downloaded.mp4"
        downloaded.value.save_as(output)
        assert streams(output)["video"] == "h264"
        tags = json.loads(subprocess.check_output([FFPROBE, "-v", "error", "-show_entries", "format_tags=artist,album",
                                                   "-of", "json", str(output)]))["format"]["tags"]
        assert tags == {"artist": "Artiste commun", "album": "Album commun"}

        with page.expect_download() as downloaded:
            page.get_by_role("link", name="Télécharger l’archive ZIP").click()
        zipped = folder / "lot.zip"
        downloaded.value.save_as(zipped)
        with ZipFile(zipped) as archive:
            names = archive.namelist()
            assert {"Dossier/Sous-dossier/meme.webp", "meme.webp", "meme (2).webp", "banc.mp4"}.issubset(names), names
            for name in (entry for entry in names if entry.endswith(".webp")):
                with Image.open(io.BytesIO(archive.read(name))) as decoded:
                    assert decoded.format == "WEBP"
        page.set_viewport_size({"width": 390, "height": 830})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        expect(page.get_by_role("link", name="Télécharger l’archive ZIP")).to_be_visible()
        page.reload(wait_until="networkidle")
        expect(rows).to_have_count(0)
        expect(page.locator("#batch-apply")).to_be_hidden()
        expect(page.locator("#batch-common #output-location")).to_be_visible()
        expect(page.locator("#tasks")).to_be_hidden()
        assert not errors, errors
        browser.close()
        print("Lot vérifié sur bureau et mobile. Dossier, homonymes, URL, erreur isolée, ZIP et lot vierge après rechargement.")


if __name__ == "__main__":
    with TemporaryDirectory() as temporary, managed_services():
        smoke(Path(temporary))
