from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import update
from sqlmodel import Session, select

from auth import StaffUser, get_current_staff_user, require_can_edit
from database import get_session
from models import DocumentReviewRequest, HandwritingDraft, HandwritingSubmission
from template_utils import create_templates
from time_utils import utc_now

router = APIRouter(prefix="/document-reviews", tags=["document_reviews"])
templates = create_templates()
UPLOAD_ROOT = Path("storage/document_reviews")
ALLOWED_SUFFIXES = {
    ".pdf",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".odt",
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
}


def _load(session, review_id, user):
    item = session.get(DocumentReviewRequest, review_id)
    if not item or not (
        user.is_admin
        or (user.user_id is not None and item.requested_by_user_id == user.user_id)
    ):
        raise HTTPException(404, "確認依頼が見つかりません。")
    return item


@router.get("/", response_class=HTMLResponse)
def review_list(
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    stmt = select(DocumentReviewRequest).order_by(
        DocumentReviewRequest.created_at.desc()
    )
    if not current_user.is_admin:
        stmt = (
            stmt.where(
                DocumentReviewRequest.requested_by_user_id == current_user.user_id
            )
            if current_user.user_id
            else stmt.where(False)
        )
    return templates.TemplateResponse(
        request,
        "document_reviews/list.html",
        {
            "current_user": current_user,
            "items": session.exec(stmt).all(),
        },
        headers={"Cache-Control": "private, no-store"},
    )


@contextmanager
def staged_review(
    session: Session,
    current_user: StaffUser,
    title: str,
    body: str,
    attachments: list[UploadFile],
) -> Iterator[DocumentReviewRequest]:
    """Flush a review and its files. The caller must commit last inside the with block."""
    with ExitStack() as cleanup:
        cleanup.callback(session.rollback)
        require_can_edit(current_user)
        if current_user.user_id is None:
            raise HTTPException(403, "職員を選択してから依頼してください。")
        if not title.strip() or len(title.strip()) > 200 or len(body) > 20000:
            raise HTTPException(
                400, "件名は200文字以内、本文は20000文字以内で入力してください。"
            )
        files = [f for f in attachments if f.filename]
        if len(files) > 5:
            raise HTTPException(400, "添付ファイルは5件までです。")
        stored = []
        total = 0
        for file in files:
            name = Path(file.filename.replace("\\", "/")).name
            suffix = Path(name).suffix.lower()
            if suffix not in ALLOWED_SUFFIXES:
                raise HTTPException(
                    400, "添付にはWord・PDF・Excel・画像・テキストを使用してください。"
                )
            content = file.file.read(10 * 1024 * 1024 + 1)
            total += len(content)
            if (
                not content
                or len(content) > 10 * 1024 * 1024
                or total > 20 * 1024 * 1024
            ):
                raise HTTPException(
                    400,
                    "添付は1件10MB、合計20MBまでです。空のファイルは添付できません。",
                )
            UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
            storage_name = uuid4().hex + suffix
            path = UPLOAD_ROOT / storage_name
            with path.open("xb") as target:
                cleanup.callback(path.unlink, missing_ok=True)
                target.write(content)
            stored.append(
                {"name": name[:200], "path": storage_name, "size": len(content)}
            )
        item = DocumentReviewRequest(
            title=title.strip(),
            body=body.strip(),
            attachments=stored,
            requested_by_user_id=current_user.user_id,
            requested_by_name=current_user.name,
        )
        session.add(item)
        session.flush()
        yield item
        cleanup.pop_all()


@router.post("/", response_class=HTMLResponse)
def create_review(
    request: Request,
    title: str = Form(...),
    body: str = Form(""),
    attachments: list[UploadFile] = File(default=[]),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    with staged_review(session, current_user, title, body, attachments) as item:
        review_id = item.id
        session.commit()
    return RedirectResponse(f"/document-reviews/{review_id}", status_code=303)


@router.get("/{review_id}", response_class=HTMLResponse)
def review_detail(
    request: Request,
    review_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    item = _load(session, review_id, current_user)
    submission = session.get(HandwritingSubmission, review_id)
    draft_id = None
    if (
        submission
        and current_user.can_edit
        and current_user.user_id is not None
        and current_user.user_id == item.requested_by_user_id
    ):
        draft_id = session.exec(
            select(HandwritingDraft.id).where(
                HandwritingDraft.id == submission.draft_id,
                HandwritingDraft.owner_id == current_user.user_id,
            )
        ).first()
    return templates.TemplateResponse(
        request,
        "document_reviews/detail.html",
        {
            "current_user": current_user,
            "item": item,
            "handwriting": submission,
            "draft_id": draft_id,
        },
        headers={"Cache-Control": "private, no-store"},
    )


def review_file(
    session: Session, review_id: int, index: int, current_user: StaffUser
) -> tuple[Path, dict]:
    item = _load(session, review_id, current_user)
    if index < 0 or index >= len(item.attachments):
        raise HTTPException(404, "添付が見つかりません。")
    attachment = item.attachments[index]
    path = (UPLOAD_ROOT / attachment["path"]).resolve()
    if path.parent != UPLOAD_ROOT.resolve() or not path.is_file():
        raise HTTPException(404, "添付が見つかりません。")
    return path, attachment


@router.get("/{review_id}/attachments/{index}")
def review_attachment(
    review_id: int,
    index: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    path, attachment = review_file(session, review_id, index, current_user)
    return FileResponse(
        path,
        filename=attachment["name"],
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/{review_id}/decision")
def review_decision(
    review_id: int,
    request: Request,
    decision: str = Form(...),
    note: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    item = _load(session, review_id, current_user)
    if not current_user.is_admin:
        raise HTTPException(403, "管理者が確認結果を登録してください。")
    if (
        decision not in {"approved", "returned"}
        or len(note) > 5000
        or (decision == "returned" and not note.strip())
    ):
        raise HTTPException(
            400, "確認結果とコメントを入力してください。差戻し時はコメントが必要です。"
        )
    result = session.execute(
        update(DocumentReviewRequest)
        .where(
            DocumentReviewRequest.id == item.id,
            DocumentReviewRequest.status == "pending",
        )
        .values(
            status=decision,
            decision_note=note.strip(),
            decided_by_user_id=current_user.user_id,
            decided_by_name=current_user.name,
            decided_at=utc_now(),
        )
    )
    if result.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "この依頼は確認済みです。画面を開き直してください。")
    session.commit()
    if request.headers.get("prefer") == "return=minimal":
        return Response(status_code=204)
    return RedirectResponse(f"/document-reviews/{review_id}", status_code=303)


@router.post("/{review_id}/dismiss-return")
def dismiss_return_notification(
    review_id: int,
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    item = _load(session, review_id, current_user)
    if (
        current_user.user_id is None
        or item.requested_by_user_id != current_user.user_id
        or item.status != "returned"
    ):
        raise HTTPException(404, "差し戻し通知が見つかりません。")
    session.execute(
        update(DocumentReviewRequest)
        .where(
            DocumentReviewRequest.id == item.id,
            DocumentReviewRequest.requested_by_user_id == current_user.user_id,
            DocumentReviewRequest.status == "returned",
            DocumentReviewRequest.return_acknowledged_at.is_(None),
        )
        .values(return_acknowledged_at=utc_now())
    )
    session.commit()
    if request.headers.get("prefer") == "return=minimal":
        return Response(status_code=204)
    return RedirectResponse("/#returned-documents", status_code=303)
