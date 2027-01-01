"""Explicit notice audiences and the revision shown to the reviewing staff member."""

import hashlib
import json

from fastapi import HTTPException
from sqlmodel import Session, select

from models import Child, Classroom, Notice, NoticeTargetType


def input_error(field: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail={"message": message, "errors": [{"field": field, "message": message}]},
    )


def validate_notice_target(
    session: Session,
    target_type: str,
    classroom_id: str = "",
    child_id: str = "",
    *,
    lock: bool = False,
) -> tuple[NoticeTargetType, str | None]:
    try:
        kind = NoticeTargetType(target_type)
    except ValueError:
        raise input_error("target_type", "配信対象を選択してください。") from None
    if kind == NoticeTargetType.all:
        return kind, None
    is_class = kind == NoticeTargetType.classroom
    raw = (classroom_id if is_class else child_id).strip()
    label, field, model = (
        ("クラス", "target_classroom_id", Classroom)
        if is_class
        else ("園児", "target_child_id", Child)
    )
    if not raw:
        raise input_error(field, f"配信する{label}を選択してください。")
    try:
        target_id = int(raw)
    except ValueError:
        target_id = 0
    query = select(model).where(model.id == target_id)
    if lock:
        query = query.with_for_update()
    if target_id <= 0 or session.exec(query).first() is None:
        raise input_error(
            field, f"選んだ{label}は現在選択できません。別の対象を選び直してください。"
        )
    return kind, str(target_id)


def saved_notice_target(
    session: Session, notice: Notice, *, lock: bool = False
) -> tuple[NoticeTargetType, str | None]:
    if len(notice.targets) != 1:
        raise input_error(
            "target_type",
            "保存されている配信対象が未確定です。下書きで配信対象を選び直してください。",
        )
    target = notice.targets[0]
    if target.target_type == NoticeTargetType.all and target.target_value not in (
        None,
        "",
    ):
        raise input_error(
            "target_type",
            "配信対象の記録が不正です。下書きで配信対象を選び直してください。",
        )
    return validate_notice_target(
        session,
        target.target_type.value,
        target.target_value or "",
        target.target_value or "",
        lock=lock,
    )


def notice_target_summary(session: Session, notice: Notice) -> dict:
    try:
        kind, value = saved_notice_target(session, notice)
    except HTTPException as exc:
        return {
            "valid": False,
            "kind": "invalid",
            "label": "配信対象が未確定です",
            "description": exc.detail["message"],
            "legacy": False,
        }
    if kind == NoticeTargetType.all:
        return {
            "valid": True,
            "kind": "all",
            "label": "全保護者",
            "description": "全保護者へのお知らせです。クラス・園児の限定はありません。",
            "legacy": True,
        }
    if kind == NoticeTargetType.classroom:
        label = f"クラス：{session.get(Classroom, int(value)).name}"
        description = "このクラスの園児に紐づく保護者が対象です。"
    else:
        label = f"園児：{session.get(Child, int(value)).full_name}"
        description = "この園児に紐づく保護者が対象です。"
    return {
        "valid": True,
        "kind": kind.value,
        "label": label,
        "description": description,
        "legacy": False,
    }


def notice_revision(notice: Notice) -> str:
    """Bind a form to the saved content, audience, attachments and workflow state."""
    value = {
        "id": notice.id,
        "title": notice.title,
        "body": notice.body,
        "html": notice.body_html,
        "priority": notice.priority.value,
        "status": notice.status.value,
        "start": notice.publish_start_at.isoformat()
        if notice.publish_start_at
        else None,
        "end": notice.publish_end_at.isoformat() if notice.publish_end_at else None,
        "updated": notice.updated_at.isoformat(),
        "targets": sorted(
            (t.id, t.target_type.value, t.target_value) for t in notice.targets
        ),
        "attachments": sorted(
            (
                a.id,
                a.original_filename,
                a.storage_path,
                a.content_type,
                a.file_size,
                a.is_image,
                a.display_size,
                a.display_order,
            )
            for a in notice.attachments
        ),
    }
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
