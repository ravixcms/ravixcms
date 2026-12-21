#!/usr/bin/env bash
# Installs Ravix on qualified Ubuntu and Debian VPS candidates: Python, PostgreSQL, a system user, Gunicorn + systemd, Nginx and Let's Encrypt (certbot).
#
#   sudo ./install.sh                                   # interactive; asks before every change
#   sudo ./install.sh --domain example.com --email me@example.com --yes   # non-interactive
#   sudo ./install.sh --dry-run                         # only shows what it would do
#
# Idempotent: every step checks the state first and is skipped when done; running it again is safe.
# Secrets (database password, Django key, install token) are written only to /etc/ravix/ravix.env (mode 640) and never overwritten.
# Every message the operator sees is English here and is translated through t() from deploy/install.<lang>.tsv; the language is
# chosen with RAVIX_CLI_LANG=fa (or --lang fa), the same variable as the Python CLI. Guide: docs/installer.md
set -Eeuo pipefail
IFS=$'\n\t'

# ----------------------------------------------------------------- defaults and options
APP_USER=ravix
DEPLOY_USER=ravix-deploy   # the separate user that applies updates: it owns the code, the web user only reads it
BASE=/srv/ravix
APP_DIR=$BASE/app
VENV=$BASE/venv   # a symlink to venv-<version> (the layout that lets an update switch the Python environment atomically)
JOBS_DIR=$BASE/jobs   # queue/ wakes the update executor; restart-request asks root's restart unit
ENV_DIR=/etc/ravix
ENV_FILE=$ENV_DIR/ravix.env
BACKUP_DIR=/var/backups/ravix
DB_NAME=ravix
DB_USER=ravix
LOG_FILE=/var/log/ravix-install.log
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERE="$SRC"   # where deploy/ (units and message catalogs) lives; --source only changes where the code is copied from

DOMAIN=""
UPDATES_DIR=""   # --serve-updates DIR: this site publishes the official update files (nginx serves them at /updates/v1/)
LE_EMAIL=""
WWW=1
ASSUME_YES=0
DRY_RUN=0
CHECK_ONLY=0
SSL=1
NGINX=1
SYSTEMD=auto
CHANGES=0

# ----------------------------------------------------------------- language of the messages (RAVIX_CLI_LANG / --lang)
declare -A I18N=()
LANG_CODE="${RAVIX_CLI_LANG:-}"
for ((i = 1; i < $#; i++)); do [ "${!i}" = "--lang" ] && { j=$((i + 1)); LANG_CODE="${!j}"; }; done
LANG_CODE="${LANG_CODE//-/_}"
load_messages() {  # deploy/install.<lang>.tsv (msgid<TAB>translation); a language without a file simply stays English
  local code f k v
  for code in "$LANG_CODE" "${LANG_CODE%%_*}"; do
    if [ -z "$code" ] || [ "$code" = en ]; then continue; fi
    f="$HERE/deploy/install.$code.tsv"
    [ -f "$f" ] || continue
    while IFS=$'\t' read -r k v || [ -n "$k" ]; do [ -n "$k" ] && I18N["$k"]="$v"; done < "$f"
    return 0
  done
}
t() {  # t "English message with %s" args... → the message in the operator's language (printf-style, no trailing newline)
  local m="$1"; shift
  [ -n "${I18N[$m]+x}" ] && m="${I18N[$m]}"
  # shellcheck disable=SC2059
  printf -- "$m" "$@"
}


usage() {
  t "Usage: sudo ./install.sh [options]"; echo
  t "  --domain D       the site's domain (without http://)"; echo
  t "  --email E        email for Let's Encrypt (expiry notices)"; echo
  t "  --no-www         do not add www.D to nginx / the certificate"; echo
  t "  --no-ssl         no certbot (only when TLS ends elsewhere: Cloudflare, a load balancer)"; echo
  t "  --no-nginx       do not touch nginx (you build the proxy yourself)"; echo
  t "  --no-systemd     do not create systemd services/timers (e.g. in a container)"; echo
  t "  --source DIR     path of the code (default: the folder of this script)"; echo
  t "  --serve-updates DIR  publisher's site only: nginx serves the signed update files in DIR at /updates/v1/"; echo
  t "  --lang CODE      language of these messages (same as RAVIX_CLI_LANG; 'fa' ships with Ravix)"; echo
  t "  -y, --yes        answer “yes” to every question (non-interactive)"; echo
  t "  --check-only     report VPS eligibility without changing anything"; echo
  t "  -n, --dry-run    change nothing; only print"; echo
  t "  -h, --help"; echo
}

load_messages

while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:?}"; shift 2;;
    --email) LE_EMAIL="${2:?}"; shift 2;;
    --no-www) WWW=0; shift;;
    --no-ssl) SSL=0; shift;;
    --no-nginx) NGINX=0; SSL=0; shift;;
    --no-systemd) SYSTEMD=no; shift;;
    --source) SRC="$(cd "${2:?}" && pwd)"; shift 2;;
    --serve-updates) UPDATES_DIR="${2:?}"; UPDATES_DIR="${UPDATES_DIR%/}"; [ -n "$UPDATES_DIR" ] || exit 2; shift 2;;
    --lang) shift 2;;
    -y|--yes) ASSUME_YES=1; shift;;
    --check-only) CHECK_ONLY=1; shift;;
    -n|--dry-run) DRY_RUN=1; shift;;
    -h|--help) usage; exit 0;;
    *) t "Unknown option: %s" "$1" >&2; echo >&2; usage >&2; exit 2;;
  esac
done

