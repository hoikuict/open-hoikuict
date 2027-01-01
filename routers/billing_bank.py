"""Administrator-only, two-step editing of receiving accounts and debit contracts."""
from __future__ import annotations

import hmac
import os
import secrets
from time import time
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from auth import (
    LOCAL_STAFF_SESSION_COOKIE, PRODUCTION_STAFF_SESSION_COOKIE,
    get_current_staff_user, require_admin,
)
from billing_bank_service import (
    BANK_FIELDS, CONTRACT_FIELDS, bank_values, digest, has_contracts, list_billing_settings,
    prepare_contract, setting_issue, valid_month, validate_bank_fields, verify_setting,
)
from database import get_session
from models import (
    BillingCycle, BillingSetting, BillingSettingChangeLog, FamilyBillingProfile,
    ZenginExport, ZenginExportStatus,
)
from template_utils import create_templates
from time_utils import format_jst_datetime, local_today

router = APIRouter(prefix="/bank-setting")
templates = create_templates()
_LOCAL_KEY = secrets.token_bytes(32)
BANK_PAGE_HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                               "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}
_CHANGED = "別の画面で設定が変更されました。最新の設定と見比べ、もう一度内容を確認してください。"
_CONTRACTS = "/billing/bank-setting/contracts"
_LOCKED = "未提出の作成済みデータがあります。提出状況を確認し、未提出分を取り消すか、提出済みの分を記録してから変更してください。"


def _version(setting, *, contract=False):
    row = None if setting is None else [
        setting.id, bank_values(setting), setting.collector_account_type_allowed_values,
        setting.code_type, setting.file_encoding, str(setting.updated_at),
        setting.verification_digest, str(setting.verified_at), setting.verified_by, setting.contract_config,
    ]
    return digest(["contract" if contract else "legacy", row])


def _sign_review(request, user, version, values, issued):
    # No bank details in cookies, URLs or the review token. Bind the exact fields to this sign-in.
    cookie = (request.cookies.get(PRODUCTION_STAFF_SESSION_COOKIE)
              or request.cookies.get(LOCAL_STAFF_SESSION_COOKIE, ""))
    binding = digest(["billing-bank-review-v1", issued, user.staff_id, user.name, cookie,
                      getattr(request.state, "csrf_token", ""), version, values])
    key = os.environ.get("HOIKUICT_SECRET_KEY", "").encode() or _LOCAL_KEY
    return f"{issued}." + hmac.digest(key, binding.encode(), "sha256").hex()


def _valid_review(request, user, version, values, token):
    if not isinstance(token, str) or not token.isascii() or len(token) > 100:
        return False
    try:
        issued = int(token.partition(".")[0])
    except ValueError:
        return False
    return (0 <= time() - issued <= 1800
            and hmac.compare_digest(token, _sign_review(request, user, version, values, issued)))


def _current_month(request, session):
    selected = request.query_params.get("year_month")
    if valid_month(selected):
        return selected
    latest = session.exec(select(BillingCycle.year_month).order_by(BillingCycle.year_month.desc()).limit(1)).first()
    return latest if valid_month(latest) else local_today().isoformat()[:7]


def _find_contract(settings, key):
    if key == "new":
        return None
    for row in settings:
        if str(row.id) == key:
            return row
    raise HTTPException(404, "振替契約が見つかりません。")


def _contract_values(setting, month):
    config = setting.contract_config if setting and isinstance(setting.contract_config, dict) else {}
    schedules = config.get("schedules")
    slot = schedules.get(month) if isinstance(schedules, dict) else None
    target = config.get("target")
    slot = slot if isinstance(slot, dict) else {}
    return {
        **bank_values(setting),
        **{key: str(config.get(key) or "") for key in ("title", "provider", "service", "start", "end")},
        "format": str(config.get("format", "zengin")),
        "new_code_policy": str(config.get("new_code_policy", "")),
        "target": ",".join(str(code) for code in target) if isinstance(target, list) else "",
        "year_month": month,
        "date": str(slot.get("date") or ""),
        "deadline": str(slot.get("deadline") or ""),
    }


def _active_counts(session, month):
    counts = {}
    for assignments in session.exec(select(FamilyBillingProfile.debit_contracts)):
        if not isinstance(assignments, list):
            continue
        ids = {
            row["contract_id"] for row in assignments
            if isinstance(row, dict) and isinstance(row.get("contract_id"), int)
            and valid_month(row.get("start")) and row["start"] <= month
            and (not row.get("end") or (valid_month(row["end"]) and row["end"] >= month))
        }
        for key in ids:
            counts[key] = counts.get(key, 0) + 1
    return counts


