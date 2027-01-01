"""SD-130: repeated registration of a single test guardian, on a synthetic ledger."""
from datetime import date

import pytest
from sqlmodel import Session, select

import parent_auth
from auth import LocalPasswordParentPortalAuthBackend, Role, StaffUser
from local_auth import AuthenticationFailed
from models import (
    Child, ChildProfileHistory, DailyContactEntry, Family, Guardian, ParentAccount, ParentChildLink,
    ParentCredentialProvisioningAudit, ParentEmailPreference, ParentHealthRecord, ParentMailDelivery, ParentNamedQR,
    ParentPushSubscription, ParentRegistrationRequest, ParentTestRegistration,
    PasswordCredential, User,
)
from routers import parent_auth as routes
from test_guardian_account_sync import pilot as pilot_fixture
from test_parent_code_mail import active_account
from test_parent_named_qr import STAFF, approve, args, change_person, deliver, issue, send, submit
from time_utils import ensure_utc, utc_now

EMAIL = "parent@example.test"
COMPLETE = "/parent-portal/register/complete"


@pytest.fixture
def pilot(monkeypatch):
    monkeypatch.setenv("HOIKUICT_SECRET_KEY", "test-only-key-" * 4)
    yield from pilot_fixture.__wrapped__(monkeypatch)


def ledger(pilot):
    with Session(pilot[1]) as session:
        return {
            table.__tablename__: [row.model_dump() for row in session.exec(select(table).order_by(table.id))]
            for table in (Family, Child, Guardian, ChildProfileHistory)
        }


def owner(pilot, key):
    with Session(pilot[1]) as session:
        return session.get(ParentRegistrationRequest, key).parent_account_id


def path(account):
    return f"/parent-accounts/{account}/authentication"


def panel(pilot, account):
    response = pilot[0].get(path(account))
    assert response.status_code == 200
    return response.context["test_panel"]


def manage(pilot, account, action, *, revision=None, confirmed="yes"):
    if revision is None:
        revision = panel(pilot, account)["revision"]
    return pilot[0].post(path(account) + "/test-registration", follow_redirects=False, data={
        "action": action, "revision": revision, "confirmed": confirmed,
    })


def designate(pilot, account):
    assert not panel(pilot, account)["tagged"]
    assert manage(pilot, account, "designate").status_code == 303
    assert panel(pilot, account)["tagged"]


def reset(pilot, account):
    client, engine, ids, _ = pilot
    before = panel(pilot, account)
    with Session(engine) as session:
        mail_ids = set(session.exec(select(ParentMailDelivery.id)))
        audits = set(session.exec(select(ParentCredentialProvisioningAudit.id)))
    response = manage(pilot, account, "reset", revision=before["revision"])
    assert response.status_code == 303
    after = panel(pilot, account)
    assert after["tagged"] and after["ready"] and not after["can_untag"]
    assert after["reset_count"] == before["reset_count"] + 1
    assert after["revision"] != before["revision"]
    assert response.headers["location"] == after["issue_url"]
    invitation = client.get(response.headers["location"])
    assert invitation.status_code == 200
    assert invitation.context["child_id"] == ids["child"]
    assert invitation.context["guardian_order"] == 1 and invitation.context["email"] == EMAIL
    assert invitation.context["paper"] is None
    with Session(engine) as session:
        assert set(session.exec(select(ParentMailDelivery.id))) == mail_ids
        records = session.exec(select(ParentCredentialProvisioningAudit)).all()
        assert audits < {row.id for row in records}
        assert [(row.actor_user_id, row.parent_account_id, row.operation) for row in records
                if row.id not in audits] == [(ids["actor"], account, "test_reset")]
        assert session.get(ParentAccount, account).email == EMAIL
        assert session.exec(select(PasswordCredential).where(
            PasswordCredential.parent_account_id == account
        )).one().password_hash is None


def completion_token(pilot, key):
    with Session(pilot[1]) as session:
        mail = session.exec(select(ParentMailDelivery).where(
            ParentMailDelivery.registration_request_id == key, ParentMailDelivery.message_type == "completion"
        )).one()
        assert mail.recipient == EMAIL
        request = session.get(ParentRegistrationRequest, key)
        assert ensure_utc(request.completion_expires_at) - ensure_utc(request.reviewed_at) == parent_auth.INVITATION_TTL
        return mail.body.split("登録コード：\n")[1].split()[0]


def set_password(client, password):
    return client.post(COMPLETE, data={"password": password, "password_confirmation": password},
                       follow_redirects=False)


