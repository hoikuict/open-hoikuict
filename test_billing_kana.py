"""Use only in-memory fixtures. Invalid kana cannot be confirmed or sent."""
from unittest import TestCase
from unittest.mock import patch

from sqlmodel import select

import billing_bank_service as bank
import test_billing_bank_setting as setting_tests
import test_billing_family_contracts as family_tests
import test_billing_monthly_debits as monthly
from models import ZenginExport
import zengin_service as zengin


class KanaGuardTests(TestCase):
    def fixture(self, suite):
        fx = suite()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        return fx

    def test_disallowed_kana_and_byte_limits(self):
        for bad, fixed in zip("ｦｧｨｩｪｫｬｭｮｯｰ｡､･", "ｵｱｲｳｴｵﾔﾕﾖﾂ-.,.", strict=True):
            with self.subTest(bad=bad):
                self.assertIn(f"「{fixed}」", bank.kana_issue(bad, 1, suggest=True))
                with self.assertRaises(zengin.ZenginError):
                    zengin.format_c(bad, 1)
                self.assertEqual(zengin.format_c(fixed, 1), fixed)
        self.assertEqual(zengin.format_c("ﾀﾞﾊﾟ" * 7 + "ｼﾖ", 30), "ﾀﾞﾊﾟ" * 7 + "ｼﾖ")
        for bad in ("ｱ" * 31, "ｶﾞ" * 16, "ア", "あ", "Ａ", "a", "ｱ\n", "ｱ\t", "ｼ－"):
            self.assertTrue(bank.kana_issue(bad, 30))
            with self.assertRaises(zengin.ZenginError):
                zengin.format_c(bad, 30)

    def test_facility_form_suggests_without_saving_or_issuing_review(self):
        fx = self.fixture(setting_tests.BankSettingFormTests)
        for field in ("collector_name_kana", "withdrawal_bank_name_kana", "withdrawal_branch_name_kana"):
            data = fx.form_data(**{field: "ｼｮｳ･ｱｯﾌﾟｰ"})
            page = fx.client.post(setting_tests.URL + "/review", data=data)
            self.assertEqual(page.status_code, 400)
            self.assertIn("ｼﾖｳ.ｱﾂﾌﾟ-", page.context["errors"][field])
            self.assertFalse(page.context["review"])
            self.assertEqual(page.context["values"][field], data[field])
            self.assertTrue(fx.reviewed(**{field: "ｼﾖｳ.ｱﾂﾌﾟ-"})["review_token"])

    def test_family_form_requires_correction_and_never_redirects_with_name(self):
        fx = self.fixture(family_tests.FamilyMandateTests)
        for field in ("account_holder_kana", "bank_name_kana", "branch_name_kana"):
            data = fx.data(**{field: "ｼｮｳ ﾗｯｷｰ"})
            page = fx.post("review", data)
            self.assertEqual(page.status_code, 400)
            self.assertFalse(page.context["family_form"]["review"])
            self.assertIn("ｼﾖｳ ﾗﾂｷ-", page.context["family_form"]["errors"][field])
            self.assertNotIn("location", page.headers)
        self.assertEqual(fx.review(account_holder_kana="ｼﾖｳ ﾗﾂｷ-")["account_holder_kana"], "ｼﾖｳ ﾗﾂｷ-")

    def test_old_invalid_profile_cannot_create_even_through_api(self):
        fx = self.fixture(monthly.MonthlyDebits)
        fx.profiles[0].account_holder_kana = "ｼｮｳ ﾗｯｷｰ"
        fx.session.commit()
        self.assertTrue(fx.plan().blocked)
        with self.assertRaises(zengin.ZenginError):
            fx.create(fx.a)
        self.assertEqual(list(fx.session.exec(select(ZenginExport))), [])

    def test_previously_submitted_bytes_still_match_real_results(self):
        fx = self.fixture(monthly.MonthlyDebits)
        s = fx.session
        # Seed a historical submission with the former character set, including both record types.
        with patch.object(bank, "ZENGIN_C_ALLOWED_RE", bank.RECEIPT_C_RE), \
                patch.object(zengin, "ZENGIN_C_ALLOWED_RE", bank.RECEIPT_C_RE):
            fx.profiles[0].account_holder_kana = "ｼｮｳ ﾗｯｷｰ"
            fx.settings[0].collector_name_kana = "ﾌｸｲｼｮｳｼﾞ"
            bank.verify_setting(fx.settings[0], "担当者")
            s.commit()
            eid = fx.create(fx.a)
            zengin.mark_zengin_export_submitted(s, eid)
            result = fx.result(eid, fail=True)
        with self.assertRaises(zengin.ZenginError):
            zengin.build_zengin_file(s, eid)
        self.assertTrue(zengin.import_result_file(s, result[:96] + b"8811881" + result[103:], eid).errors)
        self.assertFalse(zengin.import_result_file(s, result, eid).errors)
