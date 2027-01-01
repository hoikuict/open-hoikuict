from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
import hashlib
import json
import shutil
import sqlite3

from PIL import Image
import pytest
from sqlmodel import SQLModel, Session, create_engine

import models
from backup_evidence import operational_stages
from scripts.backup_operations import RESTORE_CHECKS, monitor, record_restore_test, replicate
from scripts.backup_recovery import prepare_restore
from scripts.backup_runtime import (
    BackupConfig, BackupError, _payload_inventory, _write_json, _write_sha256sums,
    convert_legacy, create_backup, verify_backup_set,
)
from scripts.backup_validation import CURRENT_CONTRACT, load_contract, schema_check
from test_backup_support import full_databases, load_backup_models, make_pre_debit_contract_fixture
from test_backup_support import backup_directory  # noqa: F401
from time_utils import utc_now


@pytest.fixture
def runtime(backup_tmp_path):
    tmp_path = backup_tmp_path
    data = tmp_path / "source/data"
    data.mkdir(parents=True)
    main, facility = data / "hoikuict.db", data / "facility.sqlite"
    storage = tmp_path / "source/storage"
    storage.mkdir(parents=True)
    full_databases(main, facility)
    config = BackupConfig(output_root=tmp_path / "sets", database_url=f"sqlite:///{main}",
                          facility_db=facility, storage_root=storage, git_sha="a"*40,
                          app_image="sha256:"+"b"*64, compose_sha256="c"*64,
                          cloudflared_image="cloudflared@sha256:"+"d"*64, environment="test",
                          facility_ref="synthetic", quiesced=True, recovery_kit_ref="kit-test",
                          actor_ref="operator-test", baseline_ref="baseline-test")
    return SimpleNamespace(root=tmp_path, main=main, facility=facility, storage=storage, config=config,
                           control=data / "backup-control")


def execute(path, statement, values=()):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(statement, values)
        connection.commit()


def rows(path, statement):
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(statement).fetchall()


def jpeg():
    stream = BytesIO()
    Image.new("RGB", (12, 12), "navy").save(stream, "JPEG")
    return stream.getvalue()


def add_photos(runtime):
    engine = create_engine(f"sqlite:///{runtime.main}")
    with Session(engine) as session:
        session.add(models.ParentAccount(id=1, family_id=1, display_name="架空保護者", email="parent@example.invalid"))
        session.add(models.Family(id=2, family_name="以前の架空家族"))
        session.commit()
        session.add(models.ProfilePhoto(id="child-photo", child_id=1, content=jpeg()))
        session.add(models.ProfilePhoto(id="old-child-photo", child_id=1, content=jpeg()))
        session.add(models.ProfilePhoto(id="guardian-photo", family_id=1, content=jpeg()))
        session.add(models.ProfilePhoto(id="historical-guardian-photo", family_id=2, content=jpeg()))
        session.add(models.ChildProfileHistory(child_id=1, snapshot={"photo_id": "old-child-photo", "g1_photo_id": "historical-guardian-photo"},
                                               changes={"photo_id": {"old": "old-child-photo", "new": "child-photo"}}))
        session.add(models.ChildProfileChangeRequest(child_id=1, parent_account_id=1, change_summary="架空申請",
                    request_data={"child_data": {"photo_id": "child-photo"}, "guardians_data": [{"photo_id": "guardian-photo"}]},
                    change_details={"photo_id": {"old": "写真あり", "new": "写真あり", "old_photo_id": "old-child-photo", "new_photo_id": "child-photo"}}))
        child = session.get(models.Child, 1)
        child.photo_id, child.sex = "child-photo", models.ChildSex.female
        family = session.get(models.Family, 1)
        family.shared_profile = {"guardians": [{"photo_id": "guardian-photo", "order": 1}]}
        session.add(child)
        session.add(family)
        session.commit()
    engine.dispose()


def document(runtime, attachments):
    engine = create_engine(f"sqlite:///{runtime.main}")
    with Session(engine) as session:
        session.add(models.DocumentReviewRequest(id=1, title="架空依頼", requested_by_name="架空職員", attachments=attachments))
        session.commit()
    engine.dispose()


def rewrite_manifest(backup, transform):
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    transform(manifest)
    _write_json(backup / "manifest.json", manifest)
    _write_sha256sums(backup)


def legacy(backup):
    # Match the actual format-1 wire shape; do not require v2-only fields to read it.
    (backup / "settings/backup-schedule.json").unlink()
    (backup / "settings").rmdir()
    def downgrade(value):
        for key in ("schema_contract", "verification_policy_version", "recovery_kit_ref", "actor_ref",
                    "retention_class", "settings_source", "count_comparison", "capacity", "converted_from", "facility_table_counts"):
            value.pop(key)
        value["format_version"] = 1
        value["files"] = _payload_inventory(backup)
    rewrite_manifest(backup, downgrade)


def test_contract_covers_registered_application_schema():
    load_backup_models()
    contract, _ = load_contract()
    assert contract["main"] == {name: sorted(table.columns.keys()) for name, table in SQLModel.metadata.tables.items()}


@pytest.mark.parametrize("contract_id,expected_digest", [
    ("class-kiosk-workflows-20261123", "f670d944d32abef3f04d8bba6a598f00ba6cdcf26f4c618243993955260b9dd0"),
    ("daily-reflection-deadlines-20261208", "6eb8c55b3c84944e8567446c2bdb7a1b777e3c7ad51e7ecee0df7ac70c42e251"),
    ("garden-diary-workflows-20261213", "5fbfa20434be8e4f1f44162a012f3f11eacda5259c0f8494c9256cc34e0fe593"),
    ("handwriting-20261220", "2e4ae5c8a88b4f35adbdfff7f2868b98faa4b14453dc630f167aed5c5a33fdb3"),
    ("garden-diary-handwriting-20261220", "e7fe2d4e5876e1be3b4587a97007f953c68faed8d7279d0d45c44d0330d096df"),
    ("parent-named-qr-20261221", "bc9cf212690c6c231a6b0e8381a21f358db36eb8d39a4b748a09b4d92b1005de"),
    ("parent-test-registration-20261222", "ef0cbc6cf0b10f5351899b1f5987663761d5bc61df0c4d0f2668a32f7db017f9"),
    ("billing-bank-20261225", "a9787664c2849375952e69ef89b80119b1c91c171b1a751c8c0b4194013e33e7"),
    ("billing-contracts-20261225", "08d759b18c7de1561c15a7715d6161f5fe78cdced2edfdcd902c0cfc18481039"),
    ("billing-debit-20261225", "129abda19680c63fb802711e18f02bac647e02fd40d7822ad33746c43d5d475a"),
    ("billing-debit-retry-20261225", "86d0d84fcb1cca1afed4016d8ba6b7fd4fb09f64bb8142a2e53566c288293938"),
    ("billing-contracts-retry-20261225", "38a005d2ea09de1048c5d9976d47495fb544b84bcf87205abe15343c2dfef30b"),
    ("guardian-monitor-20261226", "829e21023c31de9b2fdcf5d16f8e33707c76cfe64b81d391cdc3785ec332c2da"),
])
def test_published_backup_contract_bytes_are_preserved(contract_id, expected_digest):
    assert load_contract(contract_id)[1] == expected_digest


@pytest.mark.parametrize("previous_contract,missing_table", [
    ("class-kiosk-workflows-20261123", "plan_daily_reflection_deadlines"),
    ("daily-reflection-deadlines-20261208", "garden_diaries"),
    ("garden-diary-handwriting-20261220", "parent_named_qrs"),
    ("parent-named-qr-20261221", "parent_test_registrations"),
    ("parent-test-registration-20261222", "billing_setting_change_logs"),
])
def test_old_contract_stays_verifiable_without_a_later_table(runtime, previous_contract, missing_table):
    execute(runtime.main, f'DROP TABLE "{missing_table}"')
    assert schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)["missing"] == [f"main.{missing_table}"]
    backup = create_backup(replace(runtime.config, schema_contract=previous_contract))
    schema = verify_backup_set(backup)["verification"]["schema"]
    assert schema["status"] == "ok" and schema["contract_id"] == previous_contract


