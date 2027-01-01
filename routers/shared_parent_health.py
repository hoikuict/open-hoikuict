from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import and_, case
from sqlmodel import Session, select

from auth import CurrentUser, require_child_record_manager
from database import get_session
from models import Child, ParentAccount, ParentAccountStatus, ParentChildLink, ParentHealthRecord
from parent_health_record_service import HEALTH_HEADERS
from template_utils import create_templates

router = APIRouter(tags=["child_health"])
templates = create_templates()


@router.get("/children/{child_id}/health/parent-records", response_class=HTMLResponse)
def shared_parent_health(
    request: Request,
    child_id: int,
    current_user: CurrentUser,
    session: Session = Depends(get_session),
):
    require_child_record_manager(current_user)
    if not 0 < child_id < 2**63:
        raise HTTPException(404, "園児が見つかりません", headers=HEALTH_HEADERS)
    child = session.exec(
        select(Child.id, Child.last_name, Child.first_name).where(Child.id == child_id)
    ).first()
    if child is None:
        raise HTTPException(404, "園児が見つかりません", headers=HEALTH_HEADERS)

    # 共有対象だけを取得し、保護者の詳細や自分用の項目を職員画面に渡さない。
    record = ParentHealthRecord
    records = session.exec(
        select(
            record.record_type,
            record.kind,
            record.record_date,
            case((record.record_type == "vax", record.dose)).label("dose"),
        )
        .join(ParentChildLink, and_(
            ParentChildLink.child_id == record.child_id,
            ParentChildLink.parent_account_id == record.parent_account_id,
        ))
        .join(ParentAccount, ParentAccount.id == record.parent_account_id)
        .where(
            record.child_id == child_id,
            record.shared.is_(True),
            record.cancelled_at.is_(None),
            record.record_type.in_(("check", "vax")),
            ParentAccount.status == ParentAccountStatus.active,
        )
        .order_by(record.record_date.desc(), record.id.desc())
    ).all()
    return templates.TemplateResponse(
        request,
        "health/shared_parent_health.html",
        {"current_user": current_user, "private_health": True, "child": child, "records": records},
        headers=HEALTH_HEADERS,
    )
