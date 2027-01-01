import unittest
from datetime import date

from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import html
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from database import get_session
from models import (
    Child, HealthCheckRecord, ParentAccount, ParentAccountStatus,
    ParentChildLink, ParentHealthRecord,
)
from routers import child_health, shared_parent_health
from testing_helpers import authenticate_mock_staff
from time_utils import utc_now


class SharedParentHealthTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        app = FastAPI()
        app.include_router(child_health.router)
        app.include_router(shared_parent_health.router)

        def session_for_test():
            with Session(self.engine) as session:
                yield session

        app.dependency_overrides[get_session] = session_for_test
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        authenticate_mock_staff(self.client, can_manage_child_records=True)
        with Session(self.engine) as session:
            parent = ParentAccount(display_name="保護者非表示", email="private@example.invalid")
            session.add(parent)
            children = [
                Child(
                    last_name="青木", first_name=name, last_name_kana="アオキ", first_name_kana=kana,
                    birth_date=date(2022, 1, 1), enrollment_date=date(2023, 4, 1),
                )
                for name, kana in [("ひなた", "ヒナタ"), ("ひかり", "ヒカリ")]
            ]
            session.add_all(children)
            session.flush()
            self.parent_id = parent.id
            self.child_id, self.sibling_id = (child.id for child in children)
            for child in children:
                session.add(ParentChildLink(parent_account_id=parent.id, child_id=child.id))
            session.commit()
        self.summary = f"/children/{self.child_id}/health"
        self.url = self.summary + "/parent-records"

    def record(self, kind, *, child_id=None, cancelled=False, shared=True, record_type="check",
               record_date=date(2025, 4, 1), **kwargs):
        return ParentHealthRecord(
            parent_account_id=self.parent_id, child_id=child_id or self.child_id,
            kind=kind, active_key=None if cancelled else kind,
            record_type=record_type, record_date=record_date,
            shared=shared and not cancelled, cancelled_at=utc_now() if cancelled else None,
            **kwargs,
        )

    def test_direct_access_and_navigation_require_child_record_manager(self):
        missing = "/children/9999/health/parent-records"
        for page in (self.summary, self.summary + "/check-records"):
            self.assertIn(f'href="{self.url}"', self.client.get(page).text)
        self.assertEqual(self.client.get(missing).status_code, 404)
        authenticate_mock_staff(self.client, can_manage_child_records=False)
        for page in (self.summary, self.summary + "/check-records"):
            self.assertNotIn(self.url, self.client.get(page).text)
        for url in (self.url, missing):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_check_records_uses_private_local_assets_and_limited_shared_view(self):
        url = self.summary + "/check-records"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        page = html.fromstring(response.text)
        self.assertFalse(page.xpath('//script[starts-with(@src, "http")]'))
        self.assertTrue(page.xpath('//script[contains(@src, "/vendor/chart.umd.min.js")]'))
        self.assertEqual(page.xpath('//dialog[@id="shared-health"]/@data-child'), [str(self.child_id)])
        self.assertEqual(len(page.xpath('//*[@data-open-shared-health]')), 2)
        self.assertFalse(page.xpath('//*[@data-shared-health-child]'))
        shared = html.fromstring(self.client.get(self.url).text)
        self.assertEqual(shared.xpath('//*[@data-shared-health-child]/@data-shared-health-child'),
                         [str(self.child_id)])
        authenticate_mock_staff(self.client, can_manage_child_records=False)
        restricted = self.client.get(url).text
        for marker in ("data-open-shared-health", 'id="shared-health"', "health-shared-view.js"):
            self.assertNotIn(marker, restricted)

    def test_only_public_fields_reach_the_read_only_page(self):
        with Session(self.engine) as session:
            session.add_all([
                self.record("MR", record_type="vax", dose="第1期", details={"lot": "非公開ロット"}),
                self.record("水痘", record_type="vax", details={"memo": "自分用の記録"}),
                self.record("歯科<健診>", record_date=date(2025, 3, 30), is_custom=True,
                            dose="健診では表示しない", details={"result": "非公開判定", "height": "88.8"}),
                self.record("保護者のみ", shared=False),
                self.record("取消分", cancelled=True),
                self.record("きょうだい分", child_id=self.sibling_id),
            ])
            session.commit()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        page = html.fromstring(response.text)
        self.assertFalse(page.xpath('//script[starts-with(@src, "http")]'))
        self.assertFalse(page.xpath("//main//form"))
        self.assertIn("青木 ひなた", response.text)
        self.assertEqual(page.xpath("//main//h2/text()"), ["予防接種", "予防接種", "健診"])
        self.assertEqual(page.xpath("//main//time/@datetime"), ["2025-04-01", "2025-04-01", "2025-03-30"])
        self.assertEqual(page.xpath("//main//dd/text()"), ["水痘", "MR", "第1期", "歯科<健診>"])
        self.assertEqual(response.text.count("保護者申告"), 3)
        self.assertEqual(response.text.count("期・回"), 1)
        for private in ("保護者のみ", "取消分", "きょうだい分", "非公開ロット", "非公開判定", "88.8",
                        "自分用の記録", "健診では表示しない", "保護者非表示", "private@example.invalid"):
            self.assertNotIn(private, response.text)
        self.assertIsNone(response.context["records"][-1].dose)
        self.assertEqual(set(response.context["records"][0]._mapping), {"kind", "record_type", "record_date", "dose"})
        self.assertEqual(set(response.context["child"]._mapping), {"id", "last_name", "first_name"})
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.assertNotIn("歯科&lt;健診&gt;", self.client.get(self.summary + "/check-records").text)
        with Session(self.engine) as session:
            self.assertFalse(session.exec(select(HealthCheckRecord)).all())

    def test_revocation_account_status_and_exact_child_link_are_rechecked(self):
        with Session(self.engine) as session:
            record = self.record("3歳児健診")
            session.add(record)
            session.commit()
            self.assertIn("3歳児健診", self.client.get(self.url).text)
            record.shared = False
            session.commit()
            self.assertIn("共有された記録はありません", self.client.get(self.url).text)
            record.shared = True
            account = session.get(ParentAccount, self.parent_id)
            account.status = ParentAccountStatus.inactive
            session.commit()
            self.assertIn("共有された記録はありません", self.client.get(self.url).text)
            account.status = ParentAccountStatus.active
            link = session.exec(select(ParentChildLink).where(ParentChildLink.child_id == self.child_id)).one()
            session.delete(link)
            other = ParentAccount(display_name="別の保護者", email="other@example.invalid")
            session.add(other)
            session.flush()
            session.add(ParentChildLink(parent_account_id=other.id, child_id=self.child_id))
            session.commit()
            self.assertIn("共有された記録はありません", self.client.get(self.url).text)
