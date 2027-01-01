"""Exercise date correction, moves, and grouped approvals through staff routes."""

import os
import unittest
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import test_plan_docs as fixtures
from csrf import CSRF_COOKIE_NAME, CsrfTokenMiddleware, verify_csrf
from models import User
from plan_docs.db_models import (
    PlanDailyDateChangeRequestRow, PlanDailyReflectionDeadlineRow, PlanDocumentAction, PlanDocumentHeadRow,
    PlanDocumentRow, PlanExecutionChangeRow, PlanReflectionDraftRow, PlanReflectionReviewRow,
    PlanReviewNotificationRow, PlanRevisionRow,
)
from plan_docs.routers.documents import router as documents_router
from plan_docs.services.reflection_reminders import list_reminders
from plan_docs.store import SqlModelDocumentRepository


DAY_A = "2026-08-10"
DAY_B = "2026-08-11"
EMPTY_DAY = "2026-08-12"
DAY_C = "2026-08-13"


class Inputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "hidden" and attrs.get("name"):
            self.values[attrs["name"]] = attrs.get("value", "")


class DailyPlanDateChangeTests(unittest.TestCase):
    tearDown = fixtures.PlanDocsIntegrationTests.tearDown
    staff_cookies = fixtures.PlanDocsIntegrationTests.staff_cookies
    _create_example_corpus = fixtures.PlanDocsIntegrationTests._create_example_corpus

    def setUp(self):
        fixtures.PlanDocsIntegrationTests.setUp(self)
        self.editor, self.second_editor, self.manager, self.viewer = (
            self.make_staff("Author A", "can_edit"), self.make_staff("Author B", "can_edit"),
            self.make_staff("Manager", "admin"), self.make_staff("Viewer", "view_only"),
        )
        self.a = self.create_plan(DAY_A, self.editor, "探検ごっこ")

    def make_staff(self, name, role):
        user_id = uuid4()
        with Session(self.engine) as db:
            db.add(User(id=user_id, email=f"{user_id}@example.test", display_name=name, staff_role=role))
            db.commit()
        return self.staff_cookies(staff_id=user_id, name=name, role=role)

    def create_plan(self, day, who, activity, classroom="ひよこ組"):
        response = self.post(who, "/plans/daily-plans", target_date=day, classroom_ref=classroom,
                             age_class="3歳児", daily_aims=f"{activity}を楽しむ", daily_content=activity,
                             timeline_row_key="row_1", timeline_time="10:00", timeline_activity=activity,
                             timeline_children=f"{activity}をする")
        self.assertEqual(response.status_code, 303, response.text)
        return int(urlsplit(response.headers["location"]).path.rstrip("/").split("/")[-1])

    def post(self, who, path, **data):
        self.client.cookies.update(who)
        return self.client.post(path, data=data, follow_redirects=False)

    def get(self, who, path):
        self.client.cookies.update(who)
        return self.client.get(path, follow_redirects=False)

    def plan_path(self, doc_id):
        return f"/plans/documents/{doc_id}"

    def date_change(self, doc_id, who, intent="preview", **fields):
        return self.post(who, self.plan_path(doc_id) + "/date-change", intent=intent, **fields)

    def state(self, doc_id):
        with Session(self.engine) as db:
            document = db.get(PlanDocumentRow, doc_id)
            head = db.exec(select(PlanDocumentHeadRow).where(PlanDocumentHeadRow.document_id == doc_id)).one()
            return {
                "date": document.target_date, "head_date": head.target_date, "scope": head.plan_scope_key,
                "title": document.title, "status": document.status, "version": head.lock_version,
                "approval": head.approved_revision_id, "revision": head.current_revision_id,
            }

    def snapshot(self, revision_id):
        with Session(self.engine) as db:
            return db.get(PlanRevisionRow, revision_id).snapshot

    def actions(self, doc_id, action):
        with Session(self.engine) as db:
            statement = select(PlanDocumentAction).where(
                PlanDocumentAction.document_id == doc_id, PlanDocumentAction.action == action,
            ).order_by(PlanDocumentAction.id)
            return [row.model_dump() for row in db.exec(statement)]

    def plan_notifications(self):
        with Session(self.engine) as db:
            return [row.model_dump() for row in db.exec(select(PlanReviewNotificationRow).order_by(PlanReviewNotificationRow.id))]

    def request_record(self, path):
        with Session(self.engine) as db:
            return db.get(PlanDailyDateChangeRequestRow, int(path.rsplit("/", 1)[1])).model_dump()

    def business_state(self, doc_id):
        return {key: value for key, value in self.state(doc_id).items() if key != "version"}

    def assert_date(self, doc_id, day):
        state = self.state(doc_id)
        self.assertEqual((state["date"], state["head_date"]), (day, day))

    def transition(self, doc_id, who, status, expected=303):
        response = self.post(who, self.plan_path(doc_id) + "/status", status=status,
                             lock_version=self.state(doc_id)["version"])
        self.assertEqual(response.status_code, expected, response.text)

    def approve_plan(self, doc_id, author):
        self.transition(doc_id, author, "in_review")
        self.transition(doc_id, self.manager, "approved")
        return self.state(doc_id)["approval"]

    def preview(self, doc_id, who, **fields):
        response = self.date_change(doc_id, who, **fields)
        self.assertEqual(response.status_code, 200, response.text)
        token = Inputs(response.text).values.get("token")
        self.assertTrue(token, "preview did not provide a confirmation token")
        return token

    def direct(self, doc_id, who, **fields):
        token = self.preview(doc_id, who, **fields)
        response = self.date_change(doc_id, who, "apply", token=token, **fields)
        self.assertEqual(response.status_code, 303, response.text)
        return response

    def submit_request(self, doc_id, who, **fields):
        token = self.preview(doc_id, who, **fields)
        response = self.date_change(doc_id, who, "submit", token=token, **fields)
        self.assertEqual(response.status_code, 303, response.text)
        location = urlsplit(response.headers["location"]).path.rstrip("/")
        self.assertRegex(location, r"^/plans/date-change-requests/\d+$")
        return location

    def calendar_entry(self, who, day, classroom="ひよこ組"):
        url = "/plans/daily-plans/?year=2026&month=8"
        response = self.get(who, url)
        self.assertEqual(response.status_code, 200, response.text)
        return next(entry for week in response.context["weeks"] for cell in week if str(cell["date"]) == day
                    for entry in cell["entries"] if entry["classroom_ref"] == classroom)

    def test_single_correction_and_move_follow_document_identity_and_calendar(self):
        other_class = self.create_plan(EMPTY_DAY, self.second_editor, "別のクラス", "うさぎ組")
        original = self.state(self.a)
        original_snapshot = self.snapshot(original["revision"])
        initial_fields = dict(target_date=EMPTY_DAY, kind="correction", reason="日付入力を訂正")
        token = self.preview(self.a, self.editor, **initial_fields)
        self.assertEqual(self.state(self.a), original)
        self.assertEqual(self.date_change(self.a, self.editor, "apply", token=token, **initial_fields).status_code, 303)
        self.assert_date(self.a, EMPTY_DAY)
        self.assert_date(other_class, EMPTY_DAY)
        self.assertIn(EMPTY_DAY, self.state(self.a)["title"])
        self.assertEqual(self.snapshot(original["revision"]), original_snapshot)
        after = self.snapshot(self.state(self.a)["revision"])
        self.assertEqual(after["target_date"], EMPTY_DAY)
        self.assertEqual(after["sections"], original_snapshot["sections"])
        self.assertEqual(after["schedule"], original_snapshot["schedule"])
        self.assertEqual(self.calendar_entry(self.editor, EMPTY_DAY)["url"], self.plan_path(self.a))
        self.assertFalse(self.calendar_entry(self.editor, DAY_A)["is_created"])
        self.direct(self.a, self.editor, target_date=DAY_C, kind="move")
        self.assert_date(self.a, DAY_C)
        self.assertEqual(self.calendar_entry(self.editor, DAY_C)["url"], self.plan_path(self.a))

    def test_direct_swap_stays_atomic_and_does_not_touch_unrelated_plan(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        c = self.create_plan(DAY_C, self.editor, "絵本")
        before_a, before_b, before_c = self.state(self.a), self.state(b), self.state(c)
        fields = dict(target_date=DAY_B, kind="correction", resolution="swap")
        token = self.preview(self.a, self.editor, **fields)
        self.assertEqual((self.state(self.a), self.state(b)), (before_a, before_b))
        response = self.date_change(self.a, self.editor, "apply", token=token, **fields)
        self.assertEqual(response.status_code, 303, response.text)
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, DAY_A)
        self.assertEqual(self.state(c), before_c)
        self.assertEqual(self.state(self.a)["version"], before_a["version"] + 1)
        self.assertEqual(self.state(b)["version"], before_b["version"] + 1)
        self.assertEqual(self.calendar_entry(self.editor, DAY_A)["url"], self.plan_path(b))
        self.assertEqual(self.calendar_entry(self.editor, DAY_B)["url"], self.plan_path(self.a))

    def test_direct_relocation_requires_an_empty_unrelated_day(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        c = self.create_plan(DAY_C, self.editor, "絵本")
        before = (self.state(self.a), self.state(b), self.state(c))
        invalid = self.date_change(self.a, self.editor, target_date=DAY_B, kind="move", resolution="relocate", relocate_date=DAY_C)
        self.assertGreaterEqual(invalid.status_code, 400)
        self.assertEqual((self.state(self.a), self.state(b), self.state(c)), before)
        self.direct(self.a, self.editor, target_date=DAY_B, kind="move", resolution="relocate", relocate_date=EMPTY_DAY)
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, EMPTY_DAY)
        self.assertEqual(self.state(c), before[2])

    def test_wrong_draft_cancellation_preserves_body_and_releases_the_calendar_slot(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        b_before = self.state(b)
        b_snapshot = self.snapshot(b_before["revision"])
        fields = dict(target_date=DAY_B, kind="correction", resolution="withdraw")
        self.assertGreaterEqual(self.date_change(self.a, self.editor, **fields).status_code, 400)
        self.assertEqual(self.state(b), b_before)
        self.direct(self.a, self.editor, cancel_reason="同じ日付で誤作成したため", **fields)
        self.assert_date(b, DAY_B)
        self.assertEqual(self.state(b)["status"], "archived")
        self.assertNotEqual(self.state(b)["scope"], b_before["scope"])
        self.assertEqual(self.snapshot(b_before["revision"]), b_snapshot)
        archived_detail = self.get(self.editor, self.plan_path(b))
        self.assertEqual(archived_detail.status_code, 200, archived_detail.text)
        self.assertIn("冬の制作", archived_detail.text)
        self.assertEqual(self.calendar_entry(self.editor, DAY_B)["url"], self.plan_path(self.a))
        self.direct(self.a, self.editor, target_date=EMPTY_DAY, kind="move")
        self.assertFalse(self.calendar_entry(self.editor, DAY_B)["is_created"])
        replacement = self.create_plan(DAY_B, self.editor, "新しい日案")
        self.assertEqual(self.calendar_entry(self.editor, DAY_B)["url"], self.plan_path(replacement))
        self.assert_date(b, DAY_B)

    def test_legacy_document_gets_date_head_only_when_change_is_confirmed(self):
        with Session(self.engine) as db:
            original = db.get(PlanDocumentRow, self.a)
            legacy = PlanDocumentRow(**{
                **original.model_dump(exclude={"id"}),
                "target_date": DAY_B,
                "title": f"{DAY_B} 日案（ひよこ組）",
            })
            db.add(legacy)
            db.commit()
            legacy_id = legacy.id
        fields = dict(target_date=EMPTY_DAY, kind="correction")
        token = self.preview(legacy_id, self.editor, **fields)
        with Session(self.engine) as db:
            self.assertEqual(db.get(PlanDocumentRow, legacy_id).target_date, DAY_B)
            stmt = select(PlanDocumentHeadRow).where(PlanDocumentHeadRow.document_id == legacy_id)
            self.assertIsNone(db.exec(stmt).first())
        changed = self.date_change(legacy_id, self.editor, "apply", token=token, **fields)
        self.assertEqual(changed.status_code, 303, changed.text)
        self.assert_date(legacy_id, EMPTY_DAY)
        self.assert_date(self.a, DAY_A)

    def test_submitted_once_draft_cannot_be_canceled_as_wrongly_created(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        self.transition(b, self.second_editor, "in_review")
        self.transition(b, self.second_editor, "draft")
        response = self.date_change(self.a, self.editor, target_date=DAY_B, kind="move",
                                    resolution="withdraw", cancel_reason="下書きの取消")
        self.assertGreaterEqual(response.status_code, 400)
        self.assert_date(self.a, DAY_A)
        self.assert_date(b, DAY_B)
        self.assertEqual(self.state(b)["status"], "draft")

    def test_preview_token_is_bound_to_intent_snapshot_and_staff(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        fields = dict(target_date=DAY_B, kind="correction", resolution="swap")
        token = self.preview(self.a, self.editor, **fields)
        before = (self.state(self.a), self.state(b))
        tampered = {**fields, "target_date": EMPTY_DAY, "resolution": ""}
        self.assertGreaterEqual(self.date_change(self.a, self.editor, "apply", token=token, **tampered).status_code, 400)
        self.assertGreaterEqual(self.date_change(self.a, self.second_editor, "apply", token=token, **fields).status_code, 400)
        self.assertEqual((self.state(self.a), self.state(b)), before)
        edit = self.post(self.second_editor, self.plan_path(b), lock_version=before[1]["version"], body_daily_content="変更された内容")
        self.assertEqual(edit.status_code, 303, edit.text)
        after_edit = (self.state(self.a), self.state(b))
        self.assertGreaterEqual(self.date_change(self.a, self.editor, "apply", token=token, **fields).status_code, 400)
        self.assertEqual((self.state(self.a), self.state(b)), after_edit)

    def test_date_change_names_the_administrator_throughout_the_request(self):
        fields = dict(target_date=EMPTY_DAY, kind="move", reason="行事日を変更する")
        token = self.preview(self.a, self.editor, **fields)
        unnecessary = self.date_change(self.a, self.editor, "submit", token=token, **fields)
        self.assertEqual(unnecessary.status_code, 409)
        self.assertIn("この日案は管理者への依頼なしで日付を変更できます", unnecessary.text)

        self.approve_plan(self.a, self.editor)
        form = self.get(self.editor, self.plan_path(self.a) + "/date-change")
        self.assertIn("承認済みの日案の日付変更は、管理者に依頼してください。", form.text)
        preview = self.date_change(self.a, self.editor, **fields)
        self.assertIn("管理者に日付変更を依頼", preview.text)
        token = Inputs(preview.text).values["token"]
        blocked = self.date_change(self.a, self.editor, "apply", token=token, **fields)
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("承認済みの日案は日付変更を管理者に依頼してください", blocked.text)

        sent = self.date_change(self.a, self.editor, "submit", token=token, **fields)
        self.assertEqual(sent.status_code, 303)
        receipt = self.get(self.editor, sent.headers["location"])
        self.assertIn("管理者に日付変更を依頼しました。", receipt.text)
        self.assert_date(self.a, DAY_A)

    def test_manager_approves_an_atomic_swap_and_preserves_both_plan_approvals(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        a_approval = self.approve_plan(self.a, self.editor)
        b_approval = self.approve_plan(b, self.second_editor)
        a_old, b_old = self.snapshot(a_approval), self.snapshot(b_approval)
        a_actions, b_actions = self.actions(self.a, "approved"), self.actions(b, "approved")
        original = (self.business_state(self.a), self.business_state(b))
        fields = dict(target_date=DAY_B, kind="correction", resolution="swap", reason="二つの日付の取り違えを訂正")
        no_reason = self.date_change(self.a, self.editor, **{**fields, "reason": " "})
        self.assertGreaterEqual(no_reason.status_code, 400)
        token = self.preview(self.a, self.editor, **fields)
        self.assertGreaterEqual(self.date_change(self.a, self.editor, "apply", token=token, **fields).status_code, 400)
        path = self.submit_request(self.a, self.editor, **fields)
        self.assertEqual((self.business_state(self.a), self.business_state(b)), original)
        submitted = (self.state(self.a), self.state(b))
        notifications_before = self.plan_notifications()

        viewer = self.get(self.viewer, path)
        if viewer.status_code == 200:
            self.assertNotIn(fields["reason"], viewer.text)
        else:
            self.assertIn(viewer.status_code, (403, 404))
        manager = self.get(self.manager, path)
        self.assertEqual(manager.status_code, 200, manager.text)
        for content in (fields["reason"], DAY_A, DAY_B):
            self.assertIn(content, manager.text)
        duplicate = self.date_change(self.a, self.editor, **fields)
        self.assertGreaterEqual(duplicate.status_code, 400)
        for user in (self.editor, self.viewer):
            self.assertEqual(self.post(user, path + "/approve").status_code, 403)
            self.assertEqual(self.post(user, path + "/decline", reason="確認が必要").status_code, 403)
        with patch.dict(os.environ, {"HOIKU_NURSERY_REF": "別の施設"}):
            self.assertEqual(self.post(self.manager, path + "/approve").status_code, 404)
        self.assertGreaterEqual(self.post(self.editor, path + "/apply").status_code, 400)
        self.assertEqual((self.state(self.a), self.state(b)), submitted)

        approval = self.post(self.manager, path + "/approve")
        self.assertEqual(approval.status_code, 303, approval.text)
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, DAY_A)
        self.assertEqual((self.state(self.a)["status"], self.state(b)["status"]), ("approved", "approved"))
        record = self.request_record(path)
        self.assertEqual(record["state"], "completed")
        self.assertIsNotNone(record["completed_at"])
        self.assertEqual(record["reopen_ids"], [])
        self.assertEqual((self.snapshot(a_approval), self.snapshot(b_approval)), (a_old, b_old))
        self.assertEqual((self.actions(self.a, "approved"), self.actions(b, "approved")), (a_actions, b_actions))
        self.assertEqual(self.plan_notifications(), notifications_before)
        for doc_id, after, old_revision, snapshot in ((self.a, DAY_B, a_approval, a_old), (b, DAY_A, b_approval, b_old)):
            state = self.state(doc_id)
            self.assertFalse(self.actions(doc_id, "reopened"))
            audit, = self.actions(doc_id, "daily_date_changed")
            self.assertEqual(audit["actor_name"], "Manager")
            self.assertEqual(audit["revision_id"], state["approval"])
            self.assertNotEqual(state["approval"], old_revision)
            self.assertEqual(state["approval"], state["revision"])
            current = self.snapshot(state["approval"])
            self.assertEqual(current["target_date"], after)
            self.assertEqual(current["sections"], snapshot["sections"])
            self.assertEqual(current["schedule"], snapshot["schedule"])
            self.assertEqual(self.calendar_entry(self.editor, after)["url"], self.plan_path(doc_id))
        request_page = self.get(self.editor, path)
        self.assertIn("日付変更済み", request_page.text)
        self.assertNotIn(path + "/apply", request_page.text)
        finished = (self.state(self.a), self.state(b), self.request_record(path))
        self.assertGreaterEqual(self.post(self.editor, path + "/apply").status_code, 400)
        self.assertEqual(self.post(self.manager, path + "/approve").status_code, 409)
        self.assertEqual((self.state(self.a), self.state(b), self.request_record(path)), finished)

    def test_manager_can_separately_reopen_one_plan_after_approved_swap(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        old_approval = self.approve_plan(self.a, self.editor)
        self.approve_plan(b, self.second_editor)
        path = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="correction",
                                   resolution="swap", reason="日にちの取り違えを訂正")
        self.assertEqual(self.post(self.manager, path + "/approve").status_code, 303)
        self.assert_date(self.a, DAY_B)
        self.assertEqual(self.state(self.a)["status"], "approved")
        corrected_approval = self.state(self.a)["approval"]
        self.assertEqual(self.snapshot(corrected_approval)["target_date"], DAY_B)
        b_state = self.state(b)

        url = self.plan_path(self.a) + "/reopen"
        fields = dict(reason="日付とは別に計画の内容を見直す", lock_version=self.state(self.a)["version"])
        self.assertEqual(self.post(self.editor, url, **fields).status_code, 403)
        self.assertEqual(self.post(self.manager, url, **fields).status_code, 303)
        self.assertEqual(self.state(self.a)["status"], "draft")
        self.assert_date(self.a, DAY_B)
        self.assertEqual(self.state(b), b_state)
        self.assertEqual(self.request_record(path)["state"], "completed")
        reopened, = self.actions(self.a, "reopened")
        self.assertEqual(reopened["comment"], fields["reason"])
        self.assertEqual(reopened["revision_id"], corrected_approval)

        edit = self.post(self.editor, self.plan_path(self.a), lock_version=self.state(self.a)["version"],
                         body_daily_content="当日の援助内容を調整する")
        self.assertEqual(edit.status_code, 303, edit.text)
        self.transition(self.a, self.editor, "in_review")
        detail = self.get(self.manager, self.plan_path(self.a))
        self.assertEqual(detail.status_code, 200, detail.text)
        changes = detail.context["daily_revision"]["changes"]
        self.assertTrue(any(change["after"] == "当日の援助内容を調整する" for change in changes))
        self.assertFalse(any(change["label"] == "対象日" for change in changes))
        self.transition(self.a, self.manager, "approved")
        self.assertEqual(self.snapshot(self.state(self.a)["approval"])["target_date"], DAY_B)
        self.assertEqual(self.snapshot(old_approval)["target_date"], DAY_A)

    def test_single_approved_plan_move_can_be_withdrawn_or_declined_then_retried(self):
        self.approve_plan(self.a, self.editor)
        state = self.business_state(self.a)
        fields = dict(target_date=EMPTY_DAY, kind="move", reason="予定を移動する")
        first = self.submit_request(self.a, self.editor, **fields)
        self.assertEqual(self.post(self.editor, first + "/withdraw").status_code, 303)
        self.assertEqual(self.business_state(self.a), state)
        self.assertGreaterEqual(self.post(self.manager, first + "/approve").status_code, 400)
        second = self.submit_request(self.a, self.editor, **fields)
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(self.post(self.manager, second + "/decline", reason=" ").status_code, 400)
        self.assertEqual(self.post(self.manager, second + "/decline", reason="実施日を再確認").status_code, 303)
        self.assertIn("実施日を再確認", self.get(self.editor, second).text)
        self.assertEqual(self.business_state(self.a), state)
        third = self.submit_request(self.a, self.editor, **fields)
        self.assertEqual(self.post(self.manager, third + "/approve").status_code, 303)
        self.assert_date(self.a, EMPTY_DAY)
        self.assertEqual(self.state(self.a)["status"], "approved")

    def test_manager_moves_an_approved_destination_and_keeps_the_source_as_draft(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        old_approval = self.approve_plan(b, self.second_editor)
        old_snapshot = self.snapshot(old_approval)
        request = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="move", resolution="relocate",
                                      relocate_date=EMPTY_DAY, reason="行事日を調整する")
        self.assertEqual(self.post(self.manager, request + "/approve").status_code, 303)
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, EMPTY_DAY)
        self.assertEqual((self.state(self.a)["status"], self.state(b)["status"]), ("draft", "approved"))
        self.assertIsNone(self.state(self.a)["approval"])
        self.assertEqual(self.snapshot(self.state(b)["approval"])["target_date"], EMPTY_DAY)
        self.assertEqual(self.snapshot(old_approval), old_snapshot)
        self.assertEqual(self.request_record(request)["state"], "completed")

    def test_manager_can_apply_approved_move_and_cancel_only_an_unused_draft(self):
        b = self.create_plan(DAY_B, self.second_editor, "誤って作った日案")
        approval_before = self.approve_plan(self.a, self.editor)
        draft_before = self.state(b)
        fields = dict(target_date=DAY_B, kind="move", resolution="withdraw", reason="予定日を修正する")
        self.assertGreaterEqual(self.date_change(self.a, self.editor, **fields).status_code, 400)
        request = self.submit_request(self.a, self.editor, cancel_reason="同じ日付に誤って作った", **fields)
        self.assertEqual(self.post(self.manager, request + "/approve").status_code, 303)
        self.assert_date(self.a, DAY_B)
        self.assertEqual(self.state(self.a)["status"], "approved")
        self.assertEqual(self.snapshot(self.state(self.a)["approval"])["target_date"], DAY_B)
        self.assertEqual(self.snapshot(approval_before)["target_date"], DAY_A)
        self.assert_date(b, DAY_B)
        self.assertEqual(self.state(b)["status"], "archived")
        self.assertNotEqual(self.state(b)["scope"], draft_before["scope"])
        self.assertEqual(self.calendar_entry(self.editor, DAY_B)["url"], self.plan_path(self.a))
        self.assertEqual(self.request_record(request)["state"], "completed")
        archived = self.get(self.editor, self.plan_path(b))
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertIn("誤って作った日案", archived.text)

    def test_legacy_ready_workflow_can_finish_without_rewriting_old_reopen_history(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        a_approval = self.approve_plan(self.a, self.editor)
        b_approval = self.approve_plan(b, self.second_editor)
        manager_ref = self.actions(self.a, "approved")[0]["actor_ref"]
        path = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="correction",
                                   resolution="swap", reason="旧手順で受付済み")
        request_id = self.request_record(path)["id"]

        # Recreate a persisted r2 state after the approver had already reopened both plans.
        with Session(self.engine) as db:
            repo = SqlModelDocumentRepository(db)
            request = db.get(PlanDailyDateChangeRequestRow, request_id)
            request.reopen_ids = [self.a, b]
            for change in request.changes:
                repo.reopen_daily_plan(change["document_id"], reason=request.reason,
                                      expected_lock_version=change["lock_version"], actor_ref=manager_ref,
                                      actor_name="Manager", commit=False, date_change_request_id=request_id)
            request.changes = [{**change, "lock_version": repo.lock_version(change["document_id"])}
                               for change in request.changes]
            request.state = "ready"
            db.add(request)
            db.commit()

        a_reopened = self.actions(self.a, "reopened")
        b_reopened = self.actions(b, "reopened")
        self.assertEqual(self.post(self.second_editor, path + "/apply").status_code, 403)
        self.assertEqual(self.post(self.editor, path + "/apply").status_code, 303)
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, DAY_A)
        self.assertEqual(self.request_record(path)["state"], "applied")
        self.assertEqual((self.state(self.a)["status"], self.state(b)["status"]), ("draft", "draft"))
        self.assertEqual((self.actions(self.a, "reopened"), self.actions(b, "reopened")), (a_reopened, b_reopened))
        self.assertEqual((self.snapshot(a_approval)["target_date"], self.snapshot(b_approval)["target_date"]), (DAY_A, DAY_B))
        self.transition(self.a, self.editor, "in_review")
        self.transition(self.a, self.manager, "approved")
        self.assertEqual(self.request_record(path)["state"], "applied")
        self.transition(b, self.second_editor, "in_review")
        self.transition(b, self.manager, "approved")
        self.assertEqual(self.request_record(path)["state"], "completed")

    def test_legacy_submitted_request_keeps_imported_approval_and_both_dates_in_history(self):
        with Session(self.engine) as db:
            # An imported approved document has no approval operation or approved pointer.
            document = db.get(PlanDocumentRow, self.a)
            document.status = "approved"
            db.add(document)
            db.commit()
        self.assertIsNone(self.state(self.a)["approval"])
        self.assertFalse(self.actions(self.a, "approved"))

        path = self.submit_request(self.a, self.editor, target_date=EMPTY_DAY, kind="correction", reason="旧手順で依頼済み")
        request_id = self.request_record(path)["id"]
        with Session(self.engine) as db:
            legacy = db.get(PlanDailyDateChangeRequestRow, request_id)
            legacy.reopen_ids = [self.a]
            legacy.changes = [{key: value for key, value in change.items() if key != "status_label"}
                              for change in legacy.changes]
            db.add(legacy)
            db.commit()

        manager = self.get(self.manager, path)
        self.assertEqual(manager.status_code, 200, manager.text)
        card, = manager.context["daily_date_change_requests"]
        self.assertEqual(card["changes"][0]["planned_status_label"], "承認済み")
        result = self.post(self.manager, path + "/approve")
        self.assertEqual(result.status_code, 303, result.text)
        self.assertEqual(self.request_record(path)["state"], "completed")
        self.assert_date(self.a, EMPTY_DAY)
        self.assertEqual(self.state(self.a)["status"], "approved")
        current = self.snapshot(self.state(self.a)["approval"])
        self.assertEqual(current["target_date"], EMPTY_DAY)
        self.assertFalse(self.actions(self.a, "approved"))
        self.assertFalse(self.actions(self.a, "reopened"))

        with Session(self.engine) as db:
            old = db.exec(select(PlanRevisionRow).where(
                PlanRevisionRow.document_id == self.a, PlanRevisionRow.reason == "approved_baseline",
            )).one().snapshot
        self.assertEqual(old["target_date"], DAY_A)
        self.assertEqual(old["sections"], current["sections"])
        detail = self.get(self.editor, self.plan_path(self.a))
        self.assertEqual(detail.status_code, 200, detail.text)
        history = detail.context["daily_revision"]["history"]
        dates = {entry["label"]: next(field["value"] for field in entry["fields"] if field["label"] == "対象日")
                 for entry in history if entry["label"] in {"承認済みの保存内容", "日付変更"}}
        self.assertEqual(dates, {"承認済みの保存内容": DAY_A, "日付変更": EMPTY_DAY})
        self.assertIn(DAY_A, detail.text)
        self.assertIn(EMPTY_DAY, detail.text)

    def test_other_document_version_is_rechecked_before_manager_changes_dates(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        self.approve_plan(self.a, self.editor)
        self.approve_plan(b, self.second_editor)
        fields = dict(target_date=DAY_B, kind="correction", resolution="swap", reason="日付を取り違えた")
        path = self.submit_request(self.a, self.editor, **fields)
        with Session(self.engine) as db:
            head = db.exec(select(PlanDocumentHeadRow).where(PlanDocumentHeadRow.document_id == b)).one()
            head.lock_version += 1
            db.commit()
        before_approval = (self.state(self.a), self.state(b))
        response = self.post(self.manager, path + "/approve")
        self.assertIn(response.status_code, (303, 409), response.text)
        self.assertEqual((self.state(self.a), self.state(b)), before_approval)
        self.assertIn("再依頼", self.get(self.editor, path).text)
        self.assertNotEqual(self.submit_request(self.a, self.editor, **fields), path)

    def test_date_change_does_not_require_original_author_to_be_active(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        self.approve_plan(self.a, self.editor)
        self.approve_plan(b, self.second_editor)
        path = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="correction",
                                   resolution="swap", reason="日付を取り違えた")
        with Session(self.engine) as db:
            actor_ref = db.get(PlanDocumentRow, b).actor_ref
            actor_id = next(staff.id for staff in db.exec(select(User)) if f"staff:{staff.id}" == actor_ref)
            db.get(User, actor_id).is_active = False
            db.commit()
        response = self.post(self.manager, path + "/approve")
        self.assertEqual(response.status_code, 303, response.text)
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, DAY_A)
        self.assertEqual((self.state(self.a)["status"], self.state(b)["status"]), ("approved", "approved"))
        self.assertFalse(self.actions(b, "reopened"))

    def test_new_occupant_of_third_day_makes_request_stale_without_partial_changes(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        self.approve_plan(self.a, self.editor)
        self.approve_plan(b, self.second_editor)
        fields = dict(target_date=DAY_B, kind="move", resolution="relocate", relocate_date=EMPTY_DAY,
                      reason="行事を翌日に変更")
        path = self.submit_request(self.a, self.editor, **fields)
        c = self.create_plan(EMPTY_DAY, self.second_editor, "後から作成した日案")
        before = (self.state(self.a), self.state(b), self.state(c))
        response = self.post(self.manager, path + "/approve")
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.request_record(path)["state"], "stale")
        self.assertEqual((self.state(self.a), self.state(b), self.state(c)), before)
        self.assertFalse(self.actions(self.a, "daily_date_changed"))
        self.assertFalse(self.actions(b, "daily_date_changed"))

    def test_reflection_added_after_preview_blocks_both_documents_at_save(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        fields = dict(target_date=DAY_B, kind="correction", resolution="swap")
        token = self.preview(self.a, self.editor, **fields)
        reflection = self.post(self.second_editor, self.plan_path(b) + "/reflection", action="draft",
                               reflection_version=0, reflection_body="子どもが順番に道具を使った。")
        self.assertIn(reflection.status_code, (200, 303), reflection.text)
        before = (self.state(self.a), self.state(b))
        self.assertGreaterEqual(self.date_change(self.a, self.editor, "apply", token=token, **fields).status_code, 400)
        self.assertEqual((self.state(self.a), self.state(b)), before)
        blocked = self.date_change(b, self.second_editor, target_date=EMPTY_DAY, kind="move")
        self.assertGreaterEqual(blocked.status_code, 400)
        self.assertIn("反省", blocked.text)

    def test_swap_keeps_reflection_started_during_approval_and_uses_confirmed_day(self):
        now = datetime(2026, 8, 10, 9, 30, tzinfo=timezone.utc)  # 18:30 JST on DAY_A
        self.enterContext(patch("time_utils.utc_now", return_value=now))
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        self.approve_plan(self.a, self.editor)
        self.approve_plan(b, self.second_editor)
        with Session(self.engine) as db:
            nursery = db.get(PlanDocumentRow, b).nursery_ref
            manager = db.exec(select(User).where(User.staff_role == "admin")).one().id
            for revision, (day, deadline) in enumerate(((DAY_A, "17:00"), (DAY_B, "19:00")), 1):
                db.add(PlanDailyReflectionDeadlineRow(
                    nursery_ref=nursery, effective_date=date.fromisoformat(day), deadline_time=deadline,
                    revision=revision, updated_by="admin",
                ))
            db.commit()
        request = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="move",
                                      resolution="swap", reason="活動の予定日を入れ替える")
        path = self.plan_path(b)
        body = "道具を順番に使って制作を楽しんだ。"
        self.client.cookies.update(self.second_editor)
        saved = self.client.post(path + "/reflections", json={
            "expected_target_date": DAY_B, "entries": [{"period": -1, "version": 0, "values": [body]}],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        version = saved.json()["-1"]["version"]
        self.assert_date(b, DAY_B)
        self.assertEqual(self.post(self.second_editor, path + "/reflections/-1/request",
                                   version=version).status_code, 409)

        approved = self.post(self.manager, request + "/approve")
        self.assertEqual(approved.status_code, 303, approved.text)
        self.assertEqual(self.request_record(request)["state"], "completed")
        self.assert_date(self.a, DAY_B)
        self.assert_date(b, DAY_A)
        cards = self.get(self.editor, request).context["daily_date_change_requests"]
        for change in cards[0]["changes"]:
            self.assertEqual(change["title"], self.state(change["document_id"])["title"])
        self.assertIn(DAY_B, self.request_record(request)["changes"][1]["title"])
        self.assertEqual((self.state(self.a)["status"], self.state(b)["status"]), ("approved", "approved"))
        self.assertEqual(self.get(self.second_editor, path + "/reflection/date").json(), {
            "target_date": DAY_A, "pending_change": None, "archived": False,
        })
        today = self.get(self.second_editor, path)
        self.assertEqual(Inputs(today.text).values["expected_target_date"], DAY_A)
        self.assertIn(f"{DAY_A} 17:00", today.text)
        self.assertFalse(today.context["daily_reflection_submission_block"])
        self.assertEqual(today.context["reflection_review"]["values"], [body])
        self.assertIn(body, today.text)
        tomorrow = self.get(self.editor, self.plan_path(self.a))
        self.assertIn(f"{DAY_B} 19:00", tomorrow.text)
        self.assertTrue(tomorrow.context["daily_reflection_submission_block"])
        self.assertNotIn(body, tomorrow.text)
        with Session(self.engine) as db:
            items = list_reminders(db, staff_user_id=manager, nursery_ref=nursery, now=now)
            self.assertEqual([(item["document_id"], item["target_date"], item["deadline"]) for item in items],
                             [(b, DAY_A, "17:00")])
        confirmation = self.get(self.second_editor, path + "/reflections/-1/confirm")
        fields = Inputs(confirmation.text).values
        self.assertEqual(fields["version"], str(version + 1))
        self.assertEqual(fields["expected_target_date"], DAY_A)
        for stale in ({"version": version}, {**fields, "expected_target_date": DAY_B}):
            self.assertEqual(self.post(self.second_editor, path + "/reflections/-1/request", **stale).status_code, 409)
        submitted = self.post(self.second_editor, path + "/reflections/-1/request", **fields)
        self.assertEqual(submitted.status_code, 303, submitted.text)
        with Session(self.engine) as db:
            review = db.exec(select(PlanReflectionReviewRow)).one()
            self.assertEqual((review.document_id, review.snapshot["values"]), (b, [body]))
            self.assertIn(DAY_A, review.snapshot["title"])
            self.assertNotIn(DAY_B, review.snapshot["title"])

    def test_pending_swap_only_allows_drafts_until_withdrawal_or_decline(self):
        now = datetime(2026, 8, 10, 14, 59, tzinfo=timezone.utc)
        self.enterContext(patch("time_utils.utc_now", return_value=now))
        for action, classroom in (("withdraw", "ひよこ組"), ("decline", "うさぎ組")):
            with self.subTest(action=action):
                today = self.a if action == "withdraw" else self.create_plan(DAY_A, self.editor, "散歩", classroom)
                tomorrow = self.create_plan(DAY_B, self.editor, "冬の制作", classroom)
                self.approve_plan(today, self.editor)
                self.approve_plan(tomorrow, self.editor)
                # Cover today's plan as both the source and the destination of a swap.
                source, target = (today, DAY_B) if action == "withdraw" else (tomorrow, DAY_A)
                request = self.submit_request(source, self.editor, target_date=target, kind="move",
                                              resolution="swap", reason="実施日を調整")
                path = self.plan_path(today)
                form = dict(reflection_body="今日の活動について記録した。", expected_target_date=DAY_A)
                saved = self.post(self.editor, path + "/reflection", action="draft", reflection_version=0, **form)
                self.assertEqual(saved.status_code, 303, saved.text)
                current = self.get(self.editor, path)
                self.assertTrue(current.context["daily_reflection_submission_block"])
                self.assertFalse(current.context["daily_reflection_available_at"])
                date_url = path + "/reflection/date"
                pending = self.get(self.editor, date_url)
                self.assertIn("no-store", pending.headers["cache-control"])
                self.assertEqual(pending.json(), {
                    "target_date": DAY_A, "pending_change": self.request_record(request)["id"], "archived": False,
                })
                with patch.dict(os.environ, {"HOIKU_NURSERY_REF": "別の施設"}):
                    self.assertEqual(self.get(self.manager, date_url).status_code, 404)
                future = self.get(self.editor, self.plan_path(tomorrow))
                self.assertTrue(future.context["daily_reflection_submission_block"])
                self.assertFalse(future.context["daily_reflection_available_at"])
                with Session(self.engine) as db:
                    manager = db.exec(select(User).where(User.staff_role == "admin")).one().id
                    nursery = db.get(PlanDocumentRow, today).nursery_ref
                    items = list_reminders(db, staff_user_id=manager, nursery_ref=nursery, now=now)
                    self.assertNotIn(today, [item["document_id"] for item in items])
                version = current.context["reflection_review"]["version"]
                self.assertEqual(self.post(self.editor, path + "/reflection", action="submit",
                                           reflection_version=version, **form).status_code, 409)
                self.assertEqual(self.post(self.editor, path + "/reflections/-1/request",
                                           version=version, expected_target_date=DAY_A).status_code, 409)
                actor = self.editor if action == "withdraw" else self.manager
                self.assertEqual(self.post(actor, request + "/" + action, reason="予定どおり実施").status_code, 303)
                self.assert_date(today, DAY_A)
                self.assert_date(tomorrow, DAY_B)
                self.assertFalse(self.get(self.editor, path).context["daily_reflection_submission_block"])
                self.assertTrue(self.get(self.editor, self.plan_path(tomorrow)).context["daily_reflection_submission_block"])
                with Session(self.engine) as db:
                    items = list_reminders(db, staff_user_id=manager, nursery_ref=nursery, now=now)
                    self.assertIn(today, [item["document_id"] for item in items])
                self.assertEqual(self.post(self.editor, path + "/reflection", action="submit",
                                           reflection_version=version, **form).status_code, 303)
                self.assertEqual(self.post(self.editor, path + "/reflections/-1/request",
                                           version=version, expected_target_date=DAY_A).status_code, 303)

    def test_new_reflection_draft_prevents_canceling_the_destination(self):
        b = self.create_plan(DAY_B, self.second_editor, "冬の制作")
        self.approve_plan(self.a, self.editor)
        request = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="move", resolution="withdraw",
                                      reason="行事日を変更する", cancel_reason="重複して作成した")
        saved = self.post(self.second_editor, self.plan_path(b) + "/reflection/draft",
                          expected_target_date=DAY_B, reflection_body="実施した活動の振り返り", reflection_version=0)
        self.assertEqual(saved.status_code, 200, saved.text)
        before = (self.state(self.a), self.state(b))
        self.assertEqual(self.post(self.manager, request + "/approve").status_code, 409)
        self.assertEqual((self.state(self.a), self.state(b)), before)
        self.assertIn("実施した活動の振り返り", self.get(self.second_editor, self.plan_path(b)).text)

    def test_review_history_blocks_approval_even_when_the_reflection_is_back_in_draft(self):
        self.approve_plan(self.a, self.editor)
        request = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="move", reason="行事日を変更する")
        with Session(self.engine) as db:
            plan = db.get(PlanDocumentRow, self.a)
            draft = PlanReflectionDraftRow(document_id=self.a, period=-1, values=["修正中の反省"],
                                           version=3, status="draft", updated_by=plan.actor_ref)
            db.add(draft)
            db.flush()
            db.add(PlanReflectionReviewRow(
                document_id=self.a, draft_id=draft.id, draft_version=1, nursery_ref=plan.nursery_ref,
                snapshot={"values": ["取下げ前の反省"]}, status="withdrawn",
                requested_by=plan.actor_ref, requested_by_name=plan.owner_name,
            ))
            db.commit()
        before = self.state(self.a)
        self.assertEqual(self.post(self.manager, request + "/approve").status_code, 409)
        self.assertEqual(self.state(self.a), before)

    def test_execution_change_while_waiting_still_blocks_date_approval(self):
        revision = self.approve_plan(self.a, self.editor)
        request = self.submit_request(self.a, self.editor, target_date=DAY_B, kind="move", reason="行事日を変更する")
        # Simulate an existing record independent of the normal execution form's pending-request guard.
        with Session(self.engine) as db:
            db.add(PlanExecutionChangeRow(
                document_id=self.a, base_revision_id=revision, approval_state_at_change="approved",
                reason_code="weather", impact_level="minor", after_snapshot={"heading": "室内遊び"},
                changed_at=datetime.fromisoformat(DAY_A + "T09:30:00+09:00"), recorded_by="staff",
            ))
            db.commit()
        before = self.state(self.a)
        self.assertEqual(self.post(self.manager, request + "/approve").status_code, 409)
        self.assertEqual(self.state(self.a), before)

    def test_reflection_tab_with_previous_date_cannot_write_after_date_move(self):
        path = self.plan_path(self.a) + "/reflection"
        detail = self.get(self.editor, self.plan_path(self.a))
        self.assertEqual(Inputs(detail.text).values["expected_target_date"], DAY_A)
        self.direct(self.a, self.editor, target_date=EMPTY_DAY, kind="move")
        for endpoint in (path, path + "/draft"):
            result = self.post(self.editor, endpoint, action="draft", reflection_version=0,
                               expected_target_date=DAY_A, reflection_body="移動前の反省")
            self.assertEqual(result.status_code, 409, result.text)
        current = self.get(self.editor, self.plan_path(self.a))
        self.assertEqual(Inputs(current.text).values["expected_target_date"], EMPTY_DAY)
        self.assertNotIn("移動前の反省", current.text)
        valid = self.post(self.editor, path + "/draft", reflection_version=0,
                          expected_target_date=EMPTY_DAY, reflection_body="移動後の反省")
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertIn("移動後の反省", self.get(self.editor, self.plan_path(self.a)).text)

    def test_execution_record_blocks_move_even_before_asking_for_reopening(self):
        self.approve_plan(self.a, self.editor)
        response = self.post(self.editor, self.plan_path(self.a) + "/execution-changes", reason_code="weather",
                             impact_level="minor", changed_at=DAY_A + "T09:30", after_heading="室内遊び",
                             after_details="遊戯室に場所を変えた")
        self.assertEqual(response.status_code, 303, response.text)
        before = self.state(self.a)
        for user in (self.editor, self.manager):
            blocked = self.date_change(self.a, user, target_date=EMPTY_DAY, kind="move", reason="予定変更")
            self.assertGreaterEqual(blocked.status_code, 400)
            self.assertIn("実施変更", blocked.text)
        self.assertEqual(self.state(self.a), before)

    def test_view_only_other_nursery_and_csrf_cannot_change_date(self):
        before = self.state(self.a)
        fields = dict(target_date=EMPTY_DAY, kind="move")
        self.assertEqual(self.date_change(self.a, self.viewer, **fields).status_code, 403)
        with patch.dict(os.environ, {"HOIKU_NURSERY_REF": "別の施設"}):
            self.assertEqual(self.date_change(self.a, self.manager, **fields).status_code, 404)

        app = FastAPI(dependencies=[Depends(verify_csrf)])
        app.add_middleware(CsrfTokenMiddleware)
        app.include_router(documents_router, prefix="/plans")
        app.dependency_overrides.update(self.app.dependency_overrides)
        path = self.plan_path(self.a) + "/date-change"
        with patch.dict(os.environ, {"HOIKUICT_CSRF_ENFORCE": "1"}), TestClient(app) as client:
            client.cookies.update(self.editor)
            page = client.get(path)
            self.assertEqual(page.status_code, 200, page.text)
            csrf = Inputs(page.text).values.get("csrf_token")
            self.assertTrue(csrf)
            self.assertEqual(csrf, client.cookies.get(CSRF_COOKIE_NAME))
            self.assertEqual(client.post(path, data={"intent": "preview", **fields}).status_code, 403)
            preview = client.post(path, data={"intent": "preview", "csrf_token": csrf, **fields})
            self.assertEqual(preview.status_code, 200, preview.text)
            token = Inputs(preview.text).values["token"]
            self.assertEqual(client.post(path, data={"intent": "apply", "token": token, **fields}).status_code, 403)
        self.assertEqual(self.state(self.a), before)

    def test_manager_date_change_decision_requires_csrf(self):
        self.approve_plan(self.a, self.editor)
        path = self.submit_request(self.a, self.editor, target_date=EMPTY_DAY, kind="move", reason="日程変更")
        original = self.state(self.a)
        app = FastAPI(dependencies=[Depends(verify_csrf)])
        app.add_middleware(CsrfTokenMiddleware)
        app.include_router(documents_router, prefix="/plans")
        app.dependency_overrides.update(self.app.dependency_overrides)
        with patch.dict(os.environ, {"HOIKUICT_CSRF_ENFORCE": "1"}), TestClient(app) as client:
            client.cookies.update(self.manager)
            result = client.get(path)
            self.assertEqual(result.status_code, 200, result.text)
            csrf = Inputs(result.text).values["csrf_token"]
            self.assertEqual(client.post(path + "/approve", follow_redirects=False).status_code, 403)
            self.assertEqual(self.state(self.a), original)
            response = client.post(path + "/approve", data={"csrf_token": csrf}, follow_redirects=False)
            self.assertEqual(response.status_code, 303, response.text)
        self.assert_date(self.a, EMPTY_DAY)
        self.assertEqual(self.state(self.a)["status"], "approved")
