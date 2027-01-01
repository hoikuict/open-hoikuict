"""Daily titles follow the plan's target day and classroom, including older mismatched titles."""

import unittest

from lxml import html
from sqlmodel import Session

import test_daily_plan_date_changes as dates
from plan_docs.db_models import PlanDocumentRow, PlanRevisionRow
from plan_docs.store import _snapshot_hash


class DailyPlanTitleTests(unittest.TestCase):
    def setUp(self):
        self.plans = dates.DailyPlanDateChangeTests()
        self.plans.setUp()
        self.addCleanup(self.plans.tearDown)

    def set_legacy_title(self, document_id, title):
        # Reproduce a pre-fix database, including the title stored in the approved version.
        state = self.plans.state(document_id)
        with Session(self.plans.engine) as db:
            db.get(PlanDocumentRow, document_id).title = title
            if state["approval"]:
                revision = db.get(PlanRevisionRow, state["approval"])
                revision.snapshot = {**revision.snapshot, "title": title}
                revision.content_hash = _snapshot_hash(revision.snapshot)
            db.commit()

    def assert_current_title(self, document_id, day, classroom="ひよこ組"):
        self.plans.assert_date(document_id, day)
        state = self.plans.state(document_id)
        expected = f"{day} 日案（{classroom}）"
        self.assertEqual(state["title"], expected)
        revision = self.plans.snapshot(state["revision"])
        self.assertEqual((revision["target_date"], revision["title"]), (day, expected))

    def test_daily_editor_displays_the_generated_title_without_a_title_field(self):
        p = self.plans
        path = p.plan_path(p.a)
        legacy_title = f"{dates.DAY_C} 日案（ひよこ組）"
        self.set_legacy_title(p.a, legacy_title)
        edit = p.get(p.editor, path + "/edit")
        self.assertEqual(edit.status_code, 200, edit.text)
        form, = html.fromstring(edit.text).xpath('//form[@action=$path]', path=path)
        self.assertFalse(form.xpath('.//*[@name="title"]'))
        self.assertFalse(form.xpath('.//*[@name="target_date"]'))
        self.assertTrue(form.xpath('.//textarea[@name="body_daily_content"]'))
        title = f"{dates.DAY_A} 日案（ひよこ組）"
        self.assertTrue(form.xpath('.//input[@readonly and @value=$title]', title=title))
        self.assertEqual(p.state(p.a)["title"], legacy_title)  # Opening the editor is read-only.

    def test_forged_title_and_date_are_ignored_while_body_edits_are_saved(self):
        p = self.plans
        body = "園庭で虫を探してみる"
        saved = p.post(p.editor, p.plan_path(p.a), lock_version=p.state(p.a)["version"],
                       title=f"{dates.DAY_B} 日案（うさぎ組）", target_date=dates.DAY_B,
                       classroom_ref="うさぎ組", body_daily_content=body)
        self.assertEqual(saved.status_code, 303, saved.text)
        self.assert_current_title(p.a, dates.DAY_A)
        snapshot = p.snapshot(p.state(p.a)["revision"])
        self.assertEqual(snapshot["classroom_ref"], "ひよこ組")
        self.assertEqual(next(s["body"] for s in snapshot["sections"] if s["section_key"] == "daily_content"), body)

    def test_direct_move_regenerates_an_inconsistent_title_for_the_actual_classroom(self):
        p = self.plans
        b = p.create_plan(dates.DAY_B, p.second_editor, "冬の制作", classroom="うさぎ組")
        self.set_legacy_title(b, f"{dates.DAY_A} 日案（ひよこ組）")
        p.direct(b, p.second_editor, target_date=dates.EMPTY_DAY, kind="move")
        self.assert_current_title(b, dates.EMPTY_DAY, "うさぎ組")

    def test_approved_swap_regenerates_both_titles_and_preserves_the_approval_history(self):
        p = self.plans
        b = p.create_plan(dates.DAY_B, p.second_editor, "冬の制作")
        approvals = {p.a: p.approve_plan(p.a, p.editor), b: p.approve_plan(b, p.second_editor)}
        self.set_legacy_title(p.a, f"{dates.DAY_C} 日案（ひよこ組）")
        self.set_legacy_title(b, "以前の手入力タイトル")
        snapshots = {doc_id: p.snapshot(revision) for doc_id, revision in approvals.items()}
        self.assertEqual(snapshots[p.a]["title"], f"{dates.DAY_C} 日案（ひよこ組）")
        self.assertEqual(snapshots[b]["title"], "以前の手入力タイトル")
        actions = {doc_id: p.actions(doc_id, "approved") for doc_id in approvals}
        request = p.submit_request(p.a, p.editor, kind="move", target_date=dates.DAY_B,
                                   resolution="swap", reason="活動の予定日を入れ替える")
        decision = p.post(p.manager, request + "/approve")
        self.assertEqual(decision.status_code, 303, decision.text)
        for doc_id, day in ((p.a, dates.DAY_B), (b, dates.DAY_A)):
            with self.subTest(document_id=doc_id):
                self.assert_current_title(doc_id, day)
                state = p.state(doc_id)
                self.assertEqual(state["status"], "approved")
                self.assertEqual(state["approval"], state["revision"])
                self.assertNotEqual(state["approval"], approvals[doc_id])
                self.assertEqual(p.snapshot(approvals[doc_id]), snapshots[doc_id])
                self.assertEqual(p.actions(doc_id, "approved"), actions[doc_id])

    def test_legacy_draft_submitted_without_opening_the_editor_uses_the_correct_title(self):
        p = self.plans
        self.set_legacy_title(p.a, f"{dates.DAY_B} 日案（ひよこ組）")
        p.transition(p.a, p.editor, "in_review")
        self.assert_current_title(p.a, dates.DAY_A)
        self.assertEqual({item["document_title"] for item in p.plan_notifications()},
                         {f"{dates.DAY_A} 日案（ひよこ組）"})

    def test_mismatched_approved_title_uses_actual_day_without_moving_either_plan(self):
        p = self.plans
        a = p.create_plan("2026-12-14", p.editor, "散歩")
        b = p.create_plan("2026-12-15", p.editor, "制作")
        approval = p.approve_plan(b, p.editor)
        old_title = "2026-12-14 日案（ひよこ組）"
        expected = "2026-12-15 日案（ひよこ組）"
        self.set_legacy_title(b, old_title)
        path = p.plan_path(b)
        saved = p.post(p.editor, path + "/reflection/draft", expected_target_date="2026-12-15",
                       reflection_body="制作の振り返り", reflection_version=0)
        self.assertEqual(saved.status_code, 200)
        before = (p.state(a), p.state(b), p.snapshot(approval))
        change = p.get(p.editor, path + "/date-change")
        self.assertEqual(change.status_code, 200)
        heading = html.fromstring(change.text).xpath('//*[contains(@class,"date-change-context")]//strong/text()')
        self.assertEqual(heading, [expected])
        detail = p.get(p.editor, path)
        self.assertEqual(html.fromstring(detail.text).xpath('//h1/text()'), [expected])
        self.assertEqual(detail.context["reflection_review"]["values"], ["制作の振り返り"])
        self.assertEqual(dates.Inputs(detail.text).values["expected_target_date"], "2026-12-15")
        self.assertEqual(p.get(p.editor, p.plan_path(a)).context["document"].title, old_title)
        self.assertEqual(p.get(p.editor, f"/plans/api/documents/{b}").json()["title"], expected)
        self.assertEqual((p.state(a), p.state(b), p.snapshot(approval)), before)
        self.assertEqual(p.snapshot(approval)["title"], old_title)
