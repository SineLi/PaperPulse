import logging
import time
import asyncio
from dataclasses import dataclass
from collections import deque
from typing import Any

from db.database import get_db_connection
from sqlalchemy import bindparam, text
from utils.logging_utils import log_event

from utils.fetcher_registry import load_fetcher_map

from utils.browser_manager import get_browser_manager
from utils.task_executor import ArticleFetchTask, TaskExecutor
from services.operational_settings import crawler_settings, use_crawler_snapshot
from services.job_runs import count_metric

logger = logging.getLogger(__name__)
FETCHER_WARN_AFTER_SECS = 5 * 60

_next_journal = 0

# 出版商与抓取器类的映射关系
PUBLISHER_FETCHER_MAP = load_fetcher_map()


@dataclass
class FetcherBatch:
    fetcher: Any
    papers: list[dict]
    journal_name: str
    publisher: str
    started_at: float
    tasks: list[ArticleFetchTask]

    @property
    def completed_papers(self) -> list[dict]:
        """返回已实际执行结束的文章，排除因整批超时而取消的任务。"""

        return [
            task.article
            for task in self.tasks
            if task.result is not None and not task.result.cancelled
        ]


def build_fair_article_queue(batches: list[FetcherBatch]) -> list[ArticleFetchTask]:
    """期刊轮流领取详情名额，每轮换一个起点，避免短预算总是遗漏后序期刊。"""
    global _next_journal
    if not batches:
        return []
    start = _next_journal % len(batches)
    _next_journal = (start + 1) % len(batches)
    ordered_batches = batches[start:] + batches[:start]
    pending = deque()
    for batch in ordered_batches:
        if batch.tasks:
            pending.append(deque(batch.tasks))

    tasks = []
    while pending:
        batch_tasks = pending.popleft()
        tasks.append(batch_tasks.popleft())
        if batch_tasks:
            pending.append(batch_tasks)
    return tasks


async def run_enabled_fetchers_async(
    journal_timeout_secs: float = 1800,
    executor_timeout_secs: float | None = None,
    journal_ids: list[int] | None = None,
):
    # 每轮只读一次配置，ContextVar 会随 asyncio 任务和 to_thread 传递给抓取器。
    config = crawler_settings()
    with use_crawler_snapshot(config):
        return await _run_fetcher_cycle(journal_timeout_secs, executor_timeout_secs, journal_ids, config)


