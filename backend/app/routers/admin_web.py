"""Jinja2 管理页面；直接调用 Service，不通过 HTTP 请求自身 API。"""

import json
import os
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path as FilePath
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.core.admin_dependency import get_admin_cookie_session, load_admin_identity
from services.admin_service import AdminService
from services.admin_operations import AdminOperationsService
from services.admin_users import AdminUserService
from services.admin_cache import AdminCacheService
from services.admin_session import public_host_matches
from services.admin_status import overview_status
from services.runtime_settings import RuntimeSettingsService
from services.environment_inventory import ENVIRONMENT_INVENTORY
from services.operational_settings import OperationalSettingsService
from app.core.admin_navigation import PRIMARY_NAV, NAV_GROUPS, SECTION_TABS
from app.core.admin_rollout import MODULE_LABELS, require_module, write_modules
from app.core.operational_forms import MAIL_FIELDS, CRAWLER_FIELDS
from utils.fetcher_registry import FETCHER_REGISTRY
from db.job_runs import JobRunRepository
from services.scheduler_control import SchedulerControlService

router = APIRouter(prefix="/admin", tags=["admin-web"])
templates = Jinja2Templates(directory=FilePath(__file__).resolve().parents[1] / "admin_templates")
service = AdminService()
operations = AdminOperationsService()
user_management = AdminUserService()
image_cache = AdminCacheService()
PAGE_SIZE = 25


def display_time(value) -> str:
    """页面统一显示香港时间（UTC+8），API 仍保留原始时间和时区信息。"""
    if value is None:
        return "—"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


templates.env.filters["admin_time"] = display_time


def display_bytes(value) -> str:
    if value is None:
        return "未知"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024


templates.env.filters["file_size"] = display_bytes


def llm_text_items(value) -> list[str]:
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def format_llm_summary(value: str | None) -> list[tuple[str, str | list[str]]]:
    """把现有摘要字段整理成页面区块，旧纯文本摘要也能阅读。"""
    text = (value or "").strip()
    # 兼容早期模型把结构化摘要包在 Markdown JSON 围栏里的输出。
    if text.startswith("```") and text.endswith("```"):
        first_line, separator, body = text.partition("\n")
        if separator and first_line.strip().lower() in ("```", "```json"):
            text = body.removesuffix("```").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        # 损坏的结构化内容不把键名或括号直接显示给管理员。
        if text.startswith(("{", "[", "```")):
            return []
        return [("", text)]
    if isinstance(data, str) and data.strip():
        return [("", data.strip())]
    if not isinstance(data, dict):
        return []

    sections = []
    for field, label in (
        ("title", "摘要标题"),
        ("one_sentence_summary", "一句话总结"),
        ("background", "研究背景"),
        ("summary", "研究内容"),
        ("highlights", "亮点与价值"),
        ("innovations", "创新点"),
    ):
        content = data.get(field)
        if field == "innovations" or isinstance(content, list):
            content = llm_text_items(content)
        elif isinstance(content, str):
            content = content.strip()
        else:
            continue
        if content:
            sections.append((label, content))

    tags = llm_text_items(data.get("maintag")) + llm_text_items(data.get("subtags"))
    if tags:
        sections.append(("主题标签", " · ".join(dict.fromkeys(tags))))
    return sections


def web_admin(request: Request) -> dict:
    try:
        session = get_admin_cookie_session(request)
        user = load_admin_identity(session["user_id"])
    except HTTPException as exc:
        if exc.status_code == 401:
            raise HTTPException(status_code=303, headers={"Location": "/admin/login"}) from exc
        raise
    return {"user": user, "csrf": session["csrf"]}


