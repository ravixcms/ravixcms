"""Exercise the deployment restore entry point with disposable files."""

import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from deploy import restore_backup


class RestoreBackupTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.lock_address = "\0ravix-test-restore-" + self.root.name
        self.enterContext(patch("deploy.restore_backup.RESTORE_LOCK_ADDRESS", self.lock_address))
        self.backups = self.root / "backups"
        self.backups.mkdir()
        self.media = self.root / "media"
        self.media.mkdir()
        (self.media / "changed").write_bytes(b"after backup")
        (self.media / "added").write_bytes(b"added after backup")
        self.dump = self.backups / "ravix-20261129-120000.dump"
        self.dump.write_bytes(b"fake database dump")
        self.archive = self.dump.with_suffix(".media.tar.gz")
        self.config = self.root / "ravix.env"
        self.config.write_bytes(b"synthetic settings")
        self.env = {
            "PGDATABASE": "synthetic_restore",
            "RAVIX_RESTORE_MEDIA": str(self.media),
            "RAVIX_RESTORE_ENV_FILE": str(self.config),
            "RAVIX_RESTORE_YES": "1",
        }
        self.enterContext(patch.dict(os.environ, self.env))
        self.pg = self.enterContext(patch("deploy.restore_backup.subprocess.run"))
        self.write_archive()

    def write_archive(self, extra=None):
        with tarfile.open(self.archive, "w:gz") as tar:
            root = tarfile.TarInfo("media")
            root.type = tarfile.DIRTYPE
            root.mode = 0o755
            tar.addfile(root)
            for name in ("changed", "deleted"):
                payload = b"from backup"
                member = tarfile.TarInfo(f"media/{name}")
                member.size = len(payload)
                tar.addfile(member, io.BytesIO(payload))
            if extra is not None:
                tar.addfile(extra)
        self.dump.with_suffix(".sha256").write_text(
            "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                    for p in (self.dump, self.archive)),
            encoding="ascii",
        )

    def run_restore(self, *options):
        return restore_backup.main([*options, str(self.dump), str(self.archive)])

    def test_exact_restores_changes_and_keeps_previous_tree(self):
        self.assertEqual(self.run_restore("--exact"), 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.media.iterdir()},
                         {"changed": b"from backup", "deleted": b"from backup"})
        recovery, = self.root.glob(".media.restore-*")
        self.assertEqual((recovery / "previous" / "added").read_bytes(), b"added after backup")
        self.assertEqual(self.config.read_bytes(), b"synthetic settings")
        restore, = [call for call in self.pg.call_args_list if "--dbname" in call.args[0]]
        self.assertIn("--single-transaction", restore.args[0])

    def test_default_overlays_and_preview_leaves_live_data_untouched(self):
        self.assertEqual(self.run_restore("--exact", "--dry-run"), 0)
        self.assertEqual(self.pg.call_count, 1)
        self.assertIn("--list", self.pg.call_args.args[0])
        self.assertFalse(list(self.root.glob(".media.restore-*")))
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")
        self.assertEqual(self.run_restore(), 0)
        self.assertEqual((self.media / "changed").read_bytes(), b"from backup")
        self.assertTrue((self.media / "added").exists())

    def test_rejects_bad_checksum_and_missing_manifest_before_database(self):
        self.dump.write_bytes(b"invalid dump")
        self.assertEqual(self.run_restore("--exact"), 2)
        self.dump.with_suffix(".sha256").unlink()
        self.assertEqual(self.run_restore(), 2)
        self.pg.assert_not_called()

    def test_rejects_invalid_path_and_archive_symlink(self):
        for name, entry_type in (("media/../outside", tarfile.REGTYPE), ("media/link", tarfile.SYMTYPE)):
            with self.subTest(name=name):
                entry = tarfile.TarInfo(name)
                entry.type = entry_type
                entry.linkname = "changed"
                self.write_archive(entry)
                self.assertEqual(self.run_restore("--exact"), 2)
        self.pg.assert_not_called()

    def test_rejects_protected_paths_and_existing_symlinks(self):
        with patch.dict(os.environ, {"RAVIX_SECRET_KEY_FILE": str(self.media / "secret")}):
            self.assertEqual(self.run_restore("--exact"), 2)
        (self.media / "link").symlink_to(self.config)
        self.assertEqual(self.run_restore(), 2)
        self.assertEqual(self.config.read_bytes(), b"synthetic settings")
        self.pg.assert_not_called()

    def test_database_failure_leaves_live_tree_in_place(self):
        self.pg.side_effect = [None, subprocess.CalledProcessError(1, "pg_restore")]
        self.assertEqual(self.run_restore("--exact"), 2)
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")
        recovery, = self.root.glob(".media.restore-*")
        self.assertFalse((recovery / "previous").exists())

    def test_interrupted_promotion_keeps_previous_and_next(self):
        rename = Path.rename

        def interrupt(source, destination):
            if source.name == "next":
                raise OSError("synthetic interruption")
            return rename(source, destination)

        with patch.object(Path, "rename", interrupt):
            self.assertEqual(self.run_restore("--exact"), 2)
        recovery, = self.root.glob(".media.restore-*")
        self.assertEqual((recovery / "previous" / "changed").read_bytes(), b"after backup")
        self.assertEqual((recovery / "next" / "changed").read_bytes(), b"from backup")
        self.assertFalse(self.media.exists())

    def test_concurrent_processes_are_rejected_across_targets_and_preview_still_works(self):
        if sys.platform != "linux":
            self.skipTest("Linux abstract namespace lock")
        code = (
            "from deploy import restore_backup; "
            f"restore_backup.RESTORE_LOCK_ADDRESS = {self.lock_address!r}; "
            "from contextlib import ExitStack; "
            "s = ExitStack(); s.enter_context(restore_backup.restore_lock()); print('locked', flush=True); input()"
        )
        # The mock patches subprocess.run globally, so start an actual holder with Popen.
        with subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as holder:
            try:
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                for database, destination in (("synthetic_restore", "another-media"),
                                              ("different_db", self.media / "nested")):
                    with self.subTest(database=database, destination=destination), patch.dict(
                        os.environ, {"PGDATABASE": database,
                                     "RAVIX_RESTORE_MEDIA": str(self.root / destination)}
                    ):
                        self.assertEqual(self.run_restore(), 2)
                self.pg.assert_not_called()
                self.assertEqual(self.run_restore("--dry-run"), 0)
                self.assertEqual(self.pg.call_count, 1)
            finally:
                holder.terminate()
                holder.wait(timeout=10)
        self.assertEqual(self.run_restore(), 0)

    def test_destructive_child_inherits_lock_and_failure_releases_it(self):
        self.pg.side_effect = [None, subprocess.CalledProcessError(1, "pg_restore"), None, None]
        self.assertEqual(self.run_restore(), 2)
        self.assertEqual(len(self.pg.call_args.kwargs["pass_fds"]), 1)
        self.assertEqual(self.run_restore(), 0)

    def test_insufficient_scratch_space_rejects_before_database(self):
        with patch("deploy.restore_backup.filesystem", return_value=(1, 4096, 0)):
            self.assertEqual(self.run_restore("--exact"), 2)
        self.pg.assert_not_called()
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

    def test_preview_checks_destination_capacity_separately(self):
        def filesystem(path):
            return (2, 4096, 0) if path == self.root else (1, 4096, 1024 * 1024)

        with patch("deploy.restore_backup.filesystem", side_effect=filesystem):
            self.assertEqual(self.run_restore("--exact", "--dry-run"), 2)
        self.pg.assert_not_called()
        self.assertFalse(list(self.root.glob(".media.restore-*")))

    def test_shared_filesystem_combines_extraction_and_replacement(self):
        with patch("deploy.restore_backup.filesystem", return_value=(1, 4096, 30000)):
            self.assertEqual(self.run_restore("--exact", "--dry-run"), 2)
            self.pg.assert_not_called()
            self.assertEqual(self.run_restore("--dry-run"), 0)

    def test_replacement_enospc_preserves_live_tree_before_database(self):
        with patch("deploy.restore_backup.shutil.copytree", side_effect=OSError(28, "No space left")):
            self.assertEqual(self.run_restore("--exact"), 2)
        self.assertEqual(self.pg.call_count, 1)
        self.assertIn("--list", self.pg.call_args.args[0])
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")
