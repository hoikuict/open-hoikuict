import unittest
from datetime import date, datetime
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from auth import Role, StaffUser
from extended_care_fee_service import (
    adjust_charge,
    calculate_charge,
    charge_revision,
    recalculate_attendance_charge,
    recalculate_period,
)
from models import (
    AttendanceRecord,
    Child,
    ChildStatus,
    Classroom,
    ExtendedCareCharge,
    ExtendedCareChargeStatus,
    ExtendedCareFeeRule,
)
import routers.attendance as attendance_module
import routers.extended_care_fees as extended_care_fees_module


class ExtendedCareFeeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)

        self.app = FastAPI()
        self.app.include_router(attendance_module.router)
        self.app.include_router(extended_care_fees_module.router)

        def override_get_session():
            with Session(self.engine) as session:
                yield session

        self.current_user = StaffUser(role=Role.CAN_EDIT, name="料金担当")

        def override_get_current_staff_user():
            return self.current_user

        self.app.dependency_overrides[attendance_module.get_session] = override_get_session
        self.app.dependency_overrides[extended_care_fees_module.get_session] = override_get_session
        self.app.dependency_overrides[attendance_module.get_current_staff_user] = override_get_current_staff_user
        self.app.dependency_overrides[
            extended_care_fees_module.get_current_staff_user
        ] = override_get_current_staff_user
        self.client = TestClient(self.app)

        with Session(self.engine) as session:
            classroom = Classroom(name="ひよこ組", display_order=1)
            session.add(classroom)
            session.flush()
            child = Child(
                last_name="田中",
                first_name="太郎",
                last_name_kana="タナカ",
                first_name_kana="タロウ",
                birth_date=date(2021, 4, 1),
                enrollment_date=date(2024, 4, 1),
                status=ChildStatus.enrolled,
                classroom_id=classroom.id,
            )
            rule = ExtendedCareFeeRule(
                name="標準延長保育料",
                effective_from=date(2026, 1, 1),
                start_time="18:00",
                grace_minutes=5,
                rounding_minutes=15,
                unit_price=100,
                is_active=True,
            )
            session.add(child)
            session.add(rule)
            session.commit()
            self.child_id = child.id
            self.rule_id = rule.id

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def _rule(self):
        with Session(self.engine) as session:
            return session.get(ExtendedCareFeeRule, self.rule_id)

    def test_calculates_by_grace_and_rounding_unit(self):
        rule = self._rule()
        examples = [
            (datetime(2026, 3, 2, 18, 4), 0, 0),
            (datetime(2026, 3, 2, 18, 6), 15, 100),
            (datetime(2026, 3, 2, 18, 20), 15, 100),
            (datetime(2026, 3, 2, 18, 21), 30, 200),
        ]

        for checkout_at, expected_minutes, expected_amount in examples:
            record = AttendanceRecord(
                child_id=self.child_id,
                attendance_date=date(2026, 3, 2),
                check_out_at=checkout_at,
            )
            computed = calculate_charge(record, rule)
            self.assertEqual(computed.extended_minutes, expected_minutes)
            self.assertEqual(computed.auto_amount, expected_amount)

    def test_checkout_creates_extended_care_charge(self):
        with Session(self.engine) as session:
            session.add(
                AttendanceRecord(
                    child_id=self.child_id,
                    attendance_date=date(2026, 3, 2),
                    check_in_at=datetime(2026, 3, 2, 9, 0),
                )
            )
            session.commit()

        with patch.object(
            attendance_module,
            "local_naive_now",
            return_value=datetime(2026, 3, 2, 18, 6),
        ):
            response = self.client.post(
                f"/attendance/{self.child_id}/check-out",
                data={"date": "2026-03-02"},
                follow_redirects=False,
            )

        self.assertEqual(response.status_code, 303)
        with Session(self.engine) as session:
            charge = session.exec(select(ExtendedCareCharge)).one()
            self.assertEqual(charge.final_amount, 100)
            self.assertEqual(charge.extended_minutes, 15)
            self.assertEqual(charge.status, ExtendedCareChargeStatus.draft)

    def test_manual_adjusted_charge_is_not_overwritten_by_normal_recalculation(self):
        with Session(self.engine) as session:
            record = AttendanceRecord(
                child_id=self.child_id,
                attendance_date=date(2026, 3, 2),
                check_in_at=datetime(2026, 3, 2, 9, 0),
                check_out_at=datetime(2026, 3, 2, 18, 21),
            )
            session.add(record)
            session.flush()
            charge = recalculate_attendance_charge(session, record)
            adjust_charge(charge, 50, "園判断の加算", "料金担当")
            session.add(charge)
            session.commit()
            charge_id = charge.id

        with Session(self.engine) as session:
            record = session.exec(select(AttendanceRecord)).one()
            record.check_out_at = datetime(2026, 3, 2, 18, 45)
            session.add(record)
            recalculate_attendance_charge(session, record)
            session.commit()

            charge = session.get(ExtendedCareCharge, charge_id)
            self.assertEqual(charge.status, ExtendedCareChargeStatus.manual_adjusted)
            self.assertEqual(charge.auto_amount, 200)
            self.assertEqual(charge.final_amount, 250)

    def test_monthly_screen_and_csv_show_summary(self):
        with Session(self.engine) as session:
            record = AttendanceRecord(
                child_id=self.child_id,
                attendance_date=date(2026, 3, 2),
                check_in_at=datetime(2026, 3, 2, 9, 0),
                check_out_at=datetime(2026, 3, 2, 18, 6),
            )
            session.add(record)
            session.flush()
            recalculate_attendance_charge(session, record)
            session.commit()

        response = self.client.get("/extended-care-fees/?month=2026-03")
        self.assertEqual(response.status_code, 200)
        html = response.text
        self.assertIn("田中 太郎", html)
        self.assertIn("100 円", html)
        self.assertIn("要確認", html)

        csv_response = self.client.get("/extended-care-fees/export.csv?month=2026-03")
        self.assertEqual(csv_response.status_code, 200)
        csv_text = csv_response.content.decode("utf-8-sig")
        self.assertIn("対象月,園児ID,園児名,園児名カナ,クラス", csv_text)
        self.assertIn("2026-03", csv_text)
        self.assertIn("田中 太郎", csv_text)
        self.assertIn(",100,0,100,1", csv_text)

    def _fee_revision(self, day=2):
        with Session(self.engine) as session:
            record = AttendanceRecord(
                child_id=self.child_id,
                attendance_date=date(2026, 3, day),
                check_in_at=datetime(2026, 3, day, 9, 0),
                check_out_at=datetime(2026, 3, day, 18, 34),
            )
            session.add(record)
            session.flush()
            charge = recalculate_attendance_charge(session, record)
            session.commit()
            return charge.id, charge_revision(charge)

    def test_exclusion_wins_against_stale_adjustment_and_confirmation(self):
        key, rev = self._fee_revision()
        url = f"/extended-care-fees/{key}"
        response = self.client.post(
            url + "/exclude", data={"revision": rev, "exclusion_reason": "免除"}, follow_redirects=False
        )
        self.assertEqual(response.status_code, 303)
        for action in ("adjust", "confirm", "exclude"):
            result = self.client.post(
                url + "/" + action,
                data={"revision": rev, "adjustment_amount": "50", "adjustment_reason": "追加分"},
                follow_redirects=False,
            )
            self.assertEqual(result.status_code, 409)
        with Session(self.engine) as session:
            charge = session.get(ExtendedCareCharge, key)
            self.assertEqual(charge.status, ExtendedCareChargeStatus.excluded)
            self.assertEqual((charge.final_amount, charge.adjustment_reason), (0, "免除"))

    def test_stale_review_cannot_confirm_a_changed_amount(self):
        key, rev = self._fee_revision()
        url = f"/extended-care-fees/{key}"
        self.assertEqual(self.client.post(
            url + "/adjust",
            data={"revision": rev, "adjustment_amount": "240", "adjustment_reason": "加算"},
            follow_redirects=False,
        ).status_code, 303)
        self.current_user = StaffUser(role=Role.CAN_EDIT, name="確認者")
        for data in ({"revision": rev}, {}):
            self.assertEqual(self.client.post(url + "/confirm", data=data).status_code, 409)
        with Session(self.engine) as session:
            charge = session.get(ExtendedCareCharge, key)
            self.assertEqual(charge.confirmed_by, "料金担当")
            self.assertEqual(charge.final_amount, 440)
            self.assertEqual(charge.status, ExtendedCareChargeStatus.manual_adjusted)

    def test_invalid_adjustment_does_not_change_revision_and_can_retry(self):
        key, rev = self._fee_revision()
        url = f"/extended-care-fees/{key}/adjust"
        for amount, reason in (("-60", "　"), ("12345678901234567890", "過大"),
                               ("2147483647", "過大"), ("-2147483648", "過大"), ("0.5", "端数")):
            data = {"revision": rev, "adjustment_amount": amount, "adjustment_reason": reason}
            self.assertEqual(self.client.post(url, data=data).status_code, 400)
        response = self.client.post(
            url, data={"revision": rev, "adjustment_amount": "-60", "adjustment_reason": "減額"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        with Session(self.engine) as session:
            self.assertEqual(session.get(ExtendedCareCharge, key).final_amount, 140)

    def test_review_link_keeps_month_child_and_class(self):
        _, rev = self._fee_revision()
        page = self.client.get("/extended-care-fees/?month=2026-03&classroom_id=1&child_name=田中&unconfirmed_only=1")
        self.assertIn('name="revision" value="' + rev + '"', page.text)
        self.assertIn('href="/extended-care-fees/?month=2026-03&amp;classroom_id=1&amp;child_name=%E7%94%B0%E4%B8%AD"', page.text)


    def test_confirm_redirect_keeps_operated_child_details_open(self):
        with Session(self.engine) as session:
            record = AttendanceRecord(
                child_id=self.child_id,
                attendance_date=date(2026, 3, 2),
                check_in_at=datetime(2026, 3, 2, 9, 0),
                check_out_at=datetime(2026, 3, 2, 18, 6),
            )
            session.add(record)
            session.flush()
            charge = recalculate_attendance_charge(session, record)
            session.commit()
            charge_id = charge.id
            rev = charge_revision(charge)

        response = self.client.post(
            f"/extended-care-fees/{charge_id}/confirm",
            data={
                "revision": rev,
                "return_url": "/extended-care-fees/?month=2026-03",
                "open_child_id": str(self.child_id),
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn(f"open_child_id={self.child_id}", response.headers["location"])
        self.assertTrue(
            response.headers["location"].endswith(
                f"#extended-care-child-{self.child_id}"
            )
        )

        reopened = self.client.get(response.headers["location"])
        self.assertEqual(reopened.status_code, 200)
        self.assertIn("<details open>", reopened.text)

    def test_unconfirmed_filter_shows_flat_review_queue(self):
        with Session(self.engine) as session:
            for day, checkout_hour, checkout_minute in [(2, 18, 6), (3, 18, 21)]:
                target_date = date(2026, 3, day)
                record = AttendanceRecord(
                    child_id=self.child_id,
                    attendance_date=target_date,
                    check_in_at=datetime(2026, 3, day, 9, 0),
                    check_out_at=datetime(
                        2026, 3, day, checkout_hour, checkout_minute
                    ),
                )
                session.add(record)
                session.flush()
                recalculate_attendance_charge(session, record)
            session.commit()

        response = self.client.get(
            "/extended-care-fees/?month=2026-03&unconfirmed_only=1"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("要確認一覧", response.text)
        self.assertIn("2026-03-02", response.text)
        self.assertIn("2026-03-03", response.text)
        self.assertIn("js-inline-confirm", response.text)
        self.assertNotIn("日別明細 2 件", response.text)

    def test_settings_can_create_rule_and_reject_active_overlap(self):
        overlap_response = self.client.post(
            "/extended-care-fees/settings",
            data={
                "name": "重複ルール",
                "effective_from": "2026-02-01",
                "effective_to": "",
                "start_time": "18:30",
                "grace_minutes": "0",
                "rounding_minutes": "30",
                "unit_price": "200",
                "daily_cap_amount": "",
                "is_active": "1",
            },
        )
        self.assertEqual(overlap_response.status_code, 400)
        self.assertIn("適用期間が重複", overlap_response.text)

        create_response = self.client.post(
            "/extended-care-fees/settings",
            data={
                "name": "検証用無効ルール",
                "effective_from": "2026-02-01",
                "effective_to": "",
                "start_time": "18:30",
                "grace_minutes": "0",
                "rounding_minutes": "30",
                "unit_price": "200",
                "daily_cap_amount": "",
            },
            follow_redirects=False,
        )
        self.assertEqual(create_response.status_code, 303)
        with Session(self.engine) as session:
            rules = session.exec(select(ExtendedCareFeeRule)).all()
            self.assertEqual(len(rules), 2)
            created = [rule for rule in rules if rule.name == "検証用無効ルール"][0]
            self.assertFalse(created.is_active)

    def test_view_only_staff_cannot_export_or_recalculate(self):
        self.current_user = StaffUser(role=Role.VIEW_ONLY, name="閲覧担当")

        export_response = self.client.get("/extended-care-fees/export.csv?month=2026-03")
        self.assertEqual(export_response.status_code, 403)

        recalc_response = self.client.post(
            "/extended-care-fees/recalculate",
            data={"month": "2026-03"},
            follow_redirects=False,
        )
        self.assertEqual(recalc_response.status_code, 403)

    def test_recalculate_period_counts_only_changed_charges(self):
        with Session(self.engine) as session:
            record = AttendanceRecord(
                child_id=self.child_id,
                attendance_date=date(2026, 3, 2),
                check_in_at=datetime(2026, 3, 2, 9, 0),
                check_out_at=datetime(2026, 3, 2, 18, 6),
            )
            session.add(record)
            session.flush()
            recalculate_attendance_charge(session, record)
            session.commit()

            first_count = recalculate_period(session, date(2026, 3, 1), date(2026, 3, 31))
            record.check_out_at = datetime(2026, 3, 2, 18, 21)
            session.add(record)
            changed_count = recalculate_period(session, date(2026, 3, 1), date(2026, 3, 31))

        self.assertEqual(first_count, 0)
        self.assertEqual(changed_count, 1)


if __name__ == "__main__":
    unittest.main()
