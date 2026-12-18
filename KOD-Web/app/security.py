"""
Безопасность: Argon2id-хеши, токены сессий, CSRF и антибрутфорс (ТЗ, модуль 1).

Пароли никогда не хранятся и не возвращаются в открытом виде.
Сессионный токен живёт только в HttpOnly-cookie; в БД — его SHA-256.
"""

import hashlib
import secrets
import threading
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

SESSION_COOKIE = "smeta_session"
CSRF_HEADER = "x-csrf-token"
CSRF_FIELD = "csrf_token"
MIN_PASSWORD_LENGTH = 8

_hasher = PasswordHasher()
_failures: dict[tuple[str, str], dict] = {}
_failures_lock = threading.Lock()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def password_error(password: str) -> str | None:
    if password is None or len(password) < MIN_PASSWORD_LENGTH:
        return f"Пароль должен содержать не менее {MIN_PASSWORD_LENGTH} символов"
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_password(length: int = 10) -> str:
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def throttle_key(ip: str, username: str) -> tuple[str, str]:
    return (str(ip or ""), (username or "").strip().lower())


def lock_remaining(ip: str, username: str, max_failures: int, lock_minutes: int) -> int:
    """Сколько секунд осталось до разблокировки пары [IP + логин] (0 — не заблокирована)."""
    key = throttle_key(ip, username)
    now = time.time()
    with _failures_lock:
        entry = _failures.get(key)
        if not entry:
            return 0
        locked_until = float(entry.get("locked_until") or 0)
        if locked_until > now:
            return int(locked_until - now) + 1
        if locked_until:
            _failures.pop(key, None)
        return 0


def register_failure(
    ip: str, username: str, max_failures: int, lock_minutes: int
) -> None:
    key = throttle_key(ip, username)
    now = time.time()
    with _failures_lock:
        entry = _failures.setdefault(key, {"count": 0, "locked_until": 0.0})
        entry["count"] += 1
        if max_failures > 0 and entry["count"] >= max_failures:
            entry["locked_until"] = now + lock_minutes * 60
            entry["count"] = 0


def clear_failures(ip: str, username: str) -> None:
    with _failures_lock:
        _failures.pop(throttle_key(ip, username), None)
