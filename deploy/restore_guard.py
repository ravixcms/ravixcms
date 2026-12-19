"""Linux site interlock shared by the web master, backup and offline restore."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

APP = Path(__file__).resolve().parents[1]
ACTIVE = ".ravix-restore-active.json"
VOLUME = Path("/data/media")
LIVE = VOLUME / ".ravix-live" / "media"


def mount_points():
    """Device numbers alone do not identify same-filesystem bind mounts."""
    points = set()
    with open("/proc/self/mountinfo", "rb") as stream:
        for line in stream:
            fields = line.split()
            if (len(fields) < 10 or b"-" not in fields[6:-3] or not fields[0].isdigit()
                    or not fields[1].isdigit() or not fields[4].startswith(b"/")):
                raise ValueError("Malformed Linux mount table")
            point = re.sub(rb"\\([0-7]{3})", lambda match: bytes([int(match[1], 8)]), fields[4])
            points.add(Path(os.fsdecode(point)))
    if Path("/") not in points:
        raise ValueError("Missing root in Linux mount table")
    return points


def state_root(fallback=None):
    if APP == Path("/app"):
        if not {VOLUME, Path("/backups")} <= mount_points():
            raise ValueError("Docker requires the media and backup mounts")
        return Path("/backups")
    for site in ("ravix", "ravin"):
        if APP == Path("/srv", site, "app"):
            return Path("/var/backups", site)
    custom = os.environ.get("RAVIX_RESTORE_STATE_DIR")
    return Path(custom) if custom else fallback


def trusted_directory(root):
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError(f"Noncanonical recovery path: {root}")
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError(f"Untrusted recovery path: {root}")
    return info


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def interlock(root, *, exclusive):
    trusted = trusted_directory(root)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(trusted, os.fstat(fd)):
            raise ValueError("Recovery path changed")
        try:
            fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH))
        except BlockingIOError as exc:
            raise ValueError("Restore or service active. Keep writers stopped.") from exc
        yield fd
    finally:
        os.close(fd)


def pending(root):
    try:
        (root / ACTIVE).lstat()
    except FileNotFoundError:
        return False
    return True


def save(root, record):
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=root, delete=False) as stream:
        json.dump(record, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, root / ACTIVE)
    sync_dir(root)


def load(root):
    fd = os.open(root / ACTIVE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="ascii") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("Unsafe recovery journal")
        record = json.load(stream)
        if not isinstance(record, dict):
            raise ValueError("Invalid recovery journal")
        return record


def require_complete(root):
    if pending(root):
        raise ValueError(f"Incomplete restore in {root}. Keep services stopped and resume recovery.")


@contextmanager
def service_lock():
    root = state_root()
    if root is None:
        yield None
        return
    with interlock(root, exclusive=False) as fd:
        require_complete(root)
        yield fd


if __name__ == "__main__":
    if sys.argv[1:] == ["--state-root"]:
        print(state_root() or "")
    else:
        with service_lock() as lock:
            if sys.argv[1:] == ["--backup"]:
                if lock is None or not os.path.samestat(os.fstat(lock), os.fstat(9)):
                    raise ValueError("Backup lock does not match the site")
                # The parent shell keeps descriptor 9 open until retention finishes.
                fcntl.flock(9, fcntl.LOCK_SH | fcntl.LOCK_NB)
            elif sys.argv[1:]:
                if lock is not None:
                    os.set_inheritable(lock, True)
                os.execvp(sys.argv[1], sys.argv[1:])
