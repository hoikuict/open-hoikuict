"""Serve the garden's generated text manual to signed-in staff."""
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from auth import get_current_staff_user


router = APIRouter(prefix="/manual", dependencies=[Depends(get_current_staff_user)])
manual_files = StaticFiles(
    directory=Path(__file__).resolve().parents[1] / "docs" / "manual-local",
    html=True,
    check_dir=False,
)


@router.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def read_manual(request: Request, path: str) -> Response:
    if not path:
        response = RedirectResponse("/manual/manual-index/")
    else:
        response = await manual_files.get_response(path, request.scope)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'self'"
    )
    return response
