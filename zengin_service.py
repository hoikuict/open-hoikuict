from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import update
from sqlmodel import Session, select

from billing_trial import is_legacy_trial, is_voided_trial
from billing_bank_service import (
    RECEIPT_C_RE,
    ZENGIN_C_ALLOWED_RE,
    bank_values,
    digest,
    family_test_issue,
    get_billing_setting,
    list_billing_settings,
    settlement_identity,
    setting_issue,
)
from billing_debit_plan import (
    DebitGroup, DebitPlan, active_assignment, group_claims,
    pending_non_debit, results_complete, target_claims,
)
from models import (
    BillingClaim,
    BillingClaimStatus,
    BillingCycle,
    BillingCycleStatus,
    BillingPaymentMethod,
    BillingSetting,
    DirectDebitStatus,
    FamilyBillingProfile,
    ZenginExport,
    ZenginExportLine,
    ZenginExportStatus,
)
from security_config import deployment_environment
from time_utils import utc_now


class ZenginError(ValueError):
    pass


class ZenginFileValidationError(ZenginError):
    def __init__(self, errors: str | list[str]):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__(self.errors[0] if self.errors else "結果ファイルが不正です")


DEFAULT_RESULT_CODE_MAP = {
    "0": ("paid", "振替済"),
    "1": ("failed", "資金不足"),
    "2": ("failed", "取引なし"),
    "3": ("failed", "預金者都合による振替停止"),
    "4": ("failed", "依頼書なし"),
    "8": ("failed", "委託者都合による停止"),
    "9": ("failed", "その他"),
}


@dataclass(frozen=True)
class ParsedResultRecord:
    customer_number: str
    amount: int
    result_code: str

    @property
    def status_key(self) -> str:
        return DEFAULT_RESULT_CODE_MAP[self.result_code][0]


@dataclass(frozen=True)
class ParsedResultFile:
    records: list[ParsedResultRecord]
    errors: list[str]
    warnings: list[str]


def format_n(value: str | int | None, length: int) -> str:
    raw = "" if value is None else str(value)
    if not raw.isascii() or not raw.isdigit():
        raise ZenginError("N項目には半角数字のみ指定できます")
    if len(raw) > length:
        raise ZenginError("N項目の桁数を超過しています")
    return raw.zfill(length)


def validate_zengin_c_chars(raw: str) -> None:
    if not ZENGIN_C_ALLOWED_RE.fullmatch(raw):
        raise ZenginError("C項目に許容されない文字が含まれています")


def format_c(value: str | None, length: int, encoding: str = "cp932", *, receipt=False) -> str:
    raw = "" if value is None else value
    if not (receipt and RECEIPT_C_RE.fullmatch(raw)):
        validate_zengin_c_chars(raw)
    encoded = raw.encode(encoding, errors="strict")
    if len(encoded) > length:
        raise ZenginError("C項目のバイト数を超過しています")
    formatted = raw + " " * (length - len(encoded))
    if len(formatted.encode(encoding, errors="strict")) != length:
        raise ZenginError("C項目の整形後バイト数が不正です")
    return formatted


def validate_record(record: str, encoding: str = "cp932") -> None:
    if len(record.encode(encoding, errors="strict")) != 120:
        raise ZenginError("レコード長が120バイトではありません")


def build_file_bytes(records: list[str], encoding: str, line_separator: str) -> bytes:
    encoded_records = []
    for record in records:
        validate_record(record, encoding)
        encoded_records.append(record.encode(encoding, errors="strict"))

    if line_separator == "CRLF":
        return b"".join(record + b"\r\n" for record in encoded_records)
    if line_separator == "NONE":
        return b"".join(encoded_records)
    raise ZenginError("未対応の改行設定です")


def calculate_content_hash(file_bytes: bytes) -> str:
    return hashlib.sha256(file_bytes).hexdigest()


def create_customer_number(facility_code: str, family_id: int) -> str:
    if not facility_code.isascii() or not facility_code.isdigit() or len(facility_code) != 3:
        raise ZenginError("施設コードは3桁数字で指定してください")
    return facility_code + str(family_id).zfill(17)


def _value(source: Any, key: str) -> Any:
    if isinstance(source, dict):
        return source.get(key)
    return getattr(source, key)


def _settings_snapshot(settings: BillingSetting) -> dict[str, Any]:
    return {
        **bank_values(settings),
        **({"contract_id": settings.id, "contract_config": settings.contract_config}
           if settings.contract_config is not None else {}),
        "collector_account_type_allowed_values": settings.collector_account_type_allowed_values,
        "code_type": settings.code_type,
        "file_encoding": settings.file_encoding,
        "verified_at": settings.verified_at.isoformat(),
        "verified_by": settings.verified_by,
        "verification_digest": settings.verification_digest,
    }


def _bank_snapshot(profile: FamilyBillingProfile, customer: str | None = None) -> dict[str, Any]:
    return {
        "bank_code": profile.bank_code,
        "bank_name_kana": profile.bank_name_kana or "",
        "branch_code": profile.branch_code,
        "branch_name_kana": profile.branch_name_kana or "",
        "account_type": profile.account_type,
        "account_number": profile.account_number,
        "account_holder_kana": profile.account_holder_kana,
        "customer_number": customer if customer is not None else profile.customer_number,
        "new_code": profile.new_code,
    }


def validate_billing_setting(settings: BillingSetting | dict | None, *, receipt=False) -> None:
    issue = setting_issue(settings, receipt=receipt)
    if issue:
        raise ZenginError(issue)


def _validate_bank_snapshot(bank: dict[str, Any], *, receipt=False) -> None:
    required = ("bank_code", "bank_name_kana", "branch_code", "branch_name_kana", "account_type",
                "account_number", "account_holder_kana", "customer_number", "new_code")
    if not isinstance(bank, dict) or not all(isinstance(bank.get(key), str) for key in required):
        raise ZenginError("対象の家族口座の情報が不足しています。")
    issue = family_test_issue(bank)
    if issue:
        raise ZenginError(issue)
    for key, length in (("bank_code", 4), ("branch_code", 3), ("customer_number", 20)):
        if len(bank[key]) != length:
            raise ZenginError("家族口座の銀行コード・支店コード・顧客番号の桁数を確認してください。")
        format_n(bank[key], length)
    if bank["account_type"] not in {"1", "2", "3", "9"}:
        raise ZenginError("保護者側の預金種目が不正です")
    format_n(bank["account_number"], 7)
    if not bank["account_holder_kana"].strip():
        raise ZenginError("家族口座の名義が未登録です。")
    format_c(bank["bank_name_kana"], 15, receipt=receipt)
    format_c(bank["branch_name_kana"], 15, receipt=receipt)
    format_c(bank["account_holder_kana"], 30, receipt=receipt)
    if bank["new_code"] not in {"0", "1", "2"}:
        raise ZenginError("新規コードが不正です")


