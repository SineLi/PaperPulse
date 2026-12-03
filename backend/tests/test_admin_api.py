from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core import security
from app.routers.admin import router
from app.routers.admin_settings import router as settings_router
from app.routers.admin_journal_import import router as import_router
from tests.test_admin_session import MemoryRedis
from app.admin_application import validation_exception_handler
from app.core.admin_rollout import MODULE_LABELS
from fastapi.exceptions import RequestValidationError
from tests.admin_support import AdminDatabaseTestCase

SECRET = "admin-api-tests-only-not-a-real-secret"
READ_PATHS = [
    "/admin/api/me", "/admin/api/overview", "/admin/api/publishers",
    "/admin/api/journals", "/admin/api/journals/1",
    "/admin/api/articles", "/admin/api/articles/10",
    "/admin/api/activity", "/admin/api/jobs", "/admin/api/llm/batches", "/admin/api/scheduler",
]


class AdminApiTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.app = FastAPI()
        self.app.state.admin_write_modules = frozenset(MODULE_LABELS)
        self.app.include_router(router)
        self.app.include_router(settings_router)
        self.app.include_router(import_router)
        self.app.add_exception_handler(RequestValidationError, validation_exception_handler)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.secret_patch = patch.object(security, "JWT_SECRET", SECRET)
        self.secret_patch.start()
        self.addCleanup(self.secret_patch.stop)
        # 仅替换 Redis 会话读取，令牌仍走真实签名、过期及类型校验。
        self.session_patch = patch(
            "app.core.auth_dependency.get_refresh_session", return_value={"user_id": "1"},
        )
        self.session = self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        self.headers = self.headers_for(1)
        self.import_redis = MemoryRedis()
        import_patch = patch("services.admin_journal_import.get_client", return_value=self.import_redis)
        import_patch.start()
        self.addCleanup(import_patch.stop)

    def headers_for(self, user_id):
        token = security.create_access_token(user_id, "test-session")
        return {"Authorization": "Bearer " + token}

    def test_every_endpoint_requires_authenticated_administrator(self):
        for path in READ_PATHS:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
                for user_id in (2, 3, 4):
                    response = self.client.get(path, headers=self.headers_for(user_id))
                    self.assertEqual(response.status_code, 403)

    def test_admin_can_read_every_endpoint_without_exposing_credentials(self):
        for path in READ_PATHS:
            with self.subTest(path=path):
                response = self.client.get(path, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("must-not-leak", response.text)
                self.assertNotIn("password_hash", response.text)
                self.assertNotIn("admin@example.com", response.text)

    def test_role_changes_and_deleted_users_take_effect_with_same_token(self):
        self.assertEqual(self.client.get(READ_PATHS[0], headers=self.headers).status_code, 200)
        with self.connection() as conn:
            conn.execute(text("UPDATE users SET role = 1 WHERE id = 1"))
        self.assertEqual(self.client.get(READ_PATHS[0], headers=self.headers).status_code, 403)
        with self.connection() as conn:
            conn.execute(text("DELETE FROM users WHERE id = 1"))
        self.assertEqual(self.client.get(READ_PATHS[0], headers=self.headers).status_code, 401)

    def test_revoked_sessions_and_unavailable_redis_are_rejected(self):
        self.session.return_value = None
        self.assertEqual(self.client.get(READ_PATHS[0], headers=self.headers).status_code, 401)
        self.session.side_effect = RuntimeError("Redis unavailable")
        response = self.client.get(READ_PATHS[0], headers=self.headers)
        self.assertEqual(response.status_code, 503)

    def test_invalid_expired_and_malformed_subject_tokens_are_rejected(self):
        response = self.client.get(READ_PATHS[0], headers={"Authorization": "Bearer invalid"})
        self.assertEqual(response.status_code, 401)
        cases = [
            {"sub": "1", "session_id": "test-session", "type": "access", "exp": 1},
            {"sub": "abc", "session_id": "test-session", "type": "access"},
            {"sub": "-1", "session_id": "test-session", "type": "access"},
            {"sub": "999999999999999999", "session_id": "test-session", "type": "access"},
            {"sub": "1", "session_id": "test-session", "type": "refresh"},
        ]
        for payload in cases:
            token = jwt.encode(payload, SECRET, algorithm="HS256")
            with self.subTest(payload=payload):
                response = self.client.get(READ_PATHS[0], headers={"Authorization": "Bearer " + token})
                self.assertEqual(response.status_code, 401)

    def test_database_failure_cannot_bypass_admin_role_check(self):
        error = OperationalError("private db address", {}, Exception("private password"))
        with patch("app.core.admin_dependency.admin_service.get_identity", side_effect=error):
            response = self.client.get(READ_PATHS[0], headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private", response.text)

    def test_filters_and_serialized_dates_match_api_contract(self):
        response = self.client.get("/admin/api/journals", params={
            "q": "nature", "crawler_enabled": "true", "limit": 1,
        }, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 1)
        self.assertIs(data["items"][0]["crawler_enabled"], True)
        self.assertEqual(data["items"][0]["impact_factor"], 10.5)
        response = self.client.get("/admin/api/journals/1", headers=self.headers)
        self.assertEqual(response.json()["latest_article_date"], "2026-10-02")
        response = self.client.get("/admin/api/articles?summary_state=submitted", headers=self.headers)
        self.assertEqual(response.json()["items"][0]["id"], 12)

    def test_parameter_validation_and_missing_records(self):
        invalid_paths = [
            "/admin/api/journals?limit=0", "/admin/api/journals?limit=101",
            "/admin/api/journals?offset=-1", "/admin/api/journals?crawler_enabled=unknown",
            "/admin/api/journals?q=" + "x" * 121,
            "/admin/api/articles?summary_state=unknown", "/admin/api/articles?journal_id=0",
            "/admin/api/articles?limit=101", "/admin/api/articles?offset=-1",
            "/admin/api/articles/0", "/admin/api/journals/2147483648",
        ]
        for path in invalid_paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers=self.headers).status_code, 422)
        for path in ("/admin/api/journals/999", "/admin/api/articles/999"):
            self.assertEqual(self.client.get(path, headers=self.headers).status_code, 404)

    def test_read_endpoints_do_not_offer_write_methods(self):
        for path in READ_PATHS:
            if path == "/admin/api/journals":
                continue  # 期刊维护已新增受保护的 POST 创建接口。
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, headers=self.headers, json={}).status_code, 405)

    def test_writes_require_admin_and_validate_body(self):
        payload = {"ids": [1], "mode": "disabled"}
        path = "/admin/api/journals/crawler-mode"
        self.assertEqual(self.client.post(path, json=payload).status_code, 401)
        self.assertEqual(self.client.post(path, json=payload, headers=self.headers_for(2)).status_code, 403)
        response = self.client.post(path, json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["updated"], 1)
        response = self.client.get("/admin/api/audit", headers=self.headers)
        self.assertEqual(response.json()[0]["actor_name"], "admin")
        for ids in ([], [True], ["1"], [0]):
            self.assertEqual(self.client.post(path, json={"ids": ids, "mode": "auto"}, headers=self.headers).status_code, 422)

    def test_fetch_endpoint_uses_background_worker_and_records_run(self):
        import scheduler
        with patch.object(scheduler, "run_enabled_fetchers"):
            response = self.client.post("/admin/api/fetch-runs", json={"ids": [1]}, headers=self.headers)
        self.assertEqual(response.status_code, 202)
        runs = self.client.get("/admin/api/fetch-runs", headers=self.headers).json()
        self.assertEqual(runs[0]["id"], response.json()["run_id"])
        self.assertEqual(runs[0]["state"], "finished")
        self.assertFalse(scheduler._scheduler_work_lock.locked())

    def test_user_and_image_monitor_endpoints_require_admin(self):
        paths = ["/admin/api/users", "/admin/api/users/summary", "/admin/api/users/2",
                 "/admin/api/image-cache", "/admin/api/image-cache/summary"]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
                self.assertEqual(self.client.get(path, headers=self.headers_for(2)).status_code, 403)
                response = self.client.get(path, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn("password_hash", response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_user_role_endpoint_permissions_and_conflicts(self):
        path = "/admin/api/users/2/role"
        body = {"role": 0, "expected_role": 1}
        self.assertEqual(self.client.patch(path, json=body).status_code, 401)
        self.assertEqual(self.client.patch(path, json=body, headers=self.headers_for(2)).status_code, 403)
        self.assertEqual(self.client.patch(path, json=body, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.patch(path, json=body, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.patch(path, json={"role": True, "expected_role": 0}, headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get("/admin/api/users/999", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get("/admin/api/image-cache?state=bad", headers=self.headers).status_code, 422)

    def test_journal_crud_api_permissions_roundtrip_conflict_and_delete(self):
        path = "/admin/api/journals"
        payload = {"name": "New test journal", "rss_url": "https://example.invalid/rss", "impact_factor": 4.2}
        self.assertEqual(self.client.post(path, json=payload).status_code, 401)
        self.assertEqual(self.client.post(path, json=payload, headers=self.headers_for(2)).status_code, 403)
        response = self.client.post(path, json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.text)
        journal = response.json()
        detail_path = path + "/" + str(journal["id"])
        payload.update(name="Renamed test journal", expected_updated_at=journal["updated_at"])
        self.assertEqual(self.client.put(detail_path, json=payload, headers=self.headers).status_code, 200)
        journal = self.client.get(detail_path, headers=self.headers).json()
        # 旧版本必定拒绝；不给同一秒内 SQLite 时间精度造成的巧合留空间。
        payload["expected_updated_at"] = "2000-01-01T00:00:00Z"
        self.assertEqual(self.client.put(detail_path, json=payload, headers=self.headers).status_code, 409)
        response = self.client.request("DELETE", detail_path, json={
            "name_confirmation": journal["name"], "expected_updated_at": journal["updated_at"],
        }, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(detail_path, headers=self.headers).status_code, 404)

    def test_settings_permissions_validation_redaction_and_safe_read(self):
        path = "/admin/api/settings/llm"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.headers_for(2)).status_code, 403)
        payload = {"expected_revision": 0, "base_url": "https://example.invalid/v1", "model": "mock", "api_key": "private invalid key"}
        response = self.client.put(path, json=payload, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("private invalid key", response.text)
        self.assertNotIn('"input"', response.text)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = NULL"))
        with patch.dict("os.environ", {"JWT_SECRET": "test-settings-root", "LM_API_KEY": "private-env-secret"}):
            payload["api_key"] = "private-new-secret"
            response = self.client.put(path, json=payload, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            public = self.client.get(path, headers=self.headers)
            self.assertNotIn("private-new-secret", public.text)
            self.assertNotIn("private-env-secret", public.text)
            self.assertNotIn("encrypted_api_key", public.text)
            self.assertEqual(public.json()["api_key_source"], "database")
            self.assertEqual(public.headers["cache-control"], "no-store")

    def test_csv_upload_permissions_template_preview_and_confirm_contract(self):
        path = "/admin/api/journal-import/preview"
        content = b"name,if\nNature,8.6\nNew CSV journal,3\n"
        headers = dict(self.headers, **{"Content-Type": "text/csv"})
        self.assertEqual(self.client.post(path, content=content, headers={"Content-Type": "text/csv"}).status_code, 401)
        self.assertEqual(self.client.post(path, content=content, headers=dict(self.headers_for(2), **{"Content-Type": "text/csv"})).status_code, 403)
        template = self.client.get("/admin/api/journal-import/template", headers=self.headers)
        self.assertEqual(template.status_code, 200)
        self.assertTrue(template.content.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(template.headers["cache-control"], "no-store")
        response = self.client.post(path, content=content, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual((preview["updated"], preview["created"]), (1, 1))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/admin/api/journals/1", headers=self.headers).json()["impact_factor"], 10.5)
        response = self.client.post("/admin/api/journal-import/confirm", json={"token": preview["token"]}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["updated"], 1)
        self.assertEqual(self.client.get("/admin/api/journals/1", headers=self.headers).json()["impact_factor"], 8.6)

    def test_csv_upload_bad_file_limit_and_storage_failure(self):
        from services.journal_csv import MAX_CSV_BYTES
        path = "/admin/api/journal-import/preview"
        headers = dict(self.headers, **{"Content-Type": "text/csv"})
        self.assertEqual(self.client.post(path, json={}, headers=self.headers).status_code, 415)
        self.assertEqual(self.client.post(path, content=b"bad\n", headers=headers).status_code, 409)
        self.assertEqual(self.client.post(path, content=b"x" * (MAX_CSV_BYTES + 1), headers=headers).status_code, 413)
        with patch.object(self.import_redis, "set_value_or_raise", side_effect=RuntimeError("private storage detail")):
            response = self.client.post(path, content=b"name\nNew journal\n", headers=headers)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private storage", response.text)
        response = self.client.post("/admin/api/journal-import/confirm", json={"token": "a" * 43}, headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_operational_settings_permissions_conflicts_and_validation_redaction(self):
        for group, body in (("mail", {"expected_revision": 0, "server": "smtp.example.com", "username": "test@example.com", "password": "private-mail-api"}),
                            ("crawler", {"expected_revision": 0, "article_workers": 4, "elsevier_key": "private-crawler-api"})):
            path = "/admin/api/settings/" + group
            with self.subTest(group=group), patch.dict("os.environ", {"JWT_SECRET": "test-operational-root"}):
                self.assertEqual(self.client.get(path).status_code, 401)
                self.assertEqual(self.client.get(path, headers=self.headers_for(2)).status_code, 403)
                self.assertEqual(self.client.put(path, json=body).status_code, 401)
                self.assertEqual(self.client.put(path, json=body, headers=self.headers_for(2)).status_code, 403)
                response = self.client.put(path, json=body, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("private-", response.text)
                self.assertEqual(self.client.put(path, json=body, headers=self.headers).status_code, 409)
                self.assertEqual(self.client.post(path + "/reset", json={"expected_revision": 0}, headers=self.headers).status_code, 409)
                self.assertEqual(self.client.post(path + "/reset", json={"expected_revision": 1}, headers=self.headers).status_code, 200)
        bad = {"expected_revision": 0, "password": "private\nmail-api", "port": 0}
        response = self.client.put("/admin/api/settings/mail", json=bad, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("private", response.text)
        self.assertNotIn('"input"', response.text)
