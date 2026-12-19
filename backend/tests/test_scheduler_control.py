"""暂停不会杀任务，持久状态与工作锁共同保护后续步骤。"""
import os
import threading
from unittest.mock import Mock, patch
from sqlalchemy.exc import OperationalError

import scheduler
from services.admin_work import exclusive_admin_work
from services.scheduler_control import SchedulerControlService, pause_requested, restore_scheduler_control
from services.operational_settings import OperationalSettingsService
from app.schemas.operational_settings import CrawlerSettingsWrite
from tests.admin_support import AdminDatabaseTestCase


class SchedulerControlTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"DATABASE_URL": "patched-test-database"})
        env.start()
        self.addCleanup(env.stop)
        self.actor = {"id": 1, "username": "admin"}
        self.control = SchedulerControlService()

    def test_pause_drain_resume_and_manual_fetch_gate(self):
        self.assertTrue(scheduler.reserve_manual_fetch())
        try:
            result = self.control.change(self.actor, True, 0)
            self.assertEqual(result["state"], "pausing")
            self.assertTrue(scheduler._scheduler_work_lock.locked())
        finally:
            scheduler.release_manual_fetch()
        self.assertEqual(self.control.status()["state"], "paused")
        self.assertTrue(pause_requested())
        self.assertFalse(scheduler.reserve_manual_fetch())
        with exclusive_admin_work():
            self.assertTrue(scheduler._scheduler_work_lock.locked())
        self.assertEqual(self.control.change(self.actor, False, 1)["state"], "idle")
        self.assertTrue(scheduler.reserve_manual_fetch())
        scheduler.release_manual_fetch()

    def test_pause_between_steps_skips_fetch_and_new_llm_submission(self):
        entered = threading.Event()
        release = threading.Event()
        errors = []
        def update(**kwargs):
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test release missing")
        worker_service = Mock()
        worker_service.run_update_cycle.side_effect = update
        def work():
            try:
                scheduler.cycle_job()
            except Exception as exc:
                errors.append(exc)
        with patch.object(scheduler, "LLMService", return_value=worker_service), patch.object(scheduler, "run_enabled_fetchers") as fetch:
            thread = threading.Thread(target=work)
            thread.start()
            try:
                self.assertTrue(entered.wait(timeout=2))
                self.control.change(self.actor, True, 0)
            finally:
                release.set()
                thread.join(timeout=5)
            fetch.assert_not_called()
            worker_service.run_submission_cycle.assert_not_called()
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.control.status()["state"], "paused")

    def test_queued_cycle_rechecks_pause_after_waiting_for_images(self):
        scheduler._scheduler_work_lock.acquire()
        with patch.object(scheduler, "_run_cycle_job") as run:
            thread = threading.Thread(target=scheduler.cycle_job)
            thread.start()
            try:
                self.assertTrue(scheduler._cycle_requested.wait(timeout=2))
                self.control.change(self.actor, True, 0)
            finally:
                scheduler._scheduler_work_lock.release()
                thread.join(timeout=5)
            run.assert_not_called()
        self.assertFalse(thread.is_alive())
        self.assertFalse(scheduler._cycle_requested.is_set())

    def test_paused_state_blocks_automatic_jobs_and_survives_service_recreation(self):
        self.control.change(self.actor, True, 0)
        with patch.object(scheduler, "_run_cycle_job") as run, patch.object(scheduler, "ArticleService") as images:
            scheduler.cycle_job()
            scheduler.image_cache_backfill_job()
        run.assert_not_called()
        images.assert_not_called()
        self.assertTrue(SchedulerControlService().status()["paused"])

    def test_control_table_failure_does_not_stop_cycle_or_discard_in_memory_pause(self):
        unavailable = OperationalError("SELECT", {}, OSError("unavailable"))
        read = "db.scheduler_control.SchedulerControlRepository.read"
        with patch(read, side_effect=unavailable):
            with self.assertLogs("services.scheduler_control", level="WARNING"):
                restore_scheduler_control()
            with patch.object(scheduler, "_run_cycle_job") as cycle:
                scheduler.cycle_job()
                cycle.assert_called_once()
            with self.assertRaises(OperationalError):
                self.control.status()
        self.control.change(self.actor, True, 0)
        with patch(read, side_effect=unavailable):
            self.assertFalse(scheduler.may_start_step())
        with patch("services.scheduler_control._paused", False):
            with patch("services.scheduler_control._retry_at", 0):
                # 启动时控制表不可读，之后无需打开页面，定时任务会自行恢复持久暂停。
                self.assertFalse(scheduler.may_start_step())
                self.assertTrue(pause_requested())

    def test_stale_revision_and_audit_failure_leave_state_unchanged(self):
        self.control.change(self.actor, True, 0)
        with self.assertRaises(ValueError):
            self.control.change(self.actor, False, 0)
        with patch("db.scheduler_control.add_audit", side_effect=RuntimeError("rollback")):
            with self.assertRaises(RuntimeError):
                self.control.change(self.actor, False, 1)
        result = self.control.status()
        self.assertTrue(result["paused"])
        self.assertEqual(result["revision"], 1)

    def test_crawler_changes_require_pause_and_idle_when_scheduler_is_enabled(self):
        service = OperationalSettingsService()
        runtime = {"enabled": True, "work_active": False, "cycle_waiting": False, "next_run_at": None}
        with patch.object(scheduler, "runtime_status", return_value=runtime):
            with self.assertRaisesRegex(ValueError, "暂停"):
                service.save("crawler", self.actor, CrawlerSettingsWrite(expected_revision=0))
            self.control.change(self.actor, True, 0)
            scheduler._scheduler_work_lock.acquire()
            try:
                with self.assertRaisesRegex(ValueError, "收尾"):
                    service.save("crawler", self.actor, CrawlerSettingsWrite(expected_revision=0))
            finally:
                scheduler._scheduler_work_lock.release()
            service.save("crawler", self.actor, CrawlerSettingsWrite(expected_revision=0, article_workers=4))
            self.assertEqual(service.public_view("crawler")["article_workers"], 4)

    def test_runtime_shows_disabled_and_next_run_time_without_starting_scheduler(self):
        with patch.object(scheduler, "_scheduler_instance", None):
            self.control.change(self.actor, True, 0)
            result = self.control.change(self.actor, False, 1)
            self.assertFalse(result["enabled"])
            self.assertIsNone(result["next_run_at"])
