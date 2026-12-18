# Установка «Система учёта смет» на сервер (Ubuntu 22.04/24.04)

Архитектура по ТЗ (вариант A): **nginx (:80/:443, TLS) → 127.0.0.1:8000 (uvicorn, 1 процесс) → SQLite**.
Порт 8000 слушается только на localhost, наружу закрыт. Данные — в `/var/lib/smeta`.

## Состав дистрибутива

```
app/, static/          — код приложения (FastAPI)
run_app.py             — точка входа (bootstrap: схема БД, admin, импорт тарифа)
requirements.txt       — серверные зависимости (без pyinstaller)
smeta_template.xlsx    — шаблон Excel-экспорта (читается из корня кода)
tarif_smr.xlsx         — тариф СМР (импортируется при первом старте, если тариф пуст)
tarif_inj.xlsx         — тариф ИНЖ (аналогично)
data/smeta.db          — чистая БД схемы v5 (users=0, тариф=0)
deploy/                — install.sh, systemd, nginx, env, бэкап
README-установка.md    — этот файл
```

`run_app.py` ищет тарифные Excel в **корне дистрибутива** (рядом с `run_app.py`) —
при первом старте сам импортирует их в пустой каталог тарифа (≈1 минута).

## 1. Загрузка на сервер

```
scp smeta-dist.tar.gz user@SERVER:/tmp/
ssh user@SERVER
tar -xzf /tmp/smeta-dist.tar.gz -C /tmp/smeta-dist
```

## 2. Установка (nginx + uvicorn + systemd)

```
cd /tmp/smeta-dist
sudo bash deploy/install.sh /tmp/smeta-dist
```

Скрипт: ставит `python3-venv` и `nginx`; создаёт системного пользователя `smeta`;
копирует код в `/opt/smeta`; создаёт `/var/lib/smeta` (данные: БД, exports/, import_tmp/);
делает venv и `pip install -r requirements.txt`; кладёт `/etc/smeta/smeta.env`
(из `deploy/smeta.env.example`: `SMETA_DATA_DIR=/var/lib/smeta`, `SMETA_COOKIE_SECURE=`
(пока нет HTTPS; поставить `=1` после certbot), `SMETA_NO_BROWSER=1`,
`SMETA_HOST=127.0.0.1`, `SMETA_PORT=8000`, `DEBUG=`); ставит
`/etc/systemd/system/smeta.service` (unit выполняет `/opt/smeta/venv/bin/python run_app.py`
под пользователем `smeta`); включает автозапуск; настраивает nginx-сайт на :80
(лимит загрузки 55M, проксирование на 127.0.0.1:8000) и убирает default-сайт.

## 3. Первый запуск и пароль администратора

```
journalctl -u smeta.service -n 60 --no-pager
```

В логе будет блок «Создан первый администратор» — **логин admin и временный пароль
печатается однократно в консоль** (в журналы/БД не попадает). Пароль сохраните и
войдите на `http://SERVER_IP/` — система потребует сменить пароль при первом входе.

Первый запуск дольше обычного: если каталог тарифа пуст, `run_app.py` импортирует
его из `tarif_smr.xlsx`/`tarif_inj.xlsx` (≈1 минута). Прогресс — в том же логе.

## 4. Домен и TLS (Let's Encrypt)

Если есть домен, направьте A-запись на IP сервера и дождитесь DNS, затем:

```
sudo apt-get install -y certbot python3-certbot-nginx
sudo certbot --nginx -d ВАШ-ДОМЕН --redirect --agree-tos -m ВАШ-EMAIL --no-eff-email
```

`certbot` сам добавит :443 с сертификатом и редирект 80→443. Продление — автоматически
(systemd-timer `certbot.timer`). Файл `deploy/nginx-smeta.conf` уже содержит ACME-location
и безопасные заголовки; TLS добавит certbot.

Без домена (работа по IP, HTTP): вход работает уже после шага 2 по `http://134.0.112.99/`.
Ограничение: трафик без шифрования — пароль передаётся в открытом виде, поэтому
рекомендуется ограничить доступ (ufw allowlist по IP офиса, см. раздел 8).
После появления домена выполните certbot (команды выше) и обязательно включите
`SMETA_COOKIE_SECURE=1` в `/etc/smeta/smeta.env` (`sudo systemctl restart smeta.service`).

## 5. Бэкап (рекомендуется включить сразу)

```
sudo apt-get install -y sqlite3
sudo cp /opt/smeta/deploy/smeta-backup.sh /usr/local/sbin/
sudo chmod 750 /usr/local/sbin/smeta-backup.sh
sudo cp /opt/smeta/deploy/smeta-backup.cron /etc/cron.d/smeta-backup
sudo chmod 644 /etc/cron.d/smeta-backup
```

Каждый день в 03:10 — онлайн-копия (`sqlite3 .backup`, WAL-безопасно) в
`/var/backups/smeta`, сжатие gzip, хранение 14 дней. Лог: `/var/log/smeta-backup.log`.

## 6. Обновление приложения

```
sudo systemctl stop smeta.service
# распаковать новый дистрибутив в /tmp/smeta-dist-new
sudo rsync -a --delete --exclude venv --exclude data /tmp/smeta-dist-new/ /opt/smeta/
sudo chown -R smeta:smeta /opt/smeta
sudo systemctl start smeta.service
journalctl -u smeta.service -n 30 --no-pager
```

Данные (БД, exports) живут в `/var/lib/smeta` и при обновлении не трогаются;
схема БД доводится до актуальной версии автоматически при старте (`ensure_schema`).

## 7. Перенос существующей базы (если нужно)

Остановите сервис, скопируйте рабочую `smeta.db` в `/var/lib/smeta/smeta.db`
(вместе с `-wal`/`-shm`, если есть), верните владельца `smeta:smeta`, запустите сервис.
Схема будет доведена до v5 автоматически.

## 8. Эксплуатация

```
systemctl status smeta.service        # состояние
journalctl -u smeta.service -f        # логи
sudo systemctl restart smeta.service  # перезапуск
ss -tlnp | grep 8000                  # проверить: слушает только 127.0.0.1:8000
```

Безопасность (по ТЗ): приложение доступно только через nginx; порт 8000 — localhost;
рекомендуется ограничить доступ на уровне firewall/VPN (ufw, allowlist по IP офиса).

## 9. Проверка после установки

```
curl -s http://127.0.0.1:8000/api/health     # должен ответить 127.0.0.1:8000
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1/   # nginx -> 200/302
```
