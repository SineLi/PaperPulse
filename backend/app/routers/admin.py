"""管理员信息查询与操作接口，页面和 API 共享下层业务服务。"""

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, Response

from app.core.admin_dependency import get_current_admin
from app.core.admin_rollout import enforce_rollout
from app.schemas.admin import (
    AdminArticleDetail,
    AdminArticlePage,
    AdminIdentity,
    AdminJournalDetail,
    AdminJournalPage,
    AdminOverview,
    AdminPublisher,
    AdminAuditEntry,
    AdminFetcher,
    AdminFetchRun,
    CrawlerModeRequest,
    CrawlerModeResponse,
    FetchRequest,
    FetchAccepted,
)
from services.admin_service import AdminService
from services.admin_operations import AdminOperationsService
from services.admin_users import AdminUserService
from services.admin_cache import AdminCacheService
from services.admin_journals import AdminJournalService
from services.admin_work import exclusive_admin_work
from db.job_runs import JobRunRepository
from services.scheduler_control import SchedulerControlService
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from app.schemas.admin_journals import JournalValues, JournalUpdate, JournalDelete
from app.schemas.admin_management import (
    AdminUserSummary, AdminUserPage, AdminUserDetail, UserRoleRequest,
    UserRoleResponse, CacheSummary, CacheImagePage,
)

admin_service = AdminService()
operations = AdminOperationsService()
user_management = AdminUserService()
image_cache = AdminCacheService()
journal_management = AdminJournalService()


def disable_admin_cache(response: Response) -> None:
    # 管理数据不应进入浏览器或共享代理缓存。
    response.headers["Cache-Control"] = "no-store"


# 把权限检查放在路由组上，新增接口时也会默认受到保护。
router = APIRouter(
    prefix="/admin/api",
    tags=["admin"],
    dependencies=[Depends(get_current_admin), Depends(disable_admin_cache), Depends(enforce_rollout)],
)


@router.get("/me", response_model=AdminIdentity)
def current_admin(user: dict = Depends(get_current_admin)):
    return user


@router.get("/overview", response_model=AdminOverview)
def overview():
    return admin_service.get_overview()


@router.get("/activity")
def recent_activity():
    return JobRunRepository().recent_summary()


class SchedulerChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictInt = Field(ge=0)


@router.get("/scheduler")
def scheduler_status():
    return SchedulerControlService().status()


def change_scheduler(body, actor, paused):
    try:
        return SchedulerControlService().change(actor, paused, body.expected_revision)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/scheduler/pause")
def pause_scheduler(body: SchedulerChange, actor: dict = Depends(get_current_admin)):
    return change_scheduler(body, actor, True)


@router.post("/scheduler/resume")
def resume_scheduler(body: SchedulerChange, actor: dict = Depends(get_current_admin)):
    return change_scheduler(body, actor, False)


@router.get("/jobs")
def job_runs(kind: Literal["article_fetch", "image_cache", "llm_update", "llm_submission"] | None = None,
             limit: int = Query(default=50, ge=1, le=100)):
    return JobRunRepository().list_runs(kind, limit)


@router.get("/llm/batches")
def llm_batches():
    return JobRunRepository().active_batches()


class BatchRequeue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str = Field(min_length=1, max_length=200)
    expected_count: StrictInt = Field(gt=0)
    unavailable_confirmed: Literal[True]


@router.post("/llm/batches/requeue")
def requeue_llm_batch(body: BatchRequeue, actor: dict = Depends(get_current_admin)):
    try:
        # 与领取和提交互斥，远端仍可领取时不使用这个手工恢复入口。
        with exclusive_admin_work():
            count = JobRunRepository().requeue_batch(actor, body.reference, body.expected_count)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"requeued": count}


@router.get("/publishers", response_model=list[AdminPublisher])
def publishers():
    return admin_service.list_publishers()


