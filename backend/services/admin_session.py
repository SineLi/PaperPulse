"""管理浏览器会话：随机令牌只放 HttpOnly cookie，会话内容保存在现有 Redis。"""

import hashlib
import json
import secrets

from utils.redis_client import get_client

SESSION_COOKIE = "paperpulse_admin"
LOGIN_COOKIE = "paperpulse_admin_login"
SESSION_TTL = 60 * 60


def session_key(token: str) -> str:
    # Redis 中也不保存原始浏览器令牌，避免直接从键名复用会话。
    return "admin_session:" + hashlib.sha256(token.encode()).hexdigest()


class AdminSessionStore:
    def create(self, user_id: int) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        value = json.dumps({"user_id": user_id, "csrf": csrf})
        stored = get_client().set_value_or_raise(session_key(token), value, ex=SESSION_TTL)
        if not stored:
            raise RuntimeError("Failed to store admin session")
        return token, csrf

    def get(self, token: str | None) -> dict | None:
        if token is None or len(token) != 43:
            return None
        value = get_client().get_value_or_raise(session_key(token))
        if value is None:
            return None
        try:
            session = json.loads(value)
        except (ValueError, TypeError):
            return None
        if not isinstance(session, dict):
            return None
        user_id = session.get("user_id")
        if type(user_id) is not int or user_id < 1 or user_id > 2147483647:
            return None
        if not isinstance(session.get("csrf"), str) or len(session["csrf"]) != 43:
            return None
        return session

    def revoke(self, token: str | None) -> None:
        if token is not None and len(token) == 43:
            get_client().delete_value_or_raise(session_key(token))

    def count_login_attempt(self, client_host: str, username: str) -> None:
        client_hash = hashlib.sha256(client_host.encode()).hexdigest()
        user_hash = hashlib.sha256(username.strip().casefold().encode()).hexdigest()
        # 同时限制来源与账号；不把明文账号、密码写入 Redis 键名。
        client_count = get_client().incr_or_raise("admin_login_ip:" + client_hash, ttl=15 * 60)
        user_count = get_client().incr_or_raise("admin_login_user:" + user_hash, ttl=15 * 60)
        if client_count > 60 or user_count > 10:
            raise PermissionError("Too many login attempts")


def same_origin(request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True
    expected = request.url.scheme + "://" + request.url.netloc
    return origin == expected


def secure_cookie(request) -> bool:
    # 本地回环地址可使用 HTTP；其他部署必须通过 HTTPS 才能发送 cookie。
    if request.url.scheme == "https":
        return True
    return request.url.hostname not in ("localhost", "127.0.0.1", "::1", "testserver")
