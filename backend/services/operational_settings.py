"""邮件按次读取、抓取按轮读取。环境默认值与数据库覆盖值共用固定白名单。"""

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar

from cryptography.fernet import InvalidToken
from pydantic import ValidationError

from app.schemas.operational_settings import MailValues, CrawlerValues
from db.runtime_settings import RuntimeSettingsRepository
from services.admin_work import exclusive_admin_work
from services.runtime_settings import secret_cipher

logger = logging.getLogger(__name__)
MAIL_ENV = {"server": "SMTP_SERVER", "port": "SMTP_PORT", "username": "SMTP_USERNAME",
            "source_email": "SOURCE_EMAIL", "security": "SMTP_SECURITY", "timeout_secs": "SMTP_TIMEOUT_SECS"}
CRAWLER_ENV = {
    "user_agent": "FETCHER_USER_AGENT", "rss_timeout_secs": "RSS_FETCH_TIMEOUT_SECS",
    "goto_timeout_ms": "PLAYWRIGHT_GOTO_TIMEOUT_MS", "attempts": "PLAYWRIGHT_ATTEMPTS",
    "idle_wait_ms": "PLAYWRIGHT_IDLE_WAIT_MS", "rsc_wait_ms": "RSC_POST_NAVIGATION_WAIT_MS",
    "article_workers": "ARTICLE_FETCH_EXECUTOR_WORKERS", "article_timeout_secs": "ARTICLE_FETCH_EXECUTOR_TIMEOUT_SECS",
    "image_workers": "IMAGE_CACHE_EXECUTOR_WORKERS", "image_timeout_secs": "IMAGE_CACHE_EXECUTOR_TIMEOUT_SECS",
    "browser_pool_size": "BROWSER_POOL_SIZE", "browser_max_pages": "BROWSER_MAX_PAGES",
}
SECRET_FIELDS = {"mail": ("password", "SMTP_KEY"), "crawler": ("elsevier_key", "Elsevier_KEY")}
_crawler_snapshot = ContextVar("crawler_settings_snapshot", default=None)


def environment_values(name: str, overrides: dict | None = None) -> dict:
    model = MailValues if name == "mail" else CrawlerValues
    fields = MAIL_ENV if name == "mail" else CRAWLER_ENV
    defaults = model().model_dump()
    values = dict(defaults)
    for field, variable in fields.items():
        if variable in os.environ:
            value = os.environ[variable]
            # StrictInt 拒绝 HTTP 请求中的字符串，但环境变量天然是字符串，需先转换。
            if isinstance(defaults[field], int):
                try:
                    value = int(value)
                except ValueError:
                    value = None
            values[field] = value
        if overrides and field in overrides:
            values[field] = overrides[field]
    try:
        return model.model_validate(values).model_dump()
    except ValidationError as exc:
        for error in exc.errors():
            field = error["loc"][0]
            values[field] = defaults[field]
            logger.warning("event=invalid_operational_setting group=%s field=%s using_default=true", name, field)
        return model.model_validate(values).model_dump()


class OperationalSettingsService:
    def __init__(self):
        self.repository = RuntimeSettingsRepository()

    def public_view(self, name: str) -> dict:
        field, variable = SECRET_FIELDS[name]
        record = self.repository.read(name)
        values = record["values"]
        result = environment_values(name, values)
        source = "missing"
        if values.get("encrypted_" + field):
            source = "database"
        elif os.getenv(variable):
            source = "environment"
        result.update(revision=record["revision"], source="database" if values else "environment",
                      secret_source=source, has_secret=source != "missing")
        return result

    def effective(self, name: str, include_secret: bool = True) -> dict:
        field, variable = SECRET_FIELDS[name]
        record = self.repository.read(name)
        values = record["values"]
        result = environment_values(name, values)
        if not include_secret:
            return result
        result[field] = os.getenv(variable) or None
        encrypted = values.get("encrypted_" + field)
        if encrypted:
            try:
                result[field] = secret_cipher().decrypt(encrypted.encode()).decode()
            except (InvalidToken, ValueError) as exc:
                raise RuntimeError("无法解密配置密钥，请重新保存密钥或恢复环境默认值") from exc
        return result

    def save(self, name: str, actor: dict, body) -> dict:
        if name == "crawler":
            with exclusive_admin_work(require_paused=True):
                return self.save_values(name, actor, body)
        return self.save_values(name, actor, body)

    def save_values(self, name: str, actor: dict, body) -> dict:
        field, variable = SECRET_FIELDS[name]
        old = self.repository.read(name)["values"]
        values = body.model_dump(exclude={"expected_revision", field, "clear_" + field})
        secret = getattr(body, field)
        clear = getattr(body, "clear_" + field)
        encrypted = old.get("encrypted_" + field)
        if secret is not None:
            if clear:
                raise ValueError("不能同时填写新密钥和清除密钥")
            encrypted = secret_cipher().encrypt(secret.get_secret_value().encode()).decode()
        elif clear:
            encrypted = None
        if encrypted:
            values["encrypted_" + field] = encrypted
        self.repository.save(actor, values, body.expected_revision, False, name=name)
        return self.public_view(name)

    def reset(self, name: str, actor: dict, revision: int) -> dict:
        if name == "crawler":
            with exclusive_admin_work(require_paused=True):
                return self.reset_values(name, actor, revision)
        return self.reset_values(name, actor, revision)

    def reset_values(self, name: str, actor: dict, revision: int) -> dict:
        self.repository.save(actor, {}, revision, False, reset=True, name=name)
        return self.public_view(name)

    def test_mail_connection(self) -> dict:
        from services.mail_service import smtp_connection, require_mail_config
        config = self.effective("mail")
        require_mail_config(config)
        try:
            with smtp_connection(config):
                pass
        except Exception:
            raise ValueError("SMTP 连接或认证失败，请检查服务器、端口、TLS 模式及凭据") from None
        return {"ok": True, "message": "SMTP 连接与认证成功；未发送邮件"}


def crawler_settings(include_secret: bool = False) -> dict:
    snapshot = _crawler_snapshot.get()
    if snapshot is not None:
        # 只有 Elsevier 抓取器需要解密该密钥；普通抓取和图片任务不受坏密文影响。
        if include_secret and "elsevier_key" not in snapshot:
            if os.getenv("DATABASE_URL"):
                snapshot["elsevier_key"] = OperationalSettingsService().effective("crawler")["elsevier_key"]
            else:
                snapshot["elsevier_key"] = os.getenv("Elsevier_KEY") or None
        result = dict(snapshot)
        if not include_secret:
            result.pop("elsevier_key", None)
        return result
    # 离线解析工具允许只有环境变量；生产统一入口始终配置 DATABASE_URL。
    if not os.getenv("DATABASE_URL"):
        result = environment_values("crawler")
        if include_secret:
            result["elsevier_key"] = os.getenv("Elsevier_KEY") or None
        return result
    return OperationalSettingsService().effective("crawler", include_secret=include_secret)


@contextmanager
def use_crawler_snapshot(config: dict):
    token = _crawler_snapshot.set(dict(config))
    try:
        yield
    finally:
        _crawler_snapshot.reset(token)
