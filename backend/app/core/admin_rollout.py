"""管理 API 默认只开放查询。每类写操作都需要单独启用。"""

import logging
import os

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)
MODULE_LABELS = {
    "journals": "期刊维护和 CSV",
    "crawler": "抓取与调度",
    "users": "用户管理",
    "llm": "LLM",
    "mail": "邮件",
}
WRITE_ROUTES = {
    "/admin/api/journals": "journals",
    "/admin/api/journals/{journal_id}": "journals",
    "/admin/api/journal-import/preview": "journals",
    "/admin/api/journal-import/confirm": "journals",
    "/admin/api/journals/crawler-mode": "crawler",
    "/admin/api/fetch-runs": "crawler",
    "/admin/api/scheduler/pause": "crawler",
    "/admin/api/scheduler/resume": "crawler",
    "/admin/api/settings/crawler": "crawler",
    "/admin/api/settings/crawler/reset": "crawler",
    "/admin/api/users/{user_id}/role": "users",
    "/admin/api/settings/llm": "llm",
    "/admin/api/settings/llm/reset": "llm",
    "/admin/api/settings/llm/test": "llm",
    "/admin/api/llm/batches/requeue": "llm",
    "/admin/api/settings/mail": "mail",
    "/admin/api/settings/mail/reset": "mail",
    "/admin/api/settings/mail/test": "mail",
}


def configured_write_modules():
    value = os.getenv("ADMIN_WRITE_MODULES")
    if value is None and os.getenv("ADMIN_PREVIEW_MODE") == "1":
        return frozenset(MODULE_LABELS)
    modules = set()
    for item in (value or "").split(","):
        item = item.strip()
        if item in MODULE_LABELS:
            modules.add(item)
        elif item:
            logger.warning("event=admin_unknown_write_module")
    return frozenset(modules)


def write_modules(request: Request):
    return getattr(request.app.state, "admin_write_modules", frozenset())


def require_module(request: Request, module: str):
    if module not in write_modules(request):
        label = MODULE_LABELS.get(module, "此操作")
        raise HTTPException(409, detail=label + "的写入尚未开放", headers={"Cache-Control": "no-store"})


def enforce_rollout(request: Request):
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    # 用匹配后的路径模式，避免以字符串前缀猜测文章、用户或期刊 ID。
    route = request.scope.get("route")
    path = getattr(route, "path", "")
    require_module(request, WRITE_ROUTES.get(path, ""))
