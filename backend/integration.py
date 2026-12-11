"""Persist the local workbench's external API switch and generated key."""

import os
import secrets
import threading

from backend.db import connection, utc_now
from backend.secret_store import decrypt_secret, encrypt_secret


_configuration_lock = threading.Lock()


def _saved_configuration():
    with connection() as conn:
        return conn.execute("SELECT * FROM api_integration WHERE id = 1").fetchone()


def _api_key(row):
    if row and row["api_key_encrypted"]:
        return decrypt_secret(row["api_key_encrypted"])
    return os.getenv("MOFLOW_API_KEY", "").strip()


def get_api_credentials():
    row = _saved_configuration()
    key = _api_key(row)
    enabled = bool(row["enabled"]) if row else bool(key)
    return enabled and bool(key), key


def get_integration_info():
    enabled, _key = get_api_credentials()
    return {"enabled": enabled, "base_path": "/api/v1"}


def get_integration_key():
    _enabled, key = get_api_credentials()
    if not key:
        raise ValueError("尚未生成 API 密钥，请先启用 API")
    return {"api_key": key}


def set_integration_enabled(enabled):
    with _configuration_lock:
        row = _saved_configuration()
        key = _api_key(row)
        encrypted = row["api_key_encrypted"] if row else ""
        if enabled and not key:
            key = secrets.token_urlsafe(32)
            encrypted = encrypt_secret(key)
        with connection() as conn:
            conn.execute(
                """INSERT INTO api_integration (id, enabled, api_key_encrypted, updated_at)
                   VALUES (1, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET enabled = excluded.enabled,
                   api_key_encrypted = excluded.api_key_encrypted,
                   updated_at = excluded.updated_at""",
                (int(enabled), encrypted, utc_now()),
            )
    result = {"enabled": enabled, "base_path": "/api/v1"}
    if enabled:
        result["api_key"] = key
    return result
