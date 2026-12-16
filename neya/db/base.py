"""Движок и сессии: sqlite локально, любой async-URL в проде."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from neya.config import get_settings
from neya.db.models import Base

_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        kwargs: dict = {"echo": False, "future": True}
        if settings.db_url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        _engine = create_async_engine(settings.db_url, **kwargs)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False, class_=AsyncSession)
    return _session_factory


async def init_db() -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if get_settings().db_url.startswith("sqlite"):
            await _sqlite_migrate(conn)


async def _sqlite_migrate(conn) -> None:
    """Лёгкая миграция без alembic: досоздаём новые колонки в существующей sqlite-базе."""
    known = {
        "memories": {"fingerprint": "VARCHAR(40)"},
        "chats": {"auto_comment_posts": "BOOLEAN DEFAULT 1", "persona": "TEXT"},
    }
    for table, columns in known.items():
        try:
            rows = (await conn.exec_driver_sql(f"PRAGMA table_info({table})")).fetchall()
        except Exception:  # noqa: BLE001 — таблицы ещё нет
            continue
        existing = {row[1] for row in rows}
        for column, ddl in columns.items():
            if existing and column not in existing:
                await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


async def dispose_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI-style зависимость (на будущее)."""
    async with session_scope() as session:
        yield session