def validate_profile_for_zengin(profile: FamilyBillingProfile) -> None:
    if profile.payment_method != BillingPaymentMethod.direct_debit:
        raise ZenginError("支払方法が口座振替ではありません")
    if profile.direct_debit_status != DirectDebitStatus.active:
        raise ZenginError("口座振替状態がactiveではありません")
    _validate_bank_snapshot(_bank_snapshot(profile))


def build_header_record(settings: BillingSetting | dict[str, Any], withdrawal_date: date, *, receipt=False) -> str:
    validate_billing_setting(settings, receipt=receipt)
    encoding = _value(settings, "file_encoding")
    record = (
        "1"
        + format_n("91", 2)
        + format_n(_value(settings, "code_type"), 1)
        + format_n(_value(settings, "collector_code"), 10)
        + format_c(_value(settings, "collector_name_kana"), 40, encoding, receipt=receipt)
        + withdrawal_date.strftime("%m%d")
        + format_n(_value(settings, "withdrawal_bank_code"), 4)
        + format_c(_value(settings, "withdrawal_bank_name_kana"), 15, encoding, receipt=receipt)
        + format_n(_value(settings, "withdrawal_branch_code"), 3)
        + format_c(_value(settings, "withdrawal_branch_name_kana"), 15, encoding, receipt=receipt)
        + format_n(_value(settings, "collector_account_type"), 1)
        + format_n(_value(settings, "collector_account_number"), 7)
        + format_c("", 17, encoding)
    )
    validate_record(record, encoding)
    return record


def build_data_record(line: ZenginExportLine, encoding: str = "cp932", *, receipt=False) -> str:
    snapshot = line.bank_snapshot
    try:
        _validate_bank_snapshot(snapshot, receipt=receipt)
    except ZenginError as exc:
        raise ZenginError(f"作成時の家族口座を確認してください。{exc}") from exc
    if line.customer_number != snapshot["customer_number"]:
        raise ZenginError("出力明細の顧客番号を確認できません。")
    record = (
        "2"
        + format_n(snapshot.get("bank_code"), 4)
        + format_c(snapshot.get("bank_name_kana"), 15, encoding, receipt=receipt)
        + format_n(snapshot.get("branch_code"), 3)
        + format_c(snapshot.get("branch_name_kana"), 15, encoding, receipt=receipt)
        + format_c("", 4, encoding)
        + format_n(snapshot.get("account_type"), 1)
        + format_n(snapshot.get("account_number"), 7)
        + format_c(snapshot.get("account_holder_kana"), 30, encoding, receipt=receipt)
        + format_n(line.amount, 10)
        + format_n(snapshot.get("new_code"), 1)
        + format_n(snapshot.get("customer_number"), 20)
        + format_n("0", 1)
        + format_c("", 8, encoding)
    )
    validate_record(record, encoding)
    return record


def build_trailer_record(lines: list[ZenginExportLine], encoding: str = "cp932", result_records: list[ParsedResultRecord] | None = None) -> str:
    total_count = len(lines)
    total_amount = sum(line.amount for line in lines)
    paid_count = paid_amount = failed_count = failed_amount = 0
    if result_records is not None:
        total_count = len(result_records)
        total_amount = sum(record.amount for record in result_records)
        paid_count = sum(1 for record in result_records if record.status_key == "paid")
        paid_amount = sum(record.amount for record in result_records if record.status_key == "paid")
        failed_count = sum(1 for record in result_records if record.status_key == "failed")
        failed_amount = sum(record.amount for record in result_records if record.status_key == "failed")

    record = (
        "8"
        + format_n(total_count, 6)
        + format_n(total_amount, 12)
        + format_n(paid_count, 6)
        + format_n(paid_amount, 12)
        + format_n(failed_count, 6)
        + format_n(failed_amount, 12)
        + format_c("", 65, encoding)
    )
    validate_record(record, encoding)
    return record


def build_end_record(encoding: str = "cp932") -> str:
    record = "9" + format_c("", 119, encoding)
    validate_record(record, encoding)
    return record


@dataclass(frozen=True)
class _CycleInputs:
    cycle: BillingCycle
    setting: BillingSetting
    claims: list[BillingClaim]
    profiles: dict[int, FamilyBillingProfile]
    customers: dict[int, str] = field(default_factory=dict)
    withdrawal_date: date | None = None

    def bank(self, family_id: int) -> dict:
        bank = _bank_snapshot(self.profiles[family_id], self.customers.get(family_id))
        config = self.setting.contract_config
        if config and config.get("new_code_policy") == "zero":
            bank["new_code"] = "0"
        return bank


def _load_profiles(session: Session, family_ids: set[int], *, lock: bool) -> dict[int, FamilyBillingProfile]:
    if not family_ids:
        return {}
    query = (
        select(FamilyBillingProfile)
        .where(FamilyBillingProfile.family_id.in_(family_ids))
        .order_by(FamilyBillingProfile.family_id)
        .execution_options(populate_existing=True)
    )
    return {p.family_id: p for p in session.exec(query.with_for_update() if lock else query)}


def _load_cycle_inputs(session: Session, cycle: BillingCycle, *, lock: bool) -> _CycleInputs:
    """Mutations acquire the cycle lock first, then lock settings, claims and accounts."""
    setting = get_billing_setting(session, lock=lock)
    query = (
        select(BillingClaim)
        .where(BillingClaim.billing_cycle_id == cycle.id)
        .order_by(BillingClaim.id)
        .execution_options(populate_existing=True)
    )
    claims = target_claims(session.exec(query.with_for_update() if lock else query).all())
    profiles = _load_profiles(session, {claim.family_id for claim in claims}, lock=lock)
    return _check_cycle_inputs(cycle, setting, claims, profiles)


