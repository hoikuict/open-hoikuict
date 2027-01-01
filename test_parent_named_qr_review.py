"""Administrator review of submitted, invitation-bound guardian details."""

import pytest
from sqlmodel import Session, select

from auth import Role, StaffUser, get_current_staff_user
from models import (
    ChildProfileChangeRequest, Family, ParentAccount, ParentChildLink, ParentCredentialProvisioningAudit,
    ParentEnrollment, ParentMailDelivery, ParentNamedQR, ParentRegistrationRequest, User,
)
from parent_auth import review_parent_registration
from parent_enrollment import GUARDIAN_ONLY_SCOPE, guardian_prefill_values, prepare_enrollment
from test_guardian_account_sync import pilot as pilot_fixture
from time_utils import utc_now


@pytest.fixture
def pilot(monkeypatch):
    yield from pilot_fixture.__wrapped__(monkeypatch)


def pending(pilot, *, named=True):
    _, engine, ids, _ = pilot
    with Session(engine) as session:
        account = ParentAccount(display_name="検証 花", email="parent@example.test")
        session.add(account)
        session.flush()
        enrollment = prepare_enrollment(session, account, "検証 葵", ids["child"], 1)
        request = ParentRegistrationRequest(
            parent_account_id=account.id, email_normalized_snapshot=account.email,
            status="pending_review", submitted_at=utc_now(),
        )
        session.add(request)
        session.flush()
        enrollment.registration_request_id = request.id
        enrollment.submitted_data = {
            **guardian_prefill_values(enrollment), "_input_scope": GUARDIAN_ONLY_SCOPE,
            "g1_workplace": "見本図書館", "g1_workplace_phone": "",
        }
        session.add(enrollment)
        if named:
            session.add(ParentNamedQR(registration_id=request.id, token_hash="a" * 64))
        session.commit()
        return f"/parent-accounts/{account.id}/authentication", request.id


def decide(client, auth_url, registration_id, **data):
    return client.post(
        f"{auth_url}/registrations/{registration_id}/review",
        data=data, headers={"Accept": "text/html"}, follow_redirects=False,
    )


def test_named_review_requires_check_and_audits_confirmation(pilot):
    client, engine, ids, _ = pilot
    auth_url, key = pending(pilot)
    page = client.get(auth_url)
    assert page.status_code == 200
    assert "data-named-qr-review" in page.text and "parent-named-qr-review.js" in page.text
    assert "確認理由" not in page.text and "却下理由（必須）" in page.text
    assert "招待を送信・再送" not in page.text
    assert "見本図書館" in page.text and "台帳　試験会社" in page.text
    assert "台帳の値を維持します" in page.text and "太郎" not in page.text
    assert "a" * 64 not in page.text
    assert decide(client, auth_url, key, decision="approve", reason="代用不可").status_code == 400
    assert decide(client, auth_url, key, decision="invalid", reason="却下不可").status_code == 400
    with Session(engine) as session:
        # Contact-only requests submitted before automatic approval must keep their original review flow.
        assert "_qr_auto" not in session.exec(select(ParentEnrollment)).one().submitted_data
        assert session.get(ParentRegistrationRequest, key).status == "pending_review"
        assert not session.exec(select(ParentMailDelivery)).all()
        assert not session.exec(select(ParentChildLink)).all()
        assert not session.exec(select(ParentCredentialProvisioningAudit)).all()
    result = decide(client, auth_url, key, decision="approve", enrollment_confirmed="yes")
    assert result.status_code == 303 and result.headers["location"] == f"{auth_url}#registration-{key}"
    assert "承認しました。" in client.get(auth_url).text
    assert decide(client, auth_url, key, decision="reject", reason="二重送信").status_code == 400
    with Session(engine) as session:
        registration = session.get(ParentRegistrationRequest, key)
        assert registration.status == "approved"
        assert registration.reviewed_at and registration.reviewed_by_user_id == ids["actor"]
        assert "園児と保護者の関係" in registration.review_reason
        audit = session.exec(select(ParentCredentialProvisioningAudit)).one()
        assert audit.actor_user_id == ids["actor"] and audit.created_at
        assert audit.operation == "registration_approve" and audit.reason == registration.review_reason
        assert session.exec(select(ParentChildLink)).one().child_id == ids["child"]
        profile = session.get(Family, ids["family"]).guardian_profiles()[0]
        assert profile["workplace"] == "見本図書館" and profile["workplace_phone"] == "0311112222"
        assert not session.exec(select(ChildProfileChangeRequest)).all()
        assert session.exec(select(ParentMailDelivery)).one().message_type == "completion"


