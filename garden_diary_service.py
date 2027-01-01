"""Diary validation and atomic, version-checked lifecycle operations."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, select

from garden_diary_models import GardenDiary, GardenDiaryApproval, GardenDiaryAudit, GardenDiarySettings
from garden_diary_sources import attendance, calendar_contexts, verify, verdict
from models import BillingSetting, Event, EventVisibility, Message, User
from time_utils import local_today, utc_now, format_jst_datetime

STAFF_TYPES = ['シフト休み','休暇','早退','遅刻','出張','産休・育休']
EDITABLE = {'draft','returned','revising'}
ACTION_LABELS = {'save':'下書き保存','submit':'確認を依頼','withdraw':'確認依頼を取下げ',
                 'return':'差戻し','approve':'確定','revise':'改訂開始','cancel-revision':'改訂中止',
                 'cancel':'日誌取消','recreate':'取消後に再作成'}


class Value(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(default='',max_length=500)
    time: str = Field(default='',max_length=200)
    location: str = Field(default='',max_length=500)
    body: str = Field(default='',max_length=100000)


class Entry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1,max_length=200)
    source: dict[str,Any] | None = None
    values: Value
    excluded: bool = False


class StaffField(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: str
    none: bool = False
    text: str = Field(default='',max_length=10000)


class SickChild(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(max_length=100)
    className: str = Field(max_length=200)
    name: str = Field(max_length=200)
    diagnosis: str = Field(default='',max_length=1000)
    sourceDiagnosis: str = Field(default='',max_length=1000)
    sourceLabel: str = Field(default='',max_length=500)
    basis: str = Field(default='',max_length=100)


class Body(BaseModel):
    model_config = ConfigDict(extra='forbid')
    facility: str = Field(default='',max_length=100)
    writer: str = Field(max_length=100)
    weather: str = Field(default='',max_length=200)
    weatherSource: dict[str,Any] | None = None
    weatherManual: bool = False
    open: bool = True
    closedReason: str = Field(default='',max_length=2000)
    attendance: list[dict[str,Any]] | None = Field(default=None,max_length=5000)
    attendanceSource: dict[str,Any] | None = None
    attendanceAt: str = ''
    sick: list[SickChild] = Field(default_factory=list,max_length=5000)
    staff: list[StaffField] = Field(min_length=6,max_length=6)
    plans: list[Entry] = Field(default_factory=list,max_length=5000)
    messages: list[Entry] = Field(default_factory=list,max_length=5000)
    plansChecked: bool = False
    messagesChecked: bool = False


class Mutation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['save','submit','withdraw','return','approve','revise','cancel-revision','cancel','recreate']
    version: int = Field(ge=0)
    body: Body | None = None
    reason: str = Field(default='',max_length=2000)


def actor_record(session: Session, principal) -> User:
    user = session.get(User,principal.user_id) if principal.user_id else None
    if user is None or not user.is_active:
        raise HTTPException(403,'有効な職員アカウントでログインしてください。')
    return user


def settings(session: Session) -> GardenDiarySettings:
    value = session.get(GardenDiarySettings,1)
    if value:
        return value
    billing = session.exec(select(BillingSetting)).first()
    return GardenDiarySettings(facility_name=billing.facility_name if billing else '',version=0)


def blank(session: Session, target: date, user: User) -> dict:
    body = Body(facility=settings(session).facility_name, writer=user.display_name,
                staff=[StaffField(type=name) for name in STAFF_TYPES]).model_dump()
    return body | {'date':target.isoformat(),'status':'draft','revision':1,'version':0,
                   'savedAt':'','approver':'','approvedAt':'','history':[],'confirmed':None,'previousVersions':[]}


def document(session: Session, row: GardenDiary, user: User) -> dict:
    approvals = session.exec(select(GardenDiaryApproval).where(GardenDiaryApproval.target_date == row.target_date)
                              .order_by(GardenDiaryApproval.revision)).all()
    approved = next((a for a in approvals if a.revision == row.confirmed_revision),None)
    history = session.exec(select(GardenDiaryAudit).where(GardenDiaryAudit.target_date == row.target_date)
                            .order_by(GardenDiaryAudit.id)).all()
    value = deepcopy(row.content) | {'date':row.target_date.isoformat(),'status':row.status,'revision':row.revision,
           'version':row.version,'savedAt':format_jst_datetime(row.updated_at),
           'approver':approved.actor_name if approved and row.status=='approved' else '',
           'approvedAt':format_jst_datetime(approved.created_at) if approved and row.status=='approved' else '',
           'confirmed':deepcopy(approved.snapshot) if approved else None,
           'previousVersions':[deepcopy(a.snapshot) for a in approvals if a.revision != row.confirmed_revision],
           'history':[{'action':ACTION_LABELS.get(h.action,h.action),'actor':h.actor_name,'actorId':h.actor_id,
                       'at':format_jst_datetime(h.created_at),'reason':h.reason,'revision':h.revision} for h in history]}
    value['canWithdraw'] = row.submitted_by == str(user.id) or user.staff_role=='admin'
    return value


def _known_source(value, previous, target, kind):
    if value == previous and value is not None:
        return
    verify(value,target,kind)


def canonical_body(session: Session, user: User, target: date, body: Body, previous: dict) -> dict:
    result = body.model_dump()
    if [s['type'] for s in result['staff']] != STAFF_TYPES:
        raise HTTPException(422,'職員の勤務区分が正しくありません。')
    for staff in result['staff']:
        if staff['none']:
            staff['text'] = ''
    snapshot = result['attendanceSource']
    if snapshot is None:
        if result['attendance'] is not None or result['sick']:
            raise HTTPException(422,'出欠を取得してください。')
        result['attendanceAt'] = ''
    else:
        _known_source(snapshot,previous.get('attendanceSource'),target,'attendance')
        if result['attendance'] != snapshot['rows']:
            raise HTTPException(422,'出欠の人数・根拠は直接変更できません。出欠確認で修正して再取得してください。')
        result['attendanceAt'] = snapshot['at']
        sick = {r['id']:r for r in snapshot['rows'] if verdict(r)=='sick'}
        if len(result['sick']) != len(sick) or set(sick) != {c['id'] for c in result['sick']}:
            raise HTTPException(422,'病気欠席の人数と一覧が一致していません。出欠を再取得してください。')
        for row in result['sick']:
            original = sick[row['id']]
            row.update(sourceDiagnosis=original['diagnosis'],sourceLabel=original['sourceLabel'],
                       basis='職員確認' if original['staff']!='unknown' else '欠席連絡')
    weather = result['weatherSource']
    if not weather and previous.get('weatherSource'):
        weather = result['weatherSource'] = deepcopy(previous['weatherSource'])
    if weather:
        _known_source(weather,previous.get('weatherSource'),target,'weather')
        result['weatherManual'] = result['weatherManual'] or result['weather'] != weather['label']
    for kind in ('plans','messages'):
        ids = [e['id'] for e in result[kind]]
        if len(set(ids)) != len(ids):
            raise HTTPException(422,'同じ転記元の行が重複しています。')
        old = {e['id']:e for e in previous.get(kind,[])}
        eligible = None
        for entry in result[kind]:
            source = entry['source']
            if source is None:
                if not entry['id'].startswith('manual-') or (entry['id'] in old and old[entry['id']]['source']):
                    raise HTTPException(422,'転記元の指定が正しくありません。')
                continue
            if source.get('id') != entry['id']:
                raise HTTPException(422,'転記元と行の識別情報が一致しません。')
            prior = old.get(entry['id'],{}).get('source')
            _known_source(source,prior,target,kind)
            if source == prior:
                continue
            if kind=='plans':
                if eligible is None:
                    eligible = {str(c.calendar.id) for c in calendar_contexts(session,user)}
                try:
                    event = session.get(Event,UUID(source['eventId']))
                except (ValueError,KeyError):
                    event = None
                if not event or event.is_deleted or str(event.calendar_id) not in eligible or event.visibility != EventVisibility.normal:
                    raise HTTPException(409,'予定の公開範囲・状態が変更されました。再取得してください。')
                override = None
                from models import EventOverride
                from datetime import datetime
                from time_utils import ensure_utc
                override = session.exec(select(EventOverride).where(EventOverride.series_event_id == event.id,
                    EventOverride.original_start_at == ensure_utc(datetime.fromisoformat(source['originalStart'])))).first()
                if override and (override.is_cancelled or override.visibility == EventVisibility.private):
                    raise HTTPException(409,'予定の開催回が変更されました。再取得してください。')
            else:
                try:
                    message = session.get(Message,int(source['id'].split(':')[1]))
                except (ValueError,IndexError):
                    message = None
                if not message or message.is_deleted:
                    raise HTTPException(409,'転記元の投稿が削除されました。再取得してください。')
                if source.get('parentId'):
                    parent = session.get(Message,message.parent_message_id)
                    if (not parent or parent.is_deleted) and source.get('parent') != '元の投稿は削除されています。':
                        raise HTTPException(409,'返信元の投稿が削除されました。再取得してください。')
        # Removing a previously stored row means exclusion, retaining its provenance.
        result[kind].extend(deepcopy(e) | {'excluded':True} for key,e in old.items() if key not in ids)
    return result


def validate_ready(session: Session, target: date, body: dict) -> None:
    errors = []
    latest_rows = attendance(session,target)['rows']
    if target > local_today():
        errors.append('未来日の園日誌は下書きまで保存できます。')
    if not body['writer'].strip():
        errors.append('記録者を記入してください。')
    if not body['facility'].strip():
        errors.append('園名を記入してください。')
    rows = body['attendance']
    if body['open']:
        if rows is None:
            errors.append('園児の出欠を取得してください。')
    else:
        if not body['closedReason'].strip():
            errors.append('休園理由を記入してください。')
        if any(verdict(r)=='present' for r in latest_rows):
            errors.append('出席の記録があるため、休園として確定できません。')
    for staff in body['staff']:
        if not staff['none'] and not staff['text'].strip():
            errors.append(f'職員の「{staff["type"]}」を記入するか「該当なし」にしてください。')
    for kind,label in [('plans','予定'),('messages','伝達事項')]:
        if not body[kind+'Checked']:
            errors.append(f'{label}を取得するか「該当なし」を確認してください。')
        for entry in body[kind]:
            if not entry['excluded'] and not entry['values']['title' if kind=='plans' else 'body'].strip():
                errors.append(f'{label}に空欄の行があります。')
    if errors:
        raise HTTPException(422,'\n'.join(errors))
    if rows is not None and latest_rows != rows:
        raise HTTPException(409,'出欠の元データが更新されています。出欠を再取得してから確認を依頼してください。')


def mutate(session: Session, target: date, user: User, payload: Mutation) -> dict:
    if user.staff_role not in ('can_edit','admin'):
        raise HTTPException(403,'編集権限が必要です。')
    row = session.get(GardenDiary,target)
    if (row.version if row else 0) != payload.version:
        raise HTTPException(409,'別の画面で園日誌が更新されました。入力はこの画面に残っています。内容を控えてから再読込してください。')
    action, reason = payload.action, payload.reason.strip()
    if row is None and action not in ('save','submit'):
        raise HTTPException(409,'保存済みの園日誌がありません。')
    status = row.status if row else 'draft'
    transitions = {'save':EDITABLE,'submit':EDITABLE,'withdraw':{'pending'},'return':{'pending'},
                   'approve':{'pending'},'revise':{'approved'},'cancel-revision':{'revising','returned'},
                   'cancel':{'draft','returned','approved'},'recreate':{'cancelled'}}
    if status not in transitions[action]:
        raise HTTPException(409,'園日誌の状態が変わっています。この操作はできません。')
    if action in ('approve','return') or (action=='cancel' and status=='approved'):
        if user.staff_role!='admin':
            raise HTTPException(403,'確認者（管理者）の権限が必要です。')
    if action=='withdraw' and row.submitted_by != str(user.id) and user.staff_role!='admin':
        raise HTTPException(403,'依頼した職員または管理者が取り下げてください。')
    if action in ('return','revise','cancel','recreate') and not reason:
        raise HTTPException(422,'理由を記入してください。')
    previous = row.content if row else {}
    if action in ('save','submit'):
        if payload.body is None:
            raise HTTPException(422,'日誌の内容が必要です。')
        content = canonical_body(session,user,target,payload.body,previous)
    else:
        if payload.body is not None:
            raise HTTPException(422,'状態変更時に本文を書き換えることはできません。')
        content = deepcopy(previous)
    revision = row.revision if row else 1
    confirmed = row.confirmed_revision if row else None
    submitted = row.submitted_by if row else None
    if action in ('submit','approve'):
        validate_ready(session,target,content)
    if action=='submit':
        status,submitted = 'pending',str(user.id)
    elif action=='withdraw':
        status = 'revising' if confirmed is not None else 'draft'
    elif action=='return':
        status = 'returned'
    elif action=='approve':
        status,confirmed = 'approved',revision
    elif action=='revise':
        status,revision = 'revising',revision+1
    elif action=='cancel-revision':
        approved = session.exec(select(GardenDiaryApproval).where(GardenDiaryApproval.target_date == target,
                                GardenDiaryApproval.revision == confirmed)).first() if confirmed else None
        if not approved:
            raise HTTPException(409,'戻せる確定版がありません。')
        content = {key:deepcopy(approved.snapshot[key]) for key in Body.model_fields}
        status,revision = 'approved',confirmed
    elif action=='cancel':
        status = 'cancelled'
    elif action=='recreate':
        status,revision,confirmed,submitted = 'draft',revision+1,None,None
    now, version = utc_now(),payload.version+1
    changes = dict(status=status,revision=revision,version=version,content=content,
                   confirmed_revision=confirmed,submitted_by=submitted,updated_at=now)
    snapshot = deepcopy(content) | {'date':target.isoformat(),'status':status,'revision':revision,
               'savedAt':format_jst_datetime(now),'approver':user.display_name if action=='approve' else '',
               'approvedAt':format_jst_datetime(now) if action=='approve' else ''}
    try:
        if row is None:
            session.add(GardenDiary(target_date=target,created_by=str(user.id),**changes))
        else:
            result = session.execute(update(GardenDiary).where(GardenDiary.target_date == target,
                   GardenDiary.version == payload.version).values(**changes).execution_options(synchronize_session=False))
            if result.rowcount != 1:
                raise HTTPException(409,'同時に更新されました。入力を控えてから再読込してください。')
        if action=='approve':
            session.add(GardenDiaryApproval(target_date=target,revision=revision,snapshot=snapshot,
                                            actor_id=str(user.id),actor_name=user.display_name,created_at=now))
        session.add(GardenDiaryAudit(target_date=target,revision=revision,version=version,action=action,
                    actor_id=str(user.id),actor_name=user.display_name,reason=reason,snapshot=snapshot,created_at=now))
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409,'同じ日の日誌が更新されました。入力を控えてから再読込してください。') from exc
    except OperationalError as exc:
        session.rollback()
        raise HTTPException(503,'保存できませんでした。入力は保持しています。再試行してください。') from exc
    except HTTPException:
        session.rollback()
        raise
    session.expire_all()
    return document(session,session.get(GardenDiary,target),user)
