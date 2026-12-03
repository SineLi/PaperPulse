"""CSV 预览暂存于现有 Redis，确认后由一个数据库事务批量写入。"""

import hmac
import json
import logging
import secrets
from threading import Lock

from sqlalchemy.exc import DBAPIError, IntegrityError

from db.admin_journals import AdminJournalRepository
from services.admin_work import exclusive_admin_work
from services.journal_csv import PREVIEW_LIMIT, build_import_plan, parse_csv
from utils.redis_client import get_client

logger = logging.getLogger(__name__)
PREVIEW_TTL = 15 * 60
import_lock = Lock()


def preview_key(user_id: int) -> str:
    # 每个管理员只保留一份待确认预览，新上传自动使旧预览失效。
    return "admin_journal_import:" + str(user_id)


class AdminJournalImportService:
    def __init__(self):
        self.repository = AdminJournalRepository()

    def preview(self, actor: dict, content: bytes) -> dict:
        # 只与其他导入操作互斥，预览不阻挡调度。较早的确认也不会误删新令牌。
        with import_lock:
            rows, errors, error_count = parse_csv(content)
            return self.prepare_preview(actor, rows, errors, error_count)

    def prepare_preview(self, actor: dict, rows: list, errors: list, error_count: int) -> dict:
        get_client().delete_value_or_raise(preview_key(actor["id"]))
        plan = build_import_plan(rows, self.repository.read_import_journals(), errors, error_count)
        result = dict(plan["counts"])
        result.update(total=plan["total"], errors=plan["errors"], error_count=plan["error_count"],
                      items=[], preview_limit=PREVIEW_LIMIT, token=None, expires_in=PREVIEW_TTL)
        for entry in plan["entries"][:PREVIEW_LIMIT]:
            result["items"].append({field: entry[field] for field in ("line", "id", "name", "action", "changes")})
        if plan["error_count"]:
            return result
        token = secrets.token_urlsafe(32)
        value = json.dumps({"token": token, "plan": plan}, ensure_ascii=False)
        if not get_client().set_value_or_raise(preview_key(actor["id"]), value, ex=PREVIEW_TTL):
            raise RuntimeError("无法暂存 CSV 预览，请稍后重试")
        result["token"] = token
        return result

    def confirm(self, actor: dict, token: str) -> dict:
        with import_lock, exclusive_admin_work():
            value = get_client().get_value_or_raise(preview_key(actor["id"]))
            if value is None:
                raise ValueError("预览已过期，请重新上传 CSV")
            pending = json.loads(value)
            if not hmac.compare_digest(pending["token"].encode(), token.encode()):
                raise ValueError("预览已失效，请重新上传 CSV")
            try:
                result = self.repository.apply_import(actor, pending["plan"])
            except IntegrityError as exc:
                raise ValueError("导入遇到 ID、名称或数据库约束冲突，未保存任何期刊，请重新预览") from exc
            except DBAPIError as exc:
                if getattr(exc.orig, "sqlstate", None) == "55P03":
                    raise ValueError("期刊正在被其他操作修改，请稍后重试确认") from None
                raise
            # 已经提交成功时，Redis 清理失败不能把成功结果伪报为失败。
            # 原预览有数据版本检查，重复确认不能覆盖导入后的数据。
            try:
                get_client().delete_value_or_raise(preview_key(actor["id"]))
            except RuntimeError:
                logger.warning("event=journal_import_preview_cleanup_failed")
        return result
