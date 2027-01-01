"""Regression checks for SQLite upgrades that move business data."""
from datetime import date

import pytest
from sqlalchemy import event
from sqlmodel import Session, create_engine, select

import database
from models import BillingCycle, BillingCycleStatus, Child, ChildHealthProfile, ZenginExport
from zengin_service import reopenable_export


@pytest.fixture
def db(tmp_path, monkeypatch):
    # Use a real file: a shared in-memory connection can mask DDL commits.
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    event.listen(engine, "connect", database._set_sqlite_connection_pragmas)
    monkeypatch.setattr(database, "engine", engine)
    try:
        yield engine
    finally:
        engine.dispose()


def test_corrected_health_flags_survive_restarts(db):
    database.create_db_and_tables()
    with Session(db) as session:
        child = Child(last_name="架空", first_name="テスト", last_name_kana="カクウ", first_name_kana="テスト",
                      birth_date=date(2022, 4, 1), enrollment_date=date(2026, 4, 1))
        session.add(child)
        session.flush()
        profile = ChildHealthProfile(child_id=child.id, epipen_required=True, has_epipen=True)
        session.add(profile)
        session.commit()
        profile.has_epipen = False
        profile.updated_by = "訂正担当者"
        session.add(profile)
        session.commit()
        before = session.exec(select(ChildHealthProfile)).one().model_dump()
    for _ in range(2):
        database.create_db_and_tables()
        database.bootstrap_health_records()
        with Session(db) as session:
            assert session.exec(select(ChildHealthProfile)).one().model_dump() == before


@pytest.mark.parametrize("migration,table,column,initial,update", [
    (database._migrate_add_child_health_profile_columns, "child_health_profiles", "has_epipen",
     "id INTEGER PRIMARY KEY, child_id INTEGER, epipen_required BOOLEAN", "UPDATE child_health_profiles SET has_epipen"),
    (database._migrate_guardian_confirmation_columns, "attendance_records", "pickup_snack_confirmed",
     "id INTEGER PRIMARY KEY, snack_required BOOLEAN", "UPDATE attendance_records SET pickup_snack_confirmed"),
    (database._migrate_zengin_workflow, "zengin_exports", "submitted_at",
     "id INTEGER PRIMARY KEY, status VARCHAR, downloaded_at DATETIME", "UPDATE zengin_exports SET submitted_at"),
])
def test_failed_backfill_rolls_back_ddl_before_retry(db, migration, table, column, initial, update):
    with db.begin() as conn:
        conn.exec_driver_sql(f"CREATE TABLE {table} ({initial})")
        if table == "child_health_profiles":
            conn.exec_driver_sql("INSERT INTO child_health_profiles VALUES (1, 1, 1)")
        elif table == "attendance_records":
            conn.exec_driver_sql("INSERT INTO attendance_records VALUES (1, 0)")
        else:
            conn.exec_driver_sql("INSERT INTO zengin_exports VALUES (1, 'reissued', '2026-06-10')")

    def interrupt(conn, cursor, statement, parameters, context, executemany):
        if update in statement:
            raise RuntimeError("simulated interruption")

    event.listen(db, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError) as error:
            migration()
        assert str(error.value.__cause__ or error.value) == "simulated interruption"
    finally:
        event.remove(db, "before_cursor_execute", interrupt)
    assert column not in database._table_columns(table)
    migration()
    with db.connect() as conn:
        result = conn.exec_driver_sql(f"SELECT {column} FROM {table}").scalar_one()
        assert result == ("2026-06-10" if table == "zengin_exports" else 1)


def test_repair_old_interrupted_confirmation_but_keep_new_unconfirmed(db):
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE attendance_records (id INTEGER PRIMARY KEY, snack_required BOOLEAN)")
        conn.exec_driver_sql("INSERT INTO attendance_records VALUES (1, 0), (2, 1)")
        conn.exec_driver_sql("ALTER TABLE attendance_records ADD COLUMN pickup_snack_confirmed BOOLEAN NOT NULL DEFAULT 0")
    database._migrate_guardian_confirmation_columns()
    with db.begin() as conn:
        conn.exec_driver_sql("INSERT INTO attendance_records (id, snack_required) VALUES (3, 0)")
    database._migrate_guardian_confirmation_columns()
    with db.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT snack_required, pickup_snack_confirmed FROM attendance_records ORDER BY id"
        ).all() == [(0, 1), (1, 1), (0, 0)]


def test_existing_confirmation_decisions_are_never_bulk_filled(db):
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE attendance_records (id INTEGER PRIMARY KEY, snack_required BOOLEAN, "
                             "pickup_snack_confirmed BOOLEAN NOT NULL DEFAULT 0)")
        conn.exec_driver_sql("INSERT INTO attendance_records VALUES (1, 0, 0), (2, 1, 1)")
    database._migrate_guardian_confirmation_columns()
    with db.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT pickup_snack_confirmed FROM attendance_records ORDER BY id"
        ).scalars().all() == [0, 1]


def test_repair_old_interrupted_zengin_does_not_reopen_submitted_month(db):
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE zengin_exports (id INTEGER PRIMARY KEY, status VARCHAR, "
                             "downloaded_at DATETIME, submitted_at DATETIME)")
        conn.exec_driver_sql("INSERT INTO zengin_exports VALUES "
                             "(1, 'superseded', '2026-06-10', NULL), (2, 'created', NULL, NULL), "
                             "(3, 'downloaded', '2026-05-01', '2026-05-02')")
    for _ in range(2):
        database._migrate_zengin_workflow()
    with db.connect() as conn:
        rows = conn.exec_driver_sql("SELECT id, status, submitted_at FROM zengin_exports ORDER BY id").all()
    assert rows == [(1, "superseded", "2026-06-10"), (2, "created", None), (3, "submitted", "2026-05-02")]
    cycle = BillingCycle(status=BillingCycleStatus.exported)
    exports = [ZenginExport.model_validate(dict(row._mapping, billing_cycle_id=1,
               withdrawal_date=date(2026, 6, 20), file_name="sample", content_hash="example", created_by="test"))
               for row in rows[:2]]
    assert reopenable_export(cycle, exports[1:]) is exports[1]
    assert reopenable_export(cycle, exports) is None


