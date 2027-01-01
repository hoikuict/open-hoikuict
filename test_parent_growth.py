"""The parent growth page exposes committed nursery measurements only."""
import json
import os
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from lxml import html
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

import growth_reference
import test_parent_portal
from models import (
    Child, ChildSex, HealthCheckRecord, HealthCheckType, ParentAccount,
    ParentAccountStatus, ParentChildLink, ParentHealthRecord, ParentTestRegistration,
)
from routers import child_health, parent_growth


MENU = "/parent-portal/growth"
TODAY = date(2025, 3, 10)
IMPORTED = "Excelから移行。測定日は生年月日と月齢から毎月15日として推定（実測日不明）。原本の月齢：生後44か月。"


class ParentGrowthTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"HOIKUICT_COOKIE_SECURE": "0"}))
        self.enterContext(patch.object(parent_growth, "local_today", return_value=TODAY))
        # Use the same in-memory SQLite database, staff identity and mock parent
        # login as the portal tests. Never start the main application.
        self.portal = f = test_parent_portal.ParentPortalTests()
        f.setUp()
        self.addCleanup(f.tearDown)
        f.app.include_router(parent_growth.router)
        f.app.include_router(child_health.router)
        self.client, self.engine = f.client, f.engine
        self.parent = f.parent_account_id
        self.child, self.sibling = f.child_id, f.second_child_id
        self.url = f"/parent-portal/children/{self.child}/growth"
        self.second = f"/parent-portal/children/{self.sibling}/growth"
        f._login_parent(self.parent)
        self.link(self.child)
        with Session(self.engine) as session:
            session.get(Child, self.child).sex = ChildSex.female
            session.commit()

    def link(self, child_id):
        with Session(self.engine) as session:
            session.add(ParentChildLink(parent_account_id=self.parent, child_id=child_id))
            session.commit()

    def get(self, url, status=200):
        response = self.client.get(url, follow_redirects=False)
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        return response

    def payload(self, response=None):
        page = html.fromstring((response or self.get(self.url)).text)
        scripts = page.xpath('//script[@type="application/json" and @id="parent-growth-data"]/text()')
        self.assertEqual(len(scripts), 1)
        return json.loads(scripts[0])

    def test_menu_requires_explicit_links_and_switches_between_children(self):
        def labels():
            page = html.fromstring(self.client.get("/parent-portal/").text)
            return page.xpath("//nav//details//a/text()")

        names = labels()
        i = names.index("成長記録")
        self.assertEqual(names[i-1:i+2], ["緊急時の連絡先", "成長記録", "健診・予防接種"])
        self.assertEqual(self.get(MENU, 303).headers["location"], self.url)
        self.get(self.second, 404)  # Same family, not explicitly linked.
        self.link(self.sibling)
        chooser = self.get(MENU)
        links = html.fromstring(chooser.text).xpath('//main//a/@href')
        self.assertIn(self.url, links)
        self.assertIn(self.second, links)
        self.assertNotIn("parent-growth-data", chooser.text)
        self.assertIn("お子さまを変更", self.get(self.second).text)
        self.portal._login_parent(self.portal.single_parent_account_id)
        self.assertNotIn("成長記録", labels())
        self.assertNotIn(self.url, self.get(MENU).text)
        self.get(self.url, 404)

    def test_unlinked_inactive_reset_and_signed_out_accounts_cannot_read(self):
        def login_required():
            for url in (MENU, self.url):
                self.assertEqual(self.get(url, 303).headers["location"], "/parent-portal/login")

        self.get(self.url)
        with Session(self.engine) as session:
            link = session.exec(select(ParentChildLink).where(
                ParentChildLink.parent_account_id == self.parent,
                ParentChildLink.child_id == self.child,
            )).one()
            session.delete(link)
            session.commit()
        self.get(self.url, 404)
        self.link(self.child)
        with Session(self.engine) as session:
            session.add(ParentTestRegistration(
                parent_account_id=self.parent, child_id=self.child,
                family_id=self.portal.main_family_id, guardian_order=1,
                identity_stamp="fixture", reset_count=1,
            ))
            session.commit()
        login_required()
        with Session(self.engine) as session:
            session.delete(session.get(ParentTestRegistration, self.parent))
            session.get(ParentAccount, self.parent).status = ParentAccountStatus.inactive
            session.commit()
        login_required()
        self.client.cookies.clear()
        login_required()

    def test_read_only_and_only_selected_childs_eligible_fields_reach_browser(self):
        self.link(self.sibling)
        with Session(self.engine) as session:
            def record(day, kind=HealthCheckType.periodic, child=None, **values):
                session.add(HealthCheckRecord(
                    child_id=child or self.child, check_type=kind, checked_at=day, **values,
                ))

            record(TODAY, HealthCheckType.entrance, height_cm=97.3, overall_result="SECRET_FINDING",
                   observer_name="SECRET_OBSERVER", doctor_name="SECRET_DOCTOR",
                   general_condition="SECRET_CONDITION", followup_notes="SECRET_FOLLOWUP",
                   requires_followup=True, created_by="SECRET_CREATOR", updated_by="SECRET_EDITOR")
            record(TODAY, weight_kg=14.2)
            record(TODAY, child=self.sibling, height_cm=123.4)
            record(TODAY, HealthCheckType.daily, height_cm=106.1)
            record(TODAY, HealthCheckType.post_illness, weight_kg=19.9)
            record(TODAY - timedelta(days=1), overall_result="SECRET_EMPTY")
            record(TODAY + timedelta(days=1), height_cm=101.8)
            for shared in (True, False):
                key = f"SECRET_PARENT_{shared}"
                session.add(ParentHealthRecord(
                    child_id=self.child, parent_account_id=self.parent, record_type="check",
                    record_date=TODAY, kind=key, active_key=key, shared=shared,
                    details={"height": "121.7", "memo": "SECRET_NOTE"},
                ))
            session.commit()
        response = self.get(self.url)
        data = self.payload(response)
        self.assertNotIn("SECRET_", response.text)
        self.assertNotIn("123.4", response.text)
        self.assertNotIn("121.7", response.text)
        self.assertNotIn("2021-05-05", response.text)
        self.assertNotIn("試用版", response.text)
        self.assertNotIn("職員が保存", response.text)
        records = data["records"]
        self.assertEqual([(r["date"], r["type"], r["height"], r["weight"]) for r in records],
                         [(TODAY.isoformat(), "入所時", 97.3, None), (TODAY.isoformat(), "定期健診", None, 14.2)])
        for item in records:
            self.assertEqual(set(item), {"date", "height", "weight", "estimated", "type", "bounds"})
        self.assertEqual(self.payload(self.get(self.second))["records"][0]["height"], 123.4)
        page = html.fromstring(response.text)
        self.assertFalse(page.xpath('//main//form | //script[starts-with(@src,"http")]'))
        self.assertTrue(page.xpath('//script[starts-with(@src,"/static/js/parent-growth.js?v=")]'))
        self.assertTrue(page.xpath('//link[starts-with(@href,"/static/css/parent-growth.css?v=")]'))
        for url in (MENU, self.url):
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                self.assertEqual(self.client.request(method, url, follow_redirects=False).status_code, 405)

    def test_estimated_dates_are_not_inferred_from_day_alone(self):
        with Session(self.engine) as session:
            for day, finding in [(date(2023, 4, 15), "SECRET_ESTIMATE"),
                                 (date(2025, 1, 15), IMPORTED), (date(2025, 2, 15), "推定")]:
                session.add(HealthCheckRecord(
                    child_id=self.child, checked_at=day, check_type=HealthCheckType.periodic,
                    overall_result=finding, height_cm=94.5,
                ))
            session.commit()
        response = self.get(self.url)
        records = self.payload(response)["records"]
        self.assertEqual([r["estimated"] for r in records], [False, True, False])
        self.assertNotIn("Excel", response.text)
        self.assertNotIn("SECRET_ESTIMATE", response.text)
        self.assertIn("2025年1月（推定）", response.text)
        self.assertNotIn("2025年1月15日", response.text)
        self.assertIn("2025年2月15日", response.text)

    def test_staff_save_and_correction_visible_only_after_success(self):
        staff_url = f"/children/{self.child}/health/check-records"
        form = dict(check_type="periodic", checked_at=TODAY.isoformat(), height_cm="97.3", weight_kg="14.2")
        self.assertIn("身体測定の記録はまだありません", self.get(self.url).text)
        self.assertEqual(self.client.post(staff_url, data=form, follow_redirects=False).status_code, 303)
        original = self.payload()["records"]
        self.assertEqual([(r["height"], r["weight"]) for r in original], [(97.3, 14.2)])
        with Session(self.engine) as session:
            saved = session.exec(select(HealthCheckRecord)).one()
            form.update(record_id=saved.id, revision=saved.updated_at.isoformat(), height_cm="97.8")
        self.assertEqual(self.client.post(staff_url, data=form).status_code, 400)
        self.assertEqual(self.payload()["records"], original)
        form.update(correction_reason="SECRET_REASON")
        self.assertEqual(self.client.post(staff_url, data=form, follow_redirects=False).status_code, 303)
        response = self.get(self.url)
        self.assertNotIn("SECRET_REASON", response.text)
        self.assertNotIn("97.3", response.text)
        corrected = self.payload(response)["records"]
        self.assertEqual([(r["height"], r["weight"]) for r in corrected], [(97.8, 14.2)])
        self.assertEqual(self.client.post(staff_url, data={**form, "height_cm": "99.9"}).status_code, 409)
        self.assertEqual(self.payload()["records"], corrected)

    def test_loading_error_never_shows_other_data_and_allows_a_fresh_read(self):
        error = OperationalError("SECRET_SQL", {}, RuntimeError("SECRET_DATABASE_ERROR"))
        with patch.object(parent_growth, "_growth", side_effect=error):
            response = self.get(self.url, 503)
        self.assertNotIn("SECRET_", response.text)
        self.assertNotIn("parent-growth-data", response.text)
        self.assertIn(self.url, html.fromstring(response.text).xpath('//main//a/@href'))
        self.assertIn("身体測定の記録はまだありません", self.get(self.url).text)

    def test_staff_reference_by_default_and_measurements_survive_reference_failure(self):
        dates = [date(2023, 4, 5), date(2023, 6, 5), TODAY]
        with Session(self.engine) as session:
            for day in dates:
                session.add(HealthCheckRecord(
                    child_id=self.child, check_type=HealthCheckType.periodic, checked_at=day, weight_kg=14.2,
                ))
            session.commit()
        response = self.get(self.url)
        self.assertTrue(html.fromstring(response.text).xpath('//input[@id="band" and @checked]'))
        growth = self.payload(response)
        expected = growth_reference.build_growth_reference(dates, birth_date=date(2021, 5, 5), sex="female")
        self.assertEqual(growth["reference"]["status"], "available")
        self.assertEqual(len(growth["reference"]["curves"]["height"]), 2)
        self.assertEqual([r["bounds"] for r in growth["records"]], [
            {"height": m["height_cm"], "weight": m["weight_kg"]} for m in expected["measurements"]
        ])
        with patch.object(growth_reference, "load_reference", return_value=None):
            unavailable = self.payload()
        self.assertEqual(unavailable["reference"]["status"], "unavailable")
        self.assertEqual([r["weight"] for r in unavailable["records"]], [14.2] * 3)
        with Session(self.engine) as session:
            session.get(Child, self.child).sex = ChildSex.not_set
            session.commit()
        missing = self.payload()
        self.assertEqual(missing["reference"]["status"], "missing_sex")
        self.assertEqual([r["weight"] for r in missing["records"]], [14.2] * 3)