def _make_pre_bank_fixture(main):
    make_pre_debit_contract_fixture(main)
    execute(main, "DROP TABLE billing_setting_change_logs")
    for column in ("verified_at", "verified_by", "verification_digest"):
        execute(main, f"ALTER TABLE billing_settings DROP COLUMN {column}")
    execute(main, "ALTER TABLE billing_cycles DROP COLUMN bank_review_required")


def test_pre_debit_contract_restore_upgrades_only_the_isolated_copy(runtime, monkeypatch):
    from datetime import date
    from restore_data import schema, schema_compatible
    from restore_family_archive import compatible, upgrade_copy
    import database

    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        # Include the additional indexes created by startup on public installations.
        database.create_db_and_tables()
        with Session(engine) as session:
            session.add(models.BillingSetting(
                facility_name="架空園", collector_code="1234567890", collector_name_kana="HOIKU",
                withdrawal_bank_code="0001", withdrawal_branch_code="001", collector_account_number="1234567",
            ))
            session.add(models.BillingCycle(
                id=1, year_month="2026-12", period_start=date(2026, 12, 1),
                period_end=date(2026, 12, 31), withdrawal_date=date(2027, 1, 27),
            ))
            session.add(models.FamilyBillingProfile(family_id=1, customer_number="04200000000000000001"))
            session.add(models.BillingClaim(
                family_id=1, billing_cycle_id=1, payment_method=models.BillingPaymentMethod.direct_debit,
                total_amount=750, status=models.BillingClaimStatus.exported,
            ))
            session.commit()
    finally:
        engine.dispose()
    current = runtime.root / "current.db"
    shutil.copyfile(runtime.main, current)
    _make_pre_bank_fixture(runtime.main)
    execute(runtime.main, """INSERT INTO zengin_exports
        (id, billing_cycle_id, withdrawal_date, file_name, total_count, total_amount, status,
         content_hash, settings_snapshot, created_by, created_at)
        VALUES (1, 1, '2027-01-27', 'archive.txt', 1, 750, 'submitted', ?, '{}', 'fixture', '2027-01-01')
    """, ("a"*64,))
    execute(runtime.main, "UPDATE billing_claims SET zengin_export_id=1")
    check = schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)
    assert set(check["missing"]) == {
        "main.billing_setting_change_logs", "main.billing_cycles.bank_review_required",
        "main.billing_settings.verified_at", "main.billing_settings.verified_by",
        "main.billing_settings.verification_digest",
        "main.billing_settings.contract_config", "main.family_billing_profiles.debit_contracts",
        "main.billing_claims.bank_review_required", "main.zengin_exports.contract_id",
        "main.zengin_exports.result_file_hash", "main.billing_retries",
    }
    previous = "handwriting-20261220"
    assert load_contract(previous)[1] == "2e4ae5c8a88b4f35adbdfff7f2868b98faa4b14453dc630f167aed5c5a33fdb3"
    backup = create_backup(replace(runtime.config, schema_contract=previous))
    assert verify_backup_set(backup)["verification"]["schema"]["contract_id"] == previous
    source, staged = backup / "db/hoikuict.db", runtime.root / "staged.db"
    original = source.read_bytes()
    assert schema_compatible(source, current)
    assert not schema_compatible(current, source)
    shutil.copyfile(source, staged)
    for _ in range(2):
        upgrade_copy(staged, schema(current))
    assert source.read_bytes() == original
    assert schema_check(staged, runtime.facility, CURRENT_CONTRACT)["status"] == "ok"
    # Exercise startup independently on the synthetic database, separate from its backup copy.
    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        for _ in range(2):
            database.create_db_and_tables()
    finally:
        engine.dispose()
    for upgraded in (runtime.main, staged):
        assert schema_compatible(upgraded, current) and schema_compatible(current, upgraded)
        assert rows(upgraded, "SELECT collector_code, verified_at, verified_by, verification_digest, "
                    "contract_config FROM billing_settings") == [("1234567890", None, None, None, None)]
        assert rows(upgraded, "SELECT bank_review_required FROM billing_cycles") == [(0,)]
        assert rows(upgraded, "SELECT customer_number, debit_contracts FROM family_billing_profiles") == [
            ("04200000000000000001", None)
        ]
        assert rows(upgraded, "SELECT zengin_export_id, total_amount, bank_review_required FROM billing_claims") == [
            (1, 750, 0)
        ]
        assert rows(upgraded, "SELECT status, content_hash, contract_id, result_file_hash FROM zengin_exports") == [
            ("submitted", "a"*64, None, None)
        ]
        assert rows(upgraded, "SELECT * FROM billing_setting_change_logs") == []
        assert rows(upgraded, "PRAGMA foreign_key_check") == []
    # Neither an incorrect reference nor a changed default is a supported migration.
    for old, new in (("contract_id INTEGER REFERENCES billing_settings(id)",
                      "contract_id INTEGER REFERENCES billing_cycles(id)"),
                     ("bank_review_required BOOLEAN DEFAULT 0 NOT NULL",
                      "bank_review_required BOOLEAN DEFAULT 1 NOT NULL")):
        modified = [(*row[:3], row[3].replace(old, new)) for row in schema(staged)]
        assert not compatible(modified, schema(current))


def test_pre_bank_verification_restore_upgrades_only_the_isolated_copy(runtime):
    from datetime import date
    from restore_data import schema, schema_compatible
    from restore_family_archive import upgrade_copy

    engine = create_engine(runtime.config.database_url)
    try:
        with Session(engine) as session:
            session.add(models.BillingSetting(
                facility_name="架空園", collector_code="1234567890", collector_name_kana="HOIKU",
                withdrawal_bank_code="0001", withdrawal_branch_code="001", collector_account_number="1234567",
            ))
            session.add(models.BillingCycle(
                year_month="2026-12", period_start=date(2026, 12, 1),
                period_end=date(2026, 12, 31), withdrawal_date=date(2027, 1, 27),
            ))
            session.commit()
    finally:
        engine.dispose()
    current = runtime.root / "current.db"
    shutil.copyfile(runtime.main, current)
    _make_pre_bank_fixture(runtime.main)
    check = schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)
    assert set(check["missing"]) == {
        "main.billing_setting_change_logs", "main.billing_cycles.bank_review_required",
        "main.billing_settings.verified_at", "main.billing_settings.verified_by",
        "main.billing_settings.verification_digest",
        "main.billing_settings.contract_config", "main.family_billing_profiles.debit_contracts",
        "main.billing_claims.bank_review_required", "main.zengin_exports.contract_id",
        "main.zengin_exports.result_file_hash", "main.billing_retries",
    }
    previous = "parent-test-registration-20261222"
    backup = create_backup(replace(runtime.config, schema_contract=previous))
    assert verify_backup_set(backup)["verification"]["schema"]["contract_id"] == previous
    source, staged = backup / "db/hoikuict.db", runtime.root / "staged.db"
    original = source.read_bytes()
    assert schema_compatible(source, current)
    assert not schema_compatible(current, source)
    shutil.copyfile(source, staged)
    for _ in range(2):
        upgrade_copy(staged, schema(current))
    assert source.read_bytes() == original
    assert schema_compatible(staged, current) and schema_compatible(current, staged)
    assert schema_check(staged, runtime.facility, CURRENT_CONTRACT)["status"] == "ok"
    assert rows(staged, "SELECT collector_code, verified_at, verified_by, verification_digest "
                "FROM billing_settings") == [("1234567890", None, None, None)]
    assert rows(staged, "SELECT bank_review_required FROM billing_cycles") == [(0,)]
    assert rows(staged, "SELECT * FROM billing_setting_change_logs") == []
    assert rows(staged, "PRAGMA foreign_key_check") == []


