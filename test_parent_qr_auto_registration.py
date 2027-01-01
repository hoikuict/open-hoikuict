"""Individual QR registration, verified through the HTTP routes with captured mail and synthetic data."""

from datetime import timedelta

import pytest
from sqlmodel import Session, select

import parent_auth
from auth import Role, StaffUser, get_current_staff_user
from models import (
    AuthenticationEvent, Child, ChildProfileChangeRequest, ChildProfileChangeRequestStatus, Family, Guardian, ParentAccount,
    ParentChildLink, ParentChildLinkAudit, ParentCredentialProvisioningAudit, ParentEnrollment, ParentMailDelivery,
    ParentNamedQR, ParentRegistrationRequest, PasswordCredential,
)
from routers.parent_auth import REGISTRATION_COOKIE
from test_parent_code_mail import active_account
from test_parent_enrollment import invite, open_form, review
from test_parent_named_qr import approve, change_person, deliver, issue, send, submit
from test_parent_test_registration import (
    COMPLETE, EMAIL, completion_token, designate, finish, ledger, login, owner, path, pilot as pilot_fixture, reset,
    set_password,
)
from time_utils import utc_now

SUBMIT = "/parent-portal/register/enrollment"
IDENTITY = "/parent-portal/register/identity"
PASSWORD = "Sample!9473-CareFlow"
ORIGINAL = dict(phone="09011112222", workplace="試験会社", workplace_address="勤務先住所", workplace_phone="0311112222")
UPDATED = dict(phone="09033334444", workplace="新しい勤務先", workplace_address="新しい住所", workplace_phone="0355556666")


@pytest.fixture
def pilot(monkeypatch):
    yield from pilot_fixture.__wrapped__(monkeypatch)


def delivered(pilot):
    key, token, code = issue(pilot)
    deliver(pilot, key)
    return key, token, code


def contact_diff(changes):
    return {field: {"old": ORIGINAL[field], "new": new} for field, new in changes.items()}


def assert_automatic(pilot, key, changes):
    client, engine, ids, _ = pilot
    assert not client.cookies.get(REGISTRATION_COOKIE)
    with Session(engine) as session:
        reg = session.get(ParentRegistrationRequest, key)
        assert reg.status == "approved" and reg.submitted_at and reg.reviewed_at
        assert reg.reviewed_by_user_id is None and reg.matched_child_id == ids["child"]
        assert reg.completion_token_hash and not reg.completed_at
        entry = session.get(ParentEnrollment, key)
        assert entry.applied_at and entry.submitted_data["_qr_auto"] is True
        assert entry.submitted_data["_qr_contact_changes"] == contact_diff(changes)
        qr = session.get(ParentNamedQR, key)
        assert qr.protected_code is None and qr.protected_token is None
        assert session.exec(select(PasswordCredential)).one().password_hash is None
        assert not session.exec(select(ChildProfileChangeRequest)).all()
        assert not session.exec(select(ParentCredentialProvisioningAudit).where(
            ParentCredentialProvisioningAudit.operation == "registration_approve",
            ParentCredentialProvisioningAudit.actor_user_id == ids["actor"],
        )).all()
        event = session.exec(select(AuthenticationEvent).where(
            AuthenticationEvent.event_type == "registration_auto_approved",
            AuthenticationEvent.parent_account_id == reg.parent_account_id,
        ).order_by(AuthenticationEvent.id.desc())).first()
        assert event and event.staff_user_id is None and event.result == "success"
        rehearsal = entry.source_snapshot.get("test_registration")
        assert event.reason_code == ("named_qr_test" if rehearsal else "named_qr_identity_match")
        mail = session.exec(select(ParentMailDelivery).where(
            ParentMailDelivery.registration_request_id == key, ParentMailDelivery.message_type == "completion",
        )).one()
        hours = int(parent_auth.INVITATION_TTL.total_seconds() // 3600)
        assert f"{hours}時間有効" in mail.body and "個別QRでの本人確認が完了しました" in mail.body
        assert ("テスト登録" in mail.body) == bool(rehearsal)
        assert ("変更した連絡先" in mail.body) == bool(changes and not rehearsal)
    assert not client.get("/parent-accounts/").context["pending_registrations"]
    assert completion_token(pilot, key)


def assert_contacts(session, ids, account_id, expected):
    person, other = session.get(Family, ids["family"]).guardian_profiles()
    assert person["parent_account_id"] == account_id and other["first_name"] == "太郎"
    account = session.get(ParentAccount, account_id)
    assert account.email == person["email"] == EMAIL
    assert {key: person[key] for key in expected} == expected
    assert {key: getattr(account, key) for key in expected} == expected


@pytest.mark.parametrize("fields", [{}, {"g1_workplace": "", "g1_workplace_phone": "", "g1_workplace_address": ""}])
def test_unchanged_and_omitted_optional_fields_go_straight_to_password_setup(pilot, fields):
    client, engine, ids, _ = pilot
    key, token, code = delivered(pilot)
    account = owner(pilot, key)
    values = submit(pilot, token, code, automatic=True, **fields)
    assert_automatic(pilot, key, {})
    assert send(client, token, code).status_code == 400
    replay = client.post(SUBMIT, data={**values, "named_registration": str(key)}, follow_redirects=False)
    assert replay.status_code == 303 and "invalid" in replay.headers["location"]
    assert review(client, account, key).status_code == 400
    assert "個別QR・自動承認" in client.get(path(account)).text
    finish(pilot, key, PASSWORD)
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, key).status == "completed"
        assert_contacts(session, ids, account, ORIGINAL)
        link = session.exec(select(ParentChildLink)).one()
        assert (link.parent_account_id, link.child_id) == (account, ids["child"])
        audit = session.exec(select(ParentChildLinkAudit)).one()
        assert audit.actor_user_id is None and audit.actor_name == "個別QR自動登録"
        assert not session.exec(select(ChildProfileChangeRequest)).all()


