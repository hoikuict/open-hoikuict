"""Authenticated local manual delivery and complete packaged navigation."""
from html.parser import HTMLParser
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from auth import Role, staff_auth_http_exception_handler
from routers.manual import router
from testing_helpers import authenticate_mock_staff, configure_test_environment


ROOT = Path(__file__).resolve().parent
MANUAL = ROOT / "docs" / "manual-local"


class References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ("href", "src"):
                self.references.append(value)


class ManualTests(unittest.TestCase):
    def setUp(self):
        configure_test_environment()
        self.app = FastAPI()
        self.app.add_exception_handler(HTTPException, staff_auth_http_exception_handler)
        self.app.include_router(router)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()

    def test_unauthenticated_articles_and_assets_require_login(self):
        for path in ("manual-index/", "manual.css", "staff-registration-manual/"):
            with self.subTest(path=path):
                response = self.client.get("/manual/" + path, headers={"Accept": "text/html"}, follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertIn("/staff/login", response.headers["location"])
        response = self.client.get("/manual/manual-index/", headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 401)

    def test_all_staff_roles_can_read_without_write_permission(self):
        for role in (Role.ADMIN, Role.CAN_EDIT, Role.VIEW_ONLY):
            with self.subTest(role=role):
                authenticate_mock_staff(self.client, role=role)
                response = self.client.get("/manual/manual-index/")
                self.assertEqual(response.status_code, 200)
                self.assertIn("マニュアル目次", response.text)
                self.assertEqual(response.headers["cache-control"], "private, no-store")
                self.assertIn("default-src 'none'", response.headers["content-security-policy"])
                self.assertNotIn("確認用モック", response.text)

    def test_head_redirects_and_missing_files(self):
        authenticate_mock_staff(self.client)
        self.assertEqual(self.client.get("/manual/", follow_redirects=False).headers["location"], "/manual/manual-index/")
        self.assertEqual(self.client.get("/manual/manual-index", follow_redirects=False).status_code, 307)
        self.assertEqual(self.client.head("/manual/manual-index/").content, b"")
        self.assertEqual(self.client.get("/manual/missing.html").status_code, 404)
        self.assertEqual(self.client.post("/manual/manual-index/").status_code, 405)

    def test_cannot_read_application_files(self):
        authenticate_mock_staff(self.client)
        for path in ("%2e%2e/main.py", "%2e%2e/%2e%2e/main.py", "%2e%2e%5c%2e%2e%5cmain.py", "C:%5cWindows%5cwin.ini"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get("/manual/" + path).status_code, 404)

    def test_all_packaged_links_and_images_are_local_and_present(self):
        pages = list(MANUAL.rglob("*.html"))
        self.assertGreater(len(pages), 100)
        for page in pages:
            parser = References()
            parser.feed(page.read_text(encoding="utf-8"))
            for reference in parser.references:
                with self.subTest(page=page.relative_to(MANUAL), reference=reference):
                    if reference.startswith(("#", "data:image/")) or reference == "/":
                        continue
                    url = urlsplit(reference)
                    self.assertFalse(url.scheme or url.netloc)
                    self.assertTrue(url.path.startswith(("/manual/", "/manual-guide-preview/")))
                    if url.path.startswith("/manual/"):
                        target = MANUAL / unquote(url.path.removeprefix("/manual/"))
                    else:
                        target = ROOT / "docs" / unquote(url.path.lstrip("/"))
                    if target.is_dir():
                        target = target / "index.html"
                    self.assertTrue(target.is_file(), target)


if __name__ == "__main__":
    unittest.main()