# ----------------------------------------------------------------- helpers (every message goes through t())
if [ -t 1 ]; then B=$'\033[1m'; G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; N=$'\033[0m'; else B=""; G=""; Y=""; R=""; N=""; fi
step() { printf '\n%s== %s%s\n' "$B" "$(t "$@")" "$N"; }
ok()   { printf '  %s✔%s %s\n' "$G" "$N" "$(t "$@")"; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$(t "$@")" >&2; }
die()  { printf '%s✘ %s%s\n' "$R" "$(t "$@")" "$N" >&2; exit 1; }
trap 'die "Unexpected error at line %s (command: %s). Log: %s" "$LINENO" "$BASH_COMMAND" "$LOG_FILE"' ERR

run() {  # run a changing command; in dry-run only print it
  if [ "$DRY_RUN" = 1 ]; then (IFS=' '; printf '  [dry-run] %s\n' "$*"); return 0; fi
  CHANGES=$((CHANGES + 1)); "$@"
}

confirm() {  # confirm "question" args... → 0 = yes
  local q; q="$(t "$@")"
  if [ "$ASSUME_YES" = 1 ] || [ "$DRY_RUN" = 1 ]; then printf '  ? %s  [%s]\n' "$q" "$(t "yes")"; return 0; fi
  [ -t 0 ] || die "Input is not interactive; run with --yes or from a terminal."
  local a; read -r -p "  ? $q [y/N] " a; [[ "$a" =~ ^([yY]|yes|بله)$ ]]
}

ask() {  # ask VAR "question" [default]
  local __var="$1" __q __def="${3:-}" __a=""
  __q="$(t "$2")"
  if [ -n "${!__var}" ]; then return 0; fi
  if [ "$ASSUME_YES" = 1 ] || [ ! -t 0 ]; then printf -v "$__var" '%s' "$__def"; return 0; fi
  read -r -p "  ? $__q${__def:+ [$__def]} " __a; printf -v "$__var" '%s' "${__a:-$__def}"
}

rand_hex() { openssl rand -hex "$1"; }
as_app() { runuser -u "$APP_USER" -- "$@"; }
as_deploy() { runuser -u "$DEPLOY_USER" -- "$@"; }
# The settings file is read literally (deploy/_envfile.sh), never run as shell code: a value like  DEFAULT_FROM_EMAIL=Ravix <a@b.c>  must not break the install.
# shellcheck source=deploy/_envfile.sh
. "$HERE/deploy/_envfile.sh"
envsh() {  # run a command as the service user with the variables of ravix.env
  runuser -u "$APP_USER" -- bash -c "$(declare -f rav_load_env)"'; rav_load_env "$1"; shift; cd '"$APP_DIR"'; exec "$@"' _ "$ENV_FILE" "$@"
}
envsh_deploy() {  # like envsh, but as the deploy user (the code, the virtualenvs and staticfiles are its)
  runuser -u "$DEPLOY_USER" -- bash -c "$(declare -f rav_load_env)"'; rav_load_env "$1"; shift; cd '"$APP_DIR"'; exec "$@"' _ "$ENV_FILE" "$@"
}
env_get() { if [ -r "$ENV_FILE" ]; then grep -E "^$1=" "$ENV_FILE" | head -1 | cut -d= -f2- || true; fi; return 0; }
env_quote() {  # a value that is safe in a settings file: plain when it only has harmless characters, otherwise in double quotes (same rule as apps/core/hosting.py)
  if [[ "$1" =~ ^[A-Za-z0-9_@%+=:,./-]*$ ]]; then printf '%s' "$1"; else local v="${1//\\/\\\\}"; v="${v//\"/\\\"}"; printf '"%s"' "$v"; fi
}
env_unquoted() {  # env_unquoted FILE → "LINE KEY" for every value that has spaces or shell characters (< > & ; $ ...) and no quotes (the value itself is never printed)
  awk '/^[ \t]*#/ { next } /^[A-Za-z_][A-Za-z0-9_]*[ ]*=/ { i = index($0, "="); k = substr($0, 1, i - 1); v = substr($0, i + 1); sub(/^[ \t]+/, "", v)
       if (v !~ /^["\047]/ && v ~ /[][ <>&|;()$`\\"\047*?!{}]/) { sub(/[ \t]+$/, "", k); print NR, k } }' "$1"
}
env_set() {  # env_set KEY VALUE — adds the key only if missing; never changes an existing value
  if [ -n "$(env_get "$1")" ]; then return 0; fi
  [ "$DRY_RUN" = 1 ] && { printf '  [dry-run] '; t "%s ← (would be set)" "$1"; echo; return 0; }
  printf '%s=%s\n' "$1" "$(env_quote "$2")" >> "$ENV_FILE"; CHANGES=$((CHANGES + 1))
}
have_systemd() {
  case "$SYSTEMD" in no) return 1;; esac
  [ -d /run/systemd/system ]
}
pkg_missing() { local p; for p in "$@"; do dpkg -s "$p" >/dev/null 2>&1 || echo "$p"; done; }

