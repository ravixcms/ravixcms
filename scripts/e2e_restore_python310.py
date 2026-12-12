"""Check the shell restore entry point on Ubuntu 22.04 with pg_virtualenv."""
import hashlib
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent.parent


def run(*argv, env=None, capture_output=False):
    return subprocess.run(argv, env=env, check=True, text=True, capture_output=capture_output)


def verify_interrupted_lock(restore, dump, archive, env):
    # A subprocess holds the same inherited descriptor as pg_restore.
    child = "import os,sys; print('child ready', flush=True); input(); os.close(int(sys.argv[1])); print('released', flush=True)"
    holder_code = f"""
import subprocess, sys
from deploy.restore_backup import restore_lock
with restore_lock() as fd:
    child = subprocess.Popen([sys.executable, '-c', {child!r}, str(fd)], pass_fds=(fd,))
    child.wait()
"""
    with subprocess.Popen([sys.executable, "-c", holder_code], cwd=ROOT,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as holder:
        try:
            assert holder.stdout.readline().strip() == "child ready"
            holder.kill()
            holder.wait(timeout=10)
            blocked = subprocess.run([restore, str(dump), str(archive)], env=env,
                                     text=True, capture_output=True)
            assert blocked.returncode == 2 and "Another Ravix restore is active" in blocked.stderr
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait(timeout=10)
            try:
                holder.stdin.write("release\n")
                holder.stdin.flush()
                assert holder.stdout.readline().strip() == "released"
            finally:
                holder.stdin.close()
    # The child closed the descriptor, so normal exact restore can acquire the lock.
    run(restore, "--exact", "--dry-run", str(dump), str(archive), env=env)


def main():
    if sys.version_info[:2] != (3, 10) or sys.executable != "/usr/bin/python3":
        raise SystemExit("Use Ubuntu 22.04 system /usr/bin/python3 (Python 3.10).")
    if not os.environ.get("PG_CLUSTER_CONF_ROOT") or os.environ.get("PGHOST") != "localhost":
        raise SystemExit("Run under pg_virtualenv with a disposable PostgreSQL cluster.")
    print(f"System Python {sys.version.split()[0]}", flush=True)
    with TemporaryDirectory(prefix="ravix-ubuntu-restore-") as temp:
        root = Path(temp)
        backup = root / "backups"
        backup.mkdir()
        media = root / "media"
        media.mkdir()
        env = {**os.environ, "MEDIA_DIR": str(media),
               "RAVIX_ENV_FILE": str(root / "absent.env"), "RAVIX_RESTORE_YES": "1",
               "PATH": "/usr/bin:" + os.environ["PATH"]}
        env.pop("DATABASE_URL", None)
        dump = backup / "ravix-20260101-000000.dump"
        archive = dump.with_suffix(".media.tar.gz")
        manifest = dump.with_suffix(".sha256")
        run("psql", "-v", "ON_ERROR_STOP=1", "-c",
            "CREATE TABLE ravix_restore_probe (marker text); INSERT INTO ravix_restore_probe VALUES ('before');", env=env)
        run("pg_dump", "--format=custom", "--no-owner", "--file", str(dump), env=env)
        (media / "sample").write_text("before")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(media, arcname="media")
        manifest.write_text("".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in (dump, archive)
        ), encoding="ascii")

        restore = str(ROOT / "deploy" / "restore.sh")

        def mutate():
            run("psql", "-v", "ON_ERROR_STOP=1", "-c",
                "UPDATE ravix_restore_probe SET marker = 'after';", env=env)
            (media / "sample").write_text("after")
            (media / "extra").write_text("extra")

        def assert_state(marker, extra):
            actual = run("psql", "-Atc", "SELECT marker FROM ravix_restore_probe",
                         env=env, capture_output=True).stdout.strip()
            assert actual == marker, actual
            assert (media / "sample").read_text() == marker
            assert (media / "extra").exists() == extra

        def policy(path):
            info = path.stat()
            return (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode),
                    os.getxattr(path, "system.posix_acl_access"),
                    os.getxattr(path, "system.posix_acl_default"))

        def recoveries():
            return set(root.glob(".media.restore-*"))

        def restore_and_check_recovery(*options):
            before = recoveries()
            run(restore, *options, str(dump), str(archive), env=env)
            after = recoveries()
            assert before <= after, "Restore removed an earlier recovery directory"
            created = after - before
            assert len(created) == 1, created
            recovery, = created
            previous = recovery / "previous"
            assert (previous / "extra").read_text() == "extra"
            assert (previous / "sample").read_text() == "after"
            assert not (recovery / "next").exists(), "A successful restore must publish next"
            assert policy(previous) == expected_policy
            assert policy(media) == expected_policy

        # Give both modes the same real setgid and named ACL fixture.
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in (
            (1, 7, 0xFFFFFFFF), (2, 5, os.getuid()), (4, 5, 0xFFFFFFFF),
            (16, 5, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF)))
        os.setxattr(media, "system.posix_acl_access", acl)
        os.setxattr(media, "system.posix_acl_default", acl)
        media.chmod(0o2750)
        expected_policy = policy(media)
        assert expected_policy[2:] == (0o2750, acl, acl)

        old_recoveries = []
        for label in ("old-a", "old-b"):
            previous = root / f".media.restore-{label}" / "previous"
            previous.mkdir(parents=True)
            marker = previous / "extra"
            marker.write_text(label)
            old_recoveries.append((marker, label))

        mutate()
        verify_interrupted_lock(restore, dump, archive, env)
        run(restore, "--exact", "--dry-run", str(dump), str(archive), env=env)
        assert_state("after", True)
        restore_and_check_recovery()
        assert_state("before", True)
        mutate()
        restore_and_check_recovery("--exact")
        assert_state("before", False)
        for marker, label in old_recoveries:
            assert marker.read_text() == label

    print("PASS: dry-run, overlay, exact, PostgreSQL/media integrity, ACL, setgid, inherited lock and operation-specific previous trees.")


if __name__ == "__main__":
    main()
