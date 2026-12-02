"""
PaperPulse Backend — Unified Entry Point

Starts the background scheduler and the FastAPI server in a single process.
Intended for both local development (`python run.py`) and Docker containers.

Usage:
    python run.py                       # defaults: 0.0.0.0:8000
    python run.py --host 127.0.0.1 --port 9000
    python run.py --no-scheduler        # API only, skip scheduler
"""

import argparse
import logging
import os
import sys
from pathlib import Path

import dotenv
import uvicorn

from utils.logging_utils import build_uvicorn_log_config, configure_logging, log_event


# ── Logging ──────────────────────────────────────────────────────────────────

configure_logging(force=True)
logger = logging.getLogger("run")


# ── Environment ──────────────────────────────────────────────────────────────

def load_env():
    """Load .env file if present (no-op inside Docker where env is injected)."""
    env_file = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.isfile(env_file):
        dotenv.load_dotenv(env_file, override=False)
        log_event(logger, logging.INFO, "env_loaded", path=env_file)


# ── Pre-flight checks ───────────────────────────────────────────────────────

REQUIRED_ENV_VARS = [
    "DATABASE_URL",
    "REDIS_URL",
    "JWT_SECRET",
]

def check_config():
    """Verify that all critical environment variables are set.

    Exits the process if any required variable is absent.
    """
    missing = [v for v in REQUIRED_ENV_VARS if not os.getenv(v)]
    if missing:
        log_event(logger, logging.ERROR, "config_missing_required", variables=",".join(missing))
        sys.exit(1)

    log_event(logger, logging.INFO, "config_check_passed")


# ── Service probes ───────────────────────────────────────────────────────────

PROBE_TIMEOUT_SECS = 5


def safe_connection_url(value: str) -> str:
    """日志只展示服务位置，去掉账号、密码及可能带凭据的查询参数。"""
    from sqlalchemy.engine import make_url
    try:
        parsed = make_url(value)
        host = parsed.host or "localhost"
        if ":" in host:
            host = "[" + host + "]"
        port = ":" + str(parsed.port) if parsed.port else ""
        return parsed.drivername + "://" + host + port + "/" + (parsed.database or "")
    except Exception:
        return "(invalid connection address)"


def check_db():
    """Probe the PostgreSQL database with a SELECT 1.

    Uses a short-lived throw-away engine with a connect_timeout so the
    process does not hang when the database is unreachable.
    Exits the process with a human-readable error on failure.
    """
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError, ArgumentError

    db_url = os.getenv("DATABASE_URL", "")
    # Build a display-safe URL (mask password)
    display_url = safe_connection_url(db_url)

    logger.info("Probing database (timeout=%ds): %s", PROBE_TIMEOUT_SECS, display_url)
    probe_engine = None
    try:
        probe_engine = create_engine(
            db_url,
            connect_args={"connect_timeout": PROBE_TIMEOUT_SECS},
            pool_size=1,
            max_overflow=0,
        )
        with probe_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("Database connection OK.")
    except ArgumentError as e:
        logger.error(
            "DATABASE_URL is malformed — check the format:\n"
            "  Expected: postgresql+psycopg://user:password@host:port/dbname\n"
            "  Got     : %s\n"
            "  Detail  : %s",
            display_url, e,
        )
        sys.exit(1)
    except OperationalError as e:
        # Extract the most useful part of the psycopg error
        cause = str(e.orig) if e.orig else str(e)
        first_line = cause.splitlines()[0]
        if "timeout" in first_line.lower() or "timed out" in first_line.lower():
            logger.error(
                "Database probe timed out after %ds — is PostgreSQL reachable at %s?",
                PROBE_TIMEOUT_SECS, display_url,
            )
        else:
            logger.error(
                "Cannot connect to PostgreSQL at %s\n"
                "  %s\n"
                "  Make sure the database is running and credentials are correct.",
                display_url, first_line,
            )
        sys.exit(1)
    except Exception as e:
        logger.error("Database probe failed: %s", e)
        sys.exit(1)
    finally:
        if probe_engine is not None:
            probe_engine.dispose()


def check_redis():
    """Probe Redis connectivity and initialise the global Redis client.

    Exits the process if Redis is unreachable so problems surface at
    startup rather than at the first request.
    """
    from utils.redis_client import init_client

    redis_url = os.getenv("REDIS_URL", "")
    display_url = safe_connection_url(redis_url)
    log_event(logger, logging.INFO, "redis_probe_started", url=display_url)
    try:
        init_client()
        log_event(logger, logging.INFO, "redis_probe_succeeded", url=display_url)
    except RuntimeError as e:
        log_event(logger, logging.ERROR, "redis_probe_failed", url=display_url, error_type=type(e).__name__)
        sys.exit(1)
    except Exception as e:
        log_event(logger, logging.ERROR, "redis_probe_failed", url=display_url, error_type=type(e).__name__)
        sys.exit(1)


def init_db():
    """Run Alembic migrations to bring the database schema up to date.

    Safe to call on every startup — Alembic is idempotent and skips
    already-applied revisions.  If the database is brand-new (no tables
    yet) this creates the full schema; if it is already current it is a
    near-instant no-op.
    """
    import os
    from alembic.config import Config
    from alembic import command
    from alembic.util.exc import CommandError

    ini_path = os.path.join(os.path.dirname(__file__), "alembic.ini")
    if not os.path.isfile(ini_path):
        logger.error("alembic.ini not found at %s — cannot run migrations.", ini_path)
        sys.exit(1)

    logger.info("Running database migrations (alembic upgrade head)…")
    try:
        cfg = Config(ini_path)
        command.upgrade(cfg, "head")
        logger.info("Database schema is up to date.")
    except CommandError as e:
        logger.error("Alembic migration failed: %s", e)
        sys.exit(1)
    except Exception as e:
        logger.error("Unexpected error during database migration: %s", e)
        sys.exit(1)