def login(client, password):
    return client.post("/parent-portal/login", data={"login_id": EMAIL, "password": password},
                       follow_redirects=False)


def finish(pilot, key, password, *, test_login=False):
    client = pilot[0]
    token = completion_token(pilot, key)
    deliver(pilot, key)
    assert client.post(COMPLETE + "/verify", data={"token": token}, follow_redirects=False).status_code == 303
    assert set_password(client, password).status_code == 303
    response = login(client, password)
    assert response.status_code == 303
    if test_login:
        assert response.headers["location"] == "/parent-portal/register/test-login"
        assert client.get(response.headers["location"], follow_redirects=False).status_code == 200
        home = client.get("/parent-portal/", follow_redirects=False)
        assert home.status_code == 303 and home.headers["location"] == "/parent-portal/login"
    else:
        assert response.headers["location"] == "/parent-portal/"
    return response.cookies[LocalPasswordParentPortalAuthBackend().cookie_name]


def test_existing_active_account_can_run_two_full_qr_cycles_without_changing_the_ledger(pilot):
    client, engine, ids, _ = pilot
    key, token, code = issue(pilot)
    deliver(pilot, key)
    submit(pilot, token, code, g1_workplace="通常登録の勤務先", g1_first_name_kana="ハナコ")
    account = approve(pilot, key)
    password = "River!7892Long-Phrase"
    cookie = finish(pilot, key, password)
    with Session(engine) as session:
        assert session.get(Family, ids["family"]).guardian_profiles()[0]["workplace"] == "通常登録の勤務先"
        recovery_code = parent_auth.issue_parent_password_code(
            session, account=session.get(ParentAccount, account), actor_user=session.get(User, ids["actor"]),
            reason="再設定", send_email=True,
        )
        session.add(ParentPushSubscription(parent_account_id=account, endpoint="https://push.example.test/device",
            endpoint_hash="z" * 64, p256dh_key="synthetic", auth_key="synthetic", environment="test"))
        session.commit()
    before = ledger(pilot)
    designate(pilot, account)
    with Session(engine) as session:
        assert parent_auth.resolve_parent_session(session, cookie).id == account
    for i in (1, 2):
        reset(pilot, account)
        assert ledger(pilot) == before
        assert login(client, password).status_code == 400
        with Session(engine) as session:
            assert parent_auth.resolve_parent_session(session, cookie) is None
            assert session.exec(select(ParentPushSubscription)).one().status.value == "revoked"
            assert session.exec(select(ParentMailDelivery).where(
                ParentMailDelivery.message_type == "parent_reset"
            )).one().status == "cancelled"
        key, token, code = issue(pilot)
        assert owner(pilot, key) == account
        deliver(pilot, key)
        submit(pilot, token, code, g1_workplace=f"反映しない勤務先{i}", g1_phone="0000000000",
               g1_first_name_kana="ハナ")
        assert f"反映しない勤務先{i}" in client.get(path(account)).text
        assert approve(pilot, key) == account
        assert ledger(pilot) == before
        old_cookie, password = cookie, f"Sample#{i}23-RepeatPass"
        cookie = finish(pilot, key, password, test_login=True)
        with Session(engine) as session:
            assert parent_auth.resolve_parent_session(session, old_cookie) is None
            assert parent_auth.resolve_parent_session(session, cookie).id == account
            with pytest.raises(AuthenticationFailed):
                parent_auth.exchange_parent_action_code(session, recovery_code, "parent_reset")
            assert session.exec(select(ParentAccount)).one().id == account
            link = session.exec(select(ParentChildLink)).one()
            assert (link.parent_account_id, link.child_id) == (account, ids["child"])
            assert session.get(ParentTestRegistration, account).reset_count == i
            assert len(session.exec(select(ParentRegistrationRequest).where(
                ParentRegistrationRequest.status == "completed"
            )).all()) == i + 1
    assert ledger(pilot) == before


def test_approval_for_unlinked_guardian_cannot_write_ledger_or_grant_child_access(pilot):
    client, engine, _, _ = pilot
    before = ledger(pilot)
    key, token, code = issue(pilot)
    account = owner(pilot, key)
    deliver(pilot, key)
    submit(pilot, token, code, g1_workplace="通常の申請", g1_first_name_kana="ハナコ")
    designate(pilot, account)
    # A review page opened before designation cannot apply an ordinary submission.
    response = client.post(path(account) + f"/registrations/{key}/review",
                           data={"decision": "approve", "enrollment_confirmed": "yes"}, follow_redirects=False)
    assert response.status_code in (400, 409)
    reset(pilot, account)
    key, token, code = issue(pilot)
    deliver(pilot, key)
    submit(pilot, token, code, g1_workplace="テスト申請", g1_first_name_kana="ハナコ")
    assert approve(pilot, key) == account
    finish(pilot, key, "Sample#2026-Trial", test_login=True)
    assert ledger(pilot) == before
    with Session(engine) as session:
        assert not session.exec(select(ParentChildLink)).all()


