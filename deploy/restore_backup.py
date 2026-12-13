"""Validate and restore PostgreSQL backup sets produced by deploy/backup.sh."""

import argparse
from contextlib import contextmanager, nullcontext
import errno
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, mkdtemp


RESTORE_LOCK_ADDRESS = "\0ravix-postgres-restore-v1"

ROOTS = {
    "media": ("MEDIA", "media"),
    "shop_private": ("PRIVATE", "shop_private"),
    "plugin_data": ("PLUGIN_DATA", "plugin_data"),
    "plugins_installed": ("PLUGINS", "plugins_installed"),
    "themes_installed": ("THEMES", "themes_installed"),
    "plugin_backups": ("PLUGIN_BACKUPS", "plugin_backups"),
    "registry": ("REGISTRY", "registry_packages"),
}
PROTECTED_ENV = ("RAVIX_RESTORE_ENV_FILE", "RAVIX_SECRET_KEY_FILE",
                 "RAVIX_REGISTRY_SIGNING_KEY_FILE")
PROTECTED_NAMES = {".env", "ravix.env", "ravin.env", ".ssh", ".git", "secrets"}


def protected_name(path):
    return any(part in PROTECTED_NAMES or part.startswith(".env.")
               or Path(part).suffix.lower() in {".key", ".pem", ".p12", ".seed"}
               for part in path.parts)


def managed_target(raw, expected, protected, exact):
    original = Path(raw).absolute()
    target = original.resolve()
    if original != target:
        raise ValueError(f"Symlink or noncanonical managed path: {original}")
    code = Path(__file__).resolve().parent.parent
    code_dirs = ("apps", "config", "deploy", "docker", "docs", "locale",
                 "plugins", "scripts", "static", "templates", "themes")
    if (code.is_relative_to(target) or any(target.is_relative_to(code / name) for name in code_dirs)
            or protected_name(target) or target == Path.home() or len(target.parts) < 3
            or any(target.is_relative_to(Path(p)) for p in ("/etc", "/proc", "/sys", "/dev"))
            or any(p.is_relative_to(target) or target.is_relative_to(p) for p in protected)):
        raise ValueError(f"Protected restore target: {target}")
    if target.exists() and (not target.is_dir() or target.is_mount()):
        raise ValueError(f"Managed root is not a replaceable directory: {target}")
    if exact and (target.name != expected or not target.parent.is_dir()):
        raise ValueError(f"Exact restore requires an existing parent and a {expected!r} directory: {target}")
    return target


def verified_files(dump, archives, scratch):
    if dump.suffix != ".dump" or not re.fullmatch(r"ravi[nx]-\d{8}-\d{6}", dump.stem):
        raise ValueError("Expected the original timestamped backup dump name.")
    expected = {dump.name, *(f"{dump.stem}.{kind}.tar.gz" for kind in ROOTS)}
    manifest = {}
    for line in dump.with_suffix(".sha256").read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *]([A-Za-z0-9_.-]+)", line)
        if not match or match[2] not in expected or match[2] in manifest:
            raise ValueError("Invalid backup manifest entry.")
        manifest[match[2]] = match[1].lower()
    selected = [p.name for p in (dump, *archives)]
    siblings = all(p.absolute().parent == dump.absolute().parent for p in archives)
    if not siblings or len(selected) != len(set(selected)) or not set(selected) <= manifest.keys():
        raise ValueError("Selected artifacts must be distinct files covered by the adjacent backup manifest.")
    for name, digest in manifest.items():
        source = dump.parent / name
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Backup artifact is not a regular file: {name}")
        if name in selected:
            copy = scratch / name
            shutil.copyfile(source, copy)
            source = copy
        with source.open("rb") as stream:
            checksum = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                checksum.update(chunk)
            if checksum.hexdigest() != digest:
                raise ValueError(f"هش پشتیبان نمی‌خواند: {name}")
    return scratch / dump.name


