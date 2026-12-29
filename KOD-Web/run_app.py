"""
Точка входа для упакованного приложения.
Запускает FastAPI сервер через Uvicorn.
При первом запуске на новом компьютере сам разворачивает базу данных
(копирует чистую базу с каталогом тарифа из дистрибутива) и открывает браузер.
Путь к данным (БД, exports/) берётся из app.config и учитывает SMETA_DATA_DIR.
"""

import sys
import os
import shutil
import webbrowser
import multiprocessing

import uvicorn

# Консоль в UTF-8, чтобы кириллица не ломалась
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Пути: в упакованном виде ресурсы — в _MEIPASS, данные — по SMETA_DATA_DIR/рядом с .exe
if getattr(sys, "frozen", False):
    BASE_DIR = sys._MEIPASS
    APP_ROOT = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    APP_ROOT = BASE_DIR

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

from app.config import DATA_DIR  # noqa: E402

DB_PATH = str(DATA_DIR / "smeta.db")

PORT = int(os.environ.get("SMETA_PORT", "8000"))
HOST = os.environ.get("SMETA_HOST", "127.0.0.1")
OPEN_BROWSER = os.environ.get("SMETA_NO_BROWSER", "").lower() not in ("1", "true", "yes")


def bootstrap_database():
    """При первом запуске разворачивает базу: копирует чистую базу из дистрибутива,
    создаёт недостающие таблицы и заполняет каталог тарифа из Excel-файлов."""
    if not os.path.exists(DB_PATH):
        if getattr(sys, "frozen", False):
            bundled = os.path.join(BASE_DIR, "smeta_clean.db")
        else:
            # Серверный/dev режим: чистая БД лежит в data/ дистрибутива
            bundled = os.path.join(BASE_DIR, "data", "smeta.db")
        if os.path.exists(bundled):
            shutil.copy2(bundled, DB_PATH)
            print(f"  База данных развёрнута: {DB_PATH}")

    from app.db import Base, engine, SessionLocal
    import app.models  # noqa: F401 — регистрация всех моделей

    Base.metadata.create_all(bind=engine)

    # Справочники: при пустой базе создаются базовые НДС/единицы/типы работ
    from app.services.reference_data import seed_reference_data

    # Каталог тарифа: при первом запуске импортируется из Excel дистрибутива
    from app.models import Tarif
    from app.services.auth_service import ensure_default_admin
    from app.services.tarif_import import ensure_tarif_imported

    db = SessionLocal()
    try:
        seeded = seed_reference_data(db)
        if any(seeded.values()):
            print(f"  Справочники заполнены: {seeded}")
        admin, password = ensure_default_admin(db)
        if admin is not None and password:
            # Однократная выдача временного пароля в консоль (ТЗ, п. 1.5);
            # в журналы пароль не пишется
            print("=" * 60)
            print("  Создан первый администратор.")
            print(f"  Логин: {admin.username}")
            print(f"  Временный пароль: {password}")
            print("  При первом входе система потребует сменить пароль.")
            print("=" * 60)
        if db.query(Tarif).count() == 0:
            bundled_files = []
            for file_name, title in (
                ("tarif_smr.xlsx", "Тариф СМР (строительно-монтажные работы)"),
                ("tarif_inj.xlsx", "Тариф ИНЖ (инженерные работы)"),
            ):
                bundled_path = os.path.join(BASE_DIR, file_name)
                if not os.path.exists(bundled_path):
                    continue
                bundled_files.append((bundled_path, title))

            if bundled_files:
                print("  Каталог тарифа пуст — импорт из Excel-файлов дистрибутива.")
                print("  (при первом запуске это занимает около минуты)")
                ensure_tarif_imported(db, bundled_files)
            else:
                print("  ВНИМАНИЕ: тариф пуст, Excel-файлы в дистрибутив не упакованы!")
    finally:
        db.close()


def open_browser_when_ready():
    """Открывает браузер, как только сервер начнёт отвечать
    (при первом запуске импорт тарифа может занять около минуты).
    Отключается переменной SMETA_NO_BROWSER=1 (режим сервера)."""
    if not OPEN_BROWSER:
        return

    import time
    import urllib.request
    from threading import Thread

    def worker():
        url = f"http://127.0.0.1:{PORT}/api/health"
        deadline = time.time() + 600
        while time.time() < deadline:
            try:
                urllib.request.urlopen(url, timeout=1)
                webbrowser.open(f"http://127.0.0.1:{PORT}")
                return
            except Exception:
                time.sleep(0.5)

    Thread(target=worker, daemon=True).start()


def main():
    print("============================================================")
    print("  Система учёта смет - запуск...")
    print("============================================================")
    print(f"  База данных: {DB_PATH}")
    print(f"  Адрес: http://{HOST}:{PORT}" + ("  (браузер не открывается: SMETA_NO_BROWSER)" if not OPEN_BROWSER else ""))
    print("============================================================")
    print()

    bootstrap_database()

    # Запуск браузера в фоне, как только сервер ответит
    open_browser_when_ready()

    from app.main import app  # noqa: E402

    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
