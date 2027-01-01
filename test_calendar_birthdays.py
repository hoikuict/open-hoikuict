import unittest
from datetime import date, datetime
from unittest.mock import patch

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlmodel import SQLModel, Session, select

import calendar_birthday_service as birthdays
import routers.calendar as calendar
import test_calendar_feature as existing
from auth import Role
from csrf import CsrfTokenMiddleware, verify_csrf
from models import (
    CalendarBirthdayPreference, CalendarUserPreference, Child, ChildStatus,
    Classroom, Event, NotificationJob, RecurrenceRule, Reminder, User,
)
from testing_helpers import authenticate_mock_staff


class CalendarBirthdayTests(unittest.TestCase):
    def setUp(self):
        self.fixture = existing.CalendarFeatureTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.client, self.engine = self.fixture.client, self.fixture.engine
        self.fixture._login(self.fixture.user_a_id)
        with Session(self.engine) as db:
            room = Classroom(name="見本クラス")
            db.add(room)
            db.flush()
            for number, name, birth, status in [
                (1, "あおい", date(2023, 12, 8), ChildStatus.enrolled),
                (2, "うるう", date(2024, 2, 29), ChildStatus.enrolled),
                (3, "退園", date(2023, 12, 8), ChildStatus.withdrawn),
                (4, "卒園", date(2023, 12, 8), ChildStatus.graduated),
                (5, "年明け", date(2023, 1, 5), ChildStatus.enrolled),
            ]:
                db.add(Child(id=number, last_name="見本", first_name=name,
                    last_name_kana="みほん", first_name_kana=name, birth_date=birth,
                    enrollment_date=date(2026, 4, 1), status=status, classroom_id=room.id))
            db.add(Event(calendar_id=self.fixture.shared_calendar_id,
                created_by_user_id=self.fixture.user_a_id, title="通常の予定",
                start_at=datetime(2026, 12, 8, 1), end_at=datetime(2026, 12, 8, 2),
                timezone="Asia/Tokyo"))
            db.commit()

    def page(self, mode="month", anchor="2026-12-08"):
        response = self.client.get("/calendar", params={"mode": mode, "date": anchor})
        self.assertEqual(response.status_code, 200)
        return response.text

    def toggle(self, visible, **extra):
        return self.client.post("/calendar/birthdays/visibility", data={
            "is_visible": str(visible).lower(), "mode": "month", "anchor_date": "2026-12-08", **extra})

    def test_current_enrollment_all_views_and_no_event_side_effects(self):
        with Session(self.engine) as db:
            before = {model.__name__: list(db.exec(select(model)).all())
                      for model in (Event, Reminder, NotificationJob, RecurrenceRule)}
        for mode in ("month", "week", "day"):
            html = self.page(mode)
            self.assertIn("見本 あおい（3歳）", html)
            self.assertNotIn("見本 退園", html)
            self.assertNotIn("見本 卒園", html)
            self.assertIn("通常の予定", html)
            self.assertLess(html.index("見本 あおい（3歳）"), html.index("通常の予定"))
        with Session(self.engine) as db:
            self.assertEqual(db.exec(select(CalendarBirthdayPreference)).all(), [])
            for model in (Event, Reminder, NotificationJob, RecurrenceRule):
                self.assertEqual([r.id for r in db.exec(select(model)).all()], [r.id for r in before[model.__name__]])

    def test_current_status_is_used_in_past_and_future(self):
        # Historical/future dates do not infer enrollment from enrollment/withdrawal dates.
        self.assertIn("見本 あおい（1歳）", self.page(anchor="2024-12-08"))
        self.assertIn("見本 あおい（5歳）", self.page(anchor="2028-12-08"))
        self.assertNotIn("見本 あおい（", self.page(anchor="2023-12-08"))
        self.assertNotIn("見本 あおい（", self.page(anchor="2022-12-08"))

    def test_leap_day_dates_ages_and_year_boundary(self):
        self.assertIsNone(birthdays.birthday_in_year(None, 2027))
        self.assertIn("見本 うるう（3歳）", self.page("day", "2027-02-28"))
        self.assertNotIn("見本 うるう（", self.page("day", "2028-02-28"))
        self.assertIn("見本 うるう（4歳）", self.page("day", "2028-02-29"))
        detail = self.client.get("/calendar/birthdays/2?year=2027")
        self.assertIn("2027年02月28日", detail.text)
        self.assertIn("平年は2月28日", detail.text)
        leap = self.client.get("/calendar/birthdays/2?year=2028")
        self.assertIn("2028年02月29日", leap.text)
        self.assertNotIn("平年は2月28日", leap.text)
        with Session(self.engine) as db:
            result = birthdays.calendar_birthdays(db, self.fixture.user_a_id, date(2026,12,28), date(2027,1,6))
            self.assertEqual([(r["birthday"],r["age"]) for r in result["items"]], [(date(2027,1,5),4)])

    def test_visibility_persists_and_is_owned_by_authenticated_user(self):
        response = self.toggle(False, user_id=str(self.fixture.user_b_id))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("見本 あおい（", response.text)
        self.assertIn("通常の予定", response.text)
        self.assertIn("誕生日を非表示", self.page())
        with Session(self.engine) as db:
            self.assertFalse(db.get(CalendarBirthdayPreference, self.fixture.user_a_id).is_visible)
            self.assertIsNone(db.get(CalendarBirthdayPreference, self.fixture.user_b_id))
        self.fixture._login(self.fixture.user_b_id)
        self.assertIn("見本 あおい（3歳）", self.page())
        self.fixture._login(self.fixture.user_a_id)
        self.assertIn("見本 あおい（3歳）", self.toggle(True).text)

    def test_birthdays_independent_of_normal_calendar_visibility(self):
        with Session(self.engine) as db:
            for pref in db.exec(select(CalendarUserPreference)).all():
                pref.is_visible = False
                db.add(pref)
            db.commit()
        html = self.page()
        self.assertIn("見本 あおい（3歳）", html)
        self.assertNotIn("通常の予定", html)

    def test_roster_updates_and_stale_details(self):
        with Session(self.engine) as db:
            child = db.get(Child, 1)
            child.birth_date = date(2023,12,9)
            child.classroom_id = None
            db.add(child)
            db.commit()
        self.assertNotIn("見本 あおい（", self.page("day"))
        self.assertIn("見本 あおい（3歳）", self.page("day", "2026-12-09"))
        self.assertIn("未所属", self.client.get("/calendar/birthdays/1?year=2026").text)
        with Session(self.engine) as db:
            child = db.get(Child, 1)
            child.status = ChildStatus.withdrawn
            db.add(child)
            db.commit()
        self.assertNotIn("見本 あおい（", self.page())
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=2026").status_code, 404)
        with Session(self.engine) as db:
            db.delete(db.get(Child, 1)); db.commit()
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=2026").status_code, 404)

    def test_details_readonly_escaped_and_validated(self):
        with Session(self.engine) as db:
            child = db.get(Child, 1)
            child.first_name = '<script>alert("x")</script>'
            db.add(child); db.commit()
        html = self.client.get("/calendar/birthdays/1?year=2026").text
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<form', html)
        self.assertIn('href="/children/1"', html)
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=10000").status_code, 422)
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=2023").status_code, 404)
        self.assertEqual(self.client.post("/calendar/birthdays/1").status_code, 405)

    def test_readonly_staff_can_manage_own_visibility(self):
        with Session(self.engine) as db:
            user = db.get(User, self.fixture.user_b_id)
            user.staff_role = "view_only"
            db.add(user); db.commit()
        authenticate_mock_staff(self.client, role=Role.VIEW_ONLY, user_id=self.fixture.user_b_id)
        self.assertIn("見本 あおい（3歳）", self.page())
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=2026").status_code, 200)
        self.assertEqual(self.toggle(False).status_code, 200)

    def test_unauthenticated_and_inactive_users_cannot_access(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=2026").status_code, 401)
        self.assertEqual(self.toggle(False).status_code, 401)
        self.fixture._login(self.fixture.user_a_id)
        with Session(self.engine) as db:
            user = db.get(User, self.fixture.user_a_id)
            user.is_active = False
            db.add(user); db.commit()
        self.assertEqual(self.client.get("/calendar/birthdays/1?year=2026").status_code, 401)

    def test_roster_failure_keeps_normal_events_and_retry_recovers(self):
        with patch.object(birthdays, "enrolled_children_statement", side_effect=OperationalError("fixture", {}, Exception())):
            html = self.page()
        self.assertIn("読み込めませんでした", html)
        self.assertIn("通常の予定", html)
        self.assertNotIn("見本 あおい（", html)
        self.assertIn("見本 あおい（3歳）", self.page())

    def test_preference_failure_does_not_store_change(self):
        self.toggle(True)
        original = Session.commit
        def commit(db):
            if any(isinstance(row, CalendarBirthdayPreference) for row in db.dirty | db.new):
                raise OperationalError("fixture", {}, Exception())
            return original(db)
        with patch.object(Session, "commit", commit):
            self.assertEqual(self.toggle(False).status_code, 503)
        self.assertIn("見本 あおい（3歳）", self.page())

    def test_visibility_requires_csrf(self):
        app = FastAPI(dependencies=[Depends(verify_csrf)])
        app.add_middleware(CsrfTokenMiddleware)
        app.include_router(calendar.router)
        app.dependency_overrides = self.fixture.app.dependency_overrides.copy()
        with patch.dict("os.environ", {"HOIKUICT_CSRF_ENFORCE": "1"}), TestClient(app) as client:
            authenticate_mock_staff(client, user_id=self.fixture.user_a_id)
            client.get("/calendar?date=2026-12-08")
            self.assertEqual(client.post("/calendar/birthdays/visibility", data={"is_visible":"false"}).status_code, 403)
            response = client.post("/calendar/birthdays/visibility", data={"is_visible":"false"},
                headers={"X-CSRF-Token": client.cookies.get("hoikuict_csrf")})
            self.assertEqual(response.status_code, 200)

    def test_existing_schema_gets_preference_table_idempotently(self):
        # The application's SQLite startup uses metadata.create_all for new tables.
        CalendarBirthdayPreference.__table__.drop(self.engine)
        SQLModel.metadata.create_all(self.engine)
        self.toggle(False)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            self.assertFalse(db.get(CalendarBirthdayPreference, self.fixture.user_a_id).is_visible)
            self.assertEqual(len(db.exec(select(Child)).all()), 5)
            self.assertEqual(len(db.exec(select(Event)).all()), 1)
