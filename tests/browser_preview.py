"""Vérifie les aperçus, les pistes choisies et le ZIP avec un worker réel."""

import io
import json
import os
import random
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image, ImageChops
from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, FFMPEG, FFPROBE, axe_check, managed_services, upload


def sources(folder):
    picture = folder / "mire.png"
    pixels = random.Random(42).randbytes(360 * 240 * 3)
    Image.frombytes("RGB", (360, 240), pixels).save(picture)
    clip = folder / "bilingue.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000", "-t", "18",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-c:a", "aac",
                    "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra",
                    "-metadata:s:a:1", "handler_name=Version française",
                    "-disposition:a:0", "0", "-disposition:a:1", "default", str(clip)], check=True)
    return picture, clip


def export(page, trigger, endpoint, folder):
    with page.expect_response(lambda response: response.url.endswith(endpoint) and response.request.method == "POST") as pending:
        trigger.click()
    assert pending.value.status == 202, pending.value.text()
    identity = pending.value.json()["id"]
    row = page.locator(f'#task-list [data-job="{identity}"]')
    expect(row.locator(".task-state")).to_have_text("Terminé", timeout=60000)
    result = page.request.get(f"{BASE}/api/jobs/{identity}/").json()["result"]
    path = folder / f"{identity}.{result['format'].lower()}"
    path.write_bytes(page.request.get(BASE + result["url"]).body())
    return path, result


def inspect(path):
    return json.loads(subprocess.check_output([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]))


def picture_at(path, time):
    png = subprocess.check_output([FFMPEG, "-v", "error", "-ss", time, "-i", str(path), "-frames:v", "1",
                                   "-an", "-f", "image2pipe", "-vcodec", "png", "-"])
    with Image.open(io.BytesIO(png)) as image:
        return image.convert("RGB")


def frequency(path):
    pcm = subprocess.check_output([FFMPEG, "-v", "error", "-i", str(path), "-t", "1",
                                   "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"])
    from array import array

    samples = array("h")
    samples.frombytes(pcm)
    return sum(a <= 0 < b for a, b in zip(samples, samples[1:]))


