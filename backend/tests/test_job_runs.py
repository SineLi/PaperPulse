"""记录内容与实际任务结果一致，不从累计总数推算历史。"""

import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import text

from db.job_runs import JobRunRepository
from services.job_runs import batch_status, count_metric, record_job
from services.LLM_service import LLMService
from tests.admin_support import AdminDatabaseTestCase


class JobRunTests(AdminDatabaseTestCase):
    def record(self, kind="article_fetch"):
        return record_job(kind, "manual")

    def test_partial_exception_and_interrupted_runs_redact_errors(self):
        with patch.dict(os.environ, {"DATABASE_URL": "patched-isolated-test"}):
            with self.record() as first:
                count_metric("articles_added", 7)
                count_metric("articles_blocked", 2)
            with self.assertRaises(RuntimeError):
                with self.record("llm_update"):
                    raise RuntimeError("private-provider-api-key")
            repository = JobRunRepository()
            repository.start("interrupted", "image_cache", "scheduler")
            repository.recover_interrupted()
        runs = repository.list_runs()
        self.assertEqual({run["state"] for run in runs}, {"partial", "failed", "interrupted"})
        self.assertNotIn("private-provider-api-key", str(runs))
        activity = repository.recent_summary()
        self.assertEqual(activity["totals"]["articles_added"], 7)
        self.assertEqual(activity["totals"]["blocked"], 2)
        self.assertEqual(activity["totals"]["failed_runs"], 3)
        self.assertEqual(activity["latest_fetch"]["id"], first.id)

    def test_recent_window_excludes_old_runs_and_latest_result_survives_running(self):
        repository = JobRunRepository()
        repository.start("old", "article_fetch", "manual")
        repository.finish("old", "finished", {"articles_added": 99}, None)
        with self.connection() as conn:
            conn.execute(text("UPDATE admin_job_runs SET started_at = '2020-01-01' WHERE id = 'old'"))
        repository.start("completed", "article_fetch", "manual")
        repository.finish("completed", "finished", {"articles_added": 4}, None)
        repository.start("running", "article_fetch", "scheduler")
        self.assertEqual(repository.recent_summary()["totals"]["articles_added"], 4)
        self.assertEqual(repository.recent_summary()["latest_fetch"]["id"], "completed")
        self.assertEqual(repository.recent_summary()["active_batches"], 1)
        self.assertEqual(repository.active_batches()[0]["batch_id"], "batch-123")

    def test_module_outcomes_ignore_skipped_running_and_old_or_sample_rows(self):
        repository = JobRunRepository()
        rows = [
            ("old", "article_fetch", "scheduler", "failed", "2020-01-01"),
            ("previous", "image_cache", "scheduler", "failed", "2026-01-01"),
            ("recovered", "image_cache", "scheduler", "finished", "2026-01-02"),
            ("running", "image_cache", "scheduler", "running", "2026-01-03"),
            ("skipped", "image_cache", "scheduler", "skipped", "2026-01-04"),
            ("demo", "llm_update", "preview", "partial", "2026-01-04"),
        ]
        with self.connection() as conn:
            for run_id, kind, source, state, date in rows:
                conn.execute(text("""
                    INSERT INTO admin_job_runs (id, kind, source, state, started_at)
                    VALUES (:id, :kind, :source, :state, :date)
                """), {"id": run_id, "kind": kind, "source": source, "state": state, "date": date})
        since = datetime(2025, 12, 31, tzinfo=timezone.utc)
        self.assertEqual(repository.latest_outcomes(since), {"image_cache": "finished"})
        self.assertEqual(repository.latest_outcomes(since, include_preview=True),
                         {"image_cache": "finished", "llm_update": "partial"})

    def test_image_cache_initialization_failure_writes_a_run(self):
        from scheduler import image_cache_backfill_job
        with patch.dict(os.environ, {"DATABASE_URL": "patched-isolated-test"}):
            with patch("scheduler.ArticleService", side_effect=PermissionError("private cache path")):
                with self.assertLogs("scheduler", level="ERROR"):
                    image_cache_backfill_job()
        runs = JobRunRepository().list_runs("image_cache")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["state"], "failed")
        self.assertNotIn("private cache path", runs[0]["message"])

    def test_llm_submission_and_provider_states_are_recorded_without_network(self):
        service = LLMService.__new__(LLMService)
        service.config = {"enabled": True, "submission_limit": -1}
        service.repo = Mock()
        service.repo.get_pending_articles.return_value = ([{"abstract": "example abstract", "editor_summary": None, "structured_abstract": None}], [11])
        service._build_batch_file = Mock(return_value=b"not-uploaded")
        service._submit_to_api = Mock(return_value="batch-test")
        with self.record("llm_submission") as run:
            service.run_submission_cycle()
        self.assertEqual(run.metrics["submitted"], 1)
        self.assertEqual(run.metrics["batches"][0]["status"], "submitted")
        service.app = Mock()
        service.repo.get_active_batch_ids.return_value = ["batch-test"]
        service._fetch_results_from_api = Mock(return_value=("expired", None))
        service.repo.clear_batch_llm_status.return_value = 1
        with self.record("llm_update") as run:
            service.run_update_cycle()
        self.assertEqual(run.metrics["batches_failed"], 1)
        self.assertEqual(run.state, "partial")
        service.repo.clear_batch_llm_status.assert_called_once_with("batch-test")

    def test_llm_list_filters_in_database_and_bounds_batch_details(self):
        repository = JobRunRepository()
        for index in range(55):
            repository.start(str(index), "article_fetch", "manual")
        repository.start("llm", "llm_submission", "scheduler")
        self.assertEqual(len(repository.list_runs(limit=50)), 50)
        self.assertEqual(len(repository.list_llm_runs()), 1)
        with self.record("llm_update") as run:
            for index in range(100):
                batch_status(str(index), "in_progress")
        self.assertEqual(len(run.metrics["batches"]), 50)

    def test_repeated_partial_llm_result_counts_only_new_summaries(self):
        from db.article_db import ArticleRepository
        service = LLMService.__new__(LLMService)
        service.repo = ArticleRepository()
        service._fetch_results_from_api = Mock(return_value=("in_progress", "not-a-network-call"))
        service._parse_results = Mock(return_value=[("摘要", "processed", 11)])
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = 'partial-batch' WHERE id IN (11,12)"))
        with patch("db.article_db.get_db_connection", self.connection):
            with self.record("llm_update") as first:
                service.run_update_cycle()
            with self.record("llm_update") as second:
                service.run_update_cycle()
        self.assertEqual(first.metrics["summaries_updated"], 1)
        self.assertEqual(second.metrics["summaries_updated"], 0)

    def test_llm_timeout_counts_only_batches_actually_checked(self):
        service = LLMService.__new__(LLMService)
        service.repo = Mock()
        service.repo.get_active_batch_ids.return_value = ["first", "not-checked"]
        service._fetch_results_from_api = Mock(return_value=("in_progress", None))
        with patch("services.LLM_service.time.monotonic", side_effect=[0, 0, 2, 2, 2, 2]):
            with self.record("llm_update") as run:
                service.run_update_cycle(timeout_secs=1)
        self.assertEqual(run.metrics["batches_checked"], 1)
        self.assertEqual(run.metrics["batches_unchecked"], 1)
        self.assertEqual(run.state, "partial")
        service._fetch_results_from_api.assert_called_once_with("first")

    def test_browser_list_blocked_is_partial_instead_of_empty_success(self):
        import asyncio
        from unittest.mock import AsyncMock
        from utils.fetcher.Cell_fetcher import CellFetcher
        from services.operational_settings import environment_values
        with patch("utils.fetcher.Base_fetcher.crawler_settings", return_value=environment_values("crawler")):
            fetcher = CellFetcher(url="https://example.invalid/list", name="Cell", journal_id=1, browser_manager=Mock())
        async def blocked_list():
            fetcher._set_fetch_meta(fetcher.list_url, "blocked", "challenge")
            return []
        fetcher._fetch_list = blocked_list
        with self.record() as run:
            self.assertIsNone(asyncio.run(fetcher.collect()))
        self.assertEqual(run.metrics["journals_blocked"], 1)
        self.assertEqual(run.state, "partial")
