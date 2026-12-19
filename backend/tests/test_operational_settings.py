import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.schemas.operational_settings import CrawlerSettingsWrite, MailSettingsWrite
from services.operational_settings import OperationalSettingsService, crawler_settings, environment_values, use_crawler_snapshot
from tests.admin_support import AdminDatabaseTestCase


class OperationalSettingsTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.actor = {"id": 1, "username": "admin"}
        self.service = OperationalSettingsService()
        env = patch.dict(os.environ, {"JWT_SECRET": "operational-test-root", "SMTP_KEY": "private-env-smtp",
                                     "SMTP_SERVER": "smtp.example.com", "SMTP_USERNAME": "sender@example.com",
                                     "Elsevier_KEY": "private-env-elsevier", "DATABASE_URL": "test-only-patched-connection"})
        env.start()
        self.addCleanup(env.stop)

    def mail(self, **changes):
        values = {"expected_revision": 0, "server": "smtp.example.com", "username": "sender@example.com",
                  "source_email": "sender@example.com", "password": "private-smtp"}
        values.update(changes)
        return MailSettingsWrite(**values)

    def crawler(self, **changes):
        values = {"expected_revision": 0, "elsevier_key": "private-elsevier", "article_workers": 3, "rsc_wait_ms": 1234}
        values.update(changes)
        return CrawlerSettingsWrite(**values)

    def test_independent_revisions_encryption_and_public_secrets_never_returned(self):
        self.service.save("mail", self.actor, self.mail())
        self.service.save("crawler", self.actor, self.crawler())
        for group, secret in (("mail", "private-smtp"), ("crawler", "private-elsevier")):
            public = self.service.public_view(group)
            self.assertEqual(public["revision"], 1)
            self.assertEqual(public["secret_source"], "database")
            self.assertNotIn(secret, json.dumps(public))
            self.assertNotIn("encrypted_", json.dumps(public))
        with self.connection() as conn:
            stored = conn.execute(text("SELECT settings_json FROM admin_runtime_settings WHERE name != 'llm'")).scalars().all()
            audit = conn.execute(text("SELECT details FROM admin_audit_log")).scalars().all()
        self.assertNotIn("private-smtp", str(stored))
        self.assertNotIn("private-elsevier", str(stored))
        self.assertNotIn("encrypted_", str(audit))
        self.assertEqual(self.service.repository.read()["revision"], 0)

    def test_blank_keeps_secret_clear_falls_back_environment_and_reset_is_versioned(self):
        self.service.save("mail", self.actor, self.mail())
        self.service.save("mail", self.actor, self.mail(expected_revision=1, password=""))
        self.assertEqual(self.service.effective("mail")["password"], "private-smtp")
        self.service.save("mail", self.actor, self.mail(expected_revision=2, password=None, clear_password=True))
        self.assertEqual(self.service.effective("mail")["password"], "private-env-smtp")
        with self.assertRaises(ValueError):
            self.service.reset("mail", self.actor, 0)
        self.assertEqual(self.service.reset("mail", self.actor, 3)["source"], "environment")
        self.service.save("crawler", self.actor, self.crawler())
        self.service.save("crawler", self.actor, self.crawler(expected_revision=1, elsevier_key=None, clear_elsevier_key=True))
        self.assertEqual(self.service.effective("crawler")["elsevier_key"], "private-env-elsevier")

    def test_audit_failure_rolls_back_and_task_lock_only_blocks_crawler_changes(self):
        import scheduler
        with patch("db.runtime_settings.add_audit", side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                self.service.save("crawler", self.actor, self.crawler())
        self.assertEqual(self.service.public_view("crawler")["revision"], 0)
        self.assertFalse(scheduler._scheduler_work_lock.locked())
        scheduler._scheduler_work_lock.acquire()
        try:
            with self.assertRaises(ValueError):
                self.service.save("crawler", self.actor, self.crawler())
            self.service.save("mail", self.actor, self.mail())
        finally:
            scheduler._scheduler_work_lock.release()

    def test_invalid_environment_values_can_be_repaired_and_overrides_win(self):
        with patch.dict(os.environ, {"SMTP_PORT": "bad-private-value", "ARTICLE_FETCH_EXECUTOR_WORKERS": "0", "RSS_FETCH_TIMEOUT_SECS": "NaN"}):
            self.assertEqual(environment_values("mail")["port"], 587)
            self.service.save("crawler", self.actor, self.crawler(rss_timeout_secs=12))
            config = self.service.effective("crawler")
            self.assertEqual(config["article_workers"], 3)
            self.assertEqual(config["rss_timeout_secs"], 12)

    def test_worker_preserves_fractional_timeouts_from_environment(self):
        from services.mail_service import mail_settings

        env = {
            "ARTICLE_FETCH_EXECUTOR_TIMEOUT_SECS": "60.5",
            "RSS_FETCH_TIMEOUT_SECS": "2.5",
            "IMAGE_CACHE_EXECUTOR_TIMEOUT_SECS": "90.25",
            "SMTP_TIMEOUT_SECS": "3.75",
            "ARTICLE_FETCH_EXECUTOR_WORKERS": "4",
            "SMTP_PORT": "2525",
        }
        with patch.dict(os.environ, env):
            crawler = crawler_settings()
            mail = mail_settings()
        for values, field, expected in (
            (crawler, "article_timeout_secs", 60.5),
            (crawler, "rss_timeout_secs", 2.5),
            (crawler, "image_timeout_secs", 90.25),
            (mail, "timeout_secs", 3.75),
            (crawler, "article_workers", 4),
            (mail, "port", 2525),
        ):
            with self.subTest(field=field):
                self.assertEqual(values[field], expected)
                self.assertIsInstance(values[field], type(expected))

    def test_worker_uses_known_config_during_optional_table_failure(self):
        from services.mail_service import mail_settings
        self.service.save("mail", self.actor, self.mail())
        self.assertEqual(mail_settings()["password"], "private-smtp")
        self.service.save("mail", self.actor, self.mail(expected_revision=1, password="updated-smtp"))
        failure = OperationalError("SELECT", {}, OSError("unavailable"))
        with patch("db.runtime_settings.RuntimeSettingsRepository.read", side_effect=failure):
            with self.assertLogs("services.settings_snapshot", level="WARNING"):
                self.assertEqual(mail_settings()["password"], "updated-smtp")
                self.assertEqual(crawler_settings()["article_workers"], environment_values("crawler")["article_workers"])
            with self.assertRaises(OperationalError):
                self.service.public_view("mail")

    def test_mail_new_destination_cannot_reuse_previous_password(self):
        self.service.save("mail", self.actor, self.mail())
        with self.assertRaisesRegex(ValueError, "新密钥"):
            self.service.save("mail", self.actor, self.mail(expected_revision=1, server="new.example.invalid", password=None))
        self.service.save("mail", self.actor, self.mail(expected_revision=1, server="new.example.invalid",
                                                       password=None, clear_password=True))
        self.assertIsNone(self.service.effective("mail")["password"])
        self.assertFalse(self.service.public_view("mail")["has_secret"])

    def test_each_send_reads_new_mail_config_and_uses_verified_tls_with_timeout(self):
        from services.mail_service import send_verification_email
        self.service.save("mail", self.actor, self.mail())
        with patch("services.mail_service.smtplib.SMTP") as smtp:
            send_verification_email("recipient@example.com", "123456")
            self.assertEqual(smtp.call_args.kwargs["timeout"], 20)
            client = smtp.return_value.__enter__.return_value
            client.starttls.assert_called_once()
            self.assertTrue(client.starttls.call_args.kwargs["context"].check_hostname)
            client.login.assert_called_with("sender@example.com", "private-smtp")
            self.assertEqual(client.send_message.call_args.args[0]["From"], "sender@example.com")
        self.service.save("mail", self.actor, self.mail(expected_revision=1, server="new.example.com", password="new-private", security="ssl", port=465))
        with patch("services.mail_service.smtplib.SMTP_SSL") as smtp:
            send_verification_email("recipient@example.com", "234567")
            self.assertEqual(smtp.call_args.args, ("new.example.com", 465))
            self.assertTrue(smtp.call_args.kwargs["context"].check_hostname)
            smtp.return_value.__enter__.return_value.login.assert_called_with("sender@example.com", "new-private")

    def test_mail_connection_test_never_sends_and_provider_errors_are_redacted(self):
        self.service.save("mail", self.actor, self.mail())
        with patch("services.mail_service.smtplib.SMTP") as smtp:
            self.assertTrue(self.service.test_mail_connection()["ok"])
            client = smtp.return_value.__enter__.return_value
            client.send_message.assert_not_called()
            client.login.side_effect = RuntimeError("private-smtp")
            with self.assertRaises(ValueError) as error:
                self.service.test_mail_connection()
            self.assertNotIn("private-smtp", str(error.exception))

    def test_missing_smtp_configuration_rolls_back_verification_quota(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers.auth import router
        from tests.test_admin_session import MemoryRedis

        class VerificationRedis(MemoryRedis):
            def incr_or_raise(self, key, amount=1, ttl=None):
                number = int(self.values.get(key, "0")) + amount
                self.values[key] = str(number)
                return number
            incr = incr_or_raise
            delete_value = MemoryRedis.delete_value_or_raise

        redis = VerificationRedis()
        email = "recipient@example.com"
        redis.values["vr_send_count:" + email] = "2"
        app = FastAPI()
        app.include_router(router)
        config = environment_values("mail")
        config["password"] = None
        with patch("app.routers.auth.get_client", return_value=redis), patch("services.mail_service.mail_settings", return_value=config), patch("services.mail_service.smtplib.SMTP") as smtp:
            with TestClient(app) as client:
                for attempt in range(2):
                    response = client.post("/auth/send_verification_code", json={"email": email})
                    self.assertEqual(response.status_code, 503, response.text)
                    self.assertNotIn("vr_code:" + email, redis.values)
                    self.assertNotIn("vr_send_last:" + email, redis.values)
                    self.assertEqual(redis.values["vr_send_count:" + email], "2")
            smtp.assert_not_called()

    def test_context_snapshot_is_stable_and_credentials_are_only_loaded_when_requested(self):
        self.service.save("crawler", self.actor, self.crawler())
        config = crawler_settings()
        self.assertNotIn("elsevier_key", config)
        with use_crawler_snapshot(config):
            self.assertEqual(crawler_settings(include_secret=True)["elsevier_key"], "private-elsevier")
            self.service.save("crawler", self.actor, self.crawler(expected_revision=1, article_workers=5, elsevier_key="new-private"))
            self.assertEqual(crawler_settings()["article_workers"], 3)
            self.assertEqual(crawler_settings(include_secret=True)["elsevier_key"], "private-elsevier")
        self.assertEqual(crawler_settings()["article_workers"], 5)
        self.assertEqual(crawler_settings(include_secret=True)["elsevier_key"], "new-private")

    def test_fetcher_reads_rss_navigation_and_elsevier_settings(self):
        from utils.fetcher.RSC_fetcher import RSCFetcher
        from utils.fetcher.Elsevier_fetcher import ElsevierFetcher
        self.service.save("crawler", self.actor, self.crawler(user_agent="Configured-UA/1", rss_timeout_secs=11))
        config = crawler_settings()
        with use_crawler_snapshot(config):
            fetcher = RSCFetcher(browser_manager=object())
            response = SimpleNamespace(text="<rss><channel></channel></rss>", content=b"<rss><channel></channel></rss>", status_code=200, raise_for_status=lambda: None)
            with patch("utils.fetcher.Base_fetcher.impersonated_get", return_value=response) as get:
                self.assertEqual(fetcher.fetch_list(), [])
            self.assertEqual(get.call_args.kwargs["timeout"], 11)
            self.assertEqual(get.call_args.kwargs["fallback_headers"]["User-Agent"], "Configured-UA/1")
            fetcher._get_playwright_content = AsyncMock(return_value="")
            asyncio.run(fetcher.fetch_details({"link": "https://example.com/paper"}))
            self.assertEqual(fetcher._get_playwright_content.call_args.kwargs["idle_wait_ms"], 1234)
            self.assertEqual(ElsevierFetcher(browser_manager=object()).elsevier_key, "private-elsevier")

    def test_browser_capacity_changes_only_replace_a_closed_pool(self):
        from utils import browser_manager
        config = environment_values("crawler", {"browser_pool_size": 2, "browser_max_pages": 3})
        old = browser_manager.BrowserManager(1, 1)
        with patch.object(browser_manager, "_browser_manager", old), patch.object(browser_manager, "crawler_settings", return_value=config):
            old.browser_pool = [object()]
            with self.assertRaises(RuntimeError):
                browser_manager.get_browser_manager()
            self.assertEqual(old.max_browsers, 1)
            old.browser_pool = []
            new = browser_manager.get_browser_manager()
            self.assertIsNot(new, old)
            self.assertEqual((new.max_browsers, new.max_browser_pages), (2, 3))

    def test_validation_bounds_headers_and_decryption_recovery(self):
        for values in ({"user_agent": "bad\r\nHeader"}, {"article_workers": 0}, {"attempts": 6}, {"browser_pool_size": True}, {"rss_timeout_secs": float("nan")}, {"elsevier_key": "bad key"}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.crawler(**values)
        self.service.save("crawler", self.actor, self.crawler())
        with patch.dict(os.environ, {"JWT_SECRET": "changed-root"}):
            self.assertEqual(self.service.effective("crawler", include_secret=False)["article_workers"], 3)
            with self.assertRaises(RuntimeError):
                self.service.effective("crawler")
            self.service.reset("crawler", self.actor, 1)
