"""Regression tests for independent contract batches. Synthetic data, in-memory SQLite."""

from copy import deepcopy
from datetime import date
from unittest import TestCase

from sqlmodel import Session, select

import test_billing_zengin as fixtures
from auth import Role, StaffUser
from billing_bank_service import verify_setting
from models import (
    BillingClaim,
    BillingClaimStatus,
    BillingCycle,
    BillingCycleStatus,
    BillingPaymentMethod,
    DirectDebitStatus,
    Family,
    FamilyBillingProfile,
    ZenginExport,
    ZenginExportLine,
)
from routers import billing
from zengin_service import (
    ParsedResultRecord,
    ZenginError,
    build_data_record,
    build_demo_result_file,
    build_end_record,
    build_file_bytes,
    build_header_record,
    build_trailer_record,
    build_zengin_file,
    create_zengin_export,
    import_result_file,
    load_debit_plan,
    mark_zengin_export_submitted,
    supersede_zengin_export,
)


class MonthlyDebits(TestCase):
    def setUp(self):
        fx = fixtures.BillingZenginTests()
        fx.setUp()
        self.addCleanup(fx.tearDown)
        self.fx, self.engine = fx, fx.engine
        self.client = fx._zengin_client()
        self.client.app.include_router(billing.router)
        self.addCleanup(self.client.close)
        self.session = s = Session(self.engine)
        self.addCleanup(s.close)
        cycle = BillingCycle(
            year_month="2027-01",
            period_start=date(2027, 1, 1),
            period_end=date(2027, 1, 31),
            withdrawal_date=date(2027, 2, 8),
            status=BillingCycleStatus.confirmed,
        )
        s.add(cycle)
        s.flush()
        self.month = cycle.id
        self.url = f"/billing/debits/{cycle.id}"
        self.settings, self.profiles = [], []
        for i, targets in enumerate((["8001"], ["8002"], ["8001", "8002"])):
            setting = fixtures.bank_setting()
            setting.collector_code = f"031422345{i}"
            setting.withdrawal_bank_code = targets[0]
            setting.contract_config = {
                "title": f"提出先{i}",
                "service": "bank" if i < 2 else "agency",
                "format": "zengin",
                "provider": f"契約先{i}",
                "target": targets,
                "start": "2026-01",
                "end": "",
                "schedules": {"2027-01": {"deadline": "2027-02-03", "date": f"2027-02-1{i}"}},
            }
            verify_setting(setting, "園長")
            s.add(setting)
            self.settings.append(setting)
        s.flush()
        self.a, self.b, self.c = [obj.id for obj in self.settings]
        for i, amount in enumerate([3000, 1500, 2000]):
            family = Family(family_name=f"家族{i}")
            s.add(family)
            s.flush()
            profile = FamilyBillingProfile(
                family_id=family.id,
                payment_method=BillingPaymentMethod.direct_debit,
                direct_debit_status=DirectDebitStatus.active,
                bank_code="8002" if i == 2 else "8001",
                bank_name_kana="ｷﾞﾝｺｳ",
                branch_code="901",
                account_type="1",
                account_number="0835472",
                account_holder_kana="ｶｿﾞｸ",
                customer_number=str(i + 100).zfill(20),
                new_code="1",
                debit_contracts=[
                    {
                        "contract_id": self.b if i == 2 else self.a,
                        "customer_number": str(500 + i).zfill(20),
                        "start": "2027-01",
                        "end": "",
                    }
                ],
            )
            self.profiles.append(profile)
            s.add(profile)
            s.add(
                BillingClaim(
                    family_id=family.id,
                    billing_cycle_id=cycle.id,
                    total_amount=amount,
                    payment_method=BillingPaymentMethod.direct_debit,
                    status=BillingClaimStatus.confirmed,
                )
            )
        s.commit()

    def create(self, key):
        return create_zengin_export(self.session, self.month, contract_id=key).id

    def plan(self):
        self.session.expire_all()
        return load_debit_plan(self.session, self.session.get(BillingCycle, self.month))

    def result(self, eid, fail=False):
        s = self.session
        export = s.get(ZenginExport, eid, populate_existing=True)
        lines = list(s.exec(select(ZenginExportLine).where(ZenginExportLine.zengin_export_id == eid)))
        records = [build_header_record(export.settings_snapshot, export.withdrawal_date)]
        results = []
        for i, line in enumerate(lines):
            code = "1" if fail and i == 0 else "0"
            results.append(ParsedResultRecord(line.customer_number, line.amount, code))
            data = build_data_record(line)
            records.append(data[:111] + code + data[112:])
        return build_file_bytes(
            [*records, build_trailer_record(lines, result_records=results), build_end_record()],
            "cp932",
            "CRLF",
        )

    def test_two_banks_separate_claims_dates_and_new_codes(self):
        s = self.session
        with self.assertRaises(ZenginError):
            create_zengin_export(s, self.month)
        a = self.create(self.a)
        self.assertEqual(self.plan().cycle.status, BillingCycleStatus.exported)
        with self.assertRaises(ZenginError):
            self.create(self.a)
        b = self.create(self.b)
        data_a = build_zengin_file(s, a).splitlines()
        data_b = build_zengin_file(s, b).splitlines()
        self.assertEqual((len(data_a), len(data_b)), (5, 4))
        self.assertEqual((data_a[0][54:62], data_b[0][54:62]), (b"02108001", b"02118002"))
        self.assertEqual([int(r[91:111]) for r in data_a[1:-2]], [500, 501])
        self.assertEqual([r[1:5] for r in data_a[1:-2]], [b"8001"] * 2)
        self.assertEqual(data_b[1][1:5], b"8002")
        self.assertEqual((int(data_a[-2][7:19]), int(data_b[-2][7:19])), (4500, 2000))
        mark_zengin_export_submitted(s, a)
        self.assertEqual([p.new_code for p in self.profiles], ["0", "0", "1"])
        with self.assertRaises(ZenginError):
            build_demo_result_file(s, a)
        with self.assertRaises(ZenginError):
            supersede_zengin_export(s, a, reason="二重提出を防止", created_by="園長")
        self.assertEqual(
            self.client.post(
                f"/billing/zengin/exports/{a}/cancel",
                data={"reason": "提出済み", "confirmed_unsubmitted": True},
            ).status_code,
            409,
        )

    def test_zero_policy_writes_zero_for_new_and_changed_accounts_only_in_that_contract(self):
        s = self.session
        setting = self.settings[0]
        setting.contract_config = dict(setting.contract_config, new_code_policy="zero")
        verify_setting(setting, "園長")
        # Even first-use and changed accounts already stored before the contract was revised
        # must honor this contract's code on the generated file and its saved snapshot.
        self.profiles[1].new_code = "2"
        s.commit()
        self.assertEqual([p.new_code for p in self.profiles], ["1", "2", "1"])
        a = self.create(self.a)
        b = self.create(self.b)
        records = build_zengin_file(s, a).splitlines()[1:-2]
        self.assertEqual([(r[90:91], int(r[91:111])) for r in records], [(b"0", 500), (b"0", 501)])
        self.assertEqual(build_zengin_file(s, b).splitlines()[1][90:91], b"1")
        lines = s.exec(select(ZenginExportLine).where(ZenginExportLine.zengin_export_id == a))
        self.assertEqual([line.bank_snapshot["new_code"] for line in lines], ["0", "0"])
        mark_zengin_export_submitted(s, a)
        self.assertEqual([p.new_code for p in self.profiles], ["1", "2", "1"])

    def test_single_bank_and_agency_share_the_same_flow(self):
        s = self.session
        f = self.profiles[-1]
        f.bank_code = "8001"
        f.debit_contracts = [dict(f.debit_contracts[0], contract_id=self.a)]
        s.commit()
        self.assertEqual(list(self.plan().groups), [self.a])
        self.assertEqual(self.plan().groups[self.a].amount, 6500)
        for f in self.profiles:
            f.debit_contracts = [dict(f.debit_contracts[0], contract_id=self.c)]
        f.bank_code = "8002"
        s.commit()
        self.assertTrue(self.client.get("/billing/").is_success)
        self.assertIn("月次振替", self.client.get("/billing/").text)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("収納代行", response.text)
        self.assertEqual(len(response.context["groups"]), 1)
        url = f"/billing/zengin/{self.month}/create"
        self.assertEqual(self.client.post(url).status_code, 400)
        created = self.client.post(url, data={"contract_id": self.c}).json()
        self.assertEqual((created["total_count"], created["total_amount"]), (3, 6500))
        data = build_zengin_file(s, created["id"]).splitlines()
        self.assertEqual([row[1:5] for row in data[1:-2]], [b"8001", b"8001", b"8002"])

    def test_missing_overlap_test_data_or_duplicate_blocks_all_contracts(self):
        s = self.session
        f = self.profiles[-1]
        saved = deepcopy(f.debit_contracts)
        for values in (
            None,
            [],
            saved + saved,
            [dict(saved[0], start="2027-02")],
            [dict(saved[0], contract_id=self.a)],
            [dict(saved[0], customer_number="99")],
        ):
            f.debit_contracts = values
            s.commit()
            with self.assertRaises(ZenginError):
                self.create(self.a)
        f.debit_contracts = saved
        f.account_number = "7654321"
        s.commit()
        with self.assertRaises(ZenginError):
            self.create(self.a)
        f.account_number = "0835472"
        self.profiles[0].debit_contracts = deepcopy(self.profiles[1].debit_contracts)
        s.commit()
        with self.assertRaises(ZenginError):
            self.create(self.b)
        self.assertEqual(list(s.exec(select(ZenginExport))), [])

    def test_schedule_and_preview_revalidated_on_post(self):
        s = self.session
        setting = self.settings[0]
        preview = self.plan().groups[self.a].preview
        original = deepcopy(setting.contract_config)
        config = deepcopy(original)
        config["schedules"]["2027-01"]["date"] = "2027-02-15"
        setting.contract_config = config
        verify_setting(setting, "再確認")
        s.commit()
        with self.assertRaises(ZenginError):
            create_zengin_export(s, self.month, contract_id=self.a, expected_preview=preview)
        setting.contract_config = dict(original, schedules={"2027-02": config["schedules"]["2027-01"]})
        verify_setting(setting, "再確認")
        s.commit()
        with self.assertRaises(ZenginError):
            self.create(self.b)

    def test_cancel_only_unsent_batch_and_recheck_then_recreate(self):
        s = self.session
        a = self.create(self.a)
        b = self.create(self.b)
        mark_zengin_export_submitted(s, a)
        direct = f"{self.url}/exports/{b}"
        url = f"{self.url}/contracts/{self.b}"
        self.assertIn("2,000円", self.client.get(f"{self.url}?contract_id={self.b}").text)
        self.client.post(direct, data={"action": "cancel", "reason": "未確認"})
        self.assertEqual(self.plan().groups[self.b].export.id, b)
        response = self.client.post(
            direct, data={"action": "cancel", "reason": "確認", "confirmed": True}
        )
        self.assertIn("金額確認", response.text)
        plan = self.plan()
        self.assertEqual(plan.cycle.status, BillingCycleStatus.exported)
        self.assertTrue(plan.groups[self.b].needs_review)
        self.assertEqual(plan.groups[self.a].export.id, a)
        with self.assertRaises(ZenginError):
            self.create(self.b)
        token = plan.groups[self.b].preview
        self.assertIn(
            "再作成できます", self.client.post(url, data={"action": "review", "preview": token}).text
        )
        self.assertIn("変更", self.client.post(url, data={"action": "create", "preview": token}).text)
        preview = self.plan().groups[self.b].preview
        page = self.client.post(url, data={"action": "create", "preview": preview})
        self.assertIn("提出を記録する", page.text)
        new = self.plan().groups[self.b].export.id
        self.assertNotEqual(new, b)
        self.assertEqual(self.client.get(f"/billing/zengin/exports/{b}/download").status_code, 400)
        self.assertIn("取消済み", self.client.get(self.url + "?history=1").text)

    def test_unsubmitted_replacement_uses_new_filename_and_only_original_members(self):
        s = self.session
        a = self.create(self.a)
        b = self.create(self.b)
        original = build_zengin_file(s, a)
        s.rollback()
        replacement = supersede_zengin_export(s, a, reason="旧版を破棄済み", created_by="園長")
        self.assertNotEqual(replacement.file_name, s.get(ZenginExport, a).file_name)
        self.assertEqual(replacement.contract_id, self.a)
        self.assertEqual(self.plan().groups[self.b].export.id, b)
        self.assertEqual(self.client.get(f"/billing/zengin/exports/{a}/download").status_code, 400)
        download = self.client.get(f"/billing/zengin/exports/{replacement.id}/download")
        self.assertEqual(download.content, original)
        self.assertIn(replacement.file_name, download.headers["Content-Disposition"])
        mark_zengin_export_submitted(s, replacement.id)
        self.assertFalse(import_result_file(s, self.result(replacement.id), replacement.id).errors)
        self.assertEqual(self.plan().cycle.status, BillingCycleStatus.exported)

    def test_real_file_preview_and_partial_results_preserve_other_batch(self):
        s = self.session
        a = self.create(self.a)
        mark_zengin_export_submitted(s, a)
        data = self.result(a, fail=True)
        url = f"{self.url}/exports/{a}/results"

        def upload(content, preview=""):
            return self.client.post(
                url, files={"file": ("result.txt", content)}, data={"preview": preview}
            )

        check = upload(data)
        self.assertEqual(check.status_code, 200)
        self.assertEqual(check.json()["failed"], 1)
        self.assertIsNone(self.plan().groups[self.a].export.result_imported_at)
        self.assertEqual(upload(data[:96] + b"8888888" + data[103:]).status_code, 422)
        self.assertEqual(upload(data[:123] + b"8010" + data[127:]).status_code, 422)
        self.assertIn("変わりました", upload(data + b" ", check.json()["preview"]).text)
        setting = self.settings[0]
        setting.collector_code = "0009871566"
        verify_setting(setting, "再照合")
        s.commit()
        self.assertIn("振替不能 1件", upload(data, check.json()["preview"]).text)
        dashboard = self.client.get(self.url)
        self.assertIn("委託者末尾 3450", dashboard.text)
        self.assertNotIn("委託者末尾 1566", dashboard.text)
        self.assertEqual(self.plan().cycle.status, BillingCycleStatus.exported)
        self.assertEqual(upload(data).status_code, 422)
        b = self.create(self.b)
        mark_zengin_export_submitted(s, b)
        wrong = import_result_file(s, data, b)
        self.assertTrue(wrong.errors)
        self.assertEqual(self.plan().cycle.status, BillingCycleStatus.exported)
        self.assertFalse(import_result_file(s, self.result(b), b).errors)
        self.assertEqual(self.plan().cycle.status, BillingCycleStatus.result_imported)
        self.assertEqual(
            [c.status for c in self.plan().claims],
            [BillingClaimStatus.failed, BillingClaimStatus.paid, BillingClaimStatus.paid],
        )

    def test_result_of_legacy_submission_still_importable_after_contract_conversion(self):
        s = self.session
        setting = self.settings[0]
        config = deepcopy(setting.contract_config)
        for unused in self.settings[1:]:
            s.delete(unused)
        setting.contract_config = None
        verify_setting(setting, "旧設定")
        for profile in self.profiles:
            profile.debit_contracts = None
        s.commit()
        old = create_zengin_export(s, self.month)
        mark_zengin_export_submitted(s, old.id)
        data = self.result(old.id, fail=True)
        setting.contract_config = config
        verify_setting(setting, "新設定")
        s.commit()
        self.assertIn("従来の提出分の結果取込", self.client.get("/billing/").text)
        page = self.client.get(self.url + "?history=1")
        self.assertIn("結果を照合する", page.text)
        url = f"{self.url}/exports/{old.id}/results"
        files = {"file": ("result.txt", data)}
        preview = self.client.post(url, files=files).json()["preview"]
        result = self.client.post(url, files=files, data={"preview": preview})
        self.assertIn("振替不能 1件", result.text)
        self.assertEqual(self.plan().cycle.status, BillingCycleStatus.result_imported)
        self.assertIsNone(s.get(ZenginExport, old.id).contract_id)

    def test_first_debit_cannot_be_consumed_by_two_months(self):
        s = self.session
        setting = self.settings[0]
        config = deepcopy(setting.contract_config)
        config["schedules"]["2027-02"] = {"date": "2027-03-10", "deadline": "2027-03-03"}
        setting.contract_config = config
        verify_setting(setting, "照合")
        next_cycle = BillingCycle(
            year_month="2027-02",
            period_start=date(2027, 2, 1),
            period_end=date(2027, 2, 28),
            withdrawal_date=date(2027, 3, 10),
            status=BillingCycleStatus.confirmed,
        )
        s.add(next_cycle)
        s.flush()
        s.add(
            BillingClaim(
                family_id=self.profiles[0].family_id,
                billing_cycle_id=next_cycle.id,
                total_amount=3000,
                payment_method=BillingPaymentMethod.direct_debit,
                status=BillingClaimStatus.confirmed,
            )
        )
        s.commit()
        a = self.create(self.a)
        with self.assertRaises(ZenginError):
            create_zengin_export(s, next_cycle.id, contract_id=self.a)
        mark_zengin_export_submitted(s, a)
        later = create_zengin_export(s, next_cycle.id, contract_id=self.a)
        self.assertEqual(build_zengin_file(s, later.id).splitlines()[1][90:91], b"0")

    def test_bank_header_identity_protects_against_duplicate_submissions(self):
        s = self.session
        first, second = self.settings[:2]
        second.collector_code = first.collector_code
        second.withdrawal_bank_code = first.withdrawal_bank_code
        second.contract_config = dict(
            second.contract_config, schedules=deepcopy(first.contract_config["schedules"])
        )
        verify_setting(second, "照合")
        s.commit()
        self.assertTrue(self.plan().blocked)
        for key in (self.a, self.b):
            with self.assertRaises(ZenginError):
                self.create(key)
        self.assertEqual(list(s.exec(select(ZenginExport))), [])

    def test_unknown_code_and_wrong_accounts_never_partially_update_results(self):
        s = self.session
        a = self.create(self.a)
        mark_zengin_export_submitted(s, a)
        data = self.result(a)
        for offset in (96, 122 + 1, 122 + 20, 122 + 43, 122 + 111):
            bad = data[:offset] + b"7" + data[offset + 1 :]
            self.assertTrue(import_result_file(s, bad, a).errors)
            self.assertTrue(all(c.result_code is None for c in self.plan().claims))
        self.assertFalse(import_result_file(s, data, a).errors)

    def test_view_only_cannot_see_or_mutate_contracts(self):
        self.fx.current_user = StaffUser(role=Role.VIEW_ONLY, name="閲覧")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(
            self.client.post(self.url + f"/contracts/{self.a}", data={"action": "create"}).status_code,
            403,
        )
        self.fx.current_user = StaffUser(role=Role.CAN_EDIT, name="職員")
        response = self.client.get(self.url + f"?contract_id={self.a}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("0835472", response.text)
        self.assertNotIn("•••5472", response.text)
        self.assertNotIn("•••3579", response.text)
        self.assertNotIn("0314223450", response.text)
