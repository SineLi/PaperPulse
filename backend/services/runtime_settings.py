"""数据库覆盖值优先，环境变量提供默认值；每轮 LLMService 获取一份固定快照。"""

import base64
import hashlib
import logging
import os
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from db.runtime_settings import RuntimeSettingsRepository
from services.llm_connections import encrypt_connection
from services.settings_snapshot import business_overrides, remember_business_overrides

logger = logging.getLogger(__name__)


def secret_cipher() -> Fernet:
    secret = os.getenv("JWT_SECRET", "")
    if not secret:
        raise RuntimeError("JWT_SECRET 未配置，无法保护配置密钥")
    # 带用途前缀派生独立 Fernet 密钥；JWT_SECRET 必须保留在部署环境中。
    digest = hashlib.sha256(("paperpulse-settings-v1:" + secret).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def llm_environment_defaults(overrides: dict | None = None) -> dict:
    result = {
        "base_url": (os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/"),
        "model": os.getenv("LLM_MODEL") or "qwen-plus",
        "enabled": True,
        "http_timeout_secs": os.getenv("LLM_HTTP_TIMEOUT_SECS", "120"),
        "submission_limit": os.getenv("LLM_SUBMISSION_LIMIT", "-1"),
        "temperature": 0.25, "top_p": 0.7,
    }
    # 先覆盖再解析，旧环境中的无效数值不能阻断面板保存的合法配置。
    for field in result:
        if overrides and field in overrides:
            result[field] = overrides[field]
    for field, convert, default, minimum, maximum in (
        ("http_timeout_secs", float, 120, 1, 600),
        ("submission_limit", int, -1, -1, 10000),
    ):
        try:
            number = convert(result[field])
            if not minimum <= number <= maximum:
                raise ValueError("out of range")
            result[field] = number
        except (ValueError, TypeError, OverflowError):
            # 环境配置错误时使用代码默认值，保持管理入口可用以便修正。
            logger.warning("event=invalid_llm_environment_number field=%s using_default=true", field)
            result[field] = default
    return result


def llm_origin(url: str):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname or parts.scheme not in ("http", "https"):
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return parts.scheme, parts.hostname, port


def llm_environment_key(base_url: str):
    destination = llm_origin(base_url)
    if destination is None or destination != llm_origin(llm_environment_defaults()["base_url"]):
        return None
    return os.getenv("LM_API_KEY") or None


class RuntimeSettingsService:
    def __init__(self):
        self.repository = RuntimeSettingsRepository()

    def connection_for_values(self, values: dict) -> dict:
        result = llm_environment_defaults(values)
        result["api_key"] = llm_environment_key(result["base_url"])
        encrypted = values.get("encrypted_api_key")
        if encrypted:
            try:
                result["api_key"] = secret_cipher().decrypt(encrypted.encode()).decode()
            except (InvalidToken, ValueError):
                raise RuntimeError("无法解密 LLM 密钥，请重新保存密钥或恢复环境配置") from None
        return result

    def effective(self) -> dict:
        return self.connection_for_values(self.repository.read()["values"])

    def for_worker(self) -> dict:
        values = business_overrides(self.repository, "llm", require_known_destination=True)
        return self.connection_for_values(values)

    def legacy_connection(self, values: dict) -> str:
        return encrypt_connection(self.connection_for_values(values))

    def public_view(self) -> dict:
        record = self.repository.read()
        values = record["values"]
        result = llm_environment_defaults(values)
        source = "missing"
        if values.get("encrypted_api_key"):
            source = "database"
        elif llm_environment_key(result["base_url"]):
            source = "environment"
        result.update(revision=record["revision"], source="database" if values else "environment",
                      api_key_source=source, has_api_key=source != "missing")
        return result

    def save(self, actor: dict, body) -> dict:
        old = self.repository.read()["values"]
        values = body.model_dump(exclude={"expected_revision", "api_key", "clear_api_key"})
        encrypted = old.get("encrypted_api_key")
        old_url = llm_environment_defaults(old)["base_url"]
        changed = values["base_url"] != old_url
        if body.api_key is not None:
            if body.clear_api_key:
                raise ValueError("不能同时填写新密钥和清除密钥")
            encrypted = secret_cipher().encrypt(body.api_key.get_secret_value().encode()).decode()
            changed = True
        elif body.clear_api_key:
            changed = changed or bool(encrypted)
            encrypted = None
        elif encrypted and llm_origin(values["base_url"]) != llm_origin(old_url):
            raise ValueError("更换服务地址时，请填写新密钥或明确清除原密钥")
        if encrypted:
            values["encrypted_api_key"] = encrypted
        revision = self.repository.save(actor, values, body.expected_revision, changed, legacy_connection_factory=self.legacy_connection)
        remember_business_overrides("llm", revision, values)
        return self.public_view()


    def reset(self, actor: dict, expected_revision: int) -> dict:
        old = self.repository.read()["values"]
        changed = bool(old.get("encrypted_api_key"))
        changed = changed or old.get("base_url", llm_environment_defaults()["base_url"]) != llm_environment_defaults()["base_url"]
        revision = self.repository.save(actor, {}, expected_revision, changed, reset=True, legacy_connection_factory=self.legacy_connection)
        remember_business_overrides("llm", revision, {})
        return self.public_view()


    def test_connection(self) -> dict:
        from openai import OpenAI
        config = self.effective()
        if not config["api_key"]:
            raise ValueError("尚未配置 API 密钥")
        try:
            with OpenAI(api_key=config["api_key"], base_url=config["base_url"],
                        timeout=min(config["http_timeout_secs"], 20), max_retries=0) as client:
                models = client.models.list()
            return {"ok": True, "model_count": len(models.data), "message": "Models 接口可用；未调用模型，尚不能证明支持 Batch API"}
        except Exception as exc:
            # SDK 错误可能包含请求信息；不把异常原文或密钥返回到页面。
            raise ValueError("API 检查失败，请核对地址、密钥及 Models 接口支持情况") from exc
