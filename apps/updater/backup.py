"""
پشتیبان‌گیری پیش از هر ارتقا: آرشیو فایل‌های مدیریت‌شده (tar.gz) + پشتیبان دیتابیس. پوشهٔ پشتیبان با مجوز ۰۷۰۰.
SQLite با API رسمی backup (سازگار با WAL)؛ PostgreSQL با pg_dump/pg_restore (رمز فقط از طریق متغیر محیطی PGPASSWORD، نه آرگومان).
فایل‌های ``.env``، media و دیتابیس هرگز داخل آرشیو فایل‌ها نیستند.
"""
from django.utils.translation import gettext
import errno
import hashlib
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.db import connection

from apps.core.managed_fs import directory, entry_info
from .errors import UpdateBlocked, UpdateError
from .logs import sanitize
from .package import CORE_ENTRIES


def backup_dir() -> Path:
    d = Path(settings.RAVIX_UPDATE_BACKUP_DIR).absolute()
    try:
        # Provision only the configured leaf; never create missing ancestors.
        with directory(d.parent, private=False) as parent:
            try:
                os.mkdir(d.name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        with directory(d) as fd:
            os.fchmod(fd, 0o700)
    except OSError as exc:
        raise UpdateError(gettext("Invalid managed backup or theme path.")) from exc
    return d


def managed_child(root: Path, name: str) -> Path:
    """Accept a single managed name and reject an existing symlink."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+\-]*", name):
        raise UpdateError(gettext("Invalid managed backup or theme path."))
    try:
        with directory(root) as fd:
            try:
                info = entry_info(fd, name)
            except FileNotFoundError:
                pass
            else:
                if stat.S_ISLNK(info.st_mode):
                    raise UpdateError(gettext("Invalid managed backup or theme path."))
    except OSError as exc:
        raise UpdateError(gettext("Invalid managed backup or theme path.")) from exc
    return root.absolute() / name


def _sha256_stream(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    with _open_backup_stream(path, None) as stream:
        return _sha256_stream(stream)


# ------------------------------------------------------------------ دیتابیس
class SqliteBackend:
    name = "sqlite"

    def __init__(self, db_path: str | None = None):
        self.path = db_path or connection.settings_dict["NAME"]

    def backup(self, dest: Path):
        if str(self.path) == ":memory:":
            raise UpdateError(gettext("Backing up an in-memory database is not possible."))
        src = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()

    def restore(self, src: Path, *, expected_sha256=None):
        target = Path(self.path)
        with _open_backup_stream(src, expected_sha256) as stream:
            connection.close()
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".restore-", delete=False) as stage:
                    tmp = Path(stage.name)
                    shutil.copyfileobj(stream, stage, length=1 << 20)
                for ext in ("-wal", "-shm"):
                    Path(str(target) + ext).unlink(missing_ok=True)
                os.replace(tmp, target)
                tmp = None
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)


class PostgresBackend:
    """Use the installed PostgreSQL clients and restore in one database transaction."""

    name = "postgres"

    def __init__(self):
        s = connection.settings_dict
        port = str(s.get("PORT") or 5432)
        # libpq accepts a comma-separated port per host, with empty entries using its default.
        if any(part and (not re.fullmatch(r"[0-9]{1,5}", part) or not 1 <= int(part) <= 65535)
               for part in port.split(",")):
            raise UpdateError(gettext("Invalid PostgreSQL port."))
        self.args = [f"--host={s.get('HOST') or 'localhost'}", f"--port={port}",
                     f"--username={s.get('USER') or ''}", f"--dbname={s['NAME']}"]
        self.env = {**os.environ, "PGPASSWORD": str(s.get("PASSWORD") or "")}

    def _run(self, tool, options, what, *, stdin=None, stdout=None):
        trusted_path = os.pathsep.join(entry for entry in os.get_exec_path() if os.path.isabs(entry))
        executable = shutil.which(tool, path=trusted_path)
        if executable is None:
            raise UpdateError((gettext("The %(cmd)s tool is not installed on the server; %(what)s was not possible.") % {"cmd": tool, "what": what}))
        r = subprocess.run([os.path.abspath(executable), *options, *self.args], env=self.env,
                           stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, text=True, timeout=3600)
        if r.returncode != 0:
            raise UpdateError((gettext("%(what)s failed: %(sanitize)s") % {"what": what, "sanitize": sanitize(r.stderr, 500)}))

    def backup(self, dest: Path):
        dest = self._backup_file(dest)
        with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            self._run("pg_dump", ["--format=custom"], gettext("Database backup"), stdout=stream)

    def restore(self, src: Path, *, expected_sha256=None):
        src = self._backup_file(src)
        with _open_backup_stream(src, expected_sha256) as stream:
            connection.close()
            self._run("pg_restore", ["--clean", "--if-exists", "--no-owner",
                                     "--exit-on-error", "--single-transaction"], gettext("Database restore"), stdin=stream)

    @staticmethod
    def _backup_file(path: Path) -> Path:
        base = backup_dir().resolve()
        directory = managed_child(base, path.parent.name)
        if directory != path.parent.absolute() or path.name != "db.dump":
            raise UpdateError(gettext("Invalid PostgreSQL backup path."))
        return managed_child(directory, path.name)


class MysqlBackend:
    """MySQL/MariaDB: ``mysqldump``/``mariadb-dump`` + ``mysql`` when the host has them (the password goes through MYSQL_PWD, never an argument);
    otherwise a portable JSON dump written by Django itself (gzip) that ``loaddata`` can read back. Both formats are recognised on restore."""

    name = "mysql"

    def __init__(self):
        s = connection.settings_dict
        self.name_db = str(s["NAME"])
        self.args = ["-h", str(s.get("HOST") or "localhost"), "-P", str(s.get("PORT") or 3306), "-u", str(s.get("USER") or "")]
        self.env = {**os.environ, "MYSQL_PWD": str(s.get("PASSWORD") or "")}

    @staticmethod
    def _tool(*names):
        for n in names:
            found = shutil.which(n)
            if found:
                return found
        return None

    def backup(self, dest: Path):
        tool = self._tool("mysqldump", "mariadb-dump")
        if tool:
            cmd = [tool, *self.args, "--single-transaction", "--quick", "--no-tablespaces", "--default-character-set=utf8mb4", f"--result-file={dest}", self.name_db]
            r = subprocess.run(cmd, env=self.env, capture_output=True, text=True, timeout=3600)
            if r.returncode == 0:
                return
        self._json_dump(dest)

    def _json_dump(self, dest: Path):
        import gzip
        import io

        from django.core.management import call_command

        buf = io.StringIO()
        call_command("dumpdata", "--natural-foreign", "--natural-primary", "-e", "contenttypes", "-e", "auth.permission", "-e", "sessions", stdout=buf)
        with gzip.open(dest, "wt", encoding="utf-8") as fh:
            fh.write(buf.getvalue())

    def restore(self, src: Path, *, expected_sha256=None):
        with _open_backup_stream(src, expected_sha256) as stream:
            connection.close()
            magic = stream.read(2)
            stream.seek(0)
            if magic == b"\x1f\x8b":
                import gzip

                from django.core.management import call_command

                with tempfile.TemporaryDirectory() as work:
                    fixture = Path(work) / "backup.json"
                    with gzip.GzipFile(fileobj=stream, mode="rb") as zin, fixture.open("xb") as out:
                        shutil.copyfileobj(zin, out, length=1 << 20)
                    call_command("flush", interactive=False, verbosity=0)
                    call_command("loaddata", str(fixture), verbosity=0)
                return
            tool = self._tool("mysql", "mariadb")
            if not tool:
                raise UpdateError(gettext("The mysql client tool is not installed on the server; the restore was not possible."))
            r = subprocess.run([tool, *self.args, "--default-character-set=utf8mb4", self.name_db], env=self.env,
                               stdin=stream, capture_output=True, timeout=3600)
        if r.returncode != 0:
            raise UpdateError((gettext("Database restore failed: %(sanitize)s") % {"sanitize": sanitize(r.stderr.decode("utf-8", "replace"), 500)}))


def default_db_backend():
    vendor = connection.vendor
    if vendor == "sqlite":
        return SqliteBackend()
    if vendor == "postgresql":
        return PostgresBackend()
    if vendor == "mysql":
        return MysqlBackend()
    raise UpdateError((gettext("Automatic backup is not supported for the “%(vendor)s” database.") % {"vendor": vendor}))


# ------------------------------------------------------------------ فایل‌ها
def _managed_paths(root: Path, extra: tuple = ()):
    for entry in (*CORE_ENTRIES, *extra):
        p = root / entry
        if p.exists():
            yield entry, p


def _tar_filter(info: tarfile.TarInfo):
    name = info.name
    if "__pycache__" in name or name.endswith((".pyc", ".pyo")):
        return None
    return info


def make_files_archive(root: Path, dest: Path, extra: tuple = ()):
    with tarfile.open(dest, "w:gz") as tar:
        for entry, p in _managed_paths(root, extra):
            tar.add(p, arcname=entry, filter=_tar_filter)
    if os.name == "posix":
        os.chmod(dest, 0o600)


@contextmanager
def _open_backup_stream(path: Path, expected_sha256):
    invalid = gettext("The backup is corrupted or incomplete (%(info)s); automatic restore will not be performed.") % {"info": path.name}
    try:
        with directory(path.parent) as parent:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            stream = os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb")
    except OSError as exc:
        raise UpdateError(invalid) from exc
    with stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or opened.st_uid != os.geteuid() or opened.st_mode & 0o022):
            raise UpdateError(invalid)
        if expected_sha256 is None:
            yield stream
            return
        # The source descriptor does not prevent concurrent writes to the
        # same inode. Only verify and consume the private copy.
        with tempfile.TemporaryFile(mode="w+b") as snapshot:
            remaining = opened.st_size
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                if not chunk:
                    raise UpdateError(invalid)
                snapshot.write(chunk)
                remaining -= len(chunk)
            snapshot.flush()
            snapshot.seek(0)
            if _sha256_stream(snapshot) != expected_sha256:
                raise UpdateError(invalid)
            snapshot.seek(0)
            yield snapshot


def extract_archive(archive: Path, dest: Path, *, expected_sha256=None) -> Path:
    """آرشیو پشتیبان را (پس از بررسی ناامنی) در پوشهٔ موقت ``dest`` باز می‌کند؛ جایگزینی فایل‌های سایت جداگانه و با swap انجام می‌شود."""
    base = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with _open_backup_stream(archive, expected_sha256) as stream, tarfile.open(fileobj=stream, mode="r:gz") as tar:
        for m in tar.getmembers():
            tgt = (base / m.name).resolve()
            if not (tgt == base or base in tgt.parents) or not (m.isfile() or m.isdir()):
                raise UpdateError(gettext("The backup archive is unsafe; the restore was not performed."))
        tar.extractall(dest)  # noqa: S202  # nosec B202
    return base


def make_dir_archive(src: Path, dest: Path):
    """آرشیو یک پوشه (مثلاً یک قالب) با نام پوشه به‌عنوان ریشه."""
    with tarfile.open(dest, "w:gz") as tar:
        tar.add(src, arcname=src.name, filter=_tar_filter)
    if os.name == "posix":
        os.chmod(dest, 0o600)


def create_dir_backup(label: str, src: Path) -> dict:
    """پشتیبان فقط-فایل از یک پوشه (برای قالب‌ها که مهاجرت دیتابیس ندارند)."""
    base = backup_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = managed_child(base, f"{stamp}-{label}")
    n = 1
    while d.exists():
        n += 1
        d = managed_child(base, f"{stamp}-{label}-{n}")
    d.mkdir(mode=0o700)
    arch = d / "files.tar.gz"
    make_dir_archive(src, arch)
    return {"dir": d.name, "files_archive": arch.name, "files_sha256": sha256_file(arch), "backend": "none"}


def _db_size(backend) -> int:
    """Rough size of the database (0 when it cannot be told): for the free-space check before a backup."""
    try:
        if backend.name == "sqlite":
            return Path(connection.settings_dict["NAME"]).stat().st_size
        with connection.cursor() as cur:
            if connection.vendor == "postgresql":
                cur.execute("select pg_database_size(current_database())")
            elif connection.vendor == "mysql":
                cur.execute("select coalesce(sum(data_length + index_length), 0) from information_schema.tables where table_schema = database()")
            else:
                return 0
            return int(cur.fetchone()[0])
    except Exception:  # noqa: BLE001 - an estimate must never stop an update
        return 0


def ensure_space(root: Path, backend, extra: tuple = ()) -> None:
    """Stops before anything is written when the backup folder cannot hold the backup (files + database, uncompressed as an upper bound)."""
    from django.template.defaultfilters import filesizeformat

    base = backup_dir()
    need = _db_size(backend) + sum(f.stat().st_size for _entry, p in _managed_paths(root, extra) for f in ([p] if p.is_file() else p.rglob("*")) if f.is_file()) + 16 * 1024 * 1024
    free = shutil.disk_usage(base).free
    if free < need:
        raise UpdateBlocked(gettext("Not enough free disk space for the backup in %(dir)s: about %(need)s are needed and %(free)s are free. Free some space (for example delete old backups in that folder) and try again. Nothing was changed.")
                            % {"dir": str(base), "need": filesizeformat(need), "free": filesizeformat(free)})


def create_backup(label: str, root: Path, db_backend=None, extra: tuple = ()) -> dict:
    """پشتیبان کامل می‌سازد و ``{dir, db_file, db_sha256, files_archive, files_sha256, backend}`` برمی‌گرداند."""
    backend = db_backend or default_db_backend()
    ensure_space(root, backend, extra)
    base = backup_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = managed_child(base, f"{stamp}-{label}")
    n = 1
    while d.exists():
        n += 1
        d = managed_child(base, f"{stamp}-{label}-{n}")
    d.mkdir(mode=0o700)
    db_file = d / ("db.sqlite3" if backend.name == "sqlite" else "db.dump")
    arch = d / "files.tar.gz"
    try:
        backend.backup(db_file)
        if not db_file.is_file() or db_file.stat().st_size == 0:
            raise UpdateError(gettext("The database backup file was not created."))
        make_files_archive(root, arch, extra)
    except OSError as exc:
        shutil.rmtree(d, ignore_errors=True)  # never leave a half-written backup that fills the disk
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            from django.template.defaultfilters import filesizeformat

            raise UpdateError(gettext("The disk became full while the backup was being written (%(free)s free in %(dir)s). Nothing was changed; free some space and try again.")
                              % {"free": filesizeformat(shutil.disk_usage(base).free), "dir": str(base)}) from exc
        raise
    except UpdateError:
        shutil.rmtree(d, ignore_errors=True)
        raise
    for f in (db_file,):
        if os.name == "posix":
            os.chmod(f, 0o600)
    return {"dir": d.name, "db_file": db_file.name, "db_sha256": sha256_file(db_file), "files_archive": arch.name, "files_sha256": sha256_file(arch),
            "backend": backend.name}


def verify_backup(info: dict) -> Path:
    d = managed_child(backup_dir(), info.get("dir"))
    fields = [("files_archive", "files_sha256")]
    if info.get("backend") != "none" or "db_file" in info:
        fields.append(("db_file", "db_sha256"))
    for key, sha in fields:
        f = managed_child(d, info.get(key))
        with _open_backup_stream(f, None) as stream:
            actual = _sha256_stream(stream)
        if actual != info.get(sha):
            raise UpdateError((gettext("The backup is corrupted or incomplete (%(info)s); automatic restore will not be performed.") % {"info": info[key]}))
    return d


def prune(keep: int):
    base = backup_dir()
    dirs = sorted((p for p in base.iterdir() if not p.is_symlink() and p.is_dir()), key=lambda p: p.name)
    for old in dirs[: max(len(dirs) - max(keep, 1), 0)]:
        shutil.rmtree(old, ignore_errors=True)
