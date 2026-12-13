import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings
from PIL import Image, ImageCms, ImageOps

from mediasmith import media, metadata
from mediasmith.errors import MediaError
from mediasmith.jobs import process_job
from mediasmith.models import Job


class ImageMetadataTests(SimpleTestCase):
    def test_remove_gps_keeps_rotated_pixels_and_profile(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            original = Image.new("RGB", (40, 20), "navy")
            exif = original.getexif()
            exif[274] = 6
            exif[315] = "Alice"
            exif[34853] = {1: "N", 2: (48, 25, 30), 3: "E", 4: (2, 20, 1)}
            icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            original.save(path, exif=exif, icc_profile=icc)
            result = path.with_name("clean.jpg")
            with Image.open(path) as source:
                before = metadata.image_info(source)
                self.assertEqual({item["id"] for item in before["personal"]}, {"location", "author"})
                oriented = ImageOps.exif_transpose(source)
                options = metadata.validate({"privacy": "location"}, before, "jpg")
                oriented.save(result, **metadata.image_save_options(oriented, "jpg", options))
            verification = metadata.verify(result, before, options, "jpg")
            self.assertEqual(verification["removed"], ["Localisation"])
            with Image.open(result) as image:
                self.assertEqual(image.size, (20, 40))
                self.assertNotIn(274, image.getexif())
                self.assertNotIn(34853, image.getexif())
                self.assertEqual(image.info["icc_profile"], icc)
                self.assertEqual(metadata.image_info(image)["tags"]["artist"], "Alice")

    def test_privacy_takes_priority_over_new_author(self):
        raw = {"privacy": "personal", "tags": {"artist": {"action": "set", "value": "Nouveau nom"}}}
        options = metadata.validate(raw, {}, "jpg")
        self.assertEqual(metadata.summary({}, options, "jpg")["conflicts"], ["Artiste / auteur"])
        self.assertNotIn("artist", metadata.selected_values({}, options, "jpg"))

    def test_refuse_cover_for_unsupported_container(self):
        with self.assertRaisesMessage(MediaError, "ne peut pas contenir cette pochette"):
            metadata.validate({"cover": {"action": "set", "asset": "a" * 32}}, {}, "wav")


class AudioMetadataTests(SimpleTestCase):
    def test_attachment_and_subtitle_tags_do_not_supply_file_tags(self):
        result = metadata.av_info({
            "streams": [
                {"index": 0, "codec_type": "audio", "tags": {"album": "Original"}},
                {"index": 1, "codec_type": "video", "disposition": {"attached_pic": 1}, "tags": {"comment": "Other"}},
                {"index": 2, "codec_type": "subtitle", "tags": {"title": "Français"}},
            ],
        })
        self.assertEqual(result["tags"], {"album": "Original"})
        self.assertEqual(result["personal"], [])
        self.assertTrue(result["cover"])

    def test_remux_audio_with_unicode_tags_and_cover(self):
        if not (shutil.which(settings.FFMPEG) and shutil.which(settings.FFPROBE)):
            self.skipTest("FFmpeg et ffprobe sont nécessaires.")
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "test.mp3"
            generated_cover = folder / "cover.png"
            cover = folder / "cover.jpg"
            output = folder / "final.mp3"
            subprocess.run(
                [settings.FFMPEG, "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440",
                 "-t", "1", "-metadata", "title=Original", "-metadata", "album=Album original", str(source)],
                check=True,
            )
            Image.new("RGBA", (90, 90), "blue").save(generated_cover)
            metadata.prepare_cover(generated_cover.read_bytes(), cover)
            info = metadata.av_info(media.probe(source))
            options = metadata.validate({
                "cover": {"action": "set", "asset": "0" * 32},
                "tags": {"artist": {"action": "set", "value": "Élise"}, "title": {"action": "keep"},
                         "comment": {"action": "set", "value": "Essai vérifié"}},
            }, info, "mp3")
            flags = metadata.av_flags(info, options, "mp3", False, cover_index=1)
            subprocess.run(
                [settings.FFMPEG, "-v", "error", "-i", str(source), "-i", str(cover), "-map", "0:a:0",
                 "-c:a", "copy", "-map_metadata", "-1", "-map_metadata:s", "-1", *flags, str(output)],
                check=True,
            )
            result = metadata.verify(output, info, options, "mp3")
            self.assertEqual(result["tags"], {
                "artist": "Élise", "title": "Original", "album": "Album original", "comment": "Essai vérifié",
            })
            self.assertTrue(result["cover"])

            cleaned = folder / "cleaned.mp3"
            original = metadata.av_info(media.probe(output))
            private = metadata.validate({
                "privacy": "personal", "tags": {"comment": {"action": "remove"}},
            }, original, "mp3")
            sanitized = folder / "clean-cover.jpg"
            metadata.clean_source_cover(output, original, sanitized)
            flags = metadata.av_flags(original, private, "mp3", 0, cover_index=1)
            subprocess.run(
                [settings.FFMPEG, "-v", "error", "-i", str(output), "-i", str(sanitized),
                 "-map", "0:a:0", "-c:a", "copy", "-map_metadata", "-1", "-map_metadata:s", "-1", *flags, str(cleaned)],
                check=True,
            )
            after = metadata.verify(cleaned, original, private, "mp3")
            self.assertEqual(after["tags"], {"title": "Original", "album": "Album original"})
            self.assertEqual(after["removed"], ["Auteur", "Commentaires"])
            self.assertTrue(after["cover"])


@override_settings(REQUIRE_LOGIN=False)
class MetadataExportTests(TestCase):
    def finish(self, response, state):
        self.assertEqual(response.status_code, 202, response.content)
        job = Job.objects.get(pk=response.json()["id"])
        process_job(job)
        job.refresh_from_db()
        self.assertEqual(job.state, state, job.error)
        return job

    def inspect_source(self, client, source):
        self.assertEqual(client.get("/api/jobs/").status_code, 200)
        with source.open("rb") as stream:
            return self.finish(client.post("/api/source/upload/", {"file": stream}), Job.READY)

    def test_photo_privacy_through_api_and_worker(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "orientation.jpg"
            original = Image.new("RGB", (36, 20), "navy")
            exif = original.getexif()
            exif[274] = 6
            exif[305] = "Logiciel personnel"
            exif[315] = "Auteur privé"
            exif[34853] = {1: "N", 2: (48, 25, 30), 3: "E", 4: (2, 20, 1)}
            original.save(source, exif=exif)
            with override_settings(JOBS=folder):
                client = Client(HTTP_HOST="localhost")
                analysis = self.inspect_source(client, source)
                result = self.finish(client.post(f"/api/jobs/{analysis.pk}/launch/", {
                    "format": "jpg", "privacy": "personal",
                    "tags": {"artist": {"action": "set", "value": "Auteur à supprimer"}},
                }, content_type="application/json"), Job.DONE)
                self.assertEqual(set(result.result["verification"]["removed"]), {"Localisation", "Auteur", "Logiciel"})
                with Image.open(result.folder / result.result["file"]) as image:
                    self.assertEqual(image.size, (20, 36))
                    self.assertNotIn(34853, image.getexif())
                    self.assertNotIn("artist", metadata.image_info(image)["tags"])
                response = client.get(f"/api/jobs/{result.pk}/download/")
                try:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(len(b"".join(response.streaming_content)), result.result["size"])
                finally:
                    response.close()

    def test_webm_metadata_edit_preserves_encoded_stream(self):
        if not (shutil.which(settings.FFMPEG) and shutil.which(settings.FFPROBE)):
            self.skipTest("FFmpeg et ffprobe sont nécessaires.")
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "source.webm"
            subprocess.run(
                [settings.FFMPEG, "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=128x72:rate=24",
                 "-t", "1", "-threads", "1", "-c:v", "libvpx-vp9", "-metadata", "title=Original", str(source)], check=True,
            )
            with override_settings(JOBS=folder):
                client = Client(HTTP_HOST="localhost")
                analysis = self.inspect_source(client, source)
                result = self.finish(client.post(f"/api/jobs/{analysis.pk}/launch/", {
                    "format": "webm", "tags": {"artist": {"action": "set", "value": "Élise"}},
                }, content_type="application/json"), Job.DONE)
                self.assertTrue(result.payload["options"]["copy"])
                self.assertEqual(result.result["verification"]["tags"], {"title": "Original", "artist": "Élise"})
                output = result.folder / result.result["file"]
                hashes = [
                    subprocess.check_output(
                        [settings.FFMPEG, "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "hash", "-"]
                    )
                    for path in (source, output)
                ]
                self.assertEqual(hashes[0], hashes[1])
