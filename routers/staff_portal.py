from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from auth import get_optional_current_staff_user, parent_auth_is_local_password
from calendar_service import localize_datetime
from database import get_session
from models import (
    ChildProfileChangeRequest,
    ChildProfileChangeRequestStatus,
    DocumentReviewRequest,
    Notice,
    NoticeStatus,
    User,
)
from plan_docs.auth_adapter import _nursery_ref
from parent_auth import list_pending_parent_registrations
from plan_docs.contracts import DOCUMENT_TYPE_LABELS, DocumentType
from plan_docs.models import daily_plan_title
from plan_docs.services.reflection_reminders import panel_context as reflection_reminder_context
from plan_docs.services.daily_plan_revisions import reopened_daily_ids
from plan_docs.services.reflection_reviews import portal_items as reflection_portal_items
from plan_docs.services.review_notifications import (
    REVIEW_OUTCOME,
    list_pending_review_documents,
    list_review_notifications,
)
from staff_portal_service import (
    build_attendance_summaries,
    build_schedule_items,
    build_timeline_messages,
    build_unanswered_survey_items,
    classroom_scope,
    format_portal_date,
    greeting_for,
    next_schedule_item,
)
from template_utils import create_templates
from time_utils import local_now, utc_now


router = APIRouter(tags=["staff-portal"])
templates = create_templates()
logger = logging.getLogger(__name__)


