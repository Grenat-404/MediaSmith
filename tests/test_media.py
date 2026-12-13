import json
import shutil
import socket
import subprocess
from contextlib import nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from mediasmith import exporting, jobs, previews, remote, youtube
from mediasmith.errors import MediaError
from mediasmith.models import Job


class PublicImports(SimpleTestCase):
    def test_public_dns_is_pinned_before_connect(self):
        response = Mock(status=200, chunked=False)
        response.getheader.side_effect = lambda key, default="": {"Content-Length": "3"}.get(key, default)
        response.read.side_effect = [b"abc", b""]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "source.bin"
            with patch.object(socket, "getaddrinfo", return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443)),
            ]), patch.object(remote, "open_http", return_value=(Mock(), response)) as connect:
                self.assertEqual(remote.fetch("https://example.org/source.png", path, Mock()), "source.png")
                self.assertEqual(path.read_bytes(), b"abc")
                self.assertEqual(connect.call_args.args[-1], ["93.184.216.34"])

    def test_redirect_to_local_is_blocked_before_request(self):
        response = Mock(status=302)
        response.getheader.return_value = "http://127.0.0.1/private"
        def resolve(host, port, **kwargs):
            target = "93.184.216.34" if host == "example.org" else host
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (target, port))]
        with patch.object(socket, "getaddrinfo", side_effect=resolve), patch.object(
            remote, "open_http", return_value=(Mock(), response)
        ) as connect:
            with self.assertRaisesMessage(MediaError, "adresses locales"):
                remote.fetch("https://example.org/media", Path("unused"), Mock())
            connect.assert_called_once()

    @override_settings(MAX_INPUT_BYTES=3)
    def test_stream_without_reported_length_is_capped(self):
        response = Mock(status=200, chunked=True)
        response.getheader.side_effect = lambda key, default="": default
        response.read.side_effect = [b"ab", b"cd", b""]
        with TemporaryDirectory() as directory, patch.object(
            remote, "public_addresses", return_value=["93.184.216.34"]
        ), patch.object(remote, "open_http", return_value=(Mock(), response)):
            with self.assertRaisesMessage(MediaError, "limite de taille"):
                remote.fetch("https://example.org/media", Path(directory) / "source.bin", Mock())


class YouTubePlanning(SimpleTestCase):
    def test_profiles_choose_real_tracks_without_upscaling(self):
        info = {
            "duration": 19,
            "qualities": [1080, 720],
            "_tracks": [
                {"id": "v", "video": "vp09", "audio": "", "height": 1080, "fps": 30, "size": 20},
                {"id": "v2", "video": "avc1", "audio": "", "height": 720, "fps": 30, "size": 12},
                {"id": "a", "video": "", "audio": "opus", "size": 5, "audio_rate": 128, "sample_rate": 48000},
            ],
        }
        with patch.object(youtube, "encoders", return_value={"libx264", "aac", "libmp3lame"}), patch.object(
            youtube, "can_mux", return_value=True
        ):
            raw = {"mode": "both", "profile": "max", "audio_format": "original", "height": None}
            maximum = youtube.plan(info, raw)
            self.assertEqual((maximum["format"], maximum["estimated_size"]), ("webm", 25))
            self.assertFalse(maximum["reencode"])
            compatible = youtube.plan(info, {**raw, "profile": "mp4", "height": 720})
            self.assertEqual((compatible["height"], compatible["vencode"], compatible["aencode"]), (720, "", "aac"))
            self.assertTrue(compatible["reencode"])
            silent = youtube.plan(info, {**raw, "mode": "video"})
            self.assertIsNone(silent["audio_id"])
            audio = youtube.plan(info, {**raw, "mode": "audio", "audio_format": "mp3"})
            self.assertEqual((audio["format"], audio["video_id"]), ("mp3", None))


@override_settings(MAX_MEDIA_SECONDS=36000)
class YouTubeDuration(SimpleTestCase):
    def test_share_link_and_durations_in_seconds(self):
        url = youtube.canonical_url("https://youtu.be/fixture0001?si=partage")
        self.assertEqual(url, "https://www.youtube.com/watch?v=fixture0001")
        downloader = Mock()
        for duration in (19.25, 35999, 36000):
            with self.subTest(duration=duration):
                downloader.extract_info.return_value = {"duration": duration}
                self.assertEqual(youtube.extract(downloader, url)["duration"], duration)
        downloader.extract_info.assert_called_with(url, download=False)
        for duration, label in ((36001, "10 h 00 min 01 s"), (36000.125, "10 h 00 min 00,125 s")):
            with self.subTest(duration=duration):
                downloader.extract_info.return_value = {"duration": duration}
                with self.assertRaisesMessage(MediaError, f"Cette vidéo dure {label}. La limite est de 10 h."):
                    youtube.extract(downloader, url)

    def test_missing_and_invalid_durations_are_reported_separately(self):
        downloader = Mock()
        for info in ({"id": "video"}, {"duration": None}, {"duration": 0}, {"duration": float("inf")}):
            with self.subTest(info=info):
                downloader.extract_info.return_value = info
                with self.assertRaisesMessage(MediaError, "n’a pas pu déterminer la durée"):
                    youtube.extract(downloader, "test")


