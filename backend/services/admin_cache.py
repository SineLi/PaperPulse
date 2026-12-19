"""缓存数据库统计与本地文件检查分开，避免以数据库标记替代文件检查。"""

import shutil
import stat

from db.admin_cache import AdminCacheRepository
from services.image_service import ImageService


CACHE_STATES = ("all", "cached", "pending", "failed", "unknown", "no_source", "retry_due")


class AdminCacheService:
    def __init__(self, image_service: ImageService | None = None):
        self.repository = AdminCacheRepository()
        if image_service is None:
            image_service = ImageService()
        self.images = image_service

    def summary(self) -> dict:
        result = self.repository.summary()
        result["disk_free_bytes"] = None
        try:
            result["disk_free_bytes"] = shutil.disk_usage(self.images.get_cache_directory()).free
        except OSError:
            # 目录不可读时仍返回数据库统计，页面明确显示磁盘信息未知。
            pass
        return result

    def list_images(self, q: str = "", state: str = "all", limit: int = 50, offset: int = 0) -> dict:
        if state not in CACHE_STATES:
            raise ValueError("Unknown cache state")
        if limit < 1 or limit > 100 or offset < 0:
            raise ValueError("Invalid pagination")
        result = self.repository.list_images(q.strip(), state, limit, offset)
        # 只检查当前页，最多 100 个文件；不在每次刷新时遍历整个缓存目录。
        result["page_file_bytes"] = 0
        result["page_missing_cached"] = 0
        for item in result["items"]:
            self.inspect_file(item)
            if item["file_size_bytes"] is not None:
                result["page_file_bytes"] += item["file_size_bytes"]
            if item["cache_state"] == "cached" and item["file_state"] == "missing":
                result["page_missing_cached"] += 1
        return result

    def inspect_file(self, item: dict) -> None:
        item["file_state"] = "missing"
        item["file_size_bytes"] = None
        item["cached_url"] = None
        try:
            root = self.images.get_cache_directory().resolve()
            path = self.images.get_image_path(item["id"]).resolve()
            if not path.is_relative_to(root):
                item["file_state"] = "unreadable"
                return
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                item["file_state"] = "unreadable"
                return
            item["file_size_bytes"] = info.st_size
            if info.st_size == 0:
                item["file_state"] = "empty"
                return
            # 能读取元数据不代表服务账号能读文件内容，只读一个字节核对权限。
            with path.open("rb") as image:
                first_byte = image.read(1)
            if not first_byte:
                item["file_state"] = "empty"
                item["file_size_bytes"] = 0
                return
            item["file_state"] = "present"
            item["cached_url"] = self.images.build_public_url(item["id"])
        except FileNotFoundError:
            pass
        except (OSError, RuntimeError):
            item["file_state"] = "unreadable"
