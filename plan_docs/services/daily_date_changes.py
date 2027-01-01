from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

from sqlalchemy import case, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, select

from time_utils import utc_now

from ..contracts import DocumentStatus, DocumentType
from ..db_models import (
    PlanDailyDateChangeRequestRow,
    PlanDailyReflectionRow,
    PlanDocumentAction,
    PlanDocumentHeadRow,
    PlanDocumentRow,
    PlanExecutionChangeRow,
    PlanReflectionDraftRow,
    PlanReflectionReviewRow,
    PlanRevisionRow,
)
from ..models import PlanDocument, daily_plan_title
from ..store import ConcurrentUpdateError, InvalidStatusTransitionError, SqlModelDocumentRepository, _document_from_row
from .daily_plan_revisions import reopened_daily_ids


RequestRow = PlanDailyDateChangeRequestRow
ACTIVE_REQUEST_STATES = ("submitted", "ready", "applied")
CANCELED_SCOPE_PREFIX = "canceled:"
DATE_AUDIT_ACTIONS = ("daily_date_changed", "daily_date_duplicate_canceled")
OPERATIONS = ("swap", "relocate", "withdraw")
_PROCESS_PREVIEW_KEY = secrets.token_bytes(32)


class DailyDateChangeError(ValueError):
    def __init__(self, message: str, *, status_code: int = 422, target=None, option_errors=None):
        super().__init__(message)
        self.status_code = status_code
        self.target = target
        self.option_errors = option_errors or {}


def canceled_daily_ids(session: Session, ids: Iterable[int]) -> set[int]:
    ids = tuple(ids)
    if not ids:
        return set()
    return set(session.exec(select(PlanDocumentHeadRow.document_id).where(
        PlanDocumentHeadRow.document_id.in_(ids),
        PlanDocumentHeadRow.plan_scope_key.startswith(CANCELED_SCOPE_PREFIX),
    )).all())


def _membership(document_id: int):
    return (RequestRow.source_document_id == document_id) | (RequestRow.destination_document_id == document_id)


def pending_date_change(document_id):
    # A swap or relocation affects both plans. Legacy "applied" requests already have final dates.
    return select(RequestRow).where(_membership(document_id), RequestRow.state == "submitted")


def _plan_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise DailyDateChangeError("対象日を正しい形式で入力してください") from exc
    if parsed.isoformat() != value:
        raise DailyDateChangeError("対象日を正しい形式で入力してください")
    return value


def _school_year(value: str) -> int:
    day = date.fromisoformat(value)
    return day.year if day.month >= 4 else day.year - 1


def complete_applied_requests(session: Session, document_id: int, now: datetime) -> None:
    """Advance only requests whose affected former approvals now cover the changed dates."""
    for request in session.exec(select(RequestRow).where(
        _membership(document_id), RequestRow.state == "applied",
    )).all():
        expected = {change["document_id"]: change["to_date"] for change in request.changes}
        if all(
            (document := session.get(PlanDocumentRow, plan_id)) is not None
            and document.status == DocumentStatus.APPROVED.value
            and document.target_date == expected[plan_id]
            for plan_id in request.reopen_ids
        ):
            request.state = "completed"
            request.completed_at = now
            request.updated_at = now
            request.lock_version += 1
            session.add(request)


