"""One-way handover of the systemd layout installed by 2c9c074. Linux only.

The CLI never accepts a path. Run with the distribution Python in isolated mode
from a trusted release outside the existing installation.
"""
import contextlib
import ctypes
import grp
import hashlib
import os
import pwd
import re
import stat
import sys

# Read-only evidence from 2c9c074. A web-owned marker alone cannot authorize a handover.
SERVICE = "654db64eddc47341b3f9495a780787efb7ac435e44239aa71712221e023ece5a"
LOCK = "5b633305f28e9d14fa9c14b0a1549d5d53ef3ffcdd08489981851941c487eeae"
MANAGE = "118f4f46b923b33b095caa26bca218c8310524db235e553d706d37a66b78fcc5"
DATA = {
    "RAVIX_PLUGIN_DATA_DIR": "plugin_data",
    "RAVIX_SHOP_PRIVATE_ROOT": "shop_private",
    "RAVIX_PLUGIN_INSTALL_DIR": "plugins_installed",
    "RAVIX_PLUGIN_BACKUP_DIR": "plugin_backups",
    "RAVIX_THEME_INSTALL_DIR": "themes_installed",
    "RAVIX_REGISTRY_STORAGE": "registry_packages",
    "RAVIX_UPDATE_WORK_DIR": "update_work",
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise ValueError("unavailable mount identity")


def attributes(fd):
    info = os.fstat(fd)
    return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def identity(fd):
    s = os.fstat(fd)
    return s.st_dev, s.st_ino, mount_id(fd)


def no_acl(fd, name):
    require(not {"system.posix_acl_access", "system.posix_acl_default"}.intersection(os.listxattr(fd)),
            f"unexpected ACL on {name}")


def account(name):
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


class Walk(contextlib.ExitStack):
    """Keep handles open through inspection, comparison and the ownership change."""

    def __init__(self):
        super().__init__()
        self.records = []

    def node(self, parent, name, *, file=False):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags if file else flags | os.O_DIRECTORY, dir_fd=parent)
        self.callback(os.close, fd)
        info = os.fstat(fd)
        if file:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"invalid file {name}")
        no_acl(fd, name)
        dev, ino, mnt = identity(fd)
        if parent is not None:
            require((dev, mnt) == (os.fstat(parent).st_dev, mount_id(parent)), f"mount boundary at {name}")
        # Detect replacement even when the filesystem recycles an inode.
        stamp = info.st_ctime_ns if name in ("plugin_data", ".cache") or (parent is not None and parent == getattr(self, "srv", None)) else 0
        self.records.append((name, dev, ino, mnt, *attributes(fd), stamp))
        return fd

    def trusted(self, parent, name):
        fd = self.node(parent, name)
        uid, gid, mode = attributes(fd)
        require((uid, gid) == (0, 0) and not mode & 0o022, f"untrusted {name}")
        return fd

    def legacy_dir(self, parent, name, owner, group, mode):
        fd = self.node(parent, name)
        require(attributes(fd) == (owner, group, mode), f"unexpected owner, group or mode on {name}")
        return fd

    def marker(self, parent, name, owner, group, mode=None):
        fd = self.node(parent, name, file=True)
        uid, gid, bits = attributes(fd)
        require((uid, gid) == (owner, group) and (bits == mode if mode is not None else not bits & 0o7002),
                f"unsafe marker {name}")
        data = os.read(fd, 65537)
        require(0 < len(data) <= 65536, f"invalid marker {name}")
        return data

    def legacy(self, web, group):
        uid = web.pw_uid
        require(uid != 0 and group != 0 and web.pw_gid == group and web.pw_dir == "/srv/ravix"
                and web.pw_shell == "/usr/sbin/nologin", "unexpected legacy account")
        etc = self.trusted(self.root, "etc")
        system = self.trusted(self.trusted(etc, "systemd"), "system")
        unit = self.marker(system, "ravix.service", 0, 0, 0o644)
        require(hashlib.sha256(unit).hexdigest() == SERVICE, "unknown systemd unit")
        config = self.legacy_dir(etc, "ravix", 0, group, 0o750)
        env = self.marker(config, "ravix.env", 0, group, 0o640).decode().splitlines()
        values = {}
        for line in env:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, value = line.partition("=")
            require(sep and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key) and key not in values,
                    "ambiguous legacy settings")
            values[key] = value
        require(values.get("DJANGO_SETTINGS_MODULE") == "config.settings.production"
                and values.get("DATABASE_URL") and values.get("DJANGO_SECRET_KEY"), "missing legacy settings")
        for key, leaf in DATA.items():
            require(values.get(key) == f"/srv/ravix/{leaf}", f"nonstandard {key}")
        require(not {"RAVIX_VENV_LINK", "RAVIX_UPDATE_JOBS_DIR", "RAVIX_UPDATE_BACKUP_DIR",
                     "RAVIX_UPDATES_PUBLISH_DIR"}.intersection(values), "not a legacy environment")
        app = self.legacy_dir(self.base, "app", uid, group, 0o755)
        venv = self.legacy_dir(self.base, "venv", uid, group, 0o755)
        require(hashlib.sha256(self.marker(app, "manage.py", uid, group)).hexdigest() == MANAGE
                and hashlib.sha256(self.marker(app, "requirements.lock", uid, group)).hexdigest() == LOCK
                and self.marker(venv, ".requirements.sha256", uid, group).strip() == LOCK.encode(),
                "unrecognized legacy source or virtualenv")
        self.marker(venv, "pyvenv.cfg", uid, group)
        for leaf in DATA.values():
            if leaf != "update_work":
                self.legacy_dir(self.base, leaf, uid, group, 0o700 if leaf == "plugin_backups" else 0o750)
        www = grp.getgrnam("www-data").gr_gid
        self.legacy_dir(self.base, "media", uid, www, 0o2750)
        for leaf in ("update_work", "update_backups"):
            fd = self.node(self.base, leaf)
            allowed = [(uid, group, 0o750)]
            if self.deploy and os.fstat(self.base).st_uid == self.deploy.pw_uid:
                allowed.append((self.deploy.pw_uid, group, 0o2750))
            require(attributes(fd) in allowed, f"unexpected {leaf}")
        names = set(os.listdir(self.base))
        if ".gunicorn" in names:
            self.legacy_dir(self.base, ".gunicorn", uid, www, 0o700)
        if ".cache" in names:
            # Old pip runs as ravix with HOME=/srv/ravix. Check only the directory
            # itself, never its contents. Keep it out of the managed data paths.
            self.legacy_dir(self.base, ".cache", uid, group, 0o755)
            names.remove(".cache")
        extra = names - {*DATA.values(), "media", "app", "venv", "update_backups", ".gunicorn"}
        if os.fstat(self.base).st_uid == uid:
            require(not extra, "unrecognized entries under legacy /srv/ravix")
        else:
            for name in sorted(extra):
                require(re.fullmatch(r"jobs|app[.]failed-[0-9]{8}-[0-9]{6}|venv-[0-9A-Za-z._+-]+", name),
                        "unexpected path during migration retry")
                fd = self.node(self.base, name)
                require(os.fstat(fd).st_uid == self.deploy.pw_uid and not os.fstat(fd).st_mode & 0o022,
                        "untrusted migration retry directory")

    def inspect(self):
        self.root = self.trusted(None, "/")
        self.srv = self.trusted(self.root, "srv")
        self.deploy = account("ravix-deploy")
        web = account("ravix")
        try:
            self.base = self.node(self.srv, "ravix")
        except FileNotFoundError:
            self.base = None
            return "fresh"
        uid, gid, mode = attributes(self.base)
        require(not mode & 0o022, "writable /srv/ravix")
        names = set(os.listdir(self.base))
        if web is not None and uid == web.pw_uid and uid != 0:
            group = grp.getgrnam("ravix").gr_gid
            require((gid, mode) == (group, 0o750), "wrong legacy group or mode")
            self.legacy(web, group)
            return "legacy"
        require(uid == 0 or (self.deploy and uid == self.deploy.pw_uid), "untrusted /srv/ravix")
        if "venv" in names and not stat.S_ISLNK(os.stat("venv", dir_fd=self.base, follow_symlinks=False).st_mode):
            # A package failure can leave the authenticated old tree under its new owner.
            require(web and self.deploy and uid == self.deploy.pw_uid and (gid, mode) == (web.pw_gid, 0o750),
                    "unrecognized plain virtualenv")
            self.legacy(web, grp.getgrnam("ravix").gr_gid)
            return "resume"
        if "venv" in names:
            target = os.readlink("venv", dir_fd=self.base)
            require(re.fullmatch(r"venv-[0-9A-Za-z][0-9A-Za-z._+-]*", target), "invalid active virtualenv link")
            active = self.node(self.base, target)
            require(self.deploy and os.fstat(active).st_uid == self.deploy.pw_uid, "untrusted active virtualenv")
        if "app" in names:
            app = self.node(self.base, "app")
            require(os.fstat(app).st_uid in (0, uid), "untrusted application directory")
        if "plugin_data" in names:
            leaf = self.node(self.base, "plugin_data")
            require(not os.fstat(leaf).st_mode & 0o022, "writable plugin_data")
        return "managed"

    def token(self):
        kind = self.inspect()
        return kind + ":" + hashlib.sha256(repr(self.records).encode()).hexdigest()


