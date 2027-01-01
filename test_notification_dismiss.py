"""HTTP response contracts for SD-117, using fictional staff and in-memory SQLite."""
import pytest
from sqlmodel import Session

from models import DocumentReviewRequest, ParentAccount, ProfileChangeNotification
from plan_docs.auth_adapter import DEFAULT_NURSERY_REF
from plan_docs.contracts import DocumentStatus, DocumentType
from plan_docs.db_models import PlanReviewNotificationRow
from plan_docs.models import PlanDocument
from plan_docs.services.reflection_reviews import portal_items
from plan_docs.store import SqlModelDocumentRepository
from routers.parent_accounts import router as parent_accounts_router
from test_returned_documents import portal as _portal_fixture, return_plan, sign_in
from time_utils import local_today


portal = _portal_fixture
MINIMAL = {"Prefer": "return=minimal"}
pytestmark = pytest.mark.parametrize("minimal", [False, True], ids=["redirect", "inline"])


def dismiss(client, path, minimal, destination, **kwargs):
    response = client.post(path, headers=MINIMAL if minimal else {}, follow_redirects=False, **kwargs)
    if minimal:
        assert response.status_code == 204, response.text
        assert response.content == b""
        assert "location" not in response.headers
    else:
        assert response.status_code == 303, response.text
        assert response.headers["location"] == destination


def test_daily_reflection_dismiss_keeps_pending_approval(portal, minimal):
    client, engine, users = portal
    with Session(engine) as session:
        document = SqlModelDocumentRepository(session).create(PlanDocument(
            id=0, document_type=DocumentType.DAILY_PLAN, status=DocumentStatus.APPROVED,
            title="検証用日案", nursery_ref=DEFAULT_NURSERY_REF, classroom_ref="ひよこ組",
            actor_ref=f"staff:{users['作成者']}", owner_name="作成者", sections=[],
            target_date=local_today("Asia/Tokyo").isoformat(),
        ))
    sign_in(client, users, "作成者")
    path = f"/plans/documents/{document.id}/reflections"
    saved = client.post(path, json={"entries": [{"period": -1, "version": 0, "values": ["振り返り"]}]})
    assert saved.status_code == 200, saved.text
    submitted = client.post(path + "/-1/request", data={"version": 1}, follow_redirects=False)
    assert submitted.status_code == 303, submitted.text
    with Session(engine) as session:
        queue, notes = portal_items(session, users["園長"], DEFAULT_NURSERY_REF, admin=True)
        assert len(queue) == len(notes) == 1
    note = notes[0]
    assert client.post(note.dismiss_url, headers=MINIMAL, follow_redirects=False).status_code == 404
    sign_in(client, users, "園長")
    if not minimal:
        # Opening still goes to the detail even when the client requests a minimal response.
        opened = client.post(note.open_url, headers=MINIMAL, follow_redirects=False)
        assert opened.status_code == 303
        assert opened.headers["location"] == submitted.headers["location"]
    dismiss(client, note.dismiss_url, minimal, "/")
    with Session(engine) as session:
        remaining, notifications = portal_items(session, users["園長"], DEFAULT_NURSERY_REF, admin=True)
        assert remaining == queue
        assert notifications == []


def test_plan_result_dismiss_preserves_the_review(portal, minimal):
    client, engine, users = portal
    document, notification_id = return_plan(portal)
    path = f"/plans/notifications/{notification_id}"
    sign_in(client, users, "別の職員")
    assert client.post(path + "/dismiss", headers=MINIMAL, follow_redirects=False).status_code == 404
    sign_in(client, users, "作成者")
    opened = client.post(path + "/open", headers=MINIMAL, follow_redirects=False)
    assert opened.status_code == 303
    assert opened.headers["location"] == f"/plans/documents/{document.id}"
    with Session(engine) as session:
        note = session.get(PlanReviewNotificationRow, notification_id)
        read_at = note.read_at
        assert read_at is not None and note.resolved_at is None
    dismiss(client, path + "/dismiss", minimal, "/plans/", data={"redirect_to": "/plans/"})
    with Session(engine) as session:
        note = session.get(PlanReviewNotificationRow, notification_id)
        assert note.read_at == read_at and note.resolved_at is not None
        assert note.decision_status == "rejected"
        assert SqlModelDocumentRepository(session).get(document.id).status == DocumentStatus.REJECTED


def test_returned_document_only_requester_can_dismiss(portal, minimal):
    client, engine, users = portal
    with Session(engine) as session:
        item = DocumentReviewRequest(
            title="検証用依頼", requested_by_user_id=users["作成者"], requested_by_name="作成者",
            status="returned", decision_note="時間を追記",
        )
        session.add(item)
        session.commit()
        item_id = item.id
    path = f"/document-reviews/{item_id}/dismiss-return"
    sign_in(client, users, "園長")
    assert client.post(path, headers=MINIMAL, follow_redirects=False).status_code == 404
    sign_in(client, users, "作成者")
    dismiss(client, path, minimal, "/#returned-documents")
    with Session(engine) as session:
        item = session.get(DocumentReviewRequest, item_id)
        assert item.return_acknowledged_at is not None
        assert (item.status, item.decision_note) == ("returned", "時間を追記")


def test_profile_change_requires_permission_and_marks_only_one_read(portal, minimal):
    client, engine, users = portal
    client.app.include_router(parent_accounts_router)
    with Session(engine) as session:
        parent = ParentAccount(display_name="見本保護者", email="test@example.invalid")
        session.add(parent)
        session.flush()
        notes = [ProfileChangeNotification(parent_account_id=parent.id, change_summary=field)
                 for field in ("勤務先", "住所")]
        session.add_all(notes)
        session.commit()
        first, other = (note.id for note in notes)
    path = f"/parent-accounts/notifications/{first}/read"
    sign_in(client, users, "別の職員")
    assert client.post(path, headers=MINIMAL, follow_redirects=False).status_code == 403
    sign_in(client, users, "園長")
    dismiss(client, path, minimal, "/parent-accounts/")
    with Session(engine) as session:
        note = session.get(ProfileChangeNotification, first)
        assert note.is_read and note.read_at is not None
        assert not session.get(ProfileChangeNotification, other).is_read
