"""Offline tests for removal of a mistaken automatic-test submission."""
from hashlib import sha256
from unittest import TestCase
from uuid import uuid4

from sqlmodel import Session, select

from auth import Role, StaffUser
from billing_trial import TRIAL_SNAPSHOT, VOID_PREFIX, is_voided_trial
from models import (
    BillingClaim, BillingClaimStatus, BillingCycle, BillingCycleStatus, FamilyBillingProfile,
    ZenginExport, ZenginExportLine, ZenginExportStatus,
)
import test_billing_bank_setting as forms
import zengin_service as z


class TrialTests(TestCase):
    def setUp(self):
        fx = forms.BankSettingFormTests()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.fx, self.client, self.engine = fx, fx.client, fx.engine
        cycle_id, _ = fx.fixture._seed_exportable_claim()
        self.cycle_id = cycle_id
        with Session(self.engine) as s:
            export = z.create_zengin_export(s, cycle_id)
            self.export_id = export.id
            z.mark_zengin_export_submitted(s, export.id)
            self.submitted = export.submitted_at
            # Reproduce the old fixed header independently of today's guarded writer.
            header = "19101234567890" + "HOIKU".ljust(40) + "05270001" + "BANK".ljust(15)
            header += "001" + "BRANCH".ljust(15) + "11234567" + " " * 17
            line = s.exec(select(ZenginExportLine)).one()
            records = [header, z.build_data_record(line), z.build_trailer_record([line]), z.build_end_record()]
            export.settings_snapshot = TRIAL_SNAPSHOT.copy()
            export.content_hash = sha256(z.build_file_bytes(records, "cp932", "CRLF")).hexdigest()
            self.file_hash = export.content_hash
            s.commit()
        self.base = f"/billing/debits/{cycle_id}/trial"
        self.url = f"{self.base}/{self.export_id}"

    def data(self):
        ctx = self.client.get(self.url).context
        return dict(csrf_token=ctx["csrf_token"], version=ctx["version"], confirmed="1", reason="操作練習")

    def reviewed(self):
        data = self.data()
        review = self.client.post(self.url + "/review", data=data)
        self.assertEqual(review.status_code, 200)
        return {**data, "token": review.context["token"]}

    def test_legacy_trial_cannot_be_imported_as_payment(self):
        base = f"/billing/debits/{self.cycle_id}"
        upload = f"{base}/exports/{self.export_id}/results"
        history = self.client.get(base + "?history=1")
        self.assertNotIn(upload, history.text)
        self.assertIn("試運転の整理へ", history.text)
        self.assertIn(self.base, self.client.get("/billing/").text)
        with Session(self.engine) as session:
            with self.assertRaisesRegex(z.ZenginError, "旧テスト設定"):
                z.import_result_file(session, b"", self.export_id)
            self.assertEqual(session.get(ZenginExport, self.export_id).status, ZenginExportStatus.submitted)
            self.assertIsNone(session.exec(select(BillingClaim)).one().paid_at)

    def test_void_keeps_evidence_unlocks_and_restores_first_code(self):
        listing = self.client.get(self.base)
        self.assertEqual(listing.status_code, 200)
        self.assertIn("no-store", listing.headers["cache-control"])
        page = self.client.get(self.url)
        self.assertIn("9 / 9 項目一致", page.text)
        for value in ("1234567", "0027153", "ﾀﾅｶ ｱｵｲ", "cdn.tailwindcss", self.file_hash):
            self.assertNotIn(value, page.text + listing.text)
        data = self.reviewed()
        back = self.client.post(self.url + "/modify", data=data)
        self.assertIn("操作練習", back.text)
        self.assertNotIn("提出記録を無効化する", back.text)
        self.assertEqual(self.client.post(self.url + "/save", data=data).status_code, 303)
        self.assertEqual(self.client.post(self.url + "/save", data=data).status_code, 409)
        self.assertIn("無効化済み", self.client.get(self.url).text)
        with Session(self.engine) as s:
            export = s.get(ZenginExport, self.export_id)
            self.assertTrue(is_voided_trial(export))
            self.assertEqual(export.canceled_reason, VOID_PREFIX + "操作練習")
            self.assertEqual(export.canceled_by, self.fx.user.name)
            self.assertEqual(export.submitted_at, self.submitted)
            self.assertEqual(export.content_hash, self.file_hash)
            self.assertEqual(s.exec(select(ZenginExportLine)).one().amount, 12345)
            profile = s.exec(select(FamilyBillingProfile)).one()
            self.assertEqual(profile.new_code, "1")
            self.assertIsNone(profile.new_code_consumed_by_export_id)
            claim = s.exec(select(BillingClaim)).one()
            self.assertIsNone(claim.zengin_export_id)
            self.assertEqual(claim.status, BillingClaimStatus.confirmed)
            cycle = s.get(BillingCycle, self.cycle_id)
            self.assertEqual(cycle.status, BillingCycleStatus.confirmed)
            self.assertTrue(cycle.bank_review_required)
            with self.assertRaises(z.ZenginError):
                z.build_zengin_file(s, self.export_id)
            with self.assertRaises(z.ZenginError):
                z.parse_result_file(s, b"", self.export_id)
            with self.assertRaises(z.ZenginError):
                z.create_zengin_export(s, self.cycle_id)
            cycle.bank_review_required = False
            s.commit()
            new = z.create_zengin_export(s, self.cycle_id)
            z.cancel_zengin_export_for_edit(s, new.id, reason="確認", confirmed_unsubmitted=True, canceled_by="管理者")
            self.assertEqual(cycle.status, BillingCycleStatus.confirmed)

    def test_two_steps_admin_and_confirmations(self):
        data = self.reviewed()
        for bad in (dict(reason="　 "), dict(reason="X" * 201), dict(confirmed=""), dict(confirmed="true")):
            self.assertEqual(self.client.post(self.url + "/review", data={**data, **bad}).status_code, 400)
        for bad in (dict(token=""), dict(reason="改変"), dict(confirmed=""), dict(version="")):
            self.assertEqual(self.client.post(self.url + "/save", data={**data, **bad}).status_code, 400)
        self.assertEqual(self.client.post(self.url + "/save", data={**data, "csrf_token": ""}).status_code, 403)
        self.fx.user = StaffUser(role=Role.ADMIN, name="別管理者", user_id=uuid4())
        self.assertEqual(self.client.post(self.url + "/save", data=data).status_code, 400)
        self.fx.user = StaffUser(role=Role.CAN_EDIT, name="職員", user_id=uuid4())
        self.assertEqual(self.client.get(self.base).status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url + "/save", data=data).status_code, 403)
        with Session(self.engine) as s:
            self.assertEqual(s.get(ZenginExport, self.export_id).status, ZenginExportStatus.submitted)

    def test_partial_match_extra_fields_or_wrong_format_cannot_be_voided(self):
        data = self.reviewed()
        for delta in ({"facility_name": "テスト園"}, {"collector_code": "0200000000"},
                      {"verified_by": "管理者"}, {"file_encoding": "utf8"}, {"line_separator": "NONE"},
                      {"collector_account_type_allowed_values": ["1"]}):
            with self.subTest(delta=delta), Session(self.engine) as s:
                s.get(ZenginExport, self.export_id).settings_snapshot = {**TRIAL_SNAPSHOT, **delta}
                s.commit()
                response = self.client.post(self.url + "/save", data=data)
                self.assertEqual(response.status_code, 409)
                self.assertNotIn("0200000000", response.text)
                self.assertNotIn("trial-form", response.text)

    def test_old_automatic_family_values_and_changed_code_can_be_retired_but_not_downloaded(self):
        with Session(self.engine) as s:
            profile = s.exec(select(FamilyBillingProfile)).one()
            profile.bank_name_kana = "BANK"
            profile.branch_name_kana = "BRANCH"
            profile.account_number = "7654321"
            profile.account_holder_kana = "TANAKA TARO"
            line = s.exec(select(ZenginExportLine)).one()
            line.bank_snapshot = {**z._bank_snapshot(profile), "new_code": "2"}
            header = "19101234567890" + "HOIKU".ljust(40) + "05270001" + "BANK".ljust(15)
            header += "001" + "BRANCH".ljust(15) + "11234567" + " " * 17
            record = "20005" + "BANK".ljust(15) + "123" + "BRANCH".ljust(15) + " " * 4
            record += "17654321" + "TANAKA TARO".ljust(30) + "00000123452" + profile.customer_number
            records = [header, record + "0" + " " * 8, z.build_trailer_record([line]), z.build_end_record()]
            export = s.get(ZenginExport, self.export_id)
            export.content_hash = sha256(z.build_file_bytes(records, "cp932", "CRLF")).hexdigest()
            s.commit()
            with self.assertRaises(z.ZenginError):
                z.build_zengin_file(s, self.export_id)
        self.assertEqual(self.client.post(self.url + "/save", data=self.reviewed()).status_code, 303)
        with Session(self.engine) as s:
            self.assertEqual(s.exec(select(FamilyBillingProfile.new_code)).one(), "2")
            with self.assertRaises(z.ZenginError):
                z.build_zengin_file(s, self.export_id)

    def test_foreign_month_or_contract_never_exposes_a_void_action(self):
        data = self.reviewed()
        other = self.url.replace("/debits/1/", "/debits/999/")
        self.assertEqual(self.client.post(other + "/save", data=data).status_code, 404)
        with Session(self.engine) as s:
            s.get(ZenginExport, self.export_id).contract_id = 1
            s.commit()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url + "/save", data=data).status_code, 404)

    def test_stale_or_mismatched_records_fail_without_mutation(self):
        data = self.reviewed()
        for kind, field, value in (
            (ZenginExport, "content_hash", "0" * 64),
            (ZenginExport, "result_imported_at", self.submitted),
            (ZenginExport, "result_file_hash", "abc"),
            (ZenginExport, "status", ZenginExportStatus.created),
            (ZenginExport, "total_amount", 10),
            (ZenginExport, "created_by", "別の作成者"),
            (ZenginExportLine, "amount", 1),
            (ZenginExportLine, "result_code", "0"),
            (BillingClaim, "paid_at", self.submitted),
            (BillingClaim, "zengin_export_id", None),
            (FamilyBillingProfile, "new_code_consumed_by_export_id", None),
        ):
            with self.subTest(field=field), Session(self.engine) as s:
                obj = s.exec(select(kind)).one()
                original = getattr(obj, field)
                setattr(obj, field, value)
                s.commit()
                self.assertIn(self.client.post(self.url + "/save", data=data).status_code, (400, 409))
                setattr(obj, field, original)
                s.commit()
        with Session(self.engine) as s:
            export = s.get(ZenginExport, self.export_id)
            older = ZenginExport(**export.model_dump(exclude={"id"}))
            s.add(older)
            s.commit()
            self.assertEqual(self.client.post(self.url + "/save", data=data).status_code, 409)
            self.assertEqual(export.status, ZenginExportStatus.submitted)
