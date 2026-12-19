"""Vérifie la traduction en place avec le serveur et le worker de test."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser_queue_output import make_sources
from browser_smoke import BASE, axe_check, managed_services, streams, upload


def switch(page, code):
    button = page.locator(f'.language-switch button[lang="{code}"]')
    button.press("Enter")
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(page.locator("html")).to_have_attribute("lang", code)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def station(context, folder):
    video, first, second = make_sources(folder)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script('window.showDirectoryPicker = async () => ({name: "Titre"})')
    page.goto(BASE, wait_until="networkidle")
    expect(page.locator("html")).to_have_attribute("lang", "fr")
    link = "https://example.com/fixture"
    page.locator("#youtube-url").fill(link)
    page.locator("#output-choose").click()
    expect(page.locator("#output-directory")).to_have_text("Titre")
    token = page.locator("body").get_attribute("data-page")
    switch(page, "en")
    expect(page.locator("#youtube-url")).to_have_value(link)
    expect(page.locator("#youtube-form button")).to_contain_text("Analyze")
    page.locator("#youtube-form button").click()
    expect(page.locator("#youtube-error")).to_contain_text("valid YouTube")
    switch(page, "fr")
    expect(page.locator("#youtube-error")).to_contain_text("lien valide")
    page.locator("#tab-convert").click()
    upload(page, video)
    form = page.locator("#convert-options")
    form.locator("#output-format").select_option("webm")
    form.locator("#convert-trim-panel summary").click()
    form.locator('[data-field="trim-enabled"]').check()
    start = form.locator('[data-field="start"]')
    start.fill("00:01,250")
    form.locator('[data-field="end"]').fill("00:15")
    player = page.locator('#monitor-playback [data-field="video"]')
    expect(player).to_be_visible()
    player.evaluate("video => { video.muted = true; video.currentTime = 3; }")
    page.wait_for_function("document.querySelector('#monitor-playback video').currentTime >= 2.9")
    switch(page, "en")
    assert player.evaluate("video => Math.abs(video.currentTime - 3) < 0.1")
    expect(page.locator("#output-directory")).to_have_text("Titre")
    expect(start).to_have_value("00:01,250")
    expect(form.locator("#output-format")).to_have_value("webm")
    expect(page.locator("#media-title")).to_have_text(video.name)
    expect(page.locator("#media-properties")).to_contain_text("Resolution")
    expect(page.locator("#convert-launch")).to_contain_text("Export 00:00:13.750 as WEBM")
    with page.expect_response("**/launch/") as response:
        page.locator("#convert-launch").click()
    job = response.value.json()["id"]
    row = page.locator(f'[data-job="{job}"]')
    status = row.locator(".task-state")
    expect(status).to_contain_text("Converting", timeout=25000)
    switch(page, "fr")
    expect(status).to_contain_text("Conversion")
    switch(page, "en")
    expect(status).to_have_text("Complete", timeout=90000)
    with page.expect_download() as downloaded:
        page.locator("#output-reset").click()
        row.get_by_role("link", name="Download").click()
    result = folder / "result.webm"
    downloaded.value.save_as(result)
    assert streams(result)["video"] == "vp9"
    page.locator("#tab-batch").click()
    page.locator("#batch-files").set_input_files([first, second])
    expect(page.locator("#batch-launch")).to_have_text("Convert 2 files", timeout=30000)
    switch(page, "fr")
    expect(page.locator("#batch-launch")).to_have_text("Convertir 2 fichiers")
    switch(page, "en")
    expect(page.locator("#batch-items > li")).to_have_count(2)
    assert token == page.locator("body").get_attribute("data-page")
    page.set_viewport_size({"width": 390, "height": 844})
    for tab in ("batch", "youtube", "convert"):
        page.locator("#tab-" + tab).click()
        for code in ("fr", "en"):
            switch(page, code)
            assert page.evaluate("""() => [...document.querySelectorAll('button, summary')].every(
                e => !e.offsetWidth || e.scrollWidth <= e.clientWidth + 1)""")
    axe_check(page)
    page.reload(wait_until="networkidle")
    expect(page.locator("#tasks")).to_be_hidden()
    expect(page.locator("#monitor-message")).to_have_text("Waiting for source")
    expect(page.locator("#media-title")).to_be_empty()
    expect(page.locator("#youtube-url")).to_have_value("")
    expect(page.locator("#batch-items > li")).to_have_count(0)
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    with TemporaryDirectory() as work, managed_services(), sync_playwright() as playwright:
        profile = Path(work) / "profile"

        def open_session():
            return playwright.chromium.launch_persistent_context(
                profile, executable_path=os.getenv("BROWSER_EXECUTABLE"), headless=True,
                locale="en-US", viewport={"width": 1440, "height": 900}, accept_downloads=True,
            )

        with open_session() as browser:
            station(browser, Path(work))
        with open_session() as browser:
            reopened = browser.new_page()
            reopened.goto(BASE, wait_until="networkidle")
            expect(reopened.locator("html")).to_have_attribute("lang", "en")
            expect(reopened.locator("#tasks")).to_be_hidden()
            switch(reopened, "fr")
            expect(reopened.locator("#monitor-message")).to_have_text("En attente de source")
