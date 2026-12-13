import io
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from mediasmith.jobs import finish_cancellation, set_job
from mediasmith.models import BatchItem, Job


@override_settings(REQUIRE_LOGIN=False)
class BatchTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        jobs = root / "jobs"
        jobs.mkdir()
        uploads = root / "uploads"
        uploads.mkdir()
        self.enterContext(override_settings(DATA=root, JOBS=jobs, FILE_UPLOAD_TEMP_DIR=str(uploads)))
        self.browser = Client()
        self.assertEqual(self.browser.get("/api/batch/").status_code, 200)

    def action(self, action, **data):
        return self.browser.post("/api/batch/change/", {"action": action, **data}, content_type="application/json")

    def add_file(self, relative_path=""):
        result = self.browser.post("/api/batch/upload/", {
            "file": SimpleUploadedFile("meme.png", b"fixture", content_type="image/png"),
            "relative_path": relative_path,
        })
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()["items"][-1]

    def test_links_validation_and_cancellation(self):
        result = self.action(
            "urls", urls="https://youtu.be/fixture0001\nhttps://www.youtube.com/watch?v=fixture0001\nnon\nhttps://example.org/a.png",
        )
        self.assertEqual(result.status_code, 200)
        a, b, c, d = result.json()["items"]
        self.assertEqual(a["type"], "YouTube")
        self.assertIn("double", b["error"])
        self.assertIn("valide", c["error"])
        self.assertEqual(self.action("cancel", item=d["id"]).json()["items"][-1]["state"], Job.CANCELLED)
        self.assertEqual(self.action("retry", item=d["id"]).json()["items"][-1]["state"], Job.QUEUED)
        self.assertEqual(self.action("remove", item=d["id"]).status_code, 200)
        self.assertEqual(len(self.browser.get("/api/batch/").json()["items"]), 3)
        self.assertEqual(Client().get("/api/batch/").json(), {"items": []})

    def test_scoped_batches_keep_legacy_work_and_other_pages_separate(self):
        legacy = self.add_file()
        first = "a" * 32
        second = "b" * 32
        response = self.browser.post(f"/api/batch/change/?page={first}",
                                     {"action": "urls", "urls": "https://example.org/a.png"},
                                     content_type="application/json")
        current, = response.json()["items"]
        self.assertNotEqual(current["id"], legacy["id"])
        self.assertEqual(self.browser.get(f"/api/batch/?page={second}").json(), {"items": []})
        denied = self.browser.post(f"/api/batch/change/?page={second}",
                                   {"action": "cancel", "item": current["id"]},
                                   content_type="application/json")
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.browser.get(f"/api/batch/archive/?page={second}").status_code, 400)
        identity, = current["jobs"]
        self.assertEqual([job["id"] for job in self.browser.get(f"/api/jobs/?ids={identity}").json()["jobs"]], [identity])
        self.assertEqual(self.browser.get("/api/jobs/?ids=").json(), {"jobs": []})
        self.assertEqual(self.browser.get("/api/batch/").json()["items"][0]["id"], legacy["id"])

    def test_job_cancellation_preserves_originals_and_completed_results(self):
        entry = self.add_file()
        item = BatchItem.objects.get(pk=entry["id"])
        source = item.source_job
        (source.folder / "preview.png").write_bytes(b"temporary")
        path = f"/api/jobs/{source.pk}/cancel/"
        self.assertEqual(Client().post(path).status_code, 404)
        self.assertEqual(self.browser.post(path).json()["state"], Job.CANCELLED)
        self.assertEqual(list(source.folder.iterdir()), [source.folder / "source.bin"])

        running = Job.objects.create(owner=item.owner, kind="convert", state=Job.RUNNING, stage="converting")
        running.folder.mkdir()
        (running.folder / "result.mp4").write_bytes(b"temporary")
        path = f"/api/jobs/{running.pk}/cancel/"
        self.assertEqual(self.browser.post(path).json()["state"], Job.CANCELLING)
        self.assertFalse(set_job(running, state=Job.DONE, stage=Job.DONE))
        finish_cancellation(running)
        self.assertEqual(self.browser.post(path).json()["state"], Job.CANCELLED)
        self.assertEqual(list(running.folder.iterdir()), [])
        self.assertEqual((source.folder / "source.bin").read_bytes(), b"fixture")

        result = {"name": "film.mp4", "file": "result.mp4", "format": "MP4", "size": 6}
        done = Job.objects.create(owner=item.owner, kind="convert", state=Job.DONE, stage=Job.DONE, result=result)
        done.folder.mkdir()
        (done.folder / result["file"]).write_bytes(b"result")
        late = self.browser.post(f"/api/jobs/{done.pk}/cancel/").json()
        self.assertEqual(late["state"], Job.DONE)
        download = self.browser.get(late["result"]["url"])
        self.assertEqual(b"".join(download.streaming_content), b"result")
        download.close()

    def test_zip_contains_successes_and_disambiguates_names(self):
        for folder in ("Racine/Sous", "Racine/Sous", ""):
            relative = f"{folder}/meme.png" if folder else ""
            identity = self.add_file(relative)["id"]
            item = BatchItem.objects.get(pk=identity)
            job = Job.objects.create(
                owner=item.owner, kind="convert", state=Job.DONE, stage=Job.DONE,
                result={"name": "meme.webp", "file": "result.webp", "size": 6, "format": "WEBP"},
            )
            job.folder.mkdir()
            (job.folder / "result.webp").write_bytes(b"fixture")
            item.export_job = job
            item.save()
        self.action("urls", urls="invalide")
        response = self.browser.get("/api/batch/archive/")
        self.assertEqual(response.status_code, 200)
        data = b"".join(response.streaming_content)
        response.close()
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(set(archive.namelist()), {"Racine/Sous/meme.webp", "Racine/Sous/meme (2).webp", "meme.webp"})
            self.assertEqual(archive.testzip(), None)
        self.assertEqual(Client().get("/api/batch/archive/").status_code, 400)
