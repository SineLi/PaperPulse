from unittest.mock import patch

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.auth_dependency import get_current_user_id
from app.routers.auth import router as auth_router
from services.admin_users import AdminUserService
from tests.admin_support import AdminDatabaseTestCase
from tests.test_admin_api import SECRET
from app.core import security


class AdminUserTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.service = AdminUserService()
        self.actor = {"id": 1, "username": "admin"}

    def test_search_role_filter_and_pagination_do_not_expose_password(self):
        result = self.service.list_users(q=" NORMAL@EXAMPLE ", role=1, limit=1)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["id"], 2)
        self.assertNotIn("password_hash", result["items"][0])
        self.assertEqual(self.service.list_users(q="%_")["total"], 0)
        self.assertEqual(self.service.list_users(q="' OR 1=1 --")["total"], 0)
        self.assertEqual(self.service.list_users(limit=1, offset=1)["items"][0]["id"], 3)
        self.assertEqual(self.service.summary(), {"total": 4, "banned": 1, "normal": 1, "vip": 1, "admins": 1})

    def test_detail_counts_are_independent(self):
        with self.connection() as conn:
            conn.execute(text("INSERT INTO user_article_favourites VALUES (1, 1, 10), (2, 1, 11)"))
            conn.execute(text("INSERT INTO user_article_reads VALUES (1, 1, 10), (2, 1, 11), (3, 1, 12)"))
        detail = self.service.get_user(1)
        self.assertEqual(detail["subscription_count"], 1)
        self.assertEqual(detail["favorite_count"], 2)
        self.assertEqual(detail["read_count"], 3)
        self.assertNotIn("password_hash", detail)
        self.assertIsNone(self.service.get_user(999))

    def test_role_change_audit_and_stale_updates(self):
        result = self.service.change_role(self.actor, 2, 0, 1)
        self.assertTrue(result["changed"])
        self.assertEqual(self.service.get_user(2)["role"], 0)
        with self.assertRaises(ValueError):
            self.service.change_role(self.actor, 2, 2, 1)
        result = self.service.change_role(self.actor, 2, 0, 0)
        self.assertFalse(result["changed"])
        from db.admin_operations import AdminOperationsRepository
        audit = AdminOperationsRepository().list_audit()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["details"]["before_role"], 1)

    def test_admin_protection_and_recheck_actor(self):
        with self.assertRaisesRegex(ValueError, "最后一个"):
            self.service.change_role(self.actor, 1, 1, 3)
        self.service.change_role(self.actor, 2, 3, 1)
        with self.assertRaisesRegex(ValueError, "自己"):
            self.service.change_role(self.actor, 1, 1, 3)
        with self.assertRaises(PermissionError):
            self.service.change_role({"id": 3, "username": "vip"}, 4, 1, 0)
        with self.assertRaises(LookupError):
            self.service.change_role(self.actor, 999, 1, 0)

    def test_audit_error_rolls_back_role_change(self):
        with patch("db.admin_users.add_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                self.service.change_role(self.actor, 2, 0, 1)
        self.assertEqual(self.service.get_user(2)["role"], 1)

    def test_banned_user_existing_token_is_blocked_and_unban_restores_access(self):
        app = FastAPI()
        @app.get("/protected")
        def protected(user_id: int = Depends(get_current_user_id)):
            return {"id": user_id}
        with patch.object(security, "JWT_SECRET", SECRET):
            token = security.create_access_token(2, "test-session")
        headers = {"Authorization": "Bearer " + token}
        with patch.object(security, "JWT_SECRET", SECRET), patch("app.core.auth_dependency.get_refresh_session", return_value={"user_id": "2"}):
            with TestClient(app) as client:
                self.assertEqual(client.get("/protected", headers=headers).status_code, 200)
                self.service.change_role(self.actor, 2, 0, 1)
                self.assertEqual(client.get("/protected", headers=headers).status_code, 403)
                self.service.change_role(self.actor, 2, 1, 0)
                self.assertEqual(client.get("/protected", headers=headers).status_code, 200)

    def test_banned_password_login_and_refresh_are_rejected(self):
        from services.user_services import UserService
        with patch("services.user_services.get_db_connection", self.connection), patch("services.user_services.verify_password", return_value=True):
            with self.assertRaises(ValueError):
                UserService().login("banned", "correct-password")
        app = FastAPI()
        app.include_router(auth_router)
        with patch("app.routers.auth.verify_refresh_token", return_value=(4, "session")), patch("app.routers.auth.create_access_token") as issue:
            response = TestClient(app).post("/auth/refresh", json={"refresh_token": "session.value"})
        self.assertEqual(response.status_code, 403)
        issue.assert_not_called()

    def test_transient_role_lookup_failure_preserves_the_refresh_token(self):
        app = FastAPI()
        app.include_router(auth_router)
        payload = {"refresh_token": "session.original"}
        with TestClient(app) as client:
            with patch("app.routers.auth.verify_refresh_token", return_value=(2, "session")):
                with patch("app.core.auth_dependency.get_user_role", side_effect=[RuntimeError("temporary DB failure"), 1]):
                    with patch("app.routers.auth.consume_refresh_token") as rotate, patch.object(security, "JWT_SECRET", SECRET):
                        self.assertEqual(client.post("/auth/refresh", json=payload).status_code, 503)
                        rotate.assert_not_called()
                        response = client.post("/auth/refresh", json=payload)
                        self.assertEqual(response.status_code, 200)
                        rotate.assert_called_once_with(payload["refresh_token"], next_refresh_token=response.json()["refresh_token"])
