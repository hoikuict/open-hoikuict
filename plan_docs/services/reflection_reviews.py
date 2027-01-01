"""Separate reflection drafts and immutable review snapshots; never change plan approval."""
from types import SimpleNamespace
from copy import deepcopy
from datetime import date, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlmodel import select

from models import User
from time_utils import local_today, utc_now
from ..contracts import DocumentType, DocumentStatus
from ..db_models import PlanDocumentRow, PlanReflectionApprovalCancellationRow as Cancellation
from ..db_models import PlanReflectionDraftRow as Draft, PlanReflectionReviewRow as Review
from ..db_models import PlanReflectionNotificationRow as Notification, PlanDailyReflectionRow
from .daily_date_changes import pending_date_change
from .daily_reflections import reflection_for_document

LABELS = {"draft": "下書き", "pending": "承認待ち", "approved": "承認済み",
          "returned": "差戻し", "withdrawn": "取下げ"}
WEEKLY_PERIOD = -2
DAILY_PERIOD = -1
REOPENED_LABEL = "修正中・再提出が必要"
CANCELLATION_NOTIFICATION_KIND = "approval_canceled"
CANCELLATION_DECISION_STATUS = "reflection_approval_canceled"


def begin(session):
    conn = session.connection()
    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def layout(document):
    if document.document_type == DocumentType.WEEKLY_PLAN:
        start = date.fromisoformat(document.week_start_date)
        return [f"{start.isoformat()}〜{(start + timedelta(days=6)).isoformat()}"], ["評価・反省"]
    if document.document_type == DocumentType.DAILY_PLAN:
        return ["その日の振り返り"], ["振り返り"]
    return annual_layout(document.annual_sheet["age"])


def annual_layout(age):
    months = ["4月〜5月", "6月〜8月", "9月〜12月", "1月〜3月"] if age < 2 else ["4月〜6月", "7月〜9月", "10月〜12月", "1月〜3月"]
    if age == 5:
        months[2] = "月〜月"  # Retain the supplied form's unspecified months.
    return [f"{roman}期（{month}）" for roman, month in zip("ⅠⅡⅢⅣ", months)], ["生活", "遊び"] if age < 3 else ["基本的事項", "五領域"]


def validate_period(document, period):
    valid = (document.document_type == DocumentType.WEEKLY_PLAN and document.weekly_sheet and period == WEEKLY_PERIOD) or (document.document_type == DocumentType.DAILY_PLAN and period == -1) or (
        document.document_type == DocumentType.ANNUAL_PLAN and document.annual_sheet and period in range(4))
    if not valid:
        raise HTTPException(404, "反省欄が見つかりません")


def daily_submission_date(document) -> date | None:
    if document.document_type != DocumentType.DAILY_PLAN:
        return None
    value = document.target_date
    try:
        target = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return target if target.isoformat() == value else None


def daily_submission_block(document, *, today: date | None = None, pending=None) -> str:
    if document.document_type != DocumentType.DAILY_PLAN:
        return ""
    if pending is not None:
        destination = next((item["to_date"] for item in pending.changes if item["document_id"] == document.id), None)
        if destination:
            return (f"日付変更の承認待ちです（{document.target_date} → {destination}）。今は下書きだけ保存できます。"
                    "承認後は下書きを引き継ぎ、変更後の対象日から提出できます。")
        return "この日案は日付変更に伴う取り消しの承認待ちです。下書きを保存すると日案を取り消せません。"
    target = daily_submission_date(document)
    if target is None:
        return "日案の対象日を確認できません。対象日を確認してから提出・承認してください。"
    if target <= (today if today is not None else local_today("Asia/Tokyo")):
        return ""
    return f"振り返りは{target.year}年{target.month}月{target.day}日 0:00（日本時間）から提出・承認できます。"


def require_daily_submission_day(session, document, *, today: date | None = None) -> None:
    pending = session.exec(pending_date_change(document.id)).first() if document.document_type == DocumentType.DAILY_PLAN else None
    if message := daily_submission_block(document, today=today, pending=pending):
        raise HTTPException(409, message)


def draft_for(session, document_id, period, *, lock=False):
    query = select(Draft).where(Draft.document_id == document_id, Draft.period == period)
    return session.exec(query.with_for_update() if lock else query).first()


