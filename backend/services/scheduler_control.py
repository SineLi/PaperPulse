"""单进程统一入口的任务准入锁；锁内只做短数据库操作，不等待网络任务。"""
import os
import threading

from db.scheduler_control import SchedulerControlRepository

admission_lock = threading.RLock()


def pause_requested() -> bool:
    # 独立离线单元测试不连接数据库；正常统一入口始终有 DATABASE_URL。
    if not os.getenv("DATABASE_URL"):
        return False
    return SchedulerControlRepository().read()["paused"]


class SchedulerControlService:
    def status(self) -> dict:
        import scheduler
        with admission_lock:
            status = SchedulerControlRepository().read()
            runtime = scheduler.runtime_status()
        status.update(runtime)
        status["state"] = "running" if status["work_active"] else "idle"
        if status["paused"]:
            status["state"] = "pausing" if status["work_active"] or status["cycle_waiting"] else "paused"
            status["next_run_at"] = None
        return status

    def change(self, actor: dict, paused: bool, revision: int) -> dict:
        with admission_lock:
            SchedulerControlRepository().save(actor, paused, revision)
            return self.status()
