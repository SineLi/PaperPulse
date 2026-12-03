"""只向指定的本机独立测试库添加预览数据，绝不能用作生产管理员初始化。"""

import os
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.auth import hash_password
from services.image_service import ImageService
from PIL import Image


def seed_management_preview(conn, journal_id):
    """补充可丢弃的用户和缓存样例，只由经过本机测试库校验的 main 调用。"""
    password = hash_password("Preview-User-2026")
    for name, role in (("preview_normal", 1), ("preview_vip", 2), ("preview_banned", 0)):
        conn.execute(text("""
            INSERT INTO users (username, email, password_hash, role)
            VALUES (:name, :email, :password, :role) ON CONFLICT (username) DO NOTHING
        """), {"name": name, "email": name + "@example.invalid", "password": password, "role": role})

    samples = [
        ("cached", "缓存样例：本地文件存在", 0, None),
        ("pending", "缓存样例：等待回填", 0, None),
        ("failed", "缓存样例：失败且已到重试时间", 3, "2000-01-01"),
        ("failed-cooldown", "缓存样例：失败冷却中", 1, "2099-01-01"),
    ]
    for key, title, attempts, retry_at in samples:
        status = "failed"
        if key in ("cached", "pending"):
            status = key
        link = "https://example.invalid/cache-preview-" + key
        conn.execute(text("""
            INSERT INTO articles (title, link, journal_id, graphical_abstract,
                ga_cache_status, ga_cache_attempts, ga_cache_next_retry_at)
            VALUES (:title, :link, :journal_id, 'https://example.invalid/image.webp', :status, :attempts, :retry_at)
            ON CONFLICT (link) DO NOTHING
        """), {"title": title, "link": link, "journal_id": journal_id,
                 "status": status, "attempts": attempts, "retry_at": retry_at})
    article_id = conn.execute(text("SELECT id FROM articles WHERE link = 'https://example.invalid/cache-preview-cached'")).scalar_one()
    path = ImageService().get_image_path(article_id, ensure_parent=True)
    if not path.exists():
        # 本地生成的小测试图，不下载外部图片，不覆盖已有文件。
        Image.new("RGB", (16, 16), (39, 95, 180)).save(path, format="WEBP")


def main():
    url = os.environ.get("ADMIN_PREVIEW_DATABASE_URL", "")
    if not url:
        raise RuntimeError("Set ADMIN_PREVIEW_DATABASE_URL to the isolated preview database")
    parsed = make_url(url)
    # 固定本轮创建的本机测试库和端口；不能靠一个开关把脚本指向任意数据库。
    if parsed.host != "127.0.0.1" or parsed.port != 55432 or parsed.database != "paperpulse_admin_test":
        raise RuntimeError("This script only supports the isolated local admin preview database")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO users (username, email, password_hash, role)
                VALUES ('admin_preview', 'admin-preview@example.invalid', :password, 3)
                ON CONFLICT (username) DO NOTHING
            """), {"password": hash_password("Preview-PaperPulse-2026")})
            publications = [
                ("Nature", "Springer Nature", True), ("Science", "AAAS", True),
                ("Cell", "Cell Press", True), ("Nature Materials", "Springer Nature", True),
                ("JACS", "American Chemical Society", False), ("Advanced Materials", "Wiley", True),
                ("Chemical Science", "Royal Society of Chemistry", False),
                ("Nature Chemistry", "Springer Nature", True),
            ]
            for name, publisher, enabled in publications:
                conn.execute(text("""
                    INSERT INTO journals (name, publisher, rss_url, crawler_enabled)
                    VALUES (:name, :publisher, :rss, :enabled) ON CONFLICT (name) DO NOTHING
                """), {"name": name, "publisher": publisher, "enabled": enabled,
                         "rss": "https://example.invalid/" + name.replace(" ", "-").lower() + ".rss"})
            journal_id = conn.execute(text("SELECT id FROM journals WHERE name = 'Nature'")).scalar_one()
            conn.execute(text("""
                INSERT INTO articles (title, link, doi, date, journal_id, abstract, llm_summary)
                VALUES (:title, 'https://example.invalid/paper-preview', 'preview/paper-1',
                    '2026-10-23', :journal_id, :abstract, :summary)
                ON CONFLICT (link) DO NOTHING
            """), {"title": "管理面板预览文章：检查原始摘要与中文总结", "journal_id": journal_id,
                     "abstract": "This is isolated preview data, not a real research article.",
                     "summary": "这是一条用于验证管理查询和页面渲染的测试文章，不是真实研究内容。"})
            seed_management_preview(conn, journal_id)
            seed_task_preview(conn)
    finally:
        engine.dispose()
    print("Isolated preview seeded. Login: admin_preview / Preview-PaperPulse-2026")
    print("Journal sources use example.invalid and are not real journal feeds.")


def seed_task_preview(conn):
    """只在上方已校验的独立测试库显示样例计数，明确标记为示例。"""
    samples = [
        ("article_fetch", "partial", {"journals": 6, "articles_added": 3, "articles_queued": 5,
                                     "articles_blocked": 1, "journals_blocked": 1, "articles_failed": 1}),
        ("image_cache", "partial", {"images_candidates": 5, "images_queued": 3, "images_ready": 2,
                                    "images_added": 1, "images_failed": 1, "cancelled": 1, "images_no_source": 1}),
        ("llm_submission", "finished", {"submitted": 3, "batches_submitted": 1,
                                       "batches": [{"batch_id": "preview-batch", "status": "submitted"}]}),
        ("llm_update", "finished", {"batches_checked": 1, "summaries_updated": 1,
                                   "batches": [{"batch_id": "preview-batch", "status": "completed"}]}),
    ]
    for kind, state, metrics in samples:
        conn.execute(text("""INSERT INTO admin_job_runs (id, kind, source, state, metrics_json, message, finished_at)
            VALUES (:id, :kind, 'preview', :state, :metrics, '界面示例，未执行真实采集或 LLM 请求', CURRENT_TIMESTAMP)
            ON CONFLICT (id) DO UPDATE SET metrics_json = EXCLUDED.metrics_json
            WHERE admin_job_runs.source = 'preview'"""), {"id": "preview-" + kind, "kind": kind,
            "state": state, "metrics": json.dumps(metrics, ensure_ascii=False)})


if __name__ == "__main__":
    main()
