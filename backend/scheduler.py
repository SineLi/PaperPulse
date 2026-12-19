import asyncio
import logging
import sys
import threading
import time
from datetime import datetime
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from utils.logging_utils import configure_logging, log_event
from services.job_runs import record_job
from services.scheduler_control import admission_lock, pause_requested, restore_scheduler_control

logger = logging.getLogger(__name__)
STEP_WARN_AFTER_SECS = 5 * 60
CYCLE_WARN_AFTER_SECS = 50 * 60
_scheduler_work_lock = threading.Lock()
_cycle_run_lock = threading.Lock()
_cycle_requested = threading.Event()
_scheduler_instance = None


def reserve_manual_fetch() -> bool:
    restore_scheduler_control(retry_only=True)
    with admission_lock:
        if pause_requested():
            return False
        return reserve_admin_work()


def reserve_admin_work() -> bool:
    """请求线程先占用现有互斥锁，防止用户连续点击启动多个抓取批次。"""
    if _cycle_requested.is_set():
        return False
    if not _scheduler_work_lock.acquire(blocking=False):
        return False
    if _cycle_requested.is_set():
        _scheduler_work_lock.release()
        return False
    return True


def release_manual_fetch() -> None:
    _scheduler_work_lock.release()


def runtime_status() -> dict:
    enabled = _scheduler_instance is not None and bool(_scheduler_instance.running)
    next_times = []
    if enabled:
        for job in _scheduler_instance.get_jobs():
            value = getattr(job, "next_run_time", None)
            if value is not None:
                next_times.append(value)
    return {"enabled": enabled, "work_active": _scheduler_work_lock.locked(),
            "cycle_waiting": _cycle_requested.is_set(),
            "next_run_at": min(next_times) if next_times else None}


def may_start_step() -> bool:
    # 暂停和新步骤准入串行；已准入的步骤安全收尾，之后的步骤不再启动。
    restore_scheduler_control(retry_only=True)
    with admission_lock:
        return not pause_requested()


try:
    from utils.main_fetcher import run_enabled_fetchers
    from services.article_services import ArticleService
    from services.LLM_service import LLMService
except ImportError as e:
    log_event(logger, logging.ERROR, "scheduler_import_failed", detail=e)
    sys.exit(1)


def _log_step_duration(step_name: str, started_at: float):
    elapsed = time.monotonic() - started_at
    log_level = logging.WARNING if elapsed >= STEP_WARN_AFTER_SECS else logging.INFO
    log_event(logger, log_level, "scheduler_step_completed", step=step_name, elapsed_secs=elapsed)


def cycle_job():
    if not may_start_step():
        return
    if not _cycle_run_lock.acquire(blocking=False):
        log_event(logger, logging.INFO, "scheduler_cycle_skipped", reason="cycle_already_active")
        return

    # 主周期等待图片任务安全收尾，等待期间不允许新的图片批次抢锁。
    _cycle_requested.set()
    try:
        with _scheduler_work_lock:
            if may_start_step():
                _run_cycle_job()
    finally:
        _cycle_requested.clear()
        _cycle_run_lock.release()


def _run_cycle_job():
    if not may_start_step():
        return
    cycle_started_at = time.monotonic()
    service = None
    log_event(logger, logging.INFO, "scheduler_cycle_started")

    step_started_at = time.monotonic()
    log_event(logger, logging.INFO, "scheduler_step_started", step="llm_update")
    try:
        with record_job("llm_update"):
            service = LLMService()
            service.run_update_cycle(timeout_secs=600)
    except Exception as e:
        logger.exception("event=scheduler_step_failed step=llm_update detail=%s", e)
    finally:
        _log_step_duration("llm_update", step_started_at)

    if not may_start_step():
        return
    step_started_at = time.monotonic()
    log_event(logger, logging.INFO, "scheduler_step_started", step="article_fetch")
    try:
        with record_job("article_fetch"):
            run_enabled_fetchers(journal_timeout_secs=600)
        log_event(logger, logging.INFO, "scheduler_step_succeeded", step="article_fetch")
    except Exception as e:
        logger.exception("event=scheduler_step_failed step=article_fetch detail=%s", e)
    finally:
        _log_step_duration("article_fetch", step_started_at)

    if not may_start_step():
        return
    step_started_at = time.monotonic()
    log_event(logger, logging.INFO, "scheduler_step_started", step="llm_submission")
    try:
        if service is None:
            log_event(logger, logging.WARNING, "scheduler_step_skipped", step="llm_submission", reason="llm_unavailable")
            with record_job("llm_submission") as run:
                run.skip("摘要服务不可用，请检查 API 配置")
        else:
            with record_job("llm_submission"):
                service.run_submission_cycle()
    except Exception as e:

        logger.exception("event=scheduler_step_failed step=llm_submission detail=%s", e)
    finally:
        _log_step_duration("llm_submission", step_started_at)

    cycle_elapsed = time.monotonic() - cycle_started_at
    log_level = logging.WARNING if cycle_elapsed >= CYCLE_WARN_AFTER_SECS else logging.INFO
    log_event(logger, log_level, "scheduler_cycle_completed", elapsed_secs=cycle_elapsed)


