from __future__ import annotations

import calendar
import json
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from auth import get_current_staff_user, require_admin, require_can_edit
from billing_calculation_service import BillingCalculationError, recalculate_claim_total, validate_charge_amount
from billing_bank_service import (
    bank_values, family_test_issue, get_billing_setting, has_contracts, kana_issue, list_billing_settings, setting_issue, valid_month,
)
from billing_family_contracts import assignment_summary, contracts_by_id, family_form
from routers.billing_family import router as billing_family_router
from database import get_session
from routers.billing_bank import BANK_PAGE_HEADERS, router as billing_bank_router
from routers.billing_debits import router as debit_router
from routers.billing_retry import router as billing_retry_router
from routers.billing_trial import router as billing_trial_router
from billing_trial import is_legacy_trial, is_voided_trial
from models import (
    BillingChargeLine,
    BillingChargeSourceType,
    BillingClaim,
    BillingClaimStatus,
    BillingCycle,
    BillingCycleStatus,
    BillingPaymentMethod,
    Child,
    ChildStatus,
    DirectDebitStatus,
    Family,
    FamilyBillingProfile,
    FamilyBillingProfileChangeLog,
    FeeItem,
    ZenginExport,
    ZenginExportStatus,
)
from staff_permissions import can_manage_billing_accounts, require_billing_account_manager
from time_utils import utc_now
from zengin_service import (
    ZenginError,
    build_demo_result_file,
    dashboard_checks,
    cancel_zengin_export_for_edit,
    create_customer_number,
    create_zengin_export,
    demo_result_enabled,
    import_result_file,
    lock_billing_cycle,
    mark_zengin_export_submitted,
    reopenable_export,
    supersede_zengin_export,
)

from template_utils import create_templates

router = APIRouter(prefix="/billing", tags=["billing"])
router.include_router(billing_bank_router)
router.include_router(debit_router)
router.include_router(billing_family_router)
router.include_router(billing_retry_router)
router.include_router(billing_trial_router)
templates = create_templates()

TABLE_CHARGE_COLUMNS = [
    {
        "code": "monthly_meal",
        "label": "給食費",
        "description": "給食費（月額）",
        "category": "monthly",
        "category_label": "毎月請求",
        "source_type": BillingChargeSourceType.manual,
        "display_order": 110,
    },
    {
        "code": "monthly_childcare",
        "label": "延長保育料",
        "description": "延長保育料（月額）",
        "category": "monthly",
        "category_label": "毎月請求",
        "source_type": BillingChargeSourceType.manual,
        "display_order": 120,
    },
    {
        "code": "temp_photo",
        "label": "写真代",
        "description": "写真代",
        "category": "temporary",
        "category_label": "単発請求",
        "source_type": BillingChargeSourceType.manual,
        "display_order": 210,
    },
    {
        "code": "temp_material",
        "label": "教材費",
        "description": "教材費",
        "category": "temporary",
        "category_label": "単発請求",
        "source_type": BillingChargeSourceType.manual,
        "display_order": 220,
    },
    {
        "code": "temp_event",
        "label": "行事費",
        "description": "行事費",
        "category": "temporary",
        "category_label": "単発請求",
        "source_type": BillingChargeSourceType.manual,
        "display_order": 230,
    },
    {
        "code": "adjustment",
        "label": "調整額",
        "description": "調整額",
        "category": "adjustment",
        "category_label": "調整",
        "source_type": BillingChargeSourceType.adjustment,
        "display_order": 310,
    },
]

TABLE_CHARGE_GROUPS = [
    {
        "key": "monthly",
        "label": "毎月請求",
        "columns": [column for column in TABLE_CHARGE_COLUMNS if column["category"] == "monthly"],
    },
    {
        "key": "temporary",
        "label": "単発請求",
        "columns": [column for column in TABLE_CHARGE_COLUMNS if column["category"] == "temporary"],
    },
    {
        "key": "adjustment",
        "label": "調整",
        "columns": [column for column in TABLE_CHARGE_COLUMNS if column["category"] == "adjustment"],
    },
]

BILLING_CYCLE_STATUS_LABELS = {
    BillingCycleStatus.draft: "下書き",
    BillingCycleStatus.generated: "請求生成済み",
    BillingCycleStatus.confirmed: "確定済み",
    BillingCycleStatus.exported: "出力済み",
    BillingCycleStatus.result_imported: "結果取込済み",
    BillingCycleStatus.closed: "締め済み",
}

BILLING_CLAIM_STATUS_LABELS = {
    BillingClaimStatus.draft: "下書き",
    BillingClaimStatus.confirmed: "確定済み",
    BillingClaimStatus.exported: "出力済み",
    BillingClaimStatus.paid: "入金済み",
    BillingClaimStatus.failed: "振替失敗",
    BillingClaimStatus.exempted: "請求対象外",
    BillingClaimStatus.canceled: "取消済み",
}

BILLING_PAYMENT_METHOD_LABELS = {
    BillingPaymentMethod.direct_debit: "口座振替",
    BillingPaymentMethod.cash: "現金",
    BillingPaymentMethod.bank_transfer: "銀行振込",
    BillingPaymentMethod.exempt: "免除",
}

DIRECT_DEBIT_STATUS_LABELS = {
    DirectDebitStatus.not_set: "未設定",
    DirectDebitStatus.paper_received: "依頼書回収済",
    DirectDebitStatus.active: "利用中",
    DirectDebitStatus.suspended: "停止中",
}

ZENGIN_EXPORT_STATUS_LABELS = {
    ZenginExportStatus.created: "作成済み",
    ZenginExportStatus.submitted: "銀行提出済み",
    ZenginExportStatus.result_imported: "結果取込済み",
    ZenginExportStatus.superseded: "差し替え済み",
    ZenginExportStatus.canceled: "取消済み",
}


def _dashboard_redirect(**params: str) -> RedirectResponse:
    query = urlencode({key: value for key, value in params.items() if value})
    suffix = f"?{query}" if query else ""
    return RedirectResponse(url=f"/billing/{suffix}", status_code=303)


def _cycle_redirect(cycle_id: int, *, message: str = "", error: str = "") -> RedirectResponse:
    query = urlencode({key: value for key, value in {"message": message, "error": error}.items() if value})
    suffix = f"?{query}" if query else ""
    return RedirectResponse(url=f"/billing/cycles/{cycle_id}/child-charges{suffix}", status_code=303)


def _child_charge_redirect(cycle_id: int, child_id: int, *, message: str = "", error: str = "",
                           return_month: str = "") -> RedirectResponse:
    params = {"message": message, "error": error}
    if valid_month(return_month):
        params["return_month"] = return_month
    query = urlencode({key: value for key, value in params.items() if value})
    suffix = f"?{query}" if query else ""
    return RedirectResponse(url=f"/billing/cycles/{cycle_id}/child-charges/{child_id}{suffix}", status_code=303)


