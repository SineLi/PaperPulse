"""Local-only admin UI prototype. No database, Redis, or scheduler access."""

from copy import deepcopy
from datetime import datetime
from math import ceil
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
PAGE_SIZE = 5
SEED = [
    {"id": 1, "name": "Nature", "publisher": "Springer Nature", "source": "nature.com", "enabled": True, "last_fetch": "10:32", "result": "success", "articles": 12},
    {"id": 2, "name": "Science", "publisher": "AAAS", "source": "science.org", "enabled": True, "last_fetch": "10:30", "result": "success", "articles": 8},
    {"id": 3, "name": "Cell", "publisher": "Elsevier", "source": "cell.com", "enabled": True, "last_fetch": "10:28", "result": "failed", "articles": 0},
    {"id": 4, "name": "Nature Materials", "publisher": "Springer Nature", "source": "nature.com", "enabled": True, "last_fetch": "10:26", "result": "success", "articles": 6},
    {"id": 5, "name": "JACS", "publisher": "ACS", "source": "pubs.acs.org", "enabled": False, "last_fetch": "—", "result": "idle", "articles": 0},
    {"id": 6, "name": "Advanced Materials", "publisher": "Wiley", "source": "onlinelibrary.wiley.com", "enabled": True, "last_fetch": "10:22", "result": "success", "articles": 16},
    {"id": 7, "name": "Chemical Science", "publisher": "RSC", "source": "pubs.rsc.org", "enabled": False, "last_fetch": "—", "result": "idle", "articles": 0},
    {"id": 8, "name": "Nature Chemistry", "publisher": "Springer Nature", "source": "nature.com", "enabled": True, "last_fetch": "10:18", "result": "success", "articles": 4},
]

app = FastAPI(title="PaperPulse Admin Demo", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/admin/static", StaticFiles(directory=ROOT / "admin_static"), name="admin-demo-static")
templates = Jinja2Templates(directory=ROOT / "admin_demo_templates")
app.state.journals = deepcopy(SEED)
app.state.events = [{"time": "10:28:00", "message": "Cell 抓取失败：源站响应超时（模拟）", "error": True}]


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/admin")


@app.get("/admin")
def admin_page(
    request: Request,
    view: Literal["overview", "journals"] = "overview",
    q: str = Query(default="", max_length=120),
    state: Literal["all", "enabled", "disabled", "failed"] = "all",
    publisher: str = Query(default="", max_length=80),
    page: int = Query(default=1, ge=1),
):
    journals = app.state.journals
    filtered = [j for j in journals if (q.strip().casefold() in j["name"].casefold() or q.strip().casefold() in j["source"].casefold())
                and (not publisher or publisher == j["publisher"])
                and (state == "all" or state == "enabled" and j["enabled"]
                     or state == "disabled" and not j["enabled"]
                     or state == "failed" and j["result"] == "failed")]
    pages = max(1, ceil(len(filtered) / PAGE_SIZE))
    page = min(page, pages)

    def page_url(number):
        return "/admin?" + urlencode({"view": "journals", "q": q, "state": state, "publisher": publisher, "page": number})

    return templates.TemplateResponse(request=request, name="index.html", context={
        "view": view, "q": q, "state": state, "publisher": publisher,
        "publishers": sorted({j["publisher"] for j in journals}),
        "journals": filtered[(page - 1) * PAGE_SIZE:page * PAGE_SIZE],
        "total": len(filtered), "page": page, "pages": pages, "page_url": page_url,
        "stats": {"total": len(journals), "enabled": sum(j["enabled"] for j in journals),
                  "failed": sum(j["result"] == "failed" for j in journals),
                  "articles": sum(j["articles"] for j in journals)},
        "events": app.state.events[:8],
    })


class JournalAction(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=100)
    action: Literal["enable", "disable", "fetch"]


@app.post("/admin/actions")
def journal_action(body: JournalAction):
    ids = set(body.ids)
    selected = [j for j in app.state.journals if j["id"] in ids]
    if len(selected) != len(ids):
        raise HTTPException(status_code=404, detail="期刊不存在，请刷新后重试")
    if body.action == "fetch" and any(not j["enabled"] for j in selected):
        raise HTTPException(status_code=409, detail="请先启用所选期刊，再模拟抓取")
    now = datetime.now().strftime("%H:%M:%S")
    for journal in selected:
        if body.action == "fetch":
            journal.update(last_fetch=now[:5], result="success")
        else:
            journal["enabled"] = body.action == "enable"
    label = {"enable": "已启用", "disable": "已停用", "fetch": "已完成模拟抓取"}[body.action]
    message = f"{label} {len(selected)} 本期刊"
    app.state.events.insert(0, {"time": now, "message": message + "（演示操作）", "error": False})
    del app.state.events[20:]
    return {"message": message}


@app.post("/admin/reset")
def reset_demo():
    app.state.journals = deepcopy(SEED)
    app.state.events = [{"time": datetime.now().strftime("%H:%M:%S"), "message": "已重置演示数据", "error": False}]
    return {"message": "已重置演示数据"}
