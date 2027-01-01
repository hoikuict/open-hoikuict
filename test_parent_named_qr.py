"""End-to-end named paper registration using an isolated ledger and synthetic mail."""
from datetime import timedelta
from unittest import mock
from uuid import UUID

import pytest
from sqlmodel import Session, select

import parent_auth
import parent_named_qr as qr
from auth import Role, StaffUser
from models import (
    Family, ParentAccount, ParentChildLink, ParentCredentialProvisioningAudit,
    ParentMailDelivery, ParentNamedQR, ParentRegistrationRequest, ParentRegistrationSession,
)
from routers import parent_auth as routes
from test_guardian_account_sync import pilot as pilot_fixture
from test_parent_enrollment import profile
from time_utils import ensure_utc, utc_now

STAFF = "/parent-accounts/enrollment/named-qr"
ENTRY = "/parent-portal/register/named-qr"


@pytest.fixture
def pilot(monkeypatch):
    yield from pilot_fixture.__wrapped__(monkeypatch)


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("HOIKUICT_SECRET_KEY", "test-only-key-" * 4)


def page(pilot, order=1):
    client, _, ids, _ = pilot
    return client.get("/parent-accounts/enrollment/new", params={"child_id": ids["child"], "guardian_order": order})


def args(pilot, order=1):
    data = page(pilot, order).context["named"]
    return dict(child_id=pilot[2]["child"], guardian_order=order, registration_id=data["registration_id"],
                target=data["target"], confirmed="yes")


def issue(pilot, order=1, *, days=4, action="issue"):
    client, engine, _, _ = pilot
    r = client.post(STAFF, data={**args(pilot, order), "days": days, "action": action})
    assert r.status_code == 200 and r.context["named"]["state"] == "issued", r.text[-1600:]
    assert r.context["paper"]["qr_src"].startswith("data:image/png;base64,")
    key = UUID(r.context["named"]["registration_id"])
    with Session(engine) as session:
        reg = session.get(ParentRegistrationRequest, key)
        row = session.get(ParentNamedQR, key)
        assert reg.invitation_token_hash is None
        assert ensure_utc(reg.invitation_expires_at) - ensure_utc(reg.created_at) == timedelta(days=days)
        return key, qr._open(row.protected_token), qr._open(row.protected_code)


def deliver(pilot, key):
    with Session(pilot[1]) as session:
        parent_auth.dispatch_pending_parent_mail(session, registration_request_id=key)


def change_person(pilot, order, **fields):
    with Session(pilot[1]) as session:
        family = session.get(Family, pilot[2]["family"])
        profiles = [dict(person) for person in family.guardian_profiles()]
        profiles[order - 1].update(fields)
        family.shared_profile = {"guardians": profiles}
        session.add(family)
        session.commit()


def send(client, token, code):
    return client.post(ENTRY, data={"token": token, "code": code})


def submit(pilot, token, code, *, automatic=False, **changes):
    client = pilot[0]
    r = send(client, token, code)
    assert r.status_code == 200 and r.json() == {"verified": True}, r.text
    form = client.get("/parent-portal/register/identity")
    assert form.status_code == 200
    assert form.context["named_qr"] and len(form.context["values"]) == 9
    values = {**form.context["values"], **changes}
    named_id = str(form.context["enrollment"].registration_request_id)
    assert f'name="named_registration" value="{named_id}"' in form.text
    result = client.post("/parent-portal/register/enrollment", data={**values, "named_registration": named_id})
    expected = "パスワードを設定してください" if automatic else "初回入力を受け付けました"
    assert result.status_code == 200 and expected in result.text, result.text[-1300:]
    return values


def approve(pilot, key):
    with Session(pilot[1]) as session:
        account = session.get(ParentRegistrationRequest, key).parent_account_id
    r = pilot[0].post(f"/parent-accounts/{account}/authentication/registrations/{key}/review",
                      data={"decision": "approve", "enrollment_confirmed": "yes"}, follow_redirects=False)
    assert r.status_code == 303, r.text[-2500:]
    return account


