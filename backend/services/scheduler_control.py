"""单进程统一入口：任务准入只读内存，暂停指令和审计先提交再生效。"""
import logging
import os
import threading
import time

from sqlalchemy.exc import SQLAlchemyError

from db.database import use_management_pool
from db.scheduler_control import SchedulerControlRepository

logger = logging.getLogger(__name__)
admission_lock = threading.RLock()
_paused = False
_revision = None
_retry_at = None


def pause_requested() -> bool:
    return _paused


def apply_saved_pause(paused: bool, revision: int):
    global _paused, _revision, _retry_at
    _paused = paused
    _revision = revision
    _retry_at = None


def restore_scheduler_control(retry_only: bool = False):
    global _retry_at
    if not os.getenv("DATABASE_URL"):
        return
    if retry_only and (_retry_at is None or time.monotonic() < _retry_at):
        return
    # 启动恢复持久状态；表暂不可读时保留内存值，下一轮最多每 30 秒重试一次。
    with admission_lock, use_management_pool():
        if retry_only and (_retry_at is None or time.monotonic() < _retry_at):
            return
        try:
            state = SchedulerControlRepository().read()
        except SQLAlchemyError:
            _retry_at = time.monotonic() + 30
            logger.warning("event=scheduler_control_restore_failed paused=%s", _paused)
            return
        apply_saved_pause(state["paused"], state["revision"])


def with_runtime(status):
    import scheduler
    status.update(scheduler.runtime_status())
    status["state"] = "running" if status["work_active"] else "idle"
    if status["paused"]:
        status["state"] = "pausing" if status["work_active"] or status["cycle_waiting"] else "paused"
        status["next_run_at"] = None
    return status


class SchedulerControlService:
    def status(self) -> dict:
        # 查询慢时只影响页面，不能拿着准入锁等待管理连接。
        state = SchedulerControlRepository().read()
        with admission_lock:
            if _retry_at is not None:
                apply_saved_pause(state["paused"], state["revision"])
            if _revision is not None and state["revision"] < _revision:
                state = {"paused": _paused, "revision": _revision}
            return with_runtime(state)

    def change(self, actor: dict, paused: bool, revision: int) -> dict:
        with admission_lock:
            SchedulerControlRepository().save(actor, paused, revision)
            apply_saved_pause(paused, revision + 1)
            return with_runtime({"paused": paused, "revision": revision + 1})
