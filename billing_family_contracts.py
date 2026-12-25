"""Family mandates for contract-based collection. Account numbers never enter audit messages."""
from __future__ import annotations

import re
from datetime import date, timedelta

from sqlmodel import Session, select

from billing_bank_service import digest, family_test_issue, kana_issue, setting_issue, valid_month
from billing_debit_plan import active_assignment as assignment_for_export, payment_mismatch, results_complete
from models import (
    BillingClaim, BillingClaimStatus, BillingCycle, BillingCycleStatus, BillingPaymentMethod,
    DirectDebitStatus, FamilyBillingProfile, FamilyBillingProfileChangeLog,
    ZenginExport, ZenginExportStatus,
)
from time_utils import utc_now
from zengin_service import create_customer_number


ACCOUNT_FIELDS = (
    "bank_code", "bank_name_kana", "branch_code", "branch_name_kana",
    "account_type", "account_number", "account_holder_kana",
)
PROFILE_FIELDS = (
    "payment_method", "direct_debit_status", *ACCOUNT_FIELDS, "new_code",
    "mandate_received_on", "note",
)
ASSIGNMENT_FIELDS = ("contract_id", "customer_number", "start", "end")


def in_period(data, month):
    return data["start"] <= month and (not data.get("end") or data["end"] >= month)


def assignments(profile):
    """Reject malformed and overlapping mandates instead of silently picking a winner."""
    rows = profile.debit_contracts if profile else None
    if rows is None:
        return []
    invalid = ValueError("利用契約の期間または顧客番号が不正です。管理者に確認してください。")
    if not isinstance(rows, list):
        raise invalid
    previous_end = ""
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("contract_id")) is not int
                or row["contract_id"] <= 0 or not valid_month(row.get("start"))
                or not isinstance(row.get("end"), str)
                or (row["end"] and (not valid_month(row["end"]) or row["end"] < row["start"]))
                or not isinstance(row.get("customer_number"), str)
                or not re.fullmatch("[0-9]{20}", row["customer_number"])
                or row["start"] <= previous_end):
            raise invalid
        previous_end = row["end"] or "9999-12"
    return rows


def active_assignment(profile, month):
    try:
        return assignment_for_export(profile, month) if profile else None
    except ValueError:
        return None


def contracts_by_id(settings):
    return {s.id: s for s in settings if s.contract_config is not None and not setting_issue(s)}


def assignment_summary(profile, cycle, contracts, claim):
    month = cycle.year_month
    if not profile:
        return "未割当", "口座情報が未登録です。"
    if profile.payment_method != BillingPaymentMethod.direct_debit:
        return "対象外", ""
    row = active_assignment(profile, month)
    if not row:
        return "未割当", "この月の利用契約を確認してください。"
    setting = contracts.get(row["contract_id"])
    if not setting:
        return "要確認", "契約を確認できません。管理者に確認してください。"
    cfg = setting.contract_config
    if not in_period(cfg, month):
        return cfg["title"], "契約の利用期間外です。"
    if (cycle.status in {BillingCycleStatus.confirmed, BillingCycleStatus.exported}
            and payment_mismatch(claim, profile, month, contracts)):
        return cfg["title"], "この月の支払方法を確認して再保存してください。"
    if profile.bank_code not in cfg["target"]:
        return cfg["title"], "対象金融機関と一致しません。"
    if profile.direct_debit_status != DirectDebitStatus.active:
        return cfg["title"], "口座振替の利用状況を確認してください。"
    return cfg["title"], ""


def _profile_values(profile):
    if not profile:
        return {k: "" for k in PROFILE_FIELDS}
    values = {k: str(getattr(profile, k) or "") for k in PROFILE_FIELDS}
    values["payment_method"] = profile.payment_method.name
    values["direct_debit_status"] = profile.direct_debit_status.value
    return values


