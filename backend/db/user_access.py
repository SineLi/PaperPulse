"""轻量账号状态查询，鉴权时不需要初始化图片服务或加载用户资料。"""

from sqlalchemy import text

from db.database import get_db_connection


def get_user_role(user_id: int) -> int | None:
    with get_db_connection() as conn:
        return conn.execute(text("SELECT role FROM users WHERE id = :id"), {"id": user_id}).scalar_one_or_none()
