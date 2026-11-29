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


def stage_archive(archive, target, staged):
    seen = set()
    directories = []
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            path = PurePosixPath(member.name)
            if (not path.parts or path.parts[0] != target.name or ".." in path.parts
                    or path in seen or protected_name(path.relative_to(target.name))
                    or not (member.isdir() or member.isfile())
                    or (len(path.parts) == 1 and not member.isdir())):
                raise ValueError(f"Unsafe archive member: {member.name!r}")
            seen.add(path)
            output = staged.joinpath(*path.parts[1:])
            if member.isdir():
                output.mkdir(parents=True, exist_ok=True)
                directories.append((output, member.mode))
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, output.open("xb") as destination:
                    shutil.copyfileobj(source, destination)
                output.chmod(member.mode & 0o777)
    for directory, mode in reversed(directories):
        directory.chmod((mode & 0o777) | 0o700)
    if PurePosixPath(target.name) not in seen:
        raise ValueError(f"Missing root directory in {archive.name}")


@contextmanager
def restore_lock():
    # A single Linux abstract socket covers every database and destination on
    # this network namespace. There is no pathname or stale file to replace.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as lock:
        try:
            lock.bind("\0ravix-postgres-restore-v1")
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
        verified_dump = verified_files(dump, args.archives, scratch)
        plans = []
        for index, archive in enumerate(args.archives):
            kind = archive.name.removeprefix(dump.stem + ".").removesuffix(".tar.gz")
            env_name, default = ROOTS[kind]
            target = managed_target(os.environ["RAVIX_RESTORE_" + env_name], default, protected, args.exact)
            if any(target.is_relative_to(other) or other.is_relative_to(target) for other, _ in plans):
                raise ValueError(f"Overlapping managed roots: {target}")
            validate_tree(target, exact=args.exact)
            staged = scratch / str(index)
            staged.mkdir()
            stage_archive(scratch / archive.name, target, staged)
            if not args.exact and target.exists():
                for entry in staged.rglob("*"):
                    existing = target / entry.relative_to(staged)
                    if existing.exists() and existing.is_dir() != entry.is_dir():
                        raise ValueError(f"Archive conflicts with destination type: {existing}")
            plans.append((target, staged))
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
        if args.exact:
            for target, staged in plans:
                recovery = Path(mkdtemp(prefix=f".{target.name}.restore-", dir=target.parent))
                replacement = recovery / "next"
                shutil.copytree(staged, replacement)
                replacement.chmod(stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o755)
                replacements.append((target, recovery))
                print(f"Recovery directory for {target}: {recovery}", flush=True)

        subprocess.run(["pg_restore", "--clean", "--if-exists", "--no-owner", "--exit-on-error",
                        "--single-transaction", "--dbname", os.environ["PGDATABASE"], str(verified_dump)],
                       check=True, pass_fds=(lock_fd,))
        if args.exact:
            for target, recovery in replacements:
                if target.exists():
                    target.rename(recovery / "previous")
                (recovery / "next").rename(target)
        else:
            for target, staged in plans:
                shutil.copytree(staged, target, dirs_exist_ok=True)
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
