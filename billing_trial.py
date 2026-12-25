"""Invalidate only an untransmitted trial recorded by the old automatic setup."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy import or_
from sqlmodel import Session, select

from billing_bank_service import digest
from models import (
    BillingClaim, BillingClaimStatus, BillingCycleStatus, BillingPaymentMethod,
    FamilyBillingProfile, ZenginExport, ZenginExportLine, ZenginExportStatus,
)
from time_utils import utc_now

# The old snapshot did not contain the customer-number prefix. Require the entire
# snapshot it did store, including the four transport fields not shown in the mock.
TRIAL_LABELS = {
    "facility_name": "園名", "collector_code": "委託者コード", "collector_name_kana": "委託者名カナ",
    "withdrawal_bank_code": "銀行コード", "withdrawal_bank_name_kana": "銀行名カナ",
    "withdrawal_branch_code": "支店コード", "withdrawal_branch_name_kana": "支店名カナ",
    "collector_account_type": "預金種目", "collector_account_number": "園の口座番号",
}
TRIAL_SNAPSHOT = {
    "facility_name": "open-hoikuict テスト園", "collector_code": "1234567890",
    "collector_name_kana": "HOIKU", "withdrawal_bank_code": "0001",
    "withdrawal_bank_name_kana": "BANK", "withdrawal_branch_code": "001",
    "withdrawal_branch_name_kana": "BRANCH", "collector_account_type": "1",
    "collector_account_number": "1234567", "collector_account_type_allowed_values": ["1", "2"],
    "code_type": "0", "file_encoding": "cp932", "line_separator": "CRLF",
}
VOID_PREFIX = "【試運転無効・未送信確認済み】"
CHANGED = "記録が変わりました。最新の内容を確認してください。"
MISMATCH = "出力と請求・明細・口座の記録が一致しないため無効化できません。"


class TrialError(ValueError):
    pass


def is_legacy_trial(export: ZenginExport) -> bool:
    return export.contract_id is None and export.settings_snapshot == TRIAL_SNAPSHOT


def is_voided_trial(export: ZenginExport) -> bool:
    return bool(
        export.status == ZenginExportStatus.canceled and is_legacy_trial(export) and export.submitted_at
        and export.canceled_at and export.canceled_by and (export.canceled_reason or "").startswith(VOID_PREFIX)
        and export.result_imported_at is None and export.result_file_hash is None
        and export.superseded_by_export_id is None
    )


def trial_issue(cycle, export, history):
    if is_voided_trial(export):
        return "この記録はすでに無効です。"
    if not is_legacy_trial(export):
        return "旧テスト値と異なる項目があるため、無効化できません。"
    if (export.status == ZenginExportStatus.result_imported or export.result_imported_at is not None
            or export.result_file_hash is not None):
        return "すでに結果の記録があります。入金記録を確認してください。"
    if (cycle.status != BillingCycleStatus.exported or cycle.bank_review_required
            or export.status != ZenginExportStatus.submitted or not export.submitted_at
            or export.billing_cycle_id != cycle.id or export.withdrawal_date != cycle.withdrawal_date
            or export.canceled_at or export.canceled_reason is not None or export.canceled_by is not None
            or export.superseded_by_export_id is not None or export.reissue_reason is not None):
        return "未取込の提出済み試運転だけを無効化できます。"
    if any(e.id != export.id and (
            e.id > export.id or e.status != ZenginExportStatus.canceled or e.contract_id is not None
            or e.submitted_at or e.result_imported_at or e.result_file_hash is not None
            or e.superseded_by_export_id is not None) for e in history):
        return "同じ月にほかの出力や提出の記録があるため、無効化できません。"
    return ""


def _matches_legacy_hash(export, lines):
    """Check the historical digest incrementally. No export bytes leave this check."""
    import zengin_service as z

    checksum = hashlib.sha256()

    def add(record):
        z.validate_record(record)
        checksum.update(record.encode("cp932") + b"\r\n")

    # Never relax build_header_record/build_data_record to allow test values.
    n = z.format_n

    def c(value, length):
        return z.format_c(value, length, receipt=True)

    try:
        add("19101234567890" + c("HOIKU", 40) + export.withdrawal_date.strftime("%m%d")
            + "0001" + c("BANK", 15) + "001" + c("BRANCH", 15) + "11234567" + " " * 17)
        for line in lines:
            bank = line.bank_snapshot
            add("2" + n(bank["bank_code"], 4) + c(bank["bank_name_kana"], 15)
                + n(bank["branch_code"], 3) + c(bank["branch_name_kana"], 15) + " " * 4
                + n(bank["account_type"], 1) + n(bank["account_number"], 7)
                + c(bank["account_holder_kana"], 30) + n(line.amount, 10) + n(bank["new_code"], 1)
                + n(bank["customer_number"], 20) + "0" + " " * 8)
        add(z.build_trailer_record(lines))
        add(z.build_end_record())
    except (z.ZenginError, ValueError, TypeError, KeyError):
        return False
    return checksum.hexdigest() == export.content_hash


@dataclass
class TrialReview:
    version: str
    claims: list[BillingClaim]
    restore: list[tuple[FamilyBillingProfile, str]]


def trial_history(session, cycle_id, *, lock=False):
    query = select(ZenginExport).where(ZenginExport.billing_cycle_id == cycle_id).order_by(
        ZenginExport.id.desc()).execution_options(populate_existing=True)
    return list(session.exec(query.with_for_update() if lock else query))


def inspect_trial(session, cycle, export, history, *, lock=False):
    import zengin_service as z

    issue = trial_issue(cycle, export, history)
    if issue:
        raise TrialError(issue)

    def rows(query):
        query = query.execution_options(populate_existing=True)
        return list(session.exec(query.with_for_update() if lock else query))

    lines = z._load_export_lines(session, export.id, lock=lock)
    claims = rows(select(BillingClaim).where(or_(
        BillingClaim.zengin_export_id == export.id,
        (BillingClaim.billing_cycle_id == cycle.id)
        & (BillingClaim.payment_method == BillingPaymentMethod.direct_debit)
        & (BillingClaim.total_amount > 0),
    )).order_by(BillingClaim.id))
    linked = {claim.id: claim for claim in claims}
    families = {line.family_id for line in lines}
    if (not lines or len(lines) != export.total_count or len(lines) != len(claims)
            or len(lines) != len(families) or len(lines) != len({line.customer_number for line in lines})
            or sum(line.amount for line in lines) != export.total_amount):
        raise TrialError(MISMATCH)
    profiles = rows(select(FamilyBillingProfile).where(or_(
        FamilyBillingProfile.family_id.in_(families),
        FamilyBillingProfile.new_code_consumed_by_export_id == export.id,
    )).order_by(FamilyBillingProfile.id))
    by_family = {profile.family_id: profile for profile in profiles}
    if set(by_family) != families:
        raise TrialError(MISMATCH)
    restore = []
    for line in lines:
        claim = linked.pop(line.billing_claim_id, None)
        profile = by_family[line.family_id]
        bank = line.bank_snapshot
        if (not claim or claim.billing_cycle_id != cycle.id or claim.zengin_export_id != export.id
                or claim.family_id != line.family_id or line.amount <= 0 or line.amount != claim.total_amount
                or claim.payment_method != BillingPaymentMethod.direct_debit
                or claim.status != BillingClaimStatus.exported or not claim.exported_at
                or claim.paid_at or claim.result_code is not None or line.result_code is not None
                or claim.bank_review_required or claim.failed_reason is not None or claim.carried_over_to_claim_id
                or not isinstance(bank, dict) or line.customer_number != profile.customer_number
                or bank.get("new_code") not in ("0", "1", "2")
                or bank != {**z._bank_snapshot(profile), "new_code": bank["new_code"]}):
            raise TrialError(MISMATCH)
        if bank["new_code"] in ("1", "2"):
            if profile.new_code != "0" or profile.new_code_consumed_by_export_id != export.id:
                raise TrialError(MISMATCH)
            restore.append((profile, bank["new_code"]))
        elif profile.new_code_consumed_by_export_id == export.id:
            raise TrialError(MISMATCH)
    if not _matches_legacy_hash(export, lines):
        raise TrialError(MISMATCH)
    if restore and session.exec(select(ZenginExportLine.id).join(
            ZenginExport, ZenginExportLine.zengin_export_id == ZenginExport.id).where(
                ZenginExportLine.family_id.in_([p.family_id for p, _ in restore]),
                ZenginExport.id > export.id, ZenginExport.status != ZenginExportStatus.canceled,
            )).first() is not None:
        raise TrialError("別の出力があるため、初回・変更コードを復元できません。")
    version = digest([obj.model_dump(mode="json") for obj in (cycle, *history, *lines, *claims, *profiles)])
    return TrialReview(version, claims, restore)


def check_confirmation(reason, confirmed):
    if not reason or not reason.strip() or len(reason) > 200 or "\x00" in reason:
        raise TrialError("無効化の理由を200文字以内で入力してください。")
    if confirmed is not True:
        raise TrialError("銀行・収納代行会社に送信、アップロード、提出をしていないことを確認してください。")


def void_trial(session: Session, cycle_id: int, export_id: int, *, user, reason: str,
               confirmed: bool, version: str):
    from auth import require_admin
    from zengin_service import lock_billing_cycle

    require_admin(user)
    check_confirmation(reason, confirmed)
    try:
        cycle = lock_billing_cycle(session, cycle_id)
        history = trial_history(session, cycle_id, lock=True)
        export = next((e for e in history if e.id == export_id), None)
        if not cycle or not export:
            raise TrialError(CHANGED)
        review = inspect_trial(session, cycle, export, history, lock=True)
        if version != review.version:
            raise TrialError(CHANGED)
        now = utc_now()
        for profile, code in review.restore:
            profile.new_code = code
            profile.new_code_consumed_by_export_id = None
            profile.updated_at = now
        for claim in review.claims:
            claim.zengin_export_id = None
            claim.exported_at = None
            claim.status = BillingClaimStatus.confirmed
            claim.updated_at = now
        cycle.status = BillingCycleStatus.confirmed
        cycle.bank_review_required = True
        cycle.updated_at = now
        export.status = ZenginExportStatus.canceled
        export.canceled_by = user.name
        export.canceled_reason = VOID_PREFIX + reason.strip()
        export.canceled_at = now
        session.commit()
    except Exception:
        session.rollback()
        raise
