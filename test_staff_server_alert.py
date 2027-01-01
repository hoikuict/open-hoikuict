"""SD-167: the paired controller supplies state; no test touches a real node."""
import os
import unittest
from datetime import timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

import auth
import child_records.models  # noqa: F401
import database
from models import AuthSession, User
from routers import staff_portal
from test_guardian_token import MONITOR, TEST_ENV, create_test_app, login


class StaffServerAlertTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, TEST_ENV))
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(self.engine.dispose)
        self.enterContext(patch.object(database, "engine", self.engine))
        self.enterContext(patch.object(auth, "_staff_auth_backend", auth.LocalPasswordStaffAuthBackend()))
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            result = login(session)
            self.staff_id = result.user.id

        self.status = None
        app = create_test_app()
        app.include_router(staff_portal.router)

        @app.middleware("http")
        async def simulate_pair(request, call_next):
            if self.status is not None:
                request.state.hoiku_ha = {**self.status, "internal": "not-for-client"}
            return await call_next(request)

        self.client = self.enterContext(TestClient(app, base_url="https://testserver", follow_redirects=False))
        self.client.cookies.set(auth.LOCAL_STAFF_SESSION_COOKIE, result.session_token)

    def check_json(self, code):
        result = self.client.get("/staff/server-alert")
        self.assertEqual(result.status_code, code)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertEqual(result.json(), self.status if code == 200 else {})

    def home(self, path="/"):
        result = self.client.get(path)
        self.assertEqual(result.status_code, 200)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertNotIn("not-for-client", result.text)
        return result.text

    def test_standalone_admin_cannot_enable_alerts_via_client_headers(self):
        self.client.headers.update({"X-Hoiku-Ha": "true", "X-Hoiku-Ha-Node": "a"})
        html = self.home("/?hoiku_ha=lost")
        self.assertIn(MONITOR + "/alert", html)
        self.assertNotIn("server-alert", html)
        self.check_json(404)

    def test_pair_home_identifies_unreachable_peer_and_keeps_terminal_monitor(self):
        for path, node, peer, active in (
            ("/", "b", "A（1台目）", "B（2台目）"),
            ("/staff/portal", "a", "B（2台目）", "A（1台目）"),
        ):
            with self.subTest(path=path, node=node):
                self.status = dict(kind="lost", node=node, at="09:42", remaining=0)
                html = self.home(path)
                self.assertLess(html.index('id="server-alert"'), html.index(MONITOR + "/alert"))
                self.assertIn(f"サーバー{peer}と通信できません", html)
                self.assertIn(f"{active}で利用を続けられます", html)
                self.assertIn("09:42 検知", html)
                self.check_json(200)

    def test_healthy_pair_polls_without_warning_and_refreshes_on_recovery(self):
        for kind, heading in (
            ("normal", ""),
            ("sync", "通信が戻り、データを同期しています"),
            ("ok", "2台のデータ同期が復旧しました"),
            ("unknown", "サーバーの状態を確認できません"),
        ):
            with self.subTest(kind=kind):
                self.status = dict(kind=kind, node="a", at="11:22", remaining=19 if kind == "ok" else 0)
                html = self.home()
                self.assertIn("/static/js/server-alert.js", html)
                attrs = html.split('id="server-alert"', 1)[1].split(">", 1)[0]
                self.assertEqual("hidden" in attrs, kind == "normal")
                if heading:
                    self.assertIn(f"<h2>{heading}</h2>", html)
                self.check_json(200)

    def test_poll_without_a_special_header_does_not_extend_idle_session(self):
        self.status = dict(kind="normal", node="a", at="09:42", remaining=0)
        with Session(self.engine) as session:
            record = session.exec(select(AuthSession)).one()
            record.last_seen_at -= timedelta(minutes=6)
            session.commit()
            before = record.last_seen_at, record.idle_expires_at
        self.check_json(200)
        with Session(self.engine) as session:
            record = session.exec(select(AuthSession)).one()
            self.assertEqual((record.last_seen_at, record.idle_expires_at), before)

    def test_live_session_loses_access_on_demotion_and_logout(self):
        self.status = dict(kind="lost", node="a", at="10:30", remaining=0)
        self.check_json(200)
        with Session(self.engine) as session:
            for role in ("can_edit", "view_only"):
                session.get(User, self.staff_id).staff_role = role
                session.commit()
                self.assertNotIn("server-alert", self.home())
                self.check_json(403)
        self.client.cookies.delete(auth.LOCAL_STAFF_SESSION_COOKIE)
        self.assertNotIn("server-alert", self.home())
        self.check_json(401)