def _ensure_manual_fee_item(session: Session, *, code: str = "manual_child", name: str = "園児別手動費用") -> FeeItem:
    item = session.exec(select(FeeItem).where(FeeItem.code == code)).first()
    if item is None:
        item = FeeItem(
            code=code,
            name=name,
            category="other",
            charge_unit="child",
            taxable_type="non_taxable",
            display_order=900,
        )
        session.add(item)
        session.flush()
    return item


def _ensure_table_fee_item(session: Session, column: dict) -> FeeItem:
    item = session.exec(select(FeeItem).where(FeeItem.code == column["code"])).first()
    if item is None:
        item = FeeItem(
            code=column["code"],
            name=column["description"],
            category=column["category"],
            charge_unit="child",
            taxable_type="non_taxable",
            display_order=column["display_order"],
        )
        session.add(item)
        session.flush()
    return item


def _next_available_year_month(session: Session) -> str:
    existing = {cycle.year_month for cycle in session.exec(select(BillingCycle)).all()}
    year = 2026
    month = 5
    while True:
        value = f"{year:04d}-{month:02d}"
        if value not in existing:
            return value
        month += 1
        if month > 12:
            year += 1
            month = 1


def _month_bounds(year_month: str) -> tuple[date, date, date]:
    year, month = [int(part) for part in year_month.split("-")]
    last_day = calendar.monthrange(year, month)[1]
    withdrawal_month = month + 1
    withdrawal_year = year
    if withdrawal_month > 12:
        withdrawal_year += 1
        withdrawal_month = 1
    withdrawal_day = min(27, calendar.monthrange(withdrawal_year, withdrawal_month)[1])
    return (
        date(year, month, 1),
        date(year, month, last_day),
        date(withdrawal_year, withdrawal_month, withdrawal_day),
    )


def _create_blank_input_cycle(session: Session, *, created_by: str) -> BillingCycle:
    year_month = _next_available_year_month(session)
    period_start, period_end, withdrawal_date = _month_bounds(year_month)
    cycle = BillingCycle(
        year_month=year_month,
        period_start=period_start,
        period_end=period_end,
        withdrawal_date=withdrawal_date,
        status=BillingCycleStatus.confirmed,
        confirmed_at=utc_now(),
        confirmed_by=created_by,
    )
    session.add(cycle)
    session.flush()
    return cycle


def _ensure_claim_for_child(session: Session, *, cycle: BillingCycle, child: Child) -> BillingClaim:
    if child.family_id is None:
        raise HTTPException(status_code=400, detail="園児に家族が紐づいていません")
    claim = session.exec(
        select(BillingClaim)
        .where(BillingClaim.billing_cycle_id == cycle.id)
        .where(BillingClaim.family_id == child.family_id)
    ).first()
    if claim is None:
        profile = session.exec(
            select(FamilyBillingProfile).where(FamilyBillingProfile.family_id == child.family_id)
        ).first()
        payment_method = profile.payment_method if profile else BillingPaymentMethod.direct_debit
        claim = BillingClaim(
            billing_cycle_id=cycle.id,
            family_id=child.family_id,
            payment_method=payment_method,
            total_amount=0,
            status=BillingClaimStatus.confirmed if cycle.status == BillingCycleStatus.confirmed else BillingClaimStatus.draft,
        )
        session.add(claim)
        session.flush()
    return claim


def _add_child_charge(
    session: Session,
    *,
    cycle: BillingCycle,
    child: Child,
    description: str,
    amount: int,
    quantity: int,
    unit_label: str,
    source_date: date | None,
) -> BillingClaim:
    cycle = lock_billing_cycle(session, cycle.id)
    if cycle.status not in {BillingCycleStatus.draft, BillingCycleStatus.generated, BillingCycleStatus.confirmed}:
        raise BillingCalculationError("Zengin出力後の請求月には明細を追加できません")
    if not description.strip():
        raise BillingCalculationError("内容を入力してください")
    validate_charge_amount(BillingChargeSourceType.manual, amount, allow_zero_note=True)

    fee_item = _ensure_manual_fee_item(session)
    claim = _ensure_claim_for_child(session, cycle=cycle, child=child)
    if claim.status in {BillingClaimStatus.exported, BillingClaimStatus.paid}:
        raise BillingCalculationError("出力済みまたは入金済みの請求には明細を追加できません")

    line = BillingChargeLine(
        billing_claim_id=claim.id,
        fee_item_id=fee_item.id,
        child_id=child.id,
        source_type=BillingChargeSourceType.manual,
        source_date=source_date,
        description=description.strip(),
        quantity=quantity,
        unit_label=unit_label.strip() or "式",
        unit_price=amount,
        amount=amount,
        is_locked=False,
    )
    session.add(line)
    session.flush()
    lines = session.exec(select(BillingChargeLine).where(BillingChargeLine.billing_claim_id == claim.id)).all()
    recalculate_claim_total(claim, lines)
    if cycle.status == BillingCycleStatus.confirmed:
        claim.status = BillingClaimStatus.confirmed
    elif claim.status != BillingClaimStatus.confirmed:
        claim.status = BillingClaimStatus.draft
    claim.updated_at = utc_now()
    session.add(claim)
    return claim


def _parse_optional_date(raw: str | None) -> date | None:
    if not raw:
        return None
    return date.fromisoformat(raw)


def _validate_account_digits(value: str, length: int, label: str) -> str:
    cleaned = value.strip()
    if not cleaned.isascii() or not cleaned.isdigit() or len(cleaned) != length:
        raise BillingCalculationError(f"{label}は{length}桁の半角数字で入力してください")
    return cleaned


def _validate_account_number(value: str) -> str:
    cleaned = value.strip()
    if not cleaned.isascii() or not cleaned.isdigit() or not (1 <= len(cleaned) <= 7):
        raise BillingCalculationError("口座番号は1〜7桁の半角数字で入力してください")
    return cleaned


def _update_profile_new_code(profile: FamilyBillingProfile, *, previous: dict[str, str | None]) -> None:
    watched_fields = ["bank_code", "branch_code", "account_type", "account_number"]
    if any(previous.get(field) != getattr(profile, field) for field in watched_fields):
        profile.new_code = "2" if profile.direct_debit_status == DirectDebitStatus.active else profile.new_code
        return
    if previous.get("account_holder_kana") != profile.account_holder_kana:
        profile.new_code = "2" if profile.direct_debit_status == DirectDebitStatus.active else profile.new_code


