"""Exercise contract registration against the in-memory billing test app."""
import unittest
from uuid import uuid4

from sqlmodel import Session, select

import test_billing_bank_setting as bank_form
from auth import Role, StaffUser
from billing_bank_service import bank_values, family_test_issue, setting_issue, verify_setting
from models import BillingSetting, BillingSettingChangeLog, FamilyBillingProfile, ZenginExport, ZenginExportStatus
from test_billing_zengin import bank_setting
from zengin_service import _settings_snapshot, create_zengin_export


URL = "/billing/bank-setting/contracts"


class ContractSettingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = bank_form.BankSettingFormTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = self.fixture.client
        self.engine = self.fixture.engine

    def data(self, key="new", **changes):
        page = self.client.get(f"{URL}/{key}?year_month=2026-04")
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page.headers["cache-control"])
        ctx = page.context
        self.assertEqual(len(ctx["fields"]), 22)
        for f in ctx["fields"]:
            self.assertIn(f'name="{f.key}"', page.text)
        values = {
            **bank_values(bank_setting()), "title": "ひかり直接", "provider": "ひかり銀行",
            "service": "bank", "format": "zengin", "new_code_policy": "standard", "target": "0005", "year_month": "2026-04",
            "start": "2026-04", "end": "", "date": "2026-05-27", "deadline": "2026-05-13",
            "version": ctx["version"], "csrf_token": ctx["csrf_token"],
        }
        return {**values, **changes}

    def review(self, key="new", **changes):
        values = self.data(key, **changes)
        page = self.client.post(f"{URL}/{key}/review", data=values)
        self.assertEqual(page.status_code, 200)
        self.assertIn("保存前", page.text)
        self.assertTrue(page.context["review"])
        return dict(values, verified="1", review_token=page.context["review_token"])

    def save(self, key="new", **changes):
        r = self.client.post(f"{URL}/{key}/save", data=self.review(key, **changes))
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith(URL))
        return self.client.get(r.headers["location"])

    def test_return_to_saved_contract_and_selected_month(self):
        form = self.review()
        response = self.client.post(URL + "/new/save", data=form)
        self.assertEqual(response.status_code, 303)
        location = response.headers["location"]
        self.assertTrue(location.endswith("#contract-1"))
        self.assertIn("year_month=2026-04", location)
        self.assertNotIn(form["collector_account_number"], location)
        self.assertIn('id="contract-1"', self.client.get(location).text)
        may = self.client.get(URL + "/1?year_month=2026-05")
        self.assertEqual(may.context["back_url"], URL + "?year_month=2026-05#contract-1")
        new = self.client.get(URL + "/new?year_month=2026-05")
        self.assertEqual(new.context["back_url"], URL + "?year_month=2026-05")

    def test_contract_requires_explicit_code_rule_and_signs_it(self):
        for choice in ("", "bank", "1"):
            page = self.client.post(URL+"/new/review", data=self.data(new_code_policy=choice))
            self.assertEqual(page.status_code, 400)
            self.assertIn("new_code_policy", page.context["errors"])
        data = self.review(new_code_policy="zero")
        changed = dict(data, new_code_policy="standard")
        self.assertEqual(self.client.post(URL+"/new/save", data=changed).status_code, 409)
        self.assertEqual(self.client.post(URL+"/new/save", data=data).status_code, 303)
        with Session(self.engine) as s:
            self.assertEqual(s.exec(select(BillingSetting)).one().contract_config["new_code_policy"], "zero")
        self.assertIn("常に 0", self.client.get(URL).text)

    def test_multiple_contracts_and_legacy_cannot_bypass(self):
        legacy = self.fixture.reviewed()
        self.assertIn("まだありません", self.client.get(URL).text)
        first = self.save()
        self.assertIn("ひかり直接", first.text)
        self.assertNotIn("0063579", first.text)
        self.assertNotIn("0218640379", first.text)
        self.assertNotIn("テスト値", first.text)
        self.assertNotIn("モック", first.text)
        self.assertEqual(self.client.get(bank_form.URL).headers["location"], URL)
        self.assertEqual(self.client.post(bank_form.URL+"/save", data=legacy).status_code, 409)
        second = self.save(title="収納委託", service="agency", provider="収納会社", collector_code="0123987456",
                           target="0005, 0006")
        self.assertEqual(len(second.context["rows"]), 2)
        with Session(self.engine) as s:
            a, b = s.exec(select(BillingSetting).order_by(BillingSetting.id)).all()
            self.assertEqual(a.contract_config["service"], "bank")
            self.assertEqual(b.contract_config["target"], ["0005", "0006"])
            self.assertEqual(setting_issue(a), "")
            self.assertEqual(setting_issue(b), "")
            for log in s.exec(select(BillingSettingChangeLog)):
                self.assertNotIn("0063579", str(log))
                self.assertIn("title", log.changed_fields)

    def test_contract_permissions_csrf_and_confirm(self):
        data = self.review()
        modified = self.client.post(f"{URL}/new/modify", data=data)
        self.assertIn('value="2026-05-27"', modified.text)
        self.assertNotIn('name="verified"', modified.text)
        for key, value, code in (("verified", "", 400), ("target", "0004", 409), ("csrf_token", "", 403),
                                 ("review_token", "", 409), ("year_month", "2026-05", 409)):
            self.assertEqual(self.client.post(f"{URL}/new/save", data={**data, key: value}).status_code, code)
        self.fixture.user = StaffUser(role=Role.CAN_EDIT, user_id=uuid4(), name="担当者")
        for page in (URL, URL+"/new", URL+"/1"):
            self.assertEqual(self.client.get(page).status_code, 403)
        for action in ("review", "modify", "save"):
            self.assertEqual(self.client.post(f"{URL}/new/{action}", data=data).status_code, 403)
        with Session(self.engine) as s:
            self.assertFalse(s.exec(select(BillingSetting)).all())

    def test_reject_invalid_terms_formats_dates_targets_and_duplicates(self):
        data = self.data()
        for key, value in (("title", " "), ("provider", ""), ("service", "other"), ("format", "unsupported"),
                           ("target", "0001,１234"), ("target", "0012,0012"), ("target", "012"),
                           ("start", "2026-13"), ("end", "2026-01"), ("year_month", "2999-1"),
                           ("date", "2026-02-29"), ("deadline", "2026-06-01")):
            response = self.client.post(f"{URL}/new/review", data={**data, key: value})
            self.assertEqual(response.status_code, 400)
            self.assertIn(key, response.context["errors"])
        self.save()
        response = self.client.post(f"{URL}/new/review", data=data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.context["errors"]), {"title", "collector_code"})
        self.save(title="ひかり別契約", collector_code="0900123456")

    def test_prototype_and_old_test_values(self):
        for code, number in (("8500000011", "0200681"), ("8500000012", "0200682"),
                             ("8500000013", "0200681"), ("8500000032", "0200681"),
                             ("1234567890", "0063579")):
            data = self.data(collector_code=code, collector_account_number=number)
            response = self.client.post(f"{URL}/new/review", data=data)
            self.assertEqual(response.status_code, 400)
            self.assertIn("テスト値", response.context["errors"]["collector_code"])
        self.assertTrue(family_test_issue({"account_number": "0426731", "account_holder_kana": "ｵｶﾞﾜ ﾊﾙ"}))
        self.assertTrue(family_test_issue({"account_number": "426731", "account_holder_kana": "ｵｶﾞﾜ ﾊﾙ"}))
        self.assertFalse(family_test_issue({"account_number": "0426731", "account_holder_kana": "ﾘﾖｳｼﾔ"}))

    def test_legacy_promotes_in_place_and_schedule_edition_preserves_history(self):
        self.fixture.fixture._seed_exportable_claim()
        with Session(self.engine) as s:
            old_snapshot = _settings_snapshot(s.get(BillingSetting, 1))
        self.assertEqual(setting_issue(old_snapshot), "")
        self.save("1")
        self.assertEqual(setting_issue(old_snapshot), "")
        with Session(self.engine) as s:
            profile = s.exec(select(FamilyBillingProfile)).one()
            self.assertFalse(profile.debit_contracts)
            profile.debit_contracts = [{"contract_id": 1, "start": "2026-04", "end": "",
                                        "customer_number": profile.customer_number}]
            s.commit()
            contract = s.exec(select(BillingSetting)).one()
            snap = _settings_snapshot(contract)
            contract.contract_config["target"] = ["0008"]
            self.assertIn("未照合", setting_issue(contract))
            contract.contract_config["target"] = ["0005"]
        self.assertEqual(setting_issue(snap), "")
        self.assertEqual(self.client.get(URL).context["rows"][0]["count"], 1)
        duplicate_date = self.data("1", year_month="2026-05")
        self.assertIn("date", self.client.post(URL+"/1/review", data=duplicate_date).context["errors"])
        stale = self.review("1")
        page = self.save("1", year_month="2026-05", date="2026-06-26", deadline="2026-06-19")
        self.assertIn("2026-06-26", page.text)
        self.assertEqual(self.client.post(URL+"/1/save", data=stale).status_code, 409)
        april = self.client.get(URL+"/1?year_month=2026-04")
        self.assertEqual(april.context["values"]["date"], "2026-05-27")
        self.assertIn("2026-06-26", april.text)
        self.assertNotIn("2026-05", snap["contract_config"]["schedules"])
        self.assertEqual(setting_issue(snap), "")

    def test_unsubmitted_blocks_edits_not_unrelated_contracts(self):
        cycle, _ = self.fixture.fixture._seed_exportable_claim()
        data = self.review("1")
        with Session(self.engine) as s:
            export_id = create_zengin_export(s, cycle).id
        self.assertEqual(self.client.post(URL+"/1/save", data=data).status_code, 409)
        self.assertTrue(self.client.get(URL+"/1").context["locked"])
        with Session(self.engine) as s:
            row = s.get(ZenginExport, export_id)
            row.contract_id = 1
            s.commit()
        self.assertTrue(self.client.get(URL+"/1").context["locked"])
        self.save(title="別契約", collector_code="0900123456")
        with Session(self.engine) as s:
            row = s.get(ZenginExport, export_id)
            row.status = ZenginExportStatus.submitted
            s.commit()
        self.assertFalse(self.client.get(URL+"/1").context["locked"])

    def test_invalid_stored_config_stops_verification(self):
        for invalid in ({}, {"target": [{}]}, "bad", []):
            setting = bank_setting()
            setting.contract_config = invalid
            with self.assertRaises(ValueError):
                verify_setting(setting, "管理者")
