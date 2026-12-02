"""期刊增删改与审计共用事务，删除不级联清除文章或订阅。"""

from datetime import datetime, timezone

from sqlalchemy import column, select, table, text

from db.database import get_db_connection
from db.admin_operations import add_audit

journal_table = table("journals", column("id"), column("name"), column("updated_at"))
IMPORT_SELECT = """
    SELECT id, name, abbreviation, publisher, official_url, rss_url, issn, eissn,
        "if" AS impact_factor, if5 AS impact_factor_5year, sci,
        casup AS cas_upper, casbase AS cas_basic, updated_at
    FROM journals ORDER BY id
"""
INSERT_COLUMNS = 'name, abbreviation, publisher, official_url, rss_url, issn, eissn, "if", if5, sci, casup, casbase'
INSERT_VALUES = ':name, :abbreviation, :publisher, :official_url, :rss_url, :issn, :eissn, :impact_factor, :impact_factor_5year, :sci, :cas_upper, :cas_basic'
INSERT_SQL = 'INSERT INTO journals (' + INSERT_COLUMNS + ') VALUES (' + INSERT_VALUES + ')'
UPDATE_SQL = """
    UPDATE journals SET name = :name, abbreviation = :abbreviation, publisher = :publisher,
        official_url = :official_url, rss_url = :rss_url, issn = :issn, eissn = :eissn,
        "if" = :impact_factor, if5 = :impact_factor_5year, sci = :sci,
        casup = :cas_upper, casbase = :cas_basic, updated_at = CURRENT_TIMESTAMP
    WHERE id = :id
"""


def journal_snapshot(row: dict) -> dict:
    """时间转为可存储字符串，供预览与确认时比较完整的资料快照。"""
    result = dict(row)
    result["updated_at"] = str(row["updated_at"])
    return result


def check_version(row, expected):
    value = row["updated_at"]
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    if expected.tzinfo is None:
        expected = expected.replace(tzinfo=timezone.utc)
    if value != expected:
        raise ValueError("期刊已被其他操作修改，请刷新后重新编辑")


class AdminJournalRepository:
    def create(self, actor: dict, values: dict) -> int:
        with get_db_connection() as conn:
            journal_id = conn.execute(text(INSERT_SQL + " RETURNING id"), values).scalar_one()
            add_audit(conn, actor, "journal_create", {"journal_id": journal_id, "name": values["name"]})
        return journal_id

    def update(self, actor: dict, journal_id: int, values: dict, expected) -> None:
        with get_db_connection() as conn:
            row = conn.execute(select(journal_table).where(journal_table.c.id == journal_id).with_for_update()).mappings().first()
            if row is None:
                raise LookupError("Journal not found")
            check_version(row, expected)
            params = dict(values)
            params["id"] = journal_id
            conn.execute(text(UPDATE_SQL), params)
            # 不把可能带查询密钥的 RSS URL 写入审计内容。
            add_audit(conn, actor, "journal_update", {"journal_id": journal_id, "name": values["name"]})

    def delete(self, actor: dict, journal_id: int, name: str, expected) -> None:
        with get_db_connection() as conn:
            row = conn.execute(select(journal_table).where(journal_table.c.id == journal_id).with_for_update()).mappings().first()
            if row is None:
                raise LookupError("Journal not found")
            check_version(row, expected)
            if row["name"] != name:
                raise ValueError("请输入完整期刊名称确认删除")
            # 表名固定在代码中；任何引用都阻止删除，不隐式删除业务数据。
            for name_of_table in ("articles", "user_journal_subscriptions", "non_article_entries"):
                count = conn.execute(text("SELECT COUNT(*) FROM " + name_of_table + " WHERE journal_id = :id"), {"id": journal_id}).scalar_one()
                if count:
                    raise ValueError("期刊仍有关联文章、订阅或非文章记录，请停用该期刊")
            conn.execute(text("DELETE FROM journals WHERE id = :id"), {"id": journal_id})
            add_audit(conn, actor, "journal_delete", {"journal_id": journal_id, "name": row["name"]})

    def read_import_journals(self) -> list[dict]:
        with get_db_connection() as conn:
            rows = conn.execute(text(IMPORT_SELECT)).mappings().all()
        return [dict(row) for row in rows]

    def apply_import(self, actor: dict, plan: dict) -> dict:
        with get_db_connection() as conn:
            postgres = conn.dialect.name == "postgresql"
            if postgres:
                # 导入可能包含指定 ID；暂时阻止并发写入，保护名称检查与 ID 序列调整。
                # 普通 SELECT 仍然可用；整个导入和审计同事务提交。
                conn.execute(text("LOCK TABLE journals IN SHARE ROW EXCLUSIVE MODE"))
            current = conn.execute(text(IMPORT_SELECT)).mappings().all()
            by_id = {row["id"]: dict(row) for row in current}
            by_name = {row["name"]: row["id"] for row in current}
            updates = []
            explicit = []
            automatic = []
            for entry in plan["entries"]:
                before = entry["before"]
                current_row = by_id.get(entry["id"])
                if before is not None:
                    if current_row is None or journal_snapshot(current_row) != before:
                        raise ValueError("预览后期刊资料已变化，请重新上传预览")
                elif current_row is not None or entry["name"] in by_name:
                    raise ValueError("预览后新增目标已存在，请重新上传预览")
                owner = by_name.get(entry["name"])
                if owner is not None and owner != entry["id"]:
                    raise ValueError("预览后期刊名称发生冲突，请重新上传预览")
                params = dict(entry["values"])
                if entry["action"] == "updated":
                    params["id"] = entry["id"]
                    updates.append(params)
                elif entry["action"] == "created":
                    if entry["id"] is None:
                        automatic.append(params)
                    else:
                        params["id"] = entry["id"]
                        explicit.append(params)
            # executemany 批量写入，避免整份目录产生几万次独立数据库往返。
            if updates:
                conn.execute(text(UPDATE_SQL), updates)
            if explicit:
                sql = 'INSERT INTO journals (id, ' + INSERT_COLUMNS + ') VALUES (:id, ' + INSERT_VALUES + ')'
                conn.execute(text(sql), explicit)
                if postgres:
                    # 只向前推进序列，确保随后自动分配 ID 不与 CSV 中的 ID 冲突。
                    conn.execute(text("""
                        SELECT setval(pg_get_serial_sequence('journals', 'id'),
                            GREATEST((SELECT MAX(id) FROM journals),
                                nextval(pg_get_serial_sequence('journals', 'id'))), true)
                    """))
            if automatic:
                conn.execute(text(INSERT_SQL), automatic)
            result = dict(plan["counts"])
            result["total"] = plan["total"]
            # 大批量操作只记数量，不把整份 CSV 或可能含凭据的地址写进审计。
            add_audit(conn, actor, "journal_csv_import", result)
        return result
