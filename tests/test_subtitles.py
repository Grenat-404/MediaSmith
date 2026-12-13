import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase

from mediasmith import media, subtitles
from mediasmith.errors import MediaError

CAPTIONS = """1
00:00:07,500 --> 00:00:12,000
Début chevauchant

2
00:00:20,000 --> 00:00:22,750
Réplique intérieure

3
00:00:40,250 --> 00:00:45,000
Fin chevauchante

4
00:00:46,000 --> 00:00:48,000
Hors extrait
"""

MANUAL = {"name": "fr.srt", "text": CAPTIONS, "language": "fr"}


class SubtitleParsing(SimpleTestCase):
    def test_srt_and_vtt_rebase_both_boundaries(self):
        cues = subtitles.clipped(subtitles.parse(CAPTIONS), (10, 42))
        self.assertEqual([(cue.start, cue.end) for cue in cues], [(0, 2000), (10000, 12750), (30250, 32000)])
        self.assertEqual(subtitles.parse(subtitles.serialize(cues, "srt")), cues)
        self.assertEqual(subtitles.parse(subtitles.serialize(cues, "vtt")), cues)
        self.assertNotIn("Hors extrait", subtitles.serialize(cues, "vtt"))

    def test_manual_formats_and_unsupported_tracks(self):
        info = {"type": "video", "subtitles": [{"id": "local:2", "supported": False}]}
        with self.assertRaisesMessage(MediaError, "codec"):
            subtitles.validate({"mode": "sidecar", "tracks": ["local:2"]}, info, "mp4")
        with self.assertRaisesMessage(MediaError, "Horodatage"):
            subtitles.validate({"mode": "sidecar", "files": [{**MANUAL, "text": "invalid"}]}, info, "mp4")
        options = subtitles.validate({"mode": "sidecar", "format": "vtt", "files": [MANUAL]}, info, "mp4")
        with TemporaryDirectory() as work:
            item, = subtitles.prepare(options, Path(work), trim=(10, 42))
            self.assertEqual(item.path.suffix, ".vtt")
            self.assertEqual(item.language, "fr")
            self.assertIn("00:00:00.000 --> 00:00:02.000", item.path.read_text(encoding="utf-8"))

    def test_youtube_descriptors_are_public_and_distinguish_origin(self):
        caption = {"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?v=secret"}
        info = {"subtitles": {"fr": [{**caption, "name": "Français"}]}, "automatic_captions": {"fr-orig": [caption]}}
        tracks = subtitles.youtube_tracks(info)
        self.assertEqual([item["origin"] for item in tracks], ["creator", "automatic"])
        self.assertEqual([item["language"] for item in tracks], ["fr", "fr"])
        self.assertTrue(all("url" not in item for item in tracks))
        with patch.object(subtitles, "fetch_youtube", return_value=CAPTIONS) as fetch:
            self.assertIn("WEBVTT", subtitles.preview_vtt(tracks[0], youtube_info=info))
            fetch.assert_called_once_with(caption["url"])


@skipUnless(shutil.which(settings.FFMPEG) and shutil.which(settings.FFPROBE), "FFmpeg et ffprobe sont nécessaires.")
class SubtitleFiles(SimpleTestCase):
    def test_embedded_caption_extraction_and_precise_soft_output(self):
        with TemporaryDirectory() as work:
            work = Path(work)
            source = work / "source.mkv"
            supplied = work / "original.srt"
            supplied.write_text(CAPTIONS, encoding="utf-8")
            self.run_engine([
                "-f", "lavfi", "-i", "testsrc2=s=160x90:r=20", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                "-i", str(supplied), "-t", "48", "-map", "0:v", "-map", "1:a", "-map", "2:s", "-c:v", "libx264",
                "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt", "-metadata:s:s:0", "language=fra", str(source),
            ])
            tracks = subtitles.local_tracks(media.probe(source)["streams"])
            self.assertEqual([(track["language"], track["origin"]) for track in tracks], [("fra", "source")])
            self.assertIn("Réplique intérieure", subtitles.preview_vtt(tracks[0], source=source))
            options = subtitles.validate({"mode": "soft", "tracks": [tracks[0]["id"]]},
                                         {"type": "video", "subtitles": tracks}, "mp4")
            items = subtitles.prepare(options, work, source=source, trim=(10, 42))
            result = work / "extrait.mp4"
            self.run_engine([
                "-ss", "10", "-i", str(source), "-i", str(items[0].path),
                "-map", "0:v", "-map", "0:a", "-t", "32", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                *subtitles.soft_flags("mp4", items, 1), str(result),
            ])
            actual = media.probe(result)
            self.assertAlmostEqual(float(actual["format"]["duration"]), 32, delta=0.12)
            kinds = {track["codec_type"]: track for track in actual["streams"]}
            self.assertAlmostEqual(float(kinds["video"]["duration"]), float(kinds["audio"]["duration"]), delta=0.12)
            self.assertAlmostEqual(float(kinds["video"]["start_time"]), float(kinds["audio"]["start_time"]), delta=0.12)
            self.assertEqual(kinds["subtitle"]["codec_name"], "mov_text")
            self.assertEqual(kinds["subtitle"]["tags"]["language"], "fra")
            self.assertEqual(kinds["subtitle"]["disposition"]["forced"], 0)
            output_cues = subtitles.parse(subtitles.extract_local(result, {"index": kinds["subtitle"]["index"]},
                                                                   work / "verified.srt"))
            self.assertEqual([(cue.start, cue.end) for cue in output_cues], [(0, 2000), (10000, 12750), (30250, 32000)])

    def test_burn_filter_changes_pixels_without_adding_subtitle_stream(self):
        if not subtitles.can_burn():
            self.skipTest("Le moteur FFmpeg n’inclut pas libass.")
        raw = {"mode": "burn", "files": [{**MANUAL, "text": "1\n00:00:00,000 --> 00:00:02,000\nBONJOUR\n"}]}
        options = subtitles.validate(raw, {"type": "video"}, "mp4")
        with TemporaryDirectory() as work:
            work = Path(work)
            item, = subtitles.prepare(options, work)
            burned, plain = work / "burned.png", work / "plain.png"
            flags = ["-f", "lavfi", "-i", "color=c=black:s=320x180:r=1", "-frames:v", "1", "-update", "1"]
            self.run_engine([*flags, "-vf", subtitles.burn_filter(item), str(burned)], cwd=work)
            self.run_engine([*flags, str(plain)], cwd=work)
            self.assertNotEqual(burned.read_bytes(), plain.read_bytes())

    def run_engine(self, args, **kwargs):
        result = subprocess.run([settings.FFMPEG, "-hide_banner", "-nostdin", "-v", "error", *args],
                                capture_output=True, check=False, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