def image_preview(page, picture, folder):
    upload(page, picture)
    page.get_by_label("Format de sortie").select_option("jpg")
    page.get_by_text("Options avancées", exact=True).click()
    page.locator('[name="quality"]').fill("20")
    trigger = page.get_by_role("button", name="Prévisualiser le résultat")
    assert page.locator("#task-list li").count() == 0
    _, result = export(page, trigger, "/preview/create/", folder)
    panel = page.locator("#sample-panel")
    comparison = panel.locator('[data-sample="comparison"]')
    expect(comparison).to_be_visible()
    expect(panel).to_contain_text("360 × 240")
    before = page.request.get(BASE + result["before_url"]).body()
    after = page.request.get(BASE + result["after_url"]).body()
    with Image.open(io.BytesIO(before)) as first, Image.open(io.BytesIO(after)) as second:
        assert first.size == second.size == (360, 240)
        assert ImageChops.difference(first.convert("RGB"), second.convert("RGB")).getbbox()
    slider = page.get_by_role("slider", name="Comparer avant et après")
    canvas = comparison.locator('[data-sample="canvas"]')
    slider.press("Home")
    result_view = canvas.screenshot()
    slider.press("End")
    expect(slider).to_have_attribute("aria-valuetext", "100 % d’image source")
    with Image.open(io.BytesIO(result_view)) as result_image, Image.open(io.BytesIO(canvas.screenshot())) as source_image:
        width, height = result_image.size
        inside = (width // 4, height // 4, width * 3 // 4, height * 3 // 4)
        assert ImageChops.difference(result_image.crop(inside), source_image.crop(inside)).getbbox()
    page.get_by_label("Zoom").select_option("2")
    assert canvas.evaluate("(node) => node.offsetWidth > node.parentElement.clientWidth")
    page.locator('[name="quality"]').fill("50")
    expect(panel.get_by_role("status").first).to_have_text("Aperçu à actualiser")
    axe_check(page)
    if os.getenv("TEST_SCREENSHOTS"):
        panel.screenshot(path=str(Path(os.environ["TEST_SCREENSHOTS"]) / "apercu-comparaison.png"))
    outsider = page.context.browser.new_context()
    assert outsider.request.get(BASE + result["after_url"]).status == 404
    outsider.close()


def audio_preview(page, clip, folder):
    upload(page, clip)
    page.get_by_label("Format de sortie").select_option("mkv")
    tracks = page.get_by_role("group", name="Pistes audio")
    english = tracks.get_by_role("checkbox", name=re.compile("anglais"))
    french = tracks.get_by_role("checkbox", name=re.compile("français"))
    expect(french).to_be_checked()
    expect(english).not_to_be_checked()
    page.locator("#convert-options").get_by_text("Découper un extrait", exact=True).click()
    page.locator('#convert-options [data-field="start"]').fill("3")
    page.locator('#convert-options [data-field="end"]').fill("16")
    player = page.locator('#monitor-playback [data-field="video"]')
    expect(player).to_be_visible()
    expect(page.get_by_role("button", name="Lire la sélection")).to_be_enabled(timeout=10000)
    player.evaluate("(media) => { media.currentTime = 4; }")
    page.locator('#sample-panel [data-sample="timing"] summary').click()
    page.get_by_role("button", name="Utiliser la position du lecteur").click()
    expect(page.get_by_label("Point de départ")).to_have_value("00:00:04")
    samples = []
    for language in ("anglais", "français"):
        preview, result = export(page, tracks.get_by_role("button", name=re.compile(f"Écouter .*{language}")),
                                 "/preview/create/", folder)
        assert result["start"] == 4 and result["duration"] == 10, result
        samples.append(frequency(preview))
    assert abs(samples[0] - 440) < 30 and abs(samples[1] - 880) < 30, samples
    english.check()
    french.uncheck()
    page.get_by_label("Point de départ").fill("13")
    advanced = page.locator("#advanced")
    if advanced.get_attribute("open") is None:
        advanced.locator("summary").click()
    advanced.locator('[name="height"]').fill("120")
    sample, result = export(page, page.get_by_role("button", name="Prévisualiser le résultat"), "/preview/create/", folder)
    media = inspect(sample)
    assert result["start"] == 13 and result["duration"] == 3, result
    assert abs(float(media["format"]["duration"]) - 3) < 0.15
    assert next(stream["height"] for stream in media["streams"] if stream["codec_type"] == "video") == 120
    assert abs(frequency(sample) - 440) < 30
    expect(page.locator("#sample-panel").get_by_role("link", name="Télécharger l’aperçu")).to_be_visible()
    captions = folder / "mire.srt"
    captions.write_text("1\n00:00:13,250 --> 00:00:15,000\nAPERCU SOUS-TITRE\n", encoding="utf-8")
    form = page.locator("#convert-options")
    form.get_by_text("Sous-titres", exact=True).click()
    form.get_by_label("Importer des sous-titres").set_input_files(captions)
    expect(form.locator('[data-field="subtitle-imports"]')).to_contain_text(captions.name)
    form.get_by_label("Sortie des sous-titres").select_option("burn")
    burned, _ = export(page, page.get_by_role("button", name="Prévisualiser le résultat"), "/preview/create/", folder)
    assert ImageChops.difference(picture_at(sample, "0.8"), picture_at(burned, "0.8")).getbbox()
    assert all(stream["codec_type"] != "subtitle" for stream in inspect(burned)["streams"])
    form.get_by_label("Sortie des sous-titres").select_option("")
    french.check()
    default = tracks.get_by_label("Piste audio par défaut")
    default.select_option(default.locator("option").filter(has_text="français").get_attribute("value"))
    expect(page.locator('#convert-options [data-summary="output"]')).to_contain_text("2 pistes audio · français par défaut")
    output, _ = export(page, page.locator("#convert-launch"), "/launch/", folder)
    audio = [stream for stream in inspect(output)["streams"] if stream["codec_type"] == "audio"]
    assert [(stream["tags"]["language"], stream["disposition"]["default"]) for stream in audio] == [("eng", 0), ("fra", 1)]
    page.get_by_label("Format de sortie").select_option("mp3")
    expect(tracks.get_by_role("radio")).to_have_count(2)
    expect(tracks.get_by_role("radio", name=re.compile("français"))).to_be_checked()
    output, _ = export(page, page.locator("#convert-launch"), "/launch/", folder)
    assert [stream["codec_type"] for stream in inspect(output)["streams"]] == ["audio"]
    assert abs(frequency(output) - 880) < 30


def batch_preview(page, browser, picture, clip):
    mono = picture.parent / "anglais.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-i", str(clip), "-map", "0:v", "-map", "0:a:0",
                    "-c", "copy", str(mono)], check=True)
    page.get_by_role("tab", name="Traitement par lot").click()
    page.locator("#batch-files").set_input_files([picture, clip, mono])
    launch = page.get_by_role("button", name="Convertir 3 fichiers")
    expect(launch).to_be_enabled(timeout=40000)
    page.get_by_label("Langue audio préférée").select_option("fra")
    page.get_by_role("button", name="Appliquer à tous les éléments compatibles").click()
    rows = page.locator("#batch-items > li")
    expect(rows.filter(has_text=mono.name)).to_contain_text("français indisponible. Piste proposée")
    rows.filter(has_text=picture.name).get_by_role("button", name="Aperçu du résultat").click()
    preview = rows.locator("#sample-panel").get_by_role("button", name="Prévisualiser le résultat")
    with page.expect_response("**/api/batch/change/**") as response:
        preview.click()
    assert response.value.status == 202, response.value.text()
    expect(rows.locator("#sample-panel")).to_contain_text("Aperçu prêt", timeout=30000)
    launch.click()
    expect(page.locator("#batch-counts")).to_contain_text("3 sur 3 terminés", timeout=60000)
    assert "0 en cours · 0 en attente · 0 en erreur" in page.locator("#batch-counts").inner_text()
    with page.expect_download(timeout=60000) as downloaded:
        page.get_by_role("link", name="Télécharger l’archive ZIP").click()
    with ZipFile(downloaded.value.path()) as archive:
        assert len(archive.namelist()) == 3
    expect(page.locator("#task-list li").filter(has_text="mediasmith-lot.zip")).to_contain_text("Terminé")
    page.reload(wait_until="networkidle")
    expect(page.locator("#tasks")).to_be_hidden()
    expect(page.locator("#sample-panel")).to_be_hidden()
    expect(page.locator("#batch-items > li")).to_have_count(0)
    mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    mobile.goto(BASE + "/#convertir", wait_until="networkidle")
    upload(mobile, picture)
    expect(mobile.get_by_role("button", name="Prévisualiser le résultat")).to_be_visible()
    assert mobile.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
    axe_check(mobile)
    mobile.close()


if __name__ == "__main__":
    with TemporaryDirectory() as work, managed_services(), sync_playwright() as playwright:
        folder = Path(work)
        picture, clip = sources(folder)
        with playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE")) as browser:
            page = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            page.goto(BASE + "/#convertir", wait_until="networkidle")
            image_preview(page, picture, folder)
            audio_preview(page, clip, folder)
            batch_preview(page, browser, picture, clip)
    print("Comparaison et zoom, extraits de 440/880 Hz, coupe, pistes et disposition, lot, ZIP, F5 et mobile vérifiés.")
