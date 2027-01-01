"""A single, operator-pinned QR rehearsal, independent of live registration and login.

The read-only checks below never infer permission from an address alone. The
binding file is provisioned locally on the intended machine, never by a web form.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hmac
import io
import json
import os
import re
import sqlite3

import qrcode
from sqlmodel import Session, select

from auth_mail import send_auth_mail
from local_auth import normalize_login_id
from models import (
    Child,
    ChildStatus,
    ParentAccount,
    ParentAccountStatus,
    ParentChildLink,
    ParentTestRegistration,
)
from parent_auth import _credential_for_parent
from parent_enrollment import GUARDIAN_FIELDS, QR_IDENTITY_FIELDS
from parent_public_registration import PUBLIC_PATH, public_registration_url
from security_config import is_production
from time_utils import format_jst_datetime
import parent_trial_store as store

PUBLIC = "/parent-portal/register/trial"
STAFF = "/parent-accounts/{account_id}/authentication/trial"
STALE = "テストの対象または状態が変わりました。認証管理から確認し直してください。"
UNAVAILABLE = "このテストを続けられません。管理者に最新のテスト用紙をご確認ください。"
INVALID_LINK = (
    "テスト用の設定メールにある最新のリンクまたは登録コードをご確認ください。"
)


def _signature(label: str, parts: list) -> str:
    secret = os.environ.get("HOIKUICT_SECRET_KEY", "").encode()
    if len(secret) < 32:
        raise ValueError(STALE)
    data = json.dumps([label, *parts], sort_keys=True, default=str).encode()
    return hmac.digest(secret, data, "sha256").hex()


def _base() -> str:
    base = public_registration_url().removesuffix(PUBLIC_PATH)
    if is_production() and not base.startswith("https://"):
        raise ValueError("テストの公開URL設定をご確認ください。")
    return base + PUBLIC


def setting_token(value: str) -> str:
    raw = value.strip().removeprefix(_base() + "/complete#token=")
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,180}", raw):
        raise ValueError(INVALID_LINK)
    return raw


@dataclass(frozen=True)
class Target:
    account_id: int
    child_id: int
    order: int
    child_name: str
    profile: dict
    email: str
    child_count: int
    seal: str
    stamp: str

    @property
    def config(self):
        return dict(
            account_id=self.account_id,
            child_id=self.child_id,
            order=self.order,
            seal=self.seal,
        )

    @property
    def name(self):
        return " ".join(
            str(self.profile.get(k) or "").strip() for k in ("last_name", "first_name")
        ).strip()

    @property
    def originals(self):
        return {
            f"g1_{k}": str(self.profile.get(k) or "").strip() for k in GUARDIAN_FIELDS
        }

    def send(self, kind: str, secret: str, days: int):
        # These messages do not create real invitations or enter the normal registration queue.
        url = _base()
        if kind == "code":
            subject = "【テスト用】個別QRの確認コード"
            body = (
                f"確認コード　{secret}\n\n6桁を控え、テスト用紙のQRを読み取って入力してください。"
                f"\n用紙の期限は発行から{days}日間です。再送しても期限は延びません。"
            )
        elif kind == "password":
            subject = "【テスト用】パスワード設定のご案内"
            body = (
                f"次のリンクを24時間以内に開いてください。\n{url}/complete#token={secret}\n\n"
                f"リンクが開けない場合は、{url}/complete に次の登録コードを貼り付けてください。\n{secret}\n"
                "リンクと登録コードのどちらか一方を1回だけ使えます。"
                "\nテスト用のパスワードは保存されません。本物のパスワードは入力しないでください。"
            )
        else:
            raise ValueError(STALE)
        body += (
            "\n\n動作確認用です。普段のパスワード、閲覧権限、園児台帳は変わりません。"
        )
        if os.environ.get("HOIKUICT_PARENT_MAIL_TRANSPORT") != "smtp":
            raise ValueError("現在テストメールを送信できません。園にご確認ください。")
        try:
            send_auth_mail(recipient=self.email, subject=subject, body=body)
        except Exception:
            raise ValueError(
                "テストメールを送信できませんでした。少し待ってからもう一度お試しください。"
            ) from None


def resolve(session: Session, account_id: int, child_id: int, order: int) -> Target:
    account = session.get(ParentAccount, account_id)
    child = session.get(Child, child_id)
    if (
        not account
        or account.status != ParentAccountStatus.active
        or not account.contact_email
        or not child
        or not child.family
        or child.family.archived_at
        or child.status != ChildStatus.enrolled
        or session.get(ParentTestRegistration, account_id)
    ):
        raise ValueError(STALE)
    links = session.exec(
        select(ParentChildLink.child_id).where(
            ParentChildLink.parent_account_id == account_id
        )
    ).all()
    rows = [p for p in child.family.guardian_profiles() if p.get("order") == order]
    if child_id not in links or len(rows) != 1 or rows[0].get("parent_account_id"):
        raise ValueError(STALE)
    profile = rows[0]
    mail = account.contact_email.strip()
    cred = _credential_for_parent(session, account_id)
    if (
        not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", mail)
        or normalize_login_id(mail) != normalize_login_id(profile.get("email") or "")
        or not cred
        or not cred.password_hash
        or cred.disabled_at
        or cred.login_id_normalized != normalize_login_id(mail)
    ):
        raise ValueError(STALE)
    identity = [
        account_id,
        account.created_at,
        mail,
        child_id,
        child.created_at,
        child.family_id,
        child.full_name,
        order,
        *[profile.get(k) for k in QR_IDENTITY_FIELDS],
    ]
    seal = _signature("trial-binding-v1", identity)
    stamp = _signature("trial-confirm-v1", [seal, profile, cred.credential_version])
    return Target(
        account_id,
        child_id,
        order,
        child.full_name,
        profile,
        mail,
        len(links),
        seal,
        stamp,
    )


def target(session: Session, account_id: int | None = None) -> Target | None:
    try:
        cfg = json.loads((store.folder() / "target.json").read_bytes())
        if not isinstance(cfg, dict) or (
            account_id is not None and cfg.get("account_id") != account_id
        ):
            return None
        keys = ("account_id", "child_id", "order")
        if any(type(cfg.get(k)) is not int or cfg[k] <= 0 for k in keys):
            return None
        t = resolve(session, *(cfg[k] for k in keys))
        if hmac.compare_digest(t.seal, cfg.get("seal", "")):
            return t
    except (KeyError, ValueError, TypeError, OSError, RuntimeError):
        pass
    return None


def _paper(t, data):
    buf = io.BytesIO()
    qrcode.make(_base() + "/code#token=" + data["token"], border=4, box_size=10).save(
        buf, format="PNG"
    )
    deadline = format_jst_datetime(data["deadline"], "%Y年%m月%d日 %H時%M分まで")
    return dict(
        name=t.name,
        deadline=deadline,
        days=data["days"],
        qr_src="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
    )


def panel(session, account_id, *, full=False):
    t = target(session, account_id)
    if t is None:
        if not full:
            try:
                cfg = json.loads((store.folder() / "target.json").read_bytes())
                if isinstance(cfg, dict) and cfg.get("account_id") == account_id:
                    return dict(state="mismatch", account_id=account_id)
            except (OSError, RuntimeError, ValueError):
                pass
        return None
    try:
        data = store.read() or {}
        state = (
            data.get("state", "ready")
            if data.get("stamp", t.stamp) == t.stamp
            else "stale"
        )
        can_view = state == "issued" and bool(data.get("code"))
        return dict(
            account_id=t.account_id,
            child_name=t.child_name,
            name=t.name,
            email=t.email,
            relationship=t.profile.get("relationship") or "",
            child_count=t.child_count,
            version=data.get("version", ""),
            target=t.stamp,
            state=state,
            days=data.get("days", 4),
            values=data.get("values") if full and state == "pending_review" else {},
            originals=t.originals if full else {},
            can_view=can_view,
            delivery_pending=False,
            delivery_label="確認コードを送信しました。"
            if can_view
            else "コードは使用済みです。",
            paper=_paper(t, data) if full and state in {"issued", "filling"} else None,
        )
    except (ValueError, sqlite3.Error, OSError, KeyError, TypeError):
        if full:
            raise ValueError("テスト用紙の状態を確認できませんでした。") from None
        return None


def staff_action(
    session, account_id, actor, action, version, signature, confirmed, days, reason
):
    t = target(session, account_id)
    if not t or not signature.isascii() or not hmac.compare_digest(signature, t.stamp):
        raise ValueError(STALE)
    if action in {"issue", "approve", "reveal"} and confirmed != "yes":
        raise ValueError("確認欄にチェックを入れてください。")
    if action == "issue" and days in (3, 4):
        _base()
        store.issue(t.stamp, version, days, actor, t.send)
    elif action == "cancel":
        store.cancel(t.stamp, version, actor)
    elif action == "reveal":
        return store.reveal(t.stamp, version, actor)
    elif action == "resend":
        data = store.read()
        if (
            not data
            or data["state"] not in ("issued", "filling")
            or data["version"] != version
        ):
            raise ValueError(STALE)
        store.resend(t.stamp, data["token"], t.send, actor=actor, version=version)
    elif action in ("approve", "reject"):
        if action == "reject" and (not reason.strip() or len(reason) > 500):
            raise ValueError("却下理由を500文字以内で入力してください。")
        store.decide(
            t.stamp, version, action == "approve", actor, reason.strip(), t.send
        )
    else:
        raise ValueError(STALE)