def test_debit_contract_backup_round_trip_preserves_routing_and_result_history(runtime):
    from datetime import date
    from billing_bank_service import verify_setting

    day = date(2027, 1, 20)
    config = {
        "title": "架空契約", "provider": "架空代行", "service": "agency", "format": "zengin",
        "target": ["9880", "9881"], "start": "2026-04", "end": "",
        "schedules": {"2027-01": {"date": day.isoformat(), "deadline": "2027-01-15"}},
    }
    engine = create_engine(runtime.config.database_url)
    try:
        with Session(engine) as session:
            setting = models.BillingSetting(
                id=1, facility_name="架空園", collector_code="0009871234", collector_name_kana="ｶｸｳｴﾝ",
                withdrawal_bank_code="9880", withdrawal_branch_code="121", collector_account_number="0032145",
                contract_config=config,
            )
            verify_setting(setting, "架空管理者")
            session.add(setting)
            session.add(models.FamilyBillingProfile(
                family_id=1, customer_number="04200000000000000001",
                debit_contracts=[{"contract_id": 1, "customer_number": "00200000000000000001",
                                  "start": "2026-04", "end": ""}],
            ))
            session.add(models.BillingCycle(
                id=1, year_month="2027-01", period_start=day, period_end=day, withdrawal_date=day,
            ))
            session.flush()
            session.add(models.BillingClaim(
                billing_cycle_id=1, family_id=1, payment_method=models.BillingPaymentMethod.direct_debit,
                bank_review_required=True, total_amount=500,
            ))
            session.add(models.ZenginExport(
                billing_cycle_id=1, contract_id=1, withdrawal_date=day, file_name="fixture.txt",
                total_count=1, total_amount=500, settings_snapshot={"contract_config": config},
                content_hash="a"*64, result_file_hash="b"*64, created_by="fixture",
            ))
            session.commit()
    finally:
        engine.dispose()
    backup = create_backup(runtime.config)
    dest = runtime.root / "debit-restore"
    prepare_restore(backup, dest, incident_ref="test-debit", isolated=True)
    restored = dest / "runtime/data/hoikuict.db"
    for table in ("billing_settings", "family_billing_profiles", "billing_claims", "zengin_exports"):
        query = f"SELECT * FROM {table}"
        original = rows(runtime.main, query)
        assert original and rows(restored, query) == original
    assert rows(restored, "PRAGMA foreign_key_check") == []


def test_pre_debit_contract_backup_preserves_verified_settings_and_upgrades_only_a_copy(runtime):
    from billing_bank_service import verify_setting, setting_issue
    from restore_data import schema, schema_compatible
    from restore_family_archive import compatible, upgrade_copy

    engine = create_engine(runtime.config.database_url)
    try:
        with Session(engine) as session:
            setting = models.BillingSetting(
                facility_name="架空園", collector_code="0009871234", collector_name_kana="ｶｸｳｴﾝ",
                withdrawal_bank_code="9801", withdrawal_branch_code="121", collector_account_number="0032145",
            )
            verify_setting(setting, "架空管理者")
            original_digest = setting.verification_digest
            session.add(setting)
            session.add(models.FamilyBillingProfile(family_id=1, customer_number="04200000000000000001"))
            session.commit()
    finally:
        engine.dispose()
    current = runtime.root / "current.db"
    shutil.copyfile(runtime.main, current)
    make_pre_debit_contract_fixture(runtime.main)
    previous = "billing-bank-20261225"
    backup = create_backup(replace(runtime.config, schema_contract=previous))
    assert verify_backup_set(backup)["verification"]["schema"]["contract_id"] == previous
    source, staged = backup / "db/hoikuict.db", runtime.root / "staged.db"
    original = source.read_bytes()
    assert schema_compatible(source, current)
    assert not schema_compatible(current, source)
    shutil.copyfile(source, staged)
    for _ in range(2):
        upgrade_copy(staged, schema(current))
    assert source.read_bytes() == original
    assert schema_compatible(staged, current) and schema_compatible(current, staged)
    assert schema_check(staged, runtime.facility, CURRENT_CONTRACT)["status"] == "ok"
    assert rows(staged, "SELECT customer_number, debit_contracts FROM family_billing_profiles") == [
        ("04200000000000000001", None)
    ]
    assert rows(staged, "PRAGMA foreign_key_check") == []
    # Neither an incorrect reference nor a changed default is a supported migration.
    for old, new in (("contract_id INTEGER REFERENCES billing_settings(id)",
                      "contract_id INTEGER REFERENCES billing_cycles(id)"),
                     ("bank_review_required BOOLEAN DEFAULT 0 NOT NULL",
                      "bank_review_required BOOLEAN DEFAULT 1 NOT NULL")):
        modified = [(*row[:3], row[3].replace(old, new)) for row in schema(staged)]
        assert not compatible(modified, schema(current))
    engine = create_engine(f"sqlite:///{staged}")
    try:
        with Session(engine) as session:
            setting = session.get(models.BillingSetting, 1)
            assert setting.contract_config is None
            assert setting.verification_digest == original_digest
            assert not setting_issue(setting)
    finally:
        engine.dispose()


@pytest.mark.parametrize("change", [
    "ALTER TABLE billing_settings DROP COLUMN contract_config",
    "ALTER TABLE family_billing_profiles DROP COLUMN debit_contracts",
    "ALTER TABLE zengin_exports DROP COLUMN result_file_hash",
    "ALTER TABLE billing_claims DROP COLUMN bank_review_required",
    "DROP INDEX ix_billing_setting_change_logs_setting_id",
    "DROP TABLE billing_setting_change_logs",
    "ALTER TABLE billing_settings DROP COLUMN verified_at",
    "ALTER TABLE billing_cycles DROP COLUMN bank_review_required",
])
def test_partial_bank_verification_schema_cannot_be_repaired_as_legacy(runtime, change):
    from restore_data import schema, schema_compatible
    from restore_family_archive import upgrade_copy

    damaged = runtime.root / "partial.db"
    shutil.copyfile(runtime.main, damaged)
    execute(damaged, change)
    before = damaged.read_bytes()
    assert not schema_compatible(damaged, runtime.main)
    with pytest.raises(ValueError):
        upgrade_copy(damaged, schema(runtime.main))
    assert damaged.read_bytes() == before


def test_backup_before_class_kiosk_keeps_recorded_contract(runtime):
    for table in (
        "class_kiosk_accounts", "class_kiosk_attempts", "class_kiosk_audits",
        "class_kiosk_changes", "class_kiosk_deliveries", "class_kiosk_devices",
        "class_kiosk_enrollments", "class_kiosk_message_owners",
        "class_kiosk_operations", "class_kiosk_subscriptions", "meeting_note_actions",
    ):
        execute(runtime.main, f'DROP TABLE "{table}"')
    for table, column in (
        ("meeting_notes", "lifecycle_status"),
        ("meeting_notes", "lifecycle_version"),
    ):
        execute(runtime.main, f'ALTER TABLE "{table}" DROP COLUMN "{column}"')
    # SQLite cannot drop a column referenced by a table-level foreign key.
    # This empty fixture table is rebuilt with its pre-reapproval schema.
    execute(runtime.main, "DROP TABLE plan_document_actions")
    execute(runtime.main, """CREATE TABLE plan_document_actions (
        id INTEGER NOT NULL PRIMARY KEY,
        document_id INTEGER NOT NULL REFERENCES plan_documents(id),
        document_type VARCHAR NOT NULL,
        action VARCHAR NOT NULL,
        comment VARCHAR,
        actor_ref VARCHAR NOT NULL,
        actor_name VARCHAR,
        created_at DATETIME NOT NULL
    )""")
    execute(runtime.main, "CREATE INDEX ix_plan_document_actions_document_id ON plan_document_actions(document_id)")
    result = schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)
    assert result["status"] == "failed"
    assert "main.class_kiosk_devices" in result["missing"]
    assert "main.meeting_notes.lifecycle_status" in result["missing"]
    assert "main.plan_document_actions.revision_id" in result["missing"]

    previous_contract = "health-contact-plans-20261116"
    backup = create_backup(replace(runtime.config, schema_contract=previous_contract))
    result = verify_backup_set(backup)
    assert result["verification"]["schema"]["status"] == "ok"
    assert result["verification"]["schema"]["contract_id"] == previous_contract


