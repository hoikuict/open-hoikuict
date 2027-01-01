"""Read-only timeline ordering shared by staff and class devices."""
from __future__ import annotations

import base64
import binascii
import json
import hashlib
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from models import Message
from message_search import canonical_query, clean_query, matching_parents, reply_matches
from time_utils import ensure_utc, ensure_utc_from_local, format_jst_datetime, local_today


@dataclass(frozen=True)
class TimelineEntry:
    message: Message
    latest_reply_at: datetime | None
    reply_count: int
    activity_at: datetime
    search_replies: tuple = ()
    search_reply_count: int = 0

    def __getattr__(self, name):
        # Existing templates and permission checks still read the original message.
        return getattr(self.message, name)

    @property
    def activity_is_reply(self) -> bool:
        return self.latest_reply_at is not None and ensure_utc(self.latest_reply_at) >= ensure_utc(self.created_at)

    @property
    def short_activity_time(self) -> str:
        today = str(local_today())
        return format_jst_datetime(self.activity_at, '%H:%M' if format_jst_datetime(self.activity_at, '%Y-%m-%d') == today else '%m/%d %H:%M')


def _query(*, snapshot=None, since=None, until=None, after=None, parent_id=None, matching_ids=None):
    replies = select(
        Message.parent_message_id.label('parent_id'),
        func.count(Message.id).label('reply_count'),
        func.max(case((Message.deleted_at.is_(None), Message.created_at))).label('latest_reply_at'),
    ).where(Message.parent_message_id.is_not(None))
    if snapshot is not None:
        replies = replies.where(Message.id <= snapshot)
    replies = replies.group_by(Message.parent_message_id).subquery()
    activity = case((replies.c.latest_reply_at > Message.created_at, replies.c.latest_reply_at), else_=Message.created_at)
    query = (select(Message, replies.c.latest_reply_at, func.coalesce(replies.c.reply_count, 0), activity.label('activity_at'))
             .outerjoin(replies, replies.c.parent_id == Message.id)
             .where(Message.parent_message_id.is_(None)))
    if snapshot is not None:
        query = query.where(Message.id <= snapshot)
    if parent_id is not None:
        query = query.where(Message.id == parent_id)
    if matching_ids is not None:
        query = query.where(Message.id.in_(matching_ids))
    if since is not None:
        query = query.where(activity >= since)
    if until is not None:
        query = query.where(activity <= until)
    if after is not None:
        at, message_id = after
        query = query.where(or_(activity < at, and_(activity == at, Message.id < message_id)))
    return query.order_by(activity.desc(), Message.id.desc())


def timeline_entries(session: Session, *, limit=None, search='', **conditions) -> list[TimelineEntry]:
    search = clean_query(search)
    if search:
        conditions['matching_ids'] = matching_parents(session, search, snapshot=conditions.get('snapshot'))
    query = _query(**conditions).options(selectinload(Message.attachments), selectinload(Message.room))
    if limit is not None:
        query = query.limit(limit)
    entries = [TimelineEntry(*row) for row in session.exec(query).all()]
    if search:
        hits = reply_matches(session, [e.id for e in entries], search, snapshot=conditions.get('snapshot'))
        entries = [replace(e, search_replies=tuple(hits.get(e.id, {}).get('replies', [])),
                           search_reply_count=hits.get(e.id, {}).get('count', 0)) for e in entries]
    return entries


def timeline_count(session: Session, *, search='', **conditions) -> int:
    search = clean_query(search)
    if search:
        conditions['matching_ids'] = matching_parents(session, search, snapshot=conditions.get('snapshot'))
    return session.exec(select(func.count()).select_from(_query(**conditions).order_by(None).subquery())).one()


def clean_period(period: str = 'all') -> str:
    if period not in {'all', '1', '7', '30'}:
        raise ValueError('期間を選び直してください。')
    return period


