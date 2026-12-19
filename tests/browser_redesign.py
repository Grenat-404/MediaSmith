"""Vérification de la refonte à taille réelle et captures avec un média de test."""

import math
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFilter
from playwright.sync_api import expect, sync_playwright

from browser_smoke import BASE, FFMPEG, axe_check, complete, managed_services, streams, upload


def gradient_polygon(image, points, first, last):
    left = min(x for x, _ in points)
    top = min(y for _, y in points)
    width = max(x for x, _ in points) - left + 1
    height = max(y for _, y in points) - top + 1
    gradient = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(gradient)
    for y in range(height):
        color = tuple(round(a + (b - a) * y / height) for a, b in zip(first, last))
        draw.line((0, y, width, y), fill=color)
    mask = Image.new("L", (width, height))
    ImageDraw.Draw(mask).polygon([(x - left, y - top) for x, y in points], fill=255)
    image.paste(gradient, (left, top), mask)


def fixture(folder):
    artwork = folder / "mire.png"
    video = folder / "Étude prismatique.mp4"
    size = (960, 540)
    backdrop = Image.new("RGB", size)
    draw = ImageDraw.Draw(backdrop)
    for y in range(size[1]):
        amount = y / (size[1] - 1)
        draw.line((0, y, size[0], y), fill=(int(13 + 36 * amount), int(13 + 9 * amount), int(32 + 28 * amount)))

    bloom = Image.new("RGBA", size)
    lighting = ImageDraw.Draw(bloom)
    lighting.ellipse((144, 118, 872, 539), fill=(105, 50, 174, 215))
    lighting.ellipse((502, 280, 870, 525), fill=(166, 54, 95, 220))
    lighting.ellipse((34, 262, 528, 509), fill=(14, 111, 130, 110))
    backdrop = Image.alpha_composite(backdrop.convert("RGBA"), bloom.filter(ImageFilter.GaussianBlur(80))).convert("RGB")

    grid = Image.new("RGBA", size)
    lines = ImageDraw.Draw(grid)
    for x in range(-1300, 1700, 112):
        lines.line((479, 175, x, 540), fill=(191, 176, 239, 34))
    for y in (190, 211, 241, 279, 331, 405, 508):
        lines.line((0, y, size[0], y), fill=(187, 176, 242, 40))
    backdrop = Image.alpha_composite(backdrop.convert("RGBA"), grid).convert("RGB")

    shade = Image.new("RGBA", size)
    ImageDraw.Draw(shade).ellipse((115, 303, 859, 515), fill=(5, 5, 10, 214))
    backdrop = Image.alpha_composite(backdrop.convert("RGBA"), shade.filter(ImageFilter.GaussianBlur(31))).convert("RGB")
    gradient_polygon(backdrop, [(191, 371), (640, 310), (831, 377), (415, 473)], (165, 139, 218), (57, 48, 101))
    gradient_polygon(backdrop, [(191, 371), (415, 473), (415, 501), (191, 399)], (51, 42, 84), (30, 25, 59))
    gradient_polygon(backdrop, [(415, 473), (831, 377), (831, 405), (415, 501)], (121, 76, 158), (77, 41, 96))
    draw = ImageDraw.Draw(backdrop)
    draw.line((191, 371, 415, 473, 831, 377), fill=(219, 170, 241), width=2)
    draw.line((415, 475, 831, 380), fill=(255, 115, 172), width=3)
    for offset in range(6):
        draw.line((738 + 10 * offset, 413 - 2 * offset, 744 + 10 * offset, 427 - 2 * offset), fill=(230, 160, 225), width=2)
    for offset in range(0, 130, 15):
        draw.line((211 + offset, 381 + int(offset * .46), 222 + offset, 386 + int(offset * .46)), fill=(138, 116, 188), width=1)

    gradient_polygon(backdrop, [(244, 345), (335, 324), (405, 352), (313, 380)], (224, 206, 250), (111, 132, 219))
    gradient_polygon(backdrop, [(244, 345), (313, 380), (313, 399), (244, 364)], (115, 103, 163), (65, 81, 124))
    gradient_polygon(backdrop, [(313, 380), (405, 352), (405, 371), (313, 399)], (62, 67, 138), (23, 52, 94))
    for index in range(7):
        x = 263 + index * 10
        y = 353 + index * 4
        ImageDraw.Draw(backdrop).line((x, y, x + 70, y - 16), fill=(198, 208, 249), width=1)

    gradient_polygon(backdrop, [(617, 315), (678, 299), (744, 323), (676, 346)], (255, 172, 142), (207, 89, 140))
    gradient_polygon(backdrop, [(617, 315), (676, 346), (676, 392), (617, 361)], (206, 108, 146), (115, 58, 112))
    gradient_polygon(backdrop, [(676, 346), (744, 323), (744, 369), (676, 392)], (168, 71, 134), (108, 49, 121))
    ImageDraw.Draw(backdrop).line((617, 315, 676, 346, 744, 323), fill=(253, 210, 170), width=1)

    orb_size = 242
    orb = Image.new("RGBA", (orb_size, orb_size))
    pixels = orb.load()
    radius = orb_size / 2
    for y in range(orb_size):
        for x in range(orb_size):
            u, v = (x + .5 - radius) / radius, (y + .5 - radius) / radius
            distance = u * u + v * v
            if distance > 1.0:
                continue
            depth = math.sqrt(1 - distance)
            warm = max(0, u * .6 + v * .55 + depth * .18)
            cool = max(0, -u * .6 - v * .37 + depth * .44)
            edge = (1 - depth) ** 2.4
            flare = math.exp(-((u + .36) ** 2 * 26 + (v + .42) ** 2 * 32))
            bands = .5 + .5 * math.sin(v * 24 + depth * 4.2 + u * 6)
            illumination = (15 + cool * 75 + warm * 161 + edge * 105 + flare * 123 + 11 * bands,
                            12 + cool * 106 + warm * 83 + edge * 46 + flare * 116 + 6 * bands,
                            40 + cool * 155 + warm * 71 + edge * 106 + flare * 57 + 10 * bands)
            pixels[x, y] = (*(min(255, int(value)) for value in illumination), min(255, int((1 - distance) * 9500)))
    layered = backdrop.convert("RGBA")
    shadow = Image.new("RGBA", size)
    ImageDraw.Draw(shadow).ellipse((373, 347, 629, 412), fill=(25, 10, 61, 190))
    layered = Image.alpha_composite(layered, shadow.filter(ImageFilter.GaussianBlur(17)))
    layered.alpha_composite(orb, (375, 111))
    foreground = ImageDraw.Draw(layered)
    foreground.arc((338, 213, 648, 345), 6, 166, fill=(249, 159, 215, 200), width=2)
    foreground.arc((338, 213, 648, 345), 182, 344, fill=(123, 170, 243, 130), width=1)
    for x, y in ((342, 282), (554, 332), (641, 292), (413, 328)):
        foreground.rectangle((x - 2, y - 2, x + 2, y + 2), fill=(250, 219, 238, 245))
    layered.convert("RGB").save(artwork)
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(artwork), "-f", "lavfi", "-i", "sine=frequency=392",
         "-vf", "zoompan=z='1+on*0.0007':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=150:s=1280x720:fps=30",
         "-t", "5", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-c:a", "aac",
         "-af", "volume=0.07", "-movflags", "+faststart", str(video)],
        check=True,
    )
    return video


