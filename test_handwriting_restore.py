"""The handwriting restore migration may add only the complete approved schema."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from sqlmodel import SQLModel, create_engine

from models import HandwritingDraft, HandwritingLayer, HandwritingSharedMap, HandwritingSubmission
from restore_data import schema, schema_compatible
from restore_family_archive import upgrade_copy


TABLES = (HandwritingDraft, HandwritingLayer, HandwritingSharedMap, HandwritingSubmission)


class HandwritingRestoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.old = self.root / "old.db"
        self.current = self.root / "current.db"
        with closing(sqlite3.connect(self.old)) as db:
            db.executescript("""
                CREATE TABLE families (id INTEGER PRIMARY KEY);
                CREATE TABLE users (id CHAR(32) PRIMARY KEY);
                CREATE TABLE document_review_requests (id INTEGER PRIMARY KEY, title TEXT);
                INSERT INTO document_review_requests VALUES (1, '以前の確認依頼');
            """)
        shutil.copyfile(self.old, self.current)
        engine = create_engine(f"sqlite:///{self.current}")
        try:
            SQLModel.metadata.create_all(engine, tables=[model.__table__ for model in TABLES])
        finally:
            engine.dispose()

    def test_upgrade_only_the_staged_copy_and_preserve_existing_rows(self):
        before = self.old.read_bytes(), self.current.read_bytes()
        self.assertTrue(schema_compatible(self.old, self.current))
        self.assertFalse(schema_compatible(self.current, self.old))
        staged = self.root / "staged.db"
        shutil.copyfile(self.old, staged)
        for _ in range(2):
            upgrade_copy(staged, schema(self.current))
        self.assertEqual(schema(staged), schema(self.current))
        with closing(sqlite3.connect(staged)) as db:
            self.assertEqual(db.execute("SELECT * FROM document_review_requests").fetchall(),
                             [(1, "以前の確認依頼")])
            for model in TABLES:
                self.assertEqual(db.execute("SELECT count(*) FROM " + model.__tablename__).fetchone(), (0,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual((self.old.read_bytes(), self.current.read_bytes()), before)

    def test_reject_incomplete_or_modified_tables_and_indexes(self):
        changed = self.root / "changed.db"
        for sql in (
            "DROP TABLE handwriting_drafts",
            "DROP TABLE handwriting_layers",
            "DROP TABLE handwriting_shared_maps",
            "DROP TABLE handwriting_submissions",
            "DROP INDEX ix_handwriting_drafts_owner_id",
            "DROP INDEX ix_handwriting_submissions_draft_id",
            "DROP INDEX ix_handwriting_drafts_owner_id; "
            "CREATE INDEX ix_handwriting_drafts_owner_id ON handwriting_drafts(title)",
            "ALTER TABLE handwriting_layers ADD COLUMN extra TEXT",
            "CREATE INDEX extra ON handwriting_shared_maps(title)",
            "ALTER TABLE users ADD COLUMN unrelated TEXT",
            "CREATE TABLE unrelated (id INTEGER PRIMARY KEY)",
        ):
            with self.subTest(sql=sql):
                shutil.copyfile(self.current, changed)
                with closing(sqlite3.connect(changed)) as db:
                    db.executescript(sql)
                self.assertFalse(schema_compatible(self.old, changed))
                self.assertFalse(schema_compatible(changed, self.current))
                staged = self.root / "refused.db"
                shutil.copyfile(self.old, staged)
                with self.assertRaises(ValueError):
                    upgrade_copy(staged, schema(changed))
                self.assertEqual(staged.read_bytes(), self.old.read_bytes())
