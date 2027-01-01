"""Child-record history and restoration, derived from durable document evidence."""
from collections.abc import Iterable

from sqlmodel import Session, select

from child_records.access import can_view_observation_log
from child_records.models import ChildObservationLog
from models import Child, User

from ..contracts import DocumentStatus, DocumentType, STATUS_LABELS
from ..db_models import PlanDocumentAction, PlanDocumentHeadRow, PlanRevisionRow
from ..serializers import document_to_dict
from .review_notifications import user_id_from_actor_ref


RESTORABLE = {DocumentStatus.DRAFT, DocumentStatus.REJECTED, DocumentStatus.APPROVED}


def reopened_child_ids(session: Session, document_ids: Iterable[int]) -> set[int]:
    ids = list(document_ids)
    if not ids:
        return set()
    return set(session.exec(select(PlanDocumentAction.document_id).where(
        PlanDocumentAction.document_id.in_(ids),
        PlanDocumentAction.document_type == DocumentType.CHILD_PROGRESS_RECORD.value,
        PlanDocumentAction.action == "reopened",
    ).distinct()).all())


def status_labels(session: Session, records) -> dict[int, str]:
    reopened = reopened_child_ids(session, (r.id for r in records))
    return {r.id: ({"draft": "修正中・再承認が必要", "rejected": "修正中・再承認が必要",
                   "in_review": "再承認待ち"}.get(r.status, STATUS_LABELS[DocumentStatus(r.status)])
                  if r.id in reopened else STATUS_LABELS[DocumentStatus(r.status)]) for r in records}


def archive_restore_status(session: Session, document_id: int) -> DocumentStatus | None:
    # Use the latest state action, never an arbitrary old archive or approval.
    actions = session.exec(select(PlanDocumentAction).where(
        PlanDocumentAction.document_id == document_id,
    ).order_by(PlanDocumentAction.id.desc())).all()
    if not actions or actions[0].action != "archived":
        return None
    archive = actions[0]
    if archive.document_type != DocumentType.CHILD_PROGRESS_RECORD.value:
        return None
    if archive.revision_id:
        revision = session.get(PlanRevisionRow, archive.revision_id)
        if (revision is None or revision.document_id != document_id or revision.reason != "before_archive"
                or revision.snapshot.get("document_type") != DocumentType.CHILD_PROGRESS_RECORD.value):
            return None
        value = revision.snapshot.get("status")
    else:
        # Older status actions have no revision link. Only an immediately preceding
        # recorded state is evidence; an approved head alone cannot prove that state.
        previous = actions[1] if len(actions) > 1 else None
        if previous is None or previous.document_type != archive.document_type:
            return None
        value = previous.action
    try:
        status = DocumentStatus(value)
    except (ValueError, TypeError):
        return None
    return status if status in RESTORABLE else None


def review_context(session: Session, document, user) -> dict:
    actions = session.exec(select(PlanDocumentAction).where(
        PlanDocumentAction.document_id == document.id,
    ).order_by(PlanDocumentAction.id)).all()
    head = session.exec(select(PlanDocumentHeadRow).where(
        PlanDocumentHeadRow.document_id == document.id,
    )).first()
    approved_id = head.approved_revision_id if head else None
    revision_ids = {a.revision_id for a in actions if a.revision_id}
    if approved_id:
        revision_ids.add(approved_id)
    revisions = {r.id:r.snapshot for r in session.exec(select(PlanRevisionRow).where(
        PlanRevisionRow.document_id == document.id, PlanRevisionRow.id.in_(revision_ids),
    )).all()} if revision_ids else {}
    current = document_to_dict(document)
    references = sorted({ref for snapshot in [current, *revisions.values()]
                         for section in snapshot.get("sections", []) for ref in section.get("source_refs", [])})
    public_ids = [r.split(":", 1)[1] for r in references if r.startswith("record.child_observation_log:")]
    logs = {str(log.public_id):log for log in session.exec(select(ChildObservationLog).where(
        ChildObservationLog.child_id == document.child_id,
        ChildObservationLog.public_id.in_(public_ids),
    )).all()} if public_ids else {}
    child = session.get(Child, document.child_id) if document.child_id else None
    reference_labels = {}
    for index, ref in enumerate(references, 1):
        log = logs.get(ref.split(":", 1)[-1])
        visible = log is not None and child is not None and can_view_observation_log(session, user, child, log)
        reference_labels[ref] = (f"{log.observed_on:%Y/%m/%d} の記録（{index}）" if visible
                                 else f"現在は閲覧できない記録（{index}）")

    def fields(snapshot):
        result = {}
        for section in snapshot.get("sections", []):
            section_key = section["section_key"]
            result[section_key] = {"label": section.get("title") or section_key,
                                   "value": section.get("body") or ""}
            refs = sorted(set(section.get("source_refs") or []))
            result[section_key + ":sources"] = {
                "label": (section.get("title") or section_key) + "の参考記録",
                "value": "\n".join(reference_labels[r] for r in refs),
            }
        return result

    missing_names = {a.actor_ref:user_id_from_actor_ref(a.actor_ref) for a in actions if not a.actor_name}
    ids = {v for v in missing_names.values() if v}
    names = dict(session.exec(select(User.id, User.display_name).where(User.id.in_(ids))).all()) if ids else {}
    labels = {"approved":"承認", "in_review":"レビュー依頼", "rejected":"差戻し",
              "draft":"レビュー依頼の取り下げ", "reopened":"承認取り消し",
              "repair_saved":"修正保存", "archived":"アーカイブ", "archive_restored":"アーカイブ取り消し"}
    reopened = False
    history = []
    reason = None
    for action in actions:
        label = labels.get(action.action, action.action)
        if reopened:
            label = {"approved":"再承認", "in_review":"再承認依頼",
                     "draft":"再承認依頼の取り下げ"}.get(action.action, label)
        if action.action == "reopened":
            reopened = True
            reason = action.comment
        history.append({"label":label, "actor":action.actor_name or names.get(missing_names.get(action.actor_ref)) or "記録なし",
                        "at":action.created_at, "comment":action.comment,
                        "fields":list(fields(revisions[action.revision_id]).values()) if action.revision_id in revisions else []})
    approved = revisions.get(approved_id)
    if approved is None and document.status == DocumentStatus.APPROVED:
        approved = current
    changes = []
    if approved is not None and document.child_revision_phase in {"editing", "pending"}:
        before, after = fields(approved), fields(current)
        for key in dict.fromkeys((*after, *before)):
            old, new = before.get(key, {}).get("value", ""), after.get(key, {}).get("value", "")
            if old != new:
                changes.append({"label":(after.get(key) or before[key])["label"], "before":old, "after":new})
    restored = archive_restore_status(session, document.id) if document.status == DocumentStatus.ARCHIVED else None
    restored_label = None
    if restored is not None:
        restored_label = ("修正中・再承認が必要" if document.child_progress_reopened and restored in {DocumentStatus.DRAFT, DocumentStatus.REJECTED}
                          else STATUS_LABELS[restored])
    return {"phase":document.child_revision_phase, "history":history, "reopen_reason":reason,
            "changes":changes, "restore_status":restored, "restore_label":restored_label}
