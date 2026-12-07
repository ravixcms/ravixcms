import base64
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.verify_release import official_key_problems


class VerifyReleaseTests(unittest.TestCase):
    def test_two_distinct_public_keys_pass(self):
        keys = [
            f"key-{number}:core:{base64.b64encode(bytes([number]) * 32).decode()}"
            for number in (1, 2)
        ]
        self.assertEqual(official_key_problems(f"OFFICIAL_PUBLIC_KEYS = {keys!r}"), [])

    def test_failed_checks_do_not_echo_archive_or_checksum_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "ravix-0.11.0.zip"
            root = "ravix-0.11.0/"
            keys = ["test-key-marker", "test-label-marker:core:invalid"]
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr(root + "apps/core/official.py", f"OFFICIAL_PUBLIC_KEYS = {keys!r}")
                package.writestr(root + "apps/core/version.py", 'RAVIX_VERSION = "test-version-marker"')
            archive.with_name("SHA256SUMS").write_text(
                f"test-checksum-marker  {archive.name}\n", encoding="utf-8"
            )
            result = subprocess.run(
                [sys.executable, "scripts/verify_release.py", str(archive), "--version", "0.11.0"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("entry 1 must look like label:core:KEY", result.stdout)
        self.assertIn("entry 2 is not a 32-byte public key", result.stdout)
        self.assertIn("SHA256SUMS", result.stdout)
        for marker in ("test-key-marker", "test-label-marker", "test-version-marker", "test-checksum-marker"):
            self.assertNotIn(marker, result.stdout + result.stderr)
