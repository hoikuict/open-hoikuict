"""Literal, Unicode-normalized search within the existing timeline visibility.

SQLite uses a connection-local function: no schema/data change or search index.
Only the authenticated caller's Session is queried (including facility routing).
"""
from __future__ import annotations

import unicodedata

from sqlalchemy import func
from sqlmodel import select

from models import Message

MAX_QUERY_LENGTH = 200


def clean_query(value: str = '') -> str:
    if len(value) > MAX_QUERY_LENGTH:
        raise ValueError('検索語は200文字以内で入力してください。')
    return value.strip()


def normalize(value: str) -> str:
    return unicodedata.normalize('NFKC', value).lower()


def terms(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(normalize(clean_query(query)).split()))


def canonical_query(query: str) -> str:
    return ' '.join(terms(query))


def message_matches(author: str, body: str, query: str) -> bool:
    text = normalize((author or '') + '\n' + (body or ''))
    return all(word in text for word in terms(query))


def matching_messages(session, query: str, *, snapshot=None):
    """An unmaterialized SQL selection on SQLite; portable fallback elsewhere."""
    query = clean_query(query)
    statement = select(Message).where(Message.deleted_at.is_(None))
    if snapshot is not None:
        statement = statement.where(Message.id <= snapshot)
    connection = session.connection()
    if connection.dialect.name == 'sqlite':
        connection.connection.driver_connection.create_function(
            'hoiku_message_matches', 3, message_matches, deterministic=True,
        )
        return statement.where(func.hoiku_message_matches(Message.author_name, Message.body, query) == 1)
    # Unmanaged database installations retain the same normalization semantics.
    rows = session.execute(statement.with_only_columns(Message.id, Message.author_name, Message.body)
                        .execution_options(yield_per=500))
    ids = [row.id for row in rows if message_matches(row.author_name, row.body, query)]
    return statement.where(Message.id.in_(ids))


def matching_parents(session, query: str, *, snapshot=None):
    return matching_messages(session, query, snapshot=snapshot).with_only_columns(
        func.coalesce(Message.parent_message_id, Message.id),
    )


def reply_matches(session, parent_ids, query: str, *, snapshot=None):
    """Fetch only matches for the returned parents; never expose deleted bodies."""
    if not query or not parent_ids:
        return {}
    statement = matching_messages(session, query, snapshot=snapshot).where(
        Message.parent_message_id.in_(parent_ids),
    ).with_only_columns(Message.id, Message.parent_message_id, Message.author_name, Message.body, Message.created_at)
    result = {}
    for row in session.execute(statement.order_by(Message.created_at, Message.id)):
        group = result.setdefault(row.parent_message_id, {'count': 0, 'replies': []})
        group['count'] += 1
        if len(group['replies']) < 2:
            text = row.body or ''
            positions = [normalize(text).find(word) for word in terms(query)]
            start = max(0, min((p for p in positions if p >= 0), default=0) - 25)
            snippet = ('…' if start else '') + text[start:start + 120] + ('…' if len(text) > start + 120 else '')
            group['replies'].append({'id': row.id, 'author': row.author_name,
                                     'snippet': snippet, 'created_at': row.created_at})
    return result
