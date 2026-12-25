"""Regression tests for direct requests which bypass the billing dashboard."""

import os
import unittest
from unittest.mock import patch

from sqlmodel import Session, select

import test_billing_zengin as fixtures
from billing_bank_service import verify_setting
from models import (
    BillingClaim,
    BillingClaimStatus,
    BillingCycle,
    BillingCycleStatus,
    BillingPaymentMethod,
    BillingSetting,
    DirectDebitStatus,
    Family,
    FamilyBillingProfile,
    ZenginExport,
    ZenginExportLine,
    ZenginExportStatus,
)
from routers import billing
from zengin_service import (
    ZenginError,
    create_customer_number,
    create_zengin_export,
    cycle_preview_token,
    mark_zengin_export_submitted,
    supersede_zengin_export,
)


class BankOutputGuardTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.BillingZenginTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.engine = fixture.engine
        self.cycle_id, _ = fixture._seed_exportable_claim()
        self.client = fixture._zengin_client()
        self.client.app.include_router(billing.router)
        self.addCleanup(self.client.close)
        self.create_url = f"/billing/zengin/{self.cycle_id}/create"

    def assert_creation_blocked(self):
        response = self.client.post(self.create_url)
        self.assertEqual(response.status_code, 400)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(ZenginExport)).all(), [])
            self.assertEqual(session.exec(select(ZenginExportLine)).all(), [])
            self.assertEqual(session.get(BillingCycle, self.cycle_id).status, BillingCycleStatus.confirmed)
            for claim in session.exec(select(BillingClaim)):
                self.assertEqual(claim.status, BillingClaimStatus.confirmed)
                self.assertIsNone(claim.zengin_export_id)
                self.assertIsNone(claim.exported_at)

    def create_export(self, *, submitted=False):
        with Session(self.engine) as session:
            export_id = create_zengin_export(session, self.cycle_id, created_by="管理者").id
            if submitted:
                mark_zengin_export_submitted(session, export_id)
        return f"/billing/zengin/exports/{export_id}"

    def test_missing_unverified_modified_or_test_setting_cannot_create(self):
        with Session(self.engine) as session:
            session.delete(session.exec(select(BillingSetting)).one())
            session.commit()
        self.assert_creation_blocked()

        with Session(self.engine) as session:
            session.add(fixtures.bank_setting())
            session.commit()
        self.assert_creation_blocked()

        for field, value in (
            ("collector_code", "1234567890"),
            ("collector_account_number", "1234567"),
            ("collector_name_kana", "HOIKU"),
            ("withdrawal_bank_name_kana", "BANK"),
            ("withdrawal_branch_name_kana", "BRANCH"),
            ("facility_name", "open-hoikuict テスト園"),
            ("collector_code", "0100180002"),  # Right format, changed after verification.
        ):
            with self.subTest(field=field), Session(self.engine) as session:
                setting = session.exec(select(BillingSetting)).one()
                original = getattr(setting, field)
                verify_setting(setting, "管理者")
                setattr(setting, field, value)
                session.commit()
                self.assert_creation_blocked()
                setattr(setting, field, original)
                session.commit()

    def test_only_target_families_are_checked_and_a_bad_second_family_blocks_entire_export(self):
        with Session(self.engine) as session:
            family = Family(family_name="第二家族")
            session.add(family)
            session.flush()
            session.add(FamilyBillingProfile(
                family_id=family.id, customer_number=create_customer_number("001", family.id),
                direct_debit_status=DirectDebitStatus.active, bank_code="0005", branch_code="123",
                account_type="1", account_number="7654321", account_holder_kana="ｱｵｷ ｳﾐ",
            ))
            claim = BillingClaim(
                billing_cycle_id=self.cycle_id, family_id=family.id,
                payment_method=BillingPaymentMethod.direct_debit, status=BillingClaimStatus.confirmed,
                total_amount=100,
            )
            session.add(claim)
            session.commit()
            self.assert_creation_blocked()
            claim.total_amount = 0
            session.commit()
        created = self.client.post(self.create_url)
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["total_count"], 1)

    def test_family_markers_individually_block_creation(self):
        for field, value in (
            ("account_holder_kana", "TANAKA TARO"),
            ("bank_name_kana", "BANK"),
            ("branch_name_kana", "BRANCH"),
        ):
            with self.subTest(field=field), Session(self.engine) as session:
                profile = session.exec(select(FamilyBillingProfile)).one()
                old = getattr(profile, field)
                setattr(profile, field, value)
                session.commit()
                self.assert_creation_blocked()
                setattr(profile, field, old)
                session.commit()

    def test_multiple_verified_settings_are_ambiguous(self):
        with Session(self.engine) as session:
            extra = fixtures.bank_setting(facility_code="009")
            verify_setting(extra, "管理者")
            session.add(extra)
            session.commit()
        self.assert_creation_blocked()

    def test_changed_claim_after_confirmation_does_not_create(self):
        with Session(self.engine) as session:
            token = cycle_preview_token(session, session.get(BillingCycle, self.cycle_id))
            self.assertTrue(token)
            session.exec(select(BillingClaim)).one().total_amount += 100
            session.commit()
            with self.assertRaises(ZenginError):
                create_zengin_export(session, self.cycle_id, expected_preview=token)
            self.assertIsNone(session.exec(select(ZenginExport)).first())
            self.assertEqual(session.exec(select(BillingClaim)).one().status, BillingClaimStatus.confirmed)

    @patch.dict(os.environ, HOIKUICT_ENV="test")
    def test_dashboard_requires_current_confirmation_through_replacement_and_demo_import(self):
        def post(url, *, error=False, **fields):
            response = self.client.post(url, data=fields, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertIn("error=" if error else "message=", response.headers["location"])

        def preview(rows):
            page = self.client.get("/billing/")
            token = page.context[rows][0]["preview_token"]
            self.assertTrue(token)
            self.assertIn(token, page.text)
            return token

        url = self.create_url + "-ui"
        token = preview("cycle_rows")
        post(url, error=True)
        with Session(self.engine) as session:
            session.exec(select(FamilyBillingProfile)).one().account_number = "0087204"
            session.commit()
        post(url, error=True, preview_token=token)
        post(url, preview_token=preview("cycle_rows"))
        with Session(self.engine) as session:
            first_id = session.exec(select(ZenginExport)).one().id
        first = f"/billing/zengin/exports/{first_id}"
        post(first + "/mark-submitted-ui")
        post(first + "/supersede-ui", error=True, reason="訂正")
        post(first + "/supersede-ui", reason="訂正", preview_token=preview("export_rows"))
        with Session(self.engine) as session:
            replacement_id = session.get(ZenginExport, first_id).superseded_by_export_id
            self.assertIsNotNone(replacement_id)
        second = f"/billing/zengin/exports/{replacement_id}"
        post(second + "/mark-submitted-ui")
        post(second + "/import-paid-demo")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(BillingClaim)).one().status, BillingClaimStatus.paid)
            self.assertEqual(session.get(ZenginExport, replacement_id).status, ZenginExportStatus.result_imported)

    def test_invalid_old_snapshot_or_missing_verification_cannot_download_or_submit(self):
        prefix = self.create_export()
        with Session(self.engine) as session:
            export = session.exec(select(ZenginExport)).one()
            original = dict(export.settings_snapshot)
            self.assertTrue(original.get("verification_digest"))
            for invalid in (
                {},
                None,
                {k: v for k, v in original.items() if k != "verification_digest"},
                {**original, "collector_name_kana": "HOIKU"},
                {**original, "collector_code": "1234567890"},
                {**original, "file_encoding": "unsupported"},
            ):
                with self.subTest(invalid=invalid):
                    export.settings_snapshot = invalid
                    session.commit()
                    denied = self.client.get(prefix + "/download")
                    self.assertEqual(denied.status_code, 400)
                    self.assertNotIn("content-disposition", denied.headers)
                    self.assertEqual(self.client.post(prefix + "/mark-submitted").status_code, 409)
            session.refresh(export)
            self.assertEqual(export.status, ZenginExportStatus.created)
            self.assertIsNone(export.submitted_at)
            self.assertEqual(session.exec(select(FamilyBillingProfile)).one().new_code, "1")

    def test_prior_output_cannot_be_downloaded_with_an_unverifiable_hash(self):
        prefix = self.create_export()
        with Session(self.engine) as session:
            export = session.exec(select(ZenginExport)).one()
            for value in ("pending", "a" * 64):
                with self.subTest(value=value):
                    export.content_hash = value
                    session.commit()
                    self.assertEqual(self.client.get(prefix + "/download").status_code, 400)
                    self.assertEqual(self.client.post(prefix + "/mark-submitted").status_code, 409)

    @patch.dict(os.environ, HOIKUICT_ENV="test")
    def test_old_family_snapshot_cannot_be_reused_after_current_profile_is_corrected(self):
        prefix = self.create_export(submitted=True)
        with Session(self.engine) as session:
            line = session.exec(select(ZenginExportLine)).one()
            original = dict(line.bank_snapshot)
            for invalid in ({}, None, {**original, "account_number": "7654321"}):
                with self.subTest(invalid=invalid):
                    line.bank_snapshot = invalid
                    session.commit()
                    self.assertEqual(self.client.get(prefix + "/download").status_code, 400)
                    replacement = self.client.post(prefix + "/supersede", data={"reason": "訂正"})
                    self.assertEqual(replacement.status_code, 409)
                    demo = self.client.post(prefix + "/import-paid-demo", follow_redirects=False)
                    self.assertEqual(demo.status_code, 303)
                    self.assertIn("error=", demo.headers["location"])
            export = session.exec(select(ZenginExport)).one()
            self.assertEqual(export.status, ZenginExportStatus.submitted)
            self.assertIsNone(export.superseded_by_export_id)
            self.assertIsNone(export.result_imported_at)
            self.assertEqual(session.exec(select(BillingClaim)).one().status, BillingClaimStatus.exported)
            self.assertEqual(session.exec(select(FamilyBillingProfile)).one().new_code, "0")

    def test_good_history_still_requires_current_safe_settings_and_family(self):
        prefix = self.create_export()
        with Session(self.engine) as session:
            setting = session.exec(select(BillingSetting)).one()
            family = session.exec(select(FamilyBillingProfile)).one()
            for obj, field, value in (
                (setting, "verified_at", None),
                (family, "account_holder_kana", "TANAKA TARO"),
            ):
                with self.subTest(field=field):
                    original = getattr(obj, field)
                    setattr(obj, field, value)
                    session.commit()
                    self.assertEqual(self.client.get(prefix + "/download").status_code, 400)
                    self.assertEqual(self.client.post(prefix + "/mark-submitted").status_code, 409)
                    setattr(obj, field, original)
                    session.commit()
        self.assertEqual(self.client.get(prefix + "/download").status_code, 200)

    def test_replacement_rechecks_confirmed_settings_and_keeps_submitted_history_intact(self):
        prefix = self.create_export(submitted=True)
        with Session(self.engine) as session:
            cycle = session.get(BillingCycle, self.cycle_id)
            token = cycle_preview_token(session, cycle)
            self.assertTrue(token)
            export = session.exec(select(ZenginExport)).one()
            original = dict(export.settings_snapshot)
            setting = session.exec(select(BillingSetting)).one()
            setting.collector_account_number = "7650481"
            verify_setting(setting, "管理者")
            session.commit()
            with self.assertRaises(ZenginError):
                supersede_zengin_export(
                    session, export.id, created_by="管理者", reason="変更", expected_preview=token,
                )
            self.assertEqual(export.status, ZenginExportStatus.submitted)
            self.assertEqual(export.settings_snapshot, original)
            self.assertEqual(session.exec(select(FamilyBillingProfile)).one().new_code, "0")
            self.assertEqual(session.exec(select(ZenginExport)).one().id, export.id)
            token = cycle_preview_token(session, cycle)
            replacement = supersede_zengin_export(
                session, export.id, created_by="管理者", reason="変更", expected_preview=token,
            )
            self.assertEqual(replacement.settings_snapshot["collector_account_number"], "7650481")
            self.assertEqual(export.settings_snapshot, original)
        self.assertEqual(self.client.get(prefix + "/download").status_code, 400)
