import os
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlmodel import Session, col, select, update

from auth import get_current_staff_user, staff_auth_is_local_password
from csrf import verify_csrf
from database import get_session
from local_auth import AuthenticationFailed, LoginThrottled, authenticate_staff, revoke_session_token
from models import AuthenticationEvent, GuardianTerminalStatus, PasswordCredential
from security_config import kiosk_access_mode
from staff_permissions import require_live_admin
from template_utils import create_templates
from terminal_monitor_service import terminal_statuses
from time_utils import utc_now

router = APIRouter(prefix="/settings/guardian-terminals", tags=["guardian_terminals"])
templates = create_templates()
_PRIVATE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _token_available() -> bool:
    return (
        staff_auth_is_local_password()
        and kiosk_access_mode() == "token"
        and bool(os.getenv("HOIKUICT_KIOSK_TOKEN"))
    )


def _audit_reveal(session: Session, actor_id: UUID, result: str, reason: str) -> None:
    session.add(AuthenticationEvent(
        event_type="guardian_token_reveal", principal_type="staff", staff_user_id=actor_id,
        result=result, reason_code=reason,
    ))
    session.commit()


@router.get("/alert", response_class=HTMLResponse)
def monitor_alert(
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    if not current_user.is_admin:
        raise HTTPException(403, "管理者権限が必要です。")
    return templates.TemplateResponse(
        request,
        "guardian/_monitor_alert.html",
        {
            "terminal_alerts": [
                row for row in terminal_statuses(session) if row["stale"]
            ],
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("", response_class=HTMLResponse)
def monitor(
    request: Request,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    if not current_user.is_admin:
        raise HTTPException(403, "管理者権限が必要です。")
    return templates.TemplateResponse(
        request,
        "guardian/monitor.html",
        {
            "current_user": current_user,
            "statuses": terminal_statuses(session),
            "guardian_token_available": _token_available(),
        },
        headers=_PRIVATE_HEADERS,
    )


@router.post("/token/reveal", dependencies=[Depends(verify_csrf)])
def reveal_guardian_token(
    request: Request,
    password: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    if not current_user.is_admin:
        raise HTTPException(403, "管理者権限が必要です。", headers=_PRIVATE_HEADERS)
    if not _token_available():
        raise HTTPException(404, "現在はデバイストークンを確認できません。", headers=_PRIVATE_HEADERS)
    actor_id = require_live_admin(session, current_user).id
    # Only the signed-in administrator's own credential can be used.
    login_id = session.exec(select(PasswordCredential.login_id_normalized).where(
        PasswordCredential.principal_type == "staff", PasswordCredential.staff_user_id == actor_id,
    )).one_or_none()
    try:
        # Keep invalid input out of FastAPI's validation error responses.
        if not login_id or not password or len(password) > 1024:
            raise AuthenticationFailed()
        result = authenticate_staff(session, login_id=login_id, password=password, request=request)
        # Reuse login throttling without replacing the browser's staff session.
        revoke_session_token(session, result.session_token, reason="guardian_token_reauthentication")
        if result.user.id != actor_id:
            raise AuthenticationFailed()
    except LoginThrottled:
        _audit_reveal(session, actor_id, "failure", "temporarily_blocked")
        raise HTTPException(429, "時間をおいてからもう一度お試しください。", headers=_PRIVATE_HEADERS) from None
    except AuthenticationFailed:
        _audit_reveal(session, actor_id, "failure", "invalid_credentials")
        raise HTTPException(400, "本人確認ができませんでした。パスワードをもう一度入力してください。", headers=_PRIVATE_HEADERS) from None

    require_live_admin(session, current_user)
    _audit_reveal(session, actor_id, "success", "password_verified")
    return JSONResponse({"token": os.environ["HOIKUICT_KIOSK_TOKEN"]}, headers=_PRIVATE_HEADERS)


def _update_visible_terminal(session: Session, device_id: str, **changes) -> None:
    # Reject a stale settings form as well as a second removal once hidden.
    changed = session.exec(
        update(GuardianTerminalStatus)
        .where(GuardianTerminalStatus.device_id == device_id, col(GuardianTerminalStatus.hidden_at).is_(None))
        .values(**changes)
    )
    if changed.rowcount != 1:
        session.rollback()
        raise HTTPException(404, "端末が見つかりません。", headers=_PRIVATE_HEADERS)
    session.commit()


@router.post("/{device_id}/remove", dependencies=[Depends(verify_csrf)])
def remove_from_monitor(
    device_id: str,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    if not current_user.is_admin:
        raise HTTPException(403, "管理者権限が必要です。", headers=_PRIVATE_HEADERS)
    _update_visible_terminal(session, device_id, hidden_at=utc_now())
    return JSONResponse({"removed": True}, headers=_PRIVATE_HEADERS)


@router.post("/{device_id}")
def save_monitor(
    device_id: str,
    label: str = Form(...),
    enabled: str = Form(""),
    start_hour: int = Form(...),
    end_hour: int = Form(...),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    if not current_user.is_admin:
        raise HTTPException(403, "管理者権限が必要です。")
    if not label.strip() or len(label) > 100 or not 0 <= start_hour < end_hour <= 24:
        raise HTTPException(400, "端末名と監視時間（0〜24時）を確認してください。")
    _update_visible_terminal(
        session, device_id, label=label.strip(), monitoring_enabled=enabled == "yes",
        start_hour=start_hour, end_hour=end_hour,
    )
    return RedirectResponse("/settings/guardian-terminals", status_code=303)
