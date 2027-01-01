"""Synthetic, local-only SD-132 route tests; not part of the deployed image."""

from datetime import date
from types import SimpleNamespace
import json
import re

from lxml import html
import pytest
from sqlmodel import Session, select

import auth
import parent_auth
import parent_trial as trial
from models import (
    Child,
    Family,
    ParentAccount,
    ParentChildLink,
    ParentPushSubscription,
    ChildStatus,
)
from test_guardian_account_sync import pilot as base
from local_auth import hash_password

URL = trial.PUBLIC


def snapshot(engine):
    with engine.connect() as db:
        return {
            t: db.exec_driver_sql('SELECT * FROM "' + t + '" ORDER BY rowid').fetchall()
            for t in db.exec_driver_sql(
                "select name from sqlite_master where type='table'"
            ).scalars()
        }


@pytest.fixture
def lab(monkeypatch, tmp_path):
    monkeypatch.setenv("HOIKUICT_TRIAL_DIR", str(tmp_path))
    monkeypatch.setenv("HOIKUICT_SECRET_KEY", "practice-only-test-key-" * 3)
    fixture = base.__wrapped__(monkeypatch)
    client, engine, ids, app = next(fixture)
    mailbox = []
    monkeypatch.setattr(trial, "send_auth_mail", lambda **kw: mailbox.append(kw))
    monkeypatch.setenv("HOIKUICT_PARENT_MAIL_TRANSPORT", "smtp")
    with Session(engine) as s:
        a = ParentAccount(email="parent@example.test", display_name="動作確認用")
        s.add(a)
        s.flush()
        aid = a.id
        cred = parent_auth.ensure_parent_credential(s, a)
        cred.password_hash = hash_password("Normal_Test_Pass823!")
        s.add(cred)
        parent_auth._create_parent_auth_session(s, a, cred)
        s.add(
            ParentPushSubscription(
                parent_account_id=aid,
                endpoint="https://push.example.test",
                endpoint_hash="test",
                p256dh_key="test",
                auth_key="test",
                environment="test",
            )
        )
        for k in range(95):
            s.add(
                Child(
                    last_name="架空",
                    first_name=str(k),
                    last_name_kana="カクウ",
                    first_name_kana="コ",
                    birth_date=date(2021, 5, 4),
                    enrollment_date=date(2025, 5, 1),
                    family_id=ids["other"],
                )
            )
        s.flush()
        for key in s.exec(select(Child.id)):
            s.add(ParentChildLink(parent_account_id=aid, child_id=key))
        s.commit()
        t = trial.resolve(s, aid, ids["child"], 1)
        (tmp_path / "target.json").write_text(json.dumps(t.config))
    path = trial.STAFF.format(account_id=aid)
    try:
        yield SimpleNamespace(
            c=client,
            engine=engine,
            ids=ids,
            app=app,
            path=path,
            mail=mailbox,
            t=t,
            tmp=tmp_path,
        )
    finally:
        fixture.close()


def staff_form(lab, action, **extra):
    res = lab.c.get(lab.path)
    panel = res.context["trial"]
    return dict(
        dict(
            action=action,
            version=panel["version"],
            target=panel["target"],
            confirmed="yes",
            days="4",
        ),
        **extra,
    )


def staff(lab, action, **extra):
    return lab.c.post(lab.path, data=staff_form(lab, action, **extra))


def issue(lab):
    r = staff(lab, "issue")
    assert r.status_code == 200 and "テスト用紙" in r.text
    assert "data:image/png;base64," in r.text
    assert lab.mail[-1]["recipient"] == lab.t.email
    assert lab.mail[-1]["subject"].startswith("【テスト用】")
    row = trial.store.read()
    assert row["code"] in lab.mail[-1]["body"] and row["code"] not in r.text
    return dict(action="verify", code=row["code"], token=row["token"])


def form(lab):
    answer = issue(lab)
    r = lab.c.post(URL + "/code", data=answer)
    assert r.status_code == 200 and r.context["trial_mode"] is True
    assert "家族" not in r.context["values"].values()
    assert len(r.context["values"]) == 9
    assert html.fromstring(r.text).xpath(
        '//form[@id="guardian-registration-form"]/@action'
    ) == [URL + "/profile"]
    return dict(
        r.context["values"],
        named_registration=r.context["enrollment"].registration_request_id,
    )


def complete(lab):
    c = lab.c
    link = re.search(
        r"https://testserver/parent-portal/register/trial/complete#token=\S+",
        lab.mail[-1]["body"],
    )[0]
    r = c.post(URL + "/exchange", data={"token": link})
    assert r.status_code == 200 and "trial_id" in r.context
    assert c.post(URL + "/exchange", data={"token": link}).status_code == 400
    key = r.context["trial_id"]
    data = dict(trial_id=key, password="Only_Trial_9723!", password_confirmation="bad")
    assert c.post(URL + "/complete", data=data).status_code == 400
    data["password_confirmation"] = data["password"]
    assert (
        c.post(URL + "/complete", data=dict(data, trial_id="stale")).status_code == 400
    )
    r = c.post(URL + "/complete", data=data)
    assert r.status_code == 200 and "テストが完了しました" in r.text
    assert data["password"] not in r.text
    assert c.post(URL + "/complete", data=data).status_code == 400
    assert trial.store.read()["state"] == "completed"


