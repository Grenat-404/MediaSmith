"""Vérifie la connexion locale par défaut et génère les captures de l’interface."""

import io
import os
import re
import secrets
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from playwright.sync_api import expect, sync_playwright

from .browser_smoke import BASE, axe_check, complete, managed_services


def sign_in(page, username, password, remember=False):
    page.get_by_label("Identifiant").fill(username)
    page.get_by_label("Mot de passe", exact=True).fill(password)
    if remember:
        page.get_by_label("Se souvenir de moi").check()
    page.get_by_label("Mot de passe", exact=True).press("Enter")


def browser_check(browser, password, folder, captures):
    alice = browser.new_page(viewport={"width": 1440, "height": 900}, accept_downloads=True)
    bob = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, reduced_motion="reduce")
    tablet = browser.new_page(viewport={"width": 820, "height": 1180}, is_mobile=True, has_touch=True)
    errors = []
    for page, size in ((alice, "bureau"), (bob, "mobile"), (tablet, "tablette")):
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE + "/", wait_until="networkidle")
        expect(page).to_have_url(BASE + "/connexion/?next=/")
        expect(page.get_by_role("heading", name="CONNEXION", exact=True)).to_be_visible()
        assert page.request.get(BASE + "/api/jobs/").status == 401
        assert page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
        axe_check(page)
        if captures:
            page.screenshot(path=captures / f"connexion-{size}.png", full_page=True, animations="disabled")
    for page in (alice, bob, tablet):
        page.locator('.language-switch button[lang="en"]').click()
        expect(page.get_by_role("heading", name="SIGN IN", exact=True)).to_be_visible()
        expect(page.get_by_label("Username")).to_be_visible()
        expect(page.get_by_role("button", name="Show password")).to_be_visible()
        expect(page).to_have_title("Login · MediaSmith")
        assert page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth")
        page.locator('.language-switch button[lang="fr"]').click()
    tablet.close()
    reveal = alice.get_by_role("button", name="Afficher le mot de passe")
    reveal.press("Enter")
    expect(alice.get_by_label("Mot de passe", exact=True)).to_have_attribute("type", "text")
    alice.get_by_role("button", name="Masquer le mot de passe").press("Space")
    expect(alice.get_by_label("Mot de passe", exact=True)).to_have_attribute("type", "password")
    sign_in(alice, "operateur", "incorrect")
    expect(alice.get_by_role("alert")).to_have_text("Identifiant ou mot de passe incorrect")
    alice.locator('.language-switch button[lang="en"]').click()
    expect(alice.get_by_role("alert")).to_have_text("Incorrect username or password")
    expect(alice.get_by_label("Username")).to_have_value("operateur")
    alice.goto(BASE + "/connexion/", wait_until="networkidle")
    expect(alice.locator("html")).to_have_attribute("lang", "en")
    alice.locator('.language-switch button[lang="fr"]').click()
    sign_in(alice, "operateur", password, remember=True)
    expect(alice.get_by_role("heading", name="Station multimédia")).to_be_visible()
    sign_in(bob, "administrateur", password)
    expect(bob.get_by_role("heading", name="Station multimédia")).to_be_visible()
    for page, persistent in ((alice, True), (bob, False)):
        session = next(cookie for cookie in page.context.cookies() if cookie["name"] == "sessionid")
        assert session["httpOnly"] and not session["secure"]
        if persistent:
            assert abs(session["expires"] - time.time() - 30 * 86400) < 60
        else:
            assert session["expires"] == -1

    alice.locator(".user-menu summary").press("Enter")
    expect(alice.get_by_role("link", name="Mon compte")).to_be_visible()
    expect(alice.get_by_role("link", name="Administration")).to_have_count(0)
    alice.get_by_role("link", name="Mon compte").press("Escape")
    expect(alice.locator(".user-menu summary")).to_be_focused()
    bob.locator(".user-menu summary").tap()
    expect(bob.get_by_role("link", name="Administration")).to_be_visible()
    bob.get_by_role("link", name="Administration").tap()
    expect(bob.get_by_role("link", name="Utilisateurs", exact=True).first).to_be_visible()

    alice.get_by_role("tab", name="Convertir").click()
    fixture = io.BytesIO()
    Image.new("RGB", (36, 24), "purple").save(fixture, "PNG")
    with alice.expect_response("**/api/source/upload/") as uploaded:
        alice.locator("#media-file").set_input_files({"name": "mire.png", "mimeType": "image/png", "buffer": fixture.getvalue()})
    source = uploaded.value.json()["id"]
    expect(alice.locator("#media-title")).to_have_text("mire.png", timeout=25000)
    path, job = complete(alice, "webp", folder)
    with Image.open(path) as image:
        assert (image.format, image.size) == ("WEBP", (36, 24))
    for endpoint in (f"/api/jobs/{source}/preview/", f"/api/jobs/{job['id']}/download/"):
        assert bob.request.get(BASE + endpoint).status == 404
    alice.reload(wait_until="networkidle")
    expect(alice.locator("#monitor-message")).to_have_text("En attente de source")
    expect(alice.locator("#tasks")).to_be_hidden()

    alice.locator(".user-menu summary").click()
    alice.get_by_role("link", name="Modifier mon mot de passe").click()
    alice.locator('.language-switch button[lang="en"]').click()
    expect(alice.get_by_label("Old password")).to_be_visible()
    expect(alice.locator(".auth-form li").first).to_contain_text("Your password")
    expect(alice.locator("#id_new_password2_helptext")).to_contain_text("Enter the same password")
    alice.locator('.language-switch button[lang="fr"]').click()
    alice.locator("#id_old_password").fill(password)
    alice.locator("#id_new_password1").fill(password + "-modifie")
    alice.locator("#id_new_password2").fill(password + "-modifie")
    alice.get_by_role("button", name="Enregistrer le mot de passe").click()
    expect(alice.get_by_role("status")).to_have_text("Mot de passe modifié.")
    alice.locator(".user-menu summary").click()
    alice.locator('.language-switch button[lang="en"]').click()
    alice.locator(".user-menu summary").click()
    alice.get_by_role("button", name="Sign out").click()
    expect(alice).to_have_url(BASE + "/connexion/")
    expect(alice.locator("html")).to_have_attribute("lang", "en")
    alice.locator('.language-switch button[lang="fr"]').click()
    assert alice.request.get(f"{BASE}/api/jobs/{job['id']}/download/").status == 401
    alice.go_back(wait_until="networkidle")
    expect(alice.get_by_role("heading", name="CONNEXION", exact=True)).to_be_visible()
    sign_in(alice, "operateur", password + "-modifie")
    expect(alice.get_by_role("heading", name="Mon compte")).to_be_visible()
    assert not errors, errors


