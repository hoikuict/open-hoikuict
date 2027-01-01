"""The parent portal and staff projection share only explicitly disclosed fields."""
import os
import unittest
from unittest.mock import patch

from fastapi import Depends
from lxml import html
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

import parent_health_record_service as service
import test_parent_portal
from csrf import CsrfTokenMiddleware, verify_csrf
from models import (
    HealthCheckRecord, ParentAccount, ParentAccountStatus, ParentChildLink, ParentHealthRecord,
    ParentHealthRecordEvent,
)
from routers import parent_health_records as portal, shared_parent_health


def fields(response):
    return {el.name: el.value or "" for el in html.fromstring(response.text).xpath('//main//input[@type="hidden"]')}


class ParentHealthTests(unittest.TestCase):
    def setUp(self):
        self.fixture = f = test_parent_portal.ParentPortalTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        self.client = f.client
        self.engine = f.engine
        self.parent, self.other = f.parent_account_id, f.single_parent_account_id
        self.child, self.sibling = f.child_id, f.second_child_id
        f.app.add_middleware(CsrfTokenMiddleware)
        f.app.include_router(portal.router, dependencies=[Depends(verify_csrf)])
        f.app.include_router(shared_parent_health.router)
        self.enterContext(patch.dict(os.environ, {"HOIKUICT_CSRF_ENFORCE": "1", "HOIKUICT_COOKIE_SECURE": "0"}))
        self.base = portal.BASE.format(child_id=self.child)
        self.second = portal.BASE.format(child_id=self.sibling)
        self.staff = f"/children/{self.child}/health/parent-records"
        self.check = self.base + "/new/check"
        self.vax = self.base + "/new/vax"
        f._login_parent(self.parent)
        self.link(self.parent, self.child)

    def link(self, parent, child):
        with Session(self.engine) as session:
            session.add(ParentChildLink(parent_account_id=parent, child_id=child))
            session.commit()

    def preview(self, url, **values):
        form = self.client.get(url)
        self.assertEqual(form.status_code, 200)
        return self.client.post(url, data={**fields(form), "action": "review", **values})

    def prepare(self, url, **values):
        review = self.preview(url, **values)
        self.assertEqual(review.status_code, 200, review.context.get("errors"))
        self.assertEqual(review.context["step"], "review")
        return {**fields(review), "action": "save"}

    def save(self, url, **values):
        saved = self.client.post(url, data=self.prepare(url, **values))
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.context["step"], "detail")
        return saved

    def test_menu_order_zero_one_and_siblings(self):
        def labels():
            home = html.fromstring(self.client.get("/parent-portal/").text)
            return home.xpath("//nav//details//a/text()")

        ordered = ["日次連絡履歴", "お知らせ", "アンケート", "緊急時の連絡先", "成長記録", "健診・予防接種",
                   "基本医療情報", "子ども情報変更申請", "登録情報", "通知設定", "パスワード変更"]
        self.assertEqual(labels(), ordered)
        self.assertEqual(self.client.get(portal.MENU, follow_redirects=False).headers["location"], self.base)
        self.assertEqual(self.client.get(self.second).status_code, 404)
        self.link(self.parent, self.sibling)
        chooser = self.client.get(portal.MENU)
        self.assertEqual(chooser.context["step"], "choose")
        self.assertIn(self.base, chooser.text)
        self.assertIn(self.second, chooser.text)
        self.fixture._login_parent(self.other)
        self.assertEqual(labels(), ordered[:4] + ordered[8:])
        self.assertNotIn(self.base, self.client.get(portal.MENU).text)
        self.client.cookies.clear()
        login = self.client.get(self.base, follow_redirects=False)
        self.assertEqual(login.status_code, 303)
        self.assertEqual(login.headers["location"], "/parent-portal/login")

    def test_review_is_read_only_and_save_bound_to_values_and_csrf(self):
        data = self.prepare(self.check, kind="other", other="目の検診", date="2025-01-10",
                            memo="1行目\r\n<メモ>", height="９０．５", weight="１２．０５", unit="kg")
        with Session(self.engine) as s:
            self.assertEqual(s.exec(select(ParentHealthRecord)).all(), [])
        self.assertEqual(self.client.post(self.check, data={**data, "csrf_token": ""}).status_code, 403)
        for changed in ({"share": "yes"}, {"memo": "別の内容"}, {"confirmation": ""}, {"date": "2025-01-11"}):
            self.assertEqual(self.client.post(self.check, data={**data, **changed}).status_code, 409)
        back = self.client.post(self.check, data={**data, "action": "edit"})
        self.assertEqual(back.context["r"]["height"], "90.5")
        self.assertEqual(back.context["r"]["memo"], "1行目\n<メモ>")
        self.assertNotIn("園に伝えたいこと", back.text)
        with patch.object(portal, "time", return_value=9999999999):
            self.assertEqual(self.client.post(self.check, data=data).status_code, 409)
        saved = self.client.post(self.check, data=data)
        self.assertIn("自分用に保存しました", saved.text)
        self.assertIn("12.05 kg", saved.text)
        self.assertIn("&lt;メモ&gt;", saved.text)
        self.assertNotIn("目の検診", self.client.get(self.staff).text)
        for path in [self.base, self.check, saved.url.path, saved.url.path + "/edit", saved.url.path + "/cancel"]:
            response = self.client.get(path)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            self.assertFalse(html.fromstring(response.text).xpath('//script[starts-with(@src,"http")]'))
            self.assertNotIn("試用版", response.text)

    def test_validation_preserves_fields_and_rejects_invalid_dates_and_units(self):
        valid = {"kind": "歯科健診", "date": "2025-05-01", "memo": "入力を保持"}
        for key, value, error in [
            ("date", "", "date"), ("date", "2025-02-30", "date"), ("date", "2021-05-04", "date"),
            ("date", "2100-01-01", "date"), ("kind", "other", "other"), ("kind", "BCG", "kind"),
            ("weight", "0", "weight"), ("weight", "12.5555", "weight"), ("height", "94.32", "height"),
            ("head", "-4", "head"), ("result", "未指定の区分", "result"), ("unit", "mg", "weight"),
            ("follow", "長" * 301, "follow"),
        ]:
            with self.subTest(key=key, value=value):
                response = self.preview(self.check, **{**valid, key: value})
                self.assertEqual(response.status_code, 422)
                self.assertIn(error, response.context["errors"])
                self.assertIn("入力を保持", response.text)
                self.assertIn('aria-invalid="true"', response.text)
        self.assertEqual(self.preview(self.check, **valid, weight="9200.1", unit="g").status_code, 422)
        self.assertEqual(self.preview(self.vax, kind="BCG", date=valid["date"], dose="a"*31).status_code, 422)
        self.assertEqual(self.client.get(self.base + "/new/unexpected").status_code, 404)
        self.assertEqual(self.client.get(f"{self.base}/{2**63}").status_code, 404)

    def test_history_failure_rolls_back_record_and_allows_retry(self):
        data = self.prepare(self.vax, kind="水痘（水ぼうそう）", date="2025-01-10", lot="試験用", share="yes")
        error = OperationalError("insert", {}, RuntimeError("test"))
        with patch.object(service, "_log_change", side_effect=error):
            failed = self.client.post(self.vax, data=data)
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.context["step"], "edit")
        self.assertEqual(failed.context["r"]["lot"], "試験用")
        self.assertTrue(failed.context["r"]["share"])
        self.assertEqual(self.client.get(self.base).context["records"], [])
        self.assertNotIn("水痘", self.client.get(self.staff).text)
        review = self.client.post(self.vax, data={**data, **fields(failed), "action": "review"})
        saved = self.client.post(self.vax, data={**fields(review), "action": "save"})
        self.assertEqual(saved.context["step"], "detail")
        cancel_url = saved.url.path + "/cancel"
        cancel = {**fields(self.client.get(cancel_url)), "action": "cancel"}
        with patch.object(service, "_log_change", side_effect=error):
            failed = self.client.post(cancel_url, data=cancel)
        self.assertEqual(failed.status_code, 503)
        self.assertIn("水痘", self.client.get(self.staff).text)
        self.assertIn("共有を終了しました", self.client.post(cancel_url, data=cancel).text)
        with Session(self.engine) as s:
            self.assertEqual(len(s.exec(select(ParentHealthRecord)).all()), 1)
            events = s.exec(select(ParentHealthRecordEvent).order_by(ParentHealthRecordEvent.revision)).all()
            self.assertEqual([e.operation for e in events], ["create", "cancel"])

    def test_same_day_filter_duplicate_and_reentry_after_cancel(self):
        vax = dict(kind="BCG", date="2025-04-07", place="内科", memo="メモ", lot="SAMPLE", share="yes")
        prepared = self.prepare(self.vax, **vax)
        first = self.client.post(self.vax, data=prepared)
        self.assertEqual(self.client.post(self.vax, data=prepared).status_code, 422)
        self.assertEqual(self.preview(self.vax, kind="other", other="ＢＣＧ", date=vax["date"]).status_code, 422)
        url = first.url.path
        link = html.fromstring(first.text).xpath('//main//a[contains(@href, "same_day=")]/@href')[0]
        new = self.client.get(link).context["r"]
        self.assertEqual(new["date"], vax["date"])
        self.assertFalse(any(new[key] for key in ["kind", "dose", "lot", "place", "share", "memo"]))
        self.save(self.vax, kind="B型肝炎", date=vax["date"])
        check = self.save(self.check, kind="歯科健診", date="2025-06-11")
        self.assertEqual(self.client.get(self.vax + "?same_day=" + str(check.context["r"]["id"])).status_code, 404)
        self.assertEqual([r["kind"] for r in self.client.get(self.base).context["records"]],
                         ["歯科健診", "B型肝炎", "BCG"])
        self.assertEqual(len(self.client.get(self.base + "?filter=vax").context["records"]), 2)
        self.assertEqual(len(self.client.get(self.base + "?filter=check").context["records"]), 1)
        cancel = self.client.get(url + "/cancel")
        self.assertIn("BCG", self.client.get(self.staff).text)
        self.assertEqual(self.client.post(url + "/cancel", data=prepared).status_code, 409)
        cancelled = self.client.post(url + "/cancel", data={**fields(cancel), "action": "cancel"})
        self.assertIn("共有を終了しました", cancelled.text)
        self.assertNotIn("BCG", self.client.get(self.staff).text)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(self.vax, data=prepared).status_code, 409)
        self.save(self.vax, **vax)
        with Session(self.engine) as s:
            records = s.exec(select(ParentHealthRecord)).all()
            self.assertEqual(len(records), 4)
            self.assertIsNotNone(records[0].cancelled_at)
            self.assertFalse(records[0].shared)

    def test_shared_fields_audit_and_concurrent_edits(self):
        data = dict(kind="1歳児健診", date="2022-06-07", weight="9200", unit="g",
                    result="要観察", follow="再診予定", memo="個人メモ", place="見本医院")
        record = self.save(self.check, **data)
        url = record.url.path
        edit = url + "/edit"
        stale = self.prepare(edit, **data)
        cancel = fields(self.client.get(url + "/cancel"))
        self.save(edit, **data, share="yes", dose="表示禁止", message="欄なし")
        self.assertEqual(self.client.post(edit, data=stale).status_code, 409)
        self.assertEqual(self.client.post(url + "/cancel", data={**cancel, "action":"cancel"}).status_code, 409)
        shared = self.client.get(self.staff).text
        self.assertIn("1歳児健診", shared)
        for private in ["9200", "要観察", "再診予定", "個人メモ", "見本医院", "表示禁止", "欄なし"]:
            self.assertNotIn(private, shared)
        self.save(edit, **{**data, "memo": "修正済み"}, share="yes")
        result = self.save(edit, **data)
        self.assertIn("共有を解除", result.text)
        self.assertNotIn("1歳児健診", self.client.get(self.staff).text)
        self.assertIn("個人メモ", self.client.get(url).text)
        with Session(self.engine) as s:
            self.assertEqual(s.exec(select(HealthCheckRecord)).all(), [])
            self.assertEqual(len(s.exec(select(ParentHealthRecord)).all()), 1)
            events = s.exec(select(ParentHealthRecordEvent).order_by(ParentHealthRecordEvent.id)).all()
            self.assertEqual([(e.operation, e.revision, e.shared) for e in events],
                             [("create", 1, False), ("share", 2, True), ("update", 3, True), ("unshare", 4, False)])

    def test_only_owner_with_current_explicit_link_can_read_and_write(self):
        self.link(self.other, self.child)
        self.link(self.parent, self.sibling)
        entry = dict(kind="五種混合", date="2022-01-11", dose="追加", memo="所有者だけのメモ")
        prepared = self.prepare(self.vax, **entry)
        self.assertEqual(self.client.post(self.second + "/new/vax", data=prepared).status_code, 409)
        saved = self.client.post(self.vax, data=prepared)
        url = saved.url.path
        record_id = saved.context["r"]["id"]
        correction = self.prepare(url + "/edit", **entry, share="yes")
        cancellation = {**fields(self.client.get(url + "/cancel")), "action":"cancel"}
        self.assertEqual(self.client.get(f"{self.second}/{record_id}").status_code, 404)
        self.assertEqual(self.client.get(f"{self.second}/new/vax?same_day={record_id}").status_code, 404)
        self.fixture._login_parent(self.other)
        self.assertEqual(self.client.get(self.base).context["records"], [])
        for path in (url, url+"/edit", url+"/cancel", self.vax+f"?same_day={record_id}"):
            self.assertEqual(self.client.get(path).status_code, 404)
        token = fields(self.client.get(self.vax))["csrf_token"]
        self.assertEqual(self.client.post(url+"/edit", data={**correction,"csrf_token":token}).status_code, 404)
        self.assertEqual(self.client.post(url+"/cancel", data={**cancellation,"csrf_token":token}).status_code, 404)
        self.save(self.vax, kind=entry["kind"], date=entry["date"])
        self.fixture._login_parent(self.parent)
        before_unlink = self.prepare(url + "/edit", **entry, share="yes")
        with Session(self.engine) as s:
            link = s.exec(select(ParentChildLink).where(
                ParentChildLink.parent_account_id == self.parent, ParentChildLink.child_id == self.child
            )).one()
            s.delete(link)
            s.commit()
        self.assertEqual(self.client.post(url+"/edit", data=before_unlink).status_code, 404)
        self.link(self.parent, self.child)
        self.assertEqual(self.client.post(url+"/edit", data=before_unlink).status_code, 409)
        with Session(self.engine) as s:
            person = s.get(ParentAccount, self.parent)
            person.status = ParentAccountStatus.inactive
            s.commit()
        self.assertEqual(self.client.get(self.base, follow_redirects=False).status_code, 303)
