"""Vérification séparée sur une vidéo que l’utilisateur est autorisé à télécharger."""
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, FFPROBE, managed_services, streams


def verify(browser, url, folder):
    page = browser.new_page(accept_downloads=True)
    page.goto(BASE, wait_until="networkidle")
    page.get_by_label("Lien YouTube").fill(url)
    with page.expect_response("**/api/source/youtube/") as response:
        page.get_by_role("button", name="Analyser").click()
    assert response.value.status == 202, response.value.text()
    analysis = response.value.json()
    expect(page.locator("#monitor-status")).to_have_text(re.compile("Source analysée|Erreur"), timeout=90000)
    job = page.request.get(f"{BASE}/api/jobs/{analysis['id']}/").json()
    if job["state"] == "error":
        print(f"YouTube · analyse bloquée · {job['error']}")
        return False
    print(f"YouTube · source analysée · {job['info']['title']} · {job['info']['qualities']}")
    assert job["info"]["video"] and job["info"]["audio"]
    expect(page.locator("#media-preview")).to_be_visible()
    if 360 in job["info"]["qualities"]:
        page.get_by_label("Résolution maximale").select_option("360")
    summary = page.locator("#youtube-summary")
    expect(summary.locator('[data-summary="source"]')).not_to_be_empty()
    expect(summary.locator('[data-summary="output"]')).not_to_be_empty()
    page.locator("#yt-profile").select_option("mp4")
    editor = page.locator("#youtube-export-options")
    trim = bool(job["info"]["duration"] and job["info"]["duration"] >= 14)
    for mode, expected in [("both", {"video": "h264", "audio": "aac"}), ("video", {"video": "h264"}), ("audio", {"audio": "mp3"})]:
        page.locator("#yt-mode").select_option(mode)
        if mode == "audio":
            page.get_by_label("Format audio").select_option("mp3")
        if trim and mode == "both":
            editor.get_by_text("Découper un extrait", exact=True).click()
            editor.locator('[data-field="start"]').fill("00:10")
            editor.locator('[data-field="end"]').fill("00:14")
            expect(page.locator("#yt-launch")).to_have_text("Exporter 4 s en MP4")
        elif trim:
            editor.get_by_label("Exporter uniquement la sélection").uncheck()
        button = page.locator("#yt-launch")
        expect(button).to_be_enabled()
        print(f"YouTube · lancement {mode} · {button.inner_text()}", flush=True)
        with page.expect_response("**/launch/") as response:
            button.click()
        assert response.value.status == 202, response.value.text()
        row = page.locator(f'[data-job="{response.value.json()["id"]}"]')
        expect(row.locator(".task-state")).to_have_text(re.compile("Terminé|Erreur"), timeout=180000)
        if row.locator(".task-state").inner_text() == "Erreur":
            print(f"YouTube · {mode} · {row.locator('.task-detail').inner_text()}")
            return False
        with page.expect_download() as downloaded:
            row.get_by_role("link", name="Télécharger").click()
        target = folder / downloaded.value.suggested_filename
        downloaded.value.save_as(target)
        assert streams(target) == expected
        if trim and mode == "both":
            real = subprocess.check_output([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                                            "-of", "csv=p=0", str(target)], text=True)
            assert abs(float(real) - 4.0) < .15, real
        print(f"YouTube · {mode} · {expected}")
    return True


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Indiquez le lien d’une vidéo dont vous pouvez télécharger les pistes.")
    with TemporaryDirectory() as temporary, managed_services(), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        try:
            success = verify(browser, sys.argv[1], Path(temporary))
        finally:
            browser.close()
    raise SystemExit(0 if success else 2)