# ----------------------------------------------------------------- helpers: the versioned virtualenv layout (tested by apps/core/tests/test_install_script_logic.py)
venv_layout() { if [ -L "$1" ]; then echo link; elif [ -d "$1" ]; then echo dir; else echo none; fi; }   # venv_layout PATH → link | dir | none
venv_version_ok() { [[ "$1" =~ ^[0-9A-Za-z][0-9A-Za-z._+-]*$ ]]; }   # a version that is safe to use in a folder name
venv_activate() {  # venv_activate LINK NAME [STAMP]: LINK becomes a symlink to its sibling folder NAME. A plain folder at LINK is kept as LINK.legacy-STAMP
  local link="$1" name="$2" stamp="${3:-}" dir
  [ -n "$stamp" ] || stamp="$(date +%Y%m%d-%H%M%S)"
  dir="$(dirname "$link")"
  [ -x "$dir/$name/bin/python" ] || return 1
  if [ -e "$link" ] && [ ! -L "$link" ]; then mv "$link" "$link.legacy-$stamp"; fi
  ln -sfn "$name" "$link.new" && mv -T "$link.new" "$link"
}
# ----------------------------------------------------------------- helpers: HTTP/2 and the install token (tested by apps/core/tests/test_install_script_logic.py)
nginx_version() { nginx -v 2>&1 | sed -n 's|.*nginx/\([0-9][0-9.]*\).*|\1|p'; }
version_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]; }   # version_ge A B → A >= B
nginx_enable_http2() {  # nginx_enable_http2 FILE VERSION: turns HTTP/2 on in every "listen ... 443 ssl" server block. 0 = changed, 1 = nothing to do
  local f="$1" v="${2:-}" tmp
  grep -qE '^[[:space:]]*listen[[:space:]]+[^;#]*443[^;#]*[[:space:]]ssl' "$f" || return 1   # no HTTPS block yet (certbot has not run)
  if [ -n "$v" ] && version_ge "$v" 1.25.1; then   # nginx >= 1.25.1: the separate "http2 on;" directive ("listen ... http2" is deprecated)
    grep -qE '^[[:space:]]*http2[[:space:]]+on[[:space:]]*;' "$f" && return 1
    tmp="$(mktemp)"
    awk '/^[[:space:]]*server[[:space:]]*\{/ { seen = 0 }
         { print }
         /^[[:space:]]*listen[[:space:]]+[^;#]*443[^;#]*[[:space:]]ssl[^;#]*;/ && !seen { match($0, /^[[:space:]]*/); print substr($0, 1, RLENGTH) "http2 on;"; seen = 1 }' "$f" > "$tmp"
    cat "$tmp" > "$f"; rm -f "$tmp"
  else   # older nginx (Ubuntu 22.04 has 1.18, 24.04 has 1.24): the "http2" parameter of listen
    grep -E '^[[:space:]]*listen[[:space:]]+[^;#]*443[^;#]*[[:space:]]ssl' "$f" | grep -qv 'http2' || return 1
    sed -i -E '/^[[:space:]]*listen[[:space:]]+[^;#]*443[^;#]*[[:space:]]ssl/{/http2/!s/\bssl\b/ssl http2/}' "$f"
  fi
}
nginx_safe_prefix() { [[ "$1" != */./* && "$1" != */../* && "$1" =~ ^/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*/$ ]]; }   # a URL prefix that is safe to put into an nginx location (ends with /)
nginx_safe_dir() {
  # Only the two Installer-owned leaves may be created or have metadata changed.
  # The alternate private alias is for an existing, separately managed site.
  /usr/bin/python3 -I -B - "$1" "$2" "${3:-check}" <<'PYDIR'
import grp
import os
import pwd
import sys

raw, role, action = sys.argv[1:]
leaf = {"updates": "updates", "plugin": "plugin_data"}.get(role)
if not leaf or action not in ("check", "prepare"):
    sys.exit(1)
anchor = "/srv"
if role == "plugin" and action == "check" and raw == "/data/ravix/plugin_data":
    anchor = "/data"
if raw != anchor + "/ravix/" + leaf:
    sys.exit(1)

flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY

def mount(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        return next(line.split()[1] for line in info if line.startswith("mnt_id:"))

def uid_for(name):
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return None

try:
    fd = os.open(anchor, flags)
    root = os.fstat(fd)
    if root.st_uid != 0 or root.st_mode & 0o022:
        sys.exit(1)
    parent = os.open("ravix", flags, dir_fd=fd)
    info = os.fstat(parent)
    if info.st_uid not in (0, uid_for("ravix-deploy")) or info.st_mode & 0o022:
        sys.exit(1)
    if action == "prepare":
        if os.geteuid() != 0:
            sys.exit(1)
        try:
            os.mkdir(leaf, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    child = os.open(leaf, flags, dir_fd=parent)
except FileNotFoundError:
    # A missing component is normal on a fresh install, only during preflight.
    sys.exit(0 if action == "check" else 1)
except OSError:
    sys.exit(1)

uid = uid_for("ravix")
info = os.fstat(child)
if info.st_uid not in (0, uid) or mount(child) != mount(parent):
    sys.exit(1)
if action == "prepare":
    gid = grp.getgrnam("www-data" if role == "updates" else "ravix").gr_gid
    mode = 0o2750 if role == "updates" else 0o750
    if uid is None:
        sys.exit(1)
    os.fchown(child, uid, gid)
    os.fchmod(child, mode)
    result = os.fstat(child)
    if (result.st_uid, result.st_gid, result.st_mode & 0o7777) != (uid, gid, mode):
        sys.exit(1)
PYDIR
}
nginx_plugin_location_exists() {  # nginx_plugin_location_exists FILE PREFIX: 0 = FILE already has "location PREFIX {" (also "location ^~ PREFIX {")
  local esc
  esc="$(printf '%s' "$2" | sed 's/[][\.*^$/]/\\&/g')"
  grep -qE "^[[:space:]]*location[[:space:]]+(\^~[[:space:]]+)?${esc}[[:space:]]*\{" "$1"
}
nginx_updates_location_exists() { nginx_plugin_location_exists "$1" /updates/v1/; }   # 0 = FILE already has "location /updates/v1/ {"
nginx_add_updates() {  # nginx_add_updates FILE DIR: adds the public, read-only /updates/v1/ location (the signed update files in DIR) before "location / {". 0 = added, 1 = nothing to do
  local f="$1" dir="${2%/}" tmp
  nginx_safe_dir "$dir" updates || return 1
  nginx_updates_location_exists "$f" && return 1
  grep -qE '^[[:space:]]*location[[:space:]]+/[[:space:]]*\{' "$f" || return 1
  tmp="$(mktemp)"
  awk -v dir="$dir" '/^[[:space:]]*location[[:space:]]+\/[[:space:]]*\{/ { match($0, /^[[:space:]]*/); ind = substr($0, 1, RLENGTH)
      print ind "# Official update files (signed packages, index.json and its signature): public, read-only, plain files."
      print ind "location /updates/v1/ {"
      print ind "    alias " dir "/;"
      print ind "    disable_symlinks on;"
      print ind "    autoindex off;"
      print ind "    default_type application/octet-stream;"
      print ind "    types { application/json json; application/zip zip; text/plain sig; }"
      print ind "    add_header Cache-Control \"public, max-age=60\";"
      print ind "    add_header X-Content-Type-Options nosniff;"
      print ind "}" }
    { print }' "$f" > "$tmp"
  cat "$tmp" > "$f"; rm -f "$tmp"
}
nginx_render_plugin_files() {  # nginx_render_plugin_files FILE PREFIX DIR: makes the template's /_plugin_files/ block use the real prefix and folder
  local f="$1" prefix="$2" dir="${3%/}"
  nginx_safe_prefix "$prefix" && nginx_safe_dir "$dir" plugin || return 1
  sed -i -E "s|^([[:space:]]*location[[:space:]]+)/_plugin_files/([[:space:]]*\{)|\1${prefix}\2|; s|^([[:space:]]*alias[[:space:]]+)/srv/ravix/plugin_data/;|\1${dir}/;|" "$f"
}
nginx_add_plugin_files() {  # nginx_add_plugin_files FILE PREFIX DIR: adds the internal plugin-files location before "location / {". 0 = added, 1 = nothing to do
  local f="$1" prefix="$2" dir="${3%/}" tmp
  nginx_safe_prefix "$prefix" && nginx_safe_dir "$dir" plugin || return 1
  nginx_plugin_location_exists "$f" "$prefix" && return 1
  grep -qE '^[[:space:]]*location[[:space:]]+/[[:space:]]*\{' "$f" || return 1
  tmp="$(mktemp)"
  awk -v prefix="$prefix" -v dir="$dir" '/^[[:space:]]*location[[:space:]]+\/[[:space:]]*\{/ { match($0, /^[[:space:]]*/); ind = substr($0, 1, RLENGTH)
      print ind "# Private plugin files: reachable only through X-Accel-Redirect from the application (never directly), always as a download."
      print ind "location " prefix " {"
      print ind "    internal;"
      print ind "    alias " dir "/;"
      print ind "    disable_symlinks on;"
      print ind "    add_header X-Content-Type-Options nosniff;"
      print ind "    add_header Content-Security-Policy \"default-src '"'"'none'"'"'; sandbox\";"
      print ind "}" }
    { print }' "$f" > "$tmp"
  cat "$tmp" > "$f"; rm -f "$tmp"
}
site_installed() {  # 0 = the site is already installed (read-only check against the real database; any failure means "not installed")
  [ -f "$ENV_FILE" ] && [ -x "$VENV/bin/python" ] && [ -n "$(env_get DATABASE_URL)" ] || return 1
  envsh "$VENV/bin/python" -c 'import sys, django; django.setup(); from apps.accounts.models import User; from apps.core.models import SiteSettings; sys.exit(0 if (SiteSettings.objects.filter(pk=1, installed_at__isnull=False).exists() or User.objects.exists()) else 1)' >/dev/null 2>&1
}
forget_install_token() {  # removes RAVIX_INSTALL_TOKEN from ravix.env (the install page is closed for good once the site is installed)
  [ -f "$ENV_FILE" ] && grep -q '^RAVIX_INSTALL_TOKEN=' "$ENV_FILE" || return 0
  if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run] '; t "%s would be removed from %s" RAVIX_INSTALL_TOKEN "$ENV_FILE"; echo; return 0; fi
  run sed -i '/^RAVIX_INSTALL_TOKEN=/d' "$ENV_FILE"
  chown root:"$APP_USER" "$ENV_FILE"; chmod 640 "$ENV_FILE"
  ok "The site is already installed: %s was removed from %s" RAVIX_INSTALL_TOKEN "$ENV_FILE"
}

# ----------------------------------------------------------------- 0. preliminary checks
step "Checking prerequisites"
if [ -f "$SRC/manage.py" ] && [ -f "$SRC/requirements.lock" ]; then
  :
else
  die "The Ravix code was not found in %s (manage.py / requirements.lock). Pass --source." "$SRC"
fi
[ -x /usr/bin/python3 ] || die "The read-only VPS preflight requires the distribution's /usr/bin/python3."
VPS_PROFILE="$(/usr/bin/python3 -I -B "$HERE/deploy/vps_preflight.py" --application "$BASE" --backup "$BACKUP_DIR")" || die "VPS preflight failed before installation."
ok "VPS test profile: %s" "$VPS_PROFILE"
[ "$CHECK_ONLY" = 0 ] || exit 0
[ "$(id -u)" = 0 ] || die "Run as root: sudo ./install.sh"
layout() { /usr/bin/python3 -I -B "$HERE/deploy/install_layout.py" "$@"; }
LAYOUT_ID="$(layout probe)" || die "Unsafe installation layout. Stopped before changing the code, database or active virtualenv."
MIGRATING=0
case "$LAYOUT_ID" in
  legacy:*|resume:*)
    MIGRATING=1
    SOURCE_REAL="$(realpath -e "$SRC")"
    INSTALL_REAL="$(realpath -e "$HERE")"
    if [ -n "$UPDATES_DIR" ] || [[ "$SOURCE_REAL/" == "$BASE/"* || "$INSTALL_REAL/" == "$BASE/"* ]]; then
      die "Use a separate trusted release and the default directories for legacy migration."
    fi
    ;;
  managed:*|fresh:*) nginx_safe_dir "$BASE/plugin_data" plugin || die "Unsafe plugin data directory: %s" "$BASE/plugin_data";;
  *) die "Unsafe installation layout. Stopped before changing the code, database or active virtualenv.";;
esac
if [ -n "$UPDATES_DIR" ]; then
  nginx_safe_dir "$UPDATES_DIR" updates || die "--serve-updates requires a safe /srv/ravix/updates directory."
