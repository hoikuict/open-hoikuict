"""First registration must end with an explicit, separate parent login."""

import pytest
from sqlmodel import Session, select

from auth import LocalPasswordParentPortalAuthBackend
from models import ParentMailDelivery, ParentRegistrationRequest
from routers.parent_auth import REGISTRATION_COOKIE
from test_guardian_account_sync import pilot as pilot_fixture
from test_parent_enrollment import invite, open_form, profile, review


SETUP = "/parent-portal/register/complete"
DONE = "/parent-portal/register/completed"
LOGIN = "/parent-portal/login"
FIRST_LOGIN = LOGIN + "?first_login=1"
EMAIL = "intake@example.test"
PASSWORD = "River!7892Long-Phrase"
SUCCESS = "パスワードを設定しました"
FIRST_LABEL = "メールアドレス（ログインID）"


@pytest.fixture
def pilot(monkeypatch):
    yield from pilot_fixture.__wrapped__(monkeypatch)


@pytest.fixture
def approved(pilot):
    client, engine, _, _ = pilot
    registration_id, account_id, invite_token = invite(pilot)
    open_form(client, invite_token)
    assert client.post("/parent-portal/register/enrollment", data=profile()).status_code == 200
    assert review(client, account_id, registration_id).status_code == 303
    with Session(engine) as session:
        mail = session.exec(select(ParentMailDelivery).where(
            ParentMailDelivery.message_type == "completion",
            ParentMailDelivery.registration_request_id == registration_id,
        )).one()
        token = mail.body.split("#")[1].split()[0]
    assert client.post(SETUP + "/verify", data={"token": token}).status_code == 200
    return registration_id, token


def test_completed_registration_requires_manual_first_login(pilot, approved):
    client, engine, _, _ = pilot
    registration_id, token = approved
    session_cookie = LocalPasswordParentPortalAuthBackend().cookie_name
    response = client.post(SETUP, data={
        "password": PASSWORD, "password_confirmation": PASSWORD,
    }, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == DONE
    assert REGISTRATION_COOKIE not in client.cookies
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, registration_id).status == "completed"

    page = client.get(DONE)
    assert page.status_code == 200 and SUCCESS in page.text
    assert "保護者ログイン画面へ" in page.text and f'href="{FIRST_LOGIN}"' in page.text
    assert page.text.count(FIRST_LOGIN) == 1 and 'target="_blank"' not in page.text
    assert "<form" not in page.text and "refresh" not in page.text.lower()
    assert "no-store" in page.headers["cache-control"]
    assert page.headers["referrer-policy"] == "no-referrer"
    reload = client.get(DONE, follow_redirects=False)
    assert reload.status_code == 303 and reload.headers["location"] == LOGIN

    form = client.get(FIRST_LOGIN)
    assert FIRST_LABEL in form.text and SUCCESS not in form.text
    assert f'action="{FIRST_LOGIN}"' in form.text
    assert 'name="login_id"' in form.text and 'name="password"' in form.text
    assert 'href="/parent-portal/reset"' in form.text
    for result in (response, page, form):
        for value in (EMAIL, PASSWORD, token):
            assert value not in result.text and value not in result.headers.get("set-cookie", "")
    assert session_cookie not in client.cookies

    retry = client.post(FIRST_LOGIN, data={"login_id": EMAIL, "password": "Mistyped!2026"})
    assert retry.status_code == 400 and FIRST_LABEL in retry.text
    assert SUCCESS not in retry.text and "Mistyped!2026" not in retry.text
    assert session_cookie not in client.cookies
    login = client.post(FIRST_LOGIN, data={
        "login_id": EMAIL, "password": PASSWORD,
    }, follow_redirects=False)
    assert login.status_code == 303 and login.headers["location"] == "/parent-portal/"
    assert session_cookie in client.cookies
    assert client.get("/parent-portal/children/profile").status_code == 200


def test_password_mismatch_does_not_display_or_consume_completion(pilot, approved):
    client, engine, _, _ = pilot
    registration_id, _ = approved
    response = client.post(SETUP, data={
        "password": PASSWORD, "password_confirmation": PASSWORD + "x",
    })
    assert response.status_code == 400 and "確認用パスワードが一致しません" in response.text
    assert SUCCESS not in response.text and PASSWORD not in response.text
    with Session(engine) as session:
        assert session.get(ParentRegistrationRequest, registration_id).status == "approved"
    direct = client.get(DONE, follow_redirects=False)
    assert direct.status_code == 303 and direct.headers["location"] == LOGIN
    retry = client.post(SETUP, data={"password": PASSWORD, "password_confirmation": PASSWORD})
    assert retry.status_code == 200 and SUCCESS in retry.text


def test_plain_login_and_password_reset_keep_existing_guidance(pilot):
    client = pilot[0]
    direct = client.get(DONE)
    assert direct.url.path == LOGIN and not direct.url.query
    assert "ログインID" in direct.text and FIRST_LABEL not in direct.text
    assert SUCCESS not in direct.text
    reset = client.get(LOGIN + "?password_changed=1")
    assert SUCCESS in reset.text and FIRST_LABEL not in reset.text
