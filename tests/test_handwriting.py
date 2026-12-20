"""Exercise staff, shared and submitted copies without starting the application."""

import base64
import json
import unittest
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from auth import Role, StaffUser, get_current_staff_user
from database import get_session
from handwriting_service import parse_project
from models import DocumentReviewRequest, User
from routers import document_reviews, handwriting


@lru_cache
def png(color, height=1132):
    data = BytesIO()
    with Image.new("RGBA", (1600, height), color) as image:
        image.save(data, "PNG")
    return data.getvalue()


class HandwritingTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(self.engine.dispose)
        event.listen(self.engine, "connect", lambda db, _: db.execute("PRAGMA foreign_keys=ON"))
        SQLModel.metadata.create_all(self.engine)
        self.uploads = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(document_reviews, "UPLOAD_ROOT", self.uploads))

        self.owner = StaffUser(Role.CAN_EDIT, "作者", uuid4())
        self.colleague = StaffUser(Role.CAN_EDIT, "別の職員", uuid4())
        self.admin = StaffUser(Role.ADMIN, "管理者", uuid4())
        self.reader = StaffUser(Role.VIEW_ONLY, "閲覧者", uuid4())
        self.user = self.owner
        with Session(self.engine) as session:
            for user in (self.owner, self.colleague, self.admin, self.reader):
                session.add(
                    User(
                        id=user.user_id,
                        email=f"{user.user_id}@example.invalid",
                        display_name=user.name,
                        staff_role=user.role.value,
                    )
                )
            session.commit()

        def sessions():
            with Session(self.engine) as session:
                yield session

        app = FastAPI()
        app.include_router(handwriting.router)
        app.include_router(document_reviews.router)
        app.dependency_overrides[get_session] = sessions
        app.dependency_overrides[get_current_staff_user] = lambda: self.user
        self.client = self.enterContext(TestClient(app, follow_redirects=False))

    def save(
        self,
        source=None,
        *,
        kind="map",
        action="draft",
        title="公園へ",
        color="red",
        preview=None,
        attachments=(),
        subject="経路の確認",
        expected=200,
    ):
        names = ["地図", "経路"] if kind == "map" else ["用紙", "方眼", "本文"]
        metadata = {
            "title": title,
            "kind": kind,
            "action": action,
            "mm": 10 if kind == "letter" else None,
            "style": "pale" if kind == "map" else None,
            "width": 1600,
            "height": 1132,
            "layers": [{"name": name} for name in names],
        }
        if kind == "letter":
            metadata["layers"][1].update(opacity=0.5, isVisible=False)
        if source:
            metadata.update(id=source["id"], version=source["version"])
        data = {"metadata": json.dumps(metadata)}
        files = [("layers", (f"{name}.png", png(color), "image/png")) for name in names]
        height = 1176 if action == "submit" and kind == "map" else 1132
        if preview is None:
            preview = png(color, height)
        files.append(("preview", ("完成.png", preview, "image/png")))
        if action == "submit":
            data.update(title=subject, body="確認をお願いします")
            files.extend(("attachments", file) for file in attachments)
        response = self.client.post("/handwriting/save", data=data, files=files)
        self.assertEqual(response.status_code, expected, response.text[:300])
        return response.json()

    def library(self):
        response = self.client.get("/handwriting/library")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        return response.json()

    def assert_image(self, path, color, height=1132):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertIn("no-store", response.headers["cache-control"])
        with Image.open(BytesIO(response.content)) as image:
            self.assertEqual(image.size, (1600, height))
            self.assertEqual(image.getpixel((0, 0))[:3], color)

    def test_draft_layers_and_thumbnail_are_private_even_from_admins(self):
        draft = self.save(kind="letter", title="お便り")
        path = f"/handwriting/drafts/{draft['id']}"
        self.assertEqual(draft["version"], 1)
        self.assertIsNone(draft["reviewId"])
        self.assertEqual(self.library()["drafts"][0]["title"], "お便り")
        project = self.client.get(path).json()["project"]
        self.assertEqual([layer["name"] for layer in project["layers"]], ["用紙", "方眼", "本文"])
        self.assertFalse(project["layers"][1]["isVisible"])
        self.assertEqual(project["layers"][1]["opacity"], 0.5)
        url = project["layers"][-1]["image"]
        self.assertTrue(url.startswith("data:image/png;base64,"))
        with Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
            self.assertEqual(image.size, (1600, 1132))
        thumbnail = self.client.get(path + "/thumbnail")
        self.assertEqual(thumbnail.status_code, 200)
        self.assertEqual(thumbnail.headers["content-type"], "image/png")

        for self.user in (self.colleague, self.admin):
            with self.subTest(user=self.user.name):
                self.assertEqual(self.library()["drafts"], [])
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.get(path + "/thumbnail").status_code, 404)
                self.save(draft, kind="letter", expected=404)
                self.save(draft, kind="letter", action="submit", expected=404)
        self.user = self.owner
        self.assertEqual(self.client.get(path).json()["version"], 1)
        self.assertEqual(self.library()["reviews"], [])

    def test_writes_require_edit_permission_and_an_identified_staff_user(self):
        for self.user in (self.reader, StaffUser(Role.CAN_EDIT)):
            with self.subTest(user=self.user.name):
                for action in ("draft", "share", "submit"):
                    self.save(action=action, expected=403)
        self.assertEqual(list(self.uploads.iterdir()), [])

    def test_open_editor_cannot_save_or_withdraw_after_a_staff_switch(self):
        published = self.save(action="share")
        self.client.headers["X-Handwriting-User"] = str(self.owner.user_id)
        self.user = self.colleague
        self.save(action="draft", expected=403)
        self.save(action="submit", expected=403)
        self.assertEqual(self.library()["drafts"], [])
        self.assertEqual(self.library()["reviews"], [])
        self.client.headers["X-Handwriting-User"] = str(self.colleague.user_id)
        self.user = self.owner
        result = self.client.post(
            f"/handwriting/shared/{published['id']}/withdraw", data={"version": published["version"]}
        )
        self.assertEqual(result.status_code, 403)
        self.assertEqual(self.library()["shared"][0]["id"], published["id"])

    def test_letters_cannot_be_shared_with_staff(self):
        self.save(kind="letter", action="share", expected=400)
        self.assertEqual(self.library()["shared"], [])
        self.assertEqual(self.library()["drafts"], [])

    def test_malformed_layer_settings_and_paper_are_rejected(self):
        metadata = {
            "title": "クラスだより", "kind": "letter", "action": "draft",
            "width": 1132, "height": 1600, "mm": 15,
            "layers": [{"name": str(i)} for i in range(16)],
        }
        self.assertEqual(len(parse_project(json.dumps(metadata), 16).layers), 16)
        for change in [
            {"layers": metadata["layers"] + [{"name": "17"}]},
            {"layers": metadata["layers"][:2]},
            {"layers": [{"name": "x", "mixModeStr": "invalid"}] * 3},
            {"layers": [{"name": "x", "opacity": -1}] * 3},
            {"width": 1600}, {"mm": 6}, {"title": "   "}, {"version": 1},
        ]:
            data = {**metadata, **change}
            with self.subTest(change=change), self.assertRaises(HTTPException) as err:
                parse_project(json.dumps(data), len(data["layers"]))
            self.assertEqual(err.exception.status_code, 400)

    def test_no_access_to_shared_maps_without_staff_login(self):
        shared = self.save(action="share")
        del self.client.app.dependency_overrides[get_current_staff_user]
        for path in ("", "library", f"shared/{shared['id']}/image", f"drafts/{shared['id']}"):
            self.assertEqual(self.client.get("/handwriting/" + path).status_code, 401)

    def test_submitted_map_requires_png_with_room_for_attribution(self):
        for invalid in (b"not a PNG", png("red", 1132)):
            with self.subTest(size=len(invalid)):
                self.save(action="submit", preview=invalid, expected=400)
        self.assertEqual(self.library()["drafts"], [])
        self.assertEqual(self.library()["reviews"], [])
        self.assertEqual(list(self.uploads.iterdir()), [])

    def test_shared_map_exposes_only_the_published_version_until_withdrawal(self):
        shared = self.save(action="share")
        path = f"/handwriting/shared/{shared['id']}"
        private = self.save(shared, title="非公開の修正", color="blue")
        self.assertEqual(self.library()["drafts"][0]["sharedVersion"], shared["version"])
        for self.user in (self.colleague, self.admin, self.reader):
            with self.subTest(user=self.user.name):
                library = self.library()
                self.assertEqual(library["drafts"], [])
                self.assertEqual(library["shared"][0]["title"], "公園へ")
                self.assert_image(path + "/image", (255, 0, 0))
                result = self.client.post(path + "/withdraw", data={"version": shared["version"]})
                self.assertEqual(result.status_code, 404 if self.user.can_edit else 403)
        self.user = self.owner
        updated = self.save(private, action="share", color="blue")
        self.assert_image(path + "/image", (0, 0, 255))
        stale = self.client.post(path + "/withdraw", data={"version": shared["version"]})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.library()["shared"][0]["version"], updated["version"])
        result = self.client.post(path + "/withdraw", data={"version": updated["version"]})
        self.assertEqual(result.status_code, 204)
        self.assertEqual(self.library()["drafts"][0]["id"], shared["id"])
        self.user = self.reader
        self.assertEqual(self.library()["shared"], [])
        self.assertEqual(self.client.get(path + "/image").status_code, 404)

    def test_submitting_a_revision_does_not_replace_a_shared_map(self):
        shared = self.save(action="share")
        revision = self.save(shared, action="submit", color="blue")
        path = f"/handwriting/shared/{shared['id']}"
        self.assert_image(path + "/image", (255, 0, 0))
        result = self.client.post(path + "/withdraw", data={"version": shared["version"]})
        self.assertEqual(result.status_code, 204)
        self.assertEqual(self.library()["shared"], [])
        self.assert_image(f"/handwriting/reviews/{revision['reviewId']}/image", (0, 0, 255), 1176)

    def test_submission_creates_a_review_with_private_png_and_extra_file(self):
        submitted = self.save(action="submit", attachments=[("補足.txt", b"note", "text/plain")])
        review_id = submitted["reviewId"]
        path = f"/document-reviews/{review_id}"
        image = f"/handwriting/reviews/{review_id}/image"
        self.assertEqual(self.library()["shared"], [])
        self.assertEqual(self.library()["reviews"][0]["status"], "pending")
        self.assertEqual(self.library()["reviews"][0]["draftId"], submitted["id"])
        with Session(self.engine) as session:
            review = session.get(DocumentReviewRequest, review_id)
            self.assertEqual(review.requested_by_user_id, self.owner.user_id)
            self.assertEqual(review.requested_by_name, self.owner.name)
            self.assertEqual(review.title, "経路の確認")
            self.assertEqual(review.body, "確認をお願いします")
            self.assertEqual(len(review.attachments), 2)
            self.assertTrue(review.attachments[0]["name"].endswith(".png"))
        self.assert_image(image, (255, 0, 0), height=1176)
        self.assertIn(f"/handwriting/?draft={submitted['id']}", self.client.get(path).text)
        result = self.client.post(path + "/decision", data={"decision": "approved"})
        self.assertEqual(result.status_code, 403)
        self.user = self.colleague
        self.assertEqual(self.library()["reviews"], [])
        for url in (path, image, path + "/attachments/0", path + "/attachments/1"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.user = self.admin
        self.assertIsNone(self.library()["reviews"][0]["draftId"])
        self.assertIn("経路の確認", self.client.get("/document-reviews/").text)
        detail = self.client.get(path).text
        self.assertIn("補足.txt", detail)
        self.assertIn(image, detail)
        self.assertNotIn("/handwriting/?draft=", detail)
        self.assert_image(image, (255, 0, 0), height=1176)
        self.assertEqual(
            self.client.get(image).content, self.client.get(path + "/attachments/0").content
        )
        self.assertEqual(self.client.get(path + "/attachments/1").content, b"note")

    def test_return_and_resubmission_keep_the_first_letter_and_decision(self):
        first = self.save(kind="letter", action="submit", title="お便り", subject="初版")
        path = f"/document-reviews/{first['reviewId']}"
        self.user = self.admin
        self.assertEqual(
            self.client.post(path + "/decision", data={"decision": "returned"}).status_code, 400
        )
        decision = self.client.post(
            path + "/decision", data={"decision": "returned", "note": "日付を修正"}
        )
        self.assertEqual(decision.status_code, 303)
        repeated = self.client.post(path + "/decision", data={"decision": "approved"})
        self.assertEqual(repeated.status_code, 409)

        self.user = self.owner
        self.assertEqual(self.library()["reviews"][0]["status"], "returned")
        second = self.save(
            first, kind="letter", action="submit", title="お便り", subject="修正版", color="blue"
        )
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["reviewId"], second["reviewId"])
        self.assertIn("日付を修正", self.client.get(path).text)
        self.assert_image(f"/handwriting/reviews/{first['reviewId']}/image", (255, 0, 0))
        self.assert_image(f"/handwriting/reviews/{second['reviewId']}/image", (0, 0, 255))
        self.user = self.admin
        approved = self.client.post(
            f"/document-reviews/{second['reviewId']}/decision", data={"decision": "approved"}
        )
        self.assertEqual(approved.status_code, 303)
        self.user = self.owner
        statuses = {r["id"]: r["status"] for r in self.library()["reviews"]}
        self.assertEqual(statuses, {first["reviewId"]: "returned", second["reviewId"]: "approved"})

    def test_regular_review_does_not_become_a_handwriting_review(self):
        result = self.client.post(
            "/document-reviews/",
            data={"title": "通常の文書"},
            files={"attachments": ("写真.png", png("red"), "image/png")},
        )
        self.assertEqual(result.status_code, 303)
        review_id = result.headers["location"].split("/")[-1]
        self.assertNotIn("提出時の完成画像", self.client.get(result.headers["location"]).text)
        for self.user in (self.owner, self.admin):
            self.assertEqual(self.library()["reviews"], [])
            self.assertEqual(self.client.get(f"/handwriting/reviews/{review_id}/image").status_code, 404)

    def test_stale_writes_neither_overwrite_nor_publish_or_submit(self):
        initial = self.save()
        latest = self.save(initial, title="最新", color="blue")
        self.assertEqual(latest["version"], initial["version"] + 1)
        for action in ("draft", "share", "submit"):
            with self.subTest(action=action):
                self.save(initial, action=action, expected=409)
        library = self.library()
        self.assertEqual(library["drafts"][0]["title"], "最新")
        self.assertEqual(library["drafts"][0]["version"], latest["version"])
        self.assertEqual(library["shared"], [])
        self.assertEqual(library["reviews"], [])
        self.assertEqual(list(self.uploads.iterdir()), [])

    def test_invalid_submission_keeps_draft_and_leaves_no_orphan_attachments(self):
        draft = self.save()
        self.save(draft, action="submit", title="仮の変更", subject="  ", expected=400)
        for extras in (
            [("補足.txt", b"ok"), ("空.txt", b"")],
            [("別形式.webp", b"unsupported")],
            [("追加.txt", b"note")] * 5,
        ):
            with self.subTest(count=len(extras)):
                self.save(draft, action="submit", title="仮の変更", attachments=extras, expected=400)
        self.assertEqual(self.library()["drafts"][0]["title"], "公園へ")
        self.assertEqual(self.library()["drafts"][0]["version"], draft["version"])
        self.assertEqual(list(self.uploads.iterdir()), [])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(DocumentReviewRequest)).all(), [])

    def test_failed_commit_rolls_back_draft_review_and_staged_files(self):
        draft = self.save()
        failure = HTTPException(status_code=503, detail="保存失敗のテスト")
        with patch.object(Session, "commit", side_effect=failure):
            self.save(draft, action="submit", title="保存失敗", color="blue", expected=503)
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertEqual(self.library()["drafts"][0]["version"], draft["version"])
        self.assertEqual(self.library()["reviews"], [])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(DocumentReviewRequest)).all(), [])
        retry = self.save(draft, action="submit", title="再試行")
        self.assertEqual(retry["version"], draft["version"] + 1)
        self.assertEqual(self.library()["reviews"][0]["id"], retry["reviewId"])