def test_two_printed_qrs_use_the_facility_url_and_only_registration_is_personal(pilot, monkeypatch):
    client, _, ids, _ = pilot
    base = "https://nursery.example.test:8443"
    monkeypatch.setenv("HOIKUICT_PARENT_REGISTRATION_BASE_URL", base + "/")
    assert page(pilot).context["paper"] is None
    key, token, code = issue(pilot, days=3)
    with mock.patch.object(qr.qrcode, "make", wraps=qr.qrcode.make) as make:
        response = client.get(
            "/parent-accounts/enrollment/new", params={"child_id": ids["child"], "guardian_order": 1},
            headers={"Host": "other.example.test", "X-Forwarded-Host": "other.example.test"},
        )
    assert [call.args[0] for call in make.call_args_list] == [
        f"{base}{ENTRY}#{token}", f"{base}/parent-portal/login",
    ]
    paper = response.context["paper"]
    assert paper["login_qr_src"].startswith("data:image/png;base64,")
    assert paper["qr_src"] != paper["login_qr_src"]
    sheet = response.text.split('class="named-qr-paper"', 1)[1].split("</aside>", 1)[0]
    initial, login = sheet.split("普段のログインはこちらから")
    assert sheet.count("<img ") == 2 and "確認用見本" not in sheet
    assert "初回登録用のQRコード" in initial and paper["qr_src"] in initial
    assert "初回登録の有効期限" in initial and "発行から3日間" in initial
    hours = int(parent_auth.INVITATION_TTL.total_seconds() // 3600)
    assert f"案内メールが届いたら、{hours}時間以内にパスワードを設定" in initial
    assert "氏名・カナ・続柄を変更した場合は、園の承認後に届きます" in initial
    assert paper["login_qr_src"] in login and "ログインIDとパスワード" in login
    assert client.get("/parent-portal/login").status_code == 200
    # The six digits for a three-day handout remain usable after the email-link window.
    deliver(pilot, key)
    with mock.patch.object(qr, "utc_now", return_value=utc_now() + timedelta(hours=71)):
        assert send(client, token, code).json() == {"verified": True}


def test_invalid_public_url_blocks_renewal_and_keeps_original_paper(pilot, monkeypatch):
    issue(pilot)
    before = page(pilot).context["paper"]
    data = {**args(pilot), "action": "renew"}
    with monkeypatch.context() as patch:
        patch.setenv("HOIKUICT_PARENT_REGISTRATION_BASE_URL", "https://nursery.example.test?code=invalid")
        response = pilot[0].post(STAFF, data=data)
        assert response.status_code == 400 and response.context["paper"] is None
    assert page(pilot).context["paper"] == before


def test_paper_delivery_and_approval(pilot, monkeypatch):
    client, engine, ids, _ = pilot
    assert "発行" in page(pilot).text
    before = args(pilot)
    for data in [dict(confirmed=""), dict(days=5), dict(target="bad")]:
        assert client.post(STAFF, data={**before, **data, "action": "issue"}).status_code == 400
    key, token, code = issue(pilot)
    assert client.post(STAFF, data={**before, "action": "issue"}).status_code == 400
    support = {**args(pilot), "action": "reveal"}
    assert client.post(STAFF, data=support).status_code == 400
    assert send(client, token, code).status_code == 400
    mail = []
    # SMTP is replaced entirely. No outgoing connections.
    with monkeypatch.context() as patch:
        patch.setenv("HOIKUICT_PARENT_MAIL_TRANSPORT", "smtp")
        patch.setattr(parent_auth, "send_auth_mail", lambda **values: mail.append(values))
        deliver(pilot, key)
    assert len(mail) == 1 and mail[0]["recipient"] == "parent@example.test"
    assert code in mail[0]["body"] and token not in mail[0]["body"]
    assert "検証" not in mail[0]["body"] and "https:" not in mail[0]["body"]
    assert "初回登録用QRコード" in mail[0]["body"]
    assert client.post(STAFF, data={**support, "confirmed": ""}).status_code == 400
    r = client.post(STAFF, data=support)
    assert r.json()["code"] == code and r.json()["seconds"] == 30 and "no-store" in r.headers["cache-control"]
    assert page(pilot).context["paper"] == page(pilot).context["paper"]
    entry = client.get(ENTRY)
    assert entry.status_code == 200 and "no-store" in entry.headers["cache-control"]
    assert "検証" not in entry.text and "parent@example.test" not in entry.text
    bad = client.post("/parent-portal/register/invite/verify", data={"token": token}, follow_redirects=False)
    assert "入力内容を園に提出" not in bad.text and not client.cookies.get(routes.REGISTRATION_COOKIE)
    with Session(engine) as session:
        assert not session.exec(select(ParentMailDelivery)).one().body
        audit = session.exec(select(ParentCredentialProvisioningAudit).where(
            ParentCredentialProvisioningAudit.operation == "named_qr_view")).one()
        assert audit.actor_user_id == ids["actor"] and code not in audit.reason
    assert submit(pilot, token, code, g1_first_name_kana="ハナコ")["g1_first_name"] == "花"
    assert send(client, token, code).status_code == 400
    assert client.post(STAFF, data=support).status_code == 400
    assert page(pilot).context["named"]["state"] == "pending_review"
    with Session(engine) as session:
        assert session.get(ParentNamedQR, key).protected_token is None
        assert session.get(ParentNamedQR, key).protected_code is None
        assert not session.exec(select(ParentChildLink)).all()
    account = approve(pilot, key)
    with Session(engine) as session:
        link = session.exec(select(ParentChildLink)).one()
        assert link.child_id == ids["child"] and link.parent_account_id == account
        completion = session.exec(select(ParentMailDelivery).where(ParentMailDelivery.message_type == "completion")).one()
        assert completion.recipient == "parent@example.test"
        reg = session.get(ParentRegistrationRequest, key)
        assert reg.status == "approved"
        assert ensure_utc(reg.completion_expires_at) - ensure_utc(reg.reviewed_at) == parent_auth.INVITATION_TTL


def test_separate_guardians_can_finish_in_either_order(pilot):
    client, engine, ids, _ = pilot
    assert page(pilot, 2).context["named"]["state"] == "missing"
    assert client.post(STAFF, data={**args(pilot, 2), "action": "issue", "email": "parent@example.test"}).status_code == 400
    key, token, code = issue(pilot)
    change_person(pilot, 2, email="second@example.test")
    key2, token2, code2 = issue(pilot, 2, days=3)
    mother, father = (page(pilot, order).context["paper"] for order in (1, 2))
    assert mother["qr_src"] != father["qr_src"]
    assert mother["login_qr_src"] == father["login_qr_src"]
    deliver(pilot, key)
    deliver(pilot, key2)
    assert key != key2 and token != token2
    assert send(client, token, "not-a-number").status_code == 400
    submit(pilot, token, code, g1_workplace="架空図書館", g1_first_name_kana="ハナコ")
    first = approve(pilot, key)
    values = submit(pilot, token2, code2, g1_last_name_kana="ケンショウ", g1_first_name_kana="タロウ", g1_phone="00012345678")
    assert values["g1_first_name"] == "太郎"
    second = approve(pilot, key2)
    with Session(engine) as session:
        people = session.get(Family, ids["family"]).guardian_profiles()
        assert [p["parent_account_id"] for p in people] == [first, second]
        assert people[0]["workplace"] == "架空図書館"
        assert len(session.exec(select(ParentChildLink)).all()) == 2


def age_mail(engine):
    with Session(engine) as session:
        for item in session.exec(select(ParentMailDelivery)).all():
            item.created_at = utc_now() - timedelta(minutes=2)
            session.add(item)
        session.commit()


def test_resend_quit_renew_and_cancel(pilot):
    client, engine, _, _ = pilot
    key, token, code = issue(pilot, days=3)
    deliver(pilot, key)
    support = {**args(pilot), "action": "reveal"}
    first_paper = page(pilot).context["paper"]
    assert client.post(ENTRY, data={"token": token, "action": "resend"}).status_code == 400
    age_mail(engine)
    r = client.post(ENTRY, data={"token": token, "action": "resend"})
    assert r.status_code == 200 and r.json() == {"verified": False}
    deliver(pilot, key)
    new_code = client.post(STAFF, data=support).json()["code"]
    assert code != new_code and first_paper == page(pilot).context["paper"]
    assert send(client, token, code).status_code == 400
    assert send(client, token, new_code).status_code == 200
    assert send(client, token, new_code).status_code == 400
    assert client.post(STAFF, data=support).status_code == 400
    cookie = client.cookies.get(routes.REGISTRATION_COOKIE)
    assert "入力を終了" in client.post(ENTRY + "/quit", data={"named_registration": str(key)}).text
    with Session(engine) as session:
        assert session.get(ParentRegistrationSession, parent_auth.token_hash(cookie)).consumed_at
    age_mail(engine)
    assert client.post(STAFF, data={**support, "action": "resend"}).status_code == 200
    deliver(pilot, key)
    assert send(client, token, client.post(STAFF, data=support).json()["code"]).status_code == 200
    fresh, token2, code2 = issue(pilot, action="renew")
    assert fresh != key and token != token2
    renewed = page(pilot).context["paper"]
    assert renewed["qr_src"] != first_paper["qr_src"]
    assert renewed["login_qr_src"] == first_paper["login_qr_src"]
    assert send(client, token, new_code).status_code == 400
    assert client.post("/parent-portal/register/enrollment", data=profile(), follow_redirects=False).status_code == 303
    assert client.post(STAFF, data={**support, "action": "cancel"}).status_code == 400
    assert client.post(STAFF, data={**args(pilot), "action": "cancel"}).status_code == 200
    deliver(pilot, fresh)
    with Session(engine) as session:
        qr2 = session.get(ParentNamedQR, fresh)
        assert not qr2.protected_code and not qr2.protected_token
        assert session.get(ParentMailDelivery, qr2.delivery_id).status == "cancelled"
    assert send(client, token2, code2).status_code == 400
    assert page(pilot).context["named"]["state"] == "cancelled"


def test_failed_attempts_expiry_and_revoked_material(pilot):
    client, engine, _, _ = pilot
    key, token, code = issue(pilot)
    deliver(pilot, key)
    for attempt in range(5):
        r = send(client, token, "000000" if code != "000000" else "000001")
        assert r.status_code == 400
    assert "上限" in r.json()["detail"]
    assert send(client, token, code).status_code == 400
    assert page(pilot).context["named"]["state"] == "expired"
    fresh, new_token, new_code = issue(pilot)
    with Session(engine) as session:
        reg = session.get(ParentRegistrationRequest, fresh)
        reg.invitation_expires_at = utc_now() - timedelta(seconds=1)
        session.add(reg)
        session.commit()
    deliver(pilot, fresh)
    assert page(pilot).context["paper"] is None
    assert send(client, new_token, new_code).status_code == 400
    assert client.post(STAFF, data={**args(pilot), "action": "reveal"}).status_code == 400


def test_stale_ledger_no_longer_sends_and_only_new_address_can_register(pilot):
    client, engine, ids, _ = pilot
    key, token, code = issue(pilot)
    old = args(pilot)
    change_person(pilot, 1, email="updated@example.test")
    assert page(pilot).context["named"]["state"] == "stale"
    deliver(pilot, key)
    with Session(engine) as session:
        assert session.exec(select(ParentMailDelivery)).one().status == "cancelled"
    assert client.post(STAFF, data={**old, "action": "renew"}).status_code == 400
    assert send(client, token, code).status_code == 400
    second, token2, code2 = issue(pilot, action="renew")
    deliver(pilot, second)
    submit(pilot, token2, code2, g1_first_name_kana="ハナコ")
    change_person(pilot, 1, first_name="別名")
    with Session(engine) as session:
        account = session.get(ParentRegistrationRequest, second).parent_account_id
        assert session.get(ParentAccount, account).email == "updated@example.test"
    r = client.post(f"/parent-accounts/{account}/authentication/registrations/{second}/review",
                    data={"decision": "approve", "enrollment_confirmed": "yes"})
    assert r.status_code == 400
    with Session(engine) as session:
        assert not session.exec(select(ParentChildLink)).all()


def test_general_staff_cannot_access_issue_or_reveal(pilot):
    client, _, ids, app = pilot
    key, token, code = issue(pilot)
    deliver(pilot, key)
    values = args(pilot)
    app.dependency_overrides[routes.get_current_staff_user] = lambda: StaffUser(
        role=Role.CAN_EDIT, name="確認用職員", user_id=ids["actor"])
    assert page(pilot).status_code == 403
    for op in ("issue", "renew", "reveal", "resend", "cancel"):
        r = client.post(STAFF, data={**values, "action": op})
        assert r.status_code == 403 and code not in r.text and token not in r.text


def test_two_tabs_cannot_submit_or_end_the_other_parents_session(pilot):
    client, engine, ids, _ = pilot
    change_person(pilot, 2, email="second@example.test")
    a, ta, ca = issue(pilot)
    b, tb, cb = issue(pilot, 2)
    deliver(pilot, a)
    deliver(pilot, b)
    assert send(client, ta, ca).status_code == 200
    assert send(client, tb, cb).status_code == 200
    old_form = {**profile(), "named_registration": str(a)}
    assert client.post("/parent-portal/register/enrollment", data=old_form).status_code == 409
    assert client.post(ENTRY + "/quit", data=old_form).status_code == 409
    form = client.get("/parent-portal/register/identity")
    assert form.context["values"]["g1_first_name"] == "太郎"
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, a).status == "invited"
        assert session.get(ParentRegistrationRequest, b).status == "invited"


