"""Read-only adapters and authenticated source snapshots for the garden diary."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import hmac
import json
import os
import secrets
from urllib.parse import urlencode

from fastapi import HTTPException
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from calendar_service import CalendarContext, list_occurrences, find_occurrence, overlaps_range
from models import (AttendanceRecord, AttendanceVerification, AttendanceContactConfirmation,
                    Child, ChildProfileHistory, ChildStatus, Classroom, DailyContactEntry,
                    Calendar, CalendarMember, CalendarMemberRole, CalendarType,
                    Event, EventOverride, EventVisibility, Message, User)
from time_utils import ensure_utc, format_jst_datetime, utc_now, local_today

JST = timezone(timedelta(hours=9))
_ephemeral_key = secrets.token_bytes(32)


def _canonical(value):
    # Browser JSON serializes integral floats (e.g. latitude 35.0) as integers.
    if isinstance(value,dict):
        return {k:_canonical(v) for k,v in value.items()}
    if isinstance(value,list):
        return [_canonical(v) for v in value]
    if isinstance(value,float) and value.is_integer():
        return int(value)
    return value


def _signature(value: dict, target: date, kind: str) -> str:
    key = os.getenv('HOIKUICT_SECRET_KEY', '').encode() or _ephemeral_key
    data = json.dumps([target.isoformat(), kind, _canonical(value)], ensure_ascii=False, sort_keys=True, separators=(',',':'), allow_nan=False)
    return hmac.new(key, ('garden-diary-source-v1:'+data).encode(), hashlib.sha256).hexdigest()


def sign(value: dict, target: date, kind: str) -> dict:
    result = deepcopy(value)
    result['signature'] = _signature(result, target, kind)
    return result


def verify(value: dict, target: date, kind: str) -> None:
    unsigned = {k:v for k,v in value.items() if k != 'signature'}
    signature = value.get('signature')
    try:
        valid = isinstance(signature,str) and hmac.compare_digest(signature, _signature(unsigned,target,kind))
    except (ValueError,TypeError):
        valid = False
    if not valid:
        raise HTTPException(422, '取得元の記録を確認できません。該当欄を再取得してください。入力内容は保持しています。')


def verdict(row: dict) -> str:
    if row['staff'] in ('present','private','sick'):
        return row['staff']
    if row['punch']:
        return 'present'
    return row['contact'] if row['contact'] in ('private','sick') else 'unknown'


def attendance(session: Session, target: date) -> dict:
    children = session.exec(select(Child).options(selectinload(Child.classroom))
                            .where(Child.enrollment_date <= target)).all()
    end = datetime.combine(target + timedelta(days=1), time())
    histories = session.exec(select(ChildProfileHistory).where(ChildProfileHistory.recorded_at < end)
                             .order_by(ChildProfileHistory.recorded_at.desc(), ChildProfileHistory.id.desc())).all() if target < local_today() else []
    historical = {}
    for history in histories:
        historical.setdefault(history.child_id, history.snapshot)
    rows, warnings = [], []
    records = {r.child_id:r for r in session.exec(select(AttendanceRecord).where(AttendanceRecord.attendance_date == target)).all()}
    checks = {r.child_id:r for r in session.exec(select(AttendanceVerification).where(AttendanceVerification.target_date == target)).all()}
    entries = {r.child_id:r for r in session.exec(select(DailyContactEntry).where(DailyContactEntry.target_date == target)).all()}
    contacts = {}
    for contact in session.exec(select(AttendanceContactConfirmation).where(AttendanceContactConfirmation.target_date == target)
                                .order_by(AttendanceContactConfirmation.id.desc())).all():
        contacts.setdefault(contact.child_id, contact)
    status_map = {'present':'present','private_absent':'private','sick_absent':'sick','unknown':'unknown'}
    contact_map = {'absent_private':'private','absent_sick':'sick'}
    for child in children:
        snapshot = historical.get(child.id,{})
        if child.withdrawal_date and child.withdrawal_date < target:
            continue
        if not child.withdrawal_date and child.status != ChildStatus.enrolled and snapshot.get('status') != '在園':
            warnings.append(f'{child.full_name}：退園日・対象日の在籍履歴を確認できず、集計対象外です。')
            continue
        record, check, entry = records.get(child.id), checks.get(child.id), entries.get(child.id)
        contact = contacts.get(child.id)
        active_contact = contact if contact and contact.action == 'received' else None
        # An oral receipt supersedes an older app contact. A withdrawn receipt is not an absence.
        app_absence = contact_map.get(entry.contact_type.value,'none') if entry else 'none'
        use_oral = active_contact is not None and (entry is None or ensure_utc(active_contact.created_at) >= ensure_utc(entry.updated_at))
        absence = status_map.get(active_contact.status.value,'unknown') if use_oral else app_absence
        if absence not in ('sick','private'):
            absence = 'none'
        class_name = snapshot.get('classroom') or (child.classroom.name if child.classroom else 'クラス未設定')
        if target < local_today() and not snapshot:
            warnings.append(f'{child.full_name}：対象日の所属履歴がないため現在のクラスで表示しています。')
        row = {'id':str(child.id),'className':class_name,
               'name':' '.join([snapshot.get('last_name',child.last_name),snapshot.get('first_name',child.first_name)]),
               'staff':status_map.get(check.status.value,'unknown') if check else 'unknown',
               'punch':bool(record and record.check_in_at), 'contact':absence,
               'diagnosis':(entry.absence_diagnosis or '') if entry and entry.contact_type.value == 'absent_sick' and not use_oral else '',
               'sourceLabel':'電話・口頭等の欠席連絡（病名は手入力）' if use_oral else '保護者の欠席連絡' if entry and app_absence=='sick' else '病名の連絡なし',
               'verifier':check.updated_by_name or '' if check else '',
               'verifiedAt':format_jst_datetime(check.updated_at) if check else '',
               'contactId':str(active_contact.id) if use_oral else str(entry.id) if entry else '',
               'order':child.classroom.display_order if child.classroom else 999}
        rows.append(row)
    rows.sort(key=lambda r:(r['order'],r['className'],r['name'],r['id']))
    classes = [c.name for c in session.exec(select(Classroom).order_by(Classroom.display_order,Classroom.id)).all()]
    return sign({'rows':rows,'classes':list(dict.fromkeys(classes+[r['className'] for r in rows])),
                 'warnings':warnings,'at':format_jst_datetime(utc_now())+' JST'},target,'attendance')


def calendar_contexts(session: Session, user: User):
    if not user.is_active:
        return []
    # Facility-shared calendars are open to all active staff. Their membership
    # rows are synchronized lazily when each staff member opens the calendar.
    # Use transient viewer contexts so diary reads do not depend on that sync
    # or write memberships/preferences. Private occurrences are filtered below.
    calendars = session.exec(select(Calendar).where(
        Calendar.calendar_type == CalendarType.facility_shared,
        Calendar.is_archived.is_(False),
    )).all()
    return [CalendarContext(
        calendar=calendar,
        membership=CalendarMember(calendar_id=calendar.id,user_id=user.id,role=CalendarMemberRole.viewer),
        preference=None,user_can_edit=False,
    ) for calendar in calendars]


def calendar_sources(session: Session, user: User, target: date) -> list[dict]:
    fetched_at = format_jst_datetime(utc_now())+' JST'
    contexts = calendar_contexts(session,user)
    start = datetime.combine(target,time(),tzinfo=JST).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    items = list_occurrences(session,contexts,user,start,end)
    context_by_id = {c.calendar.id:c for c in contexts}
    if context_by_id:
        # Include occurrences individually moved into this date from another date.
        moved = session.exec(select(EventOverride,Event).join(Event,Event.id == EventOverride.series_event_id)
                              .where(Event.calendar_id.in_(context_by_id),Event.is_deleted.is_(False),
                                     EventOverride.is_cancelled.is_(False),EventOverride.start_at < end,
                                     EventOverride.end_at > start)).all()
        for override,event in moved:
            occurrence = find_occurrence(session,context_by_id[event.calendar_id],user,event,ensure_utc(override.original_start_at))
            if occurrence:
                items.append(occurrence)
    sources = {}
    for item in items:
        if item.visibility != EventVisibility.normal or not item.can_view_details or not overlaps_range(item.start_at,item.end_at,start,end):
            continue
        original = ensure_utc(item.original_start_at).isoformat()
        identity = f'event:{item.source_event_id}@{original}'
        time_text = '終日' if item.is_all_day else format_jst_datetime(item.start_at,'%H:%M')+'–'+format_jst_datetime(item.end_at,'%H:%M')
        first, last = format_jst_datetime(item.start_at,'%Y-%m-%d'),format_jst_datetime(item.end_at - timedelta(microseconds=1),'%Y-%m-%d')
        if first != last:
            time_text += f'（{first}〜{last}）'
        value = {'id':identity,'type':'plan','date':target.isoformat(),'title':item.title,'time':time_text,
                 'fetchedAt':fetched_at,'fetchedBy':user.display_name,'fetchedById':str(user.id),
                 'location':item.location or '', 'body':item.description or '', 'origin':item.calendar.name,
                 'at':'中止' if item.status.value=='cancelled' else '予定',
                 'updated':format_jst_datetime(item.source_event.updated_at), 'calendarId':str(item.calendar.id),
                 'eventId':str(item.source_event_id),'originalStart':original,
                 'url':'/events/'+str(item.source_event_id)+'?'+urlencode({'original_start_at':original})}
        sources[identity] = sign(value,target,'plans')
    return sorted(sources.values(),key=lambda s:(s['time'],s['title'],s['id']))


def timeline_sources(session: Session, target: date, user: User) -> list[dict]:
    fetched_at = format_jst_datetime(utc_now())+' JST'
    start = datetime.combine(target - timedelta(days=1),time(),tzinfo=JST).astimezone(timezone.utc)
    end = datetime.combine(target + timedelta(days=1),time(),tzinfo=JST).astimezone(timezone.utc)
    messages = session.exec(select(Message).options(selectinload(Message.room),selectinload(Message.attachments))
                             .where(Message.created_at >= start,Message.created_at < end,Message.deleted_at.is_(None))
                             .order_by(Message.created_at,Message.id)).all()
    parents = {m.id:m for m in messages}
    missing = {m.parent_message_id for m in messages if m.parent_message_id and m.parent_message_id not in parents}
    if missing:
        parents.update({m.id:m for m in session.exec(select(Message).where(Message.id.in_(missing))).all()})
    values = []
    for message in messages:
        parent = parents.get(message.parent_message_id)
        value = {'id':f'message:{message.id}','type':'message','date':format_jst_datetime(message.created_at,'%Y-%m-%d'),
                 'fetchedAt':fetched_at,'fetchedBy':user.display_name,'fetchedById':str(user.id),
                 'title':'','time':format_jst_datetime(message.created_at,'%H:%M'),'location':'','body':message.body,
                 'origin':message.room.name if message.room else '連絡タイムライン','author':message.author_name,
                 'at':format_jst_datetime(message.created_at), 'updated':format_jst_datetime(message.updated_at),
                 'url':f'/staff-rooms/threads/{message.parent_message_id or message.id}'}
        if message.parent_message_id:
            value.update(parentId=f'message:{message.parent_message_id}',parent='元の投稿は削除されています。' if not parent or parent.is_deleted else f'{format_jst_datetime(parent.created_at)} {parent.author_name}：{parent.body}')
        if message.attachments:
            value['attachment'] = f'添付 {len(message.attachments)}件（添付内容は転記しません）'
        values.append(sign(value,target,'messages'))
    return values
