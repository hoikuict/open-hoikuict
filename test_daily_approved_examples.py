"""SD-175. Exercise the daily form against fictional plans and a disposable corpus."""
from contextlib import closing
import os
import sqlite3
import unittest
from unittest.mock import patch

from sqlmodel import Session, select

import test_daily_plan_reapproval as approval
from plan_docs.auth_adapter import StaffUser, resolve_plan_docs_staff_user
from plan_docs.contracts import Role
from plan_docs.db_models import PlanDailyReflectionRow, PlanDocumentHeadRow
from time_utils import utc_now


class ApprovedDailyExampleTests(unittest.TestCase):
    def setUp(self):
        # An author, a reviewer and a saved 2026-08-10 plan, initially a draft.
        self.flow = approval.DailyPlanReapprovalTests()
        self.flow.setUp()
        self.addCleanup(self.flow.tearDown)
        self.client = self.flow.client

    def search(self, **params):
        response = self.client.get("/plans/daily-plans/new", params={
            "target_date": "2027-09-03", "classroom_ref": "うさぎ組",
            "age_class": "", "month": "", **params,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def garden(self, **params):
        return [item for item in self.search(**params).context["examples"]
                if item.id.startswith("garden:")]

    def assert_unavailable(self, example_id):
        # An old copy link must not load a different revision, even after reapproval.
        values = self.search(example_id=example_id).context["form_values"]
        for key in ("example_id", "example_source_ref", "daily_aims", "daily_content"):
            self.assertFalse(values[key], key)
        self.assertFalse(values["timeline_rows"][0]["child_state"])

    def save_copy(self, example_id, source_ref):
        response = self.client.post("/plans/daily-plans", data={
            "target_date": "2027-09-03", "classroom_ref": "うさぎ組", "age_class": "3歳児",
            "owner_name": "コピー先の職員", "example_id": example_id,
            "example_source_ref": source_ref, "daily_content": "新しい活動",
            "timeline_row_key": "row_1", "timeline_time": "11:00", "timeline_children": "編集した様子",
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 303, response.text)
        detail = self.client.get(response.headers["location"])
        self.assertEqual(detail.status_code, 200, detail.text)
        document = detail.context["document"]
        self.assertNotEqual(document.id, self.flow.document_id)
        self.assertEqual(document.owner_name, "コピー先の職員")
        cell = document.schedule.rows[0].cells["children"]
        self.assertEqual(cell.body, "編集した様子")
        return cell.source_refs

    def test_only_current_approval_is_available_to_author_and_colleagues(self):
        flow = self.flow
        self.assertEqual(self.garden(), [])
        flow.transition(flow.author, "in_review", 1)
        self.assertEqual(self.garden(), [])
        flow.transition(flow.chief, "approved", 2)
        old, = self.garden()
        self.client.cookies.update(flow.author)
        self.assertEqual(self.garden(), [old])

        flow.reopen(3)
        self.assertEqual(self.garden(), [])
        self.assert_unavailable(old.id)
        edited = flow.post(flow.author, "", lock_version=4, body_daily_content="室内で色水遊び")
        self.assertEqual(edited.status_code, 303, edited.text)
        flow.transition(flow.author, "in_review", 5)
        self.assertEqual(self.garden(), [])
        flow.transition(flow.chief, "rejected", 6, "見直してください")
        self.assertEqual(self.garden(), [])
        flow.transition(flow.author, "in_review", 7)
        flow.transition(flow.chief, "approved", 8)
        latest, = self.garden()
        self.assertNotEqual(latest.id, old.id)
        self.assertEqual(latest.content, "室内で色水遊び")
        self.assert_unavailable(old.id)
        refs = self.save_copy(old.id, old.source_ref)
        self.assertNotIn(old.source_ref, refs)
        self.assertNotIn(latest.source_ref, refs)
        flow.transition(flow.chief, "archived", 9)
        self.assertEqual(self.garden(), [])
        self.assert_unavailable(latest.id)

    def test_lookup_and_copy_apply_the_same_nursery_and_classroom_rules(self):
        self.flow.approve_first()
        example, = self.garden()
        nursery = self.flow.state()["nursery_ref"]
        for scope, rooms in [(nursery, ("うさぎ組",)), ("別の園", ("ひよこ組", "うさぎ組"))]:
            with self.subTest(nursery=scope, rooms=rooms):
                user = StaffUser(role=Role.CAN_EDIT, actor_ref=f"staff:{self.flow.author_id}",
                                 nursery_ref=scope, classroom_refs=rooms, name="閲覧範囲の見本")
                with patch.dict(self.flow.app.dependency_overrides, {resolve_plan_docs_staff_user: lambda: user}):
                    self.assertEqual(self.garden(), [])
                    self.assert_unavailable(example.id)
                    self.assertNotIn("園庭で水遊びをする", self.search(example_id=example.id).text)

    def test_canceled_and_deleted_heads_hide_even_an_approved_document(self):
        self.flow.approve_first()
        example, = self.garden()
        for key, deleted in [("canceled:sample", None), ("main", utc_now())]:
            with self.subTest(key=key), Session(self.flow.engine) as db:
                head = db.exec(select(PlanDocumentHeadRow).where(
                    PlanDocumentHeadRow.document_id == self.flow.document_id)).one()
                head.plan_scope_key, head.deleted_at = key, deleted
                db.commit()
                self.assertEqual(self.garden(), [])
                self.assert_unavailable(example.id)

    def test_shared_search_shows_target_dates_and_filters_plan_text(self):
        self.flow.approve_first()
        page = self.search(age_class="3歳児", month=8)
        self.assertIn("no-store", page.headers["cache-control"])
        plan, corpus = page.context["examples"]
        self.assertEqual((plan.target_date, plan.classroom_ref), ("2026-08-10", "ひよこ組"))
        self.assertEqual((corpus.target_date, corpus.id), ("2025-08-10", "daily-001"))
        self.assertIn("2026/08/10", page.text)
        self.assertIn("2025/08/10", page.text)
        self.assertNotIn("園の日案・承認済み", page.text)
        self.assertNotIn("匿名化文例", page.text)
        self.assertEqual(self.garden(month=9), [])
        self.assertEqual(self.garden(age_class="2歳児"), [])
        self.assertEqual(self.garden(q="粘土"), [])
        for term in ("園庭", "10:45", "水に触れ", "声をかける", "滑りやすい"):
            with self.subTest(term=term):
                self.assertEqual(self.garden(q=term), [plan])

    def test_combined_limit_applies_after_target_date_ordering(self):
        self.flow.approve_first()
        with closing(sqlite3.connect(self.flow.corpus_path)) as db:
            db.row_factory = sqlite3.Row
            base = dict(db.execute("select * from daily_plan_examples where id='daily-001'").fetchone())
            # Put the newest corpus entry last by quality, beyond the old limit.
            for day in range(1, 32):
                if day == 10:
                    continue
                record = dict(base, id=f"copy-{day}", target_date=f"2025-08-{day:02d}",
                              quality_score=1 - day / 100, content_hash=f"hash-{day}", source_ref=f"ref-{day}")
                db.execute(f"insert into daily_plan_examples ({','.join(record)}) "
                           f"values ({','.join('?' for _ in record)})", tuple(record.values()))
            db.commit()
        dates = [item.target_date for item in self.search().context["examples"]]
        self.assertEqual(dates, ["2026-08-10"] + [f"2025-08-{day:02d}" for day in range(31, 2, -1)])

    def test_copy_is_independent_and_uses_verified_source_without_a_corpus(self):
        self.flow.approve_first()
        before = self.flow.state()
        missing = self.flow.corpus_path.with_name("missing.sqlite")
        with patch.dict(os.environ, {"HOIKU_DAILY_PLAN_EXAMPLES_DB_PATH": str(missing)}):
            example, = self.search().context["examples"]
            values = self.search(example_id=example.id).context["form_values"]
            self.assertEqual(values["target_date"], "2027-09-03")
            self.assertEqual(values["classroom_ref"], "うさぎ組")
            self.assertEqual(values["daily_aims"], "水の冷たさや感触を味わう")
            self.assertEqual(values["daily_content"], "園庭で水遊びをする")
            row, = values["timeline_rows"]
            self.assertEqual(row["time_label"], "10:00〜10:45")
            self.assertEqual(row["child_state"], "水に触れ、遊び方を試している")
            self.assertEqual(row["support"], "遊び方を見守り、必要に応じて声をかける")
            self.assertEqual(row["considerations"], "滑りやすい場所を確認し安全を見守る")
            refs = self.save_copy(example.id, "未検証の値")
            self.assertTrue(example.source_ref)
            self.assertIn(example.source_ref, refs)
            self.assertNotIn("未検証の値", refs)
            self.assertEqual(self.flow.state(), before)
            self.assertEqual(self.garden(), [example])
            self.assertFalse(missing.exists())

    def test_reflection_and_execution_changes_are_never_candidates(self):
        self.flow.approve_first()
        with Session(self.flow.engine) as db:
            db.add(PlanDailyReflectionRow(document_id=self.flow.document_id, body="振り返りの見本",
                                          updated_by="見本職員"))
            db.commit()
        response = self.flow.post(
            self.flow.chief, "/execution-changes", reason_code="weather", reason_note="雨天のため",
            impact_level="significant", changed_at="2026-08-10T09:30", after_heading="遊戯室に変更",
            after_time_label="10:00〜10:45", after_details="当日の変更内容",
        )
        self.assertEqual(response.status_code, 303, response.text)
        example, = self.garden()
        page = self.search(example_id=example.id)
        self.assertIn("園庭で水遊びをする", page.text)
        for text in ("振り返りの見本", "遊戯室に変更", "当日の変更内容"):
            self.assertNotIn(text, page.text)
            self.assertEqual(self.garden(q=text), [])


if __name__ == "__main__":
    unittest.main()
