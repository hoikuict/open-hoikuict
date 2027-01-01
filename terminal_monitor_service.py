from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select, update

from models import GuardianTerminalStatus
from time_utils import ensure_utc, utc_now


def record_terminal_contact(session: Session, device_id: str) -> GuardianTerminalStatus:
    # A heartbeat restores visibility without changing the saved name or hours.
    # Write both values together even if a concurrent admin just hid the row.
    now = utc_now()
    contact = (
        update(GuardianTerminalStatus)
        .where(GuardianTerminalStatus.device_id == device_id)
        .values(last_seen_at=now, hidden_at=None)
    )
    if session.exec(contact).rowcount == 0:
        session.add(GuardianTerminalStatus(
            device_id=device_id, label="保護者端末 " + device_id[:6], last_seen_at=now,
        ))
        try:
            session.flush()
        except IntegrityError:
            # Another tab may have registered the same cookie for the first time.
            session.rollback()
            if session.exec(contact).rowcount != 1:
                raise
    session.commit()
    return session.get_one(GuardianTerminalStatus, device_id)


def terminal_statuses(session: Session):
    now = utc_now()
    hour = (now + timedelta(hours=9)).hour
    visible = (
        select(GuardianTerminalStatus)
        .where(col(GuardianTerminalStatus.hidden_at).is_(None))
        .order_by(GuardianTerminalStatus.created_at)
    )
    statuses = []
    for terminal in session.exec(visible):
        recent = now - ensure_utc(terminal.last_seen_at) <= timedelta(minutes=2)
        statuses.append({
            "terminal": terminal,
            "recent": recent,
            "stale": terminal.monitoring_enabled
            and terminal.start_hour <= hour < terminal.end_hour
            and not recent,
        })
    return statuses
