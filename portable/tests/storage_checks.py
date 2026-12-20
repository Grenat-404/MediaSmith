"""Verify the bundled storage code on a test directory, not the distribution itself."""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

application = Path(sys.argv.pop(1)).resolve() / "application"
sys.path.insert(0, str(application))
from portable_host import storage as disk  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import package  # noqa: E402


class DriveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        mock = patch.multiple(disk, ROOT=root, CONFIG=root / "config", SETTINGS=root / "config/settings.json",
                              DATA=root / "data")
        mock.start()
        self.addCleanup(mock.stop)
        self.root = root
        self.out = root / "Downloads"
        self.defaults, warning = disk.load()
        self.assertFalse(warning)

    def test_only_exact_upstream_deno_can_share_hosted_runner_home(self):
        deno = application.parent / "runtime/deno.exe"
        name = "runtime/deno.exe"
        home = self.root / "runneradmin"
        marker = str(home).lower().encode()
        with patch.object(Path, "home", return_value=home), patch.dict(
                os.environ, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted"):
            self.assertNotIn(marker, package.private_markers(name, deno))
            self.assertIn(str(package.ROOT).lower().encode(), package.private_markers(name, deno))
            self.assertIn(marker, package.private_markers("MediaSmith.exe", application.parent / "MediaSmith.exe"))
            with self.assertRaises(ValueError):
                package.private_markers(name, application / "defaults.json")
            with patch.dict(os.environ, RUNNER_ENVIRONMENT="self-hosted"):
                self.assertIn(marker, package.private_markers(name, deno))

    def test_strict_defaults(self):
        self.assertEqual(self.defaults["limit"], 15 * 1024)
        self.assertFalse(any(self.defaults[k] for k in ("performance", "direct", "youtube", "updates", "hardware")))
        self.assertEqual(disk.folder(self.defaults["output"]), self.out)
        self.assertTrue(self.defaults["openBrowser"])
        self.assertEqual(disk.validate({**self.defaults, "output": str(self.out)})["output"], "Downloads")

    def test_recover_invalid_setting(self):
        disk.persist({**self.defaults, "output": "missing"})
        self.assertEqual(disk.load(), (self.defaults, True))
        for value in ("../", "config", "data", "data/temporary", ""):
            with self.assertRaises(ValueError):
                disk.folder(value)

    def test_simulated_filesystems(self):
        for kind in ("EXFAT", "NTFS"):
            self.assertEqual(disk.bound(15 * 1024**3, kind), 15 * 1024**3)
        with patch.object(disk, "filesystem", return_value="FAT32"):
            self.assertEqual(disk.bound(2**32, "FAT32"), 2**32 - 1)
            with self.assertRaisesRegex(OSError, "storage"):
                disk.save_result(io.BytesIO(), 2**32, "file.mp4", self.out, 0, lambda _: None)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_simulated_space_and_partial_write(self):
        with patch.object(disk.shutil, "disk_usage", return_value=SimpleNamespace(free=2)):
            with self.assertRaises(OSError):
                disk.save_result(io.BytesIO(b"abc"), 3, "file.mp3", self.out, 1, lambda _: None)
            with self.assertRaises(OSError):
                disk.workspace(self.defaults)
        with self.assertRaises(OSError):
            disk.save_result(io.BytesIO(b"a"), 3, "file.mp3", self.out, 0, lambda _: None)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_ownership_marker(self):
        extra = self.root / "data/temporary" / ("run-" + "0" * 32)
        extra.mkdir(parents=True)
        (extra / ".owner").write_text("another-profile")
        (extra / "keep").touch()
        orphan, identity = disk.workspace(self.defaults)
        new, _ = disk.workspace(self.defaults)
        self.assertFalse(orphan.exists())
        self.assertTrue((extra / "keep").exists())
        disk.erase_owned(new, identity)
        self.assertFalse(new.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
