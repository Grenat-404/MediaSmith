"""Segmented transfers and a queue larger than the server's admission limit."""

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, axe_check, managed_services


def segmented(page, root):
    fixture = root / "signal.png"
    Image.new("RGB", (1920, 1700), "indigo").save(fixture, compress_level=0)
    page.goto(BASE + "/#convertir", wait_until="networkidle")
    route = re.compile(r"/api/transfers/[0-9a-f-]+/$")
    held = []
    calls = []

    def interrupted(chunk):
        offset = int(chunk.request.headers["x-offset"])
        calls.append(offset)
        if len(calls) == 1:
            chunk.continue_()
        elif len(calls) == 2:
            held.append(chunk)
        elif len(calls) == 3:
            # The server wrote this block but the acknowledgement never arrived.
            assert chunk.fetch().ok
            chunk.abort("connectionreset")
        else:
            chunk.continue_()

    page.route(route, interrupted)
    transfer = page.locator("#upload-status")
    with page.expect_request(lambda r: route.search(r.url) and r.headers["x-offset"] != "0", timeout=20000):
        page.locator("#media-file").set_input_files(fixture)
    page.wait_for_function("document.querySelector('#upload-status progress')?.value > 0")
    expect(transfer).to_contain_text("Mio")
    expect(transfer).to_contain_text("Écoulé")
    assert len(held) == 1
    transfer.get_by_role("button", name="Suspendre").click()
    expect(transfer).to_contain_text("Envoi suspendu")
    held.pop().abort()
    value = transfer.locator("progress").evaluate("node => node.value")
    assert 0 < value < fixture.stat().st_size
    page.locator('.language-switch [lang="en"]').click()
    expect(transfer).to_contain_text("MiB")
    page.locator("#tab-batch").click()
    page.locator("#tab-convert").click()
    with page.expect_response("**/api/source/upload/", timeout=30000) as sealed:
        transfer.get_by_role("button", name="Resume").click()
    assert sealed.value.status == 202
    assert calls == [0, value, value, value], calls
    expect(page.locator("#media-title")).to_have_text(fixture.name, timeout=30000)
    expect(page.locator("#scope")).to_be_visible()
    page.unroute(route, interrupted)
    page.reload(wait_until="networkidle")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    expect(page.locator("#media-title")).to_be_hidden()
    expect(page.locator("#tasks")).to_be_hidden()
    expect(page.locator("#queue-link")).to_be_hidden()
    page.route(route, lambda chunk: held.append(chunk))
    with page.expect_request(route):
        page.locator("#media-file").set_input_files(fixture)
    with page.expect_response("**/cancel/") as cancelled:
        transfer.get_by_role("button", name="Cancel").click()
    assert cancelled.value.json()["state"] == "cancelled"
    held.pop().abort()
    page.unroute(route)
    expect(transfer.locator("progress")).to_have_count(0)
    page.locator('.language-switch [lang="fr"]').click()


def batch(page, root):
    page.locator("#tab-batch").click()
    paths = []
    for index in range(64):
        path = root / f"mire-{index:02}.png"
        Image.new("RGB", (40, 28), (80, index * 3, 90)).save(path)
        paths.append(path)
    rows = page.locator("#batch-items > li")
    pressure = []
    page.on("response", lambda r: pressure.append(r.status) if "/api/transfers/" in r.url and r.status == 429 else None)
    files = page.locator("#batch-files")
    files.set_input_files(paths[0])
    expect(page.locator("#batch-launch")).to_be_enabled(timeout=30000)
    first_id = rows.first.get_attribute("data-batch-item")
    files.set_input_files(paths[0])
    page.get_by_role("button", name="Ignorer", exact=True).click()
    expect(rows).to_have_count(1)
    files.set_input_files(paths[0])
    page.get_by_role("button", name="Remplacer", exact=True).click()
    expect(page.locator(f'[data-batch-item="{first_id}"]')).to_have_count(0, timeout=10000)
    expect(rows).to_have_count(1)
    files.set_input_files(paths[1:12])
    expect(rows.first).to_be_visible(timeout=15000)
    page.locator("#batch-files").set_input_files(paths[12:])
    expect(rows).to_have_count(64, timeout=180000)
    expect(page.locator("#batch-launch")).to_have_text("Convertir 64 fichiers", timeout=60000)
    assert pressure, "Run this test with MAX_QUEUE_PER_USER=4 and one worker."
    page.locator("#batch-search").fill("mire-0")
    page.locator("#batch-sort").select_option("name")
    page.locator("#batch-order").click()
    expect(page.locator("#batch-items > li:visible").first).to_contain_text("mire-09")
    page.locator("#batch-all").click()
    expect(page.locator("#batch-selected")).to_contain_text("10 / 64")
    page.locator("#batch-search").fill("")
    page.locator("#batch-common-format").select_option("webp")
    page.locator(".rename-options summary").click()
    page.locator('[name="pattern"]').fill("Mire_{resolution}_{codec}.{extension}")
    page.locator("#batch-apply button").click()
    expect(page.locator(".batch-filename").filter(has_text="Mire_28p_WEBP")).to_have_count(10, timeout=20000)
    expect(page.locator("#batch-launch")).to_have_text("Convertir 10 fichiers")
    page.locator("#batch-launch").click()
    expect(page.locator('#batch-items > [data-state="done"]')).to_have_count(10, timeout=90000)
    with page.expect_download(timeout=30000) as result:
        page.locator("#batch-archive").click()
    output = root / "result.zip"
    result.value.save_as(output)
    with ZipFile(output) as archive:
        assert len(set(archive.namelist())) == 10
        assert all(name.startswith("Mire_28p_WEBP") and name.endswith(".webp") for name in archive.namelist())
        assert archive.testzip() is None
    page.locator("#batch-none").click()
    page.locator("#batch-search").fill("mire-63")
    page.locator("#batch-all").click()
    page.locator("#batch-remove").click()
    expect(rows).to_have_count(63, timeout=10000)
    page.locator("#batch-search").fill("")
    page.set_viewport_size({"width": 360, "height": 800})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    axe_check(page)
    page.reload(wait_until="networkidle")
    expect(rows).to_have_count(0)
    expect(page.locator("#tasks")).to_be_hidden()


if __name__ == "__main__":
    with TemporaryDirectory() as work, managed_services(), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        page = browser.new_page(viewport={"width": 1366, "height": 768}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        segmented(page, Path(work))
        batch(page, Path(work))
        assert not errors, errors
        browser.close()