fi
if [ "$DRY_RUN" = 0 ]; then mkdir -p "$(dirname "$LOG_FILE")"; exec > >(tee -a "$LOG_FILE") 2>&1; fi
. /etc/os-release
ok "Code: %s" "$SRC"
if have_systemd; then ok "systemd is active"; else warn "systemd is not running; no service/timer is created (normal in a container)"; SYSTEMD=no; fi

if [ "$NGINX" = 1 ] || [ "$SSL" = 1 ]; then
  ask DOMAIN "The site's domain (e.g. example.com):"
  [[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || die "The domain is invalid or empty (--domain)."
else
  ask DOMAIN "Host name / domain for ALLOWED_HOSTS:" "localhost"
fi
if [ -n "$UPDATES_DIR" ]; then
  [ "$NGINX" = 1 ] || die "--serve-updates needs nginx (do not combine it with --no-nginx)."
  case "$UPDATES_DIR/" in "$APP_DIR"/*) die "--serve-updates must not be inside %s: the code folder is replaced on every update." "$APP_DIR";; esac
fi
if [ "$SSL" = 1 ]; then ask LE_EMAIL "Email for Let's Encrypt (empty = no email):"; fi
[ "$SSL" = 0 ] && [ "$NGINX" = 1 ] && warn "Without TLS: session cookies are “Secure” in production; login works only behind HTTPS (another TLS terminator)."

CERTBOT_PKG=""; [ "$SSL" = 1 ] && CERTBOT_PKG=", certbot"
echo
t "  With your confirmation at each step, this script will:"; echo
t "    • install the missing apt packages (python3-venv, postgresql, nginx%s, rsync, openssl)" "$CERTBOT_PKG"; echo
t "    • create the system user “%s” and folders in %s, settings in %s" "$APP_USER" "$BASE" "$ENV_DIR"; echo
t "    • copy the code to %s and build the virtualenv in %s" "$APP_DIR" "$VENV"; echo
t "    • create the PostgreSQL role/database “%s” with a random password" "$DB_NAME"; echo
t "    • run migrate, collectstatic, the Gunicorn service and the systemd timers"; echo
if [ "$SSL" = 1 ]; then t "    • set up the nginx site for “%s” and a Let's Encrypt certificate" "$DOMAIN"; else t "    • set up the nginx site for “%s”" "$DOMAIN"; fi; echo
confirm "Continue?" || { t "Cancelled; nothing was changed."; echo; exit 0; }

# ----------------------------------------------------------------- 1. apt packages
step "System packages"
PKGS=(python3 python3-venv ca-certificates curl openssl rsync postgresql postgresql-client)
[ "$NGINX" = 1 ] && PKGS+=(nginx)
[ "$SSL" = 1 ] && PKGS+=(certbot python3-certbot-nginx)
mapfile -t MISSING < <(pkg_missing "${PKGS[@]}")
if [ "${#MISSING[@]}" -gt 0 ] && [ -n "${MISSING[0]}" ]; then
  printf '  '; t "Missing packages: %s" "$(IFS=' '; echo "${MISSING[*]}")"; echo
  confirm "Install with apt?" || die "Cannot continue without these packages."
  run apt-get update -y
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${MISSING[@]}"
else
  ok "All required packages are installed"
fi

# Python >= 3.11 (Ubuntu 22.04 only has 3.10 => python3.12 from deadsnakes, with your confirmation)
PYBIN=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)' 2>/dev/null \
     && "$c" -I -B -m ensurepip --version >/dev/null 2>&1; then PYBIN="$(command -v "$c")"; break; fi
done
if [ -z "$PYBIN" ]; then
  if [ "${ID:-}" != ubuntu ] || [ "${VERSION_ID:-}" != 22.04 ]; then
    [ "$DRY_RUN" = 1 ] || die "A Python 3.11–3.13 interpreter with matching venv and ensurepip is required."
    PYBIN=/usr/bin/python3
  else
    warn "Python 3.11 or newer was not found (Ubuntu %s has an older version)." "${VERSION_ID:-?}"
    confirm "Add the deadsnakes repository and install python3.12?" || die "Python >= 3.11 is required."
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends software-properties-common
    run add-apt-repository -y ppa:deadsnakes/ppa
    run apt-get update -y
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3.12 python3.12-venv
    PYBIN=/usr/bin/python3.12
  fi
fi
[ "$DRY_RUN" = 1 ] || "$PYBIN" -I -B -m ensurepip --version >/dev/null || die "The selected Python cannot seed virtualenvs. Install the matching venv package."
ok "Python: %s (%s)" "$PYBIN" "$("$PYBIN" -V 2>&1 || echo '?')"

# ----------------------------------------------------------------- 2. user and folders
# Ownership model (deploy/*.service must match it; apps/core/tests/test_deploy_permissions.py checks both):
#   code               ravix-deploy:ravix 750   the update executor writes it; the web service only reads it (group ravix)
#   plugins/           root:ravix 750   read-only for the service; the units therefore need SupplementaryGroups=ravix
#   /srv/ravix, venv-* ravix-deploy:ravix   the executor builds virtualenvs there; the web user cannot repoint the symlink
#   jobs/queue         ravix-deploy:ravix 2770   the web user drops a wake-up file; jobs/ itself is 2750
#   media              ravix:www-data 2750   nginx (www-data) reads it
#   cache folder       ravix:www-data 750
#   /etc/ravix         root:ravix 750, ravix.env 640
step "System user and folders"
if id "$APP_USER" >/dev/null 2>&1; then ok "The user %s exists" "$APP_USER"
else
  confirm "Create the system user “%s” (no login, home=%s)?" "$APP_USER" "$BASE" || die "The user is required."
  run adduser --system --group --no-create-home --home "$BASE" --shell /usr/sbin/nologin "$APP_USER"
fi
if id "$DEPLOY_USER" >/dev/null 2>&1; then ok "The user %s exists" "$DEPLOY_USER"
else
  confirm "Create the system user “%s” (applies updates; no login)?" "$DEPLOY_USER" || die "The user is required."
  run adduser --system --ingroup "$APP_USER" --no-create-home --home /nonexistent --shell /usr/sbin/nologin "$DEPLOY_USER"
fi
if [ "$DRY_RUN" = 0 ]; then
  layout claim "$LAYOUT_ID" || die "Unsafe installation layout. Stopped before changing the code, database or active virtualenv."
  nginx_safe_dir "$BASE/plugin_data" plugin || die "Unsafe plugin data directory: %s" "$BASE/plugin_data"
  if [ "$MIGRATING" = 1 ]; then ok "Legacy layout verified. The deploy account now controls /srv/ravix. Code and active virtualenv have not been switched."; fi
fi
if getent group "$APP_USER" | grep -qw www-data; then ok "www-data is a member of the group %s" "$APP_USER"
else
  [ "$NGINX" = 1 ] && { confirm "Add www-data to the group %s (to read the socket/media)?" "$APP_USER" && run usermod -aG "$APP_USER" www-data; }
fi
CACHE_DIR=/var/cache/ravix   # file cache shared by the workers (systemd also creates it with CacheDirectory=)
DIRS=(app media shop_private plugin_data plugins_installed plugin_backups themes_installed registry_packages update_work update_backups jobs jobs/queue)
need_dirs=0; for d in "${DIRS[@]}"; do [ -d "$BASE/$d" ] || need_dirs=1; done
[ -d "$ENV_DIR" ] && [ -d "$BACKUP_DIR" ] && [ -d "$CACHE_DIR" ] || need_dirs=1
if [ "$need_dirs" = 1 ]; then
  confirm "Create the folders under %s, %s and %s?" "$BASE" "$ENV_DIR" "$BACKUP_DIR" || die "The folders are required."
  run mkdir -p "$ENV_DIR" "$BACKUP_DIR" "$CACHE_DIR"
else ok "The folders exist"
fi
if [ "$DRY_RUN" = 0 ]; then
  # No path-based ownership change under a formerly web-writable parent.
  layout folders || die "Unsafe installation layout. Stopped before changing the code, database or active virtualenv."
  if [ "$MIGRATING" = 0 ]; then
    nginx_safe_dir "$BASE/plugin_data" plugin prepare || die "Cannot safely prepare directory: %s" "$BASE/plugin_data"
    chown "$APP_USER:$APP_USER" "$BACKUP_DIR"; chmod 700 "$BACKUP_DIR"
    chown "$APP_USER:www-data" "$CACHE_DIR"; chmod 750 "$CACHE_DIR"
    chown root:"$APP_USER" "$ENV_DIR"; chmod 750 "$ENV_DIR"
  fi
  if [ -n "$UPDATES_DIR" ]; then
    nginx_safe_dir "$UPDATES_DIR" updates prepare || die "Cannot safely prepare directory: %s" "$UPDATES_DIR"
  fi
fi

# ----------------------------------------------------------------- 3. virtualenv and dependencies (built FIRST: a failure here changes nothing)
# The order is deliberate: the new Python environment is built and verified before any file of the site is touched. If pip fails, the code in
# /srv/ravix/app and the active virtualenv are exactly what they were. Only then is the code copied, and only after the code runs in the new environment
# is the "venv" symlink switched.
step "virtualenv and dependencies (built before any code is changed)"
RAVIX_VER="$(sed -n 's/^RAVIX_VERSION *= *"\([^"]*\)".*/\1/p' "$SRC/apps/core/version.py" | head -1)"
venv_version_ok "$RAVIX_VER" || die "The version of the code could not be read from apps/core/version.py."
LOCK_NAME=requirements.hashes.lock; [ -f "$SRC/$LOCK_NAME" ] || LOCK_NAME=requirements.lock
LOCK_SUM="$(sha256sum "$SRC/$LOCK_NAME" | cut -c1-64)"
LAYOUT="$(venv_layout "$VENV")"
CUR_SUM=""; [ -f "$VENV/.requirements.sha256" ] && CUR_SUM="$(cat "$VENV/.requirements.sha256")"
NEW_VENV="$BASE/venv-$RAVIX_VER"
SWITCH_VENV=0
if [ "$LAYOUT" = link ] && [ "$CUR_SUM" = "$LOCK_SUM" ]; then ok "The dependencies match the lock file (%s)" "$(readlink "$VENV")"
else
  if [ "$LAYOUT" = dir ]; then t "  The virtualenv is a plain folder. It is moved to the versioned layout (venv-%s and a symlink); the old folder is kept as %s.legacy-… until you delete it." "$RAVIX_VER" "$VENV"; echo; fi
  confirm "Build the virtualenv %s and install the pinned, hash-checked dependencies?" "$NEW_VENV" || die "The dependencies are required."
  if [ -d "$NEW_VENV" ] && [ "$(readlink -f "$VENV" 2>/dev/null || true)" != "$(readlink -f "$NEW_VENV")" ]; then run rm -rf "$NEW_VENV"; fi   # a leftover of an interrupted or failed run
  # pip reads a copy of the lock that the deploy user can open (the folder of the new code may be private, e.g. under /root)
  LOCK_TMP="$BASE/.install-lock.$$"
  run install -m 640 -o "$DEPLOY_USER" -g "$APP_USER" "$SRC/$LOCK_NAME" "$LOCK_TMP"
  PIP_ARGS=(--disable-pip-version-check --no-cache-dir -r "$LOCK_TMP")
  [ "$LOCK_NAME" = requirements.hashes.lock ] && PIP_ARGS=(--require-hashes "${PIP_ARGS[@]}")   # every wheel is checked against its SHA-256
  BUILD_OK=1
  [ -x "$NEW_VENV/bin/python" ] || run as_deploy "$PYBIN" -m venv "$NEW_VENV" || BUILD_OK=0
  if [ "$BUILD_OK" = 1 ]; then run as_deploy "$NEW_VENV/bin/pip" install "${PIP_ARGS[@]}" || BUILD_OK=0; fi
  if [ "$BUILD_OK" = 1 ] && [ "$DRY_RUN" = 0 ]; then as_deploy "$NEW_VENV/bin/pip" check || BUILD_OK=0; fi
  rm -f "$LOCK_TMP"
  if [ "$BUILD_OK" = 0 ]; then
    [ "$(readlink -f "$VENV" 2>/dev/null || true)" = "$(readlink -f "$NEW_VENV" 2>/dev/null || true)" ] || rm -rf "$NEW_VENV"   # never the active one
    die "The Python packages could not be installed (see the pip message above). NOTHING WAS CHANGED: the code in %s and the virtualenv %s are exactly as they were. Fix the cause and run install.sh again." "$APP_DIR" "$VENV"
  fi
  [ "$DRY_RUN" = 1 ] || echo "$LOCK_SUM" | as_deploy tee "$NEW_VENV/.requirements.sha256" >/dev/null
  if [ "$(readlink -f "$VENV" 2>/dev/null || true)" != "$(readlink -f "$NEW_VENV" 2>/dev/null || true)" ]; then SWITCH_VENV=1; fi
fi

# ----------------------------------------------------------------- 4. code
step "Application code"
PREVIOUS=""
CODE_SNAP=""   # a copy of the current code, made just before it is replaced (used to put it back if the new code cannot start)
if [ "$SRC" = "$APP_DIR" ]; then ok "The code is already in %s" "$APP_DIR"
else
  do_sync=0
  if [ -f "$APP_DIR/manage.py" ]; then
    t "  A previous installation was found; only the code files are synchronised over it (site data, media and settings are untouched)."; echo
    confirm "Update the code in %s (rsync without deleting)?" "$APP_DIR" && do_sync=1
  else
    confirm "Copy the code from %s to %s?" "$SRC" "$APP_DIR" && do_sync=1
  fi
  if [ "$do_sync" = 1 ]; then
    if [ -f "$APP_DIR/manage.py" ] && [ "$DRY_RUN" = 0 ]; then
      CODE_SNAP="$(mktemp "$BASE/update_backups/code-before-install-XXXXXXXXXX.tar.gz")"
      if ! tar --one-file-system -czf "$CODE_SNAP" -C "$BASE" app; then rm -f "$CODE_SNAP"; die "A copy of the current code could not be made (disk full?); nothing was changed."; fi
      chmod 600 "$CODE_SNAP"
      ok "A copy of the current code was saved: %s" "$CODE_SNAP"
    fi
    # Never overlay a web-owned code tree as root. Populate a new tree from the
    # trusted source, then exchange it with the original without copying user files.
    DEST="$APP_DIR"
    if [ "$MIGRATING" = 1 ] && [ "$DRY_RUN" = 0 ]; then
      PREVIOUS="$(mktemp -d "$BASE/app.previous-XXXXXXXXXX")"
      DEST="$PREVIOUS"
    fi
    COPY_MODE="Du=rwx,Dg=rx,Do=,Fu=rwX,Fg=rX,Fo="
    run rsync -a --no-devices --no-specials --safe-links --chown="$DEPLOY_USER:$APP_USER" --chmod="$COPY_MODE" --exclude='/plugins' \
      --exclude='.git' --exclude='.github' --exclude='.venv' --exclude='venv' --exclude='__pycache__' --exclude='*.pyc' \
      --exclude='db.sqlite3' --exclude='*.sqlite3' --exclude='.env' --exclude='.env.*' --exclude='/media' --exclude='/staticfiles' \
      --exclude='/shop_private' --exclude='/plugin_data' --exclude='/plugins_installed' --exclude='/plugin_backups' --exclude='/themes_installed' \
      --exclude='/registry_packages' --exclude='/update_work' --exclude='/update_backups' --exclude='/install_token' \
      --exclude='/dist' --exclude='/keys' --exclude='*.key' --exclude='/certs' "$SRC"/ "$DEST"/
    if [ -d "$SRC/plugins" ]; then
      run rsync -a --no-devices --no-specials --safe-links --chown="root:$APP_USER" --chmod="$COPY_MODE" \
        --exclude='__pycache__' --exclude='*.pyc' "$SRC/plugins/" "$DEST/plugins/"
    fi
    if [ -n "$PREVIOUS" ]; then
      ln -s "$BASE/media" "$DEST/media"
      layout exchange "${PREVIOUS##*/}" || die "Could not safely exchange the old and new application directories."
    fi
  elif [ "$MIGRATING" = 1 ] || [ ! -f "$APP_DIR/manage.py" ]; then die "The code is required."
  else warn "The code was not updated"; fi
fi
if [ "$DRY_RUN" = 0 ] && [ -d "$APP_DIR" ]; then
  [ -e "$APP_DIR/media" ] || ln -s "$BASE/media" "$APP_DIR/media"   # MEDIA_ROOT = BASE_DIR/media
fi

CODE="$APP_DIR"; [ -d "$APP_DIR/deploy" ] || CODE="$SRC"   # in dry-run the code has not been copied yet

# ----------------------------------------------------------------- 4b. switch the virtualenv (only after the new code runs in it)
if [ "$SWITCH_VENV" = 1 ]; then
  # the new environment has to run the code that is on disk before the service is pointed at it (only when there is a settings file to check with)
  if [ "$DRY_RUN" = 0 ] && [ "$LAYOUT" != none ] && [ -r "$ENV_FILE" ]; then
    if ! envsh_deploy "$NEW_VENV/bin/python" manage.py check >/dev/null; then
      if [ -n "$CODE_SNAP" ] && [ -f "$CODE_SNAP" ]; then
        FAILED_APP="$BASE/app.failed-$(date +%Y%m%d-%H%M%S)"
        if [ -n "$PREVIOUS" ]; then
          layout exchange "${PREVIOUS##*/}" || die "Putting the previous code back failed; restore it from %s" "$CODE_SNAP"
          mv -T "$PREVIOUS" "$FAILED_APP"
        elif ! mv -T "$APP_DIR" "$FAILED_APP" || ! tar -xzf "$CODE_SNAP" -C "$BASE"; then
          die "Putting the previous code back failed; restore it from %s" "$CODE_SNAP"
        fi
        ok "The previous code was put back (the rejected code is in %s)" "$FAILED_APP"
      fi
      die "The new code cannot run in the new virtualenv. The previous code was put back and the old virtualenv was left in place; the site was not touched."
    fi
  fi
  run venv_activate "$VENV" "venv-$RAVIX_VER"
fi

# ----------------------------------------------------------------- 5. PostgreSQL
step "PostgreSQL"
if have_systemd; then run systemctl enable --now postgresql
elif ! pg_isready -q 2>/dev/null; then
  warn "PostgreSQL is not running and there is no systemd; start it yourself (e.g. pg_ctlcluster)."
fi
psql_admin() { runuser -u postgres -- psql -v ON_ERROR_STOP=1 -X -q "$@"; }
if [ "$DRY_RUN" = 1 ] && ! pg_isready -q 2>/dev/null; then
  warn "[dry-run] PostgreSQL is not up yet; the role/database creation is only printed"; ROLE_EXISTS=""; DB_EXISTS=""
else
  pg_isready -q || die "PostgreSQL does not respond."
  ROLE_EXISTS="$(psql_admin -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'")"
  DB_EXISTS="$(psql_admin -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'")"