@pytest.mark.parametrize("changes", [{field: new} for field, new in UPDATED.items()] + [UPDATED],
                         ids=[*UPDATED, "all-four"])
def test_only_changed_contacts_become_one_request_after_password_setup(pilot, changes):
    client, engine, ids, _ = pilot
    key, token, code = delivered(pilot)
    account = owner(pilot, key)
    submit(pilot, token, code, automatic=True, **{f"g1_{field}": value for field, value in changes.items()})
    assert_automatic(pilot, key, changes)
    with Session(engine) as session:
        assert_contacts(session, ids, account, ORIGINAL)
    completion = completion_token(pilot, key)
    deliver(pilot, key)
    assert client.post(COMPLETE + "/verify", data={"token": completion}, follow_redirects=False).status_code == 303
    assert set_password(client, "short").status_code == 400
    with Session(engine) as session:
        assert not session.exec(select(ChildProfileChangeRequest)).all()
    assert set_password(client, PASSWORD).status_code == 303
    assert set_password(client, PASSWORD).status_code == 400
    assert client.post(COMPLETE + "/verify", data={"token": completion}).status_code == 400
    with Session(engine) as session:
        assert_contacts(session, ids, account, ORIGINAL)
        request = session.exec(select(ChildProfileChangeRequest)).one()
        assert (request.status, request.parent_account_id, request.child_id) == (
            ChildProfileChangeRequestStatus.pending, account, ids["child"]
        )
        assert request.request_data == {
            "_input_scope": "named_qr_contact_v1", "registration_id": str(key),
            "family_id": ids["family"], "guardian_order": 1, "changes": contact_diff(changes),
        }
        assert {field: (item["old"], item["new"]) for field, item in request.change_details.items()} == {
            field: (ORIGINAL[field], value) for field, value in changes.items()
        }
        url = f"/child-change-requests/{request.id}"
    assert client.get(url).context["can_approve"]
    result = client.post(url + "/approve", follow_redirects=False)
    assert result.status_code == 303 and result.headers["location"] == url + "?notice=approved"
    with Session(engine) as session:
        assert_contacts(session, ids, account, {**ORIGINAL, **changes})
        assert session.exec(select(ChildProfileChangeRequest)).one().status == ChildProfileChangeRequestStatus.approved


