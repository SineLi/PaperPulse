"""期刊增删改与审计共用事务，删除不级联清除文章或订阅。"""

import json
from datetime import datetime, timezone

from sqlalchemy import column, select, table, text

from db.database import get_db_connection
from db.admin_operations import add_audit

journal_table = table("journals", column("id"), column("name"), column("updated_at"))
# 新增时保留整数序列余量。历史上已有的较大 ID 仍可更新。
MAX_NEW_EXPLICIT_ID = 2147000000
IMPORT_SELECT = """
    SELECT id, name, abbreviation, publisher, official_url, rss_url, issn, eissn,
        "if" AS impact_factor, if5 AS impact_factor_5year, sci,
        casup AS cas_upper, casbase AS cas_basic, updated_at
    FROM journals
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
IMPORT_TYPES = """
    name text, abbreviation text, publisher text, official_url text, rss_url text, issn text,
    eissn text, impact_factor double precision, impact_factor_5year double precision,
    sci integer, cas_upper text, cas_basic text
"""
IMPORT_VALUES = """
    r.name, r.abbreviation, r.publisher, r.official_url, r.rss_url, r.issn, r.eissn,
    r.impact_factor, r.impact_factor_5year, r.sci, r.cas_upper, r.cas_basic
"""
IMPORT_UPDATE_SQL = """
    UPDATE journals AS j SET name = r.name, abbreviation = r.abbreviation, publisher = r.publisher,
        official_url = r.official_url, rss_url = r.rss_url, issn = r.issn, eissn = r.eissn,
        "if" = r.impact_factor, if5 = r.impact_factor_5year, sci = r.sci,
        casup = r.cas_upper, casbase = r.cas_basic, updated_at = CURRENT_TIMESTAMP
    FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(id integer, """ + IMPORT_TYPES + """)
    WHERE j.id = r.id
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


def lock_import_rows(conn, expected: dict):
    if not expected:
        return
    # 只锁待更新的期刊，并再比对快照。其他期刊的关注/取消关注可同时写入。
    query = IMPORT_SELECT + " WHERE id = ANY(:ids) ORDER BY id FOR NO KEY UPDATE"
    rows = conn.execute(text(query), {"ids": sorted(expected)}).mappings().all()
    if len(rows) != len(expected):
        raise ValueError("预览后期刊资料已变化，请重新上传预览")
    for row in rows:
        if journal_snapshot(row) != expected[row["id"]]:
            raise ValueError("预览后期刊资料已变化，请重新上传预览")


def reserve_explicit_ids(conn, largest: int):
    # 序列名由 PostgreSQL 按标识符规则返回，不拼接 CSV 里的文本。
    sequence = conn.execute(text("SELECT pg_get_serial_sequence('journals', 'id')")).scalar_one()
    statement = "SELECT last_value, is_called FROM " + sequence
    current = conn.exec_driver_sql(statement).mappings().one()
    if largest < current["last_value"] or (largest == current["last_value"] and current["is_called"]):
        return
    # ALTER 先锁定序列，随后重读，避免倒退并发分配出的值。RESTART 随事务回滚。
    conn.exec_driver_sql("ALTER SEQUENCE " + sequence + " NO CYCLE")
    current = conn.exec_driver_sql(statement).mappings().one()
    next_id = current["last_value"] + int(current["is_called"])
    if largest >= next_id:
        conn.exec_driver_sql("ALTER SEQUENCE " + sequence + " RESTART WITH " + str(largest + 1))


def write_import_rows(conn, updates, explicit, automatic):
    # PostgreSQL 每类操作一次 SQL，减少持锁时长，也避免为每行重复触发目录版本更新。
    if conn.dialect.name == "postgresql":
        if updates:
            conn.execute(text(IMPORT_UPDATE_SQL), {"rows": json.dumps(updates)})
        if explicit:
            sql = ("INSERT INTO journals (id, " + INSERT_COLUMNS + ") SELECT r.id, " + IMPORT_VALUES
                   + " FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(id integer, " + IMPORT_TYPES + ")")
            conn.execute(text(sql), {"rows": json.dumps(explicit)})
        if automatic:
            sql = ("INSERT INTO journals (" + INSERT_COLUMNS + ") SELECT " + IMPORT_VALUES
                   + " FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(" + IMPORT_TYPES + ")")
            conn.execute(text(sql), {"rows": json.dumps(automatic)})
        return
    if updates:
        conn.execute(text(UPDATE_SQL), updates)
    if explicit:
        sql = "INSERT INTO journals (id, " + INSERT_COLUMNS + ") VALUES (:id, " + INSERT_VALUES + ")"
        conn.execute(text(sql), explicit)
    if automatic:
        conn.execute(text(INSERT_SQL), automatic)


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
            rows = conn.execute(text(IMPORT_SELECT + " ORDER BY id")).mappings().all()
        return [dict(row) for row in rows]

    def apply_import(self, actor: dict, plan: dict) -> dict:
        with get_db_connection() as conn:
            postgres = conn.dialect.name == "postgresql"
            if postgres:
                # 如果正在等待业务写入，让管理端尽快返回，避免管理请求占用连接排队。
                conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
            current = conn.execute(text(IMPORT_SELECT)).mappings().all()
            by_id = {row["id"]: dict(row) for row in current}
            by_name = {row["name"]: row["id"] for row in current}
            updates = []
            expected_updates = {}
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
                    expected_updates[entry["id"]] = before
                elif entry["action"] == "created":
                    if entry["id"] is None:
                        automatic.append(params)
                    else:
                        if entry["id"] > MAX_NEW_EXPLICIT_ID:
                            raise ValueError("新增期刊的指定 ID 过大，请留空使用自动编号")
                        params["id"] = entry["id"]
                        explicit.append(params)
            if postgres:
                lock_import_rows(conn, expected_updates)
                if explicit:
                    reserve_explicit_ids(conn, max(entry["id"] for entry in explicit))
            write_import_rows(conn, updates, explicit, automatic)
            result = dict(plan["counts"])
            result["total"] = plan["total"]
            # 大批量操作只记数量，不把整份 CSV 或可能含凭据的地址写进审计。
            add_audit(conn, actor, "journal_csv_import", result)
        return result
