import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from auth import StaffUser, get_current_staff_user
from csrf import verify_csrf
from database import get_session
from models import User
from sidebar_preferences import PreferenceConflict, read_preference, save_preference

router = APIRouter(prefix='/api/staff/sidebar-preferences', tags=['staff-sidebar'], dependencies=[Depends(verify_csrf)])
logger = logging.getLogger(__name__)
NO_STORE = {'Cache-Control': 'no-store'}


class PreferenceInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    user_id: UUID
    version: StrictInt = Field(ge=0)
    order: list[StrictStr] = Field(max_length=128)
    hidden: list[StrictStr] = Field(max_length=128)
    custom: StrictBool


def live_user(session: Session, principal: StaffUser) -> User:
    user = session.get(User, principal.user_id) if principal.user_id else None
    if user is None or not user.is_active:
        raise HTTPException(401, '職員ログインが必要です', headers=NO_STORE)
    return user


def _extra_link(request: Request):
    link = (getattr(request.app.state, 'facility_ui', None) or {}).get('sidebar_link')
    return {'id': link['id'], 'visible': link['visible'](request)} if link else None


@router.get('')
def get_preferences(request: Request, session: Session = Depends(get_session), principal: StaffUser = Depends(get_current_staff_user)):
    try:
        return JSONResponse(read_preference(session, live_user(session, principal), link=_extra_link(request)), headers=NO_STORE)
    except SQLAlchemyError:
        logger.exception('Failed to read personal sidebar preferences')
        raise HTTPException(503, 'メニュー設定を読み込めませんでした。もう一度お試しください。', headers=NO_STORE)


@router.put('')
def put_preferences(request: Request, payload: PreferenceInput, session: Session = Depends(get_session), principal: StaffUser = Depends(get_current_staff_user)):
    try:
        user = live_user(session, principal)
        if payload.user_id != user.id:
            raise HTTPException(409, {'code': 'user_changed', 'message': 'ログイン中の職員が切り替わりました。入力内容を控え、画面を再読み込みしてください。'}, headers=NO_STORE)
        result = save_preference(session, user, order=payload.order, hidden=payload.hidden,
                                 custom=payload.custom, version=payload.version, link=_extra_link(request))
        return JSONResponse(result, headers=NO_STORE)
    except PreferenceConflict:
        raise HTTPException(409, {'code': 'conflict', 'message': '別の画面で設定が変更されました。最新の設定を読み込んでから、もう一度編集してください。'}, headers=NO_STORE)
    except ValueError as exc:
        raise HTTPException(409, {'code': 'catalog_changed', 'message': str(exc)}, headers=NO_STORE)
    except SQLAlchemyError:
        session.rollback()
        logger.exception('Failed to save personal sidebar preferences')
        raise HTTPException(503, '保存できませんでした。編集内容を残して、もう一度お試しください。', headers=NO_STORE)