@pytest.mark.parametrize("field,value", [
    ("last_name", "見本"), ("first_name", "華"), ("last_name_kana", "ミホン"),
    ("first_name_kana", "ハナコ"), ("relationship", "叔母"),
])
def test_identity_edits_still_require_staff_review_even_with_forged_flags(pilot, field, value):
    client, engine, ids, _ = pilot
    key, token, code = delivered(pilot)
    account = owner(pilot, key)
    submit(pilot, token, code, **{f"g1_{field}": value}, g1_phone=UPDATED["phone"],
           _qr_auto="true", _qr_contact_changes="{}", test_registration="true", child_id=ids["sibling"])
    with Session(engine) as session:
        reg = session.get(ParentRegistrationRequest, key)
        assert reg.status == "pending_review" and not reg.reviewed_at and not reg.completion_token_hash
        data = session.get(ParentEnrollment, key).submitted_data
        assert not data.get("_qr_auto") and not data.get("_qr_contact_changes")
        assert not session.exec(select(ParentMailDelivery).where(ParentMailDelivery.message_type == "completion")).all()
        assert not session.exec(select(ParentChildLink)).all()
        assert session.get(Family, ids["family"]).guardian_profiles()[0]["phone"] == ORIGINAL["phone"]
    assert review(client, account, key, enrollment_confirmed="").status_code == 400
    assert approve(pilot, key) == account
    finish(pilot, key, PASSWORD)
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, key).reviewed_by_user_id == ids["actor"]
        assert session.get(Family, ids["family"]).guardian_profiles()[0][field] == value
        assert_contacts(session, ids, account, {**ORIGINAL, "phone": UPDATED["phone"]})
        assert session.exec(select(ParentChildLink)).one().child_id == ids["child"]
        assert not session.exec(select(ChildProfileChangeRequest)).all()


def test_unchanged_email_invitation_cannot_opt_into_the_individual_qr_flow(pilot):
    client, engine, ids, _ = pilot
    key, _, token = invite(pilot, child_id=ids["child"], guardian_order=1)
    form = open_form(client, token, guardian_only=True)
    result = client.post(SUBMIT, data={**form.context["values"], "_qr_auto": "true"})
    assert result.status_code == 200 and "初回入力を受け付けました" in result.text
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, key).status == "pending_review"
        assert not session.get(ParentEnrollment, key).submitted_data.get("_qr_auto")
        assert not session.exec(select(ParentChildLink)).all()
        assert not session.exec(select(ParentMailDelivery).where(ParentMailDelivery.message_type == "completion")).all()


@pytest.mark.parametrize("linked", [False, True], ids=["new", "existing"])
def test_rehearsals_repeat_both_automatic_paths_without_ledger_changes_or_new_access(pilot, linked):
    client, engine, ids, _ = pilot
    account = active_account(pilot) if linked else owner(pilot, issue(pilot)[0])
    designate(pilot, account)
    before = ledger(pilot)
    for changes in ({}, UPDATED):
        reset(pilot, account)
        key, token, code = delivered(pilot)
        assert owner(pilot, key) == account
        submit(pilot, token, code, automatic=True, **{f"g1_{field}": value for field, value in changes.items()})
        assert_automatic(pilot, key, changes)
        assert ledger(pilot) == before
        finish(pilot, key, PASSWORD, test_login=True)
        assert ledger(pilot) == before
        with Session(engine) as session:
            assert session.get(ParentRegistrationRequest, key).status == "completed"
            assert not session.exec(select(ChildProfileChangeRequest)).all()
            links = [(row.parent_account_id, row.child_id) for row in session.exec(select(ParentChildLink))]
            assert links == ([(account, ids["child"])] if linked else [])
        assert client.get(f"/parent-portal/children/{ids['child']}/profile", follow_redirects=False).status_code != 200


def test_automatic_approval_rechecks_the_guardian_and_requires_valid_input(pilot):
    client, engine, _, _ = pilot
    key, token, code = delivered(pilot)
    assert send(client, token, code).json()["verified"]
    form = client.get(IDENTITY)
    data = {**form.context["values"], "named_registration": str(key)}
    assert client.post(SUBMIT, data={**data, "g1_phone": ""}).status_code == 400
    change_person(pilot, 1, email="corrected@example.test")
    result = client.post(SUBMIT, data=data, follow_redirects=False)
    assert result.status_code == 303 and "invalid" in result.headers["location"]
    with Session(engine) as session:
        assert not session.get(ParentRegistrationRequest, key).completion_token_hash
        assert not session.get(ParentEnrollment, key).applied_at
        assert not session.exec(select(ParentMailDelivery).where(ParentMailDelivery.message_type == "completion")).all()
        assert not session.exec(select(ParentChildLink)).all()


