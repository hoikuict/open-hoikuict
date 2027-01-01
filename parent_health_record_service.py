"""Parent-entered histories, kept separate from the facility's examinations."""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal

from sqlmodel import Session, select

from models import ParentHealthRecord, ParentHealthRecordEvent
from time_utils import local_today, utc_now


HEALTH_HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                               "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}
KINDS = {
    "check": (
        "1か月児健診", "3〜4か月児健診", "6〜7か月児健診", "9〜10か月児健診", "1歳児健診",
        "1歳6か月児健診", "2歳児健診", "3歳児健診", "4歳児健診", "5歳児健診", "歯科健診", "other",
    ),
    "vax": (
        "五種混合", "小児用肺炎球菌", "B型肝炎", "ロタウイルス", "BCG", "麻しん風しん混合（MR）",
        "水痘（水ぼうそう）", "日本脳炎", "おたふくかぜ", "インフルエンザ", "四種混合", "Hib（ヒブ）",
        "二種混合", "三種混合", "不活化ポリオ", "新型コロナ", "other",
    ),
}
RESULTS = ("健康", "要観察", "要精査", "その他")
PRIVATE_FIELDS = {
    "check": ("result", "height", "weight", "unit", "head", "follow", "place", "memo"),
    "vax": ("product", "lot", "place", "memo"),
}
LIMITS = {
    "other": 60, "height": 8, "weight": 8, "head": 8, "dose": 30, "product": 80,
    "lot": 40, "follow": 300, "place": 80, "memo": 500,
}
DUPLICATE = "同じ日・同じ種類の記録があります。一覧で該当する記録を開き、修正してください。"


def owned_records(parent_id: int, child_id: int):
    return select(ParentHealthRecord).where(
        ParentHealthRecord.parent_account_id == parent_id, ParentHealthRecord.child_id == child_id,
        ParentHealthRecord.cancelled_at.is_(None),
    )


def entry_values(child_id: int, record_type: str, record: ParentHealthRecord | None = None) -> dict:
    values = dict.fromkeys((*PRIVATE_FIELDS[record_type], "date", "kind", "other"), "")
    values.update(id=None, child=child_id, type=record_type, share=False)
    if record_type == "check":
        values["unit"] = "kg"
    else:
        values["dose"] = ""
    if record:
        values.update(
            id=record.id, date=record.record_date.isoformat(), share=record.shared,
            kind="other" if record.is_custom else record.kind, other=record.kind if record.is_custom else "",
        )
        if record_type == "vax":
            values["dose"] = record.dose or ""
        for key in PRIVATE_FIELDS[record_type]:
            if key in record.details:
                values[key] = record.details[key]
    return values


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def name_of(values: dict) -> str:
    return values["other"] if values["kind"] == "other" else values["kind"]


def read_values(child_id: int, record_type: str, record_id: int | None, form) -> dict:
    """Never accept the owner, child, type, record ID or an arbitrary details JSON from the form."""
    values = entry_values(child_id, record_type)
    values["id"] = record_id
    keys = ("kind", "other", "date", *PRIVATE_FIELDS[record_type])
    if record_type == "vax":
        keys += ("dose",)
    for key in keys:
        raw = form.get(key, values[key])
        if isinstance(raw, str):
            values[key] = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    values["share"] = form.get("share") == "yes"
    if values["kind"] != "other":
        values["other"] = ""
    return values


def validate_entry(session: Session, parent_id: int, birth_date: date, values: dict) -> dict[str, str]:
    errors = {}
    check = values["type"] == "check"
    if values["kind"] not in KINDS[values["type"]]:
        errors["kind"] = ("健診" if check else "ワクチン") + "の種類を選んでください。"
    elif values["kind"] == "other" and not _normalized(values["other"]):
        errors["other"] = "名称を入力してください。"
    label = "受診日" if check else "接種日"
    try:
        day = date.fromisoformat(values["date"])
        if day.isoformat() != values["date"]:
            raise ValueError
    except ValueError:
        errors["date"] = label + "を正しく入力してください。"
    else:
        if not birth_date <= day <= local_today():
            errors["date"] = f"{label}は生年月日（{birth_date:%Y年%m月%d日}）から今日までの日付にしてください。"
    for key, limit in LIMITS.items():
        value = values.get(key, "")
        if len(value) > limit:
            errors[key] = f"{limit}文字以内で入力してください。"
        elif "\x00" in value or ("\n" in value and key not in {"memo", "follow"}):
            errors[key] = "使用できない文字が含まれています。"
    if check:
        if values["result"] not in ("", *RESULTS):
            errors["result"] = "手帳に記載された結果を選び直してください。"
        if values["unit"] not in ("kg", "g"):
            errors["weight"] = "体重の単位を選び直してください。"
        for key, digits in (("height", 1), ("weight", 3 if values["unit"] == "kg" else 0), ("head", 1)):
            if not values[key] or key in errors:
                continue
            value = _normalized(values[key])
            if (not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value)
                    or len(value.partition(".")[2]) > digits or len(value) > 8 or Decimal(value) <= 0):
                errors[key] = (f"0より大きい数を小数第{digits}位までで入力してください。"
                               if digits else "g は0より大きい整数で入力してください。")
            else:
                values[key] = value
    if not errors:
        duplicate = owned_records(parent_id, values["child"]).where(
            ParentHealthRecord.record_type == values["type"],
            ParentHealthRecord.record_date == day,
            ParentHealthRecord.active_key == _normalized(name_of(values)),
            ParentHealthRecord.id != values["id"],
        )
        if session.exec(duplicate).first():
            errors["date"] = DUPLICATE
    return errors


def put_entry(session: Session, parent_id: int, values: dict, record: ParentHealthRecord | None,
              submission_id: str) -> ParentHealthRecord:
    now = utc_now()
    if record is None:
        record = ParentHealthRecord(
            parent_account_id=parent_id, child_id=values["child"], record_type=values["type"],
            submission_id=submission_id, created_at=now,
        )
        operation = "create"
    else:
        operation = "update"
        if record.shared != values["share"]:
            operation = "share" if values["share"] else "unshare"
        record.revision += 1
    record.kind = name_of(values)
    record.is_custom = values["kind"] == "other"
    record.active_key = _normalized(record.kind)
    record.record_date = date.fromisoformat(values["date"])
    record.dose = values.get("dose") or None
    record.details = {key: values[key] for key in PRIVATE_FIELDS[record.record_type] if values[key]}
    record.shared = values["share"]
    record.updated_at = now
    session.add(record)
    session.flush()
    _log_change(session, record, operation)
    return record


def cancel_entry(session: Session, record: ParentHealthRecord) -> None:
    record.cancelled_at = record.updated_at = utc_now()
    record.shared = False
    record.active_key = None
    record.revision += 1
    _log_change(session, record, "cancel")


def _log_change(session: Session, record: ParentHealthRecord, operation: str) -> None:
    session.add(ParentHealthRecordEvent(
        record_id=record.id, revision=record.revision, operation=operation,
        shared=record.shared, created_at=record.updated_at,
    ))