def probe():
    with Walk() as walk:
        return walk.token()


def claim(expected):
    """Only the fixed parent changes owner here. Never mutate the inspected children."""
    with Walk() as walk:
        require(walk.token() == expected, "layout changed since preflight")
        deploy = walk.deploy
        group = grp.getgrnam("ravix").gr_gid
        web = account("ravix")
        require(deploy and web and web.pw_uid != 0 and group != 0 and web.pw_gid == group
                and deploy.pw_uid not in (0, web.pw_uid) and deploy.pw_gid == group
                and deploy.pw_shell == "/usr/sbin/nologin" and deploy.pw_dir == "/nonexistent",
                "invalid deploy identity")
        if walk.base is None:
            os.mkdir("ravix", 0o750, dir_fd=walk.srv)
            walk.base = walk.node(walk.srv, "ravix")
            require(os.fstat(walk.base).st_uid == 0, "new directory is not root-owned")
        else:
            require(probe() == expected, "layout changed immediately before handover")
        target = (deploy.pw_uid, group, 0o750)
        if attributes(walk.base) != target:
            os.fchown(walk.base, deploy.pw_uid, group)
            os.fchmod(walk.base, 0o750)
        require(attributes(walk.base) == target, "ownership change failed")
        # No more web writes to the parent. Detect even a last-moment child
        # substitution before invoking mkdir, rsync or any database command.
        with Walk() as after:
            after.inspect()
            require(after.base is not None and identity(after.base) == identity(walk.base),
                    "parent changed during handover")
            if expected.startswith("legacy:"):
                require(walk.records[:2] == after.records[:2] and walk.records[3:] == after.records[3:],
                        "legacy child changed during handover")