def test_named_rejection_needs_reason_and_never_updates_ledger(pilot):
    client, engine, ids, _ = pilot
    auth_url, key = pending(pilot)
    for reason in ("   ", "あ" * 501):
        result = decide(client, auth_url, key, decision="reject", reason=reason)
        assert result.status_code == 400 and "却下理由" in result.text
        assert result.context["review_values"]["decision"] == "reject"
    result = decide(client, auth_url, key, decision="reject", reason=" 宛先を再確認 ")
    assert result.status_code == 303 and result.headers["location"] == f"{auth_url}#registration-{key}"
    assert "申請を却下しました。" in client.get(auth_url).text
    with Session(engine) as session:
        request = session.get(ParentRegistrationRequest, key)
        assert request.status == "rejected" and request.review_reason == "宛先を再確認"
        audit = session.exec(select(ParentCredentialProvisioningAudit)).one()
        assert audit.operation == "registration_reject" and audit.reason == request.review_reason
        assert not session.get(ParentEnrollment, key).applied_at
        assert not session.exec(select(ParentMailDelivery)).all()
        assert not session.exec(select(ParentChildLink)).all()
        assert session.get(Family, ids["family"]).guardian_profiles()[0]["workplace"] == "試験会社"


def test_stale_rejection_cannot_override_completed_review(pilot):
    client, engine, ids, _ = pilot
    auth_url, key = pending(pilot)
    with Session(engine) as stale:
        old = stale.get(ParentRegistrationRequest, key)
        actor = stale.get(User, ids["actor"])
        assert decide(client, auth_url, key, decision="approve", enrollment_confirmed="yes").status_code == 303
        with pytest.raises(ValueError, match="既に処理"):
            review_parent_registration(
                stale, registration=old, actor_user=actor, approve=False, reason="却下を試行",
            )
        stale.rollback()
        assert stale.get(ParentRegistrationRequest, key).status == "approved"


def test_email_invite_cannot_opt_into_named_approval(pilot):
    client, _, _, _ = pilot
    auth_url, key = pending(pilot, named=False)
    page = client.get(auth_url)
    assert "確認理由" in page.text and "data-named-qr-review" not in page.text
    result = decide(client, auth_url, key, decision="approve", enrollment_confirmed="yes", named_qr="yes")
    assert result.status_code == 400 and "操作理由を入力してください" in result.text
    assert decide(
        client, auth_url, key, decision="approve", enrollment_confirmed="yes", reason="園で確認",
    ).status_code == 303


def test_named_review_is_scoped_to_admin_and_invited_account(pilot):
    client, engine, ids, app = pilot
    auth_url, key = pending(pilot)
    with Session(engine) as session:
        other = ParentAccount(display_name="別の保護者", email="other@example.test")
        session.add(other)
        session.commit()
        other_url = f"/parent-accounts/{other.id}/authentication"
    approval = {"decision": "approve", "enrollment_confirmed": "yes"}
    assert decide(client, other_url, key, **approval).status_code == 404
    app.dependency_overrides[get_current_staff_user] = lambda: StaffUser(
        role=Role.CAN_EDIT, name="一般職員", user_id=ids["actor"],
    )
    assert client.get(auth_url).status_code == 403
    assert decide(client, auth_url, key, **approval).status_code == 403
    assert decide(client, auth_url, key, decision="reject", reason="確認中").status_code == 403
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, key).status == "pending_review"
        assert not session.exec(select(ParentMailDelivery)).all()
