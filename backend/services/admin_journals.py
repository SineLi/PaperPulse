"""期刊资料管理：任务执行期间拒绝改动，写入后沿用目录版本触发器同步客户端。"""

from sqlalchemy.exc import IntegrityError

from db.admin_journals import AdminJournalRepository
from services.admin_work import exclusive_admin_work


class AdminJournalService:
    def __init__(self):
        self.repository = AdminJournalRepository()

    def create(self, actor: dict, values: dict) -> int:
        try:
            with exclusive_admin_work():
                return self.repository.create(actor, values)
        except IntegrityError as exc:
            raise ValueError("期刊名称已存在或资料不符合数据库约束") from exc

    def update(self, actor: dict, journal_id: int, values: dict, expected) -> None:
        try:
            with exclusive_admin_work():
                self.repository.update(actor, journal_id, values, expected)
        except IntegrityError as exc:
            raise ValueError("期刊名称已存在或资料不符合数据库约束") from exc

    def delete(self, actor: dict, journal_id: int, name: str, expected) -> None:
        try:
            with exclusive_admin_work():
                self.repository.delete(actor, journal_id, name, expected)
        except IntegrityError as exc:
            # 外部事务可能同时建立引用，最终仍以数据库外键检查为准。
            raise ValueError("期刊仍被其他数据引用，无法删除") from exc
