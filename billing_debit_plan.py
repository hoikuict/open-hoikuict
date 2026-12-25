"""Assign each collectible claim once. Issued claims stay with their original export."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re

from sqlmodel import select

from billing_bank_service import list_billing_settings, setting_issue, valid_month
from models import (
    BillingClaim,
    BillingClaimStatus,
    BillingCycle,
    BillingCycleStatus,
    BillingPaymentMethod,
    BillingSetting,
    FamilyBillingProfile,
    ZenginExport,
    ZenginExportStatus,
)


def target_claims(claims: list[BillingClaim]) -> list[BillingClaim]:
    return sorted(
        (
            claim
            for claim in claims
            if claim.payment_method == BillingPaymentMethod.direct_debit
            and claim.total_amount > 0
            and claim.status not in {BillingClaimStatus.canceled, BillingClaimStatus.exempted}
        ),
        key=lambda claim: claim.id,
    )


def pending_non_debit(claim: BillingClaim) -> bool:
    return (
        claim.payment_method != BillingPaymentMethod.direct_debit
        and claim.total_amount > 0
        and claim.status in {BillingClaimStatus.draft, BillingClaimStatus.confirmed}
        and claim.zengin_export_id is None
        and claim.exported_at is None
        and claim.result_code is None
        and claim.paid_at is None
    )


def payment_mismatch(claim, profile, month, contracts) -> bool:
    """A previously prepared cash claim needs a decision, never an automatic debit."""
    if not claim or not pending_non_debit(claim):
        return False
    if not profile or profile.payment_method != BillingPaymentMethod.direct_debit:
        return False
    try:
        assignment = active_assignment(profile, month)
    except ValueError:
        return False
    setting = contracts.get(assignment["contract_id"])
    cfg = setting.contract_config if setting else None
    return (
        isinstance(cfg, dict)
        and valid_month(cfg.get("start"))
        and cfg["start"] <= month
        and (not cfg.get("end") or (valid_month(cfg["end"]) and cfg["end"] >= month))
    )


def results_complete(session, cycle, claims) -> bool:
    """Keep a month open while any issuance or payment decision is outstanding."""
    claims = list(claims)
    if any(
        c.status not in {BillingClaimStatus.paid, BillingClaimStatus.failed}
        for c in target_claims(claims)
    ):
        return False
    current = list(session.exec(select(ZenginExport).where(
        ZenginExport.billing_cycle_id == cycle.id,
        ZenginExport.status.not_in([ZenginExportStatus.canceled, ZenginExportStatus.superseded]),
    )))
    if not current or any(e.status != ZenginExportStatus.result_imported for e in current):
        return False
    pending = [c for c in claims if pending_non_debit(c)]
    if not pending or not any(e.contract_id is not None for e in current):
        return True
    contracts = {s.id: s for s in list_billing_settings(session)}
    profiles = {
        p.family_id: p for p in session.exec(select(FamilyBillingProfile).where(
            FamilyBillingProfile.family_id.in_([c.family_id for c in pending])
        ))
    }
    return not any(
        payment_mismatch(c, profiles.get(c.family_id), cycle.year_month, contracts) for c in pending
    )


def active_assignment(profile: FamilyBillingProfile, year_month: str) -> dict:
    """No fallback by bank code, even when only one contract is available."""
    assignments = profile.debit_contracts
    if assignments is None or assignments == []:
        raise ValueError("利用契約が未割当です。")
    if not isinstance(assignments, list):
        raise ValueError("利用契約の登録を確認してください。")
    matches = []
    for item in assignments:
        if not isinstance(item, dict) or type(item.get("contract_id")) is not int:
            raise ValueError("利用契約を確認してください。")
        start, end = item.get("start"), item.get("end") or ""
        for value in [start] + ([end] if end else []):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
                raise ValueError("利用契約の適用月を確認してください。")
        if end and end < start:
            raise ValueError("利用契約の適用期間が不正です。")
        if start <= year_month and (not end or year_month <= end):
            matches.append(item)
    if not matches:
        raise ValueError("この月に有効な利用契約がありません。")
    if len(matches) != 1:
        raise ValueError("同じ月に利用契約が重複しています。")
    customer = matches[0].get("customer_number")
    if not isinstance(customer, str) or not re.fullmatch(r"[0-9]{20}", customer):
        raise ValueError("契約先の顧客番号を半角20桁で登録してください。")
    return matches[0]


@dataclass
class DebitGroup:
    setting: BillingSetting
    config: dict
    claims: list[BillingClaim] = field(default_factory=list)
    customers: dict[int, str] = field(default_factory=dict)
    export: ZenginExport | None = None
    issue: str = ""
    withdrawal_date: date | None = None
    deadline: date | None = None
    preview: str = ""

    @property
    def amount(self):
        return sum(claim.total_amount for claim in self.claims)

    @property
    def failed_count(self):
        return sum(claim.status == BillingClaimStatus.failed for claim in self.claims)

    @property
    def needs_review(self):
        return any(claim.bank_review_required for claim in self.claims)


@dataclass
class DebitPlan:
    cycle: BillingCycle
    claims: list[BillingClaim]
    profiles: dict[int, FamilyBillingProfile]
    groups: dict[int, DebitGroup] = field(default_factory=dict)
    rejected: dict[int, str] = field(default_factory=dict)
    account_issues: dict[int, str] = field(default_factory=dict)
    payment_conflicts: list[BillingClaim] = field(default_factory=list)
    issue: str = ""

    @property
    def blocked(self):
        return bool(
            self.issue
            or self.rejected
            or self.account_issues
            or self.payment_conflicts
            or any(g.issue for g in self.groups.values() if not g.export)
        )

    @property
    def unassigned(self):
        return [claim for claim in self.claims if claim.id in self.rejected]


def group_claims(cycle, settings, claims, profiles, exports) -> DebitPlan:
    plan = DebitPlan(cycle, target_claims(claims), profiles)
    if cycle.status not in (
        BillingCycleStatus.confirmed,
        BillingCycleStatus.exported,
        BillingCycleStatus.result_imported,
        BillingCycleStatus.closed,
    ):
        plan.issue = "請求月を確定してください。"
    if cycle.bank_review_required:
        plan.issue = "取消後の金額を園児別入力で確認して保存してください。"
    by_id = {s.id: s for s in settings}
    active = {
        e.id: e
        for e in exports
        if e.status not in (ZenginExportStatus.superseded, ZenginExportStatus.canceled)
    }
    if cycle.status in {BillingCycleStatus.confirmed, BillingCycleStatus.exported} and all(
        e.contract_id is not None for e in active.values()
    ):
        plan.payment_conflicts = [
            c for c in claims
            if payment_mismatch(c, profiles.get(c.family_id), cycle.year_month, by_id)
        ]
    for export in active.values():
        setting = by_id.get(export.contract_id)
        if not setting or not isinstance(export.settings_snapshot, dict):
            plan.issue = "既存の全銀出力があるため新規作成できません。出力履歴を確認してください。"
            continue
        cfg = export.settings_snapshot.get("contract_config")
        if not isinstance(cfg, dict) or setting.id in plan.groups:
            plan.issue = "作成時の契約を一意に確認できません。"
            continue
        plan.groups[setting.id] = DebitGroup(
            setting, cfg, export=export, withdrawal_date=export.withdrawal_date
        )
    for claim in plan.claims:
        if claim.zengin_export_id is not None:
            owner = active.get(claim.zengin_export_id)
            group = plan.groups.get(owner.contract_id) if owner else None
            if not group or not group.export or group.export.id != claim.zengin_export_id:
                plan.rejected[claim.id] = "出力履歴と請求の対応を確認してください。"
            else:
                group.claims.append(claim)
            continue
        try:
            if (
                claim.status != BillingClaimStatus.confirmed
                or claim.result_code is not None
                or claim.paid_at is not None
                or claim.exported_at is not None
            ):
                raise ValueError("請求が未確定か処理済みです。")
            profile = profiles.get(claim.family_id)
            if not profile:
                raise ValueError("家族口座が未登録です。")
            item = active_assignment(profile, cycle.year_month)
            setting = by_id.get(item["contract_id"])
            if not setting or not isinstance(setting.contract_config, dict):
                raise ValueError("登録した振替契約が見つかりません。")
            cfg = setting.contract_config
            if not setting_issue(setting) and profile.bank_code not in cfg["target"]:
                raise ValueError("引落銀行が契約の対象外です。")
            group = plan.groups.setdefault(setting.id, DebitGroup(setting, cfg))
            if group.export:
                raise ValueError("この契約は作成済みです。追加の出力はできません。")
            group.customers[claim.family_id] = item["customer_number"]
            group.claims.append(claim)
        except ValueError as exc:
            plan.rejected[claim.id] = str(exc)
    for group in plan.groups.values():
        if group.export:
            if len(group.claims) != group.export.total_count or group.amount != group.export.total_amount:
                plan.issue = "既存の提出分と請求の件数・金額が一致しません。"
        else:
            group.issue = setting_issue(group.setting)
            if group.issue:
                continue
            if not group.config["start"] <= cycle.year_month <= (group.config["end"] or "9999-12"):
                group.issue = "契約の利用期間外です。"
            if len(set(group.customers.values())) != len(group.customers):
                group.issue = "同じ契約に顧客番号の重複があります。"
        try:
            schedule = group.config["schedules"][cycle.year_month]
            group.deadline = date.fromisoformat(schedule["deadline"])
            scheduled = date.fromisoformat(schedule["date"])
            if group.export and scheduled != group.export.withdrawal_date:
                group.issue = "作成時の振替日が一致しません。"
            else:
                group.withdrawal_date = scheduled
        except (KeyError, TypeError, ValueError):
            group.issue = "この請求月の振替日と提出期限を契約に登録してください。"
    return plan
