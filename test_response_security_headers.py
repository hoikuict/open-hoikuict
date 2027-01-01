import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import WebSocket
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from response_security_headers import SecurityHeadersFastAPI
from scripts.restore_gateway import create_gateway


class ResponseSecurityHeaderTests(unittest.TestCase):
    def assert_headers(self, response, *, referrer="strict-origin-when-cross-origin", frame="SAMEORIGIN"):
        self.assertEqual(response.headers.get_list("X-Content-Type-Options"), ["nosniff"])
        self.assertEqual(response.headers.get_list("Referrer-Policy"), [referrer])
        self.assertEqual(response.headers.get_list("X-Frame-Options"), [frame])

    def app_client(self):
        origin = "https://test.example"
        self.enterContext(patch.dict(os.environ, {
            "HOIKUICT_ENV": "test",
            "HOIKUICT_DATABASE_URL": "sqlite://",
            "HOIKUICT_PRIVATE_EXTENSIONS_ENABLED": "0",
            "HOIKUICT_CSRF_ENFORCE": "1",
            "HOIKUICT_COOKIE_SECURE": "1",
            "HOIKUICT_SECRET_KEY": "s" * 40,
            "HOIKUICT_CLASS_KIOSK_ENABLED": "1",
            "HOIKUICT_CLASS_KIOSK_ACCESS_MODE": "registered_device",
            "HOIKUICT_PUBLIC_ORIGIN": origin,
        }))
        with patch("dotenv.load_dotenv", return_value=False):
            from main import app

        # Do not enter TestClient's context: app startup initializes the DB and workers.
        client = TestClient(app, base_url=origin)
        self.addCleanup(client.close)
        return client

    def test_app_success_and_not_found(self):
        client = self.app_client()
        for path, expected in (("/healthz", 200), ("/missing-page", 404)):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, expected)
                self.assert_headers(response)

    def test_static_scripts_and_styles_keep_browser_compatible_content_types(self):
        client = self.app_client()
        for path, types in (
            ("static/js/class-kiosk.js", {"text/javascript", "application/javascript"}),
            ("static/css/class-kiosk.css", {"text/css"}),
        ):
            with self.subTest(path=path):
                response = client.get("/" + path)
                self.assertEqual(response.status_code, 200)
                self.assert_headers(response)
                self.assertIn(response.headers["content-type"].split(";")[0], types)
                self.assertEqual(response.content, (Path(__file__).parent / path).read_bytes())

    def test_kiosk_preserves_stricter_policy_and_single_nosniff(self):
        response = self.app_client().get("/class-kiosk/")
        self.assertEqual(response.status_code, 200)
        self.assert_headers(response, referrer="no-referrer")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])

    def test_push_workers_keep_javascript_type_and_scope(self):
        client = self.app_client()
        for path, scope in (
            ("/class-kiosk/sw.js", "/class-kiosk/"),
            ("/parent-portal/push-service-worker.js", "/parent-portal/"),
        ):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assert_headers(response)
                self.assertEqual(response.headers["service-worker-allowed"], scope)
                self.assertEqual(response.headers["content-type"].split(";")[0], "application/javascript")

    def test_redirect_preserves_deny_and_both_cookies(self):
        app = SecurityHeadersFastAPI()

        @app.get("/")
        def redirect():
            response = RedirectResponse("/login", 303, headers={"X-Frame-Options": "DENY"})
            response.set_cookie("first", "1", httponly=True)
            response.set_cookie("second", "2", secure=True)
            return response

        with TestClient(app) as client:
            response = client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assert_headers(response, frame="DENY")
        self.assertEqual(response.headers["location"], "/login")
        self.assertEqual(dict(response.cookies), {"first": "1", "second": "2"})

    def test_unhandled_error_keeps_framework_500_with_headers(self):
        app = SecurityHeadersFastAPI()

        @app.get("/")
        def fail():
            raise RuntimeError("internal detail")

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/")
        self.assertEqual(response.status_code, 500)
        self.assert_headers(response)
        self.assertNotIn("internal detail", response.text)

    def test_restore_gateway_maintenance_page_keeps_retry_and_no_store(self):
        gateway = create_gateway(SimpleNamespace(serving=lambda: False))
        # Do not start the real gateway supervisor or an upstream app process.
        client = TestClient(gateway)
        self.addCleanup(client.close)
        response = client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assert_headers(response)
        self.assertEqual(response.headers["retry-after"], "5")
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_websocket_passes_through(self):
        app = SecurityHeadersFastAPI()

        @app.websocket("/ws")
        async def endpoint(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_text("connected")
            await websocket.close()

        with TestClient(app) as client, client.websocket_connect("/ws") as websocket:
            self.assertEqual(websocket.receive_text(), "connected")