def test_legacy_office_email_does_not_grant_billing_or_change_origin(db):
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR, staff_role VARCHAR, "
                             "provisioning_source VARCHAR)")
        conn.exec_driver_sql("INSERT INTO users VALUES (1,'office@example.com','can_edit','import'), "
                             "(2,'office@demo.open-hoikuict.example','can_edit','manual')")
    database._migrate_add_calendar_columns()
    with db.begin() as conn:
        assert conn.exec_driver_sql(
            "SELECT provisioning_source, can_manage_billing_accounts FROM users ORDER BY id"
        ).all() == [("import", 0), ("manual", 0)]
        conn.exec_driver_sql("UPDATE users SET can_manage_billing_accounts=1 WHERE id=1")
    database._migrate_add_calendar_columns()
    with db.connect() as conn:
        assert conn.exec_driver_sql("SELECT can_manage_billing_accounts FROM users ORDER BY id").scalars().all() == [1, 0]


@pytest.mark.parametrize("old_label", ["保育料", "保育料（月額）"])
def test_legacy_billing_label_changes_only_on_unlocked_default_draft(db, old_label):
    with db.begin() as conn:
        sql = conn.exec_driver_sql
        sql("CREATE TABLE fee_items (id INTEGER PRIMARY KEY, code TEXT, category TEXT, charge_unit TEXT, "
            "display_order INTEGER, name TEXT)")
        sql("INSERT INTO fee_items VALUES (1,'monthly_childcare','monthly','child',120,?)", (old_label,))
        sql("CREATE TABLE billing_cycles (id INTEGER PRIMARY KEY, status TEXT, period_start DATE)")
        sql("INSERT INTO billing_cycles VALUES (1,'draft','2026-01-01'), (2,'closed','2026-01-01')")
        sql("CREATE TABLE billing_claims (id INTEGER PRIMARY KEY, status TEXT, billing_cycle_id INTEGER)")
        sql("INSERT INTO billing_claims VALUES (1,'draft',1), (2,'paid',2), (3,'confirmed',1), (4,'draft',2)")
        sql("CREATE TABLE billing_charge_lines (id INTEGER PRIMARY KEY, billing_claim_id INTEGER, "
            "source_type TEXT, is_locked BOOLEAN, description TEXT, fee_item_id INTEGER DEFAULT 1, "
            "child_id INTEGER DEFAULT 1, quantity INTEGER DEFAULT 1, unit_label TEXT DEFAULT '式', "
            "unit_price INTEGER DEFAULT 100, amount INTEGER DEFAULT 100, source_date DATE DEFAULT '2026-01-01')")
        sql("INSERT INTO billing_charge_lines (id, billing_claim_id, source_type, is_locked, description) VALUES "
            "(1,1,'manual',0,'保育料'), (2,2,'extension_auto',1,'保育料'), (3,1,'manual',1,'保育料'), "
            "(4,3,'manual',0,'保育料'), (5,1,'manual',0,'個別の費目'), (6,4,'manual',0,'保育料'), "
            "(7,1,'extension_auto',0,'保育料')")
        sql("UPDATE billing_charge_lines SET description=? WHERE description='保育料'", (old_label,))

    def interrupt(conn, cursor, statement, parameters, context, executemany):
        if "ADD COLUMN source_reference" in statement:
            raise RuntimeError("interrupted label migration")

    event.listen(db, "before_cursor_execute", interrupt)
    try:
        with pytest.raises(RuntimeError, match="interrupted label migration"):
            database._migrate_extended_care_billing_transfer()
    finally:
        event.remove(db, "before_cursor_execute", interrupt)
    with db.connect() as conn:
        assert conn.exec_driver_sql("SELECT name FROM fee_items").scalar_one() == old_label
        assert conn.exec_driver_sql("SELECT description FROM billing_charge_lines WHERE id=1").scalar_one() == old_label

    database._migrate_extended_care_billing_transfer()
    with db.begin() as conn:
        assert conn.exec_driver_sql("SELECT name FROM fee_items").scalar_one() == "延長保育料（月額）"
        assert conn.exec_driver_sql("SELECT description FROM billing_charge_lines ORDER BY id").scalars().all() == [
            "延長保育料（月額）", old_label, old_label, old_label, "個別の費目", old_label, old_label,
        ]
        conn.exec_driver_sql("UPDATE billing_charge_lines SET description='保育料' WHERE id=1")
        conn.exec_driver_sql("UPDATE fee_items SET name='保育料'")
    database._migrate_extended_care_billing_transfer()
    with db.connect() as conn:
        assert conn.exec_driver_sql("SELECT description FROM billing_charge_lines WHERE id=1").scalar_one() == "保育料"
        assert conn.exec_driver_sql("SELECT name FROM fee_items").scalar_one() == "保育料"


def test_sqlite_startup_checks_required_columns_even_with_clean_foreign_keys(db):
    database.create_db_and_tables()
    with db.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE garden_diaries DROP COLUMN content")
    with pytest.raises(RuntimeError, match=r"garden_diaries\.content"):
        database.create_db_and_tables()
