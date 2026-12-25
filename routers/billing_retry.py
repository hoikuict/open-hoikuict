"""Confirm an individual retry and its impact on next month's bill."""
from time import time
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from auth import get_current_staff_user, require_admin, require_can_edit
from billing_retry_service import apply_retry, retry_state, set_confirmation
from database import get_session
from models import BillingCycleStatus
from routers.billing_bank import BANK_PAGE_HEADERS, _sign_review, _valid_review
from template_utils import create_templates

router = APIRouter(prefix="/debits/{cycle_id}/retry")
templates = create_templates()
LABELS = {"add": "再請求を追加", "cancel": "再請求を取消", "confirm": "翌月の請求を確定", "unconfirm": "翌月の確定を解除"}
STALE = "請求や確認内容が変わりました。一覧に戻って確認してください。"


def _screen(request, user, state, **extra):
    return templates.TemplateResponse(request, "billing/retry.html", {
        **state, "current_user": user, "private_billing": True, "labels": LABELS,
        "url": f'/billing/debits/{state["cycle"].id}/retry', **extra,
    }, status_code=extra.get("status", 200), headers=BANK_PAGE_HEADERS)


@router.get("")
def retry_list(cycle_id: int, request: Request, done: str = "", session: Session = Depends(get_session),
               current_user=Depends(get_current_staff_user)):
    require_can_edit(current_user)
    state = retry_state(session, cycle_id)
    if not state:
        raise HTTPException(404, "請求月が見つかりません。")
    return _screen(request, current_user, state, done=LABELS.get(done))


@router.post("")
def update_retry(cycle_id: int, request: Request, operation: str = Form(...), step: str = Form(...),
                 claim_id: int = Form(0), checked: bool = Form(False), reason: str = Form(""),
                 version: str = Form(...), token: str = Form(""), session: Session = Depends(get_session),
                 current_user=Depends(get_current_staff_user)):
    require_can_edit(current_user)
    if operation == "unconfirm":
        require_admin(current_user)
    if operation not in LABELS or step not in {"review", "save"}:
        raise HTTPException(400, "操作を確認してください。")
    state = retry_state(session, cycle_id, lock=step == "save")
    if not state:
        raise HTTPException(404, "請求月が見つかりません。")
    target = state["target"]
    row = None
    reason = reason.strip()
    try:
        if state["block"]:
            raise ValueError(state["block"])
        if operation in {"add", "cancel"}:
            row = next((r for r in state["rows"] if r["source"].id == claim_id), None)
            if not row or bool(row["added"]) != (operation == "cancel"):
                raise ValueError(STALE)
            if not state["editable"]:
                raise ValueError("翌月の確定前だけ再請求を追加・取消できます。")
            if row["issue"]:
                raise ValueError(row["issue"])
            if operation == "add" and not checked:
                raise ValueError("未回収と重複がないことを確認してください。")
            if operation == "cancel" and not 1 <= len(reason) <= 500:
                raise ValueError("取消理由を500文字以内で入力してください。")
        elif not state["rows"] or (operation == "unconfirm") != (target.status == BillingCycleStatus.confirmed):
            raise ValueError(STALE)
        if version != (row or state)["version"]:
            raise ValueError(STALE)
        values = [operation, claim_id, checked, reason]
        if step == "review":
            return _screen(request, current_user, state, selected=row, operation=operation, reason=reason,
                           checked=checked, selected_version=version,
                           token=_sign_review(request, current_user, version, values, int(time())))
        if not _valid_review(request, current_user, version, values, token):
            raise ValueError(STALE)
        if row:
            apply_retry(session, state, row, reason, current_user.name)
        else:
            set_confirmation(session, target, operation == "confirm", current_user.name)
        session.commit()
    except (ValueError, IntegrityError) as exc:
        session.rollback()
        return _screen(request, current_user, retry_state(session, cycle_id),
                       error=str(exc) if isinstance(exc, ValueError) else STALE, status=409)
    return RedirectResponse(f"/billing/debits/{cycle_id}/retry?" + urlencode({"done": operation}),
                            303, headers=BANK_PAGE_HEADERS)