def _check_cycle_inputs(
    cycle: BillingCycle,
    setting: BillingSetting | None,
    claims: list[BillingClaim],
    profiles: dict[int, FamilyBillingProfile],
) -> _CycleInputs:
    if cycle.bank_review_required:
        raise ZenginError("取消後の金額を確認し、園児別入力で保存してください。")
    validate_billing_setting(setting)
    if setting.contract_config is not None:
        raise ZenginError("月次振替から振替契約ごとに作成してください。")
    if not claims:
        raise ZenginError("Zengin出力対象の請求がありません")
    for claim in claims:
        if cycle.status == BillingCycleStatus.confirmed and (
            claim.status != BillingClaimStatus.confirmed or claim.zengin_export_id is not None
            or claim.paid_at is not None or claim.result_code is not None
        ):
            raise ZenginError("振替対象に未確定または出力済みの請求があります。")
        format_n(claim.total_amount, 10)
        profile = profiles.get(claim.family_id)
        if profile is None:
            raise ZenginError(f"家族ID {claim.family_id} の口座振替情報が未登録です")
        try:
            validate_profile_for_zengin(profile)
        except ZenginError as exc:
            raise ZenginError(f"家族ID {claim.family_id} の口座情報を確認してください。{exc}") from exc
    format_n(len(claims), 6)
    format_n(sum(claim.total_amount for claim in claims), 12)
    return _CycleInputs(cycle, setting, claims, profiles)


def _preview_token(inputs: _CycleInputs) -> str:
    cycle = inputs.cycle
    return digest([
        cycle.id, cycle.year_month, (inputs.withdrawal_date or cycle.withdrawal_date).isoformat(), cycle.status,
        _settings_snapshot(inputs.setting),
        [
            [claim.id, claim.family_id, claim.total_amount, claim.zengin_export_id, claim.bank_review_required,
             inputs.bank(claim.family_id),
             inputs.profiles[claim.family_id].new_code_consumed_by_export_id]
            for claim in inputs.claims
        ],
    ])


def _check_preview(inputs: _CycleInputs, expected_preview: str | None) -> None:
    if expected_preview is not None and expected_preview != _preview_token(inputs):
        raise ZenginError("確認後に請求内容または口座情報が変更されました。もう一度確認してください。")


def cycle_preview_token(session: Session, cycle: BillingCycle) -> str:
    if cycle.status not in {BillingCycleStatus.confirmed, BillingCycleStatus.exported}:
        return ""
    try:
        return _preview_token(_load_cycle_inputs(session, cycle, lock=False))
    except ZenginError:
        return ""


def _group_inputs(plan: DebitPlan, group: DebitGroup) -> _CycleInputs:
    return _CycleInputs(plan.cycle, group.setting, group.claims, plan.profiles,
                        group.customers, group.withdrawal_date)


def load_debit_plan(session: Session, cycle: BillingCycle, *, lock: bool = False) -> DebitPlan:
    """Use the same membership, schedule and guard checks for preview and execution."""
    settings = list_billing_settings(session, lock=lock)
    query = (select(BillingClaim).where(BillingClaim.billing_cycle_id == cycle.id)
             .order_by(BillingClaim.id).execution_options(populate_existing=True))
    claims = list(session.exec(query.with_for_update() if lock else query))
    family_ids = {c.family_id for c in target_claims(claims)}
    family_ids.update(c.family_id for c in claims if pending_non_debit(c))
    profiles = _load_profiles(session, family_ids, lock=lock)
    exports = list(session.exec(select(ZenginExport).where(ZenginExport.billing_cycle_id == cycle.id)
                                .order_by(ZenginExport.id).execution_options(populate_existing=True)))
    plan = group_claims(cycle, settings, claims, profiles, exports)
    # Names and internal IDs alone cannot distinguish two submissions with identical bank headers.
    dates = {g.withdrawal_date for g in plan.groups.values() if not g.export and g.withdrawal_date}
    prior = set()
    if dates:
        for snapshot, day in session.exec(select(ZenginExport.settings_snapshot, ZenginExport.withdrawal_date)
                .where(ZenginExport.withdrawal_date.in_(dates), ZenginExport.status.notin_(
                    [ZenginExportStatus.canceled, ZenginExportStatus.superseded]))):
            if isinstance(snapshot, dict):
                prior.add((settlement_identity(snapshot), day))
    # A first/changed mandate must be consumed only once across adjacent months.
    pending = {p.family_id for p in profiles.values() if p.new_code in {"1", "2"}}
    outstanding = set(session.exec(select(ZenginExportLine.family_id).join(
        ZenginExport, ZenginExport.id == ZenginExportLine.zengin_export_id).where(
            ZenginExport.status == ZenginExportStatus.created, ZenginExport.billing_cycle_id != cycle.id,
            ZenginExportLine.family_id.in_(pending)))) if pending else set()
    for group in plan.groups.values():
        if group.export or group.issue:
            continue
        key = (settlement_identity(group.setting), group.withdrawal_date)
        if key in prior:
            group.issue = "同じ委託者・入金先・振替日の出力が重複します。提出先を確認してください。"
            continue
        prior.add(key)
        inputs = _group_inputs(plan, group)
        try:
            format_n(len(group.claims), 6)
            format_n(group.amount, 12)
        except ZenginError as exc:
            group.issue = str(exc)
            continue
        for claim in group.claims:
            try:
                profile = profiles[claim.family_id]
                if claim.family_id in outstanding:
                    raise ZenginError("初回・変更の口座に別月の未提出分があります。先に提出状況を確認してください。")
                if (profile.payment_method != BillingPaymentMethod.direct_debit
                        or profile.direct_debit_status != DirectDebitStatus.active):
                    raise ZenginError("利用中の口座振替ではありません。")
                if profile.account_type not in {"1", "2"}:
                    raise ZenginError("振替契約では普通・当座の口座を指定してください。")
                _validate_bank_snapshot(inputs.bank(claim.family_id))
                format_n(claim.total_amount, 10)
            except ZenginError as exc:
                plan.account_issues[claim.id] = str(exc)
        if not plan.account_issues:
            group.preview = _preview_token(inputs)
    return plan


def _pending_group(session: Session, cycle: BillingCycle, contract_id: int) -> tuple[DebitPlan, DebitGroup]:
    if cycle.status not in {BillingCycleStatus.confirmed, BillingCycleStatus.exported}:
        raise ZenginError("この請求月では新たに作成できません。")
    plan = load_debit_plan(session, cycle, lock=True)
    group = plan.groups.get(contract_id)
    if not group or group.export or not group.claims:
        raise ZenginError("未作成の請求がないか、すでに作成済みです。")
    if plan.blocked:
        raise ZenginError(group.issue or plan.issue or "全家族の契約・口座と日程を確認してください。")
    return plan, group


