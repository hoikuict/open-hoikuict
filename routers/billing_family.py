"""Review and save a family mandate. Never expose a facility's bank details to account staff."""
from time import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from auth import get_current_staff_user
from billing_bank_service import has_contracts, list_billing_settings
from billing_family_contracts import (
    ASSIGNMENT_FIELDS, PROFILE_FIELDS, check_pending, family_form, save_profile,
    updated_periods, validate_profile,
)
from database import get_session
from models import BillingClaim, BillingCycle, Child, FamilyBillingProfile
from routers.billing_bank import BANK_PAGE_HEADERS, _form, _sign_review, _valid_review
from staff_permissions import require_billing_account_manager
from template_utils import create_templates
from zengin_service import lock_billing_cycle


router = APIRouter(prefix="/cycles/{cycle_id}/child-charges/{child_id}/profile")
templates = create_templates()
_CONFLICT = "家族の所属・口座・契約または請求の状態が変更されました。開き直して確認してください。"


@router.post("/review")
@router.post("/modify")
@router.post("/save")
def update_contract_profile(
    request: Request, cycle_id: int, child_id: int, form=Depends(_form),
    session: Session = Depends(get_session), current_user=Depends(get_current_staff_user),
):
    actor = require_billing_account_manager(session, current_user)
    action = request.url.path.rsplit("/", 1)[-1]
    saving = action == "save"
    cycle = lock_billing_cycle(session, cycle_id) if saving else session.get(BillingCycle, cycle_id)
    if not cycle:
        raise HTTPException(404, "請求月が見つかりません。")
    settings = list_billing_settings(session, lock=saving)
    if not has_contracts(settings):
        raise HTTPException(409, "振替契約が登録されていません。")
    child = session.get(Child, child_id, with_for_update=saving)
    if not child or child.family_id is None:
        raise HTTPException(404, "園児の家族情報が見つかりません。")
    claim_query = select(BillingClaim).where(
        BillingClaim.billing_cycle_id == cycle.id, BillingClaim.family_id == child.family_id,
    )
    profile_query = select(FamilyBillingProfile).where(FamilyBillingProfile.family_id == child.family_id)
    claim = session.exec(claim_query.with_for_update() if saving else claim_query).first()
    profile = session.exec(profile_query.with_for_update() if saving else profile_query).first()
    state = family_form(cycle, child, profile, claim, settings)
    if state["locked"]:
        raise HTTPException(409, state["locked"])
    if form.get("version") != state["version"]:
        raise HTTPException(409, _CONFLICT)
    values = {key: str(form.get(key, "")) for key in (*PROFILE_FIELDS, *ASSIGNMENT_FIELDS)}
    state["values"] = values

    def respond(*, review=False, error="", errors=None, status=200):
        state.update(review=review, error=error, errors=errors or {})
        if review:
            state["token"] = _sign_review(request, current_user, state["version"], values, int(time()))
        return templates.TemplateResponse(
            request, "billing/family_review.html", {
                "current_user": current_user, "private_billing": True, "child": child,
                "cycle": cycle, "family_form": state,
            }, status_code=status, headers=BANK_PAGE_HEADERS,
        )

    if action == "modify":
        return respond()
    if saving and not _valid_review(request, current_user, state["version"], values, form.get("review_token")):
        return respond(error="確認した内容が変わったか確認の有効期限が切れました。再度確認してください。", status=409)
    errors = validate_profile(values, profile, settings, cycle.year_month)
    if errors:
        return respond(error="入力内容を確認してください。", errors=errors, status=400)
    try:
        periods = updated_periods(profile, cycle.year_month, values)
        check_pending(session, cycle, child, profile, values, periods)
    except ValueError as exc:
        return respond(error=str(exc), status=400)
    if not saving:
        return respond(review=True)
    if form.get("verified") != "1":
        return respond(review=True, error="依頼内容を照合してチェックしてください。", status=400)
    try:
        save_profile(session, actor, child, cycle, claim, profile, values, periods)
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, _CONFLICT)
    return RedirectResponse(
        f"/billing/accounts?cycle_id={cycle_id}&saved=1", status_code=303, headers=BANK_PAGE_HEADERS,
    )