def validate_tree(root, *, exact):
    if not root.exists():
        return
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            entry = Path(current) / name
            metadata = entry.lstat()
            mode = metadata.st_mode
            if (not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)) or entry.is_mount()
                    or (stat.S_ISREG(mode) and metadata.st_nlink > 1)
                    or (exact and protected_name(entry.relative_to(root)))):
                raise ValueError(f"Unsafe entry in the destination: {entry}")

            # A trusted destination must not confer file privilege on
            # replacement bytes. Directory setgid remains supported.
            if stat.S_ISREG(mode) and (mode & (stat.S_ISUID | stat.S_ISGID)
                                        or "security.capability" in os.listxattr(entry, follow_symlinks=False)):
                raise ValueError(f"Privileged file in the destination: {entry}")

def archive_members(tar, target):
    seen = set()
    for member in tar:
        path = PurePosixPath(member.name)
        if (not path.parts or path.parts[0] != target.name or ".." in path.parts
                or path in seen or protected_name(path.relative_to(target.name))
                or not (member.isdir() or member.isfile())
                or (len(path.parts) == 1 and not member.isdir())):
            raise ValueError(f"Unsafe archive member: {member.name!r}")
        seen.add(path)
        yield member, path
    if PurePosixPath(target.name) not in seen:
        raise ValueError(f"Missing root directory in {tar.name}")


def stage_archive(archive, target, staged):
    with tarfile.open(archive, "r:gz") as tar:
        for member, path in archive_members(tar, target):
            output = staged.joinpath(*path.parts[1:])
            if member.isdir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, output.open("xb") as destination:
                    shutil.copyfileobj(source, destination)


ACL_ACCESS = "system.posix_acl_access"
ACL_DEFAULT = "system.posix_acl_default"


