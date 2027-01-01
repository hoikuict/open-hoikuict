"""Exercise child-record lifecycle through the staff routes and durable snapshots."""
from copy import deepcopy
from datetime import date
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlmodel import Session, select

from auth import Role, StaffUser, get_optional_current_staff_user
from child_records.models import ChildObservationLog
from models import StaffClassroomAssignment, User
from plan_docs.db_models import PlanDocumentAction, PlanDocumentHeadRow, PlanDocumentRow, PlanRevisionRow, PlanReviewNotificationRow
from plan_docs.routers.documents import router
from plan_docs.store import InvalidStatusTransitionError, SqlModelDocumentRepository
import test_child_progress_periods as fixtures


class ChildProgressLifecycleTests(unittest.TestCase):
    set_config = fixtures.ChildProgressPeriodTests.set_config
    form = fixtures.ChildProgressPeriodTests.form
    save = fixtures.ChildProgressPeriodTests.save
    payload = fixtures.ChildProgressPeriodTests.payload
    rows = fixtures.ChildProgressPeriodTests.rows
    log = fixtures.ChildProgressPeriodTests.log

    def setUp(self):
        fixtures.ChildProgressPeriodTests.setUp(self)
        self.app.include_router(router, prefix="/plans")
        self.app.dependency_overrides[get_optional_current_staff_user] = lambda: self.current_user
        self.author = StaffUser(role=Role.CAN_EDIT, name="記入担当", user_id=uuid4())
        self.chief = StaffUser(role=Role.ADMIN, name="確認担当", user_id=uuid4())
        self.reader = StaffUser(role=Role.VIEW_ONLY, name="閲覧職員", user_id=uuid4())
        with Session(self.engine) as db:
            for who in (self.author, self.chief, self.reader):
                db.add(User(id=who.user_id, email=f"{who.user_id}@example.invalid", display_name=who.name, staff_role=who.role.value))
            db.add(StaffClassroomAssignment(staff_user_id=self.author.user_id, classroom_id=self.classroom_id,
                                            starts_on=date(2020, 4, 1)))
            db.commit()
        self.current_user = self.author
        self.log_id = self.log(date(2026, 9, 10), "公開してよい参考記録")
        _, form = self.form()
        response = self.save(form, body_progress_children_overview="友だちと砂遊びを楽しんだ。", source_log_ids=[str(self.log_id)])
        self.assertEqual(response.status_code, 303, response.text)
        self.document_id = self.rows()[0].id
        self.detail_url = f"/plans/documents/{self.document_id}"

    def state(self):
        result = self.client.get(f"/plans/api/documents/{self.document_id}")
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def post(self, who, suffix, **data):
        self.current_user = who
        if "lock_version" not in data:
            data["lock_version"] = self.state()["lock_version"]
        return self.client.post(self.detail_url + suffix, data=data, headers={"Accept":"application/json"}, follow_redirects=False)

    def transition(self, who, status, **data):
        result = self.post(who, "/status", status=status, **data)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def approve(self):
        self.transition(self.author, "in_review")
        self.transition(self.chief, "approved", comment="承認時のコメント")
        return self.state()["approved_revision_id"]

    def reopen(self):
        result = self.post(self.chief, "/reopen", reason="具体的なやりとりを追記するため")
        self.assertEqual(result.status_code, 200, result.text)

    def revision(self, revision_id):
        with Session(self.engine) as db:
            return deepcopy(db.get(PlanRevisionRow, revision_id).snapshot)

    def snapshot(self):
        with Session(self.engine) as db:
            return {model.__tablename__: [r.model_dump(mode="json") for r in db.exec(select(model).order_by(model.id)).all()]
                    for model in (PlanDocumentRow, PlanDocumentHeadRow, PlanRevisionRow, PlanDocumentAction, PlanReviewNotificationRow)}

    def notices(self, user):
        with Session(self.engine) as db:
            return db.exec(select(PlanReviewNotificationRow).where(
                PlanReviewNotificationRow.document_id == self.document_id,
                PlanReviewNotificationRow.recipient_user_id == user.user_id,
                PlanReviewNotificationRow.resolved_at.is_(None),
            ).order_by(PlanReviewNotificationRow.id)).all()

    def test_full_flow_retains_approved_body_sources_names_and_history(self):
        first = self.approve()
        original = self.revision(first)
        self.reopen()
        self.assertEqual(self.state()["status_label"], "修正中・再承認が必要")
        self.assertEqual(self.notices(self.author)[-1].decision_status, "reopened")
        self.current_user = self.author
        for url in (self.detail_url, self.url, "/child-records/progress?target_month=2026-09", "/plans/documents/"):
            self.assertIn("修正中・再承認が必要", self.client.get(url).text)
        _, form = self.form(document_id=self.document_id)
        new_log = self.log(date(2026, 9, 15), "追加の参考記録")
        saved = self.save(form, body_progress_children_overview="友だちにカップを渡して返事を待った。", source_log_ids=[str(new_log)], continue_url=self.detail_url)
        self.assertEqual(saved.status_code, 303, saved.text)
        self.assertEqual(saved.headers["location"], self.detail_url)
        self.assertFalse(self.notices(self.chief))
        self.assertEqual(self.state()["approved_revision_id"], first)
        self.transition(self.author, "in_review")
        self.assertEqual(self.notices(self.chief)[-1].notification_kind, "reapproval_request")
        detail = self.client.get(self.detail_url).text
        for text in ("再承認待ち", "砂遊び", "カップ", "2026/09/10", "2026/09/15"):
            self.assertIn(text, detail)
        self.transition(self.chief, "approved", comment="追記を確認")
        self.assertEqual(self.notices(self.author)[-1].decision_status, "reapproved")
        self.assertFalse(self.notices(self.chief))
        self.assertNotEqual(self.state()["approved_revision_id"], first)
        self.assertEqual(self.revision(first), original)
        with Session(self.engine) as db:
            action = db.exec(select(PlanDocumentAction).where(PlanDocumentAction.action == "repair_saved")).one()
            self.assertEqual(action.actor_name, self.author.name)
            self.assertEqual(db.get(PlanDocumentRow, self.document_id).owner_name, self.author.name)
        self.reopen()
        self.transition(self.author, "in_review")
        self.transition(self.chief, "approved")
        self.assertEqual(self.revision(first), original)

    def test_withdrawal_and_rejection_stay_in_repair_cycle(self):
        approved = self.approve()
        self.reopen()
        self.transition(self.author, "in_review")
        self.transition(self.author, "draft")
        self.assertEqual(self.state()["status_label"], "修正中・再承認が必要")
        self.assertEqual(self.notices(self.chief)[-1].decision_status, "reapproval_withdrawn")
        self.transition(self.author, "in_review")
        self.transition(self.chief, "rejected", comment="家庭との共有を確認してください")
        self.assertEqual(self.state()["approved_revision_id"], approved)
        detail = self.client.get(self.detail_url).text
        self.assertIn("修正中・再承認が必要", detail)
        self.assertIn("家庭との共有を確認してください", detail)
        self.assertIn("具体的なやりとりを追記するため", detail)

    def test_archive_restore_each_supported_state_and_repeated_cycles(self):
        for expected in ("draft", "rejected", "approved", "repair_draft", "repair_rejected"):
            if expected == "rejected":
                self.transition(self.author, "in_review")
                self.transition(self.chief, "rejected", comment="確認")
            elif expected == "approved":
                self.approve()
            elif expected == "repair_draft":
                self.reopen()
            elif expected == "repair_rejected":
                self.transition(self.author, "in_review")
                self.transition(self.chief, "rejected", comment="再確認")
            before = self.state()
            self.transition(self.chief, "archived")
            self.assertIn("アーカイブを取り消す", self.client.get(self.detail_url).text)
            with Session(self.engine) as db:
                count = len(db.exec(select(PlanReviewNotificationRow)).all())
            result = self.post(self.chief, "/restore")
            self.assertEqual(result.status_code, 200, result.text)
            after = self.state()
            for name in ("status", "status_label", "sections", "approved_revision_id", "review_revision_id", "owner_name", "created_at"):
                self.assertEqual(after[name], before[name], (expected, name))
            with Session(self.engine) as db:
                self.assertEqual(len(db.exec(select(PlanReviewNotificationRow)).all()), count)

    def test_unknown_or_conflicting_legacy_archive_is_not_guessed(self):
        self.transition(self.chief, "archived")
        with Session(self.engine) as db:
            action = db.exec(select(PlanDocumentAction)).one()
            action.revision_id = None
            db.add(action)
            db.commit()
        before = self.snapshot()
        self.assertNotIn('action="' + self.detail_url + '/restore"', self.client.get(self.detail_url).text)
        result = self.post(self.chief, "/restore")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_legacy_approved_action_can_prove_restore_state(self):
        approved_id = self.approve()
        original = self.revision(approved_id)
        self.transition(self.chief, "archived")
        with Session(self.engine) as db:
            action = db.exec(select(PlanDocumentAction).where(PlanDocumentAction.action == "archived")).one()
            action.revision_id = None
            db.add(action)
            db.commit()
        self.assertEqual(self.post(self.chief, "/restore").status_code, 200)
        self.assertEqual(self.state()["status"], "approved")
        self.assertEqual(self.revision(approved_id), original)

    def test_archive_revision_must_be_valid_evidence_for_this_document(self):
        self.approve()
        self.transition(self.chief, "archived")
        with Session(self.engine) as db:
            archive = db.exec(select(PlanDocumentAction).where(PlanDocumentAction.action == "archived")).one()
            original_id = archive.revision_id
            archive.revision_id = 999999
            db.add(archive)
            db.commit()
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/restore").status_code, 409)
        self.assertEqual(self.snapshot(), before)
        with Session(self.engine) as db:
            archive = db.exec(select(PlanDocumentAction).where(PlanDocumentAction.action == "archived")).one()
            archive.revision_id = original_id
            revision = db.get(PlanRevisionRow, original_id)
            snapshot = deepcopy(revision.snapshot)
            snapshot['document_type'] = 'daily_plan'
            revision.snapshot = snapshot
            db.add_all([archive, revision])
            db.commit()
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/restore").status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_legacy_approved_without_head_snapshot_is_frozen_on_restore(self):
        self.approve()
        self.transition(self.chief, "archived")
        with Session(self.engine) as db:
            head = db.exec(select(PlanDocumentHeadRow)).one()
            head.approved_revision_id = None
            db.add(head)
            for action in db.exec(select(PlanDocumentAction)).all():
                action.revision_id = None
                db.add(action)
            db.commit()
        self.assertEqual(self.post(self.chief, "/restore").status_code, 200)
        self.assertEqual(self.state()["status"], "approved")
        approved = self.state()["approved_revision_id"]
        original = self.revision(approved)
        self.reopen()
        self.assertEqual(self.revision(approved), original)

    def test_reason_recipient_and_stale_errors_have_no_side_effects(self):
        self.approve()
        before = self.snapshot()
        for reason in ("", "   ", "あ" * 501):
            result = self.post(self.chief, "/reopen", reason=reason)
            self.assertEqual(result.status_code, 422, result.text)
            self.assertEqual(self.snapshot(), before)
        with Session(self.engine) as db:
            creator = db.get(User, self.author.user_id)
            creator.is_active = False
            db.add(creator)
            db.commit()
        result = self.post(self.chief, "/reopen", reason="訂正")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.snapshot(), before)
        with Session(self.engine) as db:
            creator = db.get(User, self.author.user_id)
            creator.is_active = True
            db.add(creator)
            db.commit()
        old_lock = self.state()["lock_version"]
        self.reopen()
        before = self.snapshot()
        result = self.post(self.chief, "/reopen", reason="二重送信", lock_version=old_lock)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_forbidden_and_cross_nursery_actions_cannot_mutate(self):
        self.approve()
        for who in (self.author, self.reader):
            before = self.snapshot()
            self.assertEqual(self.post(who, "/reopen", reason="訂正").status_code, 403)
            self.assertEqual(self.post(who, "/status", status="archived").status_code, 403)
            self.assertEqual(self.snapshot(), before)
        self.transition(self.chief, "archived")
        for who in (self.author, self.reader):
            before = self.snapshot()
            self.assertEqual(self.post(who, "/restore").status_code, 403)
            self.assertEqual(self.snapshot(), before)
        lock = self.state()["lock_version"]
        with Session(self.engine) as db:
            row = db.get(PlanDocumentRow, self.document_id)
            row.nursery_ref = "別の施設"
            db.add(row)
            db.commit()
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/restore", lock_version=lock).status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_raw_status_cannot_bypass_restore_and_double_restore_is_rejected(self):
        self.approve()
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/status", status="draft").status_code, 409)
        self.assertEqual(self.snapshot(), before)
        self.transition(self.chief, "archived")
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/status", status="approved").status_code, 409)
        self.assertEqual(self.post(self.chief, "/reopen", reason="訂正").status_code, 409)
        self.assertEqual(self.snapshot(), before)
        old_lock = self.state()["lock_version"]
        self.assertEqual(self.post(self.chief, "/restore").status_code, 200)
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/restore", lock_version=old_lock).status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_no_reviewer_or_missing_body_does_not_submit(self):
        self.approve()
        self.reopen()
        with Session(self.engine) as db:
            chief = db.get(User, self.chief.user_id)
            chief.is_active = False
            db.add(chief)
            db.commit()
        before = self.snapshot()
        self.assertEqual(self.post(self.author, "/status", status="in_review").status_code, 409)
        self.assertEqual(self.snapshot(), before)
        with Session(self.engine) as db:
            row = db.get(PlanDocumentRow, self.document_id)
            sections = deepcopy(row.sections)
            sections[0]["body"] = ""
            row.sections = sections
            db.add(row)
            db.commit()
        before = self.snapshot()
        self.assertEqual(self.post(self.author, "/status", status="in_review").status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_other_authorized_editor_can_repair_but_unassigned_staff_cannot(self):
        self.approve()
        self.reopen()
        self.current_user = self.chief
        _, form = self.form(document_id=self.document_id)
        self.assertEqual(self.save(form, body_progress_children_overview="管理者が訂正").status_code, 303)
        self.assertEqual(self.state()["owner_name"], self.author.name)
        self.current_user = StaffUser(role=Role.CAN_EDIT, name="担当外", user_id=uuid4())
        self.assertEqual(self.client.get(self.detail_url + "/edit").status_code, 403)
        before = self.snapshot()
        self.assertEqual(self.save(form).status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_edit_conflict_preserves_input_and_repository_rejects_locked_body(self):
        self.current_user = self.author
        _, form = self.form(document_id=self.document_id)
        self.approve()
        before = self.snapshot()
        self.current_user = self.author
        failed = self.save(form, body_progress_children_overview="保持する入力", source_log_ids=[str(self.log_id)])
        self.assertEqual(failed.status_code, 409)
        self.assertIn("保持する入力", failed.text)
        self.assertIn(str(self.log_id), fixtures.FormInputs(failed.text).checked)
        with Session(self.engine) as db:
            repo = SqlModelDocumentRepository(db)
            with self.assertRaises(InvalidStatusTransitionError):
                repo.update_document(self.document_id, title="変更", owner_name="変更", confirmation_items=[],
                    section_updates={}, actor_ref=f"staff:{self.author.user_id}", expected_lock_version=self.state()["lock_version"])
        self.assertEqual(self.snapshot(), before)

    def test_history_does_not_disclose_private_source_details(self):
        self.approve()
        self.reopen()
        with Session(self.engine) as db:
            log = db.get(ChildObservationLog, self.log_id)
            log.visibility = "private"
            log.created_by = str(uuid4())
            log.child_state = "表示してはいけない本文"
            db.add(log)
            db.commit()
        self.current_user = self.author
        detail = self.client.get(self.detail_url).text
        self.assertNotIn("表示してはいけない本文", detail)
        self.assertIn("現在は閲覧できない記録", detail)

    def test_restore_never_affects_other_document_types(self):
        self.transition(self.chief, "archived")
        lock = self.state()["lock_version"]
        with Session(self.engine) as db:
            row = db.get(PlanDocumentRow, self.document_id)
            row.document_type = "daily_plan"
            db.add(row)
            db.commit()
        before = self.snapshot()
        self.assertEqual(self.post(self.chief, "/restore", lock_version=lock).status_code, 404)
        self.assertEqual(self.snapshot(), before)

    def test_body_and_lock_token_are_read_in_same_order(self):
        self.approve()
        self.reopen()
        self.current_user = self.author
        old_lock = self.state()["lock_version"]
        original = SqlModelDocumentRepository.get
        called = False

        def racing_get(repo, document_id):
            nonlocal called
            doc = original(repo, document_id)
            if not called:
                called = True
                repo.update_document(document_id, title=doc.title, owner_name=doc.owner_name,
                    confirmation_items=doc.confirmation_items, section_updates={"progress_children_overview":{"body":"他の職員が先に保存"}},
                    actor_ref=f"staff:{self.chief.user_id}", expected_lock_version=old_lock)
            return doc

        with patch.object(SqlModelDocumentRepository, "get", racing_get):
            _, form = self.form(document_id=self.document_id)
        self.assertEqual(int(form.values["lock_version"]), old_lock)
        before = self.snapshot()
        self.assertEqual(self.save(form).status_code, 409)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