def ready(page):
    page.goto(BASE, wait_until="networkidle")
    page.evaluate("document.fonts.ready")
    expect(page.get_by_role("heading", level=1)).to_have_count(1)


def fits(page, width, height):
    assert page.evaluate(
        """([width, height]) => innerWidth === width && innerHeight === height &&
           devicePixelRatio === 1 && visualViewport.scale === 1 &&
           document.documentElement.scrollWidth <= width""",
        [width, height],
    )


def contrast(page, selector, indicator=False):
    pair = page.locator(selector).evaluate(
        """(node, indicator) => {
            const style = getComputedStyle(node);
            let surface = indicator ? node.parentElement : node;
            while (surface && getComputedStyle(surface).backgroundColor === "rgba(0, 0, 0, 0)") {
                surface = surface.parentElement;
            }
            return [indicator ? style.borderTopColor : style.color, getComputedStyle(surface).backgroundColor];
        }""",
        indicator,
    )

    def luminance(rgb):
        linear = []
        for value in map(float, re.findall(r"[\d.]+", rgb)[:3]):
            normalized = value / 255
            linear.append(normalized / 12.92 if normalized <= 0.04045 else ((normalized + 0.055) / 1.055) ** 2.4)
        return sum(weight * channel for weight, channel in zip((.2126, .7152, .0722), linear))

    light, dark = sorted(map(luminance, pair), reverse=True)
    ratio = (light + .05) / (dark + .05)
    threshold = 3 if indicator else 4.5
    assert ratio >= threshold, (selector, pair, ratio)
    return ratio


