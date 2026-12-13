"""Read-only qualification probe for the VPS installer (stdlib, Python 3.10+)."""

import argparse
import os
from pathlib import Path
import platform
import runpy
import shlex
import shutil
import sys

GIB = 1024 ** 3
TARGETS = (
    ("professional", 4, 7800, 80),
    ("standard", 2, 3800, 40),
    ("economy", 1, 1900, 20),
)
# VPS plans advertise disk in decimal GB. ext4 metadata may reduce usable size.
GB = 1000 ** 3
OS_TARGETS = {"ubuntu": {"22.04", "24.04", "26.04"}, "debian": {"12", "13"}}
ARCHITECTURES = {"x86_64", "aarch64"}
MIN_FREE_BYTES = 4 * GIB
MIN_FREE_INODES = 50_000


def os_release(path=Path("/etc/os-release")):
    # Parse the two fields we need without executing os-release.
    info = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, raw = line.partition("=")
        if sep and key in {"ID", "VERSION_ID"}:
            fields = shlex.split(raw)
            if len(fields) == 1:
                info[key] = fields[0]
    return info


def existing_path(path):
    path = path.resolve()
    while not path.exists():
        path = path.parent
    return path


def filesystem(path):
    stats = os.statvfs(existing_path(path))
    return stats.f_blocks * stats.f_frsize, stats.f_bavail * stats.f_frsize, stats.f_favail


def profile_for(cpus, memory_mib, storage_bytes):
    if memory_mib is None:
        raise ValueError("usable RAM could not be determined")
    for profile, target_cpu, target_ram, target_disk in TARGETS:
        if cpus >= target_cpu and memory_mib >= target_ram and storage_bytes >= target_disk * GB * 0.95:
            return profile
    raise ValueError("below the experimental ECONOMY target (1 CPU, ~2 GB RAM, 20 GB nominal disk)")


def qualify(info, machine, cpus, memory, paths, report):
    distro = info.get("ID")
    version = info.get("VERSION_ID")
    if version not in OS_TARGETS.get(distro, ()):
        raise ValueError(f"unlisted OS: {distro!r} {version!r}")
    if machine not in ARCHITECTURES:
        raise ValueError(f"unlisted CPU architecture: {machine!r}")
    for command in ("apt-get", "dpkg-query"):
        if shutil.which(command) is None:
            raise ValueError(f"required package manager command is missing: {command}")
    app_capacity = None
    for label, path in paths.items():
        total, available, inodes = filesystem(path)
        report(f"{label} {path}: {available / GIB:.2f} GiB available, {inodes} free inodes")
        if available < MIN_FREE_BYTES or inodes < MIN_FREE_INODES:
            raise ValueError(f"{label} needs at least 4 GiB free and 50,000 free inodes before installation")
        if label == "application":
            app_capacity = total
    return profile_for(cpus, memory, app_capacity)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--postgres", type=Path, default=Path("/var/lib/postgresql"))
    args = parser.parse_args()
    report = lambda message: print(message, file=sys.stderr)
    try:
        # Use the same affinity and cgroup probes as the service.
        gunicorn = runpy.run_path(str(Path(__file__).with_name("gunicorn.conf.py")))
        cpus, memory = gunicorn["cpu_count"](), gunicorn["memory_mb"]()
        info, machine = os_release(), platform.machine()
        report(f"VPS preflight: {info.get('ID')} {info.get('VERSION_ID')}; {machine}; {cpus} CPU; {memory} MiB RAM")
        profile = qualify(info, machine, cpus, memory, {
            "application": args.application,
            "backup": args.backup,
            "PostgreSQL default": args.postgres,
            "APT/cache and logs": Path("/var"),
            "temporary files": Path("/tmp"),
        }, report)
    except (OSError, ValueError) as exc:
        report(f"VPS preflight stopped: {exc}")
        return 1
    print(profile)
    return 0


if __name__ == "__main__":
    sys.exit(main())
