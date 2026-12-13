"""Vérifie l’isolation des chargements tout en laissant tourner le worker."""
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, FFMPEG, axe_check, create_samples, managed_services, remote_import, upload


def blank(page):
    expect(page.locator("#queue-link")).to_be_hidden()
    expect(page.locator("#tasks")).to_be_hidden()
    expect(page.locator("#task-list > li")).to_have_count(0)
    expect(page.locator("#media-title")).to_have_text("")
    expect(page.locator("#media-preview")).not_to_have_attribute("src", re.compile(".+"))
    expect(page.locator("#media-properties > div")).to_have_count(0)
    expect(page.locator("#youtube-url")).to_have_value("")
    expect(page.locator("#direct-url")).to_have_value("")
    expect(page.locator("#youtube-error")).to_have_text("")
    expect(page.locator("#convert-error")).to_have_text("")
    expect(page.locator("#batch-items > li")).to_have_count(0)
    expect(page.locator("#audio-preview")).not_to_have_attribute("src", re.compile(".+"))
    assert page.locator("#media-file").evaluate("(input) => input.files.length") == 0


def launch(page, output):
    page.get_by_label("Format de sortie").select_option(output)
    with page.expect_response("**/launch/") as response:
        page.locator("#convert-launch").click()
    assert response.value.status == 202
    job = response.value.json()
    assert job["state"] == "queued"
    expect(page.locator("#queue-link")).to_be_visible()
    return job


def wait_state(page, identity, state):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        job = page.request.get(f"{BASE}/api/jobs/{identity}/").json()
        if job["state"] == state:
            return job
        assert job["state"] in {"queued", "running"}, job
        time.sleep(0.25)
    raise AssertionError(f"L’export {identity} n’a pas atteint l’état {state} sur le serveur.")


def check_empty_layout(page):
    page.get_by_role("tab", name="YouTube").click()
    expect(page.locator("#monitor-message")).to_have_text("En attente de source")
    expect(page.locator("#youtube-controls")).to_be_hidden()
    expect(page.locator("#youtube-output-location #output-location")).to_be_visible()
    expect(page.get_by_text("Téléchargez uniquement les contenus", exact=False)).to_have_count(0)
    field = page.get_by_label("Lien YouTube").bounding_box()
    analyse = page.get_by_role("button", name="Analyser").bounding_box()
    assert abs(field["y"] - analyse["y"]) <= 1 and analyse["x"] >= field["x"] + field["width"]
    page.get_by_role("tab", name="Traitement par lot").click()
    for action in ["Ajouter des fichiers", "Ajouter un dossier", "Coller des liens"]:
        expect(page.get_by_role("button", name=action)).to_be_visible()
    expect(page.locator("#batch-apply")).to_be_hidden()
    expect(page.locator("#batch-common #output-location")).to_be_visible()
    expect(page.locator("#batch-items > li")).to_have_count(0)


