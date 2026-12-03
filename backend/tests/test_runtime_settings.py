import io
import json
import os
from unittest.mock import MagicMock, patch

from sqlalchemy import text

from app.schemas.admin_settings import LLMSettingsWrite
from services.runtime_settings import RuntimeSettingsService
from tests.admin_support import AdminDatabaseTestCase


class RuntimeSettingsTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.actor = {"id": 1, "username": "admin"}
        self.service = RuntimeSettingsService()
        self.env_patch = patch.dict(os.environ, {"JWT_SECRET": "unit-test-root-secret", "LM_API_KEY": "env-key-private", "LLM_BASE_URL": "https://environment.example/v1"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = NULL"))

    def body(self, **changes):
        values = {"expected_revision": 0, "base_url": "https://provider.example/v1", "model": "test-model",
                  "api_key": "key-private-new", "http_timeout_secs": 23, "submission_limit": 5}
        values.update(changes)
        return LLMSettingsWrite.model_validate(values)

    def test_env_fallback_encrypted_override_and_masked_read(self):
        self.assertEqual(self.service.effective()["api_key"], "env-key-private")
        public = self.service.save(self.actor, self.body())
        self.assertEqual(public["revision"], 1)
        self.assertEqual(public["api_key_source"], "database")
        self.assertNotIn("key-private-new", json.dumps(public))
        with self.connection() as conn:
            stored = conn.execute(text("SELECT settings_json FROM admin_runtime_settings WHERE name = 'llm'")).scalar_one()
            audit = conn.execute(text("SELECT details FROM admin_audit_log")).scalar_one()
        self.assertNotIn("key-private-new", stored)
        self.assertNotIn("encrypted_api_key", audit)
        self.assertEqual(self.service.effective()["api_key"], "key-private-new")
        self.assertEqual(self.service.effective()["model"], "test-model")

    def test_invalid_environment_numbers_do_not_block_database_overrides_or_repair(self):
        with patch.dict(os.environ, {"LLM_HTTP_TIMEOUT_SECS": "old-invalid-value", "LLM_SUBMISSION_LIMIT": "NaN"}):
            self.assertEqual(self.service.public_view()["http_timeout_secs"], 120)
            self.service.save(self.actor, self.body())
            self.assertEqual(self.service.public_view()["http_timeout_secs"], 23)
            self.assertEqual(self.service.effective()["submission_limit"], 5)
            self.service.save(self.actor, self.body(expected_revision=1, api_key=None))

    def test_blank_key_keeps_saved_key_clear_key_uses_env_and_reset(self):
        self.service.save(self.actor, self.body())
        self.service.save(self.actor, self.body(expected_revision=1, api_key=""))
        self.assertEqual(self.service.effective()["api_key"], "key-private-new")
        self.service.save(self.actor, self.body(expected_revision=2, api_key=None, clear_api_key=True,
                                                base_url="https://environment.example/v1"))
        self.assertEqual(self.service.effective()["api_key"], "env-key-private")
        result = self.service.reset(self.actor, 3)
        self.assertEqual(result["source"], "environment")
        self.assertEqual(result["revision"], 4)

    def test_active_batches_pin_old_identity_and_allow_config_change(self):
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = 'batch-active' WHERE id = 12"))
        self.service.save(self.actor, self.body())
        from db.article_db import ArticleRepository
        from services.llm_connections import decrypt_connection
        with patch("db.article_db.get_db_connection", self.connection):
            snapshot = ArticleRepository().get_batch_connection("batch-active")
        old = decrypt_connection(snapshot["encrypted_connection"])
        self.assertEqual(old["api_key"], "env-key-private")
        self.assertEqual(old["base_url"], "https://environment.example/v1")
        values = self.body(expected_revision=1, api_key=None, model="new-model")
        self.service.save(self.actor, values)
        with self.assertRaises(ValueError):
            self.service.save(self.actor, values)

    def test_settings_and_audit_are_atomic_and_root_change_fails_closed(self):
        with patch("db.runtime_settings.add_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                self.service.save(self.actor, self.body())
        self.assertEqual(self.service.public_view()["revision"], 0)
        self.service.save(self.actor, self.body())
        with patch.dict(os.environ, {"JWT_SECRET": "different-root"}):
            with self.assertRaisesRegex(RuntimeError, "解密"):
                self.service.effective()
            self.service.reset(self.actor, 1)
        self.assertEqual(self.service.public_view()["source"], "environment")

    def test_connection_test_does_not_call_model_or_echo_sdk_error(self):
        self.service.save(self.actor, self.body())
        with patch("openai.OpenAI") as factory:
            client = factory.return_value.__enter__.return_value
            client.models.list.return_value.data = ["model-a"]
            self.assertTrue(self.service.test_connection()["ok"])
            client.chat.completions.create.assert_not_called()
            self.assertEqual(factory.call_args.kwargs["max_retries"], 0)
            client.models.list.side_effect = RuntimeError("key-private-new")
            with self.assertRaises(ValueError) as error:
                self.service.test_connection()
            self.assertNotIn("key-private-new", str(error.exception))

    def test_llm_service_uses_snapshot_for_model_parameters_and_disabled_submission(self):
        from services.LLM_service import LLMService
        self.service.save(self.actor, self.body())
        with patch("services.LLM_service.OpenAI"):
            llm = LLMService(config=self.service.effective())
        data = json.loads(llm._build_batch_file(["abstract"], [42]).getvalue().decode())
        self.assertEqual(data["body"]["model"], "test-model")
        self.assertEqual(data["body"]["temperature"], 0.25)
        llm.config["enabled"] = False
        llm.repo = MagicMock()
        llm.run_submission_cycle()
        llm.repo.get_pending_articles.assert_not_called()