def confirm_debit_amounts(session: Session, cycle_id: int, contract_id: int, expected_preview: str) -> None:
    """A canceled batch can be rechecked without unlocking already submitted claims."""
    try:
        cycle = lock_billing_cycle(session, cycle_id)
        if cycle is None:
            raise ZenginError("請求月がありません。")
        plan, group = _pending_group(session, cycle, contract_id)
        if not group.needs_review or not expected_preview:
            raise ZenginError("取消後の確認対象が変わりました。")
        _check_preview(_group_inputs(plan, group), expected_preview)
        for claim in group.claims:
            claim.bank_review_required = False
            claim.updated_at = utc_now()
        session.commit()
    except Exception:
        session.rollback()
        raise


def _load_export_lines(session: Session, export_id: int, *, lock: bool = False) -> list[ZenginExportLine]:
    query = (
        select(ZenginExportLine)
        .where(ZenginExportLine.zengin_export_id == export_id)
        .order_by(ZenginExportLine.id)
        .execution_options(populate_existing=True)
    )
    return list(session.exec(query.with_for_update() if lock else query).all())


def demo_result_enabled() -> bool:
    """Only explicit non-production environments may simulate a bank response."""
    return deployment_environment() in {"development", "test"}


def _require_demo_result_enabled() -> None:
    if not demo_result_enabled():
        raise ZenginError("この環境では模擬の振替結果を作成できません。")


def _render_zengin_file(
    export: ZenginExport, lines: list[ZenginExportLine], *, demo_paid: bool = False, receipt=False,
) -> bytes:
    """Render checked snapshots, independent of any live settings or persisted hash."""
    if demo_paid:
        _require_demo_result_enabled()
    encoding = export.settings_snapshot["file_encoding"]
    if receipt and (demo_paid or export.status != ZenginExportStatus.submitted):
        raise ZenginError("旧形式の照合は提出済みの結果に限ります。")
    records = [build_header_record(export.settings_snapshot, export.withdrawal_date, receipt=receipt)]
    records.extend(build_data_record(line, encoding, receipt=receipt) for line in lines)
    results = [ParsedResultRecord(line.customer_number, line.amount, "0") for line in lines] if demo_paid else None
    records.append(build_trailer_record(lines, encoding, result_records=results))
    records.append(build_end_record(encoding))
    return build_file_bytes(records, encoding, export.settings_snapshot["line_separator"])


def lock_billing_cycle(session: Session, cycle_id: int) -> BillingCycle | None:
    """Serialize billing edits and export transitions, including on SQLite.

    A no-op UPDATE takes the database write/row lock until commit or rollback.
    Reload after acquiring it so a preloaded ORM object cannot bypass a lock.
    """
    session.execute(
        update(BillingCycle).where(BillingCycle.id == cycle_id)
        .values(updated_at=BillingCycle.updated_at)
        .execution_options(synchronize_session=False)
    )
    return session.get(BillingCycle, cycle_id, populate_existing=True)


def _lock_export_cycle(session: Session, export_id: int) -> tuple[BillingCycle, ZenginExport]:
    cycle_id = session.exec(select(ZenginExport.billing_cycle_id).where(ZenginExport.id == export_id)).first()
    if cycle_id is None:
        raise ZenginError("Zengin出力履歴が見つかりません")
    cycle = lock_billing_cycle(session, cycle_id)
    if cycle is None:
        raise ZenginError("請求月が見つかりません")
    export = session.get(ZenginExport, export_id, populate_existing=True, with_for_update=True)
    if export is None or export.billing_cycle_id != cycle.id:
        raise ZenginError("Zengin出力履歴が見つかりません")
    return cycle, export


@dataclass(frozen=True)
class _CheckedExport:
    inputs: _CycleInputs
    lines: list[ZenginExportLine]
    content: bytes


def _check_export_metadata(cycle: BillingCycle, export: ZenginExport, *, receipt=False) -> None:
    if export.status == ZenginExportStatus.canceled or export.canceled_at is not None:
        raise ZenginError("取消済みのZengin出力は利用できません。")
    if export.status == ZenginExportStatus.superseded or export.superseded_by_export_id is not None:
        raise ZenginError("差し替え済みのZengin出力は利用できません。")
    imported = export.status == ZenginExportStatus.result_imported
    expected_cycle = {BillingCycleStatus.result_imported, BillingCycleStatus.closed} if imported else {
        BillingCycleStatus.exported,
    }
    if imported and export.contract_id is not None:
        expected_cycle.add(BillingCycleStatus.exported)  # Other contracts may still be pending.
    if (cycle.id != export.billing_cycle_id or cycle.status not in expected_cycle
            or (export.contract_id is None and cycle.withdrawal_date != export.withdrawal_date)
            or imported != (export.result_imported_at is not None)
            or (export.status == ZenginExportStatus.created) != (export.submitted_at is None)):
        raise ZenginError("出力履歴と請求月の状態が一致しません。")

    snapshot = export.settings_snapshot
    if not isinstance(snapshot, dict):
        raise ZenginError("作成時の園設定を確認できません。")
    if snapshot.get("contract_id") != export.contract_id or (
            (snapshot.get("contract_config") is not None) != (export.contract_id is not None)):
        raise ZenginError("作成時の振替契約が一致しません。")
    try:
        validate_billing_setting(snapshot, receipt=receipt)
    except ZenginError as exc:
        raise ZenginError(f"作成時の園設定を確認してください。{exc}") from exc
    if export.contract_id is not None:
        schedule = snapshot["contract_config"]["schedules"].get(cycle.year_month)
        if not schedule or schedule["date"] != export.withdrawal_date.isoformat():
            raise ZenginError("作成時の振替日が一致しません。")


def _check_export_lines(
    inputs: _CycleInputs, export: ZenginExport, lines: list[ZenginExportLine],
) -> _CheckedExport:
    imported = export.status == ZenginExportStatus.result_imported
    claims = {claim.id: claim for claim in inputs.claims}
    if len(lines) != export.total_count or len(lines) != len(claims):
        raise ZenginError("出力明細と請求の件数が一致しません。")
    seen = set()
    for line in lines:
        claim = claims.pop(line.billing_claim_id, None)
        if (claim is None or claim.zengin_export_id != export.id
                or claim.family_id != line.family_id or claim.total_amount != line.amount
                or claim.result_code != line.result_code
                or (imported and claim.status not in {BillingClaimStatus.paid, BillingClaimStatus.failed})
                or (not imported and (claim.status != BillingClaimStatus.exported
                                      or claim.paid_at is not None or claim.result_code is not None))):
            raise ZenginError("出力と請求の紐付け・金額・状態が一致しません。")
        if (line.customer_number in seen
                or line.customer_number != inputs.bank(line.family_id)["customer_number"]):
            raise ZenginError("出力明細の顧客番号を確認できません。")
        if export.contract_id is not None and export.status == ZenginExportStatus.created:
            if inputs.bank(line.family_id) != line.bank_snapshot:
                raise ZenginError("作成後に家族口座が変更されました。未提出を確認して作り直してください。")
        seen.add(line.customer_number)
    if sum(line.amount for line in lines) != export.total_amount:
        raise ZenginError("出力明細と合計金額が一致しません。")
    content = _render_zengin_file(export, lines)
    if calculate_content_hash(content) != export.content_hash:
        raise ZenginError("作成時の全銀ファイルと内容が一致しません。")
    return _CheckedExport(inputs, lines, content)