def _unsubmitted(session):
    return set(session.exec(select(ZenginExport.contract_id).where(
        ZenginExport.status == ZenginExportStatus.created
    )))


def _locked(setting, pending):
    # Switching to contract mode also changes how unassigned legacy exports would be handled.
    return None in pending or (setting is not None and setting.id in pending)


@router.get("/contracts")
def contract_list(request: Request, session: Session = Depends(get_session),
                  current_user=Depends(get_current_staff_user)):
    require_admin(current_user)
    month = _current_month(request, session)
    cycle_id = session.exec(select(BillingCycle.id).where(BillingCycle.year_month == month)).first()
    pending = _unsubmitted(session)
    counts = _active_counts(session, month)
    rows = []
    for setting in list_billing_settings(session):
        values = _contract_values(setting, month)
        issue = setting_issue(setting)
        if setting.contract_config is None:
            state = "契約未登録"
        elif issue:
            state = "要確認"
        elif values["start"] > month or (values["end"] and month > values["end"]):
            state = "期間外"
        elif not values["date"]:
            state = "日程未登録"
        else:
            state = "照合済み"
        rows.append({"id": setting.id, "values": values, "state": state, "locked": _locked(setting, pending),
                     "count": counts.get(setting.id, 0)})
    return templates.TemplateResponse(request, "billing/contracts.html", {
        "current_user": current_user, "private_billing": True, "rows": rows, "year_month": month, "cycle_id": cycle_id,
        "message": request.query_params.get("message", ""), "legacy_pending": None in pending,
        "lock_message": _LOCKED,
    }, headers=BANK_PAGE_HEADERS)


def _screen(request, session, user, setting, *, values=None, errors=None, review=False, error="", status=200,
            contract=False, locked=False):
    fields = CONTRACT_FIELDS + BANK_FIELDS if contract else BANK_FIELDS
    month = values.get("year_month") if values else None
    if contract and not valid_month(month):
        month = _current_month(request, session)
    original = _contract_values(setting, month) if contract else bank_values(setting)
    values = original if values is None else values
    version = _version(setting, contract=contract)
    labels = {field.key: field.label for field in fields}
    labels.update(file_encoding="文字コード", code_type="コード区分")
    changes = []
    if setting:
        logs = session.exec(
            select(BillingSettingChangeLog).where(BillingSettingChangeLog.setting_id == setting.id)
            .order_by(BillingSettingChangeLog.id.desc()).limit(5)
        ).all()
        for log in logs:
            items = "、".join(labels[k] for k in log.changed_fields if k in labels) or "照合のみ"
            changes.append(f"{format_jst_datetime(log.changed_at)}　{log.changed_by_name_snapshot}　{items}")
    action_url = f"{_CONTRACTS}/{setting.id if setting else 'new'}" if contract else "/billing/bank-setting"
    back_url = "/billing/"
    if contract:
        back_url = f"{_CONTRACTS}?year_month={month}"
        if setting:
            back_url += f"#contract-{setting.id}"
    schedules = (setting.contract_config.get("schedules")
                 if contract and setting and isinstance(setting.contract_config, dict) else None)
    issue = setting_issue(setting)
    if contract and setting is None:
        issue = "この振替契約はまだ登録されていません。"
    elif contract and setting.contract_config is None:
        issue = "従来の園口座設定です。振替契約の情報と日程を追加してください。"
    return templates.TemplateResponse(
        request, "billing/bank_setting.html", {
            "current_user": user, "private_billing": True,
            "review": review, "fields": fields, "values": values, "original": original,
            "contract": contract, "locked": locked, "action_url": action_url,
            "back_url": back_url,
            "active_count": _active_counts(session, month).get(setting.id, 0) if contract and setting else 0,
            "schedules": schedules if isinstance(schedules, dict) else {},
            "original_encoding": setting.file_encoding if setting else "",
            "original_code_type": setting.code_type if setting else "",
            "errors": errors or {}, "error": error, "setting_issue": issue,
            "has_setting": setting is not None, "previous_changes": changes, "version": version,
            "csrf_token": getattr(request.state, "csrf_token", ""),
            "review_token": _sign_review(request, user, version, values, int(time())) if review else "",
        }, status_code=status, headers=BANK_PAGE_HEADERS,
    )


