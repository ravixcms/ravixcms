#!/usr/bin/env bash
# پشتیبان‌گیری از PostgreSQL + فایل‌های ضروری (media، فایل‌های دیجیتال فروشگاه، افزونه‌های نصب‌شده، مخزن). کد برنامه از مخزن کد بازیابی می‌شود.
# اجرا: sudo -u ravix /srv/ravix/app/deploy/backup.sh      تنظیمات از /etc/ravix/ravix.env خوانده می‌شود.
# خروجی: BACKUP_DIR/ravix-YYYYmmdd-HHMMSS.{dump,media.tar.gz,shop_private.tar.gz,...} + .sha256 (فهرست هش برای تأیید سلامت هنگام بازیابی)
# ⚠ فایل تنظیمات (/etc/ravix/ravix.env) و کلیدها (DJANGO_SECRET_KEY، RAVIX_SECRETS_KEY) عمداً در این پشتیبان نیستند؛ جداگانه و رمزنگاری‌شده نگه دارید.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/_legacy.sh"
. "$(dirname "${BASH_SOURCE[0]}")/_envfile.sh"
ENV_FILE="$(rav_env_file)"
rav_load_env "$ENV_FILE"   # خواندن تحت‌اللفظی، نه source (مقدار بدون گیومه با < > نمی‌شکند)
rav_legacy_vars
: "${DATABASE_URL:?DATABASE_URL تنظیم نشده}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$(rav_path /var/backups/ravix)}"
MEDIA_DIR="${MEDIA_DIR:-$(rav_path /srv/ravix/media)}"
KEEP_COUNT="${KEEP_COUNT:-7}"   # تعداد پشتیبانِ کامل که نگه داشته می‌شود (۷ پشتیبان آخر)
case "$KEEP_COUNT" in ''|*[!0-9]*|0) echo "KEEP_COUNT باید عدد صحیح ≥ 1 باشد (مقدار: $KEEP_COUNT)" >&2; exit 1;; esac
umask 077
mkdir -p "$BACKUP_DIR"
STATE="$(python3 "$HERE/restore_guard.py" --state-root)"
if [ -n "$STATE" ]; then
  exec 9<"$STATE"
  python3 "$HERE/restore_guard.py" --backup
  if [ "$HERE" = /app/deploy ]; then
    python3 "$HERE/media_layout.py" --check
  fi
fi
. "$HERE/_pgenv.sh"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$BACKUP_DIR/ravix-$STAMP"
FILES=()
pg_dump --format=custom --no-owner --file="$OUT.dump"
pg_restore --list "$OUT.dump" >/dev/null          # فایل دامپ قابل‌خواندن است
FILES+=("$OUT.dump")
pack() {  # pack <پوشه> <پسوند>
  if [ -d "$1" ]; then tar -czf "$OUT.$2.tar.gz" -C "$(dirname "$1")" "$(basename "$1")"; tar -tzf "$OUT.$2.tar.gz" >/dev/null; FILES+=("$OUT.$2.tar.gz"); fi
}
pack "$MEDIA_DIR" media
pack "${SHOP_PRIVATE_ROOT:-${RAVIX_SHOP_PRIVATE_ROOT:-$(rav_path /srv/ravix/app/shop_private)}}" shop_private
pack "${RAVIX_PLUGIN_DATA_DIR:-$(rav_path /srv/ravix/app/plugin_data)}" plugin_data
pack "${RAVIX_PLUGIN_INSTALL_DIR:-$(rav_path /srv/ravix/app/plugins_installed)}" plugins_installed
pack "${RAVIX_PLUGIN_BACKUP_DIR:-$(rav_path /srv/ravix/app/plugin_backups)}" plugin_backups
pack "${RAVIX_THEME_INSTALL_DIR:-$(rav_path /srv/ravix/app/themes_installed)}" themes_installed   # قالب‌های نصب‌شده از پنل
pack "${RAVIX_REGISTRY_STORAGE:-$(rav_path /srv/ravix/app/registry_packages)}" registry
( cd "$BACKUP_DIR" && sha256sum "${FILES[@]##*/}" > "ravix-$STAMP.sha256" )
# نگهداری: فقط پشتیبان‌های «کامل» (دارای .sha256) شمرده می‌شوند و KEEP_COUNT تای آخر می‌مانند؛ بقیه پاک می‌شوند.
# (اجرای ناقصِ شکست‌خورده جای پشتیبان سالم را نمی‌گیرد؛ بقایای ناقص بیش از ۱ روز قدیمی پاک می‌شوند.)
# حذف فقط پس از موفقیت این اجرا انجام می‌شود (بالا set -e است).
mapfile -t DONE < <(cd "$BACKUP_DIR" && find . -maxdepth 1 -name 'ravi[nx]-????????-??????.sha256' -printf '%f\n' 2>/dev/null | sed 's/\.sha256$//' | sort -r)
if [ "${#DONE[@]}" -gt "$KEEP_COUNT" ]; then
  for old in "${DONE[@]:$KEEP_COUNT}"; do rm -f -- "$BACKUP_DIR/$old".*; done
fi
for f in "$BACKUP_DIR"/ravi[nx]-????????-??????.*; do
  [ -e "$f" ] || continue
  b="$(basename "$f")"; stamp="${b%%.*}"
  [ -e "$BACKUP_DIR/$stamp.sha256" ] || find "$f" -maxdepth 0 -mtime +0 -delete   # ناقص و قدیمی‌تر از ۱ روز
done
echo "OK: $OUT.dump (+ $((${#FILES[@]} - 1)) آرشیو فایل)"
