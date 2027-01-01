"""Private parent histories. Staff have a separate, read-only projection."""
from __future__ import annotations

import hmac
import json
import os
import secrets
from dataclasses import dataclass
from time import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlmodel import Session, select
from starlette.datastructures import FormData

from auth import LOCAL_PARENT_SESSION_COOKIE, PRODUCTION_PARENT_SESSION_COOKIE, get_current_parent_account_id
from database import get_session
from models import Child, ParentAccount, ParentAccountStatus, ParentChildLink, ParentHealthRecord
from parent_health_record_service import (
    HEALTH_HEADERS, KINDS, RESULTS, cancel_entry, entry_values, owned_records, put_entry,
    read_values, validate_entry,
)
from parent_test_registration import in_cycle, lock_account
from template_utils import create_templates
from time_utils import local_today

router = APIRouter(tags=["parent_health_records"], default_response_class=HTMLResponse)
templates = create_templates()
MENU = "/parent-portal/health-records"
BASE = "/parent-portal/children/{child_id}/health-records"
_LOCAL_KEY = secrets.token_bytes(32)
STALE = "記録または登録状況が変わりました。一覧から最新の内容を確認してください。"
NOTICES = {
    "private": "自分用に保存しました。",
    "shared": "園と共有する記録を保存しました。",
    "unshared": "共有を解除し、自分用に保存しました。",
    "updated": "共有内容を更新しました。",
    "cancelled": "記録を取り消しました。",
    "withdrawn": "記録を取り消し、園との共有を終了しました。",
}


def _redirect(url):
    return RedirectResponse(url, status_code=303, headers=HEALTH_HEADERS)


def _missing():
    raise HTTPException(404, "園児または記録が見つかりません。", headers=HEALTH_HEADERS)


@dataclass
class Portal:
    request: Request
    session: Session
    parent: ParentAccount
    children: list[Child]
    child: Child | None
    link: ParentChildLink | None
    form: FormData
    filter_type: str

    @property
    def base(self):
        return BASE.format(child_id=self.child.id) if self.child else MENU

    def render(self, step, *, status=200, **context):
        return templates.TemplateResponse(
            self.request, "parent_portal/health_records/index.html", {
                "parent_portal_mode": True, "private_parent_health": True, "current_parent_user": self.parent,
                "children": self.children, "child": self.child, "step": step, "filter_type": self.filter_type,
                "base_url": self.base, "menu_url": MENU, "today": local_today().isoformat(), "kinds": KINDS,
                "result_options": RESULTS, "notice": "", "errors": {}, **context,
            }, status_code=status, headers=HEALTH_HEADERS,
        )

    def record(self, record_id: int) -> ParentHealthRecord:
        if not 0 < record_id < 2**63:
            _missing()
        record = self.session.exec(owned_records(self.parent.id, self.child.id).where(
            ParentHealthRecord.id == record_id
        )).first()
        if record is None:
            _missing()
        return record

    def conflict(self):
        # Do not echo submitted data into a different sign-in or a different child's page.
        return self.render("choose", status=409, errors={"form": STALE})


async def _posted_form(request: Request) -> FormData:
    form = await request.form() if request.method == "POST" else FormData()
    if len(form) != len(form.multi_items()) or any(not isinstance(v, str) for v in form.values()):
        raise HTTPException(400, "入力内容を確認してください。", headers=HEALTH_HEADERS)
    return form