def test_queue_failure_rolls_back_the_link_and_allows_retry_without_a_second_paper(pilot, monkeypatch):
    client, engine, _, _ = pilot
    key, token, code = delivered(pilot)
    assert send(client, token, code).json()["verified"]
    form = client.get(IDENTITY)
    data = {**form.context["values"], "named_registration": str(key)}
    before = ledger(pilot)

    def fail(*args, **kwargs):
        raise ValueError("案内メールの作成に失敗しました")

    with monkeypatch.context() as patch:
        patch.setattr(parent_auth, "_queue_registration_mail", fail)
        assert client.post(SUBMIT, data=data).status_code == 400
    assert ledger(pilot) == before
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, key).status == "invited"
        assert not session.get(ParentEnrollment, key).submitted_data
        assert not session.exec(select(ParentChildLink)).all()
        assert not session.exec(select(ParentChildLinkAudit)).all()
    assert "パスワードを設定してください" in client.post(SUBMIT, data=data).text
    assert_automatic(pilot, key, {})


@pytest.mark.parametrize("stage", ["email", "password"])
def test_password_setup_rechecks_the_person_and_child_access(pilot, stage):
    client, engine, ids, _ = pilot
    key, token, code = delivered(pilot)
    submit(pilot, token, code, automatic=True, g1_phone=UPDATED["phone"])
    completion = completion_token(pilot, key)
    deliver(pilot, key)
    if stage == "email":
        change_person(pilot, 1, first_name="別人")
        assert client.post(COMPLETE + "/verify", data={"token": completion}).status_code == 400
    else:
        assert client.post(COMPLETE + "/verify", data={"token": completion}, follow_redirects=False).status_code == 303
        with Session(engine) as session:
            account = session.get(ParentRegistrationRequest, key).parent_account_id
            session.add(ParentChildLink(parent_account_id=account, child_id=ids["sibling"]))
            session.commit()
        assert set_password(client, PASSWORD).status_code == 400
    with Session(engine) as session:
        assert session.exec(select(PasswordCredential)).one().password_hash is None
        assert not session.exec(select(ChildProfileChangeRequest)).all()


def test_expired_setup_email_does_not_submit_any_contact_change(pilot):
    client, engine, _, _ = pilot
    key, token, code = delivered(pilot)
    submit(pilot, token, code, automatic=True, g1_phone=UPDATED["phone"])
    completion = completion_token(pilot, key)
    deliver(pilot, key)
    with Session(engine) as session:
        registration = session.get(ParentRegistrationRequest, key)
        registration.completion_expires_at = utc_now() - timedelta(seconds=1)
        session.add(registration)
        session.commit()
    assert client.post(COMPLETE + "/verify", data={"token": completion}).status_code == 400
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, key).status == "expired"
        assert not session.exec(select(ChildProfileChangeRequest)).all()


def test_guardian_two_can_supply_a_missing_phone_without_editing_guardian_one(pilot):
    client, engine, ids, _ = pilot
    change_person(pilot, 1, email="other@example.test")
    change_person(pilot, 2, email=EMAIL, first_name_kana="タロウ", last_name_kana="ケンショウ")
    key, token, code = issue(pilot, order=2)
    deliver(pilot, key)
    submit(pilot, token, code, automatic=True, g1_phone=UPDATED["phone"])
    finish(pilot, key, PASSWORD)
    with Session(engine) as session:
        request = session.exec(select(ChildProfileChangeRequest)).one()
        assert request.request_data["guardian_order"] == 2
        assert request.request_data["changes"] == {"phone": {"old": "", "new": UPDATED["phone"]}}
        assert request.change_details["phone"]["old"] == "未登録"
        url = f"/child-change-requests/{request.id}/approve"
    assert "notice=approved" in client.post(url, follow_redirects=False).headers["location"]
    with Session(engine) as session:
        first, second = session.get(Family, ids["family"]).guardian_profiles()
        assert first["phone"] == ORIGINAL["phone"] and not first.get("parent_account_id")
        assert second["phone"] == UPDATED["phone"]
        assert second["parent_account_id"] == session.exec(select(ParentAccount)).one().id


