"""Administrator review of historical, untransmitted automatic test exports."""
from time import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from auth import get_current_staff_user, require_admin
from billing_trial import (
    CHANGED, TRIAL_LABELS, TRIAL_SNAPSHOT, TrialError, check_confirmation, inspect_trial,
    is_voided_trial, trial_history, trial_issue, void_trial,
)
from database import get_session
from models import BillingCycle, ZenginExportStatus
from routers.billing_bank import BANK_PAGE_HEADERS, _form, _sign_review, _valid_review
from template_utils import create_templates

router = APIRouter(prefix="/debits/{cycle_id}/trial")
templates = create_templates()

_STATUS = {
    ZenginExportStatus.created: "未提出", ZenginExportStatus.submitted: "提出済み",
    ZenginExportStatus.result_imported: "取込済み", ZenginExportStatus.canceled: "取消済み",
    ZenginExportStatus.superseded: "差し替え済み",
}


def _screen(request, session, user, cycle_id, export_id, *, form=None, action=None):
    require_admin(user)
    cycle = session.get(BillingCycle, cycle_id)
    if cycle is None:
        raise HTTPException(404, "請求月が見つかりません。")
    history = trial_history(session, cycle_id)
    rows = []
    selected = None
    for export in history:
        if export.contract_id is not None:
            continue
        snapshot = export.settings_snapshot if isinstance(export.settings_snapshot, dict) else {}
        # Never put an untrusted historical account, a family, or a hash into the HTML.
        checks = [(label, snapshot.get(key) == TRIAL_SNAPSHOT[key]) for key, label in TRIAL_LABELS.items()]
        voided = is_voided_trial(export)
        row = dict(
            id=export.id, count=export.total_count, amount=export.total_amount,
            submitted=export.submitted_at, voided=voided, checks=checks,
            matches=sum(match for _, match in checks),
            imported=bool(export.result_imported_at or export.result_file_hash
                          or export.status == ZenginExportStatus.result_imported),
            state="無効化済み" if voided else _STATUS[export.status],
            issue=trial_issue(cycle, export, history),
        )
        if voided:
            row.update(actor=export.canceled_by, at=export.canceled_at, reason=export.canceled_reason)
        rows.append(row)
        if export.id == export_id:
            selected = row, export
    if export_id is not None and not selected:
        raise HTTPException(404, "旧設定の記録が見つかりません。")
    base = f"/billing/debits/{cycle_id}/trial"
    context = dict(current_user=user, private_billing=True, cycle=cycle, base=base, rows=rows,
                   csrf_token=getattr(request.state, "csrf_token", ""),
                   selected=selected[0] if selected else None, reason="", checked=False)
    status = 200
    if selected:
        row, export = selected
        if not row["issue"]:
            try:
                context["version"] = inspect_trial(session, cycle, export, history).version
            except TrialError as exc:
                row["issue"] = str(exc)
        if form is not None:
            if row["issue"]:
                status = 409
            else:
                try:
                    if any(len(form.getlist(k)) > 1 for k in ("reason", "confirmed", "version", "token")):
                        raise TrialError(CHANGED)
                    reason = form.get("reason", "")
                    checked = form.get("confirmed") == "1"
                    if not isinstance(reason, str) or form.get("version") != context["version"]:
                        raise TrialError(CHANGED)
                    context.update(reason=reason, checked=checked)
                    values = ["void-trial-v1", cycle_id, export_id, reason, checked]
                    if action != "modify":
                        check_confirmation(reason, checked)
                    if action == "review":
                        context.update(token=_sign_review(request, user, context["version"], values, int(time())))
                    elif action == "save":
                        if not _valid_review(request, user, context["version"], values, form.get("token")):
                            raise TrialError(CHANGED)
                        void_trial(session, cycle_id, export_id, user=user, reason=reason,
                                   confirmed=checked, version=context["version"])
                        return RedirectResponse(f"{base}/{export_id}", status_code=303, headers=BANK_PAGE_HEADERS)
                except TrialError as exc:
                    context["error"] = str(exc)
                    status = 400
    return templates.TemplateResponse(
        request, "billing/trial.html", context, status_code=status, headers=BANK_PAGE_HEADERS,
    )


@router.get("")
@router.get("/{export_id}")
def trial(request: Request, cycle_id: int, export_id: int | None = None,
          session: Session = Depends(get_session), current_user=Depends(get_current_staff_user)):
    return _screen(request, session, current_user, cycle_id, export_id)


@router.post("/{export_id}/{action}")
def update_trial(request: Request, cycle_id: int, export_id: int, action: str, form=Depends(_form),
                 session: Session = Depends(get_session), current_user=Depends(get_current_staff_user)):
    if action not in {"review", "modify", "save"}:
        raise HTTPException(404)
    return _screen(request, session, current_user, cycle_id, export_id, form=form, action=action)
