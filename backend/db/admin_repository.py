"""管理端的数据访问层。这里只执行 SELECT，不修改业务数据。"""

from sqlalchemy import text

from db.database import get_db_connection


# 公共列单独列出，避免列表接口误把长摘要等内容全部加载出来。
JOURNAL_COLUMNS = """
    id, name, abbreviation, publisher, official_url, rss_url,
    COALESCE(crawler_override, crawler_enabled) AS crawler_enabled,
    crawler_enabled AS automatic_enabled,
    CASE WHEN crawler_override IS NULL THEN 'auto'
         WHEN crawler_override THEN 'enabled' ELSE 'disabled' END AS crawler_mode,
    "if" AS impact_factor, updated_at
"""
ARTICLE_COLUMNS = """
    a.id, a.title, a.doi, a.date, a.journal_id, j.name AS journal_name,
    a.status, a.llm_status,
    CASE
        WHEN a.llm_summary IS NOT NULL THEN 'ready'
        WHEN a.llm_status IS NULL THEN 'pending'
        ELSE 'submitted'
    END AS summary_state
"""
# 图片监视与文章详情共用分类，避免空图片源在两个页面被标成不同状态。
CACHE_STATE = """CASE
    WHEN a.graphical_abstract IS NULL OR TRIM(a.graphical_abstract) = '' THEN 'no_source'
    WHEN a.ga_cache_status = 'cached' THEN 'cached'
    WHEN a.ga_cache_status = 'pending' THEN 'pending'
    WHEN a.ga_cache_status = 'failed' THEN 'failed'
    ELSE 'unknown' END"""


def escape_search(value: str) -> str:
    """搜索词按普通文本处理，避免 % 和 _ 被当成 LIKE 通配符。"""
    value = value.replace("\\", "\\\\")
    value = value.replace("%", "\\%")
    value = value.replace("_", "\\_")
    return "%" + value.lower() + "%"


