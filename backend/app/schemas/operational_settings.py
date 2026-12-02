"""运行配置白名单；基础设施地址和 JWT 根密钥不属于可编辑项。"""

from typing import Literal
from ipaddress import ip_address

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt, field_validator


class SettingsValues(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class MailValues(SettingsValues):
    server: str = Field(default="", max_length=255)
    port: StrictInt = Field(default=587, ge=1, le=65535)
    username: str = Field(default="", max_length=320)
    source_email: str = Field(default="", max_length=320)
    security: Literal["starttls", "ssl"] = "starttls"
    timeout_secs: float = Field(default=20, ge=1, le=120)

    @field_validator("server")
    @classmethod
    def valid_server(cls, value):
        if value and (not value.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in value) or any(char in value for char in "/\\@?#")):
            raise ValueError("邮件服务器请填写主机名或 IP，端口单独填写")
        if ":" in value:
            try:
                ip_address(value)
            except ValueError as exc:
                raise ValueError("邮件服务器不能包含端口；IPv6 地址无需方括号") from exc
        return value

    @field_validator("username")
    @classmethod
    def no_header_controls(cls, value):
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("用户名不能包含控制字符")
        return value

    @field_validator("source_email")
    @classmethod
    def valid_sender(cls, value):
        if not value:
            return value
        try:
            return validate_email(value, check_deliverability=False).normalized
        except EmailNotValidError as exc:
            raise ValueError("发件人必须为有效邮箱地址") from exc


class MailSettingsWrite(MailValues):
    expected_revision: StrictInt = Field(ge=0)
    password: SecretStr | None = Field(default=None, max_length=4096)
    clear_password: bool = False

    @field_validator("password", mode="before")
    @classmethod
    def blank_keeps_password(cls, value):
        return None if value == "" else value

    @field_validator("password")
    @classmethod
    def valid_password(cls, value):
        if value is not None and any(ord(char) < 32 or ord(char) > 126 for char in value.get_secret_value()):
            raise ValueError("SMTP 密钥不能包含控制字符或非 ASCII 字符")
        return value


class CrawlerValues(SettingsValues):
    user_agent: str = Field(default="", max_length=300)
    rss_timeout_secs: float = Field(default=20, ge=1, le=180)
    goto_timeout_ms: StrictInt = Field(default=60000, ge=1000, le=180000)
    attempts: StrictInt = Field(default=3, ge=1, le=5)
    idle_wait_ms: StrictInt = Field(default=2000, ge=0, le=30000)
    rsc_wait_ms: StrictInt = Field(default=7000, ge=0, le=30000)
    article_workers: StrictInt = Field(default=8, ge=1, le=32)
    article_timeout_secs: float = Field(default=1800, ge=1, le=7200)
    image_workers: StrictInt = Field(default=2, ge=1, le=16)
    image_timeout_secs: float = Field(default=600, ge=1, le=3600)
    browser_pool_size: StrictInt = Field(default=2, ge=1, le=8)
    browser_max_pages: StrictInt = Field(default=4, ge=1, le=16)

    @field_validator("user_agent")
    @classmethod
    def valid_user_agent(cls, value):
        if value and (not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("User-Agent 只能包含可打印 ASCII 字符")
        return value


class CrawlerSettingsWrite(CrawlerValues):
    expected_revision: StrictInt = Field(ge=0)
    elsevier_key: SecretStr | None = Field(default=None, max_length=4096)
    clear_elsevier_key: bool = False

    @field_validator("elsevier_key", mode="before")
    @classmethod
    def blank_keeps_key(cls, value):
        return None if value == "" else value

    @field_validator("elsevier_key")
    @classmethod
    def valid_key(cls, value):
        if value is not None:
            key = value.get_secret_value()
            if not key or not key.isascii() or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in key):
                raise ValueError("Elsevier 密钥必须为无空白的可打印 ASCII 字符串")
        return value
