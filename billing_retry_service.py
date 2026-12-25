"""Manual, full-amount retry of an unpaid direct debit in the immediately following month."""
from __future__ import annotations

from datetime import date

from sqlmodel import select

from billing_bank_service import digest
from billing_calculation_service import recalculate_claim_total
from models import (
    BillingChargeLine, BillingChargeSourceType, BillingClaim, BillingClaimStatus, BillingCycle,
    BillingCycleStatus, BillingPaymentMethod, BillingRetry, Family, FamilyBillingProfile, FeeItem,
    ZenginExport, ZenginExportLine, ZenginExportStatus,
)
from time_utils import utc_now
from zengin_service import lock_billing_cycle

OPEN = {BillingCycleStatus.draft, BillingCycleStatus.generated}
EDITABLE = {BillingClaimStatus.draft, BillingClaimStatus.confirmed}
METHODS = {
    BillingPaymentMethod.cash: "現金", BillingPaymentMethod.bank_transfer: "銀行振込",
    BillingPaymentMethod.direct_debit: "口座振替", BillingPaymentMethod.exempt: "免除",
}


def month_after(month):
    start = date.fromisoformat(month + "-01")
    return date(start.year + (start.month == 12), start.month % 12 + 1, 1).isoformat()[:7]


def _collect(session, model, column, values):
    return list(session.exec(select(model).where(column.in_(values)).order_by(model.id))) if values else []


def _claims(session, cycle):
    return _collect(session, BillingClaim, BillingClaim.billing_cycle_id, [cycle.id]) if cycle else []


def _month_block(session, cycle, claims):
    if not cycle:
        return "まず請求入力で翌月の請求月を作成してください。"
    if cycle.status not in OPEN | {BillingCycleStatus.confirmed}:
        return "翌月は出力済み、結果取込済み、または締め済みです。"
    if session.exec(select(ZenginExport.id).where(ZenginExport.billing_cycle_id == cycle.id)).first() is not None:
        return "翌月には全銀の出力履歴があります。"
    if cycle.bank_review_required or any(
        c.zengin_export_id is not None or c.exported_at or c.paid_at or c.result_code is not None
        or c.bank_review_required or c.status in {BillingClaimStatus.exported, BillingClaimStatus.paid,
                                                BillingClaimStatus.failed} for c in claims
    ):
        return "翌月の請求に振替処理または結果の記録があります。"
    return ""


def set_confirmation(session, cycle, confirm, actor):
    """Both the existing API and the retry screen call this with the cycle locked."""
    claims = _claims(session, cycle)
    issue = _month_block(session, cycle, claims)
    if issue:
        raise ValueError(issue.replace("翌月", "この月"))
    if confirm and cycle.status not in OPEN:
        raise ValueError("未確定の月だけを確定できます。")
    if not confirm and cycle.status != BillingCycleStatus.confirmed:
        raise ValueError("確定済みの月だけを確定解除できます。")
    if confirm:
        # A retry must still point to one unpaid source and its intact family-level
        # charge, even if the confirmation is sent via the older billing API.
        retries = session.exec(select(BillingRetry).where(
            BillingRetry.target_cycle_id == cycle.id, BillingRetry.canceled_at.is_(None),
        )).all()
        if retries:
            ids = {r.source_claim_id for r in retries}
            sources = _collect(session, BillingClaim, BillingClaim.id, ids)
            months = {c.billing_cycle_id for c in sources}
            state = retry_state(session, months.pop()) if len(months) == 1 else None
            if not state or not state["target"] or state["target"].id != cycle.id or ids != {
                r["source"].id for r in state["rows"]
                if r["added"] and not r["issue"] and not r["source"].paid_at
            }:
                raise ValueError("再請求の元明細と未回収額を確認してください。")
    now = utc_now()
    for claim in claims:
        if claim.status in EDITABLE:
            claim.status = BillingClaimStatus.confirmed if confirm else BillingClaimStatus.draft
            claim.updated_at = now
    cycle.status = BillingCycleStatus.confirmed if confirm else BillingCycleStatus.generated
    cycle.confirmed_at = now if confirm else None
    cycle.confirmed_by = actor if confirm else None
    cycle.updated_at = now