def _check_export(session: Session, cycle: BillingCycle, export: ZenginExport) -> _CheckedExport:
    """Check today's accounts and the original bytes independently."""
    _check_export_metadata(cycle, export)
    lines = _load_export_lines(session, export.id, lock=True)
    if export.contract_id is None:
        inputs = _load_cycle_inputs(session, cycle, lock=True)
    else:
        plan = load_debit_plan(session, cycle, lock=True)
        group = plan.groups.get(export.contract_id)
        if not group or not group.export or group.export.id != export.id or group.issue:
            raise ZenginError("作成時の契約と請求の対応を確認できません。")
        validate_billing_setting(group.setting)
        if export.status == ZenginExportStatus.created:
            if group.setting.verification_digest != export.settings_snapshot["verification_digest"]:
                raise ZenginError("作成後に振替契約が変更されました。再確認してください。")
        for line in lines:
            profile = plan.profiles.get(line.family_id)
            if not profile or not isinstance(line.bank_snapshot, dict):
                raise ZenginError("出力した家族の口座情報を確認できません。")
            if family_test_issue(profile):
                raise ZenginError("家族口座にテスト値が残っています。")
            if export.status == ZenginExportStatus.created:
                try:
                    item = active_assignment(profile, cycle.year_month)
                except ValueError as exc:
                    raise ZenginError(str(exc)) from exc
                if (item["contract_id"] != export.contract_id or profile.bank_code not in group.config["target"]
                        or profile.payment_method != BillingPaymentMethod.direct_debit
                        or profile.direct_debit_status != DirectDebitStatus.active):
                    raise ZenginError("作成時と家族の振替契約が一致しません。")
                group.customers[line.family_id] = item["customer_number"]
            else:
                group.customers[line.family_id] = line.customer_number
        inputs = _group_inputs(plan, group)
    return _check_export_lines(inputs, export, lines)


def dashboard_checks(
    session: Session,
    setting: BillingSetting | None,
    claims_by_cycle: dict[int, list[BillingClaim]],
    cycles_by_id: dict[int, BillingCycle],
    exports: list[ZenginExport],
) -> tuple[dict[int, tuple[str, str]], dict[int, tuple[str, str]]]:
    """Use the rows displayed to the user for preview tokens, plus two batched reads."""
    targets = {key: target_claims(rows) for key, rows in claims_by_cycle.items()}
    profiles = _load_profiles(session, {c.family_id for rows in targets.values() for c in rows}, lock=False)
    active_ids = [item.id for item in exports
                  if item.status not in {ZenginExportStatus.canceled, ZenginExportStatus.superseded}]
    lines_by_export: dict[int, list[ZenginExportLine]] = {}
    if active_ids:
        for line in session.exec(
            select(ZenginExportLine).where(ZenginExportLine.zengin_export_id.in_(active_ids))
            .order_by(ZenginExportLine.id).execution_options(populate_existing=True)
        ):
            lines_by_export.setdefault(line.zengin_export_id, []).append(line)

    cycle_checks = {}
    for cycle_id, cycle in cycles_by_id.items():
        try:
            if cycle.status != BillingCycleStatus.confirmed:
                raise ZenginError("確定した請求月だけ全銀ファイルを作成できます。")
            inputs = _check_cycle_inputs(cycle, setting, targets.get(cycle_id, []), profiles)
            cycle_checks[cycle_id] = ("", _preview_token(inputs))
        except ZenginError as exc:
            cycle_checks[cycle_id] = (str(exc), "")

    export_checks = {}
    for export in exports:
        try:
            cycle = cycles_by_id.get(export.billing_cycle_id)
            if cycle is None:
                raise ZenginError("請求月が見つかりません。")
            _check_export_metadata(cycle, export)
            inputs = _check_cycle_inputs(cycle, setting, targets.get(cycle.id, []), profiles)
            _check_export_lines(inputs, export, lines_by_export.get(export.id, []))
            token = _preview_token(inputs) if export.status == ZenginExportStatus.submitted else ""
            export_checks[export.id] = ("", token)
        except ZenginError as exc:
            export_checks[export.id] = (str(exc), "")
    return cycle_checks, export_checks


def build_zengin_file(session: Session, export_id: int) -> bytes:
    try:
        cycle, export = _lock_export_cycle(session, export_id)
        return _check_export(session, cycle, export).content
    except Exception:
        session.rollback()
        raise


def build_demo_result_file(session: Session, export_id: int) -> bytes:
    """Hold the same locks until import_result_file commits the simulated payment."""
    _require_demo_result_enabled()
    try:
        cycle, export = _lock_export_cycle(session, export_id)
        if export.contract_id is not None:
            raise ZenginError("振替契約の結果は契約先の結果ファイルから取り込んでください。")
        if export.status != ZenginExportStatus.submitted:
            raise ZenginError("このZengin出力は結果取込対象ではありません")
        checked = _check_export(session, cycle, export)
        return _render_zengin_file(export, checked.lines, demo_paid=True)
    except Exception:
        session.rollback()
        raise


def reopenable_export(cycle: BillingCycle, exports: list[ZenginExport]) -> ZenginExport | None:
    """UI eligibility; the mutation rechecks this under the cycle lock."""
    if (cycle.status != BillingCycleStatus.exported or not exports
            or any(e.contract_id is not None for e in exports)):
        return None
    # Superseding a submitted file does not cancel its reception at the bank.
    if any((item.submitted_at is not None or item.result_imported_at is not None)
           and not is_voided_trial(item) for item in exports):
        return None
    latest = max(exports, key=lambda item: item.id or 0)
    active = [item for item in exports if item.status not in {ZenginExportStatus.canceled, ZenginExportStatus.superseded}]
    if (len(active) == 1 and active[0].id == latest.id
            and latest.status == ZenginExportStatus.created
            and latest.submitted_at is None and latest.result_imported_at is None
            and latest.superseded_by_export_id is None):
        return latest
    return None


