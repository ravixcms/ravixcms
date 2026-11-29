import io
import subprocess
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.updater import backup, package, work
from apps.updater.errors import UpdateError


class SecurityBoundaryTests(SimpleTestCase):
    def test_postgres_tools_receive_archive_streams_and_restore_atomically(self):
        with tempfile.TemporaryDirectory() as tmp, self.settings(RAVIX_UPDATE_BACKUP_DIR=tmp):
            folder = Path(tmp) / "sample"
            folder.mkdir()
            archive = folder / "db.dump"
            backend = backup.PostgresBackend()

            def run_tool(argv, *, stdin, stdout, **kwargs):
                self.assertNotIn(str(archive), argv)
                if stdout is not None:
                    self.assertEqual(argv[0], "/usr/bin/pg_dump")
                    stdout.write(b"test archive")
                else:
                    self.assertEqual(argv[0], "/usr/bin/pg_restore")
                    self.assertIn("--single-transaction", argv)
                    self.assertIn("--exit-on-error", argv)
                    self.assertEqual(stdin.read(), b"test archive")
                return subprocess.CompletedProcess(argv, 0, stderr="")

            with patch.object(backup.shutil, "which", side_effect=lambda tool, **kwargs: f"/usr/bin/{tool}"), patch.object(
                backup.subprocess, "run", side_effect=run_tool
            ), patch.object(backup.connection, "close"):
                backend.backup(archive)
                backend.restore(archive)

    def test_backup_metadata_requires_a_real_managed_directory(self):
        with tempfile.TemporaryDirectory() as tmp, self.settings(RAVIX_UPDATE_BACKUP_DIR=tmp):
            base = Path(tmp)
            (base / "real").mkdir()
            (base / "alias").symlink_to(base / "real", target_is_directory=True)
            with self.assertRaises(UpdateError):
                backup.verify_backup({"dir": "alias"})

    def test_files_only_metadata_cannot_skip_verification_of_a_database_file(self):
        with tempfile.TemporaryDirectory() as tmp, self.settings(RAVIX_UPDATE_BACKUP_DIR=tmp):
            folder = Path(tmp) / "sample"
            folder.mkdir()
            archive = folder / "files.tar.gz"
            archive.write_bytes(b"files")
            (folder / "db.dump").write_bytes(b"database")
            with self.assertRaises(UpdateError):
                backup.verify_backup({
                    "dir": folder.name,
                    "backend": "none",
                    "files_archive": archive.name,
                    "files_sha256": backup.sha256_file(archive),
                    "db_file": "db.dump",
                })

    def test_bundle_rejects_ambiguous_names_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("index.json", "{}")
                archive.writestr("ravix-core-Demo.zip", "first")
                archive.writestr("ravix-core-demo.zip", "second")
            data.seek(0)
            with self.assertRaises(UpdateError):
                work.extract_bundle(data, Path(tmp), max_total=100)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_package_rejects_file_directory_conflicts_in_both_orders(self):
        for names in (("project/assets", "project/assets/readme.txt"), ("project/assets/readme.txt", "project/assets")):
            with self.subTest(names=names):
                data = io.BytesIO()
                with zipfile.ZipFile(data, "w") as archive:
                    for name in names:
                        archive.writestr(name, "content")
                with zipfile.ZipFile(data) as archive, self.assertRaises(UpdateError):
                    package._safe_names(archive)