def test_address_correction_reuses_only_the_unlinked_account(pilot):
    _, engine, _, _ = pilot
    first, _, _ = issue(pilot)
    change_person(pilot, 1, email="updated@example.test")
    second, _, _ = issue(pilot, action="renew")
    change_person(pilot, 1, email="parent@example.test")
    third, _, _ = issue(pilot, action="renew")
    with Session(engine) as session:
        account = session.exec(select(ParentAccount)).one()
        assert account.email == "parent@example.test"
        for key in (first, second, third):
            assert session.get(ParentRegistrationRequest, key).parent_account_id == account.id
        reg = session.get(ParentRegistrationRequest, third)
        reg.invitation_expires_at = utc_now() - timedelta(minutes=1)
        session.add(reg)
        session.commit()
        qr.expire_unused(session)
        assert reg.status == "expired"
        row = session.get(ParentNamedQR, third)
        assert not row.protected_token and not row.protected_code


def test_submitted_parents_can_be_reviewed_in_reverse_order(pilot):
    _, engine, ids, _ = pilot
    change_person(pilot, 2, email="second@example.test")
    a, ta, ca = issue(pilot)
    b, tb, cb = issue(pilot, 2)
    deliver(pilot, a)
    deliver(pilot, b)
    submit(pilot, ta, ca, g1_workplace="見本会社", g1_first_name_kana="ハナコ")
    submit(pilot, tb, cb, g1_last_name_kana="ケンショウ", g1_first_name_kana="タロウ", g1_phone="00012345678")
    approve(pilot, b)
    approve(pilot, a)
    with Session(engine) as session:
        people = session.get(Family, ids["family"]).guardian_profiles()
        assert people[1]["phone"] == "00012345678"
        assert people[0]["workplace"] == "見本会社"


