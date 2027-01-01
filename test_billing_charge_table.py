"""Concurrent browser forms against an isolated, synthetic billing month."""
import unittest
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from auth import Role, StaffUser
from models import BillingClaim, BillingCycle, BillingCycleStatus, Child, ChildStatus, Family
from routers import billing


class ChargeTableTests(unittest.TestCase):
    path = "/billing/cycles/1/child-charges"
    meal = "amount_monthly_meal_1"
    photo = "amount_temp_photo_2"

    def setUp(self):
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(BillingCycle(id=1, year_month="2026-01", period_start=date(2026, 1, 1),
                                     period_end=date(2026, 1, 31), withdrawal_date=date(2026, 2, 10),
                                     status=BillingCycleStatus.draft))
            for number in (1, 2):
                session.add(Family(id=number, family_name=f"見本{number}"))
                session.add(Child(id=number, family_id=number, last_name="見本", first_name=f"園児{number}",
                                  last_name_kana="ミホン", first_name_kana=str(number), birth_date=date(2022, 4, 1),
                                  enrollment_date=date(2024, 4, 1), status=ChildStatus.enrolled))
            session.commit()

        def test_session():
            with Session(self.engine) as session:
                yield session

        app = FastAPI()
        app.include_router(billing.router)
        app.dependency_overrides[billing.get_session] = test_session
        app.dependency_overrides[billing.get_current_staff_user] = lambda: StaffUser(role=Role.CAN_EDIT, name="見本")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def form(self):
        return {"charge_baseline": self.client.get(self.path).context["charge_baseline"]}

    def save(self, data, status=303):
        response = self.client.post(self.path + "/table", data=data, follow_redirects=False)
        self.assertEqual(response.status_code, status)
        return response

    def totals(self):
        with Session(self.engine) as session:
            return {c.family_id: c.total_amount for c in session.exec(select(BillingClaim))}

    def test_untouched_blank_or_old_value_does_not_undo_another_save_or_deletion(self):
        other = self.form()
        self.save({**self.form(), self.meal: "1200"})
        self.save({**other, self.meal: "", self.photo: "450"})
        self.assertEqual(self.totals(), {1: 1200, 2: 450})
        other = self.form()
        self.save({**self.form(), self.meal: ""})
        self.save({**other, self.meal: "1200", self.photo: "600"})
        self.assertEqual(self.totals(), {1: 0, 2: 600})

    def test_conflict_is_atomic_until_current_amount_is_explicitly_reviewed(self):
        self.save({**self.form(), self.meal: "1200"})
        other = {**self.form(), self.meal: "", self.photo: "450"}
        self.save({**self.form(), self.meal: "800"})
        conflict = self.save(other, 409)
        self.assertIn('data-use-latest="800"', conflict.text)
        self.assertIn("data-billing-unsaved", conflict.text)
        self.assertEqual(self.totals(), {1: 800})
        other["charge_baseline"] = conflict.context["charge_baseline"]
        self.save(other, 409)
        self.save({**self.form(), self.meal: "700"})
        other["confirm_" + self.meal] = "800"
        self.save(other, 409)
        self.assertEqual(self.totals(), {1: 700})
        other["confirm_" + self.meal] = "700"
        self.save(other)
        self.assertEqual(self.totals(), {1: 0, 2: 450})

    def test_invalid_entry_keeps_other_edits_and_still_detects_a_later_conflict(self):
        invalid = self.save({**self.form(), self.meal: "1200", self.photo: "12.5"}, 400)
        self.assertIn("data-billing-unsaved", invalid.text)
        self.assertIn('aria-describedby="error-' + self.photo + '"', invalid.text)
        self.assertEqual(invalid.context["table_rows"][0]["amounts"]["monthly_meal"], "1200")
        self.assertEqual(self.totals(), {})
        self.save({**self.form(), self.meal: "800"})
        correction = {"charge_baseline": invalid.context["charge_baseline"], self.meal: "1200", self.photo: "450"}
        self.save(correction, 409)
        self.save({**correction, self.meal: "800"})
        self.assertEqual(self.totals(), {1: 800, 2: 450})

    def test_changed_mind_after_conflict_can_delete_even_if_originally_blank(self):
        mine = {**self.form(), self.meal: "1200"}
        self.save({**self.form(), self.meal: "800"})
        response = self.save(mine, 409)
        mine.update({"charge_baseline": response.context["charge_baseline"], self.meal: ""})
        self.save(mine, 409)
        self.save({**self.form(), self.meal: "900"})
        self.save({**mine, "confirm_" + self.meal: "800"}, 409)
        self.assertEqual(self.totals(), {1: 900})
        self.save({**mine, "confirm_" + self.meal: "900"})
        self.assertEqual(self.totals(), {1: 0})

    def test_old_or_invalid_form_cannot_clear_existing_amounts(self):
        self.save({**self.form(), self.meal: "1200"})
        for data in ({}, {"charge_baseline": "[]"}, {"charge_baseline": "bad"}):
            response = self.save({**data, self.meal: ""}, 409)
            self.assertIn("最新の表を開き直す", response.text)
        self.assertEqual(self.totals(), {1: 1200})

    def test_return_month_survives_detail_validation_and_correction(self):
        query = "?return_month=2026-01"
        self.assertIn(self.path + "/1" + query, self.client.get(self.path + query).text)
        self.assertIn(self.path + query + "#billing-child-1", self.client.get(self.path + "/1" + query).text)
        self.assertNotIn("return_month=", self.client.get(self.path + "/1?return_month=bad").text)
        data = {**self.form(), "return_month": "2026-01", self.meal: "1.5"}
        error = self.save(data, 400)
        self.assertIn("転送確認へ戻る", error.text)
        success = self.save({**data, self.meal: "200"})
        self.assertIn("/extended-care-fees/billing-transfer?month=2026-01", success.headers["location"])