def test_reject_only_the_contact_change_and_keep_login_and_other_records(pilot):
    client, engine, ids, app = pilot
    with Session(engine) as session:
        own, other = session.get(Family, ids["family"]).guardian_profiles()
        session.add(Guardian(id=81, child_id=ids["child"], **own))
        session.add(Guardian(id=82, child_id=ids["child"], phone="000-0000", **other))
        sibling = session.get(Child, ids["sibling"])
        sibling.home_address = "個別の住所"
        session.commit()
    key, token, code = delivered(pilot)
    account = owner(pilot, key)
    submit(pilot, token, code, automatic=True, g1_phone=UPDATED["phone"])
    finish(pilot, key, PASSWORD)
    with Session(engine) as session:
        request_id = session.exec(select(ChildProfileChangeRequest.id)).one()
        url = f"/child-change-requests/{request_id}"
    admin = app.dependency_overrides[get_current_staff_user]
    app.dependency_overrides[get_current_staff_user] = lambda: StaffUser(
        role=Role.CAN_EDIT, name="一般職員", user_id=ids["actor"], can_manage_child_records=False,
    )
    try:
        assert client.post(url + "/approve").status_code == 403
        assert client.post(url + "/reject").status_code == 403
    finally:
        app.dependency_overrides[get_current_staff_user] = admin
    assert "引き続き利用できます" in client.post(url + "/reject").text
    assert client.post(url + "/approve", follow_redirects=False).headers["location"] == url
    assert client.get(f"/parent-portal/children/{ids['child']}/profile").status_code == 200
    client.cookies.clear()
    assert login(client, PASSWORD).headers["location"] == "/parent-portal/"
    with Session(engine) as session:
        assert session.get(ChildProfileChangeRequest, request_id).status == ChildProfileChangeRequestStatus.rejected
        assert_contacts(session, ids, account, ORIGINAL)
        assert session.get(Guardian, 81).parent_account_id == account
        assert session.get(Guardian, 82).phone == "000-0000"
        assert session.get(Child, ids["sibling"]).home_address == "個別の住所"


@pytest.mark.parametrize("first,conflict", [("normal", True), ("qr", True), ("qr", False)])
def test_regular_and_qr_requests_stay_separate_and_preserve_newer_contacts(pilot, first, conflict):
    client, engine, ids, _ = pilot
    key, token, code = delivered(pilot)
    account = owner(pilot, key)
    submit(pilot, token, code, automatic=True, g1_phone=UPDATED["phone"], g1_workplace=UPDATED["workplace"])
    finish(pilot, key, PASSWORD)
    with Session(engine) as session:
        qr_request = session.exec(select(ChildProfileChangeRequest)).one()
        qr_id, qr_data = qr_request.id, qr_request.request_data
    profile = f"/parent-portal/children/{ids['child']}/profile"
    form = client.get(profile)
    assert form.status_code == 200 and form.context["form_data"]["g1_phone"] == ORIGINAL["phone"]
    data = {key: value for key, value in form.context["form_data"].items() if isinstance(value, (int, str))}
    correction = "09077778888"
    change = {"g1_phone": correction} if conflict else {"home_address": "新居の住所"}
    assert client.post(profile, data={**data, **change}, follow_redirects=False).status_code == 303
    with Session(engine) as session:
        assert session.get(ChildProfileChangeRequest, qr_id).request_data == qr_data
        normal = session.exec(select(ChildProfileChangeRequest).where(ChildProfileChangeRequest.id != qr_id)).one()
        normal_id = normal.id
    first_id, second_id = (normal_id, qr_id) if first == "normal" else (qr_id, normal_id)
    approved = client.post(f"/child-change-requests/{first_id}/approve", follow_redirects=False)
    assert approved.status_code == 303 and "notice=approved" in approved.headers["location"]
    url = f"/child-change-requests/{second_id}"
    expected = {**ORIGINAL, "phone": correction} if first == "normal" else {
        **ORIGINAL, "phone": UPDATED["phone"], "workplace": UPDATED["workplace"],
    }
    if not conflict:
        applied = client.post(url + "/approve", follow_redirects=False)
        assert applied.status_code == 303 and "notice=approved" in applied.headers["location"]
        with Session(engine) as session:
            assert session.get(Family, ids["family"]).home_address == "新居の住所"
            assert_contacts(session, ids, account, expected)
        return
    assert not client.get(url).context["can_approve"]
    blocked = client.post(url + "/approve", follow_redirects=False)
    assert blocked.status_code == 303 and blocked.headers["location"] == url + "?notice=conflict"
    with Session(engine) as session:
        assert session.get(ChildProfileChangeRequest, second_id).status == ChildProfileChangeRequestStatus.pending
        assert_contacts(session, ids, account, expected)
    rejected = client.post(url + "/reject", data={"review_note": "変更済み"}, follow_redirects=False)
    assert rejected.status_code == 303 and "notice=rejected" in rejected.headers["location"]
    with Session(engine) as session:
        assert session.get(ChildProfileChangeRequest, second_id).status == ChildProfileChangeRequestStatus.rejected
        assert_contacts(session, ids, account, expected)
