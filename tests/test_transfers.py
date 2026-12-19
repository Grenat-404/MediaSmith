"""Admission, integrity, access and output budgets, with isolated storage."""

import hashlib
import io
import os
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from mediasmith import exporting, jobs, quota
from mediasmith.models import BatchItem, Job


MIB = 1024**2
GIB = 1024 * MIB


@override_settings(REQUIRE_LOGIN=True, REQUIRE_MEDIA_READY=False, ALLOW_UPLOADS=True, UPLOAD_CHUNK_BYTES=32,
                   MAX_INPUT_BYTES=MIB, MAX_OUTPUT_BYTES=MIB, MAX_AUX_BYTES=MIB, MAX_BATCH_BYTES=2*MIB,
                   MAX_STORAGE_BYTES=64*MIB, MIN_FREE_BYTES=1, MAX_UPLOADS_PER_USER=2, MAX_UPLOADS_TOTAL=3)
class Transfers(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "jobs").mkdir()
        (root / "uploads").mkdir()
        self.enterContext(override_settings(DATA=root, JOBS=root / "jobs", UPLOAD_TEMP=root / "uploads",
                                            FILE_UPLOAD_TEMP_DIR=str(root / "uploads")))
        self.user = get_user_model().objects.create_user("test-upload")
        self.client.force_login(self.user)
        self.page = uuid.uuid4().hex
        self.headers = {"X-Transfer-Page": self.page}
        data = io.BytesIO()
        Image.new("RGB", (96, 64), "purple").save(data, "PNG")
        self.data = data.getvalue()

    def begin(self, name="source.png", size=None, group=False, token=None):
        return self.client.post("/api/transfers/" + ("?page=" + self.page if group else ""), {
            "token": token or uuid.uuid4().hex, "size": len(self.data) if size is None else size,
            "name": name, "relative_path": "root/nested/" + name if group else "",
        }, content_type="application/json", headers=self.headers)

    def chunk(self, identifier, offset, part, digest=None, client=None):
        return (client or self.client).post(f"/api/transfers/{identifier}/", part,
            content_type="application/octet-stream", headers={**self.headers, "X-Offset": str(offset),
            "X-Checksum": digest or hashlib.sha256(part).hexdigest()})

    def send(self, group=False, name="source.png"):
        identifier = self.begin(group=group, name=name).json()["id"]
        chain = bytes(32)
        for offset in range(0, len(self.data), 32):
            part = self.data[offset:offset+32]
            chain = hashlib.sha256(chain + hashlib.sha256(part).digest()).digest()
            response = self.chunk(identifier, offset, part)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["chain"], chain.hex())
        return {"transfer": identifier, "chain": chain.hex()}

    def finish(self, sealed, group=False):
        url = "/api/batch/upload/?page=" + self.page if group else "/api/source/upload/"
        return self.client.post(url, sealed, content_type="application/json", headers=self.headers)

    def test_owner_session_page_and_csrf(self):
        identity = self.begin().json()["id"]
        other = Client()
        for user in [get_user_model().objects.create_user("test-other"), self.user]:
            other.force_login(user)
            self.assertEqual(self.chunk(identity, 0, self.data[:32], client=other).status_code, 404)
            self.assertEqual(other.post(f"/api/transfers/{identity}/cancel/", headers=self.headers).status_code, 404)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        self.assertEqual(strict.post("/api/transfers/", headers=self.headers).status_code, 403)
        self.headers["X-Transfer-Page"] = uuid.uuid4().hex
        self.assertEqual(self.chunk(identity, 0, self.data[:32]).status_code, 404)
        self.assertEqual((Job.objects.get(pk=identity).folder / "source.bin").stat().st_size, 0)

    def test_replay_bad_block_and_cancel(self):
        token = uuid.uuid4().hex
        identity = self.begin(token=token).json()["id"]
        self.assertEqual(self.begin(token=token).json()["id"], identity)
        block = self.data[:32]
        self.assertEqual(self.chunk(identity, 32, block).status_code, 400)
        self.assertEqual(self.chunk(identity, 0, block[:-1]).status_code, 400)
        self.assertEqual(self.chunk(identity, 0, block, "bad").status_code, 422)
        for _ in range(2):
            self.assertEqual(self.chunk(identity, 0, block).json()["offset"], 32)
        folder = Job.objects.get(pk=identity).folder
        self.assertEqual((folder / "source.bin").read_bytes(), block)
        self.assertEqual(self.finish({"transfer": identity, "chain": "bad"}).status_code, 400)
        self.assertEqual(self.client.post(f"/api/transfers/{identity}/cancel/", headers=self.headers).status_code, 200)
        self.assertFalse(folder.exists())
        self.assertFalse(Job.objects.exists())

    def test_worker_rechecks_sealed_bytes(self):
        sealed = self.send()
        self.assertEqual(self.finish({**sealed, "chain": "wrong"}).status_code, 400)
        self.assertEqual(self.finish(sealed).status_code, 202)
        job = Job.objects.get()
        (job.folder / "source.bin").write_bytes(b"x" * len(self.data))
        jobs.process_job(job)
        job.refresh_from_db()
        self.assertEqual(job.state, Job.ERROR)
        self.assertIn("altéré", job.error)
        self.assertFalse((job.folder / "source.bin").exists())

    def test_quota_and_abandoned_transfer(self):
        self.assertEqual(self.begin(size=MIB + 1).status_code, 413)
        self.assertEqual(self.begin(size=0).status_code, 400)
        with override_settings(MAX_STORAGE_BYTES=1):
            self.assertEqual(self.begin().status_code, 400)
        with override_settings(MIN_FREE_BYTES=2**60):
            self.assertEqual(self.begin().status_code, 400)
        with override_settings(MAX_BATCH_BYTES=MIB):
            identity = self.begin(size=MIB, group=True).json()["id"]
            self.assertEqual(self.begin(group=True).status_code, 400)
        with override_settings(MAX_QUEUE_PER_SESSION=1):
            self.assertEqual(self.begin().status_code, 429)
        self.assertEqual(self.begin().status_code, 200)
        self.assertEqual(self.begin().status_code, 429)
        job = Job.objects.get(pk=identity)
        Job.objects.filter(pk=identity).update(updated=timezone.now() - timedelta(seconds=settings.MAX_UPLOAD_SECONDS+1))
        jobs.expire()
        self.assertFalse(job.folder.exists())
        self.assertEqual(self.begin().status_code, 200)

    def test_real_exports_and_selected_zip(self):
        sealed = self.send(group=True)
        for _ in range(2):
            self.assertEqual(self.finish(sealed, group=True).status_code, 202)
        item = BatchItem.objects.get()
        jobs.process_job(item.source_job)
        item.refresh_from_db()
        self.assertEqual(item.source_job.state, Job.READY)
        change = "/api/batch/change/?page=" + self.page
        ids = {"items": [str(item.pk)]}
        def action(operation, **options):
            return self.client.post(change, {**ids, "action": operation, **options}, content_type="application/json")
        self.assertEqual(action("apply", format="bmp", pattern="{nom}_{numero}_{format}.{extension}").json()
                         ["items"][0]["proposed_name"], "source_01_BMP.bmp")
        self.assertEqual(action("launch").json()["changed"], 1)
        item.refresh_from_db()
        jobs.process_job(item.export_job)
        item.refresh_from_db()
        result = item.export_job.result
        self.assertEqual(result["name"], "source_01_BMP.bmp")
        self.assertGreater(result["size"], len(self.data))
        self.assertFalse(item.export_job.payload["options"]["target"])
        zip_url = "/api/batch/archive/?page=" + self.page
        response = self.client.post(zip_url, ids, content_type="application/json")
        self.assertEqual(response.status_code, 202)
        archive = Job.objects.get(pk=response.json()["id"])
        self.assertEqual(archive.payload["members"][0][-1], "root/nested/source_01_BMP.bmp")
        self.assertEqual(action("cancel-selected", items=[str(uuid.uuid4())]).status_code, 404)
        self.assertEqual(action("remove-selected").json()["items"], [])

    def test_cancel_selected_preserves_source_and_next_export(self):
        for name in ("first.png", "next.png"):
            sealed = self.send(group=True, name=name)
            self.assertEqual(self.finish(sealed, group=True).status_code, 202)
            jobs.process_job(Job.objects.get(pk=sealed["transfer"]))
        first, following = BatchItem.objects.order_by("created", "name")
        change = "/api/batch/change/?page=" + self.page
        self.assertEqual(self.client.post(change, {"action": "launch"},
                                         content_type="application/json").json()["changed"], 2)
        response = self.client.post(change, {"action": "cancel-selected", "items": [str(first.pk)]},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)
        first.refresh_from_db()
        following.refresh_from_db()
        self.assertEqual(first.export_job.state, Job.CANCELLED)
        self.assertEqual((first.source_job.folder / "source.bin").read_bytes(), self.data)
        self.assertEqual(following.export_job.state, Job.QUEUED)
        jobs.process_job(following.export_job)
        following.refresh_from_db()
        self.assertEqual(following.export_job.state, Job.DONE)

    def test_real_custom_target(self):
        sealed = self.send()
        source = self.finish(sealed).json()["id"]
        jobs.process_job(Job.objects.get(pk=source))
        response = self.client.post(f"/api/jobs/{source}/launch/", {"format": "jpg", "target_mb": 0.027},
                                    content_type="application/json")
        job = Job.objects.get(pk=response.json()["id"])
        jobs.process_job(job)
        job.refresh_from_db()
        self.assertEqual(job.state, Job.DONE)
        self.assertEqual(job.result["target_bytes"], int(0.027 * MIB))
        self.assertLessEqual(job.result["verified_size"], job.result["target_bytes"])

    @override_settings(MAX_INPUT_BYTES=15*GIB, MAX_OUTPUT_BYTES=15*GIB)
    def test_large_sizes_simulated_at_worker_and_admission_boundaries(self):
        # Exercise admission and the final reported size without allocating GiBs.
        for incoming, size in [(500*MIB, 800*MIB), (2*GIB, 3*GIB), (10*GIB, 12*GIB),
                               (14*GIB, 14*GIB+512*MIB), (15*GIB, 15*GIB), (14*GIB, 15*GIB+1), (14*GIB, 16*GIB)]:
            with self.subTest(size=size):
                job = Job(owner="test", kind="convert", info={"type": "image", "title": "test.png"},
                          payload={"options": {"format": "bmp", "video_encoder": "", "audio_encoder": ""}})
                with patch.object(quota, "check_storage"):
                    quota.reserve_job(job, incoming)
                self.assertEqual(job.payload["output_limit"], 15*GIB)
                job.folder.mkdir()
                job.save()
                fake = {"file": "result.bmp", "size": size}
                with patch.object(exporting, "run_image", return_value=fake):
                    jobs.process_job(job)
                job.refresh_from_db()
                self.assertEqual(job.state, Job.DONE if size <= 15*GIB else Job.ERROR)

    def test_environment_uses_common_limit(self):
        with TemporaryDirectory() as root:
            env = {**os.environ, "MEDIASMITH_DATA": root, "MAX_INPUT_MB": "4096", "MAX_OUTPUT_MB": "1024",
                   "MEDIASMITH_JOBS": str(Path(root) / "jobs"), "MEDIASMITH_UPLOAD_TEMP": str(Path(root) / "uploads"),
                   "MAX_BATCH_MB": "1000"}
            subprocess.run([sys.executable, "-c", "import mediasmith.settings as s; "
                            "assert s.MAX_OUTPUT_BYTES == s.MAX_INPUT_BYTES == s.MAX_BATCH_BYTES == 4*1024**3"],
                           env=env, check=True)