def cancel_zengin_export_for_edit(
    session: Session, export_id: int, *, reason: str, confirmed_unsubmitted: bool, canceled_by: str,
) -> ZenginExport:
    """Invalidate an unsubmitted snapshot and reopen its claims, atomically."""
    reason = (reason or "").strip()
    if not reason or len(reason) > 500:
        raise ZenginError("取消理由を500文字以内で入力してください")
    if confirmed_unsubmitted is not True:
        raise ZenginError("銀行へ提出・アップロードしていないことを確認してください")
    try:
        cycle, export = _lock_export_cycle(session, export_id)
        exports = list(session.exec(select(ZenginExport).where(
            ZenginExport.billing_cycle_id == cycle.id).execution_options(populate_existing=True)).all())
        candidate = reopenable_export(cycle, exports)
        if export.contract_id is not None:
            if (cycle.status != BillingCycleStatus.exported or export.status != ZenginExportStatus.created
                    or export.submitted_at or export.result_imported_at or export.superseded_by_export_id
                    or export.canceled_at):
                raise ZenginError("未提出の作成済み出力だけを取り消せます。")
        elif candidate is None or candidate.id != export.id:
            raise ZenginError("銀行未提出の最新の作成済み出力だけを取消して修正できます。状態を確認してください")
        lines = _load_export_lines(session, export.id, lock=True)
        claims = list(session.exec(select(BillingClaim).where(
            BillingClaim.billing_cycle_id == cycle.id).execution_options(populate_existing=True)).all())
        linked = {claim.id: claim for claim in claims if claim.zengin_export_id == export.id}
        if (not lines or set(linked) != {line.billing_claim_id for line in lines}
                or len(lines) != export.total_count or sum(line.amount for line in lines) != export.total_amount):
            raise ZenginError("出力と請求の紐付けが一致しないため、取消できません")
        for line in lines:
            claim = linked[line.billing_claim_id]
            if (claim.status != BillingClaimStatus.exported or claim.paid_at is not None
                    or claim.result_code is not None or line.result_code is not None
                    or claim.family_id != line.family_id or claim.total_amount != line.amount):
                raise ZenginError("請求の状態が出力時と異なるため、取消できません")
        now = utc_now()
        for claim in linked.values():
            claim.status = BillingClaimStatus.confirmed
            claim.bank_review_required = export.contract_id is not None
            claim.zengin_export_id = None
            claim.exported_at = None
            claim.updated_at = now
            session.add(claim)
        export.status = ZenginExportStatus.canceled
        export.canceled_reason = reason
        export.canceled_by = canceled_by
        export.canceled_at = now
        others = [e for e in exports if e.id != export.id and not is_voided_trial(e) and (
            e.status not in {ZenginExportStatus.canceled, ZenginExportStatus.superseded}
            or e.submitted_at is not None or e.result_imported_at is not None)]
        cycle.status = BillingCycleStatus.exported if others else BillingCycleStatus.confirmed
        cycle.bank_review_required = export.contract_id is None
        cycle.updated_at = now
        session.add(export)
        session.add(cycle)
        session.commit()
        session.refresh(export)
        return export
    except Exception:
        session.rollback()
        raise


def export_download_name(export: ZenginExport) -> str:
    if export.contract_id is None:
        return f"zengin_{export.id}.txt"
    return f"zengin_{export.withdrawal_date:%Y%m%d}_contract{export.contract_id}_{export.id}.txt"


def _create_zengin_export_uncommitted(
    session: Session, inputs: _CycleInputs, *, created_by: str,
) -> ZenginExport:
    """Write a new file or replacement from the exact inputs validated under lock."""
    cycle = inputs.cycle
    contract_id = inputs.setting.id if inputs.setting.contract_config is not None else None
    stamp = cycle.year_month.replace("-", "")
    export = ZenginExport(
        billing_cycle_id=cycle.id,
        contract_id=contract_id,
        withdrawal_date=inputs.withdrawal_date or cycle.withdrawal_date,
        file_name=f"zengin_{stamp}.txt",
        total_count=len(inputs.claims),
        total_amount=sum(claim.total_amount for claim in inputs.claims),
        status=ZenginExportStatus.created,
        content_hash="pending",
        settings_snapshot=_settings_snapshot(inputs.setting),
        created_by=created_by,
    )
    session.add(export)
    session.flush()
    if contract_id is not None:
        export.file_name = export_download_name(export)
    now = utc_now()
    lines = []
    for claim in inputs.claims:
        snapshot = inputs.bank(claim.family_id)
        line = ZenginExportLine(
            zengin_export_id=export.id,
            billing_claim_id=claim.id,
            family_id=claim.family_id,
            customer_number=snapshot["customer_number"],
            amount=claim.total_amount,
            bank_snapshot=snapshot,
        )
        lines.append(line)
        session.add(line)
        claim.status = BillingClaimStatus.exported
        claim.zengin_export_id = export.id
        claim.exported_at = claim.updated_at = now

    export.content_hash = calculate_content_hash(_render_zengin_file(export, lines))
    cycle.status = BillingCycleStatus.exported
    cycle.updated_at = now
    session.flush()
    return export


def create_zengin_export(
    session: Session, cycle_id: int, *, created_by: str = "system", expected_preview: str | None = None,
    contract_id: int | None = None,
) -> ZenginExport:
    try:
        cycle = lock_billing_cycle(session, cycle_id)
        if cycle is None:
            raise ZenginError("請求月が見つかりません")
        if contract_id is not None:
            plan, group = _pending_group(session, cycle, contract_id)
            if group.needs_review:
                raise ZenginError("取消後の金額を確認して保存してください。")
            inputs = _group_inputs(plan, group)
        else:
            if cycle.status != BillingCycleStatus.confirmed:
                raise ZenginError("確定した請求月だけ全銀ファイルを作成できます。")
            inputs = _load_cycle_inputs(session, cycle, lock=True)
        _check_preview(inputs, expected_preview)
        export = _create_zengin_export_uncommitted(session, inputs, created_by=created_by)
        session.commit()
        session.refresh(export)
        return export
    except Exception:
        session.rollback()
        raise


