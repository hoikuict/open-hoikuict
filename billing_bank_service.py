"""Validation and verification shared by the billing forms and every Zengin output path."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import update
from sqlmodel import Session, select

from models import BillingSetting, FamilyBillingProfile
from time_utils import utc_now


ZENGIN_C_ALLOWED_RE = re.compile(r"[0-9A-Z .,/()｢｣ｱ-ﾝﾞﾟ-]*")
# Only used to check the original bytes of a file already submitted before this change.
RECEIPT_C_RE = re.compile(r"[0-9A-Z .,/()｢｣ｱ-ﾝﾞﾟｦｧｨｩｪｫｬｭｮｯｰ｡､･-]*")
_KANA_FIX = str.maketrans("ｦｧｨｩｪｫｬｭｮｯｰ｡､･", "ｵｱｲｳｴｵﾔﾕﾖﾂ-.,.")


def kana_issue(value: str, limit: int, *, suggest: bool = False) -> str:
    """Only authorized input forms may echo a candidate. Never normalize a saved name silently."""
    if not ZENGIN_C_ALLOWED_RE.fullmatch(value):
        candidate = value.translate(_KANA_FIX)
        if suggest and len(candidate) <= limit and ZENGIN_C_ALLOWED_RE.fullmatch(candidate):
            return f"全銀形式では使えない文字があります。変換候補「{candidate}」を届出内容と照合してください。"
        return "半角カナの大文字・英大文字・数字・空白・許可記号を使ってください。例　ｼｮ→ｼﾖ、ｯ→ﾂ、ｰ→-、ｦ→ｵ"
    if len(value) > limit:
        return f"半角{limit}バイト以内で入力してください。"
    return ""


@dataclass(frozen=True)
class BankField:
    key: str
    label: str
    hint: str = ""
    digits: int | None = None
    choices: dict[str, str] | None = None
    required: bool = True
    wide: bool = False
    byte_limit: int | None = None
    input_type: str = "text"


BANK_FIELDS = (
    BankField("facility_name", "園名", "請求の管理に使う園名です。全銀データには下の委託者名を使います。", wide=True),
    BankField("collector_code", "委託者コード", "金融機関が指定した半角10桁", digits=10),
    BankField("collector_name_kana", "委託者名カナ", "銀行に届け出た名義。半角40バイト以内", byte_limit=40),
    BankField("customer_number_facility_code", "顧客番号用の施設コード",
              "半角3桁。新しく家族の顧客番号を作るときに使います。", digits=3, wide=True),
    BankField("withdrawal_bank_code", "銀行コード", "半角4桁", digits=4),
    BankField("withdrawal_bank_name_kana", "銀行名カナ", "半角15バイト以内", required=False, byte_limit=15),
    BankField("withdrawal_branch_code", "支店コード", "半角3桁", digits=3),
    BankField("withdrawal_branch_name_kana", "支店名カナ", "半角15バイト以内", required=False, byte_limit=15),
    BankField("collector_account_type", "預金種目", choices={"1": "1　普通", "2": "2　当座"}),
    BankField("collector_account_number", "園の口座番号", "先頭の0を含む半角7桁", digits=7),
    BankField("line_separator", "改行", choices={"CRLF": "CRLF（改行あり）", "NONE": "NONE（改行なし）"}),
)

CONTRACT_FIELDS = (
    BankField("title", "契約名", "家族口座の担当者に表示されます。口座番号は含めないでください。"),
    BankField("provider", "提出先", "金融機関名または収納代行会社名"),
    BankField("service", "サービス", choices={"bank": "金融機関との直接契約", "agency": "収納代行"}),
    BankField("format", "ファイル仕様", choices={"zengin": "全銀形式（120バイト）", "unsupported": "独自CSV（未対応）"}),
    BankField("new_code_policy", "新規コードの指定", "同じ銀行でもサービスにより異なります。契約資料を確認してください。",
              choices={"standard": "初回 1 ／ 変更 2 ／ その他 0", "zero": "常に 0"}, wide=True),
    BankField("target", "対象金融機関のコード", "半角4桁。複数ある場合は半角カンマで区切ります。", wide=True),
    BankField("start", "利用開始月", input_type="month"),
    BankField("end", "利用終了月", "終了月も含みます。", required=False, input_type="month"),
    BankField("year_month", "請求月", "振替日と提出期限は請求月ごとに登録します。", wide=True, input_type="month"),
    BankField("date", "振替日", "契約先が指定する実際の振替日", input_type="date"),
    BankField("deadline", "提出期限", "締切時刻は契約先へ確認してください。", input_type="date"),
)

# Codes for actual banks, branches and the customer-number prefix are not test markers.
_TEST_VALUES = {
    "facility_name": {"OPEN-HOIKUICT テスト園", "テスト園"},
    "collector_code": {"1234567890"},
    "collector_name_kana": {"HOIKU"},
    "withdrawal_bank_name_kana": {"BANK"},
    "withdrawal_branch_name_kana": {"BRANCH"},
    "collector_account_number": {"1234567"},
}
_FAMILY_TEST_VALUES = {
    "account_number": {"7654321"},
    "account_holder_kana": {"TANAKA TARO"},
    "bank_name_kana": {"BANK"},
    "branch_name_kana": {"BRANCH"},
}


def _value(source, key):
    return source.get(key) if isinstance(source, dict) else getattr(source, key, None)


def _normalized(value) -> str:
    return " ".join(str(value or "").upper().split())


def family_test_issue(profile: FamilyBillingProfile | dict) -> str:
    # The renderer zero-pads short family account numbers before submission.
    number = str(_value(profile, "account_number") or "").zfill(7)
    sample_pair = (number, _normalized(_value(profile, "account_holder_kana")))
    if sample_pair in (
        ("0426730", "ｻｸﾗｲ ﾊﾅ"), ("0426731", "ｵｶﾞﾜ ﾊﾙ"), ("0426732", "ﾓﾘ ｱｵｲ"),
    ) or any(_normalized(_value(profile, key)) in samples for key, samples in _FAMILY_TEST_VALUES.items()):
        return "対象の家族口座にテスト値があります。口座情報管理で確認してください。"
    return ""


def list_billing_settings(session: Session, *, lock: bool = False) -> list[BillingSetting]:
    query = select(BillingSetting).order_by(BillingSetting.id).execution_options(populate_existing=True)
    if lock:
        if session.get_bind().dialect.name == "sqlite":
            # Serialize the first insert as well as edits. SQLite ignores SELECT FOR UPDATE.
            session.execute(
                update(BillingSetting).values(updated_at=BillingSetting.updated_at)
                .execution_options(synchronize_session=False)
            )
        else:
            query = query.with_for_update()
    return list(session.exec(query))


def has_contracts(settings: list[BillingSetting]) -> bool:
    return any(row.contract_config is not None for row in settings)


def get_billing_setting(session: Session, *, lock: bool = False) -> BillingSetting | None:
    """Legacy one-setting workflow. Never pick an arbitrary record if ambiguous."""
    rows = list_billing_settings(session, lock=lock)
    return rows[0] if len(rows) == 1 else None


def bank_values(setting: BillingSetting | dict | None) -> dict[str, str]:
    if setting is None:
        return {field.key: "CRLF" if field.key == "line_separator" else "" for field in BANK_FIELDS}
    return {field.key: _value(setting, field.key) or "" for field in BANK_FIELDS}


def validate_bank_fields(values: dict, allowed: list[str] | None = None, *, receipt=False) -> dict[str, str]:
    errors = {}
    for field in BANK_FIELDS:
        key = field.key
        value = values.get(key, "")
        if not isinstance(value, str) or value != value.strip() or any(ord(c) < 32 for c in value):
            errors[key] = "先頭・末尾の空白や制御文字を取り除いてください。"
        elif not value:
            if field.required:
                errors[key] = "選択してください。" if field.choices else "入力してください。"
        elif _normalized(value) in _TEST_VALUES.get(key, ()):
            errors[key] = "初期テスト値です。" + (
                "契約内容に合わせて変更してください。" if field.required else "正しい値に変更するか空欄にしてください。"
            )
        elif field.digits and (len(value) != field.digits or not value.isascii() or not value.isdigit()):
            errors[key] = f"半角数字{field.digits}桁で入力してください。"
        elif field.byte_limit:
            if receipt and RECEIPT_C_RE.fullmatch(value) and len(value) <= field.byte_limit:
                continue
            if issue := kana_issue(value, field.byte_limit, suggest=True):
                errors[key] = issue
        elif field.choices and value not in field.choices:
            errors[key] = "選択肢を確認してください。"
        elif key == "collector_account_type" and allowed is not None and (
            not isinstance(allowed, list) or value not in allowed
        ):
            errors[key] = "この預金種目は金融機関の設定で許可されていません。"

    # The example provided with the standalone prototype is also fictitious.
    code, number = values.get("collector_code"), values.get("collector_account_number")
    if ((code == "0742186395" and number == "0035824") or
            (isinstance(code, str) and code.startswith("85000000") and number in ("0200681", "0200682"))):
        errors["collector_code"] = "モックのテスト値です。銀行との契約内容を入力してください。"
    return errors


def valid_month(value: str) -> bool:
    return (isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value))
            and not value.startswith("0000"))


def _schedule_errors(month: str, slot: dict) -> dict[str, str]:
    errors = {}
    if not valid_month(month):
        errors["year_month"] = "請求月を指定してください。"
    for key in ("date", "deadline"):
        value = slot.get(key)
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except (TypeError, ValueError):
            errors[key] = "正しい日付を指定してください。"
    if not errors and slot["deadline"] > slot["date"]:
        errors["deadline"] = "提出期限は振替日以前にしてください。"
    return errors


def _contract_errors(config: dict) -> dict[str, str]:
    errors = {}
    for key in ("title", "provider"):
        value = config.get(key)
        if (not isinstance(value, str) or value.strip() != value or not 1 <= len(value) <= 100
                or not value.replace("　", " ").isprintable()):
            errors[key] = "前後の空白と制御文字を除き、100文字以内で入力してください。"
    if config.get("service") not in ("bank", "agency"):
        errors["service"] = "契約先のサービスを選択してください。"
    if config.get("format") != "zengin":
        errors["format"] = "このファイル仕様は未対応です。契約先が全銀形式を受け付ける場合のみ登録できます。"
    if config.get("new_code_policy", "standard") not in ("standard", "zero"):
        errors["new_code_policy"] = "新規コードの指定を確認してください。"
    target = config.get("target")
    if (not isinstance(target, list) or not target
            or any(not isinstance(code, str) or not re.fullmatch(r"[0-9]{4}", code) for code in target)):
        errors["target"] = "対象金融機関のコードを半角数字4桁で入力してください。"
    elif len(set(target)) != len(target):
        errors["target"] = "同じ金融機関コードが重複しています。"
    if not valid_month(config.get("start")):
        errors["start"] = "利用開始月を指定してください。"
    if config.get("end") != "":
        if not valid_month(config.get("end")):
            errors["end"] = "利用終了月を確認してください。"
        elif "start" not in errors and config["end"] < config["start"]:
            errors["end"] = "利用開始月以降を指定してください。"
    return errors


def contract_config_issue(config: dict) -> str:
    """Recheck the stored rules everywhere, including archived headers."""
    if not isinstance(config, dict):
        return "振替契約の登録内容を確認してください。"
    errors = _contract_errors(config)
    if errors:
        return next(iter(errors.values()))
    schedules = config.get("schedules")
    if not isinstance(schedules, dict) or not schedules:
        return "請求月ごとの日程が未登録です。"
    for month, slot in schedules.items():
        if not isinstance(slot, dict) or _schedule_errors(month, slot):
            return "振替日と提出期限の設定を確認してください。"
    return ""


def settlement_identity(setting: BillingSetting | dict) -> tuple:
    """The receiving party identified by the bank file, independent of its display name."""
    return tuple(_value(setting, k) for k in (
        "collector_code", "withdrawal_bank_code", "withdrawal_branch_code",
        "collector_account_type", "collector_account_number",
    ))


def prepare_contract(values: dict[str, str], settings: list[BillingSetting],
                     current: BillingSetting | None) -> tuple[dict, dict[str, str]]:
    """Merge just the displayed month. Never accept hidden schedules from the browser."""
    previous = current.contract_config if current else None
    schedules = previous.get("schedules") if isinstance(previous, dict) else None
    month = values["year_month"]
    slot = {"date": values["date"], "deadline": values["deadline"]}
    config = {
        **{k: values[k] for k in ("title", "provider", "service", "format", "start", "end")},
        "target": [part.strip() for part in values["target"].split(",")],
        "schedules": {**(schedules if isinstance(schedules, dict) else {}), month: slot},
    }
    config["new_code_policy"] = values.get("new_code_policy", "")
    errors = {**_contract_errors(config), **_schedule_errors(month, slot)}
    if "date" not in errors and any(
        key != month and isinstance(entry, dict) and entry.get("date") == slot["date"]
        for key, entry in config["schedules"].items()
    ):
        errors["date"] = "別の請求月の振替日と重複しています。請求月と日程を確認してください。"
    for other in settings:
        if current is other or not isinstance(other.contract_config, dict):
            continue
        other_config = other.contract_config
        if _normalized(other_config.get("title")) == _normalized(config["title"]):
            errors["title"] = "すでに登録済みの契約名です。別の名前を指定してください。"
        if (other.collector_code == values["collector_code"]
                and _normalized(other_config.get("provider")) == _normalized(config["provider"])):
            errors["collector_code"] = "同じ提出先にこの委託者コードを登録済みです。"
        if settlement_identity(other) == settlement_identity(values):
            errors.setdefault("collector_code", "同じ委託者コードと入金口座の契約が登録されています。")
    return config, errors


def _utc_text(value: datetime | str) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError("確認日時が不正です")
    if value.tzinfo:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat(timespec="microseconds")


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _verified_digest(setting: BillingSetting | dict) -> str:
    # SQLAlchemy returns SQLite UTC timestamps without a zone; snapshots carry ISO text.
    parts = [
        bank_values(setting), _value(setting, "file_encoding"), _value(setting, "code_type"),
        _value(setting, "collector_account_type_allowed_values"),
        _value(setting, "verified_by"), _utc_text(_value(setting, "verified_at")),
    ]
    # Keep pre-contract verifications reproducible, including archived snapshots.
    config = _value(setting, "contract_config")
    if config is not None:
        parts.append(config)
    return digest(parts)


def _content_issue(setting: BillingSetting | dict, *, receipt=False) -> str:
    if isinstance(setting, dict) and any(not isinstance(setting.get(f.key), str) for f in BANK_FIELDS):
        return "作成時の園設定を確認できません。"
    allowed = _value(setting, "collector_account_type_allowed_values")
    if not isinstance(allowed, list) or not all(isinstance(item, str) for item in allowed):
        return "園口座の預金種目の設定を確認してください。"
    errors = validate_bank_fields(bank_values(setting), allowed, receipt=receipt)
    if any("テスト値" in error for error in errors.values()):
        return "園の設定にテスト値が残っています。"
    if errors or _value(setting, "file_encoding") != "cp932" or _value(setting, "code_type") != "0":
        return "園の設定に入力不備があります。"
    config = _value(setting, "contract_config")
    if config is not None:
        return contract_config_issue(config)
    return ""


def setting_issue(setting: BillingSetting | dict | None, *, receipt=False) -> str:
    if setting is None:
        return "園の振替口座が未登録か、設定を一つに特定できません。"
    problem = _content_issue(setting, receipt=receipt)
    if problem:
        return problem
    actor = _value(setting, "verified_by")
    if isinstance(actor, str) and actor.strip() and _value(setting, "verified_at"):
        try:
            if _verified_digest(setting) == _value(setting, "verification_digest"):
                return ""
        except (ValueError, TypeError, OverflowError):
            pass
    return "園の設定が未照合か、照合した内容と一致しません。"


def verify_setting(setting: BillingSetting, actor: str) -> None:
    problem = _content_issue(setting)
    if problem:
        raise ValueError(problem)
    if not actor.strip():
        raise ValueError("照合担当者を確認できません。")
    setting.verified_at = setting.updated_at = utc_now()
    setting.verified_by = actor
    setting.verification_digest = _verified_digest(setting)