def _no_store(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/staff/server-alert", include_in_schema=False)
def server_alert(request: Request):
    # Only the paired worker supplies this per-request state, never a client header.
    status = getattr(request.state, "hoiku_ha", None)
    if status is None:
        return _no_store(JSONResponse({}, status_code=404))
    user = get_optional_current_staff_user(request)
    if not user or not user.is_admin:
        return _no_store(JSONResponse({}, status_code=403 if user else 401))
    return _no_store(JSONResponse({key: status[key] for key in ("kind", "node", "at", "remaining")}))


def _render_login_prompt(request: Request):
    current = local_now()
    response = templates.TemplateResponse(
        request,
        "portal/login_prompt.html",
        {
            "request": request,
            "current_time": current.strftime("%H:%M"),
            "timezone_name": "Asia/Tokyo",
        },
    )
    return _no_store(response)


def _facility_items(request: Request, session: Session, user: User):
    provider = (getattr(request.app.state, "facility_ui", None) or {}).get("portal_items")
    return provider(request, session, user) if provider else ([], [])


def _render_staff_home(
    request: Request,
    *,
    current_user,
    staff_user: User,
    session: Session,
    scope: str,
):
    now = utc_now()
    local_current = localize_datetime(now, staff_user.timezone)
    target_date = local_current.date()
    show_all = scope == "all"

    assignment_views = []
    classrooms = []
    attendance_summaries = []
    schedule_items = []
    timeline_messages = []
    attendance_error = ""
    schedule_error = ""
    attention_error = ""
    timeline_error = ""
    plan_notification_error = ""
    approval_queue_errors = []
    schedule_remaining_count = 0
    survey_pending_count = 0
    attendance_attention_count = 0
    plan_notifications = []
    pending_plan_documents = []
    daily_reapproval_ids = set()
    pending_reflections = []
    pending_notices = []
    pending_child_change_requests = []
    pending_parent_registrations = []
    returned_document_reviews = []
    returned_review_error = ""

    try:
        classrooms, assignment_views = classroom_scope(
            session,
            staff_user,
            target_date,
            show_all=show_all,
        )
        if staff_user.staff_role == "admin" and not assignment_views:
            show_all = True
        attendance_summaries = build_attendance_summaries(
            session,
            classrooms[:3] if not show_all else classrooms,
            target_date,
            attention_limit=0,
        )
    except Exception:
        logger.exception("staff portal attendance load failed", extra={"staff_user_id": str(staff_user.id)})
        attendance_error = "出席情報を取得できませんでした。再読み込みしてください。"

    try:
        schedule_items, schedule_remaining_count = build_schedule_items(
            session,
            staff_user,
            target_date,
            now,
        )
    except Exception:
        logger.exception("staff portal schedule load failed", extra={"staff_user_id": str(staff_user.id)})
        schedule_error = "予定を取得できませんでした。再読み込みしてください。"

    try:
        # Personal attention always covers every assigned classroom, independent
        # of the attendance cards' scope and three-card display limit.
        attention_classrooms, _ = classroom_scope(
            session,
            staff_user,
            target_date,
            unassigned_admin_all=False,
        )
        attention_summaries = build_attendance_summaries(
            session,
            attention_classrooms,
            target_date,
            attention_limit=0,
        )
        attendance_attention_count = sum(item.attention_count for item in attention_summaries)
        _survey_items, survey_pending_count = build_unanswered_survey_items(
            session,
            staff_user,
            now,
        )
    except Exception:
        logger.exception("staff portal attention load failed", extra={"staff_user_id": str(staff_user.id)})
        attention_error = "要確認情報を取得できませんでした。再読み込みしてください。"

    try:
        timeline_messages = build_timeline_messages(session)
    except Exception:
        logger.exception("staff portal timeline load failed", extra={"staff_user_id": str(staff_user.id)})
        timeline_error = "タイムラインを取得できませんでした。再読み込みしてください。"

    try:
        nursery_ref = _nursery_ref()
        plan_notifications = list_review_notifications(
            session,
            recipient_user_id=staff_user.id,
            nursery_ref=nursery_ref,
        )
        if staff_user.staff_role == "admin":
            pending_plan_documents = list_pending_review_documents(
                session,
                nursery_ref=nursery_ref,
            )
            daily_reapproval_ids = reopened_daily_ids(session, [
                document.id for document in pending_plan_documents
                if document.document_type == DocumentType.DAILY_PLAN.value
            ])
            # Review requests are represented by the authoritative queue above.
            plan_notifications = [
                notification
                for notification in plan_notifications
                if notification.notification_kind == REVIEW_OUTCOME
            ]
        pending_reflections, reflection_notifications = reflection_portal_items(
            session, staff_user.id, nursery_ref, staff_user.staff_role == "admin")
        plan_notifications.extend(reflection_notifications)
    except Exception:
        logger.exception(
            "staff portal plan notification load failed",
            extra={"staff_user_id": str(staff_user.id)},
        )
        plan_notification_error = "帳票通知を取得できませんでした。再読み込みしてください。"
        if staff_user.staff_role == "admin":
            approval_queue_errors.append(plan_notification_error)

    try:
        returned_document_reviews = session.exec(
            select(DocumentReviewRequest).where(
                DocumentReviewRequest.requested_by_user_id == staff_user.id,
                DocumentReviewRequest.status == "returned",
                DocumentReviewRequest.return_acknowledged_at.is_(None),
            )
        ).all()
    except Exception:
        logger.exception(
            "staff portal returned document reviews load failed",
            extra={"staff_user_id": str(staff_user.id)},
        )
        returned_review_error = "文書の確認依頼の差し戻し情報を取得できませんでした。再読み込みしてください。"

    returned_documents = []
    other_plan_notifications = []
    for notification in plan_notifications:
        if (
            notification.notification_kind == REVIEW_OUTCOME
            and notification.decision_status == "rejected"
        ):
            returned_documents.append({
                "kind_label": "計画文書・児童票",
                "title": notification.document_title,
                "decided_by_name": notification.decided_by_name or notification.requested_by_name,
                "note": notification.decision_comment,
                "returned_at": notification.created_at,
                "open_action": getattr(notification, "open_url", f"/plans/notifications/{notification.id}/open"),
                "dismiss_url": getattr(notification, "dismiss_url", f"/plans/notifications/{notification.id}/dismiss"),
            })
        else:
            other_plan_notifications.append(notification)
    plan_notifications = other_plan_notifications
    for item in returned_document_reviews:
        returned_documents.append({
            "kind_label": "文書の確認依頼",
            "title": item.title,
            "decided_by_name": item.decided_by_name or "管理者",
            "note": item.decision_note,
            "returned_at": item.decided_at or item.created_at,
            "url": f"/document-reviews/{item.id}",
            "dismiss_url": f"/document-reviews/{item.id}/dismiss-return",
        })
    returned_documents.sort(key=lambda item: item["returned_at"], reverse=True)

    if staff_user.staff_role == "admin":
        try:
            pending_notices = session.exec(
                select(Notice)
                .options(selectinload(Notice.workflow_actions))
                .where(Notice.status == NoticeStatus.pending_approval)
                .order_by(Notice.updated_at.desc())
            ).all()
        except Exception:
            logger.exception(
                "staff portal notice approval queue load failed",
                extra={"staff_user_id": str(staff_user.id)},
            )
            approval_queue_errors.append("お知らせの承認依頼を取得できませんでした。")

        try:
            pending_child_change_requests = session.exec(
                select(ChildProfileChangeRequest)
                .options(
                    selectinload(ChildProfileChangeRequest.child),
                    selectinload(ChildProfileChangeRequest.parent_account),
                )
                .where(
                    ChildProfileChangeRequest.status
                    == ChildProfileChangeRequestStatus.pending
                )
                .order_by(ChildProfileChangeRequest.submitted_at.desc())
            ).all()
        except Exception:
            logger.exception(
                "staff portal child profile approval queue load failed",
                extra={"staff_user_id": str(staff_user.id)},
            )
            approval_queue_errors.append("園児情報変更の承認依頼を取得できませんでした。")

        if parent_auth_is_local_password():
            try:
                pending_parent_registrations = list_pending_parent_registrations(session)
            except Exception:
                logger.exception(
                    "staff portal parent registration approval queue load failed",
                    extra={"staff_user_id": str(staff_user.id)},
                )
                approval_queue_errors.append("保護者の初回登録の承認依頼を取得できませんでした。")

    approval_queue_items = list(pending_reflections)
    for document in pending_plan_documents:
        kind_label = DOCUMENT_TYPE_LABELS.get(document.document_type, document.document_type)
        if document.id in daily_reapproval_ids:
            kind_label = "日案（再承認）"
        approval_queue_items.append(
            {
                "kind": "plan",
                "kind_label": kind_label,
                "title": (
                    daily_plan_title(document.target_date, document.classroom_ref)
                    if document.document_type == DocumentType.DAILY_PLAN.value and document.target_date
                    else document.title
                ),
                "requester_name": document.owner_name,
                "requested_at": document.updated_at,
                "url": f"/plans/documents/{document.id}",
            }
        )
    for notice in pending_notices:
        submitted_actions = [
            action for action in notice.workflow_actions if action.action == "submitted"
        ]
        latest_submission = max(
            submitted_actions,
            key=lambda action: (action.created_at, action.id or 0),
            default=None,
        )
        approval_queue_items.append(
            {
                "kind": "notice",
                "kind_label": "お知らせ",
                "title": notice.title,
                "requester_name": (
                    latest_submission.actor_name
                    if latest_submission is not None
                    else notice.created_by or "職員"
                ),
                "requested_at": (
                    latest_submission.created_at
                    if latest_submission is not None
                    else notice.updated_at
                ),
                "url": f"/notices/{notice.id}/preview",
            }
        )
    for change_request in pending_child_change_requests:
        child_name = (
            change_request.child.full_name
            if change_request.child is not None
            else f"園児ID {change_request.child_id}"
        )
        requester_name = (
            change_request.parent_account.display_name
            if change_request.parent_account is not None
            else "保護者"
        )
        approval_queue_items.append(
            {
                "kind": "child_change",
                "kind_label": "園児情報変更",
                "title": f"{child_name}さんの変更申請",
                "requester_name": requester_name,
                "requested_at": change_request.submitted_at,
                "url": f"/child-change-requests/{change_request.id}",
            }
        )
    for registration in pending_parent_registrations:
        approval_queue_items.append(
            {
                "kind": "parent_registration",
                "kind_label": "保護者の初回登録",
                "title": (
                    f"{registration.child_name}さんの初回入力"
                    if registration.child_name
                    else f"{registration.display_name}さんの登録申請"
                ),
                "requested_at": registration.submitted_at or registration.created_at,
                "url": f"/parent-accounts/{registration.parent_account_id}/authentication#registration-{registration.registration_id}",
            }
        )
    if current_user.is_admin:
        for item in session.exec(select(DocumentReviewRequest).where(DocumentReviewRequest.status == "pending")).all():
            approval_queue_items.append({"kind": "document_review", "kind_label": "文書の確認依頼",
                "title": item.title, "requester_name": item.requested_by_name, "requested_at": item.created_at,
                "url": f"/document-reviews/{item.id}"})
    extra_attention = []
    try:
        extra_approvals, extra_attention = _facility_items(request, session, staff_user)
        approval_queue_items.extend(extra_approvals)
    except Exception:
        session.rollback()
        logger.exception("staff portal extension load failed")
        attention_error = "要確認情報を取得できませんでした。再読み込みしてください。"
        if current_user.is_admin:
            approval_queue_errors.append("追加機能の承認依頼を取得できませんでした。")
    approval_queue_items.sort(key=lambda item: item["requested_at"], reverse=True)

    attention_count = attendance_attention_count + survey_pending_count + len(extra_attention)
    assignment_names = list(dict.fromkeys(item.classroom.name for item in assignment_views))
    display_assignment_names = assignment_names[:3]
    assignment_remaining_count = max(len(assignment_names) - len(display_assignment_names), 0)
    classroom_remaining_count = max(len(classrooms) - len(attendance_summaries), 0)

    from terminal_monitor_service import terminal_statuses
    terminal_alerts = [row for row in terminal_statuses(session) if row["stale"]] if current_user.is_admin else []
    response = templates.TemplateResponse(
        request,
        "portal/index.html",
        {
            "request": request,
            "current_user": current_user,
            **reflection_reminder_context(session, staff_user.id),
            "staff_record": staff_user,
            "greeting": greeting_for(local_current),
            "terminal_alerts": terminal_alerts,
            "portal_date": format_portal_date(target_date),
            "target_date": target_date,
            "updated_time": local_current.strftime("%H:%M"),
            "assignment_names": display_assignment_names,
            "assignment_remaining_count": assignment_remaining_count,
            "attendance_summaries": attendance_summaries,
            "classroom_remaining_count": classroom_remaining_count,
            "attendance_error": attendance_error,
            "schedule_items": schedule_items,
            "schedule_remaining_count": schedule_remaining_count,
            "schedule_error": schedule_error,
            "next_schedule": next_schedule_item(schedule_items),
            "attention_count": attention_count,
            "attention_error": attention_error,
            "attention_url": "/staff/attention",
            "extra_attention": extra_attention,
            "timeline_messages": timeline_messages,
            "timeline_error": timeline_error,
            "plan_notifications": plan_notifications,
            "unread_plan_notification_count": sum(
                1 for notification in plan_notifications if notification.read_at is None
            ),
            "plan_notification_error": plan_notification_error,
            "returned_documents": returned_documents,
            "returned_document_count": len(returned_documents),
            "returned_review_error": returned_review_error,
            "approval_queue_items": approval_queue_items,
            "approval_queue_count": len(approval_queue_items),
            "approval_queue_errors": approval_queue_errors,
            "present_count": sum(item.present_count for item in attendance_summaries),
            "show_all": show_all,
            "can_show_all": True,
        },
    )
    return _no_store(response)


def _render_staff_attention(
    request: Request,
    *,
    current_user,
    staff_user: User,
    session: Session,
    scope: str,
):
    now = utc_now()
    local_current = localize_datetime(now, staff_user.timezone)
    target_date = local_current.date()
    show_all = staff_user.staff_role == "admin" and scope == "all"
    error_message = ""
    attendance_items = []
    survey_items = []
    extra_attention = []

    try:
        classrooms, _ = classroom_scope(
            session,
            staff_user,
            target_date,
            show_all=show_all,
            unassigned_admin_all=False,
        )
        summaries = build_attendance_summaries(
            session,
            classrooms,
            target_date,
            attention_limit=None,
        )
        attendance_items = [
            detail
            for summary in summaries
            for detail in summary.attention_items
        ]
        survey_items, _pending_count = build_unanswered_survey_items(
            session,
            staff_user,
            now,
            limit=None,
        )
        _, extra_attention = _facility_items(request, session, staff_user)
    except Exception:
        logger.exception("staff attention page load failed", extra={"staff_user_id": str(staff_user.id)})
        error_message = "要確認情報を取得できませんでした。再読み込みしてください。"

    attention_items = attendance_items + survey_items + extra_attention
    response = templates.TemplateResponse(
        request,
        "portal/attention.html",
        {
            "request": request,
            "current_user": current_user,
            "staff_record": staff_user,
            "portal_date": format_portal_date(target_date),
            "attention_items": attention_items,
            "attention_count": len(attention_items),
            "attendance_attention_count": len(attendance_items),
            "survey_attention_count": len(survey_items),
            "extra_attention": extra_attention,
            "attention_error": error_message,
            "show_all": show_all,
            "can_show_all": staff_user.staff_role == "admin",
        },
    )
    return _no_store(response)


def _portal_response(
    request: Request,
    *,
    current_user,
    session: Session,
    scope: str,
):
    if current_user is None or current_user.user_id is None:
        return _render_login_prompt(request)
    staff_user = session.get(User, current_user.user_id)
    if staff_user is None or not staff_user.is_active:
        return _render_login_prompt(request)
    return _render_staff_home(
        request,
        current_user=current_user,
        staff_user=staff_user,
        session=session,
        scope=scope,
    )


@router.get("/", response_class=HTMLResponse)
def portal_home(
    request: Request,
    scope: str = Query(default="assigned"),
    current_user=Depends(get_optional_current_staff_user),
    session: Session = Depends(get_session),
):
    return _portal_response(
        request,
        current_user=current_user,
        session=session,
        scope=scope,
    )


@router.get("/staff/portal", response_class=HTMLResponse)
def staff_portal_alias(
    request: Request,
    scope: str = Query(default="assigned"),
    current_user=Depends(get_optional_current_staff_user),
    session: Session = Depends(get_session),
):
    if current_user is None or current_user.user_id is None:
        return RedirectResponse(url="/staff/login?redirect=/staff/portal", status_code=303)
    return _portal_response(
        request,
        current_user=current_user,
        session=session,
        scope=scope,
    )


@router.get("/staff/attention", response_class=HTMLResponse)
def staff_attention(
    request: Request,
    scope: str = Query(default="assigned"),
    current_user=Depends(get_optional_current_staff_user),
    session: Session = Depends(get_session),
):
    if current_user is None or current_user.user_id is None:
        return RedirectResponse(url="/staff/login?redirect=/staff/attention", status_code=303)
    staff_user = session.get(User, current_user.user_id)
    if staff_user is None or not staff_user.is_active:
        return RedirectResponse(url="/staff/login?redirect=/staff/attention", status_code=303)
    return _render_staff_attention(
        request,
        current_user=current_user,
        staff_user=staff_user,
        session=session,
        scope=scope,
    )


@router.get("/staff/reflection-reminders", response_class=HTMLResponse)
def reflection_reminder_partial(request: Request,
        current_user=Depends(get_optional_current_staff_user), session: Session = Depends(get_session)):
    staff = session.get(User, current_user.user_id) if current_user and current_user.user_id else None
    if staff is None or not staff.is_active:
        return _no_store(HTMLResponse("ログインしてください。", status_code=401))
    context = reflection_reminder_context(session, staff.id)
    return _no_store(templates.TemplateResponse(request, "plan_docs/_reflection_reminders.html",
        {"current_user": current_user, **context}))
