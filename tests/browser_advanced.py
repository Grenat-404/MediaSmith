"""Vérification des réglages d’export et du résultat sur bureau et sur mobile."""

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_smoke import FFMPEG, FFPROBE, axe_check, managed_services, upload

CAPTIONS = """1
00:00:07,500 --> 00:00:12,000
Début chevauchant

2
00:00:20,000 --> 00:00:22,750
Réplique intérieure

3
00:00:40,250 --> 00:00:45,000
Fin chevauchante
"""


def create_samples(folder):
    source = folder / "test-extrait.mp4"
    subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=20",
                    "-f", "lavfi", "-i", "sine=frequency=440:r=48000", "-t", "48", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", str(source)], check=True)
    captions = folder / "fr.srt"
    captions.write_text(CAPTIONS, encoding="utf-8")
    cover = folder / "pochette.jpg"
    Image.new("RGB", (72, 72), (180, 90, 50)).save(cover)
    return source, captions, cover


def edit_controls(page, source):
    page.get_by_role("tab", name="Convertir").click()
    upload(page, source)
    page.get_by_label("Format de sortie").select_option("mp4")
    form = page.locator("#convert-options")
    form.get_by_text("Découper un extrait", exact=True).click()
    form.get_by_label("Exporter uniquement la sélection").check()
    return form


def prepare_clip(form, start, end):
    form.locator('[data-field="start"]').fill(start)
    form.locator('[data-field="end"]').fill(end)


def check_desktop(page, source, captions, cover, folder):
    form = edit_controls(page, source)
    slider = form.get_by_role("slider", name="Poignée de début")
    slider.focus()
    slider.press("ArrowRight")
    expect(slider).to_be_focused()
    video = page.locator('#monitor-playback [data-field="video"]')
    expect(video).to_be_visible()
    video.evaluate("(player) => { player.muted = true; player.currentTime = 10; }")
    mark_start = form.get_by_role("button", name="Définir le début ici")
    expect(mark_start).to_be_enabled()
    mark_start.click()
    expect(form.locator('[data-field="start"]')).to_have_value(re.compile(r"10"))
    prepare_clip(form, "00:10", "00:10,600")
    form.get_by_role("button", name="Lire la sélection").click()
    expect(video).to_have_js_property("paused", True, timeout=10000)
    assert abs(video.evaluate("(media) => media.currentTime") - 10.6) < 0.05
    prepare_clip(form, "00:10", "00:42")
    expect(form.locator('[data-field="trim-length"]')).to_contain_text(re.compile(r"32|0:32"))
    form.get_by_text("Compresser vers une taille cible", exact=True).click()
    form.get_by_role("switch", name="Activer la compression ciblée").check()
    form.get_by_label("Plafond par fichier").select_option("custom")
    form.get_by_label("Taille personnalisée (Mio)").fill("0.01")
    button = form.locator("#convert-launch")
    expect(button).to_be_disabled()
    expect(form.locator('[data-summary="error"]')).to_contain_text("Augmentez la taille")
    form.get_by_label("Plafond par fichier").select_option("10")
    form.get_by_text("Métadonnées et pochette", exact=True).click()
    form.get_by_label("Pochette", exact=True).select_option("set")
    form.get_by_label("Image de pochette").set_input_files(cover)
    form.get_by_text("Sous-titres", exact=True).click()
    form.get_by_label("Importer des sous-titres").set_input_files(captions)
    form.locator('[data-field="subtitle-imports"] input').fill("fr")
    form.get_by_label("Sortie des sous-titres").select_option("soft")
    expect(button).to_have_text(re.compile(r"Compresser.+10\s+Mio"))
    expect(form.locator('[data-summary="output"]')).to_contain_text("MP4")
    expect(form.locator('[data-summary="limit"]')).to_contain_text(re.compile(r"10\s+Mio"))
    expect(button).to_be_enabled()
    with page.expect_response("**/launch/") as response:
        button.click()
    assert response.value.status == 202, response.value.text()
    identity = response.value.json()["id"]
    row = page.locator(f'[data-job="{identity}"]')
    expect(row.locator(".task-state")).to_have_text("Terminé", timeout=60000)
    with page.expect_download() as downloaded:
        row.get_by_role("link", name="Télécharger", exact=True).click()
    result = folder / "extrait.mp4"
    downloaded.value.save_as(result)
    payload = json.loads(subprocess.check_output([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(result)]))
    assert abs(float(payload["format"]["duration"]) - 32) < 0.12
    assert any(stream["disposition"]["attached_pic"] for stream in payload["streams"])
    assert any(stream["codec_name"] == "mov_text" and stream["tags"]["language"] == "fra" for stream in payload["streams"])
    assert result.stat().st_size <= 10 * 1024**2


def check_mobile(page, source, folder):
    form = edit_controls(page, source)
    prepare_clip(form, "00:10,250", "00:42,250")
    page.get_by_label("Format de sortie").select_option("mp3")
    button = form.locator("#convert-launch")
    expect(button).to_have_text(re.compile(r"Exporter.+32.+MP3"))
    expect(form.locator('[data-summary="output"]')).to_contain_text("MP3")
    assert page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
    expect(button).to_be_enabled()
    axe_check(page)
    if os.getenv("TEST_SCREENSHOTS"):
        page.screenshot(path=str(Path(os.environ["TEST_SCREENSHOTS"]) / "advanced-mobile.png"), full_page=True)
    with page.expect_response("**/launch/") as response:
        button.click()
    assert response.value.status == 202, response.value.text()
    row = page.locator(f'[data-job="{response.value.json()["id"]}"]')
    expect(row.locator(".task-state")).to_have_text("Terminé", timeout=60000)
    with page.expect_download() as downloaded:
        row.get_by_role("link", name="Télécharger", exact=True).click()
    output = folder / "mobile.mp3"
    downloaded.value.save_as(output)
    payload = json.loads(subprocess.check_output([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(output)]))
    assert abs(float(payload["format"]["duration"]) - 32) < 0.12
    assert [track["codec_name"] for track in payload["streams"]] == ["mp3"]


if __name__ == "__main__":
    from browser_smoke import BASE

    with TemporaryDirectory() as work, managed_services(), sync_playwright() as playwright:
        folder = Path(work)
        source, captions, cover = create_samples(folder)
        browser = playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        try:
            desktop = browser.new_page(accept_downloads=True)
            desktop.goto(BASE, wait_until="networkidle")
            check_desktop(desktop, source, captions, cover, folder)
            mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, accept_downloads=True)
            mobile.goto(BASE, wait_until="networkidle")
            check_mobile(mobile, source, folder)
        finally:
            browser.close()
    print("Bureau : extrait de 32 s, plafond 10 Mio, sortie MP4 avec pochette et sous-titres. Mobile : résumé et bouton de l’extrait MP3.")