def _source_issue(claim, export, line):
    if claim.paid_at:
        return "回収済みです。"
    if claim.result_code != "1":
        return "資金不足以外の振替不能です。"
    if not (
        claim.status == BillingClaimStatus.failed and claim.total_amount > 0
        and claim.payment_method == BillingPaymentMethod.direct_debit
        and export and export.billing_cycle_id == claim.billing_cycle_id
        and export.status == ZenginExportStatus.result_imported and export.result_imported_at and export.submitted_at
        and not export.canceled_at and not export.superseded_by_export_id
        and line and line.result_code == "1" and line.amount == claim.total_amount
        and line.family_id == claim.family_id
    ):
        return "提出した明細と取込済みの振替結果を確認できません。"
    return ""


def retry_state(session, cycle_id, *, lock=False):
    cycle = lock_billing_cycle(session, cycle_id) if lock else session.get(BillingCycle, cycle_id)
    if not cycle:
        return None
    try:
        month = month_after(cycle.year_month)
    except ValueError:
        return None
    target = session.exec(select(BillingCycle).where(BillingCycle.year_month == month)).first()
    if lock and target:
        target = lock_billing_cycle(session, target.id)
    claims = _claims(session, target)
    targets = {c.family_id: c for c in claims}
    source = [c for c in _claims(session, cycle) if c.status == BillingClaimStatus.failed or c.result_code == "1"]
    source_ids = [c.id for c in source]
    families = {f.id: f.family_name for f in _collect(session, Family, Family.id, [c.family_id for c in source])}
    profiles = {p.family_id: p for p in _collect(session, FamilyBillingProfile, FamilyBillingProfile.family_id, list(families))}
    exports = {e.id: e for e in _collect(session, ZenginExport, ZenginExport.billing_cycle_id, [cycle.id])}
    lines = {(l.billing_claim_id, l.zengin_export_id): l for l in
             _collect(session, ZenginExportLine, ZenginExportLine.billing_claim_id, source_ids)}
    histories = _collect(session, BillingRetry, BillingRetry.source_claim_id, source_ids)
    active = {r.source_claim_id: r for r in histories if r.canceled_at is None}
    transfers = {}
    for line in _collect(session, BillingChargeLine, BillingChargeLine.source_claim_id, source_ids):
        transfers.setdefault(line.source_claim_id, []).append(line)
    details = {}
    for line in _collect(session, BillingChargeLine, BillingChargeLine.billing_claim_id, [c.id for c in claims]):
        details.setdefault(line.billing_claim_id, []).append(line)
    block = _month_block(session, target, claims)
    if cycle.status not in {BillingCycleStatus.result_imported, BillingCycleStatus.exported}:
        block = "元の請求月が締め済みか、振替処理前です。"
    total = sum(c.total_amount for c in claims)
    version = digest([
        "retry-v1", cycle.id, cycle.year_month, cycle.status, month, target.id if target else None,
        target.status if target else None, str(target.updated_at) if target else None,
        [(c.id, c.family_id, c.total_amount, c.status, c.payment_method, str(c.updated_at)) for c in claims],
        [(h.id, str(h.canceled_at)) for h in histories],
    ])
    rows = []
    for c in source:
        profile = profiles.get(c.family_id)
        dest = targets.get(c.family_id)
        method = dest.payment_method if dest else profile.payment_method if profile else c.payment_method
        history = active.get(c.id)
        linked = transfers.get(c.id, [])
        line = linked[0] if len(linked) == 1 else None
        original = lines.get((c.id, c.zengin_export_id))
        before = dest.total_amount if dest else 0
        items = details.get(dest.id, []) if dest else []
        issue = _source_issue(c, exports.get(c.zengin_export_id), original)
        if history and c.paid_at:
            # An external payment after scheduling must not prevent removal of the pending charge.
            issue = ""
        if not issue and not history and (c.carried_over_to_claim_id or linked):
            issue = "別の請求に追加済みです。"
        if history and not (
            dest and c.carried_over_to_claim_id == dest.id and history.target_cycle_id == dest.billing_cycle_id
            and line and line.id == history.item_id and line.billing_claim_id == dest.id
            and line.is_locked and line.source_type == BillingChargeSourceType.carryover
            and line.child_id is None and line.quantity == 1 and line.unit_price == history.amount
            and line.source_reference == f"retry:{c.id}" and history.amount == line.amount == c.total_amount
        ):
            issue = "再請求の履歴と明細が一致しません。"
        if not issue and (before != sum(l.amount for l in items) or dest and dest.status not in EDITABLE):
            issue = "翌月の請求明細と金額・状態を確認してください。"
        if not issue and not history and method == BillingPaymentMethod.exempt:
            issue = "翌月の支払方法が免除です。"
        rows.append(dict(
            source=c, family=families.get(c.family_id) or f"家族 #{c.family_id}", method=METHODS[method],
            added=history, before=before, after=before + (-1 if history else 1) * c.total_amount,
            issue=issue, version=digest([version, c.id, c.family_id, c.zengin_export_id, c.total_amount, method]),
        ))
    return dict(cycle=cycle, month=month, target=target, rows=rows, total=total, count=len(claims),
                histories=histories[::-1], block=block, version=version,
                editable=bool(target and not block and target.status in OPEN))


