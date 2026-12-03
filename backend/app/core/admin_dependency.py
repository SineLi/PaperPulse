"""复用现有 Bearer 登录令牌，为管理数据额外检查实时角色。"""

import logging
import secrets

from fastapi import Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.exc import SQLAlchemyError

from app.core.auth_dependency import get_current_token_payload
from services.admin_service import AdminService
from services.admin_session import AdminSessionStore, SESSION_COOKIE, same_origin

logger = logging.getLogger(__name__)
admin_service = AdminService()
admin_bearer = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)
session_store = AdminSessionStore()


def get_current_admin(
    request: Request, token: str | None = Depends(admin_bearer),
) -> dict:
    # 现有 API 客户端继续使用 Bearer；管理浏览器通过 HttpOnly cookie 访问。
    if token is None:
        session = get_admin_cookie_session(request)
        return load_admin_identity(session["user_id"])
    payload = get_current_token_payload(token)
    # sub 是现有 access token 中的字符串用户 ID。异常内容应返回 401，不能变成 500。
    subject = payload.get("sub")
    if not isinstance(subject, str):
        raise HTTPException(status_code=401, detail="Invalid user ID")
    try:
        user_id = int(subject)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid user ID") from exc
    if user_id < 1 or user_id > 2147483647:
        raise HTTPException(status_code=401, detail="Invalid user ID")
    return load_admin_identity(user_id)


def load_admin_identity(user_id: int) -> dict:
    try:
        user = admin_service.get_identity(user_id)
    except (SQLAlchemyError, RuntimeError) as exc:
        # 无法确认角色时拒绝访问，不把数据库错误或连接信息返回给客户端。
        logger.exception("event=admin_identity_lookup_failed")
        raise HTTPException(status_code=503, detail="Admin service unavailable") from exc
    if user is None:
        raise HTTPException(status_code=401, detail="User no longer exists")
    if user["role"] != 3:
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def get_admin_cookie_session(request: Request) -> dict:
    # 现有全局 CORS 较宽松，cookie 管理请求额外限制同源，包括只读请求。
    if not same_origin(request):
        raise HTTPException(status_code=403, detail="Cross-origin admin requests are not allowed")
    try:
        session = session_store.get(request.cookies.get(SESSION_COOKIE))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Admin session service unavailable") from exc
    if session is None:
        raise HTTPException(status_code=401, detail="Admin login required")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        csrf = request.headers.get("x-admin-csrf", "")
        if not secrets.compare_digest(csrf.encode(), session["csrf"].encode()):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
    return session
