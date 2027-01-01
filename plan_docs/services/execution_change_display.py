"""Resolve execution-change actors for display without modifying audit records."""
from collections.abc import Iterable

from sqlmodel import Session, select

from models import User

from ..db_models import PlanExecutionChangeRow
from .review_notifications import user_id_from_actor_ref


def actor_names(session: Session, changes: Iterable[PlanExecutionChangeRow]) -> dict[str, str]:
    refs = {
        ref
        for change in changes
        for ref in (change.recorded_by, change.confirmed_by)
        if ref
    }
    actor_ids = {ref: user_id_from_actor_ref(ref) for ref in refs}
    user_ids = {uid for uid in actor_ids.values() if uid is not None}
    # Inactive staff still identify their historical records.
    names = (
        dict(session.exec(select(User.id, User.display_name).where(User.id.in_(user_ids))).all())
        if user_ids else {}
    )
    return {ref: (names.get(uid) or "").strip() or "不明" for ref, uid in actor_ids.items()}
