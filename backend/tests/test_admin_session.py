from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.core.admin_rollout import MODULE_LABELS
from sqlalchemy import text

from app.routers.admin import router as admin_router
from app.routers.admin_session import router as session_router
from app.routers.auth import router as auth_router
from services.admin_session import LOGIN_COOKIE, SESSION_COOKIE, SESSION_TTL, session_key
from tests.admin_support import AdminDatabaseTestCase


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.expiry = {}
        self.counts = {}

    def set_value_or_raise(self, key, value, ex=None):
        self.values[key] = value
        self.expiry[key] = ex
        return True

    def get_value_or_raise(self, key):
        return self.values.get(key)

    def delete_value_or_raise(self, key):
        return self.values.pop(key, None) is not None

    def incr_or_raise(self, key, ttl=None):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


class AdminSessionTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.state.admin_write_modules = frozenset(MODULE_LABELS)
        app.include_router(session_router)
        app.include_router(admin_router)
        app.include_router(auth_router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.redis = MemoryRedis()
        redis_patch = patch("services.admin_session.get_client", return_value=self.redis)
        redis_patch.start()
        self.addCleanup(redis_patch.stop)
        login_patch = patch("app.routers.admin_session.user_service.login", return_value={"id": 1})
        self.login_mock = login_patch.start()
        self.addCleanup(login_patch.stop)

    def login(self):
        csrf = self.client.get("/admin/session/csrf").json()["csrf_token"]
        return self.client.post("/admin/session/login", json={
            "username": "admin", "password": "test-password", "csrf_token": csrf,
        })

    def test_login_sets_scoped_httponly_cookie_and_hashed_redis_session(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        cookie = response.headers.get_list("set-cookie")[0]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Path=/admin", cookie)
        self.assertIn("SameSite=strict", cookie)
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertNotIn(token, response.text)
        self.assertEqual(self.redis.expiry[session_key(token)], SESSION_TTL)
        self.assertEqual(self.client.get("/admin/api/me").status_code, 200)
        info = self.client.get("/admin/session").json()
        self.assertEqual(info["csrf_token"], response.json()["csrf_token"])

    def test_cookie_writes_require_csrf_and_same_origin(self):
        csrf = self.login().json()["csrf_token"]
        path = "/admin/api/journals/crawler-mode"
        payload = {"ids": [1], "mode": "disabled"}
        self.assertEqual(self.client.post(path, json=payload).status_code, 403)
        self.assertEqual(self.client.post(path, json=payload, headers={"X-Admin-CSRF": "bad"}).status_code, 403)
        response = self.client.post(path, json=payload, headers={"X-Admin-CSRF": csrf, "Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)
        response = self.client.post(path, json=payload, headers={"X-Admin-CSRF": csrf, "Origin": "http://testserver"})
        self.assertEqual(response.status_code, 200)
        response = self.client.get("/admin/session", headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)

    def test_login_requires_nonce_and_rejects_cross_origin_before_password_check(self):
        payload = {"username": "admin", "password": "test-password", "csrf_token": "a" * 43}
        self.assertEqual(self.client.post("/admin/session/login", json=payload).status_code, 403)
        self.assertEqual(self.client.get("/admin/session/csrf", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.login_mock.assert_not_called()

    def test_unicode_login_csrf_is_rejected_without_server_error(self):
        self.client.get("/admin/session/csrf")
        response = self.client.post("/admin/session/login", json={
            "username": "admin", "password": "test-password", "csrf_token": "中" * 43,
        })
        self.assertEqual(response.status_code, 403)
        self.login_mock.assert_not_called()

    def test_logout_revokes_server_session_and_requires_csrf(self):
        csrf = self.login().json()["csrf_token"]
        token = self.client.cookies.get(SESSION_COOKIE)
        self.assertEqual(self.client.post("/admin/session/logout").status_code, 403)
        self.assertEqual(self.client.post("/admin/session/logout", headers={"X-Admin-CSRF": csrf}).status_code, 200)
        self.assertNotIn(session_key(token), self.redis.values)
        self.assertEqual(self.client.get("/admin/api/me").status_code, 401)

    def test_cookie_session_rechecks_role_and_expiry(self):
        self.login()
        with self.connection() as conn:
            conn.execute(text("UPDATE users SET role = 1 WHERE id = 1"))
        self.assertEqual(self.client.get("/admin/api/me").status_code, 403)
        self.redis.values.clear()
        self.assertEqual(self.client.get("/admin/api/me").status_code, 401)

    def test_non_admin_and_invalid_credentials_do_not_create_session(self):
        self.login_mock.return_value = {"id": 2}
        self.assertEqual(self.login().status_code, 403)
        self.assertIsNone(self.client.cookies.get(SESSION_COOKIE))
        self.login_mock.side_effect = ValueError("Invalid credentials")
        self.assertEqual(self.login().status_code, 401)

    def test_login_rate_limit_and_session_service_outage(self):
        self.login_mock.side_effect = ValueError("Invalid credentials")
        for _ in range(10):
            self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login().status_code, 429)
        with patch("services.admin_session.get_client", side_effect=RuntimeError("down")):
            self.assertEqual(self.login().status_code, 503)

    def test_ordinary_and_admin_logins_share_an_account_limit(self):
        with patch("app.routers.auth.get_client", return_value=self.redis):
            with patch("app.routers.auth.user_service.login", side_effect=ValueError("Invalid credentials")) as login:
                for _ in range(10):
                    response = self.client.post("/auth/login", json={"username": "ADMIN", "password": "wrong-password"})
                    self.assertEqual(response.status_code, 401)
                self.assertEqual(self.client.post("/auth/login", json={"username": "admin", "password": "wrong-password"}).status_code, 429)
                self.assertEqual(login.call_count, 10)
        self.assertEqual(self.login().status_code, 429)
        self.login_mock.assert_not_called()

    def test_non_loopback_deployment_requires_secure_cookie(self):
        app = FastAPI()
        app.include_router(session_router)
        with TestClient(app, base_url="https://admin.example.com") as client:
            response = client.get("/admin/session/csrf")
        self.assertIn("Secure", response.headers["set-cookie"])

    def test_corrupt_redis_session_is_rejected(self):
        self.login()
        token = self.client.cookies.get(SESSION_COOKIE)
        for value in ('not-json', '[]', '{"user_id": true, "csrf": "x"}', '{}'):
            self.redis.values[session_key(token)] = value
            self.assertEqual(self.client.get("/admin/api/me").status_code, 401)