def latest_review(session, draft):
    return session.exec(select(Review).where(Review.draft_id == draft.id).order_by(Review.id.desc())).first() if draft else None


def cancellation_for(session, review_id):
    return session.exec(select(Cancellation).where(Cancellation.review_id == review_id)).first()


def cancellations_for(session, review_ids):
    ids = tuple(review_ids)
    if not ids:
        return {}
    return {event.review_id: event for event in session.exec(select(Cancellation).where(Cancellation.review_id.in_(ids))).all()}


def previous_canceled_approval(session, draft_id, *, before_review_id=None):
    query = select(Review).join(Cancellation, Cancellation.review_id == Review.id).where(Review.draft_id == draft_id)
    if before_review_id is not None:
        query = query.where(Review.id < before_review_id)
    return session.exec(query.order_by(Review.id.desc())).first()


def state(session, document, period):
    validate_period(document, period)
    draft = draft_for(session, document.id, period)
    review = latest_review(session, draft)
    columns = layout(document)[1]
    legacy = reflection_for_document(session, document.id) if period == -1 else None
    initial = [document.weekly_sheet.get("reflection", "")] if period == WEEKLY_PERIOD else [legacy.body] if legacy else [""] * len(columns)
    result = {"values": list(draft.values) if draft else initial,
              "version": draft.version if draft else 0, "status": draft.status if draft else "draft",
              "label": LABELS[draft.status] if draft else "下書き", "review_id": review.id if review else None,
              "updated_at": draft.updated_at.isoformat() if draft else None,
              "comment": review.decision_comment if review and draft.status == "returned" else "",
              "locked": bool(draft and draft.status in ("pending", "approved"))}
    if period == DAILY_PERIOD and review is not None:
        canceled = cancellation_for(session, review.id)
        if canceled is not None:
            result["cancellation"] = {"review_id": canceled.review_id, "actor_name": canceled.actor_name,
                                      "reason": canceled.reason, "canceled_at": canceled.canceled_at}
            if draft.status == "draft":
                result.update(label=REOPENED_LABEL, comment=canceled.reason)
        result["reapproval"] = bool(review.snapshot.get("reapproval"))
        if result["reapproval"] and draft.status == "approved":
            result["label"] = "再承認済み"
    return result


def sync_daily(session, draft, actor_ref):
    if draft.period != -1:
        return
    row = reflection_for_document(session, draft.document_id)
    if row is None:
        row = PlanDailyReflectionRow(document_id=draft.document_id, updated_by=actor_ref)
    row.body, row.updated_by, row.updated_at = draft.values[0], actor_ref, utc_now()
    submitted = draft.status in ("pending", "approved")
    row.status = "submitted" if submitted else "draft"
    row.submitted_by = (row.submitted_by or actor_ref) if submitted else None
    row.submitted_at = (row.submitted_at or row.updated_at) if submitted else None
    session.add(row)


def save_draft(session, document, period, values, version, actor_ref):
    validate_period(document, period)
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(409, "保管済みの文書は編集できません")
    if len(values) != len(layout(document)[1]) or any(not isinstance(v, str) or len(v) > 20000 for v in values):
        raise HTTPException(422, "反省の入力内容を確認してください")
    row = draft_for(session, document.id, period, lock=True)
    if (row.version if row else 0) != version:
        raise HTTPException(409, "他の保存と競合しました。入力を保持したまま、別画面で最新版を確認してください")
    if row and row.status in ("pending", "approved"):
        if row.values == values:
            return row
        raise HTTPException(409, "承認依頼中・承認済みの反省は、取下げまたは修正操作をしてから編集してください")
    if row is None:
        row = Draft(document_id=document.id, period=period, values=list(values), updated_by=actor_ref)
    elif row.values != values:
        row.values, row.version = list(values), row.version + 1
    row.updated_by, row.updated_at = actor_ref, utc_now()
    session.add(row)
    session.flush()
    sync_daily(session, row, actor_ref)
    return row