class DailyDateChanges:
    def __init__(
        self,
        repository: SqlModelDocumentRepository,
        *,
        actor_ref: str,
        actor_name: str,
        can_edit: Callable[[PlanDocument], bool],
        can_view: Callable[[PlanDocument], bool],
        manager: bool = False,
        can_edit_normal: Callable[[PlanDocument], bool] | None = None,
    ):
        self.repository = repository
        self.session = repository.session
        self.actor_ref = actor_ref
        self.actor_name = actor_name
        self.can_edit = can_edit
        self.can_edit_normal = can_edit_normal or can_edit
        self.can_view = can_view
        self.manager = manager

    def _document(self, document_id: int) -> PlanDocument | None:
        row = self.session.get(PlanDocumentRow, document_id)
        if row is None or row.document_type != DocumentType.DAILY_PLAN.value:
            return None
        head = self.repository.head(document_id)
        if head is not None and head.deleted_at is not None:
            return None
        document = _document_from_row(row, current_title=True)
        document.daily_plan_reopened = bool(reopened_daily_ids(self.session, [document_id]))
        return document

    def source(self, document_id: int) -> PlanDocument:
        document = self._document(document_id)
        if document is None or not self.can_view(document):
            raise DailyDateChangeError("日案が見つかりません", status_code=404)
        return document

    def _scope(self, document_id: int) -> str:
        head = self.repository.head(document_id)
        return head.plan_scope_key if head is not None else "main"

    def _occupant(self, document: PlanDocument, target_date: str) -> PlanDocumentRow | None:
        head = PlanDocumentHeadRow
        row = PlanDocumentRow
        scope = self._scope(document.id)
        matching_head = (head.target_date == target_date) & (head.plan_scope_key == scope)
        matching_row = (row.target_date == target_date) & (
            (head.plan_scope_key == scope) | ((head.id.is_(None)) & (scope == "main"))
        )
        candidates = self.session.exec(select(row).outerjoin(head, head.document_id == row.id).where(
            row.document_type == DocumentType.DAILY_PLAN.value,
            row.nursery_ref == document.nursery_ref,
            row.classroom_ref == document.classroom_ref,
            matching_head | matching_row,
        )).all()
        if len(candidates) > 1:
            raise DailyDateChangeError("同じ日付に複数の日案があるため、安全に変更できません", status_code=409)
        return candidates[0] if candidates else None

    def target(self, document_id: int, target_date: str) -> PlanDocument | None:
        document = self.source(document_id)
        if not target_date or target_date == document.target_date:
            return None
        row = self._occupant(document, _plan_date(target_date))
        if row is not None:
            occupant = self._document(row.id)
            if occupant is None or not self.can_view(occupant):
                raise DailyDateChangeError("変更先には確認できない日案があります。別の日を選択してください", status_code=409)
            return occupant
        return None

    def _open_request(self, document_id: int) -> int | None:
        return self.session.exec(select(RequestRow.id).where(
            _membership(document_id), RequestRow.state.in_(ACTIVE_REQUEST_STATES),
        )).first()

    def _has_actuals(self, document_id: int, *, allow_draft: bool = False) -> bool:
        reflection = self.session.exec(select(PlanDailyReflectionRow).where(
            PlanDailyReflectionRow.document_id == document_id,
        )).first()
        if reflection is not None and (
            reflection.status != "draft" or reflection.submitted_at or reflection.submitted_by
            or (not allow_draft and reflection.body.strip())
        ):
            return True
        draft = self.session.exec(select(PlanReflectionDraftRow).where(
            PlanReflectionDraftRow.document_id == document_id, PlanReflectionDraftRow.period == -1,
        )).first()
        if draft is not None and (
            draft.status != "draft" or (not allow_draft and any(str(value or "").strip() for value in draft.values or ()))
        ):
            return True
        return any(self.session.exec(select(model.id).where(model.document_id == document_id)).first() is not None
                   for model in (PlanReflectionReviewRow, PlanExecutionChangeRow))

    def _block(self, document: PlanDocument, *, request_id: int | None = None, allow_draft: bool = False) -> str:
        permitted = self.can_edit if request_id is not None else self.can_edit_normal
        if not self.actor_ref or not permitted(document):
            return "この日案の日付を変更する権限がありません"
        if document.status == DocumentStatus.ARCHIVED:
            return "保管済みの日案の日付は変更できません"
        if document.status == DocumentStatus.IN_REVIEW:
            return "承認依頼を取り下げてから日付を変更してください"
        if self._has_actuals(document.id, allow_draft=allow_draft):
            return "反省または実施変更が記録されているため、通常の日付変更はできません"
        active = self._open_request(document.id)
        if active is not None and active != request_id:
            return "処理中の日付変更依頼があります。依頼欄で進み具合を確認してください"
        head = self.repository.head(document.id)
        if head is not None and (head.target_date != document.target_date or head.plan_scope_key.startswith(CANCELED_SCOPE_PREFIX)):
            return "保存された日付を確認できません"
        return ""

    def _cancel_block(self, document: PlanDocument) -> str:
        submitted = self.session.exec(select(PlanDocumentAction.id).where(
            PlanDocumentAction.document_id == document.id,
            PlanDocumentAction.action.in_(("in_review", "approved", "rejected", "reopened")),
        )).first()
        if document.status != DocumentStatus.DRAFT or document.daily_plan_reopened or submitted is not None:
            return "誤作成として取り消せるのは、一度も承認依頼していない下書きです"
        return ""

    def is_canceled(self, document_id: int) -> bool:
        self.source(document_id)
        return self._scope(document_id).startswith(CANCELED_SCOPE_PREFIX)

    def blocked(self, document_id: int) -> str:
        return self._block(self.source(document_id))

    def target_info(self, document_id: int) -> dict:
        document = self.source(document_id)
        return {"has_actuals": self._has_actuals(document.id), "option_errors": self.option_errors(document)}

    def option_errors(self, target: PlanDocument | None) -> dict[str, str]:
        if target is None:
            return {}
        blocked = self._block(target)
        return {operation: message for operation in OPERATIONS
                if (message := blocked or (self._cancel_block(target) if operation == "withdraw" else ""))}

    def _change(self, document: PlanDocument, to_date: str | None) -> dict:
        head = self.repository.head(document.id)
        return {
            "document_id": document.id, "title": document.title, "from_date": document.target_date,
            "to_date": to_date, "lock_version": head.lock_version if head is not None else 0,
            "status": document.status.value, "status_label": document.status_label,
        }

    def preview(
        self, document_id: int, *, target_date: str, kind: str, resolution: str = "",
        relocate_date: str = "", reason: str = "", cancel_reason: str = "",
    ) -> dict[str, Any]:
        source = self.source(document_id)
        if message := self._block(source):
            raise DailyDateChangeError(message, status_code=409)
        if kind not in {"correction", "move"}:
            raise DailyDateChangeError("日付変更の目的を選択してください")
        _plan_date(target_date)
        if not source.target_date:
            raise DailyDateChangeError("元の日付を確認できません", status_code=409)
        _plan_date(source.target_date)
        if source.target_date == target_date:
            raise DailyDateChangeError("現在と異なる日付を選択してください")
        current_slot = self._occupant(source, source.target_date)
        if current_slot is None or current_slot.id != source.id:
            raise DailyDateChangeError("元の日付を確認できません", status_code=409)
        target = self.target(document_id, target_date)
        option_errors = self.option_errors(target)
        changes = [self._change(source, target_date)]
        reason, cancel_reason = reason.strip(), cancel_reason.strip()
        if len(reason) > 400 or len(cancel_reason) > 400:
            raise DailyDateChangeError("理由は400文字以内で入力してください", target=target, option_errors=option_errors)
        if target is not None:
            if resolution not in OPERATIONS:
                raise DailyDateChangeError("変更先にある日案の処理を選択してください", target=target, option_errors=option_errors)
            if resolution in option_errors:
                raise DailyDateChangeError(option_errors[resolution], status_code=409, target=target, option_errors=option_errors)
            if resolution == "swap":
                next_date = source.target_date
            elif resolution == "relocate":
                try:
                    next_date = _plan_date(relocate_date)
                    if self._occupant(source, next_date) is not None:
                        raise DailyDateChangeError("先にある日案の移動先には、空いている日を選択してください")
                except DailyDateChangeError as exc:
                    raise DailyDateChangeError(str(exc), target=target, option_errors=option_errors) from exc
            else:
                if not cancel_reason:
                    raise DailyDateChangeError("誤作成した下書きを取り消す理由を入力してください", target=target, option_errors=option_errors)
                next_date = None
            changes.append(self._change(target, next_date))
        elif resolution:
            raise DailyDateChangeError("変更先の日案が変わりました。日付を確認し直してください", status_code=409)
        requires_approval = any(change["status"] == DocumentStatus.APPROVED.value for change in changes)
        if requires_approval and not reason:
            raise DailyDateChangeError("日付変更を依頼する理由を入力してください", target=target, option_errors=option_errors)
        result = {
            "kind": kind, "target_date": target_date, "resolution": resolution, "reason": reason,
            "relocate_date": relocate_date if resolution == "relocate" else "",
            "cancel_reason": cancel_reason if resolution == "withdraw" else "",
            "changes": changes, "requires_approval": requires_approval,
        }
        snapshot = json.dumps(
            ["daily-date-preview-v1", source.nursery_ref, self.actor_ref, result],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        secret = os.getenv("HOIKUICT_SECRET_KEY")
        key = secret.encode("utf-8") if secret else _PROCESS_PREVIEW_KEY
        result.update(source=source, target=target, option_errors=option_errors,
                      token=hmac.new(key, snapshot.encode("utf-8"), hashlib.sha256).hexdigest())
        return result

    def _confirmed(self, document_id: int, token: str, fields: dict) -> dict:
        preview = self.preview(document_id, **fields)
        if not token or len(token) != 64 or not token.isascii() or not hmac.compare_digest(preview["token"], token):
            raise DailyDateChangeError("確認後に日案の内容が変わりました。変更前後を確認し直してください", status_code=409)
        return preview

    @contextmanager
    def _write(self):
        try:
            yield
            self.session.commit()
        except (ConcurrentUpdateError, InvalidStatusTransitionError, IntegrityError) as exc:
            self.session.rollback()
            message = str(exc) if isinstance(exc, InvalidStatusTransitionError) else "他の職員が更新しました。日付を確認し直してください"
            raise DailyDateChangeError(message, status_code=409) from exc
        except OperationalError as exc:
            self.session.rollback()
            if "locked" in str(exc.orig).lower() or "busy" in str(exc.orig).lower():
                raise DailyDateChangeError("他の職員が更新中です。日付を確認し直してください", status_code=409) from exc
            raise
        except Exception:
            self.session.rollback()
            raise

    def _claim_plans(self, changes: list[dict]) -> None:
        for change in sorted(changes, key=lambda row: row["document_id"]):
            document_id = change["document_id"]
            lock_version = change["lock_version"]
            if lock_version == 0:
                if self.repository.head(document_id) is not None:
                    raise ConcurrentUpdateError
                row = self.session.get(PlanDocumentRow, document_id)
                if row is None:
                    raise ConcurrentUpdateError
                lock_version = self.repository._bootstrap_head(row, commit=False).lock_version
            self.repository._claim_lock(document_id, lock_version)

    def _versions(self, changes: list[dict]) -> list[dict]:
        return [{**change, "lock_version": self.repository.lock_version(change["document_id"])} for change in changes]

    def _check_changes(self, changes: list[dict], *, request_id: int | None = None, legacy_reopened_ids: tuple[int, ...] = ()) -> None:
        affected = {change["document_id"] for change in changes}
        for change in changes:
            document = self.source(change["document_id"])
            # Submission already checked for actuals. A first draft saved while awaiting
            # approval belongs to the moving plan, never to a plan being canceled.
            carry_draft = request_id is not None and not legacy_reopened_ids and bool(change["to_date"])
            if self._block(document, request_id=request_id, allow_draft=carry_draft):
                raise DailyDateChangeError("対象の日案を変更できる状態ではありません。変更前後を確認し直してください", status_code=409)
            expected_status = change["status"]
            if document.id in legacy_reopened_ids:
                if expected_status != DocumentStatus.APPROVED.value or not document.daily_plan_reopened:
                    raise DailyDateChangeError("旧手順で修正に戻った日案を確認できません", status_code=409)
                expected_status = DocumentStatus.DRAFT.value
            if document.status.value != expected_status:
                raise DailyDateChangeError("日案の承認状態が変わりました。変更前後を確認し直してください", status_code=409)
            current = self._occupant(document, change["from_date"])
            if document.target_date != change["from_date"] or current is None or current.id != document.id:
                raise DailyDateChangeError("元の日付が変わりました。変更前後を確認し直してください", status_code=409)
            if not change["to_date"]:
                if self._cancel_block(document):
                    raise DailyDateChangeError("変更先にある日案を取り消せる状態ではありません", status_code=409)
                continue
            occupant = self._occupant(document, change["to_date"])
            if occupant is not None and occupant.id not in affected:
                raise DailyDateChangeError("変更先に別の日案があります。変更前後を確認し直してください", status_code=409)

    def _prior_approved_revision(self, row: PlanDocumentRow, head: PlanDocumentHeadRow) -> int:
        original = self.session.exec(select(PlanRevisionRow).where(
            PlanRevisionRow.document_id == row.id, PlanRevisionRow.id == head.approved_revision_id,
        )).first()
        if original is None:
            original = self.repository._create_revision(
                _document_from_row(row), reason="approved_baseline", actor_ref="system:migration",
            )
        approval = self.repository.latest_action(row.id, DocumentStatus.APPROVED.value)
        if approval is not None and approval.revision_id is None:
            approval.revision_id = original.id
            self.session.add(approval)
        return original.id

    def _apply_changes(
        self, proposal, changes: list[dict], *, request_id: int | None = None, legacy_reopened_ids: tuple[int, ...] = (),
    ) -> None:
        self._check_changes(changes, request_id=request_id, legacy_reopened_ids=legacy_reopened_ids)
        now = utc_now()
        payload = {name: proposal[name] for name in ("kind", "resolution", "reason", "cancel_reason")}
        approved_revisions = {}
        for change in changes:
            row = self.session.get(PlanDocumentRow, change["document_id"])
            if row.status == DocumentStatus.APPROVED.value:
                approved_revisions[row.id] = self._prior_approved_revision(row, self.repository._required_head(row.id))
        audited_changes = [
            {**change, "previous_approved_revision_id": approved_revisions[change["document_id"]]}
            if change["document_id"] in approved_revisions else change
            for change in changes
        ]
        payload.update(changes=audited_changes, request_id=request_id)
        details = json.dumps(payload, ensure_ascii=False)
        # Clear both occupied keys before a swap. The transaction keeps these temporary values private.
        for change in changes:
            head = self.repository._required_head(change["document_id"])
            head.target_date = None
            self.session.add(head)
        self.session.flush()
        for change in changes:
            row = self.session.get(PlanDocumentRow, change["document_id"])
            head = self.repository._required_head(row.id)
            destination = change["to_date"]
            action = "daily_date_changed"
            if destination is None:
                action = "daily_date_duplicate_canceled"
                row.status = DocumentStatus.ARCHIVED.value
                head.plan_scope_key = f"{CANCELED_SCOPE_PREFIX}{head.public_id}"
                head.review_revision_id = None
            else:
                old_date = row.target_date
                row.title = daily_plan_title(destination, row.classroom_ref)
                if row.period_start == row.period_end == old_date:
                    row.period_start = row.period_end = destination
                if row.school_year == _school_year(old_date):
                    row.school_year = _school_year(destination)
                row.target_date = destination
                # Invalidate pre-move confirmation forms, including ones without a date field.
                # The draft body, author and edit timestamp stay on the same document.
                self.session.execute(update(PlanReflectionDraftRow).where(
                    PlanReflectionDraftRow.document_id == row.id, PlanReflectionDraftRow.period == -1,
                    PlanReflectionDraftRow.status == "draft",
                ).values(version=PlanReflectionDraftRow.version + 1))
            head.target_date = row.target_date
            row.updated_at = head.updated_at = now
            revision = self.repository._create_revision(_document_from_row(row), reason=action, actor_ref=self.actor_ref)
            head.current_revision_id = revision.id
            if row.id in approved_revisions:
                # The date decision covers this date-only revision; the plan decision remains in its original history.
                head.approved_revision_id = revision.id
            self.session.add_all((row, head, PlanDocumentAction(
                document_id=row.id, document_type=row.document_type, action=action, comment=details,
                actor_ref=self.actor_ref, actor_name=self.actor_name, revision_id=revision.id, created_at=now,
            )))

    def apply(self, document_id: int, *, token: str, **fields) -> PlanDocument:
        with self._write():
            preview = self._confirmed(document_id, token, fields)
            if preview["requires_approval"]:
                raise DailyDateChangeError("承認済みの日案は日付変更を管理者に依頼してください", status_code=409)
            self._claim_plans(preview["changes"])
            self._apply_changes(preview, preview["changes"])
        return self.source(document_id)

    def submit(self, document_id: int, *, token: str, **fields) -> RequestRow:
        with self._write():
            preview = self._confirmed(document_id, token, fields)
            if not preview["requires_approval"]:
                raise DailyDateChangeError("この日案は管理者への依頼なしで日付を変更できます", status_code=409)
            self._claim_plans(preview["changes"])
            self._check_changes(preview["changes"])
            target = preview["target"]
            request = RequestRow(
                nursery_ref=preview["source"].nursery_ref, source_document_id=document_id,
                destination_document_id=target.id if target is not None else None,
                requester_ref=self.actor_ref, requester_name=self.actor_name, changes=self._versions(preview["changes"]),
                **{key: preview[key] for key in ("kind", "resolution", "target_date", "relocate_date", "reason", "cancel_reason")},
            )
            self.session.add(request)
        return request

    def _may_view(self, request: RequestRow) -> bool:
        for change in request.changes:
            document = self._document(change["document_id"])
            if document is None or not self.can_view(document):
                return False
        return True

    def get(self, request_id: int) -> RequestRow | None:
        request = self.session.get(RequestRow, request_id)
        return request if request is not None and self._may_view(request) else None

    def list(self, nursery_ref: str, document_id: int | None = None) -> list[RequestRow]:
        statement = select(RequestRow).where(RequestRow.nursery_ref == nursery_ref)
        if document_id is not None:
            statement = statement.where(_membership(document_id))
        return [request for request in self.session.exec(statement.order_by(
            case((RequestRow.state.in_(ACTIVE_REQUEST_STATES), 0), else_=1), RequestRow.id.desc(),
        )).all() if self._may_view(request)]

    def _claim_request(self, request: RequestRow, state: str) -> None:
        if request.state != state:
            raise DailyDateChangeError("日付変更依頼の状態が変わりました。画面を確認してください", status_code=409)
        result = self.session.execute(update(RequestRow).where(
            RequestRow.id == request.id, RequestRow.lock_version == request.lock_version, RequestRow.state == state,
        ).values(lock_version=request.lock_version + 1))
        if result.rowcount != 1:
            raise ConcurrentUpdateError
        self.session.expire(request)

    def _request_or_error(self, request_id: int) -> RequestRow:
        request = self.get(request_id)
        if request is None:
            raise DailyDateChangeError("日付変更依頼が見つかりません", status_code=404)
        return request

    def _request_changed(self, request: RequestRow, *, legacy_reopened_ids: tuple[int, ...] = ()) -> bool:
        for change in request.changes:
            head = self.repository.head(change["document_id"])
            if head is None or head.lock_version != change["lock_version"]:
                return True
        try:
            self._check_changes(request.changes, request_id=request.id, legacy_reopened_ids=legacy_reopened_ids)
        except DailyDateChangeError:
            return True
        return False

    def decide(self, request_id: int, *, action: str, reason: str = "") -> RequestRow:
        request = self._request_or_error(request_id)
        action = "cancel" if action == "withdraw" else action
        if action not in {"cancel", "decline", "approve"}:
            raise DailyDateChangeError("日付変更の操作を選択してください")
        if (action == "cancel" and request.requester_ref != self.actor_ref) or (action != "cancel" and not self.manager):
            raise DailyDateChangeError("この日付変更依頼を操作する権限がありません", status_code=403)
        reason = reason.strip()
        if action == "decline" and not 0 < len(reason) <= 400:
            raise DailyDateChangeError("却下理由を1〜400文字で入力してください")
        with self._write():
            self._claim_request(request, "submitted")
            if action == "cancel":
                request.state = "canceled"
            elif action == "decline":
                request.state, request.decision_reason = "declined", reason
            elif self._request_changed(request):
                request.state = "stale"
            else:
                self._claim_plans(request.changes)
                proposal = {key: getattr(request, key) for key in ("kind", "resolution", "reason", "cancel_reason")}
                self._apply_changes(proposal, request.changes, request_id=request.id)
                request.state = "completed"
                request.reopen_ids = []
            now = utc_now()
            request.decided_by, request.decided_by_name, request.decided_at = self.actor_ref, self.actor_name, now
            request.updated_at = now
            if request.state == "completed":
                request.completed_at = now
            self.session.add(request)
        return request

    def apply_request(self, request_id: int) -> RequestRow:
        request = self._request_or_error(request_id)
        if request.requester_ref != self.actor_ref:
            raise DailyDateChangeError("依頼した職員が日付変更を確定してください", status_code=403)
        with self._write():
            self._claim_request(request, "ready")
            legacy_reopened_ids = tuple(request.reopen_ids)
            if not legacy_reopened_ids or self._request_changed(request, legacy_reopened_ids=legacy_reopened_ids):
                request.state = "stale"
            else:
                self._claim_plans(request.changes)
                proposal = {key: getattr(request, key) for key in ("kind", "resolution", "reason", "cancel_reason")}
                self._apply_changes(proposal, request.changes, request_id=request.id, legacy_reopened_ids=legacy_reopened_ids)
                request.state = "applied"
            request.updated_at = utc_now()
            self.session.add(request)
        return request

    def history(self, document_id: int) -> list[dict]:
        self.source(document_id)
        actions = self.session.exec(select(PlanDocumentAction).where(
            PlanDocumentAction.document_id == document_id, PlanDocumentAction.action.in_(DATE_AUDIT_ACTIONS),
        ).order_by(PlanDocumentAction.id.desc())).all()
        results = []
        for action in actions:
            item = json.loads(action.comment)
            item["changes"] = [{**change, "title": document.title} for change in item["changes"]
                               if (document := self._document(change["document_id"])) is not None and self.can_view(document)]
            if not self.manager and self.actor_ref != action.actor_ref:
                item["reason"] = item["cancel_reason"] = ""
            results.append(dict(item, actor=action.actor_name or "職員", at=action.created_at, action=action.action))
        return results