# ── Banner ───────────────────────────────────────────────────────────────────

def print_banner(host: str, port: int, scheduler_enabled: bool):
    db_url = os.getenv("DATABASE_URL", "")
    # Mask password in URL for display
    display_db = safe_connection_url(db_url)

    redis_url = os.getenv("REDIS_URL", "")

    art = [
        "  _____                      _____       _",
        " |  __ \\                    |  __ \\     | |",
        " | |__) |_ _ _ __   ___ _ __| |__) |   _| |___  ___",
        " |  ___/ _` | '_ \\ / _ \\ '__|  ___/ | | | / __|/ _ \\",
        " | |  | (_| | |_) |  __/ |  | |   | |_| | \\__ \\  __/",
        " |_|   \\__,_| .__/ \\___|_|  |_|    \\__,_|_|___/\\___|",
        "            | |",
        "            |_|",
    ]

    lines = [
        "",
        "=" * 58,
    ] + art + [
        "=" * 58,
        f"  API Server : http://{host}:{port}",
        f"  Database   : {display_db}",
        f"  Redis      : {safe_connection_url(redis_url)}",
        f"  Scheduler  : {'ON  (hourly cycle)' if scheduler_enabled else 'OFF (--no-scheduler)'}",
        "=" * 58,
        "",
    ]
    print("\n".join(lines), flush=True)


# ── Main ─────────────────────────────────────────────────────────────────────

def recover_admin_runs():
    # 同一进程开始采集前修复旧记录。记录坏了只记日志，正常服务仍需启动。
    from db.database import use_management_pool
    with use_management_pool():
        try:
            from db.admin_operations import AdminOperationsRepository
            AdminOperationsRepository().recover_interrupted_runs()
        except Exception:
            logger.exception("event=admin_fetch_recovery_failed")
        try:
            from db.job_runs import JobRunRepository
            JobRunRepository().recover_interrupted()
        except Exception:
            logger.exception("event=admin_job_recovery_failed")


def run_application(args):
    """数据库和 Redis 是业务的依赖，管理记录恢复属于可选操作。"""
    check_config()
    check_db()
    check_redis()
    init_db()
    configure_logging(force=True)
    recover_admin_runs()
    from services.scheduler_control import restore_scheduler_control
    restore_scheduler_control()
    bg_scheduler = None
    if not args.no_scheduler:
        from scheduler import start_background_scheduler
        bg_scheduler = start_background_scheduler()
    print_banner(args.host, args.port, scheduler_enabled=(bg_scheduler is not None))
    try:
        uvicorn.run("app.main:app", host=args.host, port=args.port,
                    log_level="info", access_log=True, log_config=build_uvicorn_log_config())
    finally:
        if bg_scheduler is not None:
            bg_scheduler.shutdown(wait=False)


def run_with_setup(args, data_dir):
    from services.bootstrap import BootstrapService, BootstrapStore
    store = BootstrapStore(data_dir)
    with store.process_lock():
        # 先识别数据库。误把遗失根密钥的旧部署当成新安装时，不保存新生成的密钥。
        store.prepare(persist=False)
        service = BootstrapService(store)
        try:
            installed = service.detect_existing()
        except ValueError:
            # 新安装的连接有误时允许在向导修正；已安装部署的故障不会重新打开安装。
            if store.state.get("completed"):
                raise
            installed = False
        if not installed:
            store.save()
            from app.setup import create_setup_app
            config = uvicorn.Config(app=None, host=args.host, port=args.port, log_config=build_uvicorn_log_config())
            server = uvicorn.Server(config)
            config.app = create_setup_app(store, on_complete=lambda: setattr(server, "should_exit", True))
            # 安装码只在首次安装时输出到拥有服务器权限的终端，不通过网页提供。
            print("首次安装地址：http://127.0.0.1:" + str(args.port) + "/setup", flush=True)
            print("一次性安装码：" + store.state["setup_code"], flush=True)
            server.run()
            if not store.state.get("completed"):
                return
        # 经过向导配置的部署默认可以登录。显式关闭面板时仍优先使用部署配置。
        os.environ.setdefault("ADMIN_PANEL_ENABLED", "1")
        run_application(args)


def main():
    parser = argparse.ArgumentParser(description="PaperPulse Backend")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    parser.add_argument("--no-scheduler", action="store_true", help="Start API server only")
    parser.add_argument("--setup", action="store_true", help="Enable first-time setup for a new database")
    args = parser.parse_args()
    load_env()

    data_dir = Path(os.getenv("PAPERPULSE_DATA_DIR") or Path(__file__).resolve().parent / "data")
    if args.setup or (data_dir / "bootstrap.json").exists() or not os.getenv("JWT_SECRET"):
        run_with_setup(args, data_dir)
        return
    # 已在使用环境配置的部署直接启动，即使尚未创建管理账号也继续提供业务 API。
    run_application(args)


if __name__ == "__main__":
    main()
