"""SD-118 — exercise real staff sessions and CSRF using only synthetic data."""
import os
import unittest
from unittest.mock import patch

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

import auth
import database
import local_auth
from csrf import CSRF_COOKIE_NAME, CsrfTokenMiddleware, verify_csrf
from kiosk_security import KIOSK_DEVICE_COOKIE, kiosk_device_cookie_is_valid
from models import AuthenticationEvent, AuthSession, GuardianTerminalStatus, User
from routers import guardian, terminal_monitor

MONITOR = "/settings/guardian-terminals"
REVEAL = MONITOR + "/token/reveal"
PASSWORD = "Sample-Admin-Only-537!"
TOKEN = "synthetic-kiosk-token-SD118_test-only"
TEST_ENV = {
    "HOIKUICT_ENV": "test",
    "HOIKUICT_STAFF_AUTH_MODE": "local_password",
    "HOIKUICT_ENABLE_MOCK_AUTH": "0",
    "HOIKUICT_COOKIE_SECURE": "0",
    "HOIKUICT_CSRF_ENFORCE": "1",
    "HOIKUICT_LOGIN_THROTTLE_HMAC_KEY": "t" * 40,
    "HOIKUICT_SECRET_KEY": "s" * 40,
    "HOIKUICT_KIOSK_ACCESS_MODE": "token",
    "HOIKUICT_KIOSK_TOKEN": TOKEN,
}


def create_test_app():
    app = FastAPI(dependencies=[Depends(verify_csrf)])
    app.add_middleware(CsrfTokenMiddleware)
    app.include_router(terminal_monitor.router)
    app.include_router(guardian.router)
    return app


def login(session):
    user = User(email="admin@example.invalid", display_name="テスト管理者", staff_role="admin")
    session.add(user)
    session.flush()
    credential, _ = local_auth.create_staff_credential(session, user=user, login_id="principal")
    credential.password_hash = local_auth.hash_password(PASSWORD)
    session.commit()
    return local_auth.authenticate_staff(session, login_id="principal", password=PASSWORD)


def reveal(client, password=PASSWORD, **data):
    return client.post(REVEAL, data={"password": password, **data},
                       headers={"X-CSRF-Token": client.cookies[CSRF_COOKIE_NAME]})


class GuardianTokenTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, TEST_ENV))
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(self.engine.dispose)
        self.enterContext(patch.object(database, "engine", self.engine))
        self.enterContext(patch.object(auth, "_staff_auth_backend", auth.LocalPasswordStaffAuthBackend()))
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            result = login(session)
            self.admin_id = result.user.id
        self.client = self.enterContext(TestClient(create_test_app(), follow_redirects=False))
        self.client.cookies.set(auth.LOCAL_STAFF_SESSION_COOKIE, result.session_token)
        self.page = self.client.get(MONITOR)
        self.assertEqual(self.page.status_code, 200)

    def assert_denied(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertNotIn(TOKEN, response.text)
        self.assertNotIn(PASSWORD, response.text)
        self.assertNotIn(TOKEN, str(response.headers))

    def test_first_terminal_has_control_without_exposing_token(self):
        client, page = self.client, self.page
        assert page.context["guardian_token_available"] is True
        assert page.text.count('id="check-token"') == 1
        assert 'id="admin-password"' in page.text
        assert 'id="fill-demo"' not in page.text
        assert "no-store" in page.headers["cache-control"]
        for response in (page, client.get(MONITOR + "/alert"), client.get("/guardian/setup")):
            assert TOKEN not in response.text

    def test_requires_post_and_csrf(self):
        client = self.client
        self.assert_denied(client.get(REVEAL), 405)
        self.assert_denied(client.post(REVEAL, data={"password": PASSWORD}), 403)
        self.assert_denied(client.post(REVEAL, data={"password": PASSWORD}, headers={"X-CSRF-Token": "invalid"}), 403)

    def test_invalid_password_length_is_not_reflected(self):
        for password in ("", "z" * 1025):
            response = reveal(self.client, password)
            self.assert_denied(response, 400)
            assert "z" * 1025 not in response.text

    def test_fresh_password_required_on_each_request_with_no_session_replacement(self):
        client = self.client
        original = client.cookies[auth.LOCAL_STAFF_SESSION_COOKIE]
        result = reveal(client)
        assert result.status_code == 200
        assert result.json() == {"token": TOKEN}
        assert "no-store" in result.headers["cache-control"]
        assert TOKEN not in str(result.headers)
        assert client.cookies[auth.LOCAL_STAFF_SESSION_COOKIE] == original
        assert not client.cookies.get(KIOSK_DEVICE_COOKIE)
        self.assert_denied(reveal(client, "wrong-after-success"), 400)
        assert TOKEN not in client.get(MONITOR).text
        with Session(self.engine) as session:
            assert not session.exec(select(GuardianTerminalStatus)).all()
            sessions = session.exec(select(AuthSession)).all()
            assert sum(item.revoked_at is None for item in sessions) == 1
            assert local_auth.resolve_staff_session(session, original).id == self.admin_id
            events = session.exec(select(AuthenticationEvent).order_by(AuthenticationEvent.id)).all()
            for secret in (TOKEN, PASSWORD, "wrong-after-success", original):
                assert secret not in repr(events)
            checks = [event for event in events if event.event_type == "guardian_token_reveal"]
            assert [event.result for event in checks][-2:] == ["success", "failure"]
            assert all(event.staff_user_id == self.admin_id for event in checks)

    def test_logged_out_session_cannot_reveal_token(self):
        self.client.cookies.delete(auth.LOCAL_STAFF_SESSION_COOKIE)
        self.assert_denied(reveal(self.client), 401)
        self.assert_denied(self.client.get(MONITOR), 401)

    def test_deactivated_administrator_cannot_reveal_token(self):
        with Session(self.engine) as session:
            session.get(User, self.admin_id).is_active = False
            session.commit()
        self.assert_denied(reveal(self.client), 401)

    def test_demotion_blocks_reveal_after_monitor_was_opened(self):
        for role in ("can_edit", "view_only"):
            with self.subTest(role=role):
                with Session(self.engine) as session:
                    session.get(User, self.admin_id).staff_role = role
                    session.commit()
                self.assert_denied(reveal(self.client), 403)
                self.assert_denied(self.client.get(MONITOR), 403)

    def assert_unavailable(self):
        page = self.client.get(MONITOR)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["guardian_token_available"])
        self.assertNotIn('id="check-token"', page.text)
        self.assertNotIn('id="admin-password"', page.text)
        self.assertNotIn(TOKEN, page.text)
        self.assert_denied(reveal(self.client), 404)

    def test_disabled_or_open_mode_hides_control_and_refuses_disclosure(self):
        for mode in ("disabled", "open"):
            with self.subTest(mode=mode):
                os.environ["HOIKUICT_KIOSK_ACCESS_MODE"] = mode
                self.assert_unavailable()

    def test_missing_token_hides_control_and_refuses_disclosure(self):
        del os.environ["HOIKUICT_KIOSK_TOKEN"]
        self.assert_unavailable()

    def test_mock_admin_is_not_eligible(self):
        os.environ["HOIKUICT_STAFF_AUTH_MODE"] = "mock"
        os.environ["HOIKUICT_ENABLE_MOCK_AUTH"] = "1"
        auth.configure_staff_auth_backend(auth.MockStaffAuthBackend())
        self.client.cookies.set(auth.MOCK_CALENDAR_USER_COOKIE, str(self.admin_id))
        self.client.cookies.set(auth.MOCK_ROLE_COOKIE, "admin")
        self.assert_unavailable()

    def test_other_administrator_cannot_satisfy_reauthentication(self):
        other_password = "Other-Account-Only-910!"
        with Session(self.engine) as session:
            other = User(email="second@example.invalid", display_name="別の管理者", staff_role="admin")
            session.add(other)
            session.flush()
            credential, _ = local_auth.create_staff_credential(session, user=other, login_id="second")
            credential.password_hash = local_auth.hash_password(other_password)
            session.commit()
            other_id = str(other.id)
        response = reveal(self.client, other_password, login_id="second", user_id=other_id)
        self.assert_denied(response, 400)
        assert other_password not in response.text
        assert reveal(self.client).json() == {"token": TOKEN}

    def test_repeated_failures_use_staff_login_throttle(self):
        for _ in range(local_auth.ACCOUNT_FAILURE_LIMIT):
            self.assert_denied(reveal(self.client, "wrong-password"), 400)
        self.assert_denied(reveal(self.client), 429)
        with Session(self.engine) as session:
            events = session.exec(select(AuthenticationEvent).where(
                AuthenticationEvent.event_type == "guardian_token_reveal")).all()
            assert len(events) == local_auth.ACCOUNT_FAILURE_LIMIT + 1
            assert all(event.result == "failure" for event in events)

    def test_reveal_preserves_registered_terminal_and_independent_monitor_settings(self):
        client = self.client
        data = {"csrf_token": client.cookies[CSRF_COOKIE_NAME], "kiosk_token": TOKEN}
        assert client.post("/guardian/activate", data=data).status_code == 303
        cookie = client.cookies[KIOSK_DEVICE_COOKIE]
        status = client.get("/guardian/terminal/status").json()
        with Session(self.engine) as session:
            device_id = session.exec(select(GuardianTerminalStatus)).one().device_id
        update = {"csrf_token": client.cookies[CSRF_COOKIE_NAME], "label": "東玄関", "start_hour": 8, "end_hour": 20}
        saved = client.post(f"{MONITOR}/{device_id}", data=update)
        assert saved.status_code == 303
        assert saved.headers["location"] == MONITOR
        page = client.get(MONITOR)
        assert status["registration_number"] in page.text
        assert page.text.count('id="check-token"') == 1
        assert TOKEN not in page.text
        assert reveal(client, label="未保存", start_hour=0, enabled="yes").json() == {"token": TOKEN}
        assert client.cookies[KIOSK_DEVICE_COOKIE] == cookie
        assert kiosk_device_cookie_is_valid(cookie)
        assert client.get("/guardian/terminal/status").json()["registration_number"] == status["registration_number"]
        with Session(self.engine) as session:
            saved = session.exec(select(GuardianTerminalStatus)).one()
            assert saved.device_id == device_id
            assert (saved.label, saved.monitoring_enabled, saved.start_hour, saved.end_hour) == ("東玄関", False, 8, 20)