def test_pre_kiosk_restore_does_not_require_device_tables(runtime):
    with closing(sqlite3.connect(runtime.main)) as connection:
        tables = connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name GLOB 'class_kiosk_*'"
        ).fetchall()
        for (name,) in tables:
            connection.execute(f'DROP TABLE "{name}"')
    assert "main.class_kiosk_devices" in schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)["missing"]
    backup = create_backup(replace(runtime.config, schema_contract="health-contact-plans-20261116"))
    receipt = prepare_restore(backup, runtime.root / "old-copy", incident_ref="old-restore", isolated=True)
    assert receipt["status"] == "prepared"
    assert "kiosk_devices" not in receipt["invalidated"]


def test_incomplete_kiosk_grants_abort_restore_invalidation_atomically(runtime):
    from class_kiosk.models import KioskAccount, KioskDevice
    from restore_control import RestoreError
    from restore_data import invalidate

    engine = create_engine(runtime.config.database_url)
    with Session(engine) as session:
        session.add(KioskAccount(id=1, classroom_id=1))
        session.flush()
        session.add(KioskDevice(id=1, account_id=1, name="架空端末", token_hash="synthetic"))
        session.commit()
    engine.dispose()
    execute(runtime.main, "DROP TABLE class_kiosk_deliveries")
    with pytest.raises(RestoreError):
        invalidate(runtime.main, "partial-kiosk")
    assert rows(runtime.main, "SELECT active FROM class_kiosk_devices") == [(1,)]
    assert rows(runtime.main, "SELECT COUNT(*) FROM authentication_events") == [(0,)]


def test_guardian_monitor_upgrade_keeps_existing_terminals_visible_on_startup_and_restore(runtime, monkeypatch):
    import database
    from restore_data import schema, schema_compatible
    from restore_family_archive import upgrade_copy

    previous = "billing-contracts-retry-20261225"
    current = runtime.root / "current.db"
    # Both snapshots need the additional indexes installed by application startup.
    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        database.create_db_and_tables()
    finally:
        engine.dispose()
    shutil.copyfile(runtime.main, current)
    execute(runtime.main, "ALTER TABLE guardian_terminal_status DROP COLUMN hidden_at")
    columns = "device_id, label, monitoring_enabled, start_hour, end_hour, last_seen_at, created_at"
    terminal = ("a" * 32, "架空の玄関", 0, 8, 18, "2026-12-25 10:00:00", "2026-12-01 01:00:00")
    execute(runtime.main, f"INSERT INTO guardian_terminal_status ({columns}) VALUES (?, ?, ?, ?, ?, ?, ?)", terminal)
    assert schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)["missing"] == [
        "main.guardian_terminal_status.hidden_at"
    ]
    backup = create_backup(replace(runtime.config, schema_contract=previous))
    source = backup / "db/hoikuict.db"
    original = source.read_bytes()
    assert schema_compatible(source, current) and not schema_compatible(current, source)
    destination = runtime.root / "guardian-upgrade"
    prepare_restore(backup, destination, incident_ref="test-guardian", isolated=True)
    staged = destination / "runtime/data/hoikuict.db"
    try:
        for _ in range(2):
            database.create_db_and_tables()
            upgrade_copy(staged, schema(current))
            for path in (runtime.main, staged):
                assert schema_compatible(path, current) and schema_compatible(current, path)
                assert schema_check(path, runtime.facility, CURRENT_CONTRACT)["status"] == "ok"
                assert rows(path, f"SELECT {columns}, hidden_at FROM guardian_terminal_status") == [(*terminal, None)]
    finally:
        engine.dispose()
    assert source.read_bytes() == original
    assert verify_backup_set(backup)["verification"]["schema"]["contract_id"] == previous

    for invalid in ("VARCHAR", "DATETIME DEFAULT CURRENT_TIMESTAMP"):
        malformed = runtime.root / "malformed.db"
        shutil.copyfile(current, malformed)
        execute(malformed, "ALTER TABLE guardian_terminal_status DROP COLUMN hidden_at")
        execute(malformed, f"ALTER TABLE guardian_terminal_status ADD COLUMN hidden_at {invalid}")
        assert not schema_compatible(malformed, current)
        with pytest.raises(ValueError, match="Unsupported restore schema"):
            upgrade_copy(malformed, schema(current))


def test_guardian_monitor_hidden_state_survives_backup_and_restore(runtime):
    execute(runtime.main, """
        INSERT INTO guardian_terminal_status
        (device_id, label, monitoring_enabled, start_hour, end_hour, last_seen_at, created_at, hidden_at)
        VALUES (?, '架空の玄関', 1, 6, 20, '2026-12-25 10:00:00', '2026-12-01 01:00:00', '2026-12-26 01:00:00')
    """, ("b" * 32,))
    backup = create_backup(runtime.config)
    destination = runtime.root / "guardian-restore"
    prepare_restore(backup, destination, incident_ref="test-guardian", isolated=True)
    restored = destination / "runtime/data/hoikuict.db"
    query = "SELECT * FROM guardian_terminal_status"
    assert rows(restored, query) == rows(runtime.main, query)
    assert rows(restored, "SELECT hidden_at FROM guardian_terminal_status") == [("2026-12-26 01:00:00",)]


@pytest.mark.parametrize("previous", ["billing-debit-20261225", "billing-contracts-20261225"])
def test_before_retries_adds_only_empty_audit_history_on_startup_and_restore(runtime, monkeypatch, previous):
    import database
    from restore_data import schema, schema_compatible
    from restore_family_archive import upgrade_copy

    current = runtime.root / "current.db"
    shutil.copyfile(runtime.main, current)
    execute(runtime.main, "DROP TABLE billing_retries")
    assert schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)["missing"] == ["main.billing_retries"]
    backup = create_backup(replace(runtime.config, schema_contract=previous))
    assert verify_backup_set(backup)["verification"]["schema"]["contract_id"] == previous
    source, staged = backup / "db/hoikuict.db", runtime.root / "isolated.db"
    original = source.read_bytes()
    assert schema_compatible(source, current) and not schema_compatible(current, source)
    shutil.copyfile(source, staged)
    for _ in range(2):
        upgrade_copy(staged, schema(current))
    assert schema(staged) == schema(current)
    assert source.read_bytes() == original

    engine = create_engine(runtime.config.database_url)
    monkeypatch.setattr(database, "engine", engine)
    try:
        for _ in range(2):
            database.create_db_and_tables()
        for path in (runtime.main, staged):
            assert rows(path, "SELECT * FROM billing_retries") == []
            assert rows(path, "PRAGMA foreign_key_check") == []
            assert schema_check(path, runtime.facility, CURRENT_CONTRACT)["status"] == "ok"
        for condition in (None, "canceled_at IS NOT NULL"):
            execute(staged, "DROP INDEX IF EXISTS uq_billing_retries_active_source")
            if condition:
                execute(staged, "CREATE UNIQUE INDEX uq_billing_retries_active_source "
                        "ON billing_retries (source_claim_id) WHERE " + condition)
            assert schema_check(staged, runtime.facility, CURRENT_CONTRACT)["status"] == "failed"
            assert not schema_compatible(staged, current)
            with pytest.raises(ValueError, match="Unsupported restore schema"):
                upgrade_copy(staged, schema(current))
        broken = create_engine(f"sqlite:///{staged}")
        monkeypatch.setattr(database, "engine", broken)
        try:
            with pytest.raises(RuntimeError, match="再請求"):
                database.create_db_and_tables()
        finally:
            broken.dispose()
    finally:
        engine.dispose()


