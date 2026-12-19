"""管理面板使用自己的 FastAPI 路由和异常处理。"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.admin_rollout import configured_write_modules
from app.routers import admin, admin_journal_import, admin_session, admin_settings, admin_web
from services.admin_session import configured_public_origin


async def validation_exception_handler(request, exc):
    # 面板请求可能携带登录密码、API 密钥或 SMTP 凭据，仅返回字段位置及错误类型。
    errors = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
    return JSONResponse({"detail": errors}, 422, headers={"Cache-Control": "no-store"})


async def unhandled_exception_handler(request, exc):
    # 请求入口记录异常类型，HTTP 响应只返回固定说明。
    return JSONResponse({"detail": "管理面板暂不可用"}, 503, headers={"Cache-Control": "no-store"})


def create_admin_app():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.admin_write_modules = configured_write_modules()
    app.state.admin_public_origin = configured_public_origin()
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
    app.include_router(admin.router)
    app.include_router(admin_journal_import.router)
    app.include_router(admin_settings.router)
    app.include_router(admin_session.router)
    static = Path(__file__).resolve().parent / "admin_static"
    app.mount("/admin/static", StaticFiles(directory=static), name="admin-static")
    app.include_router(admin_web.router)
    return app
