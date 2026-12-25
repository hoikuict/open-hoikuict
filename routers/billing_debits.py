"""Month and per-contract screens. No bank transmission is performed here."""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlmodel import Session, select

from auth import get_current_staff_user, require_admin, require_can_edit
from billing_trial import is_legacy_trial, is_voided_trial
from database import get_session
from models import (
    BillingCycle,
    BillingCycleStatus,
    BillingSettingChangeLog,
    Child,
    Family,
    ZenginExport,
    ZenginExportLine,
    ZenginExportStatus,
)
from routers.billing_bank import BANK_PAGE_HEADERS
from staff_permissions import can_manage_billing_accounts
from template_utils import create_templates
from zengin_service import (
    DEFAULT_RESULT_CODE_MAP,
    ZenginError,
    calculate_content_hash,
    cancel_zengin_export_for_edit,
    confirm_debit_amounts,
    create_zengin_export,
    import_result_file,
    load_debit_plan,
    mark_zengin_export_submitted,
    parse_result_file,
    supersede_zengin_export,
)

router = APIRouter(prefix="/debits")
templates = create_templates()


def _redirect(cycle_id, contract_id=None, **messages):
    if contract_id:
        messages["contract_id"] = contract_id
    return RedirectResponse(
        f"/billing/debits/{cycle_id}?" + urlencode(messages), status_code=303, headers=BANK_PAGE_HEADERS
    )


