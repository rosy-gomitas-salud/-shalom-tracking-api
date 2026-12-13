"""Persistencia PostgreSQL para Shalom Tracking API.

El esquema es idempotente y se inicializa al arrancar. Los secretos nunca se registran.
"""
from __future__ import annotations

import logging
from typing import Any

import asyncpg

log = logging.getLogger("app.database")

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_users (
    id BIGSERIAL PRIMARY KEY,
    username TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    permissions TEXT[] NOT NULL DEFAULT ARRAY['rastreo']::TEXT[],
    rate_limit INTEGER NOT NULL DEFAULT 60 CHECK (rate_limit BETWEEN 1 AND 600),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    last_used_at TIMESTAMPTZ,
    usage_count BIGINT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_api_users_active_expiry ON api_users (active, expires_at);

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    client_name TEXT,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_events_created_at ON audit_events (created_at DESC);
CREATE INDEX IF NOT EXISTS ix_audit_events_client_created ON audit_events (client_name, created_at DESC);

CREATE TABLE IF NOT EXISTS tracking_jobs (
    id TEXT PRIMARY KEY,
    client_name TEXT NOT NULL,
    status TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_tracking_jobs_client_created ON tracking_jobs (client_name, created_at DESC);

CREATE TABLE IF NOT EXISTS tracking_items (
    id BIGSERIAL PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES tracking_jobs(id) ON DELETE CASCADE,
    order_number TEXT NOT NULL,
    order_code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE(job_id, order_number, order_code)
);

CREATE TABLE IF NOT EXISTS registration_jobs (
    id TEXT PRIMARY KEY,
    client_name TEXT NOT NULL,
    status TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS registration_items (
    id BIGSERIAL PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES registration_jobs(id) ON DELETE CASCADE,
    dni TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    payload JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS webhook_configs (
    client_name TEXT PRIMARY KEY,
    target_url TEXT NOT NULL,
    secret TEXT NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    event_types TEXT[] NOT NULL DEFAULT ARRAY['tracking.updated']::TEXT[],
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id BIGSERIAL PRIMARY KEY,
    client_name TEXT NOT NULL,
    event_id TEXT NOT NULL,
    target_url TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    UNIQUE(client_name, event_id)
);
CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_due ON webhook_deliveries (status, next_attempt_at);
"""

class Database:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool: asyncpg.Pool | None = None

    async def open(self) -> None:
        self.pool = await asyncpg.create_pool(
            self.dsn, min_size=1, max_size=3, command_timeout=10,
            server_settings={"application_name": "shalom-tracking-api"},
        )
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA)
        log.info("PostgreSQL conectado y esquema verificado")

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()
            self.pool = None

    async def ping(self) -> bool:
        if not self.pool:
            return False
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT 1") == 1

    async def audit(self, client: str | None, method: str, path: str,
                    status: int, duration_ms: int) -> None:
        if not self.pool or path in {"/health", "/readyz"}:
            return
        try:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO audit_events
                    (client_name, method, path, status_code, duration_ms)
                    VALUES ($1, $2, $3, $4, $5)""",
                    client, method, path[:500], status, max(0, duration_ms),
                )
        except Exception:
            log.exception("No se pudo guardar el evento de auditoría")


    async def create_api_user(self, username: str, key_hash: str, days: int, rate_limit: int) -> dict[str, Any]:
        if not self.pool:
            raise RuntimeError("Persistencia no configurada")
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO api_users (username, key_hash, expires_at, rate_limit)
                VALUES ($1, $2, now() + ($3 * interval '1 day'), $4)
                RETURNING id, username, permissions, rate_limit, created_at, expires_at, active, usage_count""",
                username, key_hash, days, rate_limit,
            )
            return dict(row)

    async def list_api_users(self) -> list[dict[str, Any]]:
        if not self.pool:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, username, left(key_hash, 10) AS key_hint, permissions,
                rate_limit, created_at, expires_at, active, last_used_at, usage_count,
                (active AND expires_at > now()) AS valid
                FROM api_users ORDER BY created_at DESC"""
            )
            return [dict(r) for r in rows]

    async def api_users_exist(self) -> bool:
        if not self.pool:
            return False
        async with self.pool.acquire() as conn:
            return bool(await conn.fetchval("SELECT EXISTS(SELECT 1 FROM api_users)"))

    async def authenticate_api_user(self, key_hash: str) -> dict[str, Any] | None:
        if not self.pool:
            return None
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """UPDATE api_users SET last_used_at=now(), usage_count=usage_count+1
                WHERE key_hash=$1 AND active=TRUE AND expires_at>now()
                RETURNING username, permissions, rate_limit""",
                key_hash,
            )
            return dict(row) if row else None

    async def update_api_user(self, user_id: int, days: int | None = None,
                              active: bool | None = None) -> bool:
        if not self.pool:
            return False
        async with self.pool.acquire() as conn:
            if days is not None:
                result = await conn.execute(
                    """UPDATE api_users SET expires_at=now()+($2 * interval '1 day'), active=TRUE
                    WHERE id=$1""", user_id, days
                )
            else:
                result = await conn.execute(
                    "UPDATE api_users SET active=$2 WHERE id=$1", user_id, active
                )
            return result.endswith("1")

    async def recent_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self.pool:
            return []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT created_at, client_name, method, path, status_code, duration_ms
                FROM audit_events ORDER BY id DESC LIMIT $1""", min(max(limit, 1), 500)
            )
            return [dict(r) for r in rows]
