"""Named paper enrollment for one existing guardian, separate from invitation URLs."""
from __future__ import annotations

import base64
import hmac
import io
import json
import os
import secrets
from datetime import timedelta

import qrcode
import parent_test_registration as rehearsal
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import update
from sqlmodel import Session, select

from family_support import guardian_profiles_from_child, validate_parent_contact_email
from local_auth import normalize_login_id
from models import (
    Child, ChildStatus, ParentAccount, ParentAccountStatus, ParentCredentialProvisioningAudit,
    ParentEnrollment, ParentMailDelivery, ParentNamedQR, ParentRegistrationRequest,
    ParentRegistrationSession, User,
)
from parent_auth import (
    MAX_VERIFICATION_ATTEMPTS, REGISTRATION_MAIL_HOURS, _issue_registration_session,
    ensure_parent_credential, token_hash,
)
from parent_enrollment import enrollment_target, prepare_enrollment, source_snapshot
from parent_public_registration import PUBLIC_PATH, public_registration_url
from time_utils import ensure_utc, format_jst_datetime, utc_now

PATH = "/parent-portal/register/named-qr"
MAIL_TYPE = "named_qr_code"
INVALID = "この用紙は使えません。期限や用紙の再発行について園へご確認ください。"
STALE = "登録状況が変わりました。画面を更新し、宛名と宛先を確認してください。"
STATUS = {"issued": "発行済み", "ready": "発行前", "missing": "メール未登録", "stale": "台帳変更あり",
          "pending_review": "確認待ち", "expired": "期限切れ", "cancelled": "取消済み", "rejected": "却下済み"}
SENT = {"sent", "captured"}


