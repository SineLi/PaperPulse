"""显式开启的 PostgreSQL 集成测试；每次只操作新建的独立 schema。"""

import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from services.admin_service import AdminService
from services.admin_operations import AdminOperationsService


@unittest.skipUnless(os.getenv("ADMIN_TEST_DATABASE_URL"), "set ADMIN_TEST_DATABASE_URL for PostgreSQL tests")
class AdminPostgresTests(unittest.TestCase):
    def bootstrap_store(self, directory):
        from services.bootstrap import BootstrapStore
        from sqlalchemy.engine import make_url
        url = make_url(os.environ["ADMIN_TEST_DATABASE_URL"]).update_query_dict({"options": "-csearch_path=" + self.schema})
        store = BootstrapStore(directory)
        with patch.dict(os.environ, {"DATABASE_URL": url.render_as_string(hide_password=False),
                                  "REDIS_URL": os.environ["ADMIN_TEST_REDIS_URL"]}, clear=True):
            store.prepare()
        return store

    @unittest.skipUnless(os.getenv("ADMIN_TEST_REDIS_URL"), "requires isolated Redis")
    def test_oobe_real_install_crash_recovery_and_directory_identity(self):
        from tempfile import TemporaryDirectory
        from sqlalchemy.engine import make_url
        from app.setup import SetupInput
        from services.bootstrap import BootstrapService, BootstrapStore
        from utils.auth import verify_password
        with self.connection() as conn:
            conn.execute(text("DELETE FROM users"))
            conn.execute(text("DELETE FROM articles"))
        with TemporaryDirectory() as directory, TemporaryDirectory() as other:
            store = self.bootstrap_store(directory)
            body = SetupInput(setup_code=store.state["setup_code"], username="first_admin",
                              email="first@example.com", password="initial-test-password")
            # 数据库已提交而本地完成标记未落盘，模拟进程在这一时刻退出。
            with patch.object(store, "complete", side_effect=OSError("simulated disk failure")):
                with self.assertRaises(OSError):
                    BootstrapService(store).finish(body)
            recovered = BootstrapStore(directory)
            with patch.dict(os.environ, {}, clear=True):
                recovered.prepare()
            self.assertTrue(BootstrapService(recovered).detect_existing())
            with self.connection() as conn:
                row = conn.execute(text("SELECT * FROM users")).mappings().one()
                self.assertEqual(row["role"], 3)
                self.assertTrue(verify_password("initial-test-password", row["password_hash"]))
                self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM admin_audit_log WHERE action='installation_complete'")).scalar(), 1)
            alien = self.bootstrap_store(other)
            with self.assertRaises(RuntimeError):
                BootstrapService(alien).detect_existing()
            with self.assertRaises(LookupError):
                BootstrapService(recovered).finish(body)
            root = recovered.state["JWT_SECRET"]
            installed_id = recovered.state["installation_id"]
            cache = make_url(recovered.state["REDIS_URL"]).set(database="2").render_as_string(hide_password=False)
            BootstrapService(recovered).replace_saved_connections(recovered.state["DATABASE_URL"], cache)
            self.assertEqual(recovered.state["REDIS_URL"], cache)
            self.assertEqual(recovered.state["JWT_SECRET"], root)
            self.assertEqual(recovered.state["installation_id"], installed_id)
            self.assertTrue(BootstrapService(recovered).detect_existing())

    @unittest.skipUnless(os.getenv("ADMIN_TEST_REDIS_URL"), "requires isolated Redis")
    def test_oobe_rollback_cannot_claim_another_installation(self):
        from tempfile import TemporaryDirectory
        from app.setup import SetupInput
        from services.bootstrap import BootstrapService
        with self.connection() as conn:
            conn.execute(text("DELETE FROM users"))
            conn.execute(text("DELETE FROM articles"))
        with TemporaryDirectory() as first_dir, TemporaryDirectory() as second_dir:
            first = self.bootstrap_store(first_dir)
            body = SetupInput(setup_code=first.state["setup_code"], username="admin_a", email="a@example.com", password="first-password-123")
            with patch("db.admin_operations.add_audit", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    BootstrapService(first).finish(body)
            with self.connection() as conn:
                self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM users")).scalar(), 0)
                self.assertIsNone(conn.execute(text("SELECT initialized_at FROM admin_installation")).scalar())
            second = self.bootstrap_store(second_dir)
            body = SetupInput(setup_code=second.state["setup_code"], username="admin_b", email="b@example.com", password="second-password-123")
            BootstrapService(second).finish(body)
            with self.assertRaises(RuntimeError):
                BootstrapService(first).detect_existing()

    @unittest.skipUnless(os.getenv("ADMIN_TEST_REDIS_URL"), "requires isolated Redis")
    def test_populated_legacy_database_cannot_be_claimed_by_setup(self):
        from tempfile import TemporaryDirectory
        from app.setup import SetupInput
        from services.bootstrap import BootstrapService
        with self.connection() as conn:
            conn.execute(text("UPDATE users SET role=1 WHERE role=3"))
        with TemporaryDirectory() as directory:
            service = BootstrapService(self.bootstrap_store(directory))
            with patch("services.bootstrap.migrate") as migrate:
                with self.assertRaisesRegex(RuntimeError, "已有业务数据"):
                    service.detect_existing()
                body = SetupInput(setup_code=service.store.state["setup_code"], username="new_account",
                                  email="new@example.com", password="new-test-password")
                with self.assertRaisesRegex(LookupError, "已有业务数据"):
                    service.finish(body)
                migrate.assert_not_called()

    @unittest.skipUnless(os.getenv("ADMIN_TEST_REDIS_URL"), "requires isolated Redis")
    def test_setup_can_adopt_an_existing_admin_marker_with_original_root(self):
        from tempfile import TemporaryDirectory
        from services.bootstrap import BootstrapService
        with self.connection() as conn:
            conn.execute(text("UPDATE admin_installation SET initialized_at = CURRENT_TIMESTAMP"))
        with TemporaryDirectory() as directory:
            store = self.bootstrap_store(directory)
            original_root = "original-fixture-root"
            store.state.update(JWT_SECRET=original_root, generated_secret=False)
            self.assertTrue(BootstrapService(store).detect_existing())
            self.assertEqual(store.state["JWT_SECRET"], original_root)
        with self.connection() as conn:
            marker = conn.execute(text("SELECT installation_id, root_fingerprint FROM admin_installation")).one()
            self.assertIsNotNone(marker.installation_id)
            self.assertIsNotNone(marker.root_fingerprint)

    def test_deployment_grant_preserves_password_and_audits_once(self):
        from scripts.grant_admin import grant
        with self.connection() as conn:
            existing = conn.execute(text("SELECT username, password_hash FROM users WHERE id=1")).mappings().one()
            conn.execute(text("UPDATE users SET role=1 WHERE id=1"))
        with patch("scripts.grant_admin.get_db_connection", self.connection):
            self.assertTrue(grant(existing["username"]))
            self.assertFalse(grant(existing["username"]))
        with self.connection() as conn:
            user = conn.execute(text("SELECT role, password_hash FROM users WHERE id=1")).mappings().one()
            self.assertEqual(user["role"], 3)
            self.assertEqual(user["password_hash"], existing["password_hash"])
            audit = conn.execute(text("SELECT actor_name FROM admin_audit_log WHERE action='deployment_admin_grant'")).scalar_one()
            self.assertEqual(audit, "deployment-operator")

    def test_job_counts_actual_insert_conflicts_and_rollback(self):
        from services.article_services import ArticleService
        from services.job_runs import record_job
        from db.job_runs import JobRunRepository
        rows = [{"title": "Telemetry example", "link": "https://example.invalid/telemetry", "abstract": "abstract", "journal": "100%_Nature"}]
        with patch.dict(os.environ, {"DATABASE_URL": "patched-isolated-only"}):
            with patch("services.article_services.get_db_connection", self.connection):
                with record_job("article_fetch", "manual") as first:
                    ArticleService().insert_articles(rows)
                with record_job("article_fetch", "manual") as second:
                    ArticleService().insert_articles(rows)
        self.assertEqual(first.metrics["articles_added"], 1)
        self.assertEqual(second.metrics["articles_added"], 0)
        self.assertEqual(JobRunRepository().recent_summary()["totals"]["articles_added"], 1)

    @unittest.skipUnless(os.getenv("ADMIN_TEST_REDIS_URL"), "requires isolated Redis")
    def test_oobe_process_switches_to_normal_app_and_survives_restart(self):
        """真实启动入口：无 .env/JWT 也能安装，完成后同一端口直接登录。"""
        import json
        import socket
        import subprocess
        import sys
        import time
        from tempfile import TemporaryDirectory
        import httpx
        from sqlalchemy.engine import make_url

        with self.connection() as conn:
            conn.execute(text("DELETE FROM users"))
            conn.execute(text("DELETE FROM articles"))
        url = make_url(os.environ["ADMIN_TEST_DATABASE_URL"]).update_query_dict({"options": "-csearch_path=" + self.schema})
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        with TemporaryDirectory() as directory:
            environment = dict(os.environ)
            environment.pop("JWT_SECRET", None)
            environment.update(DATABASE_URL=url.render_as_string(hide_password=False),
                REDIS_URL=os.environ["ADMIN_TEST_REDIS_URL"], PAPERPULSE_DATA_DIR=directory, PYTHONUTF8="1",
                ADMIN_WRITE_MODULES="crawler")
            endpoint = "http://127.0.0.1:" + str(port)

            def start():
                return subprocess.Popen([sys.executable, "run.py", "--host", "127.0.0.1", "--port", str(port), "--no-scheduler"],
                    cwd=Path(__file__).resolve().parents[1], env=environment,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

            def stop(process):
                if process.poll() is None:
                    if os.name == "nt":
                        # Windows venv 启动器有子进程；仅终止本测试创建的进程树。
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
                    else:
                        process.terminate()
                    process.wait(timeout=10)

            def wait_for(client, path, expected):
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    try:
                        response = client.get(endpoint + path)
                        if expected in response.text:
                            return response
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.1)
                self.fail("OOBE process did not reach expected page")

            process = start()
            try:
                with httpx.Client(timeout=10, follow_redirects=True) as client:
                    wait_for(client, "/setup", "setup-form")
                    state = json.loads((Path(directory) / "bootstrap.json").read_text())
                    result = client.post(endpoint + "/setup/api/complete", json={
                        "setup_code": state["setup_code"], "username": "process_admin", "email": "process@example.com",
                        "password": "process-test-password"})
                    self.assertEqual(result.status_code, 200)
                    wait_for(client, "/admin/login", "admin-login-form")
                    csrf = client.get(endpoint + "/admin/session/csrf").json()["csrf_token"]
                    login = client.post(endpoint + "/admin/session/login", json={
                        "username": "process_admin", "password": "process-test-password", "csrf_token": csrf})
                    self.assertEqual(login.status_code, 200)
                    paused = client.post(endpoint + "/admin/api/scheduler/pause", json={"expected_revision": 0},
                        headers={"X-Admin-CSRF": login.json()["csrf_token"]})
                    self.assertEqual(paused.status_code, 200)
                    self.assertTrue(paused.json()["paused"])
                    saved_cookies = client.cookies
                    self.assertEqual(client.get(endpoint + "/admin/api/activity").status_code, 200)
                    self.assertEqual(client.post(endpoint + "/setup/api/complete", json={}).status_code, 404)
            finally:
                stop(process)
            key = json.loads((Path(directory) / "bootstrap.json").read_text())["JWT_SECRET"]
            process = start()
            try:
                with httpx.Client(timeout=10, cookies=saved_cookies) as client:
                    wait_for(client, "/admin/login", "admin-login-form")
                    status = client.get(endpoint + "/admin/api/scheduler").json()
                    self.assertTrue(status["paused"])
                    self.assertFalse(status["enabled"])
                self.assertEqual(json.loads((Path(directory) / "bootstrap.json").read_text())["JWT_SECRET"], key)
            finally:
                stop(process)

    def setUp(self):
        environment = patch.dict(os.environ, {})
        environment.start()
        self.addCleanup(environment.stop)
        url = os.environ["ADMIN_TEST_DATABASE_URL"]
        self.schema = "admin_test_" + uuid4().hex
        self.base_engine = create_engine(url)
        self.addCleanup(self.base_engine.dispose)
        with self.base_engine.begin() as conn:
            # schema 名称只由本测试生成，不接受外部标识符输入。
            conn.execute(text('CREATE SCHEMA "' + self.schema + '"'))
        self.addCleanup(self.drop_schema)
        self.engine = create_engine(url, connect_args={"options": "-csearch_path=" + self.schema})
        self.addCleanup(self.engine.dispose)
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "db/alembic"))
        # psycopg 支持 options=-csearch_path=xxx；本地测试 URL 不包含其他查询参数。
        separator = "&"
        if "?" not in url:
            separator = "?"
        migration_url = url + separator + "options=-csearch_path=" + self.schema
        with patch.dict(os.environ, {"DATABASE_URL": migration_url}):
            command.upgrade(cfg, "head")
        for module in ("db.admin_repository", "db.admin_operations", "db.admin_users", "db.admin_cache", "db.user_access", "db.admin_journals", "db.runtime_settings", "db.job_runs", "db.article_db", "db.scheduler_control"):
            patcher = patch(module + ".get_db_connection", self.connection)
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.connection() as conn:
            conn.execute(text("""
                INSERT INTO users (id, username, email, password_hash, role)
                VALUES (1, 'admin', 'admin@example.com', 'test-only', 3)
            """))
            conn.execute(text("""
                INSERT INTO journals (id, name, publisher, rss_url, crawler_enabled)
                VALUES (1, '100%_Nature', 'Springer Nature', 'https://nature.com/rss', TRUE)
            """))

    @contextmanager
    def connection(self):
        with self.engine.begin() as conn:
            yield conn

    def drop_schema(self):
        # 清理范围是上面新建的随机测试 schema，不触碰 public 或已有数据。
        with self.base_engine.begin() as conn:
            conn.execute(text('DROP SCHEMA "' + self.schema + '" CASCADE'))

    def test_real_postgres_queries_override_and_audit_transaction(self):
        service = AdminService()
        self.assertEqual(service.list_journals(q="%_")["total"], 1)
        self.assertEqual(service.list_journals(q="\\")["total"], 0)
        self.assertEqual(service.get_journal(1)["article_count"], 0)
        self.assertEqual(service.get_overview()["journals"]["total"], 1)
        self.assertEqual(service.list_articles()["total"], 0)
        operations = AdminOperationsService()
        actor = {"id": 1, "username": "admin"}
        operations.set_crawler_mode(actor, [1], "disabled")
        self.assertFalse(service.get_journal(1)["crawler_enabled"])
        self.assertTrue(service.get_journal(1)["automatic_enabled"])
        with patch("db.admin_operations.add_audit", side_effect=RuntimeError("test rollback")):
            with self.assertRaises(RuntimeError):
                operations.set_crawler_mode(actor, [1], "enabled")
        self.assertFalse(service.get_journal(1)["crawler_enabled"])
        self.assertEqual(len(operations.repository.list_audit()), 1)
        operations.set_crawler_mode(actor, [1], "auto")
        self.assertTrue(service.get_journal(1)["crawler_enabled"])

    def test_real_fetcher_selection_respects_override_and_requested_ids(self):
        from utils import main_fetcher
        class FakeBrowserPool:
            async def close_all_browsers(self):
                pass
        service = AdminOperationsService()
        service.set_crawler_mode({"id": 1, "username": "admin"}, [1], "disabled")
        # 强制停用时，抓取流程应在创建任何抓取器之前返回。
        with patch.object(main_fetcher, "get_db_connection", self.connection):
            with patch.object(main_fetcher, "get_browser_manager", return_value=FakeBrowserPool()):
                main_fetcher.run_enabled_fetchers(journal_ids=[1])

    @unittest.skipUnless(os.getenv("ADMIN_TEST_REDIS_URL"), "set ADMIN_TEST_REDIS_URL for real session test")
    def test_real_redis_login_cookie_csrf_and_logout(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.routers.admin import router as admin_router
        from app.routers.admin_session import router as session_router
        from services.admin_session import SESSION_COOKIE, session_key
        from utils.auth import hash_password
        from utils.redis_client import RedisClient

        redis_client = RedisClient(os.environ["ADMIN_TEST_REDIS_URL"], prefix=self.schema + ":")
        self.addCleanup(self.clear_redis, redis_client)
        with self.connection() as conn:
            conn.execute(text("UPDATE users SET password_hash = :password WHERE id = 1"),
                         {"password": hash_password("admin-test-password")})
        app = FastAPI()
        app.state.admin_write_modules = frozenset({"crawler"})
        app.include_router(admin_router)
        app.include_router(session_router)
        with patch("services.admin_session.get_client", return_value=redis_client):
            with patch("services.user_services.get_db_connection", self.connection):
                with TestClient(app) as client:
                    csrf = client.get("/admin/session/csrf").json()["csrf_token"]
                    response = client.post("/admin/session/login", json={
                        "username": "admin", "password": "admin-test-password", "csrf_token": csrf,
                    })
                    self.assertEqual(response.status_code, 200, response.text)
                    token = client.cookies.get(SESSION_COOKIE)
                    self.assertGreater(redis_client.ttl_or_raise(session_key(token)), 0)
                    self.assertEqual(client.get("/admin/api/overview").status_code, 200)
                    csrf = response.json()["csrf_token"]
                    response = client.post("/admin/api/journals/crawler-mode", json={"ids": [1], "mode": "disabled"},
                                           headers={"X-Admin-CSRF": csrf})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(client.post("/admin/session/logout", headers={"X-Admin-CSRF": csrf}).status_code, 200)
                    self.assertIsNone(redis_client.get_value_or_raise(session_key(token)))
                    self.assertEqual(client.get("/admin/api/me").status_code, 401)

    def clear_redis(self, redis_client):
        # 仅删除本次随机测试前缀下的键，绝不执行 FLUSHDB。
        keys = list(redis_client.client.scan_iter(match=redis_client.prefix + "*"))
        if keys:
            redis_client.client.delete(*keys)

    def test_real_cache_statistics_and_role_change_rollback(self):
        from services.admin_cache import AdminCacheService
        from services.admin_users import AdminUserService
        with self.connection() as conn:
            conn.execute(text("""
                INSERT INTO articles (title, link, journal_id, graphical_abstract, ga_cache_status, ga_cache_next_retry_at)
                VALUES ('cache test', 'https://example.invalid/cache-test', 1, 'https://example.invalid/image', 'failed', '2000-01-01')
            """))
            conn.execute(text("INSERT INTO users (id, username, email, password_hash, role) VALUES (2, 'normal', 'normal@example.invalid', 'not-a-password', 1)"))
        cache = AdminCacheService()
        self.assertEqual(cache.summary()["retry_due"], 1)
        self.assertEqual(cache.list_images(state="retry_due")["total"], 1)
        users = AdminUserService()
        self.assertEqual(users.list_users(q="normal")["total"], 1)
        actor = {"id": 1, "username": "admin"}
        with patch("db.admin_users.add_audit", side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                users.change_role(actor, 2, 0, 1)
        self.assertEqual(users.get_user(2)["role"], 1)
        users.change_role(actor, 2, 0, 1)
        self.assertEqual(users.get_user(2)["role"], 0)

    def test_concurrent_admin_demotion_keeps_an_administrator(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from services.admin_users import AdminUserService
        with self.connection() as conn:
            conn.execute(text("INSERT INTO users (id, username, email, password_hash, role) VALUES (2, 'admin2', 'admin2@example.invalid', 'not-a-password', 3)"))
        barrier = Barrier(2)
        def demote(actor_id, target_id):
            barrier.wait(timeout=5)
            try:
                AdminUserService().change_role({"id": actor_id, "username": "admin"}, target_id, 1, 3)
                return "changed"
            except (PermissionError, ValueError):
                return "rejected"
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(demote, 1, 2)
            second = pool.submit(demote, 2, 1)
            results = [first.result(timeout=10), second.result(timeout=10)]
        self.assertEqual(results.count("changed"), 1)
        with self.connection() as conn:
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM users WHERE role = 3")).scalar_one(), 1)

    def test_journal_crud_catalog_revision_foreign_keys_and_rollback(self):
        from app.schemas.admin_journals import JournalValues
        from services.admin_journals import AdminJournalService
        service = AdminJournalService()
        reader = AdminService()
        actor = {"id": 1, "username": "admin"}
        values = JournalValues(name="CRUD test", rss_url="https://example.invalid/rss", impact_factor=5.1).model_dump()
        with self.connection() as conn:
            # fixture 之前手动写了 ID=1；把专用测试 schema 的序列移到该记录之后。
            conn.execute(text("SELECT setval(pg_get_serial_sequence('journals', 'id'), 1, true)"))
            before = conn.execute(text("SELECT revision FROM journal_catalog_state")).scalar_one()
        journal_id = service.create(actor, values)
        journal = reader.get_journal(journal_id)
        values.update(name="Updated CRUD test", impact_factor=6.2, impact_factor_5year=5.8)
        service.update(actor, journal_id, values, journal["updated_at"])
        with self.assertRaises(ValueError):
            service.update(actor, journal_id, values, journal["updated_at"])
        journal = reader.get_journal(journal_id)
        with patch("db.admin_journals.add_audit", side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                service.update(actor, journal_id, dict(values, name="Must roll back"), journal["updated_at"])
        self.assertEqual(reader.get_journal(journal_id)["name"], "Updated CRUD test")
        with self.connection() as conn:
            conn.execute(text("INSERT INTO user_journal_subscriptions (user_id, journal_id) VALUES (1, :id)"), {"id": journal_id})
        # 订阅触发器也可能更新期刊时间，重新读取版本后单独验证引用保护。
        journal = reader.get_journal(journal_id)
        with self.assertRaisesRegex(ValueError, "关联"):
            service.delete(actor, journal_id, journal["name"], journal["updated_at"])
        with self.connection() as conn:
            conn.execute(text("DELETE FROM user_journal_subscriptions WHERE journal_id = :id"), {"id": journal_id})
        journal = reader.get_journal(journal_id)
        service.delete(actor, journal_id, journal["name"], journal["updated_at"])
        self.assertIsNone(reader.get_journal(journal_id))
        with self.connection() as conn:
            self.assertEqual(conn.execute(text("SELECT revision FROM journal_catalog_state")).scalar_one(), before + 3)
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM admin_audit_log")).scalar_one(), 3)

    def test_llm_encrypted_config_versions_active_batch_and_atomic_audit(self):
        from app.schemas.admin_settings import LLMSettingsWrite
        from services.runtime_settings import RuntimeSettingsService
        actor = {"id": 1, "username": "admin"}
        service = RuntimeSettingsService()
        body = LLMSettingsWrite(expected_revision=0, base_url="https://example.invalid/v1", model="test", api_key="private-pg-test-key")
        with patch.dict(os.environ, {"JWT_SECRET": "private-test-root"}):
            service.save(actor, body)
            self.assertEqual(service.effective()["api_key"], "private-pg-test-key")
            with self.connection() as conn:
                stored = conn.execute(text("SELECT settings_json FROM admin_runtime_settings WHERE name = 'llm'")).scalar_one()
                self.assertNotIn("private-pg-test-key", stored)
                conn.execute(text("INSERT INTO articles (title, link, journal_id, llm_status) VALUES ('test', 'https://example.invalid/batch', 1, 'batch-live')"))
            service.reset(actor, 1)
            with self.connection() as conn:
                pinned = conn.execute(text("SELECT encrypted_connection FROM llm_batch_connections WHERE id='batch-live'")).scalar_one()
                from services.llm_connections import decrypt_connection
                self.assertEqual(decrypt_connection(pinned)["api_key"], "private-pg-test-key")
            body.expected_revision = 2
            body.api_key = None
            body.model = "new-test-model"
            service.save(actor, body)
            with self.assertRaisesRegex(ValueError, "修改"):
                service.save(actor, body)
            body.expected_revision = 3
            with patch("db.runtime_settings.add_audit", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    service.save(actor, body)
            self.assertEqual(service.public_view()["revision"], 3)

    def test_csv_import_mixed_ids_sequence_stale_and_atomic_audit(self):
        from app.schemas.admin_journals import JournalValues
        from services.admin_journals import AdminJournalService
        from services.admin_journal_import import AdminJournalImportService
        from tests.test_admin_session import MemoryRedis
        service = AdminJournalImportService()
        actor = {"id": 1, "username": "admin"}
        source = b"id,name,if,sci\n1,100%_Nature,7.6,4\n100,CSV explicit,2,3\n,CSV automatic,3,2\n"
        with patch("services.admin_journal_import.get_client", return_value=MemoryRedis()):
            invalid = service.preview(actor, b"id,name\n2147483647,Out of space\n")
            self.assertEqual(invalid["error_count"], 1)
            self.assertIsNone(invalid["token"])
            preview = service.preview(actor, source)
            self.assertEqual(preview["error_count"], 0)
            with self.connection() as conn:
                sequence_before = conn.execute(text("SELECT last_value, is_called FROM journals_id_seq")).one()
            with patch("db.admin_journals.add_audit", side_effect=RuntimeError("test rollback")):
                with self.assertRaises(RuntimeError):
                    service.confirm(actor, preview["token"])
            self.assertIsNone(AdminService().get_journal(100))
            self.assertIsNone(AdminService().get_journal(1)["impact_factor"])
            with self.connection() as conn:
                sequence_after = conn.execute(text("SELECT last_value, is_called FROM journals_id_seq")).one()
                self.assertEqual(sequence_after, sequence_before)
            service.confirm(actor, preview["token"])
            self.assertEqual(AdminService().get_journal(100)["sci"], 3)
            self.assertEqual(AdminService().get_journal(1)["sci"], 4)
            created = AdminJournalService().create(actor, JournalValues(name="After CSV").model_dump())
            self.assertGreater(created, 100)
            with self.connection() as conn:
                ids = conn.execute(text("SELECT id FROM journals")).scalars().all()
                self.assertEqual(len(ids), len(set(ids)))
                self.assertGreater(conn.execute(text("SELECT revision FROM journal_catalog_state")).scalar_one(), 1)
            preview = service.preview(actor, b"name,if\n100%_Nature,8\n")
            with self.connection() as conn:
                conn.execute(text("UPDATE journals SET publisher = 'Changed after preview' WHERE id = 1"))
            with self.assertRaisesRegex(ValueError, "变化"):
                service.confirm(actor, preview["token"])

    def test_csv_confirm_does_not_block_writes_to_untouched_journals(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from db.admin_operations import add_audit
        from services.admin_journal_import import AdminJournalImportService
        from tests.test_admin_session import MemoryRedis
        service = AdminJournalImportService()
        actor = {"id": 1, "username": "admin"}
        audit_reached = Event()
        release = Event()
        with self.connection() as conn:
            conn.execute(text("INSERT INTO journals (id, name, crawler_enabled) VALUES (2, 'Untouched', TRUE)"))

        def hold_transaction(conn, actor, action, details):
            audit_reached.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test failed to release import")
            return add_audit(conn, actor, action, details)

        with patch("services.admin_journal_import.get_client", return_value=MemoryRedis()):
            preview = service.preview(actor, b"id,name,if\n1,100%_Nature,8.7\n")
            with patch("db.admin_journals.add_audit", side_effect=hold_transaction):
                with ThreadPoolExecutor(max_workers=1) as worker:
                    future = worker.submit(service.confirm, actor, preview["token"])
                    try:
                        self.assertTrue(audit_reached.wait(timeout=3))
                        with self.connection() as conn:
                            conn.execute(text("SET LOCAL lock_timeout = '200ms'"))
                            result = conn.execute(text("UPDATE journals SET crawler_enabled = FALSE WHERE id = 2 RETURNING id"))
                            self.assertEqual(result.scalar_one(), 2)
                    finally:
                        release.set()
                    self.assertEqual(future.result(timeout=5)["updated"], 1)

    def test_downgrade_refuses_to_drop_active_batch_connections(self):
        from sqlalchemy.exc import DBAPIError
        with self.connection() as conn:
            conn.execute(text("""INSERT INTO articles (title, link, llm_status)
                VALUES ('Active batch fixture', 'https://example.invalid/active-batch', 'local-fixture')"""))
        root = Path(__file__).resolve().parents[1]
        cfg = Config(str(root / "alembic.ini"))
        cfg.set_main_option("script_location", str(root / "db/alembic"))
        with self.assertRaisesRegex(DBAPIError, "Resolve in-flight LLM batches"):
            with self.connection() as conn:
                cfg.attributes["connection"] = conn
                command.downgrade(cfg, "d4e5f6071829")
        with self.connection() as conn:
            self.assertEqual(conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one(), "f60718293a4b")

    def test_csv_full_repository_catalog_and_unchanged_reimport(self):
        from services.admin_journal_import import AdminJournalImportService
        from tests.test_admin_session import MemoryRedis
        from utils.redis_client import RedisClient
        # 有真实 Redis URL 时也验证整份目录的预览暂存；清理仅限本测试前缀。
        redis_client = MemoryRedis()
        if os.getenv("ADMIN_TEST_REDIS_URL"):
            redis_client = RedisClient(os.environ["ADMIN_TEST_REDIS_URL"], prefix=self.schema + ":")
            self.addCleanup(self.clear_redis, redis_client)
        content = (Path(__file__).resolve().parents[1] / "journals.csv").read_bytes()
        service = AdminJournalImportService()
        actor = {"id": 1, "username": "admin"}
        with patch("services.admin_journal_import.get_client", return_value=redis_client):
            preview = service.preview(actor, content)
            self.assertEqual(preview["error_count"], 0)
            self.assertEqual(preview["total"], 31120)
            self.assertEqual(len(preview["items"]), 100)
            result = service.confirm(actor, preview["token"])
            self.assertEqual(result["created"], 31119)
            with self.connection() as conn:
                self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM journals")).scalar_one(), 31120)
            preview = service.preview(actor, content)
            self.assertEqual(preview["unchanged"], 31120)
            self.assertEqual(preview["updated"], 0)
            with self.connection() as conn:
                revision = conn.execute(text("SELECT revision FROM journal_catalog_state")).scalar_one()
            service.confirm(actor, preview["token"])
            with self.connection() as conn:
                # 重传相同文件不刷更新时间，也不触发目录全量同步。
                self.assertEqual(conn.execute(text("SELECT revision FROM journal_catalog_state")).scalar_one(), revision)

    def test_operational_migration_dynamic_read_cas_and_audit_rollback(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from app.schemas.operational_settings import MailSettingsWrite, CrawlerSettingsWrite
        from services.operational_settings import OperationalSettingsService, crawler_settings
        from services.mail_service import mail_settings
        actor = {"id": 1, "username": "admin"}
        service = OperationalSettingsService()
        with patch.dict(os.environ, {"JWT_SECRET": "pg-operational-test-root", "DATABASE_URL": "patched-test-schema-only"}):
            service.save("mail", actor, MailSettingsWrite(expected_revision=0, server="smtp.example.com", password="private-pg-smtp"))
            service.save("crawler", actor, CrawlerSettingsWrite(expected_revision=0, article_workers=5, browser_pool_size=3, elsevier_key="private-pg-elsevier"))
            self.assertEqual(crawler_settings()["article_workers"], 5)
            self.assertEqual(crawler_settings(include_secret=True)["elsevier_key"], "private-pg-elsevier")
            self.assertEqual(mail_settings()["password"], "private-pg-smtp")
            barrier = Barrier(2)
            def save_mail(port):
                barrier.wait(timeout=5)
                try:
                    service.save("mail", actor, MailSettingsWrite(expected_revision=1, server="smtp.example.com", port=port))
                    return "saved"
                except ValueError:
                    return "conflict"
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(save_mail, 465)
                second = pool.submit(save_mail, 587)
                self.assertEqual(sorted([first.result(timeout=10), second.result(timeout=10)]), ["conflict", "saved"])
            with patch("db.runtime_settings.add_audit", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    service.reset("crawler", actor, 1)
            self.assertEqual(service.public_view("crawler")["revision"], 1)
            with self.connection() as conn:
                rows = conn.execute(text("SELECT name, settings_json FROM admin_runtime_settings")).mappings().all()
                self.assertEqual({row["name"] for row in rows}, {"llm", "mail", "crawler"})
                self.assertNotIn("private-pg-smtp", str(rows))
                self.assertNotIn("private-pg-elsevier", str(rows))

    def test_llm_config_switch_during_submission_keeps_original_connection(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from app.schemas.admin_settings import LLMSettingsWrite
        from services.runtime_settings import RuntimeSettingsService
        from services.LLM_service import LLMService
        from services.llm_connections import decrypt_connection
        from db.article_db import ArticleRepository
        with patch.dict(os.environ, {"JWT_SECRET": "concurrent-switch-test-root"}):
            settings = RuntimeSettingsService()
            actor = {"id": 1, "username": "admin"}
            settings.save(actor, LLMSettingsWrite(expected_revision=0, base_url="https://old.example.invalid/v1", api_key="old-private-key", model="test"))
            with self.connection() as conn:
                conn.execute(text("INSERT INTO articles (title, link, abstract) VALUES ('first', 'https://example.invalid/first', 'abstract')"))
            worker = LLMService()
            entered = Event()
            release = Event()
            def submit(batch_file):
                entered.set()
                if not release.wait(timeout=10):
                    raise TimeoutError("test release missing")
                return "same-remote-id"
            worker._submit_to_api = submit
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(worker.run_submission_cycle)
                try:
                    self.assertTrue(entered.wait(timeout=5))
                    settings.save(actor, LLMSettingsWrite(expected_revision=1, base_url="https://new.example.invalid/v1", api_key="new-private-key", model="test"))
                finally:
                    release.set()
                future.result(timeout=10)
            with self.connection() as conn:
                first = conn.execute(text("SELECT llm_status FROM articles WHERE title='first'")).scalar_one()
                conn.execute(text("INSERT INTO articles (title, link, abstract) VALUES ('second', 'https://example.invalid/second', 'abstract')"))
            worker.run_submission_cycle()
            with self.connection() as conn:
                second = conn.execute(text("SELECT llm_status FROM articles WHERE title='second'")).scalar_one()
            self.assertNotEqual(first, second)
            repository = ArticleRepository()
            self.assertEqual(decrypt_connection(repository.get_batch_connection(first)["encrypted_connection"])["api_key"], "old-private-key")
            self.assertEqual(decrypt_connection(repository.get_batch_connection(second)["encrypted_connection"])["api_key"], "new-private-key")

    def test_scheduler_pause_cas_and_audit_rollback(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from db.scheduler_control import SchedulerControlRepository
        repository = SchedulerControlRepository()
        actor = {"id": 1, "username": "admin"}
        barrier = Barrier(2)
        def change(paused):
            barrier.wait(timeout=5)
            try:
                repository.save(actor, paused, 0)
                return "saved"
            except ValueError:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(change, True)
            second = pool.submit(change, False)
            self.assertEqual(sorted([first.result(timeout=10), second.result(timeout=10)]), ["conflict", "saved"])
        previous = repository.read()
        with patch("db.scheduler_control.add_audit", side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                repository.save(actor, not previous["paused"], 1)
        self.assertEqual(repository.read(), previous)