fi
DB_PASS=""
if [ -n "$(env_get DATABASE_URL)" ]; then ok "DATABASE_URL is already in %s" "$ENV_FILE"
else
  DB_PASS="$(rand_hex 24)"
  if [ -z "$ROLE_EXISTS" ]; then
    confirm "Create the PostgreSQL role “%s” with a random password?" "$DB_USER" || die "The database role is required."
    [ "$DRY_RUN" = 1 ] || printf "CREATE ROLE %s LOGIN PASSWORD :'pw';\n" "$DB_USER" | psql_admin -v pw="$DB_PASS"
  else
    warn "The role “%s” exists but its password is not in %s." "$DB_USER" "$ENV_FILE"
    confirm "Replace the role's password with a new random one? (other applications using this role will break)" || die "Cannot continue without the role's password."
    [ "$DRY_RUN" = 1 ] || printf "ALTER ROLE %s LOGIN PASSWORD :'pw';\n" "$DB_USER" | psql_admin -v pw="$DB_PASS"
  fi
fi
if [ -z "$DB_EXISTS" ]; then
  confirm "Create the database “%s” (owner %s, UTF8)?" "$DB_NAME" "$DB_USER" || die "The database is required."
  [ "$DRY_RUN" = 1 ] || psql_admin -c "CREATE DATABASE $DB_NAME OWNER $DB_USER ENCODING 'UTF8' TEMPLATE template0"