@router.get("")
@router.get("/contracts/{contract_key}")
def edit_bank_setting(request: Request, session: Session = Depends(get_session),
                      current_user=Depends(get_current_staff_user)):
    require_admin(current_user)
    settings = list_billing_settings(session)
    key = request.path_params.get("contract_key")
    if key is not None:
        setting = _find_contract(settings, key)
        locked = _locked(setting, _unsubmitted(session))
        errors = validate_bank_fields(bank_values(setting), setting.collector_account_type_allowed_values) if setting else {}
        return _screen(request, session, current_user, setting, errors=errors, contract=True,
                       locked=locked, error=_LOCKED if locked else "")
    if has_contracts(settings):
        return RedirectResponse(_CONTRACTS, status_code=303, headers=BANK_PAGE_HEADERS)
    setting = settings[0] if len(settings) == 1 else None
    errors = validate_bank_fields(bank_values(setting), setting.collector_account_type_allowed_values) if setting else {}
    return _screen(request, session, current_user, setting, errors=errors)


async def _form(request: Request):
    return await request.form()


@router.post("/review")
@router.post("/modify")
@router.post("/save")
@router.post("/contracts/{contract_key}/review")
@router.post("/contracts/{contract_key}/modify")
@router.post("/contracts/{contract_key}/save")
def update_bank_setting(request: Request, session: Session = Depends(get_session),
                        current_user=Depends(get_current_staff_user), form=Depends(_form)):
    require_admin(current_user)
    action = request.url.path.rsplit("/", 1)[-1]
    key = request.path_params.get("contract_key")
    contract = key is not None
    fields = CONTRACT_FIELDS + BANK_FIELDS if contract else BANK_FIELDS
    values = {field.key: str(form.get(field.key, "")) for field in fields}
    settings = list_billing_settings(session, lock=action == "save")
    setting = _find_contract(settings, key) if contract else (settings[0] if len(settings) == 1 else None)
    version = _version(setting, contract=contract)

    def respond(**options):
        return _screen(request, session, current_user, setting, values=values, contract=contract, **options)

    if contract and _locked(setting, _unsubmitted(session)):
        return respond(error=_LOCKED, locked=True, status=409)
    if not contract and has_contracts(settings):
        raise HTTPException(409, "振替契約が登録されています。振替契約の一覧から編集してください。")
    if not contract and len(settings) > 1:
        return respond(error="園の設定が複数あります。登録を中止し、管理担当者に確認してください。", status=409)
    if form.get("version") != version:
        return respond(error=_CHANGED, status=409)
    if action == "modify":
        return respond()
    errors = validate_bank_fields(values, setting.collector_account_type_allowed_values if setting else None)
    if contract:
        config, contract_errors = prepare_contract(values, settings, setting)
        errors.update(contract_errors)
    if errors:
        return respond(errors=errors, error="入力内容を確認してください。", status=400)
    if action == "review":
        return respond(review=True)
    if not _valid_review(request, current_user, version, values, form.get("review_token")):
        return respond(error="確認後に内容が変わったか、確認の有効期限が切れました。もう一度内容を確認してください。", status=409)
    if form.get("verified") != "1":
        return respond(review=True, error="銀行との契約内容を照合し、確認欄にチェックしてください。", status=400)

    original = _contract_values(setting, values["year_month"]) if contract else bank_values(setting)
    changed = [k for k in values if not setting or values[k] != original[k]]
    try:
        # Two insertions starting from the same locked set must never silently duplicate a contract.
        target = setting if setting is not None else BillingSetting(id=(settings[-1].id + 1 if settings else 1))
        if contract:
            target.contract_config = config
        for field in BANK_FIELDS:
            setattr(target, field.key, values[field.key] or None)
        for key, fixed in (("file_encoding", "cp932"), ("code_type", "0")):
            if getattr(target, key) != fixed:
                changed.append(key)
                setattr(target, key, fixed)
        verify_setting(target, current_user.name)
        session.add(target)
        session.flush()
        target_id = target.id
        session.add(BillingSettingChangeLog(
            setting_id=target.id, changed_fields=changed, changed_at=target.verified_at,
            changed_by_name_snapshot=current_user.name, changed_by_user_id=current_user.user_id,
        ))
        session.commit()
    except IntegrityError:
        session.rollback()
        settings = list_billing_settings(session)
        setting = _find_contract(settings, key) if contract else (settings[0] if len(settings) == 1 else None)
        return respond(error=_CHANGED, status=409)
    except ValueError as exc:
        session.rollback()
        return respond(error=str(exc), status=400)
    except Exception:
        session.rollback()
        raise
    if contract:
        params = urlencode({"year_month": values["year_month"], "message": "振替契約を保存しました。家族口座で利用契約を確認してください。"})
        return RedirectResponse(f"{_CONTRACTS}?{params}#contract-{target_id}", status_code=303, headers=BANK_PAGE_HEADERS)
    message = "園の振替口座を保存しました。過去の出力と家族の顧客番号は変わりません。"
    return RedirectResponse("/billing/?" + urlencode({"message": message}), status_code=303,
                            headers={"Cache-Control": "no-store"})
