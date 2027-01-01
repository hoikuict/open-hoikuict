"""Parent health records, their ownership and event history on synthetic SQLite files."""
from contextlib import closing
from dataclasses import replace
from datetime import date
import shutil
import sqlite3

import pytest
from sqlmodel import Session, create_engine

import database
from models import ParentAccount, ParentChildLink, ParentHealthRecord, ParentHealthRecordEvent
from restore_data import schema, schema_compatible, summary_counts
from restore_family_archive import upgrade_copy
from scripts.backup_format import create_operational_backup
from scripts.backup_recovery import prepare_restore
from scripts.backup_runtime import BackupError, create_backup, verify_backup_set
from scripts.backup_validation import CURRENT_CONTRACT, schema_check
from test_backup_support import backup_directory  # noqa: F401
import test_backup_v2
from test_backup_v2 import execute, rows
from time_utils import utc_now

runtime = test_backup_v2.runtime
RECORDS = "parent_health_records"
EVENTS = "parent_health_record_events"


def seed(runtime):
    engine = create_engine(runtime.config.database_url)
    try:
        with Session(engine) as session:
            for account_id in (1, 2):
                session.add(ParentAccount(id=account_id, display_name=f"架空保護者{account_id}",
                                          email=f"owner{account_id}@example.invalid", family_id=1))
            session.add(ParentChildLink(child_id=1, parent_account_id=1))
            session.flush()
            for i, (kind, shared) in enumerate([("歯科健診", False), ("BCG", True), ("MR", False)], 1):
                cancelled = i == 3
                session.add(ParentHealthRecord(
                    id=i, child_id=1, parent_account_id=1, record_type="check" if i == 1 else "vax",
                    kind=kind, record_date=date(2026, 9, i), dose="第1期" if i == 3 else None,
                    active_key=None if cancelled else kind, details={"memo": f"架空の自分用メモ{i}"},
                    shared=shared, revision=2 if cancelled else 1, cancelled_at=utc_now() if cancelled else None,
                ))
                session.flush()
                session.add(ParentHealthRecordEvent(record_id=i, revision=1, operation="create", shared=shared))
                if cancelled:
                    session.add(ParentHealthRecordEvent(record_id=i, revision=2, operation="cancel", shared=False))
            session.commit()
    finally:
        engine.dispose()


def snapshot(path):
    return [rows(path, f"SELECT * FROM {table} ORDER BY id") for table in (RECORDS, EVENTS)]


@pytest.mark.parametrize("version", [1, 2])
def test_health_records_and_events_round_trip(runtime, version):
    seed(runtime)
    expected = snapshot(runtime.main)
    assert [len(values) for values in expected] == [3, 4]
    assert summary_counts(runtime.main, runtime.storage)["records"] == 3
    backup = create_operational_backup(runtime.config, format_version=version)
    assert verify_backup_set(backup, contract_id=CURRENT_CONTRACT)["status"] == "ok"
    destination = runtime.root / "isolated"
    prepare_restore(backup, destination, incident_ref="test-health", contract_id=CURRENT_CONTRACT,
                    recovery_kit_ref="test-kit", isolated=True)
    restored = destination / "runtime/data/hoikuict.db"
    assert snapshot(backup / "db/hoikuict.db") == snapshot(restored) == expected
    assert rows(restored, "PRAGMA foreign_key_check") == []
    with closing(sqlite3.connect(restored)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("UPDATE parent_child_links SET parent_account_id=2 WHERE parent_account_id=1")
        for table in ("parent_accounts", "children", RECORDS):
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
                db.execute(f"DELETE FROM {table} WHERE id=1")
    # A replacement link to the same child must not reassign the original owner's data.
    assert rows(restored, "SELECT parent_account_id FROM parent_child_links") == [(2,)]
    assert snapshot(restored) == expected


def test_previous_backup_only_adds_empty_health_tables_on_the_copy(runtime, monkeypatch):
    previous = "guardian-monitor-20261226"
    current = runtime.root / "current.db"
    shutil.copyfile(runtime.main, current)
    for table in (EVENTS, RECORDS):
        execute(runtime.main, f"DROP TABLE {table}")
    assert set(schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)["missing"]) == {
        f"main.{table}" for table in (EVENTS, RECORDS)
    }
    backup = create_backup(replace(runtime.config, schema_contract=previous))
    assert verify_backup_set(backup)["verification"]["schema"]["contract_id"] == previous
    source = backup / "db/hoikuict.db"
    original = source.read_bytes()
    assert schema_compatible(source, current) and not schema_compatible(current, source)
    staged = runtime.root / "staged.db"
    shutil.copyfile(source, staged)
    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        for _ in range(2):
            upgrade_copy(staged, schema(current))
            database.create_db_and_tables()
        for path in (runtime.main, staged):
            assert snapshot(path) == [[], []]
            assert rows(path, "SELECT * FROM children") == rows(current, "SELECT * FROM children")
            assert schema_check(path, runtime.facility, CURRENT_CONTRACT)["status"] == "ok"
            assert rows(path, "PRAGMA foreign_key_check") == []
        assert schema(staged) == schema(current)
        assert source.read_bytes() == original
    finally:
        engine.dispose()


@pytest.mark.parametrize("missing", [EVENTS, RECORDS])
def test_incomplete_pair_with_data_cannot_be_treated_as_a_first_install(runtime, monkeypatch, missing):
    seed(runtime)
    current = runtime.root / "current.db"
    shutil.copyfile(runtime.main, current)
    execute(runtime.main, f"DROP TABLE {missing}")
    assert not schema_compatible(runtime.main, current)
    with pytest.raises(ValueError, match="Unsupported restore schema"):
        upgrade_copy(runtime.main, schema(current))
    with pytest.raises(BackupError, match="必須schema"):
        create_backup(runtime.config)
    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        with pytest.raises(RuntimeError, match="健診・予防接種"):
            database.create_db_and_tables()
        assert not rows(runtime.main, f"SELECT name FROM sqlite_schema WHERE name='{missing}'")
        remaining = RECORDS if missing == EVENTS else EVENTS
        query = f"SELECT * FROM {remaining} ORDER BY id"
        assert rows(runtime.main, query) == rows(current, query)
    finally:
        engine.dispose()


def test_empty_interrupted_install_can_resume_but_restore_needs_a_complete_pair(runtime, monkeypatch):
    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        # Include the startup-only indexes from unrelated application migrations
        # on both sides of the schema comparison.
        database.create_db_and_tables()
        current = runtime.root / "current.db"
        with closing(sqlite3.connect(runtime.main)) as source, closing(sqlite3.connect(current)) as target:
            source.backup(target)
        execute(runtime.main, f"DROP TABLE {EVENTS}")
        assert not schema_compatible(runtime.main, current)
        database.create_db_and_tables()
        assert snapshot(runtime.main) == [[], []]
        assert schema_compatible(runtime.main, current)
        execute(runtime.main, "DROP INDEX ix_parent_health_shared")
        assert not schema_compatible(runtime.main, current)
    finally:
        engine.dispose()
