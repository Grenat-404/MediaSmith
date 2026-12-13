import shutil
import subprocess
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import skipUnless

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from PIL import Image

from mediasmith import exporting, media, subtitles
from mediasmith.errors import MediaError
from mediasmith.jobs import process_job
from mediasmith.models import Job

from .test_subtitles import MANUAL


@skipUnless(shutil.which(settings.FFMPEG) and shutil.which(settings.FFPROBE), "FFmpeg et ffprobe sont nécessaires.")
class CombinedExport(SimpleTestCase):
    def test_exact_trim_keeps_sound_and_picture_aligned_under_verified_limit(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "source.mp4"
            self.engine(
                "-f", "lavfi", "-i", "color=c=black:s=160x90:r=20,drawbox=c=white:t=fill:enable='between(t,12,13)'",
                "-f", "lavfi", "-i", "sine=frequency=440:r=48000,volume='if(between(t,12,13),1,0)':eval=frame",
                "-t", "48", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(source),
            )
            cover = folder / "cover.jpg"
            Image.new("RGB", (72, 72), (180, 90, 50)).save(cover)
            info = media.inspect_media(source, "source.mp4", folder)
            raw = {
                "format": "mp4", "target_mb": 10, "trim": {"start": "00:10", "end": "00:42"},
                "subtitles": {"mode": "soft", "files": [MANUAL]},
                "cover": {"action": "set", "asset": "a" * 32},
                "tags": {"title": {"action": "set", "value": "Extrait de 32 secondes"}},
            }
            options, plan = exporting.make_plan(info, raw, cover_bytes=cover.stat().st_size)
            self.assertEqual(plan["duration"], 32)
            self.assertIn("coupe précise", plan["operation"])
            self.assertEqual(plan["subtitle_mode"], "soft")
            self.assertEqual(plan["target_bytes"], 10 * 1024**2)
            with self.assertRaisesMessage(MediaError, "Augmentez la taille"):
                exporting.make_plan(info, {**raw, "target_mb": 0.01}, cover_bytes=cover.stat().st_size)

            output = folder / "result.mp4"
            try:
                result = exporting.run_av(output, SimpleNamespace(folder=folder, info=info), options,
                                          [source], f"0:{info['video_index']}", "0:a:0", lambda _: None)
            except MediaError as exc:
                self.fail(f"{exc}\n{(folder / 'engine.log').read_text(encoding='utf-8', errors='replace')}")
            self.assertEqual(result["verified_size"], output.stat().st_size)
            self.assertLessEqual(result["verified_size"], result["target_bytes"])
            details = media.probe(output)
            tracks = details["streams"]
            self.assertEqual(details["format"]["tags"]["title"], "Extrait de 32 secondes")
            self.assertAlmostEqual(float(details["format"]["duration"]), 32, delta=0.1)
            self.assertTrue(any(track["disposition"]["attached_pic"] for track in tracks))
            caption = next(track for track in tracks if track["codec_type"] == "subtitle")
            self.assertEqual(caption["tags"]["language"], "fra")
            verified = subtitles.extract_local(output, caption, folder / "normalized.srt")
            self.assertEqual([(cue.start, cue.end) for cue in subtitles.parse(verified)],
                             [(0, 2000), (10000, 12750), (30250, 32000)])
            for moment, audible, bright in (("1.5", False, False), ("2.25", True, True), ("3.5", False, False)):
                pixels = self.engine("-ss", moment, "-i", str(output), "-map", "0:v:0", "-frames:v", "1",
                                     "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1")
                pcm = array("h", self.engine("-ss", moment, "-i", str(output), "-map", "0:a:0", "-t", "0.05",
                                             "-f", "s16le", "pipe:1"))
                self.assertEqual(sum(pixels) / len(pixels) > 200, bright)
                self.assertEqual(max(map(abs, pcm)) > 1000, audible)

    def engine(self, *args):
        result = subprocess.run([settings.FFMPEG, "-hide_banner", "-nostdin", "-v", "error", *args],
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result.stdout


@skipUnless(shutil.which(settings.FFMPEG) and shutil.which(settings.FFPROBE), "FFmpeg et ffprobe sont nécessaires.")
@override_settings(REQUIRE_LOGIN=False)
class CaptionDownloads(TestCase):
    def test_worker_keeps_rebased_sidecar_available_to_owner(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "source.mp4"
            subprocess.run([settings.FFMPEG, "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=s=160x90:r=20", "-t", "4", "-c:v", "libx264", str(source)], check=True)
            with override_settings(JOBS=folder, FILE_UPLOAD_TEMP_DIR=str(folder), STATIC_ROOT=folder):
                with source.open("rb") as stream:
                    inspection = self.finish(self.client.post("/api/source/upload/", {"file": stream}), Job.READY)
                response = self.client.get(f"/api/jobs/{inspection.pk}/playback/", HTTP_RANGE="bytes=0-31")
                try:
                    self.assertEqual(response.status_code, 206)
                    self.assertEqual(b"".join(response.streaming_content), source.read_bytes()[:32])
                finally:
                    response.close()
                text = "WEBVTT\n\n00:00:00.500 --> 00:00:01.750\nBonjour\n\n00:00:03.000 --> 00:00:04.000\nHors extrait\n"
                raw = {
                    "format": "mp4", "trim": {"start": "1", "end": "2.5"},
                    "subtitles": {"mode": "sidecar", "format": "vtt",
                                  "files": [{"name": "fr.vtt", "text": text, "language": "fr"}]},
                }
                export = self.finish(self.client.post(f"/api/jobs/{inspection.pk}/launch/", raw,
                                                      content_type="application/json"), Job.DONE)
                status = self.client.get(f"/api/jobs/{export.pk}/").json()
                attachment, = status["result"]["attachments"]
                download = self.client.get(attachment["url"])
                try:
                    self.assertEqual(download.status_code, 200)
                    self.assertIn("attachment", download["Content-Disposition"])
                    cues = subtitles.parse(b"".join(download.streaming_content).decode("utf-8"))
                    self.assertEqual([(cue.start, cue.end, cue.text) for cue in cues], [(0, 750, "Bonjour")])
                finally:
                    download.close()
                self.client.cookies.clear()
                self.assertEqual(self.client.get(attachment["url"]).status_code, 404)

    def finish(self, response, state):
        self.assertEqual(response.status_code, 202, response.content)
        job = Job.objects.get(pk=response.json()["id"])
        process_job(job)
        job.refresh_from_db()
        self.assertEqual(job.state, state, job.error)
        return job