def family_form(cycle, child, profile, claim, settings):
    month = cycle.year_month
    contracts = contracts_by_id(settings)
    current = active_assignment(profile, month)
    original = {**_profile_values(profile), **{k: str((current or {}).get(k, "")) for k in ASSIGNMENT_FIELDS}}
    locked = ""
    if cycle.status in {BillingCycleStatus.closed, BillingCycleStatus.result_imported}:
        locked = "結果取込済み・締め済みの請求月です。次の請求月から変更できます。"
    elif claim and (claim.zengin_export_id is not None or claim.status not in {
            BillingClaimStatus.confirmed, BillingClaimStatus.draft}):
        locked = "この家族は作成済みです。未提出分の変更は月次振替で取り消してから行ってください。"
    try:
        history = assignments(profile)
    except ValueError as exc:
        locked, history = str(exc), []
    names = {str(s.id): s.contract_config["title"] for s in contracts.values()}
    values = original.copy()
    candidates = [s for s in contracts.values() if in_period(s.contract_config, month)]
    suggestions = {
        str(s.id): create_customer_number(s.customer_number_facility_code, child.family_id)
        for s in candidates
    }
    if not locked:
        if not profile:
            values.update(payment_method="direct_debit", direct_debit_status="not_set", new_code="1", account_type="1")
        if not current:
            values["start"] = month
            if profile and profile.debit_contracts is None:
                # During migration, show the existing number for explicit confirmation.
                values["customer_number"] = profile.customer_number
            if not profile and len(candidates) == 1:
                values["contract_id"] = str(candidates[0].id)
                values["customer_number"] = suggestions[values["contract_id"]]
    return {
        "original": original, "values": values, "locked": locked, "history": history,
        "claim_method": claim.payment_method.name if claim and not locked else "",
        "contract_names": names, "suggestions": suggestions,
        "code_rules": {str(s.id): s.contract_config.get("new_code_policy", "standard") for s in contracts.values()},
        "version": digest([
            "family-mandate-v1", cycle.id, month, child.id, child.family_id,
            original, history, str(profile.updated_at) if profile else "",
            [claim.id, claim.payment_method.name, claim.zengin_export_id, claim.status.name] if claim else None,
            [(s.id, s.verification_digest) for s in contracts.values()],
        ]),
    }


def validate_profile(values, profile, settings, month):
    errors = {}

    def invalid(k, msg):
        errors.setdefault(k, msg)

    for k, v in values.items():
        if v != v.strip() or any(ord(ch) < 32 for ch in v):
            invalid(k, "前後の空白や制御文字を取り除いてください。")
    choices = {
        "payment_method": {m.name for m in BillingPaymentMethod},
        "direct_debit_status": {s.value for s in DirectDebitStatus},
        "account_type": {"1", "2", "3", "9"}, "new_code": {"0", "1", "2"},
    }
    for k, allowed in choices.items():
        if values[k] not in allowed:
            invalid(k, "選択肢を確認してください。")
    for k, length in (("bank_code", 4), ("branch_code", 3), ("customer_number", 20)):
        if values[k] and (len(values[k]) != length or not re.fullmatch("[0-9]+", values[k])):
            invalid(k, f"半角数字{length}桁で入力してください。")
    if values["account_number"] and not re.fullmatch("[0-9]{1,7}", values["account_number"]):
        invalid("account_number", "半角数字1〜7桁で入力してください。")
    for k, length in (("bank_name_kana", 15), ("branch_name_kana", 15), ("account_holder_kana", 30)):
        if issue := kana_issue(values[k], length, suggest=True):
            invalid(k, issue)
    if values["mandate_received_on"]:
        try:
            date.fromisoformat(values["mandate_received_on"])
        except ValueError:
            invalid("mandate_received_on", "正しい日付で入力してください。")
    if len(values["note"]) > 500:
        invalid("note", "備考は500文字以内で入力してください。")
    if family_test_issue(values):
        invalid("account_number", "テスト値が残っています。銀行名・支店名・番号・口座名義を確認してください。")

    if values["payment_method"] != "direct_debit":
        values.update(contract_id="", customer_number="", start="", end="")
    key = values["contract_id"]
    if not key:
        values.update(customer_number="", start="", end="")
        return errors
    if not values["customer_number"]:
        invalid("customer_number", "契約先の顧客番号を入力してください。")
    for k in ("start", "end"):
        if (k == "start" or values[k]) and not valid_month(values[k]):
            invalid(k, "年月を確認してください。")
    if values["end"] and values["end"] < values["start"]:
        invalid("end", "終了月は開始月以降を選んでください。")
    if values["direct_debit_status"] == "active":
        for k in ("bank_code", "branch_code", "account_number", "account_holder_kana"):
            if not values[k]:
                invalid(k, "利用中の口座には必須です。")
        if values["account_type"] not in {"1", "2"}:
            invalid("account_type", "この振替形式では普通または当座を指定してください。")
    setting = next((s for s in contracts_by_id(settings).values() if str(s.id) == key), None)
    if not setting:
        invalid("contract_id", "照合済みの契約を選択してください。")
    else:
        cfg = setting.contract_config
        if values["bank_code"] and values["bank_code"] not in cfg["target"]:
            invalid("contract_id", "対象外の金融機関です。利用契約または銀行コードを確認してください。")
        if not in_period(cfg, values["start"]):
            invalid("start", "契約の利用期間内を指定してください。")
        if cfg["end"] and (not values["end"] or values["end"] > cfg["end"]):
            invalid("end", "契約の利用終了月までの年月を指定してください。")
    if setting:
        # Preserve first use from initial enrollment through activation, even after a legacy trial.
        last = next((row for row in reversed(assignments(profile)) if row["start"] <= month), None)
        if setting.contract_config.get("new_code_policy") == "zero":
            values["new_code"] = "0"
        elif not last or str(last["contract_id"]) != key or profile.new_code == "1":
            values["new_code"] = "1"
        elif profile and any(values[k] != (getattr(profile, k) or "") for k in (
                "bank_code", "branch_code", "account_type", "account_number", "account_holder_kana")):
            values["new_code"] = "2"
    return errors