@contextmanager
def open_entry(path, *, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        mode = os.fstat(fd).st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError(f"Unsafe restore entry: {path}")
        yield fd
    finally:
        os.close(fd)


def read_acl(fd, name):
    try:
        return os.getxattr(fd, name)
    except OSError as exc:
        if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
            raise
        return None


def write_acl(fd, name, value):
    if read_acl(fd, name) == value:
        return
    if value is None:
        os.removexattr(fd, name)
    else:
        os.setxattr(fd, name, value)


def metadata(fd):
    entry = os.fstat(fd)
    return (entry.st_uid, entry.st_gid, stat.S_IMODE(entry.st_mode),
            read_acl(fd, ACL_ACCESS), read_acl(fd, ACL_DEFAULT))


def snapshot_policy(target):
    # The pre-created destination is the trusted source of permissions.
    # An absent root has no trustworthy owner or access policy to infer.
    policy = {}

    def visit(fd, relative):
        entry = os.fstat(fd)
        policy[relative] = metadata(fd)
        if stat.S_ISDIR(entry.st_mode):
            # Unlike a glob or default os.walk, unreadable directories raise
            # here, so policy for existing entries cannot silently disappear.
            with os.scandir(fd) as children:
                for child in children:
                    with open_entry(child.name, dir_fd=fd) as child_fd:
                        visit(child_fd, relative / child.name)

    with open_entry(target) as fd:
        root = os.fstat(fd)
        if not stat.S_ISDIR(root.st_mode):
            raise ValueError(f"Invalid restore root: {target}")
        visit(fd, Path("."))
    return root, policy


def apply_policy(tree, saved):
    expected = {}

    def visit(path):
        relative = path.relative_to(tree)
        with open_entry(path) as fd:
            info = os.fstat(fd)
            is_dir = stat.S_ISDIR(info.st_mode)
            old = saved.get(relative)
            if old is not None:
                uid, gid, mode, access, default = old
            else:
                uid, gid, parent_mode, _, default = expected[relative.parent]
                # New entries inherit the trusted parent policy, never archive
                # ownership, special bits, executable-file modes, or ACLs.
                mode = parent_mode & (0o2777 if is_dir else 0o666)
                access = default
                if not is_dir:
                    default = None
            if (info.st_uid, info.st_gid) != (uid, gid):
                os.fchown(fd, uid, gid)
            write_acl(fd, ACL_ACCESS, access)
            if old is None and access is not None:
                # The default ACL's mask is an upper bound. chmod must not
                # expand it to the live parent's access mask.
                mode &= stat.S_IMODE(os.fstat(fd).st_mode) | stat.S_ISGID
            if is_dir:
                write_acl(fd, ACL_DEFAULT, default)
            os.fchmod(fd, mode)
            actual = metadata(fd)
            if (actual[:3] != (uid, gid, mode) or actual[4] != default
                    or (old is not None and actual != old)
                    or (old is None and access is not None and actual[3] is None)):
                raise ValueError(f"Could not apply restore permissions: {path}")
            expected[relative] = actual
        if is_dir:
            for child in path.iterdir():
                visit(child)

    visit(tree)
    return expected


def verify_policy(target, expected):
    _, current = snapshot_policy(target)
    if current != expected:
        raise ValueError(f"Restored ownership or permissions do not match: {target}")


def tree_allocation(path, block):
    return sum(allocation(block, entry.stat().st_size) if entry.is_file() else block
               for entry in path.rglob("*")) + block


def filesystem(path):
    probe = path
    while not probe.exists():
        probe = probe.parent
    info = os.statvfs(probe)
    block = info.f_frsize or info.f_bsize
    return probe.stat().st_dev, block, block * info.f_bavail


def allocation(block, size):
    return ((size + block - 1) // block + 1) * block


def archive_allocation(archive, target, block):
    directories = set()
    total = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member, path in archive_members(tar, target):
            directories.update(path.parents)
            if member.isdir():
                directories.add(path)
            else:
                total += allocation(block, member.size)
    return total + len(directories) * block


def check_capacity(requirements):
    totals = {}
    for path, device, available, needed in requirements:
        previous, free, _ = totals.get(device, (0, available, path))
        totals[device] = (previous + needed, min(free, available), path)
    for needed, available, path in totals.values():
        if needed > available:
            raise ValueError(f"Insufficient estimated restore space near {path}: "
                             f"need {needed} bytes, {available} available.")


@contextmanager
def restore_lock():
    # A single Linux abstract socket covers every database and destination on
    # this network namespace. There is no pathname or stale file to replace.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as lock:
        try:
            lock.bind(RESTORE_LOCK_ADDRESS)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise ValueError("Another Ravix restore is active in this network namespace.") from exc
            raise
        yield lock.fileno()


def restore(args):
    with (nullcontext() if args.dry_run else restore_lock()) as lock_fd:
        restore_locked(args, lock_fd)


def restore_locked(args, lock_fd):
    dump = args.dump.absolute()
    protected = [Path(os.environ[name]).resolve() for name in PROTECTED_ENV if os.environ.get(name)]
    protected.append(dump.parent.resolve())
    with TemporaryDirectory(prefix="ravix-restore-") as tmp:
        scratch = Path(tmp)
        scratch_device, scratch_block, scratch_free = filesystem(scratch)
        # Check before copying compressed inputs. Verify the private copies before
        # inspecting or extracting their stated expansion.
        copy_bytes = sum(allocation(scratch_block, p.stat().st_size) for p in (dump, *args.archives))
        check_capacity([(scratch, scratch_device, scratch_free, copy_bytes)])
        verified_dump = verified_files(dump, args.archives, scratch)
        scratch_device, scratch_block, scratch_free = filesystem(scratch)
        requirements = []
        plans = []
        for index, archive in enumerate(args.archives):
            kind = archive.name.removeprefix(dump.stem + ".").removesuffix(".tar.gz")
            env_name, default = ROOTS[kind]
            target = managed_target(os.environ["RAVIX_RESTORE_" + env_name], default, protected, args.exact)
            if any(target.is_relative_to(other) or other.is_relative_to(target) for other, *_ in plans):
                raise ValueError(f"Overlapping managed roots: {target}")
            validate_tree(target, exact=args.exact)
            staged = scratch / str(index)
            source = scratch / archive.name
            scratch_bytes = archive_allocation(source, target, scratch_block)
            requirements.append((scratch, scratch_device, scratch_free, scratch_bytes))
            if not target.is_dir():
                raise ValueError(f"Restore requires a pre-created destination with trusted ownership and ACL: {target}")
            identity, policy = snapshot_policy(target)
            device, block, free = filesystem(target.parent)
            replacement_bytes = (scratch_bytes if block == scratch_block
                                 else archive_allocation(source, target, block))
            # Overlay preserves untouched entries in the replacement, so its
            # estimate includes a second tree. The existing tree becomes previous.
            if not args.exact:
                replacement_bytes += tree_allocation(target, block)
            requirements.append((target.parent, device, free, replacement_bytes))
            plans.append((target, staged, source, identity, policy))

        check_capacity(requirements)
        for target, staged, source, _, _ in plans:
            staged.mkdir()
            stage_archive(source, target, staged)
            for entry in staged.rglob("*"):
                existing = target / entry.relative_to(staged)
                if existing.exists() and existing.is_dir() != entry.is_dir():
                    raise ValueError(f"Archive conflicts with destination type: {existing}")
            print(f"{'Replace' if args.exact else 'Overlay'} {target}", flush=True)
        subprocess.run(["pg_restore", "--list", str(verified_dump)], stdout=subprocess.DEVNULL, check=True)
        if args.dry_run:
            print("Preview complete. Database and live files are unchanged.")
            return
        if not os.environ.get("PGDATABASE"):
            raise ValueError("A PostgreSQL DATABASE_URL is required.")
        if os.environ.get("RAVIX_RESTORE_YES") != "1" and input("Restore the database and files? (yes/no) ") != "yes":
            raise ValueError("Restore cancelled.")

        replacements = []
        for target, staged, _, identity, policy in plans:
            recovery = Path(mkdtemp(prefix=f".{target.name}.restore-", dir=target.parent))
            replacement = recovery / "next"
            print(f"Recovery directory for {target}: {recovery}", flush=True)
            if not args.exact:
                shutil.copytree(target, replacement, symlinks=True)
                validate_tree(replacement, exact=False)
            shutil.copytree(staged, replacement, symlinks=True, dirs_exist_ok=not args.exact)
            expected = apply_policy(replacement, policy)
            verify_policy(replacement, expected)
            replacements.append((target, recovery, identity, expected))

        for target, _, identity, _ in replacements:
            if not os.path.samestat(identity, target.lstat()):
                raise ValueError(f"Restore destination changed during preparation: {target}")

        subprocess.run(["pg_restore", "--clean", "--if-exists", "--no-owner", "--exit-on-error",
                        "--single-transaction", "--dbname", os.environ["PGDATABASE"], str(verified_dump)],
                       check=True, pass_fds=(lock_fd,))
        for target, recovery, identity, expected in replacements:
            if not os.path.samestat(identity, target.lstat()):
                raise ValueError(f"Restore destination changed before publication: {target}")
            replacement = recovery / "next"
            prepared = replacement.lstat()
            target.rename(recovery / "previous")
            replacement.rename(target)
            try:
                if not os.path.samestat(prepared, target.lstat()):
                    raise ValueError(f"Unexpected restored directory: {target}")
                verify_policy(target, expected)
            except (OSError, ValueError):
                if os.path.samestat(prepared, target.lstat()):
                    target.rename(replacement)
                raise
        print("Restore complete. Verify database and files before restarting services.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exact", action="store_true", help="replace selected trees and retain their prior copies")
    parser.add_argument("--dry-run", action="store_true", help="validate without writing the database or live trees")
    parser.add_argument("dump", type=Path)
    parser.add_argument("archives", type=Path, nargs="*")
    try:
        restore(parser.parse_args(argv))
    except (OSError, ValueError, EOFError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        print(f"Restore stopped: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
