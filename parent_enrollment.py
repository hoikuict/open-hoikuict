"""Invitation-bound enrollment and review of submitted ledger changes."""

from __future__ import annotations

from datetime import date
import unicodedata

from sqlalchemy import update
from sqlmodel import Session, select

from child_profile_changes import (
    apply_child_profile_payload,
    child_profile_form_data_from_child,
)
from child_profile_history import (
    build_child_profile_snapshot,
    record_child_profile_history,
)
from family_support import (
    apply_family_shared_data,
    create_family_for_child,
    guardian_profiles_from_child,
    set_family_guardian_profiles,
)
from local_auth import AuthenticationFailed, normalize_login_id
from models import (
    Child,
    ChildStatus,
    Guardian,
    ParentAccount,
    ParentAccountStatus,
    ParentChildLink,
    ParentChildLinkAudit,
    ParentEnrollment,
    ParentNamedQR,
    ParentPublicRegistration,
    ParentRegistrationRequest,
    ParentTestRegistration,
    PasswordCredential,
)
from time_utils import local_today, utc_now


CHILD_FIELDS = {
    "last_name": "子どもの姓",
    "first_name": "子どもの名",
    "last_name_kana": "子どもの姓（カナ）",
    "first_name_kana": "子どもの名（カナ）",
    "birth_date": "生年月日",
    "enrollment_date": "入園予定日",
    "home_address": "自宅住所",
    "home_phone": "自宅電話",
    "allergy": "アレルギー",
    "medical_notes": "健康面で伝えたいこと",
}
GUARDIAN_FIELDS = {
    "last_name": "姓",
    "first_name": "名",
    "last_name_kana": "姓（カナ）",
    "first_name_kana": "名（カナ）",
    "relationship": "続柄",
    "phone": "電話番号",
    "workplace": "勤務先",
    "workplace_address": "勤務先住所",
    "workplace_phone": "勤務先電話",
}
FIELD_LABELS = {
    **CHILD_FIELDS,
    **{
        f"g{index}_{field}": f"保護者{index}・{label}"
        for index in (1, 2)
        for field, label in GUARDIAN_FIELDS.items()
    },
}
GUARDIAN_ONLY_FIELDS = {f"g1_{key}": f"保護者・{label}" for key, label in GUARDIAN_FIELDS.items()}
GUARDIAN_ONLY_SCOPE = "guardian_only_v1"
QR_IDENTITY_FIELDS = ("last_name", "first_name", "last_name_kana", "first_name_kana", "relationship")
QR_CONTACT_FIELDS = ("phone", "workplace", "workplace_address", "workplace_phone")


def is_guardian_only_submission(enrollment: ParentEnrollment | None) -> bool:
    """The server records the submitted format so old pending requests keep their meaning."""
    return bool(enrollment and (enrollment.submitted_data or {}).get("_input_scope") == GUARDIAN_ONLY_SCOPE)


def guardian_prefill_values(enrollment: ParentEnrollment, *, public_application: bool = False) -> dict[str, str]:
    """Expose only the selected adult's nine invitation-time fields after token verification."""
    snapshot = enrollment.source_snapshot
    if public_application or enrollment.child_id is None or not isinstance(snapshot, dict) or snapshot.get("adding_guardian"):
        return {}
    profile = snapshot.get("profile")
    guardians = profile.get("guardians_data") if isinstance(profile, dict) else None
    if not isinstance(guardians, list):
        return {}
    matches = [item for item in guardians if isinstance(item, dict) and item.get("order") == enrollment.guardian_order]
    if len(matches) != 1:
        return {}
    # Never fall back to the first guardian, or include email, photos, IDs, or family data.
    return {f"g1_{key}": str(matches[0].get(key) or "") for key in GUARDIAN_FIELDS}


def latest_enrollment(session: Session, account_id: int) -> ParentEnrollment | None:
    return session.exec(
        select(ParentEnrollment)
        .join(ParentRegistrationRequest)
        .where(ParentRegistrationRequest.parent_account_id == account_id)
        .order_by(ParentRegistrationRequest.created_at.desc())
    ).first()


