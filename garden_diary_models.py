"""Persistent nursery-wide diaries, immutable approvals, and append-only audit events."""
from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, UniqueConstraint
from sqlmodel import Column, Field, SQLModel
from time_utils import utc_now


class GardenDiary(SQLModel, table=True):
    __tablename__ = 'garden_diaries'
    # One installation represents one nursery, like the existing attendance ledger.
    target_date: date = Field(primary_key=True)
    status: str = Field(default='draft', index=True, max_length=16)
    revision: int = Field(default=1)
    version: int = Field(default=1)
    content: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    confirmed_revision: int | None = None
    submitted_by: str | None = None
    created_by: str
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class GardenDiaryApproval(SQLModel, table=True):
    __tablename__ = 'garden_diary_approvals'
    __table_args__ = (UniqueConstraint('target_date', 'revision', name='uq_garden_diary_approval'),)
    id: int | None = Field(default=None, primary_key=True)
    target_date: date = Field(index=True)
    revision: int
    snapshot: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    actor_id: str
    actor_name: str
    created_at: datetime = Field(default_factory=utc_now)


class GardenDiaryAudit(SQLModel, table=True):
    __tablename__ = 'garden_diary_audits'
    id: int | None = Field(default=None, primary_key=True)
    target_date: date = Field(index=True)
    revision: int
    version: int
    action: str = Field(max_length=40)
    actor_id: str
    actor_name: str
    reason: str = Field(default='')
    snapshot: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utc_now)


class GardenDiarySettings(SQLModel, table=True):
    __tablename__ = 'garden_diary_settings'
    id: int = Field(default=1, primary_key=True)
    facility_name: str = Field(default='', max_length=100)
    latitude: float | None = None
    longitude: float | None = None
    weather_hour: int = Field(default=9)
    version: int = Field(default=1)
    updated_by: str = Field(default='')
    updated_at: datetime = Field(default_factory=utc_now)
