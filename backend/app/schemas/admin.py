"""管理端只读接口的数据结构，与 Flutter 客户端的数据结构分开维护。"""

from datetime import date, datetime

from typing import Literal

from pydantic import BaseModel, Field, StrictInt


class AdminIdentity(BaseModel):
    id: int
    username: str
    role: int


class JournalStatistics(BaseModel):
    total: int
    crawler_enabled: int
    crawler_disabled: int


class ArticleStatistics(BaseModel):
    total: int
    summary_ready: int
    summary_pending: int
    summary_submitted: int


class UserStatistics(BaseModel):
    total: int
    banned: int
    admins: int


class AdminOverview(BaseModel):
    journals: JournalStatistics
    articles: ArticleStatistics
    users: UserStatistics


class AdminJournal(BaseModel):
    id: int
    name: str
    abbreviation: str | None
    publisher: str | None
    official_url: str | None
    rss_url: str | None
    crawler_enabled: bool
    automatic_enabled: bool
    crawler_mode: str
    impact_factor: float | None
    updated_at: datetime


class AdminJournalDetail(AdminJournal):
    issn: str | None
    eissn: str | None
    impact_factor_5year: float | None
    sci: int
    cas_upper: str | None
    cas_basic: str | None
    article_count: int
    subscription_count: int
    latest_article_date: date | None


class AdminJournalPage(BaseModel):
    items: list[AdminJournal]
    total: int
    limit: int
    offset: int


class AdminPublisher(BaseModel):
    publisher: str | None
    journal_count: int
    enabled_count: int


class AdminArticle(BaseModel):
    id: int
    title: str
    doi: str | None
    date: date | None
    journal_id: int | None
    journal_name: str | None
    status: str | None
    llm_status: str | None
    summary_state: str


class AdminArticleDetail(AdminArticle):
    link: str
    authors: str | None
    abstract: str | None
    editor_summary: str | None
    structured_abstract: str | None
    llm_summary: str | None
    graphical_abstract: str | None
    created_at: datetime
    processed_at: datetime | None


class AdminArticlePage(BaseModel):
    items: list[AdminArticle]
    total: int
    limit: int
    offset: int


class CrawlerModeRequest(BaseModel):
    ids: list[StrictInt] = Field(min_length=1, max_length=100)
    mode: Literal["auto", "enabled", "disabled"]


class FetchRequest(BaseModel):
    ids: list[StrictInt] = Field(min_length=1, max_length=100)


class CrawlerModeResponse(BaseModel):
    updated: int
    mode: str


class FetchAccepted(BaseModel):
    run_id: str


class AdminFetcher(BaseModel):
    publisher: str
    fetcher: str
    journal_count: int
    enabled_count: int


class AdminFetchRun(BaseModel):
    id: str
    actor_id: int
    actor_name: str
    journal_ids: list[int]
    state: str
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AdminAuditEntry(BaseModel):
    id: int
    actor_id: int | None
    actor_name: str
    action: str
    details: dict
    created_at: datetime
