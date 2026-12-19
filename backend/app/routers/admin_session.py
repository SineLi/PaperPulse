"""管理端登录接口，不影响原有 App 的 JWT 登录与刷新流程。"""

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.core.admin_dependency import get_admin_cookie_session, load_admin_identity
from app.routers.admin import disable_admin_cache
from services.user_services import UserService
from services.admin_session import (
    AdminSessionStore, LOGIN_COOKIE, SESSION_COOKIE, SESSION_TTL, same_origin, secure_cookie,
)

router = APIRouter(prefix="/admin/session", tags=["admin-session"], dependencies=[Depends(disable_admin_cache)])
store = AdminSessionStore()
user_service = UserService()


class AdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=1024)
    csrf_token: str = Field(min_length=43, max_length=43)


@router.get("/csrf")
def login_csrf(request: Request, response: Response):
    if not same_origin(request):
        raise HTTPException(status_code=403, detail="Cross-origin admin requests are not allowed")
    token = secrets.token_urlsafe(32)
    response.set_cookie(LOGIN_COOKIE, token, max_age=600, path="/admin", httponly=True,
                        secure=secure_cookie(request), samesite="strict")
    return {"csrf_token": token}


@router.post("/login")
def login(body: AdminLoginRequest, request: Request, response: Response):
    if not same_origin(request):
        raise HTTPException(status_code=403, detail="Cross-origin admin requests are not allowed")
    nonce = request.cookies.get(LOGIN_COOKIE, "")
    # compare_digest 的 str 版本只接受 ASCII；比较字节，非法 Unicode 输入也正常拒绝。
    if not nonce or not secrets.compare_digest(nonce.encode(), body.csrf_token.encode()):
        raise HTTPException(status_code=403, detail="Invalid login CSRF token")
    client_host = "unknown"
    if request.client is not None:
        client_host = request.client.host
    try:
        store.count_login_attempt(client_host, body.username)
        user = user_service.login(body.username.strip(), body.password)
        identity = load_admin_identity(user["id"])
        token, csrf = store.create(identity["id"])
        store.revoke(request.cookies.get(SESSION_COOKIE))
    except PermissionError as exc:
        raise HTTPException(status_code=429, detail="Too many login attempts; retry in 15 minutes") from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid credentials") from exc
    except (RuntimeError, SQLAlchemyError) as exc:
        raise HTTPException(status_code=503, detail="Admin login service unavailable") from exc
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL, path="/admin", httponly=True,
                        secure=secure_cookie(request), samesite="strict")
    response.delete_cookie(LOGIN_COOKIE, path="/admin")
    return {"user": identity, "csrf_token": csrf}


@router.get("")
def session_info(session: dict = Depends(get_admin_cookie_session)):
    identity = load_admin_identity(session["user_id"])
    return {"user": identity, "csrf_token": session["csrf"]}


@router.post("/logout")
def logout(request: Request, response: Response, session: dict = Depends(get_admin_cookie_session)):
    try:
        store.revoke(request.cookies.get(SESSION_COOKIE))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Admin session service unavailable") from exc
    response.delete_cookie(SESSION_COOKIE, path="/admin")
    return {"message": "Logged out"}
