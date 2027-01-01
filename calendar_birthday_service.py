"""Read-only calendar birthdays from the current enrolled roster (SD-102)."""
from __future__ import annotations

import calendar
import logging
from datetime import date
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from models import CalendarBirthdayPreference, Child, ChildStatus, Classroom

logger = logging.getLogger(__name__)


def birthday_in_year(birth_date: date | None, year: int) -> date | None:
    if birth_date is None or year <= birth_date.year:
        return None
    day = birth_date.day
    if birth_date.month == 2 and day == 29 and not calendar.isleap(year):
        day = 28
    return date(year, birth_date.month, day)


def enrolled_children_statement():
    # Do not infer status from enrollment/withdrawal dates in the displayed year.
    return select(
        Child.id, Child.last_name, Child.first_name, Child.birth_date, Classroom.name
    ).outerjoin(Classroom, Child.classroom_id == Classroom.id).where(
        Child.status == ChildStatus.enrolled, Child.birth_date.is_not(None)
    ).order_by(Child.last_name_kana, Child.first_name_kana, Child.id)


def birthday_item(row, year: int) -> dict | None:
    child_id, last_name, first_name, birth_date, classroom_name = row
    birthday = birthday_in_year(birth_date, year)
    if birthday is None:
        return None
    name = f"{last_name} {first_name}"
    age = year - birth_date.year
    return {
        "is_birthday": True,
        "child_id": child_id,
        "name": name,
        "birth_date": birth_date,
        "birthday": birthday,
        "age": age,
        "classroom": classroom_name or "未所属",
        "leap_adjusted": (birth_date.month, birth_date.day) != (birthday.month, birthday.day),
        "title": f"🎂 {name}（{age}歳）",
        "time_label": "終日",
        "is_all_day": True,
        "color": "#fce7f3",
        "calendar_name": "在園児の誕生日",
    }


def calendar_birthdays(session: Session, user_id: UUID, start: date, end: date) -> dict:
    info = {"visible": True, "error": False, "items": []}
    try:
        # A failed roster query must not poison the surrounding calendar transaction.
        with session.begin_nested():
            preference = session.get(CalendarBirthdayPreference, user_id)
            info["visible"] = preference.is_visible if preference else True
            if info["visible"]:
                rows = session.exec(enrolled_children_statement()).all()
                for year in range(start.year, end.year + 1):
                    for row in rows:
                        item = birthday_item(row, year)
                        if item and start <= item["birthday"] < end:
                            info["items"].append(item)
    except SQLAlchemyError:
        # Never log names, dates of birth, query parameters or database contents.
        logger.warning("Calendar birthday data could not be loaded")
        info.update(error=True, items=[])
    return info
