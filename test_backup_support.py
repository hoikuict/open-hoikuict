"""Synthetic application DBs shared by backup/recovery tests (no live initialization)."""
from contextlib import closing
from datetime import date
import os
from pathlib import Path
import re
import sqlite3
import tempfile

import pytest
from sqlmodel import SQLModel, Session, create_engine


def backup_temp_directory():
    # Leave room for backup IDs, attachment paths and restore job IDs on
    # Windows runners with long user-profile and sandbox directory names.
    parent = None
    if os.name == "nt" and len(tempfile.gettempdir().encode("utf-16-le")) // 2 > 110:
        parent = Path(__file__).resolve().parent / "tmp"
        parent.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=parent, prefix="backup#")


@pytest.fixture(name="backup_tmp_path")
def backup_directory():
    with backup_temp_directory() as directory:
        yield Path(directory)


def load_backup_models() -> None:
    """Register the same tables as database.create_db_and_tables in isolated fixtures."""
    import models  # noqa: F401
    import garden_diary_models  # noqa: F401
    import class_kiosk.models  # noqa: F401
    import child_records.models  # noqa: F401
    import plan_docs.db_models  # noqa: F401
    if os.getenv("HOIKUICT_PRIVATE_EXTENSIONS_ENABLED") == "1":
        from private_extensions.schema import models as private_models
        private_models()


def create_backup_schema(engine) -> None:
    load_backup_models()
    # Create all tables and indexes in one transaction on file-backed SQLite.
    with engine.begin() as connection:
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN")
        SQLModel.metadata.create_all(connection)


def make_pre_debit_contract_fixture(main_db: Path):
    """Rebuild only an empty synthetic export table without its new table-level FK."""
    with closing(sqlite3.connect(main_db)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM zengin_exports").fetchone() == (0,)
        db.execute("BEGIN")
        db.execute("DROP TABLE billing_retries")
        for table, column in (("billing_settings", "contract_config"),
                              ("family_billing_profiles", "debit_contracts"),
                              ("billing_claims", "bank_review_required")):
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        ddl, *indexes = [row[0] for row in db.execute(
            "SELECT sql FROM sqlite_schema WHERE tbl_name='zengin_exports' AND sql IS NOT NULL "
            "ORDER BY type DESC"
        )]
        # SQLite cannot DROP COLUMN when the column occurs in a table-level constraint.
        ddl, changes = re.subn(
            r"\s*(?:contract_id INTEGER|result_file_hash VARCHAR\(64\)|"
            r"FOREIGN KEY\(contract_id\) REFERENCES billing_settings \(id\)),", "", ddl
        )
        assert changes == 3
        db.execute("DROP TABLE zengin_exports")
        db.execute(ddl)
        for sql in indexes:
            db.execute(sql)


def full_databases(main_db: Path, facility_db: Path, *, attachments=False, child=True):
    import models
    from plan_docs.services.bunrei import _ensure_facility_table

    main_db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{main_db}")
    create_backup_schema(engine)
    with Session(engine) as session:
        if child:
            session.add(models.Family(id=1, family_name="架空家族"))
            session.add(models.Classroom(id=1, name="架空組", age=1))
            session.commit()
            session.add(models.Child(id=1, family_id=1, classroom_id=1,
                                     last_name="架空", first_name="園児", last_name_kana="カクウ",
                                     first_name_kana="エンジ", birth_date=date(2023, 1, 1),
                                     enrollment_date=date(2026, 4, 1)))
        if attachments:
            session.add(models.Notice(id=1, title="架空", body="架空"))
            session.add(models.Message(id=1, room_id=1, author_name="架空", body="架空"))
            session.commit()
            session.add(models.NoticeAttachment(notice_id=1, storage_path="notice.pdf",
                                                original_filename="notice.pdf", content_type="application/pdf",
                                                file_size=len(b"notice-pdf")))
            session.add(models.MessageAttachment(message_id=1, storage_path="message.png",
                                                 original_filename="message.png", file_size=len(b"message-image")))
        session.commit()
    engine.dispose()
    with closing(sqlite3.connect(facility_db)) as connection:
        _ensure_facility_table(connection)
        connection.commit()
