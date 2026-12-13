import io
import ipaddress
import secrets
import shutil
from datetime import timedelta
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.response import addinfourl
from unittest.mock import Mock, patch
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from PIL import Image
from yt_dlp.networking.common import Request, Response
from yt_dlp.networking.exceptions import RequestError, TransportError

from mediasmith import batch, jobs, private_files, quota, remote, yt_network
from mediasmith.errors import MediaError
from mediasmith.management.commands.media_worker import settle
from mediasmith.models import BatchItem, Job, UploadLease


STORAGES = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(REQUIRE_LOGIN=True, SESSION_ENGINE="django.contrib.sessions.backends.db", STORAGES=STORAGES,
                   SECURE_SSL_REDIRECT=True, SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True,
                   SECURE_HSTS_SECONDS=600, ALLOWED_HOSTS=["testserver"], MAX_INPUT_BYTES=2**20,
                   MAX_OUTPUT_BYTES=2**20, MAX_AUX_BYTES=2**20, MIN_FREE_BYTES=1)
class ProductionAccess(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.jobs, self.uploads = root / "jobs", root / "uploads"
        self.jobs.mkdir()
        self.uploads.mkdir()
        self.enterContext(override_settings(DATA=root, JOBS=self.jobs, UPLOAD_TEMP=self.uploads, FILE_UPLOAD_TEMP_DIR=str(self.uploads)))
        self.password = secrets.token_urlsafe(24)
        self.alice_user = get_user_model().objects.create_user("alice", password=self.password)
        self.bob_user = get_user_model().objects.create_user("bob", password=self.password)
        self.alice = self.login("alice")
        self.bob = self.login("bob")

    def login(self, name):
        client = Client(enforce_csrf_checks=True)
        response = client.get("/connexion/", secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(client.cookies["csrftoken"]["secure"])
        response = self.post(client, "/connexion/", {"username": name, "password": self.password})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(client.cookies["sessionid"]["secure"])
        self.assertTrue(client.cookies["sessionid"]["httponly"])
        return client

    def post(self, client, path, data=None, *, as_json=False):
        kwargs = {"secure": True, "HTTP_ORIGIN": "https://testserver", "HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value}
        if as_json:
            kwargs["content_type"] = "application/json"
        return client.post(path, data or {}, **kwargs)

    def fixture(self, name="mire.png"):
        buffer = io.BytesIO()
        Image.new("RGB", (40, 24), "orange").save(buffer, "PNG")
        return SimpleUploadedFile(name, buffer.getvalue(), content_type="application/octet-stream")

    def test_from_login_to_private_preview_result_attachment_and_zip(self):
        page = "a" * 32
        added = self.post(self.alice, f"/api/batch/upload/?page={page}", {"file": self.fixture()})
        self.assertEqual(added.status_code, 200, added.content)
        row, = added.json()["items"]
        source = Job.objects.get(pk=row["jobs"][0])
        self.assertEqual(source.owner, f"account:{self.alice_user.pk}")
        jobs.process_job(source)
        source.refresh_from_db()
        self.assertEqual(source.state, Job.READY, source.error)
        archive = f"/api/batch/archive/?page={page}"
        result = self.post(self.alice, f"/api/batch/change/?page={page}", {"action": "launch"}, as_json=True)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()["changed"], 1, result.json())
        output = Job.objects.get(pk=result.json()["items"][0]["jobs"][-1])
        jobs.process_job(output)
        output.refresh_from_db()
        self.assertEqual(output.state, Job.DONE, output.error)
        (output.folder / "sub.vtt").write_text("WEBVTT\n", encoding="utf-8")
        output.result["attachments"] = [{"file": "sub.vtt", "name": "mire.vtt", "size": 7}]
        output.save(update_fields=["result"])

        preview = f"/api/jobs/{source.pk}/preview/"
        download = f"/api/jobs/{output.pk}/download/"
        attachment = f"/api/jobs/{output.pk}/attachments/0/"
        cancel = f"/api/jobs/{output.pk}/cancel/"
        anonymous = Client(enforce_csrf_checks=True)
        self.assertRedirects(anonymous.get("/", secure=True), "/connexion/?next=/", fetch_redirect_response=False)
        self.assertEqual(anonymous.get("/inscription/", secure=True).status_code, 404)
        for path in (f"/api/jobs/{source.pk}/", preview, download, attachment, archive):
            self.assertEqual(anonymous.get(path, secure=True).status_code, 401)
            reply = self.bob.get(path, secure=True)
            self.assertEqual(reply.status_code, 400 if path == archive else 404, path)
            own = self.alice.get(path, secure=True)
            self.assertEqual(own.status_code, 200)
            self.assertIn("no-store", own.headers["Cache-Control"])
            own.close()
        self.assertEqual(anonymous.post(cancel, secure=True).status_code, 401)
        self.assertEqual(self.bob.post(cancel, secure=True).status_code, 403)
        self.assertEqual(self.post(self.bob, cancel, as_json=True).status_code, 404)
        self.assertEqual(self.post(self.alice, cancel, as_json=True).json()["state"], Job.DONE)
        response = self.alice.get(archive, secure=True)
        with ZipFile(io.BytesIO(b"".join(response.streaming_content))) as zipped:
            self.assertEqual(set(zipped.namelist()), {output.result["name"], "mire.vtt"})
        response.close()
        with override_settings(MAX_BATCH_BYTES=1):
            self.assertEqual(self.alice.get(archive, secure=True).status_code, 400)
        with override_settings(PRODUCTION=True):
            self.assertEqual(self.alice.get(archive, secure=True).status_code, 400)
            queued_zip = self.post(self.alice, archive, as_json=True)
            self.assertEqual(queued_zip.status_code, 202, queued_zip.content)
            zip_job = Job.objects.get(pk=queued_zip.json()["id"])
            jobs.process_job(zip_job)
            zip_job.refresh_from_db()
            self.assertEqual(zip_job.state, Job.DONE, zip_job.error)
            self.assertEqual(self.bob.get(archive, secure=True).status_code, 400)
            self.assertEqual(self.bob.get(f"/api/jobs/{zip_job.pk}/download/", secure=True).status_code, 404)
            response = self.alice.get(archive, secure=True)
            with ZipFile(io.BytesIO(b"".join(response.streaming_content))) as zipped:
                self.assertEqual(set(zipped.namelist()), {output.result["name"], "mire.vtt"})
            response.close()

        reopened = self.alice.get("/", secure=True)
        self.assertNotContains(reopened, str(output.pk))
        self.assertContains(reopened, 'id="tasks" aria-labelledby="tasks-title" tabindex="-1" hidden')
        self.post(self.alice, "/deconnexion/")
        self.assertEqual(self.alice.get(download, secure=True).status_code, 401)
        returned = self.login("alice")
        response = returned.get(download, secure=True)
        self.assertEqual(response.status_code, 200)
        response.close()

    def test_thumbnail_and_caption_are_private(self):
        source = Job.objects.create(owner=f"account:{self.alice_user.pk}", kind="youtube", state=Job.READY,
                                    info={"preview": "youtube", "thumbnail": "https://i.ytimg.com/old.jpg",
                                          "subtitles": [{"id": "yt:creator:fr"}],
                                          "_caption_sources": {"yt:creator:fr": "https://www.youtube.com/api/timedtext"}})
        source.folder.mkdir()
        (source.folder / "thumbnail.jpg").write_bytes(b"mock-thumbnail")
        job_url = f"/api/jobs/{source.pk}"
        data = self.alice.get(f"{job_url}/", secure=True).json()["info"]
        self.assertEqual(data["thumbnail"], f"{job_url}/preview/")
        self.assertNotIn("_caption_sources", data)
        with patch("mediasmith.jobs.subtitles.preview_youtube_url", return_value="WEBVTT\n") as caption:
            self.assertEqual(self.bob.get(f"{job_url}/preview/", secure=True).status_code, 404)
            uri = f"{job_url}/caption/?track=yt:creator:fr"
            self.assertEqual(self.bob.get(uri, secure=True).status_code, 404)
            self.assertEqual(self.post(self.bob, f"{job_url}/caption/", {"track": "yt:creator:fr"}, as_json=True).status_code, 404)
            self.assertEqual(self.alice.get(uri, secure=True).status_code, 404)
            queued = self.post(self.alice, f"{job_url}/caption/", {"track": "yt:creator:fr"}, as_json=True)
            self.assertEqual(queued.status_code, 202)
            self.assertEqual(self.post(self.alice, f"{job_url}/caption/", {"track": "yt:creator:fr"}, as_json=True).json()["id"],
                             queued.json()["id"])
            caption.assert_not_called()
            jobs.process_job(Job.objects.get(pk=queued.json()["id"]))
            caption.assert_called_once()
            self.assertContains(self.alice.get(uri, secure=True), "WEBVTT")

    def test_queue_batch_upload_storage_and_source_limits(self):
        page = "b" * 32
        file_url = f"/api/batch/upload/?page={page}"
        size = len(self.fixture().read())
        with override_settings(MAX_BATCH_BYTES=2 * size - 1):
            result = self.post(self.alice, file_url, {"file": self.fixture()})
            self.assertEqual(result.status_code, 200, result.content)
            rejected = self.post(self.alice, file_url, {"file": self.fixture()})
            self.assertEqual(rejected.status_code, 413, rejected.content)
            self.assertEqual(BatchItem.objects.count(), 1)
        with override_settings(MAX_QUEUE_PER_SESSION=1):
            rejected = self.post(self.alice, "/api/source/upload/", {"file": self.fixture()})
            self.assertContains(rejected, "file de traitements est pleine", status_code=400)
            self.assertEqual(self.post(self.bob, "/api/source/upload/", {"file": self.fixture()}).status_code, 202)
        with override_settings(MAX_STORAGE_BYTES=512):
            rejected = self.post(self.alice, "/api/source/upload/", {"file": self.fixture()})
            self.assertContains(rejected, "stockage disponible est insuffisant", status_code=507)
        with patch("mediasmith.quota.shutil.disk_usage", return_value=shutil._ntuple_diskusage(1024, 1024, 0)):
            rejected = self.post(self.alice, "/api/source/upload/", {"file": self.fixture()})
            self.assertContains(rejected, "stockage disponible est insuffisant", status_code=507)
        with override_settings(ALLOW_UPLOADS=False, ALLOW_DIRECT_URLS=False, ALLOW_YOUTUBE=False):
            self.assertEqual(self.post(self.alice, "/api/source/upload/", {"file": self.fixture()}).status_code, 403)
            for name in ("url", "youtube"):
                reply = self.post(self.alice, f"/api/source/{name}/", {"url": "https://exemple.test/test"}, as_json=True)
                self.assertEqual(reply.status_code, 400)
                self.assertIn("désactivé", reply.json()["error"])
        self.assertEqual(UploadLease.objects.count(), 0)
        self.assertEqual(list(self.uploads.iterdir()), [])

    def test_invalid_file_and_cleanup_after_interruption(self):
        response = self.post(self.alice, "/api/source/upload/", {"file": SimpleUploadedFile("trompeur.jpg", b"not media", content_type="image/jpeg")})
        self.assertEqual(response.status_code, 202, response.content)
        bad = Job.objects.get(pk=response.json()["id"])
        jobs.process_job(bad)
        bad.refresh_from_db()
        self.assertEqual(bad.state, Job.ERROR)
        self.assertEqual(list(bad.folder.iterdir()), [])
        for state, expected in ((Job.RUNNING, Job.ERROR), (Job.CANCELLING, Job.CANCELLED)):
            with self.subTest(state=state):
                job = Job.objects.create(owner=bad.owner, kind="convert", state=state, reserved_bytes=123)
                job.folder.mkdir()
                (job.folder / "result.part").write_bytes(b"incomplete")
                settle(job, "Le service a été interrompu pendant le traitement.")
                job.refresh_from_db()
                self.assertEqual((job.state, job.reserved_bytes), (expected, 0))
                self.assertEqual(list(job.folder.iterdir()), [])
        staging = Job.objects.create(owner=bad.owner, kind="inspect", state=Job.STAGING, reserved_bytes=123)
        staging.folder.mkdir()
        (staging.folder / "source.bin").write_bytes(b"incomplete")
        past = timezone.now() - timedelta(seconds=settings.MAX_UPLOAD_SECONDS + 1)
        Job.objects.filter(pk=staging.pk).update(updated=past)
        upload = self.uploads / "interruption.upload.bin"
        upload.write_bytes(b"temporary")
        UploadLease.objects.create(size=100, expires=past, filename=upload.name)
        jobs.expire()
        self.assertFalse(upload.exists())
        self.assertFalse(staging.folder.exists())

    @override_settings(MAX_LOGIN_ATTEMPTS=2)
    def test_csrf_and_login_throttling(self):
        anon = Client(enforce_csrf_checks=True)
        self.assertEqual(anon.post("/connexion/", {"username": "alice", "password": self.password}, secure=True).status_code, 403)
        anon.get("/connexion/", secure=True)
        first = self.post(anon, "/connexion/", {"username": "alice", "password": "wrong"})
        self.assertEqual(first.status_code, 200)
        blocked = self.post(anon, "/connexion/", {"username": " alice ", "password": self.password})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked.headers)

    @override_settings(PRODUCTION=True, MAX_REQUESTS_PER_USER=2, MAX_REQUESTS_PER_IP=3)
    def test_api_throttling_per_user_and_ip(self):
        path = "/api/jobs/"
        shared_ip = "192.0.2.10"
        for _ in range(2):
            self.assertEqual(self.alice.get(path, secure=True, REMOTE_ADDR=shared_ip).status_code, 200)
        limited = self.alice.get(path, secure=True, REMOTE_ADDR=shared_ip)
        self.assertContains(limited, "pour ce compte", status_code=429)
        self.assertIn("no-store", limited.headers["Cache-Control"])
        self.assertEqual(limited.headers["Retry-After"], "60")
        limited_ip = self.bob.get(path, secure=True, REMOTE_ADDR=shared_ip)
        self.assertEqual(limited_ip.status_code, 429)
        self.assertIn("Trop de requêtes", limited_ip.json()["error"])
        self.assertEqual(self.bob.get(path, secure=True, REMOTE_ADDR="192.0.2.11").status_code, 200)
        stranger = Client()
        for _ in range(3):
            self.assertEqual(stranger.get(path, secure=True, REMOTE_ADDR="192.0.2.12").status_code, 401)
        self.assertEqual(stranger.get(path, secure=True, REMOTE_ADDR="192.0.2.12").status_code, 429)

    def test_multipart_files_only_go_to_media_endpoints(self):
        with patch("mediasmith.quota.reserve_upload") as reserve:
            response = self.post(self.alice, "/connexion/", {"file": self.fixture()})
            self.assertIn(response.status_code, (200, 302))
            self.post(self.alice, "/compte/mot-de-passe/", {"file": self.fixture()})
            anonymous = Client()
            reply = anonymous.post("/api/source/upload/", {"file": self.fixture()}, secure=True)
            self.assertEqual(reply.status_code, 401)
            reserve.assert_not_called()
        multiple = self.post(self.alice, "/api/source/upload/", {"file": [self.fixture(), self.fixture()]})
        self.assertEqual(multiple.status_code, 400)
        self.assertFalse(UploadLease.objects.exists())
        self.assertFalse(Job.objects.exists())
        self.assertEqual(list(self.uploads.iterdir()), [])

    @override_settings(PRODUCTION=True)
    def test_batch_and_job_status_redact_legacy_diagnostic(self):
        owner = f"account:{self.alice_user.pk}"
        page = "c" * 32
        job = Job.objects.create(owner=owner, kind="inspect", state=Job.ERROR, stage=Job.ERROR,
                                 payload={"diagnostic": {"engine": "secret-jeton-test", "stage": "analysis"}})
        BatchItem.objects.create(owner=owner, page=page, name="mire", source_kind="file", source_job=job)
        for route in (f"/api/jobs/{job.pk}/", f"/api/batch/?page={page}"):
            response = self.alice.get(route, secure=True)
            self.assertNotContains(response, "secret-jeton-test")

    @override_settings(MAX_BATCH_FILES=2, MAX_BATCH_ITEMS_PER_USER=2, ALLOW_DIRECT_URLS=True)
    def test_batch_item_limit_applies_across_pages(self):
        route = "/api/batch/change/?page="
        data = {"action": "urls", "urls": "fichier invalide\nautre fichier invalide"}
        self.assertEqual(self.post(self.alice, route + "d" * 32, data, as_json=True).status_code, 200)
        response = self.post(self.alice, route + "e" * 32, data, as_json=True)
        self.assertContains(response, "a atteint sa limite", status_code=400)
        self.assertEqual(self.post(self.bob, route + "f" * 32, data, as_json=True).status_code, 200)

    def test_private_handle_rejects_traversal_and_non_regular_file(self):
        job = Job.objects.create(owner=f"account:{self.alice_user.pk}", kind="inspect")
        job.folder.mkdir()
        (job.folder / "result.bin").write_bytes(b"fixture")
        (job.folder / "directory").mkdir()
        with private_files.open_file(job.folder / "result.bin") as fixture:
            self.assertEqual(fixture.read(), b"fixture")
        for invalid in (self.jobs / "result.bin", job.folder / ".." / "result.bin", job.folder / "directory"):
            with self.subTest(path=invalid.name), self.assertRaises((FileNotFoundError, PermissionError)):
                private_files.open_file(invalid)

    def test_private_handle_and_quota_reject_a_symbolic_link(self):
        public = self.jobs.parent / "sentinelle.txt"
        public.write_bytes(b"outside")
        job = Job.objects.create(owner=f"account:{self.alice_user.pk}", kind="inspect")
        job.folder.mkdir()
        alias = job.folder / "result.bin"
        try:
            alias.symlink_to(public)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Le compte Windows ne possède pas le droit de créer un lien symbolique.")
            raise
        with self.assertRaises(FileNotFoundError):
            private_files.open_file(alias)
        self.assertEqual(quota.workspace_size(job.folder), 0)
        jobs.clear_job(job)
        self.assertEqual(public.read_bytes(), b"outside")


class ArchiveNames(SimpleTestCase):
    def test_archive_aliases_stay_relative_and_distinct(self):
        display = "m" * 155 + ".webm"
        owner = "account:2"
        source = Job(owner=owner, result={"file": "result.webm", "name": display})
        items = [BatchItem(owner=owner, relative_path=f"Dossier/con/{display}", export_job=source) for _ in range(2)]
        aliases = [alias for _, alias in batch.archive_members(items)]
        self.assertEqual(len(set(aliases)), 2)
        for alias in aliases:
            self.assertTrue(alias.startswith("Dossier/_con/"))
            self.assertEqual(batch.normal_path(alias, archive=True), alias)
        for name in ("../mire", "/dossier/mire", "C:\\dossier\\mire"):
            with self.assertRaises(MediaError):
                batch.normal_path(name)


class EgressChecks(SimpleTestCase):
    @override_settings(PUBLIC_HOST="media.example.test", EGRESS_DENY_HOSTS=[], EGRESS_DENY_NETWORKS=(ipaddress.ip_network("12.0.0.0/8"),))
    def test_protected_origin_alias_cloud_and_ipv6_fail_closed(self):
        def resolver(host, port, **kwargs):
            destination = {"media.example.test": "8.8.8.8", "alias.test": "8.8.8.8", "test.public": "9.9.9.9"}.get(host, host)
            targets = destination.split(",")
            return [(0, 0, 0, "", (address, port)) for address in targets]

        with patch("mediasmith.remote.socket.getaddrinfo", side_effect=resolver):
            for host in ("media.example.test", "alias.test", "168.63.129.16", "169.254.169.254", "12.0.0.1",
                         "::1", "::ffff:10.0.0.1", "fc00::1", "64:ff9b::a00:1", "9.9.9.9,10.0.0.1"):
                with self.subTest(host=host), self.assertRaises(MediaError):
                    remote.public_addresses(host, 443)
            self.assertEqual(remote.public_addresses("test.public", 443), ["9.9.9.9"])

    def test_guard_pins_before_tls_and_rejects_an_internal_destination(self):
        handler = yt_network.PinnedHTTPS()
        with patch.object(handler, "do_open") as opening, patch("mediasmith.remote.public_addresses", return_value=["8.8.8.8"]) as resolve:
            for url in ("http://www.youtube.com/", "https://127.0.0.1/", "https://www.youtube.com.offsite.test/"):
                with self.assertRaises(RequestError):
                    handler.https_open(yt_network.urllib.Request(url))
            opening.assert_not_called()
            handler.https_open(yt_network.urllib.Request("https://www.youtube.com/"))
            resolve.assert_called_once_with("www.youtube.com", 443)
            connector = opening.call_args.args[0]
            with patch("mediasmith.remote.socket.create_connection", return_value=Mock()) as connect:
                connection = connector("ignored-host")
                connection._create_connection(("ignored-host", 443), timeout=1, source_address=None)
                connect.assert_called_once_with(("8.8.8.8", 443), 1, None)

    def test_only_guarded_youtube_transport_is_installed_and_checks_redirects(self):
        with yt_network.ProtectedYoutubeDL({"quiet": True, "proxy": ""}) as tool:
            self.assertEqual(list(tool._request_director.handlers), [yt_network.PinnedUrllibRH.RH_KEY])
            tool.limit_transfer(5)
            transport = tool._request_director.handlers[yt_network.PinnedUrllibRH.RH_KEY]
            self.assertEqual(transport.transfer.remaining, 5)
            headers = Message()
            headers["Location"] = "https://127.0.0.1/destination"
            redirected = addinfourl(io.BytesIO(b"unused"), headers, "https://www.youtube.com/test", 302)
            redirected.msg = "Found"
            with patch.object(yt_network.PinnedHTTPS, "do_open", return_value=redirected) as opening, patch(
                "mediasmith.remote.public_addresses", return_value=["8.8.8.8"]
            ):
                with self.assertRaises(RequestError):
                    tool.urlopen(Request("https://www.youtube.com/test"))
                opening.assert_called_once()
            source = Response(io.BytesIO(b"123"), "https://i.ytimg.com/f", {})
            self.assertEqual(yt_network.BoundedResponse(source, transport.transfer).read(3), b"123")
            other = Response(io.BytesIO(b"456"), "https://i.ytimg.com/g", {})
            with self.assertRaises(TransportError):
                yt_network.BoundedResponse(other, transport.transfer).read(3)

    @override_settings(PUBLIC_HOST=None, EGRESS_DENY_HOSTS=[], ALLOW_PLAINTEXT_HTTP=False)
    def test_direct_redirect_checks_fresh_dns_and_never_opens_restricted_destination(self):
        for value in ("file:///sentinelle.txt", "http://example.test/mire", "https://example.test:8000/mire"):
            with patch("mediasmith.remote.socket.getaddrinfo") as resolve, self.assertRaises(MediaError):
                remote.fetch(value, Path("mire"), Mock())
            resolve.assert_not_called()
        reply = Mock(status=302)
        reply.getheader.return_value = "/mire"
        with patch("mediasmith.remote.socket.getaddrinfo", side_effect=[
            [(0, 0, 0, "", ("9.9.9.9", 443))], [(0, 0, 0, "", ("127.0.0.1", 443))],
        ]) as resolve, patch("mediasmith.remote.open_http", return_value=(Mock(), reply)) as opening:
            with self.assertRaisesMessage(MediaError, "internes et réservées"):
                remote.fetch("https://example.test/mire", Path("mire"), Mock())
            self.assertEqual(resolve.call_count, 2)
            opening.assert_called_once()

    @override_settings(MAX_INPUT_BYTES=5)
    def test_unknown_response_sizes_are_bounded(self):
        source = Response(io.BytesIO(b"abcdefgh"), "https://i.ytimg.com/f", {})
        bounded = yt_network.BoundedResponse(source)
        self.assertEqual(bounded.read(3), b"abc")
        with self.assertRaises(TransportError):
            bounded.read(3)
        with TemporaryDirectory() as work, patch("mediasmith.remote.public_addresses", return_value=["8.8.8.8"]), patch(
            "mediasmith.remote.open_http"
        ) as opening:
            response = Mock(status=200, chunked=True)
            response.getheader.side_effect = lambda name, default=None: default
            response.read.side_effect = [b"1234", b"56", b""]
            opening.return_value = (Mock(), response)
            target = Path(work) / "fixture"
            with self.assertRaisesMessage(MediaError, "limite de taille"):
                remote.fetch("https://exemple.test/f", target, Mock())
            self.assertEqual(target.read_bytes(), b"1234")

    @override_settings(TRUST_PROXY=True, TRUSTED_PROXY_NETWORKS=(ipaddress.ip_network("10.1.0.0/24"),),
                       SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"), SECURE_SSL_REDIRECT=True)
    def test_tls_header_is_trusted_only_from_known_proxy_peers(self):
        client = Client()
        spoofed = client.get("/absent/", HTTP_X_FORWARDED_PROTO="https", REMOTE_ADDR="198.51.100.40")
        trusted = client.get("/absent/", HTTP_X_FORWARDED_PROTO="https", REMOTE_ADDR="10.1.0.4")
        multiple = client.get("/absent/", HTTP_X_FORWARDED_PROTO="https,http", REMOTE_ADDR="10.1.0.4")
        self.assertEqual(spoofed.status_code, 301)
        self.assertEqual(trusted.status_code, 404)
        self.assertEqual(multiple.status_code, 301)
