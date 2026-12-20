"""A Windows process may inherit TMP as a DOS 8.3 alias."""
import ctypes
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless

from django.test import SimpleTestCase, override_settings
from mediasmith import private_files


@skipUnless(os.name == "nt", "Windows path aliases")
class WindowsPaths(SimpleTestCase):
    def test_short_temporary_root_keeps_private_job_access(self):
        with TemporaryDirectory(prefix="Station temporaire avec espaces ") as name:
            root = Path(name).resolve(strict=True)
            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(root), buffer, len(buffer))
            if not 0 < length < len(buffer) or Path(buffer.value) == root:
                self.skipTest("Short file names unavailable on this volume")
            folder = root / ("a" * 32)
            folder.mkdir()
            (folder / "result.bin").write_bytes(b"fixture")
            short = Path(buffer.value)
            with override_settings(JOBS=short):
                with private_files.open_file(short / folder.name / "result.bin") as handle:
                    self.assertEqual(handle.read(), b"fixture")
                with self.assertRaises(FileNotFoundError):
                    private_files.open_file(short / folder.name / ".." / "result.bin")