def desktop_features(page, width, height):
    fits(page, width, height)
    preview = page.locator("#monitor")
    signature = page.locator(".signature")
    word = page.locator(".signature-word")
    expect(preview).to_be_visible()
    expect(signature).to_be_visible()
    expect(word).to_be_visible()
    box = signature.bounding_box()
    letter = word.bounding_box()
    media = preview.bounding_box()
    assert 148 <= box["width"] <= 222, box
    assert abs(box["x"] + box["width"] - page.evaluate("document.documentElement.clientWidth")) <= 2, box
    assert 0 <= letter["y"] and letter["y"] + letter["height"] <= height + 1, letter
    assert letter["height"] > height * .48, letter
    assert media["x"] + media["width"] <= box["x"] + 1, (media, box)


def exercise_queue(page):
    pending = {"progress": 42, "stage": "downloading", "metrics": {"speed": int(3.8 * 1024**2), "eta": 10}}
    identity = None
    title = "media-de-verification-pour-le-nom-tres-long-" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 3 + ".mp4"

    def jobs(route):
        response = route.fetch()
        data = response.json()
        data["jobs"] = [job for job in data["jobs"] if job["id"] != identity]
        data["jobs"].append({
            "id": identity, "kind": "convert", "state": "running", "title": title,
            "info": {}, "result": {}, "error": "", **pending,
        })
        route.fulfill(response=response, json=data)

    pattern = re.compile(r"/api/jobs/\?ids=")
    page.route(pattern, jobs)
    try:
        with page.expect_response("**/launch/") as response:
            page.locator("#convert-launch").click()
        identity = response.value.json()["id"]
        expect(page.locator(".task-stripes")).to_be_visible()
        status = page.locator(f'[data-job="{identity}"] .task-state')
        expect(status).to_contain_text(re.compile(r"Téléchargement.*42\s*% de l’étape.*3,8 Mio/s"))
        expect(page.locator(".signature-progress")).to_be_visible()
        count = page.locator("#task-list > li").count()
        expect(page.locator("#task-count")).to_contain_text(re.compile(rf"\b0*{count}\b"))
        fits(page, 1440, 900)
        pending.update(progress=100, metrics={})
        expect(status).to_contain_text("100 % de l’étape")
        pending.update(progress=None, stage="assembling")
        expect(status).to_contain_text("Assemblage")
        expect(status).not_to_contain_text("%")
        expect(page.locator(f'[data-job="{identity}"] progress')).to_be_visible()
        pending.update(stage="converting", progress=35, metrics={"elapsed": 84, "duration": 240})
        expect(status).to_contain_text("00:01:24 traitée sur 00:04:00")
        pending.update(stage="archiving", progress=50, metrics={"bytes": 1024, "total_bytes": 2048})
        expect(status).to_contain_text("Création du ZIP · 50 % de l’étape · 1 Kio sur 2 Kio")
    finally:
        page.unroute(pattern, jobs)


def check_batch(page, folder):
    page.get_by_role("tab", name="Traitement par lot").click()
    expect(page.get_by_text("Déposez des fichiers ici", exact=True)).to_be_visible()
    rows = page.locator("#batch-items > li")
    expect(rows).to_have_count(0)
    files = []
    for i in range(20):
        path = folder / f"{i:02}-Mire{'-courbe' * (16 if not i else 1)}.png"
        Image.new("RGB", (48, 27), (132, i * 7, 210)).save(path)
        files.append(path)
    page.locator("#batch-files").set_input_files(files)
    expect(rows).to_have_count(20, timeout=30000)
    expect(page.get_by_role("button", name="Convertir 20 fichiers")).to_be_enabled(timeout=60000)
    expect(page.locator("#rail-count")).to_have_text("20")
    page.get_by_text("Coller des liens", exact=True).click()
    page.get_by_role("textbox", name="Une adresse YouTube ou directe par ligne").fill("adresse-erronee")
    page.get_by_role("button", name="Ajouter les liens").click()
    # Une entrée invalide est numérotée pour éviter de réafficher une URL privée.
    expect(rows).to_have_count(21)
    failed = rows.filter(has_text="Lien 1")
    expect(failed).to_contain_text("une URL HTTP ou HTTPS directe et valide")
    expect(failed).not_to_contain_text("adresse-erronee")
    fits(page, 1440, 900)
    page.set_viewport_size({"width": 390, "height": 844})
    fits(page, 390, 844)
    expect(rows.first.get_by_text("Réglages", exact=True)).to_be_visible()
    axe_check(page)