def mark_zengin_export_submitted(session: Session, export_id: int) -> ZenginExport:
    try:
        cycle, export = _lock_export_cycle(session, export_id)
        checked = _check_export(session, cycle, export)
        if export.status == ZenginExportStatus.submitted:
            session.commit()
            return export
        if export.status != ZenginExportStatus.created:
            raise ZenginError("このZengin出力は銀行提出済みに変更できません")
        export.status = ZenginExportStatus.submitted
        export.submitted_at = utc_now()
        for line in checked.lines:
            profile = checked.inputs.profiles[line.family_id]
            # A change registered after creation belongs to a later file.
            if (profile.new_code in {"1", "2"} and line.bank_snapshot["new_code"] == profile.new_code
                    and checked.inputs.bank(line.family_id) == line.bank_snapshot):
                profile.new_code = "0"
                profile.new_code_consumed_by_export_id = export.id
                profile.updated_at = utc_now()
        session.commit()
        session.refresh(export)
        return export
    except Exception:
        session.rollback()
        raise


def supersede_zengin_export(
    session: Session,
    export_id: int,
    *,
    reason: str,
    created_by: str,
    expected_preview: str | None = None,
) -> ZenginExport:
    normalized_reason = (reason or "").strip()
    if not normalized_reason or len(normalized_reason) > 500:
        raise ZenginError("差し替え理由を500文字以内で入力してください")
    try:
        cycle, original = _lock_export_cycle(session, export_id)
        if original.contract_id is not None and original.status != ZenginExportStatus.created:
            raise ZenginError("提出を記録した契約は差し替えできません。")
        if original.status not in {ZenginExportStatus.created, ZenginExportStatus.submitted}:
            raise ZenginError("このZengin出力は差し替えできません")
        if original.result_imported_at is not None:
            raise ZenginError("結果取込済みのZengin出力は差し替えできません")
        checked = _check_export(session, cycle, original)
        _check_preview(checked.inputs, expected_preview)
        for line in checked.lines:
            profile = checked.inputs.profiles[line.family_id]
            snapshot_code = line.bank_snapshot["new_code"]
            if (profile.new_code == "0" and profile.new_code_consumed_by_export_id == original.id
                    and snapshot_code in {"1", "2"}):
                profile.new_code = snapshot_code
                profile.new_code_consumed_by_export_id = None
                profile.updated_at = utc_now()

        replacement = _create_zengin_export_uncommitted(session, checked.inputs, created_by=created_by)
        original.status = ZenginExportStatus.superseded
        original.superseded_by_export_id = replacement.id
        original.reissue_reason = normalized_reason
        session.commit()
        session.refresh(replacement)
        return replacement
    except Exception:
        session.rollback()
        raise


def _normalize_result_records(file_bytes: bytes) -> list[bytes]:
    if b"\r\n" in file_bytes:
        parts = file_bytes.split(b"\r\n")
        if parts and parts[-1] == b"":
            parts = parts[:-1]
        if any((b"\r" in part or b"\n" in part) for part in parts):
            raise ZenginError("不正な改行が含まれています")
        if any(len(part) != 120 for part in parts):
            raise ZenginError("CRLF除去後のレコード長が120バイトではありません")
        return parts

    if b"\r" in file_bytes or b"\n" in file_bytes:
        raise ZenginError("CRのみ、LFのみの結果ファイルは不正です")
    if len(file_bytes) % 120 != 0:
        raise ZenginError("結果ファイル長が120バイトの倍数ではありません")
    return [file_bytes[index : index + 120] for index in range(0, len(file_bytes), 120)]


def _parse_data_result_record(record: str) -> ParsedResultRecord:
    if record[0] != "2":
        raise ZenginError("データレコードではありません")
    result_code = record[111:112]
    if result_code not in DEFAULT_RESULT_CODE_MAP:
        raise ZenginError(f"未知の結果コードです: {result_code}")
    if not record[80:90].isascii() or not record[80:90].isdigit():
        raise ZenginFileValidationError("データレコードの引落金額が数値ではありません")
    return ParsedResultRecord(
        customer_number=record[91:111],
        amount=int(record[80:90]),
        result_code=result_code,
    )


def _parse_trailer(record: str) -> dict[str, int]:
    if record[0] != "8":
        raise ZenginError("トレーラーレコードではありません")
    if not record[1:55].isascii() or not record[1:55].isdigit():
        raise ZenginFileValidationError("トレーラーレコードの数値項目が不正です")
    try:
        return {
            "total_count": int(record[1:7]),
            "total_amount": int(record[7:19]),
            "paid_count": int(record[19:25]),
            "paid_amount": int(record[25:37]),
            "failed_count": int(record[37:43]),
            "failed_amount": int(record[43:55]),
        }
    except ValueError as exc:
        raise ZenginFileValidationError("トレーラーレコードの数値項目が不正です") from exc


def validate_result_trailer(result_records: list[ParsedResultRecord], trailer: dict[str, int], export: ZenginExport) -> list[str]:
    errors = []
    paid = [record for record in result_records if record.status_key == "paid"]
    failed = [record for record in result_records if record.status_key == "failed"]
    checks = {
        "total_count": len(result_records),
        "total_amount": sum(record.amount for record in result_records),
        "paid_count": len(paid),
        "paid_amount": sum(record.amount for record in paid),
        "failed_count": len(failed),
        "failed_amount": sum(record.amount for record in failed),
    }
    for key, expected in checks.items():
        if trailer[key] != expected:
            errors.append(f"トレーラー{key}がデータレコード集計と一致しません")
    if export.total_count != checks["total_count"]:
        errors.append("結果ファイルのデータ件数が出力明細件数と一致しません")
    if export.total_amount != checks["total_amount"]:
        errors.append("結果ファイルの合計金額が出力合計金額と一致しません")
    return errors


