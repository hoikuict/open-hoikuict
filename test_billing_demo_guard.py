"""Exercise simulated and uploaded bank results on isolated SQLite fixtures."""

import os
from unittest import TestCase
from unittest.mock import patch

from sqlmodel import Session, select

import test_billing_zengin as fixtures
from models import BillingClaim, BillingClaimStatus, BillingSetting, ZenginExport, ZenginExportLine, ZenginExportStatus
from routers import billing
import zengin_service as zengin


class DemoResultGuardTests(TestCase):
    def setUp(self):
        fx = fixtures.BillingZenginTests()
        fx.setUp()
        self.addCleanup(fx.tearDown)
        self.engine = fx.engine
        self.cycle_id, _ = fx._seed_exportable_claim()
        self.client = fx._zengin_client()
        self.client.app.include_router(billing.router)
        self.addCleanup(self.client.close)
        with Session(self.engine) as session:
            self.export_id = zengin.create_zengin_export(session, self.cycle_id).id
            zengin.mark_zengin_export_submitted(session, self.export_id)
        self.demo = f"/billing/zengin/exports/{self.export_id}/import-paid-demo"

    def assert_pending(self):
        with Session(self.engine) as session:
            export = session.get(ZenginExport, self.export_id)
            self.assertEqual(export.status, ZenginExportStatus.submitted)
            self.assertIsNone(export.result_imported_at)
            self.assertIsNone(export.result_file_hash)
            claim = session.exec(select(BillingClaim)).one()
            self.assertEqual(claim.status, BillingClaimStatus.exported)
            self.assertIsNone(claim.paid_at)
            self.assertIsNone(claim.result_code)
            self.assertIsNone(session.exec(select(ZenginExportLine)).one().result_code)

    def test_production_unset_or_unknown_blocks_page_post_and_generation(self):
        for environment in ("production", " PRODUCTION ", None, "", "staging", "demo"):
            with self.subTest(environment=environment), patch.dict(os.environ):
                if environment is None:
                    os.environ.pop("HOIKUICT_ENV", None)
                else:
                    os.environ["HOIKUICT_ENV"] = environment
                page = self.client.get("/billing/")
                self.assertEqual(page.status_code, 200)
                self.assertNotIn("全件振替済みで取込", page.text)
                self.assertNotIn("import-paid-demo", page.text)
                self.assertEqual(self.client.post(self.demo, follow_redirects=False).status_code, 403)
                with Session(self.engine) as session:
                    with self.assertRaisesRegex(zengin.ZenginError, "模擬"):
                        zengin.build_demo_result_file(session, self.export_id)
                    export = session.get(ZenginExport, self.export_id)
                    lines = session.exec(select(ZenginExportLine)).all()
                    with self.assertRaisesRegex(zengin.ZenginError, "模擬"):
                        zengin._render_zengin_file(export, lines, demo_paid=True)
                self.assert_pending()

    def test_explicit_development_and_test_allow_demo(self):
        for environment in ("development", "test"):
            with self.subTest(environment=environment), patch.dict(os.environ, HOIKUICT_ENV=environment):
                page = self.client.get("/billing/")
                self.assertIn(self.demo, page.text)
                self.assertIn("全件振替済みで取込", page.text)
                with Session(self.engine) as session:
                    self.assertTrue(zengin.build_demo_result_file(session, self.export_id))
        with patch.dict(os.environ, HOIKUICT_ENV="development"):
            self.assertEqual(self.client.post(self.demo, follow_redirects=False).status_code, 303)
            with Session(self.engine) as session:
                self.assertEqual(session.exec(select(BillingClaim)).one().status, BillingClaimStatus.paid)

    def bank_return(self, code):
        # Build an independent bank-return fixture from the submitted file.
        with Session(self.engine) as session:
            line = session.exec(select(ZenginExportLine)).one()
            header, data, _, end = zengin.build_zengin_file(session, self.export_id).splitlines()
            result = zengin.ParsedResultRecord(line.customer_number, line.amount, code)
            trailer = zengin.build_trailer_record([line], result_records=[result]).encode("cp932")
            return b"\r\n".join([header, data[:111] + code.encode("ascii") + data[112:], trailer, end])

    @patch.dict(os.environ, HOIKUICT_ENV="production")
    def test_all_paid_bank_upload_is_allowed(self):
        response = self.client.post(
            f"/billing/zengin/exports/{self.export_id}/results",
            files={"file": ("result.txt", self.bank_return("0"))},
        )
        self.assertEqual(response.status_code, 200)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(BillingClaim)).one().status, BillingClaimStatus.paid)
            self.assertEqual(session.get(ZenginExport, self.export_id).status, ZenginExportStatus.result_imported)

    @patch.dict(os.environ, HOIKUICT_ENV="production")
    def test_legacy_history_still_checks_and_imports_uploaded_result(self):
        content = self.bank_return("1")
        with Session(self.engine) as session:
            export = session.get(ZenginExport, self.export_id)
            # Pre-verification history predates both the verification fields and the current account.
            export.settings_snapshot = {
                k: v for k, v in export.settings_snapshot.items()
                if k not in {"verified_at", "verified_by", "verification_digest", "customer_number_facility_code"}
            }
            session.exec(select(BillingSetting)).one().collector_code = "0021457321"
            session.commit()
        base = f"/billing/debits/{self.cycle_id}"
        url = f"{base}/exports/{self.export_id}/results"
        dashboard = self.client.get("/billing/")
        self.assertIn("従来の提出分の結果取込", dashboard.text)
        self.assertIn(f'href="{base}?history=1"', dashboard.text)
        page = self.client.get(base + "?history=1")
        self.assertIn(url, page.text)
        self.assertNotIn("import-paid-demo", page.text)
        bad = content[:4] + b"0021457321" + content[14:]
        self.assertEqual(self.client.post(url, files={"file": ("wrong.txt", bad)}).status_code, 422)
        files = {"file": ("result.txt", content)}
        check = self.client.post(url, files=files)
        self.assertEqual(check.status_code, 200)
        self.assertEqual(check.json()["failed"], 1)
        self.assert_pending()
        response = self.client.post(url, files=files, data={"preview": check.json()["preview"]}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(BillingClaim)).one().status, BillingClaimStatus.failed)
            self.assertEqual(session.get(ZenginExport, self.export_id).status, ZenginExportStatus.result_imported)
