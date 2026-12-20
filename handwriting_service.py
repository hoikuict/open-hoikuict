"""Validate Klecks projects and keep each editable original private to its author."""
from base64 import b64encode
from io import BytesIO
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, update
from sqlmodel import Session, select

from models import HandwritingDraft, HandwritingLayer, HandwritingSharedMap
from time_utils import utc_now


class Layer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(max_length=200)
    opacity: float = Field(default=1, ge=0, le=1)
    isVisible: bool = True
    hasClipping: bool = False
    mixModeStr: Literal[
        "source-over", "darken", "multiply", "color-burn", "lighten", "screen",
        "color-dodge", "overlay", "soft-light", "hard-light", "difference",
        "exclusion", "hue", "saturation", "color", "luminosity",
    ] = "source-over"


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    id: UUID | None = None
    version: int = Field(default=0, ge=0)
    action: Literal["draft", "submit", "share"]
    title: str = Field(min_length=1, max_length=60)
    kind: Literal["map", "letter"]
    style: Literal["pale", "std"] | None = None
    mm: Literal[5, 10, 15] | None = None
    width: int
    height: int
    layers: list[Layer] = Field(min_length=2, max_length=16)


def parse_project(metadata: str, count: int) -> Project:
    try:
        project = Project.model_validate_json(metadata)
    except ValidationError:
        raise HTTPException(400, "原稿名とレイヤーの設定を確認してください。") from None
    if count != len(project.layers) or (project.id is None) != (project.version == 0):
        raise HTTPException(400, "原稿の版またはレイヤー数が一致しません。")
    dimensions = (project.width, project.height)
    if project.kind == "letter":
        if project.action == "share":
            raise HTTPException(400, "職員に共有できるのは散歩マップだけです。")
        if (not project.mm or project.style or count < 3
                or dimensions not in {(1132, 1600), (1600, 1132)}):
            raise HTTPException(400, "用紙・方眼と書き込み用のレイヤーを確認してください。")
    elif not project.style or project.mm or dimensions != (1600, 1132):
        raise HTTPException(400, "地図の種類とサイズを確認してください。")
    return project


def read_png(upload: UploadFile, size: tuple[int, int], *, thumbnail=False):
    limit = 10 * 1024 * 1024
    content = upload.file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(400, "画像は1枚10MB以内にしてください。")
    try:
        with Image.open(BytesIO(content), formats=["PNG"]) as image:
            if image.size != size or image.is_animated:
                raise ValueError()
            image.verify()
        with Image.open(BytesIO(content), formats=["PNG"]) as image:
            image.load()
            if not thumbnail:
                return content
            image.thumbnail((300, 300))
            buf = BytesIO()
            image.convert("RGBA").save(buf, format="PNG")
            return content, buf.getvalue()
    except (Image.DecompressionBombError, ValueError, OSError, SyntaxError):
        raise HTTPException(400, "画像を読み込めません。PNG形式とサイズを確認してください。") from None


def get_draft(session: Session, owner_id: UUID, draft_id: UUID) -> HandwritingDraft:
    draft = session.exec(select(HandwritingDraft).where(
        HandwritingDraft.id == draft_id, HandwritingDraft.owner_id == owner_id
    )).first()
    if draft is None:
        raise HTTPException(404, "自分の下書きが見つかりません。")
    return draft


def project_data(session: Session, draft: HandwritingDraft) -> dict:
    rows = session.exec(select(HandwritingLayer).where(
        HandwritingLayer.draft_id == draft.id
    ).order_by(HandwritingLayer.position))
    return {
        "width": draft.width, "height": draft.height,
        "layers": [
            {**row.properties, "image": "data:image/png;base64," + b64encode(row.image).decode("ascii")}
            for row in rows
        ],
    }


def conflict():
    return HTTPException(409, "別の画面で更新されています。現在の内容を残す場合は別の原稿として保存してください。")


def write_draft(session: Session, owner_id: UUID, project: Project, images: list[bytes],
                thumbnail: bytes) -> UUID:
    draft_id = project.id or uuid4()
    values = project.model_dump(exclude={"id", "layers", "action", "version"})
    values.update(thumbnail=thumbnail, updated_at=utc_now(), version=project.version + 1)
    if project.id is None:
        session.add(HandwritingDraft(id=draft_id, owner_id=owner_id, **values))
        session.flush()
    else:
        result = session.execute(update(HandwritingDraft).where(
            HandwritingDraft.id == draft_id, HandwritingDraft.owner_id == owner_id,
            HandwritingDraft.version == project.version, HandwritingDraft.kind == project.kind,
        ).values(**values))
        if result.rowcount != 1:
            raise conflict()
        session.execute(delete(HandwritingLayer).where(HandwritingLayer.draft_id == draft_id))
    for index, layer in enumerate(project.layers):
        session.add(HandwritingLayer(
            draft_id=draft_id, position=index, properties=layer.model_dump(), image=images[index],
        ))
    return draft_id


def share_map(session: Session, draft_id: UUID, project: Project, owner_name: str, image: bytes):
    session.merge(HandwritingSharedMap(
        draft_id=draft_id, title=project.title, style=project.style, owner_name=owner_name,
        version=project.version + 1, shared_at=utc_now(), image=image,
    ))