def period_bounds(period='all', anchor: date | None = None):
    clean_period(period)
    if period == 'all':
        return {}
    anchor = anchor or local_today()
    return {
        'since': ensure_utc_from_local(datetime.combine(anchor - timedelta(days=int(period)-1), time.min)),
        'until': ensure_utc_from_local(datetime.combine(anchor + timedelta(days=1), time.min)) - timedelta(microseconds=1),
    }


def timeline_revision(session: Session, parent_id: int | None = None) -> str:
    """Small read-only change token. Includes replies and soft deletions."""
    query = select(func.count(Message.id), func.max(Message.id), func.max(Message.updated_at),
                   func.count(Message.deleted_at), func.max(Message.deleted_at))
    if parent_id is not None:
        query = query.where(or_(Message.id == parent_id, Message.parent_message_id == parent_id))
    values = session.exec(query).one()
    return hashlib.sha256(json.dumps(list(values), default=str).encode()).hexdigest()[:24]


def _decode_cursor(cursor: str, search='', period='all'):
    try:
        if len(cursor) > 512:
            raise ValueError
        value = json.loads(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
        expected_version = 3 if period != 'all' else 2 if search else 1
        if not isinstance(value, list) or len(value) != (7 if period != 'all' else 5 if search else 4):
            raise ValueError
        version, snapshot, at, message_id = value[:4]
        if (search or period != 'all') and value[4] != _search_stamp(search):
            raise ValueError
        if version != expected_version or type(snapshot) is not int or type(message_id) is not int or not 0 < message_id <= snapshot:
            raise ValueError
        at = datetime.fromisoformat(at)
        if at.tzinfo is None:
            raise ValueError
        anchor = None
        if period != 'all':
            if value[5] != period:
                raise ValueError
            anchor = date.fromisoformat(value[6])
        return snapshot, (ensure_utc(at), message_id), anchor
    except (ValueError, TypeError, binascii.Error, UnicodeError) as exc:
        raise ValueError('一覧の続き情報が無効です。更新して開き直してください。') from exc


def _search_stamp(search):
    return hashlib.sha256(canonical_query(search).encode('utf-8')).hexdigest()[:24]


@dataclass(frozen=True)
class TimelinePage:
    entries: list[TimelineEntry]
    next_cursor: str | None
    total: int
    revision: str


def timeline_batch(session: Session, cursor: str | None = None, *, limit=30, search='', period='all'):
    """Exclude new inserts from subsequent pages; refresh starts a new snapshot.

    Soft-deleting a reply may move an already-read parent downward. Clients dedupe
    those rows by ID, while advancing the cursor even on a duplicate-only page.
    """
    search = clean_query(search)
    period = clean_period(period)
    if not 1 <= limit <= 100:
        raise ValueError('表示件数が無効です。')
    revision = timeline_revision(session)
    if cursor:
        snapshot, after, anchor = _decode_cursor(cursor, search, period)
    else:
        snapshot = session.exec(select(func.max(Message.id))).one() or 0
        after = None
        anchor = local_today()
    bounds = period_bounds(period, anchor)
    entries = timeline_entries(session, snapshot=snapshot, after=after, limit=limit + 1, search=search, **bounds)
    next_cursor = None
    if len(entries) > limit:
        last = entries[limit - 1]
        payload = [3 if period != 'all' else 2 if search else 1, snapshot, ensure_utc(last.activity_at).isoformat(), last.id]
        if search or period != 'all':
            payload.append(_search_stamp(search))
        if period != 'all':
            payload.extend([period, anchor.isoformat()])
        value = json.dumps(payload, separators=(',', ':'))
        next_cursor = base64.urlsafe_b64encode(value.encode()).decode().rstrip('=')
    return TimelinePage(entries[:limit], next_cursor,
                        timeline_count(session, snapshot=snapshot, search=search, **bounds), revision)


def timeline_page(session: Session, cursor: str | None = None, *, limit=30, search='', period='all'):
    page = timeline_batch(session, cursor, limit=limit, search=search, period=period)
    return page.entries, page.next_cursor