class AdminRepository:
    def get_identity(self, user_id: int) -> dict | None:
        # 每次请求读取当前角色，不把管理员身份长期缓存到令牌里。
        with get_db_connection() as conn:
            row = conn.execute(
                text("SELECT id, username, role FROM users WHERE id = :user_id"),
                {"user_id": user_id},
            ).mappings().first()
        if row is None:
            return None
        return dict(row)

    def get_overview(self) -> dict:
        with get_db_connection() as conn:
            journals = conn.execute(text("""
                SELECT COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN COALESCE(crawler_override, crawler_enabled) THEN 1 ELSE 0 END), 0)
                        AS crawler_enabled,
                    COALESCE(SUM(CASE WHEN NOT COALESCE(crawler_override, crawler_enabled) THEN 1 ELSE 0 END), 0)
                        AS crawler_disabled
                FROM journals
            """)).mappings().one()
            articles = conn.execute(text("""
                SELECT COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN llm_summary IS NOT NULL THEN 1 ELSE 0 END), 0)
                        AS summary_ready,
                    COALESCE(SUM(CASE WHEN llm_summary IS NULL AND llm_status IS NULL
                        THEN 1 ELSE 0 END), 0) AS summary_pending,
                    COALESCE(SUM(CASE WHEN llm_summary IS NULL AND llm_status IS NOT NULL
                        THEN 1 ELSE 0 END), 0) AS summary_submitted
                FROM articles
            """)).mappings().one()
            users = conn.execute(text("""
                SELECT COUNT(*) AS total,
                    COALESCE(SUM(CASE WHEN role = 0 THEN 1 ELSE 0 END), 0) AS banned,
                    COALESCE(SUM(CASE WHEN role = 3 THEN 1 ELSE 0 END), 0) AS admins
                FROM users
            """)).mappings().one()
        return {"journals": dict(journals), "articles": dict(articles), "users": dict(users)}

    def list_journals(
        self, q: str, publisher: str | None, crawler_enabled: bool | None,
        limit: int, offset: int,
    ) -> dict:
        conditions = []
        params = {"limit": limit, "offset": offset}
        if q:
            conditions.append("""(
                LOWER(name) LIKE :q ESCAPE '\\'
                OR LOWER(COALESCE(abbreviation, '')) LIKE :q ESCAPE '\\'
                OR LOWER(COALESCE(official_url, '')) LIKE :q ESCAPE '\\'
                OR LOWER(COALESCE(rss_url, '')) LIKE :q ESCAPE '\\'
            )""")
            params["q"] = escape_search(q)
        if publisher is not None:
            conditions.append("publisher = :publisher")
            params["publisher"] = publisher
        if crawler_enabled is not None:
            conditions.append("COALESCE(crawler_override, crawler_enabled) = :crawler_enabled")
            params["crawler_enabled"] = crawler_enabled

        where = ""
        if conditions:
            where = " WHERE " + " AND ".join(conditions)

        # 只拼接上面固定的条件片段；用户输入始终通过参数传递。
        with get_db_connection() as conn:
            total = conn.execute(
                text("SELECT COUNT(*) FROM journals" + where), params,
            ).scalar_one()
            rows = conn.execute(
                text("SELECT " + JOURNAL_COLUMNS + " FROM journals" + where
                     + " ORDER BY id ASC LIMIT :limit OFFSET :offset"),
                params,
            ).mappings().all()
        items = []
        for row in rows:
            items.append(dict(row))
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def get_journal(self, journal_id: int) -> dict | None:
        with get_db_connection() as conn:
            row = conn.execute(
                text("SELECT " + JOURNAL_COLUMNS
                     + ", issn, eissn, if5 AS impact_factor_5year, sci, casup AS cas_upper, casbase AS cas_basic FROM journals WHERE id = :id"),
                {"id": journal_id},
            ).mappings().first()
            if row is None:
                return None
            journal = dict(row)
            article_stats = conn.execute(text("""
                SELECT COUNT(*) AS article_count, MAX(date) AS latest_article_date
                FROM articles WHERE journal_id = :id
            """), {"id": journal_id}).mappings().one()
            journal.update(article_stats)
            journal["subscription_count"] = conn.execute(text("""
                SELECT COUNT(*) FROM user_journal_subscriptions WHERE journal_id = :id
            """), {"id": journal_id}).scalar_one()
        return journal

    def list_publishers(self) -> list[dict]:
        with get_db_connection() as conn:
            rows = conn.execute(text("""
                SELECT publisher, COUNT(*) AS journal_count,
                    SUM(CASE WHEN COALESCE(crawler_override, crawler_enabled) THEN 1 ELSE 0 END) AS enabled_count
                FROM journals GROUP BY publisher
                ORDER BY CASE WHEN publisher IS NULL THEN 1 ELSE 0 END, publisher
            """)).mappings().all()
        publishers = []
        for row in rows:
            publishers.append(dict(row))
        return publishers

    def list_articles(
        self, q: str, journal_id: int | None, summary_state: str,
        limit: int, offset: int,
    ) -> dict:
        conditions = []
        params = {"limit": limit, "offset": offset}
        if q:
            conditions.append("""(
                LOWER(a.title) LIKE :q ESCAPE '\\'
                OR LOWER(COALESCE(a.doi, '')) LIKE :q ESCAPE '\\'
            )""")
            params["q"] = escape_search(q)
        if journal_id is not None:
            conditions.append("a.journal_id = :journal_id")
            params["journal_id"] = journal_id
        if summary_state == "ready":
            conditions.append("a.llm_summary IS NOT NULL")
        elif summary_state == "pending":
            conditions.append("a.llm_summary IS NULL AND a.llm_status IS NULL")
        elif summary_state == "submitted":
            conditions.append("a.llm_summary IS NULL AND a.llm_status IS NOT NULL")

        where = ""
        if conditions:
            where = " WHERE " + " AND ".join(conditions)
        with get_db_connection() as conn:
            total = conn.execute(
                text("SELECT COUNT(*) FROM articles a" + where), params,
            ).scalar_one()
            # LEFT JOIN 保留尚未关联期刊的文章，方便管理员排查数据。
            rows = conn.execute(
                text("SELECT " + ARTICLE_COLUMNS
                     + " FROM articles a LEFT JOIN journals j ON a.journal_id = j.id"
                     + where + " ORDER BY a.id DESC LIMIT :limit OFFSET :offset"),
                params,
            ).mappings().all()
        items = []
        for row in rows:
            items.append(dict(row))
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def get_article(self, article_id: int) -> dict | None:
        with get_db_connection() as conn:
            row = conn.execute(
                text("SELECT " + ARTICLE_COLUMNS + """,
                    a.link, a.authors, a.abstract, a.editor_summary,
                    a.structured_abstract, a.llm_summary, a.graphical_abstract,
                    a.created_at, a.processed_at,
                """ + CACHE_STATE + """ AS cache_state
                    FROM articles a LEFT JOIN journals j ON a.journal_id = j.id
                    WHERE a.id = :id
                """), {"id": article_id},
            ).mappings().first()
        if row is None:
            return None
        return dict(row)
