"""Administrator-managed rehearsals of the named guardian registration flow."""
from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import update
from sqlmodel import Session, select

from local_auth import normalize_login_id
from models import (
    AttendancePickupHistory, Child, ChildProfileChangeRequest, ChildStatus, DailyContactEntry,
    ParentAccount, ParentAccountStatus, ParentChildLink, ParentCredentialProvisioningAudit,
    ParentHealthRecord, ParentMailDelivery, ParentMedicalResponse, ParentNamedQR, ParentTestRegistration,
    SurveyAnswer, User,
)
from parent_account_lifecycle import StaleParentLifecycle, claim_parent_lifecycle, parent_lifecycle_state
from parent_auth import (
    _credential_for_parent, disable_parent_push_subscriptions, ensure_parent_credential,
    revoke_parent_recovery_artifacts, revoke_parent_sessions, token_hash,
)
from parent_enrollment import GUARDIAN_FIELDS, latest_enrollment

STALE = "対象または登録状況が変わりました。画面を更新して、もう一度確認してください。"
USE_RESET = "テスト用の保護者です。認証管理からテスト登録をリセットしてください。"
REASONS = {
    "designate": "テスト用に指定",
    "untag": "テスト指定を解除",
    "reset": "テスト登録をリセット",
}


@dataclass
class Target:
    child: Child
    profile: dict
    identity: str
    marker: ParentTestRegistration | None

    @property
    def issue_url(self):
        return f"/parent-accounts/enrollment/new?child_id={self.child.id}&guardian_order={self.profile['order']}"


def for_slot(session, child_id, order):
    return session.exec(select(ParentTestRegistration).where(
        ParentTestRegistration.child_id == child_id, ParentTestRegistration.guardian_order == order,
    )).first()


def in_cycle(session, account_id):
    marker = session.get(ParentTestRegistration, account_id)
    return bool(marker and marker.reset_count)


def is_test(enrollment):
    return bool(enrollment and (enrollment.source_snapshot or {}).get("test_registration") is True)


def _has_activity(session, account_id):
    # A login alone is expected during testing. Never clear a family's real work.
    return any(session.exec(select(column).where(column == account_id).limit(1)).first() is not None
               for column in (DailyContactEntry.parent_account_id, ChildProfileChangeRequest.parent_account_id,
                              SurveyAnswer.created_by_parent_account_id, SurveyAnswer.submitted_by_parent_account_id,
                              ParentMedicalResponse.parent_account_id, ParentHealthRecord.parent_account_id,
                              AttendancePickupHistory.changed_by_parent_account_id))


def _target(session, account) -> Target | None:
    """Only an explicit ledger binding or the original invitation can identify the adult."""
    if not account or account.status != ParentAccountStatus.active or not account.contact_email:
        return None
    email = normalize_login_id(account.email)
    credential = _credential_for_parent(session, account.id)
    if not email or (credential and (credential.disabled_at or credential.login_id_normalized != email)):
        return None
    marker = session.get(ParentTestRegistration, account.id)
    links = session.exec(select(ParentChildLink.child_id).where(
        ParentChildLink.parent_account_id == account.id
    )).all()
    if len(links) > 1:
        return None
    invitation = None
    if links:
        child_id = links[0]
    else:
        invitation = latest_enrollment(session, account.id)
        if not invitation or not invitation.child_id or account.family_id:
            return None
        child_id = invitation.child_id
    child = session.get(Child, child_id)
    if not child or not child.family or child.status != ChildStatus.enrolled:
        return None
    profiles = child.family.guardian_profiles()
    if invitation:
        snapshot = invitation.source_snapshot or {}
        if snapshot.get("family_id") != child.family_id or invitation.child_name != child.full_name:
            return None
        rows = [p for p in profiles if p.get("order") == invitation.guardian_order]
        original = [p for p in (snapshot.get("profile") or {}).get("guardians_data", [])
                    if p.get("order") == invitation.guardian_order]
        if (len(original) != 1 or len(rows) != 1 or rows[0].get("parent_account_id")
                or original[0].get("parent_account_id")
                or any(original[0].get(k) != rows[0].get(k) for k in ("last_name", "first_name", "relationship"))):
            return None
    else:
        if account.family_id != child.family_id:
            return None
        rows = [p for p in profiles if p.get("parent_account_id") == account.id]
    if len(rows) != 1 or normalize_login_id(rows[0].get("email") or "") != email:
        return None
    p = rows[0]
    order = p.get("order")
    if not order or sum(row.get("order") == order for row in profiles) != 1:
        return None
    identity = token_hash(json.dumps([account.id, email, child.id, child.family_id, order,
                                     p.get("parent_account_id"), p.get("last_name"), p.get("first_name"),
                                     p.get("relationship")], ensure_ascii=False))
    if marker:
        if (marker.child_id != child.id or marker.family_id != child.family_id
                or marker.guardian_order != order or marker.identity_stamp != identity):
            return None
    elif for_slot(session, child.id, order):
        return None
    if _has_activity(session, account.id):
        return None
    return Target(child, p, identity, marker)


def checked_target(session, marker):
    target = _target(session, session.get(ParentAccount, marker.parent_account_id))
    if not target or not marker.reset_count:
        raise StaleParentLifecycle(STALE if marker.reset_count else USE_RESET)
    return target


