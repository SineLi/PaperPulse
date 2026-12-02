"""管理员抓取开关及手动抓取，不引入新的任务队列框架。"""

import logging
from uuid import uuid4

from db.admin_operations import AdminOperationsRepository
from db.database import use_management_pool
from services.admin_service import AdminService
from utils.fetcher_registry import FETCHER_REGISTRY
from services.job_runs import record_job

logger = logging.getLogger(__name__)


class AdminOperationsService:
    def __init__(self):
        self.repository = AdminOperationsRepository()

    def set_crawler_mode(self, actor: dict, journal_ids: list[int], mode: str) -> dict:
        if mode not in ("auto", "enabled", "disabled"):
            raise ValueError("Unknown crawler mode")
        ids = self._validated_ids(journal_ids)
        count = self.repository.set_crawler_mode(actor, ids, mode)
        return {"updated": count, "mode": mode}

    def list_fetchers(self) -> list[dict]:
        counts = {}
        for item in AdminService().list_publishers():
            counts[item["publisher"]] = item
        result = []
        for publisher, definition in FETCHER_REGISTRY.items():
            count = counts.get(publisher, {})
            result.append({
                "publisher": publisher, "fetcher": definition[1],
                "journal_count": count.get("journal_count", 0),
                "enabled_count": count.get("enabled_count", 0),
            })
        return result

    def request_fetch(self, actor: dict, journal_ids: list[int]) -> str:
        ids = self._validated_ids(journal_ids)
        journals = self.repository.get_journals_for_fetch(ids)
        if len(journals) != len(ids):
            raise LookupError("One or more journals do not exist")
        for journal in journals:
            enabled = journal["crawler_override"]
            if enabled is None:
                enabled = journal["crawler_enabled"]
            if not enabled:
                raise ValueError("请先启用所选期刊抓取")
            if not journal["rss_url"] and not journal["official_url"]:
                raise ValueError("所选期刊缺少 RSS 或官网地址")
            if journal["publisher"] not in FETCHER_REGISTRY:
                raise ValueError("所选期刊的出版商尚无可用抓取器")

        # 延迟导入，普通查询和应用导入不必加载整个调度/抓取模块。
        import scheduler
        if not scheduler.reserve_manual_fetch():
            raise ValueError("调度已暂停，或任务正在执行/等待；请继续调度或等待收尾后重试")
        run_id = str(uuid4())
        try:
            self.repository.create_fetch_run(run_id, actor, ids)
        except Exception:
            scheduler.release_manual_fetch()
            raise
        return run_id

    def execute_fetch(self, run_id: str, journal_ids: list[int]) -> None:
        import scheduler
        try:
            self.try_fetch_state(run_id, "running")
            # 后台采集走业务池；面板状态和指标的失败不阻断已经批准的工作。
            with use_management_pool(False), record_job("article_fetch", source="manual"):
                scheduler.run_enabled_fetchers(journal_timeout_secs=600, journal_ids=journal_ids)
            # 抓取器内部会记录单篇/单刊失败，finished 只表示本轮函数执行结束。
            self.try_fetch_state(run_id, "finished")
        except Exception:
            logger.exception("event=admin_manual_fetch_failed run_id=%s", run_id)
            self.try_fetch_state(run_id, "failed", "执行失败，请检查服务端日志")
        finally:
            scheduler.release_manual_fetch()

    def try_fetch_state(self, run_id, state, message=None):
        try:
            with use_management_pool():
                self.repository.set_fetch_state(run_id, state, message)
        except Exception:
            logger.error("event=admin_fetch_status_save_failed run_id=%s state=%s", run_id, state)

    def _validated_ids(self, journal_ids: list[int]) -> list[int]:
        if not journal_ids or len(journal_ids) > 100:
            raise ValueError("Select between 1 and 100 journals")
        ids = []
        for journal_id in journal_ids:
            if type(journal_id) is not int or journal_id < 1 or journal_id > 2147483647:
                raise ValueError("Invalid journal ID")
            if journal_id not in ids:
                ids.append(journal_id)
        ids.sort()
        return ids
