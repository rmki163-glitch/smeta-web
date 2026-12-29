"""
Версионирование схемы SQLite через PRAGMA user_version.

Миграции идемпотентны: на существующей базе досоздаются только недостающие
индексы и колонки, повторный запуск ничего не меняет. Новые версии оформляются
отдельным блоком в ensure_schema с увеличением SCHEMA_VERSION.
"""

import logging

from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 7

_INDEXES_V1 = (
    "CREATE INDEX IF NOT EXISTS idx_smeta_item_order ON smeta_items (smeta_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS idx_smeta_cost_smeta ON smeta_costs (smeta_id)",
    "CREATE INDEX IF NOT EXISTS idx_smeta_approval_smeta ON smeta_approvals (smeta_id)",
    "CREATE INDEX IF NOT EXISTS idx_smeta_dogovor ON smeta (dogovor_id)",
    "CREATE INDEX IF NOT EXISTS idx_tarif_contract ON tarif (contract_number)",
)

_UNIQUE_TARIF_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_tarif_contract_line ON tarif (contract_number, catalog_line)"
)

_INDEXES_V2 = (
    "CREATE INDEX IF NOT EXISTS idx_smeta_created_by ON smeta (created_by)",
    "CREATE INDEX IF NOT EXISTS idx_user_sessions_user ON user_sessions (user_id)",
)