else ok "The database %s exists" "$DB_NAME"; fi

# ----------------------------------------------------------------- 6. environment settings
step "Settings (%s)" "$ENV_FILE"
if [ -r "$ENV_FILE" ]; then
  while read -r UQ_LINE UQ_KEY; do
    [ -n "$UQ_KEY" ] || continue
    warn "Line %s of %s (%s): the value has spaces or characters such as < > & ; without quotes. Ravix reads it correctly, but a shell that runs “source” on the file stops with a syntax error. Put the value in double quotes: %s=\"…\"" "$UQ_LINE" "$ENV_FILE" "$UQ_KEY" "$UQ_KEY"
  done < <(env_unquoted "$ENV_FILE")
fi
FRESH_SETTINGS=0
if [ ! -f "$ENV_FILE" ]; then
  FRESH_SETTINGS=1
  confirm "Create %s (mode 640, random secrets)?" "$ENV_FILE" || die "The settings file is required."
  [ "$DRY_RUN" = 1 ] || { install -m 640 -o root -g "$APP_USER" /dev/null "$ENV_FILE"; printf '# created by install.sh — never put secrets in the code repository\n' >> "$ENV_FILE"; }
fi
ALLOWED="$DOMAIN"; ORIGINS="https://$DOMAIN"
if [ "$WWW" = 1 ] && [ "$NGINX" = 1 ] && [[ "$DOMAIN" == *.* ]]; then ALLOWED="$DOMAIN,www.$DOMAIN"; ORIGINS="https://$DOMAIN,https://www.$DOMAIN"; fi
if [ "$FRESH_SETTINGS" = 1 ]; then
  env_set RAVIX_VPS_PROFILE "$VPS_PROFILE"
  if [ "$VPS_PROFILE" = economy ]; then env_set DB_CONN_MAX_AGE 0; fi
