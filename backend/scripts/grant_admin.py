"""为环境配置升级的实例授权一个已存在的账号，由部署人员在服务器执行。"""

import argparse
import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from db.admin_operations import add_audit
from db.database import get_db_connection
from run import load_env

logger = logging.getLogger(__name__)


def grant(username: str) -> bool:
    with get_db_connection() as conn:
        user = conn.execute(text("SELECT id, role FROM users WHERE username = :name FOR UPDATE"),
                            {"name": username}).mappings().first()
        if user is None:
            raise ValueError("未找到这个用户名，请先通过原客户端注册并验证账号")
        if user["role"] == 0:
            raise ValueError("账号已封禁，需先通过正常流程解封")
        if user["role"] == 3:
            return False
        conn.execute(text("UPDATE users SET role = 3 WHERE id = :id"), {"id": user["id"]})
        add_audit(conn, {"id": None, "username": "deployment-operator"}, "deployment_admin_grant", {
            "user_id": user["id"], "previous_role": user["role"],
        })
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    args = parser.parse_args()
    load_env()
    try:
        changed = grant(args.username)
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
    except (SQLAlchemyError, RuntimeError):
        logger.error("event=deployment_admin_grant_failed")
        parser.exit(1, "管理员授权失败，请先确认数据库连接和迁移。\n")
    print("已授予管理员权限。" if changed else "此账号已经是管理员。")


if __name__ == "__main__":
    main()
