import errno
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.core.managed_fs import directory, entry_info, rename_noreplace
from apps.updater import backup, logs, package, work
from apps.updater.errors import UpdateError


class SecurityBoundaryTests(SimpleTestCase):
    @skipUnless(sys.platform == "linux", "Linux no-replace rename required")
    def test_descriptor_rename_does_not_replace_an_empty_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "incoming").mkdir()
            (root / "existing").mkdir()
            with directory(root) as fd, self.assertRaises(FileExistsError):
                rename_noreplace("incoming", "existing", src_dir_fd=fd, dst_dir_fd=fd)
            self.assertTrue((root / "incoming").is_dir())
            self.assertTrue((root / "existing").is_dir())

    @skipUnless(os.name == "posix", "POSIX permissions required")
    def test_backup_archive_rejects_untrusted_parent_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "backup"
            parent.mkdir(mode=0o700)
            archive = parent / "saved"
            archive.write_bytes(b"fixture")
            for path in (parent, archive):
                with self.subTest(path=path):
                    mode = path.stat().st_mode & 0o777
                    path.chmod(mode | 0o020)
                    try:
                        with self.assertRaises(UpdateError):
                            backup.sha256_file(archive)
                    finally:
                        path.chmod(mode)
            self.assertEqual(backup.sha256_file(archive), hashlib.sha256(b"fixture").hexdigest())

    @skipUnless(os.name == "posix", "POSIX permissions required")
    def test_backup_archive_requires_a_single_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup"
            archive.write_bytes(b"fixture")
            alias = archive.with_name("alias")
            os.link(archive, alias)
            with self.assertRaises(UpdateError):
                backup.sha256_file(archive)
            alias.unlink()
            self.assertEqual(backup.sha256_file(archive), hashlib.sha256(b"fixture").hexdigest())

    @skipUnless(os.name == "posix", "POSIX descriptor required")
    def test_entry_info_accepts_only_portable_single_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "valid").touch()
            with directory(root) as fd:
                self.assertEqual(entry_info(fd, "valid").st_ino, (root / "valid").stat().st_ino)
                for name in (b"valid", "", ".", "..", "folder/file", r"folder\file", "file\0"):
                    with self.subTest(name=name), self.assertRaises(OSError) as exc:
                        entry_info(fd, name)
                    self.assertEqual(exc.exception.errno, errno.EINVAL)

    @skipUnless(shutil.rmtree.avoids_symlink_attacks, "Safe descriptor-relative cleanup required")
    def test_upload_cleanup_is_scoped_to_the_original_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "upload"
            folder.mkdir()
            with patch.object(work, "new_folder", return_value=folder):
                with self.assertRaises(UpdateError), work.uploaded_bundle_folder() as opened:
                    self.assertEqual(opened, folder)
                    raise UpdateError("failed upload")
                self.assertFalse(folder.exists())

                folder.mkdir()
                (folder / "member").write_text("keep")
                with patch.object(work, "entry_info", side_effect=[folder.stat(), root.stat()]):
                    with work.uploaded_bundle_folder():
                        pass
                self.assertEqual((folder / "member").read_text(), "keep")

    def test_log_redaction_preserves_unicode_and_bounds_output_after_redacting(self):
        message = "خطا: postgres://کاربر:sample-secret@db/site"
        self.assertEqual(logs.sanitize(message), "خطا: postgres://کاربر:***@db/site")
        self.assertNotIn("sample", logs.sanitize(message, limit=35))
        self.assertEqual(logs.sanitize("x" * 4096, limit=5).splitlines()[0], "xxxxx")

    def test_final_error_line_keeps_a_qualified_diagnostic(self):
        message = "  django.db.IntegrityError: rejected row"
        self.assertEqual(logs.final_error_line("Traceback\n" + message + "\nrunner stopped"), message.strip())
        self.assertEqual(logs.final_error_line("fallback\n  ValueError: invalid value"), "ValueError: invalid value")

    def test_verify_backup_checks_a_regular_file_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp, self.settings(RAVIX_UPDATE_BACKUP_DIR=tmp):
            directory = Path(tmp) / "backup"
            directory.mkdir()
            archive = directory / "files.tar.gz"
            archive.write_bytes(b"synthetic backup")
            info = {"dir": directory.name, "backend": "none", "files_archive": archive.name,
                    "files_sha256": backup.sha256_file(archive)}
            self.assertEqual(backup.verify_backup(info), directory)
            info["files_sha256"] = "0" * 64
            with self.assertRaises(UpdateError):
                backup.verify_backup(info)

    def test_log_processing_has_a_bounded_runtime_for_large_fields(self):
        code = """
import django
django.setup()
from time import perf_counter
from apps.updater.logs import sanitize

started = perf_counter()
for size in (2**12, 2**16, 2**20):
    fields = ("ordinary-field " * (size // 15), "x" * size)
    for field in fields:
        assert sanitize(field, limit=32).startswith(field[:32])
    text = "postgres://کاربر:" + "x" * size + "@db/site"
    assert sanitize(text) == "postgres://کاربر:***@db/site"
assert perf_counter() - started < 3
"""
        subprocess.run([sys.executable, "-c", code], check=True, timeout=15)

    def test_bundle_without_directory_handles_leaves_destination_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("index.json", "{}")
            data.seek(0)
            with patch.object(os, "supports_dir_fd", set()), self.assertRaises(UpdateError):
                work.extract_bundle(data, directory, max_total=100)
            self.assertEqual(list(directory.iterdir()), [])

    @skipUnless(os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"), "directory descriptors required")
    def test_bundle_does_not_follow_replaced_work_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "work"
            directory.mkdir()
            moved = directory.with_name("moved")
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("index.json", "{}")
            data.seek(0)
            original_open = zipfile.ZipFile.open

            def replace_directory(archive, member):
                directory.rename(moved)
                directory.mkdir()
                return original_open(archive, member)

            with patch.object(zipfile.ZipFile, "open", replace_directory), self.assertRaises(UpdateError):
                work.extract_bundle(data, directory, max_total=100)
            self.assertEqual(list(directory.iterdir()), [])
            self.assertEqual((moved / "index.json").read_text(), "{}")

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
                backend.restore(archive, expected_sha256=backup.sha256_file(archive))

    def test_postgres_preserves_a_port_list_as_one_option(self):
        config = {"HOST": "db1,db2", "PORT": "5432,5433", "NAME": "site"}
        with patch.object(backup.connection, "settings_dict", config):
            backend = backup.PostgresBackend()
        self.assertIn("--host=db1,db2", backend.args)
        self.assertIn("--port=5432,5433", backend.args)

    def test_verified_restore_stream_is_a_distinct_private_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "backup"
            payload = b"verified backup" * (1 << 18)
            archive.write_bytes(payload)
            expected = hashlib.sha256(payload).hexdigest()
            with backup._open_backup_stream(archive, expected) as stream:
                self.assertFalse(os.path.samestat(archive.stat(), os.fstat(stream.fileno())))
                if os.name == "posix":
                    self.assertEqual(os.fstat(stream.fileno()).st_mode & 0o077, 0)
                self.assertEqual(hashlib.sha256(stream.read()).hexdigest(), expected)
            with self.assertRaises(UpdateError), backup._open_backup_stream(archive, "0" * 64):
                self.fail("unverified bytes were returned")

    def test_restore_archive_consumes_the_descriptor_that_was_hashed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "files.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("verified.txt")
                info.size = 2
                tar.addfile(info, io.BytesIO(b"ok"))
            expected = backup.sha256_file(archive)
            digest = backup._sha256_stream

            def replace_path(stream):
                result = digest(stream)
                archive.rename(root / "original.tar.gz")
                archive.write_bytes(b"replacement")
                return result

            with patch.object(backup, "_sha256_stream", side_effect=replace_path):
                backup.extract_archive(archive, root / "restored", expected_sha256=expected)
            self.assertEqual((root / "restored/verified.txt").read_bytes(), b"ok")
            self.assertEqual(archive.read_bytes(), b"replacement")

    def test_fallback_refuses_to_verify_backup_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / "original"
            original.write_bytes(b"data")
            alias = root / "alias"
            try:
                alias.symlink_to(original)
            except OSError as exc:
                self.skipTest(str(exc))
            with patch.object(backup.os, "O_NOFOLLOW", 0, create=True), self.assertRaises(UpdateError):
                with backup._open_backup_stream(alias, backup.sha256_file(original)):
                    self.fail("the alias was opened")

    def test_restore_archive_rejects_non_file_members_before_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "files.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                regular = tarfile.TarInfo("regular")
                tar.addfile(regular)
                special = tarfile.TarInfo("unsupported-member")
                special.type = b"V"
                tar.addfile(special)
            dest = root / "dest"
            with self.assertRaises(UpdateError):
                backup.extract_archive(archive, dest)
            self.assertEqual(list(dest.iterdir()), [])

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
