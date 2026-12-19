"""读取与保存运行配置，版本比较、旧批次连接绑定和审计位于同一事务。"""

import json

from sqlalchemy import column, select, table, text

from db.database import get_db_connection
from db.admin_operations import add_audit

settings_table = table("admin_runtime_settings", column("name"), column("settings_json"), column("revision"))
articles_table = table("articles", column("id"), column("llm_status"), column("llm_summary"))


class RuntimeSettingsRepository:
    def read(self, name: str = "llm") -> dict:
        with get_db_connection() as conn:
            row = conn.execute(text("SELECT settings_json, revision FROM admin_runtime_settings WHERE name = :name"), {"name": name}).mappings().one()
        return {"values": json.loads(row["settings_json"]), "revision": row["revision"]}

    def save(self, actor: dict, values: dict, expected_revision: int, identity_changed: bool, reset: bool = False, name: str = "llm", legacy_connection_factory=None) -> int:
        with get_db_connection() as conn:
            row = conn.execute(select(settings_table).where(settings_table.c.name == name).with_for_update()).mappings().one()
            if row["revision"] != expected_revision:
                raise ValueError("配置已被其他管理员修改，请刷新后重试")
            if identity_changed:
                # 锁定仍引用旧批次的文章，避免领取恰好完成时绑定出无引用的凭据。
                statement = select(articles_table.c.llm_status).where(text("""
                    articles.llm_summary IS NULL AND articles.llm_status IS NOT NULL
                    AND articles.llm_status != 'processed' AND NOT EXISTS (
                        SELECT 1 FROM llm_batch_connections b WHERE b.id = articles.llm_status)"""))
                rows = conn.execute(statement.order_by(articles_table.c.id).with_for_update()).scalars().all()
                legacy = []
                for value in rows:
                    if value not in legacy:
                        legacy.append(value)
                if legacy:
                    # 旧版本只存批次 ID；在切换的同一事务内固定其原连接。
                    encrypted = legacy_connection_factory(json.loads(row["settings_json"]))
                    conn.execute(text("""INSERT INTO llm_batch_connections (id, remote_batch_id, encrypted_connection)
                        VALUES (:id, :id, :encrypted)"""), [{"id": value, "encrypted": encrypted} for value in legacy])
            revision = row["revision"] + 1
            conn.execute(text("""
                UPDATE admin_runtime_settings SET settings_json = :values, revision = :revision,
                updated_at = CURRENT_TIMESTAMP WHERE name = :name
            """), {"values": json.dumps(values), "revision": revision, "name": name})
            # 审计只记录修改动作和字段名，绝不保存密钥/密文或带凭据的 URL。
            action = name + ("_settings_reset" if reset else "_settings_update")
            add_audit(conn, actor, action, {"revision": revision})
        return revision
