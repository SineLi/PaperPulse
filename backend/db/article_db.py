import logging
from uuid import uuid4

from sqlalchemy import text
from db.database import get_db_connection
from utils.logging_utils import log_event

logger = logging.getLogger(__name__)


class ArticleRepository:
    def get_pending_articles(self, limit: int | None = None) -> tuple[list[dict], list[int]]:
        with get_db_connection() as conn:
            if limit is not None:
                rows = conn.execute(
                    text(
                        """
                        SELECT id, abstract, editor_summary, structured_abstract
                        FROM articles
                        WHERE llm_summary IS NULL AND llm_status IS NULL
                        LIMIT :limit
                        """
                    ),
                    {"limit": limit},
                ).mappings().all()
            else:
                rows = conn.execute(
                    text(
                        """
                        SELECT id, abstract, editor_summary, structured_abstract
                        FROM articles
                        WHERE llm_summary IS NULL AND llm_status IS NULL
                        """
                    )
                ).mappings().all()

            rows = [dict(r) for r in rows]
            ids = [r["id"] for r in rows]
            log_event(logger, logging.INFO, "repo_pending_articles_loaded", count=len(ids), limit=limit)
            return rows, ids

    def mark_articles_as_submitted(self, article_ids: list[int], batch_id: str, connection: dict) -> str:
        from services.llm_connections import encrypt_connection
        # 不同服务商可能返回相同的批次 ID，本地引用必须独立。
        reference = "local-" + uuid4().hex
        with get_db_connection() as conn:
            conn.execute(text("""INSERT INTO llm_batch_connections (id, remote_batch_id, encrypted_connection)
                VALUES (:id, :remote, :encrypted)"""), {"id": reference, "remote": batch_id,
                "encrypted": encrypt_connection(connection)})
            result = conn.execute(
                text("UPDATE articles SET llm_status = :batch WHERE id = :id AND llm_summary IS NULL AND llm_status IS NULL"),
                [{"batch": reference, "id": int(aid)} for aid in article_ids],
            )
            log_event(
                logger,
                logging.INFO,
                "repo_articles_marked_submitted",
                batch_id=batch_id,
                article_count=len(article_ids),
                rowcount=result.rowcount,
            )
            if result.rowcount == 0:
                conn.execute(text("DELETE FROM llm_batch_connections WHERE id = :id"), {"id": reference})
        return reference

    def get_batch_connection(self, reference: str) -> dict | None:
        with get_db_connection() as conn:
            row = conn.execute(text("SELECT remote_batch_id, encrypted_connection FROM llm_batch_connections WHERE id = :id"),
                               {"id": reference}).mappings().first()
        return dict(row) if row else None

    def clear_article_llm_status(self, article_id: int) -> None:
        with get_db_connection() as conn:
            result = conn.execute(
                text(
                    "UPDATE articles SET llm_status = NULL, llm_summary = NULL WHERE id = :id"),
                {"id": int(article_id)},
            )
            log_event(logger, logging.INFO, "repo_article_status_cleared", article_id=article_id, rowcount=result.rowcount)

    def clear_batch_llm_status(self, batch_id:str) -> int:
        with get_db_connection() as conn:
            result = conn.execute(
                text(
                    "UPDATE articles SET llm_status = NULL WHERE llm_status = :b AND llm_summary IS NULL"),
                {"b": batch_id},
            )
            log_event(logger, logging.INFO, "repo_batch_status_cleared", batch_id=batch_id, rowcount=result.rowcount)
            conn.execute(text("""DELETE FROM llm_batch_connections WHERE id = :id
                AND NOT EXISTS (SELECT 1 FROM articles WHERE llm_status = :id)"""), {"id": batch_id})
        return max(0, result.rowcount)

    def update_article_summaries(self, updates: list[tuple[str, str, int]], batch_id: str | None = None) -> int:
        # updates = [(summary, status, id), ...]
        payload = [{"summary": s, "status": st,
                    "id": int(i)} for (s, st, i) in updates]
        if not payload:
            return 0
        query = """UPDATE articles SET llm_summary = :summary,
            processed_at = CURRENT_TIMESTAMP, llm_status = :status
            WHERE id = :id AND llm_summary IS NULL"""
        if batch_id is not None:
            query += " AND llm_status = :batch_id"
            for row in payload:
                row["batch_id"] = batch_id
        with get_db_connection() as conn:
            # 部分批次结果可能被重复领取；只接受本批次尚无摘要的文章。
            result = conn.execute(text(query), payload)
            log_event(logger, logging.INFO, "repo_article_summaries_updated", update_count=len(payload), rowcount=result.rowcount)
        return max(0, result.rowcount)

    def get_active_batch_ids(self) -> list[str]:
        with get_db_connection() as conn:
            ids = conn.execute(
                text(
                    """
                    SELECT DISTINCT llm_status
                    FROM articles
                    WHERE llm_summary IS NULL
                      AND llm_status IS NOT NULL
                      AND llm_status != 'processed'
                    """
                )
            ).scalars().all()
            result = list(ids)
            log_event(logger, logging.INFO, "repo_active_batches_loaded", count=len(result))
            return result
