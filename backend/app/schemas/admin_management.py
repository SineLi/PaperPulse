"""图片缓存和用户管理的请求、响应；不包含密码或会话令牌。"""

from datetime import datetime

from pydantic import BaseModel, Field, StrictInt


class AdminUserSummary(BaseModel):
    total: int
    banned: int
    normal: int
    vip: int
    admins: int


class AdminUser(BaseModel):
    id: int
    username: str
    email: str
    role: int
    created_at: datetime


class AdminUserDetail(AdminUser):
    subscription_count: int
    favorite_count: int
    read_count: int


class AdminUserPage(BaseModel):
    items: list[AdminUser]
    total: int
    limit: int
    offset: int


class UserRoleRequest(BaseModel):
    role: StrictInt = Field(ge=0, le=3)
    expected_role: StrictInt = Field(ge=0, le=3)


class UserRoleResponse(BaseModel):
    id: int
    role: int
    changed: bool


class CacheSummary(BaseModel):
    total: int
    with_source: int
    no_source: int
    cached: int
    pending: int
    failed: int
    unknown: int
    retry_due: int
    disk_free_bytes: int | None


class CacheImage(BaseModel):
    id: int
    title: str
    doi: str | None
    journal_name: str | None
    graphical_abstract: str | None
    ga_cache_status: str | None
    ga_cache_attempts: int
    ga_cache_next_retry_at: datetime | None
    cache_state: str
    file_state: str
    file_size_bytes: int | None
    cached_url: str | None


class CacheImagePage(BaseModel):
    items: list[CacheImage]
    total: int
    limit: int
    offset: int
    page_file_bytes: int
    page_missing_cached: int