def test_retry_cancellation_history_and_active_uniqueness_survive_restore(runtime):
    from datetime import date
    from sqlalchemy.exc import IntegrityError

    engine = create_engine(runtime.config.database_url)
    try:
        with Session(engine) as session:
            for month in range(1, 4):
                day = date(2027, month, 1)
                session.add(models.BillingCycle(
                    id=month, year_month=day.strftime("%Y-%m"), period_start=day, period_end=day, withdrawal_date=day,
                ))
            session.flush()
            session.add(models.BillingClaim(
                id=1, billing_cycle_id=1, family_id=1, payment_method=models.BillingPaymentMethod.direct_debit,
                status=models.BillingClaimStatus.failed, total_amount=750,
            ))
            session.flush()
            first = models.BillingRetry(source_claim_id=1, target_cycle_id=2, amount=750, item_id=20, created_by="A")
            session.add(first)
            session.commit()
            session.add(models.BillingRetry(source_claim_id=1, target_cycle_id=3, amount=750, item_id=30, created_by="B"))
            with pytest.raises(IntegrityError, match="billing_retries.source_claim_id"):
                session.commit()
            session.rollback()
            first.canceled_at, first.canceled_by, first.canceled_reason = utc_now(), "B", "月を訂正"
            first.item_id = None
            session.commit()
            session.add(models.BillingRetry(source_claim_id=1, target_cycle_id=3, amount=750, item_id=30, created_by="B"))
            session.commit()
    finally:
        engine.dispose()
    backup, dest = create_backup(runtime.config), runtime.root / "retry-restore"
    prepare_restore(backup, dest, incident_ref="test-retries", isolated=True)
    restored = dest / "runtime/data/hoikuict.db"
    query = "SELECT * FROM billing_retries ORDER BY id"
    assert rows(restored, query) == rows(runtime.main, query)
    assert rows(restored, "SELECT target_cycle_id, item_id, canceled_by, canceled_reason "
                "FROM billing_retries ORDER BY id") == [(2, None, "B", "月を訂正"), (3, 30, None, None)]
    assert rows(restored, "PRAGMA foreign_key_check") == []
    assert {(row[2], row[3]) for row in rows(restored, "PRAGMA foreign_key_list(billing_retries)")} == {
        ("billing_cycles", "target_cycle_id"), ("billing_claims", "source_claim_id"),
    }
    with pytest.raises(sqlite3.IntegrityError, match="billing_retries.source_claim_id"):
        execute(restored, "INSERT INTO billing_retries (source_claim_id, target_cycle_id, amount, created_by, created_at) "
                "VALUES (1, 2, 750, 'C', CURRENT_TIMESTAMP)")


def test_backup_before_staff_session_settings_keeps_recorded_contract(runtime):
    for table in ("staff_session_timeouts", "staff_session_policy_audits", "staff_session_policies"):
        execute(runtime.main, f'DROP TABLE "{table}"')
    assert schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)["status"] == "failed"

    previous_contract = "spec-changes-20260919"
    backup = create_backup(replace(runtime.config, schema_contract=previous_contract))
    result = verify_backup_set(backup)
    assert result["verification"]["schema"]["status"] == "ok"
    assert result["verification"]["schema"]["contract_id"] == previous_contract


HANDWRITING_TABLES = (
    "handwriting_submissions", "handwriting_shared_maps", "handwriting_layers", "handwriting_drafts",
)


def test_backup_before_handwriting_keeps_recorded_contract(runtime):
    for table in HANDWRITING_TABLES:
        execute(runtime.main, f'DROP TABLE "{table}"')
    result = schema_check(runtime.main, runtime.facility, CURRENT_CONTRACT)
    assert result["status"] == "failed"
    assert sorted(result["missing"]) == sorted(f"main.{table}" for table in HANDWRITING_TABLES)

    previous_contract = "garden-diary-workflows-20261213"
    backup = create_backup(replace(runtime.config, schema_contract=previous_contract))
    result = verify_backup_set(backup)
    assert result["verification"]["schema"]["status"] == "ok"
    assert result["verification"]["schema"]["contract_id"] == previous_contract


def test_handwriting_backup_restores_draft_layers_shared_map_and_review(runtime):
    stream = BytesIO()
    Image.new("RGB", (1600, 1132), "white").save(stream, "PNG")
    image = stream.getvalue()
    folder = runtime.storage / "document_reviews"
    folder.mkdir()
    (folder / "map.png").write_bytes(image)
    document(runtime, [{"name": "散歩マップ.png", "path": "map.png", "size": len(image)}])

    engine = create_engine(f"sqlite:///{runtime.main}")
    with Session(engine) as session:
        owner = models.User(email="author@example.invalid", display_name="架空職員")
        session.add(owner)
        session.flush()
        draft = models.HandwritingDraft(owner_id=owner.id, title="公園まで", kind="map", style="pale",
                                       width=1600, height=1132, thumbnail=image)
        session.add(draft)
        session.flush()
        for position, name in enumerate(("地図", "経路")):
            session.add(models.HandwritingLayer(draft_id=draft.id, position=position,
                                                properties={"name": name}, image=image))
        session.add(models.HandwritingSharedMap(draft_id=draft.id, title=draft.title, style=draft.style,
                                                owner_name=owner.display_name, version=draft.version, image=image))
        session.add(models.HandwritingSubmission(draft_id=draft.id, review_id=1, kind=draft.kind,
                                                 version=draft.version, style=draft.style))
        session.commit()
    engine.dispose()

    backup = create_backup(runtime.config)
    destination = runtime.root / "restored"
    prepare_restore(backup, destination, incident_ref="test-handwriting", isolated=True)
    restored = destination / "runtime/data/hoikuict.db"
    for table in (*HANDWRITING_TABLES, "document_review_requests"):
        query = f'SELECT * FROM "{table}" ORDER BY rowid'
        original = rows(runtime.main, query)
        assert original and rows(restored, query) == original
    assert (destination / "runtime/storage/document_reviews/map.png").read_bytes() == image


def test_full_roundtrip_preserves_photos_history_and_disables_schedule(runtime):
    from plan_docs.db_models import PlanDailyReflectionDeadlineRow

    add_photos(runtime)
    engine = create_engine(f"sqlite:///{runtime.main}")
    with Session(engine) as session:
        session.add(models.AttendanceContactConfirmation(
            child_id=1, target_date=utc_now().date(), status=models.AttendanceVerificationStatus.private_absent,
            method="phone", note="架空の電話連絡", recorded_by_name="検証職員",
        ))
        session.add(PlanDailyReflectionDeadlineRow(
            nursery_ref="synthetic", effective_date=utc_now().date(), deadline_time="17:00",
            revision=1, updated_by="test-operator",
        ))
        session.commit()
    engine.dispose()
    folder = runtime.storage / "document_reviews"
    folder.mkdir()
    (folder / "review.pdf").write_bytes(b"review")
    document(runtime, [{"name": "架空文書.pdf", "path": "review.pdf", "size": 6}])
    runtime.control.mkdir()
    (runtime.control / "schedule.json").write_text(json.dumps({"schema_version": 1, "enabled": True,
        "frequency": "weekly", "run_time": "03:25", "weekday": 4, "updated_by": {"name": "個人名を保存しない"}}))
    (runtime.control / "requests").mkdir()
    (runtime.control / "requests/old.json").write_text("{}")
    (runtime.control / "worker.json").write_text("{}")
    backup = create_backup(runtime.config)
    result = verify_backup_set(backup)
    assert result["format_version"] == 2
    assert result["stages"] == {"acquired": "passed", "verified": "passed", "replicated": "unconfirmed", "restored": "unconfirmed"}
    saved = json.loads((backup / "settings/backup-schedule.json").read_text())
    assert saved["enabled"] is True and "updated_by" not in saved
    before = {path.relative_to(backup): path.read_bytes() for path in backup.rglob("*") if path.is_file()}
    destination = runtime.root / "restored"
    receipt = prepare_restore(backup, destination, incident_ref="test-restore", isolated=True)
    assert receipt["status"] == "prepared" and receipt["stages"]["restored"] == "unconfirmed"
    restored = destination / "runtime/data/hoikuict.db"
    assert rows(restored, "SELECT * FROM plan_daily_reflection_deadlines") == rows(runtime.main, "SELECT * FROM plan_daily_reflection_deadlines")
    assert rows(restored, "SELECT * FROM attendance_contact_confirmations") == rows(runtime.main, "SELECT * FROM attendance_contact_confirmations")
    assert rows(restored, "SELECT sex, photo_id FROM children") == [("female", "child-photo")]
    assert rows(restored, "SELECT id, content FROM profile_photos ORDER BY id") == rows(runtime.main, "SELECT id, content FROM profile_photos ORDER BY id")
    assert rows(restored, "SELECT snapshot, changes FROM child_profile_histories") == rows(runtime.main, "SELECT snapshot, changes FROM child_profile_histories")
    control = destination / "runtime/data/backup-control"
    assert [path.name for path in control.iterdir()] == ["schedule.json"]
    assert json.loads((control / "schedule.json").read_text())["enabled"] is False
    assert (destination / "runtime/storage/document_reviews/review.pdf").read_bytes() == b"review"
    assert before == {path.relative_to(backup): path.read_bytes() for path in backup.rglob("*") if path.is_file()}
    with pytest.raises(BackupError, match="新しいdirectory"):
        prepare_restore(backup, destination, incident_ref="retry-test", isolated=True)