def verify(browser, folder):
    source, _, _, picture = create_samples(folder)
    portrait = folder / "Portrait.mp4"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=240x426",
                    "-t", "1", "-c:v", "libx264", str(portrait)], check=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    first = context.new_page()
    first.goto(BASE, wait_until="networkidle")
    blank(first)
    check_empty_layout(first)
    first.get_by_role("tab", name="YouTube").click()
    first.get_by_label("Lien YouTube").fill("https://example.org/brouillon")
    first.get_by_role("tab", name="Convertir").click()
    upload(first, source)
    old = launch(first, "webm")
    expect(first.locator("#convert-format-field + #convert-output-location:has(#output-location) + #convert-export-settings > #advanced")).to_be_visible()
    first.get_by_role("tab", name="YouTube").click()
    expect(first.get_by_label("Lien YouTube")).to_have_value("https://example.org/brouillon")
    expect(first.locator(f'[data-job="{old["id"]}"]')).to_be_visible()
    first.get_by_role("tab", name="Convertir").click()
    expect(first.locator("#media-title")).to_have_text(source.name)

    second = context.new_page()
    second.goto(BASE + "/#lot", wait_until="networkidle")
    blank(second)
    expect(second.locator("#batch-items > li")).to_have_count(0)
    second.locator("#batch-files").set_input_files(picture)
    batch_rows = second.locator("#batch-items > li")
    expect(batch_rows).to_have_count(1)
    row = batch_rows.filter(has_text=picture.name)
    # La ligne apparaît dès la mise en file. « Prêt » confirme l'analyse et les formats disponibles.
    expect(row.locator(".batch-row-state")).to_have_text("Prêt", timeout=30000)
    expect(second.locator("#batch-common")).to_be_visible()
    expect(second.locator("#batch-apply").get_by_label("Artiste")).to_be_visible()
    expect(second.locator("#batch-apply").get_by_label("Album")).to_be_hidden()
    second.reload(wait_until="networkidle")
    blank(second)
    expect(second.locator("#batch-items > li")).to_have_count(0)
    expect(first.locator("#media-title")).to_have_text(source.name)
    expect(first.locator(f'[data-job="{old["id"]}"]')).to_be_visible()

    before_reload = launch(first, "webm")
    wait_state(first, before_reload["id"], "running")
    first.reload(wait_until="networkidle")
    blank(first)
    expect(first.locator("#monitor-message")).to_have_text("En attente de source")
    stale = wait_state(first, before_reload["id"], "done")
    blank(first)

    def append_old_job(route):
        response = route.fetch()
        data = response.json()
        data["jobs"].append(stale)
        route.fulfill(response=response, json=data)

    first.route(re.compile(r"/api/jobs/\?ids="), append_old_job)
    upload(first, portrait)
    assert first.locator("#media-preview").evaluate("(image) => getComputedStyle(image).objectFit") == "contain"
    assert first.locator("#monitor").bounding_box()["height"] <= 900 * .54 + 1
    new = launch(first, "mp4")
    expect(first.locator(f'[data-job="{new["id"]}"] .task-state')).to_have_text("Terminé", timeout=40000)
    expect(first.locator("#task-list > li")).to_have_count(1)
    expect(first.locator(f'[data-job="{before_reload["id"]}"]')).to_have_count(0)
    failure = remote_import(first, "http://127.0.0.1/test.mp4")
    failed_row = first.locator(f'[data-job="{failure["id"]}"]')
    expect(failed_row.locator(".task-detail")).to_contain_text("Les adresses locales")
    expect(failed_row.locator(".task-diagnostic pre")).to_be_hidden()
    failed_row.get_by_text("Détails techniques", exact=True).click()
    expect(failed_row.locator(".task-diagnostic pre")).to_contain_text("Étape : Téléchargement")
    with first.expect_response("**/api/source/url/") as retry_response:
        failed_row.get_by_role("button", name="Réessayer").click()
    assert retry_response.value.status == 202
    assert retry_response.value.json()["id"] != failure["id"]
    expect(first.get_by_role("button", name="Importer", exact=True)).to_be_enabled()
    upload(first, portrait)
    first.close()
    reopened = context.new_page()
    requests = []
    reopened.on("request", lambda request: requests.append(request.url) if "/api/" in request.url else None)
    reopened.goto(BASE + "/#convertir", wait_until="networkidle")
    blank(reopened)
    expect(reopened.get_by_role("tab", name="Convertir")).to_have_attribute("aria-selected", "true")
    expect(reopened.locator("#monitor-message")).to_have_text("En attente de source")
    assert not requests, requests
    upload(reopened, portrait)
    other_convert = context.new_page()
    other_convert.goto(BASE + "/#convertir", wait_until="networkidle")
    blank(other_convert)
    expect(reopened.locator("#media-title")).to_have_text(portrait.name)
    context.close()

    mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=1)
    mobile.goto(BASE, wait_until="networkidle")
    check_empty_layout(mobile)
    assert mobile.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
    axe_check(mobile)
    mobile.close()


if __name__ == "__main__":
    with TemporaryDirectory() as work, managed_services(), sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        try:
            verify(browser, Path(work))
        finally:
            browser.close()
    print("Navigation interne, rechargement pendant l’export, historique filtré, onglets isolés, portrait, diagnostic, relance et mobile vérifiés.")
