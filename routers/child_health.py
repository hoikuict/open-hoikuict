from __future__ import annotations

from datetime import date
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import update
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from auth import get_current_staff_user, require_can_edit
from child_health_service import (
    build_health_attention_labels,
    build_health_check_chart_records,
    build_measurement_chart_payload,
    expired_allergy_count,
    get_or_create_child_health_profile,
    has_priority_management_items,
    health_check_is_stale,
    latest_health_check,
    latest_measurement_summary,
    load_child_allergies,
    load_allergies_for_children,
    load_health_checks_for_children,
    load_health_check_records,
    load_health_profiles_for_children,
    sync_child_extra_data_from_health_records,
    sync_health_records_from_legacy_extra_data,
)
from child_profile_history import (
    build_allergy_records_snapshot,
    build_child_profile_snapshot,
    ensure_health_allergy_baseline,
    ensure_initial_child_profile_history,
    record_child_profile_history,
)
from child_profile_changes import submitted_health_fields
from database import get_session
from parent_health_record_service import HEALTH_HEADERS
from parent_medical_service import current_values, lock_child, require_current, revision, staff_medical_context
from models import (
    AllergenCategory,
    AllergySeverity,
    Child,
    ChildAllergy,
    ChildHealthProfile,
    ParentMedicalResponse,
    Classroom,
    HealthCheckRecord,
    HealthCheckCorrection,
    HealthCheckType,
)
from time_utils import local_today, utc_now

router = APIRouter(tags=["child_health"])
child_router = APIRouter(prefix="/children/{child_id}/health", tags=["child_health"])
from template_utils import create_templates

templates = create_templates()


def _prepare_allergy_history(session: Session, child: Child, *, registering_allergen: Optional[str] = None):
    # A direct POST can arrive before opening the health summary.
    sync_health_records_from_legacy_extra_data(session, child, registering_allergen=registering_allergen)
    previous_snapshot = build_child_profile_snapshot(session, child)
    ensure_initial_child_profile_history(session, child, snapshot=previous_snapshot)
    previous_allergies = build_allergy_records_snapshot(session, child.id)
    ensure_health_allergy_baseline(session, child, previous_allergies)
    return previous_snapshot, previous_allergies


def _mark_allergy_present(session: Session, child: Child, actor_name: str) -> None:
    profile = get_or_create_child_health_profile(session, child, actor_name=actor_name)
    if not profile.has_allergy:
        profile.has_allergy = True
        profile.updated_by = actor_name
        profile.updated_at = utc_now()
        session.add(profile)


def _record_allergy_history(
    session: Session,
    child: Child,
    *,
    current_user,
    previous_snapshot,
    previous_allergies,
):
    current_allergies = build_allergy_records_snapshot(session, child.id)
    record_child_profile_history(
        session,
        child,
        actor_name=current_user.name,
        previous_snapshot=previous_snapshot,
        source="health_management",
        allergy_before=previous_allergies,
        allergy_after=current_allergies,
    )


def _load_child(session: Session, child_id: int) -> Child:
    child = session.exec(
        select(Child)
        .options(selectinload(Child.classroom), selectinload(Child.family))
        .where(Child.id == child_id)
    ).first()
    if child is None:
        raise HTTPException(status_code=404, detail="園児が見つかりません")
    return child


def _ensure_health_records(session: Session, child: Child) -> None:
    if sync_health_records_from_legacy_extra_data(session, child):
        session.commit()
        session.refresh(child)


