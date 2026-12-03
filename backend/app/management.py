"""业务应用只依赖这个可选入口，路由、模板和静态文件由面板自己加载。"""

import logging
import os
from threading import BoundedSemaphore

from starlette.responses import JSONResponse

from db.database import use_management_pool

logger = logging.getLogger(__name__)
DISABLED = object()
JSON_BODY_LIMIT = 1024 * 1024
CSV_BODY_LIMIT = 10 * 1024 * 1024


def unavailable():
    return JSONResponse({"detail": "管理面板暂不可用"}, 503, headers={
        "Cache-Control": "no-store", "Retry-After": "5",
    })


async def read_body(receive, limit):
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > limit:
            raise OverflowError
        body.extend(chunk)
        if not message.get("more_body", False):
            return bytes(body)


def management_enabled():
    value = os.getenv("ADMIN_PANEL_ENABLED")
    if value is None:
        return os.getenv("ADMIN_PREVIEW_MODE") == "1"
    return value == "1"


def load_management_app():
    if not management_enabled():
        return DISABLED
    try:
        # 导入位置有意放在这里。面板的依赖或文件有问题时，业务仍能启动。
        from app.admin_application import create_admin_app
        return create_admin_app()
    except Exception:
        logger.exception("event=admin_application_load_failed")
        return None


class ManagementBoundary:
    def __init__(self, app, management_app):
        self.app = app
        self.management_app = management_app
        # 限制上传、页面查询和同步路由的并发，给普通 API 留出线程和连接。
        self.slots = BoundedSemaphore(4)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        root = scope.get("root_path", "").rstrip("/")
        if root and path.startswith(root + "/"):
            path = path[len(root):]
        if scope["type"] != "http" or (path != "/admin" and not path.startswith("/admin/")):
            await self.app(scope, receive, send)
            return
        if self.management_app is DISABLED:
            await self.app(scope, receive, send)
            return
        if self.management_app is None or not self.slots.acquire(blocking=False):
            await unavailable()(scope, receive, send)
            return
        try:
            await self.serve_management(scope, path, receive, send)
        finally:
            self.slots.release()

    async def serve_management(self, scope, path, receive, send):
        if scope["method"] in ("POST", "PUT", "PATCH", "DELETE"):
            limit = JSON_BODY_LIMIT
            if path.rstrip("/") == "/admin/api/journal-import/preview":
                limit = CSV_BODY_LIMIT
            try:
                body = await read_body(receive, limit)
            except OverflowError:
                response = JSONResponse({"detail": "管理请求内容过大"}, 413, headers={"Cache-Control": "no-store"})
                await response(scope, receive, send)
                return
            if body is None:
                return

            async def replay_body():
                nonlocal body
                if body is not None:
                    message = {"type": "http.request", "body": body, "more_body": False}
                    body = None
                    return message
                return await receive()
            admin_receive = replay_body
        else:
            admin_receive = receive

        started = False
        finished = False

        async def track_response(message):
            nonlocal started, finished
            await send(message)
            if message["type"] == "http.response.start":
                started = True
            if message["type"] == "http.response.body" and not message.get("more_body"):
                finished = True

        # 不把业务应用的 router 带进子应用，模板按面板路由生成静态文件 URL。
        admin_scope = dict(scope)
        admin_scope.pop("router", None)
        try:
            with use_management_pool():
                await self.management_app(admin_scope, admin_receive, track_response)
        except Exception as exc:
            # FastAPI 发出 503 后仍会抛出原始异常。到此为止，避免交给业务错误处理器。
            logger.error("event=admin_request_failed error_type=%s", type(exc).__name__)
            if not started:
                await unavailable()(scope, receive, send)
            elif not finished:
                # 已发出的响应无法改成 503。交由服务器断开，异常中不包含面板数据。
                raise RuntimeError("Management response was interrupted") from None