def _portal(request: Request, form: FormData = Depends(_posted_form), session: Session = Depends(get_session)):
    # Keep synchronous account lookups and lock waits off the event loop.
    parent_id = get_current_parent_account_id(request)
    if parent_id is None:
        raise HTTPException(303, headers={**HEALTH_HEADERS, "Location": "/parent-portal/login"})
    writing = form.get("action") in ("save", "cancel")
    if writing:
        # Acquire the same lock as registration reset before checking account and link again.
        try:
            lock_account(session, parent_id)
        except OperationalError:
            session.rollback()
            raise HTTPException(503, "保存できませんでした。時間をおいて再度お試しください。",
                                headers=HEALTH_HEADERS) from None
    parent = session.get(ParentAccount, parent_id)
    if not parent or parent.status != ParentAccountStatus.active or in_cycle(session, parent_id):
        raise HTTPException(303, headers={**HEALTH_HEADERS, "Location": "/parent-portal/login"})
    query = (select(Child, ParentChildLink).join(ParentChildLink, ParentChildLink.child_id == Child.id)
             .where(ParentChildLink.parent_account_id == parent_id)
             .order_by(Child.last_name_kana, Child.first_name_kana, Child.id))
    rows = session.exec(query.with_for_update() if writing else query).all()
    try:
        child_id = int(request.path_params["child_id"]) if "child_id" in request.path_params else None
    except ValueError:
        _missing()
    child, link = next(((c, link) for c, link in rows if c.id == child_id), (None, None))
    if child_id is not None and not child:
        _missing()
    filter_type = request.query_params.get("filter")
    return Portal(request, session, parent, [c for c, _ in rows], child, link, form,
                  filter_type if filter_type in KINDS else "all")


@router.get(MENU)
def menu(p: Portal = Depends(_portal)):
    if len(p.children) == 1:
        return _redirect(BASE.format(child_id=p.children[0].id))
    return p.render("choose")


@router.get(BASE)
def history(child_id: int, p: Portal = Depends(_portal)):
    query = owned_records(p.parent.id, child_id)
    if p.filter_type != "all":
        query = query.where(ParentHealthRecord.record_type == p.filter_type)
    rows = p.session.exec(query.order_by(ParentHealthRecord.record_date.desc(), ParentHealthRecord.id.desc()))
    records = [entry_values(child_id, row.record_type, row) for row in rows]
    outcome = p.request.query_params.get("result")
    return p.render("list", records=records,
                    notice=NOTICES[outcome] if outcome in ("cancelled", "withdrawn") else "")


def _signature(*parts) -> str:
    data = json.dumps(["parent-health-v1", *parts], sort_keys=True, separators=(",", ":"))
    key = os.environ.get("HOIKUICT_SECRET_KEY", "").encode() or _LOCAL_KEY
    return hmac.digest(key, data.encode(), "sha256").hex()


def _revision(p: Portal, kind: str, record: ParentHealthRecord | None):
    # A separate nonce per new form also prevents replay after an entry is later cancelled.
    submitted = p.form.get("revision", "")
    nonce = submitted.partition(".")[0] if p.form else secrets.token_hex(16)
    if len(nonce) != 32 or not nonce.isascii():
        return None
    cookie = (p.request.cookies.get(PRODUCTION_PARENT_SESSION_COOKIE)
              or p.request.cookies.get(LOCAL_PARENT_SESSION_COOKIE, ""))
    stamp = _signature(
        "edit", nonce, p.parent.id, cookie, getattr(p.request.state, "csrf_token", ""),
        p.child.id, str(p.child.birth_date), p.link.id, str(p.link.created_at), kind,
        (record.id, record.revision) if record else None,
    )
    revision = nonce + "." + stamp
    if p.form and (not submitted.isascii() or not hmac.compare_digest(submitted, revision)):
        return None
    return revision


def _confirmation(revision: str, values: dict, issued: int | None = None) -> str:
    issued = int(time()) if issued is None else issued
    return f"{issued}." + _signature("review", revision, issued, values)


def _confirmed(form, revision, values):
    token = form.get("confirmation", "")
    if len(token) > 90 or not token.isascii():
        return False
    try:
        issued = int(token.partition(".")[0])
    except ValueError:
        return False
    return 0 <= time() - issued <= 1800 and hmac.compare_digest(token, _confirmation(revision, values, issued))


