from unittest.mock import patch

from sqlalchemy import text

from db.admin_operations import AdminOperationsRepository
from services.admin_operations import AdminOperationsService
from services.admin_service import AdminService
from tests.admin_support import AdminDatabaseTestCase


class AdminOperationTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.service = AdminOperationsService()
        self.actor = {"id": 1, "username": "admin"}

    def test_override_survives_automatic_subscription_changes_and_can_be_reset(self):
        self.service.set_crawler_mode(self.actor, [1], "disabled")
        with self.connection() as conn:
            conn.execute(text("UPDATE journals SET crawler_enabled = TRUE WHERE id = 1"))
        journal = AdminService().get_journal(1)
        self.assertFalse(journal["crawler_enabled"])
        self.assertTrue(journal["automatic_enabled"])
        self.assertEqual(journal["crawler_mode"], "disabled")
        self.service.set_crawler_mode(self.actor, [1], "auto")
        self.assertTrue(AdminService().get_journal(1)["crawler_enabled"])
        self.assertEqual(len(self.service.repository.list_audit()), 2)

    def test_missing_journal_cannot_partially_update_batch(self):
        with self.assertRaises(LookupError):
            self.service.set_crawler_mode(self.actor, [1, 999], "disabled")
        self.assertEqual(AdminService().get_journal(1)["crawler_mode"], "auto")
        self.assertEqual(self.service.repository.list_audit(), [])

    def test_audit_failure_rolls_back_journal_change(self):
        with patch("db.admin_operations.add_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                self.service.set_crawler_mode(self.actor, [1], "disabled")
        self.assertEqual(AdminService().get_journal(1)["crawler_mode"], "auto")

    def test_duplicate_ids_are_deduplicated_and_invalid_ids_rejected(self):
        result = self.service.set_crawler_mode(self.actor, [2, 1, 1], "enabled")
        self.assertEqual(result["updated"], 2)
        record = self.service.repository.list_audit()[0]
        self.assertEqual(record["details"]["journal_ids"], [1, 2])
        for ids in ([], [0], [True], [2147483648], list(range(1, 102))):
            with self.subTest(ids=ids):
                with self.assertRaises(ValueError):
                    self.service.set_crawler_mode(self.actor, ids, "auto")

    def test_registry_counts_do_not_claim_fetcher_is_running(self):
        fetchers = self.service.list_fetchers()
        nature = next(item for item in fetchers if item["publisher"] == "Springer Nature")
        self.assertEqual(nature["journal_count"], 1)
        self.assertEqual(nature["fetcher"], "NatureFetcher")
        self.assertNotIn("running", nature)

    def test_invalid_fetch_selection_is_rejected_before_reserving_lock(self):
        with self.assertRaises(LookupError):
            self.service.request_fetch(self.actor, [999])
        with self.assertRaises(ValueError):
            self.service.request_fetch(self.actor, [2])
        self.service.set_crawler_mode(self.actor, [2], "enabled")
        with self.assertRaisesRegex(ValueError, "缺少"):
            self.service.request_fetch(self.actor, [2])
        self.service.set_crawler_mode(self.actor, [3], "enabled")
        with self.assertRaisesRegex(ValueError, "抓取器"):
            self.service.request_fetch(self.actor, [3])

    def test_fetch_status_and_lock_are_released_on_success(self):
        import scheduler
        with patch.object(scheduler, "run_enabled_fetchers") as fetch:
            run_id = self.service.request_fetch(self.actor, [1])
            self.assertTrue(scheduler._scheduler_work_lock.locked())
            with self.assertRaises(ValueError):
                self.service.request_fetch(self.actor, [1])
            self.service.execute_fetch(run_id, [1])
        self.assertFalse(scheduler._scheduler_work_lock.locked())
        fetch.assert_called_once_with(journal_timeout_secs=600, journal_ids=[1])
        self.assertEqual(self.service.repository.list_fetch_runs()[0]["state"], "finished")

    def test_fetch_failure_saves_generic_error_and_releases_lock(self):
        import scheduler
        with patch.object(scheduler, "run_enabled_fetchers", side_effect=RuntimeError("private key")):
            run_id = self.service.request_fetch(self.actor, [1])
            self.service.execute_fetch(run_id, [1])
        run = self.service.repository.list_fetch_runs()[0]
        self.assertEqual(run["state"], "failed")
        self.assertNotIn("private key", run["error"])
        self.assertFalse(scheduler._scheduler_work_lock.locked())

    def test_record_failure_does_not_leave_scheduler_locked(self):
        import scheduler
        with patch.object(self.service.repository, "create_fetch_run", side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):
                self.service.request_fetch(self.actor, [1])
        self.assertFalse(scheduler._scheduler_work_lock.locked())

    def test_restart_recovery_only_changes_unfinished_runs(self):
        repository = AdminOperationsRepository()
        repository.create_fetch_run("a", self.actor, [1])
        repository.create_fetch_run("b", self.actor, [1])
        repository.set_fetch_state("b", "finished")
        repository.recover_interrupted_runs()
        records = repository.list_fetch_runs()
        states = {item["id"]: item["state"] for item in records}
        self.assertEqual(states, {"a": "interrupted", "b": "finished"})