def snapshot(document, period, values):
    periods, columns = layout(document)
    if period == WEEKLY_PERIOD:
        sheet = deepcopy(document.weekly_sheet)
        sheet.pop("reflection", None)
        return {"title": f"週案の評価・反省（{document.classroom_ref}・{periods[0]}）",
                "classroom": document.classroom_ref, "owner": document.owner_name,
                "columns": columns, "values": list(values), "period": period,
                "weekly_plan": {"sheet": sheet, "week_start": document.week_start_date,
                                "period": periods[0], "title": document.title,
                                "status_label": document.status_label}}
    name = "日案の振り返り" if period == -1 else "年間指導計画反省"
    scope = document.target_date if period == -1 else f"{document.school_year}年度・{periods[period]}"
    return {"title": f"{name}（{document.classroom_ref}・{scope}）", "classroom": document.classroom_ref,
            "owner": document.owner_name, "columns": columns, "values": list(values), "period": period}


def request_review(session, document, period, version, user):
    validate_period(document, period)
    require_daily_submission_day(session, document)
    row = draft_for(session, document.id, period, lock=True)
    last = latest_review(session, row)
    if last and row.status == "pending" and last.status == "pending" and last.draft_version == version:
        return last  # Double-click/retry of the same confirmed version.
    if not row or row.version != version or row.status in ("pending", "approved"):
        raise HTTPException(409, "反省が更新されました。確認画面を開き直してください")
    if not any(value.strip() for value in row.values):
        raise HTTPException(422, "承認を依頼する反省を入力してください")
    review_snapshot = snapshot(document, period, row.values)
    if period == DAILY_PERIOD and previous_canceled_approval(session, row.id) is not None:
        review_snapshot["reapproval"] = True
    review = Review(draft_id=row.id, document_id=document.id, nursery_ref=document.nursery_ref,
                    draft_version=version, snapshot=review_snapshot,
                    requested_by=user.actor_ref, requested_by_name=user.name)
    session.add(review)
    session.flush()
    row.status, row.version = "pending", row.version + 1
    session.add(row)
    sync_daily(session, row, user.actor_ref)
    for admin in session.exec(select(User).where(User.is_active.is_(True), User.staff_role == "admin")).all():
        session.add(Notification(review_id=review.id, recipient_user_id=admin.id))
    session.flush()
    return review


def _resolve_notifications(session, review_id, at, *, kind=None):
    query = select(Notification).where(Notification.review_id == review_id, Notification.resolved_at.is_(None))
    if kind is not None:
        query = query.where(Notification.kind == kind)
    for notification in session.exec(query).all():
        notification.resolved_at = at
        session.add(notification)


def _notify_requester(session, review, kind):
    try:
        recipient = session.get(User, UUID(review.requested_by.removeprefix("staff:")))
    except ValueError:
        recipient = None
    if recipient and recipient.is_active:
        session.add(Notification(review_id=review.id, recipient_user_id=recipient.id, kind=kind))


def transition(session, review, action, user, comment="", *, document=None):
    row = session.exec(select(Draft).where(Draft.id == review.draft_id).with_for_update()).first()
    last = latest_review(session, row)
    if last is None or last.id != review.id:
        raise HTTPException(409, "新しい承認依頼があります。最新版を開いてください")
    if document is None:
        document = session.get(PlanDocumentRow, review.document_id)
    if document is None or document.id != review.document_id:
        raise HTTPException(404, "文書が見つかりません")
    if document.status == DocumentStatus.ARCHIVED:
        raise HTTPException(409, "保管済みの文書は変更できません")
    is_daily = document.document_type == DocumentType.DAILY_PLAN
    now = utc_now()
    comment = comment.strip()
    if action in ("approve", "return", "cancel_approval"):
        if not user.is_admin:
            raise HTTPException(403, "管理者権限が必要です")
        if action == "return" and not comment:
            raise HTTPException(422, "差戻し理由を入力してください")
    elif action == "withdraw":
        if not user.is_admin and review.requested_by != user.actor_ref:
            raise HTTPException(403, "依頼した職員または管理者が取り下げてください")
    elif action != "revise":
        raise HTTPException(422, "操作を確認してください")
    if action == "cancel_approval":
        if not is_daily or row.period != DAILY_PERIOD:
            raise HTTPException(422, "日案の振り返りの承認だけを取り消せます")
        if row.status != "approved" or review.status != "approved" or cancellation_for(session, review.id) is not None:
            raise HTTPException(409, "最新の承認済みの振り返りだけ取り消せます")
        if not 0 < len(comment) <= 400:
            raise HTTPException(422, "取り消し理由を1〜400文字で入力してください")
        session.add(Cancellation(review_id=review.id, actor_ref=user.actor_ref, actor_name=user.name,
                                 reason=comment, canceled_at=now))
        row.status = "draft"
        _resolve_notifications(session, review.id, now, kind="review_outcome")
        _notify_requester(session, review, CANCELLATION_NOTIFICATION_KIND)
    elif action == "revise":
        if is_daily:
            raise HTTPException(403, "日案の振り返りの承認は管理者に取り消しを依頼してください")
        if row.status != "approved" or review.status != "approved":
            raise HTTPException(409, "この反省は修正を開始できません")
        row.status = "draft"  # Keep the earlier approval and its snapshot unchanged.
    else:
        if row.status != "pending" or review.status != "pending":
            raise HTTPException(409, "この依頼は既に処理されています")
        if action == "approve":
            require_daily_submission_day(session, document)
        review.status = {"approve": "approved", "return": "returned", "withdraw": "withdrawn"}[action]
        review.decided_by, review.decided_by_name = user.actor_ref, user.name
        review.decision_comment, review.decided_at = comment, now
        row.status = review.status
        session.add(review)
        _resolve_notifications(session, review.id, now)
        if action in ("approve", "return"):
            _notify_requester(session, review, "review_outcome")
    row.version, row.updated_by, row.updated_at = row.version + 1, user.actor_ref, now
    session.add(row)
    sync_daily(session, row, user.actor_ref)