@override_settings(MAX_MEDIA_SECONDS=36000)
@override_settings(REQUIRE_LOGIN=False)
class YouTubeLaunchDuration(TestCase):
    def test_launch_rechecks_duration_from_analysis(self):
        message = "Cette vidéo dure 10 h 00 min 01 s. La limite est de 10 h."
        downloader = Mock()
        video_id = "fixture0001"
        track = {"format_id": "18", "protocol": "https", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a",
                 "width": 640, "height": 360, "fps": 24}
        selection = {"mode": "both", "profile": "max", "height": None, "audio_format": "original"}
        with TemporaryDirectory() as work, override_settings(JOBS=Path(work)), patch.object(
            youtube, "downloader", return_value=nullcontext(downloader)
        ), patch.object(youtube, "can_mux", return_value=True), patch.object(youtube, "save_thumbnail"):
            for duration, status in ((35999, 202), (36000, 202), (36001, 400)):
                with self.subTest(duration=duration):
                    downloader.extract_info.return_value = {"id": video_id, "duration": duration, "formats": [track]}
                    response = self.client.post("/api/source/youtube/", {"url": f"https://youtu.be/{video_id}?si=partage"},
                                                content_type="application/json")
                    self.assertEqual(response.status_code, 202)
                    source = Job.objects.get(pk=response.json()["id"])
                    # The last source represents an analysis from an earlier, higher limit.
                    with override_settings(MAX_MEDIA_SECONDS=max(36000, duration)):
                        jobs.process_job(source)
                    source.refresh_from_db()
                    self.assertEqual((source.state, source.info["duration"]), (Job.READY, duration))
                    response = self.client.post(f"/api/jobs/{source.pk}/launch/", selection, content_type="application/json")
                    self.assertEqual(response.status_code, status)
                    if status == 400:
                        self.assertEqual(response.json()["error"], message)
                    else:
                        queued = Job.objects.get(pk=response.json()["id"])
                        self.assertEqual((queued.kind, queued.state), ("download", Job.QUEUED))
                        downloader.extract_info.return_value = {"id": video_id, "duration": 36001, "formats": [track]}
                        with patch.object(youtube, "download_tracks") as transfer:
                            with self.assertRaisesMessage(MediaError, message):
                                youtube.save_youtube(queued, Mock())
                            transfer.assert_not_called()


