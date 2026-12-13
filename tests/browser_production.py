"""Exercise production settings with two Edge sessions over a temporary local TLS socket."""

import io
import os
import secrets
import ssl
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server

from PIL import Image
from playwright.sync_api import expect, sync_playwright


def browser_check(origin, password):
    with sync_playwright() as playwright, playwright.chromium.launch(
        headless=True, executable_path=os.getenv("BROWSER_EXECUTABLE")
    ) as browser:
        alice = browser.new_page(ignore_https_errors=True, accept_downloads=True)
        bob = browser.new_page(ignore_https_errors=True)
        policy_errors = []
        for page, name in ((alice, "alice"), (bob, "bob")):
            page.on("console", lambda message: policy_errors.append(message.text) if "Content Security Policy" in message.text else None)
            page.goto(origin, wait_until="networkidle")
            assert page.url.startswith(f"{origin}/connexion/")
            assert page.request.get(f"{origin}/api/jobs/").status == 401
            page.locator("#id_username").fill(name)
            page.locator("#id_password").fill(password)
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.startswith(f"{origin}/connexion/")) as signed_in:
                page.get_by_role("button", name="Se connecter").click()
            assert signed_in.value.status in (302, 303), signed_in.value.text()
            expect(page.get_by_role("tab", name="Convertir")).to_be_visible()
            cookies = {cookie["name"]: cookie for cookie in page.context.cookies()}
            assert cookies["sessionid"]["secure"] and cookies["sessionid"]["httpOnly"]
            assert cookies["csrftoken"]["secure"] and cookies["csrftoken"]["httpOnly"]

        alice.get_by_role("tab", name="Convertir").click()
        buffer = io.BytesIO()
        Image.new("RGB", (40, 24), "orange").save(buffer, "PNG")
        with alice.expect_response("**/api/source/upload/") as upload:
            alice.locator("#media-file").set_input_files({"name": "mire.png", "mimeType": "image/png", "buffer": buffer.getvalue()})
        source = upload.value.json()["id"]
        expect(alice.locator("#media-title")).to_have_text("mire.png", timeout=20000)
        alice.get_by_label("Format de sortie").select_option("webp")
        with alice.expect_response("**/launch/") as launch:
            alice.get_by_role("button", name="Convertir le média").click()
        job = launch.value.json()["id"]
        row = alice.locator(f'[data-job="{job}"]')
        with alice.expect_download() as downloaded:
            row.get_by_role("link", name="Télécharger").click(timeout=15000)
        with Image.open(downloaded.value.path()) as image:
            assert (image.format, image.size) == ("WEBP", (40, 24))
        for path in (f"/api/jobs/{source}/preview/", f"/api/jobs/{job}/download/"):
            assert bob.request.get(origin + path).status == 404
        alice.reload(wait_until="networkidle")
        expect(alice.locator("#monitor-message")).to_have_text("En attente de source")
        expect(alice.locator("#tasks")).to_be_hidden()
        assert alice.request.get(f"{origin}/api/jobs/{job}/download/").status == 200
        assert not policy_errors, policy_errors


def main(folder):
    cert, key = folder / "local.pem", folder / "local.key"
    subprocess.run([os.environ["OPENSSL_BINARY"], "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    with make_server("127.0.0.1", 0, None) as server:
        origin = f"https://127.0.0.1:{server.server_port}"
        os.environ.update(DJANGO_SETTINGS_MODULE="mediasmith.settings", MEDIASMITH_PRODUCTION="1", DEBUG="0",
                          MEDIASMITH_PUBLIC_URL=origin, ALLOWED_HOSTS="127.0.0.1", CSRF_TRUSTED_ORIGINS=origin,
                          MEDIASMITH_DATA=str(folder / "data"), MEDIASMITH_JOBS=str(folder / "data" / "jobs"),
                          MEDIASMITH_UPLOAD_TEMP=str(folder / "data" / "uploads"), MEDIASMITH_STATIC_ROOT=str(folder / "static"),
                          SECRET_KEY=secrets.token_urlsafe(64), SECRET_KEY_FILE="", DATABASE_URL="", TRUST_PROXY="0",
                          MEDIASMITH_ALLOW_UPLOADS="1", MEDIASMITH_ALLOW_DIRECT_URLS="0", MEDIASMITH_ALLOW_YOUTUBE="0",
                          MAX_INPUT_MB="2", MAX_OUTPUT_MB="2", MAX_JOB_AUX_MB="4", MIN_FREE_MB="4", MAX_STORAGE_MB="64")
        import django
        from django.contrib.auth import get_user_model
        from django.core.management import call_command
        from django.core.wsgi import get_wsgi_application
        from django.db import connections
        from django.test import override_settings
        django.setup()
        from mediasmith.models import Job

        def secure_app(environ, start):
            environ["wsgi.url_scheme"] = "https"
            return app(environ, start)

        call_command("migrate", verbosity=0)
        call_command("collectstatic", interactive=False, verbosity=0)
        app = get_wsgi_application()
        password = secrets.token_urlsafe(20)
        user = get_user_model().objects.create_user("alice", password=password)
        get_user_model().objects.create_user("bob", password=password)
        interrupted = Job.objects.create(owner=f"account:{user.pk}", kind="convert", state=Job.RUNNING, reserved_bytes=100)
        interrupted.folder.mkdir()
        partial = interrupted.folder / "result.part"
        partial.write_bytes(b"orphaned temporary output")
        server.set_app(secure_app)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        # Windows vérifie le web HTTPS. Le confinement du worker exige un noyau Linux.
        worker_env = dict(os.environ)
        if sys.platform != "linux":
            worker_env["MEDIASMITH_PRODUCTION"] = "0"
        worker = subprocess.Popen([sys.executable, "manage.py", "media_worker"], env=worker_env)
        try:
            with override_settings(REQUIRE_MEDIA_READY=sys.platform == "linux"):
                browser_check(origin, password)
            interrupted.refresh_from_db()
            assert interrupted.state == Job.ERROR and interrupted.reserved_bytes == 0
            assert not partial.exists()
        finally:
            worker.terminate()
            worker.wait(timeout=20)
            server.shutdown()
            thread.join(timeout=10)
            connections.close_all()


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        main(Path(work))
    print("HTTPS local, deux comptes, CSRF, aperçu et téléchargement privés, recharge à vide et nettoyage au démarrage vérifiés.")
