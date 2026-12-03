import json
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import text

from services.admin_journal_import import AdminJournalImportService, PREVIEW_TTL, preview_key
from services.admin_service import AdminService
from services.journal_csv import MAX_CSV_BYTES, parse_csv
from tests.admin_support import AdminDatabaseTestCase
from tests.test_admin_session import MemoryRedis


class JournalImportTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.service = AdminJournalImportService()
        self.actor = {"id": 1, "username": "admin"}
        self.redis = MemoryRedis()
        patcher = patch("services.admin_journal_import.get_client", return_value=self.redis)
        patcher.start()
        self.addCleanup(patcher.stop)

    def preview(self, value):
        return self.service.preview(self.actor, value.encode("utf-8-sig"))

    def test_partial_update_clear_noop_explicit_and_generated_ids(self):
        preview = self.preview("id,name,if,rss_url\n1,Nature,10.5,https://nature.com/rss\n2,Science Updated,7.2,\n20,New explicit,5,https://example.invalid/rss\n,New automatic,6,\n")
        self.assertEqual((preview["created"], preview["updated"], preview["unchanged"], preview["total"]), (2, 1, 1, 4))
        self.assertEqual(preview["error_count"], 0)
        self.assertEqual(self.redis.expiry[preview_key(1)], PREVIEW_TTL)
        self.assertEqual(AdminService().get_journal(2)["name"], "Science")
        result = self.service.confirm(self.actor, preview["token"])
        self.assertEqual(result["created"], 2)
        journal = AdminService().get_journal(2)
        self.assertEqual(journal["name"], "Science Updated")
        self.assertEqual(journal["publisher"], "AAAS")
        self.assertIsNone(journal["rss_url"])
        self.assertFalse(journal["automatic_enabled"])
        self.assertEqual(AdminService().get_journal(20)["name"], "New explicit")
        self.assertEqual(AdminService().get_journal(21)["name"], "New automatic")
        with self.connection() as conn:
            audit = conn.execute(text("SELECT action, details FROM admin_audit_log")).mappings().one()
        self.assertEqual(audit["action"], "journal_csv_import")
        self.assertNotIn("https://", audit["details"])
        self.assertEqual(json.loads(audit["details"])["updated"], 1)
        self.assertIsNone(self.redis.get_value_or_raise(preview_key(1)))

    def test_name_matching_and_empty_optional_cell_clear_only_supplied_fields(self):
        preview = self.preview("name,impact_factor,cas_upper\nNature,,\n")
        self.assertEqual(preview["updated"], 1)
        self.service.confirm(self.actor, preview["token"])
        journal = AdminService().get_journal(1)
        self.assertIsNone(journal["impact_factor"])
        self.assertEqual(journal["rss_url"], "https://nature.com/rss")
        self.assertEqual(journal["publisher"], "Springer Nature")

    def test_duplicate_targets_names_and_identity_collisions_block_entire_file(self):
        samples = [
            "id,name\n1,Nature\n1,Renamed\n",
            "name\nNature\nNature\n",
            "id,name\n2,Nature\n",
            "id,name\n200,Nature\n",
        ]
        for source in samples:
            with self.subTest(source=source):
                result = self.preview(source)
                self.assertGreater(result["error_count"], 0)
                self.assertIsNone(result["token"])
        self.assertEqual(AdminService().get_journal(1)["name"], "Nature")

    def test_invalid_rows_report_line_numbers_and_do_not_echo_source_credentials(self):
        source = "name,if,rss_url\nValid,3,https://example.invalid/rss\nBad,-1,https://user:private-password@example.invalid/rss\nAnother,NaN,\nWrong,width\n"
        result = self.preview(source)
        self.assertEqual(result["total"], 4)
        self.assertEqual(result["error_count"], 3)
        self.assertEqual([row["line"] for row in result["errors"]], [3, 4, 5])
        self.assertIsNone(result["token"])
        self.assertNotIn("private-password", json.dumps(result))

    def test_stale_snapshot_new_name_conflict_and_expired_token_are_rejected(self):
        result = self.preview("id,name,if\n1,Nature,4\n")
        with self.connection() as conn:
            conn.execute(text("UPDATE journals SET publisher = 'Changed elsewhere' WHERE id = 1"))
        with self.assertRaisesRegex(ValueError, "变化"):
            self.service.confirm(self.actor, result["token"])
        result = self.preview("name\nNew name\n")
        with self.connection() as conn:
            conn.execute(text("INSERT INTO journals (name) VALUES ('New name')"))
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.service.confirm(self.actor, result["token"])
        self.redis.values.clear()
        with self.assertRaisesRegex(ValueError, "过期"):
            self.service.confirm(self.actor, result["token"])

    def test_tokens_are_bound_to_actor_and_new_preview_invalidates_old_one(self):
        first = self.preview("name\nFirst upload\n")
        second = self.preview("name\nSecond upload\n")
        with self.assertRaises(ValueError):
            self.service.confirm(self.actor, first["token"])
        with self.assertRaises(ValueError):
            self.service.confirm({"id": 2, "username": "other-admin"}, second["token"])
        self.service.confirm(self.actor, second["token"])
        with self.assertRaises(ValueError):
            self.service.confirm(self.actor, second["token"])

    def test_confirm_does_not_remove_a_concurrent_new_preview(self):
        from concurrent.futures import ThreadPoolExecutor, TimeoutError
        from threading import Event
        first = self.preview("name\nFirst upload\n")
        confirming = Event()
        release = Event()

        def apply_import(actor, plan):
            confirming.set()
            if not release.wait(timeout=3):
                raise TimeoutError("test did not release import")
            return plan["counts"]

        with patch.object(self.service.repository, "apply_import", side_effect=apply_import):
            with ThreadPoolExecutor(max_workers=2) as worker:
                confirm = worker.submit(self.service.confirm, self.actor, first["token"])
                try:
                    self.assertTrue(confirming.wait(timeout=2))
                    pending = worker.submit(self.preview, "name\nSecond upload\n")
                    with self.assertRaises(TimeoutError):
                        pending.result(timeout=0.1)
                finally:
                    release.set()
                self.assertEqual(confirm.result(timeout=2)["created"], 1)
                second = pending.result(timeout=2)
        saved = json.loads(self.redis.get_value_or_raise(preview_key(self.actor["id"])))
        self.assertEqual(saved["token"], second["token"])

    def test_audit_failure_rolls_back_whole_batch_and_retains_preview_for_retry(self):
        preview = self.preview("id,name,if\n1,Nature,4\n20,Must roll back,5\n")
        with patch("db.admin_journals.add_audit", side_effect=RuntimeError("audit failed")):
            with self.assertRaises(RuntimeError):
                self.service.confirm(self.actor, preview["token"])
        self.assertEqual(AdminService().get_journal(1)["impact_factor"], 10.5)
        self.assertIsNone(AdminService().get_journal(20))
        self.assertIsNotNone(self.redis.get_value_or_raise(preview_key(1)))
        self.service.confirm(self.actor, preview["token"])
        self.assertIsNotNone(AdminService().get_journal(20))

    def test_scheduler_busy_and_redis_failure_do_not_write(self):
        import scheduler
        preview = self.preview("name\nNew name\n")
        with patch.object(scheduler, "reserve_admin_work", return_value=False):
            with self.assertRaisesRegex(ValueError, "正在运行"):
                self.service.confirm(self.actor, preview["token"])
        with patch.object(self.redis, "get_value_or_raise", side_effect=RuntimeError("redis down")):
            with self.assertRaises(RuntimeError):
                self.service.confirm(self.actor, preview["token"])
        self.assertEqual(AdminService().list_journals()["total"], 3)

    def test_bom_gb18030_and_parser_limits(self):
        rows, errors, count = parse_csv("name,if\n中文期刊,4\n".encode("gb18030"))
        self.assertEqual(rows[0]["values"]["name"], "中文期刊")
        self.assertEqual(count, 0)
        for content in (b"", b"name\n", b"if\n1\n", b"name,unknown\nA,B\n", b"name,if,impact_factor\nA,1,2\n", b"name\n\x00\n", b'name\n"unterminated', b"x" * (MAX_CSV_BYTES + 1)):
            with self.subTest(content=content[:25]):
                with self.assertRaises(ValueError):
                    parse_csv(content)
        rows, errors, count = parse_csv(("id,name\n" + "9" * 10000 + ",Bad\n").encode())
        self.assertEqual(count, 1)

    def test_error_and_preview_lists_are_bounded(self):
        result = self.preview("name,if\n" + "Bad,-1\n" * 150)
        self.assertEqual(result["error_count"], 150)
        self.assertEqual(len(result["errors"]), 100)
        source = "name\n" + "".join("New " + str(number) + "\n" for number in range(150))
        result = self.preview(source)
        self.assertEqual(result["created"], 150)
        self.assertEqual(len(result["items"]), 100)

    def test_repository_catalog_format_and_all_jcr_quartiles_are_supported(self):
        content = (Path(__file__).resolve().parents[1] / "journals.csv").read_bytes()
        rows, errors, count = parse_csv(content)
        self.assertEqual(count, 0, errors)
        self.assertGreater(len(rows), 30000)
        self.assertEqual({row["values"]["sci"] for row in rows}, {0, 1, 2, 3, 4})

    def test_error_lines_follow_actual_file_lines_after_multiline_cells(self):
        rows, errors, count = parse_csv(b'name,if\n"Multi\nLine",3\nBad,-1\n')
        self.assertEqual(rows[0]["line"], 2)
        self.assertEqual(errors[0]["line"], 4)
