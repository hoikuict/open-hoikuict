from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from ..auth_adapter import CurrentUser, require_actor, require_can_edit, require_classroom_access
from ..contracts import DocumentStatus, DocumentType
from ..db_models import PlanReflectionReviewRow as Review, PlanReflectionNotificationRow as Notification
from ..services import reflection_reviews as service
from ..services.daily_date_changes import pending_date_change
from ..services.execution_change_display import actor_names
from ..services.weekly_library import CONTEXT_LABELS
from ..store import DocumentRepositoryDep
from ..templating import render_template

router = APIRouter()


def document_for(repository, user, document_id):
    document = repository.get(document_id)
    if not document or document.nursery_ref != user.nursery_ref:
        raise HTTPException(404, "文書が見つかりません")
    classroom = None
    if document.annual_sheet or document.weekly_sheet:
        from models import Classroom
        classroom = repository.session.get(Classroom, (document.annual_sheet or document.weekly_sheet)["classroom_id"])
    require_classroom_access(user, classroom.name if classroom else document.classroom_ref)
    return document


def commit(session):
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "他の操作と競合しました。画面を開き直してください") from exc


def daily_plan_context(repository, document):
    if document.document_type != DocumentType.DAILY_PLAN:
        return None
    # documents includes this router, so share its display helpers after import.
    from .documents import IMPACT_LABELS, REASON_LABELS, _review_details

    execution_changes = repository.list_execution_changes(document.id)
    return {
        "approval": _review_details(repository, document.id, DocumentStatus.APPROVED),
        "execution_changes": execution_changes,
        "execution_actor_names": actor_names(repository.session, execution_changes),
        "reason_labels": REASON_LABELS,
        "impact_labels": IMPACT_LABELS,
    }


def _cancellation_context(event):
    if event is None:
        return None
    return {
        "reason": event.reason,
        "actor_name": event.actor_name,
        "canceled_at": event.canceled_at,
        "prior_review_id": event.review_id,
    }


def daily_reflection_context(repository, document, user, state, *, review=None, history=(), include_previous=False):
    if document.document_type != DocumentType.DAILY_PLAN:
        return {}
    session = repository.session
    pending = session.exec(pending_date_change(document.id)).first()
    submission_block = service.daily_submission_block(document, pending=pending)
    target = service.daily_submission_date(document)
    review_id = review.id if review is not None else state["review_id"]
    cancellations = service.cancellations_for(session, [item.id for item in history] or ([review_id] if review_id else []))
    cancellation = cancellations.get(review_id)
    previous = None
    active_review = review or (session.get(Review, review_id) if include_previous and review_id else None)
    if include_previous and active_review is not None:
        previous = service.previous_canceled_approval(
            session, active_review.draft_id, before_review_id=review.id if review is not None else None,
        )
    return {
        "daily_reflection_submission_block": submission_block,
        "daily_reflection_pending_change": pending.id if pending else None,
        "daily_reflection_available_at": (
            f"{target.isoformat()}T00:00:00+09:00" if submission_block and target and not pending else ""
        ),
        "daily_reflection_cancellation": _cancellation_context(cancellation),
        "daily_reflection_cancellations": {key: _cancellation_context(value) for key, value in cancellations.items()},
        "daily_reflection_can_cancel_approval": bool(
            review and user.is_admin and document.status != DocumentStatus.ARCHIVED
            and review.id == state["review_id"] and state["status"] == "approved"
            and review.status == "approved" and cancellation is None
        ),
        "daily_reflection_previous": {
            "id": previous.id, "body": previous.snapshot["values"][0],
            "decided_at": previous.decided_at, "decided_by_name": previous.decided_by_name,
        } if previous is not None else None,
        "daily_reflection_is_reapproval": previous is not None,
    }


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: int = Field(ge=-2, le=3)
    version: int = Field(ge=0)
    values: list[str] = Field(min_length=1, max_length=2)


