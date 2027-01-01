from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlmodel import select

from ..auth_adapter import CurrentUser, require_actor, require_admin, require_can_edit
from ..contracts import STATUS_LABELS as PLAN_STATUS_LABELS, DocumentStatus, DocumentType
from ..db_models import PlanDocumentRow
from ..models import daily_plan_title
from ..services.daily_date_changes import DailyDateChangeError, DailyDateChanges
from ..services.daily_reflections import reflection_for_document, reflection_state_label
from ..store import DocumentRepositoryDep
from ..templating import render_template


router = APIRouter(tags=["daily-plan-date-changes"])

KIND_LABELS = {"correction": "日付の訂正", "move": "予定の移動"}
RESOLUTION_LABELS = {
    "swap": "2日分を入れ替える",
    "relocate": "先にある日案を別の日へ移す",
    "withdraw": "先にある日案を取り消して変更する",
}
STATUS_LABELS = {
    "pending": "承認待ち",
    "ready": "日付変更を確定できます",
    "applied": "日付変更済み",
    "completed": "日付変更済み",
    "declined": "却下",
    "withdrawn": "依頼を取り下げ済み",
    "stale": "再依頼が必要",
}
NOTICES = {
    "changed": "日案の日付を変更しました。",
    "requested": "管理者に日付変更を依頼しました。",
    "approved": "日付変更の依頼を承認し、日案の日付を変更しました。",
    "declined": "日付変更の依頼を却下しました。",
    "withdrawn": "日付変更の依頼を取り下げました。",
    "applied": "日案の日付を変更しました。",
}


def _visible(document, user):
    return (
        document is not None
        and document.document_type == DocumentType.DAILY_PLAN
        and document.nursery_ref == user.nursery_ref
        and user.can_access_classroom(document.classroom_ref)
    )


def _service(repository, user):
    def can_edit(document):
        return (
            bool(user.actor_ref) and _visible(document, user) and user.can_edit
        )

    def can_edit_normal(document):
        return can_edit(document) and (
            document.daily_revision_phase not in {"editing", "pending"}
            or document.actor_ref == user.actor_ref
        )

    return DailyDateChanges(
        repository, actor_ref=user.actor_ref, actor_name=user.name,
        can_view=lambda document: _visible(document, user),
        can_edit=can_edit, can_edit_normal=can_edit_normal, manager=user.is_admin,
    )


def _daily_document(document_id, service):
    try:
        return service.source(document_id)
    except DailyDateChangeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _page(request, name, user, *, status=200, **context):
    response = render_template(request, name, user=user, **context)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def _display_plan_statuses(changes):
    return [
        {
            **change,
            "planned_status_label": (
                change.get("status_label") or PLAN_STATUS_LABELS.get(change.get("status"), "")
            ) if change.get("to_date") else "取消済み",
        }
        for change in changes
    ]


def _date_page(request, user, repository, document, values, *, preview=None, error=None):
    target = (preview or {}).get("target") if error is None else error.target
    target_record_status = ""
    if target is not None:
        reflection = reflection_for_document(repository.session, target.id)
        execution_changes = repository.list_execution_changes(target.id)
        target_record_status = f"{reflection_state_label(reflection)} ／ 実施変更{'あり' if execution_changes else 'なし'}"
    display_preview = {**preview, "changes": _display_plan_statuses(preview["changes"])} if preview else None
    return _page(
        request, "documents/date_change.html", user, document=document, values=values,
        preview=display_preview, target=target, target_record_status=target_record_status,
        error=str(error) if error is not None else "",
        option_errors=error.option_errors if error is not None else (preview or {}).get("option_errors", {}),
        status=error.status_code if error is not None else 200,
    )