def render(request: Request, template: str, identity: dict, context: dict):
    context["user"] = identity["user"]
    context["csrf"] = identity["csrf"]
    context["preview"] = os.getenv("ADMIN_PREVIEW_MODE") == "1"
    modules = write_modules(request)
    context["write_modules"] = modules
    if len(modules) != len(MODULE_LABELS):
        context["write_labels"] = [label for key, label in MODULE_LABELS.items() if key in modules]
    # 静态文件带修改版本，已有浏览器不会继续用缓存中的旧写操作脚本。
    static_directory = FilePath(__file__).resolve().parents[1] / "admin_static"
    context["script_version"] = (static_directory / "production.js").stat().st_mtime_ns
    context["style_version"] = (static_directory / "admin.css").stat().st_mtime_ns
    primary = NAV_GROUPS.get(context["nav"], context["nav"])
    context["primary"] = primary
    context["primary_links"] = PRIMARY_NAV
    context["section_tabs"] = SECTION_TABS.get(primary, [])
    return templates.TemplateResponse(
        request=request, name=template, context=context,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def pagination(path: str, filters: dict, page: int, total: int) -> dict:
    pages = max(1, ceil(total / PAGE_SIZE))
    links = []
    # 大数据列表只显示当前页附近的页码，避免生成上千个链接。
    for number in range(max(1, page - 2), min(pages, page + 2) + 1):
        params = dict(filters)
        params["page"] = number
        links.append({"number": number, "url": path + "?" + urlencode(params)})
    previous = None
    following = None
    if page > 1:
        params = dict(filters)
        params["page"] = page - 1
        previous = path + "?" + urlencode(params)
    if page < pages:
        params = dict(filters)
        params["page"] = page + 1
        following = path + "?" + urlencode(params)
    return {"page": page, "pages": pages, "links": links, "previous": previous,
            "following": following, "total": total, "page_size": PAGE_SIZE}


@router.get("/login")
def login_page(request: Request):
    public_origin = getattr(request.app.state, "admin_public_origin", None)
    if public_origin and not public_host_matches(request, public_origin):
        return RedirectResponse(public_origin + "/admin/login", status_code=303,
                                headers={"Cache-Control": "no-store"})
    return templates.TemplateResponse(request=request, name="login.html", context={},
                                      headers={"Cache-Control": "no-store"})


@router.get("")
@router.get("/")
def overview_page(request: Request, identity: dict = Depends(web_admin)):
    repository = JobRunRepository()
    activity = repository.recent_summary()
    llm_config = RuntimeSettingsService().public_view()
    preview = os.getenv("ADMIN_PREVIEW_MODE") == "1"
    outcomes = repository.latest_outcomes(activity["since"], include_preview=preview)
    return render(request, "overview.html", identity, {
        "nav": "overview", "title": "运行概览", "description": "",
        "activity": activity, "recent_runs": repository.list_runs(limit=8),
        "run_status": overview_status(outcomes, SchedulerControlService().status(), llm_config),
        "llm_config": llm_config,
        "mail_config": OperationalSettingsService().public_view("mail"),
    })


@router.get("/journals")
def journals_page(
    request: Request, identity: dict = Depends(web_admin),
    q: str = Query(default="", max_length=120),
    publisher: str = Query(default="", max_length=200),
    state: Literal["all", "enabled", "disabled"] = "all",
    page: int = Query(default=1, ge=1, le=1000000),
):
    enabled = None
    if state == "enabled":
        enabled = True
    elif state == "disabled":
        enabled = False
    publisher_filter = publisher or None
    data = service.list_journals(q, publisher_filter, enabled, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    last_page = max(1, ceil(data["total"] / PAGE_SIZE))
    if page > last_page:
        page = last_page
        data = service.list_journals(q, publisher_filter, enabled, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    return render(request, "journals.html", identity, {
        "nav": "journals", "title": "期刊管理", "description": "筛选期刊、设置抓取模式，批量执行操作。",
        "journals": data["items"], "publishers": service.list_publishers(),
        "q": q, "publisher": publisher, "state": state,
        "pager": pagination("/admin/journals", {"q": q, "publisher": publisher, "state": state}, page, data["total"]),
    })


@router.get("/journals/new")
def new_journal_page(request: Request, identity: dict = Depends(web_admin)):
    # 固定路径先于 /{journal_id} 登记，避免把 new 当成整数 ID。
    require_module(request, "journals")
    return render(request, "journal_form.html", identity, {
        "nav": "journals", "title": "新增期刊", "description": "维护期刊资料和抓取来源。",
        "journal": None,
    })


@router.get("/journals/import")
def journal_import_page(request: Request, identity: dict = Depends(web_admin)):
    require_module(request, "journals")
    return render(request, "journal_import.html", identity, {
        "nav": "journals", "title": "CSV 批量导入", "description": "先核对预览，再一键新增或更新期刊资料。",
    })


@router.get("/journals/{journal_id}/edit")
def edit_journal_page(request: Request, journal_id: int = Path(ge=1, le=2147483647), identity: dict = Depends(web_admin)):
    require_module(request, "journals")
    journal = service.get_journal(journal_id)
    if journal is None:
        raise HTTPException(status_code=404, detail="Journal not found")
    return render(request, "journal_form.html", identity, {
        "nav": "journals", "title": "编辑期刊", "description": journal["name"], "journal": journal,
    })


@router.get("/settings")
def settings_page(request: Request, identity: dict = Depends(web_admin)):
    return render(request, "settings.html", identity, {
        "nav": "settings", "title": "摘要服务", "description": "管理 LLM API 与摘要批次参数。",
        "settings": RuntimeSettingsService().public_view(),
    })


@router.get("/settings/mail")
def mail_settings_page(request: Request, identity: dict = Depends(web_admin)):
    return render(request, "operational_settings.html", identity, {
        "nav": "settings-mail", "title": "邮件配置", "description": "用于账号验证码；每次发信读取最新配置。",
        "group": "mail", "fields": MAIL_FIELDS, "secret_field": "password", "secret_label": "SMTP 密钥",
        "settings": OperationalSettingsService().public_view("mail"),
    })


@router.get("/settings/crawler")
def crawler_settings_page(request: Request, identity: dict = Depends(web_admin)):
    return render(request, "operational_settings.html", identity, {
        "nav": "settings-crawler", "title": "抓取与性能", "description": "管理来源访问参数、文章/图片并发及浏览器容量。",
        "group": "crawler", "fields": CRAWLER_FIELDS, "secret_field": "elsevier_key", "secret_label": "Elsevier API 密钥",
        "settings": OperationalSettingsService().public_view("crawler"),
    })


@router.get("/settings/environment")
def environment_page(request: Request, identity: dict = Depends(web_admin)):
    return render(request, "environment.html", identity, {
        "nav": "settings-environment", "title": "配置范围", "description": "已接入面板的运行配置与保留在部署环境的项目。",
        "inventory": ENVIRONMENT_INVENTORY,
    })


@router.get("/journals/{journal_id}")
def journal_page(request: Request, journal_id: int = Path(ge=1, le=2147483647), identity: dict = Depends(web_admin)):
    journal = service.get_journal(journal_id)
    if journal is None:
        raise HTTPException(status_code=404, detail="Journal not found")
    return render(request, "journal.html", identity, {
        "nav": "journals", "title": journal["name"], "description": "期刊元数据与文章、订阅统计。",
        "journal": journal,
    })


@router.get("/articles")
def articles_page(
    request: Request, identity: dict = Depends(web_admin),
    q: str = Query(default="", max_length=120),
    summary_state: Literal["all", "pending", "submitted", "ready"] = "all",
    journal_id: int | None = Query(default=None, ge=1, le=2147483647),
    page: int = Query(default=1, ge=1, le=1000000),
):
    data = service.list_articles(q, journal_id, summary_state, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    last_page = max(1, ceil(data["total"] / PAGE_SIZE))
    if page > last_page:
        page = last_page
        data = service.list_articles(q, journal_id, summary_state, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    filters = {"q": q, "summary_state": summary_state}
    if journal_id is not None:
        filters["journal_id"] = journal_id
    return render(request, "articles.html", identity, {
        "nav": "articles", "title": "文章查询", "description": "检索文章与摘要，检查待处理的数据。",
        "articles": data["items"], "q": q, "summary_state": summary_state,
        "journal_id": journal_id,
        "pager": pagination("/admin/articles", filters, page, data["total"]),
    })


@router.get("/articles/{article_id}")
def article_page(request: Request, article_id: int = Path(ge=1, le=2147483647), identity: dict = Depends(web_admin)):
    article = service.get_article(article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="Article not found")
    # 只检查本文的本地文件，不下载图片。文件缺失时不能仅凭数据库标记显示已缓存。
    image_cache.inspect_file(article)
    # 抓取到的文章地址是外部数据，只把 HTTP(S) 地址渲染为可点击链接。
    safe_link = None
    try:
        parsed_link = urlsplit(article["link"])
        if parsed_link.scheme in ("http", "https") and parsed_link.netloc:
            safe_link = article["link"]
    except ValueError:
        # 例如不完整的 IPv6 地址；错误源数据仍可查看详情，不应使整个页面报错。
        safe_link = None
    return render(request, "article.html", identity, {
        "nav": "articles", "title": "文章详情", "description": article["title"],
        "article": article, "safe_link": safe_link, "llm_sections": format_llm_summary(article["llm_summary"]),
    })


@router.get("/fetchers")
def fetchers_page(request: Request, identity: dict = Depends(web_admin)):
    unsupported = []
    for publisher in service.list_publishers():
        if publisher["publisher"] not in FETCHER_REGISTRY:
            unsupported.append(publisher)
    return render(request, "fetchers.html", identity, {
        "nav": "fetchers", "title": "抓取器", "description": "当前程序登记的出版商与抓取器映射。",
        "fetchers": operations.list_fetchers(), "unsupported": unsupported,
    })


@router.get("/runs")
def runs_page(
    request: Request, identity: dict = Depends(web_admin),
    kind: Literal["image_cache"] | None = None,
):
    runs = JobRunRepository().list_runs(kind=kind, limit=50)
    running = False
    for run in runs:
        if run["state"] in ("queued", "running"):
            running = True
    return render(request, "runs.html", identity, {
        "nav": "runs", "title": "运行记录", "description": "最近 50 条匹配的任务记录。",
        "runs": runs, "running": running, "kind": kind,
        "manual_runs": [] if kind else operations.repository.list_fetch_runs(20),
        "scheduler_control": SchedulerControlService().status(),
    })


@router.get("/llm")
def llm_tasks_page(request: Request, identity: dict = Depends(web_admin)):
    repository = JobRunRepository()
    llm_runs = repository.list_llm_runs()
    return render(request, "llm_tasks.html", identity, {
        "nav": "llm", "title": "LLM 任务", "description": "摘要提交、结果领取与本地等待批次；不主动查询远端 API。",
        "activity": repository.recent_summary(), "runs": llm_runs,
        "batches": repository.active_batches(), "llm_config": RuntimeSettingsService().public_view(),
        "running": any(run["state"] == "running" for run in llm_runs),
    })


@router.get("/audit")
def audit_page(request: Request, identity: dict = Depends(web_admin)):
    return render(request, "audit.html", identity, {
        "nav": "audit", "title": "操作记录", "description": "最近 100 次管理员操作，按时间倒序排列。",
        "audit": operations.repository.list_audit(100),
    })


@router.get("/users")
def users_page(
    request: Request, identity: dict = Depends(web_admin),
    q: str = Query(default="", max_length=120),
    role: Literal["all", "0", "1", "2", "3"] = "all",
    page: int = Query(default=1, ge=1, le=1000000),
):
    role_filter = None
    if role != "all":
        role_filter = int(role)
    data = user_management.list_users(q, role_filter, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    last_page = max(1, ceil(data["total"] / PAGE_SIZE))
    if page > last_page:
        page = last_page
        data = user_management.list_users(q, role_filter, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    return render(request, "users.html", identity, {
        "nav": "users", "title": "用户管理", "description": "查询账号、查看使用情况并调整角色与封禁状态。",
        "users": data["items"], "stats": user_management.summary(), "q": q, "role": role,
        "pager": pagination("/admin/users", {"q": q, "role": role}, page, data["total"]),
    })


@router.get("/users/{user_id}")
def user_page(request: Request, user_id: int = Path(ge=1, le=2147483647), identity: dict = Depends(web_admin)):
    target_user = user_management.get_user(user_id)
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return render(request, "user.html", identity, {
        "nav": "users", "title": "用户详情", "description": target_user["username"],
        "target_user": target_user,
    })


@router.get("/image-cache")
def image_cache_page(
    request: Request, identity: dict = Depends(web_admin),
    q: str = Query(default="", max_length=120),
    state: Literal["all", "cached", "pending", "failed", "unknown", "no_source", "retry_due"] = "all",
    page: int = Query(default=1, ge=1, le=1000000),
):
    data = image_cache.list_images(q, state, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    last_page = max(1, ceil(data["total"] / PAGE_SIZE))
    if page > last_page:
        page = last_page
        data = image_cache.list_images(q, state, PAGE_SIZE, (page - 1) * PAGE_SIZE)
    return render(request, "image_cache.html", identity, {
        "nav": "image-cache", "title": "图片缓存监视", "description": "查看缓存状态、失败冷却与本页文件检查结果。",
        "images": data["items"], "stats": image_cache.summary(), "q": q, "state": state,
        "page_file_bytes": data["page_file_bytes"], "page_missing_cached": data["page_missing_cached"],
        "pager": pagination("/admin/image-cache", {"q": q, "state": state}, page, data["total"]),
    })