@router.get("")
def latest_debits(
    year_month: str = "",
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    query = select(BillingCycle).order_by(BillingCycle.year_month.desc())
    if year_month:
        query = query.where(BillingCycle.year_month == year_month)
    cycle = session.exec(query).first()
    if not cycle:
        return RedirectResponse(
            "/billing/?" + urlencode({"message": "先に対象の請求月を作成してください。"}), 303
        )
    return _redirect(cycle.id)


def _row(family, child_id, claim, bank, *, can_manage, issue="", result=None):
    return {
        "id": claim.family_id,
        "child_id": child_id,
        "amount": claim.total_amount,
        "name": family.family_name if family and family.family_name else f"家族 #{claim.family_id}",
        "bank": (bank.get("bank_name_kana") or bank.get("bank_code") or "未登録") if can_manage else "",
        "number": (bank.get("account_number") or "")[-4:] if can_manage else "",
        "new_code": bank.get("new_code"),
        "issue": issue,
        "result": DEFAULT_RESULT_CODE_MAP.get(result),
    }


@router.get("/{cycle_id}")
def monthly_debits(
    cycle_id: int,
    request: Request,
    contract_id: int | None = None,
    history: bool = False,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    cycle = session.get(BillingCycle, cycle_id)
    if not cycle:
        raise HTTPException(404, "請求月が見つかりません。")
    plan = load_debit_plan(session, cycle)
    manage = can_manage_billing_accounts(session, current_user)
    visible_claims = [*plan.claims, *plan.payment_conflicts]
    family_ids = [c.family_id for c in visible_claims]
    families = {f.id: f for f in session.exec(select(Family).where(Family.id.in_(family_ids)))}
    children = {}
    if manage:
        for child in session.exec(
            select(Child).where(Child.family_id.in_(family_ids)).order_by(Child.id)
        ):
            children.setdefault(child.family_id, child.id)
    exports = list(
        session.exec(
            select(ZenginExport)
            .where(ZenginExport.billing_cycle_id == cycle.id)
            .order_by(ZenginExport.id.desc())
        )
    )
    lines = {
        line.billing_claim_id: line
        for line in session.exec(
            select(ZenginExportLine).where(
                ZenginExportLine.zengin_export_id.in_(
                    [g.export.id for g in plan.groups.values() if g.export]
                )
            )
        )
    }
    rows = {}
    for claim in visible_claims:
        profile = plan.profiles.get(claim.family_id)
        line = lines.get(claim.id)
        bank = (line.bank_snapshot if line else profile.model_dump() if profile else {}) or {}
        rows[claim.id] = _row(
            families.get(claim.family_id),
            children.get(claim.family_id),
            claim,
            bank,
            can_manage=manage,
            issue=plan.rejected.get(claim.id, ""),
            result=claim.result_code,
        )
    groups = sorted(plan.groups.values(), key=lambda g: (str(g.deadline), g.setting.id))
    selected = plan.groups.get(contract_id)
    if contract_id is not None and not selected:
        return _redirect(cycle.id, error="振替の対象が変わりました。最新の割当を確認してください。")
    done = sum(bool(g.export and g.export.status == ZenginExportStatus.result_imported) for g in groups)
    editable = cycle.status in {BillingCycleStatus.confirmed, BillingCycleStatus.exported}
    contract_log = []
    if history and current_user.is_admin:
        contract_log = session.exec(
            select(BillingSettingChangeLog).order_by(BillingSettingChangeLog.id.desc()).limit(30)
        ).all()
    return templates.TemplateResponse(
        request,
        "billing/debits.html",
        {
            "request": request,
            "current_user": current_user,
            "private_billing": True,
            "manage": manage,
            "cycle": cycle,
            "plan": plan,
            "rows": rows,
            "groups": groups,
            "selected": selected,
            "total": sum(c.total_amount for c in plan.claims),
            "editable": editable,
            "pending_total": sum(c.total_amount for c in plan.unassigned),
            "done": done,
            "failed": sum(c.result_code not in (None, "0") for c in plan.claims),
            "history": history,
            "exports": exports,
            "voided_trials": {e.id for e in exports if is_voided_trial(e)},
            "legacy_trials": {e.id for e in exports if is_legacy_trial(e)},
            "contract_log": contract_log,
            "message": request.query_params.get("message", ""),
            "error": request.query_params.get("error", ""),
        },
        headers=BANK_PAGE_HEADERS,
    )


@router.post("/{cycle_id}/contracts/{contract_id}")
def process_contract(
    cycle_id: int,
    contract_id: int,
    action: str = Form(...),
    preview: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    if not preview:
        return _redirect(cycle_id, error="明細をもう一度確認してください。")
    try:
        if action == "create":
            export = create_zengin_export(
                session,
                cycle_id,
                contract_id=contract_id,
                created_by=current_user.name,
                expected_preview=preview,
            )
            message = f"履歴 #{export.id} を作成しました。まだ提出されていません。"
        elif action == "review":
            require_admin(current_user)
            confirm_debit_amounts(session, cycle_id, contract_id, preview)
            message = "取消後の金額を確認しました。再作成できます。"
        else:
            raise HTTPException(400, "指定できない操作です。")
    except ZenginError as exc:
        return _redirect(cycle_id, error=str(exc))
    return _redirect(cycle_id, contract_id, message=message)


def _contract_export(session, cycle_id, export_id):
    export = session.get(ZenginExport, export_id)
    if not export or export.billing_cycle_id != cycle_id or export.contract_id is None:
        raise HTTPException(404, "提出履歴が見つかりません。")
    return export


@router.post("/{cycle_id}/exports/{export_id}")
def process_export(
    cycle_id: int,
    export_id: int,
    action: str = Form(...),
    confirmed: bool = Form(False),
    reason: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_admin(current_user)
    contract_id = _contract_export(session, cycle_id, export_id).contract_id
    if not confirmed:
        return _redirect(cycle_id, contract_id, error="提出状況を確認し、確認欄にチェックしてください。")
    try:
        if action == "cancel":
            cancel_zengin_export_for_edit(
                session,
                export_id,
                reason=reason,
                confirmed_unsubmitted=True,
                canceled_by=current_user.name,
            )
            return _redirect(
                cycle_id, message=f"履歴 #{export_id} を取り消しました。金額を確認してください。"
            )
        if action == "submit":
            mark_zengin_export_submitted(session, export_id)
            message = "提出済みと記録しました。受付状況は契約先で確認してください。"
        elif action == "replace":
            replacement = supersede_zengin_export(
                session, export_id, reason=reason, created_by=current_user.name
            )
            message = f"履歴 #{replacement.id} に差し替えました。旧版は破棄してください。"
        else:
            raise HTTPException(400, "指定できない操作です。")
    except ZenginError as exc:
        return _redirect(cycle_id, contract_id, error=str(exc))
    return _redirect(cycle_id, contract_id, message=message)


@router.post("/{cycle_id}/exports/{export_id}/results")
async def result_upload(
    cycle_id: int,
    export_id: int,
    file: UploadFile = File(...),
    preview: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    # A result may arrive after a pre-contract submission has been migrated.
    export = session.get(ZenginExport, export_id)
    if not export or export.billing_cycle_id != cycle_id:
        raise HTTPException(404, "提出履歴が見つかりません。")
    destination = {"contract_id": export.contract_id} if export.contract_id else {"history": 1}
    content = await file.read((export.total_count + 3) * 122 + 1)
    digest = calculate_content_hash(content)
    try:
        if preview and preview != digest:
            raise ZenginError("確認後にファイルが変わりました。もう一度照合してください。")
        parsed = (import_result_file if preview else parse_result_file)(session, content, export_id)
        if parsed.errors:
            raise ZenginError("／".join(dict.fromkeys(parsed.errors[:3])))
    except ZenginError as exc:
        if preview:
            return _redirect(cycle_id, **destination, error=str(exc))
        return JSONResponse({"error": str(exc)}, status_code=422, headers=BANK_PAGE_HEADERS)
    failed = [row for row in parsed.records if row.status_key == "failed"]
    if not preview:
        return JSONResponse(
            {
                "preview": digest,
                "count": len(parsed.records),
                "failed": len(failed),
                "failed_amount": sum(r.amount for r in failed),
                "amount": export.total_amount,
            },
            headers=BANK_PAGE_HEADERS,
        )
    return _redirect(
        cycle_id,
        **destination,
        message=f"結果を取り込みました。振替済み {len(parsed.records) - len(failed)}件、振替不能 {len(failed)}件。",
    )