@router.get("/journals", response_model=AdminJournalPage)
def journals(
    q: str = Query(default="", max_length=120),
    publisher: str | None = Query(default=None, max_length=200),
    crawler_enabled: bool | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return admin_service.list_journals(q, publisher, crawler_enabled, limit, offset)


@router.get("/journals/{journal_id}", response_model=AdminJournalDetail)
def journal_detail(journal_id: int = Path(ge=1, le=2147483647)):
    journal = admin_service.get_journal(journal_id)
    if journal is None:
        raise HTTPException(status_code=404, detail="Journal not found")
    return journal


@router.get("/articles", response_model=AdminArticlePage)
def articles(
    q: str = Query(default="", max_length=120),
    journal_id: int | None = Query(default=None, ge=1, le=2147483647),
    summary_state: Literal["all", "pending", "submitted", "ready"] = "all",
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return admin_service.list_articles(q, journal_id, summary_state, limit, offset)


@router.get("/articles/{article_id}", response_model=AdminArticleDetail)
def article_detail(article_id: int = Path(ge=1, le=2147483647)):
    article = admin_service.get_article(article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="Article not found")
    return article


@router.post("/journals/crawler-mode", response_model=CrawlerModeResponse)
def crawler_mode(body: CrawlerModeRequest, actor: dict = Depends(get_current_admin)):
    try:
        return operations.set_crawler_mode(actor, body.ids, body.mode)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/fetchers", response_model=list[AdminFetcher])
def fetchers():
    return operations.list_fetchers()


@router.post("/fetch-runs", response_model=FetchAccepted, status_code=202)
def request_fetch(
    body: FetchRequest, background: BackgroundTasks,
    actor: dict = Depends(get_current_admin),
):
    try:
        run_id = operations.request_fetch(actor, body.ids)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    background.add_task(operations.execute_fetch, run_id, body.ids)
    return {"run_id": run_id}


@router.get("/fetch-runs", response_model=list[AdminFetchRun])
def fetch_runs(limit: int = Query(default=20, ge=1, le=100)):
    return operations.repository.list_fetch_runs(limit)


@router.get("/audit", response_model=list[AdminAuditEntry])
def audit(limit: int = Query(default=20, ge=1, le=100)):
    return operations.repository.list_audit(limit)


@router.get("/users/summary", response_model=AdminUserSummary)
def user_summary():
    return user_management.summary()


@router.get("/users", response_model=AdminUserPage)
def users(
    q: str = Query(default="", max_length=120),
    role: int | None = Query(default=None, ge=0, le=3),
    limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0),
):
    return user_management.list_users(q, role, limit, offset)


@router.get("/users/{user_id}", response_model=AdminUserDetail)
def user_detail(user_id: int = Path(ge=1, le=2147483647)):
    user = user_management.get_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.patch("/users/{user_id}/role", response_model=UserRoleResponse)
def user_role(body: UserRoleRequest, user_id: int = Path(ge=1, le=2147483647), actor: dict = Depends(get_current_admin)):
    try:
        return user_management.change_role(actor, user_id, body.role, body.expected_role)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/image-cache/summary", response_model=CacheSummary)
def image_cache_summary():
    return image_cache.summary()


@router.get("/image-cache", response_model=CacheImagePage)
def cached_images(
    q: str = Query(default="", max_length=120),
    state: Literal["all", "cached", "pending", "failed", "unknown", "no_source", "retry_due"] = "all",
    limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0),
):
    return image_cache.list_images(q, state, limit, offset)


@router.post("/journals", response_model=AdminJournalDetail, status_code=201)
def create_journal(body: JournalValues, actor: dict = Depends(get_current_admin)):
    try:
        journal_id = journal_management.create(actor, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return admin_service.get_journal(journal_id)


@router.put("/journals/{journal_id}", response_model=AdminJournalDetail)
def update_journal(body: JournalUpdate, journal_id: int = Path(ge=1, le=2147483647), actor: dict = Depends(get_current_admin)):
    values = body.model_dump(exclude={"expected_updated_at"})
    try:
        journal_management.update(actor, journal_id, values, body.expected_updated_at)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return admin_service.get_journal(journal_id)


@router.delete("/journals/{journal_id}")
def delete_journal(body: JournalDelete, journal_id: int = Path(ge=1, le=2147483647), actor: dict = Depends(get_current_admin)):
    try:
        journal_management.delete(actor, journal_id, body.name_confirmation, body.expected_updated_at)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"deleted": journal_id}
