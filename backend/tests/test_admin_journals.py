from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from pydantic import ValidationError
from sqlalchemy import text

from app.schemas.admin_journals import JournalValues
from services.admin_journals import AdminJournalService
from services.admin_service import AdminService
from tests.admin_support import AdminDatabaseTestCase


class AdminJournalWriteTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.service = AdminJournalService()
        self.actor = {"id": 1, "username": "admin"}

    def values(self, name="New Journal"):
        return JournalValues(name=name, publisher="Springer Nature", rss_url="https://example.invalid/feed",
                             impact_factor=4.2, impact_factor_5year=5.1, sci=1, cas_upper="一区").model_dump()

    def version(self, journal_id):
        value = AdminService().get_journal(journal_id)["updated_at"]
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        return value

    def test_create_update_delete_and_audit(self):
        journal_id = self.service.create(self.actor, self.values())
        journal = AdminService().get_journal(journal_id)
        self.assertFalse(journal["crawler_enabled"])
        self.assertEqual(journal["impact_factor_5year"], 5.1)
        self.assertEqual(journal["cas_upper"], "一区")
        values = self.values("Renamed Journal")
        values["rss_url"] = None
        values["impact_factor"] = 9.2
        self.service.update(self.actor, journal_id, values, self.version(journal_id))
        self.assertEqual(AdminService().get_journal(journal_id)["name"], "Renamed Journal")
        self.assertIsNone(AdminService().get_journal(journal_id)["rss_url"])
        self.service.delete(self.actor, journal_id, "Renamed Journal", self.version(journal_id))
        self.assertIsNone(AdminService().get_journal(journal_id))
        with self.connection() as conn:
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM admin_audit_log")).scalar_one(), 3)

    def test_duplicate_and_stale_update_do_not_change_data(self):
        with self.assertRaises(ValueError):
            self.service.create(self.actor, self.values("Nature"))
        with self.assertRaises(ValueError):
            self.service.update(self.actor, 1, self.values("Changed"), self.version(1) - timedelta(days=1))
        self.assertEqual(AdminService().get_journal(1)["name"], "Nature")

    def test_delete_rejects_all_reference_types_and_wrong_confirmation(self):
        with self.assertRaisesRegex(ValueError, "关联"):
            self.service.delete(self.actor, 1, "Nature", self.version(1))
        with self.connection() as conn:
            conn.execute(text("INSERT INTO non_article_entries (id, journal_id) VALUES (1, 3)"))
        with self.assertRaisesRegex(ValueError, "关联"):
            self.service.delete(self.actor, 3, "100%_Test", self.version(3))
        journal_id = self.service.create(self.actor, self.values())
        with self.assertRaisesRegex(ValueError, "完整"):
            self.service.delete(self.actor, journal_id, "wrong", self.version(journal_id))

    def test_write_failure_rolls_back_and_releases_work_lock(self):
        import scheduler
        with patch("db.admin_journals.add_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                self.service.create(self.actor, self.values())
        self.assertFalse(scheduler._scheduler_work_lock.locked())
        with self.connection() as conn:
            self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM journals WHERE name = 'New Journal'")).scalar_one(), 0)

    def test_running_scheduler_blocks_metadata_changes(self):
        import scheduler
        scheduler._scheduler_work_lock.acquire()
        try:
            with self.assertRaisesRegex(ValueError, "任务"):
                self.service.create(self.actor, self.values())
        finally:
            scheduler._scheduler_work_lock.release()

    def test_url_number_and_extra_field_validation(self):
        for values in ({"rss_url": "javascript:alert(1)"}, {"official_url": "http://user:secret@example.com"},
                       {"rss_url": "https://["}, {"impact_factor": -1}, {"impact_factor": float("nan")},
                       {"name": "  "}, {"unknown_column": "x"}):
            with self.subTest(values=values):
                with self.assertRaises(ValidationError):
                    JournalValues.model_validate({"name": "Journal", **values})