class JobRetention(TestCase):
    def test_expired_result_and_failed_intermediates_are_deleted(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            uploads = root / "uploads"
            work = root / "jobs"
            uploads.mkdir()
            work.mkdir()
            with override_settings(JOBS=work, UPLOAD_TEMP=uploads, RETENTION_SECONDS=60):
                result = Job.objects.create(owner="test", kind="convert", state=Job.DONE)
                failed = Job.objects.create(owner="test", kind="convert", state=Job.RUNNING)
                for job in (result, failed):
                    job.folder.mkdir()
                    (job.folder / "result.mp4").write_bytes(b"fixture")
                jobs.fail(failed, "Erreur de test")
                self.assertEqual(list(failed.folder.iterdir()), [])
                Job.objects.filter(pk=result.pk).update(updated=timezone.now() - timezone.timedelta(seconds=61))
                jobs.expire()
                self.assertFalse(result.folder.exists())
                self.assertFalse(Job.objects.filter(pk=result.pk).exists())
                self.assertTrue(Job.objects.filter(pk=failed.pk, state=Job.ERROR).exists())


class FixtureHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


@skipUnless(shutil.which(settings.FFMPEG) and shutil.which(settings.FFPROBE), "FFmpeg et ffprobe sont nécessaires.")
class YouTubeTrackProcessing(SimpleTestCase):
    def test_downloader_and_ffmpeg_with_generated_tracks(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            for name, source, codec in [
                ("video.mp4", "testsrc2=size=128x72:rate=24", ["-c:v", "libx264"]),
                ("audio.webm", "sine=frequency=440", ["-c:a", "libopus"]),
                ("francais.webm", "sine=frequency=880", ["-c:a", "libopus"]),
            ]:
                subprocess.run([settings.FFMPEG, "-v", "error", "-f", "lavfi", "-i", source,
                                "-t", "1", *codec, str(folder / name)], check=True)
            subprocess.run([settings.FFMPEG, "-v", "error", "-i", str(folder / "video.mp4"),
                            "-c", "copy", "-f", "hls", str(folder / "video.m3u8")], check=True)
            with ThreadingHTTPServer(("127.0.0.1", 0), partial(FixtureHandler, directory=folder)) as server:
                thread = Thread(target=server.serve_forever)
                thread.start()
                try:
                    self.check_tracks(folder, server.server_port)
                finally:
                    server.shutdown()
                    thread.join()

    def check_tracks(self, folder, port):
        fresh = {"id": "testsource1", "formats": []}
        for name, video, audio, height, protocol, ext in [
            ("video.m3u8", "avc1", "none", 72, "m3u8_native", "mp4"),
            ("video.mp4", "avc1", "none", 72, "http", "mp4"),
            ("audio.webm", "none", "opus", None, "http", "webm"),
        ]:
            fresh["formats"].append({
                "format_id": name, "url": f"http://127.0.0.1:{port}/{name}", "protocol": protocol,
                "vcodec": video, "acodec": audio, "height": height, "fps": 24 if height else None,
                "ext": ext, "filesize": (folder / name).stat().st_size if protocol == "http" else None,
            })
        metadata = {"qualities": [72], "duration": 1}
        with patch.object(youtube, "extract", return_value=fresh):
            for mode, expected in [
                ("both", {"video": "h264", "audio": "aac"}), ("video", {"video": "h264"}),
                ("audio", {"audio": "mp3"}),
            ]:
                if mode == "video":
                    fresh["formats"].reverse()
                work = folder / mode
                work.mkdir()
                selection = {"mode": mode, "profile": "mp4", "audio_format": "mp3", "height": 72}
                plan = youtube.plan(metadata, selection, youtube.tracks(fresh))
                job = SimpleNamespace(folder=work, payload={
                    "metadata": metadata, "selection": selection, "url": "fixture", "plan": plan,
                })
                stage = Mock()
                output = youtube.save_youtube(job, stage)
                data = subprocess.check_output([settings.FFPROBE, "-v", "error", "-show_entries",
                                                "stream=codec_type,codec_name", "-of", "json", str(output)])
                self.assertEqual({s["codec_type"]: s["codec_name"] for s in json.loads(data)["streams"]}, expected)
                stage.assert_any_call("converting" if plan["reencode"] else "assembling")
            work = folder / "trim"
            work.mkdir()
            selection = {"mode": "both", "profile": "mp4", "audio_format": "original", "height": 72}
            info = {**metadata, "type": "youtube", "title": "Source locale simulée", "_tracks": youtube.tracks(fresh)}
            base = youtube.plan(info, selection)
            options, summary = exporting.make_plan(
                info, {**selection, "trim": {"start": "0,125", "end": "0,75"}, "target_mb": 1}, base,
            )
            job = SimpleNamespace(folder=work, info=info, payload={
                "metadata": metadata, "selection": selection, "url": "fixture", "plan": base, "options": options,
            })
            result = youtube.save_youtube(job, Mock())
            output = subprocess.check_output([settings.FFPROBE, "-v", "error", "-show_entries",
                                              "format=duration:stream=codec_type", "-of", "json", str(work / result["file"])])
            data = json.loads(output)
            self.assertAlmostEqual(float(data["format"]["duration"]), summary["duration"], delta=.06)
            self.assertEqual({stream["codec_type"] for stream in data["streams"]}, {"video", "audio"})
            self.assertLessEqual(result["verified_size"], 1024**2)
            self.check_selected_preview(folder, port, fresh, metadata)

    def check_selected_preview(self, folder, port, fresh, metadata):
        english = next(track for track in fresh["formats"] if track["format_id"] == "audio.webm")
        english.update(language="en", language_preference=10)
        fresh["formats"].append({**english, "format_id": "francais.webm", "language": "fr",
                                 "language_preference": 5, "url": f"http://127.0.0.1:{port}/francais.webm",
                                 "filesize": (folder / "francais.webm").stat().st_size})
        work = folder / "preview"
        work.mkdir()
        selection = {"mode": "both", "profile": "max", "audio_format": "original", "height": 72,
                     "audio_tracks": ["yt:en", "yt:fr"], "audio_default": "yt:fr"}
        info = {**metadata, "type": "youtube", "title": "Source locale multilingue", "_tracks": youtube.tracks(fresh)}
        base = youtube.plan(info, selection)
        options, _ = exporting.make_plan(info, selection, base)
        job = SimpleNamespace(folder=work, info=info, payload={
            "metadata": metadata, "selection": selection, "url": "fixture", "plan": base,
            "options": previews.clip_options(info, options, 0.3),
        })
        report = Mock()
        result = youtube.save_youtube(job, report)
        report.assert_any_call("downloading")
        report.assert_any_call("converting")
        data = json.loads(subprocess.check_output([settings.FFPROBE, "-v", "error", "-show_format", "-show_streams",
                                                    "-of", "json", str(work / result["file"])]))
        audio = [stream for stream in data["streams"] if stream["codec_type"] == "audio"]
        self.assertEqual([(stream["tags"]["language"], stream["disposition"]["default"]) for stream in audio],
                         [("eng", 0), ("fra", 1)])
        self.assertAlmostEqual(float(data["format"]["duration"]), 0.7, delta=0.1)
