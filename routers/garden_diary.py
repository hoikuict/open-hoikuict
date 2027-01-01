from __future__ import annotations

import calendar
from datetime import date, timedelta
import math
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from auth import get_current_staff_user
from csrf import verify_csrf
from database import get_session
from garden_diary_models import GardenDiary, GardenDiarySettings
from garden_diary_service import Mutation, actor_record, blank, document, mutate, settings
from garden_diary_sources import attendance, calendar_sources, timeline_sources, sign
from garden_diary_weather import get_weather, WeatherUnavailable
from template_utils import create_templates
from time_utils import local_today, utc_now

router = APIRouter(prefix='/garden-diary',tags=['garden_diary'],dependencies=[Depends(verify_csrf)])
templates = create_templates()


def _actor(session,principal,edit=False,admin=False):
    user = actor_record(session,principal)
    if admin and user.staff_role!='admin':
        raise HTTPException(403,'管理者の権限が必要です。')
    if edit and user.staff_role not in ('can_edit','admin'):
        raise HTTPException(403,'編集権限が必要です。')
    return user


def _response(value):
    return JSONResponse(value,headers={'Cache-Control':'no-store'})


def _month(value: str | None) -> date:
    try:
        result = date.fromisoformat((value or local_today().strftime('%Y-%m'))+'-01')
        if not 1940 <= result.year <= 2100:
            raise ValueError
        return result
    except ValueError as exc:
        raise HTTPException(422,'対象月を確認してください。') from exc


@router.get('/')
def page(request: Request, date_value: date | None = Query(None,alias='date'), month: str | None = None,
         session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    user = _actor(session,principal)
    target = date_value or local_today()
    current_month = _month(month or target.strftime('%Y-%m'))
    last = calendar.monthrange(current_month.year,current_month.month)[1]
    end = current_month.replace(day=last)
    rows = session.exec(select(GardenDiary).where(GardenDiary.target_date >= current_month,GardenDiary.target_date <= end)).all()
    records = {r.target_date.isoformat():{'date':r.target_date.isoformat(),'status':r.status,'writer':r.content.get('writer',''),'open':r.content.get('open',True)} for r in rows}
    row = session.get(GardenDiary,target) if date_value else None
    config = settings(session)
    bootstrap = {'today':local_today().isoformat(),'date':target.isoformat(),'month':current_month.strftime('%Y-%m'),
                 'previousMonth':(current_month-timedelta(days=1)).strftime('%Y-%m'),
                 'nextMonth':(end+timedelta(days=1)).strftime('%Y-%m'),
                 'days':[(current_month+timedelta(days=i)).isoformat() for i in range(last)],'records':records,
                 'view':'edit' if date_value else 'list','document':document(session,row,user) if row else blank(session,target,user),
                 'user':{'name':user.display_name,'id':str(user.id),'canEdit':user.staff_role in ('can_edit','admin'),'canApprove':user.staff_role=='admin'},
                 'weatherConfigured':config.latitude is not None and config.longitude is not None}
    return templates.TemplateResponse(request,'garden_diary/index.html',{'current_user':principal,'bootstrap':bootstrap},
                                      headers={'Cache-Control':'no-store'})


@router.get('/api/{target}')
def read(target: date, session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    user = _actor(session,principal)
    row = session.get(GardenDiary,target)
    return _response(document(session,row,user) if row else blank(session,target,user))


@router.post('/api/{target}')
async def write(target: date, request: Request, session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    user = _actor(session,principal,edit=True)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 4*1024*1024:
            raise HTTPException(413,'日誌が大きすぎるため保存できません。入力内容を確認してください。')
    try:
        payload = Mutation.model_validate_json(data)
    except ValidationError as exc:
        raise HTTPException(422,'入力内容の形式・文字数を確認してください。') from exc
    return _response(mutate(session,target,user,payload))


@router.get('/api/{target}/sources/{kind}')
def sources(target: date, kind: str, session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    user = _actor(session,principal,edit=True)
    if kind=='attendance':
        return _response(attendance(session,target))
    if kind=='plans':
        return _response(calendar_sources(session,user,target))
    if kind=='messages':
        return _response(timeline_sources(session,target,user))
    raise HTTPException(404,'取得対象がありません。')


@router.get('/api/{target}/weather')
def weather(target: date, session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    _actor(session,principal,edit=True)
    config = settings(session)
    try:
        value = get_weather(target,config.latitude,config.longitude,config.weather_hour)
    except WeatherUnavailable as exc:
        raise HTTPException(503,str(exc)) from exc
    return _response(sign(value,target,'weather'))


@router.get('/settings')
def settings_page(request: Request, saved: bool=False, session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    _actor(session,principal,admin=True)
    return templates.TemplateResponse(request,'garden_diary/settings.html',{'current_user':principal,'config':settings(session),'saved':saved,'error':''},headers={'Cache-Control':'no-store'})


@router.post('/settings')
def save_settings(request: Request, facility_name: str=Form(''), latitude: str=Form(''), longitude: str=Form(''),
                  weather_hour: int=Form(9), version: int=Form(...), session: Session=Depends(get_session), principal=Depends(get_current_staff_user)):
    user = _actor(session,principal,admin=True)
    error,lat,lon = '',None,None
    try:
        if bool(latitude.strip()) != bool(longitude.strip()):
            raise ValueError
        lat = float(latitude) if latitude.strip() else None
        lon = float(longitude) if longitude.strip() else None
        if lat is not None and (not math.isfinite(lat) or not math.isfinite(lon) or not -90<=lat<=90 or not -180<=lon<=180):
            raise ValueError
        if not 0 <= weather_hour <= 23 or len(facility_name.strip())>100:
            raise ValueError
    except ValueError:
        error = '園名は100文字以内、緯度は−90〜90、経度は−180〜180、時刻は0〜23時で入力してください。地点は両方空欄にもできます。'
    if error:
        return templates.TemplateResponse(request,'garden_diary/settings.html',{'current_user':principal,'config':{'facility_name':facility_name,'latitude':latitude,'longitude':longitude,'weather_hour':weather_hour,'version':version},'saved':False,'error':error},status_code=422,headers={'Cache-Control':'no-store'})
    row = session.get(GardenDiarySettings,1)
    if (row.version if row else 0) != version:
        raise HTTPException(409,'設定が更新されました。再読込して確認してください。')
    values = dict(facility_name=facility_name.strip(),latitude=lat,longitude=lon,weather_hour=weather_hour,
                  version=version+1,updated_by=str(user.id),updated_at=utc_now())
    try:
        if row is None:
            session.add(GardenDiarySettings(**values))
        else:
            result = session.execute(update(GardenDiarySettings).where(GardenDiarySettings.id==1,GardenDiarySettings.version==version)
                                     .values(**values).execution_options(synchronize_session=False))
            if result.rowcount!=1:
                session.rollback()
                raise HTTPException(409,'設定が更新されました。再読込してください。')
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409,'設定が更新されました。再読込してください。') from exc
    return RedirectResponse('/garden-diary/settings?saved=true',status_code=303,headers={'Cache-Control':'no-store'})