def image_cache_backfill_job(limit: int = 100, scan_limit: int = 1000):
    if not may_start_step():
        return
    started_at = time.monotonic()
    if _cycle_requested.is_set():
        log_event(logger, logging.INFO, "scheduler_step_skipped", step="image_cache_backfill", reason="cycle_waiting")
        return
    if not _scheduler_work_lock.acquire(blocking=False):
        log_event(
            logger,
            logging.INFO,
            "scheduler_step_skipped",
            step="image_cache_backfill",
            reason="scheduler_work_active",
        )
        return

    try:
        if not may_start_step():
            return
        # 主周期可能刚在首次检查后到达，拿锁后再检查一次。
        if _cycle_requested.is_set():
            log_event(logger, logging.INFO, "scheduler_step_skipped", step="image_cache_backfill", reason="cycle_waiting")
            return
        log_event(
            logger,
            logging.INFO,
            "scheduler_step_started",
            step="image_cache_backfill",
            limit=limit,
            scan_limit=scan_limit,
        )
        with record_job("image_cache"):
            service = ArticleService()
            result = asyncio.run(
                service.cache_missing_article_images_async(
                    limit=limit,
                    scan_limit=scan_limit,
                )
            )
        log_event(logger, logging.INFO, "scheduler_step_succeeded", step="image_cache_backfill", **result)
    except Exception as e:
        logger.exception("event=scheduler_step_failed step=image_cache_backfill detail=%s", e)
    finally:
        _log_step_duration("image_cache_backfill", started_at)
        _scheduler_work_lock.release()



def _add_jobs(scheduler):
    """Register all scheduled jobs onto the given scheduler instance."""
    scheduler.add_job(
        cycle_job,
        trigger=CronTrigger(minute=0),
        id='run_all_cycle',
        name='Fetch articles and process LLM summaries every hour',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    log_event(
        logger,
        logging.INFO,
        "scheduler_job_registered",
        job_id="run_all_cycle",
        schedule="cron minute=0",
        name="Fetch articles and process LLM summaries every hour",
        max_instances=1,
    )
    scheduler.add_job(
        image_cache_backfill_job,
        # 避开整点主周期；若主周期延长到这些时刻，job 内还会再次检查并跳过。
        trigger=CronTrigger(minute="15,30,45"),
        id="image_cache_backfill",
        name="Backfill missing cached images at minute 15, 30, and 45",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    log_event(
        logger,
        logging.INFO,
        "scheduler_job_registered",
        job_id="image_cache_backfill",
        schedule="cron minute=15,30,45",
        name="Backfill missing cached images at minute 15, 30, and 45",
        max_instances=1,
    )


def start_background_scheduler() -> BackgroundScheduler:
    """Start a non-blocking BackgroundScheduler (for embedding in run.py).

    Returns the running scheduler so the caller can shut it down later.
    """
    global _scheduler_instance
    scheduler = BackgroundScheduler()
    _scheduler_instance = scheduler
    _add_jobs(scheduler)
    scheduler.start()
    log_event(logger, logging.INFO, "scheduler_background_started")
    # Schedule one immediate run in the background thread so it does NOT
    # block the main thread (uvicorn startup).
    scheduler.add_job(
        cycle_job,
        trigger="date",
        run_date=datetime.now(),
        id='initial_cycle',
        name='Initial cycle on startup',
        replace_existing=True,
    )
    log_event(logger, logging.INFO, "scheduler_startup_job_queued", job_id="initial_cycle", name="Initial cycle on startup")
    return scheduler


def start_blocking_scheduler():
    """Start as a standalone blocking process (original behaviour)."""
    # 自定义 Handler 实现每条日志必刷新
    configure_logging(logfile="scheduler.log", force=True)
    restore_scheduler_control()

    cycle_job()  # 先运行一次

    image_cache_backfill_job()

    global _scheduler_instance
    scheduler = BlockingScheduler()
    _scheduler_instance = scheduler
    _add_jobs(scheduler)

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log_event(logger, logging.INFO, "scheduler_stopped", mode="blocking")


if __name__ == "__main__":
    start_blocking_scheduler()
