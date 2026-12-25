"""Exercise the mandate workflow with in-memory families and signed review forms."""
from datetime import date
from unittest import TestCase

from sqlmodel import Session, select

import test_billing_zengin as fixtures
import test_billing_monthly_debits as monthly
from auth import Role, StaffUser
from billing_bank_service import verify_setting
from models import (
    BillingClaim, BillingClaimStatus, BillingCycle, BillingCycleStatus, BillingPaymentMethod,
    BillingSetting, Family, FamilyBillingProfile, FamilyBillingProfileChangeLog, ZenginExport,
    ZenginExportStatus,
)
from zengin_service import (
    ZenginError, build_zengin_file, create_zengin_export, import_result_file, mark_zengin_export_submitted,
)


class FamilyMandateTests(TestCase):
    def setUp(self):
        fx = fixtures.BillingAccountPermissionTests()
        fx.setUp()
        self.addCleanup(fx.tearDown)
        self.fx, self.client, self.engine = fx, fx.client, fx.engine
        self.office = StaffUser(role=Role.CAN_EDIT, name="事務", user_id=fx.office_id)
        fx.current_user = self.office
        with Session(self.engine) as session:
            self.family = session.get(FamilyBillingProfile, fx.profile_id).family_id
            self.contracts = []
            for i, targets in enumerate((["0005"], ["0004"], ["0004", "0005"])):
                setting = fixtures.bank_setting()
                setting.collector_code = "023410899" + str(i)
                setting.contract_config = {
                    "title": f"契約{i}", "provider": f"提出先{i}",
                    "service": "bank" if i < 2 else "agency", "format": "zengin",
                    "target": targets, "start": "2026-04", "end": "",
                    "schedules": {"2026-08": {"date": "2026-09-10", "deadline": "2026-09-01"}},
                }
                verify_setting(setting, "管理者")
                session.add(setting)
                session.flush()
                self.contracts.append(setting.id)
            session.add(BillingClaim(
                billing_cycle_id=fx.cycle_id, family_id=self.family, total_amount=500,
                payment_method=BillingPaymentMethod.direct_debit, status=BillingClaimStatus.confirmed,
            ))
            session.commit()

    def data(self, **kwargs):
        page = self.client.get(self.fx.page_url)
        ctx = page.context["family_form"]
        values = dict(ctx["values"], version=ctx["version"])
        values.update(self.fx._profile_form_data())
        values.update(contract_id=str(self.contracts[0]), customer_number="00400000000000001234",
                      start="2026-08", end="")
        values.update(kwargs)
        return values

    def post(self, action, data):
        return self.client.post(self.fx.update_url + "/" + action, data=data, follow_redirects=False)

    def review(self, **kwargs):
        page = self.post("review", self.data(**kwargs))
        self.assertEqual(page.status_code, 200, page.text[-1400:])
        state = page.context["family_form"]
        self.assertTrue(state["review"])
        return dict(state["values"], version=state["version"], review_token=state["token"], verified="1")

    def test_capture_only_after_confirmation_and_preserve_legacy_profile_number(self):
        page = self.client.get(self.fx.page_url)
        self.assertIn("no-store", page.headers["cache-control"])
        self.assertIn("契約2", page.text)
        self.assertNotIn("0063579", page.text)
        self.assertNotIn("0234108991", page.text)
        self.assertNotIn("cdn.tailwindcss", page.text)
        for key in self.data():
            self.assertIn(f'name="{key}"', page.text)
        form = self.review()
        self.assertEqual(self.post("modify", form).context["family_form"]["values"]["account_number"], "1111222")
        self.assertEqual(self.post("save", dict(form, verified="")).status_code, 400)
        self.assertEqual(self.post("save", dict(form, review_token="")).status_code, 409)
        self.assertEqual(self.post("save", dict(form, account_number="1111223")).status_code, 409)
        self.assertEqual(self.post("save", dict(form, contract_id=str(self.contracts[-1]))).status_code, 409)
        with Session(self.engine) as session:
            self.assertIsNone(session.get(FamilyBillingProfile, self.fx.profile_id).debit_contracts)
        saved = self.post("save", form)
        self.assertEqual(saved.status_code, 303)
        self.assertNotIn("1111222", saved.headers["location"])
        listing = self.client.get(saved.headers["location"])
        self.assertIn("契約0", listing.text)
        self.assertIn("500円", listing.text)
        self.assertNotIn("1111222", listing.text)
        self.assertNotIn(form["customer_number"], listing.text)
        self.assertEqual(self.post("save", form).status_code, 409)
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            self.assertEqual(profile.customer_number, "00100000000000009999")
            self.assertEqual(profile.debit_contracts, [{
                "contract_id": self.contracts[0], "start": "2026-08", "end": "",
                "customer_number": form["customer_number"],
            }])
            log = session.exec(select(FamilyBillingProfileChangeLog)).one()
            self.assertIn("debit_contracts", log.changed_fields)
            self.assertNotIn("1111222", str(log))

    def test_no_legacy_bypass_and_permissions_checked_on_every_action(self):
        form = self.review()
        self.assertEqual(self.client.post(self.fx.update_url, data=form).status_code, 409)
        self.fx.current_user = StaffUser(role=Role.CAN_EDIT, name="担任", user_id=self.fx.teacher_id)
        self.assertEqual(self.client.get("/billing/accounts").status_code, 403)
        teacher = self.client.get(self.fx.page_url)
        self.assertNotIn('name="account_number"', teacher.text)
        self.assertNotIn("契約0", teacher.text)
        for action in ("review", "modify", "save"):
            self.assertEqual(self.post(action, form).status_code, 403)

    def test_new_family_with_one_candidate_requires_confirmation_and_separate_internal_number(self):
        with Session(self.engine) as session:
            session.delete(session.get(FamilyBillingProfile, self.fx.profile_id))
            for setting_id in self.contracts[1:]:
                session.delete(session.get(BillingSetting, setting_id))
            session.commit()
        state = self.client.get(self.fx.page_url).context["family_form"]
        self.assertEqual(state["values"]["contract_id"], str(self.contracts[0]))
        self.assertEqual(state["values"]["customer_number"], "001" + str(self.family).zfill(17))
        with Session(self.engine) as session:
            self.assertIsNone(session.exec(select(FamilyBillingProfile)).first())
        data = self.review()
        self.assertEqual(data["new_code"], "1")
        self.assertEqual(self.post("save", data).status_code, 303)
        with Session(self.engine) as session:
            profile = session.exec(select(FamilyBillingProfile)).one()
            self.assertNotEqual(profile.customer_number, data["customer_number"])
            self.assertEqual(profile.debit_contracts[0]["customer_number"], data["customer_number"])

    def test_future_period_cannot_be_overwritten(self):
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            profile.debit_contracts = [dict(
                contract_id=self.contracts[2], start="2026-11", end="", customer_number=profile.customer_number,
            )]
            session.commit()
        conflict = self.post("review", self.data())
        self.assertEqual(conflict.status_code, 400)
        self.assertIn("適用期間と重複", conflict.text)
        data = self.review(end="2026-10")
        self.assertEqual(self.post("save", data).status_code, 303)
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            self.assertEqual([r["start"] for r in profile.debit_contracts], ["2026-08", "2026-11"])

    def test_stale_review_and_invalid_values_are_not_saved(self):
        for key, value in (
            ("account_number", "7654321"), ("bank_code", "0004"),
            ("start", "2026-13"), ("start", "2026-02"), ("end", "2026-07"),
            ("customer_number", "1"), ("customer_number", "４" * 20),
            ("account_holder_kana", "全角氏名"), ("contract_id", "1234567"),
        ):
            with self.subTest(key=key):
                result = self.post("review", self.data(**{key: value}))
                self.assertEqual(result.status_code, 400)
                self.assertIn("UPDATED BRANCH", result.text)
        form = self.review()
        with Session(self.engine) as session:
            setting = session.get(BillingSetting, self.contracts[0])
            setting.contract_config = dict(setting.contract_config, title="名称変更")
            verify_setting(setting, "担当")
            session.commit()
        self.assertEqual(self.post("save", form).status_code, 409)

    def test_unassigned_allowed_then_agency_and_cash(self):
        for contract, method in (("", "direct_debit"), (str(self.contracts[2]), "direct_debit"), ("", "cash")):
            data = self.review(contract_id=contract, payment_method=method)
            self.assertEqual(self.post("save", data).status_code, 303)
            with Session(self.engine) as session:
                profile = session.get(FamilyBillingProfile, self.fx.profile_id)
                self.assertEqual(bool(profile.debit_contracts), bool(contract))
                claim = session.exec(select(BillingClaim)).one()
                self.assertEqual(claim.payment_method.name, method)

    def test_reassignment_closes_old_period_but_retains_its_customer(self):
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            profile.debit_contracts = [dict(
                contract_id=self.contracts[0], start="2026-04", end="", customer_number=profile.customer_number,
            )]
            session.commit()
        form = self.review(contract_id=str(self.contracts[2]), start="2026-04")
        self.assertEqual(form["start"], "2026-08")
        self.assertEqual(self.post("save", form).status_code, 303)
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            self.assertEqual(profile.debit_contracts[0]["end"], "2026-07")
            self.assertEqual(profile.debit_contracts[0]["customer_number"], profile.customer_number)
            self.assertEqual(profile.debit_contracts[1]["contract_id"], self.contracts[2])

    def test_paper_received_before_activation_preserves_first_use(self):
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            profile.new_code = "0"
            session.commit()
        for status in ("paper_received", "active"):
            form = self.review(new_code="0", direct_debit_status=status)
            self.assertEqual(form["new_code"], "1")
            self.assertEqual(self.post("save", form).status_code, 303)
        with Session(self.engine) as session:
            export = create_zengin_export(session, self.fx.cycle_id, contract_id=self.contracts[0])
            self.assertEqual(build_zengin_file(session, export.id).splitlines()[1][90:91], b"1")

    def test_first_mandate_after_legacy_zero_is_reviewed_saved_and_written_to_byte_91(self):
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            self.assertIsNone(profile.debit_contracts)
            profile.account_number = "1111222"
            profile.account_holder_kana = "UPDATED HOLDER"
            profile.new_code = "0"
            session.commit()
        form = self.review(new_code="0")
        self.assertEqual(form["new_code"], "1")
        with Session(self.engine) as session:
            self.assertEqual(session.get(FamilyBillingProfile, self.fx.profile_id).new_code, "0")
        self.assertEqual(self.post("save", form).status_code, 303)
        with Session(self.engine) as session:
            self.assertEqual(session.get(FamilyBillingProfile, self.fx.profile_id).new_code, "1")
            export = create_zengin_export(session, self.fx.cycle_id, contract_id=self.contracts[0])
            detail = build_zengin_file(session, export.id).splitlines()[1]
            self.assertEqual(detail[:1], b"2")
            self.assertEqual(detail[90:91], b"1")
            self.assertEqual(detail[91:111], form["customer_number"].encode("ascii"))

    def test_zero_policy_overrides_first_use_and_account_change_on_review_and_save(self):
        contract_id = self.contracts[2]
        with Session(self.engine) as session:
            session.delete(session.get(FamilyBillingProfile, self.fx.profile_id))
            setting = session.get(BillingSetting, contract_id)
            setting.contract_config = dict(setting.contract_config, new_code_policy="zero")
            verify_setting(setting, "管理者")
            session.commit()
        for source, account in (("1", "1111222"), ("2", "1111223")):
            with self.subTest(source=source):
                form = self.review(contract_id=str(contract_id), new_code=source, account_number=account)
                self.assertEqual(form["new_code"], "0")
                self.assertEqual(self.post("save", form).status_code, 303)
                with Session(self.engine) as session:
                    profile = session.exec(select(FamilyBillingProfile)).one()
                    self.assertEqual((profile.new_code, profile.account_number), ("0", account))
        with Session(self.engine) as session:
            export = create_zengin_export(session, self.fx.cycle_id, contract_id=contract_id)
            detail = build_zengin_file(session, export.id).splitlines()[1]
            self.assertEqual(detail[43:50], b"1111223")
            self.assertEqual(detail[90:91], b"0")

    def test_migration_and_switch_start_at_one_but_existing_mandate_keeps_code(self):
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            profile.account_number = "1111222"
            profile.account_holder_kana = "UPDATED HOLDER"
            profile.new_code = "0"
            session.commit()
        self.assertEqual(self.review(new_code="0")["new_code"], "1")
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            profile.debit_contracts = [dict(
                contract_id=self.contracts[0], start="2026-04", end="2026-07",
                customer_number=profile.customer_number,
            )]
            session.commit()
        self.assertEqual(self.review(new_code="0")["new_code"], "0")
        form = self.review(contract_id=str(self.contracts[2]), new_code="0")
        self.assertEqual(form["new_code"], "1")
        self.assertEqual(self.post("save", form).status_code, 303)
        with Session(self.engine) as session:
            self.assertEqual(session.get(FamilyBillingProfile, self.fx.profile_id).new_code, "1")

    def _partial_results(self, other_status=ZenginExportStatus.result_imported, pending=False):
        with Session(self.engine) as session:
            cycle = session.get(BillingCycle, self.fx.cycle_id)
            cycle.status = BillingCycleStatus.exported
            other = Family(family_name="他契約の家族")
            session.add(other)
            for idx, status in enumerate([other_status, ZenginExportStatus.canceled]):
                export = ZenginExport(
                    billing_cycle_id=cycle.id, contract_id=self.contracts[idx],
                    withdrawal_date=cycle.withdrawal_date, file_name=f"data-{idx}.txt",
                    content_hash=f"dummy-{idx}", total_count=1, total_amount=500, created_by="担当",
                    status=status,
                )
                session.add(export)
                session.flush()
                if idx == 0:
                    session.add(BillingClaim(
                        billing_cycle_id=cycle.id, family_id=other.id, status=BillingClaimStatus.failed,
                        payment_method=BillingPaymentMethod.direct_debit, total_amount=500,
                        zengin_export_id=export.id,
                    ))
            if pending:
                family = Family(family_name="未作成の家族")
                session.add(family)
                session.flush()
                session.add(BillingClaim(
                    billing_cycle_id=cycle.id, family_id=family.id, status=BillingClaimStatus.confirmed,
                    payment_method=BillingPaymentMethod.direct_debit, total_amount=500,
                ))
            session.commit()

    def _switch_to_cash(self):
        self.assertEqual(self.post("save", self.review(payment_method="cash")).status_code, 303)
        with Session(self.engine) as session:
            return session.get(BillingCycle, self.fx.cycle_id).status

    def test_cash_after_cancel_completes_month_when_others_already_imported(self):
        self._partial_results()
        self.assertEqual(self._switch_to_cash(), BillingCycleStatus.result_imported)

    def test_cash_after_cancel_does_not_finish_month_with_pending_debit(self):
        self._partial_results(pending=True)
        self.assertEqual(self._switch_to_cash(), BillingCycleStatus.exported)

    def test_cash_after_cancel_does_not_finish_month_with_submitted_file(self):
        self._partial_results(other_status=ZenginExportStatus.submitted)
        self.assertEqual(self._switch_to_cash(), BillingCycleStatus.exported)

    def test_prepared_cash_claim_stays_out_of_totals_until_explicit_monthly_resave(self):
        self.assertEqual(self.post("save", self.review(payment_method="cash")).status_code, 303)
        with Session(self.engine) as session:
            cycle = BillingCycle(
                year_month="2026-09", period_start=date(2026, 9, 1), period_end=date(2026, 9, 30),
                withdrawal_date=date(2026, 10, 27), status=BillingCycleStatus.confirmed,
            )
            session.add(cycle)
            session.flush()
            september = cycle.id
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            session.add(BillingClaim(
                billing_cycle_id=september, family_id=self.family, status=BillingClaimStatus.confirmed,
                payment_method=profile.payment_method, total_amount=600,
            ))
            contract = session.get(BillingSetting, self.contracts[0])
            config = contract.contract_config
            contract.contract_config = dict(config, schedules={
                **config["schedules"], "2026-09": {"date": "2026-10-12", "deadline": "2026-10-01"}
            })
            verify_setting(contract, "担当")
            session.commit()
        self.assertEqual(self.post("save", self.review()).status_code, 303)
        august = self.client.get(f"/billing/debits/{self.fx.cycle_id}").context
        self.assertFalse(august["plan"].blocked)
        self.assertEqual(august["total"], 500)
        self.fx.cycle_id = september
        url = f"/billing/debits/{september}"
        page = self.client.get(url)
        self.assertEqual(page.context["total"], 0)
        self.assertTrue(page.context["plan"].blocked)
        self.assertIn("支払方法が異なる請求 1件", page.text)
        self.assertIn("現金　600円", page.text)
        self.assertIn(self.fx.page_url + "#account-profile", page.text)
        account_page = self.client.get(self.fx.page_url)
        self.assertIn("この月の請求は「現金」", account_page.text)
        self.assertIn("支払方法を確認して再保存", self.client.get("/billing/accounts").text)
        self.fx.current_user = StaffUser(role=Role.CAN_EDIT, name="担任", user_id=self.fx.teacher_id)
        staff = self.client.get(url)
        self.assertIn("担当者に", staff.text)
        self.assertNotIn("#account-profile", staff.text)
        self.fx.current_user = self.office
        # Reconfirm the payment method without changing the pending first-use code.
        form = self.review(new_code=account_page.context["family_form"]["values"]["new_code"])
        self.assertTrue(self.client.get(url).context["plan"].blocked)
        self.assertEqual(self.post("save", form).status_code, 303)
        resolved = self.client.get(url).context
        self.assertEqual(resolved["total"], 600)
        self.assertFalse(resolved["plan"].blocked)

    def test_non_debit_outside_contract_or_mandate_period_keeps_month_clear(self):
        self.assertEqual(self.post("save", self.review()).status_code, 303)
        url = f"/billing/debits/{self.fx.cycle_id}"
        with Session(self.engine) as session:
            claim = session.exec(select(BillingClaim)).one()
            claim.payment_method = BillingPaymentMethod.bank_transfer
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            row = profile.debit_contracts[0]
            profile.debit_contracts = [dict(row, start="2026-09")]
            session.commit()
            self.assertFalse(self.client.get(url).context["plan"].blocked)
            profile.debit_contracts = [row]
            setting = session.get(BillingSetting, self.contracts[0])
            setting.contract_config = dict(setting.contract_config, end="2026-07")
            verify_setting(setting, "担当")
            session.commit()
            self.assertFalse(self.client.get(url).context["plan"].blocked)
            setting.contract_config = dict(setting.contract_config, end="")
            verify_setting(setting, "担当")
            session.get(BillingCycle, self.fx.cycle_id).status = BillingCycleStatus.closed
            session.commit()
            self.assertFalse(self.client.get(url).context["plan"].blocked)
            self.assertNotIn("支払方法を確認して再保存", self.client.get("/billing/accounts").text)

    def test_confirming_existing_cash_claim_can_complete_other_imported_batches(self):
        self.assertEqual(self.post("save", self.review()).status_code, 303)
        with Session(self.engine) as session:
            session.exec(select(BillingClaim)).one().payment_method = BillingPaymentMethod.cash
            session.commit()
        self._partial_results()
        self.assertEqual(self._switch_to_cash(), BillingCycleStatus.result_imported)

    def test_other_family_with_same_customer_only_blocks_same_contract(self):
        with Session(self.engine) as session:
            family = Family(family_name="口座別家族")
            session.add(family)
            session.flush()
            session.add(FamilyBillingProfile(
                family_id=family.id, customer_number="01100000000000000056",
                debit_contracts=[dict(contract_id=self.contracts[0], start="2026-03", end="",
                                      customer_number="00400000000000001234")],
            ))
            session.commit()
        result = self.post("review", self.data())
        self.assertEqual(result.status_code, 400)
        self.assertNotIn("口座別家族", result.text)
        self.assertIn("重複", result.text)
        self.assertEqual(self.post("save", self.review(contract_id=str(self.contracts[2]))).status_code, 303)

    def test_export_locks_updates_even_after_review(self):
        form = self.review()
        with Session(self.engine) as session:
            cycle = session.get(BillingCycle, self.fx.cycle_id)
            export = ZenginExport(
                billing_cycle_id=cycle.id, contract_id=self.contracts[0],
                withdrawal_date=cycle.withdrawal_date, file_name="data.txt",
                content_hash="dummy", total_count=1, total_amount=500, created_by="担当",
            )
            session.add(export)
            session.flush()
            claim = session.exec(select(BillingClaim)).one()
            claim.status = BillingClaimStatus.exported
            claim.zengin_export_id = export.id
            session.commit()
        self.assertEqual(self.post("save", form).status_code, 409)
        self.assertNotIn("保存内容を確認", self.client.get(self.fx.page_url).text)

    def test_pending_prior_month_keeps_bank_and_scope(self):
        with Session(self.engine) as session:
            profile = session.get(FamilyBillingProfile, self.fx.profile_id)
            profile.debit_contracts = [dict(
                contract_id=self.contracts[0], start="2026-04", end="", customer_number=profile.customer_number,
            )]
            cycle = BillingCycle(
                year_month="2026-07", period_start=date(2026, 7, 1), period_end=date(2026, 7, 31),
                withdrawal_date=date(2026, 8, 27), status=BillingCycleStatus.confirmed,
            )
            session.add(cycle)
            session.flush()
            session.add(BillingClaim(
                billing_cycle_id=cycle.id, family_id=self.family, status=BillingClaimStatus.confirmed,
                payment_method=BillingPaymentMethod.direct_debit, total_amount=250,
            ))
            session.commit()
            previous = cycle.id
        result = self.post("review", self.data())
        self.assertEqual(result.status_code, 400)
        self.assertIn("未作成", result.text)
        earlier = self.client.get("/billing/accounts?cycle_id=" + str(previous))
        self.assertIn("250円", earlier.text)
        self.assertNotIn("500円", earlier.text)


class PaymentConflictResults(TestCase):
    def test_cash_conflict_blocks_creation_and_month_completion_but_accepts_genuine_result(self):
        flow = monthly.MonthlyDebits()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        session = flow.session
        profile = flow.profiles[2]
        claim = session.exec(select(BillingClaim).where(BillingClaim.family_id == profile.family_id)).one()
        claim.payment_method = BillingPaymentMethod.cash
        session.commit()
        with self.assertRaises(ZenginError):
            flow.create(flow.a)
        profile.payment_method = BillingPaymentMethod.cash
        session.commit()
        export_id = flow.create(flow.a)
        mark_zengin_export_submitted(session, export_id)
        profile.payment_method = BillingPaymentMethod.direct_debit
        session.commit()
        self.assertFalse(import_result_file(session, flow.result(export_id), export_id).errors)
        self.assertEqual(session.get(ZenginExport, export_id).status, ZenginExportStatus.result_imported)
        self.assertEqual(session.get(BillingCycle, flow.month).status, BillingCycleStatus.exported)
        self.assertEqual(claim.payment_method, BillingPaymentMethod.cash)
        self.assertTrue(flow.plan().blocked)
