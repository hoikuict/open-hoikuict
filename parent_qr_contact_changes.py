"""Review contact edits separately from activation of a named QR account."""

from __future__ import annotations

from uuid import UUID

from sqlmodel import Session, select

from family_support import normalized_text, set_family_guardian_profiles
from local_auth import normalize_login_id
from models import (
    Child, ChildProfileChangeRequest, ChildStatus, Guardian, ParentAccount,
    ParentAccountStatus, ParentChildLink, ParentEnrollment, ParentNamedQR,
    ParentRegistrationRequest, ParentTestRegistration,
)
from parent_enrollment import (
    GUARDIAN_FIELDS, QR_CONTACT_FIELDS, QR_IDENTITY_FIELDS, guardian_prefill_values, is_auto_enrollment,
)
from time_utils import utc_now

SCOPE = "named_qr_contact_v1"


def is_contact_request(request: ChildProfileChangeRequest) -> bool:
    return isinstance(request.request_data, dict) and request.request_data.get("_input_scope") == SCOPE


def _valid_changes(changes) -> bool:
    if not isinstance(changes, dict) or not changes or changes.keys() - set(QR_CONTACT_FIELDS):
        return False
    return all(
        isinstance(edit, dict) and edit.keys() == {"old", "new"}
        and isinstance(edit["old"], str) and isinstance(edit["new"], str)
        and edit["new"].strip() and edit["old"] != edit["new"]
        for edit in changes.values()
    )


def _details(changes: dict) -> dict:
    return {
        key: {"label": GUARDIAN_FIELDS[key], "old": changes[key]["old"] or "未登録", "new": changes[key]["new"]}
        for key in QR_CONTACT_FIELDS if key in changes
    }


def create_request(
    session: Session, registration: ParentRegistrationRequest, account: ParentAccount, enrollment: ParentEnrollment,
) -> ChildProfileChangeRequest | None:
    """Join the password activation transaction. Never store a full profile in the review queue."""
    changes = (enrollment.submitted_data or {}).get("_qr_contact_changes")
    if (not changes or (enrollment.source_snapshot or {}).get("test_registration")
            or session.get(ParentTestRegistration, account.id)):
        return None
    if (registration.parent_account_id != account.id or enrollment.registration_request_id != registration.id
            or not enrollment.child_id or not account.family_id or not enrollment.guardian_order
            or not session.get(ParentNamedQR, registration.id) or not is_auto_enrollment(enrollment)
            or not _valid_changes(changes)):
        raise ValueError("個別QRの連絡先変更内容を確認してください。")
    details = _details(changes)
    row = ChildProfileChangeRequest(
        child_id=enrollment.child_id, parent_account_id=account.id,
        change_summary="個別QR登録時の連絡先変更　" + "、".join(item["label"] for item in details.values()),
        request_data={
            "_input_scope": SCOPE, "registration_id": str(registration.id),
            "family_id": account.family_id, "guardian_order": enrollment.guardian_order, "changes": changes,
        },
        change_details=details,
    )
    session.add(row)
    return row


