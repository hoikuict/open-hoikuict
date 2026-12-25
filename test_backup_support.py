"""Synthetic application DBs shared by backup/recovery tests (no live initialization)."""
from contextlib import closing
from datetime import date
from pathlib import Path
import re
import sqlite3

from sqlmodel import SQLModel, Session, create_engine


def make_pre_debit_contract_fixture(main_db: Path):
    """Rebuild only an empty synthetic export table without its new table-level FK."""
    with closing(sqlite3.connect(main_db)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM zengin_exports").fetchone() == (0,)
        db.execute("BEGIN")
        db.execute("DROP TABLE billing_retries")
        db.execute("DROP TABLE billing_setting_change_logs")
        for table, column in (("billing_settings", "verified_at"),
                              ("billing_settings", "verified_by"),
                              ("billing_settings", "verification_digest"),
                              ("billing_settings", "contract_config"),
                              ("billing_cycles", "bank_review_required"),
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
    import child_records.models  # noqa: F401
    import class_kiosk.models  # noqa: F401
    import plan_docs.db_models  # noqa: F401
    from plan_docs.services.bunrei import _ensure_facility_table

    main_db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{main_db}")
    SQLModel.metadata.create_all(engine)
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