def main(folder):
    import django
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connections

    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", BASE):
        raise SystemExit("TEST_BASE_URL doit utiliser http://127.0.0.1 et un port libre.")
    # Les deux comptes, y compris le superutilisateur, appartiennent à cette seule exécution.
    data = folder / "data"
    os.environ.update(
        DJANGO_SETTINGS_MODULE="mediasmith.settings", DATABASE_URL="", SECRET_KEY_FILE="",
        SECRET_KEY=secrets.token_urlsafe(64), MEDIASMITH_DATA=str(data),
        MEDIASMITH_JOBS=str(data / "jobs"), MEDIASMITH_UPLOAD_TEMP=str(data / "uploads"),
        MEDIASMITH_STATIC_ROOT=str(folder / "static"), MEDIASMITH_PRODUCTION="0",
        MEDIASMITH_REQUIRE_LOGIN="1", MEDIASMITH_ALLOW_UPLOADS="1", DEBUG="1",
        MEDIASMITH_PUBLIC_URL="", ALLOWED_HOSTS="127.0.0.1", CSRF_TRUSTED_ORIGINS="",
        TRUST_PROXY="0", SECURE_COOKIES="0", TEST_MANAGE_SERVER="1", TEST_MANAGE_WORKER="1",
    )
    django.setup()
    db = connections["default"].settings_dict
    if db["ENGINE"] != "django.db.backends.sqlite3" or Path(db["NAME"]).parent != data.resolve():
        raise SystemExit("Le test de connexion exige sa propre base SQLite temporaire.")
    try:
        call_command("migrate", interactive=False, verbosity=0)
        password = secrets.token_urlsafe(24)
        users = get_user_model().objects
        users.create_user("operateur", password=password)
        users.create_superuser("administrateur", password=password)
        captures = Path(os.environ["TEST_SCREENSHOTS"]) if os.getenv("TEST_SCREENSHOTS") else None
        if captures:
            captures.mkdir(parents=True, exist_ok=True)
        with managed_services(), sync_playwright() as playwright:
            with playwright.chromium.launch(headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE")) as browser:
                browser_check(browser, password, folder, captures)
    finally:
        connections.close_all()


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        main(Path(work))
    print("Connexion locale, clavier, sessions, administration, conversion WebP, isolation, mot de passe et déconnexion vérifiés.")
