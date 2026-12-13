"""Vérifie les réponses YouTube simulées, la reprise et la compatibilité du gabarit."""
import os
import re
from uuid import UUID

from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, managed_services


def verify(page, legacy_markup):
    console = []
    page.on("pageerror", lambda error: console.append(str(error)))
    page.on("console", lambda message: console.append(message.text) if message.type == "error" else None)
    errors = ["Cette vidéo dure 10 h 00 min 01 s. La limite est de 10 h.",
              "MediaSmith n’a pas pu déterminer la durée de ce média. Essayez un autre lien.", ""]
    detected = {}

    def submit(route):
        assert re.fullmatch(r"https://youtu.be/[\w-]{11}\?si=partage", route.request.post_data_json["url"])
        identity = str(UUID(int=len(detected) + 1))
        error = errors[len(detected)]
        queued = {"id": identity, "kind": "youtube", "state": "queued", "stage": "queued", "progress": None,
                  "title": "Lien YouTube", "error": "", "info": {}, "result": {}}
        state = "error" if error else "ready"
        info = {} if error else {"type": "youtube", "title": "Mire YouTube", "duration": 19,
                                 "video": True, "audio": True, "qualities": [720, 360],
                                 "audio_tracks": [
                                     {"id": "yt:en", "language": "en", "number": 1, "codec": "opus", "channels": 2},
                                     {"id": "yt:fr", "language": "fr", "number": 2, "codec": "aac", "channels": 2, "default": True},
                                 ]}
        detected[identity] = {**queued, "state": state, "stage": state, "error": error, "info": info}
        route.fulfill(status=202, json=queued)

    def poll(route):
        ids = route.request.url.split("?ids=")[1].split(",")
        route.fulfill(json={"jobs": [detected[identity] for identity in ids]})

    def preview(route):
        body = route.request.post_data_json
        assert body["mode"] == "both" and body["audio_tracks"] == ["yt:en", "yt:fr"]
        assert body["audio_default"] == "yt:fr" and body["start"] == "0"
        identity = str(UUID(int=80))
        job = {"id": identity, "kind": "preview", "state": "queued", "stage": "queued", "title": "Aperçu",
               "progress": None, "info": {}, "result": {}, "error": ""}
        detected[identity] = {**job, "state": "cancelled", "stage": "cancelled"}
        route.fulfill(status=202, json=job)

    if legacy_markup:
        def old_wrapper(route):
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace(' id="youtube-settings"', ""))
        page.route(BASE + "/", old_wrapper)
    page.route("**/api/source/youtube/", submit)
    page.route("**/api/jobs/*/preview/create/", preview)
    page.route(re.compile(r"/api/jobs/\?ids="), poll)
    page.route("**/api/jobs/*/plan/", lambda route: route.fulfill(json={"format": "mp4", "duration": 19,
                                                                       "audio": True, "source": {}}))
    page.goto(BASE, wait_until="networkidle")
    field = page.get_by_label("Lien YouTube", exact=True)
    button = page.get_by_role("button", name="Analyser")
    error_box = page.locator("#youtube-error")
    controls = page.locator("#youtube-controls")
    expect(controls).to_be_hidden()

    for index, error in enumerate(errors):
        field.fill(f"https://youtu.be/fixture00{index:02}?si=partage")
        button.click()
        if error:
            expect(error_box).to_have_text(error)
            page.locator('.language-switch button[lang="en"]').click()
            expect(error_box).to_contain_text("10 h 00 min 01 s long" if index == 0 else "could not determine")
            page.locator('.language-switch button[lang="fr"]').click()
            expect(field).to_have_attribute("aria-invalid", "true")
            expect(controls).to_be_hidden()
        else:
            expect(page.locator("#media-title")).to_have_text("Mire YouTube")
            expect(error_box).to_have_text("")
            expect(controls).to_be_visible()
            expect(page.locator("#youtube-controls + #youtube-output-location:has(#output-location) + #youtube-export-options > #youtube-trim-panel")).to_be_visible()
            expect(page.locator("#yt-height option")).to_have_text(["Meilleure disponible", "720p", "360p"])
            expect(page.locator("#yt-launch")).to_be_enabled()
        expect(button).to_be_enabled()

    for tab in ("Convertir", "Traitement par lot", "YouTube", "Traitement par lot", "Convertir", "YouTube"):
        page.get_by_role("tab", name=tab).click()
    expect(page.locator("#media-title")).to_have_text("Mire YouTube")
    audios = page.get_by_role("group", name="Pistes audio")
    mode = page.locator("#yt-mode")
    expect(audios.get_by_role("checkbox", name=re.compile("français"))).to_be_checked()
    mode.select_option("video")
    expect(audios).to_be_hidden()
    mode.select_option("audio")
    expect(audios.get_by_role("radio")).to_have_count(2)
    mode.select_option("both")
    audios.get_by_role("checkbox", name=re.compile("anglais")).check()
    page.locator('.language-switch button[lang="en"]').click()
    expect(page.locator("#media-title")).to_have_text("Mire YouTube")
    expect(page.locator("#yt-height option").first).to_have_text("Best available")
    expect(page.get_by_role("group", name="Audio tracks").get_by_role(
        "checkbox", name=re.compile("French"))).to_be_checked()
    page.locator('.language-switch button[lang="fr"]').click()
    page.get_by_role("button", name="Prévisualiser le résultat").click()
    expect(page.locator("#sample-panel").get_by_role("status").first).to_have_text("Traitement annulé.")
    page.wait_for_load_state("networkidle")
    assert not console, console


if __name__ == "__main__":
    with managed_services(), sync_playwright() as playwright:
        with playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE")) as browser:
            for legacy in (False, True):
                page = browser.new_page()
                verify(page, legacy)
                page.close()
    print("YouTube simulé : reprise après erreur, deux gabarits, modes audio et transmission des pistes à l’aperçu.")
