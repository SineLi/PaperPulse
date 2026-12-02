"""任务记录不会替代原有工作锁；ContextVar 将本轮计数传给异步任务。"""

import logging
import os
from contextvars import ContextVar
from uuid import uuid4

from db.job_runs import JobRunRepository
from db.database import use_management_pool

logger = logging.getLogger(__name__)
_current_run = ContextVar("current_job_run", default=None)
FAILURE_METRICS = ("articles_failed", "articles_blocked", "journals_failed", "journals_blocked",
                   "images_failed", "cancelled", "batches_failed", "batches_unchecked")


def count_metric(name: str, amount: int = 1):
    run = _current_run.get()
    if run is not None:
        run.metrics[name] = run.metrics.get(name, 0) + amount


def batch_status(batch_id: str, status: str):
    run = _current_run.get()
    if run is not None:
        # 仅保留前 50 批的受控状态；全量统计仍通过计数记录。
        batches = run.metrics.setdefault("batches", [])
        if len(batches) < 50:
            batches.append({"batch_id": batch_id[:200], "status": status})


class record_job:
    def __init__(self, kind: str, source: str = "scheduler"):
        self.id = str(uuid4())
        self.kind = kind
        self.source = source
        self.metrics = {}
        self.state = "finished"
        self.message = None
        self.repository = JobRunRepository()
        self.persisted = False

    def __enter__(self):
        self.token = _current_run.set(self)
        # 独立离线工具及不连接数据库的单元测试仍可运行。
        if os.getenv("DATABASE_URL"):
            try:
                with use_management_pool():
                    self.repository.start(self.id, self.kind, self.source)
                self.persisted = True
            except Exception:
                logger.error("event=job_record_start_failed kind=%s", self.kind)
        return self

    def skip(self, message: str):
        self.state = "skipped"
        self.message = message

    def __exit__(self, exception_type, exception, traceback):
        if exception_type is not None:
            self.state = "failed"
            self.message = "任务执行失败，请查看服务端日志"
        elif self.state == "finished" and any(self.metrics.get(field, 0) for field in FAILURE_METRICS):
            self.state = "partial"
            self.message = "部分项目失败、受阻或未完成，请检查计数和后续重试"
        try:
            if self.persisted:
                with use_management_pool():
                    self.repository.finish(self.id, self.state, self.metrics, self.message)
        except Exception:
            logger.error("event=job_record_finish_failed kind=%s", self.kind)
        finally:
            _current_run.reset(self.token)
        return False
