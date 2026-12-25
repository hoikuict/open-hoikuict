"""Integration checks for the real bank-setting form. No disk or external services."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import test_billing_zengin as fixtures
from auth import Role, StaffUser
from billing_bank_service import BANK_FIELDS, bank_values, setting_issue, validate_bank_fields
from csrf import CsrfTokenMiddleware, verify_csrf
from models import BillingSetting, BillingSettingChangeLog, FamilyBillingProfile, ZenginExport
from routers import billing, zengin
from zengin_service import ZenginError, build_header_record

URL = "/billing/bank-setting"


class BankSettingFormTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"HOIKUICT_CSRF_ENFORCE": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.fixture = fixtures.BillingZenginTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.engine = self.fixture.engine
        self.user = StaffUser(role=Role.ADMIN, name="事務管理者", user_id=uuid4())
        app = FastAPI(dependencies=[Depends(verify_csrf)])
        app.add_middleware(CsrfTokenMiddleware)
        app.include_router(billing.router)
        app.include_router(zengin.router)

        def session():
            with Session(self.engine) as s:
                yield s

        app.dependency_overrides[billing.get_session] = session
        app.dependency_overrides[billing.get_current_staff_user] = lambda: self.user
        self.client = TestClient(app, base_url="https://testserver", follow_redirects=False)
        self.addCleanup(self.client.close)

    def form_data(self, **changes):
        page = self.client.get(URL)
        self.assertEqual(page.status_code, 200)
        ctx = page.context
        values = ctx["values"].copy() if ctx["has_setting"] else bank_values(fixtures.bank_setting())
        values.update(changes)
        return dict(values, version=ctx["version"], csrf_token=ctx["csrf_token"])

    def reviewed(self, **changes):
        data = self.form_data(**changes)
        page = self.client.post(URL + "/review", data=data)
        self.assertEqual(page.status_code, 200)
        self.assertIn("保存前", page.text)
        self.assertIn("保存後", page.text)
        self.assertTrue(page.context["review"])
        return dict(data, review_token=page.context["review_token"], verified="1")

    def test_admin_only_csrf_and_no_private_data_in_readonly_views(self):
        data = self.reviewed()
        self.assertEqual(self.client.post(URL + "/save", data=dict(data, csrf_token="")).status_code, 403)
        self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 303)
        for role in (Role.VIEW_ONLY, Role.CAN_EDIT):
            self.user = StaffUser(role=role, name="担当", user_id=uuid4())
            self.assertEqual(self.client.get(URL).status_code, 403)
            for action in ("modify", "review", "save"):
                self.assertEqual(self.client.post(URL + "/" + action, data=data).status_code, 403)
            dashboard = self.client.get("/billing/").text
            self.assertNotIn(URL, dashboard)
            for key in ("collector_code", "collector_name_kana", "collector_account_number"):
                self.assertNotIn(data[key], dashboard)

    def test_registration_is_explicit_verified_audited_and_not_cached(self):
        page = self.client.get(URL)
        self.assertIn("no-store", page.headers["cache-control"])
        self.assertNotIn("cdn.tailwindcss.com", page.text)
        self.assertNotIn("架空の記入例", page.text)
        self.assertEqual(len(page.context["fields"]), 11)
        for field in BANK_FIELDS:
            self.assertIn(f'name="{field.key}"', page.text)
        data = self.reviewed(withdrawal_bank_name_kana="", withdrawal_branch_name_kana="")
        edit = self.client.post(URL + "/modify", data=data)
        self.assertFalse(edit.context["review"])
        self.assertIn('value="0063579"', edit.text)
        self.assertNotIn('name="verified"', edit.text)
        denied = self.client.post(URL + "/save", data=dict(data, verified=""))
        self.assertEqual(denied.status_code, 400)
        self.assertNotIn('checked="checked"', denied.text)
        with Session(self.engine) as session:
            self.assertIsNone(session.exec(select(BillingSetting)).first())
            self.assertIsNone(session.exec(select(BillingSettingChangeLog)).first())
        response = self.client.post(URL + "/save", data=data)
        self.assertEqual(response.status_code, 303)
        self.assertNotIn(data["collector_account_number"], response.headers["location"])
        with Session(self.engine) as session:
            setting = session.exec(select(BillingSetting)).one()
            self.assertEqual(setting_issue(setting), "")
            self.assertEqual(setting.collector_account_number, "0063579")
            self.assertEqual(setting.file_encoding, "cp932")
            self.assertEqual(setting.code_type, "0")
            log = session.exec(select(BillingSettingChangeLog)).one()
            self.assertEqual(log.changed_by_user_id, self.user.user_id)
            self.assertEqual(log.changed_by_name_snapshot, self.user.name)
            self.assertEqual(log.changed_at, setting.verified_at)
            self.assertEqual(set(log.changed_fields), {f.key for f in BANK_FIELDS})
            self.assertNotIn("0063579", str(log))
        dashboard = self.client.get("/billing/")
        self.assertIn("•••3579", dashboard.text)
        self.assertNotIn("0063579", dashboard.text)
        self.assertIn("照合済み", dashboard.text)

    def test_tampered_unreviewed_expired_cross_user_or_stale_form(self):
        data = self.reviewed()
        for replacement in ({"review_token": ""}, {"review_token": "あ"},
                            {"collector_code": "0011223344"}, {"collector_account_number": "0012345"}):
            result = self.client.post(URL + "/save", data=dict(data, **replacement))
            self.assertEqual(result.status_code, 409)
        with patch("routers.billing_bank.time", return_value=1):
            self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 409)
        original = self.user
        self.user = StaffUser(role=Role.ADMIN, name="園長", user_id=uuid4())
        self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 409)
        self.user = original
        self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 303)
        self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 409)
        old = self.reviewed(collector_code="0011223344")
        new = self.reviewed(collector_code="9911223344")
        self.assertEqual(self.client.post(URL + "/save", data=new).status_code, 303)
        conflict = self.client.post(URL + "/save", data=old)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.context["values"]["collector_code"], "0011223344")
        self.assertEqual(conflict.context["original"]["collector_code"], "9911223344")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(BillingSetting)).one().collector_code, "9911223344")
            logs = session.exec(select(BillingSettingChangeLog).order_by(BillingSettingChangeLog.id)).all()
            self.assertEqual(len(logs), 2)
            self.assertEqual(logs[-1].changed_fields, ["collector_code"])

    def test_form_errors_keep_input_and_block_all_legacy_fields_and_mock(self):
        data = self.form_data(
            facility_name="open-hoikuict テスト園", collector_code="1234567890",
            collector_name_kana="HOIKU", withdrawal_bank_name_kana="BANK",
            withdrawal_branch_name_kana="BRANCH", collector_account_number="1234567",
        )
        page = self.client.post(URL + "/review", data=data)
        self.assertEqual(page.status_code, 400)
        self.assertEqual(len(page.context["errors"]), 6)
        self.assertIn('value="1234567890"', page.text)
        self.assertFalse(page.context["review"])
        self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 400)
        values = bank_values(fixtures.bank_setting())
        self.assertFalse(validate_bank_fields(values))
        for key, invalid in (
            ("collector_code", "1"), ("collector_code", "１２３４５６７８９０"),
            ("collector_name_kana", "あ"), ("collector_name_kana", "A" * 41),
            ("withdrawal_branch_name_kana", "ｱ" * 16), ("withdrawal_bank_name_kana", " "),
            ("collector_account_type", "3"), ("customer_number_facility_code", "01"),
            ("withdrawal_bank_code", "１234"), ("withdrawal_branch_code", "1"),
            ("collector_account_number", "00123"), ("line_separator", "LF"),
        ):
            self.assertIn(key, validate_bank_fields({**values, key: invalid}))
        self.assertTrue(validate_bank_fields(dict(values, collector_code="0742186395",
                                                  collector_account_number="0035824")))
        self.assertFalse(validate_bank_fields(dict(values, collector_name_kana="ｱ" * 40,
                                                   withdrawal_bank_name_kana="ｱ" * 15)))

    def test_header_builder_never_formats_test_or_unverified_data(self):
        from datetime import date
        for code in ("1234567890", "0218640379"):
            setting = fixtures.bank_setting()
            setting.collector_code = code
            with self.assertRaises(ZenginError):
                build_header_record(setting, date(2027, 1, 27))

    def test_legacy_reverification_audit_and_account_change_do_not_rewrite_history(self):
        cycle_id, _ = self.fixture._seed_exportable_claim()
        with Session(self.engine) as session:
            setting = session.exec(select(BillingSetting)).one()
            setting.verified_at = setting.verified_by = setting.verification_digest = None
            session.commit()
        self.assertIn("未照合", self.client.get(URL).text)
        data = self.reviewed()
        self.assertEqual(self.client.post(URL + "/save", data=data).status_code, 303)
        csrf = {"csrf_token": data["csrf_token"]}
        result = self.client.post(f"/billing/zengin/{cycle_id}/create", data=csrf)
        self.assertEqual(result.status_code, 200)
        url = "/billing/zengin/exports/" + str(result.json()["id"]) + "/download"
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        self.assertIn(b"0063579", first.content)
        changed = self.reviewed(customer_number_facility_code="080", collector_account_number="0102924",
                                collector_account_type="2", line_separator="NONE")
        self.assertEqual(self.client.post(URL + "/save", data=changed).status_code, 303)
        self.assertIn("作成時の園設定は現在と異なります", self.client.get("/billing/").text)
        self.assertEqual(self.client.get(url).content, first.content)
        with Session(self.engine) as session:
            self.assertTrue(session.exec(select(FamilyBillingProfile)).one().customer_number.startswith("001"))
            self.assertEqual(session.exec(select(ZenginExport)).one().settings_snapshot["collector_account_number"], "0063579")
            self.assertEqual(session.exec(select(BillingSettingChangeLog)).first().changed_fields, [])

    def test_multiple_facilities_are_not_overwritten(self):
        with Session(self.engine) as session:
            session.add_all([fixtures.bank_setting(), fixtures.bank_setting("002")])
            session.commit()
        self.assertEqual(self.client.post(URL + "/review", data=self.form_data()).status_code, 409)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(BillingSetting)).all()), 2)

    def test_failed_commit_leaves_setting_and_audit_intact(self):
        data = self.reviewed()
        with patch.object(Session, "commit", side_effect=RuntimeError("stop")):
            with self.assertRaises(RuntimeError):
                self.client.post(URL + "/save", data=data)
        with Session(self.engine) as session:
            self.assertIsNone(session.exec(select(BillingSetting)).first())
            self.assertIsNone(session.exec(select(BillingSettingChangeLog)).first())