def source_snapshot(child: Child) -> dict:
    return {
        "profile": child_profile_form_data_from_child(child),
        "family_id": child.family_id,
        "child_updated_at": str(child.updated_at),
        "family_updated_at": str(child.family.updated_at) if child.family else None,
    }


def enrollment_target(
    session: Session, child_id: int | None, guardian_order: int | None, *, allow_new_guardian: bool = False
) -> tuple[Child | None, int]:
    if child_id is None:
        return None, 1
    child = session.get(Child, child_id)
    if child is None:
        raise ValueError("対象園児が見つかりません")
    profiles = (
        child.family.guardian_profiles()
        if child.family
        else guardian_profiles_from_child(child)
    )
    next_order = max((item["order"] for item in profiles), default=0) + 1
    if allow_new_guardian and guardian_order == 0:
        guardian_order = next_order
    if guardian_order is None:
        # Choosing a person in an existing family is a staff action, never a name match.
        if profiles:
            raise ValueError("園児詳細の対象保護者から初回入力を依頼してください")
        guardian_order = 1
    target = next((item for item in profiles if item["order"] == guardian_order), None)
    if target and target.get("parent_account_id"):
        raise ValueError(
            "この保護者にはアカウントがあります。既存の認証管理を利用してください"
        )
    if not target and profiles and not (allow_new_guardian and guardian_order == next_order):
        raise ValueError("保護者の紐付け先が変更されています")
    return child, guardian_order


def prepare_enrollment(
    session: Session,
    account: ParentAccount,
    child_name: str,
    child_id: int | None = None,
    guardian_order: int | None = None,
    *,
    allow_stopped: bool = False,
) -> ParentEnrollment:
    child_name = child_name.strip()
    if not child_name or len(child_name) > 200:
        raise ValueError("子どもの名前を200文字以内で入力してください")
    credential = session.exec(
        select(PasswordCredential).where(
            PasswordCredential.parent_account_id == account.id,
            PasswordCredential.principal_type == "parent",
        )
    ).first()
    if (account.status != ParentAccountStatus.active and not allow_stopped) or (
        credential and credential.password_hash
    ):
        raise ValueError("利用開始済み・停止中のアカウントには初回入力を依頼できません")
    if session.exec(
        select(ParentChildLink).where(ParentChildLink.parent_account_id == account.id)
    ).first():
        raise ValueError(
            "園児の閲覧権限があるアカウントには既存の登録手続きを利用してください"
        )
    adding_guardian = child_id is not None and guardian_order == 0
    child, order = enrollment_target(session, child_id, guardian_order, allow_new_guardian=adding_guardian)
    snapshot = source_snapshot(child) if child else None
    if adding_guardian:
        snapshot["adding_guardian"] = True
    return ParentEnrollment(
        child_name=child.full_name if child else child_name,
        child_id=child_id,
        guardian_order=order,
        source_snapshot=snapshot,
    )


def enrollment_state(session: Session, raw_state: str):
    from parent_auth import _get_registration_session

    state = _get_registration_session(session, raw_state, "identity")
    registration = session.get(ParentRegistrationRequest, state.registration_request_id)
    enrollment = session.get(ParentEnrollment, state.registration_request_id)
    account = session.get(ParentAccount, state.parent_account_id)
    if (
        not registration
        or not enrollment
        or not account
        or registration.parent_account_id != account.id
        or registration.status != "invited"
        or enrollment.applied_at
        or account.status != ParentAccountStatus.active
        or registration.email_normalized_snapshot != normalize_login_id(account.email)
    ):
        raise AuthenticationFailed("招待リンクから手続きをやり直してください")
    if session.get(ParentNamedQR, registration.id):
        from parent_named_qr import _current
        if not _current(session, registration):
            raise AuthenticationFailed("登録情報が変わりました。園にご確認ください。")
    return state, registration, enrollment, account


