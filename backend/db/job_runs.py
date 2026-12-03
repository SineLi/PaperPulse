"""定时和手动任务共用的运行记录，只存计数、受控状态和固定说明。"""

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from db.admin_operations import add_audit
from db.database import get_db_connection


class JobRunRepository:
    def start(self, run_id: str, kind: str, source: str):
        with get_db_connection() as conn:
            conn.execute(text("""INSERT INTO admin_job_runs (id, kind, source, state)
                VALUES (:id, :kind, :source, 'running')"""), {"id": run_id, "kind": kind, "source": source})

    def finish(self, run_id: str, state: str, metrics: dict, message: str | None):
        with get_db_connection() as conn:
            conn.execute(text("""UPDATE admin_job_runs SET state = :state, metrics_json = :metrics,
                message = :message, finished_at = CURRENT_TIMESTAMP WHERE id = :id"""),
                {"id": run_id, "state": state, "metrics": json.dumps(metrics, ensure_ascii=False), "message": message})

    def recover_interrupted(self):
        with get_db_connection() as conn:
            conn.execute(text("""UPDATE admin_job_runs SET state = 'interrupted',
                message = '服务重启，任务未正常收尾', finished_at = CURRENT_TIMESTAMP WHERE state = 'running'"""))

    def list_llm_runs(self) -> list[dict]:
        return self.list_runs("llm", 50)

    def latest_outcomes(self, since: datetime, include_preview: bool = False) -> dict[str, str]:
        # 跳过和运行中都没有最终结果，避免遮住最近一次可判断的结果。
        with get_db_connection() as conn:
            rows = conn.execute(text("""
                SELECT kind, state FROM (
                    SELECT kind, state, ROW_NUMBER() OVER (
                        PARTITION BY kind ORDER BY started_at DESC, id DESC
                    ) AS position
                    FROM admin_job_runs
                    WHERE started_at >= :since
                      AND state IN ('finished', 'partial', 'failed', 'interrupted')
                      AND (:include_preview OR source != 'preview')
                ) AS recent
                WHERE position = 1
            """), {"since": since, "include_preview": include_preview}).all()
        return dict(rows)

    def list_runs(self, kind: str | None = None, limit: int = 50, since=None, finished_only=False) -> list[dict]:
        query = "SELECT * FROM admin_job_runs WHERE 1 = 1"
        params = {"limit": limit}
        if finished_only:
            query += " AND state != 'running'"
        if kind == "llm":
            query += " AND kind IN ('llm_update', 'llm_submission')"
        elif kind:
            query += " AND kind = :kind"
            params["kind"] = kind
        if since:
            query += " AND started_at >= :since"
            params["since"] = since
        query += " ORDER BY started_at DESC, id DESC LIMIT :limit"
        with get_db_connection() as conn:
            rows = conn.execute(text(query), params).mappings().all()
        result = []
        for row in rows:
            item = dict(row)
            item["metrics"] = json.loads(item.pop("metrics_json"))
            result.append(item)
        return result

    def recent_summary(self) -> dict:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        # 数据库过滤时间范围，再合并 JSON 计数，不受页面 50 条的展示上限影响。
        with get_db_connection() as conn:
            rows = conn.execute(text("SELECT kind, state, metrics_json FROM admin_job_runs WHERE started_at >= :since"),
                                {"since": since}).mappings().all()
            pending = conn.execute(text("""SELECT
                SUM(CASE WHEN llm_summary IS NULL AND llm_status IS NULL THEN 1 ELSE 0 END) AS pending,
                COUNT(DISTINCT CASE WHEN llm_summary IS NULL AND llm_status IS NOT NULL
                    AND llm_status != 'processed' THEN llm_status END) AS active_batches
                FROM articles""")).mappings().one()
        totals = {"runs": len(rows), "failed_runs": 0, "blocked": 0, "articles_added": 0,
                  "images_added": 0, "submitted": 0, "summaries_updated": 0, "batches_failed": 0}
        for row in rows:
            metrics = json.loads(row["metrics_json"])
            if row["state"] in ("failed", "partial", "interrupted"):
                totals["failed_runs"] += 1
            for field in ("articles_added", "images_added", "submitted", "summaries_updated", "batches_failed"):
                totals[field] += metrics.get(field, 0)
            totals["blocked"] += metrics.get("articles_blocked", 0) + metrics.get("journals_blocked", 0)
        latest_fetch = self.list_runs("article_fetch", 1, finished_only=True)
        latest_images = self.list_runs("image_cache", 1, finished_only=True)
        return {"since": since, "totals": totals, "pending": pending["pending"] or 0,
                "active_batches": pending["active_batches"],
                "latest_fetch": latest_fetch[0] if latest_fetch else None,
                "latest_images": latest_images[0] if latest_images else None}

    def active_batches(self, limit: int = 50) -> list[dict]:
        with get_db_connection() as conn:
            rows = conn.execute(text("""SELECT COALESCE(b.remote_batch_id, a.llm_status) AS batch_id,
                a.llm_status AS batch_reference, COUNT(*) AS article_count,
                MIN(a.created_at) AS oldest_article_at FROM articles a
                LEFT JOIN llm_batch_connections b ON b.id = a.llm_status
                WHERE a.llm_summary IS NULL AND a.llm_status IS NOT NULL AND a.llm_status != 'processed'
                GROUP BY a.llm_status, b.remote_batch_id
                ORDER BY MIN(a.created_at), a.llm_status LIMIT :limit"""), {"limit": limit}).mappings().all()
        return [dict(row) for row in rows]

    def requeue_batch(self, actor: dict, reference: str, expected_count: int) -> int:
        # 摘要保留，只有该批次仍未完成的文章回到队列；审计失败则整体回滚。
        with get_db_connection() as conn:
            result = conn.execute(text("""UPDATE articles SET llm_status = NULL
                WHERE llm_status = :reference AND llm_summary IS NULL AND llm_status != 'processed'"""),
                {"reference": reference})
            if result.rowcount != expected_count:
                raise ValueError("批次状态已变化，请刷新后重试")
            conn.execute(text("""DELETE FROM llm_batch_connections WHERE id = :reference
                AND NOT EXISTS (SELECT 1 FROM articles WHERE llm_status = :reference)"""), {"reference": reference})
            add_audit(conn, actor, "llm_batch_requeue", {"batch_reference": reference, "articles": result.rowcount})
            return result.rowcount
