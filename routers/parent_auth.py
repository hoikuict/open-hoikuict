from __future__ import annotations

from datetime import date
import time
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import Session, select

from auth import (
    clear_parent_account_cookie,
    get_current_parent_account_id,
    get_current_staff_user,
    require_local_parent_auth,
    set_local_parent_session_cookie,
)
from database import get_session
from local_auth import AuthenticationFailed, LoginThrottled, PasswordPolicyError
from models import (
    AuthSession,
    Child,
    ChildStatus,
    ParentAccount,
    ParentCredentialProvisioningAudit,
    ParentEnrollment,
    ParentMailDelivery,
    ParentNamedQR,
    ParentPublicRegistration,
    ParentPublicRegistrationSettings,
    ParentRegistrationRequest,
    ParentTestRegistration,
    PasswordCredential,
    User,
)
from parent_auth import (
    MAX_VERIFICATION_ATTEMPTS,
    PARENT_LOGIN_FAILURE_MESSAGE,
    REGISTRATION_MAIL_HOURS,
    authenticate_parent,
    change_parent_login_id_by_admin,
    change_parent_password,
    complete_parent_action_password,
    complete_parent_registration,
    exchange_completion_token,
    exchange_invitation_token,
    exchange_parent_action_code,
    issue_parent_invitation,
    issue_parent_password_code,
    parent_invitation_requirements,
    review_parent_registration,
    registration_token_from_input,
    submit_parent_identity,
)
from security_config import secure_cookie_enabled
from time_utils import utc_now
from parent_account_lifecycle import (
    ACTIONS, StaleParentLifecycle, change_parent_lifecycle, parent_lifecycle_state,
    validate_parent_lifecycle,
)
from template_utils import create_templates
from url_utils import safe_internal_redirect
from parent_enrollment import (
    CHILD_FIELDS, GUARDIAN_FIELDS, FIELD_LABELS, enrollment_state, enrollment_target,
    latest_enrollment, prepare_enrollment, submit_enrollment,
    GUARDIAN_ONLY_FIELDS, is_auto_enrollment, is_guardian_only_submission, guardian_prefill_values,
)
from family_support import validate_parent_contact_email
from parent_public_registration import (
    InvalidRegistrationEmail, RegistrationLimited, limit_public_network, public_registration_enabled,
    public_registration_targets, public_registration_url, request_public_registration,
)
import parent_named_qr as named_qr
import parent_test_registration as rehearsal
import parent_trial as trial
from types import SimpleNamespace
from local_auth import validate_new_password
from parent_enrollment import QR_IDENTITY_FIELDS, validate_enrollment_data


router = APIRouter(
    tags=["parent-auth-local"], dependencies=[Depends(require_local_parent_auth)]
)
templates = create_templates()
REGISTRATION_COOKIE = "hoikuict_parent_registration"
COMPLETED_PATH = "/parent-portal/register/completed"
COMPLETED_NOTICE = "hoikuict_parent_completed_notice"
REGISTRATION_STATUS_LABELS = {
    "invited": "招待済み",
    "pending_review": "確認待ち",
    "approved": "承認済み",
    "rejected": "却下",
    "completed": "登録完了",
    "expired": "期限切れ",
    "cancelled": "取消済み",
}


