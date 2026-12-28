"""Async engine, session factory and schema initialisation."""

from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.config.settings import Settings
from app.repositories.models import Base


def create_engine(settings: Settings) -> AsyncEngine:
    connect_args: dict[str, object] = {}
    kwargs: dict[str, object] = {
        "echo": False,
        "pool_pre_ping": True,
        "connect_args": connect_args,
    }
    if settings.use_sqlite:
        Path("data/local").mkdir(parents=True, exist_ok=True)
        connect_args["check_same_thread"] = False
        if ":memory:" in settings.database_url:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_size"] = settings.db_pool_size
        kwargs["max_overflow"] = settings.db_max_overflow
        kwargs["pool_timeout"] = settings.db_pool_timeout
        kwargs["pool_recycle"] = 1800
    return create_async_engine(settings.database_url, **kwargs)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(_ensure_extra_columns)


# Columns added after tables first shipped. create_all() only creates missing
# tables, never alters existing ones, so an old local SQLite file would
# silently miss them; this additive migration keeps it compatible.
_EXTRA_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "messages": (
        ("citations_json", "TEXT"),
        ("trace_json", "TEXT"),
        ("meta_json", "TEXT"),
    ),
    "products": (
        ("status", "VARCHAR(24) DEFAULT 'on_shelf'"),
        ("warranty_months", "INTEGER DEFAULT 12"),
        ("specs", "TEXT DEFAULT ''"),
    ),
    "refunds": (
        ("stage", "VARCHAR(32) DEFAULT 'requested'"),
        ("arrival_channel", "VARCHAR(32) DEFAULT '原路退回'"),
        ("expected_arrival", "VARCHAR(64) DEFAULT '审核通过后 1-3 个工作日'"),
        ("updated_at", "DATETIME"),
    ),
    "returns": (
        ("logistics_no", "VARCHAR(64) DEFAULT ''"),
        ("refund_id", "VARCHAR(32) DEFAULT ''"),
        ("updated_at", "DATETIME"),
    ),
    "sessions": (
        ("handoff_ticket_id", "VARCHAR(64) DEFAULT ''"),
        ("handoff_state", "VARCHAR(32) DEFAULT 'bot'"),
    ),
    "handoff_tickets": (
        ("category", "VARCHAR(32) DEFAULT 'other'"),
        ("queue", "VARCHAR(32) DEFAULT 'aftersale'"),
        ("assignee", "VARCHAR(64) DEFAULT ''"),
        ("resolution", "TEXT DEFAULT ''"),
        ("context_json", "TEXT DEFAULT '{}'"),
        ("related_order_id", "VARCHAR(32) DEFAULT ''"),
        ("source_action_id", "VARCHAR(64) DEFAULT ''"),
        ("customer_confirmed", "BOOLEAN DEFAULT 0"),
        ("sla_due_at", "DATETIME"),
        ("closed_at", "DATETIME"),
    ),
}


def _ensure_extra_columns(connection) -> None:
    from sqlalchemy import inspect, text

    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    for table, columns in _EXTRA_COLUMNS.items():
        if table not in tables:
            continue
        existing = {col["name"] for col in inspector.get_columns(table)}
        for name, ddl_type in columns:
            if name not in existing:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))


async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        yield session