@pytest.mark.parametrize("phase", ["queued", "issued", "verified", "submitted", "approved", "setting",
                                  "automatic_approved", "automatic_setting"])
def test_reset_invalidates_every_unfinished_stage_and_allows_same_person_to_restart(pilot, phase):
    client, engine, _, _ = pilot
    before = ledger(pilot)
    key, token, code = issue(pilot)
    account = owner(pilot, key)
    designate(pilot, account)
    automatic = phase.startswith("automatic_")
    phase = phase.removeprefix("automatic_")
    if phase in ("approved", "setting"):
        reset(pilot, account)
        key, token, code = issue(pilot)
    if phase != "queued":
        deliver(pilot, key)
    if phase == "verified":
        assert send(client, token, code).json()["verified"]
    if phase == "submitted":
        submit(pilot, token, code, g1_workplace="テスト変更")
    if phase in ("approved", "setting"):
        if automatic:
            submit(pilot, token, code, automatic=True, g1_workplace="テスト変更")
        else:
            submit(pilot, token, code, g1_workplace="テスト変更", g1_first_name_kana="ハナコ")
            approve(pilot, key)
        completion = completion_token(pilot, key)
        deliver(pilot, key)
        assert ledger(pilot) == before
        if phase == "setting":
            assert client.post(COMPLETE + "/verify", data={"token": completion},
                               follow_redirects=False).status_code == 303
    reset(pilot, account)
    with Session(engine) as session:
        paper = session.get(ParentNamedQR, key)
        assert paper.protected_code is None and paper.protected_token is None
        previous = session.get(ParentRegistrationRequest, key)
        assert previous.status == "cancelled" and previous.completion_token_hash is None
        if phase == "queued":
            assert session.exec(select(ParentMailDelivery)).one().status == "cancelled"
    assert send(client, token, code).status_code == 400
    if phase == "verified":
        response = client.get("/parent-portal/register/identity", follow_redirects=False)
        assert response.status_code == 303
    if phase == "submitted":
        response = client.post(path(account) + f"/registrations/{key}/review",
                               data={"decision": "approve", "enrollment_confirmed": "yes"})
        assert response.status_code in (400, 409)
    if phase == "approved":
        assert client.post(COMPLETE + "/verify", data={"token": completion}).status_code == 400
    if phase == "setting":
        assert set_password(client, "Cannot!Reuse2026").status_code == 400
    new_key, new_token, _ = issue(pilot)
    assert new_key != key and token != new_token and owner(pilot, new_key) == account
    assert ledger(pilot) == before


def test_reset_requires_admin_designation_confirmation_and_current_revision(pilot):
    client, engine, ids, app = pilot
    key, token, code = issue(pilot)
    deliver(pilot, key)
    account = owner(pilot, key)
    assert manage(pilot, account, "reset").status_code == 409
    assert manage(pilot, account, "designate", confirmed="").status_code == 400
    designate(pilot, account)
    assert panel(pilot, account)["can_untag"]
    assert manage(pilot, account, "untag").status_code == 303
    designate(pilot, account)
    stale = panel(pilot, account)["revision"]
    # Designating an account must not let an old ordinary QR grant real access before reset.
    submit(pilot, token, code)
    assert manage(pilot, account, "reset", revision=stale).status_code == 409
    assert manage(pilot, account, "reset", confirmed="").status_code == 400
    current = panel(pilot, account)["revision"]
    app.dependency_overrides[routes.get_current_staff_user] = lambda: StaffUser(
        role=Role.CAN_EDIT, name="確認用職員", user_id=ids["actor"])
    assert client.get(path(account)).status_code == 403
    for action in ("designate", "untag", "reset"):
        assert manage(pilot, account, action, revision=current).status_code == 403
    with Session(engine) as session:
        assert session.get(ParentTestRegistration, account).reset_count == 0
        assert session.get(ParentRegistrationRequest, key).status == "pending_review"