def _targets(session: Session, request: ChildProfileChangeRequest) -> list[Guardian]:
    """Require the same linked adult and all old values, including the sibling copies."""
    data = request.request_data
    child, account = request.child, request.parent_account
    if (not child or child.status != ChildStatus.enrolled or not child.family or child.family.is_archived
            or not account or account.status != ParentAccountStatus.active
            or child.family_id != data.get("family_id") or child.family_id != account.family_id
            or session.get(ParentTestRegistration, account.id)):
        return []
    try:
        registration_id = UUID(str(data.get("registration_id")))
    except ValueError:
        return []
    registration = session.get(ParentRegistrationRequest, registration_id)
    enrollment = session.get(ParentEnrollment, registration_id)
    order, changes = data.get("guardian_order"), data.get("changes")
    if (not registration or registration.status != "completed" or registration.parent_account_id != account.id
            or registration.matched_child_id != child.id or not session.get(ParentNamedQR, registration_id)
            or not is_auto_enrollment(enrollment) or not enrollment.applied_at or enrollment.child_id != child.id
            or enrollment.guardian_order != order or (enrollment.source_snapshot or {}).get("test_registration")
            or not _valid_changes(changes)
            or changes != (enrollment.submitted_data or {}).get("_qr_contact_changes")
            or request.change_details != _details(changes)
            or not session.exec(select(ParentChildLink.id).where(
                ParentChildLink.parent_account_id == account.id, ParentChildLink.child_id == child.id,
            )).first()):
        return []

    profiles = [item for item in child.family.guardian_profiles()
                if item.get("order") == order or item.get("parent_account_id") == account.id]
    if len(profiles) != 1:
        return []
    profile = profiles[0]
    original = guardian_prefill_values(enrollment)
    if (profile.get("order") != order or profile.get("parent_account_id") != account.id
            or normalize_login_id(account.email) != registration.email_normalized_snapshot
            or normalize_login_id(profile.get("email") or "") != registration.email_normalized_snapshot
            or any(normalized_text(profile.get(key)) != original.get(f"g1_{key}") for key in QR_IDENTITY_FIELDS)
            or any(normalized_text(profile.get(key)) != edit["old"]
                   or normalized_text(getattr(account, key)) != edit["old"] for key, edit in changes.items())):
        return []

    rows = session.exec(select(Guardian).join(Child).where(
        Child.family_id == child.family_id,
        (Guardian.order == order) | (Guardian.parent_account_id == account.id),
    )).all()
    children = child.family.children
    if (len(rows) != len(children) or {row.child_id for row in rows} != {item.id for item in children}
            or any(row.order != order or row.parent_account_id != account.id
                   or any(normalized_text(getattr(row, key)) != original.get(f"g1_{key}") for key in QR_IDENTITY_FIELDS)
                   or any(normalized_text(getattr(row, key)) != edit["old"] for key, edit in changes.items())
                   for row in rows)):
        return []
    return list(rows)


def can_approve(session: Session, request: ChildProfileChangeRequest) -> bool:
    return bool(_targets(session, request))


def apply_contacts(session: Session, request: ChildProfileChangeRequest) -> bool:
    """Called inside the locked staff review. Only write the approved fields of this adult."""
    rows = _targets(session, request)
    if not rows:
        return False
    family, account = request.child.family, request.parent_account
    values = {key: edit["new"] for key, edit in request.request_data["changes"].items()}
    set_family_guardian_profiles(family, [
        {**item, **values} if item.get("parent_account_id") == account.id else item
        for item in family.guardian_profiles()
    ])
    for target in [account, *rows]:
        for key, value in values.items():
            setattr(target, key, value)
    family.updated_at = account.updated_at = utc_now()
    for child in family.children:
        child.updated_at = family.updated_at
    return True


def current_contacts(child: Child, request: ChildProfileChangeRequest | None, data: dict | None) -> dict | None:
    """An older ordinary profile draft must not silently undo a reviewed contact change."""
    if (not request or not child.family or not isinstance(data, dict) or not data.get("guardians_data")
            or not isinstance(request.change_details, dict) or not request.change_details):
        return data
    live = {item["order"]: item for item in child.family.guardian_profiles()}
    profiles = [dict(item) for item in data["guardians_data"]]
    for item in profiles:
        order = item["order"]
        if order in live:
            for key in QR_CONTACT_FIELDS:
                if f"g{order}_{key}" not in request.change_details:
                    item[key] = live[order].get(key, "")
    return {**data, "guardians_data": profiles}


def stale_contacts(child: Child, request: ChildProfileChangeRequest) -> bool:
    """Explicit edits to a contact already changed in the ledger require a fresh submission."""
    if not child.family or not isinstance(request.change_details, dict):
        return False
    for item in child.family.guardian_profiles():
        for key in QR_CONTACT_FIELDS:
            detail = request.change_details.get(f"g{item['order']}_{key}")
            if isinstance(detail, dict) and "old" in detail and detail["old"] != (item.get(key) or "未登録"):
                return True
    return False
