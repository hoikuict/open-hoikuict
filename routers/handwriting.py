from datetime import datetime, timezone
from io import BytesIO
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import delete
from sqlalchemy.orm import defer
from sqlmodel import Session, select

from auth import CurrentUser, require_can_edit
from database import get_session
from handwriting_service import (
    conflict, get_draft, parse_project, project_data, read_png, share_map, write_draft,
)
from models import (
    DocumentReviewRequest, HandwritingDraft, HandwritingSharedMap, HandwritingSubmission,
)
from routers.document_reviews import review_file, staged_review
from template_utils import create_templates

router = APIRouter(prefix="/handwriting", tags=["handwriting"])
templates = create_templates()
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _owner(user):
    if user.user_id is None:
        raise HTTPException(403, "職員を選択してから操作してください。")
    return user.user_id


def _check_editor(request: Request, user):
    require_can_edit(user)
    owner = _owner(user)
    if request.headers.get("X-Handwriting-User", str(owner)) != str(owner):
        raise HTTPException(403, "ログイン職員が変わりました。画面を開き直してください。")
    return owner


def _ms(value: datetime | None):
    if not value:
        return None
    if not value.tzinfo:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp() * 1000)


def _summary(draft: HandwritingDraft) -> dict:
    return {
        "id": str(draft.id), "title": draft.title, "kind": draft.kind, "style": draft.style,
        "mm": draft.mm, "landscape": draft.width > draft.height, "version": draft.version,
        "updated": _ms(draft.updated_at),
    }


@router.get("/", response_class=HTMLResponse)
def index(request: Request, current_user: CurrentUser):
    return templates.TemplateResponse(
        request, "handwriting/index.html", {"current_user": current_user}, headers=PRIVATE
    )


@router.get("/library")
def library(current_user: CurrentUser, session: Session = Depends(get_session)):
    uid = current_user.user_id
    shared = []
    versions = {}
    for item in session.exec(select(HandwritingSharedMap).options(
        defer(HandwritingSharedMap.image)
    ).order_by(HandwritingSharedMap.shared_at.desc())):
        shared.append({
            "id": str(item.draft_id), "title": item.title, "ownerName": item.owner_name,
            "version": item.version, "style": item.style, "at": _ms(item.shared_at),
        })
        versions[item.draft_id] = item.version
    drafts = []
    if uid:
        mine = select(HandwritingDraft).where(HandwritingDraft.owner_id == uid).options(
            defer(HandwritingDraft.thumbnail)
        ).order_by(HandwritingDraft.updated_at.desc())
        drafts = [
            {**_summary(d), "sharedVersion": versions.get(d.id)} for d in session.exec(mine)
        ]
    stmt = select(HandwritingSubmission, DocumentReviewRequest).join(
        DocumentReviewRequest, DocumentReviewRequest.id == HandwritingSubmission.review_id
    ).order_by(DocumentReviewRequest.created_at.desc())
    if not current_user.is_admin:
        stmt = stmt.where(DocumentReviewRequest.requested_by_user_id == uid if uid else False)
    reviews = []
    for link, req in session.exec(stmt):
        mine = bool(uid and uid == req.requested_by_user_id)
        reviews.append({
            "id": req.id, "mine": mine, "draftId": str(link.draft_id) if mine else None,
            "version": link.version, "kind": link.kind, "style": link.style,
            "title": req.title, "body": req.body, "status": req.status,
            "created": _ms(req.created_at), "ownerName": req.requested_by_name,
            "note": req.decision_note, "reviewer": req.decided_by_name, "decided": _ms(req.decided_at),
            "attachments": [{"name": f["name"], "size": f["size"]} for f in req.attachments],
        })
    return JSONResponse({
        "user": {"id": str(uid) if uid else None, "name": current_user.name,
                 "admin": current_user.is_admin, "canEdit": bool(uid and current_user.can_edit)},
        "drafts": drafts, "shared": shared, "reviews": reviews,
    }, headers=PRIVATE)


