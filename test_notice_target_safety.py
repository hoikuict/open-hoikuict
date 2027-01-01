import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, SQLModel, create_engine, select

from auth import Role
from models import (
    Child,
    ChildStatus,
    Classroom,
    Notice,
    NoticeStatus,
    NoticeTarget,
    NoticeTargetType,
)
import notice_content
from notice_targets import notice_revision
import routers.notices as notices_module
from test_notices import NoticeRouterTests
from testing_helpers import authenticate_mock_staff


class NoticeTargetSafetyTests(unittest.TestCase):
    def setUp(self):
        NoticeRouterTests.setUp(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.upload_root = Path(self.temp.name) / "uploads"
        self.upload_patch = patch.object(
            notice_content, "NOTICE_UPLOAD_ROOT", self.upload_root
        )
        self.upload_patch.start()
        self.addCleanup(self.upload_patch.stop)
        self.seed()

    tearDown = NoticeRouterTests.tearDown

    def seed(self):
        with Session(self.engine) as db:
            db.add(Classroom(id=1, name="さくら組"))
            db.add(Classroom(id=2, name="ひまわり組"))
            db.add(
                Child(
                    id=1,
                    last_name="見本",
                    first_name="あおい",
                    last_name_kana="ミホン",
                    first_name_kana="アオイ",
                    birth_date=date(2022, 1, 1),
                    enrollment_date=date(2025, 4, 1),
                    status=ChildStatus.enrolled,
                    classroom_id=1,
                )
            )
            db.commit()

    def create(self, **changes):
        response = self.client.post(
            "/notices/",
            data={
                "title": "確認用",
                "body": "元の本文",
                "target_type": "classroom",
                "target_classroom_id": "1",
                **changes,
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303, response.text)
        return int(response.headers["location"].split("/")[2])

    def revision(self, nid):
        response = self.client.get(f"/notices/{nid}/preview")
        self.assertEqual(response.status_code, 200, response.text)
        return re.search(r'data-notice-revision="([a-f0-9]+)"', response.text).group(1)

    def post(self, nid, operation, **data):
        data.setdefault("expected_revision", self.revision(nid))
        return self.client.post(
            f"/notices/{nid}/{operation}", data=data, follow_redirects=False
        )

    def snapshot(self, nid):
        with Session(self.engine) as db:
            notice = notices_module._load_notice(db, nid)
            return (
                notice_revision(notice),
                notice.status,
                notice.title,
                notice.body,
                [(t.target_type.value, t.target_value) for t in notice.targets],
                len(notice.workflow_actions),
                len(notice.attachments),
            )

    def test_new_form_has_no_selected_all_and_keeps_inputs(self):
        html = self.client.get("/notices/new").text
        self.assertIn(
            '<option value="" selected>選択してください（必須）</option>', html
        )
        self.assertNotIn('value="all" selected', html)
        for name in [
            "title",
            "body",
            "body_html",
            "attachments",
            "new_image_size",
            "priority",
            "publish_start_at",
            "publish_end_at",
            "target_type",
            "target_classroom_id",
            "target_child_id",
        ]:
            self.assertIn(f'name="{name}"', html)

    def test_invalid_new_targets_never_create_notice_or_file(self):
        cases = [
            {},
            {"target_type": ""},
            {"target_type": "clasroom"},
            {"target_type": "classroom"},
            {"target_type": "child"},
            {"target_type": "classroom", "target_classroom_id": "abc"},
            {"target_type": "child", "target_child_id": "abc"},
            {"target_type": "classroom", "target_classroom_id": "999"},
            {"target_type": "child", "target_child_id": "999"},
            {"target_type": "child", "target_child_id": "-1"},
        ]
        for target in cases:
            with self.subTest(target=target):
                r = self.client.post(
                    "/notices/",
                    data={"title": "未保存", "body": "保持する本文", **target},
                    files={
                        "attachments": (
                            "見本.pdf",
                            b"%PDF-1.4\nmock",
                            "application/pdf",
                        )
                    },
                    follow_redirects=False,
                )
                self.assertEqual(r.status_code, 400, r.text)
                self.assertTrue(
                    r.json()["detail"]["errors"][0]["field"].startswith("target_")
                )
                with Session(self.engine) as db:
                    self.assertEqual(db.exec(select(Notice)).all(), [])
                    self.assertEqual(db.exec(select(NoticeTarget)).all(), [])
                self.assertEqual(list(self.upload_root.glob("*")), [])

    def test_each_explicit_target_can_be_saved_and_previewed(self):
        for data, label, target in [
            ({"target_type": "all"}, "全保護者", ("all", None)),
            (
                {"target_type": "classroom", "target_classroom_id": "2"},
                "クラス：ひまわり組",
                ("classroom", "2"),
            ),
            (
                {"target_type": "child", "target_child_id": "1"},
                "園児：見本 あおい",
                ("child", "1"),
            ),
        ]:
            nid = self.create(**data)
            self.assertEqual(self.snapshot(nid)[4], [target])
            self.assertIn(label, self.client.get(f"/notices/{nid}/preview").text)
            self.assertEqual(self.snapshot(nid)[1], NoticeStatus.draft)

    def test_invalid_update_keeps_saved_content_target_and_attachments(self):
        nid = self.create()
        before = self.snapshot(nid)
        for data in [
            {"target_type": "classroom"},
            {"target_type": "child", "target_child_id": "999"},
            {"target_type": "unknown"},
            {"target_type": ""},
        ]:
            r = self.client.post(
                f"/notices/{nid}/edit",
                data={
                    "title": "保存してはいけない",
                    "body": "変更本文",
                    "expected_revision": self.revision(nid),
                    **data,
                },
                files={
                    "attachments": ("見本.pdf", b"%PDF-1.4\nmock", "application/pdf")
                },
                follow_redirects=False,
            )
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(before, self.snapshot(nid))
            self.assertEqual(list(self.upload_root.glob("*")), [])

    def test_upsert_does_not_delete_before_validating(self):
        nid = self.create()
        with Session(self.engine) as db:
            n = notices_module._load_notice(db, nid)
            with self.assertRaises(HTTPException) as rejected:
                notices_module._upsert_targets(db, n, NoticeTargetType.child, "", "999")
            self.assertEqual(rejected.exception.status_code, 400)
            db.commit()
        self.assertEqual(self.snapshot(nid)[4], [("classroom", "1")])

    def test_missing_and_invalid_saved_targets_block_submit_and_approval(self):
        authenticate_mock_staff(self.client, role=Role.ADMIN)
        for operation, status in [
            ("submit", NoticeStatus.draft),
            ("approve", NoticeStatus.pending_approval),
        ]:
            for kind, value in [
                (None, None),
                (NoticeTargetType.classroom, ""),
                (NoticeTargetType.child, "999"),
                (NoticeTargetType.classroom, "abc"),
            ]:
                nid = self.create()
                with Session(self.engine) as db:
                    n = notices_module._load_notice(db, nid)
                    n.status = status
                    for t in n.targets:
                        db.delete(t)
                    if kind:
                        db.add(
                            NoticeTarget(
                                notice_id=nid, target_type=kind, target_value=value
                            )
                        )
                    db.add(n)
                    db.commit()
                before = self.snapshot(nid)
                r = self.post(nid, operation)
                self.assertEqual(r.status_code, 400, r.text)
                self.assertEqual(before, self.snapshot(nid))

    def test_deleted_reference_is_checked_again_before_submission_and_approval(self):
        authenticate_mock_staff(self.client, role=Role.ADMIN)
        nid = self.create(target_type="child", target_child_id="1")
        token = self.revision(nid)
        with Session(self.engine) as db:
            db.delete(db.get(Child, 1))
            db.commit()
        self.assertEqual(
            self.post(nid, "submit", expected_revision=token).status_code, 400
        )
        self.assertEqual(self.snapshot(nid)[1], NoticeStatus.draft)
        nid = self.create()
        self.assertEqual(self.post(nid, "submit").status_code, 303)
        token = self.revision(nid)
        with Session(self.engine) as db:
            db.delete(db.get(Classroom, 1))
            db.commit()
        before = self.snapshot(nid)
        self.assertEqual(
            self.post(nid, "approve", expected_revision=token).status_code, 400
        )
        self.assertEqual(before, self.snapshot(nid))

    def test_legacy_all_is_preserved_but_missing_target_requires_choice(self):
        nid = self.create(target_type="all")
        before = self.snapshot(nid)
        self.assertIn(
            'value="all" selected', self.client.get(f"/notices/{nid}/edit").text
        )
        self.assertIn(
            "作成時に意図した対象か", self.client.get(f"/notices/{nid}/preview").text
        )
        self.assertEqual(before, self.snapshot(nid))
        with Session(self.engine) as db:
            for t in db.exec(select(NoticeTarget).where(NoticeTarget.notice_id == nid)):
                db.delete(t)
            db.commit()
        html = self.client.get(f"/notices/{nid}/edit").text
        self.assertIn('value="" selected>選択してください', html)
        self.assertEqual(self.post(nid, "submit").status_code, 400)

    def test_stale_approval_after_cancel_edit_and_resubmit_is_rejected(self):
        authenticate_mock_staff(self.client, role=Role.ADMIN)
        nid = self.create()
        self.assertEqual(self.post(nid, "submit").status_code, 303)
        old = self.revision(nid)
        self.assertEqual(self.post(nid, "cancel-submission").status_code, 303)
        self.assertEqual(
            self.post(
                nid,
                "edit",
                title="新しい版",
                body="確認後に変えた本文",
                target_type="classroom",
                target_classroom_id="2",
            ).status_code,
            303,
        )
        self.assertEqual(self.post(nid, "submit").status_code, 303)
        before = self.snapshot(nid)
        self.assertEqual(
            self.post(nid, "approve", expected_revision=old).status_code, 409
        )
        self.assertEqual(before, self.snapshot(nid))
        self.assertEqual(self.post(nid, "approve").status_code, 303)
        self.assertEqual(self.snapshot(nid)[4], [("classroom", "2")])

    def test_stale_editor_cannot_overwrite_newer_target_or_leave_upload(self):
        nid = self.create()
        old = self.revision(nid)
        self.assertEqual(
            self.post(
                nid,
                "edit",
                title="先の変更",
                body="先の本文",
                target_type="child",
                target_child_id="1",
            ).status_code,
            303,
        )
        before = self.snapshot(nid)
        r = self.client.post(
            f"/notices/{nid}/edit",
            data={
                "title": "後の上書き",
                "body": "後の本文",
                "target_type": "all",
                "expected_revision": old,
            },
            files={"attachments": ("見本.pdf", b"%PDF-1.4\nmock", "application/pdf")},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 409)
        self.assertEqual(before, self.snapshot(nid))
        self.assertEqual(list(self.upload_root.glob("*")), [])

    def test_missing_revision_cannot_mutate_saved_notice(self):
        nid = self.create()
        before = self.snapshot(nid)
        for op, data in [
            ("edit", {"title": "変更", "body": "本文", "target_type": "all"}),
            ("submit", {}),
        ]:
            r = self.client.post(
                f"/notices/{nid}/{op}", data=data, follow_redirects=False
            )
            self.assertEqual(r.status_code, 409)
            self.assertEqual(before, self.snapshot(nid))

    def test_failed_commit_rolls_back_record_and_cleans_new_upload(self):
        nid = self.create()
        before = self.snapshot(nid)
        token = self.revision(nid)
        with patch.object(
            Session, "commit", side_effect=SQLAlchemyError("synthetic failure")
        ):
            r = self.client.post(
                f"/notices/{nid}/edit",
                data={
                    "title": "失敗",
                    "body": "変更",
                    "target_type": "all",
                    "expected_revision": token,
                },
                files={
                    "attachments": ("見本.pdf", b"%PDF-1.4\nmock", "application/pdf")
                },
                follow_redirects=False,
            )
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(before, self.snapshot(nid))
        self.assertEqual(list(self.upload_root.glob("*")), [])

    def test_invalid_file_does_not_change_saved_record(self):
        nid = self.create()
        before = self.snapshot(nid)
        r = self.client.post(
            f"/notices/{nid}/edit",
            data={
                "title": "変更",
                "body": "本文",
                "target_type": "all",
                "expected_revision": self.revision(nid),
            },
            files={"attachments": ("偽.pdf", b"not pdf", "application/pdf")},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(before, self.snapshot(nid))
        self.assertEqual(list(self.upload_root.glob("*")), [])

    def test_rejection_and_cancel_can_recover_invalid_target(self):
        authenticate_mock_staff(self.client, role=Role.ADMIN)
        nid = self.create()
        self.post(nid, "submit")
        with Session(self.engine) as db:
            db.delete(db.get(Classroom, 1))
            db.commit()
        self.assertEqual(self.post(nid, "approve").status_code, 400)
        self.assertEqual(
            self.post(nid, "reject", reason="対象を選び直してください").status_code, 303
        )
        self.assertEqual(
            self.post(
                nid,
                "edit",
                title="修正",
                body="本文",
                target_type="classroom",
                target_classroom_id="2",
            ).status_code,
            303,
        )
        self.assertEqual(self.post(nid, "submit").status_code, 303)
        self.assertEqual(self.post(nid, "cancel-submission").status_code, 303)

    def test_two_concurrent_editors_cannot_both_save_the_same_revision(self):
        self.engine.dispose()
        self.engine = create_engine(
            "sqlite:///" + str(Path(self.temp.name) / "concurrent.sqlite"),
            connect_args={"check_same_thread": False},
        )
        SQLModel.metadata.create_all(self.engine)
        self.seed()
        nid = self.create()
        token = self.revision(nid)

        def edit(label):
            with TestClient(self.app) as client:
                authenticate_mock_staff(client)
                return client.post(
                    f"/notices/{nid}/edit",
                    data={
                        "title": label,
                        "body": label,
                        "target_type": "all",
                        "expected_revision": token,
                    },
                    follow_redirects=False,
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            codes = list(executor.map(edit, ["操作1", "操作2"]))
        self.assertEqual(sorted(codes), [303, 409])
        self.assertIn(self.snapshot(nid)[2], ["操作1", "操作2"])


if __name__ == "__main__":
    unittest.main()