fi
env_set DJANGO_SETTINGS_MODULE config.settings.production
env_set DJANGO_SECRET_KEY "$("$PYBIN" -c 'import secrets; print(secrets.token_urlsafe(64))')"
env_set DJANGO_ALLOWED_HOSTS "$ALLOWED"
env_set DJANGO_CSRF_TRUSTED_ORIGINS "$ORIGINS"
[ -n "$DB_PASS" ] && env_set DATABASE_URL "postgres://$DB_USER:$DB_PASS@127.0.0.1:5432/$DB_NAME"
env_set RAVIX_SITE_URL "https://$DOMAIN"
# the install token only exists until the site is installed: an installed site never gets a new one (and loses an old one)
if site_installed; then forget_install_token; else env_set RAVIX_INSTALL_TOKEN "$(rand_hex 16)"; fi
env_set RAVIX_SHOP_PRIVATE_ROOT "$BASE/shop_private"
env_set RAVIX_PLUGIN_DATA_DIR "$BASE/plugin_data"
[ -n "$UPDATES_DIR" ] && env_set RAVIX_UPDATES_PUBLISH_DIR "$UPDATES_DIR"
[ "$NGINX" = 1 ] && env_set RAVIX_ACCEL_REDIRECT_PREFIX "/_plugin_files/"   # nginx sends plugin downloads (the internal location in deploy/nginx-ravix.conf)
env_set RAVIX_PLUGIN_INSTALL_DIR "$BASE/plugins_installed"
env_set RAVIX_PLUGIN_BACKUP_DIR "$BASE/plugin_backups"
env_set RAVIX_THEME_INSTALL_DIR "$BASE/themes_installed"
env_set RAVIX_REGISTRY_STORAGE "$BASE/registry_packages"
env_set RAVIX_UPDATE_WORK_DIR "$BASE/update_work"
env_set RAVIX_VENV_LINK "$VENV"
env_set RAVIX_UPDATE_JOBS_DIR "$JOBS_DIR"
[ -d "$APP_DIR/update_backups" ] || env_set RAVIX_UPDATE_BACKUP_DIR "$BASE/update_backups"   # an older install keeps its backups where they are: their runs point there
if have_systemd; then env_set RAVIX_UPDATE_EXECUTOR systemd; env_set RAVIX_UPDATE_RESTART systemd; fi
# client IP: Gunicorn is on a unix socket and is trusted automatically; nothing is needed (RAVIX_TRUSTED_PROXIES is only for a proxy on TCP)
[ "$SSL" = 0 ] && env_set DJANGO_SECURE_SSL_REDIRECT false
[ "$DRY_RUN" = 1 ] || { chown root:"$APP_USER" "$ENV_FILE"; chmod 640 "$ENV_FILE"; }
ok "The settings are ready (existing keys were not touched)"

# ----------------------------------------------------------------- 7. migrate / static
step "migrate and static files"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] manage.py migrate --noinput && collectstatic --noinput"
else
  if confirm "Run migrate and collectstatic?"; then
    envsh_deploy "$VENV/bin/python" manage.py migrate --noinput
    envsh_deploy "$VENV/bin/python" manage.py collectstatic --noinput >/dev/null
    envsh_deploy "$VENV/bin/python" -m compileall -q "$APP_DIR/apps" "$APP_DIR/config" >/dev/null 2>&1 || true   # the service user cannot write byte-code into the code folder
    ok "migrate and collectstatic are done"
  fi
fi

# ----------------------------------------------------------------- 8. systemd
step "Services (systemd)"
if have_systemd; then
  UNITS=(ravix.service ravix-publish-scheduled.service ravix-publish-scheduled.timer ravix-backup.service ravix-backup.timer ravix-expire-orders.service ravix-expire-orders.timer ravix-update.service ravix-update.path ravix-update.timer ravix-restart.service ravix-restart.path)
  changed=0
  for u in "${UNITS[@]}"; do cmp -s "$CODE/deploy/$u" "/etc/systemd/system/$u" 2>/dev/null || changed=1; done
  if [ "$changed" = 1 ]; then
    confirm "Install the unit files in /etc/systemd/system?" || die "The service is required."
    for u in "${UNITS[@]}"; do run install -m 644 "$CODE/deploy/$u" "/etc/systemd/system/$u"; done
    run systemctl daemon-reload
  else ok "The units are up to date"; fi
  confirm "Enable and start ravix.service and the timers?" && {
    run systemctl enable --now ravix.service ravix-publish-scheduled.timer ravix-backup.timer ravix-update.path ravix-update.timer ravix-restart.path
    grep -qi '^RAVIX_SHOP_ENABLED=false' "$ENV_FILE" || run systemctl enable --now ravix-expire-orders.timer
    run systemctl restart ravix.service
  }
else
  warn "Skipped (no systemd). Run manually: cd %s && gunicorn config.wsgi:application -c deploy/gunicorn.conf.py" "$APP_DIR"
fi

# ----------------------------------------------------------------- 9. nginx
if [ "$NGINX" = 1 ]; then
  step "Nginx"
  SITE=/etc/nginx/sites-available/ravix
  SERVER_NAMES="$DOMAIN"; [ "$WWW" = 1 ] && [[ "$DOMAIN" == *.* ]] && SERVER_NAMES="$DOMAIN www.$DOMAIN"
  TMP_SITE="$(mktemp)"
  sed "s/server_name example.com www.example.com;/server_name $SERVER_NAMES;/" "$CODE/deploy/nginx-ravix.conf" > "$TMP_SITE"
  PROXY_SRC="$CODE/deploy/ravix-proxy.conf"
  ACCEL_PREFIX="$(env_get RAVIX_ACCEL_REDIRECT_PREFIX)"; PLUGIN_DIR="$(env_get RAVIX_PLUGIN_DATA_DIR)"
  [ -n "$ACCEL_PREFIX" ] && [ -n "$PLUGIN_DIR" ] && { nginx_render_plugin_files "$TMP_SITE" "$ACCEL_PREFIX" "$PLUGIN_DIR" || warn "RAVIX_ACCEL_REDIRECT_PREFIX or RAVIX_PLUGIN_DATA_DIR has unusual characters; the template's plugin-files location was left as it is."; }
  if [ -n "$UPDATES_DIR" ]; then nginx_add_updates "$TMP_SITE" "$UPDATES_DIR" || true; fi
  # a kernel without IPv6 (seen in some containers/VPSs): `listen [::]` makes nginx -t fail
  [ -e /proc/net/if_inet6 ] || { sed -i '/listen \[::\]/d' "$TMP_SITE"; warn "IPv6 is not enabled on this system; the listen [::] lines were removed"; }
  if [ "$SSL" = 0 ]; then  # TLS ends elsewhere: accept the upstream X-Forwarded-Proto
    { printf 'map $http_x_forwarded_proto $ravix_proto { default $scheme; https https; }\n'; cat "$TMP_SITE"; } > "$TMP_SITE.2" && mv "$TMP_SITE.2" "$TMP_SITE"
    PROXY_SRC="$(mktemp)"; sed 's/\$scheme/$ravix_proto/' "$CODE/deploy/ravix-proxy.conf" > "$PROXY_SRC"
  fi
  if cmp -s "$TMP_SITE" "$SITE" 2>/dev/null && cmp -s "$PROXY_SRC" /etc/nginx/ravix-proxy.conf 2>/dev/null; then ok "The nginx configuration is up to date"
  else
    if [ -f "$SITE" ] && grep -q "managed by Certbot" "$SITE" 2>/dev/null; then
      warn "certbot has modified %s; not overwriting it (docs/installer.md explains how to apply the newer nginx template)." "$SITE"
    else
      confirm "Install the nginx configuration for %s (an existing file is saved with a .bak suffix)?" "$SERVER_NAMES" && {
        [ -f "$SITE" ] && run cp -a "$SITE" "$SITE.bak.$(date +%s)"
        run install -m 644 "$PROXY_SRC" /etc/nginx/ravix-proxy.conf
        run install -m 644 "$TMP_SITE" "$SITE"
        run ln -sfn "$SITE" /etc/nginx/sites-enabled/ravix
        if [ -e /etc/nginx/sites-enabled/default ]; then confirm "Remove nginx's default site (sites-enabled/default)?" && run rm -f /etc/nginx/sites-enabled/default; fi
      }
    fi
  fi
  rm -f "$TMP_SITE"
  if [ "$DRY_RUN" = 0 ]; then
    nginx -t
    if have_systemd; then systemctl enable --now nginx && systemctl reload nginx; else warn "Reload nginx yourself"; fi
  fi
fi

