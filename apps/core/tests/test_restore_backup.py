"""Exercise the deployment restore entry point with disposable files."""

import hashlib
import io
import os
from pathlib import Path
import stat
import struct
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
        self.backups.mkdir(mode=0o700)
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
            root.uid = root.gid = 123456
            tar.addfile(root)
            for name in ("changed", "deleted"):
                payload = b"from backup"
                member = tarfile.TarInfo(f"media/{name}")
                member.size = len(payload)
                member.uid = member.gid = 123456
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

    def test_live_policy_for_all_roots_in_exact_and_overlay(self):
        for kind, (setting, name) in restore_backup.ROOTS.items():
            for options in (("--exact",), ()):
                with self.subTest(kind=kind, options=options):
                    base = self.root / (kind + ("-exact" if options else "-overlay"))
                    base.mkdir()
                    target = base / name
                    target.mkdir()
                    (target / "kept").write_bytes(b"live")
                    (target / "changed").touch()
                    (target / "changed").chmod(0o640)
                    target.chmod(0o2750)
                    info = target.stat()
                    archive = self.dump.with_suffix(f".{kind}.tar.gz")
                    with tarfile.open(archive, "w:gz") as tar:
                        root = tarfile.TarInfo(name)
                        root.type = tarfile.DIRTYPE
                        root.uid = root.gid = 123456
                        tar.addfile(root)
                        for filename in ("changed", "new"):
                            member = tarfile.TarInfo(f"{name}/{filename}")
                            member.uid = member.gid = 123456
                            member.mode = 0o7777
                            member.size = 3
                            tar.addfile(member, io.BytesIO(b"new"))
                    files = (self.dump, archive)
                    self.dump.with_suffix(".sha256").write_text("".join(
                        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in files))
                    with patch.dict(os.environ, {"RAVIX_RESTORE_" + setting: str(target)}):
                        self.assertEqual(restore_backup.main([*options, *map(str, files)]), 0)
                    after = target.stat()
                    self.assertEqual((after.st_uid, after.st_gid), (info.st_uid, info.st_gid))
                    self.assertEqual(stat.S_IMODE(after.st_mode), 0o2750)
                    self.assertEqual(stat.S_IMODE((target / "changed").stat().st_mode), 0o640)
                    self.assertEqual(stat.S_IMODE((target / "new").stat().st_mode), 0o640)
                    self.assertEqual((target / "kept").exists(), not options)

    def test_named_acl_and_default_mask(self):
        # Linux POSIX ACL xattr format. The named entry is deliberately not
        # granted write through the parent's default mask.
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", tag, perm, uid) for tag, perm, uid in (
            (1, 7, 0xFFFFFFFF), (2, 7, os.getuid()), (4, 5, 0xFFFFFFFF),
            (16, 5, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF)))
        os.setxattr(self.media, restore_backup.ACL_ACCESS, acl)
        os.setxattr(self.media, restore_backup.ACL_DEFAULT, acl)
        self.assertEqual(self.run_restore("--exact"), 0)
        self.assertEqual(os.getxattr(self.media, restore_backup.ACL_ACCESS), acl)
        self.assertEqual(os.getxattr(self.media, restore_backup.ACL_DEFAULT), acl)
        child = os.getxattr(self.media / "deleted", restore_backup.ACL_ACCESS)
        self.assertEqual(struct.unpack_from("<HHI", child, 28)[:2], (16, 4))

    def test_failed_identity_verification_retains_previous_and_next(self):
        original = restore_backup.verify_policy

        def verify(path, expected):
            if path == self.media:
                raise ValueError("synthetic metadata verification failure")
            original(path, expected)

        for options in (("--exact",), ()):
            with patch.object(restore_backup, "verify_policy", side_effect=verify):
                self.assertEqual(self.run_restore(*options), 2)
            previous, = [p for p in self.root.glob(".media.restore-*/previous") if (p.parent / "next").exists()]
            self.assertEqual((previous / "changed").read_bytes(), b"after backup")
            self.assertEqual((previous.parent / "next" / "changed").read_bytes(), b"from backup")

            self.assertEqual(self.run_restore(*options, "--resume"), 0)
            self.assertEqual((self.media / "changed").read_bytes(), b"from backup")
            (self.media / "changed").write_bytes(b"after backup")

    def test_permission_application_failure_precedes_database_restore(self):
        for method in ("fchown", "setxattr"):
            with self.subTest(method=method):
                self.pg.reset_mock()
                original = restore_backup.snapshot_policy

                def snapshot(path):
                    identity, policy = original(path)
                    uid, gid, mode, access, default = policy[Path(".")]
                    if path == self.media:
                        if method == "fchown":
                            uid += 1
                        else:
                            access = b"synthetic ACL"
                        policy[Path(".")] = uid, gid, mode, access, default
                    return identity, policy

                with (patch.object(restore_backup, "snapshot_policy", side_effect=snapshot),
                      patch.object(os, method, side_effect=PermissionError("synthetic permission failure"))):
                    self.assertEqual(self.run_restore("--exact"), 2)
                if method == "fchown" and os.geteuid() != 0:
                    self.pg.assert_not_called()  # foreign UID must fail in preflight
                else:
                    self.assertEqual(self.pg.call_count, 1)
                    self.assertIn("--list", self.pg.call_args.args[0])
                self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

    def test_destination_file_cannot_confer_setid_on_replacement(self):
        (self.media / "changed").chmod(0o4750)
        for options in (("--exact",), ()):
            with self.subTest(options=options):
                self.assertEqual(self.run_restore(*options), 2)
        self.pg.assert_not_called()
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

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
        self.assertEqual(len(set(self.pg.call_args.kwargs["pass_fds"])), 2)
        self.assertEqual(self.run_restore(), 2)
        self.assertEqual(self.run_restore("--retry-database"), 0)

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
            self.assertEqual(self.run_restore("--dry-run"), 2)

    def test_replacement_enospc_preserves_live_tree_before_database(self):
        with patch("deploy.restore_backup.shutil.copytree", side_effect=OSError(28, "No space left")):
            self.assertEqual(self.run_restore("--exact"), 2)
        self.assertEqual(self.pg.call_count, 1)
        self.assertIn("--list", self.pg.call_args.args[0])
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

    def fixed_workspace(self):
        return patch.object(restore_backup, "workspace", return_value=(self.backups, True))

    def test_br1_p01_fixed_root_without_parent_write(self):
        number = self.media.stat().st_ino
        with self.fixed_workspace(), patch("os.access", side_effect=lambda p, *a, **k: p != self.root):
            for mode in ((), ("--exact",)):
                self.assertEqual(self.run_restore(*mode), 0)
                self.assertEqual(self.media.stat().st_ino, number)
                self.assertEqual((self.media / "changed").read_bytes(), b"from backup")

    def test_br1_p02_missing_data_group(self):
        uid, gid = os.geteuid() or 101, self.media.stat().st_gid
        with (patch("os.geteuid", return_value=uid), patch("os.getegid", return_value=gid + 1),
              patch("os.getgroups", return_value=[])):
            with self.assertRaisesRegex(ValueError, "owner/group"):
                restore_backup.check_permissions(self.media, self.root, False,
                                                 {Path("."): (uid, gid, 0o2750, None, None)})
        self.pg.assert_not_called()

    def test_br1_p03_custom_unwritable_parent(self):
        with patch("os.access", side_effect=lambda p, *a, **k: p != self.root):
            self.assertEqual(self.run_restore("--dry-run"), 2)
            self.assertEqual(self.run_restore(), 2)
        self.pg.assert_not_called()
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

    def test_br1_p04_resume_in_place_after_first_move(self):
        self.media.chmod(0o2750)
        original = restore_backup.move_entry

        def interrupt(*args):
            original(*args)
            raise OSError("interrupt after first move")

        with self.fixed_workspace():
            with patch.object(restore_backup, "move_entry", side_effect=interrupt):
                self.assertEqual(self.run_restore(), 2)
            self.assertEqual(self.run_restore("--resume"), 0)
            self.assertTrue((self.media / "added").exists())
            self.assertEqual(self.run_restore("--exact"), 0)
            self.assertFalse((self.media / "added").exists())
        self.assertEqual(stat.S_IMODE(self.media.stat().st_mode), 0o2750)

    def test_br2_m01_same_device_mount(self):
        with patch.object(restore_backup.guard, "mount_points", return_value={Path("/"), self.media}):
            self.assertFalse(self.media.is_mount())
            self.assertEqual(self.run_restore("--dry-run"), 2)
            self.assertEqual(self.run_restore(), 2)
        self.pg.assert_not_called()

    def test_br2_m02_escaped_bind_and_nested_mount(self):
        table = br"19 5 0:27 /src / rw - overlay overlay rw" + b"\n"
        table += br"20 19 0:27 /src/a /a\040b/media/sub rw - overlay overlay rw" + b"\n"
        with patch("builtins.open", return_value=io.BytesIO(table)):
            with self.assertRaisesRegex(ValueError, "Mount"):
                restore_backup.check_mounts(Path("/a b/media"))

    def test_br2_m03_distinct_device_and_missing_mountinfo(self):
        with patch.object(Path, "is_mount", return_value=True):
            self.assertEqual(self.run_restore(), 2)
        with patch.object(restore_backup.guard, "mount_points", side_effect=PermissionError()):
            self.assertEqual(self.run_restore(), 2)
        with patch("builtins.open", return_value=io.BytesIO(b"garbage\n")):
            with self.assertRaises(ValueError):
                restore_backup.guard.mount_points()
        self.pg.assert_not_called()

    def test_br2_m04_live_child_mount_unchanged(self):
        parent = self.root.stat().st_ino
        with patch.object(restore_backup.guard, "mount_points", return_value={Path("/"), self.root}):
            self.assertEqual(self.run_restore(), 0)
            self.assertTrue((self.media / "added").exists())
            self.assertEqual(self.run_restore("--exact"), 0)
            self.assertFalse((self.media / "added").exists())
        self.assertEqual(self.root.stat().st_ino, parent)
        for directory in self.root.glob(".media.restore-*"):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertTrue((directory / "previous" / "changed").exists())

    def test_br2_m05_later_mount_blocks_whole_set(self):
        private = self.root / "shop_private"
        private.mkdir()
        archive = self.dump.with_suffix(".shop_private.tar.gz")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(private, arcname=private.name)
        with self.dump.with_suffix(".sha256").open("a") as manifest:
            manifest.write(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")
        with (patch.dict(os.environ, RAVIX_RESTORE_PRIVATE=str(private)),
              patch.object(restore_backup.guard, "mount_points", return_value={Path("/"), private})):
            self.assertEqual(restore_backup.main(list(map(str, (self.dump, self.archive, archive)))), 2)
        self.pg.assert_not_called()
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

    def test_br2_m06_post_commit_interlock_and_bound_resume(self):
        guard = restore_backup.guard
        with patch.dict(os.environ, RAVIX_RESTORE_STATE_DIR=str(self.backups)):
            with guard.service_lock():
                self.assertEqual(self.run_restore(), 2)
                self.pg.assert_not_called()
            with patch.object(restore_backup, "publish", side_effect=OSError("interruption")):
                self.assertEqual(self.run_restore(), 2)
            self.assertEqual(guard.load(self.backups)["phase"], "publishing")
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                with guard.service_lock():
                    self.fail("web startup must be refused")
            self.assertEqual(self.run_restore("--exact", "--resume"), 2)
            self.assertEqual(self.run_restore("--retry-database"), 2)
            with patch.dict(os.environ, PGDATABASE="wrong"):
                self.assertEqual(self.run_restore("--resume"), 2)
            self.assertEqual(self.run_restore("--resume"), 0)
            self.assertFalse(guard.pending(self.backups))
            self.assertEqual(sum("--single-transaction" in c.args[0] for c in self.pg.call_args_list), 1)

    def test_br2_m07_migrate_once_and_keep_original(self):
        from deploy.media_layout import initialize

        self.media.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "Legacy media"):
            initialize(self.media)
        live = initialize(self.media, migrate=True)
        self.assertEqual(live.name, "media")
        self.assertEqual((live / "changed").read_bytes(), b"after backup")
        (live / "changed").write_bytes(b"new")
        self.assertEqual(initialize(self.media, migrate=True), live)
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")
        self.assertEqual((live / "changed").read_bytes(), b"new")

    def test_br_c01_database_only_leaves_media_unchanged(self):
        before = restore_backup.tree_hash(self.media)
        self.assertEqual(restore_backup.main([str(self.dump)]), 0)
        self.assertEqual(restore_backup.tree_hash(self.media), before)
        self.assertEqual(self.pg.call_count, 2)

    def test_transient_publication_failure_auto_recovers(self):
        import errno
        original = restore_backup.move_entry
        interrupted = False

        def move(*args):
            nonlocal interrupted
            original(*args)
            if not interrupted:
                interrupted = True
                raise InterruptedError(errno.EINTR, "synthetic interruption")

        with patch.object(restore_backup, "move_entry", side_effect=move):
            self.assertEqual(self.run_restore(), 0)
        self.assertTrue(interrupted)
        self.assertEqual(self.pg.call_count, 2)
        self.assertEqual((self.media / "changed").read_bytes(), b"from backup")

    def test_empty_volume_and_reserved_name_collision(self):
        from deploy.media_layout import initialize

        empty = self.root / "volume"
        empty.mkdir(mode=0o755)
        self.assertEqual(initialize(empty), empty / ".ravix-live" / "media")
        self.media.chmod(0o755)
        (self.media / ".ravix-live").symlink_to(empty / ".ravix-live")
        with self.assertRaises(ValueError):
            initialize(self.media, migrate=True)
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")

    def test_uncertain_commit_tampered_staging_blocks_replay(self):
        self.pg.side_effect = [None, subprocess.CalledProcessError(1, "pg_restore"), None]
        self.assertEqual(self.run_restore(), 2)
        recovery, = self.root.glob(".media.restore-*")
        (recovery / "next" / "changed").write_bytes(b"unexpected")
        self.assertEqual(self.run_restore("--retry-database"), 2)
        self.assertEqual(sum("--single-transaction" in c.args[0] for c in self.pg.call_args_list), 1)
        self.assertEqual((self.media / "changed").read_bytes(), b"after backup")
        self.assertTrue(restore_backup.guard.pending(self.backups))

    def test_corrupt_state_keeps_web_and_restore_closed(self):
        guard = restore_backup.guard
        with patch.dict(os.environ, RAVIX_RESTORE_STATE_DIR=str(self.backups)):
            marker = self.backups / guard.ACTIVE
            marker.write_bytes(b"{")
            marker.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                with guard.service_lock():
                    self.fail("pending state must block service startup")
            self.assertEqual(self.run_restore("--resume"), 2)
            self.assertTrue(guard.pending(self.backups))
            self.assertEqual(self.pg.call_count, 1)
            self.assertIn("--list", self.pg.call_args.args[0])
