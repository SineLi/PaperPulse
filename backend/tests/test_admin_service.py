from sqlalchemy import text

from services.admin_service import AdminService
from tests.admin_support import AdminDatabaseTestCase


class AdminServiceTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.service = AdminService()

    def test_overview_covers_all_records_and_separates_summary_states(self):
        result = self.service.get_overview()
        self.assertEqual(result["journals"], {
            "total": 3, "crawler_enabled": 1, "crawler_disabled": 2,
        })
        self.assertEqual(result["articles"], {
            "total": 4, "summary_ready": 1, "summary_pending": 2,
            "summary_submitted": 1,
        })
        self.assertEqual(result["users"], {"total": 4, "banned": 1, "admins": 1})

    def test_empty_database_statistics_are_zero(self):
        with self.connection() as conn:
            conn.execute(text("DELETE FROM articles"))
            conn.execute(text("DELETE FROM journals"))
            conn.execute(text("DELETE FROM users"))
        result = self.service.get_overview()
        for group in result.values():
            for value in group.values():
                self.assertEqual(value, 0)

    def test_journal_pagination_retains_total_and_deterministic_order(self):
        page = self.service.list_journals(limit=1, offset=1)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["items"][0]["id"], 2)
        self.assertEqual(page["limit"], 1)
        self.assertEqual(page["offset"], 1)
        self.assertEqual(self.service.list_journals(offset=100)["items"], [])

    def test_combined_journal_filters_and_domain_search(self):
        result = self.service.list_journals(
            q=" NATURE.COM ", publisher="Springer Nature", crawler_enabled=True,
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["name"], "Nature")
        disabled = self.service.list_journals(crawler_enabled=False)
        self.assertEqual(disabled["total"], 2)
        self.assertEqual(self.service.list_journals(q="Nature", publisher="AAAS")["total"], 0)

    def test_search_escapes_sql_wildcards_and_binds_user_input(self):
        # % 和 _ 只能匹配字面字符，不能扩展成任意期刊。
        result = self.service.list_journals(q="%_")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["id"], 3)
        self.assertEqual(self.service.list_journals(q="' OR 1=1 --")["total"], 0)
        self.assertEqual(self.service.list_journals(publisher="' OR 1=1 --")["total"], 0)
        self.assertEqual(self.service.list_journals(q="\\")["total"], 0)

    def test_journal_detail_aggregates_without_multiplying_joined_rows(self):
        detail = self.service.get_journal(1)
        self.assertEqual(detail["article_count"], 2)
        self.assertEqual(detail["subscription_count"], 2)
        self.assertEqual(str(detail["latest_article_date"]), "2026-10-02")
        self.assertEqual(detail["impact_factor"], 10.5)
        self.assertEqual(self.service.get_journal(3)["article_count"], 0)
        self.assertIsNone(self.service.get_journal(999))

    def test_publishers_include_missing_publisher_and_disabled_journals(self):
        result = self.service.list_publishers()
        self.assertEqual(result, [
            {"publisher": "AAAS", "journal_count": 1, "enabled_count": 0},
            {"publisher": "Springer Nature", "journal_count": 1, "enabled_count": 1},
            {"publisher": None, "journal_count": 1, "enabled_count": 0},
        ])

    def test_article_filters_pagination_and_unlinked_records(self):
        page = self.service.list_articles(limit=2)
        self.assertEqual(page["total"], 4)
        self.assertEqual([item["id"] for item in page["items"]], [13, 12])
        self.assertIsNone(page["items"][0]["journal_name"])
        ready = self.service.list_articles(q="10.1/ready", journal_id=1, summary_state="ready")
        self.assertEqual(ready["total"], 1)
        self.assertEqual(ready["items"][0]["id"], 10)
        self.assertEqual(self.service.list_articles(summary_state="pending")["total"], 2)
        self.assertEqual(self.service.list_articles(summary_state="submitted")["total"], 1)
        self.assertEqual(self.service.list_articles(q="%")["total"], 0)
        self.assertEqual(self.service.list_articles(q="' OR 1=1 --")["total"], 0)
        self.assertEqual(self.service.list_articles(journal_id=999)["total"], 0)

    def test_article_detail_exposes_long_content_only_on_detail_endpoint(self):
        detail = self.service.get_article(10)
        self.assertEqual(detail["llm_summary"], "中文摘要")
        self.assertEqual(detail["summary_state"], "ready")
        self.assertNotIn("llm_summary", self.service.list_articles()["items"][0])
        self.assertIsNone(self.service.get_article(999))

    def test_service_checks_pagination_for_future_direct_template_calls(self):
        for method in (self.service.list_journals, self.service.list_articles):
            for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
                with self.subTest(method=method.__name__, params=params):
                    with self.assertRaises(ValueError):
                        method(**params)
        with self.assertRaises(ValueError):
            self.service.list_articles(summary_state="unknown")
