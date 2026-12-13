# Stage 17 VPS qualification

The targets below are qualification configurations. No minimum has been established by a complete VM test.

| Target | vCPU | RAM | Nominal disk | Fresh install web worker cap |
|---|---:|---:|---:|---:|
| ECONOMY | 1 | 2 GB | 20 GB | 1 |
| STANDARD | 2 | 4 GB | 40 GB | 3 |
| PROFESSIONAL | 4 | 8 GB | 80–100 GB | 7 |

The preflight applies a 95% filesystem size allowance for disk metadata and uses 1,900 / 3,800 / 7,800 MiB usable-memory thresholds. It reports the highest matching profile and requires 4 GiB available plus 50,000 free inodes at each probed location. These are installer guards, including room for packages and a Python environment. Size all real databases, WAL, archives, backups, logs, and rollback trees separately. The probe inspects configured installer paths and PostgreSQL's conventional location. It does not discover an external cluster or custom WAL paths.

Run `bash install.sh --check-only` before provisioning. Report the returned profile, CPU affinity / quotas, memory, filesystem state, OS and architecture. The probe requires the distribution system Python. Supported application interpreter candidates are Python 3.11–3.13 with the matching venv/ensurepip packages. Ubuntu 22.04 retains the existing confirmed deadsnakes path for Python 3.12. Confirm availability for the actual architecture before acceptance. Packages and wheels must install successfully with the existing lock and your platform-specific wheel set.

| OS candidate | x86_64 full VPS | ARM64 full VPS |
|---|---|---|
| Ubuntu 22.04 | Pending | Pending |
| Ubuntu 24.04 | Pending | Pending |
| Debian 12 | Pending | Pending |
| Debian 13 | Pending | Pending |
| Ubuntu 26.04, retained from prior installer | Pending Stage 17 qualification | Pending |

## Resource and security policy

- Gunicorn keeps CPU, memory and cgroup-based sizing. The profile only caps automatic worker selection. Explicit worker settings take precedence. Existing installations retain their settings.
- Fresh ECONOMY installations close Django database connections after requests. PostgreSQL remains the native VPS installer route. No external pooler is installed or assumed. Before deploying a pooler, validate transaction semantics and connection budgets under web, scheduler and updater concurrency.
- File-based shared cache and database throttle fallback retain their current semantics. Measure on-disk cache growth and request behavior before changing cache limits. Keep Nginx static and media delivery plus internal redirects intact.
- systemd schedules and updater queues retain their cadence and security controls. Verify concurrency under backup and publish load before adjusting timers. Keep existing journald/Nginx log rotation policies under operator control and measure their disk use.
- Backup retention and recovery protections are unchanged. Capacity planning should include previous/next trees and complete usable backups. Reducing retention to fit the target is not part of this stage.

## Required VM execution

For each of the eight primary OS/architecture pairs, run a clean install in each target tier, then reboot and check unit activation, health and timers. Confirm locked binary installs, migration and regular requests against PostgreSQL. Record RSS, CPU time, memory pressure and p95 latency during idle and representative read/write traffic while jobs run. Run scheduled jobs, verify private files and ACLs under separate service/deploy UIDs, and exercise backup, exact/overlay Restore, upgrade and automatic/manual rollback using synthetic fixtures. Test low bytes and inodes on disposable filesystems and confirm that the installer stops before making changes and recovery data remains available. Review installer package sources, TLS, Nginx routes, unit hardening and secret permissions. Independently validate the MariaDB suite and its shared-hosting path. Record every outcome per OS, architecture, tier, commit and DB engine. Mark a cell verified only after completing all checks.