@router.get("/drafts/{draft_id}")
def draft(draft_id: UUID, current_user: CurrentUser, session: Session = Depends(get_session)):
    item = get_draft(session, _owner(current_user), draft_id)
    return JSONResponse({**_summary(item), "project": project_data(session, item)}, headers=PRIVATE)


@router.get("/drafts/{draft_id}/thumbnail")
def thumbnail(draft_id: UUID, current_user: CurrentUser, session: Session = Depends(get_session)):
    item = get_draft(session, _owner(current_user), draft_id)
    return Response(item.thumbnail, media_type="image/png", headers=PRIVATE)


@router.get("/shared/{draft_id}/image")
def shared_image(draft_id: UUID, current_user: CurrentUser, session: Session = Depends(get_session)):
    item = session.get(HandwritingSharedMap, draft_id)
    if not item:
        raise HTTPException(404, "共有中の地図が見つかりません。")
    return Response(item.image, media_type="image/png", headers=PRIVATE)


@router.get("/reviews/{review_id}/image")
def submitted_image(review_id: int, current_user: CurrentUser, session: Session = Depends(get_session)):
    if not session.get(HandwritingSubmission, review_id):
        raise HTTPException(404, "提出画像が見つかりません。")
    path, _ = review_file(session, review_id, 0, current_user)
    return FileResponse(path, media_type="image/png", headers=PRIVATE)


@router.post("/save")
def save(
    request: Request, current_user: CurrentUser,
    metadata: str = Form(...), layers: list[UploadFile] = File(...),
    preview: UploadFile = File(...), title: str = Form(""), body: str = Form(""),
    attachments: list[UploadFile] = File(default=[]), session: Session = Depends(get_session),
):
    uid = _check_editor(request, current_user)
    project = parse_project(metadata, len(layers))
    if project.id:
        existing = get_draft(session, uid, project.id)
        if existing.version != project.version or existing.kind != project.kind:
            raise conflict()
    if attachments and project.action != "submit":
        raise HTTPException(400, "追加の添付は提出時のみ指定できます。")
    size = project.width, project.height
    images = [read_png(layer, size) for layer in layers]
    # Only the submitted map has an extra attribution strip, outside the drawing.
    footer = 44 if project.kind == "map" and project.action == "submit" else 0
    flat, thumb = read_png(preview, (project.width, project.height + footer), thumbnail=True)
    draft_id = write_draft(session, uid, project, images, thumb)
    version = project.version + 1
    review_id = None
    if project.action == "submit":
        filename = project.title.replace("/", "／").replace("\\", "＼") + ".png"
        first = UploadFile(file=BytesIO(flat), filename=filename)
        with staged_review(session, current_user, title, body, [first, *attachments]) as item:
            review_id = item.id
            session.add(HandwritingSubmission(
                review_id=review_id, draft_id=draft_id, version=version,
                kind=project.kind, style=project.style,
            ))
            session.commit()
    else:
        if project.action == "share":
            share_map(session, draft_id, project, current_user.name, flat)
        session.commit()
    return JSONResponse({"id": str(draft_id), "version": version, "reviewId": review_id}, headers=PRIVATE)


@router.post("/shared/{draft_id}/withdraw")
def withdraw(
    draft_id: UUID, request: Request, current_user: CurrentUser,
    version: int = Form(...), session: Session = Depends(get_session),
):
    get_draft(session, _check_editor(request, current_user), draft_id)
    result = session.execute(delete(HandwritingSharedMap).where(
        HandwritingSharedMap.draft_id == draft_id, HandwritingSharedMap.version == version,
    ))
    if result.rowcount != 1:
        raise HTTPException(409, "共有状態が変わっています。一覧を開き直してください。")
    session.commit()
    return Response(status_code=204, headers=PRIVATE)
