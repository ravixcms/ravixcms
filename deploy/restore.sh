#!/usr/bin/env bash
# Restore a checksummed PostgreSQL backup. Stop the app and background writers first.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/_legacy.sh"
. "$HERE/_envfile.sh"
ENV_FILE="$(rav_env_file)"
rav_load_env "$ENV_FILE"
rav_legacy_vars

export RAVIX_RESTORE_ENV_FILE="$ENV_FILE"
export RAVIX_RESTORE_MEDIA="${MEDIA_DIR:-$(rav_path /srv/ravix/media)}"
export RAVIX_RESTORE_PRIVATE="${SHOP_PRIVATE_ROOT:-${RAVIX_SHOP_PRIVATE_ROOT:-$(rav_path /srv/ravix/app/shop_private)}}"
export RAVIX_RESTORE_PLUGIN_DATA="${RAVIX_PLUGIN_DATA_DIR:-$(rav_path /srv/ravix/app/plugin_data)}"
export RAVIX_RESTORE_PLUGINS="${RAVIX_PLUGIN_INSTALL_DIR:-$(rav_path /srv/ravix/app/plugins_installed)}"
export RAVIX_RESTORE_THEMES="${RAVIX_THEME_INSTALL_DIR:-$(rav_path /srv/ravix/app/themes_installed)}"
export RAVIX_RESTORE_PLUGIN_BACKUPS="${RAVIX_PLUGIN_BACKUP_DIR:-$(rav_path /srv/ravix/app/plugin_backups)}"
export RAVIX_RESTORE_REGISTRY="${RAVIX_REGISTRY_STORAGE:-$(rav_path /srv/ravix/app/registry_packages)}"
if [ -n "${DATABASE_URL:-}" ]; then
  . "$HERE/_pgenv.sh"
fi
exec python3 "$HERE/restore_backup.py" "$@"