def updated_periods(profile, month, values):
    """Split an existing period at the effective month. Never overwrite adjacent periods."""
    old = active_assignment(profile, month)
    rows = assignments(profile)
    if values["contract_id"]:
        row = {
            "contract_id": int(values["contract_id"]), "customer_number": values["customer_number"],
            "start": values["start"], "end": values["end"],
        }
        if row == old:
            return rows
        if row["start"] < month:
            if not old or old["start"] != row["start"]:
                raise ValueError("過去の適用期間を変更する場合は、対象の請求月から開いてください。")
            # A previously open-ended period may have started years ago. Make the split visible in review.
            values["start"] = row["start"] = month
        if row["end"] and row["end"] < row["start"]:
            raise ValueError("適用終了月は請求月以降を指定してください。未割当にすると前月までの登録が残ります。")
        start = row["start"]
    else:
        row, start = None, month
    updated = []
    for entry in rows:
        if entry == old:
            if entry["end"] and entry["end"] < start:
                updated.append(entry)
            elif entry["start"] < start:
                until = (date.fromisoformat(start + "-01") - timedelta(days=1)).isoformat()[:7]
                updated.append(dict(entry, end=until))
        elif row and (not entry["end"] or entry["end"] >= start) and (not row["end"] or row["end"] >= entry["start"]):
            raise ValueError("他の適用期間と重複しています。登録済みの適用期間を確認してください。")
        else:
            updated.append(entry)
    if row:
        updated.append(row)
    return sorted(updated, key=lambda r: r["start"])


