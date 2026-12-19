"""Annule de vrais traitements et vérifie l’écriture des téléchargements par Chromium."""
import io
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, FFMPEG, axe_check, managed_services


def make_sources(folder):
    video = folder / "Conversion en cours.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=848x480:rate=30", "-t", "40",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "38", str(video)], check=True)
    awaiting = folder / "Image en attente.png"
    remaining = folder / "Image suivante.png"
    Image.new("RGB", (42, 30), "purple").save(awaiting)
    Image.new("RGB", (50, 36), "orange").save(remaining)
    return video, awaiting, remaining


def job_folder(identity):
    return Path(os.environ["MEDIASMITH_DATA"]) / "jobs" / UUID(identity).hex


def cancel(page, row, identity, control=None):
    pattern = f"**/api/jobs/{identity}/cancel/"
    held = []

    def handler(route):
        held.append(route)

    page.route(pattern, handler)
    with page.expect_request(pattern):
        (control or row.get_by_role("button", name="Annuler", exact=False)).press("Enter")
    expect(row.locator(".batch-row-state")).to_have_text("Annulation en cours…")
    assert held
    held.pop().continue_()
    page.unroute(pattern, handler)
    expect(row).to_have_attribute("data-state", "cancelled", timeout=20000)
    expect(row.locator(".batch-row-state")).to_have_text("Annulé")
    assert not list(job_folder(identity).iterdir())


def verify_cancellation(page, sources):
    page.locator("#batch-files").set_input_files(sources)
    rows = page.locator("#batch-items > li")
    launch = page.get_by_role("button", name="Convertir 3 fichiers")
    expect(launch).to_be_enabled(timeout=40000)
    running, awaiting, following = [rows.filter(has_text=path.name) for path in sources]
    running.get_by_text("Réglages", exact=True).click()
    running.get_by_label("Format de sortie").select_option("webm")
    running.get_by_role("button", name="Enregistrer").click()
    expect(launch).to_be_enabled(timeout=12000)
    with page.expect_response(lambda response: "/api/batch/change/" in response.url and
                             response.request.post_data_json.get("action") == "launch") as response:
        launch.click()
    by_name = {item["name"]: item for item in response.value.json()["items"]}
    entries = [by_name[path.name] for path in sources]
    active_id, queued_id, remaining_id = [entry["jobs"][-1] for entry in entries]
    original_active, original_queued = [job_folder(entry["jobs"][0]) / "source.bin" for entry in entries[:2]]
    expect(running).to_have_attribute("data-state", "running", timeout=15000)
    # Wait until FFmpeg has opened its log so this is a running conversion.
    deadline = time.monotonic() + 10
    while not (job_folder(active_id) / "engine.log").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert (job_folder(active_id) / "engine.log").exists()
    expect(page.locator(f'#task-list [data-job="{active_id}"] .task-state')).to_contain_text("Conversion")
    expect(awaiting).to_have_attribute("data-state", "queued")
    with page.expect_response(f"**/api/jobs/{queued_id}/cancel/") as cancelled:
        cancel(page, awaiting, queued_id)
    assert cancelled.value.json()["state"] == "cancelled"
    expect(running).to_have_attribute("data-state", "running")
    queue_control = page.locator(f'#task-list [data-job="{active_id}"]').get_by_role("button", name="Annuler", exact=False)
    with page.expect_response(f"**/api/jobs/{active_id}/cancel/") as requested:
        cancel(page, running, active_id, control=queue_control)
    assert requested.value.json()["state"] == "cancelling"
    assert original_active.stat().st_size == sources[0].stat().st_size
    assert original_queued.read_bytes() == sources[1].read_bytes()
    expect(following).to_have_attribute("data-state", "done", timeout=20000)
    result = page.request.get(f"{BASE}/api/jobs/{remaining_id}/").json()["result"]
    return following, result


def choose_before_launch(page):
    choose = page.get_by_role("button", name="Choisir un dossier…")
    expect(page.locator("#youtube-settings #output-location")).to_be_visible()
    expect(page.locator("#output-directory")).to_have_text("Téléchargements du navigateur")
    label = page.locator("#output-location-label").bounding_box()
    destination = page.locator("#output-directory").bounding_box()
    button = choose.bounding_box()
    assert label["x"] < destination["x"] < button["x"]
    assert abs(destination["y"] + destination["height"] / 2 - button["y"] - button["height"] / 2) < 10
    choose.press("Enter")
    expect(page.locator("#output-directory")).to_have_text("Atelier de test")
    for tab, settings in (("Convertir", "#convert-options"), ("YouTube", "#youtube-settings"),
                          ("Traitement par lot", "#batch-common")):
        page.get_by_role("tab", name=tab).click()
        expect(page.locator(f"{settings} #output-location")).to_be_visible()
        expect(page.locator("#output-directory")).to_have_text("Atelier de test")
        expect(page.locator("#tasks")).to_be_hidden()
        expect(page.locator("#queue-link")).to_be_hidden()
    expect(page.locator("#tasks #output-location")).to_have_count(0)