@router.get("/documents/{document_id}/date-change")
def daily_date_change_form(document_id: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_can_edit(user, request)
    document = _daily_document(document_id, _service(repository, user))
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(status_code=409, detail="取消・保管済みの日案の日付は変更できません")
    return _date_page(request, user, repository, document, {"kind": "", "target_date": ""})


@router.post("/documents/{document_id}/date-change")
def daily_date_change(
    document_id: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep,
    intent: Annotated[str, Form()] = "preview",
    target_date: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = "",
    resolution: Annotated[str, Form()] = "",
    relocate_date: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    cancel_reason: Annotated[str, Form()] = "",
    token: Annotated[str, Form()] = "",
):
    require_can_edit(user, request)
    service = _service(repository, user)
    document = _daily_document(document_id, service)
    values = {
        "target_date": target_date, "kind": kind, "resolution": resolution,
        "relocate_date": relocate_date, "reason": reason, "cancel_reason": cancel_reason,
    }
    try:
        if intent == "preview":
            preview = service.preview(document_id, **values)
            return _date_page(request, user, repository, document, values, preview=preview)
        if intent == "apply":
            service.apply(document_id, token=token, **values)
            return RedirectResponse(f"/plans/documents/{document_id}?date_change=changed", status_code=303)
        if intent == "submit":
            result = service.submit(document_id, token=token, **values)
            return RedirectResponse(f"/plans/date-change-requests/{result.id}?notice=requested", status_code=303)
    except DailyDateChangeError as exc:
        return _date_page(request, user, repository, document, values, error=exc)
    raise HTTPException(status_code=400, detail="日付変更の操作が正しくありません")


def _request_state(row):
    return {"submitted": "pending", "canceled": "withdrawn", "cancelled": "withdrawn"}.get(row.state, row.state)


def _request_cards(rows, user, repository):
    # Link to the current plan by its current title. Keep the request's original dates for comparison.
    ids = {change["document_id"] for row in rows for change in row.changes}
    plan = PlanDocumentRow
    titles = {}
    if ids:
        for doc_id, day, classroom, title in repository.session.exec(select(
            plan.id, plan.target_date, plan.classroom_ref, plan.title,
        ).where(plan.id.in_(ids), plan.nursery_ref == user.nursery_ref)):
            titles[doc_id] = daily_plan_title(day, classroom) if day else title
    return [_request_card(row, user, titles) for row in rows]


def _request_card(row, user, titles):
    state = _request_state(row)
    is_requester = bool(user.actor_ref and user.actor_ref == row.requester_ref)
    private = user.is_admin or is_requester
    # Old ready/applied requests may already have reopened approved plans.
    # Their stored proposal is not evidence of the approval status after the change.
    show_plan_statuses = state == "pending" or (state == "completed" and not row.reopen_ids)
    show_confirmation = private and (
        state == "completed" or (state in {"ready", "applied"} and bool(row.reopen_ids))
    )
    changes = [{**item, "title": titles.get(item["document_id"], item.get("title", ""))} for item in row.changes]
    return {
        "id": row.id, "status": state, "status_label": STATUS_LABELS.get(state, state),
        "source_id": row.source_document_id, "created_at": row.created_at,
        "requester_name": row.requester_name if private else "",
        "kind_label": KIND_LABELS.get(row.kind, row.kind),
        "resolution_label": RESOLUTION_LABELS.get(row.resolution, ""),
        "reason": row.reason if private else "",
        "decision_reason": row.decision_reason if private else "",
        "cancel_reason": row.cancel_reason if private else "",
        "decided_by_name": row.decided_by_name if show_confirmation else None,
        "decided_at": row.decided_at if show_confirmation else None,
        "changes": _display_plan_statuses(changes) if show_plan_statuses else changes,
        "show_plan_statuses": show_plan_statuses,
        "can_approve": user.is_admin and state == "pending",
        "can_decline": user.is_admin and state == "pending",
        "can_withdraw": is_requester and state == "pending",
        "can_apply": is_requester and user.can_edit and state == "ready",
    }


def detail_date_context(repository, user, document, request):
    if document.document_type != DocumentType.DAILY_PLAN or not user.actor_ref:
        return {}
    service = _service(repository, user)
    rows = service.list(user.nursery_ref, document_id=document.id)
    history = service.history(document.id)
    return {
        "can_request_daily_date_change": user.can_edit and document.status != DocumentStatus.ARCHIVED,
        "daily_date_change_requests": _request_cards(rows, user, repository),
        "daily_date_change_history": history,
        "daily_date_change_notice": NOTICES.get(request.query_params.get("date_change"), ""),
        "daily_date_change_canceled": service.is_canceled(document.id),
    }


def date_change_request_count(repository, user):
    if not user.actor_ref:
        return 0
    return sum(
        (_request_state(row) == "pending" and user.is_admin)
        or (_request_state(row) == "ready" and row.requester_ref == user.actor_ref)
        for row in _service(repository, user).list(user.nursery_ref)
    )


def _request_or_404(service, request_id):
    try:
        row = service.get(request_id)
    except DailyDateChangeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="日付変更の依頼が見つかりません")
    return row


@router.get("/date-change-requests")
def daily_date_change_requests(request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_actor(user, request)
    service = _service(repository, user)
    rows = service.list(user.nursery_ref)
    return _page(
        request, "date_change_requests/index.html", user,
        daily_date_change_requests=_request_cards(rows, user, repository),
        notice=NOTICES.get(request.query_params.get("notice"), ""),
    )


@router.get("/date-change-requests/{request_id}")
def daily_date_change_request(request_id: int, request: Request, user: CurrentUser, repository: DocumentRepositoryDep):
    require_actor(user, request)
    service = _service(repository, user)
    row = _request_or_404(service, request_id)
    return _page(
        request, "date_change_requests/index.html", user, request_detail=True,
        daily_date_change_requests=_request_cards([row], user, repository),
        notice=NOTICES.get(request.query_params.get("notice"), ""),
    )


@router.post("/date-change-requests/{request_id}/{action}")
def decide_daily_date_change_request(
    request_id: int, action: str, request: Request, user: CurrentUser, repository: DocumentRepositoryDep,
    reason: Annotated[str, Form()] = "",
):
    if action in {"approve", "decline"}:
        require_admin(user, request)
    elif action in {"withdraw", "apply"}:
        require_can_edit(user, request)
    else:
        raise HTTPException(status_code=404, detail="日付変更の操作が見つかりません")
    service = _service(repository, user)
    _request_or_404(service, request_id)
    try:
        if action == "apply":
            result = service.apply_request(request_id)
            notice = "applied"
        else:
            result = service.decide(request_id, action="cancel" if action == "withdraw" else action, reason=reason)
            notice = {"approve": "approved", "decline": "declined", "withdraw": "withdrawn"}[action]
    except DailyDateChangeError as exc:
        row = _request_or_404(service, request_id)
        return _page(
            request, "date_change_requests/index.html", user, status=exc.status_code,
            request_detail=True, daily_date_change_requests=_request_cards([row], user, repository),
            error=str(exc), decision_reason=reason,
        )
    if _request_state(result) == "stale":
        return _page(
            request, "date_change_requests/index.html", user, status=409, request_detail=True,
            daily_date_change_requests=_request_cards([result], user, repository),
            error="対象の日案が更新されました。最新の内容を確認してから、日付変更を依頼し直してください。",
        )
    return RedirectResponse(f"/plans/date-change-requests/{request_id}?notice={notice}", status_code=303)
