#!/usr/bin/env bash
# Ночной бэкап БД "Системы учёта смет".
# Ставится в /etc/cron.d/smeta-backup (см. README-установка.md, п. 5).
# SQLite: онлайн-копия через sqlite3 .backup (WAL-безопасно).
#
# Установка cron вручную:
#   sudo apt-get install -y sqlite3
#   sudo cp /opt/smeta/deploy/smeta-backup.sh /usr/local/sbin/
#   sudo chmod 750 /usr/local/sbin/smeta-backup.sh
#   sudo cp /opt/smeta/deploy/smeta-backup.cron /etc/cron.d/smeta-backup
#   sudo chmod 644 /etc/cron.d/smeta-backup

set -euo pipefail

DATA_DIR="/var/lib/smeta"
BACKUP_DIR="/var/backups/smeta"
KEEP_DAYS=14

DB="$DATA_DIR/smeta.db"
mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y-%m-%d_%H%M)"
TARGET="$BACKUP_DIR/smeta-$STAMP.db"

if [[ ! -f "$DB" ]]; then
    echo "smeta-backup: БД не найдена: $DB" >&2
    exit 1
fi

if command -v sqlite3 &>/dev/null; then
    # Онлайн-копия консистентна даже при работающем сервисе
    sqlite3 "$DB" ".backup '$TARGET'"
else
    # Fallback: холодная копия на короткой остановке сервиса,
    # после копирования возвращаем сервис в исходное состояние
    WAS_ACTIVE="$(systemctl is-active smeta.service || true)"
    systemctl stop smeta.service
    cp "$DB" "$TARGET"
    if [[ "$WAS_ACTIVE" == "active" ]]; then
        systemctl start smeta.service
    fi
fi

gzip -f "$TARGET"
find "$BACKUP_DIR" -name "smeta-*.db.gz" -mtime +$KEEP_DAYS -delete
echo "smeta-backup: готово -> $TARGET.gz"
