"""首次安装专用 FastAPI；此时不能加载依赖数据库/Redis 的正常应用。"""

from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator

from services.bootstrap import BootstrapService


class ConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    setup_code: SecretStr = Field(min_length=1, max_length=100)
    database_url: SecretStr = Field(default=SecretStr(""), max_length=4096)
    redis_url: SecretStr = Field(default=SecretStr(""), max_length=4096)


class SetupInput(ConnectionInput):
    username: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    email: EmailStr = Field(max_length=320)
    password: SecretStr = Field(min_length=12, max_length=72)

    @field_validator("password")
    @classmethod
    def password_bytes(cls, value):
        # bcrypt 按字节计算上限，中文密码也必须在 72 字节内，避免静默截断。
        if len(value.get_secret_value().encode()) > 72:
            raise ValueError("密码最多 72 字节")
        return value


def create_setup_app(store, on_complete=lambda: None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    service = BootstrapService(store)
    app.state.bootstrap_service = service
    directory = Path(__file__).resolve().parent
    templates = Jinja2Templates(directory=directory / "admin_templates")
    app.mount("/admin/static", StaticFiles(directory=directory / "admin_static"), name="admin-static")

    @app.middleware("http")
    async def protect_setup(request, call_next):
        origin = request.headers.get("origin")
        expected = request.url.scheme + "://" + request.url.netloc
        if request.method != "GET" and origin and origin != expected:
            return JSONResponse({"detail": "安装请求来源不匹配"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # 不回显连接密码、安装码或管理员密码，也不把这些输入记入日志。
        return JSONResponse({"detail": "请检查输入：用户名使用英文、数字或 ._-；密码至少 12 字符且不超过 72 字节；邮箱需有效"}, status_code=422)

    def check(body):
        try:
            service.authorize(body.setup_code.get_secret_value())
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        except (PermissionError, TypeError) as exc:
            raise HTTPException(403, "安装码无效或尝试过多，请检查启动终端") from None

    @app.get("/setup")
    def setup_page(request: Request):
        return templates.TemplateResponse(request=request, name="setup.html", context={
            "connections_provided": bool(store.state.get("DATABASE_URL") and store.state.get("REDIS_URL")),
            "database_provided": bool(store.state.get("DATABASE_URL")),
            "redis_provided": bool(store.state.get("REDIS_URL")),
        })

    @app.post("/setup/api/check")
    def check_connection(body: ConnectionInput):
        check(body)
        try:
            database, cache = service.connections(body)
            service.probe(database, cache)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"ok": True, "message": "数据库和 Redis 均可连接"}

    @app.post("/setup/api/complete")
    def complete(body: SetupInput, tasks: BackgroundTasks):
        check(body)
        try:
            service.finish(body)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception:
            raise HTTPException(503, "初始化未完成，请检查服务和数据目录权限后重试；不会覆盖已有管理员") from None
        tasks.add_task(on_complete)
        return {"ok": True, "message": "初始化完成，正在启动管理面板"}

    @app.get("/{path:path}")
    def setup_redirect(path: str):
        return RedirectResponse("/setup", status_code=303)

    return app
