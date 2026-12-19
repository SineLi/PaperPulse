"""通过 ASGI 入口复核面板故障、反压与业务连接池的边界。"""

import asyncio
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from app.admin_application import create_admin_app
from app.management import DISABLED, ManagementBoundary, load_management_app
from db import database


class ManagementBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.business_errors = []

    def client(self, panel):
        app = FastAPI()

        @app.get("/articles")
        def articles():
            # 业务请求仍在业务连接的上下文；管理请求可能同时运行于另一个线程。
            self.assertFalse(database._management_pool.get())
            return {"items": []}

        @app.exception_handler(Exception)
        async def business_error(request, exc):
            self.business_errors.append(exc)
            return JSONResponse({"detail": "Business error"}, 500)

        app.add_middleware(ManagementBoundary, management_app=panel)
        return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver")

    async def test_load_failure_and_disabled_panel_only_affect_admin(self):
        with patch.dict(os.environ, {"ADMIN_PANEL_ENABLED": "1"}):
            with patch("app.admin_application.create_admin_app", side_effect=RuntimeError):
                with self.assertLogs("app.management", level="ERROR"):
                    panel = load_management_app()
        self.assertIsNone(panel)
        async with self.client(panel) as client:
            self.assertEqual((await client.get("/admin")).status_code, 503)
            self.assertEqual((await client.get("/articles")).json(), {"items": []})
        async with self.client(DISABLED) as client:
            self.assertEqual((await client.get("/admin")).status_code, 404)
            self.assertEqual((await client.get("/articles")).status_code, 200)

    async def test_page_error_and_assets_use_panel_app(self):
        panel = create_admin_app()

        @panel.get("/admin/broken")
        def broken():
            self.assertTrue(database._management_pool.get())
            raise RuntimeError("private detail")

        async with self.client(panel) as client:
            page = await client.get("/admin/login")
            self.assertEqual(page.status_code, 200)
            self.assertIn("/admin/static/login.js", page.text)
            self.assertEqual((await client.get("/admin/static/login.js")).status_code, 200)
            with self.assertLogs("app.management", level="ERROR") as log:
                broken_page = await client.get("/admin/broken")
            self.assertEqual(broken_page.status_code, 503)
            self.assertNotIn("private detail", broken_page.text)
            self.assertNotIn("private detail", repr(log.output))
            self.assertEqual(self.business_errors, [])
            self.assertEqual((await client.get("/articles")).status_code, 200)

    async def test_chunked_request_cannot_bypass_body_limit_and_csv_keeps_larger_limit(self):
        panel = FastAPI()

        @panel.post("/admin/{path:path}")
        async def count_bytes(request: Request):
            return JSONResponse({"bytes": len(await request.body())})

        async def chunks():
            yield b"x" * 900_000
            yield b"y" * 200_000

        async with self.client(panel) as client:
            response = await client.post("/admin/api/session", content=chunks())
            self.assertEqual(response.status_code, 413)
            response = await client.post("/admin/api/journal-import/preview", content=chunks())
            self.assertEqual(response.json(), {"bytes": 1_100_000})

    async def test_four_slow_management_requests_leave_business_available(self):
        panel = FastAPI()
        started = asyncio.Queue()
        release = asyncio.Event()

        @panel.get("/admin/slow")
        async def slow():
            started.put_nowait(True)
            await release.wait()
            return {"ok": True}

        async with self.client(panel) as client:
            requests = [asyncio.create_task(client.get("/admin/slow")) for _ in range(4)]
            try:
                for _ in requests:
                    await asyncio.wait_for(started.get(), timeout=2)
                response = await client.get("/admin/slow")
                self.assertEqual(response.status_code, 503)
                self.assertEqual((await client.get("/articles")).status_code, 200)
            finally:
                release.set()
                responses = await asyncio.gather(*requests)
            self.assertTrue(all(response.status_code == 200 for response in responses))
            self.assertEqual((await client.get("/admin/slow")).status_code, 200)
