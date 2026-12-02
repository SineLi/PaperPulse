"""管理端业务入口。API 和后续 Jinja2 页面可以共享本服务。"""

from db.admin_repository import AdminRepository


class AdminService:
    def __init__(self, repository: AdminRepository | None = None):
        if repository is None:
            repository = AdminRepository()
        self.repository = repository

    def get_identity(self, user_id: int) -> dict | None:
        return self.repository.get_identity(user_id)

    def get_overview(self) -> dict:
        # 当前统计只表示数据库里已保存的数据，不推测调度器是否正在运行。
        return self.repository.get_overview()

    def list_journals(
        self, q: str = "", publisher: str | None = None,
        crawler_enabled: bool | None = None, limit: int = 50, offset: int = 0,
    ) -> dict:
        self._validate_pagination(limit, offset)
        # 前后空格不作为搜索内容；出版商使用接口返回的原始名称精确匹配。
        return self.repository.list_journals(
            q.strip(), publisher, crawler_enabled, limit, offset,
        )

    def get_journal(self, journal_id: int) -> dict | None:
        return self.repository.get_journal(journal_id)

    def list_publishers(self) -> list[dict]:
        return self.repository.list_publishers()

    def list_articles(
        self, q: str = "", journal_id: int | None = None,
        summary_state: str = "all", limit: int = 50, offset: int = 0,
    ) -> dict:
        self._validate_pagination(limit, offset)
        if summary_state not in ("all", "pending", "submitted", "ready"):
            raise ValueError("Unknown summary state")
        return self.repository.list_articles(
            q.strip(), journal_id, summary_state, limit, offset,
        )

    def get_article(self, article_id: int) -> dict | None:
        return self.repository.get_article(article_id)

    def _validate_pagination(self, limit: int, offset: int) -> None:
        # 服务层也检查分页，后续页面直接调用时仍有数量上限。
        if limit < 1 or limit > 100:
            raise ValueError("Limit must be between 1 and 100")
        if offset < 0:
            raise ValueError("Offset must not be negative")