def folders():
    """Create missing installer directories. Change only directory descriptors."""
    with Walk() as walk:
        kind = walk.inspect()
        deploy = walk.deploy
        web = account("ravix")
        gid = grp.getgrnam("ravix").gr_gid
        require(kind in ("resume", "managed") and deploy and web
                and attributes(walk.base) == (deploy.pw_uid, gid, 0o750), "unclaimed installation")

        def ensure(parent, name, uid, group, mode):
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            fd = walk.node(parent, name)
            require(os.fstat(fd).st_uid in (0, uid, web.pw_uid), f"unexpected owner of {name}")
            if attributes(fd) != (uid, group, mode):
                os.fchown(fd, uid, group)
                os.fchmod(fd, mode)
                require(attributes(fd) == (uid, group, mode), f"failed to secure {name}")
            return fd

        if kind == "managed":
            ensure(walk.base, "app", deploy.pw_uid, gid, 0o750)
            ensure(walk.base, "media", web.pw_uid, grp.getgrnam("www-data").gr_gid, 0o2750)
            for name in ("shop_private", "plugins_installed", "themes_installed", "registry_packages", "plugin_backups"):
                ensure(walk.base, name, web.pw_uid, gid, 0o700 if name == "plugin_backups" else 0o750)
        for name in ("update_work", "update_backups"):
            ensure(walk.base, name, deploy.pw_uid, gid, 0o2750)
        jobs = ensure(walk.base, "jobs", deploy.pw_uid, gid, 0o2750)
        ensure(jobs, "queue", deploy.pw_uid, gid, 0o2770)


def exchange(candidate):
    """Atomically exchange only a private staged release and the old app."""
    require(re.fullmatch(r"app[.]previous-[a-zA-Z0-9]{10}", candidate), "invalid staging name")
    with Walk() as walk:
        root = walk.trusted(None, "/")
        srv = walk.trusted(root, "srv")
        deploy = account("ravix-deploy")
        base = walk.legacy_dir(srv, "ravix", deploy.pw_uid, deploy.pw_gid, 0o750)
        for name in ("app", candidate):
            walk.node(base, name)
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.renameat2(base, b"app", base, candidate.encode("ascii"), 2) != 0:  # RENAME_EXCHANGE
            raise OSError(ctypes.get_errno(), "atomic application exchange failed")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["probe"]:
            print(probe())
        elif len(sys.argv) == 3 and sys.argv[1] == "claim":
            claim(sys.argv[2])
        elif sys.argv[1:] == ["folders"]:
            folders()
        elif len(sys.argv) == 3 and sys.argv[1] == "exchange":
            exchange(sys.argv[2])
        else:
            raise ValueError("invalid installation operation")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Unsafe installation layout: {error}")