def test_qr_csrf_and_code_only_mail(pilot, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from csrf import CsrfTokenMiddleware, verify_csrf, CSRF_COOKIE_NAME

    monkeypatch.setenv("HOIKUICT_CSRF_ENFORCE", "1")
    app = FastAPI(dependencies=[Depends(verify_csrf)])
    app.add_middleware(CsrfTokenMiddleware)
    app.include_router(routes.router)
    app.dependency_overrides.update(pilot[3].dependency_overrides)
    data = {**args(pilot), "action": "issue"}
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get(ENTRY).status_code == 200
        assert client.post(STAFF, data=data).status_code == 403
        data["csrf_token"] = client.cookies.get(CSRF_COOKIE_NAME)
        result = client.post(STAFF, data=data)
        key = UUID(result.context["named"]["registration_id"])
        deliver(pilot, key)
        with Session(pilot[1]) as session:
            row = session.get(ParentNamedQR, key)
            values = {"token": qr._open(row.protected_token), "code": qr._open(row.protected_code)}
        assert client.post(ENTRY, data=values).status_code == 403
        assert client.post(STAFF, data={**args(pilot), "action": "reveal"}).status_code == 403
        response = client.post(ENTRY, data={**values, "csrf_token": data["csrf_token"]})
        assert response.json() == {"verified": True}
        assert "no-store" in response.headers["cache-control"]
        assert "httponly" in response.headers["set-cookie"].lower()
