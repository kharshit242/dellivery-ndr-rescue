from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db.models import Base

logger = logging.getLogger("dellivery.db")


def _prepare_db_config(raw_url: str) -> tuple[str, dict]:
    if raw_url.startswith("postgresql://"):
        raw_url = raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif raw_url.startswith("postgres://"):
        raw_url = raw_url.replace("postgres://", "postgresql+asyncpg://", 1)

    if not raw_url.startswith("postgresql+asyncpg://"):
        return raw_url, {"pool_pre_ping": True, "hide_parameters": True}

    parts = urlsplit(raw_url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    is_cloudsql_socket = params.get("host", "").startswith("/cloudsql/")

    ssl_requested = params.pop("sslmode", None) in {"require", "verify-ca", "verify-full"} or (
        params.pop("ssl", None) in {"require", "true", "1"}
    )
    params.pop("channel_binding", None)

    clean_url = urlunsplit(parts._replace(query=urlencode(params, safe="/:")))
    kwargs: dict = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_size": 5,
        "max_overflow": 2,
        "hide_parameters": True,
    }
    # Cloud SQL Auth Proxy Unix sockets encrypt traffic at the proxy layer; TCP hosts can require SSL
    if not is_cloudsql_socket and (ssl_requested or "neon.tech" in parts.netloc):
        kwargs["connect_args"] = {"ssl": "require"}
    return clean_url, kwargs


settings = get_settings()
db_url, engine_kwargs = _prepare_db_config(settings.database_url)

engine = create_async_engine(db_url, **engine_kwargs)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db() -> None:
    """
    In production, schema migrations are owned by Alembic (`alembic upgrade head` in a pre-deploy
    step / Cloud Run Job); startup verifies connectivity only (AUD-46).
    """
    cfg = get_settings()
    if cfg.environment.lower() == "production":
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        logger.info("Production DB connectivity verified (schema managed via Alembic migrations)")
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session