def _parse_table_amount(raw_value: str, *, child: Child, column: dict) -> int:
    cleaned = raw_value.strip().replace(",", "")
    if cleaned == "":
        return 0
    try:
        amount = int(cleaned)
    except ValueError as exc:
        raise BillingCalculationError(f"{child.full_name} の {column['label']} は整数で入力してください") from exc
    if amount < 0 and column["category"] != "adjustment":
        raise BillingCalculationError(f"{child.full_name} の {column['label']} は0円以上で入力してください")
    if abs(amount) > 2_147_483_647:
        raise BillingCalculationError(f"{child.full_name} の {column['label']} の金額が大きすぎます")
    validate_charge_amount(column["source_type"], amount, allow_zero_note=True)
    return amount


def _upsert_table_charge(
    session: Session,
    *,
    cycle: BillingCycle,
    child: Child,
    column: dict,
    amount: int,
) -> BillingClaim | None:
    if child.family_id is None:
        raise BillingCalculationError(f"{child.full_name} に家族が紐づいていません")

    fee_item = session.exec(select(FeeItem).where(FeeItem.code == column["code"])).first()
    claim = session.exec(
        select(BillingClaim)
        .where(BillingClaim.billing_cycle_id == cycle.id)
        .where(BillingClaim.family_id == child.family_id)
    ).first()

    if amount == 0 and (fee_item is None or claim is None):
        return None

    if claim is None:
        claim = _ensure_claim_for_child(session, cycle=cycle, child=child)
    if claim.status in {BillingClaimStatus.exported, BillingClaimStatus.paid}:
        raise BillingCalculationError(f"{child.full_name} の請求は出力済みまたは入金済みです")

    if fee_item is None:
        fee_item = _ensure_table_fee_item(session, column)

    existing_lines = session.exec(
        select(BillingChargeLine)
        .where(BillingChargeLine.billing_claim_id == claim.id)
        .where(BillingChargeLine.child_id == child.id)
        .where(BillingChargeLine.fee_item_id == fee_item.id)
        .order_by(BillingChargeLine.id)
    ).all()
    if any(line.is_locked for line in existing_lines):
        raise BillingCalculationError(f"{child.full_name} の {column['label']} はロック済みです")

    if amount == 0:
        for line in existing_lines:
            session.delete(line)
        session.flush()
        return claim

    line = existing_lines[0] if existing_lines else None
    if line is None:
        line = BillingChargeLine(
            billing_claim_id=claim.id,
            fee_item_id=fee_item.id,
            child_id=child.id,
            source_type=column["source_type"],
            description=column["description"],
        )
    line.source_type = column["source_type"]
    line.source_date = cycle.period_start
    line.description = column["description"]
    line.quantity = 1
    line.unit_label = "式"
    line.unit_price = amount
    line.amount = amount
    line.is_locked = False
    line.updated_at = utc_now()
    session.add(line)

    for extra_line in existing_lines[1:]:
        session.delete(extra_line)
    session.flush()
    return claim


def _recalculate_touched_claims(session: Session, *, cycle: BillingCycle, claims: list[BillingClaim]) -> None:
    seen_ids: set[int] = set()
    for claim in claims:
        if claim.id is None or claim.id in seen_ids:
            continue
        seen_ids.add(claim.id)
        lines = session.exec(select(BillingChargeLine).where(BillingChargeLine.billing_claim_id == claim.id)).all()
        recalculate_claim_total(claim, lines)
        if cycle.status == BillingCycleStatus.confirmed:
            claim.status = BillingClaimStatus.confirmed
        elif claim.status != BillingClaimStatus.confirmed:
            claim.status = BillingClaimStatus.draft
        claim.updated_at = utc_now()
        session.add(claim)