@pytest.mark.parametrize("attachment", [
    [{"path": "missing.pdf", "size": 2}], [{"path": "../escape.pdf", "size": 2}],
    [{"path": "C:/escape.pdf", "size": 2}], [{"path": "ok.pdf", "size": True}],
    [{"path": "ok.pdf", "size": 99}], {"path": "ok.pdf", "size": 2},
])
def test_invalid_document_attachment_fails_without_complete(runtime, attachment):
    (runtime.storage / "document_reviews").mkdir()
    (runtime.storage / "document_reviews/ok.pdf").write_bytes(b"ok")
    document(runtime, attachment)
    with pytest.raises(BackupError, match="整合性検査"):
        create_backup(runtime.config)
    assert not list(runtime.config.output_root.rglob("COMPLETE"))


@pytest.mark.parametrize("statement", [
    "UPDATE children SET photo_id='missing'",
    "UPDATE profile_photos SET content=X'00' WHERE id='child-photo'",
    "UPDATE children SET photo_id='guardian-photo'",
    "UPDATE child_profile_histories SET snapshot='{bad json}'",
])
def test_invalid_photo_references_or_image_rejected(runtime, statement):
    add_photos(runtime)
    execute(runtime.main, statement)
    with pytest.raises(BackupError, match="整合性検査"):
        create_backup(runtime.config)


@pytest.mark.parametrize("database, statement", [
    ("main", "DROP TABLE garden_diary_approvals"),
    ("main", "ALTER TABLE meeting_notes DROP COLUMN lifecycle_version"),
    ("main", "DROP TABLE attendance_contact_confirmations"),
    ("main", "DROP TABLE children"), ("main", "ALTER TABLE children DROP COLUMN sex"),
    ("facility", "DROP TABLE bunrei_facility"),
])
def test_missing_schema_rejected(runtime, database, statement):
    execute(getattr(runtime, database), statement)
    with pytest.raises(BackupError, match="schema"):
        create_backup(runtime.config)


def test_well_formed_empty_application_is_valid_but_empty_sqlite_is_not(runtime):
    execute(runtime.main, "DELETE FROM children")
    backup = create_backup(runtime.config)
    assert verify_backup_set(backup)["status"] == "ok"
    empty = runtime.main.parent / "empty.sqlite"
    with closing(sqlite3.connect(empty)):
        pass
    with pytest.raises(BackupError, match="schema"):
        create_backup(replace(runtime.config, facility_db=empty))


@pytest.mark.parametrize("change", [{"enabled": 1}, {"weekday": True}, {"run_time": "2:00"}, {"timezone": "UTC"}])
def test_invalid_schedule_is_not_silently_defaulted(runtime, change):
    runtime.control.mkdir()
    value = {"schema_version": 1, "enabled": False, "frequency": "daily", "run_time": "02:00", "weekday": 0}
    (runtime.control / "schedule.json").write_text(json.dumps({**value, **change}))
    with pytest.raises(BackupError, match="設定"):
        create_backup(runtime.config)


def test_drop_requires_approval_and_cannot_be_bypassed_by_baseline_ref(runtime):
    first = create_backup(runtime.config)
    execute(runtime.main, "DELETE FROM children")
    with pytest.raises(BackupError, match="件数減少"):
        create_backup(replace(runtime.config, baseline_ref="pretend-first-again"))
    second = create_backup(replace(runtime.config, count_change_ref="approved-deletion-test"))
    comparison = json.loads((second / "manifest.json").read_text())["count_comparison"]
    assert comparison["backup_id"] == first.name and comparison["initial"] is False
    assert verify_backup_set(second)["status"] == "ok"


@pytest.mark.parametrize("change", [{"git_sha": "0"*40}, {"app_image": "app:latest"}, {"compose_sha256": "0"*64},
                                  {"recovery_kit_ref": ""}, {"baseline_ref": ""}])
def test_unknown_provenance_and_missing_baseline_fail(runtime, change):
    with pytest.raises(BackupError):
        create_backup(replace(runtime.config, **change))


def test_capacity_check_prevents_creation(runtime, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(total=100, used=100, free=0))
    with pytest.raises(BackupError, match="空き容量"):
        create_backup(runtime.config)
    assert not list(runtime.config.output_root.rglob("COMPLETE"))


def test_legacy_read_additional_validation_and_conversion(runtime):
    add_photos(runtime)
    backup = create_backup(runtime.config)
    legacy(backup)
    before = hashlib.sha256((backup / "manifest.json").read_bytes()).hexdigest()
    basic = verify_backup_set(backup)
    assert basic["stages"]["verified"] == "unconfirmed"
    assert "application_schema_and_photos_not_verified" in basic["legacy_gaps"]
    extra = verify_backup_set(backup, contract_id=CURRENT_CONTRACT)
    assert extra["verification"]["photos"]["status"] == "ok"
    converted = convert_legacy(backup, output_root=runtime.root / "converted", contract_id=CURRENT_CONTRACT,
                               recovery_kit_ref="legacy-kit", actor_ref="operator-test", baseline_ref="legacy-baseline")
    manifest = json.loads((converted / "manifest.json").read_text())
    assert manifest["converted_from"]["manifest_sha256"] == before
    assert manifest["settings_source"] == "default"
    assert hashlib.sha256((backup / "manifest.json").read_bytes()).hexdigest() == before
    assert verify_backup_set(converted)["format_version"] == 2


@pytest.mark.parametrize("mutation", ["unknown_version", "inventory", "unhashed", "marker", "contract"])
def test_semantic_tampering_is_rejected_even_with_recomputed_checksums(runtime, mutation):
    backup = create_backup(runtime.config)
    if mutation == "unhashed":
        (backup / "extra.txt").write_text("not in manifest")
        _write_sha256sums(backup)
    elif mutation == "marker":
        (backup / "COMPLETE").write_text("other")
    else:
        def edit(value):
            if mutation == "unknown_version":
                value["format_version"] = 99
            elif mutation == "inventory":
                value["files"] = []
            else:
                value["schema_contract"]["sha256"] = "0" * 64
        rewrite_manifest(backup, edit)
    with pytest.raises(BackupError):
        verify_backup_set(backup)
    assert (backup / "COMPLETE").is_file()  # verification never rewrites a published set


