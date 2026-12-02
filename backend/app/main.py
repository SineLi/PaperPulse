from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.routers import admin, admin_journal_import, admin_settings, admin_session, admin_web, auth, journals, users, articles, status
from db.admin_operations import AdminOperationsRepository

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Redis client is already initialised by run.py (check_redis).
    # 统一入口使用单进程，修正上次进程退出后遗留的手动抓取状态。
    yield

app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None 
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(journals.router)
app.include_router(articles.router)
app.include_router(status.router)
app.include_router(admin.router)
app.include_router(admin_journal_import.router)
app.include_router(admin_settings.router)
app.include_router(admin_session.router)
app.mount("/admin/static", StaticFiles(directory=Path(__file__).resolve().parent / "admin_static"), name="admin-static")
app.include_router(admin_web.router)
class CachedStaticFiles(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response

media_dir = Path(__file__).resolve().parents[1] / "media"
media_dir.mkdir(parents=True, exist_ok=True)

app.mount("/media", CachedStaticFiles(directory=str(media_dir)), name="media")


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    if request.url.path.startswith("/admin/api/settings/"):
        # 无效密钥也不能通过验证错误回显；日志仍只记录字段位置和错误类型。
        for error in errors:
            error.pop("input", None)
            error.pop("ctx", None)
    log_errors = [
        {"type": error.get("type"), "loc": error.get("loc")}
        for error in errors
    ]
    logger.warning(
        "event=request_validation_failed method=%s path=%s errors=%s",
        request.method,
        request.url.path,
        log_errors,
    )
    return JSONResponse(status_code=422, content=jsonable_encoder({"detail": errors}))


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(
        "event=unhandled_request_exception method=%s path=%s detail=%s",
        request.method,
        request.url.path,
        exc,
    )
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})

@app.get("/")
def root():
    return {"status": "ok"}

@app.get("/test", response_class=FileResponse)
def test_page():
    return os.path.join(os.path.dirname(__file__), "test.html")