@router.get("/")
def billing_dashboard(
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    cycles = session.exec(select(BillingCycle).order_by(BillingCycle.year_month.desc())).all()
    claims = session.exec(select(BillingClaim)).all()
    exports = session.exec(select(ZenginExport).order_by(ZenginExport.created_at.desc())).all()

    claims_by_cycle: dict[int, list[BillingClaim]] = {}
    for claim in claims:
        claims_by_cycle.setdefault(claim.billing_cycle_id, []).append(claim)

    exports_by_cycle: dict[int, list[ZenginExport]] = {}
    for export in exports:
        exports_by_cycle.setdefault(export.billing_cycle_id, []).append(export)

    settings = list_billing_settings(session)
    contract_count = sum(s.contract_config is not None for s in settings)
    setting = settings[0] if len(settings) == 1 and not contract_count else None
    issue = setting_issue(setting)
    current_bank = bank_values(setting)
    cycles_by_id = {cycle.id: cycle for cycle in cycles}
    legacy = [export for export in exports if export.contract_id is None]
    cycle_checks, export_checks = dashboard_checks(session, setting, claims_by_cycle, cycles_by_id, legacy)
    cycle_rows = []
    for cycle in cycles:
        cycle_claims = claims_by_cycle.get(cycle.id, [])
        cycle_exports = exports_by_cycle.get(cycle.id, [])
        targets = [claim for claim in cycle_claims
                   if claim.status == BillingClaimStatus.confirmed
                   and claim.payment_method == BillingPaymentMethod.direct_debit and claim.total_amount > 0]
        can_create = current_user.can_edit and not contract_count and cycle.status == BillingCycleStatus.confirmed
        reason, token = cycle_checks[cycle.id] if can_create else ("", "")
        historical = any(e.contract_id is None and e.status in {
            ZenginExportStatus.submitted, ZenginExportStatus.result_imported,
        } for e in cycle_exports)
        status_label = BILLING_CYCLE_STATUS_LABELS.get(cycle.status, cycle.status.value)
        if contract_count and not historical and cycle.status == BillingCycleStatus.exported:
            status_label = "一部未作成" if targets else "結果待ち・未提出分を確認"
        cycle_rows.append({
            "cycle": cycle, "claim_count": len(cycle_claims),
            "total_amount": sum(claim.total_amount for claim in cycle_claims),
            "status_label": status_label, "historical": historical,
            "has_failures": any(c.status == BillingClaimStatus.failed for c in cycle_claims),
            "has_trial": any(
                is_legacy_trial(e) and (e.status == ZenginExportStatus.submitted or is_voided_trial(e))
                for e in cycle_exports
            ),
            "reopen_export": reopenable_export(cycle, cycle_exports),
            "output_count": len(targets), "output_amount": sum(claim.total_amount for claim in targets),
            "block_reason": reason, "preview_token": token,
        })

    export_rows = []
    reopen_ids = {row["reopen_export"].id for row in cycle_rows if row["reopen_export"]}
    for export in exports:
        cycle = cycles_by_id.get(export.billing_cycle_id)
        reason, token = export_checks.get(export.id, ("月次振替で確認してください。", ""))
        export_rows.append({
            "trial_pending": is_legacy_trial(export) and export.status == ZenginExportStatus.submitted,
            "export": export, "status_label": "試運転・無効" if is_voided_trial(export)
            else ZENGIN_EXPORT_STATUS_LABELS.get(export.status, export.status.value),
            "can_reopen": export.id in reopen_ids, "year_month": cycle.year_month if cycle else "請求月不明",
            "block_reason": reason, "preview_token": token if current_user.is_admin else "",
            "setting_changed": current_user.is_admin and not reason and any(
                export.settings_snapshot[key] != value for key, value in current_bank.items()
                if key not in {"facility_name", "customer_number_facility_code"}
            ),
        })

    return templates.TemplateResponse(
        request,
        "billing/index.html",
        {
            "request": request, "current_user": current_user, "private_billing": True,
            "cycle_rows": cycle_rows, "export_rows": export_rows,
            "setting": setting if current_user.is_admin else None,
            "setting_issue": issue,
            "contract_count": contract_count,
            "demo_result_enabled": demo_result_enabled(),
            "can_manage_billing_accounts": can_manage_billing_accounts(session, current_user),
            "message": request.query_params.get("message", ""),
            "error": request.query_params.get("error", ""),
        },
        headers=BANK_PAGE_HEADERS,
    )


@router.get("/accounts")
def billing_account_list(
    request: Request,
    cycle_id: int | None = None,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_billing_account_manager(session, current_user)
    children = session.exec(
        select(Child)
        .where(Child.status == ChildStatus.enrolled, Child.family_id.is_not(None))
        .order_by(Child.last_name_kana, Child.first_name_kana, Child.id)
    ).all()
    family_ids = sorted({child.family_id for child in children if child.family_id is not None})
    families = (
        session.exec(select(Family).where(Family.id.in_(family_ids))).all()
        if family_ids
        else []
    )
    profiles = (
        session.exec(
            select(FamilyBillingProfile).where(FamilyBillingProfile.family_id.in_(family_ids))
        ).all()
        if family_ids
        else []
    )
    families_by_id = {family.id: family for family in families if family.id is not None}
    profiles_by_family = {profile.family_id: profile for profile in profiles}
    children_by_family: dict[int, list[Child]] = {}
    for child in children:
        if child.family_id is not None:
            children_by_family.setdefault(child.family_id, []).append(child)

    settings = list_billing_settings(session)
    contract_mode = has_contracts(settings)
    contracts = contracts_by_id(settings)
    cycles = session.exec(select(BillingCycle).order_by(BillingCycle.year_month.desc())).all()
    latest_cycle = cycles[0] if cycles else None
    if cycle_id is not None:
        latest_cycle = next((cycle for cycle in cycles if cycle.id == cycle_id), None)
        if not latest_cycle:
            raise HTTPException(404, "請求月が見つかりません")
    claims = {
        c.family_id: c for c in session.exec(select(BillingClaim).where(
            BillingClaim.billing_cycle_id == latest_cycle.id,
        ))
    } if latest_cycle and contract_mode else {}
    account_rows = []
    for family_id, family_children in children_by_family.items():
        profile = profiles_by_family.get(family_id)
        claim = claims.get(family_id)
        title, issue = assignment_summary(profile, latest_cycle, contracts, claim) if (
            contract_mode and latest_cycle) else ("", "")
        has_test_value = bool(profile and family_test_issue(profile))
        is_registered = bool(
            profile
            and not has_test_value and not issue
            and profile.bank_code
            and profile.branch_code
            and profile.account_number
            and profile.account_holder_kana
        )
        account_rows.append(
            {
                "family": families_by_id.get(family_id),
                "children": family_children,
                "representative_child": family_children[0],
                "profile": profile,
                "payment_method_label": (
                    BILLING_PAYMENT_METHOD_LABELS.get(
                        profile.payment_method, profile.payment_method.value
                    )
                    if profile
                    else "未設定"
                ),
                "direct_debit_status_label": (
                    DIRECT_DEBIT_STATUS_LABELS.get(
                        profile.direct_debit_status, profile.direct_debit_status.value
                    )
                    if profile
                    else "未設定"
                ),
                "is_registered": is_registered,
                "has_test_value": has_test_value,
                "contract_title": title,
                "contract_issue": issue,
                "amount": claim.total_amount if claim else 0,
                "issued": bool(claim and claim.zengin_export_id is not None),
            }
        )

    return templates.TemplateResponse(
        request,
        "billing/accounts.html",
        {
            "private_billing": True,
            "request": request,
            "current_user": current_user,
            "account_rows": account_rows,
            "needs_bank_setting": not contract_mode and bool(setting_issue(get_billing_setting(session))),
            "contract_mode": contract_mode,
            "cycles": cycles,
            "latest_cycle": latest_cycle,
            "registered_count": sum(1 for row in account_rows if row["is_registered"]),
            "unregistered_count": sum(1 for row in account_rows if not row["is_registered"]),
        },
        headers=BANK_PAGE_HEADERS,
    )


@router.get("/cycles/{cycle_id}/child-charges")
def child_charge_form(
    cycle_id: int,
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    cycle = session.get(BillingCycle, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    context = _charge_table_context(request, session, current_user, cycle)
    return templates.TemplateResponse(request, "billing/child_charges.html", context, headers=BANK_PAGE_HEADERS)


def _charge_table_context(request, session, current_user, cycle):
    cycle_id = cycle.id
    children = session.exec(
        select(Child)
        .where(Child.status == ChildStatus.enrolled)
        .order_by(Child.last_name_kana, Child.first_name_kana, Child.id)
    ).all()
    claims = session.exec(select(BillingClaim).where(BillingClaim.billing_cycle_id == cycle_id)).all()
    claims_by_family = {claim.family_id: claim for claim in claims}
    claim_ids = [claim.id for claim in claims if claim.id is not None]
    charge_lines = []
    if claim_ids:
        charge_lines = session.exec(
            select(BillingChargeLine)
            .where(BillingChargeLine.billing_claim_id.in_(claim_ids))
            .order_by(BillingChargeLine.created_at.desc(), BillingChargeLine.id.desc())
        ).all()
    table_codes = [column["code"] for column in TABLE_CHARGE_COLUMNS]
    table_fee_items = session.exec(select(FeeItem).where(FeeItem.code.in_(table_codes))).all()
    table_item_codes_by_id = {item.id: item.code for item in table_fee_items if item.id is not None}
    table_amounts: dict[tuple[int, str], int] = {}
    table_locked_codes: dict[int, set[str]] = {}
    for line in charge_lines:
        if line.child_id is None:
            continue
        code = table_item_codes_by_id.get(line.fee_item_id)
        if code is None:
            continue
        key = (line.child_id, code)
        table_amounts[key] = table_amounts.get(key, 0) + line.amount
        if line.is_locked:
            table_locked_codes.setdefault(line.child_id, set()).add(code)

    profiles = session.exec(select(FamilyBillingProfile).order_by(FamilyBillingProfile.family_id)).all()
    profiles_by_family = {profile.family_id: profile for profile in profiles}
    children_by_id = {child.id: child for child in children}
    line_rows = []
    for line in charge_lines:
        child = children_by_id.get(line.child_id)
        claim = next((item for item in claims if item.id == line.billing_claim_id), None)
        line_rows.append(
            {
                "line": line,
                "child": child,
                "claim": claim,
                "claim_status_label": (
                    BILLING_CLAIM_STATUS_LABELS.get(claim.status, claim.status.value)
                    if claim
                    else "-"
                ),
            }
        )

    table_rows = []
    for child in children:
        amounts = {column["code"]: table_amounts.get((child.id, column["code"]), 0) for column in TABLE_CHARGE_COLUMNS}
        claim = claims_by_family.get(child.family_id) if child.family_id is not None else None
        profile = profiles_by_family.get(child.family_id) if child.family_id is not None else None
        table_rows.append(
            {
                "child": child,
                "claim": claim,
                "profile": profile,
                "profile_status_label": (
                    DIRECT_DEBIT_STATUS_LABELS.get(
                        profile.direct_debit_status, profile.direct_debit_status.value
                    )
                    if profile
                    else "未設定"
                ),
                "amounts": amounts,
                "locked_codes": table_locked_codes.get(child.id, set()),
                "row_total": sum(amounts.values()),
            }
        )

    editable = cycle.status in {
        BillingCycleStatus.draft,
        BillingCycleStatus.generated,
        BillingCycleStatus.confirmed,
    }
    month = request.query_params.get("return_month")
    return {
        "private_billing": True,
        "request": request,
        "current_user": current_user,
        "cycle": cycle,
        "cycle_status_label": BILLING_CYCLE_STATUS_LABELS.get(cycle.status, cycle.status.value),
        "children": children,
        "claims_by_family": claims_by_family,
        "charge_columns": TABLE_CHARGE_COLUMNS,
        "charge_column_groups": TABLE_CHARGE_GROUPS,
        "table_rows": table_rows,
        "charge_baseline": _charge_baseline(cycle, table_rows),
        "line_rows": line_rows,
        "editable": editable,
        "reopen_export": reopenable_export(cycle, list(session.exec(select(ZenginExport).where(ZenginExport.billing_cycle_id == cycle_id)).all())),
        "can_manage_billing_accounts": can_manage_billing_accounts(session, current_user),
        "message": request.query_params.get("message", ""),
        "error": request.query_params.get("error", ""),
        "return_month": month if valid_month(month) else "",
    }


def _charge_baseline(cycle, rows) -> str:
    # The baseline is solely for comparison. All permissions, current amounts
    # and the identities of editable rows are reloaded under the cycle lock.
    return json.dumps({
        "cycle": cycle.id, "review": cycle.bank_review_required,
        "rows": {str(row["child"].id): [row["child"].family_id, row["amounts"]] for row in rows},
    }, separators=(",", ":"))


@router.post("/cycles/{cycle_id}/child-charges/table")
async def update_child_charge_table(
    cycle_id: int,
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    form = await request.form()
    cycle = lock_billing_cycle(session, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    if cycle.status not in {BillingCycleStatus.draft, BillingCycleStatus.generated, BillingCycleStatus.confirmed}:
        return _cycle_redirect(cycle_id, error="Zengin出力後の請求月は表入力できません")

    context = _charge_table_context(request, session, current_user, cycle)
    month = form.get("return_month")
    return_month = month if valid_month(month) else ""
    rows = context["table_rows"]
    try:
        baseline = json.loads(str(form.get("charge_baseline", "")))
        if (not isinstance(baseline, dict) or baseline.get("cycle") != cycle_id
                or baseline.get("review") != cycle.bank_review_required
                or not isinstance(baseline.get("rows"), dict)
                or not isinstance(baseline.get("conflicts", []), list)):
            raise ValueError
        original = baseline["rows"]
        # An old form with no baseline cannot distinguish an intentional
        # deletion from a stale blank. Never apply it as a full replacement.
        for row in rows:
            family, amounts = original[str(row["child"].id)]
            if (family != row["child"].family_id or not isinstance(amounts, dict)
                    or any(type(amounts.get(col["code"])) is not int for col in TABLE_CHARGE_COLUMNS)):
                raise ValueError
        if len(original) != len(rows):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        context.update(return_month=return_month, stale_table=True,
                       error="画面が古いか、対象園児・請求状態が変わりました。保存していません。入力を控えて最新の表を開き直してください。",
                       unsaved=True)
        for row in rows:
            for code in row["amounts"]:
                name = f"amount_{code}_{row['child'].id}"
                if name in form and code not in row["locked_codes"]:
                    row["amounts"][code] = str(form[name])
        return templates.TemplateResponse(request, "billing/child_charges.html", context,
                                          status_code=409 if form else 400, headers=BANK_PAGE_HEADERS)

    changes = []
    errors = {}
    conflicts = {}
    submitted = False
    for row in rows:
        child = row["child"]
        previous = original[str(child.id)][1]
        for column in TABLE_CHARGE_COLUMNS:
            code = column["code"]
            name = f"amount_{code}_{child.id}"
            if name not in form:
                continue
            submitted = True
            current = row["amounts"][code]
            raw = str(form[name])
            try:
                amount = _parse_table_amount(raw, child=child, column=column)
            except BillingCalculationError as exc:
                errors[name] = str(exc)
                amount = None
            confirmation = form.get(f"confirm_{name}")
            resolving = name in baseline.get("conflicts", []) or confirmation is not None
            if amount == current or (amount == previous[code] and not resolving):
                # Untouched or already saved elsewhere. Keep the latest value,
                # including when another editor deleted their amount.
                previous[code] = current
                continue
            if code in row["locked_codes"]:
                errors[name] = f"{child.full_name} の {column['label']} はロック済みです。入力値 {raw or '0'} 円は保存されません。"
                continue
            row["amounts"][code] = raw
            if (resolving or current != previous[code]) and confirmation != str(current):
                conflicts[name] = current
                errors[name] = f"{child.full_name} の {column['label']} は別の画面で変更されました。"
            else:
                # A different field may still fail. Keep the amount explicitly
                # reviewed here as the comparison point for the next attempt.
                previous[code] = current
                if amount is not None:
                    changes.append((child, column, amount, name))

    was_reopened = cycle.bank_review_required
    if was_reopened and not submitted:
        errors[""] = "取消後の請求金額を確認して保存してください。"
    if not errors:
        touched_claims = []
        try:
            for child, column, amount, name in changes:
                claim = _upsert_table_charge(session, cycle=cycle, child=child, column=column, amount=amount)
                if claim is not None:
                    touched_claims.append(claim)
            _recalculate_touched_claims(session, cycle=cycle, claims=touched_claims)
            cycle.bank_review_required = False
            cycle.updated_at = utc_now()
            session.add(cycle)
            session.commit()
        except BillingCalculationError as exc:
            errors[name] = str(exc)
    if errors:
        session.rollback()
        baseline["conflicts"] = list(conflicts)
        context.update(error=next(iter(errors.values())), field_errors=errors, conflicts=conflicts,
                       return_month=return_month, unsaved=True,
                       charge_baseline=json.dumps(baseline, separators=(",", ":")))
        return templates.TemplateResponse(request, "billing/child_charges.html", context,
                                          status_code=409 if conflicts else 400, headers=BANK_PAGE_HEADERS)

    if return_month:
        return RedirectResponse(
            url=(
                "/extended-care-fees/billing-transfer?"
                + urlencode(
                    {
                        "month": return_month,
                        "message": "請求入力を修正しました。転送内容を再確認してください。",
                    }
                )
            ),
            status_code=303,
        )
    if was_reopened:
        return _dashboard_redirect(message=f"{cycle.year_month} の金額を保存しました。Zengin作成の前に振替先をご確認ください。")
    return _cycle_redirect(cycle_id, message="表入力を保存しました")


@router.get("/cycles/{cycle_id}/child-charges/{child_id}")
def child_charge_input(
    cycle_id: int,
    child_id: int,
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    cycle = session.get(BillingCycle, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    child = session.get(Child, child_id)
    if child is None:
        raise HTTPException(status_code=404, detail="園児が見つかりません")

    claim = None
    profile = None
    line_rows = []
    if child.family_id is not None:
        profile = session.exec(
            select(FamilyBillingProfile).where(FamilyBillingProfile.family_id == child.family_id)
        ).first()
        claim = session.exec(
            select(BillingClaim)
            .where(BillingClaim.billing_cycle_id == cycle_id)
            .where(BillingClaim.family_id == child.family_id)
        ).first()
        if claim is not None:
            lines = session.exec(
                select(BillingChargeLine)
                .where(BillingChargeLine.billing_claim_id == claim.id)
                .where(BillingChargeLine.child_id == child.id)
                .order_by(BillingChargeLine.created_at.desc(), BillingChargeLine.id.desc())
            ).all()
            line_rows = [
                {
                    "line": line,
                    "claim": claim,
                    "claim_status_label": BILLING_CLAIM_STATUS_LABELS.get(
                        claim.status, claim.status.value
                    ),
                }
                for line in lines
            ]

    editable = cycle.status in {
        BillingCycleStatus.draft,
        BillingCycleStatus.generated,
        BillingCycleStatus.confirmed,
    }
    can_manage_account = can_manage_billing_accounts(session, current_user)
    settings = list_billing_settings(session) if can_manage_account else []
    contract_mode = has_contracts(settings)
    mandate_form = family_form(cycle, child, profile, claim, settings) if (
        contract_mode and child.family_id is not None) else None
    profile_summary = {
        "payment_method": (
            BILLING_PAYMENT_METHOD_LABELS.get(profile.payment_method, profile.payment_method.value)
            if profile
            else "-"
        ),
        "direct_debit_status": (
            DIRECT_DEBIT_STATUS_LABELS.get(
                profile.direct_debit_status, profile.direct_debit_status.value
            )
            if profile
            else "-"
        ),
        "is_registered": bool(
            profile
            and (
                profile.bank_code
                or profile.branch_code
                or profile.account_number
                or profile.account_holder_kana
            )
        ),
    }
    month = request.query_params.get("return_month")
    return templates.TemplateResponse(
        request,
        "billing/child_charge_input.html",
        {
            "private_billing": True,
            "return_month": month if valid_month(month) else "",
            "request": request,
            "current_user": current_user,
            "cycle": cycle,
            "cycle_status_label": BILLING_CYCLE_STATUS_LABELS.get(cycle.status, cycle.status.value),
            "child": child,
            "profile": profile if can_manage_account else None,
            "needs_bank_setting": can_manage_account and not contract_mode and not profile and bool(setting_issue(get_billing_setting(session))),
            "family_form": mandate_form,
            "contract_mode": contract_mode,
            "has_test_value": can_manage_account and profile and bool(family_test_issue(profile)),
            "profile_summary": profile_summary,
            "can_manage_billing_accounts": can_manage_account,
            "claim": claim,
            "claim_status_label": (
                BILLING_CLAIM_STATUS_LABELS.get(claim.status, claim.status.value)
                if claim
                else "-"
            ),
            "line_rows": line_rows,
            "editable": editable,
            "reopen_export": reopenable_export(cycle, list(session.exec(select(ZenginExport).where(ZenginExport.billing_cycle_id == cycle_id)).all())),
            "message": request.query_params.get("message", ""),
            "error": request.query_params.get("error", ""),
        },
        headers=BANK_PAGE_HEADERS,
    )


@router.post("/cycles/{cycle_id}/child-charges/{child_id}/profile")
def update_child_billing_profile(
    cycle_id: int,
    child_id: int,
    payment_method: str = Form(...),
    direct_debit_status: str = Form(...),
    bank_code: str = Form(""),
    bank_name_kana: str = Form(""),
    branch_code: str = Form(""),
    branch_name_kana: str = Form(""),
    account_type: str = Form(""),
    account_number: str = Form(""),
    account_holder_kana: str = Form(""),
    new_code: str = Form("0"),
    mandate_received_on: str = Form(""),
    note: str = Form(""),
    return_month: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    billing_account_manager = require_billing_account_manager(session, current_user)
    cycle = lock_billing_cycle(session, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    if has_contracts(list_billing_settings(session, lock=True)):
        raise HTTPException(409, "振替契約と口座情報を登録画面で確認してから保存してください。")
    child = session.get(Child, child_id)
    if child is None:
        raise HTTPException(status_code=404, detail="園児が見つかりません")
    if child.family_id is None:
        return _child_charge_redirect(cycle_id, child_id, return_month=return_month, error="園児に家族が紐づいていません")

    try:
        try:
            method = BillingPaymentMethod[payment_method]
        except KeyError:
            method = BillingPaymentMethod(payment_method)
        status = DirectDebitStatus(direct_debit_status)
        if new_code not in {"0", "1", "2"}:
            raise BillingCalculationError("新規コードは0, 1, 2のいずれかで入力してください")
        for label, value, size in (("銀行名", bank_name_kana, 15), ("支店名", branch_name_kana, 15),
                                   ("口座名義", account_holder_kana, 30)):
            if issue := kana_issue(value.strip(), size):
                raise BillingCalculationError(f"{label}カナ　{issue}")

        profile = session.exec(
            select(FamilyBillingProfile).where(FamilyBillingProfile.family_id == child.family_id)
        ).first()
        if profile is None:
            setting = get_billing_setting(session, lock=True)
            if setting_issue(setting):
                raise BillingCalculationError(
                    "顧客番号の採番には園の振替口座設定が必要です。管理者に登録・照合を依頼してください。"
                )
            profile = FamilyBillingProfile(
                family_id=child.family_id,
                customer_number=create_customer_number(setting.customer_number_facility_code, child.family_id),
            )
            previous = {}
        else:
            previous = {
                "bank_code": profile.bank_code,
                "branch_code": profile.branch_code,
                "account_type": profile.account_type,
                "account_number": profile.account_number,
                "account_holder_kana": profile.account_holder_kana,
            }

        audit_before = {
            "payment_method": profile.payment_method.value,
            "direct_debit_status": profile.direct_debit_status.value,
            "bank_code": profile.bank_code,
            "bank_name_kana": profile.bank_name_kana,
            "branch_code": profile.branch_code,
            "branch_name_kana": profile.branch_name_kana,
            "account_type": profile.account_type,
            "account_number": profile.account_number,
            "account_holder_kana": profile.account_holder_kana,
            "new_code": profile.new_code,
            "mandate_received_on": profile.mandate_received_on.isoformat() if profile.mandate_received_on else None,
            "note": profile.note,
        }

        profile.payment_method = method
        profile.direct_debit_status = status
        profile.bank_code = _validate_account_digits(bank_code, 4, "銀行コード") if bank_code.strip() else None
        profile.bank_name_kana = bank_name_kana.strip() or None
        profile.branch_code = _validate_account_digits(branch_code, 3, "支店コード") if branch_code.strip() else None
        profile.branch_name_kana = branch_name_kana.strip() or None
        if account_type.strip() and account_type.strip() not in {"1", "2", "3", "9"}:
            raise BillingCalculationError("預金種目は1, 2, 3, 9のいずれかで入力してください")
        profile.account_type = account_type.strip() or None
        profile.account_number = _validate_account_number(account_number) if account_number.strip() else None
        profile.account_holder_kana = account_holder_kana.strip() or None
        profile.new_code = new_code
        profile.mandate_received_on = _parse_optional_date(mandate_received_on)
        profile.note = note.strip() or None
        if not previous and status == DirectDebitStatus.active and profile.new_code == "0":
            profile.new_code = "1"
        elif previous:
            _update_profile_new_code(profile, previous=previous)
        profile.updated_at = utc_now()
        session.add(profile)
        audit_after = {
            "payment_method": profile.payment_method.value,
            "direct_debit_status": profile.direct_debit_status.value,
            "bank_code": profile.bank_code,
            "bank_name_kana": profile.bank_name_kana,
            "branch_code": profile.branch_code,
            "branch_name_kana": profile.branch_name_kana,
            "account_type": profile.account_type,
            "account_number": profile.account_number,
            "account_holder_kana": profile.account_holder_kana,
            "new_code": profile.new_code,
            "mandate_received_on": profile.mandate_received_on.isoformat() if profile.mandate_received_on else None,
            "note": profile.note,
        }
        changed_fields = [
            field_name
            for field_name, previous_value in audit_before.items()
            if audit_after[field_name] != previous_value
        ]
        if changed_fields:
            session.add(
                FamilyBillingProfileChangeLog(
                    family_id=child.family_id,
                    child_id=child.id,
                    billing_cycle_id=cycle.id,
                    changed_fields=changed_fields,
                    changed_by_user_id=billing_account_manager.id,
                    changed_by_name_snapshot=billing_account_manager.display_name,
                )
            )
        session.commit()
    except (BillingCalculationError, ValueError) as exc:
        return _child_charge_redirect(cycle_id, child_id, return_month=return_month, error=str(exc))

    return _child_charge_redirect(cycle_id, child_id, return_month=return_month, message="口座情報を保存しました")


@router.post("/cycles/{cycle_id}/child-charges/{child_id}")
def add_child_charge_for_child(
    cycle_id: int,
    child_id: int,
    description: str = Form(...),
    amount: int = Form(...),
    quantity: int = Form(default=1),
    unit_label: str = Form(default="式"),
    source_date: date | None = Form(default=None),
    return_month: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    cycle = lock_billing_cycle(session, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    child = session.get(Child, child_id)
    if child is None:
        raise HTTPException(status_code=404, detail="園児が見つかりません")
    try:
        _add_child_charge(
            session,
            cycle=cycle,
            child=child,
            description=description,
            amount=amount,
            quantity=quantity,
            unit_label=unit_label,
            source_date=source_date,
        )
    except BillingCalculationError as exc:
        return _child_charge_redirect(cycle_id, child_id, return_month=return_month, error=str(exc))
    session.commit()
    return _child_charge_redirect(cycle_id, child_id, return_month=return_month, message="請求明細を追加しました")


@router.post("/child-charges/new-editable-cycle")
def create_editable_cycle_for_table(
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    cycle = _create_blank_input_cycle(session, created_by=current_user.name)
    session.commit()
    return _cycle_redirect(cycle.id, message=f"{cycle.year_month} の新規請求月を作成しました")


@router.post("/child-charges/{child_id}/new-editable-cycle")
def create_editable_cycle_for_child(
    child_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    child = session.get(Child, child_id)
    if child is None:
        raise HTTPException(status_code=404, detail="園児が見つかりません")
    cycle = _create_blank_input_cycle(session, created_by=current_user.name)
    session.commit()
    return _child_charge_redirect(
        cycle.id,
        child.id,
        message=f"{cycle.year_month} の新規請求月を作成しました",
    )


@router.post("/cycles/{cycle_id}/child-charges")
def add_child_charge(
    cycle_id: int,
    child_id: int = Form(...),
    description: str = Form(...),
    amount: int = Form(...),
    quantity: int = Form(default=1),
    unit_label: str = Form(default="式"),
    source_date: date | None = Form(default=None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    cycle = session.get(BillingCycle, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")

    child = session.get(Child, child_id)
    if child is None:
        return _cycle_redirect(cycle_id, error="園児が見つかりません")
    try:
        _add_child_charge(
            session,
            cycle=cycle,
            child=child,
            description=description,
            amount=amount,
            quantity=quantity,
            unit_label=unit_label,
            source_date=source_date,
        )
    except BillingCalculationError as exc:
        return _cycle_redirect(cycle_id, error=str(exc))

    session.commit()
    return _cycle_redirect(cycle_id, message="園児別の請求明細を追加しました")


@router.post("/cycles/new-input")
def create_new_billing_cycle_from_dashboard(
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    cycle = _create_blank_input_cycle(session, created_by=current_user.name)
    session.commit()
    return _cycle_redirect(cycle.id, message=f"{cycle.year_month} の新規請求月を作成しました")


@router.post("/dev/seed")
def seed_demo_billing_data(
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    cycle = _create_blank_input_cycle(session, created_by=current_user.name)
    session.commit()
    return _cycle_redirect(cycle.id, message=f"{cycle.year_month} の新規請求月を作成しました")


@router.post("/zengin/{cycle_id}/create-ui")
def create_zengin_export_from_ui(
    cycle_id: int,
    preview_token: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    if not preview_token:
        return _dashboard_redirect(error="作成内容をもう一度確認してください。")
    try:
        export = create_zengin_export(session, cycle_id, created_by=current_user.name, expected_preview=preview_token)
    except ZenginError as exc:
        return _dashboard_redirect(error=str(exc))
    return _dashboard_redirect(message=f"Zengin出力を作成しました: export_id={export.id}")


@router.post("/zengin/exports/{export_id}/mark-submitted-ui")
def mark_zengin_export_submitted_from_ui(
    export_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_admin(current_user)
    try:
        mark_zengin_export_submitted(session, export_id)
    except ZenginError as exc:
        return _dashboard_redirect(error=str(exc))
    return _dashboard_redirect(message=f"銀行提出済みにしました: export_id={export_id}")


@router.post("/zengin/exports/{export_id}/cancel-ui")
def cancel_zengin_export_from_ui(
    export_id: int,
    request: Request,
    reason: str = Form(default=""),
    confirmed_unsubmitted: bool = Form(default=False),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_admin(current_user)
    try:
        export = cancel_zengin_export_for_edit(
            session, export_id, reason=reason, confirmed_unsubmitted=confirmed_unsubmitted,
            canceled_by=current_user.name,
        )
    except ZenginError as exc:
        response = billing_dashboard(request, session, current_user)
        context = dict(response.context, error=str(exc))
        row = next((row for row in context['export_rows'] if row['export'].id == export_id), None)
        if row and row['can_reopen']:
            item = row['export']
            context['reopen_initial'] = dict(id=item.id, month=row['year_month'], count=item.total_count,
                amount=item.total_amount, reason=reason, checked=confirmed_unsubmitted, error=str(exc))
        return templates.TemplateResponse(request, "billing/index.html", context, status_code=409,
                                          headers=BANK_PAGE_HEADERS)
    return _cycle_redirect(export.billing_cycle_id,
        message=f"出力 #{export.id} を取消しました。請求金額を修正・保存し、請求一覧からZenginを再作成してください。")


@router.post("/zengin/exports/{export_id}/supersede-ui")
def supersede_zengin_export_from_ui(
    export_id: int,
    reason: str = Form(...),
    preview_token: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_admin(current_user)
    if not preview_token:
        return _dashboard_redirect(error="差し替え内容をもう一度確認してください。")
    try:
        replacement = supersede_zengin_export(
            session,
            export_id,
            reason=reason,
            created_by=current_user.name,
            expected_preview=preview_token,
        )
    except ZenginError as exc:
        return _dashboard_redirect(error=str(exc))
    return _dashboard_redirect(
        message=f"Zengin出力を差し替えました: export_id={replacement.id}"
    )


@router.post("/zengin/exports/{export_id}/import-paid-demo")
def import_paid_demo_result(
    export_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    if not demo_result_enabled():
        raise HTTPException(status_code=403, detail="この環境では模擬の振替結果を取り込めません。")
    try:
        file_bytes = build_demo_result_file(session, export_id)
        parsed = import_result_file(session, file_bytes, export_id)
    except ZenginError as exc:
        return _dashboard_redirect(error=str(exc))
    if parsed.errors:
        return _dashboard_redirect(error=" / ".join(parsed.errors))
    return _dashboard_redirect(message=f"疑似結果ファイルを取り込みました: {len(parsed.records)}件")


@router.post("/cycles")
def create_cycle(
    year_month: str = Form(...),
    period_start: date = Form(...),
    period_end: date = Form(...),
    withdrawal_date: date = Form(...),
    due_date: date | None = Form(default=None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    require_can_edit(current_user)
    if period_end < period_start:
        raise HTTPException(status_code=400, detail="対象期間が不正です")
    existing = session.exec(select(BillingCycle).where(BillingCycle.year_month == year_month)).first()
    if existing:
        raise HTTPException(status_code=409, detail="同一請求月は既に存在します")
    cycle = BillingCycle(
        year_month=year_month,
        period_start=period_start,
        period_end=period_end,
        withdrawal_date=withdrawal_date,
        due_date=due_date,
    )
    session.add(cycle)
    session.commit()
    session.refresh(cycle)
    return {"id": cycle.id, "year_month": cycle.year_month, "status": cycle.status.value}


@router.post("/cycles/{cycle_id}/confirm")
def confirm_cycle(
    cycle_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    from billing_retry_service import set_confirmation

    require_can_edit(current_user)
    cycle = lock_billing_cycle(session, cycle_id)
    if not cycle:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    if cycle.status != BillingCycleStatus.generated:
        raise HTTPException(status_code=400, detail="generated状態の請求月のみ確定できます")
    try:
        set_confirmation(session, cycle, True, current_user.name)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"id": cycle.id, "status": cycle.status.value}


@router.post("/cycles/{cycle_id}/unconfirm")
def unconfirm_cycle(
    cycle_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    from billing_retry_service import set_confirmation

    require_admin(current_user)
    cycle = lock_billing_cycle(session, cycle_id)
    if not cycle:
        raise HTTPException(status_code=404, detail="請求月が見つかりません")
    if cycle.status != BillingCycleStatus.confirmed:
        raise HTTPException(status_code=400, detail="confirmed状態の請求月のみ確定取消できます")
    try:
        set_confirmation(session, cycle, False, current_user.name)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"id": cycle.id, "status": cycle.status.value}
