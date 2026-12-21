"""Initialize a new Docker volume or copy legacy media with all writers stopped."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import tempfile

if __package__:
    from . import restore_backup as restore
else:
    import restore_backup as restore

guard = restore.guard
WRAPPER = ".ravix-live"
VERSION = b"ravix-media-v1\n"


def check_live(root):
    wrapper = root / WRAPPER
    live = wrapper / "media"
    marker = wrapper / "layout"
    guard.trusted_directory(wrapper)
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
            or info.st_mode & 0o022 or info.st_size != len(VERSION) or marker.read_bytes() != VERSION
            or not stat.S_ISDIR(live.lstat().st_mode)):
        raise ValueError("Invalid media layout. Inspect the volume offline.")
    restore.check_mounts(live)
    return live


def initialize(root, *, migrate=False):
    guard.trusted_directory(root)
    if any(m != root and m.is_relative_to(root) for m in guard.mount_points()):
        raise ValueError("Nested mounts in media volume")
    if any(root.parent.glob(".media.restore-*")) or any(root.glob(".ravix-migrating-*")):
        raise ValueError("Inspect previous migration/restore evidence before proceeding")
    wrapper = root / WRAPPER
    if os.path.lexists(wrapper):
        return check_live(root)
    if any(root.iterdir()) and not migrate:
        raise ValueError("Legacy media found. Stop writers, snapshot volumes and run media_layout.py --migrate.")
    restore.validate_tree(root, exact=True)
    _, policy = restore.snapshot_policy(root)
    restore.check_permissions(root, root, True, policy)
    before = restore.tree_hash(root)
    work = Path(tempfile.mkdtemp(dir=root, prefix=".ravix-migrating-"))
    live = work / "media"
    # Preserve the old volume contents and keep the new tree private until verified.
    shutil.copytree(root, live, symlinks=True,
                    ignore=lambda path, names: {work.name} if Path(path) == root else set())
    restore.validate_tree(live, exact=True)
    restore.apply_policy(live, policy)
    if restore.tree_hash(live, flush=True) != before:
        raise ValueError("Media changed during migration. Keep the original and inspect the copy.")
    with (work / "layout").open("xb") as marker:
        os.fchmod(marker.fileno(), 0o644)
        marker.write(VERSION)
        marker.flush()
        os.fsync(marker.fileno())
    work.chmod(0o755)
    guard.sync_dir(work)
    restore.move_entry(work, wrapper)
    return check_live(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--migrate", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    state = guard.state_root()
    if state != Path("/backups") or guard.APP != Path("/app"):
        raise ValueError("Expected the Docker installation")
    with guard.interlock(state, exclusive=not args.check):
        guard.require_complete(state)
        if os.environ.get("MEDIA_DIR") != str(guard.LIVE) or Path("/app/media").resolve() != guard.LIVE:
            raise ValueError("The application media link and MEDIA_DIR must match the new image")
        if args.check:
            check_live(guard.VOLUME)
        else:
            print(initialize(guard.VOLUME, migrate=args.migrate))


if __name__ == "__main__":
    main()