def current_test(session, reg, enrollment) -> bool:
    """A test never confers a new child link, including on approval/completion."""
    marker = session.get(ParentTestRegistration, reg.parent_account_id)
    if (not is_test(enrollment) or not marker or not marker.reset_count
            or marker.current_registration_id != reg.id or enrollment.registration_request_id != reg.id
            or marker.child_id != enrollment.child_id or marker.guardian_order != enrollment.guardian_order
            or not session.get(ParentNamedQR, reg.id)):
        return False
    account = session.get(ParentAccount, marker.parent_account_id)
    target = _target(session, account)
    if not target or reg.email_normalized_snapshot != normalize_login_id(account.email):
        return False
    from parent_named_qr import same_guardian
    return same_guardian(target.child, enrollment)


def _revision(target, lifecycle):
    marker = target.marker
    return token_hash(json.dumps([lifecycle["revision"], target.identity, target.child.full_name,
                                  target.profile, marker.reset_count if marker else None,
                                  marker.current_registration_id if marker else None], sort_keys=True, default=str))


def _blocked_revision(marker, lifecycle):
    return token_hash(f"untag:{marker.parent_account_id}:{marker.identity_stamp}:{lifecycle['revision']}")


def panel(session, account, lifecycle=None):
    target = _target(session, account)
    if not target:
        marker = session.get(ParentTestRegistration, account.id)
        if not marker:
            return None
        # Changed identity or actual use blocks reset, never the undo of a mere designation.
        return dict(blocked=True, tagged=True, can_untag=not marker.reset_count, ready=False,
                    in_cycle=bool(marker.reset_count), name=account.display_name, email=account.contact_email,
                    revision=_blocked_revision(marker, lifecycle or parent_lifecycle_state(session, account)))
    marker, profile = target.marker, target.profile
    history = session.exec(select(ParentCredentialProvisioningAudit, User.display_name).join(
        User, User.id == ParentCredentialProvisioningAudit.actor_user_id
    ).where(
        ParentCredentialProvisioningAudit.parent_account_id == account.id,
        ParentCredentialProvisioningAudit.operation.in_([f"test_{key}" for key in REASONS]),
    ).order_by(ParentCredentialProvisioningAudit.id.desc())).all()
    return dict(
        blocked=False, tagged=bool(marker), can_untag=bool(marker and not marker.reset_count),
        revision=_revision(target, lifecycle or parent_lifecycle_state(session, account)),
        child_name=target.child.full_name, relationship=profile.get("relationship") or "",
        name=" ".join(str(profile.get(k) or "") for k in ("last_name", "first_name")).strip(),
        email=account.email, issue_url=target.issue_url,
        reset_count=marker.reset_count if marker else 0, in_cycle=bool(marker and marker.reset_count),
        ready=bool(marker and marker.reset_count and not marker.current_registration_id),
        ledger=[dict(label=label, value=profile.get(key) or "") for key, label in GUARDIAN_FIELDS.items()],
        history=[dict(at=a.created_at, actor=name, reason=a.reason) for a, name in history],
    )


def lock_account(session: Session, account_id: int):
    # SQLite and row-locking engines must both serialize the read/verify/write sequence.
    session.flush()
    session.execute(update(ParentAccount).where(ParentAccount.id == account_id)
                    .values(updated_at=ParentAccount.updated_at).execution_options(synchronize_session=False))
    session.expire_all()


def _reset(session, account, marker, now):
    if session.exec(select(ParentMailDelivery.id).where(
        ParentMailDelivery.parent_account_id == account.id, ParentMailDelivery.status == "processing",
    )).first():
        raise ValueError("メール送信中です。送信が終わってから、もう一度お試しください。")
    credential = ensure_parent_credential(session, account)
    revoke_parent_recovery_artifacts(session, account.id, now)
    revoke_parent_sessions(session, account.id, "test_registration_reset", now)
    disable_parent_push_subscriptions(session, account.id, "test_registration_reset", now)
    session.execute(update(ParentMailDelivery).where(
        ParentMailDelivery.parent_account_id == account.id,
        ParentMailDelivery.message_type == "attendance_confirmation",
        ParentMailDelivery.status == "pending",
    ).values(status="cancelled", next_retry_at=None))
    credential.credential_version += 1
    credential.password_hash = credential.password_changed_at = None
    credential.must_change_password = False
    credential.updated_at = now
    account.password_hash = None
    marker.reset_count += 1
    marker.reset_at = now
    marker.current_registration_id = None
    session.add_all([account, credential, marker])


def change(session, account, actor, *, action, revision, confirmed):
    if action not in REASONS or not confirmed:
        raise ValueError("対象と操作内容を確認し、チェックを入れてください。")
    lock_account(session, account.id)
    if not actor.is_active or actor.staff_role != "admin":
        raise ValueError("管理者権限が必要です。")
    target = _target(session, account)
    marker = session.get(ParentTestRegistration, account.id)
    lifecycle = parent_lifecycle_state(session, account)
    if target:
        expected = _revision(target, lifecycle)
    elif marker and action == "untag" and not marker.reset_count:
        expected = _blocked_revision(marker, lifecycle)
    else:
        raise StaleParentLifecycle(STALE)
    if expected != revision:
        raise StaleParentLifecycle(STALE)
    now = claim_parent_lifecycle(session, account)
    if action == "designate" and not marker:
        session.add(ParentTestRegistration(
            parent_account_id=account.id, child_id=target.child.id, family_id=target.child.family_id,
            guardian_order=target.profile["order"], identity_stamp=target.identity,
        ))
    elif action == "untag" and marker and not marker.reset_count:
        session.delete(marker)
    elif action == "reset" and marker:
        _reset(session, account, marker, now)
    else:
        raise StaleParentLifecycle(STALE)
    session.add(ParentCredentialProvisioningAudit(
        parent_account_id=account.id, actor_user_id=actor.id, operation=f"test_{action}",
        reason=REASONS[action], created_at=now,
    ))
    url = target.issue_url if action == "reset" else None
    session.commit()
    return url
