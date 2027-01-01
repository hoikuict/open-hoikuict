"""Legacy backups gain only the exact named QR table and indexes, on a copy."""
import shutil
from contextlib import closing
import sqlite3

from restore_data import schema, schema_compatible
from restore_family_archive import upgrade_copy
from test_backup_support import full_databases


def test_old_backup_gets_empty_qr_table_on_copy_only(tmp_path):
    legacy, current, staged = [tmp_path / name for name in ("old.db", "new.db", "staged.db")]
    full_databases(current, tmp_path / "facility.sqlite")
    shutil.copyfile(current, legacy)
    with closing(sqlite3.connect(legacy)) as db:
        db.execute("DROP TABLE parent_named_qrs")
        children = db.execute("SELECT * FROM children").fetchall()
        assert children
    before = legacy.read_bytes()
    assert schema_compatible(legacy, current)
    assert not schema_compatible(current, legacy)
    shutil.copyfile(legacy, staged)
    for _ in range(2):
        upgrade_copy(staged, schema(current))
    assert schema(staged) == schema(current)
    with closing(sqlite3.connect(staged)) as db:
        assert db.execute("SELECT * FROM children").fetchall() == children
        assert not db.execute("SELECT * FROM parent_named_qrs").fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        db.execute("DROP INDEX ix_parent_named_qrs_token_hash")
    assert not schema_compatible(staged, current)
    assert legacy.read_bytes() == before