def validate_enrollment_data(
    data: dict, *, existing_child: bool, guardian_only: bool = False
) -> dict[str, str]:
    values = {}
    labels = GUARDIAN_ONLY_FIELDS if guardian_only else FIELD_LABELS
    for key, label in labels.items():
        value = str(data.get(key, "")).strip()
        limit = 2000 if key in {"medical_notes", "allergy"} else 300
        if len(value) > limit or any(
            0xD800 <= ord(c) <= 0xDFFF or ord(c) == 0 for c in value
        ):
            raise ValueError(f"{label}の入力内容を確認してください")
        values[key] = value
    required = [
        "g1_last_name",
        "g1_first_name",
        "g1_last_name_kana",
        "g1_first_name_kana",
        "g1_relationship",
        "g1_phone",
    ]
    if not guardian_only:
        required = ["last_name", "first_name", "last_name_kana", "first_name_kana",
                    "birth_date", "enrollment_date", "home_address", *required]
    if existing_child:
        for key in values:
            if key.startswith("g2_"):
                values[key] = ""
    elif not guardian_only and any(values[f"g2_{key}"] for key in GUARDIAN_FIELDS):
        required += [f"g2_{key}" for key in ("last_name", "first_name", "relationship")]
    for key in required:
        if not values[key]:
            raise ValueError(f"{labels[key]}を入力してください")
    if guardian_only:
        return values
    try:
        birth = date.fromisoformat(values["birth_date"])
        enrollment = date.fromisoformat(values["enrollment_date"])
    except ValueError as exc:
        raise ValueError("日付を正しく入力してください") from exc
    if birth > local_today() or enrollment < birth:
        raise ValueError("生年月日と入園予定日の前後関係を確認してください")
    return values


def _qr_contact_changes(enrollment, values):
    """None requires review before activation. An empty dict is a verified match."""
    original = guardian_prefill_values(enrollment)
    if not original or any(
        values[f"g1_{key}"] != original[f"g1_{key}"].strip() for key in QR_IDENTITY_FIELDS
    ):
        return None
    changes = {}
    for key in QR_CONTACT_FIELDS:
        old, new = original[f"g1_{key}"].strip(), values[f"g1_{key}"]
        if new and new != old:
            changes[key] = {"old": old, "new": new}
    return changes


def is_auto_enrollment(enrollment):
    return is_guardian_only_submission(enrollment) and enrollment.submitted_data.get("_qr_auto") is True


def auto_target_current(session, registration, enrollment, account):
    """After linking, recheck the intended adult, not the now-obsolete unlinked snapshot."""
    child = session.get(Child, enrollment.child_id)
    if (not child or child.status != ChildStatus.enrolled or not child.family or child.family.is_archived
            or child.id != registration.matched_child_id or child.family_id != account.family_id
            or child.full_name != enrollment.child_name
            or (enrollment.source_snapshot or {}).get("family_id") not in (None, child.family_id)
            or registration.parent_account_id != account.id or account.email_removed
            or account.status != ParentAccountStatus.active or not enrollment.applied_at
            or registration.email_normalized_snapshot != normalize_login_id(account.email)
            or not session.get(ParentNamedQR, registration.id)):
        return False
    rows = [p for p in child.family.guardian_profiles()
            if p.get("order") == enrollment.guardian_order or p.get("parent_account_id") == account.id]
    links = session.exec(select(ParentChildLink.child_id).where(ParentChildLink.parent_account_id == account.id)).all()
    return (links == [child.id] and len(rows) == 1 and rows[0].get("parent_account_id") == account.id
            and rows[0].get("order") == enrollment.guardian_order
            and normalize_login_id(rows[0].get("email") or "") == registration.email_normalized_snapshot
            and all((rows[0].get(key) or "").strip() == enrollment.submitted_data[f"g1_{key}"]
                    for key in QR_IDENTITY_FIELDS))