# ----------------------------------------------------------------- 10. Let's Encrypt
if [ "$SSL" = 1 ]; then
  step "Let's Encrypt certificate"
  if [ -e "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]; then ok "A certificate for %s already exists (certbot renews it automatically)" "$DOMAIN"
  else
    resolved="$(getent ahostsv4 "$DOMAIN" | awk '{print $1; exit}' || true)"
    mine=" $(hostname -I 2>/dev/null) "
    if [ -z "$resolved" ]; then warn "The DNS of %s does not resolve yet; certbot will fail." "$DOMAIN"
    elif [[ "$mine" != *" $resolved "* ]]; then warn "The DNS points to %s, which is not a local IP of this server (may be normal behind NAT/a CDN)." "$resolved"
    else ok "The DNS points to this server (%s)" "$resolved"; fi
    CB=(certbot --nginx --non-interactive --agree-tos --no-eff-email --redirect -d "$DOMAIN")
    [ "$WWW" = 1 ] && [[ "$DOMAIN" == *.* ]] && CB+=(-d "www.$DOMAIN")
    if [ -n "$LE_EMAIL" ]; then CB+=(-m "$LE_EMAIL"); else CB+=(--register-unsafely-without-email); fi
    printf '  '; t "Command: %s" "$(IFS=' '; echo "${CB[*]}")"; echo
    if confirm "Get a certificate with certbot? (port 80 must be open to the internet and the DNS correct)"; then
      run "${CB[@]}" || warn "certbot failed; run install.sh again once the DNS is right (it is idempotent)."
    else warn "No certificate was obtained; the site will not accept logins until HTTPS works."; fi
  fi
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw status | grep -qE "Nginx Full|443" || { confirm "Open ports 80/443 in ufw (ssh is not touched)?" && run ufw allow 'Nginx Full'; }
  fi
fi

# ----------------------------------------------------------------- 10b. HTTP/2 (needs the HTTPS block certbot adds)
if [ "$NGINX" = 1 ] && [ "$SSL" = 1 ] && [ "$DRY_RUN" = 0 ] && [ -f "${SITE:-/nonexistent}" ]; then
  H2_TMP="$(mktemp)"; cp "$SITE" "$H2_TMP"
  if nginx_enable_http2 "$H2_TMP" "$(nginx_version)"; then
    if confirm "Enable HTTP/2 in %s (a backup copy is kept)?" "$SITE"; then
      H2_BAK="$SITE.bak.$(date +%s)"
      run cp -a "$SITE" "$H2_BAK"
      run install -m 644 "$H2_TMP" "$SITE"
      if nginx -t >/dev/null 2>&1; then
        if have_systemd; then systemctl reload nginx; fi
        ok "HTTP/2 is enabled"
      else
        run cp -a "$H2_BAK" "$SITE"
        warn "nginx rejected the HTTP/2 change; the previous configuration was restored."
      fi
    fi
  else ok "HTTP/2 is enabled (or the HTTPS block does not exist yet)"; fi
  rm -f "$H2_TMP"
fi

# ----------------------------------------------------------------- 10c. private plugin files (X-Accel-Redirect) in a file nginx tooling has already changed
if [ "$NGINX" = 1 ] && [ "$DRY_RUN" = 0 ] && [ -f "${SITE:-/nonexistent}" ]; then
  ACCEL_PREFIX="$(env_get RAVIX_ACCEL_REDIRECT_PREFIX)"; PLUGIN_DIR="$(env_get RAVIX_PLUGIN_DATA_DIR)"
  if [ -n "$ACCEL_PREFIX" ] && [ -n "$PLUGIN_DIR" ]; then
    PF_TMP="$(mktemp)"; cp "$SITE" "$PF_TMP"
    if nginx_add_plugin_files "$PF_TMP" "$ACCEL_PREFIX" "$PLUGIN_DIR"; then
      if confirm "Add the private plugin-files location (%s) to %s (a backup copy is kept)?" "$ACCEL_PREFIX" "$SITE"; then
        PF_BAK="$SITE.bak.$(date +%s)"
        run cp -a "$SITE" "$PF_BAK"
        run install -m 644 "$PF_TMP" "$SITE"
        if nginx -t >/dev/null 2>&1; then
          if have_systemd; then systemctl reload nginx; fi
          ok "The plugin-files location was added"
        else
          run cp -a "$PF_BAK" "$SITE"
          warn "nginx rejected the plugin-files location; the previous configuration was restored."
        fi
      fi
    else ok "The plugin-files location is in place (or the site file has no location / yet)"; fi
    rm -f "$PF_TMP"
  fi
fi

# ----------------------------------------------------------------- 10d. the official update files (/updates/v1/) in a file nginx tooling has already changed
if [ "$NGINX" = 1 ] && [ "$DRY_RUN" = 0 ] && [ -n "$UPDATES_DIR" ] && [ -f "${SITE:-/nonexistent}" ]; then
  UP_TMP="$(mktemp)"; cp "$SITE" "$UP_TMP"
  if nginx_add_updates "$UP_TMP" "$UPDATES_DIR"; then
    if confirm "Add the update-files location (/updates/v1/) to %s (a backup copy is kept)?" "$SITE"; then
      UP_BAK="$SITE.bak.$(date +%s)"
      run cp -a "$SITE" "$UP_BAK"
      run install -m 644 "$UP_TMP" "$SITE"
      if nginx -t >/dev/null 2>&1; then
        if have_systemd; then systemctl reload nginx; fi
        ok "The update-files location was added"
      else
        run cp -a "$UP_BAK" "$SITE"
        warn "nginx rejected the update-files location; the previous configuration was restored."
      fi
    fi
  else ok "The update-files location is in place (or the site file has no location / yet)"; fi
  rm -f "$UP_TMP"
fi

# ----------------------------------------------------------------- 11. final check
step "Final check"
if [ "$DRY_RUN" = 0 ]; then
  if have_systemd && systemctl is-active --quiet ravix.service; then
    for _ in $(seq 1 20); do
      if curl -fsS --unix-socket /run/ravix/gunicorn.sock -H "Host: $DOMAIN" -H "X-Forwarded-Proto: https" http://localhost/healthz >/dev/null 2>&1; then ok "/healthz responds"; break; fi
      sleep 1
    done
  fi
  envsh "$VENV/bin/python" manage.py ravix_preflight || warn "ravix_preflight reports errors/warnings; read the output above (a few are normal on a fresh server)."
fi
SCHEME=https; [ "$SSL" = 0 ] && [ "$NGINX" = 0 ] && SCHEME=http
INSTALLED=0
if site_installed; then INSTALLED=1; forget_install_token; fi
TOKEN="$(env_get RAVIX_INSTALL_TOKEN)"
[ -n "$TOKEN" ] || TOKEN="$(t "(in %s after a real run)" "$ENV_FILE")"
echo
printf '%s' "$B"; t "Done."; printf '%s ' "$N"; t "(%s changes applied; log: %s)" "$CHANGES" "$LOG_FILE"; echo
echo
if [ "$INSTALLED" = 1 ]; then
  t "  The site is already installed. Sign in to the panel:"; echo
  echo "      $SCHEME://$DOMAIN/panel/"
else
  t "  Last step: open the install page and enter the site name, the super admin, the language and the time zone:"; echo
  echo "      $SCHEME://$DOMAIN/install/"
  t "  Install token:  %s" "$TOKEN"; echo
  t "  (after the install that page is closed for good. Without the web: sudo -u %s ... manage.py ravix_install --help)" "$APP_USER"; echo
  t "  After installing, run “sudo ./install.sh” again (or delete the RAVIX_INSTALL_TOKEN line in %s): the token is then removed from the settings." "$ENV_FILE"; echo
fi
echo
t "  Daily backup: %s (ravix-backup.timer) — back up %s separately; it is not part of the automatic backup." "$BACKUP_DIR" "$ENV_FILE"; echo