def verify(folder, screenshots):
    video = fixture(folder)
    assert streams(video) == {"video": "h264", "audio": "aac"}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE"))
        errors = []
        desktop = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1, accept_downloads=True)
        desktop.on("pageerror", lambda error: errors.append(str(error)))
        ready(desktop)
        desktop_features(desktop, 1440, 900)
        expect(desktop.locator(".task-stripes")).to_be_hidden()
        expect(desktop.get_by_label("Lien YouTube")).to_be_in_viewport()
        expect(desktop.get_by_role("button", name="Analyser")).to_be_in_viewport()
        expect(desktop.get_by_text("En attente de source", exact=True)).to_be_visible()
        ratios = {
            "action": contrast(desktop, "#youtube-form button.primary"),
            "champ": contrast(desktop, "#youtube-url", indicator=True),
        }
        axe_check(desktop)
        desktop.screenshot(path=screenshots / "mediasmith-bureau-vide.png")

        desktop.get_by_label("Lien YouTube").fill("https://example.org/hors-youtube")
        desktop.get_by_role("button", name="Analyser").click()
        expect(desktop.locator("#youtube-error")).to_contain_text("lien valide")
        expect(desktop.get_by_label("Lien YouTube")).to_have_attribute("aria-invalid", "true")
        ratios["erreur"] = contrast(desktop, "#youtube-error")
        desktop.get_by_role("tab", name="YouTube").focus()
        desktop.keyboard.press("ArrowRight")
        expect(desktop.get_by_role("tab", name="Convertir")).to_be_focused()
        assert desktop.evaluate("getComputedStyle(document.activeElement).outlineStyle") == "solid"
        upload(desktop, video)
        assert desktop.locator("#media-preview").evaluate("(image) => getComputedStyle(image).filter") == "none"
        expect(desktop.locator("#media-properties")).to_contain_text(re.compile(r"h\.?264", re.I))
        expect(desktop.locator("#media-properties")).to_contain_text(re.compile("AAC", re.I))
        expect(desktop.locator("#convert-summary")).to_be_visible()
        expect(desktop.locator("#convert-launch")).to_be_enabled()
        ratios["résumé"] = contrast(desktop, '#convert-summary [data-summary="output"]')
        ratios["données"] = contrast(desktop, "#media-properties > div:first-child dd")
        print("Contrastes mesurés :", {name: round(value, 2) for name, value in ratios.items()})
        desktop.set_viewport_size({"width": 1280, "height": 720})
        desktop.evaluate("scrollTo(0, 0)")
        desktop_features(desktop, 1280, 720)
        axe_check(desktop)
        desktop.locator("#convert-summary").evaluate(
            "(panel) => scrollBy(0, panel.getBoundingClientRect().bottom + 82 - innerHeight)"
        )
        expect(desktop.locator("#convert-summary")).to_be_in_viewport(ratio=1)
        expect(desktop.locator("#monitor")).to_be_in_viewport(ratio=1)
        desktop.evaluate("document.activeElement?.blur()")
        desktop.screenshot(path=screenshots / "mediasmith-bureau-media.png")

        mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=1)
        mobile.on("pageerror", lambda error: errors.append(str(error)))
        ready(mobile)
        expect(mobile.locator("#queue-link")).to_be_hidden()
        expect(mobile.locator(".signature-word")).to_be_hidden()
        fits(mobile, 390, 844)
        mobile.get_by_role("tab", name="Convertir").tap()
        axe_check(mobile)
        mobile.evaluate("document.activeElement?.blur()")
        mobile.screenshot(path=screenshots / "mediasmith-mobile.png")
        long_name = folder / ("Enregistrement-" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 4 + ".mp4")
        long_name.write_bytes(video.read_bytes())
        upload(mobile, long_name)
        fits(mobile, 390, 844)
        expect(mobile.locator("#media-title")).to_have_text(long_name.name)
        monitor = mobile.locator("#monitor").bounding_box()
        properties = mobile.locator("#media-properties").bounding_box()
        assert properties["y"] >= monitor["y"] + monitor["height"]

        desktop.set_viewport_size({"width": 1440, "height": 900})
        clip = desktop.get_by_role("button", name="Lecteur et découpe")
        clip.click()
        expect(clip).to_have_attribute("aria-expanded", "true")
        expect(desktop.locator("#monitor video")).to_be_visible()
        expect(desktop.get_by_role("slider", name="Poignée de début")).to_be_visible()
        expect(desktop.get_by_role("slider", name="Poignée de fin")).to_be_visible()
        desktop.locator("#convert-trim-panel > summary").click()
        expect(clip).to_have_attribute("aria-expanded", "false")
        output, _ = complete(desktop, "webm", folder)
        assert streams(output) == {"video": "vp9", "audio": "opus"}
        exercise_queue(desktop)
        check_batch(desktop, folder)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    screenshots = Path(os.environ["TEST_SCREENSHOTS"])
    screenshots.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as work, managed_services():
        verify(Path(work), screenshots)
    print("Refonte vérifiée à 100 % : 1440 × 900, 1280 × 720, 390 × 844.")
    print("Upload MP4, conversion WebM, téléchargement, lot de 20 fichiers, erreur et progression simulée.")
