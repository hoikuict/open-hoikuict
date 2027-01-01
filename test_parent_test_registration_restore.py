"""Existing guardians stay undesignated when upgrading a synthetic SQLite database."""
from contextlib import closing
import shutil
import sqlite3

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, create_engine

import database
from models import ParentAccount, ParentTestRegistration
from restore_data import schema, schema_compatible
from restore_family_archive import upgrade_copy
from test_backup_support import full_databases


def test_old_backup_adds_only_empty_designations_on_copy(tmp_path):
    current, old, staged = [tmp_path / name for name in ("new.db", "old.db", "staged.db")]
    full_databases(current, tmp_path / "facility.sqlite")
    shutil.copyfile(current, old)
    with closing(sqlite3.connect(old)) as db:
        db.execute("DROP TABLE parent_test_registrations")
        children = db.execute("SELECT * FROM children").fetchall()
        assert children
    original = old.read_bytes()
    assert schema_compatible(old, current)
    assert not schema_compatible(current, old)
    shutil.copyfile(old, staged)
    for _ in range(2):
        upgrade_copy(staged, schema(current))
    assert schema(staged) == schema(current)
    with closing(sqlite3.connect(staged)) as db:
        assert db.execute("SELECT * FROM children").fetchall() == children
        assert not db.execute("SELECT * FROM parent_test_registrations").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("ALTER TABLE parent_test_registrations DROP COLUMN identity_stamp")
    assert not schema_compatible(staged, current)
    assert old.read_bytes() == original


def test_startup_keeps_accounts_and_one_designation_per_guardian(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    full_databases(path, tmp_path / "facility.sqlite")
    engine = create_engine(f"sqlite:///{path}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        with engine.begin() as db:
            db.exec_driver_sql("DROP TABLE parent_test_registrations")
        with Session(engine) as session:
            for i in (1, 2):
                session.add(ParentAccount(id=i, family_id=1, display_name=f"架空保護者{i}",
                                          email=f"guardian{i}@example.invalid"))
            session.commit()
        database.create_db_and_tables()
        with Session(engine) as session:
            assert session.get(ParentAccount, 1).email == "guardian1@example.invalid"
            assert session.get(ParentTestRegistration, 1) is None
            slot = dict(family_id=1, child_id=1, guardian_order=1, identity_stamp="a" * 64)
            session.add(ParentTestRegistration(parent_account_id=1, **slot))
            session.commit()
            session.add(ParentTestRegistration(parent_account_id=2, **slot))
            with pytest.raises(IntegrityError, match="UNIQUE"):
                session.commit()
            session.rollback()
        database.create_db_and_tables()
        with Session(engine) as session:
            designation = session.get(ParentTestRegistration, 1)
            assert designation.reset_count == 0 and designation.reset_at is None
            assert designation.current_registration_id is None
            assert session.get(ParentTestRegistration, 2) is None
    finally:
        engine.dispose()
