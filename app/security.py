"""Auth helpers: password hashing, signed sessions, CSRF, cookies."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Optional

from itsdangerous import BadSignature, URLSafeSerializer

PBKDF2_ROUNDS = 400_000
SESSION_MAX_AGE = 7 * 24 * 3600
COOKIE_NAME = "session"
CSRF_COOKIE = "csrf_token"
CSRF_FIELD = "csrf_token"


def _secret() -> str:
    key = (os.getenv("SECRET_KEY") or "").strip()
    if not key or key in {
        "CHANGE-ME-IN-PRODUCTION-USE-LONG-RANDOM",
    } or key.startswith("super-secret"):
        raise RuntimeError(
            "SECRET_KEY не задан или использует значение по умолчанию. "
            "Укажите длинную случайную строку в переменных окружения."
        )
    return key


def serializer() -> URLSafeSerializer:
    return URLSafeSerializer(_secret(), salt="analis-session")


def get_password_hash(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def _verify_pbkdf2(plain: str, hashed: str) -> bool:
    try:
        _, rounds_s, salt_hex, dk_hex = hashed.split("$", 3)
        rounds = int(rounds_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        got = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, rounds)
        return hmac.compare_digest(got, expected)
    except Exception:
        return False


def _verify_legacy_sha256(plain: str, hashed: str) -> bool:
    """Старый формат salt:sha256(salt+password) — принимаем и перехешируем."""
    try:
        salt, hash_val = hashed.split(":", 1)
        calc = hashlib.sha256((salt + plain).encode("utf-8")).hexdigest()
        return hmac.compare_digest(calc, hash_val)
    except Exception:
        return False


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not hashed_password:
        return False
    if hashed_password.startswith("pbkdf2$"):
        return _verify_pbkdf2(plain_password, hashed_password)
    if ":" in hashed_password:
        return _verify_legacy_sha256(plain_password, hashed_password)
    return False


def needs_rehash(hashed_password: str) -> bool:
    return not (hashed_password or "").startswith("pbkdf2$")


def dump_session(user_id: int) -> str:
    return serializer().dumps({"uid": int(user_id)})


def load_session(token: str) -> Optional[int]:
    if not token:
        return None
    try:
        data = serializer().loads(token)
        uid = data.get("uid") if isinstance(data, dict) else data
        return int(uid)
    except (BadSignature, TypeError, ValueError):
        return None


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def cookie_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "0").strip().lower() in ("1", "true", "yes")


def set_session_cookie(response, user_id: int) -> None:
    response.set_cookie(
        COOKIE_NAME,
        dump_session(user_id),
        httponly=True,
        samesite="lax",
        secure=cookie_secure(),
        max_age=SESSION_MAX_AGE,
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def set_csrf_cookie(response, token: str) -> None:
    response.set_cookie(
        CSRF_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(),
        max_age=SESSION_MAX_AGE,
        path="/",
    )


def csrf_from_request(request) -> str:
    """Вернуть действующий CSRF-токен (из cookie или новый)."""
    existing = request.cookies.get(CSRF_COOKIE)
    if existing and len(existing) >= 16:
        return existing
    return new_csrf_token()


def csrf_ok(request, form_token: Optional[str] = None) -> bool:
    cookie = request.cookies.get(CSRF_COOKIE) or ""
    header = request.headers.get("x-csrf-token") or ""
    supplied = form_token or header
    if not cookie or not supplied:
        return False
    return hmac.compare_digest(cookie, supplied)


# SAFE_METHODS и CSRF_EXEMPT_PATHS здесь были мёртвыми: exempt-пути хардкодятся в мидлвэре
# app/main.py (!= "/health" плюс токен-аутентифицированный /live/analyze), метод проверяет сам мидлвэр.
