"""跨配置批次领取的离线回归，绝不请求真实 API。"""
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from sqlalchemy import text

from app.schemas.admin_settings import LLMSettingsWrite
from db.article_db import ArticleRepository
from services.LLM_service import LLMService
from services.job_runs import record_job
from services.llm_connections import decrypt_connection
from services.runtime_settings import RuntimeSettingsService
from tests.admin_support import AdminDatabaseTestCase


class LLMSwitchingTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"JWT_SECRET": "switching-test-root", "LM_API_KEY": "old-private-key",
            "LLM_BASE_URL": "https://old.example.invalid/v1"})
        env.start()
        self.addCleanup(env.stop)
        db = patch("db.article_db.get_db_connection", self.connection)
        db.start()
        self.addCleanup(db.stop)
        self.repo = ArticleRepository()
        self.settings = RuntimeSettingsService()
        self.actor = {"id": 1, "username": "admin"}
        self.old = self.settings.effective()
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = NULL WHERE llm_summary IS NULL"))

    def change(self, revision=0):
        return self.settings.save(self.actor, LLMSettingsWrite(expected_revision=revision,
            base_url="https://new.example.invalid/v1", api_key="new-private-key", model="new-model"))

    def test_save_works_while_scheduler_lock_is_held_and_next_submission_reloads(self):
        import scheduler
        worker = LLMService()
        with scheduler._scheduler_work_lock:
            self.change()
        worker.repo = Mock()
        worker.repo.get_pending_articles.return_value = ([{"abstract": "example", "editor_summary": None,
            "structured_abstract": None}], [11])
        worker._submit_to_api = Mock(return_value="new-batch")
        worker.run_submission_cycle()
        submitted = worker.repo.mark_articles_as_submitted.call_args.kwargs["connection"]
        self.assertEqual(submitted["base_url"], "https://new.example.invalid/v1")
        self.assertEqual(submitted["api_key"], "new-private-key")

    def test_same_remote_id_from_two_providers_has_independent_local_references(self):
        first = self.repo.mark_articles_as_submitted([11], "same-id", self.old)
        self.change()
        second = self.repo.mark_articles_as_submitted([12], "same-id", self.settings.effective())
        self.assertNotEqual(first, second)
        for reference, expected in ((first, "old-private-key"), (second, "new-private-key")):
            record = self.repo.get_batch_connection(reference)
            self.assertEqual(record["remote_batch_id"], "same-id")
            self.assertNotIn(expected, record["encrypted_connection"])
            self.assertEqual(decrypt_connection(record["encrypted_connection"])["api_key"], expected)

    def test_partial_terminal_results_requeue_only_failed_articles_and_drop_old_credentials(self):
        reference = self.repo.mark_articles_as_submitted([11, 12], "old-remote", self.old)
        self.change()
        worker = LLMService(config={**self.settings.effective(), "api_key": None})
        api = MagicMock()
        client = api.return_value.__enter__.return_value
        client.batches.retrieve.return_value = SimpleNamespace(status="completed", output_file_id="output-test")
        success = {"custom_id": "11", "response": {"status_code": 200, "body": {
            "choices": [{"message": {"content": '{"title":"摘要"}'}}]}}}
        failure = {"custom_id": "12", "response": None, "error": {"code": "batch_error"}}
        client.files.content.return_value.text = json.dumps(success) + "\n" + json.dumps(failure)
        worker.api_client = api
        with record_job("llm_update") as run:
            worker.run_update_cycle()
        self.assertEqual(api.call_args.args[0]["api_key"], "old-private-key")
        client.batches.retrieve.assert_called_once_with("old-remote")
        self.assertEqual(run.state, "partial")
        self.assertEqual(run.metrics["summaries_updated"], 1)
        self.assertEqual(self.repo.get_active_batch_ids(), [])
        self.assertIsNone(self.repo.get_batch_connection(reference))
        with self.connection() as conn:
            rows = conn.execute(text("SELECT id, llm_status, llm_summary FROM articles WHERE id IN (11,12) ORDER BY id")).mappings().all()
        self.assertIsNotNone(rows[0]["llm_summary"])
        self.assertIsNone(rows[1]["llm_status"])
        self.assertIsNone(rows[1]["llm_summary"])

    def test_legacy_binding_and_settings_audit_rollback_together(self):
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status='legacy-remote' WHERE id=11"))
        with patch("db.runtime_settings.add_audit", side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                self.change()
        self.assertIsNone(self.repo.get_batch_connection("legacy-remote"))
        self.assertEqual(self.settings.public_view()["revision"], 0)
        self.change()
        original = self.repo.get_batch_connection("legacy-remote")
        self.settings.reset(self.actor, 1)
        self.assertEqual(original, self.repo.get_batch_connection("legacy-remote"))
        self.assertEqual(decrypt_connection(original["encrypted_connection"])["api_key"], "old-private-key")

    def test_old_connection_failure_does_not_stop_other_batches(self):
        worker = LLMService(config=self.old)
        worker.repo = Mock()
        worker.repo.get_active_batch_ids.return_value = ["bad-old", "good-new"]
        worker.repo.clear_batch_llm_status.return_value = 0
        worker._fetch_results_from_api = Mock(side_effect=[RuntimeError("private-provider-error"), ("completed", None)])
        with record_job("llm_update") as run:
            worker.run_update_cycle()
        self.assertEqual(worker._fetch_results_from_api.call_count, 2)
        self.assertEqual(run.metrics["batches_failed"], 1)
        self.assertEqual(run.state, "partial")

    def test_expired_and_cancelled_return_partial_output_using_pinned_connection(self):
        reference = self.repo.mark_articles_as_submitted([11], "old-remote", self.old)
        self.change()
        worker = LLMService()
        worker.api_client = MagicMock()
        client = worker.api_client.return_value.__enter__.return_value
        client.files.content.return_value.text = "output"
        for status in ("expired", "cancelled"):
            with self.subTest(status=status):
                client.batches.retrieve.return_value = SimpleNamespace(status=status, output_file_id="result-file")
                self.assertEqual(worker._fetch_results_from_api(reference), (status, "output"))
                self.assertEqual(worker.api_client.call_args.args[0]["api_key"], "old-private-key")
                client.files.content.assert_called_with("result-file")

    def test_changing_origin_cannot_reuse_environment_or_saved_api_key(self):
        alternate = LLMSettingsWrite(expected_revision=0, base_url="https://other.example.invalid/v1", model="test")
        self.settings.save(self.actor, alternate)
        self.assertIsNone(self.settings.effective()["api_key"])
        self.change(revision=1)
        alternate.expected_revision = 2
        with self.assertRaisesRegex(ValueError, "新密钥"):
            self.settings.save(self.actor, alternate)
        alternate.clear_api_key = True
        self.settings.save(self.actor, alternate)
        self.assertIsNone(self.settings.effective()["api_key"])

    def test_invalid_result_lines_are_not_saved_as_successful_summaries(self):
        worker = LLMService(config=self.old)
        self.assertEqual(worker._parse_results('{"custom_id":"11","error":{}}\ninvalid-json'), [])

    def test_no_snapshot_is_kept_when_articles_were_already_processed(self):
        reference = self.repo.mark_articles_as_submitted([10], "unused-remote", self.old)
        self.assertIsNone(self.repo.get_batch_connection(reference))