def apply_retry(session, state, row, reason, actor):
    """Use only the rechecked database amounts. A cancellation removes just this locked line."""
    target, source, history = state["target"], row["source"], row["added"]
    dest = session.exec(select(BillingClaim).where(
        BillingClaim.billing_cycle_id == target.id, BillingClaim.family_id == source.family_id,
    )).first()
    now = utc_now()
    if history:
        line = session.get(BillingChargeLine, history.item_id)
        session.delete(line)
        source.carried_over_to_claim_id = None
        history.item_id = None
        history.canceled_at, history.canceled_by, history.canceled_reason = now, actor, reason
    else:
        if dest is None:
            profile = session.exec(select(FamilyBillingProfile).where(
                FamilyBillingProfile.family_id == source.family_id)).first()
            dest = BillingClaim(billing_cycle_id=target.id, family_id=source.family_id,
                                payment_method=profile.payment_method if profile else source.payment_method)
            session.add(dest)
            session.flush()
        fee = session.exec(select(FeeItem).where(FeeItem.code == "debit_retry")).first()
        if not fee:
            fee = FeeItem(code="debit_retry", name="口座振替の再請求", category="carryover", charge_unit="family")
            session.add(fee)
            session.flush()
        line = BillingChargeLine(
            billing_claim_id=dest.id, fee_item_id=fee.id, source_type=BillingChargeSourceType.carryover,
            source_claim_id=source.id, source_reference=f"retry:{source.id}", is_locked=True,
            description=f'{state["cycle"].year_month}分 再請求（元請求 #{source.id}）',
            quantity=1, unit_label="式", unit_price=source.total_amount, amount=source.total_amount,
        )
        session.add(line)
        session.flush()
        source.carried_over_to_claim_id = dest.id
        session.add(BillingRetry(source_claim_id=source.id, target_cycle_id=target.id, item_id=line.id,
                                 amount=source.total_amount, created_by=actor))
    session.flush()
    items = session.exec(select(BillingChargeLine).where(BillingChargeLine.billing_claim_id == dest.id)).all()
    if recalculate_claim_total(dest, items) != row["after"]:
        raise ValueError("翌月の合計が変わりました。もう一度確認してください。")
    source.updated_at = dest.updated_at = target.updated_at = now
