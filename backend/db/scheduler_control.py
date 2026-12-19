"""暂停状态和审计同事务提交，避免多位管理员互相覆盖。"""
from sqlalchemy import text

from db.database import get_db_connection
from db.admin_operations import add_audit


class SchedulerControlRepository:
    def read(self) -> dict:
        with get_db_connection() as conn:
            row = conn.execute(text("SELECT paused, revision FROM admin_scheduler_control WHERE id=1")).mappings().one()
        return {"paused": bool(row["paused"]), "revision": row["revision"]}

    def save(self, actor: dict, paused: bool, expected_revision: int):
        with get_db_connection() as conn:
            result = conn.execute(text("""UPDATE admin_scheduler_control SET paused=:paused,
                revision=revision+1 WHERE id=1 AND revision=:revision"""),
                {"paused": paused, "revision": expected_revision})
            if result.rowcount != 1:
                raise ValueError("调度状态已变化，请刷新后重试")
            add_audit(conn, actor, "scheduler_pause" if paused else "scheduler_resume",
                      {"revision": expected_revision + 1})
