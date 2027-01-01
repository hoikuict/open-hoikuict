"""Read current, approved plans alongside the separate example corpus."""

from __future__ import annotations

import re
from contextlib import closing
from datetime import date

from sqlalchemy import func
from sqlmodel import select

from ..auth_adapter import StaffUser
from ..contracts import DocumentStatus, DocumentType
from ..db_models import PlanDocumentHeadRow, PlanDocumentRow, PlanRevisionRow
from ..models import daily_plan_title
from ..store import SqlModelDocumentRepository
from .daily_date_changes import CANCELED_SCOPE_PREFIX
from .daily_examples import DailyPlanActivityBlock, DailyPlanExample


def is_approved_daily_example_id(example_id: str) -> bool:
    # Reserve the entire namespace so invalid/stale IDs never fall back to the corpus.
    return example_id.startswith("garden:")


def _approved_plans(user: StaffUser):
    doc, head, revision = PlanDocumentRow, PlanDocumentHeadRow, PlanRevisionRow
    # The snapshot is taken on submission. The live status and approved pointer
    # determine approval, including after corrections and approved date changes.
    statement = (
        select(doc.id, revision.id, doc.target_date, doc.classroom_ref, revision.snapshot)
        .select_from(doc)
        .join(head, head.document_id == doc.id)
        .join(revision, revision.id == head.approved_revision_id)
        .where(
            doc.document_type == DocumentType.DAILY_PLAN.value,
            doc.status == DocumentStatus.APPROVED.value,
            doc.nursery_ref == user.nursery_ref,
            head.nursery_ref == doc.nursery_ref,
            head.classroom_ref == doc.classroom_ref,
            head.target_date == doc.target_date,
            head.deleted_at.is_(None),
            ~head.plan_scope_key.startswith(CANCELED_SCOPE_PREFIX),
            head.current_revision_id == head.approved_revision_id,
            revision.document_id == doc.id,
        )
    )
    if not user.is_admin and user.classroom_refs:
        statement = statement.where(doc.classroom_ref.in_(user.classroom_refs))
    return statement


def _activity(position: int, row: dict) -> DailyPlanActivityBlock:
    cells = row.get("cells") or {}
    return DailyPlanActivityBlock(
        position=position,
        time_label=row.get("start_time") or "",
        activity_name=row.get("label") or "",
        activity_text="",
        child_state=(cells.get("children") or {}).get("body") or "",
        support=(cells.get("support") or {}).get("body") or "",
        considerations=(cells.get("considerations") or {}).get("body") or "",
    )


def _example(user: StaffUser, row, keyword: str = "") -> DailyPlanExample | None:
    document_id, revision_id, target_date, classroom, snapshot = row
    if (
        not user.can_access_classroom(classroom)
        or not isinstance(snapshot, dict)
        or snapshot.get("id") != document_id
        or snapshot.get("document_type") != DocumentType.DAILY_PLAN.value
        or snapshot.get("nursery_ref") != user.nursery_ref
        or snapshot.get("classroom_ref") != classroom
        or snapshot.get("target_date") != target_date
    ):
        return None
    try:
        day = date.fromisoformat(target_date)
    except ValueError:
        return None

    # Restrict both keyword matching and copying to the fields in the new plan.
    sections = {
        section["section_key"]: section.get("body") or ""
        for section in snapshot.get("sections") or []
        if section.get("section_key") in {"daily_goal", "daily_content", "daily_main_activity"}
    }
    goal = sections.get("daily_goal", "")
    content = sections.get("daily_content", sections.get("daily_main_activity", ""))
    schedule = snapshot.get("schedule") or {}
    rows = sorted(schedule.get("rows") or [], key=lambda item: item.get("order", 0))
    if not rows:
        return None
    blocks = tuple(_activity(i, item) for i, item in enumerate(rows))
    if keyword and not any(keyword in text.casefold() for text in (goal, content)) and not any(
        keyword in text.casefold()
        for block in blocks
        for text in (block.time_label, block.activity_name, block.child_state, block.support, block.considerations)
    ):
        return None
    activity = next((part[:40] for part in re.split(r"[。\n]", content.strip()) if part), "")
    if not activity:
        activity = next((block.activity_name for block in blocks if block.activity_name), "活動内容未入力")
    return DailyPlanExample(
        id=f"garden:{document_id}:{revision_id}",
        target_date=day.isoformat(),
        classroom_ref=classroom,
        age_class=snapshot.get("age_class") or "",
        month=day.month,
        title=daily_plan_title(day.isoformat(), classroom),
        main_activity=activity,
        aims=(goal,) if goal else (),
        content=content,
        child_state="\n".join(block.child_state for block in blocks if block.child_state),
        support="\n".join(block.support for block in blocks if block.support),
        considerations="\n".join(block.considerations for block in blocks if block.considerations),
        source_ref=f"facility.daily.{document_id}.{revision_id}",
        quality_score=0.0,
        review_pending=False,
        activity_blocks=blocks,
    )


def list_approved_daily_examples(
    repository: SqlModelDocumentRepository,
    user: StaffUser,
    *,
    age_class: str | None = None,
    month: int | None = None,
    query: str | None = None,
    limit: int = 30,
) -> list[DailyPlanExample]:
    if limit <= 0:
        return []
    limit = min(30, limit)
    statement = _approved_plans(user)
    if age_class:
        statement = statement.where(PlanDocumentRow.age_class == age_class)
    if month is not None:
        statement = statement.where(func.substr(PlanDocumentHeadRow.target_date, 6, 2) == f"{month:02d}")
    statement = statement.order_by(PlanDocumentHeadRow.target_date.desc(), PlanDocumentRow.id.desc())
    keyword = (query or "").strip().casefold()
    # Search the decoded plan fields, not the raw JSON (which also contains
    # metadata). Read in batches and stop after the first 30 matching plans.
    examples = []
    with closing(repository.session.exec(statement.execution_options(yield_per=30))) as rows:
        for row in rows:
            example = _example(user, row, keyword)
            if example is not None:
                examples.append(example)
                if len(examples) >= limit:
                    break
    return examples


def get_approved_daily_example(
    repository: SqlModelDocumentRepository, user: StaffUser, example_id: str
) -> DailyPlanExample | None:
    match = re.fullmatch(r"garden:([1-9][0-9]{0,18}):([1-9][0-9]{0,18})", example_id)
    if not match:
        return None
    document_id, revision_id = map(int, match.groups())
    if max(document_id, revision_id) > 2**63 - 1:
        return None
    statement = _approved_plans(user).where(PlanDocumentRow.id == document_id, PlanRevisionRow.id == revision_id)
    row = repository.session.exec(statement).first()
    return _example(user, row) if row is not None else None