def _no_store(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _render(request: Request, template: str, context: dict, status_code: int = 200):
    return _no_store(
        templates.TemplateResponse(
            request,
            template,
            {"request": request, "parent_portal_mode": True, **context},
            status_code=status_code,
        )
    )


def _render_staff(
    request: Request, template: str, context: dict, status_code: int = 200
):
    return _no_store(
        templates.TemplateResponse(
            request,
            template,
            {"request": request, "parent_portal_mode": False, **context},
            status_code=status_code,
        )
    )


def _set_registration_cookie(response, raw_state: str, *, max_age: int = 15 * 60) -> None:
    response.set_cookie(
        REGISTRATION_COOKIE,
        raw_state,
        max_age=max_age,
        httponly=True,
        secure=secure_cookie_enabled(),
        samesite="lax",
        path="/parent-portal",
    )


def _clear_registration_cookie(response) -> None:
    response.delete_cookie(
        REGISTRATION_COOKIE,
        path="/parent-portal",
        secure=secure_cookie_enabled(),
        httponly=True,
        samesite="lax",
    )


@router.get("/parent-portal/login", response_class=HTMLResponse)
def parent_login_page(request: Request):
    first_login = request.query_params.get("first_login") == "1"
    requested_redirect = safe_internal_redirect(
        request.query_params.get("redirect", "/parent-portal/"),
        "/parent-portal/",
    )
    if not requested_redirect.startswith("/parent-portal/"):
        requested_redirect = "/parent-portal/"
    return _render(
        request,
        "parent_auth/login.html",
        {
            "login_id": "",
            "form_error": "",
            "first_login": first_login,
            "password_changed": not first_login and request.query_params.get("password_changed") == "1",
            "redirect_to": requested_redirect,
        },
    )


@router.post("/parent-portal/login")
def parent_login(
    request: Request,
    login_id: str = Form(...),
    password: str = Form(...),
    redirect_to: str = Form("/parent-portal/"),
    session: Session = Depends(get_session),
):
    try:
        result = authenticate_parent(
            session, login_id=login_id, password=password, request=request
        )
    except (AuthenticationFailed, LoginThrottled):
        return _render(
            request,
            "parent_auth/login.html",
            {
                "login_id": login_id,
                "form_error": PARENT_LOGIN_FAILURE_MESSAGE,
                "first_login": request.query_params.get("first_login") == "1",
                "password_changed": False,
                "redirect_to": redirect_to,
            },
            400,
        )
    target = safe_internal_redirect(redirect_to, "/parent-portal/")
    if not target.startswith("/parent-portal/"):
        target = "/parent-portal/"
    if rehearsal.in_cycle(session, result.account.id):
        target = "/parent-portal/register/test-login"
    response = RedirectResponse(target, status_code=303)
    set_local_parent_session_cookie(response, result.session_token)
    return _no_store(response)


@router.get("/parent-portal/register/test-login", response_class=HTMLResponse)
def test_login_page(request: Request, session: Session = Depends(get_session)):
    account_id = get_current_parent_account_id(request)
    marker = session.get(ParentTestRegistration, account_id) if account_id else None
    reg = session.get(ParentRegistrationRequest, marker.current_registration_id) if marker and marker.current_registration_id else None
    enrollment = session.get(ParentEnrollment, reg.id) if reg else None
    if (not reg or reg.parent_account_id != account_id or reg.status != "completed"
            or not rehearsal.current_test(session, reg, enrollment)):
        return _no_store(RedirectResponse("/parent-portal/login", status_code=303))
    return _render(request, "parent_auth/test_login.html", {"child_name": enrollment.child_name})


@router.get("/parent-portal/register/invite", response_class=HTMLResponse)
def invitation_landing(request: Request):
    return _registration_exchange_page(request, "invite")


@router.get(named_qr.PATH, response_class=HTMLResponse)
def named_qr_entry(request: Request):
    return _render(request, "parent_auth/named_qr_entry.html", {})


@router.post(named_qr.PATH)
def named_qr_verify(request: Request, token: str = Form(""), code: str = Form(""),
                    action: str = Form("verify"), session: Session = Depends(get_session)):
    from parent_public_registration import consume_registration_limit
    from parent_auth import _request_network
    try:
        consume_registration_limit(session, _request_network(request), bucket_type="named_qr_ip", limit=100)
        if action not in {"resend", "verify"}:
            raise ValueError("確認または再送を選んでください。")
        raw = named_qr.exchange(session, token, code, resend=action == "resend")
    except RegistrationLimited as exc:
        return _no_store(JSONResponse({"detail": "操作が続いています。時間をおいてお試しください。"},
                                        status_code=429, headers={"Retry-After": str(exc.retry_after)}))
    except ValueError as exc:
        session.rollback()
        return _no_store(JSONResponse({"detail": str(exc)}, status_code=400))
    response = JSONResponse({"verified": bool(raw)})
    if raw:
        _set_registration_cookie(response, raw, max_age=2 * 3600)
    return _no_store(response)


@router.get("/parent-portal/register/apply", response_class=HTMLResponse)
def public_registration_page(request: Request, session: Session = Depends(get_session)):
    return _render(request, "parent_auth/public_registration.html", {
        "accepting": public_registration_enabled(session), "email": "", "form_error": "",
    })


@router.post("/parent-portal/register/apply")
def public_registration_request(request: Request, email: str = Form(""),
                                session: Session = Depends(get_session)):
    if not public_registration_enabled(session):
        return _render(request, "parent_auth/public_registration.html", {
            "accepting": False, "email": "", "form_error": "",
        }, 403)
    try:
        limit_public_network(session, request)
    except RegistrationLimited as exc:
        response = _render(request, "parent_auth/public_registration.html", {
            "accepting": True, "email": "", "form_error": "この接続からの申請が続いたため、一時的に受付を制限しています。15分ほどあけてお試しください。",
        }, 429)
        response.headers["Retry-After"] = str(exc.retry_after)
        return response
    started = time.monotonic()
    try:
        request_public_registration(session, email)
    except InvalidRegistrationEmail:
        session.rollback()
        return _render(request, "parent_auth/public_registration.html", {
            "accepting": True, "email": email[:255], "form_error": "受信できるメールアドレスを入力してください",
        }, 400)
    except (IntegrityError, ValueError):
        # A simultaneous request or an existing login ID gets the same response.
        session.rollback()
    finally:
        time.sleep(max(0, 0.25 - (time.monotonic() - started)))
    return _render(request, "parent_auth/public_registration_sent.html", {
        "registration_mail_hours": REGISTRATION_MAIL_HOURS,
    })


def _registration_exchange_page(request: Request, purpose: str, *, error="", status_code=200):
    return _render(
        request,
        "parent_auth/token_exchange.html",
        {
            "verify_url": f"/parent-portal/register/{purpose}/verify",
            "heading": "初回登録" if purpose == "invite" else "パスワード設定",
            "registration_mail_hours": REGISTRATION_MAIL_HOURS,
            "form_error": error,
        },
        status_code,
    )


def _registration_exchange_error(request: Request, purpose: str):
    return _registration_exchange_page(
        request, purpose, status_code=400,
        error="登録コードを確認できませんでした。最新のメールから登録コードまたはリンクを貼り付けてください。"
              "メールに記載の有効期限を過ぎた場合や、既に使用した場合は、施設へ再送をご依頼ください。",
    )


@router.post("/parent-portal/register/invite/verify")
def invitation_verify(
    request: Request,
    token: str = Form(""),
    session: Session = Depends(get_session),
):
    try:
        state = exchange_invitation_token(session, registration_token_from_input(token, "invite"))
    except AuthenticationFailed:
        return _registration_exchange_error(request, "invite")
    response = RedirectResponse("/parent-portal/register/identity", status_code=303)
    from parent_auth import token_hash
    from models import ParentRegistrationSession
    registration_state = session.get(ParentRegistrationSession, token_hash(state))
    is_enrollment = session.get(ParentEnrollment, registration_state.registration_request_id) is not None
    _set_registration_cookie(response, state, max_age=2 * 60 * 60 if is_enrollment else 15 * 60)
    return _no_store(response)


@router.get("/parent-portal/register/identity", response_class=HTMLResponse)
def identity_page(request: Request, session: Session = Depends(get_session)):
    if not request.cookies.get(REGISTRATION_COOKIE):
        return _no_store(
            RedirectResponse(
                "/parent-portal/register/status?state=invalid", status_code=303
            )
        )
    from parent_auth import _get_registration_session
    try:
        state = _get_registration_session(session, request.cookies[REGISTRATION_COOKIE], "identity")
        if session.get(ParentEnrollment, state.registration_request_id):
            _, _, enrollment, _ = enrollment_state(session, request.cookies[REGISTRATION_COOKIE])
            parts = enrollment.child_name.split(maxsplit=1)
            values = {"last_name": parts[0], "first_name": parts[1]} if len(parts) == 2 else {}
            is_public = session.get(ParentPublicRegistration, state.registration_request_id) is not None
            if is_public:
                values = {}
            elif enrollment.child_id is not None:
                values = guardian_prefill_values(enrollment)
            return _enrollment_form(request, enrollment, values, public_application=is_public,
                                    named=bool(session.get(ParentNamedQR, state.registration_request_id)))
    except AuthenticationFailed:
        return _no_store(RedirectResponse("/parent-portal/register/status?state=invalid", status_code=303))
    return _render(request, "parent_auth/identity.html", {"form_error": ""})


def _enrollment_form(request, enrollment, values, error="", status_code=200, *, public_application=False, named=False):
    original = guardian_prefill_values(enrollment, public_application=public_application)
    return _render(request, "parent_auth/enrollment.html", {
        "enrollment": enrollment, "values": values, "form_error": error,
        "child_fields": CHILD_FIELDS, "guardian_fields": GUARDIAN_FIELDS,
        "public_application": public_application, "named_qr": named,
        "test_mode": rehearsal.is_test(enrollment),
        "guardian_only": enrollment.child_id is not None and not public_application,
        "prefilled_guardian": bool(original), "original_guardian": original,
    }, status_code)


@router.post("/parent-portal/register/enrollment")
async def enrollment_submit(request: Request, session: Session = Depends(get_session)):
    raw_state = request.cookies.get(REGISTRATION_COOKIE, "")
    try:
        _, reg, enrollment, _ = enrollment_state(session, raw_state)
        form = await request.form()
        named = bool(session.get(ParentNamedQR, reg.id))
        if form.get("named_registration", "") != (str(reg.id) if named else ""):
            return _render(request, "parent_auth/status.html", {
                "message": "別の登録画面が開かれています。ご本人の用紙または招待メールからやり直してください。"
            }, 409)
        values = {key: str(form.get(key, "")) for key in FIELD_LABELS}
        submit_enrollment(session, raw_state, values)
    except (AuthenticationFailed, IntegrityError):
        session.rollback()
        return _no_store(RedirectResponse("/parent-portal/register/status?state=invalid", status_code=303))
    except ValueError as exc:
        session.rollback()
        return _enrollment_form(request, enrollment, values, str(exc), 400,
                                public_application=bool(session.get(ParentPublicRegistration, enrollment.registration_request_id)),
                                named=named)
    response = _render(request, "parent_auth/enrollment_submitted.html", {
        "named_qr": named, "auto_approved": is_auto_enrollment(enrollment),
        "contact_pending": bool(enrollment.submitted_data.get("_qr_contact_changes")),
        "test_mode": rehearsal.is_test(enrollment),
    })
    _clear_registration_cookie(response)
    return response


@router.post("/parent-portal/register/named-qr/quit")
def named_qr_quit(request: Request, named_registration: str = Form(""), session: Session = Depends(get_session)):
    try:
        state, reg, _, _ = enrollment_state(session, request.cookies.get(REGISTRATION_COOKIE, ""))
        if named_registration != str(reg.id) or not session.get(ParentNamedQR, reg.id):
            return _render(request, "parent_auth/status.html", {"message": "別の登録画面が開かれています。"}, 409)
        state.consumed_at = utc_now()
        session.add(state)
        session.commit()
    except AuthenticationFailed:
        return _render(request, "parent_auth/status.html", {"message": "この入力画面の有効期限が切れました。"}, 400)
    response = _render(request, "parent_auth/status.html", {
        "message": "入力を終了しました。再開するときは用紙のQRコードを読み取り、コードを再送してください。"
    })
    _clear_registration_cookie(response)
    return response


@router.post("/parent-portal/register/identity")
def identity_submit(
    request: Request,
    guardian_name: str = Form(...),
    child_name: str = Form(...),
    child_birth_date: date = Form(...),
    session: Session = Depends(get_session),
):
    try:
        registration = submit_parent_identity(
            session,
            raw_state=request.cookies.get(REGISTRATION_COOKIE, ""),
            guardian_name=guardian_name,
            child_name=child_name,
            child_birth_date=child_birth_date,
        )
    except (AuthenticationFailed, ValueError):
        return _no_store(
            RedirectResponse(
                "/parent-portal/register/status?state=invalid", status_code=303
            )
        )
    if registration.status == "expired":
        response = RedirectResponse(
            "/parent-portal/register/status?state=attempts_exhausted", status_code=303
        )
        _clear_registration_cookie(response)
        return _no_store(response)
    if registration.matched_child_id is None:
        remaining = max(
            0, MAX_VERIFICATION_ATTEMPTS - registration.verification_attempt_count
        )
        return _render(
            request,
            "parent_auth/identity.html",
            {
                "form_error": f"入力内容を確認してください。あと{remaining}回入力できます。"
            },
            400,
        )
    response = RedirectResponse(
        "/parent-portal/register/status?state=submitted", status_code=303
    )
    _clear_registration_cookie(response)
    return _no_store(response)


@router.get("/parent-portal/register/status", response_class=HTMLResponse)
def registration_status(request: Request):
    state = request.query_params.get("state", "submitted")
    if state == "submitted":
        message = "園に確認を依頼しました"
    elif state == "attempts_exhausted":
        message = "入力回数の上限に達しました。施設へ再招待をご依頼ください。"
    else:
        message = "リンクの有効期限が切れているか、既に使用されています。施設へご連絡ください。"
    return _render(request, "parent_auth/status.html", {"message": message})


@router.get("/parent-portal/register/complete", response_class=HTMLResponse)
def completion_page(request: Request, session: Session = Depends(get_session)):
    from parent_auth import _get_registration_session

    has_state = False
    try:
        state = _get_registration_session(session, request.cookies.get(REGISTRATION_COOKIE, ""), "complete")
        registration = session.get(ParentRegistrationRequest, state.registration_request_id)
        has_state = registration is not None and registration.status == "approved"
    except AuthenticationFailed:
        pass
    if not has_state:
        return _registration_exchange_page(request, "complete")
    return _render(
        request,
        "parent_auth/complete.html",
        {
            "verify_url": "/parent-portal/register/complete/verify",
            "heading": "パスワード設定",
            "form_error": "",
        },
    )


@router.post("/parent-portal/register/complete/verify")
def completion_verify(request: Request, token: str = Form(""), session: Session = Depends(get_session)):
    try:
        state = exchange_completion_token(session, registration_token_from_input(token, "complete"))
    except AuthenticationFailed:
        return _registration_exchange_error(request, "complete")
    response = RedirectResponse("/parent-portal/register/complete", status_code=303)
    _set_registration_cookie(response, state)
    return _no_store(response)


@router.post("/parent-portal/register/complete")
def completion_submit(
    request: Request,
    password: str = Form(...),
    password_confirmation: str = Form(...),
    session: Session = Depends(get_session),
):
    try:
        complete_parent_registration(
            session,
            raw_state=request.cookies.get(REGISTRATION_COOKIE, ""),
            password=password,
            password_confirmation=password_confirmation,
        )
    except (AuthenticationFailed, PasswordPolicyError, ValueError) as exc:
        session.rollback()
        return _render(
            request,
            "parent_auth/complete.html",
            {"form_error": str(exc), "verify_url": "", "heading": "パスワード設定"},
            400,
        )
    response = RedirectResponse(COMPLETED_PATH, status_code=303)
    _clear_registration_cookie(response)
    # A display hint for the redirect only. No credentials, account ID or login rights.
    response.set_cookie(
        COMPLETED_NOTICE, "1", max_age=120, path=COMPLETED_PATH,
        httponly=True, secure=secure_cookie_enabled(), samesite="lax",
    )
    return _no_store(response)


@router.get(COMPLETED_PATH, response_class=HTMLResponse)
def registration_completed(request: Request):
    if request.cookies.get(COMPLETED_NOTICE) != "1":
        return _no_store(RedirectResponse("/parent-portal/login", status_code=303))
    response = _render(request, "parent_auth/registration_completed.html", {})
    response.delete_cookie(
        COMPLETED_NOTICE, path=COMPLETED_PATH,
        httponly=True, secure=secure_cookie_enabled(), samesite="lax",
    )
    return response


def _action_page(
    request: Request, purpose: str, form_error: str = "", status_code: int = 200
):
    return _render(
        request,
        "parent_auth/action_code.html",
        {"purpose": purpose, "form_error": form_error},
        status_code,
    )


def _action_path(purpose: str) -> str:
    return {"parent_reset": "reset", "parent_resume": "resume", "parent_activate": "activate"}[purpose]


def _verify_action_code(
    request: Request, session: Session, raw_code: str, purpose: str
):
    try:
        state = exchange_parent_action_code(session, raw_code, purpose, request)
    except AuthenticationFailed as exc:
        return _action_page(request, purpose, str(exc), 400)
    response = RedirectResponse(
        f"/parent-portal/{_action_path(purpose)}?verified=1", status_code=303
    )
    _set_registration_cookie(response, state)
    return _no_store(response)


def _complete_action_password(
    request: Request,
    session: Session,
    *,
    purpose: str,
    password: str,
    password_confirmation: str,
):
    try:
        complete_parent_action_password(
            session,
            raw_state=request.cookies.get(REGISTRATION_COOKIE, ""),
            purpose=purpose,
            password=password,
            password_confirmation=password_confirmation,
        )
    except AuthenticationFailed:
        session.rollback()
        response = RedirectResponse(
            "/parent-portal/register/status?state=invalid", status_code=303
        )
        _clear_registration_cookie(response)
        return _no_store(response)
    except (PasswordPolicyError, ValueError) as exc:
        session.rollback()
        return _render(
            request,
            "parent_auth/action_password.html",
            {"purpose": purpose, "form_error": str(exc)},
            400,
        )
    response = RedirectResponse(
        "/parent-portal/login?password_changed=1", status_code=303
    )
    _clear_registration_cookie(response)
    if purpose == "parent_reset":
        clear_parent_account_cookie(response, request)
    return _no_store(response)


@router.get("/parent-portal/reset", response_class=HTMLResponse)
def reset_page(request: Request):
    return _action_page(request, "parent_reset")


@router.get("/parent-portal/activate", response_class=HTMLResponse)
def activate_page(request: Request):
    return _action_page(request, "parent_activate")


@router.get("/parent-portal/resume", response_class=HTMLResponse)
def resume_page(request: Request):
    return _action_page(request, "parent_resume")


@router.post("/parent-portal/resume/verify")
def resume_verify(request: Request, reset_code: str = Form(...), session: Session = Depends(get_session)):
    return _verify_action_code(request, session, reset_code, "parent_resume")


@router.post("/parent-portal/resume/complete")
def resume_complete(request: Request, password: str = Form(...), password_confirmation: str = Form(...),
                    session: Session = Depends(get_session)):
    return _complete_action_password(request, session, purpose="parent_resume", password=password,
                                     password_confirmation=password_confirmation)


@router.post("/parent-portal/reset/verify")
def reset_verify(
    request: Request,
    reset_code: str = Form(...),
    session: Session = Depends(get_session),
):
    return _verify_action_code(request, session, reset_code, "parent_reset")


@router.post("/parent-portal/activate/verify")
def activate_verify(
    request: Request,
    activation_code: str = Form(...),
    session: Session = Depends(get_session),
):
    return _verify_action_code(request, session, activation_code, "parent_activate")


@router.post("/parent-portal/reset/complete")
def reset_complete(
    request: Request,
    password: str = Form(...),
    password_confirmation: str = Form(...),
    session: Session = Depends(get_session),
):
    return _complete_action_password(
        request,
        session,
        purpose="parent_reset",
        password=password,
        password_confirmation=password_confirmation,
    )


@router.post("/parent-portal/activate/complete")
def activate_complete(
    request: Request,
    password: str = Form(...),
    password_confirmation: str = Form(...),
    session: Session = Depends(get_session),
):
    return _complete_action_password(
        request,
        session,
        purpose="parent_activate",
        password=password,
        password_confirmation=password_confirmation,
    )


@router.get("/parent-portal/account/password", response_class=HTMLResponse)
def password_page(request: Request):
    if not get_current_parent_account_id(request):
        return RedirectResponse("/parent-portal/login", status_code=303)
    return _render(
        request,
        "parent_auth/change_password.html",
        {"current_parent_user": True, "form_error": ""},
    )


@router.post("/parent-portal/account/password")
def password_change(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    password_confirmation: str = Form(...),
    session: Session = Depends(get_session),
):
    account_id = get_current_parent_account_id(request)
    account = session.get(ParentAccount, account_id) if account_id else None
    if not account:
        return RedirectResponse("/parent-portal/login", status_code=303)
    try:
        raw_token = change_parent_password(
            session,
            account=account,
            current_password=current_password,
            new_password=new_password,
            password_confirmation=password_confirmation,
        )
    except (AuthenticationFailed, PasswordPolicyError, ValueError) as exc:
        return _render(
            request,
            "parent_auth/change_password.html",
            {"current_parent_user": account, "form_error": str(exc)},
            400,
        )
    response = RedirectResponse(
        "/parent-portal/?notice=password_changed", status_code=303
    )
    set_local_parent_session_cookie(response, raw_token)
    return _no_store(response)


def _admin_actor(session: Session, current_user) -> User:
    if not current_user.is_admin or current_user.user_id is None:
        raise HTTPException(status_code=403, detail="管理者権限が必要です")
    actor = session.get(User, current_user.user_id)
    if actor is None or not actor.is_active or actor.staff_role != "admin":
        raise HTTPException(status_code=403, detail="管理者権限が必要です")
    return actor


def _load_admin_account(session: Session, account_id: int) -> ParentAccount:
    account = session.get(ParentAccount, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="保護者アカウントが見つかりません")
    return account


@router.get("/parent-accounts/registration-qr", response_class=HTMLResponse)
def common_registration_qr_page(request: Request, session: Session = Depends(get_session),
                                current_user=Depends(get_current_staff_user)):
    _admin_actor(session, current_user)
    return _render_staff(request, "parent_auth/registration_qr.html", {
        "current_user": current_user, "accepting": public_registration_enabled(session),
        "registration_url": public_registration_url(),
    })


@router.post("/parent-accounts/registration-qr")
def common_registration_settings(enabled: str = Form(...), session: Session = Depends(get_session),
                                 current_user=Depends(get_current_staff_user)):
    actor = _admin_actor(session, current_user)
    if enabled not in {"yes", "no"}:
        raise HTTPException(400, "受付状態を選択してください")
    from models import AuthenticationEvent
    from time_utils import utc_now
    settings = session.get(ParentPublicRegistrationSettings, 1) or ParentPublicRegistrationSettings()
    settings.enabled = enabled == "yes"
    settings.updated_by_user_id = actor.id
    settings.updated_at = utc_now()
    session.add(settings)
    session.add(AuthenticationEvent(
        event_type="parent_public_registration_setting", principal_type="staff", staff_user_id=actor.id,
        result="success", reason_code="enabled" if settings.enabled else "disabled",
    ))
    session.commit()
    return RedirectResponse("/parent-accounts/registration-qr", status_code=303)


@router.get("/parent-accounts/registration-qr.svg")
def common_registration_qr_image(session: Session = Depends(get_session),
                                current_user=Depends(get_current_staff_user)):
    _admin_actor(session, current_user)
    import qrcode
    from qrcode.image.svg import SvgPathFillImage
    qr = qrcode.make(public_registration_url(), image_factory=SvgPathFillImage, border=4)
    response = Response(qr.to_string(), media_type="image/svg+xml")
    response.headers["Content-Disposition"] = 'inline; filename="parent-registration-qr.svg"'
    return _no_store(response)


@router.get("/parent-accounts/enrollment/new", response_class=HTMLResponse)
def enrollment_invite_page(request: Request, child_id: int | None = None, guardian_order: int | None = None,
                           mode: str = "existing", session: Session = Depends(get_session),
                           current_user=Depends(get_current_staff_user)):
    _admin_actor(session, current_user)
    child = session.get(Child, child_id) if child_id is not None else None
    if child_id is not None and (child is None or child.status != ChildStatus.enrolled):
        raise HTTPException(400, "在園児を選択してください")
    if mode != "new" and (child is None or guardian_order is None):
        from family_support import guardian_profiles_from_child
        profiles = child.family.guardian_profiles() if child and child.family else (guardian_profiles_from_child(child) if child else [])
        children = session.exec(select(Child).where(Child.status == ChildStatus.enrolled)
            .order_by(Child.classroom_id, Child.last_name_kana, Child.first_name_kana, Child.id)).all()
        return _render_staff(request, "parent_auth/enrollment_select.html", {
            "current_user": current_user, "children": children, "child": child, "profiles": profiles,
        })
    context = {}
    try:
        if mode == "existing" and child and guardian_order and guardian_order > 0:
            order = guardian_order
            context = named_qr.staff_context(session, child, order)
        else:
            child, order = enrollment_target(session, child_id, guardian_order, allow_new_guardian=guardian_order == 0)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _render_staff(request, "parent_auth/enrollment_invite.html", {
        "current_user": current_user, "child_id": child_id,
        "guardian_order": 0 if guardian_order == 0 else order, "mode": mode,
        "child_name": child.full_name if child else "", "email": "", "form_error": "",
        "notice": {
            "cancel": "初回登録用QRと6桁の確認コードを無効にしました。",
            "resend": "新しいコードの送信を受け付けました。用紙はそのまま使えます。",
            "issue": "用紙を発行しました。",
            "renew": "再発行しました。前の初回登録用QRと6桁の確認コードは使えません。",
        }.get(request.query_params.get("notice"), ""), **context,
    })


@router.post("/parent-accounts/enrollment/named-qr")
def named_qr_manage(request: Request, child_id: int = Form(...), guardian_order: int = Form(...),
                    action: str = Form(...), registration_id: str = Form(""), target: str = Form(""),
                    confirmed: str = Form(""), days: int = Form(4), session: Session = Depends(get_session),
                    current_user=Depends(get_current_staff_user)):
    actor = _admin_actor(session, current_user)
    try:
        result = named_qr.staff_action(session, actor, child_id, guardian_order, target=target,
                                       registration_id=registration_id, action=action, days=days,
                                       confirmed=confirmed == "yes")
    except (ValueError, HTTPException, IntegrityError) as exc:
        session.rollback()
        detail = exc.detail if isinstance(exc, HTTPException) else (
            named_qr.STALE if isinstance(exc, IntegrityError) else str(exc))
        if action == "reveal":
            return _no_store(JSONResponse({"detail": detail}, status_code=400))
        child = session.get(Child, child_id)
        if child is None:
            raise HTTPException(400, detail) from exc
        try:
            context = named_qr.staff_context(session, child, guardian_order)
        except ValueError:
            raise HTTPException(400, detail) from exc
        return _render_staff(request, "parent_auth/enrollment_invite.html", {
            "current_user": current_user, "child_id": child_id, "guardian_order": guardian_order,
            "mode": "existing", "child_name": child.full_name, "form_error": detail, **context,
        }, 400)
    if result:
        return _no_store(JSONResponse(result))
    return _no_store(RedirectResponse(
        f"/parent-accounts/enrollment/new?child_id={child_id}&guardian_order={guardian_order}&notice={action}",
        status_code=303))


@router.post("/parent-accounts/enrollment/invite")
def enrollment_invite(request: Request, child_name: str = Form(""), email: str = Form(...),
                      mode: str = Form("existing"),
                      child_id: int | None = Form(None), guardian_order: int | None = Form(None),
                      session: Session = Depends(get_session), current_user=Depends(get_current_staff_user)):
    actor = _admin_actor(session, current_user)
    try:
        if mode not in {"existing", "new"} or (mode == "existing" and child_id is None):
            raise ValueError("在園児を選択してください。新規入園の場合は専用の入口を利用してください")
        if child_id is not None:
            child = session.get(Child, child_id)
            if child is None or child.status != ChildStatus.enrolled:
                raise ValueError("在園児を選択してください")
            child_name = child.full_name
        email = validate_parent_contact_email(session, email)
        account = ParentAccount(display_name="初回入力待ちの保護者", email=email)
        session.add(account)
        session.flush()
        enrollment = prepare_enrollment(session, account, child_name, child_id, guardian_order)
        account.display_name = f"{enrollment.child_name}さんの保護者（初回入力待ち）"
        session.add(account)
        issue_parent_invitation(session, account=account, actor_user=actor,
                                reason="在園児の保護者登録" if child_id is not None else "入園時の初回情報登録",
                                enrollment=enrollment)
    except (ValueError, HTTPException) as exc:
        session.rollback()
        return _render_staff(request, "parent_auth/enrollment_invite.html", {
            "current_user": current_user, "child_id": child_id, "guardian_order": guardian_order,
            "child_name": child_name, "email": email, "mode": mode,
            "form_error": str(exc.detail) if isinstance(exc, HTTPException) else str(exc),
        }, 400)
    return RedirectResponse(f"/parent-accounts/{account.id}/authentication", status_code=303)


def _issue_admin_action_code(
    request: Request,
    session: Session,
    current_user,
    *,
    account_id: int,
    reason: str,
    action: str,
):
    actor = _admin_actor(session, current_user)
    account = _load_admin_account(session, account_id)
    try:
        code = issue_parent_password_code(
            session,
            account=account,
            actor_user=actor,
            reason=reason,
            action=action,
            send_email=True,
        )
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _render_staff(
        request,
        "parent_auth/action_code_display.html",
        {
            "current_user": current_user, "account": account, "action_code": code,
        },
    )


@router.get("/parent-accounts/{account_id}/authentication", response_class=HTMLResponse)
def admin_parent_auth_page(
    request: Request,
    account_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    return _admin_auth_response(request, account_id, session, current_user)


def _admin_auth_response(request, account_id, session, current_user, *, review_error="", review_values=None,
                         lifecycle_values=None, status_code=200, test_error=""):

    actor = _admin_actor(session, current_user)
    account = _load_admin_account(session, account_id)
    credential = session.exec(
        select(PasswordCredential).where(
            PasswordCredential.parent_account_id == account_id
        )
    ).first()
    registrations = session.exec(
        select(ParentRegistrationRequest)
        .where(ParentRegistrationRequest.parent_account_id == account_id)
        .order_by(ParentRegistrationRequest.created_at.desc())
    ).all()
    named_qr_registrations = {str(key) for key in session.exec(
        select(ParentNamedQR.registration_id)
        .join(ParentRegistrationRequest, ParentNamedQR.registration_id == ParentRegistrationRequest.id)
        .where(ParentRegistrationRequest.parent_account_id == account_id)
    )}
    latest = latest_enrollment(session, account_id)
    lifecycle = parent_lifecycle_state(session, account)
    enrollments = {str(item.id): session.get(ParentEnrollment, item.id) for item in registrations}
    active_session_count = len(
        session.exec(
            select(AuthSession).where(
                AuthSession.parent_account_id == account_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.credential_version == (credential.credential_version if credential else 0),
                AuthSession.idle_expires_at > utc_now(),
                AuthSession.absolute_expires_at > utc_now(),
            )
        ).all()
    ) if lifecycle["code"] == "active" else 0
    mail_deliveries = session.exec(
        select(ParentMailDelivery.message_type, ParentMailDelivery.recipient,
               ParentMailDelivery.status, ParentMailDelivery.created_at,
               ParentMailDelivery.sent_at, ParentMailDelivery.next_retry_at)
        .where(ParentMailDelivery.parent_account_id == account_id)
        .order_by(ParentMailDelivery.created_at.desc()).limit(20)
    ).all()
    return _render_staff(
        request,
        "parent_auth/admin.html",
        {
            "current_user": current_user,
            "actor": actor,
            "account": account,
            "credential": credential,
            "lifecycle": lifecycle,
            "lifecycle_values": lifecycle_values or {},
            "lifecycle_actions": ACTIONS,
            "lifecycle_history": session.exec(select(ParentCredentialProvisioningAudit, User.display_name).join(
                User, User.id == ParentCredentialProvisioningAudit.actor_user_id, isouter=True,
            ).where(
                ParentCredentialProvisioningAudit.parent_account_id == account_id,
                ParentCredentialProvisioningAudit.operation.in_([*ACTIONS, "disable"]),
            ).order_by(ParentCredentialProvisioningAudit.created_at.desc(), ParentCredentialProvisioningAudit.id.desc())).all(),
            "registrations": registrations,
            "named_qr_registrations": named_qr_registrations,
            "guardian_prefill_values": guardian_prefill_values,
            "enrollments": enrollments,
            "test_panel": rehearsal.panel(session, account, lifecycle),
            "trial": trial.panel(session, account_id),
            "test_registration_ids": {key for key, item in enrollments.items() if rehearsal.is_test(item)},
            "test_error": test_error,
            "public_registrations": {str(item.id) for item in registrations if session.get(ParentPublicRegistration, item.id)},
            "public_registration_targets": public_registration_targets(session) if any(
                item.status == "pending_review" and session.get(ParentPublicRegistration, item.id) for item in registrations
            ) else [],
            "enrollment_pending": bool(latest and not latest.applied_at),
            "latest_enrollment": latest,
            "enrollment_field_labels": FIELD_LABELS,
            "guardian_enrollment_field_labels": GUARDIAN_ONLY_FIELDS,
            "is_guardian_only_submission": is_guardian_only_submission,
            "active_session_count": active_session_count,
            "mail_deliveries": mail_deliveries,
            "invitation_issues": parent_invitation_requirements(session, account, allow_initial_restart=True),
            "invitation_children": [link.child for link in account.child_links if link.child],
            "registration_status_labels": REGISTRATION_STATUS_LABELS,
            "action_code": "",
            "form_error": review_error,
            "review_values": review_values or {},
            "proposed_email": request.query_params.get("proposed_email")
            or account.contact_email,
            "notice": request.query_params.get("notice", ""),
        },
        status_code=status_code,
    )


@router.post("/parent-accounts/{account_id}/authentication/test-registration")
def manage_test_registration(request: Request, account_id: int, action: str = Form(""),
                             revision: str = Form(""), confirmed: str = Form(""),
                             session: Session = Depends(get_session), current_user=Depends(get_current_staff_user)):
    actor = _admin_actor(session, current_user)
    account = _load_admin_account(session, account_id)
    try:
        url = rehearsal.change(session, account, actor, action=action, revision=revision, confirmed=confirmed == "yes")
    except (ValueError, IntegrityError) as exc:
        session.rollback()
        stale = isinstance(exc, (StaleParentLifecycle, IntegrityError))
        return _admin_auth_response(request, account_id, session, current_user,
                                    test_error=rehearsal.STALE if stale else str(exc),
                                    status_code=409 if stale else 400)
    except SQLAlchemyError:
        session.rollback()
        return _admin_auth_response(request, account_id, session, current_user, status_code=503,
                                    test_error="保存できませんでした。登録状況を確認して再試行してください。")
    if action != "reset":
        notice = "test_designated" if action == "designate" else "test_untagged"
        url = f"/parent-accounts/{account_id}/authentication?notice={notice}#test-registration"
    return _no_store(RedirectResponse(url, status_code=303))


@router.post("/parent-accounts/{account_id}/authentication/login-id")
def admin_change_parent_login_id(
    account_id: int,
    new_email: str = Form(...),
    reason: str = Form(...),
    confirmed: str = Form(...),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    actor = _admin_actor(session, current_user)
    account = _load_admin_account(session, account_id)
    if confirmed != "yes":
        raise HTTPException(status_code=400, detail="変更内容の確認が必要です")
    try:
        change_parent_login_id_by_admin(
            session,
            account=account,
            actor_user=actor,
            new_email=new_email,
            reason=reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(
        f"/parent-accounts/{account_id}/authentication?notice=login_id_changed",
        status_code=303,
    )


@router.post("/parent-accounts/{account_id}/authentication/invite")
def admin_invite(
    account_id: int,
    reason: str = Form(...),
    enrollment_child_name: str | None = Form(None),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    actor = _admin_actor(session, current_user)
    account = _load_admin_account(session, account_id)
    try:
        enrollment = latest_enrollment(session, account_id)
        updated_enrollment = None
        if enrollment_child_name is not None and enrollment and not enrollment.applied_at and enrollment.child_id is None:
            updated_enrollment = prepare_enrollment(session, account, enrollment_child_name, allow_stopped=True)
            account.display_name = f"{updated_enrollment.child_name}さんの保護者（初回入力待ち）"
            session.add(account)
        issue_parent_invitation(
            session, account=account, actor_user=actor, reason=reason, enrollment=updated_enrollment
        )
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(
        f"/parent-accounts/{account_id}/authentication", status_code=303
    )


@router.post(
    "/parent-accounts/{account_id}/authentication/registrations/{registration_id}/review"
)
def admin_review(
    request: Request,
    account_id: int,
    registration_id: UUID,
    decision: str = Form(...),
    reason: str = Form(""),
    enrollment_confirmed: str = Form(""),
    public_child_target: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):

    actor = _admin_actor(session, current_user)
    target = session.exec(
        select(ParentRegistrationRequest, ParentNamedQR.registration_id)
        .outerjoin(ParentNamedQR, ParentNamedQR.registration_id == ParentRegistrationRequest.id)
        .where(ParentRegistrationRequest.id == registration_id,
               ParentRegistrationRequest.parent_account_id == account_id)
    ).first()
    if target is None:
        raise HTTPException(status_code=404, detail="登録申請が見つかりません")
    registration, named_qr_id = target
    try:
        if decision not in {"approve", "reject"}:
            raise ValueError("承認または却下を選んでください")
        review_parent_registration(
            session,
            registration=registration,
            actor_user=actor,
            approve=decision == "approve",
            reason=reason,
            enrollment_confirmed=enrollment_confirmed == "yes",
            public_child_target=public_child_target,
        )
    except ValueError as exc:
        session.rollback()
        if "text/html" in request.headers.get("accept", ""):
            return _admin_auth_response(request, account_id, session, current_user,
                review_error=str(exc), status_code=400, review_values={
                    "registration_id": str(registration_id), "reason": reason, "decision": decision,
                    "public_child_target": public_child_target, "enrollment_confirmed": enrollment_confirmed,
                })
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    fragment = f"#registration-{registration_id}" if named_qr_id else ""
    return RedirectResponse(f"/parent-accounts/{account_id}/authentication{fragment}", status_code=303)


@router.post("/parent-accounts/{account_id}/authentication/reset")
def admin_reset_code(
    request: Request,
    account_id: int,
    reason: str = Form(...),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    return _issue_admin_action_code(
        request,
        session,
        current_user,
        account_id=account_id,
        reason=reason,
        action="parent_reset",
    )


@router.post("/parent-accounts/{account_id}/authentication/activate")
def admin_activation_code(
    request: Request,
    account_id: int,
    reason: str = Form(...),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    return _issue_admin_action_code(
        request,
        session,
        current_user,
        account_id=account_id,
        reason=reason,
        action="parent_activate",
    )


@router.post("/parent-accounts/{account_id}/authentication/disable")
def admin_disable(
    request: Request,
    account_id: int,
    reason: str = Form(...),
    revision: str = Form(""),
    confirmed: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    # Old forms must go through the same confirmation and revision checks.
    return admin_parent_lifecycle(request, account_id, "stop", reason, revision, confirmed, session, current_user)


@router.post("/parent-accounts/{account_id}/authentication/lifecycle", response_class=HTMLResponse)
def admin_parent_lifecycle(request: Request, account_id: int, action: str = Form(...),
                           reason: str = Form(""), revision: str = Form(""), confirmed: str = Form(""),
                           session: Session = Depends(get_session), current_user=Depends(get_current_staff_user)):
    actor = _admin_actor(session, current_user)
    account = _load_admin_account(session, account_id)
    values = {"action": action, "reason": reason}
    if confirmed == "back":
        return _admin_auth_response(request, account_id, session, current_user, lifecycle_values=values)
    try:
        lifecycle = validate_parent_lifecycle(session, account, action=action, reason=reason, revision=revision)
        if confirmed != "yes":
            return _render_staff(request, "parent_auth/lifecycle_confirm.html", {
                "current_user": current_user, "account": account, "lifecycle": lifecycle,
                "action": action, "action_label": ACTIONS[action], "reason": reason,
            })
        change_parent_lifecycle(session, account, actor, action=action, reason=reason, revision=revision)
    except ValueError as exc:
        session.rollback()
        return _admin_auth_response(request, account_id, session, current_user, review_error=str(exc),
                                    lifecycle_values=values, status_code=409 if isinstance(exc, StaleParentLifecycle) else 400)
    except SQLAlchemyError:
        session.rollback()
        return _admin_auth_response(request, account_id, session, current_user,
                                    review_error="保存できませんでした。状態は変更されていません。入力内容を確認して再試行してください。",
                                    lifecycle_values=values, status_code=503)
    return RedirectResponse(
        f"/parent-accounts/{account_id}/authentication?notice=lifecycle_changed", status_code=303
    )


# One separately configured account/guardian pair. These handlers never invoke
# normal registration, approval, password writes or login/session rotation.
_TRIAL_INPUT = "hoikuict_trial_input"
_TRIAL_SETTING = "hoikuict_trial_setting"


def _trial_staff(request, session, account_id, current_user, error=""):
    try:
        panel = trial.panel(session, account_id, full=True)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from None
    if not panel:
        raise HTTPException(404, "テスト用の対象を確認してください。")
    return _render_staff(
        request,
        "parent_auth/trial_staff.html",
        {
            "current_user": current_user,
            "trial": panel,
            "form_error": error,
            "guardian_enrollment_field_labels": GUARDIAN_ONLY_FIELDS,
            "notice": {
                "approve": "承認し、テスト用の設定メールを送りました。",
                "reject": "テスト申請を却下しました。",
                "cancel": "テストを取り消しました。",
                "resend": "テスト用の6桁を再送しました。",
                "issue": "テスト用紙を発行しました。",
            }.get(request.query_params.get("done"), "")
            if not error
            else "",
        },
        400 if error else 200,
    )


@router.get(trial.STAFF, response_class=HTMLResponse)
def admin_trial_page(
    request: Request,
    account_id: int,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    _admin_actor(session, current_user)
    return _trial_staff(request, session, account_id, current_user)


@router.post(trial.STAFF)
def admin_trial_action(
    request: Request,
    account_id: int,
    action: str = Form(""),
    version: str = Form(""),
    target: str = Form(""),
    confirmed: str = Form(""),
    days: str = Form(""),
    reason: str = Form(""),
    session: Session = Depends(get_session),
    current_user=Depends(get_current_staff_user),
):
    actor = _admin_actor(session, current_user)
    try:
        code = trial.staff_action(
            session,
            account_id,
            actor,
            action,
            version,
            target,
            confirmed,
            int(days) if days in ("3", "4") else 0,
            reason,
        )
    except ValueError as exc:
        if action == "reveal":
            return _no_store(JSONResponse({"error": str(exc)}, 400))
        return _trial_staff(request, session, account_id, current_user, str(exc))
    if action == "reveal":
        return _no_store(JSONResponse({"code": code}))
    return _no_store(
        RedirectResponse(
            trial.STAFF.format(account_id=account_id) + "?done=" + action, 303
        )
    )


def _trial_result(request, title, text, *, finished=False, error=False):
    return _render(
        request,
        "parent_auth/trial_result.html",
        {"heading": title, "message": text, "finished": finished},
        400 if error else 200,
    )


def _trial_invalid(request):
    return _trial_result(
        request, "テスト手続きを確認してください", trial.UNAVAILABLE, error=True
    )


def _trial_redirect(path, name, raw, duration):
    response = _no_store(RedirectResponse(trial.PUBLIC + path, 303))
    response.set_cookie(
        name,
        raw,
        max_age=duration,
        httponly=True,
        secure=secure_cookie_enabled(),
        samesite="lax",
        path=trial.PUBLIC,
    )
    return response


def _trial_session(session, request, *, setting=False, expected_id=None):
    raw = request.cookies.get(_TRIAL_SETTING if setting else _TRIAL_INPUT, "")
    if not raw:
        raise ValueError(trial.UNAVAILABLE)
    t = trial.target(session)
    if t is None:
        raise ValueError(trial.UNAVAILABLE)
    data = trial.store.session_data(t.stamp, raw, "password" if setting else "input")
    if expected_id is not None and data["version"] != expected_id:
        raise ValueError(trial.UNAVAILABLE)
    return t, data["version"], raw


@router.get(trial.PUBLIC + "/code")
def trial_code_start(request: Request):
    return _render(request, "parent_auth/trial_code.html", {})


@router.post(trial.PUBLIC + "/code")
def trial_code_check(
    request: Request,
    action: str = Form(""),
    code: str = Form(""),
    token: str = Form(""),
    session: Session = Depends(get_session),
):
    t = trial.target(session)
    if not t or not token.isascii() or len(token) != 43:
        return _trial_invalid(request)
    try:
        if action == "resend":
            trial.store.resend(t.stamp, token, t.send)
            return _render(
                request,
                "parent_auth/trial_code.html",
                {"token": token, "notice": "新しい6桁をテスト用の宛先へ送りました。"},
            )
        if action != "verify":
            return _trial_invalid(request)
        raw = trial.store.verify(t.stamp, token, code)
    except ValueError as exc:
        return _render(
            request,
            "parent_auth/trial_code.html",
            {"token": token, "form_error": str(exc)},
            400,
        )
    return _trial_redirect("/profile", _TRIAL_INPUT, raw, 7200)


def _trial_form(request, t, key, values, error=""):
    return _render(
        request,
        "parent_auth/enrollment.html",
        {
            "enrollment": SimpleNamespace(
                child_id=t.child_id,
                child_name=t.child_name,
                registration_request_id=key,
            ),
            "values": values,
            "guardian_fields": GUARDIAN_FIELDS,
            "form_error": error,
            "original_guardian": t.originals,
            "trial_mode": True,
            "test_mode": True,
            "guardian_only": True,
            "named_qr": True,
            "prefilled_guardian": True,
        },
        400 if error else 200,
    )


@router.get(trial.PUBLIC + "/profile")
def trial_form(request: Request, session: Session = Depends(get_session)):
    try:
        t, key, _ = _trial_session(session, request)
    except ValueError:
        return _trial_invalid(request)
    return _trial_form(request, t, key, t.originals)


@router.post(trial.PUBLIC + "/profile")
def trial_submit(
    request: Request,
    named_registration: str = Form(""),
    session: Session = Depends(get_session),
    g1_last_name: str = Form(""),
    g1_first_name: str = Form(""),
    g1_last_name_kana: str = Form(""),
    g1_first_name_kana: str = Form(""),
    g1_relationship: str = Form(""),
    g1_phone: str = Form(""),
    g1_workplace: str = Form(""),
    g1_workplace_address: str = Form(""),
    g1_workplace_phone: str = Form(""),
):
    try:
        t, key, raw = _trial_session(session, request, expected_id=named_registration)
    except ValueError:
        return _trial_invalid(request)
    params = locals()
    data = {k: params[k] for k in GUARDIAN_ONLY_FIELDS}
    try:
        values = validate_enrollment_data(data, existing_child=True, guardian_only=True)
        original = t.originals
        auto = all(
            values["g1_" + name] == original["g1_" + name]
            for name in QR_IDENTITY_FIELDS
        )
        trial.store.submit(t.stamp, raw, values, auto, t.send)
    except ValueError as exc:
        return _trial_form(request, t, key, data, str(exc))
    response = _trial_result(
        request,
        "テスト用の初回入力を受け付けました",
        "テスト用の設定メールを送りました。24時間以内にパスワード設定をお試しください。"
        if auto
        else "氏名・カナ・続柄の変更を管理者が承認すると、テスト用の設定メールが届きます。",
    )
    response.delete_cookie(_TRIAL_INPUT, path=trial.PUBLIC)
    return response


@router.post(trial.PUBLIC + "/quit")
def trial_quit(
    request: Request,
    named_registration: str = Form(""),
    session: Session = Depends(get_session),
):
    try:
        t, _, raw = _trial_session(session, request, expected_id=named_registration)
        trial.store.quit_input(t.stamp, raw)
    except ValueError:
        return _trial_invalid(request)
    response = _trial_result(
        request,
        "入力を終了しました",
        "再開する場合は同じテスト用紙を読み取り、コードを再送してください。",
    )
    response.delete_cookie(_TRIAL_INPUT, path=trial.PUBLIC)
    return response


@router.post(trial.PUBLIC + "/exchange")
def trial_exchange(
    request: Request, token: str = Form(""), session: Session = Depends(get_session)
):
    try:
        t = trial.target(session)
        if not t:
            return _trial_invalid(request)
        raw = trial.store.exchange(t.stamp, trial.setting_token(token))
    except ValueError:
        return _render(
            request,
            "parent_auth/trial_exchange.html",
            {"form_error": trial.INVALID_LINK},
            400,
        )
    return _trial_redirect("/complete", _TRIAL_SETTING, raw, 900)


@router.get(trial.PUBLIC + "/complete")
def trial_completion(request: Request, session: Session = Depends(get_session)):
    try:
        _, key, _ = _trial_session(session, request, setting=True)
    except ValueError:
        return _render(request, "parent_auth/trial_exchange.html", {})
    return _render(request, "parent_auth/trial_complete.html", {"trial_id": key})


@router.post(trial.PUBLIC + "/complete")
def trial_finish(
    request: Request,
    password: str = Form(""),
    password_confirmation: str = Form(""),
    trial_id: str = Form(""),
    session: Session = Depends(get_session),
):
    try:
        t, key, raw = _trial_session(
            session, request, setting=True, expected_id=trial_id
        )
    except ValueError:
        return _trial_invalid(request)
    try:
        if password != password_confirmation:
            raise PasswordPolicyError("確認用パスワードが一致しません。")
        validate_new_password(
            password, email=t.email, login_id=t.email, display_name=t.name
        )
    except PasswordPolicyError as exc:
        return _render(
            request,
            "parent_auth/trial_complete.html",
            {"trial_id": key, "form_error": str(exc)},
            400,
        )
    try:
        trial.store.finish(t.stamp, raw)
    except ValueError:
        return _trial_invalid(request)
    response = _trial_result(
        request,
        "パスワード設定のテストが完了しました",
        "テスト用の入力内容を確認しました。",
        finished=True,
    )
    response.delete_cookie(_TRIAL_SETTING, path=trial.PUBLIC)
    return response
