"""业务侧运行配置读失败时，保留最近一次成功读取的覆盖值。"""

import json
import logging
import os
import threading

from sqlalchemy.exc import SQLAlchemyError

from db.database import use_management_pool

logger = logging.getLogger(__name__)
_snapshots = {}
_lock = threading.Lock()


def remember_business_overrides(name: str, revision: int, values: dict):
    with _lock:
        previous = _snapshots.get(name)
        if previous is None or revision >= previous["revision"]:
            _snapshots[name] = {"revision": revision, "values": values}


def business_overrides(repository, name: str, require_known_destination: bool = False) -> dict:
    try:
        # 面板配置表的查询用短超时连接；拥堵时业务池仍可访问文章和用户表。
        with use_management_pool():
            record = repository.read(name)
        if not isinstance(record["values"], dict):
            raise ValueError("Expected a settings object")
    except (SQLAlchemyError, ValueError) as exc:
        # 只缓存原始覆盖值（密钥仍是密文）。服务目的地未知时避免向旧环境地址发送数据。
        with _lock:
            previous = _snapshots.get(name)
        logger.warning("event=runtime_settings_read_failed group=%s cached=%s error_type=%s",
                       name, previous is not None, type(exc).__name__)
        if previous is not None:
            return previous["values"]
        if require_known_destination and os.getenv("ADMIN_CONFIG_FALLBACK_TO_ENV") != "1":
            raise RuntimeError("运行配置暂不可用，无法确认外部服务地址") from None
        return {}

    remember_business_overrides(name, record["revision"], record["values"])
    return record["values"]
