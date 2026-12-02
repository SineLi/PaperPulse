"""用户管理入口，供 FastAPI 和 Jinja2 页面共享。"""

from db.admin_users import AdminUserRepository


class AdminUserService:
    def __init__(self):
        self.repository = AdminUserRepository()

    def summary(self) -> dict:
        return self.repository.summary()

    def list_users(self, q: str = "", role: int | None = None, limit: int = 50, offset: int = 0) -> dict:
        if limit < 1 or limit > 100 or offset < 0:
            raise ValueError("Invalid pagination")
        if role is not None and role not in (0, 1, 2, 3):
            raise ValueError("Unknown user role")
        return self.repository.list_users(q.strip(), role, limit, offset)

    def get_user(self, user_id: int) -> dict | None:
        return self.repository.get_user(user_id)

    def change_role(self, actor: dict, user_id: int, role: int, expected_role: int) -> dict:
        if type(role) is not int or role not in (0, 1, 2, 3):
            raise ValueError("Unknown user role")
        if type(expected_role) is not int or expected_role not in (0, 1, 2, 3):
            raise ValueError("Unknown previous role")
        return self.repository.change_role(actor, user_id, role, expected_role)
