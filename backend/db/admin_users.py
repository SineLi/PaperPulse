"""用户管理的数据访问；只返回管理需要的字段，不读取密码哈希。"""

from sqlalchemy import column, select, table, text

from db.admin_operations import add_audit
from db.admin_repository import escape_search
from db.database import get_db_connection


user_table = table("users", column("id"), column("username"), column("role"))


class AdminUserRepository:
    def summary(self) -> dict:
        result = {"total": 0, "banned": 0, "normal": 0, "vip": 0, "admins": 0}
        names = {0: "banned", 1: "normal", 2: "vip", 3: "admins"}
        with get_db_connection() as conn:
            rows = conn.execute(text("SELECT role, COUNT(*) AS count FROM users GROUP BY role")).mappings().all()
        for row in rows:
            result["total"] += row["count"]
            result[names[row["role"]]] = row["count"]
        return result

    def list_users(self, q: str, role: int | None, limit: int, offset: int) -> dict:
        conditions = []
        params = {"limit": limit, "offset": offset}
        if q:
            conditions.append("(LOWER(username) LIKE :q ESCAPE '\\' OR LOWER(email) LIKE :q ESCAPE '\\')")
            params["q"] = escape_search(q)
        if role is not None:
            conditions.append("role = :role")
            params["role"] = role
        where = ""
        if conditions:
            where = " WHERE " + " AND ".join(conditions)
        with get_db_connection() as conn:
            total = conn.execute(text("SELECT COUNT(*) FROM users" + where), params).scalar_one()
            rows = conn.execute(text("SELECT id, username, email, role, created_at FROM users" + where
                                     + " ORDER BY id DESC LIMIT :limit OFFSET :offset"), params).mappings().all()
        items = []
        for row in rows:
            items.append(dict(row))
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def get_user(self, user_id: int) -> dict | None:
        with get_db_connection() as conn:
            row = conn.execute(text("""
                SELECT id, username, email, role, created_at FROM users WHERE id = :id
            """), {"id": user_id}).mappings().first()
            if row is None:
                return None
            result = dict(row)
            # 分开统计，避免订阅、收藏、已读表联结后相互乘积导致数量虚高。
            result["subscription_count"] = conn.execute(text(
                "SELECT COUNT(*) FROM user_journal_subscriptions WHERE user_id = :id"
            ), {"id": user_id}).scalar_one()
            result["favorite_count"] = conn.execute(text(
                "SELECT COUNT(*) FROM user_article_favourites WHERE user_id = :id"
            ), {"id": user_id}).scalar_one()
            result["read_count"] = conn.execute(text(
                "SELECT COUNT(*) FROM user_article_reads WHERE user_id = :id"
            ), {"id": user_id}).scalar_one()
        return result

    def change_role(self, actor: dict, user_id: int, role: int, expected_role: int) -> dict:
        with get_db_connection() as conn:
            # 所有角色变更先按同一顺序锁定当前管理员，防止并发操作移走最后一个管理员。
            statement = select(user_table).where(user_table.c.role == 3)
            admins = conn.execute(statement.order_by(user_table.c.id).with_for_update()).mappings().all()
            actor_is_admin = False
            for admin in admins:
                if admin["id"] == actor["id"]:
                    actor_is_admin = True
            if not actor_is_admin:
                raise PermissionError("Administrator access required")
            target = conn.execute(select(user_table).where(user_table.c.id == user_id).with_for_update()).mappings().first()
            if target is None:
                raise LookupError("User not found")
            if target["role"] != expected_role:
                raise ValueError("用户角色已被其他操作更改，请刷新后重试")
            if target["role"] == role:
                return {"id": user_id, "role": role, "changed": False}
            if target["role"] == 3 and role != 3 and len(admins) <= 1:
                raise ValueError("不能移除最后一个管理员")
            if user_id == actor["id"]:
                raise ValueError("不能修改当前登录管理员自己的角色")
            conn.execute(text("UPDATE users SET role = :role WHERE id = :id"), {"role": role, "id": user_id})
            add_audit(conn, actor, "user_role", {
                "user_id": user_id, "username": target["username"],
                "before_role": target["role"], "role": role,
            })
        return {"id": user_id, "role": role, "changed": True}