def check_pending(session, cycle, child, profile, values, periods):
    """Use current contracts, claims and account details again at save under the same locks as export."""
    old = _profile_values(profile)
    changed = any(values[k] != old[k] for k in PROFILE_FIELDS if k != "note")
    if (values["start"] > cycle.year_month and active_assignment(profile, cycle.year_month)
            and changed):
        raise ValueError("口座変更は適用開始月の請求画面から行ってください。現在の契約に新しい口座が適用されてしまいます。")
    pending = session.exec(
        select(BillingCycle.year_month, BillingClaim.zengin_export_id, ZenginExport.status)
        .select_from(BillingClaim)
        .join(BillingCycle, BillingCycle.id == BillingClaim.billing_cycle_id)
        .outerjoin(ZenginExport, ZenginExport.id == BillingClaim.zengin_export_id)
        .where(BillingClaim.family_id == child.family_id,
               BillingClaim.payment_method == BillingPaymentMethod.direct_debit,
               BillingClaim.total_amount > 0,
               BillingClaim.status.not_in([BillingClaimStatus.canceled, BillingClaimStatus.exempted]),
               BillingCycle.id != cycle.id)
    )
    for month, export_id, status in pending:
        previous = active_assignment(profile, month)
        after = next((r for r in periods if in_period(r, month)), None)
        old_binding = (previous["contract_id"], previous["customer_number"]) if previous else None
        new_binding = (after["contract_id"], after["customer_number"]) if after else None
        if export_id is not None:
            if old_binding != new_binding or (changed and status == ZenginExportStatus.created):
                raise ValueError(f"{month} の作成済みの請求に影響します。対象月と登録内容を確認してください。")
        elif changed and previous and month < cycle.year_month:
            raise ValueError(f"{month} の振替が未作成です。口座変更の前に以前の月の請求を確認してください。")
    if values["payment_method"] != "direct_debit" or not values["contract_id"]:
        return
    contract_id = int(values["contract_id"])
    if session.exec(select(ZenginExport.id).where(
        ZenginExport.billing_cycle_id == cycle.id, ZenginExport.contract_id == contract_id,
        ZenginExport.status.in_([ZenginExportStatus.created, ZenginExportStatus.submitted,
                                 ZenginExportStatus.result_imported]),
    )).first() is not None and values["start"] <= cycle.year_month:
        raise ValueError("この月の契約はすでに作成済みです。別の月または契約を確認してください。")
    for collection in session.exec(select(FamilyBillingProfile.debit_contracts).where(
            FamilyBillingProfile.family_id != child.family_id,
            FamilyBillingProfile.debit_contracts.is_not(None))):
        for item in collection if isinstance(collection, list) else []:
            if (isinstance(item, dict) and item.get("contract_id") == contract_id
                    and item.get("customer_number") == values["customer_number"]
                    and (not valid_month(item.get("end")) or item["end"] >= values["start"])
                    and (not values["end"] or not valid_month(item.get("start")) or item["start"] <= values["end"])):
                raise ValueError("この契約では同じ期間に顧客番号が重複します。番号を確認してください。")


def save_profile(session: Session, actor, child, cycle, claim, profile, values, periods):
    before = _profile_values(profile)
    if not profile:
        profile = FamilyBillingProfile(
            family_id=child.family_id, customer_number=create_customer_number("000", child.family_id),
        )
    changed = [k for k in PROFILE_FIELDS if before[k] != values[k]]
    if periods != profile.debit_contracts:
        changed.append("debit_contracts")
    profile.payment_method = BillingPaymentMethod[values["payment_method"]]
    profile.direct_debit_status = DirectDebitStatus(values["direct_debit_status"])
    for k in ACCOUNT_FIELDS:
        setattr(profile, k, values[k] or None)
    profile.mandate_received_on = date.fromisoformat(values["mandate_received_on"]) if values["mandate_received_on"] else None
    profile.note = values["note"] or None
    profile.new_code = values["new_code"]
    profile.debit_contracts = periods
    if "new_code" in changed:
        profile.new_code_consumed_by_export_id = None
    profile.updated_at = utc_now()
    session.add(profile)
    if claim and claim.payment_method != profile.payment_method:
        claim.payment_method = profile.payment_method
        claim.updated_at = utc_now()
        changed.append("claim_payment_method")
    if claim and cycle.status == BillingCycleStatus.exported:
        # Confirming cash can clear a mismatch even if the claim itself already said cash.
        session.flush()
        claims = session.exec(select(BillingClaim).where(BillingClaim.billing_cycle_id == cycle.id))
        if results_complete(session, cycle, claims):
            cycle.status = BillingCycleStatus.result_imported
            cycle.updated_at = utc_now()
    if changed:
        session.add(FamilyBillingProfileChangeLog(
            family_id=child.family_id, child_id=child.id, billing_cycle_id=cycle.id,
            changed_fields=changed, changed_by_user_id=actor.id, changed_by_name_snapshot=actor.display_name,
        ))