def test_replication_receipts_failures_and_monitoring(runtime):
    backup = create_backup(runtime.config)
    evidence = runtime.root / "evidence"
    result = verify_backup_set(backup)
    source_hash = result["manifest_sha256"]
    for target in ("local", "offsite"):
        replicate(backup, runtime.root / target, evidence_root=evidence, destination_ref=target,
                  encryption_ref="test-encryption-audit", independence_ref="test-storage-audit")
    stages = operational_stages(backup.name, source_hash, root=evidence, required_destinations=["local", "offsite"])
    assert stages == {"replicated": "passed", "restored": "unconfirmed"}
    report = {"test_ref": "restore-test", "actor_ref": "operator-test", "rpo_seconds": 60,
              "rto_seconds": 300, "checks": {key: True for key in RESTORE_CHECKS}}
    record_restore_test(backup, evidence, report)
    assert monitor(runtime.config.output_root, evidence, facility_ref="synthetic", required_destinations=["local", "offsite"])["status"] == "ok"
    (runtime.root / "offsite" / backup.name / "db/hoikuict.db").write_bytes(b"corrupt")
    with pytest.raises(BackupError, match="複製に失敗"):
        replicate(backup, runtime.root / "offsite", evidence_root=evidence, destination_ref="offsite",
                  encryption_ref="test-encryption-audit", independence_ref="test-storage-audit")
    assert verify_backup_set(backup)["manifest_sha256"] == source_hash
    stages = operational_stages(backup.name, source_hash, root=evidence, required_destinations=["local", "offsite"])
    assert stages["replicated"] == "failed" and stages["restored"] == "passed"
    expired = monitor(runtime.config.output_root, evidence, facility_ref="synthetic", required_destinations=["local", "offsite"], now=utc_now() + timedelta(days=36))
    assert {"daily_backup_overdue", "restore_test_overdue", "replication_missing_or_failed"} <= set(expired["problems"])


def test_restore_requires_isolation_and_does_not_overwrite(runtime):
    backup = create_backup(runtime.config)
    with pytest.raises(BackupError, match="isolated"):
        prepare_restore(backup, runtime.root / "restore", incident_ref="test")
    with pytest.raises(BackupError):
        prepare_restore(backup, backup / "restore", incident_ref="test", isolated=True)


def test_final_verification_failure_never_publishes_complete(runtime, monkeypatch):
    import scripts.backup_runtime as module
    def fail(*args, **kwargs):
        raise BackupError("synthetic final verification failure")
    monkeypatch.setattr(module, "verify_backup_set", fail)
    with pytest.raises(BackupError):
        create_backup(runtime.config)
    assert not list(runtime.config.output_root.rglob("COMPLETE"))
    assert len(list(runtime.config.output_root.glob(".*.partial/FAILED.json"))) == 1


def test_before_photo_format1_remains_readable_and_convertible(runtime):
    execute(runtime.main, "DROP TABLE profile_photos")
    execute(runtime.main, "ALTER TABLE children DROP COLUMN photo_id")
    execute(runtime.main, "ALTER TABLE children DROP COLUMN sex")
    execute(runtime.main, "ALTER TABLE guardians DROP COLUMN photo_id")
    old_contract = "before-profile-photos-20260914"
    backup = create_backup(replace(runtime.config, schema_contract=old_contract))
    legacy(backup)
    assert verify_backup_set(backup, contract_id=old_contract)["verification"]["photos"]["status"] == "skipped"
    converted = convert_legacy(backup, output_root=runtime.root / "converted-old", contract_id=old_contract,
                               recovery_kit_ref="old-kit", actor_ref="operator-test", baseline_ref="old-baseline")
    assert verify_backup_set(converted)["status"] == "ok"
    with pytest.raises(BackupError, match="schema"):
        verify_backup_set(backup, contract_id=CURRENT_CONTRACT)


def test_failure_monitor_catches_missing_jobs(runtime):
    result = monitor(runtime.config.output_root, runtime.root / "evidence", facility_ref="synthetic",
                     required_destinations=["local", "offsite"], control_dir=runtime.control)
    assert result["status"] == "failed"
    assert {"verified_backup_missing", "worker_offline", "restore_test_overdue"} <= set(result["problems"])


def test_both_restore_paths_revoke_kiosk_access_and_cancel_only_pending_deliveries(runtime):
    from fastapi import HTTPException
    from class_kiosk.models import (
        KioskAccount, KioskDelivery, KioskDevice, KioskEnrollment, KioskSubscription,
    )
    from class_kiosk.security import authenticate, digest, enroll
    from restore_data import RestorePaths, invalidate, prepare_copy
    from time_utils import ensure_utc

    now = utc_now()
    until = now + timedelta(minutes=10)
    engine = create_engine(runtime.config.database_url)
    with Session(engine) as session:
        session.add(KioskAccount(id=1, classroom_id=1))
        session.flush()
        session.add(KioskDevice(id=1, account_id=1, name="架空端末", token_hash=digest("test-device")))
        session.flush()
        for i, code in enumerate(("PENDING", "USED"), 1):
            session.add(KioskEnrollment(id=i, account_id=1, name=code, created_by="test", code_hash=digest(code),
                                        expires_at=until, used_at=now if i == 2 else None))
        session.add(KioskSubscription(device_id=1, endpoint="https://push.example.invalid/test",
                                      p256dh_key="synthetic", auth_key="synthetic"))
        for state in ("queued", "accepted", "failed"):
            session.add(KioskDelivery(device_id=1, event_key=state, expires_at=until, state=state))
        session.commit()
        assert authenticate(session, digest("test-device")).device_id == 1
    engine.dispose()
    backup = create_backup(runtime.config)
    source = backup / "db/hoikuict.db"
    original = source.read_bytes()
    # The administrator revoked the device after the snapshot.
    execute(runtime.main, "UPDATE class_kiosk_devices SET active=0")
    execute(runtime.main, "UPDATE class_kiosk_subscriptions SET active=0")
    execute(runtime.main, "UPDATE class_kiosk_deliveries SET state='cancelled' WHERE state='queued'")
    paths = RestorePaths(runtime.main.parent, runtime.storage, backup.parent, runtime.root / "staging")
    app = prepare_copy(paths, backup.name, "kiosk-app") / "data/hoikuict.db"
    cli = runtime.root / "kiosk-cli"
    receipt = prepare_restore(backup, cli, incident_ref="kiosk-cli", isolated=True)
    keys = ("kiosk_devices", "kiosk_enrollments", "kiosk_subscriptions", "kiosk_deliveries")
    assert all(receipt["invalidated"][key] == 1 for key in keys)
    for database in (app, cli / "runtime/data/hoikuict.db"):
        restored = create_engine(f"sqlite:///{database}")
        with Session(restored) as session:
            with pytest.raises(HTTPException) as auth:
                authenticate(session, digest("test-device"))
            assert auth.value.status_code == 401
            with pytest.raises(HTTPException) as registration:
                enroll(session, "PENDING", "test")
            assert registration.value.status_code == 400
            pending = session.get(KioskEnrollment, 1)
            assert pending.used_at is None and ensure_utc(pending.expires_at) <= utc_now()
            assert ensure_utc(session.get(KioskEnrollment, 2).used_at) == now
            assert session.get(KioskAccount, 1).active
            assert not session.get(KioskSubscription, 1).active
        restored.dispose()
        assert dict(rows(database, "SELECT event_key,state FROM class_kiosk_deliveries")) == {
            "queued": "cancelled", "accepted": "accepted", "failed": "failed",
        }
        counts = invalidate(database, "kiosk-repeat")
        assert all(counts[key] == 0 for key in keys)
        assert rows(database, "PRAGMA foreign_key_check") == []
    assert source.read_bytes() == original
    assert rows(runtime.main, "SELECT active FROM class_kiosk_devices") == [(0,)]