def test_repeat_without_changing_live_account(lab):
    c = lab.c
    before = snapshot(lab.engine)
    main = c.get(lab.path.removesuffix("/trial"))
    assert main.context["trial"]["child_count"] == 97
    assert "同じメールで個別QR登録を試す" in main.text
    assert "テスト登録をリセット" not in main.text
    c.cookies.set("hoikuict_parent_registration", "keep-normal-flow")
    for fields in ({}, {"g1_workplace": "テスト先"}, {"g1_first_name": "華"}):
        values = form(lab)
        assert (
            c.post(URL + "/profile", data=dict(values, g1_phone="")).status_code == 400
        )
        assert (
            c.post(
                URL + "/profile", data=dict(values, named_registration="old")
            ).status_code
            == 400
        )
        r = c.post(URL + "/profile", data=dict(values, **fields))
        assert r.status_code == 200
        assert c.post(URL + "/profile", data=values).status_code == 400
        if "g1_first_name" in fields:
            assert trial.store.read()["state"] == "pending_review"
            assert (
                "テストの提出内容を確認" in c.get(lab.path.removesuffix("/trial")).text
            )
            assert "華" in c.get(lab.path).text
            assert staff(lab, "approve", confirmed="").status_code == 400
            assert staff(lab, "approve").status_code == 200
        assert trial.store.read()["state"] == "approved"
        complete(lab)
        assert c.cookies.get("hoikuict_parent_registration") == "keep-normal-flow"
        assert snapshot(lab.engine) == before
    assert len(lab.mail) == 6


def test_cancel_reject_reissue_code_limit(lab):
    assert staff(lab, "issue", confirmed="").status_code == 400
    first = issue(lab)
    assert staff(lab, "reveal").json() == {"code": first["code"]}
    assert staff(lab, "reveal", confirmed="").status_code == 400
    old = staff_form(lab, "cancel")
    new = issue(lab)
    assert first["token"] != new["token"]
    assert lab.c.post(lab.path, data=old).status_code == 400
    assert lab.c.post(URL + "/code", data=first).status_code == 400
    assert staff(lab, "cancel").status_code == 200
    assert lab.c.post(URL + "/code", data=new).status_code == 400
    profile = form(lab)
    assert lab.c.post(URL + "/quit", data=profile).status_code == 200
    assert lab.c.post(URL + "/profile", data=profile).status_code == 400
    profile = form(lab)
    assert (
        lab.c.post(
            URL + "/profile", data=dict(profile, g1_relationship="父")
        ).status_code
        == 200
    )
    assert staff(lab, "reject", reason="").status_code == 400
    assert staff(lab, "reject", reason="テスト").status_code == 200
    assert trial.store.read()["state"] == "rejected"
    code = issue(lab)
    for i in range(5):
        assert (
            lab.c.post(URL + "/code", data=dict(code, code="abcdef")).status_code == 400
        )
    assert lab.c.post(URL + "/code", data=code).status_code == 400
    assert len(lab.mail) == 5


def test_changes_after_issue_and_wrong_target(lab):
    answer = issue(lab)
    assert lab.c.get(trial.STAFF.format(account_id=9999)).status_code == 404
    assert staff(lab, "issue", target="other").status_code == 400
    with Session(lab.engine) as s:
        family = s.get(Family, lab.ids["family"])
        rows = family.guardian_profiles()
        family.shared_profile = {"guardians": [dict(rows[0], phone="0000000"), rows[1]]}
        s.add(family)
        s.commit()
    r = lab.c.get(lab.path)
    assert r.context["trial"]["state"] == "stale" and not r.context["trial"]["paper"]
    assert lab.c.post(URL + "/code", data=answer).status_code == 400
    profile = form(lab)
    with Session(lab.engine) as s:
        child = s.get(Child, lab.ids["child"])
        child.status = ChildStatus.withdrawn
        s.add(child)
        s.commit()
    assert lab.c.post(URL + "/profile", data=profile).status_code == 400
    assert lab.c.get(lab.path).status_code == 404
    assert len(lab.mail) == 2


def test_admin_only_unconfigured_and_no_session(lab):
    c = lab.c
    for path in ("/code", "/complete"):
        r = c.get(URL + path)
        assert (
            r.status_code == 200
            and "no-store" in r.headers["Cache-Control"]
            and lab.t.email not in r.text
        )
    assert c.get(URL + "/profile").status_code == 400
    payload = staff_form(lab, "issue")
    cfg = lab.tmp / "target.json"
    cfg.rename(lab.tmp / "disabled")
    assert c.get(lab.path).status_code == 404
    assert (
        "同じメールで個別QR登録を試す"
        not in c.get(lab.path.removesuffix("/trial")).text
    )
    (lab.tmp / "disabled").rename(cfg)
    lab.app.dependency_overrides[auth.get_current_staff_user] = lambda: auth.StaffUser(
        role=auth.Role.CAN_EDIT, name="編集者", user_id=lab.ids["actor"]
    )
    assert c.get(lab.path).status_code == 403
    assert c.post(lab.path, data=payload).status_code == 403
    assert not lab.mail
