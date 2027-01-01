"""Daily reflection reminders for homeroom teachers, with dated nursery deadlines."""
from datetime import date, timedelta
import logging
import re
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from models import Classroom, StaffClassroomAssignment as Assignment, User
from time_utils import utc_now
from ..auth_adapter import _nursery_ref
from ..db_models import (
    PlanDailyReflectionDeadlineRow as Deadline, PlanDailyReflectionRow as Legacy,
    PlanDocumentRow as Document, PlanDocumentHeadRow as Head,
    PlanReflectionDraftRow as Draft, PlanReflectionReviewRow as Review,
)
from ..models import daily_plan_title
from .daily_date_changes import pending_date_change
from .daily_reflections import reminder_time
from .reflection_reviews import begin

logger = logging.getLogger(__name__)
JST = ZoneInfo("Asia/Tokyo")


def current_time(now=None):
    value = now or utc_now()
    return value.replace(tzinfo=JST) if value.tzinfo is None and now is not None else (
        value.replace(tzinfo=ZoneInfo("UTC")) if value.tzinfo is None else value).astimezone(JST)


def history(session, nursery_ref):
    return session.exec(select(Deadline).where(Deadline.nursery_ref == nursery_ref)
                        .order_by(Deadline.revision)).all()


def time_for(rows, target_date):
    applicable = [row for row in rows if row.effective_date <= target_date]
    return max(applicable, key=lambda row: (row.effective_date, row.revision)).deadline_time if applicable else reminder_time().strftime("%H:%M")


def document_deadline(session, nursery_ref, target_date):
    try:
        day = date.fromisoformat(target_date or "")
    except ValueError:
        day = current_time().date()
    return time_for(history(session, nursery_ref), day)


def settings_context(session, nursery_ref=None, now=None):
    nursery_ref = nursery_ref or _nursery_ref()
    today = current_time(now).date()
    tomorrow = today + timedelta(days=1)
    rows = history(session, nursery_ref)
    pending = [row for row in rows if row.effective_date > today]
    latest = max(pending, key=lambda row: row.revision) if pending else None
    return dict(current_deadline=time_for(rows, today), deadline_time=time_for(rows, tomorrow),
                effective_date=tomorrow.isoformat(), pending_deadline=latest,
                revision=max((row.revision for row in rows), default=0))


def save_deadline(session, *, nursery_ref, value, revision, effective_date, actor_ref, now=None):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("提出締切時刻を時・分で入力してください。")
    tomorrow = current_time(now).date() + timedelta(days=1)
    if effective_date != tomorrow.isoformat():
        raise HTTPException(409, "日付が変わりました。適用日を確認して保存し直してください。")
    begin(session)
    rows = history(session, nursery_ref)
    latest = max((row.revision for row in rows), default=0)
    if revision != latest:
        raise HTTPException(409, "別の画面で設定が変更されました。現在の設定を確認して保存し直してください。")
    # Preserve the fallback for all existing documents once the first setting is saved.
    if not rows:
        session.add(Deadline(nursery_ref=nursery_ref, effective_date=date.min,
            deadline_time=reminder_time().strftime("%H:%M"), revision=1, updated_by=actor_ref))
        latest = 1
    session.add(Deadline(nursery_ref=nursery_ref, effective_date=tomorrow,
        deadline_time=value, revision=latest + 1, updated_by=actor_ref))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "別の画面で設定が変更されました。現在の設定を確認して保存し直してください。")


def list_reminders(session, *, staff_user_id, nursery_ref=None, now=None):
    nursery_ref = nursery_ref or _nursery_ref()
    try:
        staff_id = UUID(str(staff_user_id))
    except (ValueError, TypeError):
        return []
    staff = session.get(User, staff_id)
    if staff is None or not staff.is_active:
        return []
    current = current_time(now)
    today = current.date()
    # Select only small columns: plans may contain large schedule/attachment JSON.
    query = select(Document.id, Document.target_date, Document.classroom_ref,
                   Legacy.status, Legacy.body, Draft.status, Draft.values, Draft.id).outerjoin(
        Head, Head.document_id == Document.id).outerjoin(Legacy, Legacy.document_id == Document.id
        ).outerjoin(Draft, (Draft.document_id == Document.id) & (Draft.period == -1)).where(
        Document.document_type == "daily_plan", Document.nursery_ref == nursery_ref,
        Document.status != "archived", Head.deleted_at.is_(None),
        ~pending_date_change(Document.id).exists(),
        Document.target_date <= today.isoformat())
    rows = session.exec(query.order_by(Document.target_date, Document.id)).all()
    assignments = [] if staff.staff_role == "admin" else session.exec(select(Assignment, Classroom.name)
        .join(Classroom, Classroom.id == Assignment.classroom_id)
        .where(Assignment.staff_user_id == staff_id, Assignment.assignment_role == "primary")).all()
    deadlines = history(session, nursery_ref)
    draft_ids = [row[-1] for row in rows if row[-1] is not None]
    reviews = {}
    # Read all latest statuses without loading immutable plan snapshots.
    if draft_ids:
        for review in session.exec(select(Review.draft_id, Review.status, Review.decision_comment)
                .where(Review.draft_id.in_(draft_ids)).order_by(Review.id)).all():
            reviews[review[0]] = review
    result = []
    for doc_id, raw_date, classroom, legacy_status, body, status, values, draft_id in rows:
        try:
            target = date.fromisoformat(raw_date)
        except (ValueError, TypeError):
            continue
        if staff.staff_role != "admin" and not any(name == classroom and a.starts_on <= target
                and (a.ends_on is None or target <= a.ends_on) for a, name in assignments):
            continue
        if status in ("pending", "approved") or (status is None and legacy_status == "submitted"):
            continue
        review = reviews.get(draft_id)
        resubmit = status in ("returned", "withdrawn") or (status == "draft" and review is not None)
        deadline = time_for(deadlines, target)
        if not resubmit and today == target and current.strftime("%H:%M") < deadline:
            continue
        has_text = any(str(v).strip() for v in (values or [])) if draft_id else bool((body or "").strip())
        label = {"returned": "差戻し・再提出が必要", "withdrawn": "取下げ・再提出が必要"}.get(status,
            "修正中・再提出が必要" if resubmit else "下書き・未提出" if has_text else "未入力")
        result.append(dict(document_id=doc_id, document_title=daily_plan_title(raw_date, classroom), target_date=raw_date,
            date_label=f"{target.month}月{target.day}日（{'月火水木金土日'[target.weekday()]}）",
            classroom_ref=classroom, label=label, resubmit=resubmit, deadline=deadline,
            comment=review[2] if review and status == "returned" else ""))
    return result


def panel_context(session, staff_user_id, *, nursery_ref=None, now=None):
    try:
        items = list_reminders(session, staff_user_id=staff_user_id, nursery_ref=nursery_ref, now=now)
        return dict(reflection_reminders=items, reflection_reminder_error="")
    except Exception:
        logger.exception("daily reflection reminders could not be loaded")
        return dict(reflection_reminders=[], reflection_reminder_error="未提出の情報を取得できませんでした。再読み込みしてください。")