class SaveReflections(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[Entry] = Field(min_length=1, max_length=4)
    expected_target_date: str | None = Field(default=None, max_length=10)


@router.get("/documents/{document_id}/reflection/date")
def reflection_date(document_id: int, user: CurrentUser, repository: DocumentRepositoryDep):
    document = document_for(repository, user, document_id)
    if document.document_type != DocumentType.DAILY_PLAN:
        raise HTTPException(404, "日案が見つかりません")
    pending = repository.session.exec(pending_date_change(document_id)).first()
    return JSONResponse({
        "target_date": document.target_date,
        "pending_change": pending.id if pending else None,
        "archived": document.status == DocumentStatus.ARCHIVED,
    }, headers={"Cache-Control": "no-store"})


@router.post("/documents/{document_id}/reflections")
def save(document_id: int, payload: SaveReflections, request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_can_edit(user, request)
    service.begin(repository.session)
    document = document_for(repository, user, document_id)
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(409, "保管済みの文書は編集できません")
    if document.document_type == DocumentType.DAILY_PLAN and payload.expected_target_date is not None:
        if payload.expected_target_date != document.target_date:
            raise HTTPException(409, "日案の対象日が変更されました。対象日を確認してから反省を保存してください")
    if len({entry.period for entry in payload.entries}) != len(payload.entries):
        raise HTTPException(422, "同じ期を重複して保存できません")
    try:
        for entry in payload.entries:
            service.save_draft(repository.session, document, entry.period, entry.values, entry.version, user.actor_ref)
        commit(repository.session)
    except (HTTPException, IntegrityError):
        repository.session.rollback()
        raise
    return {str(entry.period): service.state(repository.session, document, entry.period) for entry in payload.entries}


@router.get("/documents/{document_id}/reflections/{period}/confirm")
def confirm(document_id: int, period: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_can_edit(user, request)
    document = document_for(repository, user, document_id)
    return render_confirmation(request, user, repository, document, period)


def render_confirmation(request, user, repository, document, period, error=""):
    state = service.state(repository.session, document, period)
    if state["locked"]:
        return RedirectResponse(f"/plans/reflection-reviews/{state['review_id']}", status_code=303)
    return render_template(request, "reflections/review.html", user=user, document=document,
        snapshot=service.snapshot(document, period, state["values"]), state=state, review=None,
        input_url=service.input_url(document.id, period), labels=service.LABELS, error=error,
        daily_plan=daily_plan_context(repository, document), weekly_context_labels=CONTEXT_LABELS,
        plan_lock_version=repository.lock_version(document.id),
        **daily_reflection_context(repository, document, user, state, include_previous=True))


@router.post("/documents/{document_id}/reflections/{period}/request")
def submit(document_id: int, period: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep,
           version: Annotated[int, Form(ge=0)], plan_lock_version: Annotated[int | None, Form(ge=0)] = None,
           expected_target_date: Annotated[str | None, Form()] = None):
    require_can_edit(user, request)
    service.begin(repository.session)
    document = document_for(repository, user, document_id)
    service.validate_period(document, period)
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(409, "保管済みの文書は承認を依頼できません")
    try:
        if period == service.DAILY_PERIOD and expected_target_date is not None and expected_target_date != document.target_date:
            raise HTTPException(409, "日案の対象日が変更されました。新しい日付と振り返りの内容を確認してから依頼してください。")
        if period == service.WEEKLY_PERIOD and plan_lock_version != repository.lock_version(document_id):
            raise HTTPException(409, "参照する計画が更新されました。反省は保存済みです。以下の最新の内容を確認してから、もう一度依頼してください")
        review = service.request_review(repository.session, document, period, version, user)
        commit(repository.session)
    except HTTPException as exc:
        repository.session.rollback()
        if period not in (service.WEEKLY_PERIOD, service.DAILY_PERIOD) or exc.status_code not in (409, 422):
            raise
        response = render_confirmation(request, user, repository, document_for(repository, user, document_id), period, str(exc.detail))
        if response.status_code != 303:
            response.status_code = exc.status_code
        return response
    return RedirectResponse(f"/plans/reflection-reviews/{review.id}", status_code=303)


def review_for(repository, user, review_id):
    review = repository.session.get(Review, review_id)
    if not review or review.nursery_ref != user.nursery_ref:
        raise HTTPException(404, "承認依頼が見つかりません")
    return review, document_for(repository, user, review.document_id)


def render_review(request, user, repository, review, document, error="", *, cancel_open=False, cancel_reason=""):
    period = review.snapshot["period"]
    state = service.state(repository.session, document, period)
    history = repository.session.exec(select(Review).where(Review.draft_id == review.draft_id).order_by(Review.id.desc())).all()
    return render_template(request, "reflections/review.html", user=user, document=document,
        snapshot=review.snapshot, state=state, review=review,
        input_url=service.input_url(document.id, period), labels=service.LABELS, error=error,
        daily_plan=daily_plan_context(repository, document), weekly_context_labels=CONTEXT_LABELS,
        history=history, daily_reflection_cancel_open=cancel_open, daily_reflection_cancel_reason=cancel_reason,
        **daily_reflection_context(repository, document, user, state, review=review, history=history, include_previous=True))


@router.get("/reflection-reviews/{review_id}")
def detail(review_id: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_actor(user, request)
    review, document = review_for(repository, user, review_id)
    return render_review(request, user, repository, review, document)


@router.post("/reflection-reviews/{review_id}")
def decide(review_id: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep,
           action: Annotated[str, Form()], comment: Annotated[str, Form(max_length=4000)] = "",
           reason: Annotated[str, Form()] = ""):
    require_can_edit(user, request)
    service.begin(repository.session)
    review, document = review_for(repository, user, review_id)
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(409, "保管済みの文書は変更できません")
    try:
        service.transition(repository.session, review, action, user,
                           reason if action == "cancel_approval" else comment, document=document)
        commit(repository.session)
    except HTTPException as exc:
        repository.session.rollback()
        if exc.status_code != 422 and not (action == "cancel_approval" and exc.status_code == 409):
            raise
        review, document = review_for(repository, user, review_id)
        response = render_review(request, user, repository, review, document, str(exc.detail),
                                 cancel_open=action == "cancel_approval", cancel_reason=reason[:400])
        response.status_code = exc.status_code
        return response
    target = service.input_url(document.id, review.snapshot["period"]) if action in ("revise", "withdraw") else f"/plans/reflection-reviews/{review.id}"
    return RedirectResponse(target, status_code=303)


@router.post("/reflection-notifications/{notification_id}/{action}")
def notification_action(notification_id: int, action: str, request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_actor(user, request)
    notification = repository.session.get(Notification, notification_id)
    if not notification or str(notification.recipient_user_id) != str(user.user_id or user.staff_id):
        raise HTTPException(404, "通知が見つかりません")
    review, _ = review_for(repository, user, notification.review_id)
    if notification.kind == "review_request" and not user.is_admin:
        raise HTTPException(403, "管理者権限が必要です")
    if action not in ("open", "dismiss"):
        raise HTTPException(404, "操作が見つかりません")
    notification.read_at = notification.read_at or service.utc_now()
    if action == "dismiss":
        notification.resolved_at = service.utc_now()
    repository.session.add(notification)
    commit(repository.session)
    if action == "dismiss" and request.headers.get("prefer") == "return=minimal":
        return Response(status_code=204)
    target = "/"
    if action == "open":
        target = (service.input_url(review.document_id, review.snapshot["period"])
                  if notification.kind == service.CANCELLATION_NOTIFICATION_KIND
                  else f"/plans/reflection-reviews/{review.id}")
    return RedirectResponse(target, status_code=303)