def submit_enrollment(session: Session, raw_state: str, data: dict) -> None:
    state, registration, enrollment, account = enrollment_state(session, raw_state)
    qr = session.get(ParentNamedQR, registration.id)
    if qr:
        from parent_named_qr import _claim
        from parent_test_registration import is_test, lock_account
        lock_account(session, account.id)
        state, registration, enrollment, account = enrollment_state(session, raw_state)
        if qr.protected_code is not None or registration.invitation_token_hash:
            raise AuthenticationFailed("ご本人の用紙から手続きをやり直してください")
        _claim(session, qr, registration)
    is_public = session.get(ParentPublicRegistration, registration.id) is not None
    # The invitation fixes the target. Client fields cannot select the input scope.
    guardian_only = enrollment.child_id is not None and not is_public
    values = validate_enrollment_data(
        data, existing_child=enrollment.child_id is not None, guardian_only=guardian_only
    )
    if not is_public and not guardian_only and compact_name(values["last_name"] + values["first_name"]) != compact_name(
        enrollment.child_name
    ):
        raise ValueError(
            "子どもの名前が招待内容と異なります。入力内容を確認し、招待の名前に誤りがある場合は園へご連絡ください"
        )
    claimed = session.execute(
        update(ParentRegistrationRequest)
        .where(
            ParentRegistrationRequest.id == registration.id,
            ParentRegistrationRequest.status == "invited",
        )
        .values(status="pending_review", submitted_at=utc_now(), updated_at=utc_now())
    )
    if claimed.rowcount != 1:
        raise AuthenticationFailed("この申請は既に送信されています")
    if qr:
        from parent_named_qr import discard
        discard(session, registration, qr)
        if guardian_only and (is_test(enrollment) or not session.get(ParentTestRegistration, account.id)):
            changes = _qr_contact_changes(enrollment, values)
            if changes is not None:
                values["_qr_auto"] = True
                values["_qr_contact_changes"] = changes
    if is_public:
        enrollment.child_name = f"{values['last_name']} {values['first_name']}"
        account.display_name = f"{values['g1_last_name']} {values['g1_first_name']}（確認待ち）"
        session.add(account)
    if guardian_only:
        values["_input_scope"] = GUARDIAN_ONLY_SCOPE
    enrollment.submitted_data = values
    state.consumed_at = utc_now()
    session.add(enrollment)
    session.add(state)
    if is_auto_enrollment(enrollment):
        from parent_auth import _auto_approve_named_registration
        session.flush()
        _auto_approve_named_registration(session, registration, account, enrollment)
    session.commit()


def compact_name(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).split()).casefold()


def _bind_verified_guardian(session, family, order, account):
    """Link the verified slot and its copies without replacing other guardians or household data."""
    profiles = [dict(p) for p in family.guardian_profiles()]
    matches = [p for p in profiles if p.get("order") == order]
    stale = "登録情報が変わりました。園にご確認ください。"
    if (len(matches) != 1 or family.is_archived or account.family_id or matches[0].get("parent_account_id")
            or normalize_login_id(matches[0].get("email") or "") != normalize_login_id(account.email)):
        raise AuthenticationFailed(stale)
    own = matches[0]
    own["parent_account_id"] = account.id
    set_family_guardian_profiles(family, profiles)
    family.updated_at = utc_now()
    account.family_id = family.id
    account.display_name = f"{own['last_name']} {own['first_name']}"
    account.registration_verification_name = f"{own['last_name_kana']} {own['first_name_kana']}"
    account.registration_verification_name_type = "kana"
    account.home_address = family.home_address
    for key in QR_CONTACT_FIELDS:
        setattr(account, key, own.get(key) or None)
    account.updated_at = family.updated_at
    session.add_all([family, account])
    for child in family.children:
        copies = [p for p in child.guardians if p.order == order or p.parent_account_id == account.id]
        if copies:
            row = copies[0]
            if (len(copies) != 1 or row.parent_account_id
                    or any((getattr(row, key) or "").strip() != (own.get(key) or "").strip()
                           for key in GUARDIAN_FIELDS)
                    or normalize_login_id(row.email or "") != normalize_login_id(account.email)):
                raise AuthenticationFailed(stale)
            row.parent_account_id = account.id
        else:
            row = Guardian(child_id=child.id, order=order, photo_id=own.get("photo_id"),
                           parent_account_id=account.id, email=account.email,
                           **{key: own.get(key) or None for key in GUARDIAN_FIELDS})
        child.updated_at = family.updated_at
        session.add_all([child, row])
        session.flush()
        session.expire(child, ["guardians"])
    return own


