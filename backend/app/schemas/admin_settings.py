"""LLM 参数白名单。密钥只允许写入，任何读响应都不返回密钥。"""

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt, field_validator

from app.schemas.admin_journals import JournalValues


class LLMSettingsWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    expected_revision: StrictInt = Field(ge=0)
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    enabled: bool = True
    http_timeout_secs: float = Field(default=120, ge=1, le=600)
    submission_limit: StrictInt = Field(default=-1, ge=-1, le=10000)
    temperature: float = Field(default=0.25, ge=0, le=2)
    top_p: float = Field(default=0.7, gt=0, le=1)
    api_key: SecretStr | None = Field(default=None, max_length=4096)
    clear_api_key: bool = False

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value):
        from urllib.parse import urlsplit
        value = JournalValues.valid_url(value)
        parsed = urlsplit(value)
        if parsed.query or parsed.fragment:
            raise ValueError("API 基址不能包含查询参数或片段")
        return value.rstrip("/")

    @field_validator("api_key", mode="before")
    @classmethod
    def blank_key_is_unchanged(cls, value):
        if value == "":
            return None
        return value

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value):
        if value is not None:
            key = value.get_secret_value()
            if not key or not key.isascii() or any(char.isspace() for char in key):
                raise ValueError("API 密钥必须为无空白的 ASCII 字符串")
        return value


class SettingsReset(BaseModel):
    expected_revision: StrictInt = Field(ge=0)
