"""Synthetic debit failures, followed through the next-month review workflow."""
from datetime import date
from unittest import TestCase

from sqlmodel import select

import test_billing_monthly_debits as monthly
from auth import Role, StaffUser
from billing_bank_service import verify_setting
from billing_retry_service import month_after
from models import (
    BillingChargeLine, BillingChargeSourceType, BillingClaim, BillingClaimStatus,
    BillingCycle, BillingCycleStatus, BillingPaymentMethod, BillingRetry, Child, ChildStatus, FeeItem, ZenginExport,
)
from time_utils import utc_now
from zengin_service import build_zengin_file, create_zengin_export, import_result_file, mark_zengin_export_submitted


class RetryTests(TestCase):
    def setUp(self):
        flow = monthly.MonthlyDebits()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        self.flow, self.client, self.s = flow, flow.client, flow.session
        self.url = flow.url + "/retry"
        eid = flow.create(flow.a)
        mark_zengin_export_submitted(self.s, eid)
        self.assertFalse(import_result_file(self.s, flow.result(eid, fail=True), eid).errors)
        self.src = self.s.exec(select(BillingClaim).where(BillingClaim.result_code == "1")).one()
        self.target = BillingCycle(
            year_month="2027-02", period_start=date(2027, 2, 1), period_end=date(2027, 2, 28),
            withdrawal_date=date(2027, 2, 25), status=BillingCycleStatus.generated,
        )
        self.s.add(self.target)
        self.s.commit()
        self.target_id = self.target.id

    def page(self):
        self.s.expire_all()
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertIn("no-store", page.headers["cache-control"])
        return page

    def data(self, op):
        state = self.page().context
        row = state["rows"][0] if op in ("add", "cancel") else None
        return dict(operation=op, claim_id=row["source"].id if row else 0,
                    step="review", version=(row or state)["version"], checked=op == "add",
                    reason="別の方法で回収するため" if op == "cancel" else "")

    def post(self, data):
        result = self.client.post(self.url, data=data, follow_redirects=False)
        self.s.expire_all()
        return result

    def review(self, op):
        data = self.data(op)
        result = self.post(data)
        self.assertEqual(result.status_code, 200, result.text[-1400:])
        return dict(data, step="save", token=result.context["token"])

    def save(self, op):
        self.assertEqual(self.post(self.review(op)).status_code, 303)

    def test_signed_add_recalculate_cancel_and_retry_again(self):
        fee = FeeItem(code="regular", name="月額", category="other", charge_unit="family")
        dest = BillingClaim(billing_cycle_id=self.target_id, family_id=self.src.family_id,
                            payment_method=BillingPaymentMethod.direct_debit, total_amount=4500)
        self.s.add_all([fee, dest])
        self.s.flush()
        self.s.add(BillingChargeLine(
            billing_claim_id=dest.id, fee_item_id=fee.id, amount=4500, description="月額",
            source_type=BillingChargeSourceType.manual,
        ))
        self.s.commit()
        self.assertEqual(self.post(dict(self.data("add"), checked=False)).status_code, 409)
        form = self.review("add")
        self.assertIsNone(self.s.exec(select(BillingRetry)).first())
        self.assertEqual(self.post(dict(form, token="invalid")).status_code, 409)
        self.assertEqual(self.post(form).status_code, 303)
        self.assertEqual(self.post(form).status_code, 409)
        history = self.s.exec(select(BillingRetry)).one()
        item = self.s.get(BillingChargeLine, history.item_id)
        self.assertTrue(item.is_locked)
        self.assertEqual(item.source_claim_id, self.src.id)
        self.assertEqual(item.source_type, BillingChargeSourceType.carryover)
        self.assertEqual((history.created_by, history.amount, dest.total_amount), ("園長", 3000, 7500))
        self.assertEqual(self.src.status, BillingClaimStatus.failed)
        self.assertEqual(self.src.carried_over_to_claim_id, dest.id)
        self.assertIn("7,500円", self.page().text)
        self.assertEqual(self.post(dict(self.data("cancel"), reason=" ")).status_code, 409)
        form = self.review("cancel")
        self.assertEqual(self.post(dict(form, reason="changed")).status_code, 409)
        self.assertEqual(self.post(form).status_code, 303)
        self.assertEqual(dest.total_amount, 4500)
        self.assertIsNone(self.src.carried_over_to_claim_id)
        self.assertEqual(self.src.result_code, "1")
        self.assertIsNotNone(history.canceled_at)
        self.assertIn(history.canceled_reason, self.page().text)
        self.save("add")
        self.assertEqual(dest.total_amount, 7500)
        self.assertEqual(len(self.s.exec(select(BillingRetry)).all()), 2)
        self.assertEqual(self.post(form).status_code, 409)

    def test_add_and_confirm_then_lock_and_admin_reopen(self):
        self.save("add")
        self.save("confirm")
        self.assertEqual(self.target.status, BillingCycleStatus.confirmed)
        dest = self.s.get(BillingClaim, self.src.carried_over_to_claim_id)
        self.assertEqual((dest.status, dest.total_amount), (BillingClaimStatus.confirmed, 3000))
        self.assertEqual(self.post(self.data("cancel")).status_code, 409)
        self.flow.fx.current_user = StaffUser(role=Role.CAN_EDIT, name="担当")
        self.assertEqual(self.post(self.data("unconfirm")).status_code, 403)
        self.flow.fx.current_user = StaffUser(role=Role.ADMIN, name="園長")
        self.save("unconfirm")
        self.assertEqual(self.target.status, BillingCycleStatus.generated)
        self.save("cancel")
        self.assertEqual(dest.total_amount, 0)

    def test_family_level_retry_survives_table_edits_and_is_exported_just_once(self):
        setting = self.flow.settings[0]
        config = setting.contract_config
        setting.contract_config = dict(config, schedules={
            **config["schedules"], "2027-02": {"date": "2027-02-25", "deadline": "2027-02-18"},
        })
        verify_setting(setting, "管理者")
        child = Child(
            family_id=self.src.family_id, last_name="架空", first_name="一郎",
            last_name_kana="カクウ", first_name_kana="イチロウ",
            birth_date=date(2023, 1, 1), enrollment_date=date(2026, 4, 1), status=ChildStatus.enrolled,
        )
        self.s.add(child)
        self.s.commit()
        self.save("add")
        stale = self.review("cancel")
        dest = self.s.get(BillingClaim, self.src.carried_over_to_claim_id)
        url = f"/billing/cycles/{self.target_id}/child-charges/table"
        for amount in ("450", "0", "500"):
            result = self.client.post(url, data={
                "charge_baseline": self.client.get(url.removesuffix("/table")).context["charge_baseline"],
                f"amount_monthly_meal_{child.id}": amount, f"amount_debit_retry_{child.id}": "0",
            }, follow_redirects=False)
            self.assertEqual(result.status_code, 303)
            self.s.expire_all()
            self.assertEqual(dest.total_amount, 3000 + int(amount))
        self.assertEqual(self.post(stale).status_code, 409)
        self.save("confirm")
        export = create_zengin_export(self.s, self.target_id, contract_id=setting.id)
        details = build_zengin_file(self.s, export.id).splitlines()[1:-2]
        self.assertEqual([int(d[80:90]) for d in details], [3500])
        self.assertEqual(self.post(self.data("cancel")).status_code, 409)
        self.assertEqual(self.src.status, BillingClaimStatus.failed)

    def test_unsubmitted_export_history_blocks_reopening_by_either_route(self):
        self.target.status = BillingCycleStatus.confirmed
        self.s.add(ZenginExport(
            billing_cycle_id=self.target_id, file_name="sample.txt", content_hash="old",
            withdrawal_date=self.target.withdrawal_date, created_by="担当",
        ))
        self.s.commit()
        self.assertEqual(self.post(self.data("unconfirm")).status_code, 409)
        self.assertEqual(self.client.post(f"/billing/cycles/{self.target_id}/unconfirm").status_code, 409)

    def test_changed_recovery_and_invalid_source_never_added(self):
        form = self.review("add")
        self.src.paid_at = utc_now()
        self.s.commit()
        self.assertEqual(self.post(form).status_code, 409)
        self.src.paid_at = None
        self.src.result_code = "2"
        self.s.commit()
        self.assertEqual(self.post(self.data("add")).status_code, 409)
        self.src.result_code = "1"
        self.target.status = BillingCycleStatus.closed
        self.s.commit()
        self.assertEqual(self.post(form).status_code, 409)
        self.assertIsNone(self.s.exec(select(BillingRetry)).first())

    def test_external_payment_after_scheduling_blocks_confirmation_but_allows_removal(self):
        self.save("add")
        self.src.paid_at = utc_now()
        self.s.commit()
        self.assertEqual(self.post(self.review("confirm")).status_code, 409)
        self.assertEqual(self.client.post(f"/billing/cycles/{self.target_id}/confirm").status_code, 409)
        self.save("cancel")
        self.assertIsNotNone(self.src.paid_at)
        self.assertEqual(self.post(self.data("add")).status_code, 409)

    def test_only_the_immediately_following_month_and_editors(self):
        self.assertEqual(month_after("2026-12"), "2027-01")
        form = self.review("add")
        self.target.year_month = "2027-03"
        self.s.commit()
        self.assertIn("翌月の請求月を作成", self.page().text)
        self.assertEqual(self.post(form).status_code, 409)
        self.flow.fx.current_user = StaffUser(role=Role.VIEW_ONLY, name="閲覧")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(form).status_code, 403)