@router.get(BASE + "/{record_id}")
def detail(child_id: int, record_id: int, p: Portal = Depends(_portal)):
    record = p.record(record_id)
    outcome = p.request.query_params.get("result")
    allowed = ("shared", "updated") if record.shared else ("private", "unshared")
    return p.render("detail", r=entry_values(child_id, record.record_type, record),
                    notice=NOTICES[outcome] if outcome in allowed else "")


@router.api_route(BASE + "/new/{record_type}", methods=["GET", "POST"])
def create(child_id: int, record_type: str, p: Portal = Depends(_portal)):
    if record_type not in KINDS:
        _missing()
    return _edit(p, record_type, None)


@router.api_route(BASE + "/{record_id}/edit", methods=["GET", "POST"])
def edit(child_id: int, record_id: int, p: Portal = Depends(_portal)):
    record = p.record(record_id)
    return _edit(p, record.record_type, record)


def _edit(p: Portal, record_type: str, record: ParentHealthRecord | None):
    revision = _revision(p, record_type, record)
    if revision is None:
        return p.conflict()
    context = {"revision": revision, "was_shared": bool(record and record.shared)}
    if p.request.method == "GET":
        values = entry_values(p.child.id, record_type, record)
        same_day = p.request.query_params.get("same_day")
        if same_day is not None and record is None:
            if record_type != "vax" or not same_day.isdecimal() or len(same_day) > 19:
                _missing()
            source = p.record(int(same_day))
            if source.record_type != "vax":
                _missing()
            values["date"] = source.record_date.isoformat()
        return p.render("edit", r=values, **context)

    action = p.form.get("action")
    if action not in ("edit", "review", "save"):
        raise HTTPException(400, "操作を選び直してください。", headers=HEALTH_HEADERS)
    values = read_values(p.child.id, record_type, record.id if record else None, p.form)
    if action == "edit":
        return p.render("edit", r=values, **context)
    errors = validate_entry(p.session, p.parent.id, p.child.birth_date, values)
    if errors:
        return p.render("edit", r=values, errors=errors, status=422, **context)
    if action == "review":
        return p.render("review", r=values, confirmation=_confirmation(revision, values), **context)
    if not _confirmed(p.form, revision, values):
        return p.render("edit", r=values, errors={"form": "入力内容をもう一度確認してください。"},
                        status=409, **context)

    try:
        saved = put_entry(p.session, p.parent.id, values, record, revision.partition(".")[0])
        target = p.base + f"/{saved.id}"
        p.session.commit()
    except IntegrityError:
        p.session.rollback()
        return p.conflict()
    except OperationalError:
        p.session.rollback()
        return p.render("edit", status=503, r=values, errors={
            "form": "保存できませんでした。時間をおいてもう一度確認してください。",
        }, **context)
    if values["share"]:
        result = "updated" if context["was_shared"] else "shared"
    else:
        result = "unshared" if context["was_shared"] else "private"
    keep = p.filter_type if p.filter_type == record_type else "all"
    return _redirect(f"{target}?filter={keep}&result={result}")


@router.api_route(BASE + "/{record_id}/cancel", methods=["GET", "POST"])
def cancel(child_id: int, record_id: int, p: Portal = Depends(_portal)):
    record = p.record(record_id)
    revision = _revision(p, "cancel", record)
    if revision is None:
        return p.conflict()
    values = entry_values(child_id, record.record_type, record)
    if p.request.method == "GET":
        return p.render("cancel", r=values, revision=revision, confirmation=_confirmation(revision, values))
    if p.form.get("action") != "cancel" or not _confirmed(p.form, revision, values):
        return p.conflict()
    result = "withdrawn" if record.shared else "cancelled"
    target = p.base
    try:
        cancel_entry(p.session, record)
        p.session.commit()
    except IntegrityError:
        p.session.rollback()
        return p.conflict()
    except OperationalError:
        p.session.rollback()
        return p.render("detail", status=503, r=values, errors={
            "form": "取り消せませんでした。時間をおいてもう一度確認してください。",
        })
    return _redirect(f"{target}?filter={p.filter_type}&result={result}")
