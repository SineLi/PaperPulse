import json
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.admin_application import create_admin_app
from app.core.admin_rollout import MODULE_LABELS
from tests.admin_support import AdminDatabaseTestCase
from tests.test_admin_session import MemoryRedis
from services.admin_cache import AdminCacheService
from services.image_service import ImageService
from tempfile import TemporaryDirectory

WEB_PATHS = [
    "/admin", "/admin/journals", "/admin/journals/1", "/admin/articles",
    "/admin/articles/10", "/admin/fetchers", "/admin/runs", "/admin/audit",
    "/admin/users", "/admin/users/2", "/admin/image-cache", "/admin/journals/new",
    "/admin/journals/1/edit", "/admin/settings", "/admin/journals/import",
    "/admin/settings/mail", "/admin/settings/crawler", "/admin/settings/environment", "/admin/llm",
]


class AdminWebTests(AdminDatabaseTestCase):
    def setUp(self):
        super().setUp()
        app = create_admin_app()
        app.state.admin_write_modules = frozenset(MODULE_LABELS)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        redis_patch = patch("services.admin_session.get_client", return_value=MemoryRedis())
        redis_patch.start()
        self.addCleanup(redis_patch.stop)
        login_patch = patch("app.routers.admin_session.user_service.login", return_value={"id": 1})
        login_patch.start()
        self.addCleanup(login_patch.stop)
        import_patch = patch("services.admin_journal_import.get_client", return_value=MemoryRedis())
        import_patch.start()
        self.addCleanup(import_patch.stop)

    def login(self):
        csrf = self.client.get("/admin/session/csrf").json()["csrf_token"]
        response = self.client.post("/admin/session/login", json={
            "username": "admin", "password": "test-password", "csrf_token": csrf,
        })
        self.assertEqual(response.status_code, 200)
        return response.json()["csrf_token"]

    def test_public_management_origin_with_http_upstream(self):
        origin = "https://admin.example.com"
        with patch.dict("os.environ", {"ADMIN_PUBLIC_ORIGIN": origin}):
            app = create_admin_app()

        async def proxy(scope, receive, send):
            # 浏览器使用 HTTPS，面板应用只看见反代发来的 HTTP。
            await app({**scope, "scheme": "http"}, receive, send)

        with TestClient(proxy, base_url=origin) as client:
            page = client.get("/admin/login")
            self.assertIn('href="/admin/static/admin.css"', page.text)
            self.assertIn('src="/admin/static/login.js"', page.text)
            direct = client.get("/admin/login", headers={"Host": "direct.example:8000"}, follow_redirects=False)
            self.assertEqual(direct.status_code, 303)
            self.assertEqual(direct.headers["location"], origin + "/admin/login")
            public = client.get("/admin/login", headers={"Origin": "https://other.example"}, follow_redirects=False)
            self.assertEqual(public.status_code, 200)
            self.assertEqual(client.get("/admin/session/csrf", headers={"Host": "direct.example:8000"}).status_code, 403)
            self.assertEqual(client.get("/admin/session/csrf", headers={"Host": "127.0.0.1:8000"}).status_code, 403)
            self.assertEqual(client.get("/admin/session/csrf", headers={"Host": "admin.example.com/path"}).status_code, 403)
            self.assertEqual(client.get("/admin/session/csrf", headers={"Origin": "http://admin.example.com"}).status_code, 403)
            csrf_response = client.get("/admin/session/csrf", headers={"Origin": origin})
            self.assertIn("Secure", csrf_response.headers["set-cookie"])
            payload = {"username": "admin", "password": "test-password", "csrf_token": csrf_response.json()["csrf_token"]}
            self.assertEqual(client.post("/admin/session/login", json=payload).status_code, 403)
            login = client.post("/admin/session/login", json=payload, headers={"Origin": origin})
            self.assertEqual(login.status_code, 200)
            self.assertEqual(client.get("/admin/api/me").status_code, 200)
            dashboard = client.get("/admin")
            self.assertIn('src="/admin/static/production.js?', dashboard.text)
            with patch("app.core.admin_dependency.get_current_token_payload", return_value={"sub": "1"}):
                response = client.get("/admin/api/me", headers={"Host": "direct.example:8000", "Authorization": "Bearer admin"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(client.post("/admin/session/logout", headers={"Origin": origin}).status_code, 403)
            headers = {"Origin": origin, "X-Admin-CSRF": login.json()["csrf_token"]}
            self.assertEqual(client.post("/admin/session/logout", headers=headers).status_code, 200)

    def test_rollout_filters_writes_and_keeps_login_and_queries(self):
        self.client.app.state.admin_write_modules = frozenset()
        csrf = self.login()
        headers = {"X-Admin-CSRF": csrf}
        page = self.client.get("/admin/journals")
        self.assertEqual(page.status_code, 200)
        self.assertIn("当前为只读模式", page.text)
        self.assertNotIn("新增期刊", page.text)
        self.assertNotIn("bulk-action", page.text)
        self.assertEqual(self.client.get("/admin/journals/1/edit").status_code, 409)
        self.assertIn("disabled", self.client.get("/admin/settings").text)
        writes = [
            ("POST", "/admin/api/journals"),
            ("PUT", "/admin/api/journals/1"),
            ("DELETE", "/admin/api/journals/1"),
            ("POST", "/admin/api/journals/crawler-mode"),
            ("POST", "/admin/api/fetch-runs"),
            ("POST", "/admin/api/scheduler/pause"),
            ("PATCH", "/admin/api/users/2/role"),
            ("POST", "/admin/api/journal-import/preview"),
            ("POST", "/admin/api/journal-import/confirm"),
            ("PUT", "/admin/api/settings/llm"),
            ("POST", "/admin/api/llm/batches/requeue"),
            ("POST", "/admin/api/settings/mail/test"),
            ("POST", "/admin/api/settings/crawler/reset"),
        ]
        for method, path in writes:
            with self.subTest(path=path):
                self.assertEqual(self.client.request(method, path, json={}, headers=headers).status_code, 409)
        self.client.app.state.admin_write_modules = frozenset({"journals"})
        page = self.client.get("/admin/journals")
        self.assertIn("新增期刊", page.text)
        self.assertNotIn("bulk-action", page.text)
        response = self.client.post("/admin/api/journals", json={"name": "Rollout journal"}, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.client.post("/admin/api/scheduler/pause", json={}, headers=headers).status_code, 409)
        self.assertEqual(self.client.post("/admin/session/logout", headers=headers).status_code, 200)

    def test_llm_requeue_requires_confirmation_and_audits_without_releasing_other_batches(self):
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = 'other-batch' WHERE id = 11"))
        self.client.app.state.admin_write_modules = frozenset({"llm"})
        csrf = self.login()
        self.assertIn("重新排队", self.client.get("/admin/llm").text)
        headers = {"X-Admin-CSRF": csrf}
        path = "/admin/api/llm/batches/requeue"
        payload = {"reference": "batch-123", "expected_count": 2, "unavailable_confirmed": False}
        self.assertEqual(self.client.post(path, json=payload, headers=headers).status_code, 422)
        payload["unavailable_confirmed"] = True
        self.assertEqual(self.client.post(path, json=payload, headers=headers).status_code, 409)
        self.assertEqual(len(self.client.get("/admin/api/llm/batches").json()), 2)
        payload["expected_count"] = 1
        self.assertEqual(self.client.post(path, json=payload, headers=headers).json(), {"requeued": 1})
        remaining = self.client.get("/admin/api/llm/batches").json()
        self.assertEqual([batch["batch_id"] for batch in remaining], ["other-batch"])
        self.assertEqual(self.client.get("/admin/api/audit").json()[0]["action"], "llm_batch_requeue")

    def test_all_pages_redirect_unauthenticated_browsers_to_login(self):
        for path in WEB_PATHS:
            response = self.client.get(path, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], "/admin/login")
        self.assertEqual(self.client.get("/admin/login").status_code, 200)
        self.assertEqual(self.client.get("/admin/static/bootstrap.min.css").status_code, 200)
        self.assertEqual(self.client.get("/admin/static/admin.js").status_code, 404)

    def test_all_views_render_real_fixture_data_and_avoid_demo_controls(self):
        self.login()
        for path in WEB_PATHS:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("重置演示数据", response.text)
                self.assertNotIn("模拟抓取", response.text)
                self.assertNotIn("must-not-leak", response.text)
        self.assertIn("Ready paper", self.client.get("/admin/articles").text)
        self.assertIn("中文摘要", self.client.get("/admin/articles/10").text)

    def test_template_search_empty_state_and_out_of_range_pages(self):
        self.login()
        response = self.client.get("/admin/journals?q=Nature")
        self.assertIn('选择 Nature', response.text)
        self.assertNotIn('选择 Science', response.text)
        self.assertIn("没有符合条件的期刊", self.client.get("/admin/journals?q=missing").text)
        self.assertIn("第 1 / 1 页", self.client.get("/admin/journals?page=100").text)
        self.assertIn("没有符合条件的文章", self.client.get("/admin/articles?summary_state=ready&q=missing").text)

    def test_mutation_is_visible_after_server_render(self):
        csrf = self.login()
        response = self.client.post("/admin/api/journals/crawler-mode", json={
            "ids": [1], "mode": "disabled",
        }, headers={"X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertIn("强制停用", self.client.get("/admin/journals/1").text)
        self.assertIn("设置抓取模式", self.client.get("/admin/audit").text)

    def test_untrusted_article_content_is_escaped_and_links_validated(self):
        self.login()
        with self.connection() as conn:
            conn.execute(text("""
                UPDATE articles SET title = :title, llm_summary = :summary, link = :link WHERE id = 10
            """), {"title": "<script>alert(1)</script>", "summary": "<img src=x onerror=alert(2)>", "link": "javascript:alert(3)"})
        response = self.client.get("/admin/articles/10")
        self.assertNotIn("<script>alert(1)</script>", response.text)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", response.text)
        self.assertNotIn('href="javascript:', response.text)
        self.assertNotIn('<img src=x', response.text)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET link = 'https://[' WHERE id = 10"))
        self.assertEqual(self.client.get("/admin/articles/10").status_code, 200)

    def test_article_llm_summary_is_rendered_as_readable_sections(self):
        self.login()
        summary = json.dumps({
            "title": "中文研究标题", "one_sentence_summary": "一句话内容",
            "background": "背景内容", "summary": "研究内容正文", "highlights": "亮点内容",
            "innovations": ["发现 A", "<script>不执行</script>", ""],
            "maintag": "物理", "subtags": ["光学", "物理", "成像"],
        }, ensure_ascii=False)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_summary = :summary WHERE id = 10"), {"summary": summary})
        response = self.client.get("/admin/articles/10")
        self.assertEqual(response.status_code, 200)
        for value in ("一句话总结", "研究背景", "亮点与价值", "创新点", "中文研究标题",
                      '<li class="long-text">发现 A</li>', "&lt;script&gt;不执行&lt;/script&gt;", "物理 · 光学 · 成像"):
            self.assertIn(value, response.text)
        self.assertNotIn("one_sentence_summary", response.text)
        self.assertNotIn("<script>不执行</script>", response.text)
        self.assertEqual(self.client.get("/admin/api/articles/10").json()["llm_summary"], summary)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_summary = :summary WHERE id = 10"),
                         {"summary": "```json\n" + summary + "\n```"})
        self.assertIn("一句话内容", self.client.get("/admin/articles/10").text)

    def test_article_with_invalid_structured_summary_has_a_readable_empty_state(self):
        self.login()
        for summary in ('{"broken_field": ', '{"broken_field": ' + "1" * 5000 + "}", "```json\n```"):
            with self.connection() as conn:
                conn.execute(text("UPDATE articles SET llm_summary = :summary WHERE id = 10"), {"summary": summary})
            response = self.client.get("/admin/articles/10")
            self.assertEqual(response.status_code, 200)
            self.assertIn("暂无可展示的摘要", response.text)
            self.assertNotIn("broken_field", response.text)

    def test_large_id_is_rejected_before_database_query(self):
        self.login()
        self.assertEqual(self.client.get("/admin/journals/99999999999999").status_code, 422)
        self.assertEqual(self.client.get("/admin/articles/99999999999999").status_code, 422)

    def test_user_search_roles_and_self_protection_in_template(self):
        self.login()
        response = self.client.get("/admin/users?q=normal&role=1")
        self.assertIn('href="/admin/users/2"', response.text)
        self.assertNotIn('href="/admin/users/3"', response.text)
        self.assertIn("不能修改自己的角色", self.client.get("/admin/users/1").text)
        self.assertIn('id="user-role-form"', self.client.get("/admin/users/2").text)
        self.assertIn("没有符合条件的用户", self.client.get("/admin/users?q=missing").text)
        self.assertEqual(self.client.get("/admin/users?role=wrong").status_code, 422)
        self.assertIn("第 1 / 1 页", self.client.get("/admin/users?page=100").text)

    def test_user_role_cookie_csrf_and_audit_rendering(self):
        csrf = self.login()
        path = "/admin/api/users/2/role"
        payload = {"role": 0, "expected_role": 1}
        self.assertEqual(self.client.patch(path, json=payload).status_code, 403)
        response = self.client.patch(path, json=payload, headers={"X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 200)
        audit = self.client.get("/admin/audit").text
        self.assertIn("变更用户角色", audit)
        self.assertIn("用户 2 · normal", audit)
        self.assertIn("封禁", self.client.get("/admin/users/2").text)

    def test_scheduler_controls_require_csrf_and_render_final_state(self):
        csrf = self.login()
        path = "/admin/api/scheduler/pause"
        self.assertEqual(self.client.post(path, json={"expected_revision": 0}).status_code, 403)
        response = self.client.post(path, json={"expected_revision": 0}, headers={"X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "paused")
        page = self.client.get("/admin/runs").text
        self.assertIn("继续调度", page)
        self.assertIn("已暂停", page)
        response = self.client.post("/admin/api/scheduler/resume", json={"expected_revision": 1}, headers={"X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 200)
        response = self.client.post(path, json={"expected_revision": 0}, headers={"X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 409)
        audit = self.client.get("/admin/audit").text
        self.assertIn("暂停调度", audit)
        self.assertIn("继续调度", audit)

    def test_cache_monitor_shows_db_and_file_disagreement(self):
        self.login()
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET graphical_abstract = 'https://example.invalid/image', ga_cache_status = 'cached' WHERE id = 10"))
        with TemporaryDirectory() as directory:
            monitor = AdminCacheService(ImageService(media_root=directory))
            with patch("app.routers.admin_web.image_cache", monitor):
                response = self.client.get("/admin/image-cache?state=cached")
                self.assertEqual(response.status_code, 200)
                self.assertIn("文件缺失 1 篇", response.text)
                self.assertIn("文件缺失", response.text)
                self.assertIn("已缓存标记", response.text)
                response = self.client.get("/admin/image-cache?q=missing")
                self.assertIn("没有符合条件的图片缓存记录", response.text)

    def test_article_detail_separates_identifiers_and_checks_local_image_state(self):
        self.login()
        with TemporaryDirectory() as directory:
            images = ImageService(media_root=directory)
            with patch("app.routers.admin_web.image_cache", AdminCacheService(images)):
                path = "/admin/articles/10"
                page = self.client.get(path).text
                self.assertIn("<dt>ID</dt><dd>10</dd>", page)
                self.assertIn("<dt>DOI</dt><dd>", page)
                self.assertIn("无图片", page)

                cases = [("pending", "待回填"), ("failed", "缓存失败"),
                         (None, "缓存状态未知"), ("cached", "缓存文件缺失")]
                for status, label in cases:
                    with self.subTest(status=status):
                        with self.connection() as conn:
                            conn.execute(text("""UPDATE articles SET graphical_abstract = 'https://example.invalid/image',
                                ga_cache_status = :status WHERE id = 10"""), {"status": status})
                        page = self.client.get(path).text
                        self.assertIn(label, page)
                        self.assertNotIn("查看本地图片", page)

                image_path = images.get_image_path(10, ensure_parent=True)
                image_path.touch()
                self.assertIn("缓存文件为空", self.client.get(path).text)
                image_path.write_bytes(b"local fixture")
                page = self.client.get(path).text
                self.assertIn("已缓存", page)
                self.assertIn("查看本地图片", page)
                self.assertIn(images.build_public_url(10), page)

    def test_new_cookie_writes_require_csrf(self):
        self.login()
        cases = [
            ("POST", "/admin/api/journals", {"name": "csrf test"}),
            ("PUT", "/admin/api/journals/1", {"name": "csrf test", "expected_updated_at": "2000-01-01T00:00:00Z"}),
            ("DELETE", "/admin/api/journals/1", {"name_confirmation": "Nature", "expected_updated_at": "2000-01-01T00:00:00Z"}),
            ("PUT", "/admin/api/settings/llm", {"expected_revision": 0, "base_url": "https://example.invalid/v1", "model": "test"}),
            ("POST", "/admin/api/settings/llm/reset", {"expected_revision": 0}),
            ("POST", "/admin/api/settings/llm/test", {}),
            ("POST", "/admin/api/journal-import/confirm", {"token": "a" * 43}),
            ("POST", "/admin/api/journal-import/preview", {}),
            ("PUT", "/admin/api/settings/mail", {"expected_revision": 0}),
            ("PUT", "/admin/api/settings/crawler", {"expected_revision": 0}),
            ("POST", "/admin/api/settings/mail/reset", {"expected_revision": 0}),
            ("POST", "/admin/api/settings/crawler/reset", {"expected_revision": 0}),
            ("POST", "/admin/api/settings/mail/test", {}),
        ]
        for method, path, body in cases:
            with self.subTest(path=path, method=method):
                self.assertEqual(self.client.request(method, path, json=body).status_code, 403)

    def test_journal_form_and_settings_show_saved_data_without_key(self):
        csrf = self.login()
        headers = {"X-Admin-CSRF": csrf}
        response = self.client.post("/admin/api/journals", json={"name": "Editable journal", "impact_factor": 8.5}, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        journal = response.json()
        edit = self.client.get("/admin/journals/" + str(journal["id"]) + "/edit")
        self.assertIn('value="Editable journal"', edit.text)
        self.assertIn('value="8.5"', edit.text)
        self.assertIn('id="journal-delete-form"', edit.text)
        with self.connection() as conn:
            conn.execute(text("UPDATE articles SET llm_status = NULL"))
        with patch.dict("os.environ", {"JWT_SECRET": "web-test-root"}):
            response = self.client.put("/admin/api/settings/llm", json={
                "expected_revision": 0, "base_url": "https://example.invalid/v1", "model": "saved-model", "api_key": "private-web-test-key",
            }, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            page = self.client.get("/admin/settings")
        self.assertIn('value="saved-model"', page.text)
        self.assertIn('id="api_key" name="api_key" autocomplete="new-password" maxlength="4096" value=""', page.text)
        self.assertNotIn("private-web-test-key", page.text)
        self.assertIn("声明但未接入", self.client.get("/admin/settings/environment").text)
        self.assertIn("新增期刊", self.client.get("/admin/audit").text)
        self.assertIn("更新 LLM 配置", self.client.get("/admin/audit").text)

    def test_writing_forms_never_fall_back_to_query_string_submission(self):
        self.login()
        self.assertIn('id="admin-login-form" method="post" action="/admin/session/login"', self.client.get("/admin/login").text)
        for path, form_id in (("/admin/journals/new", "journal-form"), ("/admin/journals/1/edit", "journal-delete-form"), ("/admin/settings", "llm-settings-form"), ("/admin/journals/import", "journal-import-form")):
            with self.subTest(path=path):
                page = self.client.get(path).text
                self.assertIn('id="' + form_id + '" method="post"', page)
                self.assertIn('/admin/static/production.js?v=', page)

    def test_csv_upload_preview_confirm_and_audit_with_cookie_session(self):
        csrf = self.login()
        page = self.client.get("/admin/journals/import")
        self.assertIn('id="csv-confirm" disabled', page.text)
        self.assertIn("未提供的列保留原值", page.text)
        content = b"name,if,sci\nNature,8.5,4\nImported journal,5.1,3\n"
        path = "/admin/api/journal-import/preview"
        self.assertEqual(self.client.post(path, content=content, headers={"Content-Type": "text/csv"}).status_code, 403)
        response = self.client.post(path, content=content, headers={"Content-Type": "text/csv", "X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["token"]
        response = self.client.post("/admin/api/journal-import/confirm", json={"token": token}, headers={"X-Admin-CSRF": csrf})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("Imported journal", self.client.get("/admin/journals").text)
        self.assertIn("Q4", self.client.get("/admin/journals/1").text)
        self.assertIn('value="4" selected', self.client.get("/admin/journals/1/edit").text)
        audit = self.client.get("/admin/audit").text
        self.assertIn("CSV 批量导入期刊", audit)
        self.assertIn("新增 1 · 更新 1 · 未变化 0", audit)

    def test_five_primary_menus_and_context_tabs_keep_deep_links(self):
        self.login()
        for path, primary in (("/admin/articles/10", "/admin/journals"), ("/admin/runs", "/admin/runs"), ("/admin/settings/mail", "/admin/settings"), ("/admin/audit", "/admin/settings")):
            with self.subTest(path=path):
                page = self.client.get(path).text
                self.assertEqual(page.count('class="nav-item '), 5)
                self.assertIn('href="' + primary + '" class="nav-item active"', page)
                self.assertIn('aria-label="当前栏目页签"', page)
        page = self.client.get("/admin/settings/mail").text
        self.assertIn('class="section-tab active" href="/admin/settings/mail"', page)
        for path in ("/admin/settings/mail", "/admin/settings/crawler"):
            page = self.client.get(path).text
            self.assertIn('id="operational-settings-form" method="post"', page)
            self.assertIn('autocomplete="new-password" value=""', page)
            self.assertIn('/admin/static/admin.css?v=', page)

    def test_home_focuses_recent_results_and_llm_has_dedicated_task_page(self):
        from db.job_runs import JobRunRepository
        repository = JobRunRepository()
        repository.start("recent-fetch", "article_fetch", "manual")
        repository.finish("recent-fetch", "partial", {"articles_added": 7, "articles_blocked": 2, "journals": 3}, "部分受阻")
        repository.start("recent-llm", "llm_submission", "scheduler")
        repository.finish("recent-llm", "finished", {"submitted": 8, "batches_submitted": 1}, None)
        self.login()
        page = self.client.get("/admin").text
        self.assertIn("上一轮文章同步", page)
        self.assertIn("部分模块需要关注", page)
        self.assertIn("文章同步 · 部分未完成", page)
        self.assertIn("调度器 · 未启用", page)
        self.assertIn("近 24 小时新增缓存图片", page)
        self.assertNotIn("期刊总数", page)
        self.assertNotIn("注册用户", page)
        self.assertIn("部分受阻", page)
        page = self.client.get("/admin/llm").text
        self.assertIn("LLM 提交", page)
        self.assertIn("batch-123", page)
        self.assertIn("提交 8 篇", page)

    def test_home_status_distinguishes_healthy_and_paused(self):
        from db.job_runs import JobRunRepository
        repository = JobRunRepository()
        self.login()
        for kind in ("article_fetch", "image_cache", "llm_submission", "llm_update"):
            repository.start(kind, kind, "scheduler")
            repository.finish(kind, "finished", {}, None)
        with patch.dict("os.environ", {"LM_API_KEY": "test-only-key"}):
            with patch("scheduler.runtime_status", return_value={
                "enabled": True, "work_active": False, "cycle_waiting": False, "next_run_at": None,
            }):
                self.assertIn("近期运行正常", self.client.get("/admin").text)
                with self.connection() as conn:
                    conn.execute(text("UPDATE admin_scheduler_control SET paused = TRUE WHERE id = 1"))
                page = self.client.get("/admin").text
                self.assertIn("调度器已暂停", page)
                self.assertNotIn("近期运行正常", page)

    def test_image_results_distinguish_empty_queue_and_existing_files(self):
        from db.job_runs import JobRunRepository
        repository = JobRunRepository()
        repository.start("image-result", "image_cache", "scheduler")
        repository.finish("image-result", "partial", {
            "images_candidates": 8, "images_queued": 4, "images_added": 2, "images_ready": 3,
            "images_failed": 1, "cancelled": 1, "images_no_source": 1,
        }, None)
        repository.start("image-empty", "image_cache", "scheduler")
        repository.finish("image-empty", "finished", {"images_candidates": 0}, None)
        repository.start("fetch-result", "article_fetch", "manual")
        repository.finish("fetch-result", "finished", {"articles_added": 17}, None)
        self.login()
        page = self.client.get("/admin/runs?kind=image_cache").text
        self.assertIn("已有文件 1 张", page)
        self.assertIn("入队未执行 1 张", page)
        self.assertIn("本轮没有可处理的图片", page)
        self.assertNotIn("新增 17 篇", page)
        self.assertIn("上一轮图片回填", self.client.get("/admin").text)

    def test_operational_form_saves_cookie_values_and_audit_without_secret_echo(self):
        csrf = self.login()
        with patch.dict("os.environ", {"JWT_SECRET": "web-operation-test-root"}):
            response = self.client.put("/admin/api/settings/mail", json={
                "expected_revision": 0, "server": "smtp.example.com", "password": "private-web-mail",
            }, headers={"X-Admin-CSRF": csrf})
            self.assertEqual(response.status_code, 200, response.text)
            page = self.client.get("/admin/settings/mail").text
            self.assertIn('value="smtp.example.com"', page)
            self.assertIn("已加密保存", page)
            self.assertNotIn("private-web-mail", page)
        self.assertIn("更新邮件配置", self.client.get("/admin/audit").text)
        inventory = self.client.get("/admin/settings/environment").text
        self.assertNotIn("适合后续接入", inventory)
        self.assertIn("保留部署环境", inventory)