_CREATE_USERS_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER NOT NULL PRIMARY KEY,
    username VARCHAR(50) NOT NULL,
    full_name VARCHAR(200) NOT NULL DEFAULT '',
    role VARCHAR(20) NOT NULL DEFAULT 'engineer',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    password_hash VARCHAR(255) NOT NULL,
    must_change_password BOOLEAN NOT NULL DEFAULT 1,
    email VARCHAR(200),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    last_login_at DATETIME
)
"""

_CREATE_USER_SESSIONS_SQL = """
CREATE TABLE IF NOT EXISTS user_sessions (
    id INTEGER NOT NULL PRIMARY KEY,
    token_hash VARCHAR(64) NOT NULL,
    user_id INTEGER REFERENCES users (id) ON DELETE CASCADE,
    csrf_token VARCHAR(64) NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    last_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NOT NULL
)
"""


def get_schema_version(conn) -> int:
    return int(conn.execute(text("PRAGMA user_version")).scalar() or 0)


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name"),
        {"name": name},
    ).first()
    return row is not None


def _has_duplicate_tarif_rows(conn) -> bool:
    row = conn.execute(
        text(
            "SELECT 1 FROM tarif GROUP BY contract_number, catalog_line "
            "HAVING COUNT(*) > 1 LIMIT 1"
        )
    ).first()
    return row is not None


def _apply_v1(conn) -> None:
    for sql in _INDEXES_V1:
        conn.execute(text(sql))

    if _has_duplicate_tarif_rows(conn):
        logger.warning(
            "В каталоге тарифа есть дубли (договор, № строки) — уникальный индекс не создан, используется обычный"
        )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS idx_tarif_contract_line ON tarif (contract_number, catalog_line)")
        )
        return None

    conn.execute(text(_UNIQUE_TARIF_SQL))
    return None


def _apply_v2(conn) -> None:
    """Пользователи, серверные сессии и автор сметы."""
    conn.execute(text(_CREATE_USERS_SQL))
    conn.execute(text(_CREATE_USER_SESSIONS_SQL))
    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users (username)")
    )

    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ix_user_sessions_token_hash ON user_sessions (token_hash)")
    )

    smeta_columns = {
        row[1] for row in conn.execute(text("PRAGMA table_info(smeta)")).fetchall()
    }

    if "created_by" not in smeta_columns:
        conn.execute(
            text("ALTER TABLE smeta ADD COLUMN created_by INTEGER REFERENCES users(id)")
        )

    for sql in _INDEXES_V2:
        conn.execute(text(sql))
    return None


_CREATE_TARIF_VERSIONS_SQL = """
CREATE TABLE IF NOT EXISTS tarif_versions (
    id INTEGER NOT NULL PRIMARY KEY,
    contract_number VARCHAR(100),
    dogovor_id INTEGER REFERENCES dogovory (id),
    zakazchik_id INTEGER REFERENCES zakazchiki (id),
    nds_rate_id INTEGER REFERENCES nds_rates (id),
    file_name VARCHAR(255),
    positions_count INTEGER DEFAULT 0,
    is_archived BOOLEAN NOT NULL DEFAULT 0,
    archived_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    created_by INTEGER REFERENCES users (id)
)
"""


def _apply_v3(conn) -> None:
    """Базы расценок (версии каталога) и блокировка смет по архивным базам."""
    conn.execute(text(_CREATE_TARIF_VERSIONS_SQL))
    for sql in (
        "CREATE INDEX IF NOT EXISTS idx_tarif_versions_contract ON tarif_versions (contract_number)",
        "CREATE INDEX IF NOT EXISTS idx_tarif_versions_dogovor ON tarif_versions (dogovor_id)",
        "CREATE INDEX IF NOT EXISTS idx_tarif_versions_archived ON tarif_versions (is_archived)",
    ):
        conn.execute(text(sql))

    tarif_columns = {
        row[1] for row in conn.execute(text("PRAGMA table_info(tarif)")).fetchall()
    }

    if "version_id" not in tarif_columns:
        conn.execute(
            text("ALTER TABLE tarif ADD COLUMN version_id INTEGER REFERENCES tarif_versions(id)")
        )

    conn.execute(
        text("CREATE INDEX IF NOT EXISTS idx_tarif_version ON tarif (version_id)")
    )

    smeta_columns = {
        row[1] for row in conn.execute(text("PRAGMA table_info(smeta)")).fetchall()
    }

    if "is_locked" not in smeta_columns:
        conn.execute(
            text("ALTER TABLE smeta ADD COLUMN is_locked BOOLEAN NOT NULL DEFAULT 0")
        )

    unassigned = (
        conn.execute(
            text("SELECT COUNT(*) FROM tarif WHERE version_id IS NULL")
        ).scalar()
        or 0
    )
    if unassigned:
        numbers = [
            row[0] or "" for row in conn.execute(
                text("SELECT DISTINCT contract_number FROM tarif WHERE version_id IS NULL")
            ).fetchall()
        ]
        for number in numbers:
            dogovor_id = None
            if _table_exists(conn, "dogovory"):
                dogovor_id = conn.execute(
                    text("SELECT id FROM dogovory WHERE number = :number LIMIT 1"),
                    {"number": number},
                ).scalar()
            result = conn.execute(
                text(
                    "INSERT INTO tarif_versions (contract_number, dogovor_id, file_name, positions_count, is_archived, created_at) "
                    "VALUES (:number, :dogovor_id, :file_name, "
                    "(SELECT COUNT(*) FROM tarif WHERE version_id IS NULL "
                    "AND COALESCE(contract_number, '') = :number), 0, CURRENT_TIMESTAMP)"
                ),
                {
                    "number": number,
                    "dogovor_id": dogovor_id,
                    "file_name": "Каталог до введения баз расценок",
                },
            )
            conn.execute(
                text(
                    "UPDATE tarif SET version_id = :version_id WHERE version_id IS NULL "
                    "AND COALESCE(contract_number, '') = :number"
                ),
                {"version_id": result.lastrowid, "number": number},
            )

    conn.execute(text("DROP INDEX IF EXISTS ux_tarif_contract_line"))
    has_duplicates = conn.execute(
        text(
            "SELECT 1 FROM tarif GROUP BY version_id, contract_number, catalog_line "
            "HAVING COUNT(*) > 1 LIMIT 1"
        )
    ).first()
    if has_duplicates:
        logger.warning(
            "В каталоге тарифа есть дубли внутри базы — уникальный индекс не создан, используется обычный"
        )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS idx_tarif_version_line ON tarif (version_id, contract_number, catalog_line)")
        )
        return None

    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ux_tarif_version_line ON tarif (version_id, contract_number, catalog_line)")
    )
    return None


_CREATE_USER_STORES_SQL = """
CREATE TABLE IF NOT EXISTS user_stores (
    id INTEGER NOT NULL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    zakazchik_id INTEGER NOT NULL REFERENCES zakazchiki (id) ON DELETE CASCADE
)
"""


def _apply_v4(conn) -> None:
    """Магазины, доступные инженеру (ограничение списка и работы со сметами)."""
    conn.execute(text(_CREATE_USER_STORES_SQL))
    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ux_user_store ON user_stores (user_id, zakazchik_id)")
    )

    conn.execute(
        text("CREATE INDEX IF NOT EXISTS idx_user_store_user ON user_stores (user_id)")
    )
    return None


def _apply_v5(conn) -> None:
    """Индекс по сроку действия сессий: быстрая очистка истёкших записей."""
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS idx_user_sessions_expires ON user_sessions (expires_at)")
    )
    return None


def _apply_v6(conn) -> None:
    """Импортированные сметы: флаг для доступа инженеров магазина."""
    smeta_columns = {
        row[1] for row in conn.execute(text("PRAGMA table_info(smeta)")).fetchall()
    }
    if "is_imported" not in smeta_columns:
        conn.execute(
            text("ALTER TABLE smeta ADD COLUMN is_imported BOOLEAN NOT NULL DEFAULT 0")
        )
    return None


_CREATE_CATALOG_GROUPS_SQL = """
CREATE TABLE IF NOT EXISTS catalog_groups (
    id INTEGER NOT NULL PRIMARY KEY,
    code VARCHAR(100) NOT NULL,
    name VARCHAR(255),
    is_active BOOLEAN NOT NULL DEFAULT 1
)
"""

_CREATE_ZAKAZCHIK_CATALOG_GROUPS_SQL = """
CREATE TABLE IF NOT EXISTS zakazchik_catalog_groups (
    zakazchik_id INTEGER NOT NULL REFERENCES zakazchiki (id) ON DELETE CASCADE,
    catalog_group_id INTEGER NOT NULL REFERENCES catalog_groups (id) ON DELETE CASCADE,
    PRIMARY KEY (zakazchik_id, catalog_group_id)
)
"""


def _apply_v7(conn) -> None:
    """Группы доступа каталога (п.B1 ТЗ 27.12): справочник кодов + связь
    многие-ко-многим с заказчиками. Автозаполнение кодами из АКТИВНОЙ
    версии тарифа (NULL/пустые пропускаются). Идемпотентно."""
    conn.execute(text(_CREATE_CATALOG_GROUPS_SQL))
    conn.execute(text(_CREATE_ZAKAZCHIK_CATALOG_GROUPS_SQL))
    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ux_catalog_group_code ON catalog_groups (code)")
    )

    # Автозаполнение: коды групп активных (не архивных) версий тарифа
    conn.execute(
        text(
            "INSERT OR IGNORE INTO catalog_groups (code, name, is_active) "
            "SELECT DISTINCT t.catalog_group, NULL, 1 "
            "FROM tarif t "
            "WHERE t.catalog_group IS NOT NULL AND TRIM(t.catalog_group) != '' "
            "AND EXISTS ("
            "  SELECT 1 FROM tarif_versions tv "
            "  WHERE tv.id = t.version_id AND tv.is_archived = 0)"
        )
    )
    return None


def ensure_schema(engine: Engine) -> int:
    """Доводит схему базы до SCHEMA_VERSION. Возвращает итоговую версию."""
    with engine.begin() as conn:
        version = get_schema_version(conn)
        if version >= SCHEMA_VERSION:
            return version
        if version < 1:
            _apply_v1(conn)
            version = 1
        if version < 2:
            _apply_v2(conn)
            version = 2
        if version < 3:
            _apply_v3(conn)
            version = 3
        if version < 4:
            _apply_v4(conn)
            version = 4
        if version < 5:
            _apply_v5(conn)
            version = 5
        if version < 6:
            _apply_v6(conn)
            version = 6
        if version < 7:
            _apply_v7(conn)
            version = 7
        conn.execute(text(f"PRAGMA user_version = {version}"))
        logger.info("Схема БД обновлена до версии %s", version)
        return version
