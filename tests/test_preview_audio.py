from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from django.test import SimpleTestCase, TestCase

from mediasmith import batch, exporting, previews, youtube
from mediasmith.errors import MediaError
from mediasmith.models import Job


class PreviewPlanning(SimpleTestCase):
    def test_limit_calculated_over_export_then_clipped_inside_selection(self):
        source = {
            "type": "video", "duration": 120, "height": 720, "width": 1280, "fps": 24, "audio": True,
            "outputs": [{"id": "mp4"}],
            "audio_tracks": [{"id": "1", "index": 1, "codec": "aac", "language": "fra", "default": True}],
        }
        options, _ = exporting.make_plan(
            source, {"format": "mp4", "target_mb": 10, "trim": {"start": "10", "end": "110"}},
        )
        self.assertEqual(options["duration"], 100)
        sample = previews.clip_options(source, options, 112)
        self.assertEqual(sample["trim"], [10, 20])
        self.assertEqual(sample["rates"], options["rates"])
        self.assertIsNone(sample["target"])
        self.assertEqual(previews.clip_options(source, options, 107)["trim"], [107, 110])


class YoutubeAudioGroups(SimpleTestCase):
    def test_languages_group_qualities_and_keep_descriptive_version_separate(self):
        available = youtube.tracks({"formats": [
            {"format_id": "video", "protocol": "https", "vcodec": "vp9", "height": 720, "fps": 24},
            {"format_id": "en.low", "protocol": "https", "acodec": "opus", "language": "en", "abr": 40},
            {"format_id": "en.high", "protocol": "https", "acodec": "opus", "language": "en", "abr": 160},
            {"format_id": "fr.aac", "protocol": "https", "acodec": "mp4a.40.2", "language": "fr", "language_preference": 5},
            {"format_id": "fr.opus", "protocol": "https", "acodec": "opus", "language": "fr", "abr": 120},
            {"format_id": "fr.desc", "protocol": "https", "acodec": "opus", "language": "fr-desc"},
        ]})
        groups = youtube.audio_groups(available)
        self.assertEqual({group["id"] for group in groups}, {"yt:en", "yt:fr", "yt:fr:desc"})
        self.assertTrue(next(group for group in groups if group["id"] == "yt:fr")["default"])
        info = {"duration": 20, "qualities": [720], "_tracks": available}
        raw = {"mode": "both", "profile": "max", "audio_format": "original", "height": None,
               "audio_tracks": ["yt:en", "yt:fr"], "audio_default": "yt:fr"}
        with patch.object(youtube, "can_mux", return_value=True):
            output = youtube.plan(info, raw)
            self.assertEqual(output["format"], "mkv")
            self.assertEqual(output["audio_default"], "yt:fr")
            self.assertEqual([track["format_id"] for track in output["audio_tracks"]], ["en.high", "fr.opus"])
            with self.assertRaises(MediaError):
                youtube.plan(info, {**raw, "mode": "audio"})
            self.assertEqual(youtube.plan(info, {**raw, "mode": "video"})["audio_tracks"], [])


class ArchiveProgress(TestCase):
    def test_reports_real_bytes_during_zip_creation(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            with self.settings(JOBS=root):
                source = Job.objects.create(owner="mire", kind="convert", state=Job.DONE)
                source.folder.mkdir()
                payload = b"abc" * 100000
                (source.folder / "result.bin").write_bytes(payload)
                job = SimpleNamespace(owner="mire", folder=root, payload={"total_bytes": len(payload),
                    "members": [(source.pk.hex, "result.bin", "dossier/mire.bin")]})
                events = []
                result = batch.write_archive(job, lambda *event: events.append(event))
            self.assertEqual(events[0], ("archiving",))
            self.assertGreater(events[1][1]["percent"], 0)
            self.assertEqual(events[-1][1]["bytes"], len(payload))
            with ZipFile(root / result["file"]) as archive:
                self.assertEqual(archive.read("dossier/mire.bin"), payload)
