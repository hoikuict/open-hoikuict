"""Personal navigation preferences. Hiding a link never grants or removes access."""
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from models import StaffSidebarPreference, User
from time_utils import utc_now

# Stable IDs also annotate the existing links in base.html. Routes and labels stay
# in that template, so personal settings cannot introduce arbitrary destinations.
MENU_IDS = (
    'children', 'families', 'progress', 'plans', 'garden-diary', 'health', 'attendance', 'checks',
    'roster', 'extended', 'billing', 'guardian', 'contacts', 'timeline', 'reviews',
    'meetings', 'records', 'events', 'handwriting', 'notices', 'surveys-manage', 'surveys',
    'parents', 'profile-requests', 'transfers', 'parent-preview', 'calendar',
    'manual', 'screenshot-manual', 'settings',
)


class PreferenceConflict(Exception):
    pass


def catalog(link=None):
    if not link:
        return MENU_IDS
    index = MENU_IDS.index('meetings') + 1
    return (*MENU_IDS[:index], link['id'], *MENU_IDS[index:])


def allowed_ids(user: User, link=None) -> list[str]:
    return [key for key in catalog(link if link and link['visible'] else None)
            if key != 'families' or user.can_manage_child_records_effective]


def normalize(value: object, link=None) -> dict:
    keys = catalog(link)
    value = value if isinstance(value, dict) else {}
    raw_order = value.get('order') if isinstance(value.get('order'), list) else []
    raw_hidden = value.get('hidden') if isinstance(value.get('hidden'), list) else []
    order = list(dict.fromkeys(key for key in raw_order if isinstance(key, str) and key in keys))
    order.extend(key for key in keys if key not in order)
    custom = value.get('custom') is True
    hidden = list(dict.fromkeys(key for key in raw_hidden if isinstance(key, str) and key in keys)) if custom else []
    return {'order': order if custom else list(keys), 'hidden': hidden, 'custom': custom}


def read_preference(session: Session, user: User, *, link=None) -> dict:
    row = session.get(StaffSidebarPreference, user.id)
    settings = normalize(row.preference if row else None, link)
    allowed = allowed_ids(user, link)
    return {'user_id': str(user.id), 'version': row.version if row else 0,
            'order': [key for key in settings['order'] if key in allowed],
            'hidden': [key for key in settings['hidden'] if key in allowed],
            'custom': settings['custom'], 'allowed_ids': allowed}


def save_preference(session: Session, user: User, *, order: list[str], hidden: list[str], custom: bool, version: int, link=None) -> dict:
    allowed = allowed_ids(user, link)
    if len(order) != len(set(order)) or set(order) != set(allowed):
        raise ValueError('メニューの一覧が変更されました。最新の設定を読み込んでください。')
    if len(hidden) != len(set(hidden)) or not set(hidden) <= set(order):
        raise ValueError('表示する項目の指定が正しくありません。')
    row = session.get(StaffSidebarPreference, user.id)
    if (row.version if row else 0) != version:
        raise PreferenceConflict
    existing = normalize(row.preference if row else None, link)
    # Preserve the position of links unavailable on this connection.
    visible = iter(order)
    merged = [next(visible) if key in allowed else key for key in existing['order']]
    settings = normalize({'order': merged,
                          'hidden': hidden + [key for key in existing['hidden'] if key not in allowed],
                          'custom': custom}, link)
    try:
        if row is None:
            session.add(StaffSidebarPreference(user_id=user.id, preference=settings, version=1))
        else:
            result = session.execute(update(StaffSidebarPreference).where(
                StaffSidebarPreference.user_id == user.id,
                StaffSidebarPreference.version == version,
            ).values(preference=settings, version=version + 1, updated_at=utc_now()).execution_options(synchronize_session=False))
            if result.rowcount != 1:
                session.rollback()
                raise PreferenceConflict
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise PreferenceConflict from exc
    session.expire_all()
    return read_preference(session, user, link=link)