def apply_enrollment(
    session: Session,
    registration: ParentRegistrationRequest,
    account: ParentAccount,
    actor,
) -> None:
    enrollment = session.get(ParentEnrollment, registration.id)
    if not enrollment or not enrollment.submitted_data or enrollment.applied_at:
        raise ValueError("初回入力の提出内容を確認してください")
    if registration.email_normalized_snapshot != normalize_login_id(account.email):
        raise ValueError("メールアドレスが変更されています。再招待してください")
    from parent_test_registration import current_test, is_test
    adding_guardian = bool((enrollment.source_snapshot or {}).get("adding_guardian"))
    guardian_only = is_guardian_only_submission(enrollment)
    automatic = actor is None
    if automatic and (not is_auto_enrollment(enrollment) or adding_guardian
                      or not session.get(ParentNamedQR, registration.id)):
        raise ValueError("個別QRの申請内容を確認してください")
    if is_test(enrollment):
        if not guardian_only or adding_guardian or not current_test(session, registration, enrollment):
            raise ValueError("テスト登録の対象が変わりました。認証管理で確認してください。")
        child = session.get(Child, enrollment.child_id)
    else:
        prepare_enrollment(
            session, account, enrollment.child_name, enrollment.child_id,
            0 if adding_guardian else enrollment.guardian_order,
        )
        child, order = enrollment_target(
            session, enrollment.child_id, enrollment.guardian_order, allow_new_guardian=adding_guardian
        )
        original_snapshot = {key: value for key, value in (enrollment.source_snapshot or {}).items() if key != "adding_guardian"}
        if session.get(ParentNamedQR, registration.id):
            from parent_named_qr import same_guardian
            if not same_guardian(child, enrollment):
                raise ValueError("招待後に園児または対象の保護者情報が変わりました。台帳を確認し、申請を却下して新しい用紙を発行してください。")
        elif child and source_snapshot(child) != original_snapshot:
            raise ValueError("招待後に園児・家族情報が変更されています。再招待してください")
    if guardian_only and (child is None or session.get(ParentPublicRegistration, registration.id)):
        raise ValueError("申請の登録先を確認してください")
    values = validate_enrollment_data(
        enrollment.submitted_data, existing_child=child is not None, guardian_only=guardian_only
    )
    if not guardian_only and compact_name(values["last_name"] + values["first_name"]) != compact_name(
        enrollment.child_name
    ):
        raise ValueError(
            "子どもの名前が招待内容と異なります。宛先と名前を確認し再招待してください"
        )
    # Claim before creating the child so repeated/concurrent approval cannot duplicate it.
    claimed = session.execute(
        update(ParentRegistrationRequest)
        .where(
            ParentRegistrationRequest.id == registration.id,
            ParentRegistrationRequest.status == "pending_review",
        )
        .values(status="reviewing")
    )
    if claimed.rowcount != 1:
        raise ValueError("この申請は既に処理されています")
    if is_test(enrollment):
        # Consume the submission, bypassing every ledger, account profile and access writer.
        enrollment.applied_at = utc_now()
        registration.matched_child_id = child.id
        session.add_all([enrollment, registration])
        return
    is_new = child is None
    before = build_child_profile_snapshot(session, child) if child else None
    if child is None:
        child = Child(
            **{
                key: values[key]
                for key in (
                    "last_name",
                    "first_name",
                    "last_name_kana",
                    "first_name_kana",
                )
            },
            birth_date=date.fromisoformat(values["birth_date"]),
            enrollment_date=date.fromisoformat(values["enrollment_date"]),
        )
        session.add(child)
        session.flush()
    family = create_family_for_child(session, child)
    if automatic:
        # Only bind the account. Do not pass submitted contact values to any ledger writer.
        own = _bind_verified_guardian(session, family, order, account)
        _link_enrollment(session, registration, enrollment, account, child, own, actor, before, is_new)
        return
    payload = child_profile_form_data_from_child(child)
    preserve_child = adding_guardian or guardian_only
    for key in (() if preserve_child else CHILD_FIELDS):
        if not is_new and not values[key]:
            continue
        # The profile writer reads child fields from child_data; updating only
        # its flattened form would silently discard the submitted answers.
        target = payload["child_data"] if key in payload["child_data"] else payload
        target[key] = values[key]
    profiles = [
        dict(item) for item in family.guardian_profiles() if item["order"] != order
    ]
    own = next((dict(item) for item in family.guardian_profiles() if item["order"] == order), {})
    # Initial intake can supplement an imported ledger. Blank optional answers
    # do not remove existing information; later corrections use reviewed edits.
    own.update({
        key: values[f"g1_{key}"] for key in GUARDIAN_FIELDS
        if is_new or values[f"g1_{key}"]
    })
    own.update(order=order, email=account.email, parent_account_id=None)
    profiles.append(own)
    if is_new and values["g2_last_name"]:
        profiles.append(
            {**{key: values[f"g2_{key}"] for key in GUARDIAN_FIELDS}, "order": 2}
        )
    payload["guardians_data"] = profiles
    if guardian_only:
        # Registering an adult must neither revalidate nor rewrite the child's profile.
        apply_family_shared_data(session, family, {
            "family_name": family.family_name,
            "home_address": family.home_address,
            "home_phone": family.home_phone,
            "guardians_data": profiles,
        })
    else:
        previous_extra = dict(child.extra_data or {})
        apply_child_profile_payload(session, child, payload)
        child.extra_data = {**previous_extra, **(child.extra_data or {})}
    account.family_id = family.id
    account.display_name = f"{own['last_name']} {own['first_name']}"
    account.registration_verification_name = (
        f"{own['last_name_kana']} {own['first_name_kana']}"
    )
    account.registration_verification_name_type = "kana"
    session.add(account)
    session.flush()
    profiles = [dict(item) for item in family.guardian_profiles()]
    for profile in profiles:
        if profile["order"] == order:
            profile["parent_account_id"] = account.id
    apply_family_shared_data(
        session,
        family,
        {
            "family_name": family.family_name,
            "home_address": payload["home_address"],
            "home_phone": payload["home_phone"],
            "guardians_data": profiles,
        },
    )
    if not preserve_child:
        child.registration_verification_name = (
            f"{values['last_name_kana']} {values['first_name_kana']}"
        )
        child.registration_verification_name_type = "kana"
    _link_enrollment(session, registration, enrollment, account, child, own, actor, before, is_new)


def _link_enrollment(session, registration, enrollment, account, child, own, actor, before, is_new):
    actor_name = actor.display_name if actor else "個別QR自動登録"
    session.add(child)
    session.add(
        ParentChildLink(
            parent_account_id=account.id,
            child_id=child.id,
            relationship_label=own["relationship"],
            is_primary_contact=True,
        )
    )
    session.add(
        ParentChildLinkAudit(
            parent_account_id=account.id,
            child_id=child.id,
            operation="link",
            actor_user_id=actor.id if actor else None,
            actor_name=actor_name,
        )
    )
    enrollment.child_id = child.id
    enrollment.applied_at = utc_now()
    registration.matched_child_id = child.id
    session.add(enrollment)
    session.flush()
    record_child_profile_history(
        session,
        child,
        actor_name=actor_name,
        action="created" if is_new else "updated",
        previous_snapshot=before,
        source="parent_enrollment",
        requester_name=account.display_name,
    )
