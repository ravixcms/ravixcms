"""Linux directory handover tests. Only the initial / descriptor and the identities are fixtures."""
import ctypes
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if sys.platform == "linux":
    from deploy import install_layout as layout

ROOT = Path(__file__).resolve().parents[3]
WEB, GROUP, DEPLOY = 2101, 2102, 2103


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "needs isolated Linux file ownership")
class HandoverTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.srv = self.root / "srv"
        self.base = self.srv / "ravix"
        self.leaf = self.base / "plugin_data"
        self.cache = self.base / ".cache"
        self.config = self.root / "etc/ravix"
        self.env = self.config / "ravix.env"
        self.unit = self.root / "etc/systemd/system/ravix.service"
        self.web = SimpleNamespace(pw_uid=WEB, pw_gid=GROUP, pw_dir="/srv/ravix", pw_shell="/usr/sbin/nologin")
        self.deploy = SimpleNamespace(pw_uid=DEPLOY, pw_gid=GROUP, pw_dir="/nonexistent", pw_shell="/usr/sbin/nologin")
        self.users = {"ravix": self.web, "ravix-deploy": self.deploy}
        self.enterContext(patch.object(layout, "account", self.users.get))
        self.enterContext(patch.object(layout.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid={"ravix": GROUP, "www-data": 33}[name])))
        real_open = os.open

        def open_at(path, *args, **kwargs):
            return real_open(self.root if path == "/" else path, *args, **kwargs)

        self.enterContext(patch.object(layout.os, "open", open_at))
        self.srv.mkdir()
        self.srv.chmod(0o755)
        self.make(self.base)
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.make(self.config, uid=0)
        self.unit.parent.mkdir(parents=True)
        for p in (self.root / "etc", self.root / "etc/systemd", self.unit.parent):
            p.chmod(0o755)
        self.make(self.unit, 0o644, 0, 0, (ROOT / "deploy/ravix.service").read_bytes())
        settings = "DJANGO_SETTINGS_MODULE=config.settings.production\nDATABASE_URL=postgres://localhost/ravix\nDJANGO_SECRET_KEY=test\n"
        settings += "".join(f"{key}=/srv/ravix/{name}\n" for key, name in layout.DATA.items())
        self.make(self.env, 0o640, 0, GROUP, settings.encode())
        for name in layout.DATA.values():
            self.make(self.base / name, 0o700 if name == "plugin_backups" else 0o750)
        self.make(self.base / "media", 0o2750, WEB, 33)
        self.make(self.base / "update_backups")
        self.make(self.base / "app", 0o755)
        self.make(self.base / "venv", 0o755)
        self.make(self.base / "app/manage.py", 0o775, WEB, GROUP, (ROOT / "manage.py").read_bytes())
        self.make(self.base / "app/requirements.lock", 0o664, WEB, GROUP, b"old lock")
        digest = hashlib.sha256(b"old lock").hexdigest()
        self.enterContext(patch.object(layout, "LOCK", digest))
        self.make(self.base / "venv/.requirements.sha256", 0o644, WEB, GROUP, digest.encode())
        self.make(self.base / "venv/pyvenv.cfg", 0o644, WEB, GROUP, b"home = /usr/bin\n")

    @staticmethod
    def make(path, mode=0o750, uid=WEB, gid=GROUP, data=None):
        if data is None:
            path.mkdir()
        else:
            path.write_bytes(data)
        os.chown(path, uid, gid)
        path.chmod(mode)

    def rejected(self):
        with self.assertRaises((ValueError, OSError)):
            layout.probe()

    def reject_legacy_and_resume(self):
        self.rejected()
        os.chown(self.base, DEPLOY, GROUP)
        try:
            self.rejected()
        finally:
            os.chown(self.base, WEB, GROUP)

    def test_cache_is_opaque_and_unchanged_through_handover_and_resume(self):
        self.make(self.cache, 0o755)
        marker = self.cache / "sentinel"
        payload = b"\x00opaque\xff"
        self.make(marker, 0o600, WEB, GROUP, payload)

        def metadata(path):
            s = path.lstat()
            return s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_size, s.st_mtime_ns, s.st_ctime_ns

        before = (metadata(self.cache), metadata(marker))
        # IN_ACCESS covers both readdir and reading the sentinel. Watch writes,
        # metadata changes, moves, creation and deletion too. Opening the directory
        # for fstat and ACL checks is expected and does not read its entries.
        libc = ctypes.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        self.assertGreaterEqual(fd, 0)
        self.addCleanup(os.close, fd)
        events = 0x001 | 0x002 | 0x004 | 0x040 | 0x080 | 0x100 | 0x200 | 0x400 | 0x800
        self.assertGreaterEqual(libc.inotify_add_watch(fd, os.fsencode(self.cache), events), 0)
        token = layout.probe()
        self.assertTrue(token.startswith("legacy:"))
        layout.claim(token)
        self.assertEqual(self.base.stat().st_uid, DEPLOY)
        layout.folders()
        retry = layout.probe()
        self.assertTrue(retry.startswith("resume:"))
        layout.claim(retry)
        layout.folders()
        self.assertEqual(before, (metadata(self.cache), metadata(marker)))
        with self.assertRaises(BlockingIOError):
            os.read(fd, 4096)
        self.assertEqual(marker.read_bytes(), payload)
        self.assertTrue(os.read(fd, 4096))  # positive control for the watch

    def test_cache_must_be_a_directory(self):
        self.make(self.cache, 0o755, data=b"file")
        self.reject_legacy_and_resume()

    def test_cache_rejects_live_and_dangling_links(self):
        target = self.root / "other"
        self.make(target, 0o755)
        for dst in (target, self.root / "absent"):
            with self.subTest(dst=dst):
                self.cache.symlink_to(dst)
                self.reject_legacy_and_resume()
                self.cache.unlink()

    def test_cache_owner_group_and_mode_are_exact(self):
        for uid, gid, bits in ((0, GROUP, 0o755), (DEPLOY, GROUP, 0o755), (WEB, 0, 0o755),
                               (WEB, GROUP, 0o700), (WEB, GROUP, 0o750), (WEB, GROUP, 0o775),
                               (WEB, GROUP, 0o757), (WEB, GROUP, 0o2755), (WEB, GROUP, 0o1755)):
            with self.subTest(uid=uid, gid=gid, mode=oct(bits)):
                self.make(self.cache, bits, uid, gid)
                self.reject_legacy_and_resume()
                self.cache.rmdir()

    @unittest.skipUnless(shutil.which("setfacl"), "needs the Linux acl tools")
    def test_cache_rejects_access_and_default_acl_with_0755_mode(self):
        self.make(self.cache, 0o755)
        for prefix in ("", "d:"):
            with self.subTest(prefix=prefix):
                subprocess.run(["setfacl", "-m", f"{prefix}u:2222:rwx,{prefix}m::rx", self.cache], check=True)
                self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o755)
                self.reject_legacy_and_resume()
                subprocess.run(["setfacl", "-b", "-k", self.cache], check=True)

    def test_cache_rejects_bind_and_device_boundaries(self):
        self.make(self.cache, 0o755)
        identity = layout.identity
        inode = self.cache.stat().st_ino
        for device_change in (False, True):
            def crossed(fd):
                dev, ino, mnt = identity(fd)
                if ino != inode:
                    return dev, ino, mnt
                return dev + int(device_change), ino, mnt + int(not device_change)

            with self.subTest(device_change=device_change), patch.object(layout, "identity", crossed):
                self.reject_legacy_and_resume()

    def test_cache_replacement_invalidates_preflight(self):
        self.make(self.cache, 0o755)
        token = layout.probe()
        self.cache.rename(self.root / "old-cache")
        self.make(self.cache, 0o755)
        with self.assertRaisesRegex(ValueError, "changed"):
            layout.claim(token)
        self.assertEqual(self.base.stat().st_uid, WEB)

    def test_cache_does_not_authorize_other_entries(self):
        self.make(self.cache, 0o755)
        for name in (".local", ".cache.old", ".Cache", ".config", "cache", "unrelated"):
            with self.subTest(name=name):
                path = self.base / name
                self.make(path, 0o755)
                self.reject_legacy_and_resume()
                path.rmdir()

    def test_only_parent_changes_and_repeat_is_noop(self):
        keep = self.leaf / "keep"
        self.make(keep, 0o600, WEB, GROUP, b"private")
        old = [(p.stat().st_ctime_ns, p.stat().st_ino) for p in (self.leaf, keep)]
        self.users.pop("ravix-deploy")
        token = layout.probe()
        self.assertTrue(token.startswith("legacy:"))
        with self.assertRaisesRegex(ValueError, "deploy identity"):
            layout.claim(token)
        self.users["ravix-deploy"] = self.deploy
        with patch.object(os, "fchown", wraps=os.fchown) as owner, patch.object(os, "fchmod", wraps=os.fchmod) as mode:
            layout.claim(token)
            self.assertEqual(self.base.stat().st_uid, DEPLOY)
            self.assertEqual(stat.S_IMODE(self.base.stat().st_mode), 0o750)
            layout.claim(layout.probe())
            self.assertEqual((owner.call_count, mode.call_count), (1, 1))
        layout.folders()
        layout.folders()
        self.assertEqual(old, [(p.stat().st_ctime_ns, p.stat().st_ino) for p in (self.leaf, keep)])
        self.assertEqual(keep.read_bytes(), b"private")
        for path, bits in (("jobs", 0o2750), ("jobs/queue", 0o2770), ("update_work", 0o2750), ("update_backups", 0o2750)):
            st = (self.base / path).stat()
            self.assertEqual((st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)), (DEPLOY, GROUP, bits))

    def test_owner_group_and_mode_are_exact(self):
        for path in (self.base, self.leaf):
            for attrs in ((0, GROUP, 0o750), (WEB + 100, GROUP, 0o750), (WEB, 0, 0o750),
                          (WEB, GROUP, 0o700), (WEB, GROUP, 0o755), (WEB, GROUP, 0o770),
                          (WEB, GROUP, 0o752), (WEB, GROUP, 0o2750)):
                with self.subTest(path=path, attrs=attrs):
                    os.chown(path, *attrs[:2])
                    path.chmod(attrs[2])
                    self.rejected()
                    os.chown(path, WEB, GROUP)
                    path.chmod(0o750)

    def test_untrusted_anchor(self):
        for bits in (0o775, 0o757):
            self.srv.chmod(bits)
            self.rejected()

    def test_links_and_dangling_links_at_every_component(self):
        for path in (self.srv, self.base, self.leaf, self.base / "app", self.base / "venv",
                     self.base / "app/manage.py", self.base / "media", self.config, self.env, self.unit):
            original = path.with_name("saved")
            path.rename(original)
            for dst in (original, path.with_name("missing")):
                with self.subTest(path=path, destination=dst):
                    path.symlink_to(dst)
                    try:
                        self.rejected()
                    finally:
                        path.unlink()
            original.rename(path)

    def test_unknown_install_and_custom_data_paths(self):
        original = self.env.read_text()
        for value in ("/data/ravix/plugin_data", "/srv/ravix/../ravix/plugin_data", "/srv/ravix/plugin_data/"):
            self.env.write_text(original.replace("/srv/ravix/plugin_data", value))
            self.rejected()
        self.env.write_text(original)
        self.unit.write_bytes(b"not the old service")
        self.rejected()

    def test_missing_or_unrecognized_markers(self):
        for path in (self.base / "app/requirements.lock", self.base / "venv/.requirements.sha256",
                     self.base / "app/manage.py", self.base / "venv/pyvenv.cfg", self.env):
            old = path.read_bytes()
            path.write_bytes(b"")
            self.rejected()
            path.write_bytes(old)
        self.leaf.rmdir()
        self.rejected()

    @unittest.skipUnless(shutil.which("setfacl"), "needs the Linux acl tools")
    def test_access_and_default_acl_even_when_mode_looks_right(self):
        for path in (self.srv, self.base, self.leaf):
            for prefix in ("", "d:"):
                with self.subTest(path=path, prefix=prefix):
                    subprocess.run(["setfacl", "-m", f"{prefix}u:2222:rwx,{prefix}m::rx", path], check=True)
                    self.assertFalse(path.stat().st_mode & 0o022)
                    self.rejected()
                    subprocess.run(["setfacl", "-b", "-k", path], check=True)

    def test_mount_id_blocks_same_device_bind(self):
        original = layout.mount_id
        for path in (self.srv, self.base, self.leaf):
            inode = path.stat().st_ino
            with patch.object(layout, "mount_id", lambda fd: original(fd) + int(os.fstat(fd).st_ino == inode)):
                with self.assertRaisesRegex(ValueError, "mount boundary"):
                    layout.probe()

    def test_device_boundary(self):
        real = layout.identity
        inode = self.leaf.stat().st_ino

        def crossed(fd):
            dev, ino, mnt = real(fd)
            return dev + int(inode == ino), ino, mnt

        with patch.object(layout, "identity", crossed):
            self.rejected()

    def test_inode_substitution_before_claim(self):
        token = layout.probe()
        self.leaf.rename(self.root / "old")
        self.make(self.leaf)
        with patch.object(os, "fchown") as change, self.assertRaisesRegex(ValueError, "changed"):
            layout.claim(token)
        change.assert_not_called()
        self.assertEqual(self.base.stat().st_uid, WEB)

    def test_last_moment_swap_is_detected_and_victim_untouched(self):
        token = layout.probe()
        original = os.fchown
        victim = self.root / "victim"
        self.make(victim, 0o700, 0, 0)

        def race(fd, uid, gid):
            self.leaf.rename(self.root / "old")
            self.leaf.symlink_to(victim)
            original(fd, uid, gid)

        with patch.object(os, "fchown", race), self.assertRaises(OSError):
            layout.claim(token)
        self.assertEqual((victim.stat().st_uid, stat.S_IMODE(victim.stat().st_mode)), (0, 0o700))
        self.assertFalse((self.base / "jobs").exists())

    def test_untrusted_deploy_account_cannot_claim(self):
        token = layout.probe()
        self.deploy.pw_uid = WEB
        with self.assertRaisesRegex(ValueError, "deploy identity"):
            layout.claim(token)
        self.assertEqual(self.base.stat().st_uid, WEB)