def input_url(document_id, period):
    if period == WEEKLY_PERIOD:
        return f"/plans/weekly-library?document_id={document_id}#weekly-reflection-editor"
    return f"/plans/documents/{document_id}#daily-reflection-heading" if period == -1 else f"/plans/annual-library?document_id={document_id}#annual-reflection-editor"


def weekly_display(session, document):
    """Project the separate draft for reading/printing, never write it into the plan."""
    if not document.weekly_sheet:
        return document
    result = deepcopy(document)
    text = state(session, document, WEEKLY_PERIOD)["values"][0]
    result.weekly_sheet["reflection"] = text
    for section in result.sections:
        if section.section_key == "weekly_reflection":
            section.body = text
    return result


def portal_items(session, user_id, nursery_ref, admin=False):
    queue = []
    if admin:
        for review in session.exec(select(Review).where(Review.nursery_ref == nursery_ref, Review.status == "pending")).all():
            reapproval = review.snapshot.get("period") == DAILY_PERIOD and review.snapshot.get("reapproval")
            queue.append({"kind": "reflection", "kind_label": "振り返りの再承認" if reapproval else "反省の承認", "title": review.snapshot["title"],
                          "requester_name": review.requested_by_name, "requested_at": review.created_at,
                          "url": f"/plans/reflection-reviews/{review.id}"})
    notifications = []
    rows = session.exec(select(Notification, Review, Cancellation).join(Review, Review.id == Notification.review_id)
                        .outerjoin(Cancellation, Cancellation.review_id == Review.id).where(
        Notification.recipient_user_id == user_id, Notification.resolved_at.is_(None), Review.nursery_ref == nursery_ref)).all()
    for n, r, cancellation in rows:
        if n.kind == "review_request" and not admin:
            continue
        canceled = n.kind == CANCELLATION_NOTIFICATION_KIND
        if canceled and cancellation is None:
            continue
        kind = "review_outcome" if canceled else n.kind
        decision_status = {"returned": "rejected"}.get(r.status, r.status)
        if canceled:
            decision_status = CANCELLATION_DECISION_STATUS
        reapproval = r.snapshot.get("period") == DAILY_PERIOD and bool(r.snapshot.get("reapproval"))
        if not canceled and r.status == "approved" and reapproval:
            decision_status = "reapproved"
        notifications.append(SimpleNamespace(id=n.id, document_title=r.snapshot["title"],
            notification_kind=kind, decision_status=decision_status,
            reflection_reapproval=reapproval,
            decided_by_name=cancellation.actor_name if canceled else r.decided_by_name,
            decision_comment=cancellation.reason if canceled else r.decision_comment, requested_by_name=r.requested_by_name,
            created_at=n.created_at, read_at=n.read_at, open_url=f"/plans/reflection-notifications/{n.id}/open",
            dismiss_url=f"/plans/reflection-notifications/{n.id}/dismiss"))
    return queue, notifications
