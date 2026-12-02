"""首次配置不接触真实服务；真实事务另由隔离 PostgreSQL 测试验证。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app.setup import create_setup_app
from services.bootstrap import BootstrapService, BootstrapStore, validate_connections


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.store = BootstrapStore(self.directory)
        self.store.prepare()

    def test_generated_key_survives_restart_and_corruption_fails_closed(self):
        secret = self.store.state["JWT_SECRET"]
        os.environ.pop("JWT_SECRET")
        second = BootstrapStore(self.directory)
        second.prepare()
        self.assertEqual(second.state["JWT_SECRET"], secret)
        self.assertEqual(second.state["setup_code"], self.store.state["setup_code"])
        self.store.path.write_text("{}", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            BootstrapStore(self.directory).prepare()
        self.assertEqual(self.store.path.read_text(), "{}")

    def test_environment_key_mismatch_does_not_replace_saved_key(self):
        os.environ["JWT_SECRET"] = "different-root"
        with self.assertRaises(RuntimeError):
            BootstrapStore(self.directory).prepare()
        self.assertNotEqual(json.loads(self.store.path.read_text())["JWT_SECRET"], "different-root")

    def test_saved_connections_survive_compose_defaults_on_restart(self):
        self.store.state.update(DATABASE_URL="chosen-database", REDIS_URL="chosen-cache")
        self.store.complete()
        os.environ.update(DATABASE_URL="compose-default-database", REDIS_URL="compose-default-cache")
        again = BootstrapStore(self.directory)
        again.prepare()
        self.assertEqual(again.state["DATABASE_URL"], "chosen-database")
        self.assertEqual(again.state["REDIS_URL"], "chosen-cache")

    def test_real_main_constructs_setup_server_before_normal_app(self):
        import run
        def stop_without_installing(server):
            self.assertIsNotNone(server.config.app)
            self.assertEqual(server.config.host, "127.0.0.1")
        with patch.dict(os.environ, {"PAPERPULSE_DATA_DIR": str(self.directory)}):
            with patch("sys.argv", ["run.py", "--host", "127.0.0.1", "--port", "8123", "--no-scheduler"]):
                with patch.object(run, "load_env"), patch("services.bootstrap.BootstrapService.detect_existing", return_value=False):
                    with patch("uvicorn.Server.run", stop_without_installing), patch.object(run, "run_application") as normal:
                        run.main()
        normal.assert_not_called()

    def test_startup_logs_do_not_show_url_credentials_or_query_secrets(self):
        from run import safe_connection_url
        value = safe_connection_url("redis://user:private-password@localhost:6379/0?password=private-query")
        self.assertEqual(value, "redis://localhost:6379/0")

    def test_bad_database_argument_is_not_copied_into_startup_logs(self):
        from sqlalchemy.exc import ArgumentError
        import run
        url = "postgresql+psycopg://user:secret-test-password@localhost:5432/example"
        with patch.dict(os.environ, {"DATABASE_URL": url}):
            with patch("sqlalchemy.create_engine", side_effect=ArgumentError(url)):
                with patch.object(run, "logger") as logs, self.assertRaises(SystemExit):
                    run.check_db()
        logs.error.assert_called_once()
        self.assertNotIn("secret-test-password", str(logs.mock_calls))

    def test_legacy_startup_without_admin_bypasses_setup(self):
        import run
        new_directory = self.directory / "legacy"
        with patch.dict(os.environ, {"PAPERPULSE_DATA_DIR": str(new_directory)}):
            with patch("sys.argv", ["run.py", "--no-scheduler"]), patch.object(run, "load_env"):
                with patch.object(run, "run_with_setup") as setup, patch.object(run, "run_application") as normal:
                    run.main()
        setup.assert_not_called()
        normal.assert_called_once()
        self.assertFalse(new_directory.exists())

    def test_recovery_failure_does_not_skip_other_recovery_or_business_startup(self):
        import run
        with patch("db.admin_operations.AdminOperationsRepository.recover_interrupted_runs", side_effect=RuntimeError):
            with patch("db.job_runs.JobRunRepository.recover_interrupted") as recover_jobs:
                with self.assertLogs("run", level="ERROR"):
                    run.recover_admin_runs()
        recover_jobs.assert_called_once()

    def test_setup_requires_code_origin_and_never_echoes_secrets(self):
        app = create_setup_app(self.store)
        with TestClient(app) as client:
            page = client.get("/admin")
            self.assertIn("首次配置", page.text)
            self.assertNotIn(self.store.state["setup_code"], page.text)
            self.assertNotIn(self.store.state["JWT_SECRET"], page.text)
            self.assertEqual(client.get("/admin/api/overview", follow_redirects=False).status_code, 303)
            payload = {"setup_code": "bad-code", "database_url": "secret-db-password", "redis_url": "secret-redis"}
            self.assertEqual(client.post("/setup/api/check", json=payload).status_code, 403)
            payload["setup_code"] = self.store.state["setup_code"]
            response = client.post("/setup/api/check", json=payload, headers={"Origin": "https://other.example"})
            self.assertEqual(response.status_code, 403)
            response = client.post("/setup/api/complete", json={**payload, "password": "private-password"})
            self.assertEqual(response.status_code, 422)
            for secret in payload.values():
                self.assertNotIn(secret, response.text)
            self.assertNotIn("private-password", response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_completed_setup_rejects_replay(self):
        code = self.store.state["setup_code"]
        self.store.complete()
        with TestClient(create_setup_app(self.store)) as client:
            response = client.post("/setup/api/check", json={"setup_code": code})
            self.assertEqual(response.status_code, 409)
        self.assertNotIn("setup_code", json.loads(self.store.path.read_text()))

    def test_connection_check_uses_supplied_defaults_and_does_not_save(self):
        self.store.state.update(DATABASE_URL="postgresql+psycopg://a:b@localhost/test", REDIS_URL="redis://localhost/0")
        app = create_setup_app(self.store)
        service = app.state.bootstrap_service
        before = self.store.path.read_text()
        with patch.object(service, "probe") as probe, TestClient(app) as client:
            response = client.post("/setup/api/check", json={"setup_code": self.store.state["setup_code"]})
        self.assertEqual(response.status_code, 200, response.text)
        probe.assert_called_once_with(self.store.state["DATABASE_URL"], self.store.state["REDIS_URL"])
        self.assertEqual(self.store.path.read_text(), before)

    def test_wrong_code_limit_and_invalid_database_type(self):
        service = BootstrapService(self.store)
        for attempt in range(30):
            with self.assertRaises(PermissionError):
                service.authorize("错误码")
        with self.assertRaises(PermissionError):
            service.authorize(self.store.state["setup_code"])
        with self.assertRaises(ValueError):
            validate_connections("sqlite:///test.db", "redis://localhost")

    def test_same_data_directory_has_exclusive_process_lock(self):
        with self.store.process_lock():
            with self.assertRaises(OSError):
                with BootstrapStore(self.directory).process_lock():
                    self.fail("a second process acquired the same directory")

    def test_completion_callback_runs_only_after_success(self):
        callback = Mock()
        app = create_setup_app(self.store, callback)
        payload = {"setup_code": self.store.state["setup_code"], "username": "new_admin",
                   "email": "admin@example.com", "password": "test-password-123"}
        with patch.object(app.state.bootstrap_service, "finish", side_effect=RuntimeError("private-database-password")):
            with TestClient(app) as client:
                response = client.post("/setup/api/complete", json=payload)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-database-password", response.text)
        callback.assert_not_called()
        with patch.object(app.state.bootstrap_service, "finish"), TestClient(app) as client:
            self.assertEqual(client.post("/setup/api/complete", json=payload).status_code, 200)
        callback.assert_called_once_with()