def verify_destination(page, following, result):
    choose = page.get_by_role("button", name="Choisir un dossier…")
    page.evaluate("window.abortFolderPicker = true")
    choose.click()
    expect(page.locator("#output-directory")).to_have_text("Atelier de test")
    page.evaluate("window.abortFolderPicker = false")
    for tab in ("Convertir", "YouTube", "Traitement par lot"):
        page.get_by_role("tab", name=tab).click()
        expect(page.locator("#output-directory")).to_have_text("Atelier de test")
        expect(page.locator("#tasks")).to_be_visible()
    page.evaluate("""async (names) => {
      for (const name of names) {
        const handle = await window.testDirectory.getFileHandle(name, {create: true});
        const stream = await handle.createWritable();
        await stream.write("original");
        await stream.close();
      }
    }""", [result["name"], "mediasmith-lot.zip"])
    following.get_by_role("link", name="Télécharger", exact=True).click()
    original = Path(result["name"])
    saved_image = f"{original.stem} (1){original.suffix}"
    expect(page.locator("#output-status")).to_have_text(f"{saved_image} enregistré dans Atelier de test.")
    page.get_by_role("link", name="Télécharger l’archive ZIP").click()
    expect(page.locator("#output-status")).to_have_text("mediasmith-lot (1).zip enregistré dans Atelier de test.")

    def read(name):
        return bytes(page.evaluate("""async (name) => {
          const handle = await window.testDirectory.getFileHandle(name);
          return Array.from(new Uint8Array(await (await handle.getFile()).arrayBuffer()));
        }""", name))

    assert read(result["name"]) == read("mediasmith-lot.zip") == b"original"
    media_bytes = read(saved_image)
    with Image.open(io.BytesIO(media_bytes)) as image:
        assert image.size == (50, 36) and image.format == "WEBP"
    with ZipFile(io.BytesIO(read("mediasmith-lot (1).zip"))) as archive:
        assert archive.namelist() == [result["name"]]
        assert archive.read(result["name"]) == media_bytes

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
    assert choose.bounding_box()["y"] > page.locator("#output-location-label").bounding_box()["y"]
    axe_check(page)
    page.get_by_role("button", name="Revenir au dossier par défaut").press("Enter")
    expect(choose).to_be_focused()
    expect(page.locator("#output-directory")).to_have_text("Téléchargements du navigateur")
    choose.click()
    expect(page.locator("#output-directory")).to_have_text("Atelier de test")
    page.reload(wait_until="networkidle")
    expect(page.locator("#output-directory")).to_have_text("Téléchargements du navigateur")
    expect(page.locator("#tasks")).to_be_hidden()
    expect(page.locator("#queue-link")).to_be_hidden()
    expect(page.locator("#batch-items > li")).to_have_count(0)
    page.get_by_role("tab", name="Convertir").click()
    expect(page.locator("#monitor-message")).to_have_text("En attente de source")


def verify(browser, folder):
    sources = make_sources(folder)
    page = browser.new_page(viewport={"width": 1680, "height": 900}, accept_downloads=True)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Replace the native picker only. The directory, streams and files are Chromium's own File System handles.
    page.add_init_script("""window.showDirectoryPicker = async (options) => {
      if (options.mode !== "readwrite") throw new Error("Écriture non demandée");
      if (window.abortFolderPicker) throw new DOMException("Sélecteur fermé", "AbortError");
      window.testDirectory = await (await navigator.storage.getDirectory()).getDirectoryHandle("Atelier de test", {create: true});
      return window.testDirectory;
    };""")
    page.goto(BASE, wait_until="networkidle")
    choose_before_launch(page)
    row, result = verify_cancellation(page, sources)
    verify_destination(page, row, result)
    assert not errors, errors
    page.close()

    classic = browser.new_page(accept_downloads=True)
    classic.add_init_script("window.showDirectoryPicker = undefined;")
    classic.goto(BASE + "/#lot", wait_until="networkidle")
    expect(classic.get_by_role("button", name="Choisir un dossier…")).to_be_hidden()
    classic.locator("#batch-files").set_input_files(sources[-1])
    classic.get_by_role("button", name="Convertir 1 fichier").click(timeout=15000)
    with classic.expect_download() as downloaded:
        classic.locator("#batch-items").get_by_role("link", name="Télécharger", exact=True).click(timeout=15000)
    with Image.open(downloaded.value.path()) as image:
        assert image.size == (50, 36) and image.format == "WEBP"
    classic.close()


if __name__ == "__main__":
    with TemporaryDirectory() as work, managed_services(), sync_playwright() as playwright:
        with playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE")) as browser:
            verify(browser, Path(work))
    print("Lot : annulation en attente et pendant FFmpeg, sources conservées, export suivant téléchargeable.")
    print("Dossier choisi avant la première tâche, partagé entre onglets, fichier et ZIP vérifiés, mobile et axe.")
