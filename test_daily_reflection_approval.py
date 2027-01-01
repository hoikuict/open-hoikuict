"""Daily reflection date gates and approval cancellation through staff HTTP routes."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from lxml import html
from sqlmodel import Session, select

import test_reflection_reviews as fixtures
from models import User
from plan_docs.contracts import DocumentStatus, DocumentType, Role
from plan_docs.db_models import (
    PlanDailyReflectionRow, PlanDocumentRow, PlanReflectionApprovalCancellationRow as Cancellation,
    PlanReflectionDraftRow as Draft, PlanReflectionNotificationRow as Notification,
    PlanReflectionReviewRow as Review,
)
from plan_docs.models import PlanDocument
from plan_docs.services.reflection_reminders import list_reminders
from plan_docs.store import SqlModelDocumentRepository


TARGET = "2026-12-13"
BEFORE = datetime(2026, 12, 12, 14, 59, tzinfo=timezone.utc)  # 23:59 JST
AT = BEFORE + timedelta(minutes=1)  # 00:00 JST, still Dec 12 in UTC
BEFORE_TEXT = "木の実を見比べ、気づいたことを順番に話した。"
AFTER_TEXT = "木の実の色と形を比べた。次回は観察カードも用意する。"
CANCEL_REASON = "実際の保育の様子がわかるよう観察場面を追記してください。"


class DailyReflectionApprovalTests(unittest.TestCase):
    tearDown = fixtures.ReflectionReviewTests.tearDown
    actors = fixtures.ReflectionReviewTests.actors
    post = fixtures.ReflectionReviewTests.post
    saved_period = fixtures.ReflectionReviewTests.saved_period

    def setUp(self):
        fixtures.ReflectionReviewTests.setUp(self)
        self.actors()
        self.clock = self.enterContext(patch("time_utils.utc_now", return_value=AT))
        with Session(self.engine) as session:
            other = User(email="other-reflection-editor@example.invalid", display_name="別の編集職員", staff_role="can_edit")
            session.add(other)
            session.flush()
            self.other_editor = replace(self.editor, actor_ref=f"staff:{other.id}", user_id=other.id, name=other.display_name)
            repo = SqlModelDocumentRepository(session)
            doc = repo.create(PlanDocument(
                id=0, document_type=DocumentType.DAILY_PLAN, status=DocumentStatus.APPROVED,
                title=f"{TARGET} 日案（A組）", nursery_ref=self.editor.nursery_ref,
                classroom_ref="A組", actor_ref=self.editor.actor_ref, owner_name=self.editor.name,
                sections=[], target_date=TARGET,
            ))
            self.document_id = doc.id
            self.plan_before = repo.head(doc.id).model_dump()
        self.detail = f"/plans/documents/{self.document_id}"
        self.confirm = self.detail + "/reflections/-1/confirm"
        self.request = self.detail + "/reflections/-1/request"

    def get(self, url, status=200):
        response = self.client.get(url, follow_redirects=False)
        self.assertEqual(response.status_code, status, response.text)
        return response

    def save_reflection(self, *, version=0, body=BEFORE_TEXT):
        return self.saved_period(self.document_id, period=-1, version=version, values=[body]).json()["-1"]

    def draft(self):
        with Session(self.engine) as session:
            row = session.exec(select(Draft).where(Draft.document_id == self.document_id)).one()
            return row.model_dump()

    def reviews(self):
        with Session(self.engine) as session:
            return [row.model_dump() for row in session.exec(select(Review).order_by(Review.id))]

    def notifications(self):
        with Session(self.engine) as session:
            return [row.model_dump() for row in session.exec(select(Notification).order_by(Notification.id))]

    def cancellations(self):
        with Session(self.engine) as session:
            return [row.model_dump() for row in session.exec(select(Cancellation).order_by(Cancellation.id))]

    def assert_plan_unchanged(self):
        with Session(self.engine) as session:
            self.assertEqual(session.get(PlanDocumentRow, self.document_id).status, "approved")
            self.assertEqual(SqlModelDocumentRepository(session).head(self.document_id).model_dump(), self.plan_before)

    def pending_review(self):
        self.user = self.editor
        draft = self.save_reflection()
        return self.post(self.request, 303, data={"version": draft["version"]}).headers["location"]

    def approved_review(self):
        url = self.pending_review()
        self.user = self.admin
        self.post(url, 303, data={"action": "approve", "comment": "承認時の判断を保持"})
        return url

    def cancel(self, url, *, reason=CANCEL_REASON, status=303):
        return self.post(url, status, data={"action": "cancel_approval", "reason": reason})

    def test_early_day_saves_a_draft_but_blocks_every_submission_until_midnight_jst(self):
        self.clock.return_value = BEFORE
        page = html.fromstring(self.get(self.detail).text)
        self.assertTrue(page.xpath('//*[@id="daily-reflection-form"]//textarea[@name="reflection_body"]'))
        self.assertTrue(page.xpath('//*[@id="daily-reflection-form"]//button[@value="draft" and not(@disabled)]'))
        self.assertFalse(page.xpath('//*[@id="daily-reflection-form"]//button[@value="submit" and not(@disabled)]'))
        self.assertIn(TARGET, page.text_content())

        # Exercise both the on-page autosave and manual fallback instead of only the JSON route.
        form = dict(reflection_body=BEFORE_TEXT, expected_target_date=TARGET, reflection_version=0)
        self.post(self.detail + "/reflection/draft", 200, data=form)
        draft = self.draft()
        self.assertEqual((draft["values"], draft["status"]), ([BEFORE_TEXT], "draft"))
        form["reflection_version"] = draft["version"]
        self.post(self.detail + "/reflection", 303, data={**form, "action": "draft"})
        preserved = self.draft()

        blocked_confirmation = self.get(self.confirm)
        self.assertIn(BEFORE_TEXT, blocked_confirmation.text)
        tree = html.fromstring(blocked_confirmation.text)
        self.assertFalse(tree.xpath(f'//form[@action="{self.request}"]//button[not(@disabled)]'))
        self.post(self.detail + "/reflection", 409, data={**form, "action": "submit"})
        self.post(self.request, 409, data={"version": preserved["version"]})
        self.assertEqual(self.draft(), preserved)
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.notifications(), [])

        self.clock.return_value = AT
        self.assertEqual(self.draft(), preserved)
        allowed = self.post(self.detail + "/reflection", 303, data={**form, "action": "submit"})
        self.assertEqual(allowed.headers["location"], self.confirm)
        confirm_page = html.fromstring(self.get(self.confirm).text)
        self.assertIn(BEFORE_TEXT, confirm_page.text_content())
        self.assertTrue(confirm_page.xpath(f'//form[@action="{self.request}"]//button[not(@disabled)]'))
        review = self.post(self.request, 303, data={"version": preserved["version"]})
        self.assertTrue(review.headers["location"].startswith("/plans/reflection-reviews/"))
        self.assertEqual(self.draft()["status"], "pending")
        notes = self.notifications()
        self.assertEqual([(row["kind"], row["recipient_user_id"]) for row in notes], [("review_request", self.admin.user_id)])

    def test_final_request_revalidates_a_confirmation_opened_on_the_target_day(self):
        draft = self.save_reflection()
        self.assertIn(BEFORE_TEXT, self.get(self.confirm).text)
        self.clock.return_value = BEFORE
        self.post(self.request, 409, data={"version": draft["version"]})
        self.assertEqual(self.draft()["values"], [BEFORE_TEXT])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.notifications(), [])
        self.clock.return_value = AT + timedelta(days=2)
        self.post(self.request, 303, data={"version": draft["version"]})
        self.assertEqual(self.draft()["status"], "pending")

    def test_legacy_future_pending_cannot_be_approved_but_can_be_returned(self):
        url = self.pending_review()
        self.clock.return_value = BEFORE
        self.user = self.admin
        pending = html.fromstring(self.get(url).text)
        self.assertFalse(pending.xpath('//button[@value="approve" and not(@disabled)]'))
        self.assertTrue(pending.xpath('//button[@value="return" and not(@disabled)]'))
        self.assertTrue(pending.xpath('//button[@value="withdraw" and not(@disabled)]'))
        before = (self.draft(), self.reviews(), self.notifications())
        self.post(url, 409, data={"action": "approve"})
        self.assertEqual((self.draft(), self.reviews(), self.notifications()), before)
        self.post(url, 303, data={"action": "return", "comment": "当日の記録を確認してください"})
        self.assertEqual(self.draft()["status"], "returned")
        self.assertEqual(self.reviews()[0]["status"], "returned")
        self.assert_plan_unchanged()

    def test_legacy_future_pending_is_approvable_at_midnight(self):
        url = self.pending_review()
        self.user = self.admin
        self.clock.return_value = BEFORE
        self.post(url, 409, data={"action": "approve"})
        self.clock.return_value = AT
        self.assertTrue(html.fromstring(self.get(url).text).xpath('//button[@value="approve" and not(@disabled)]'))
        self.post(url, 303, data={"action": "approve"})
        self.assertEqual(self.draft()["status"], "approved")

    def test_cancel_requires_manager_scope_and_reason_and_retains_immutable_approval(self):
        url = self.approved_review()
        old_review, = self.reviews()
        before = self.draft()
        notes_before = self.notifications()

        for actor in (self.editor, self.other_editor, replace(self.editor, role=Role.VIEW_ONLY)):
            self.user = actor
            page = html.fromstring(self.get(url).text)
            self.assertFalse(page.xpath('//button[@value="cancel_approval" or @value="revise"]'))
            self.cancel(url, status=403)
            self.post(url, 403, data={"action": "revise"})
        self.user = replace(self.editor, classroom_refs=("B組",))
        self.get(url, 403)
        self.user = replace(self.admin, nursery_ref="別園")
        self.cancel(url, status=404)

        self.user = self.admin
        manager = html.fromstring(self.get(url).text)
        self.assertTrue(manager.xpath('//button[@value="cancel_approval"]'))
        self.post(url, 403, data={"action": "revise"})
        self.post(url, 409, data={"action": "withdraw"})
        for invalid in ("", " 　", "長" * 401):
            with self.subTest(reason_length=len(invalid)):
                rejected = self.cancel(url, reason=invalid, status=422)
                self.assertIn("理由", rejected.text)
        self.assertEqual((self.draft(), self.reviews()), (before, [old_review]))
        self.assertEqual(self.notifications(), notes_before)
        self.assertEqual(self.cancellations(), [])

        result = self.cancel(url, reason="  " + CANCEL_REASON + "  ")
        self.assertEqual(result.headers["location"], url)
        event, = self.cancellations()
        self.assertEqual(event["review_id"], old_review["id"])
        self.assertEqual(event["reason"], CANCEL_REASON)
        self.assertEqual(event["actor_ref"], self.admin.actor_ref)
        self.assertEqual(event["actor_name"], self.admin.name)
        self.assertIsNotNone(event["canceled_at"])
        self.assertEqual(self.reviews(), [old_review])
        self.assertEqual((self.draft()["status"], self.draft()["values"]), ("draft", [BEFORE_TEXT]))
        self.assertEqual(self.draft()["version"], before["version"] + 1)
        self.assert_plan_unchanged()

        revising = html.fromstring(self.get(url).text)
        self.assertIn(CANCEL_REASON, revising.text_content())
        self.assertIn(BEFORE_TEXT, revising.text_content())
        self.assertIn("承認時の判断を保持", revising.text_content())
        self.assertFalse(revising.xpath('//button[@value="cancel_approval"]'))
        cancellation_notes = [note for note in self.notifications() if note["kind"] == "approval_canceled"]
        notice, = cancellation_notes
        self.assertEqual((notice["review_id"], notice["recipient_user_id"]), (old_review["id"], self.editor.user_id))
        with Session(self.engine) as session:
            mirror = session.exec(select(PlanDailyReflectionRow).where(PlanDailyReflectionRow.document_id == self.document_id)).one()
            self.assertEqual((mirror.status, mirror.body, mirror.submitted_at), ("draft", BEFORE_TEXT, None))
            reminders = list_reminders(session, staff_user_id=self.admin.user_id, nursery_ref=self.admin.nursery_ref, now=AT)
            self.assertTrue(any(item["document_id"] == self.document_id and item["resubmit"] for item in reminders))
        self.user = self.editor
        opened = self.post(f"/plans/reflection-notifications/{notice['id']}/open", 303)
        self.assertEqual(opened.headers["location"], self.detail + "#daily-reflection-heading")
        restored = html.fromstring(self.get(opened.headers["location"]).text)
        self.assertIn(BEFORE_TEXT, restored.xpath('//textarea[@name="reflection_body"]')[0].text_content())
        self.assertIn("再提出", restored.text_content())

    def test_canceled_review_reopens_a_new_version_and_cannot_be_applied_twice(self):
        first_review_url = self.approved_review()
        first_review, = self.reviews()
        self.cancel(first_review_url)
        first_event, = self.cancellations()
        notifications_after_cancel = self.notifications()
        reopened = self.draft()
        self.cancel(first_review_url, reason="後から差し替えようとした取消理由", status=409)
        self.assertEqual(self.cancellations(), [first_event])
        self.assertEqual(self.notifications(), notifications_after_cancel)
        self.assertEqual(self.draft(), reopened)

        self.user = self.editor
        changed = self.save_reflection(version=reopened["version"], body=AFTER_TEXT)
        confirm_page = self.get(self.confirm)
        self.assertIn(AFTER_TEXT, confirm_page.text)
        resend = self.post(self.request, 303, data={"version": changed["version"]})
        second_review_url = resend.headers["location"]
        self.assertNotEqual(first_review_url, second_review_url)

        self.user = self.admin
        comparison = html.fromstring(self.get(second_review_url).text)
        self.assertIn(BEFORE_TEXT, comparison.text_content())
        self.assertIn(AFTER_TEXT, comparison.text_content())
        self.assertTrue(comparison.xpath(f'//a[@href="{first_review_url}"]'))
        self.cancel(first_review_url, status=409)
        self.assertEqual(self.cancellations(), [first_event])
        self.post(second_review_url, 303, data={"action": "approve", "comment": "再承認後の判断"})
        old, new = self.reviews()
        self.assertEqual(old, first_review)
        self.assertEqual((new["status"], new["snapshot"]["values"]), ("approved", [AFTER_TEXT]))
        self.assertEqual(self.draft()["status"], "approved")
        history = self.get(first_review_url)
        self.assertIn(BEFORE_TEXT, history.text)
        self.assertIn(CANCEL_REASON, history.text)
        self.assert_plan_unchanged()

    def test_legacy_future_approval_is_preserved_until_manager_cancels_and_cannot_be_resubmitted_early(self):
        approved = self.approved_review()
        review, = self.reviews()
        self.clock.return_value = BEFORE
        self.assertIn("承認済み", self.get(approved).text)
        self.assertEqual(self.cancellations(), [])
        self.assertEqual(self.draft()["status"], "approved")
        self.cancel(approved)
        self.assertEqual(self.reviews(), [review])
        self.user = self.editor
        draft = self.save_reflection(version=self.draft()["version"], body=AFTER_TEXT)
        self.post(self.request, 409, data={"version": draft["version"]})
        self.assertEqual(self.draft()["values"], [AFTER_TEXT])
        self.assertEqual(self.reviews(), [review])

    def test_manager_cancel_is_csrf_protected(self):
        approved = self.approved_review()
        previous = self.client.headers.pop("X-CSRF-Token")
        try:
            self.cancel(approved, status=403)
        finally:
            self.client.headers["X-CSRF-Token"] = previous
        self.assertEqual(self.cancellations(), [])
        self.assertEqual(self.draft()["status"], "approved")
