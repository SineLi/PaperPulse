"""管理浏览器会话：随机令牌只放 HttpOnly cookie，会话内容保存在现有 Redis。"""

import hashlib
import json
import os
import secrets
from urllib.parse import urlsplit

from utils.redis_client import get_client
from utils.auth import limit_account_login_attempts

SESSION_COOKIE = "paperpulse_admin"
LOGIN_COOKIE = "paperpulse_admin_login"
SESSION_TTL = 60 * 60
LOCAL_ADMIN_HOSTS = ("localhost", "127.0.0.1", "::1", "testserver")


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
        # 同时限制来源与账号；不把明文账号、密码写入 Redis 键名。
        client = get_client()
        client_count = client.incr_or_raise("admin_login_ip:" + client_hash, ttl=15 * 60)
        if client_count > 60:
            raise PermissionError("Too many login attempts")
        limit_account_login_attempts(client, username)


def configured_public_origin() -> str | None:
    value = os.getenv("ADMIN_PUBLIC_ORIGIN", "").strip()
    if not value:
        return None
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
        or parsed.path not in ("", "/") or "?" in value or "#" in value
        or "\\" in value or any(ch.isspace() for ch in value)
        or parsed.port == 0 or parsed.netloc.endswith(":")
    ):
        raise ValueError("ADMIN_PUBLIC_ORIGIN must be a single HTTPS origin")
    return "https://" + parsed.netloc.lower().removesuffix(":443")


def public_host_matches(request, public_origin: str) -> bool:
    hosts = request.headers.getlist("host")
    return len(hosts) == 1 and hosts[0].lower().removesuffix(":443") == public_origin.removeprefix("https://")


def same_origin(request) -> bool:
    origin = request.headers.get("origin")
    public_origin = getattr(request.app.state, "admin_public_origin", None)
    if public_origin:
        # 边缘代理可以用 HTTP 回源。此处只校验已配置的面板来源，不采信来路不明的转发头。
        if not public_host_matches(request, public_origin):
            return False
        if origin is None:
            return request.method in ("GET", "HEAD", "OPTIONS")
        return origin == public_origin
    expected = request.url.scheme + "://" + request.url.netloc
    return origin is None or origin == expected


def secure_cookie(request) -> bool:
    # 本地回环地址可使用 HTTP；其他部署必须通过 HTTPS 才能发送 cookie。
    if request.url.scheme == "https" or getattr(request.app.state, "admin_public_origin", None):
        return True
    return request.url.hostname not in LOCAL_ADMIN_HOSTS
