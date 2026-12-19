"""管理写操作的数据访问：批量操作与操作记录在同一事务内提交。"""

import json

from sqlalchemy import bindparam, column, select, table, text

from db.database import get_db_connection


# 用 Core 声明本次需要锁定的列，避免再维护一套完整 ORM 模型。
journals_table = table(
    "journals", column("id"), column("name"), column("publisher"),
    column("rss_url"), column("official_url"),
    column("crawler_enabled"), column("crawler_override"),
)


def add_audit(conn, actor: dict, action: str, details: dict) -> None:
    conn.execute(text("""
        INSERT INTO admin_audit_log (actor_id, actor_name, action, details)
        VALUES (:actor_id, :actor_name, :action, :details)
    """), {
        "actor_id": actor["id"], "actor_name": actor["username"],
        "action": action, "details": json.dumps(details, ensure_ascii=False),
    })


class AdminOperationsRepository:
    def set_crawler_mode(self, actor: dict, journal_ids: list[int], mode: str) -> int:
        override = None
        if mode == "enabled":
            override = True
        elif mode == "disabled":
            override = False

        with get_db_connection() as conn:
            # 按固定顺序锁住期刊，避免两个批次互相等待；SQLite 测试会忽略行锁。
            statement = select(journals_table).where(journals_table.c.id.in_(journal_ids))
            statement = statement.order_by(journals_table.c.id).with_for_update()
            rows = conn.execute(statement).mappings().all()
            if len(rows) != len(journal_ids):
                raise LookupError("One or more journals do not exist")

            update = text("""
                UPDATE journals SET crawler_override = :override, updated_at = CURRENT_TIMESTAMP
                WHERE id IN :ids
            """).bindparams(bindparam("ids", expanding=True))
            conn.execute(update, {"override": override, "ids": journal_ids})
            before = []
            for row in rows:
                before.append({"id": row["id"], "override": row["crawler_override"]})
            add_audit(conn, actor, "journal_crawler_mode", {
                "journal_ids": journal_ids, "mode": mode, "before": before,
            })
        return len(rows)

    def get_journals_for_fetch(self, journal_ids: list[int]) -> list[dict]:
        statement = select(journals_table).where(journals_table.c.id.in_(journal_ids))
        with get_db_connection() as conn:
            rows = conn.execute(statement.order_by(journals_table.c.id)).mappings().all()
        result = []
        for row in rows:
            result.append(dict(row))
        return result

    def create_fetch_run(self, run_id: str, actor: dict, journal_ids: list[int]) -> None:
        with get_db_connection() as conn:
            conn.execute(text("""
                INSERT INTO admin_fetch_runs (id, actor_id, actor_name, journal_ids, state)
                VALUES (:id, :actor_id, :actor_name, :journal_ids, 'queued')
            """), {
                "id": run_id, "actor_id": actor["id"], "actor_name": actor["username"],
                "journal_ids": json.dumps(journal_ids),
            })
            add_audit(conn, actor, "manual_fetch", {"run_id": run_id, "journal_ids": journal_ids})

    def set_fetch_state(self, run_id: str, state: str, error: str | None = None) -> None:
        with get_db_connection() as conn:
            if state == "running":
                conn.execute(text("""
                    UPDATE admin_fetch_runs SET state = 'running', started_at = CURRENT_TIMESTAMP
                    WHERE id = :id
                """), {"id": run_id})
                return
            conn.execute(text("""
                UPDATE admin_fetch_runs SET state = :state, error = :error,
                    finished_at = CURRENT_TIMESTAMP WHERE id = :id
            """), {"id": run_id, "state": state, "error": error})

    def recover_interrupted_runs(self) -> None:
        # 统一入口为单进程。上次进程退出后未完成的记录不能一直显示“运行中”。
        with get_db_connection() as conn:
            conn.execute(text("""
                UPDATE admin_fetch_runs SET state = 'interrupted',
                    error = '服务重启，无法确认上次抓取是否完成', finished_at = CURRENT_TIMESTAMP
                WHERE state IN ('queued', 'running')
            """))

    def list_fetch_runs(self, limit: int = 20) -> list[dict]:
        with get_db_connection() as conn:
            rows = conn.execute(text("""
                SELECT * FROM admin_fetch_runs ORDER BY created_at DESC, id DESC LIMIT :limit
            """), {"limit": limit}).mappings().all()
        result = []
        for row in rows:
            item = dict(row)
            item["journal_ids"] = json.loads(item["journal_ids"])
            result.append(item)
        return result

    def list_audit(self, limit: int = 20) -> list[dict]:
        with get_db_connection() as conn:
            rows = conn.execute(text("""
                SELECT * FROM admin_audit_log ORDER BY id DESC LIMIT :limit
            """), {"limit": limit}).mappings().all()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item["details"])
            result.append(item)
        return result
