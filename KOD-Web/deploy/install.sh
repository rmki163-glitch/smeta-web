#!/usr/bin/env bash
# Установка "Система учёта смет" на чистый сервер Ubuntu (nginx + uvicorn + systemd).
# Запускать с sudo: sudo bash install.sh <каталог_дистрибутива>
# Пример: sudo bash install.sh /opt/smeta-dist  ->  приложение в /opt/smeta
#
# Что делает:
#   1) apt install: python3-venv, nginx
#   2) копирует код в /opt/smeta, создаёт /var/lib/smeta (данные) и пользователя smeta
#   3) venv + pip install -r requirements.txt
#   4) /etc/smeta/smeta.env, systemd-юнит smeta.service, автозапуск
#   5) nginx-сайт на :80 (для получения TLS-сертификата certbot'ом)
#
# После установки: см. README-установка.md (certbot, смена пароля admin).

set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Запустите с sudo: sudo bash install.sh <каталог_дистрибутива>" >&2
    exit 1
fi

SRC_DIR="${1:-}"
if [[ -z "$SRC_DIR" || ! -d "$SRC_DIR" ]]; then
    echo "Использование: sudo bash install.sh <каталог_дистрибутива>" >&2
    exit 1
fi
SRC_DIR="$(cd "$SRC_DIR" && pwd)"

APP_DIR="/opt/smeta"
DATA_DIR="/var/lib/smeta"
RUN_USER="smeta"
RUN_GROUP="smeta"

echo "=== 1/6. Пакеты: python3-venv, nginx ==="
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3-venv nginx

echo "=== 2/6. Пользователь и каталоги ==="
if ! id "$RUN_USER" &>/dev/null; then
    useradd --system --home-dir "$APP_DIR" --no-create-home --shell /usr/sbin/nologin "$RUN_USER"
fi
mkdir -p "$APP_DIR" "$DATA_DIR" "$DATA_DIR/exports" "$DATA_DIR/import_tmp" /etc/smeta
cp -a "$SRC_DIR/." "$APP_DIR/"
rm -f "$APP_DIR/install.sh"
# Разворачиваем чистую БД дистрибутива в каталог данных (если данных ещё нет)
if [[ ! -f "$DATA_DIR/smeta.db" && -f "$APP_DIR/data/smeta.db" ]]; then
    cp "$APP_DIR/data/smeta.db" "$DATA_DIR/smeta.db"
    echo "  База данных развёрнута: $DATA_DIR/smeta.db"
fi
chown -R "$RUN_USER:$RUN_GROUP" "$DATA_DIR"
chmod 750 "$DATA_DIR"

echo "=== 3/6. Python-окружение ==="
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --upgrade pip
"$APP_DIR/venv/bin/pip" install -r "$APP_DIR/requirements.txt"

echo "=== 4/6. /etc/smeta/smeta.env ==="
sed -e "s|__DATA_DIR__|$DATA_DIR|g" "$APP_DIR/deploy/smeta.env.example" > /etc/smeta/smeta.env
chmod 640 /etc/smeta/smeta.env
chown root:"$RUN_GROUP" /etc/smeta/smeta.env

echo "=== 5/6. systemd-сервис smeta.service ==="
sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__DATA_DIR__|$DATA_DIR|g" -e "s|__RUN_USER__|$RUN_USER|g" \
    "$APP_DIR/deploy/smeta.service" > /etc/systemd/system/smeta.service
chmod 644 /etc/systemd/system/smeta.service
# Код должен принадлежать пользователю сервиса (защита от записи посторонними)
chown -R "$RUN_USER:$RUN_GROUP" "$APP_DIR"
systemctl daemon-reload
systemctl enable --now smeta.service
systemctl --no-pager --full status smeta.service | head -20 || true

echo "=== 6/6. nginx (порт 80, пока без TLS) ==="
sed -e "s|__DATA_DIR__|$DATA_DIR|g" "$APP_DIR/deploy/nginx-smeta.conf" > /etc/nginx/sites-available/smeta
ln -sf /etc/nginx/sites-available/smeta /etc/nginx/sites-enabled/smeta
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo
echo "Установка завершена."
echo "Лог первого запуска (там временный пароль admin): journalctl -u smeta.service -n 50 --no-pager"
echo "Проверка: curl -s http://127.0.0.1:8000/api/health  и  curl -sk https://127.0.0.1/api/health -H 'Host: localhost' || true"
echo "Дальше: TLS через certbot --nginx, см. README-установка.md."
