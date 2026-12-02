"""图片缓存监视只查询状态，不下载图片、不改变重试计划。"""

from sqlalchemy import text

from db.admin_repository import escape_search
from db.database import get_db_connection


CACHE_STATE = """CASE
    WHEN a.graphical_abstract IS NULL OR TRIM(a.graphical_abstract) = '' THEN 'no_source'
    WHEN a.ga_cache_status = 'cached' THEN 'cached'
    WHEN a.ga_cache_status = 'pending' THEN 'pending'
    WHEN a.ga_cache_status = 'failed' THEN 'failed'
    ELSE 'unknown' END"""


class AdminCacheRepository:
    def summary(self) -> dict:
        result = {"total": 0, "with_source": 0, "no_source": 0,
                  "cached": 0, "pending": 0, "failed": 0, "unknown": 0, "retry_due": 0}
        with get_db_connection() as conn:
            rows = conn.execute(text("SELECT " + CACHE_STATE
                                     + " AS cache_state, COUNT(*) AS count FROM articles a GROUP BY "
                                     + CACHE_STATE)).mappings().all()
            for row in rows:
                result[row["cache_state"]] = row["count"]
                result["total"] += row["count"]
            # 与现有回填器的失败冷却条件一致，但不把没有图片源的文章计入待重试。
            result["retry_due"] = conn.execute(text("""
                SELECT COUNT(*) FROM articles
                WHERE graphical_abstract IS NOT NULL AND TRIM(graphical_abstract) != ''
                  AND ga_cache_status = 'failed'
                  AND (ga_cache_next_retry_at IS NULL OR ga_cache_next_retry_at <= CURRENT_TIMESTAMP)
            """)).scalar_one()
        result["with_source"] = result["total"] - result["no_source"]
        return result

    def list_images(self, q: str, state: str, limit: int, offset: int) -> dict:
        conditions = []
        params = {"limit": limit, "offset": offset}
        if q:
            conditions.append("(LOWER(a.title) LIKE :q ESCAPE '\\' OR LOWER(COALESCE(a.doi, '')) LIKE :q ESCAPE '\\')")
            params["q"] = escape_search(q)
        if state == "retry_due":
            conditions.append("""a.ga_cache_status = 'failed'
                AND a.graphical_abstract IS NOT NULL AND TRIM(a.graphical_abstract) != ''
                AND (a.ga_cache_next_retry_at IS NULL OR a.ga_cache_next_retry_at <= CURRENT_TIMESTAMP)""")
        elif state != "all":
            conditions.append(CACHE_STATE + " = :state")
            params["state"] = state
        where = ""
        if conditions:
            where = " WHERE " + " AND ".join(conditions)
        with get_db_connection() as conn:
            total = conn.execute(text("SELECT COUNT(*) FROM articles a" + where), params).scalar_one()
            rows = conn.execute(text("""
                SELECT a.id, a.title, a.doi, j.name AS journal_name,
                    a.graphical_abstract, a.ga_cache_status, a.ga_cache_attempts,
                    a.ga_cache_next_retry_at,
            """ + CACHE_STATE + """ AS cache_state
                FROM articles a LEFT JOIN journals j ON a.journal_id = j.id
            """ + where + " ORDER BY a.id DESC LIMIT :limit OFFSET :offset"), params).mappings().all()
        items = []
        for row in rows:
            items.append(dict(row))
        return {"items": items, "total": total, "limit": limit, "offset": offset}
