"""Responsive matrix. Simulate zoom by varying the viewport in CSS pixels."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser_redesign import fixture
from browser_smoke import BASE, managed_services, upload

SIZES = [(2560, 1440), (1920, 1080), (1600, 900), (1440, 900), (1366, 768), (1280, 720),
         (1024, 768), (768, 1024), (430, 932), (390, 844), (360, 800)]
ZOOM = [80, 100, 125, 150, 200]


def inspect(page, screen, phase):
    errors = page.evaluate("""() => {
      const bad = [];
      const width = document.documentElement.clientWidth;
      if (document.documentElement.scrollWidth > width + 1) bad.push('page');
      for (const node of document.querySelectorAll('button, summary, .primary, .secondary, h1, .signature-caption, .task-state')) {
        const box = node.getBoundingClientRect();
        if (box.width && (box.right > width + 1 || box.left < -1 || node.scrollWidth > node.clientWidth + 2 ||
            node.scrollHeight > node.clientHeight + 2)) bad.push(node.id || node.className || node.tagName);
      }
      return bad;
    }""")
    if errors:
        return [(screen, phase, errors)]
    return []


def queue_fixture(page):
    # Deterministic visual fixture only. Real jobs, cancellation and outputs
    # are exercised separately in browser_queue_output and browser_transfers.
    page.reload(wait_until="networkidle")
    page.evaluate("""() => {
      const tasks = [
        {state: 'done', result: {name: 'studio.webm', size: 4194304, format: 'WEBM', url: '#'}},
        {state: 'error', error: 'Le fichier dépasse la limite de taille autorisée.'},
        {state: 'cancelled'}, {state: 'queued'},
        {state: 'running', stage: 'downloading', metrics: {bytes: 2054875, speed: 729475}},
        {state: 'running', stage: 'converting', progress: 44,
         planned: {format: 'mp4', video_codec: 'h264', height: 1080, width: 1920, fps: 29.97, estimated_size: 16777216},
         metrics: {elapsed: 77, duration: 175, frame: 2201, fps: 48, factor: 1.63, total_size: 7168000, eta: 60}},
      ];
      tasks.forEach((job, i) => {
        const id = 'example-' + i;
        pageJobs.set(id, {id, info: {}, stage: job.state, title: 'Studio' + 'SonEtImage'.repeat(12) + '.mp4',
          result: {}, ...job});
      });
      renderTasks();
    }""")
    expect(page.locator("#task-list > li")).to_have_count(6)


def matrix(browser, root):
    video = fixture(root)
    page = browser.new_page(reduced_motion="reduce")
    browser_errors, failures = [], []
    page.on("pageerror", lambda error: browser_errors.append(str(error)))
    page.goto(BASE, wait_until="networkidle")
    page.evaluate("document.fonts.ready")
    captures = os.getenv("TEST_SCREENSHOTS")
    if captures:
        Path(captures).mkdir(parents=True, exist_ok=True)
    phases = ("empty", "loaded", "batch", "queue")
    for phase in phases:
        if phase == "loaded":
            page.locator("#tab-convert").click()
            upload(page, video)
            expect(page.locator("#convert-launch")).to_be_enabled()
        elif phase == "batch":
            page.locator("#tab-batch").click()
            page.locator("#batch-files").set_input_files([video, root / "mire.png"])
            expect(page.locator("#batch-launch")).to_be_enabled(timeout=30000)
            expect(page.locator("#batch-items [data-state=ready]")).to_have_count(2, timeout=30000)
        elif phase == "queue":
            page.locator("#tab-convert").click()
            queue_fixture(page)
        for lang in ("en", "fr"):
            page.locator(f'.language-switch [lang="{lang}"]').click()
            for w, h in SIZES:
                for zoom in ZOOM:
                    page.set_viewport_size({"width": round(w*100/zoom), "height": round(h*100/zoom)})
                    failures.extend(inspect(page, (w, h, zoom), phase + "-" + lang))
                    if captures and zoom == 100 and w in (1280, 1440, 390):
                        page.evaluate("scrollTo(0, 0)")
                        page.screenshot(path=Path(captures) / f"{phase}-{lang}-{w}.png", full_page=w == 390 or phase in ("batch", "queue"))
    assert not browser_errors, browser_errors
    assert not failures, (len(failures), failures[:8])
    print(len(SIZES) * len(ZOOM) * len(phases) * 2, "responsive checks")


if __name__ == "__main__":
    with TemporaryDirectory() as work, managed_services(), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        matrix(browser, Path(work))
        browser.close()
