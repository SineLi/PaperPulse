from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import text

from services.admin_cache import AdminCacheService
from services.image_service import ImageService
from tests.admin_support import AdminDatabaseTestCase


class AdminCacheTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        images = ImageService(media_root=Path(self.temp.name))
        self.service = AdminCacheService(images)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET graphical_abstract = 'https://example.invalid/image.png'"))
            conn.execute(text("UPDATE articles SET ga_cache_status = 'cached' WHERE id = 10"))
            conn.execute(text("UPDATE articles SET ga_cache_status = 'pending' WHERE id = 11"))
            conn.execute(text("UPDATE articles SET ga_cache_status = 'failed', ga_cache_attempts = 2, ga_cache_next_retry_at = '2000-01-01' WHERE id = 12"))
            conn.execute(text("UPDATE articles SET ga_cache_status = 'failed', ga_cache_attempts = 1, ga_cache_next_retry_at = '2099-01-01' WHERE id = 13"))

    def test_summary_counts_failure_cooldown_and_no_source(self):
        summary = self.service.summary()
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["cached"], 1)
        self.assertEqual(summary["pending"], 1)
        self.assertEqual(summary["failed"], 2)
        self.assertEqual(summary["retry_due"], 1)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET graphical_abstract = '  ' WHERE id = 12"))
            conn.execute(text("UPDATE articles SET ga_cache_status = 'future-status' WHERE id = 11"))
        summary = self.service.summary()
        self.assertEqual(summary["no_source"], 1)
        self.assertEqual(summary["unknown"], 1)
        self.assertEqual(summary["retry_due"], 0)

    def test_file_presence_missing_empty_and_page_totals(self):
        path = self.service.images.get_image_path(10, ensure_parent=True)
        path.write_bytes(b"test-file-bytes")
        self.service.images.get_image_path(11, ensure_parent=True).touch()
        items = self.service.list_images()
        by_id = {item["id"]: item for item in items["items"]}
        self.assertEqual(by_id[10]["file_state"], "present")
        self.assertEqual(by_id[10]["file_size_bytes"], 15)
        self.assertIsNotNone(by_id[10]["cached_url"])
        self.assertEqual(by_id[11]["file_state"], "empty")
        self.assertEqual(by_id[12]["file_state"], "missing")
        self.assertEqual(items["page_file_bytes"], 15)
        path.unlink()
        self.assertEqual(self.service.list_images(state="cached")["page_missing_cached"], 1)

    def test_search_filter_and_pagination_are_read_only(self):
        result = self.service.list_images(q=" Submitted ", state="retry_due", limit=1)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["id"], 12)
        self.assertEqual(result["items"][0]["ga_cache_attempts"], 2)
        self.assertEqual(self.service.list_images(q="%")["total"], 0)
        self.assertEqual(self.service.list_images(q="' OR 1=1 --")["total"], 0)
        self.assertEqual(self.service.list_images(limit=1, offset=1)["items"][0]["id"], 12)
        self.assertEqual(self.service.list_images(offset=99)["items"], [])
        self.assertEqual(self.service.summary()["retry_due"], 1)

    def test_unreadable_file_and_disk_do_not_hide_database_info(self):
        with patch("services.admin_cache.shutil.disk_usage", side_effect=OSError("unreadable")):
            self.assertIsNone(self.service.summary()["disk_free_bytes"])
        with patch("pathlib.Path.stat", side_effect=PermissionError("unreadable")):
            self.assertEqual(self.service.list_images()["items"][0]["file_state"], "unreadable")

    def test_invalid_query_inputs_are_rejected(self):
        for args in ({"state": "bad"}, {"limit": 0}, {"limit": 101}, {"offset": -1}):
            with self.assertRaises(ValueError):
                self.service.list_images(**args)

    def test_file_with_read_permission_denied_is_not_reported_present(self):
        path = self.service.images.get_image_path(10, ensure_parent=True)
        path.write_bytes(b"test-image")
        with patch("pathlib.Path.open", side_effect=PermissionError("read denied")):
            result = self.service.list_images(state="cached")
        self.assertEqual(result["items"][0]["file_state"], "unreadable")
        self.assertIsNone(result["items"][0]["cached_url"])
