"""期刊资料写入合约：PUT 是完整表单保存，空白可选字段清为 NULL。"""

from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class JournalValues(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=300)
    abbreviation: str | None = Field(default=None, max_length=300)
    publisher: str | None = Field(default=None, max_length=200)
    official_url: str | None = Field(default=None, max_length=2048)
    rss_url: str | None = Field(default=None, max_length=2048)
    issn: str | None = Field(default=None, max_length=32)
    eissn: str | None = Field(default=None, max_length=32)
    impact_factor: float | None = Field(default=None, ge=0, le=1000)
    impact_factor_5year: float | None = Field(default=None, ge=0, le=1000)
    # 兼容现有目录和客户端：该历史字段保存 JCR Q1–Q4，0 表示未标记。
    sci: int = Field(default=0, ge=0, le=4)
    cas_upper: str | None = Field(default=None, max_length=200)
    cas_basic: str | None = Field(default=None, max_length=200)

    @field_validator("official_url", "rss_url", "abbreviation", "publisher", "issn", "eissn", "cas_upper", "cas_basic", mode="before")
    @classmethod
    def empty_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("official_url", "rss_url")
    @classmethod
    def valid_url(cls, value):
        if value is None:
            return None
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("地址必须为完整的 HTTP(S) URL")
        if parsed.username or parsed.password or any(char.isspace() for char in value):
            raise ValueError("地址不能包含登录凭据或空白字符")
        _ = parsed.port  # 同时检查非法端口。
        return value


class JournalUpdate(JournalValues):
    expected_updated_at: datetime


class JournalDelete(BaseModel):
    name_confirmation: str = Field(min_length=1, max_length=300)
    expected_updated_at: datetime
