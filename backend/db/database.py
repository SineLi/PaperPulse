import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.engine import Engine, Connection

logger = logging.getLogger(__name__)

_ENGINE: Engine | None = None
_MANAGEMENT_ENGINE: Engine | None = None
_management_lock = Lock()
_management_pool = ContextVar("management_pool", default=False)


def _positive_int_env(name: str, default: int) -> int:
    raw_value = os.getenv(name, str(default))
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return value


def get_engine() -> Engine:
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE

    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is not set (expected postgresql+psycopg://...)")

    connect_timeout_secs = _positive_int_env("DB_CONNECT_TIMEOUT_SECS", 10)
    pool_timeout_secs = _positive_int_env("DB_POOL_TIMEOUT_SECS", 10)
    statement_timeout_ms = _positive_int_env("DB_STATEMENT_TIMEOUT_MS", 60_000)
    lock_timeout_ms = _positive_int_env("DB_LOCK_TIMEOUT_MS", 10_000)

    # 协程无法终止已进入同步数据库驱动的线程，因此必须由连接和 PostgreSQL 侧限制执行时间。
    # 保留连接地址指定的 search_path 等选项，再追加本应用的超时保护。
    options = make_url(db_url).query.get("options", "")
    if options:
        options += " "
    options += f"-c statement_timeout={statement_timeout_ms} -c lock_timeout={lock_timeout_ms}"
    _ENGINE = create_engine(
        db_url,
        pool_pre_ping=True,
        pool_timeout=pool_timeout_secs,
        connect_args={
            "connect_timeout": connect_timeout_secs,
            "options": options,
        },
        future=True,
    )
    return _ENGINE


def get_management_engine() -> Engine:
    global _MANAGEMENT_ENGINE
    with _management_lock:
        if _MANAGEMENT_ENGINE is not None:
            return _MANAGEMENT_ENGINE
        db_url = make_url(os.environ["DATABASE_URL"])
        # 同一个数据库、独立的小连接池。面板占满连接时不会用尽业务池。
        options = db_url.query.get("options", "")
        options += " -c statement_timeout=15000 -c lock_timeout=1000"
        _MANAGEMENT_ENGINE = create_engine(
            db_url, pool_size=2, max_overflow=0, pool_timeout=1, pool_pre_ping=True,
            connect_args={"connect_timeout": 3, "options": options},
        )
        return _MANAGEMENT_ENGINE


@contextmanager
def use_management_pool(enabled: bool = True):
    token = _management_pool.set(enabled)
    try:
        yield
    finally:
        _management_pool.reset(token)


def init_database(*args, **kwargs):
    raise RuntimeError("init_database is deprecated. Use Alembic migrations for Postgres.")


@contextmanager
def get_db_connection() -> Iterator[Connection]:
    engine = get_management_engine() if _management_pool.get() else get_engine()
    with engine.begin() as conn:
        yield conn
