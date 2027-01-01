"""Restore between installations upgraded from November and fresh installations."""
from contextlib import closing
import shutil
import sqlite3

import pytest
from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.schema import CreateTable
from sqlmodel import create_engine

import database
from models import MeetingNote
from plan_docs.db_models import PlanDocumentAction
from restore_data import file_hash, schema, schema_compatible
from restore_family_archive import compatible, upgrade_copy


@pytest.fixture
def layouts(tmp_path, monkeypatch):
    upgraded, fresh = tmp_path / "upgraded.db", tmp_path / "fresh.db"
    for path in (upgraded, fresh):
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE families (id INTEGER PRIMARY KEY);
                CREATE TABLE plan_documents (id INTEGER PRIMARY KEY);
                CREATE TABLE plan_revisions (id INTEGER PRIMARY KEY);
                INSERT INTO plan_documents VALUES (1);
                INSERT INTO plan_revisions VALUES (2);
            """)
            if path == fresh:
                for model in (MeetingNote, PlanDocumentAction):
                    db.execute(str(CreateTable(model.__table__).compile(dialect=dialect())))
            else:
                db.executescript("""
                    CREATE TABLE meeting_notes (
                        id INTEGER NOT NULL, title VARCHAR NOT NULL, content BLOB, search_text VARCHAR,
                        created_by VARCHAR, updated_by VARCHAR, created_at DATETIME NOT NULL,
                        updated_at DATETIME NOT NULL, PRIMARY KEY (id));
                    CREATE TABLE plan_document_actions (
                        id INTEGER NOT NULL, document_id INTEGER NOT NULL, document_type VARCHAR NOT NULL,
                        action VARCHAR NOT NULL, comment VARCHAR, actor_ref VARCHAR NOT NULL, actor_name VARCHAR,
                        created_at DATETIME NOT NULL, PRIMARY KEY (id),
                        FOREIGN KEY(document_id) REFERENCES plan_documents (id));
                    INSERT INTO meeting_notes (id, title, content, created_at, updated_at)
                        VALUES (1, '例', x'0102', '2026-11-01', '2026-11-02');
                    INSERT INTO plan_document_actions (id, document_id, document_type, action, actor_ref, created_at)
                        VALUES (1, 1, 'daily', 'approved', 'test', '2026-11-01');
                """)
    assert not schema_compatible(upgraded, fresh)
    engine = create_engine(f"sqlite:///{upgraded}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        database._migrate_add_meeting_note_columns()
        database._migrate_plan_document_action_columns()
    finally:
        engine.dispose()
    with closing(sqlite3.connect(fresh)) as db, db:
        db.execute("""INSERT INTO meeting_notes
            (id, title, content, created_at, updated_at, lifecycle_status, lifecycle_version)
            VALUES (1, '例', x'0102', '2026-12-01', '2026-12-02', 'archived', 3)""")
        db.execute("""INSERT INTO plan_document_actions
            (id, document_id, document_type, action, actor_ref, revision_id, created_at)
            VALUES (1, 1, 'daily', 'approved', 'test', 2, '2026-12-01')""")
    return upgraded, fresh


def test_restore_between_known_layouts_in_both_directions(layouts, tmp_path):
    upgraded, fresh = layouts
    for source, target in ((upgraded, fresh), (fresh, upgraded)):
        assert schema_compatible(source, target)
        original = file_hash(source)
        copy = tmp_path / ("copy-" + source.name)
        shutil.copyfile(source, copy)
        for _ in range(2):
            upgrade_copy(copy, schema(target))
        assert file_hash(source) == original
        with closing(sqlite3.connect(copy)) as db:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            note = db.execute("SELECT title,content,lifecycle_status,lifecycle_version FROM meeting_notes").fetchone()
            action = db.execute("SELECT action,revision_id FROM plan_document_actions").fetchone()
            assert note == ("例", b"\x01\x02", *(("active", 0) if source == upgraded else ("archived", 3)))
            assert action == ("approved", None if source == upgraded else 2)


@pytest.mark.parametrize("before,after", [
    ("DEFAULT 'active'", "DEFAULT 'archived'"),
    ("DEFAULT 0", "DEFAULT 1"),
    ("lifecycle_version INTEGER NOT NULL", "lifecycle_version INTEGER"),
    ("REFERENCES plan_revisions(id)", ""),
    ("REFERENCES plan_revisions(id)", "REFERENCES plan_documents(id)"),
    ("revision_id INTEGER", "other TEXT, revision_id INTEGER"),
])
def test_restore_rejects_unknown_workflow_definitions(layouts, before, after):
    upgraded, fresh = map(schema, layouts)
    modified = [(*row[:3], row[3].replace(before, after)) for row in upgraded]
    assert modified != upgraded
    assert not compatible(modified, fresh)
    assert not compatible(fresh, modified)
