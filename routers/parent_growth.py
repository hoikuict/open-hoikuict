"""Read-only projection of the facility's saved measurements for linked parents."""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_
from sqlalchemy.exc import OperationalError
from sqlmodel import select

from child_health_service import GRAPH_CHECK_TYPES
from growth_reference import build_growth_reference
from models import HealthCheckRecord, ParentChildLink
from parent_health_record_service import HEALTH_HEADERS
from routers.parent_health_records import Portal, _portal
from template_utils import create_templates
from time_utils import local_today

router = APIRouter(tags=["parent_growth"], default_response_class=HTMLResponse)
templates = create_templates()
MENU = "/parent-portal/growth"
BASE = "/parent-portal/children/{child_id}/growth"

# SD-054: only the importer's marker identifies an estimated date. A measurement
# on the 15th alone is not sufficient. Never select the actual findings text.
_ESTIMATED = "Excelから移行。測定日は生年月日と月齢から毎月15日として推定（実測日不明）。原本の月齢："


def _growth(p: Portal) -> dict:
    today = local_today()
    record = HealthCheckRecord
    rows = p.session.exec(
        select(
            record.checked_at, record.check_type, record.height_cm, record.weight_kg,
            record.overall_result.contains(_ESTIMATED).label("estimated"),
        )
        .join(ParentChildLink, ParentChildLink.child_id == record.child_id)
        .where(
            ParentChildLink.id == p.link.id,
            ParentChildLink.parent_account_id == p.parent.id,
            record.child_id == p.child.id,
            record.check_type.in_(GRAPH_CHECK_TYPES),
            record.checked_at <= today,
            or_(record.height_cm.is_not(None), record.weight_kg.is_not(None)),
        )
        .order_by(record.checked_at, record.check_type, record.id)
    ).all()
    dates = [row.checked_at for row in rows]
    occurrences = Counter(dates)
    reference = build_growth_reference(dates, birth_date=p.child.birth_date, sex=p.child.sex)
    records = [
        {
            "date": row.checked_at.isoformat(),
            "height": row.height_cm,
            "weight": row.weight_kg,
            "estimated": row.checked_at.day == 15 and bool(row.estimated),
            "type": row.check_type.label if occurrences[row.checked_at] > 1 else "",
            "bounds": {"height": bounds["height_cm"], "weight": bounds["weight_kg"]},
        }
        for row, bounds in zip(rows, reference["measurements"])
    ]
    # Keep the staff chart's separate segments (including the 24-month change
    # in posture), without sending the staff payload or date of birth.
    curves = {
        name: [
            [[point["x"], point["lower"], point["upper"]] for point in segment]
            for segment in reference["curves"][key]
        ]
        for name, key in (("height", "height_cm"), ("weight", "weight_kg"))
    }
    return {
        "today": today.isoformat(),
        "records": records,
        "reference": {"status": reference["status"], "sex_label": reference["sex_label"], "curves": curves},
    }


def _render(p: Portal):
    children = [{"id": child.id, "full_name": child.full_name} for child in p.children]
    context = {
        "parent_portal_mode": True,
        "private_parent_health": True,
        "current_parent_user": {"display_name": p.parent.display_name, "child_links": children},
        "children": children,
        "child": {"id": p.child.id, "full_name": p.child.full_name} if p.child else None,
        "menu_url": MENU,
        "step": "growth" if p.child else "choose",
        "growth": None,
    }
    status = 200
    if p.child:
        try:
            context["growth"] = _growth(p)
        except OperationalError:
            p.session.rollback()
            context["step"] = "error"
            status = 503
    return templates.TemplateResponse(
        p.request, "parent_portal/growth.html", context, status_code=status, headers=HEALTH_HEADERS,
    )


# The same dependency as the private parent health pages checks authentication,
# account status, registration resets and the explicit link on every request.
@router.get(MENU)
def growth_menu(p: Portal = Depends(_portal)):
    if len(p.children) == 1:
        return RedirectResponse(BASE.format(child_id=p.children[0].id), status_code=303, headers=HEALTH_HEADERS)
    return _render(p)


@router.get(BASE)
def growth(child_id: int, p: Portal = Depends(_portal)):
    return _render(p)