def _cipher() -> Fernet:
    secret = os.getenv("HOIKUICT_SECRET_KEY", "").encode()
    if len(secret) < 32:
        raise ValueError("個別QRを発行するには園のシステムの秘密鍵設定が必要です。")
    key = hmac.digest(secret, b"open-hoikuict:parent-named-qr:v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def _open(value: str | None) -> str:
    if not value:
        raise ValueError(INVALID)
    try:
        return _cipher().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise ValueError(INVALID) from exc


def _public_base_url() -> str:
    return public_registration_url().removesuffix(PUBLIC_PATH)


def _profiles(child: Child):
    return child.family.guardian_profiles() if child.family else guardian_profiles_from_child(child)


def _name(profile):
    return " ".join(str(profile.get(field) or "").strip() for field in ("last_name", "first_name")).strip()


def _target(child: Child, order: int) -> dict:
    matches = [p for p in _profiles(child) if p.get("order") == order]
    if (child.status != ChildStatus.enrolled or len(matches) != 1 or matches[0].get("parent_account_id")
            or not _name(matches[0])):
        raise ValueError(STALE)
    return matches[0]


def _stamp(child: Child, profile: dict) -> str:
    # Bind the confirmation to the person and recipient shown on this page.
    return token_hash(json.dumps([child.id, child.family_id, child.full_name, profile], sort_keys=True, default=str))


def same_guardian(child: Child, enrollment: ParentEnrollment) -> bool:
    """A second parent's approval may update family timestamps, never this person's data."""
    if not child or child.status != ChildStatus.enrolled or child.id != enrollment.child_id:
        return False
    before = enrollment.source_snapshot or {}
    after = source_snapshot(child)
    if before.get("family_id") != after["family_id"] or child.full_name != enrollment.child_name:
        return False
    old, new = before.get("profile") or {}, after["profile"]
    if any(old.get(k) != new.get(k) for k in ("birth_date", "enrollment_date", "last_name_kana", "first_name_kana")):
        return False

    def selected(data):
        return [item for item in data.get("guardians_data", []) if item.get("order") == enrollment.guardian_order]

    original = selected(old)
    return (len(original) == 1 and original == selected(new)
            and (not original[0].get("parent_account_id") or rehearsal.is_test(enrollment)))


def _latest(session, child_id, order):
    return session.exec(
        select(ParentRegistrationRequest)
        .join(ParentNamedQR, ParentNamedQR.registration_id == ParentRegistrationRequest.id)
        .join(ParentEnrollment, ParentEnrollment.registration_request_id == ParentRegistrationRequest.id)
        .where(ParentEnrollment.child_id == child_id, ParentEnrollment.guardian_order == order)
        .order_by(ParentRegistrationRequest.created_at.desc())
    ).first()


def _current(session, reg) -> bool:
    if (not reg or reg.status != "invited" or not reg.invitation_expires_at
            or ensure_utc(reg.invitation_expires_at) <= utc_now()):
        return False
    account = session.get(ParentAccount, reg.parent_account_id)
    enrollment = session.get(ParentEnrollment, reg.id)
    return bool(
        account and account.status == ParentAccountStatus.active and not account.email_removed
        and reg.email_normalized_snapshot == normalize_login_id(account.email)
        and enrollment and enrollment.child_id and not enrollment.applied_at
        and (rehearsal.current_test(session, reg, enrollment) if rehearsal.is_test(enrollment)
             else same_guardian(session.get(Child, enrollment.child_id), enrollment))
    )


def _status(session, reg):
    if not reg:
        return "ready"
    if reg.status != "invited":
        return reg.status if reg.status in STATUS else "stale"
    if not reg.invitation_expires_at or ensure_utc(reg.invitation_expires_at) <= utc_now():
        return "expired"
    return "issued" if _current(session, reg) else "stale"


def _qr_src(url: str) -> str:
    png = io.BytesIO()
    qrcode.make(url, border=4, box_size=10).save(png, format="PNG")
    return "data:image/png;base64," + base64.b64encode(png.getvalue()).decode("ascii")


def _paper(qr, reg, name):
    token = _open(qr.protected_token)
    if not hmac.compare_digest(token_hash(token), qr.token_hash):
        raise ValueError(INVALID)
    base_url = _public_base_url()
    day = int(format_jst_datetime(reg.invitation_expires_at, "%w"))
    deadline = format_jst_datetime(reg.invitation_expires_at, f"%Y年%m月%d日（{'日月火水木金土'[day]}）%H時%M分まで")
    return dict(name=name, deadline=deadline, days=qr.days, mail_hours=REGISTRATION_MAIL_HOURS,
                qr_src=_qr_src(f"{base_url}{PATH}#{token}"),
                login_qr_src=_qr_src(f"{base_url}/parent-portal/login"))


def _staff_target(session, child, order):
    marker = rehearsal.for_slot(session, child.id, order)
    if not marker:
        person = _target(child, order)
        return person, _latest(session, child.id, order), None, _stamp(child, person)
    person = rehearsal.checked_target(session, marker).profile
    key = marker.current_registration_id
    reg = session.get(ParentRegistrationRequest, key) if key else None
    if key and (not reg or reg.parent_account_id != marker.parent_account_id
                or not rehearsal.is_test(session.get(ParentEnrollment, key))):
        raise ValueError(STALE)
    stamp = token_hash(f"{_stamp(child, person)}:{marker.parent_account_id}:{marker.reset_count}:{key}")
    return person, reg, marker, stamp


def staff_context(session: Session, child: Child, order: int) -> dict:
    person, reg, marker, stamp = _staff_target(session, child, order)
    email = (person.get("email") or "").strip()
    profiles = []
    for p in _profiles(child):
        linked = bool(p.get("parent_account_id")) and not (marker and p["order"] == order)
        current = reg if p["order"] == order else _latest(session, child.id, p["order"])
        status = _status(session, current)
        label = None
        if marker and p["order"] == order and current and current.status in {"approved", "completed"}:
            status = "finished"
            label = "承認済み" if current.status == "approved" else "設定済み"
        if not (p.get("email") or "").strip() and status not in ("stale", "pending_review"):
            status = "missing"
        profiles.append(dict(order=p["order"], name=_name(p), relationship=p.get("relationship") or "",
                             status_label="登録済み" if linked else label or STATUS[status], linked=linked))
        if p["order"] == order:
            state = status
    paper = None
    named = dict(name=_name(person), profiles=profiles, target=stamp,
                 test_mode=bool(marker), reset_done=bool(marker and not reg),
                 test_account_id=marker.parent_account_id if marker else None,
                 registration_id=str(reg.id) if reg else "", state=state, delivery_label="",
                 can_view=False, delivery_pending=False, review_url="")
    if state == "pending_review":
        named["review_url"] = f"/parent-accounts/{reg.parent_account_id}/authentication#registration-{reg.id}"
    if state == "issued":
        qr = session.get(ParentNamedQR, reg.id)
        delivery = session.get(ParentMailDelivery, qr.delivery_id) if qr.delivery_id else None
        try:
            paper = _paper(qr, reg, named["name"])
        except ValueError:
            named["state"] = "stale"
        if delivery and qr.protected_code:
            named["delivery_label"] = {"pending": "送信待ち", "processing": "送信中", "sent": "送信済み",
                                       "captured": "テスト送信済み（配信なし）", "failed": "送信失敗"}.get(delivery.status, "取消済み")
            named["delivery_pending"] = delivery.status in ("pending", "processing")
            named["can_view"] = delivery.status in SENT and paper is not None
        else:
            named["delivery_label"] = "確認コードは使用済みです。再開時はコードを再送してください。"
    panel = rehearsal.panel(session, session.get(ParentAccount, marker.parent_account_id)) if marker else None
    return {"named": named, "email": email, "paper": paper, "test_panel": panel}


def _audit(session, account_id, actor, operation, reason):
    session.add(ParentCredentialProvisioningAudit(
        parent_account_id=account_id, actor_user_id=actor.id, operation=operation, reason=reason,
    ))


def _claim(session, qr, reg):
    """Serialize verification, resend and staff operations against the rendered version."""
    now = utc_now()
    result = session.execute(update(ParentNamedQR).where(
        ParentNamedQR.registration_id == qr.registration_id, ParentNamedQR.version == qr.version,
        ParentNamedQR.registration_id.in_(select(ParentRegistrationRequest.id).where(
            ParentRegistrationRequest.id == reg.id, ParentRegistrationRequest.status == "invited",
            ParentRegistrationRequest.invitation_expires_at > now,
        )),
    ).values(version=ParentNamedQR.version + 1).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise ValueError(STALE)
    session.refresh(qr)


def _queue(session, reg, qr, account, *, resend=False):
    now = utc_now()
    recent = session.exec(select(ParentMailDelivery.created_at).where(
        ParentMailDelivery.parent_account_id == account.id, ParentMailDelivery.message_type == MAIL_TYPE,
        ParentMailDelivery.created_at >= now - timedelta(days=1),
    ).order_by(ParentMailDelivery.created_at.desc())).all()
    if len(recent) >= 10:
        raise ValueError("24時間の送信上限に達しました。時間をおいてからお試しください。")
    if resend and recent and ensure_utc(recent[0]) > now - timedelta(seconds=60):
        raise ValueError("再送は前の送信から60秒以上あけてください。")
    previous = _open(qr.protected_code) if qr.protected_code else ""
    code = f"{secrets.randbelow(1000000):06d}"
    while code == previous:
        code = f"{secrets.randbelow(1000000):06d}"
    if qr.delivery_id:
        session.execute(update(ParentMailDelivery).where(
            ParentMailDelivery.id == qr.delivery_id, ParentMailDelivery.status == "pending"
        ).values(status="cancelled", next_retry_at=None))
    # SMTP receives the digits only at dispatch; the mail archive never contains them.
    delivery = ParentMailDelivery(
        parent_account_id=account.id, registration_request_id=reg.id, message_type=MAIL_TYPE,
        recipient=account.email, subject="保護者登録の確認コード", body="",
    )
    qr.delivery_id = delivery.id
    qr.protected_code = _cipher().encrypt(code.encode()).decode()
    reg.verification_attempt_count = 0
    session.add_all([qr, delivery, reg])


def mail_body(session, delivery) -> str | None:
    reg = session.get(ParentRegistrationRequest, delivery.registration_request_id)
    qr = session.get(ParentNamedQR, delivery.registration_request_id)
    if (not qr or qr.delivery_id != delivery.id or not qr.protected_code or not _current(session, reg)
            or reg.parent_account_id != delivery.parent_account_id
            or normalize_login_id(delivery.recipient) != reg.email_normalized_snapshot):
        return None
    try:
        code = _open(qr.protected_code)
    except ValueError:
        return None
    return (f"保護者登録の確認コードは次の6桁です。\n\n{code}\n\n"
            "① 6桁を用紙とは別の紙などにメモします。\n② ご本人の名前入り用紙の初回登録用QRコードをスマホで読み取ります。\n"
            "③ メモした6桁を入力し、「確認する」を押します。\n\n"
            f"有効期限　{format_jst_datetime(reg.invitation_expires_at, '%Y年%m月%d日 %H時%M分')}（日本時間）\n"
            "最新のコードを一度だけ使えます。心当たりがない場合は園にご連絡ください。")


def _invalidate_sessions(session, reg):
    session.execute(update(ParentRegistrationSession).where(
        ParentRegistrationSession.registration_request_id == reg.id,
        ParentRegistrationSession.purpose == "identity",
        ParentRegistrationSession.consumed_at.is_(None),
    ).values(consumed_at=utc_now()))


def discard(session, reg, qr):
    """Erase recoverable material, including any unsent message, in the caller's transaction."""
    qr.protected_token = qr.protected_code = None
    session.add(qr)
    _invalidate_sessions(session, reg)
    session.execute(update(ParentMailDelivery).where(
        ParentMailDelivery.registration_request_id == reg.id,
        ParentMailDelivery.message_type == MAIL_TYPE,
        ParentMailDelivery.status == "pending",
    ).values(status="cancelled", next_retry_at=None))


def _close(session, reg, status):
    changed = session.execute(update(ParentRegistrationRequest).where(
        ParentRegistrationRequest.id == reg.id,
        ParentRegistrationRequest.status == "invited",
    ).values(status=status, updated_at=utc_now()))
    if changed.rowcount != 1:
        raise ValueError(STALE)
    discard(session, reg, session.get(ParentNamedQR, reg.id))


def expire_unused(session):
    """Run alongside the existing mail worker. The request path always checks time itself."""
    rows = session.exec(select(ParentRegistrationRequest).join(
        ParentNamedQR, ParentNamedQR.registration_id == ParentRegistrationRequest.id
    ).where(ParentRegistrationRequest.status == "invited",
            ParentRegistrationRequest.invitation_expires_at <= utc_now()).limit(100)).all()
    for reg in rows:
        try:
            _close(session, reg, "expired")
            session.commit()
        except ValueError:
            session.rollback()  # a concurrent submission already closed the invitation


def _same_recipient(previous_enrollment, child, person):
    snapshot = previous_enrollment.source_snapshot or {}
    if snapshot.get("family_id") != child.family_id:
        return False
    original = [p for p in (snapshot.get("profile") or {}).get("guardians_data", [])
                if p.get("order") == person.get("order")]
    return len(original) == 1 and all((original[0].get(key) or "") == (person.get(key) or "")
                                      for key in ("last_name", "first_name", "relationship"))


def _issue(session, child, order, person, previous, actor, days, marker=None):
    if days not in (3, 4):
        raise ValueError("用紙の有効期間は3日または4日を選んでください。")
    _public_base_url()
    cipher = _cipher()
    email = (person.get("email") or "").strip()
    if not email:
        raise ValueError("ご本人のメールアドレスを家族プロフィールに登録してください。")
    account = session.get(ParentAccount, marker.parent_account_id) if marker else None
    if previous:
        if previous.status == "invited":
            _close(session, previous, "cancelled")
        old = session.get(ParentEnrollment, previous.id)
        if not marker and old and not old.applied_at and _same_recipient(old, child, person):
            account = session.get(ParentAccount, previous.parent_account_id)
            if (not account or account.family_id or account.email_removed or account.password_hash or
                    normalize_login_id(account.email) != previous.email_normalized_snapshot):
                raise ValueError(STALE)
    email = validate_parent_contact_email(session, email, account.id if account else None)
    if not account:
        account = ParentAccount(display_name=f"{_name(person)}（初回入力待ち）", email=email)
        session.add(account)
        session.flush()
    if marker:
        if account.password_hash or normalize_login_id(account.email) != normalize_login_id(email):
            raise ValueError(STALE)
        enrollment = ParentEnrollment(
            child_name=child.full_name, child_id=child.id, guardian_order=order,
            source_snapshot={**source_snapshot(child), "test_registration": True},
        )
    else:
        enrollment = prepare_enrollment(session, account, child.full_name, child.id, order)
        # Only an unused invitation for this same adult can follow a corrected ledger address.
        account.email = email
    credential = ensure_parent_credential(session, account)
    if marker and credential.password_hash:
        raise ValueError(STALE)
    if credential.disabled_at or account.status != ParentAccountStatus.active:
        raise ValueError("利用停止中のアカウントには発行できません。")
    now = utc_now()
    reg = ParentRegistrationRequest(
        parent_account_id=account.id, email_normalized_snapshot=normalize_login_id(email),
        invitation_expires_at=now + timedelta(days=days), created_at=now, updated_at=now,
    )
    session.add(reg)
    session.flush()
    enrollment.registration_request_id = reg.id
    if marker:
        marker.current_registration_id = reg.id
        session.add(marker)
    account.invited_at = account.updated_at = now
    session.add_all([enrollment, account])
    token = secrets.token_urlsafe(32)
    qr = ParentNamedQR(registration_id=reg.id, token_hash=token_hash(token),
                       protected_token=cipher.encrypt(token.encode()).decode(), days=days)
    _queue(session, reg, qr, account)
    _audit(session, account.id, actor, "named_qr_issue", f"保護者本人の宛名・宛先を確認して個別QRを発行（{days}日間）")


def _usable_code(session, qr):
    delivery = session.get(ParentMailDelivery, qr.delivery_id) if qr.delivery_id else None
    if not qr.protected_code:
        raise ValueError("このコードは使用済みです。もう一度進めるにはコードを再送してください。")
    if not delivery or delivery.status not in SENT:
        raise ValueError("送信済みの確認コードがありません。メールの到着をお待ちください。")
    return _open(qr.protected_code)


def staff_action(session: Session, actor: User, child_id: int, order: int, *, target: str,
                 registration_id: str, action: str, days: int, confirmed: bool):
    marker = rehearsal.for_slot(session, child_id, order)
    if marker:
        rehearsal.lock_account(session, marker.parent_account_id)
        child = session.get(Child, child_id)
    else:
        child, order = enrollment_target(session, child_id, order)
    person, reg, marker, stamp = _staff_target(session, child, order)
    if stamp != target or registration_id != (str(reg.id) if reg else ""):
        raise ValueError(STALE)
    state = _status(session, reg)
    if action in ("issue", "renew", "reveal") and not confirmed:
        raise ValueError("ご本人のお名前とメールアドレスを確認し、チェックを入れてください。")
    if ((action == "issue" and state in {"ready", "expired", "cancelled", "rejected"}) or
            (action == "renew" and state in {"issued", "stale"} and reg.status == "invited")):
        _issue(session, child, order, person, reg, actor, days, marker)
    elif action == "cancel" and state in {"issued", "stale"}:
        _close(session, reg, "cancelled")
        _audit(session, reg.parent_account_id, actor, "named_qr_cancel", "保護者の個別QRを取り消し")
    elif action in {"resend", "reveal"} and state == "issued":
        qr = session.get(ParentNamedQR, reg.id)
        _claim(session, qr, reg)
        if action == "reveal":
            code = _usable_code(session, qr)
            _audit(session, reg.parent_account_id, actor, "named_qr_view", "対面で本人と宛先を確認し、送信済みコードを表示")
            seconds = max(0, min(30, int((ensure_utc(reg.invitation_expires_at) - utc_now()).total_seconds())))
            if not seconds:
                raise ValueError(INVALID)
            session.commit()
            return {"code": code, "seconds": seconds}
        _queue(session, reg, qr, session.get(ParentAccount, reg.parent_account_id), resend=True)
        _audit(session, reg.parent_account_id, actor, "named_qr_resend", "個別QRの確認コードのみ再送")
    else:
        raise ValueError(STALE)
    session.commit()


def exchange(session: Session, token: str, code: str, *, resend=False) -> str | None:
    """The paper alone is never an invitation credential or a source of profile data."""
    if not token or len(token) != 43:
        raise ValueError(INVALID)
    qr = session.exec(select(ParentNamedQR).where(ParentNamedQR.token_hash == token_hash(token))).first()
    if not qr:
        raise ValueError(INVALID)
    reg = session.get(ParentRegistrationRequest, qr.registration_id)
    if not _current(session, reg):
        raise ValueError(INVALID)
    _claim(session, qr, reg)
    if resend:
        _queue(session, reg, qr, session.get(ParentAccount, reg.parent_account_id), resend=True)
        session.commit()
        return None
    expected = _usable_code(session, qr)
    if not hmac.compare_digest(code.strip().encode(), expected.encode()):
        reg.verification_attempt_count += 1
        remaining = MAX_VERIFICATION_ATTEMPTS - reg.verification_attempt_count
        if remaining <= 0:
            _close(session, reg, "expired")
        session.commit()
        if remaining <= 0:
            raise ValueError("入力回数が上限に達しました。園に用紙の再発行をご依頼ください。")
        raise ValueError(f"コードが一致しません。最新のメールをご確認ください。あと{remaining}回入力できます。")
    qr.protected_code = None
    session.add(qr)
    _invalidate_sessions(session, reg)
    raw = _issue_registration_session(session, parent_account_id=reg.parent_account_id,
                                      purpose="identity", registration_request_id=reg.id)
    state = session.get(ParentRegistrationSession, token_hash(raw))
    state.expires_at = min(utc_now() + timedelta(hours=2), ensure_utc(reg.invitation_expires_at))
    session.add(state)
    session.commit()
    return raw
