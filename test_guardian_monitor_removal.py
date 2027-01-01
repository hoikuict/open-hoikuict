"""Exercise the guardian monitor with independent staff and kiosk browsers."""
import os
import unittest
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

import auth
import child_records.models  # noqa: F401
import database
from csrf import CSRF_COOKIE_NAME
from kiosk_security import KIOSK_DEVICE_COOKIE
from models import AttendanceRecord, Child, Classroom, User
from routers import guardian, staff_portal
from test_guardian_token import MONITOR, TEST_ENV, TOKEN, create_test_app, login
from time_utils import local_today, utc_now


class MonitorForm(HTMLParser):
    """Read the controls actually presented for a registration number."""

    def __init__(self, html, number):
        super().__init__()
        self.number = number
        self.actions = []
        self.inputs = {}
        self.selected = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.selected = self.number in attrs.get("aria-label", "")
            if self.selected:
                self.actions.append(attrs["action"])
        elif self.selected and tag == "input" and "name" in attrs:
            self.inputs[attrs["name"]] = attrs

    def handle_endtag(self, tag):
        if tag == "form":
            self.selected = False


class GuardianMonitorRemovalTests(unittest.TestCase):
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
        self.app = create_test_app()
        self.app.include_router(staff_portal.router)
        self.admin = self.browser()
        self.admin.cookies.set(auth.LOCAL_STAFF_SESSION_COOKIE, result.session_token)
        self.assertEqual(self.admin.get(MONITOR).status_code, 200)

    def browser(self):
        return self.enterContext(TestClient(self.app, base_url="https://testserver", follow_redirects=False))

    def post(self, client, path, **data):
        return client.post(path, headers={"X-CSRF-Token": client.cookies[CSRF_COOKIE_NAME]}, data=data)

    def register(self, label, *, enabled=True, start=0, end=24):
        kiosk = self.browser()
        self.assertEqual(kiosk.get("/guardian/terminal").status_code, 200)
        self.assertEqual(self.post(kiosk, "/guardian/activate", kiosk_token=TOKEN).status_code, 303)
        number = kiosk.get("/guardian/terminal/status").json()["registration_number"]
        page = self.admin.get(MONITOR)
        [path] = MonitorForm(page.text, number).actions
        self.assertIn(f'data-url="{path}/remove"', page.text)
        saved = self.post(self.admin, path, label=label, enabled="yes" if enabled else "",
                          start_hour=start, end_hour=end)
        self.assertEqual(saved.status_code, 303)
        return kiosk, path, number

    def remove(self, path):
        response = self.post(self.admin, path + "/remove")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"removed": True})

    def test_only_selected_unresponsive_device_disappears_from_list_home_and_alert(self):
        kiosk, path, number = self.register("旧玄関端末")
        other, _, other_number = self.register("別棟の端末")
        locations = (MONITOR, "/", MONITOR + "/alert")
        with patch("terminal_monitor_service.utc_now", return_value=utc_now() + timedelta(minutes=3)):
            for location in locations:
                before = self.admin.get(location)
                self.assertEqual(before.status_code, 200)
                self.assertIn("旧玄関端末", before.text)
                self.assertIn("別棟の端末", before.text)
            self.remove(path)
            for location in locations:
                after = self.admin.get(location)
                self.assertEqual(after.status_code, 200)
                self.assertNotIn("旧玄関端末", after.text)
                self.assertNotIn(number, after.text)
                self.assertIn("別棟の端末", after.text)
        self.assertEqual(other.get("/guardian/terminal/status").json()["registration_number"], other_number)
        self.assertNotIn(number, self.admin.get(MONITOR).text)
        self.assertEqual(kiosk.get("/guardian/terminal/status").json()["registration_number"], number)
        self.assertNotIn("旧玄関端末", self.admin.get(MONITOR + "/alert").text)
        with patch("terminal_monitor_service.utc_now", return_value=utc_now() + timedelta(minutes=3)):
            self.assertIn("旧玄関端末", self.admin.get(MONITOR + "/alert").text)

    def test_next_heartbeat_restores_same_device_and_disabled_monitor_settings(self):
        kiosk, path, number = self.register("持ち出し用端末", enabled=False, start=8, end=21)
        cookie = kiosk.cookies[KIOSK_DEVICE_COOKIE]
        self.remove(path)
        self.assertNotIn(number, self.admin.get(MONITOR).text)
        for _ in range(2):
            status = kiosk.get("/guardian/terminal/status")
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()["registration_number"], number)
            self.assertEqual(status.json()["label"], "持ち出し用端末")
        self.assertEqual(kiosk.cookies[KIOSK_DEVICE_COOKIE], cookie)
        page = self.admin.get(MONITOR)
        self.assertIn(number, page.text)
        form = MonitorForm(page.text, number)
        self.assertEqual(form.actions, [path])
        self.assertNotIn("checked", form.inputs["enabled"])
        self.assertEqual(form.inputs["start_hour"]["value"], "8")
        self.assertEqual(form.inputs["end_hour"]["value"], "21")
        self.remove(path)

    def test_missing_and_already_removed_devices_reject_removal_and_stale_edits(self):
        kiosk, path, number = self.register("保持する名前")
        self.remove(path)
        for unavailable in (path, MONITOR + "/" + "0" * 32):
            self.assertEqual(self.post(self.admin, unavailable + "/remove").status_code, 404)
            stale = self.post(self.admin, unavailable, label="古い画面", start_hour=8, end_hour=18)
            self.assertEqual(stale.status_code, 404)
        self.assertNotIn(number, self.admin.get(MONITOR).text)
        self.assertEqual(kiosk.get("/guardian/terminal/status").json()["label"], "保持する名前")

    def test_removal_requires_post_and_csrf(self):
        _, path, number = self.register("確認用端末")
        url = path + "/remove"
        self.assertEqual(self.admin.get(url).status_code, 405)
        self.assertEqual(self.admin.post(url).status_code, 403)
        self.assertEqual(self.admin.post(url, headers={"X-CSRF-Token": "invalid"}).status_code, 403)
        self.assertIn(number, self.admin.get(MONITOR).text)

    def test_kiosk_without_staff_session_and_demoted_staff_cannot_remove(self):
        kiosk, path, number = self.register("権限確認端末")
        self.assertEqual(self.post(kiosk, path + "/remove").status_code, 401)
        with Session(self.engine) as session:
            for role in ("can_edit", "view_only"):
                session.get(User, self.admin_id).staff_role = role
                session.commit()
                self.assertEqual(self.post(self.admin, path + "/remove").status_code, 403)
            session.get(User, self.admin_id).staff_role = "admin"
            session.commit()
        self.assertIn(number, self.admin.get(MONITOR).text)

    def test_removal_preserves_in_progress_check_in_and_saved_attendance(self):
        kiosk, path, number = self.register("打刻確認端末")
        today = local_today()
        self.enterContext(patch.object(guardian, "local_naive_now", return_value=datetime.combine(today, time(8))))
        with Session(self.engine) as session:
            room = Classroom(name="打刻確認組")
            session.add(room)
            session.flush()
            child = Child(last_name="端末", first_name="確認", last_name_kana="タンマツ", first_name_kana="カクニン",
                          birth_date=date(2022, 4, 1), enrollment_date=date(2025, 4, 1), classroom_id=room.id)
            session.add(child)
            session.commit()
            child_path = f"/guardian/child/{child.id}"
            data = {"date": today.isoformat(), "class_id": room.id}
        draft = self.post(kiosk, child_path + "/check-in", **data)
        self.assertEqual(draft.status_code, 200)
        self.remove(path)
        saved = self.post(kiosk, child_path + "/pickup/commit", **data,
                          revision=draft.context["pickup_revision"], arrival_token=draft.context["arrival_token"],
                          planned_pickup_time="17:00", pickup_person="母", snack_required="0")
        self.assertEqual(saved.status_code, 200)
        self.assertNotIn(number, self.admin.get(MONITOR).text)
        self.assertEqual(kiosk.get("/guardian/terminal/status").json()["registration_number"], number)
        self.remove(path)
        with Session(self.engine) as session:
            record = session.exec(select(AttendanceRecord)).one()
            self.assertIsNotNone(record.check_in_at)
            self.assertEqual(record.pickup_person, "母")