def parse_result_file(session: Session, file_bytes: bytes, export_id: int) -> ParsedResultFile:
    export = session.get(ZenginExport, export_id)
    if export is None:
        raise ZenginError("Zengin出力履歴が見つかりません")
    if export.status != ZenginExportStatus.submitted:
        raise ZenginError("このZengin出力は結果取込対象ではありません")
    if export.superseded_by_export_id is not None or export.result_imported_at is not None:
        raise ZenginError("このZengin出力は結果取込対象ではありません")

    if not isinstance(export.settings_snapshot, dict):
        raise ZenginError("作成時の設定を確認できません。")
    if is_legacy_trial(export):
        raise ZenginError("旧テスト設定の結果は取り込めません。管理者が試運転の整理で確認してください。")
    if export.contract_id is not None:
        cycle = session.get(BillingCycle, export.billing_cycle_id)
        if cycle is None:
            raise ZenginError("請求月がありません。")
        _check_export_metadata(cycle, export, receipt=True)
    encoding = export.settings_snapshot.get("file_encoding", "cp932")
    try:
        normalized_records = _normalize_result_records(file_bytes)
        records = [record.decode(encoding, errors="strict") for record in normalized_records]
    except UnicodeDecodeError as exc:
        raise ZenginFileValidationError(
            f"結果ファイルの文字コードが設定（{encoding}）と一致しません"
        ) from exc
    except ZenginError as exc:
        raise ZenginFileValidationError(str(exc)) from exc
    try:
        for record in records:
            validate_record(record, encoding)
    except ZenginError as exc:
        raise ZenginFileValidationError(str(exc)) from exc

    errors: list[str] = []
    warnings: list[str] = []
    if len(records) < 4 or records[0][0] != "1" or records[-2][0] != "8" or records[-1][0] != "9":
        errors.append("レコード構成が不正です")
        return ParsedResultFile([], errors, warnings)

    header = records[0]
    snapshot = export.settings_snapshot
    if export.contract_id is not None:
        if (header[:4] != "1910" or header[95:96] != snapshot["collector_account_type"]
                or header[96:103] != snapshot["collector_account_number"]):
            errors.append("全銀の種別・コード区分または園の入金先口座が一致しません。")
        if any(len(record) != 120 for record in records):
            raise ZenginFileValidationError("全銀結果に半角以外の文字が含まれています。")
        file_hash = calculate_content_hash(b"".join(normalized_records))
        if session.exec(select(ZenginExport.id).where(ZenginExport.result_file_hash == file_hash)).first():
            errors.append("同じ結果ファイルをすでに取り込んでいます。")
    if header[4:14] != snapshot.get("collector_code"):
        errors.append("ヘッダーの委託者コードが一致しません")
    if header[54:58] != export.withdrawal_date.strftime("%m%d"):
        errors.append("ヘッダーの引落日が一致しません")
    if header[58:62] != snapshot.get("withdrawal_bank_code"):
        errors.append("ヘッダーの取引銀行番号が一致しません")
    if header[77:80] != snapshot.get("withdrawal_branch_code"):
        errors.append("ヘッダーの取引支店番号が一致しません")

    data_records: list[ParsedResultRecord] = []
    originals: dict[str, str] = {}
    seen_customer_numbers: set[str] = set()
    for record in records[1:-2]:
        try:
            parsed = _parse_data_result_record(record)
        except ZenginError as exc:
            errors.append(str(exc))
            continue
        if parsed.customer_number in seen_customer_numbers:
            errors.append("同一結果ファイル内に重複した顧客番号があります")
        seen_customer_numbers.add(parsed.customer_number)
        originals[parsed.customer_number] = record
        data_records.append(parsed)

    trailer = _parse_trailer(records[-2])
    errors.extend(validate_result_trailer(data_records, trailer, export))

    lines = _load_export_lines(session, export_id)
    lines_by_customer = {line.customer_number: line for line in lines}
    if export.contract_id is not None:
        if (calculate_content_hash(_render_zengin_file(export, lines, receipt=True)) != export.content_hash
                or len(lines_by_customer) != len(lines) or set(lines_by_customer) != seen_customer_numbers):
            errors.append("提出明細と結果明細の対応が一致しません。")
    for parsed in data_records:
        line = lines_by_customer.get(parsed.customer_number)
        if line is None:
            errors.append("結果に出力明細と一致しない顧客番号があります。")
            continue
        if line.amount != parsed.amount:
            errors.append("提出時の引落金額が一致しません。")
        if export.contract_id is not None:
            sent = build_data_record(line, receipt=True)
            returned = originals[parsed.customer_number]
            if any(sent[a:b] != returned[a:b] for a, b in ((1, 5), (20, 23), (42, 50))):
                errors.append("提出時と家族の引落口座が一致しません。")

    return ParsedResultFile(data_records, errors, warnings)


def import_result_file(session: Session, file_bytes: bytes, export_id: int) -> ParsedResultFile:
    """Genuine bank results must remain importable after a change to the account settings."""
    try:
        return _import_result_file(session, file_bytes, export_id)
    except Exception:
        session.rollback()
        raise


def _import_result_file(session: Session, file_bytes: bytes, export_id: int) -> ParsedResultFile:
    cycle, export = _lock_export_cycle(session, export_id)
    parsed = parse_result_file(session, file_bytes, export_id)
    if parsed.errors:
        session.rollback()
        return parsed

    lines_by_customer = {line.customer_number: line for line in _load_export_lines(session, export_id)}
    cycle_claims = list(session.exec(select(BillingClaim).where(
        BillingClaim.billing_cycle_id == cycle.id).with_for_update().execution_options(populate_existing=True)))
    linked = {claim.id: claim for claim in cycle_claims if claim.zengin_export_id == export.id}
    if not linked or len(linked) != len(parsed.records):
        raise ZenginError("提出履歴と請求の件数が一致しません。")
    for record in parsed.records:
        line = lines_by_customer[record.customer_number]
        claim = linked.pop(line.billing_claim_id, None)
        if (not claim or claim.status != BillingClaimStatus.exported or claim.family_id != line.family_id
                or claim.total_amount != record.amount or claim.result_code is not None or claim.paid_at
                or line.result_code is not None):
            raise ZenginError("提出後に明細の状態が変わりました。取込を中止しました。")
        line.result_code = record.result_code
        claim.result_code = record.result_code
        if record.status_key == "paid":
            claim.status = BillingClaimStatus.paid
            claim.paid_at = utc_now()
        else:
            claim.status = BillingClaimStatus.failed
            claim.failed_reason = DEFAULT_RESULT_CODE_MAP[record.result_code][1]
        claim.updated_at = utc_now()
        session.add(line)
        session.add(claim)

    export.result_imported_at = utc_now()
    export.result_file_hash = calculate_content_hash(b"".join(_normalize_result_records(file_bytes)))
    export.status = ZenginExportStatus.result_imported
    for line in _load_export_lines(session, export_id):
        profile = session.exec(
            select(FamilyBillingProfile).where(
                FamilyBillingProfile.family_id == line.family_id
            )
        ).first()
        if profile and profile.new_code_consumed_by_export_id == export.id:
            profile.new_code_consumed_by_export_id = None
            profile.updated_at = utc_now()
            session.add(profile)
    if results_complete(session, cycle, cycle_claims):
        cycle.status = BillingCycleStatus.result_imported
    cycle.updated_at = utc_now()
    session.add(cycle)
    session.add(export)
    session.commit()
    return parsed
