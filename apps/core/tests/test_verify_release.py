import base64
import hashlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from apps.core.version import RAVIX_VERSION
from scripts.verify_release import REQUIRED, official_key_problems


class VerifyReleaseTests(unittest.TestCase):
    def test_archive_and_verifier_exclude_build_tools_and_test_modules(self):
        tools = ("scripts/ci_install_browser.sh", "scripts/ci_pg_client.sh",
                 "scripts/lighthouse_studio.py", "scripts/make_hash_lock.py")
        test_modules = ("apps/core/testing.py", "config/testrunner.py")
        excluded = tools + test_modules
        keep = {*REQUIRED, "scripts/vps_smoke.sh", "scripts/vps_smoke_check_log.sh", "scripts/ravix_sign.py",
                "config/settings/base.py", "config/wsgi.py", "config/asgi.py",
                "install.sh", "apps/installer/services.py", "deploy/install_layout.py", "deploy/vps_preflight.py",
                "deploy/restore_backup.py", "deploy/restore_guard.py", "deploy/media_layout.py"}
        root = f"ravix-{RAVIX_VERSION}/"
        with tempfile.TemporaryDirectory() as tmp:
            # Use the working copy's attributes without changing the project's index or requiring a commit.
            repo = Path(tmp, "source")
            subprocess.run(["git", "init", "-q", repo], check=True)
            for name in {*keep, *excluded, ".gitattributes", "apps/core/official.py"}:
                target = repo / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(Path(name).read_bytes())
            subprocess.run(["git", "-c", "core.autocrlf=false", "add", "-f", "."], cwd=repo, check=True)
            tree = subprocess.check_output(["git", "write-tree"], cwd=repo, text=True).strip()
            clean = subprocess.check_output(["git", "archive", "--format=zip", f"--prefix={root}", tree], cwd=repo)
            archive = Path(tmp, f"ravix-{RAVIX_VERSION}.zip")
            archive.write_bytes(clean)
            with zipfile.ZipFile(archive) as package:
                for name in excluded:
                    self.assertNotIn(root + name, package.namelist())
                for name in keep:
                    self.assertEqual(package.read(root + name), Path(name).read_bytes(), name)

            for extra in (None, *excluded):
                with self.subTest(extra=extra):
                    if extra:
                        archive.write_bytes(clean)
                        with zipfile.ZipFile(archive, "a") as package:
                            package.write(extra, root + extra)
                    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                    archive.with_name("SHA256SUMS").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
                    result = subprocess.run(
                        [sys.executable, "scripts/verify_release.py", str(archive), "--version", RAVIX_VERSION],
                        capture_output=True, text=True, encoding="utf-8",
                    )
                    self.assertEqual(result.returncode, 1 if extra else 0, result.stdout + result.stderr)
                    if extra:
                        reason = "ماژول آزمون" if extra in test_modules else "ابزار CI یا ساخت بسته"
                        self.assertIn(reason, result.stdout)
                        self.assertEqual(result.stdout.count("FAIL  "), 1, result.stdout)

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