async def _run_fetcher_cycle(journal_timeout_secs, executor_timeout_secs, journal_ids, config):
    total_started_at = time.monotonic()
    browser_manager = get_browser_manager()
    if executor_timeout_secs is None:
        executor_timeout_secs = config["article_timeout_secs"]
    if journal_timeout_secs <= 0 or executor_timeout_secs <= 0:
        raise ValueError("fetcher timeouts must be positive")

    log_event(
        logger,
        logging.INFO,
        "fetchers_started",
        journal_timeout_secs=journal_timeout_secs,
        executor_timeout_secs=executor_timeout_secs,
    )
    try:
        with get_db_connection() as conn:
            # 管理员的强制设置优先于订阅自动开关。手动抓取仍尊重最终开关。
            query = """
                SELECT id, name, publisher, rss_url, official_url
                FROM journals
                WHERE COALESCE(crawler_override, crawler_enabled) = TRUE
            """
            params = {}
            if journal_ids is not None:
                query += " AND id IN :journal_ids"
                params["journal_ids"] = journal_ids
            statement = text(query + " ORDER BY id")
            if journal_ids is not None:
                statement = statement.bindparams(bindparam("journal_ids", expanding=True))
            active_journals = conn.execute(statement, params).mappings().all()

        log_event(logger, logging.INFO, "fetchers_loaded", journal_count=len(active_journals))
        count_metric("journals", len(active_journals))

        if not active_journals:
            return

        fetcher_batches: list[FetcherBatch] = []

        # 第一阶段依次执行轻量的 RSS/列表收集和去重，不在各 fetcher 内启动详情页并发。
        # 所有期刊的新文章汇总后再入同一个队列，使 Playwright 并发上限对本轮调度全局生效。
        for journal in active_journals:
            journal_started_at = time.monotonic()
            journal = dict(journal)
            j_id = journal["id"]
            j_name = journal["name"]
            j_publisher = journal["publisher"]
            j_url = journal["rss_url"] if journal["rss_url"] else journal["official_url"]

            log_event(
                logger,
                logging.INFO,
                "journal_fetch_started",
                journal=j_name,
                journal_id=j_id,
                publisher=j_publisher,
            )
            try:
                if not j_url:
                    count_metric("journals_skipped")
                    logger.warning(f"No URL found for {j_name}. Skipping.")
                    log_event(
                        logger,
                        logging.INFO,
                        "journal_fetch_completed",
                        journal=j_name,
                        journal_id=j_id,
                        skipped=True,
                    )
                    continue

                fetcher_cls = PUBLISHER_FETCHER_MAP.get(j_publisher)
                if fetcher_cls is None:
                    count_metric("journals_skipped")
                    logger.warning(f"No fetcher for publisher {j_publisher} ({j_name}). Skipping.")
                    log_event(
                        logger,
                        logging.INFO,
                        "journal_fetch_completed",
                        journal=j_name,
                        journal_id=j_id,
                        skipped=True,
                    )
                    continue

                fetcher = fetcher_cls(
                    url=j_url,
                    name=j_name,
                    journal_id=j_id,
                    browser_manager=browser_manager,
                    max_workers=5,
                )

                papers_to_fetch = await asyncio.wait_for(fetcher.collect(), timeout=journal_timeout_secs)
                if not papers_to_fetch:
                    log_event(
                        logger,
                        logging.INFO,
                        "journal_fetch_completed",
                        journal=j_name,
                        journal_id=j_id,
                        article_count=0,
                    )
                    continue

                batch_tasks = [
                    ArticleFetchTask(
                        fetcher=fetcher,
                        papers_to_fetch=papers_to_fetch,
                        index=idx,
                    )
                    for idx in range(len(papers_to_fetch))
                ]
                fetcher_batches.append(
                    FetcherBatch(
                        fetcher=fetcher,
                        papers=papers_to_fetch,
                        journal_name=j_name,
                        publisher=j_publisher,
                        started_at=journal_started_at,
                        tasks=batch_tasks,
                    )
                )

                log_event(
                    logger,
                    logging.INFO,
                    "journal_fetch_queued",
                    journal=j_name,
                    journal_id=j_id,
                    article_count=len(papers_to_fetch),
                )
            except asyncio.TimeoutError:
                count_metric("journals_failed")
                log_event(
                    logger,
                    logging.WARNING,
                    "journal_fetcher_timeout",
                    journal=j_name,
                    journal_id=j_id,
                    publisher=j_publisher,
                    url=j_url,
                    elapsed_secs=time.monotonic() - journal_started_at,
                )
            except Exception as e:
                count_metric("journals_failed")
                logger.exception(
                    "event=journal_fetcher_failed journal=%s publisher=%s detail=%s",
                    j_name,
                    j_publisher,
                    e,
                )
            finally:
                elapsed = time.monotonic() - journal_started_at
                log_level = logging.WARNING if elapsed >= FETCHER_WARN_AFTER_SECS else logging.INFO
                log_event(
                    logger,
                    log_level,
                    "journal_collect_completed",
                    journal=j_name,
                    publisher=j_publisher,
                    elapsed_secs=elapsed,
                )

        article_tasks = build_fair_article_queue(fetcher_batches)
        if article_tasks:
            log_event(logger, logging.INFO, "fetchers_browser_pool_init_started")
            try:
                await browser_manager.init_browser_pool()
            except Exception as exc:
                logger.exception("event=fetchers_browser_pool_init_failed detail=%s", exc)
                count_metric("journals_failed", len(fetcher_batches))
                return
            log_event(logger, logging.INFO, "fetchers_browser_pool_init_completed")

            # 单个期刊原有的 max_workers 不参与此路径；真正的详情抓取并发由这里统一控制。
            executor = TaskExecutor(max_workers=config["article_workers"])
            try:
                executor_stats = await asyncio.wait_for(
                    executor.run(article_tasks),
                    timeout=executor_timeout_secs,
                )
                log_event(logger, logging.INFO, "article_fetch_executor_completed", **executor_stats)
            except asyncio.TimeoutError:
                cancelled_count = sum(
                    1
                    for task in article_tasks
                    if task.result is not None and task.result.cancelled
                )
                log_event(
                    logger,
                    logging.WARNING,
                    "article_fetch_executor_timeout",
                    timeout_secs=executor_timeout_secs,
                    queued=len(article_tasks),
                    cancelled=cancelled_count,
                )
            except Exception as exc:
                logger.exception("event=article_fetch_executor_failed detail=%s", exc)
                count_metric("journals_failed")

        count_metric("articles_queued", len(article_tasks))
        for task in article_tasks:
            if task.result is None or task.result.cancelled:
                count_metric("cancelled")
            elif task.article.get("_fetch_status") == "blocked":
                count_metric("articles_blocked")
            elif not task.result.success:
                count_metric("articles_failed")

        # ArticleFetchTask 持有原批次引用，队列已原地补全详情和抓取状态；
        # 第二阶段仍按期刊调用 finalize()，但整批超时后不处理尚未完成的任务。
        for batch in fetcher_batches:
            papers_to_record = batch.completed_papers
            if not papers_to_record:
                log_event(
                    logger,
                    logging.WARNING,
                    "journal_finalize_skipped_no_completed_tasks",
                    journal=batch.journal_name,
                    publisher=batch.publisher,
                    queued=len(batch.tasks),
                )
                continue

            try:
                await asyncio.wait_for(batch.fetcher.finalize(papers_to_record), timeout=journal_timeout_secs)
                elapsed = time.monotonic() - batch.started_at
                log_level = logging.WARNING if elapsed >= FETCHER_WARN_AFTER_SECS else logging.INFO
                log_event(
                    logger,
                    log_level,
                    "journal_fetch_completed",
                    journal=batch.journal_name,
                    publisher=batch.publisher,
                    article_count=len(papers_to_record),
                    cancelled_count=len(batch.tasks) - len(papers_to_record),
                    elapsed_secs=elapsed,
                )
            except asyncio.TimeoutError:
                count_metric("journals_failed")
                log_event(
                    logger,
                    logging.WARNING,
                    "journal_finalize_timeout",
                    journal=batch.journal_name,
                    publisher=batch.publisher,
                    elapsed_secs=time.monotonic() - batch.started_at,
                )
            except Exception as e:
                count_metric("journals_failed")
                logger.exception(
                    "event=journal_finalize_failed journal=%s publisher=%s detail=%s",
                    batch.journal_name,
                    batch.publisher,
                    e,
                )

        log_event(logger, logging.INFO, "fetchers_completed", elapsed_secs=time.monotonic() - total_started_at)
    finally:
        await browser_manager.close_all_browsers()


def run_enabled_fetchers(
    journal_timeout_secs: float = 1800,
    executor_timeout_secs: float | None = None,
    journal_ids: list[int] | None = None,
):
    return asyncio.run(
        run_enabled_fetchers_async(
            journal_timeout_secs=journal_timeout_secs,
            executor_timeout_secs=executor_timeout_secs,
            journal_ids=journal_ids,
        )
    )


if __name__ == "__main__":
    asyncio.run(run_enabled_fetchers_async())