def test_reset_requires_csrf_and_only_exposes_the_action_after_designation(pilot, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from csrf import CSRF_COOKIE_NAME, CsrfTokenMiddleware, verify_csrf

    key, _, _ = issue(pilot)
    account = owner(pilot, key)
    monkeypatch.setenv("HOIKUICT_CSRF_ENFORCE", "1")
    app = FastAPI(dependencies=[Depends(verify_csrf)])
    app.add_middleware(CsrfTokenMiddleware)
    app.include_router(routes.router)
    app.dependency_overrides.update(pilot[3].dependency_overrides)
    with TestClient(app, base_url="https://testserver") as client:
        for action in ("designate", "reset"):
            page = client.get(path(account))
            assert ('data-op="reset"' in page.text) == (action == "reset")
            revision = page.context["test_panel"]["revision"]
            data = dict(action=action, revision=revision, confirmed="yes")
            endpoint = path(account) + "/test-registration"
            assert client.post(endpoint, data=data).status_code == 403
            data["csrf_token"] = client.cookies[CSRF_COOKIE_NAME]
            assert client.post(endpoint, data=data, follow_redirects=False).status_code == 303


def test_reset_is_scoped_to_one_guardian_and_preserves_other_registration(pilot):
    client, _, _, _ = pilot
    change_person(pilot, 2, email="second@example.test")
    key, _, _ = issue(pilot)
    other_key, token, code = issue(pilot, 2)
    deliver(pilot, other_key)
    account = owner(pilot, key)
    other = owner(pilot, other_key)
    designate(pilot, account)
    revision = panel(pilot, account)["revision"]
    assert manage(pilot, other, "designate", revision=revision).status_code == 409
    assert not panel(pilot, other)["tagged"]
    reset(pilot, account)
    assert send(client, token, code).json()["verified"]
    assert client.get("/parent-portal/register/identity").context["values"]["g1_first_name"] == "太郎"


@pytest.mark.parametrize("change", ["sibling", "daily_contact", "private_health", "cancelled_health"])
def test_reset_rechecks_existing_account_for_actual_usage_or_extra_links(pilot, change):
    _, engine, ids, _ = pilot
    account = active_account(pilot)
    designate(pilot, account)
    revision = panel(pilot, account)["revision"]
    with Session(engine) as session:
        if change == "sibling":
            session.add(ParentChildLink(parent_account_id=account, child_id=ids["sibling"]))
        elif change in {"private_health", "cancelled_health"}:
            cancelled = change == "cancelled_health"
            session.add(ParentHealthRecord(
                parent_account_id=account, child_id=ids["child"], record_type="check", kind="歯科健診",
                record_date=date(2026, 12, 22), active_key=None if cancelled else "歯科健診",
                cancelled_at=utc_now() if cancelled else None,
            ))
        else:
            session.add(DailyContactEntry(parent_account_id=account, child_id=ids["child"],
                                          target_date=date(2026, 12, 22)))
        session.commit()
    blocked = panel(pilot, account)
    assert blocked["blocked"] and blocked["can_untag"]
    assert 'data-op="reset"' not in pilot[0].get(path(account)).text
    assert manage(pilot, account, "reset", revision=revision).status_code == 409
    with Session(engine) as session:
        assert session.get(ParentTestRegistration, account).reset_count == 0
        assert session.exec(select(PasswordCredential)).one().password_hash
    assert manage(pilot, account, "untag").status_code == 303
    assert panel(pilot, account) is None


def test_reset_cannot_be_replayed_or_reassigned_to_another_guardian(pilot):
    key, _, _ = issue(pilot)
    account = owner(pilot, key)
    designate(pilot, account)
    stale = panel(pilot, account)["revision"]
    reset(pilot, account)
    assert manage(pilot, account, "reset", revision=stale).status_code == 409
    assert manage(pilot, account, "untag").status_code == 409
    old_form = args(pilot)
    change_person(pilot, 1, first_name="別の人")
    assert pilot[0].post(STAFF, data={**old_form, "action": "issue"}).status_code == 400
    with Session(pilot[1]) as session:
        assert session.get(ParentTestRegistration, account).reset_count == 1
        assert session.exec(select(ParentRegistrationRequest)).one().id == key


def test_reset_while_delivery_is_in_progress_leaves_invitation_untouched(pilot):
    key, _, _ = issue(pilot)
    account = owner(pilot, key)
    designate(pilot, account)
    with Session(pilot[1]) as session:
        session.exec(select(ParentMailDelivery)).one().status = "processing"
        session.commit()
    response = manage(pilot, account, "reset")
    assert response.status_code == 400 and "メール送信中" in response.text
    with Session(pilot[1]) as session:
        assert session.get(ParentTestRegistration, account).reset_count == 0
        assert session.get(ParentRegistrationRequest, key).status == "invited"
        assert session.get(ParentNamedQR, key).protected_code


def test_reset_does_not_clear_code_mail_quota(pilot):
    client, engine, _, _ = pilot
    key, _, _ = issue(pilot)
    account = owner(pilot, key)
    designate(pilot, account)
    for _ in range(9):
        reset(pilot, account)
        key, _, _ = issue(pilot)
        assert owner(pilot, key) == account
    reset(pilot, account)
    response = client.post(STAFF, data={**args(pilot), "action": "issue"})
    assert response.status_code == 400 and "24時間の送信上限" in response.text
    with Session(engine) as session:
        assert session.get(ParentTestRegistration, account).reset_count == 10
        assert len(session.exec(select(ParentMailDelivery)).all()) == 10
        assert len(session.exec(select(ParentRegistrationRequest)).all()) == 10


def test_rehearsal_suppresses_real_attendance_mail_and_ordinary_password_paths(pilot):
    from parent_notification_email_service import email_enabled
    client, engine, _, _ = pilot
    account = active_account(pilot)
    with Session(engine) as session:
        session.add(ParentEmailPreference(parent_account_id=account, attendance_confirmation_enabled=True))
        delivery = ParentMailDelivery(parent_account_id=account, message_type="attendance_confirmation",
                                      recipient=EMAIL, subject="出欠確認", body="架空")
        session.add(delivery)
        session.commit()
        key = delivery.id
    designate(pilot, account)
    with Session(engine) as session:
        assert email_enabled(session, account)
    reset(pilot, account)
    with Session(engine) as session:
        assert not email_enabled(session, account)
        assert session.get(ParentMailDelivery, key).status == "cancelled"
        assert session.get(ParentEmailPreference, account).attendance_confirmation_enabled
    for operation in ["invite", "activate", "reset", "login-id"]:
        response = client.post(path(account) + "/" + operation, follow_redirects=False,
                               data={"reason": "確認済み", "confirmed": "yes", "new_email": "other@example.test"})
        assert response.status_code == 400
    assert panel(pilot, account)["ready"]


def test_admin_can_resume_suspended_rehearsal_before_password_setup(pilot):
    client = pilot[0]
    account = active_account(pilot)
    designate(pilot, account)
    reset(pilot, account)
    key, _, _ = issue(pilot)
    for action in ("stop", "resume"):
        lifecycle = client.get(path(account)).context["lifecycle"]
        assert lifecycle["test_initial"] and not lifecycle["can_reset_resume"]
        data = dict(action=action, revision=lifecycle["revision"], reason="テスト登録", confirmed="yes")
        response = client.post(path(account) + "/lifecycle", data=data, follow_redirects=False)
        assert response.status_code == 303
        if action == "stop":
            assert panel(pilot, account)["blocked"]
            assert manage(pilot, account, "reset").status_code == 409
    reset(pilot, account)
    assert issue(pilot)[0] != key


def test_failed_reset_leaves_previous_paper_and_code_intact(pilot, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    import parent_test_registration as rehearsal
    key, token, code = issue(pilot)
    account = owner(pilot, key)
    deliver(pilot, key)
    designate(pilot, account)

    def fail(*args, **kwargs):
        raise SQLAlchemyError("simulated storage error")

    monkeypatch.setattr(rehearsal, "disable_parent_push_subscriptions", fail)
    response = manage(pilot, account, "reset")
    assert response.status_code == 503 and "保存できませんでした" in response.text
    assert panel(pilot, account)["can_untag"]
    assert send(pilot[0], token, code).json()["verified"]


def test_old_ready_form_cannot_issue_in_a_later_cycle_or_after_approval(pilot):
    client = pilot[0]
    account = active_account(pilot)
    designate(pilot, account)
    reset(pilot, account)
    stale = args(pilot)
    reset(pilot, account)
    assert client.post(STAFF, data={**stale, "action": "issue"}).status_code == 400
    key, token, code = issue(pilot)
    deliver(pilot, key)
    submit(pilot, token, code, g1_first_name_kana="ハナコ")
    approve(pilot, key)
    response = client.get(panel(pilot, account)["issue_url"])
    assert response.context["named"]["state"] == "finished"
    assert "承認済みのテスト登録" in response.text and 'class="nqr-issue"' not in response.text
    assert client.post(STAFF, data={**args(pilot), "action": "renew"}).status_code == 400