def _parse_optional_date(raw_value: Optional[str]) -> Optional[date]:
    value = str(raw_value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_optional_float(raw_value: Optional[str]) -> Optional[float]:
    value = str(raw_value or "").strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _parse_optional_int(raw_value: Optional[str]) -> Optional[int]:
    value = str(raw_value or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _checked(raw_value: Optional[str]) -> bool:
    return str(raw_value or "").lower() in {"on", "true", "1", "yes"}


def _normalize_range_key(raw_value: Optional[str]) -> str:
    return raw_value if raw_value in {"1y", "all"} else "1y"


def _normalize_status(raw_value: Optional[str]) -> str:
    return raw_value if raw_value in {"enrolled", "all", "graduated", "withdrawn"} else "enrolled"


def _normalize_attention(raw_value: Optional[str]) -> str:
    return raw_value if raw_value in {"all", "needs_attention"} else "all"


def _matches_health_search(child: Child, search_text: str) -> bool:
    normalized = search_text.strip().lower()
    if not normalized:
        return True

    candidates = [
        child.full_name,
        child.full_name_kana,
        child.classroom.name if child.classroom else "",
        child.family.family_name if child.family else "",
    ]
    return any(normalized in str(candidate or "").lower() for candidate in candidates)


@router.get("/health", response_class=HTMLResponse)
def health_overview(
    request: Request,
    status: str = Query(default="enrolled"),
    attention: str = Query(default="all"),
    classroom_id: Optional[str] = Query(default=None),
    q: str = Query(default=""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    current_status = _normalize_status(status)
    current_attention = _normalize_attention(attention)
    current_classroom_id = _parse_optional_int(classroom_id)

    classrooms = session.exec(select(Classroom).order_by(Classroom.display_order, Classroom.id)).all()
    statement = (
        select(Child)
        .options(selectinload(Child.classroom), selectinload(Child.family))
        .outerjoin(Classroom, Child.classroom_id == Classroom.id)
        .order_by(Classroom.id.is_(None), Classroom.display_order, Classroom.id,
                  Child.last_name_kana == "", Child.last_name_kana,
                  Child.first_name_kana, Child.id)
    )
    if current_status != "all":
        statement = statement.where(Child.status == current_status)
    if current_classroom_id is not None:
        statement = statement.where(Child.classroom_id == current_classroom_id)

    children = session.exec(statement).all()

    changed = False
    for child in children:
        changed = sync_health_records_from_legacy_extra_data(session, child) or changed
    if changed:
        session.commit()
        children = session.exec(statement).all()

    child_ids = [child.id for child in children if child.id is not None]
    profiles_by_child_id = load_health_profiles_for_children(session, child_ids)
    pending_medical = set(session.exec(select(ParentMedicalResponse.child_id).distinct().where(
        ParentMedicalResponse.child_id.in_(child_ids), ParentMedicalResponse.status == "pending"
    )).all())
    allergies_by_child_id = load_allergies_for_children(session, child_ids, include_inactive=False)
    checks_by_child_id = load_health_checks_for_children(session, child_ids)
    today_date = local_today()

    rows: list[dict[str, object]] = []
    for child in children:
        profile = profiles_by_child_id.get(child.id)
        allergies = allergies_by_child_id.get(child.id, [])
        check_records = checks_by_child_id.get(child.id, [])
        chart_records = build_health_check_chart_records(check_records, range_key="all")
        attention_labels = build_health_attention_labels(
            profile=profile,
            allergies=allergies,
            check_records=check_records,
            today=today_date,
        )
        if current_attention == "needs_attention" and not attention_labels:
            continue
        if not _matches_health_search(child, q):
            continue

        rows.append(
            {
                "child": child,
                "profile": profile,
                "allergies": allergies,
                "active_allergy_count": len(allergies),
                "expired_allergy_count": expired_allergy_count(allergies, today=today_date),
                "latest_record": latest_health_check(check_records),
                "latest_height": latest_measurement_summary(chart_records, "height_cm"),
                "latest_weight": latest_measurement_summary(chart_records, "weight_kg"),
                "health_check_stale": health_check_is_stale(check_records),
                "attention_labels": attention_labels,
                "medical_waiting": child.id in pending_medical,
            }
        )

    summary = {
        "children_count": len(rows),
        "attention_count": sum(1 for row in rows if row["attention_labels"]),
        "priority_management_count": sum(
            1 for row in rows if has_priority_management_items(row["profile"])
        ),
        "expired_allergy_children_count": sum(1 for row in rows if row["expired_allergy_count"]),
    }

    return templates.TemplateResponse(
        request,
        "health/overview.html",
        {
            "request": request,
            "current_user": current_user,
            "rows": rows,
            "summary": summary,
            "classrooms": classrooms,
            "current_status": current_status,
            "current_attention": current_attention,
            "current_classroom_id": current_classroom_id,
            "current_query": q,
        },
    )


def _profile_form_data(profile: ChildHealthProfile) -> dict[str, object]:
    return {
        "blood_type": profile.blood_type or "",
        "primary_doctor_name": profile.primary_doctor_name or "",
        "primary_doctor_phone": profile.primary_doctor_phone or "",
        "primary_doctor_address": profile.primary_doctor_address or "",
        "hospital_name": profile.hospital_name or "",
        "hospital_phone": profile.hospital_phone or "",
        "has_allergy": profile.has_allergy,
        "has_epipen": profile.has_epipen,
        "has_anaphylaxis": profile.has_anaphylaxis,
        "has_febrile_seizure": profile.has_febrile_seizure,
        "has_nursemaids_elbow": profile.has_nursemaids_elbow,
        "has_medication": profile.has_medication,
        "other_management_items": profile.other_management_items or "",
        "epipen_storage_location": profile.epipen_storage_location or "",
        "medical_history": profile.medical_history or "",
        "disability_info": profile.disability_info or "",
        "current_medications": profile.current_medications or "",
        "breastfed": profile.breastfed,
        "formula_type": profile.formula_type or "",
        "food_texture_level": profile.food_texture_level or "",
        "religious_dietary": profile.religious_dietary or "",
        "other_dietary_restrictions": profile.other_dietary_restrictions or "",
        "developmental_notes": profile.developmental_notes or "",
        "psychological_notes": profile.psychological_notes or "",
        "family_health_notes": profile.family_health_notes or "",
        "other_notes": profile.other_notes or "",
    }


def _allergy_form_data(form_data: Optional[dict[str, object]] = None) -> dict[str, object]:
    if form_data is not None:
        return form_data
    return {
        "allergy_id": "",
        "allergen_category": AllergenCategory.other_food.value,
        "allergen_name": "",
        "severity": AllergySeverity.mild.value,
        "symptoms": "",
        "diagnosis_confirmed": False,
        "diagnosis_date": "",
        "treating_doctor": "",
        "removal_required": None,
        "substitute_food": "",
        "action_plan": "",
        "source_document": "",
        "source_document_date": "",
        "valid_until": "",
        "notes": "",
    }


def _allergy_form_data_from_record(allergy: ChildAllergy) -> dict[str, object]:
    return _allergy_form_data(
        {
            "allergy_id": str(allergy.id or ""),
            "allergen_category": allergy.allergen_category.value,
            "allergen_name": allergy.allergen_name,
            "severity": allergy.severity.value,
            "symptoms": allergy.symptoms or "",
            "diagnosis_confirmed": allergy.diagnosis_confirmed,
            "diagnosis_date": allergy.diagnosis_date.isoformat() if allergy.diagnosis_date else "",
            "treating_doctor": allergy.treating_doctor or "",
            "removal_required": allergy.removal_required,
            "substitute_food": allergy.substitute_food or "",
            "action_plan": allergy.action_plan or "",
            "source_document": allergy.source_document or "",
            "source_document_date": allergy.source_document_date.isoformat() if allergy.source_document_date else "",
            "valid_until": allergy.valid_until.isoformat() if allergy.valid_until else "",
            "notes": allergy.notes or "",
        }
    )


def _check_form_data() -> dict[str, object]:
    return {
        "check_type": HealthCheckType.periodic.value,
        "checked_at": local_today().isoformat(),
        "height_cm": "",
        "weight_kg": "",
        "temperature": "",
        "heart_rate": "",
        "respiratory_rate": "",
        "general_condition": "",
        "overall_result": "",
        "doctor_name": "",
        "observer_name": "",
        "requires_followup": False,
        "followup_notes": "",
    }


@child_router.get("", response_class=HTMLResponse)
def health_summary(
    request: Request,
    child_id: int,
    notice: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    child = _load_child(session, child_id)
    _ensure_health_records(session, child)
    profile = get_or_create_child_health_profile(session, child)
    allergies = load_child_allergies(session, child_id, include_inactive=False)
    check_records = load_health_check_records(session, child_id)
    chart_records = build_health_check_chart_records(check_records, range_key="all")
    latest_record = latest_health_check(check_records)
    expired_allergies = [
        allergy for allergy in allergies if allergy.valid_until is not None and allergy.valid_until < local_today()
    ]

    return templates.TemplateResponse(
        request,
        "health/summary.html",
        {
            "overview_query": _health_overview_query(request),
            "request": request,
            "current_user": current_user,
            "child": child,
            "profile": profile,
            "allergies": allergies,
            "expired_allergies": expired_allergies,
            **staff_medical_context(session, child_id),
            "latest_record": latest_record,
            "latest_height": latest_measurement_summary(chart_records, "height_cm"),
            "latest_weight": latest_measurement_summary(chart_records, "weight_kg"),
            "health_check_stale": health_check_is_stale(check_records),
            "today_date": local_today(),
            "notice": {
                "profile_updated": "健康プロフィールを更新しました。",
                "allergy_created": "アレルギー情報を追加しました。",
                "allergy_updated": "アレルギー情報を更新しました。",
                "check_created": "健康診断記録を追加しました。",
            }.get(notice or "", ""),
        },
    )


@child_router.get("/profile", response_class=HTMLResponse)
def health_profile_form(
    request: Request,
    child_id: int,
    notice: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    child = _load_child(session, child_id)
    _ensure_health_records(session, child)
    profile = get_or_create_child_health_profile(session, child)
    return templates.TemplateResponse(
        request,
        "health/profile.html",
        {
            "request": request,
            "current_user": current_user,
            "child": child,
            "profile": profile,
            "form_data": _profile_form_data(profile),
            **staff_medical_context(session, child_id),
            "medical_version": revision(child_id, None, current_values(session, child_id), None, None),
            "notice": "健康プロフィールを更新しました。" if notice == "updated" else "",
            "form_error": "",
        },
    )


@child_router.post("/profile")
def update_health_profile(
    child_id: int,
    posted_health_fields: set[str] = Depends(submitted_health_fields),
    medical_version: Optional[str] = Form(None),
    blood_type: str = Form(""),
    primary_doctor_name: str = Form(""),
    primary_doctor_phone: str = Form(""),
    primary_doctor_address: str = Form(""),
    hospital_name: str = Form(""),
    hospital_phone: str = Form(""),
    has_allergy: Optional[str] = Form(None),
    has_epipen: Optional[str] = Form(None),
    has_anaphylaxis: Optional[str] = Form(None),
    has_febrile_seizure: Optional[str] = Form(None),
    has_nursemaids_elbow: Optional[str] = Form(None),
    has_medication: Optional[str] = Form(None),
    other_management_items: str = Form(""),
    epipen_storage_location: str = Form(""),
    medical_history: str = Form(""),
    disability_info: str = Form(""),
    current_medications: str = Form(""),
    breastfed: str = Form(""),
    formula_type: str = Form(""),
    food_texture_level: str = Form(""),
    religious_dietary: str = Form(""),
    other_dietary_restrictions: str = Form(""),
    developmental_notes: str = Form(""),
    psychological_notes: str = Form(""),
    family_health_notes: str = Form(""),
    other_notes: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    lock_child(session, child_id)
    child = _load_child(session, child_id)
    sync_health_records_from_legacy_extra_data(session, child)
    profile = get_or_create_child_health_profile(session, child, actor_name=current_user.name)
    if medical_version is not None:
        require_current(revision(child_id, None, current_values(session, child_id), None, None), medical_version)
    now = utc_now()

    def _none_if_blank(value: str) -> Optional[str]:
        cleaned = value.strip()
        return cleaned or None

    profile.blood_type = _none_if_blank(blood_type)
    profile.primary_doctor_name = _none_if_blank(primary_doctor_name)
    profile.primary_doctor_phone = _none_if_blank(primary_doctor_phone)
    profile.primary_doctor_address = _none_if_blank(primary_doctor_address)
    profile.hospital_name = _none_if_blank(hospital_name)
    profile.hospital_phone = _none_if_blank(hospital_phone)
    profile.has_allergy = _checked(has_allergy)
    profile.has_epipen = _checked(has_epipen)
    profile.has_anaphylaxis = _checked(has_anaphylaxis)
    profile.has_febrile_seizure = _checked(has_febrile_seizure)
    profile.has_nursemaids_elbow = _checked(has_nursemaids_elbow)
    profile.has_medication = _checked(has_medication)
    profile.other_management_items = _none_if_blank(other_management_items)
    profile.epipen_storage_location = _none_if_blank(epipen_storage_location)
    # Textareas can turn LF into CRLF without any edit by the staff member.
    history_changed = (
        "medical_history" in posted_health_fields
        and medical_history.strip().replace("\r\n", "\n")
        != (profile.medical_history or "").strip().replace("\r\n", "\n")
    )
    if history_changed:
        profile.medical_history = _none_if_blank(medical_history)
    profile.disability_info = _none_if_blank(disability_info)
    profile.current_medications = _none_if_blank(current_medications)
    if breastfed == "yes":
        profile.breastfed = True
    elif breastfed == "no":
        profile.breastfed = False
    else:
        profile.breastfed = None
    profile.formula_type = _none_if_blank(formula_type)
    profile.food_texture_level = _none_if_blank(food_texture_level)
    profile.religious_dietary = _none_if_blank(religious_dietary)
    profile.other_dietary_restrictions = _none_if_blank(other_dietary_restrictions)
    profile.developmental_notes = _none_if_blank(developmental_notes)
    profile.psychological_notes = _none_if_blank(psychological_notes)
    profile.family_health_notes = _none_if_blank(family_health_notes)
    profile.other_notes = _none_if_blank(other_notes)
    profile.updated_by = current_user.name
    profile.updated_at = now
    session.add(profile)
    # An unrelated save must not copy a staff-only history into the parent ledger.
    if history_changed:
        sync_child_extra_data_from_health_records(session, child, profile=profile)
    session.commit()
    return RedirectResponse(url=f"/children/{child_id}/health/profile?notice=updated", status_code=303)


def _removal_choice(values: Optional[list[str]]) -> Optional[bool]:
    if not values or len(values) != 1:
        return None
    # A checked box on a form opened before the update posts "on".
    return {"yes": True, "no": False, "on": True}.get(values[0])


@child_router.get("/allergies", response_class=HTMLResponse)
def allergy_list(
    request: Request,
    child_id: int,
    saved: Optional[int] = Query(default=None),
    notice: Optional[str] = Query(default=None),
    edit: Optional[int] = Query(default=None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    child = _load_child(session, child_id)
    _ensure_health_records(session, child)
    return _allergy_page(request, session, child, current_user, edit=edit, notice=notice, saved=saved)


def _allergy_page(
    request, session, child, current_user, *, edit=None, notice=None, saved=None,
    submitted=None, error="", conflict=False,
):
    allergies = load_child_allergies(session, child.id, include_inactive=True)
    editing_allergy = next((allergy for allergy in allergies if allergy.id == edit), None) if edit is not None else None
    if edit is not None and editing_allergy is None:
        raise HTTPException(status_code=404, detail="アレルギー情報が見つかりません")
    # Only report the current child's saved state. A bookmarked status URL can
    # outlive a later reactivation or deactivation.
    notice_text = ""
    record = next((item for item in allergies if item.id == saved), None)
    if record is not None:
        if notice == "deactivated" and not record.is_active:
            notice_text = "アレルギー情報を解除しました。"
        elif notice == "reactivated" and record.is_active:
            notice_text = "アレルギー情報を再有効化しました。"
        elif notice in ("created", "updated"):
            action = "追加" if notice == "created" else "更新"
            choice = "必要" if record.removal_required else "不要"
            notice_text = f"{record.allergen_name}を{action}しました。"
            if record.is_active:
                notice_text += f"除去対応は「{choice}」です。"
            else:
                notice_text += "解除済みのままです。有効な品目には含まれません。"
    if submitted is None:
        submitted = _allergy_form_data_from_record(editing_allergy) if editing_allergy else _allergy_form_data()
    return templates.TemplateResponse(
        request,
        "health/allergies.html",
        {
            "request": request,
            "current_user": current_user,
            "child": child,
            "allergies": allergies,
            "editing_allergy": editing_allergy,
            "form_data": submitted,
            "overview_query": _health_overview_query(request),
            "notice": notice_text,
            "notice_id": saved if notice != "created" else None,
            "form_error": error,
            "conflict": conflict,
            "allergen_categories": list(AllergenCategory),
            "allergy_severities": list(AllergySeverity),
        },
        status_code=409 if conflict else 400 if error else 200,
    )


def _allergy_redirect(request: Request, child_id: int, notice: str, saved: int):
    filters = _health_overview_query(request)
    location = f"/children/{child_id}/health/allergies?notice={notice}&saved={saved}"
    if filters:
        location += "&" + filters
    if notice != "created":
        location += f"#allergy-{saved}"
    return RedirectResponse(url=location, status_code=303)


_ALLERGY_CONFLICT = "別の画面で変更されたか、古い画面を開いています。保存しませんでした。"


@child_router.post("/allergies")
def save_allergy(
    request: Request,
    child_id: int,
    allergy_id: str = Form(""),
    allergy_version: str = Form(""),
    allergen_category: str = Form(AllergenCategory.other_food.value),
    allergen_name: str = Form(""),
    severity: str = Form(AllergySeverity.mild.value),
    symptoms: str = Form(""),
    diagnosis_confirmed: Optional[str] = Form(None),
    diagnosis_date: str = Form(""),
    treating_doctor: str = Form(""),
    removal_required: Optional[list[str]] = Form(None),
    substitute_food: str = Form(""),
    action_plan: str = Form(""),
    source_document: str = Form(""),
    source_document_date: str = Form(""),
    valid_until: str = Form(""),
    notes: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    # Serialize the version check, legacy sync and history write for this child.
    lock_child(session, child_id)
    child = _load_child(session, child_id)
    allergy_id_value = _parse_optional_int(allergy_id)
    if (allergy_id or allergy_version) and allergy_id_value is None:
        raise HTTPException(status_code=400, detail="更新するアレルギー情報を確認してください")
    existing_allergy = None
    if allergy_id_value is not None:
        existing_allergy = session.get(ChildAllergy, allergy_id_value)
        if existing_allergy is None or existing_allergy.child_id != child_id:
            raise HTTPException(status_code=404, detail="アレルギー情報が見つかりません")

    try:
        category_value = AllergenCategory(allergen_category)
        severity_value = AllergySeverity(severity)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="アレルギー種別が不正です") from exc

    allergen_name_value = allergen_name.strip()
    diagnosis_date_value = _parse_optional_date(diagnosis_date)
    source_document_date_value = _parse_optional_date(source_document_date)
    valid_until_value = _parse_optional_date(valid_until)

    removal_value = _removal_choice(removal_required)
    errors = []
    if not allergen_name_value:
        errors.append("アレルゲン名は必須です。")
    if removal_value is None:
        errors.append("除去対応の「必要」か「不要」を選んでください。")
    conflict = existing_allergy is not None and allergy_version != existing_allergy.updated_at.isoformat()
    if errors or conflict:
        return _allergy_page(
            request, session, child, current_user, edit=allergy_id_value,
            error=_ALLERGY_CONFLICT if conflict else " ".join(errors),
            conflict=conflict,
            submitted={
                "allergy_id": allergy_id,
                "allergen_category": allergen_category,
                "allergen_name": allergen_name,
                "severity": severity,
                "symptoms": symptoms,
                "diagnosis_confirmed": _checked(diagnosis_confirmed),
                "diagnosis_date": diagnosis_date,
                "treating_doctor": treating_doctor,
                "removal_required": removal_value,
                "substitute_food": substitute_food,
                "action_plan": action_plan,
                "source_document": source_document,
                "source_document_date": source_document_date,
                "valid_until": valid_until,
                "notes": notes,
            },
        )

    previous_snapshot, previous_allergies = _prepare_allergy_history(
        session, child, registering_allergen=allergen_name_value if existing_allergy is None else None,
    )
    now = utc_now()
    if existing_allergy is None:
        _mark_allergy_present(session, child, current_user.name)
        allergy = ChildAllergy(
            child_id=child_id,
            created_by=current_user.name,
            created_at=now,
            is_active=True,
        )
    else:
        allergy = existing_allergy

    allergy.allergen_category = category_value
    allergy.allergen_name = allergen_name_value
    allergy.severity = severity_value
    allergy.symptoms = symptoms.strip() or None
    allergy.diagnosis_confirmed = _checked(diagnosis_confirmed)
    allergy.diagnosis_date = diagnosis_date_value
    allergy.treating_doctor = treating_doctor.strip() or None
    allergy.removal_required = removal_value
    allergy.substitute_food = substitute_food.strip() or None
    allergy.action_plan = action_plan.strip() or None
    allergy.source_document = source_document.strip() or None
    allergy.source_document_date = source_document_date_value
    allergy.valid_until = valid_until_value
    allergy.notes = notes.strip() or None
    allergy.updated_by = current_user.name
    allergy.updated_at = now
    session.add(allergy)
    session.flush()
    sync_child_extra_data_from_health_records(session, child)
    _record_allergy_history(
        session,
        child,
        current_user=current_user,
        previous_snapshot=previous_snapshot,
        previous_allergies=previous_allergies,
    )
    saved_id = allergy.id
    session.commit()
    notice_key = "updated" if existing_allergy is not None else "created"
    return _allergy_redirect(request, child_id, notice_key, saved_id)


def _change_allergy_status(request, session, current_user, child_id, allergy_id, version, *, active):
    require_can_edit(current_user)
    lock_child(session, child_id)
    child = _load_child(session, child_id)
    allergy = session.get(ChildAllergy, allergy_id)
    if allergy is None or allergy.child_id != child_id:
        raise HTTPException(status_code=404, detail="アレルギー情報が見つかりません")
    if version != allergy.updated_at.isoformat() or allergy.is_active == active:
        return _allergy_page(
            request, session, child, current_user, conflict=True,
            error=_ALLERGY_CONFLICT + "最新の登録内容を確認してください。",
        )
    previous_snapshot, previous_allergies = _prepare_allergy_history(session, child)
    if active:
        _mark_allergy_present(session, child, current_user.name)
    allergy.is_active = active
    allergy.updated_by = current_user.name
    allergy.updated_at = utc_now()
    session.add(allergy)
    session.flush()
    sync_child_extra_data_from_health_records(session, child)
    _record_allergy_history(
        session,
        child,
        current_user=current_user,
        previous_snapshot=previous_snapshot,
        previous_allergies=previous_allergies,
    )
    session.commit()
    return _allergy_redirect(request, child_id, "reactivated" if active else "deactivated", allergy_id)


@child_router.post("/allergies/{allergy_id}/deactivate")
def deactivate_allergy(
    request: Request,
    child_id: int,
    allergy_id: int,
    allergy_version: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    return _change_allergy_status(
        request, session, current_user, child_id, allergy_id, allergy_version, active=False,
    )


@child_router.post("/allergies/{allergy_id}/reactivate")
def reactivate_allergy(
    request: Request,
    child_id: int,
    allergy_id: int,
    allergy_version: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    return _change_allergy_status(
        request, session, current_user, child_id, allergy_id, allergy_version, active=True,
    )


def _health_overview_query(request: Request) -> str:
    # Only carry list filters, never a caller-supplied return URL or edit/notice parameters.
    return urlencode({
        key: request.query_params[key]
        for key in ("status", "attention", "classroom_id", "q")
        if key in request.query_params
    })


@child_router.get("/check-records", response_class=HTMLResponse)
def health_check_list(
    request: Request,
    child_id: int,
    edit: Optional[int] = Query(default=None),
    range_key: str = Query(default="1y", alias="range"),
    notice: Optional[str] = Query(default=None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    child = _load_child(session, child_id)
    _ensure_health_records(session, child)
    editing_record = None
    form_data = _check_form_data()
    if edit is not None:
        require_can_edit(current_user)
        editing_record = session.get(HealthCheckRecord, edit)
        if editing_record is None or editing_record.child_id != child_id:
            raise HTTPException(404, "健診記録が見つかりません")
        values = editing_record.model_dump(mode="json")
        form_data = {key: values[key] if values[key] is not None else "" for key in form_data}
    return _render_check_records(
        request, session, current_user, child, _normalize_range_key(range_key), form_data,
        editing_record=editing_record, notice=notice,
    )


def _render_check_records(
    request: Request,
    session: Session,
    current_user,
    child: Child,
    selected_range: str,
    form_data: dict[str, object],
    *,
    editing_record: Optional[HealthCheckRecord] = None,
    correction_reason: str = "",
    notice: Optional[str] = None,
    date_error: str = "",
):
    records = load_health_check_records(session, child.id)
    chart_records = build_health_check_chart_records(records, range_key=selected_range)
    corrections = session.exec(select(HealthCheckCorrection).join(
        HealthCheckRecord, HealthCheckCorrection.record_id == HealthCheckRecord.id
    ).where(HealthCheckRecord.child_id == child.id).order_by(HealthCheckCorrection.id.desc())).all()

    return templates.TemplateResponse(
        request,
        "health/check_records.html",
        {
            "private_health": True,
            "request": request,
            "current_user": current_user,
            "child": child,
            "records": records,
            "chart_records": chart_records,
            "selected_range": selected_range,
            "height_summary": latest_measurement_summary(chart_records, "height_cm"),
            "weight_summary": latest_measurement_summary(chart_records, "weight_kg"),
            "chart_payload": build_measurement_chart_payload(chart_records, child=child),
            "check_types": list(HealthCheckType),
            "form_data": form_data,
            "editing_record": editing_record,
            "correction_reason": correction_reason,
            "corrections": corrections,
            "overview_query": _health_overview_query(request),
            "notice": {"created": "健康診断記録を追加しました。", "corrected": "健診記録を訂正し、変更履歴を保存しました。"}.get(notice, ""),
            "date_error": date_error,
        },
        status_code=400 if date_error else 200,
        headers=HEALTH_HEADERS,
    )


@child_router.post("/check-records")
def create_health_check_record(
    request: Request,
    child_id: int,
    check_type: str = Form(HealthCheckType.periodic.value),
    checked_at: str = Form(""),
    height_cm: str = Form(""),
    weight_kg: str = Form(""),
    temperature: str = Form(""),
    heart_rate: str = Form(""),
    respiratory_rate: str = Form(""),
    general_condition: str = Form(""),
    overall_result: str = Form(""),
    doctor_name: str = Form(""),
    observer_name: str = Form(""),
    requires_followup: Optional[str] = Form(None),
    followup_notes: str = Form(""),
    range_key: str = Form("1y"),
    record_id: Optional[int] = Form(None),
    revision: str = Form(""),
    correction_reason: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    child = _load_child(session, child_id)
    record = session.get(HealthCheckRecord, record_id) if record_id is not None else None
    if record_id is not None:
        if record is None or record.child_id != child_id:
            raise HTTPException(404, "健診記録が見つかりません")
        if revision != record.updated_at.isoformat():
            raise HTTPException(409, "他の職員が更新しています。画面を開き直してください")

    try:
        check_type_value = HealthCheckType(check_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="健診種別が不正です") from exc

    checked_at_value = _parse_optional_date(checked_at)
    selected_range = _normalize_range_key(range_key)
    if checked_at_value is None:
        return _render_check_records(
            request, session, current_user, child, selected_range,
            {
                "check_type": check_type,
                "checked_at": checked_at,
                "height_cm": height_cm,
                "weight_kg": weight_kg,
                "temperature": temperature,
                "heart_rate": heart_rate,
                "respiratory_rate": respiratory_rate,
                "general_condition": general_condition,
                "overall_result": overall_result,
                "doctor_name": doctor_name,
                "observer_name": observer_name,
                "requires_followup": _checked(requires_followup),
                "followup_notes": followup_notes,
            },
            editing_record=record,
            correction_reason=correction_reason,
            date_error="測定日は YYYY-MM-DD 形式で入力してください。" if checked_at.strip() else "測定日を入力してください。",
        )

    if record is not None and not 1 <= len(correction_reason.strip()) <= 500:
        raise HTTPException(400, "訂正理由を500文字以内で入力してください")

    height_value = _parse_optional_float(height_cm)
    weight_value = _parse_optional_float(weight_kg)
    temperature_value = _parse_optional_float(temperature)
    heart_rate_value = _parse_optional_int(heart_rate)
    respiratory_rate_value = _parse_optional_int(respiratory_rate)

    for raw, parsed, label in ((height_cm, height_value, "身長"), (weight_kg, weight_value, "体重"),
                               (temperature, temperature_value, "体温"), (heart_rate, heart_rate_value, "心拍数"),
                               (respiratory_rate, respiratory_rate_value, "呼吸数")):
        if raw.strip() and parsed is None:
            raise HTTPException(400, f"{label}は数値で入力してください")
    if heart_rate_value is not None and not 1 <= heart_rate_value <= 300:
        raise HTTPException(400, "心拍数は1から300の範囲で入力してください")
    if respiratory_rate_value is not None and not 1 <= respiratory_rate_value <= 150:
        raise HTTPException(400, "呼吸数は1から150の範囲で入力してください")
    if height_value is not None and not (30.0 <= height_value <= 200.0):
        raise HTTPException(status_code=400, detail="身長は 30.0cm 以上 200.0cm 以下で入力してください")
    if weight_value is not None and not (1.0 <= weight_value <= 100.0):
        raise HTTPException(status_code=400, detail="体重は 1.0kg 以上 100.0kg 以下で入力してください")
    if temperature_value is not None and not (30.0 <= temperature_value <= 45.0):
        raise HTTPException(status_code=400, detail="体温は 30.0℃ 以上 45.0℃ 以下で入力してください")

    now = utc_now()
    values = dict(
            check_type=check_type_value,
            checked_at=checked_at_value,
            height_cm=height_value,
            weight_kg=weight_value,
            temperature=temperature_value,
            heart_rate=heart_rate_value,
            respiratory_rate=respiratory_rate_value,
            general_condition=general_condition.strip() or None,
            overall_result=overall_result.strip() or None,
            doctor_name=doctor_name.strip() or None,
            observer_name=observer_name.strip() or None,
            requires_followup=_checked(requires_followup),
            followup_notes=followup_notes.strip() or None,
            updated_by=current_user.name,
            updated_at=now,
    )
    if record is None:
        session.add(HealthCheckRecord(child_id=child_id, created_by=current_user.name, created_at=now, **values))
    else:
        before = record.model_dump(mode="json")
        result = session.execute(update(HealthCheckRecord).where(
            HealthCheckRecord.id == record.id, HealthCheckRecord.updated_at == record.updated_at
        ).values(**values).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            session.rollback()
            raise HTTPException(409, "他の職員が更新しています。画面を開き直してください")
        session.refresh(record)
        session.add(HealthCheckCorrection(record_id=record.id, before=before, after=record.model_dump(mode="json"),
                    reason=correction_reason.strip(), actor_user_id=current_user.user_id,
                    actor_name=current_user.name, created_at=now))
    session.commit()
    overview_query = _health_overview_query(request)
    redirect_query = f"range={selected_range}&notice={'corrected' if record_id is not None else 'created'}"
    if overview_query:
        redirect_query += f"&{overview_query}"
    anchor = f"#check-record-{record_id}" if record_id is not None else ""
    return RedirectResponse(
        url=f"/children/{child_id}/health/check-records?{redirect_query}{anchor}",
        status_code=303,
    )


router.include_router(child_router)