def test_both_restore_paths_cancel_open_named_qrs_and_clear_secrets(runtime):
    from restore_data import RestorePaths, invalidate, prepare_copy

    engine = create_engine(runtime.config.database_url)
    with Session(engine) as session:
        email = "guardian@example.invalid"
        session.add(models.ParentAccount(id=1, family_id=1, display_name="架空保護者", email=email))
        session.flush()
        for state in ("pending_review", "invited"):
            registration = models.ParentRegistrationRequest(
                parent_account_id=1, email_normalized_snapshot=email, status=state,
            )
            session.add(registration)
            session.flush()
            paper = models.ParentNamedQR(registration_id=registration.id, token_hash=f"test-{state}")
            if state == "pending_review":
                session.add(models.ParentTestRegistration(
                    parent_account_id=1, family_id=1, child_id=1, guardian_order=1,
                    identity_stamp="a" * 64, reset_count=2, reset_at=utc_now(),
                    current_registration_id=registration.id,
                ))
            if state == "invited":
                delivery = models.ParentMailDelivery(
                    parent_account_id=1, registration_request_id=registration.id,
                    message_type="named_qr_code", recipient=email, subject="架空", body="test mail",
                )
                session.add(delivery)
                paper.delivery_id = delivery.id
                paper.protected_token = "test-paper"
                paper.protected_code = "test-code"
            session.add(paper)
        session.commit()
    engine.dispose()

    backup = create_backup(runtime.config)
    source = backup / "db/hoikuict.db"
    original = source.read_bytes()
    paths = RestorePaths(runtime.main.parent, runtime.storage, backup.parent, runtime.root / "staging")
    app = prepare_copy(paths, backup.name, "named-qr-app") / "data/hoikuict.db"
    # Keep the pending rehearsal isolated from normal approvals after recovery.
    designation = rows(runtime.main, "SELECT * FROM parent_test_registrations")
    assert len(designation) == 1
    cli = runtime.root / "named-qr-cli"
    receipt = prepare_restore(backup, cli, incident_ref="named-qr-cli", isolated=True)
    keys = ("named_qr_invitations", "named_qr_secrets", "parent_mail")
    assert all(receipt["invalidated"][key] == 1 for key in keys)
    for database in (app, cli / "runtime/data/hoikuict.db"):
        assert rows(database, "SELECT status FROM parent_registration_requests ORDER BY status") == [
            ("cancelled",), ("pending_review",),
        ]
        assert rows(database, "SELECT protected_token,protected_code FROM parent_named_qrs") == [(None, None)] * 2
        assert rows(database, "SELECT * FROM parent_test_registrations") == designation
        assert rows(database, "SELECT status,body FROM parent_mail_deliveries") == [("cancelled", "")]
        counts = invalidate(database, "named-qr-repeat")
        assert all(counts[key] == 0 for key in keys)
        assert rows(database, "PRAGMA foreign_key_check") == []
    assert source.read_bytes() == original
    assert rows(runtime.main, "SELECT protected_token,protected_code FROM parent_named_qrs WHERE token_hash='test-invited'") == [
        ("test-paper", "test-code"),
    ]


def test_recovery_revokes_old_grants_cancels_mail_and_push_and_allows_fresh_login(runtime, monkeypatch):
    from local_auth import (AuthenticationFailed, authenticate_staff, get_staff_activation_details,
                            hash_password, resolve_staff_session)
    from parent_auth import resolve_parent_session
    monkeypatch.setenv("HOIKUICT_ENV", "development")
    monkeypatch.setenv("HOIKUICT_LOGIN_THROTTLE_HMAC_KEY", "synthetic-test-key-" + "z" * 40)
    engine = create_engine(f"sqlite:///{runtime.main}")
    password = "Synthetic-recovery-password-42"
    expiry = utc_now() + timedelta(days=1)
    digest = lambda token: hashlib.sha256(token.encode()).hexdigest()
    with Session(engine) as session:
        user = models.User(email="staff@example.invalid", display_name="架空職員")
        parent = models.ParentAccount(id=1, family_id=1, display_name="架空保護者", email="parent@example.invalid")
        session.add(user)
        session.add(parent)
        session.commit()
        credential = models.PasswordCredential(principal_type="staff", staff_user_id=user.id,
                        login_id="recovery-staff", login_id_normalized="recovery-staff", password_hash=hash_password(password))
        parent_credential = models.PasswordCredential(principal_type="parent", parent_account_id=1,
                        login_id="parent@example.invalid", login_id_normalized="parent@example.invalid", password_hash=hash_password(password))
        session.add(credential)
        session.add(parent_credential)
        session.commit()
        for token, principal, target in (("old-staff-session", "staff", credential), ("old-parent-session", "parent", parent_credential)):
            session.add(models.AuthSession(token_hash=digest(token), principal_type=principal, credential_id=target.id,
                        staff_user_id=user.id if principal == "staff" else None,
                        parent_account_id=1 if principal == "parent" else None,
                        credential_version=1, idle_expires_at=expiry, absolute_expires_at=expiry))
        session.add(models.CredentialActionToken(token_hash=digest("ABCD1234"), credential_id=credential.id, action="activate", expires_at=expiry))
        session.add(models.StaffPasswordRecovery(token_hash=digest("old-recovery"), staff_user_id=user.id,
                    credential_id=credential.id, credential_version=1, recipient=user.email, expires_at=expiry))
        registration = models.ParentRegistrationRequest(parent_account_id=1, email_normalized_snapshot=parent.email,
                        invitation_token_hash=digest("old-invite"), invitation_expires_at=expiry,
                        completion_token_hash=digest("old-complete"), completion_expires_at=expiry)
        session.add(registration)
        session.commit()
        session.add(models.ParentRegistrationSession(token_hash=digest("old-registration"), parent_account_id=1,
                    registration_request_id=registration.id, purpose="invitation", expires_at=expiry))
        session.add(models.ParentMailDelivery(parent_account_id=1, message_type="invitation", recipient=parent.email,
                    subject="架空", body="old invitation payload", status="pending"))
        session.add(models.StaffMailDelivery(staff_user_id=user.id, message_type="recovery", recipient=user.email,
                    subject="架空", body="old recovery payload", status="processing", expires_at=expiry))
        notification = models.ParentNotification(parent_account_id=1, kind=next(iter(models.ParentNotificationKind)),
                        title="架空", body="架空", source_type="test", source_id="1")
        subscription = models.ParentPushSubscription(parent_account_id=1, endpoint="https://push.example.invalid/1",
                        endpoint_hash=digest("endpoint"), p256dh_key="synthetic", auth_key="synthetic", environment="development")
        session.add(notification)
        session.add(subscription)
        session.commit()
        delivery = models.ParentNotificationDelivery(notification_id=notification.id, channel=models.NotificationDeliveryChannel.push)
        session.add(delivery)
        session.commit()
        session.add(models.ParentPushDeliveryTarget(delivery_id=delivery.id, subscription_id=subscription.id,
                    status=models.ParentPushDeliveryTargetStatus.retry_wait, shown_receipt_token_hash=digest("old-receipt")))
        session.commit()
        assert resolve_staff_session(session, "old-staff-session") is not None
        assert resolve_parent_session(session, "old-parent-session") is not None
    engine.dispose()
    backup = create_backup(runtime.config)
    destination = runtime.root / "auth-restore"
    receipt = prepare_restore(backup, destination, incident_ref="restore-auth-test", isolated=True)
    assert receipt["invalidated"]["sessions"] == 2
    database = destination / "runtime/data/hoikuict.db"
    assert rows(database, "SELECT status,body FROM parent_mail_deliveries") == [("cancelled", "")]
    assert rows(database, "SELECT status,body FROM staff_mail_deliveries") == [("cancelled", "")]
    assert rows(database, "SELECT status,shown_receipt_token_hash FROM parent_push_delivery_targets") == [("suppressed", None)]
    assert rows(database, "SELECT status FROM parent_notification_deliveries") == [("suppressed",)]
    assert rows(database, "SELECT invitation_token_hash,completion_token_hash FROM parent_registration_requests") == [(None, None)]
    assert all(row[0] is not None for row in rows(database, "SELECT consumed_at FROM parent_registration_sessions"))
    assert all(row[0] is not None for row in rows(database, "SELECT consumed_at FROM staff_password_recoveries"))
    restored_engine = create_engine(f"sqlite:///{database}")
    with Session(restored_engine) as session:
        assert resolve_staff_session(session, "old-staff-session") is None
        assert resolve_parent_session(session, "old-parent-session") is None
        with pytest.raises(AuthenticationFailed):
            get_staff_activation_details(session, activation_code="ABCD1234")
        login = authenticate_staff(session, login_id="recovery-staff", password=password)
        assert resolve_staff_session(session, login.session_token) is not None
    restored_engine.dispose()
    assert rows(runtime.main, "SELECT revoked_at FROM auth_sessions") == [(None,), (None,)]
