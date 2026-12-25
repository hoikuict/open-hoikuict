"""Recognize the approved additive archive, plan, fee and billing migrations."""

from contextlib import closing
import re
import sqlite3

from sqlalchemy.dialects.sqlite import dialect
from sqlalchemy.schema import CreateIndex, CreateTable

from models import FamilyArchiveLog, GuardianHoursAudit, GuardianHoursSetting

SPEC_COLUMNS = {
    "daily_contact_replies": {"pending_draft": "JSON"},
    "attendance_verification_histories": {
        "reason": "VARCHAR", "previous_status": "VARCHAR", "actor_user_id": "CHAR(32)",
    },
}
SHARING_COLUMNS = {"child_observation_logs": {"visibility": "VARCHAR", "shared_staff_ids": "JSON"}}
WEEKLY_COLUMNS = {"weekly_sheet": "JSON", "weekly_sheet_key": "VARCHAR"}
WEEKLY_INDEXES = {
    "uq_weekly_sheet_key": "CREATE UNIQUE INDEX uq_weekly_sheet_key ON plan_documents(weekly_sheet_key) WHERE weekly_sheet_key IS NOT NULL",
    "ix_plan_documents_weekly_sheet_key": "CREATE UNIQUE INDEX ix_plan_documents_weekly_sheet_key ON plan_documents (weekly_sheet_key)",
}
MONTHLY_COLUMNS = {"monthly_sheet": "JSON", "monthly_sheet_key": "VARCHAR"}
MONTHLY_INDEXES = {
    "uq_monthly_sheet_key": "CREATE UNIQUE INDEX uq_monthly_sheet_key ON plan_documents(monthly_sheet_key) WHERE monthly_sheet_key IS NOT NULL",
    "ix_plan_documents_monthly_sheet_key": "CREATE UNIQUE INDEX ix_plan_documents_monthly_sheet_key ON plan_documents (monthly_sheet_key)",
}
ANNUAL_COLUMNS = {"annual_sheet": "JSON", "annual_sheet_key": "VARCHAR"}
ANNUAL_INDEXES = {
    "uq_annual_sheet_key": "CREATE UNIQUE INDEX uq_annual_sheet_key ON plan_documents(annual_sheet_key) WHERE annual_sheet_key IS NOT NULL",
    "ix_plan_documents_annual_sheet_key": "CREATE UNIQUE INDEX ix_plan_documents_annual_sheet_key ON plan_documents (annual_sheet_key)",
}
FEE_COLUMNS = {
    "extended_care_fee_rules": {"fee_bands_json": "TEXT"},
    "extended_care_charges": {"fee_breakdown_json": "TEXT"},
}
BANK_COLUMNS = {
    "billing_settings": {
        "verified_at": "DATETIME", "verified_by": "VARCHAR",
        "verification_digest": "VARCHAR(64)", "contract_config": "JSON",
    },
    "billing_cycles": {"bank_review_required": "BOOLEAN NOT NULL DEFAULT 0"},
    "family_billing_profiles": {"debit_contracts": "JSON"},
    "billing_claims": {"bank_review_required": "BOOLEAN DEFAULT 0 NOT NULL"},
    "zengin_exports": {"contract_id": "INTEGER REFERENCES billing_settings(id)", "result_file_hash": "VARCHAR(64)"},
}


def _tokens(sql):
    # Whitespace outside literals is immaterial. Preserve literal contents and constraints.
    return re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\w+|[^\s]", sql or "")


def _archive_schema():
    table = FamilyArchiveLog.__table__
    statements = [str(CreateTable(table).compile(dialect=dialect()))]
    statements.extend(
        str(CreateIndex(index).compile(dialect=dialect())) for index in table.indexes
    )
    with closing(sqlite3.connect(":memory:")) as connection:
        for statement in statements:
            connection.execute(statement)
        rows = connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall()
    rows.append(
        (
            "index",
            "ix_families_archived_at",
            "families",
            "CREATE INDEX ix_families_archived_at ON families (archived_at)",
        )
    )
    return {row[:3]: _tokens(row[3]) for row in rows}


def _archive_project(rows):
    expected = _archive_schema()
    additions = {row[:3]: _tokens(row[3]) for row in rows if row[:3] in expected}
    family = next(
        (row for row in rows if row[:3] == ("table", "families", "families")), None
    )
    if family is None:
        return None
    tokens = _tokens(family[3])
    archived = "archived_at" in tokens
    if archived:
        if additions != expected:
            return None
        index = tokens.index("archived_at")
        # Only this nullable column without defaults or constraints is supported.
        if tokens[index : index + 2] != ["archived_at", "DATETIME"]:
            return None
        if tokens[index + 2] == ",":
            del tokens[index : index + 3]
        elif tokens[index + 2] == ")" and tokens[index - 1] == ",":
            del tokens[index - 1 : index + 2]
        else:
            return None
    elif additions:
        return None
    remaining = {
        row[:3]: (tokens if row == family else row[3])
        for row in rows
        if row[:3] not in expected
    }
    return remaining, archived


def _spec_schema():
    with closing(sqlite3.connect(":memory:")) as connection:
        for model in (GuardianHoursSetting, GuardianHoursAudit):
            connection.execute(str(CreateTable(model.__table__).compile(dialect=dialect())))
        return {
            row[:3]: _tokens(row[3]) for row in connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
            )
        }


def _sharing_project(rows):
    normalized, found = [], set()
    for row in rows:
        if row[0] != "table" or row[1] not in SHARING_COLUMNS:
            normalized.append(row)
            continue
        tokens = _tokens(row[3])
        for name, kind in SHARING_COLUMNS[row[1]].items():
            if name not in tokens:
                continue
            index = tokens.index(name)
            end = index + 2
            if tokens.count(name) != 1 or tokens[index:end] != [name, kind] or end >= len(tokens):
                return None
            if tokens[end] == ",":
                del tokens[index:end + 1]
            elif tokens[end] == ")" and tokens[index - 1] == ",":
                del tokens[index - 1:end]
            else:
                return None
            found.add(name)
        normalized.append((*row[:3], " ".join(tokens)))
    if found and found != set(SHARING_COLUMNS["child_observation_logs"]):
        return None
    return normalized, bool(found)


def _monthly_project(rows):
    return _sheet_project(rows, MONTHLY_COLUMNS, MONTHLY_INDEXES)


def _sheet_project(rows, columns, approved_indexes):
    """Accept exactly the nullable sheet columns and approved uniqueness indexes."""
    normalized, found, indexes = [], set(), set()
    for row in rows:
        if row[0] == "index" and row[1] in approved_indexes:
            if row[2] != "plan_documents" or _tokens(row[3]) != _tokens(approved_indexes[row[1]]):
                return None
            indexes.add(row[1])
            continue
        if row[:3] != ("table", "plan_documents", "plan_documents"):
            normalized.append(row)
            continue
        tokens = _tokens(row[3])
        for name, kind in columns.items():
            if name not in tokens:
                continue
            index = tokens.index(name)
            end = index + 2
            if tokens.count(name) != 1 or tokens[index:end] != [name, kind] or end >= len(tokens):
                return None
            if tokens[end] == ",":
                del tokens[index:end + 1]
            elif tokens[end] == ")" and tokens[index - 1] == ",":
                del tokens[index - 1:end]
            else:
                return None
            found.add(name)
        normalized.append((*row[:3], " ".join(tokens)))
    if found or indexes:
        if found != set(columns) or not indexes:
            return None
    return normalized, bool(found)


def _fee_project(rows):
    """Recognize exactly both nullable fields; preserve all unrelated schema."""
    normalized, found = [], set()
    for row in rows:
        if row[0] != "table" or row[1] not in FEE_COLUMNS:
            normalized.append(row)
            continue
        tokens = _tokens(row[3])
        for name in FEE_COLUMNS[row[1]]:
            if name not in tokens:
                continue
            index = tokens.index(name)
            end = index + 2
            # SQLModel creates VARCHAR, while the production migration adds TEXT.
            # Defaults, constraints, length limits and other types stay unsupported.
            if tokens.count(name) != 1 or end >= len(tokens) or tokens[index + 1] not in {"TEXT", "VARCHAR"}:
                return None
            if tokens[end] == ",":
                del tokens[index:end + 1]
            elif tokens[end] == ")" and tokens[index - 1] == ",":
                del tokens[index - 1:end]
            else:
                return None
            found.add((row[1], name))
        normalized.append((*row[:3], " ".join(tokens)))
    expected = {(table, name) for table, fields in FEE_COLUMNS.items() for name in fields}
    if found and found != expected:
        return None
    return normalized, bool(found)


def _billing_retry_schema():
    from models import BillingRetry
    return _indexed_schema((BillingRetry,))


def _bank_log_schema():
    from models import BillingSettingChangeLog
    return _indexed_schema((BillingSettingChangeLog,))


def _bank_project(rows):
    """The public upgrade adds all nine billing fields and the complete audit table together."""
    logs = {row[:3]: _tokens(row[3]) for row in rows if row[2] == "billing_setting_change_logs"}
    if logs and logs != _bank_log_schema():
        return None
    normalized, found = [], set()
    for row in rows:
        if row[:3] in logs:
            continue
        if row[0] != "table" or row[1] not in BANK_COLUMNS:
            normalized.append(row)
            continue
        tokens = _tokens(row[3])
        for name, kind in BANK_COLUMNS[row[1]].items():
            if name not in tokens:
                continue
            # create_all emits a table-level FK; SQLite ADD COLUMN uses an inline FK.
            if name == "contract_id" and tokens.count(name) == 2:
                fk = _tokens(", FOREIGN KEY(contract_id) REFERENCES billing_settings(id)")
                second = tokens.index(name, tokens.index(name) + 1)
                start = second - fk.index(name)
                end = start + len(fk)
                if (tokens[start:end] != fk or end >= len(tokens)
                        or tokens[end] not in {",", ")"}):
                    return None
                del tokens[start:end]
                kind = "INTEGER"
            index = tokens.index(name)
            declaration = [name, *_tokens(kind)]
            # create_all uses an ORM default, ALTER TABLE needs a database default.
            if (row[1] == "billing_cycles" and name == "bank_review_required"
                    and tokens[index:index + len(declaration)] != declaration):
                declaration = [name, "BOOLEAN", "NOT", "NULL"]
            end = index + len(declaration)
            if tokens.count(name) != 1 or tokens[index:end] != declaration or end >= len(tokens):
                return None
            if tokens[end] == ",":
                del tokens[index:end + 1]
            elif tokens[end] == ")" and tokens[index - 1] == ",":
                del tokens[index - 1:end]
            else:
                return None
            found.add((row[1], name))
        normalized.append((*row[:3], " ".join(tokens)))
    expected = {(table, name) for table, fields in BANK_COLUMNS.items() for name in fields}
    if found and found != expected:
        return None
    if bool(logs) != bool(found):
        return None
    return normalized, bool(found)


def _family_care_schema():
    from family_care_service import TABLES
    with closing(sqlite3.connect(":memory:")) as connection:
        for model in TABLES:
            table = model.__table__
            connection.execute(str(CreateTable(table).compile(dialect=dialect())))
            for index in table.indexes:
                connection.execute(str(CreateIndex(index).compile(dialect=dialect())))
        rows = connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall()
    return {row[:3]: _tokens(row[3]) for row in rows}


def _family_care_project(rows):
    expected = _family_care_schema()
    found = {row[:3]: _tokens(row[3]) for row in rows if row[:3] in expected}
    if found and found != expected:
        return None
    return [row for row in rows if row[:3] not in expected], bool(found)


def _parent_contact_schema():
    from models import ParentContactFieldSetting, ParentContactFieldAudit
    with closing(sqlite3.connect(":memory:")) as connection:
        for model in (ParentContactFieldSetting, ParentContactFieldAudit):
            connection.execute(str(CreateTable(model.__table__).compile(dialect=dialect())))
        return {row[:3]: _tokens(row[3]) for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")}


def _project(rows):
    bank = _bank_project(rows)
    if bank is None:
        return None
    rows, has_bank = bank
    retries = {row[:3]: _tokens(row[3]) for row in rows if row[2] == "billing_retries"}
    if retries and (not has_bank or retries != _billing_retry_schema()):
        return None
    rows = [row for row in rows if row[2] != "billing_retries"]
    expected_handwriting = _handwriting_schema()
    tables = {key[2] for key in expected_handwriting}
    handwriting = {row[:3]: _tokens(row[3]) for row in rows if row[2] in tables}
    if handwriting and handwriting != expected_handwriting:
        return None
    rows = [row for row in rows if row[:3] not in expected_handwriting]
    expected_contacts = _parent_contact_schema()
    contact_rows = {row[:3]: _tokens(row[3]) for row in rows if row[:3] in expected_contacts}
    if contact_rows and contact_rows != expected_contacts:
        return None
    rows = [row for row in rows if row[:3] not in expected_contacts]
    expected_reflections = _reflection_schema()
    reflection_rows = {row[:3]: _tokens(row[3]) for row in rows if row[:3] in expected_reflections}
    if reflection_rows and reflection_rows != expected_reflections:
        return None
    rows = [row for row in rows if row[:3] not in expected_reflections]
    care = _family_care_project(rows)
    if care is None:
        return None
    rows, has_care = care
    fee = _fee_project(rows)
    if fee is None:
        return None
    rows, has_fee = fee
    weekly = _sheet_project(rows, WEEKLY_COLUMNS, WEEKLY_INDEXES)
    if weekly is None:
        return None
    rows, has_weekly = weekly
    annual = _sheet_project(rows, ANNUAL_COLUMNS, ANNUAL_INDEXES)
    if annual is None:
        return None
    rows, has_annual = annual
    monthly = _monthly_project(rows)
    if monthly is None:
        return None
    rows, has_monthly = monthly
    sharing = _sharing_project(rows)
    if sharing is None:
        return None
    rows, has_sharing = sharing
    expected = _spec_schema()
    additions = {row[:3]: _tokens(row[3]) for row in rows if row[:3] in expected}
    found = set()
    normalized = []
    for row in rows:
        if row[:3] in expected:
            continue
        if row[0] != "table" or row[1] not in SPEC_COLUMNS:
            normalized.append(row)
            continue
        tokens = _tokens(row[3])
        for name, kind in SPEC_COLUMNS[row[1]].items():
            if name not in tokens:
                continue
            declaration = [name, *_tokens(kind)]
            index = tokens.index(name)
            end = index + len(declaration)
            if tokens.count(name) != 1 or tokens[index:end] != declaration or end >= len(tokens):
                return None
            if tokens[end] == ",":
                del tokens[index:end + 1]
            elif tokens[end] == ")" and tokens[index - 1] == ",":
                del tokens[index - 1:end]
            else:
                return None
            found.add((row[1], name))
        normalized.append((*row[:3], " ".join(tokens)))
    has_spec = bool(additions or found)
    if has_spec and (additions != expected or found != {
        (table, name) for table, fields in SPEC_COLUMNS.items() for name in fields
    }):
        return None
    archive = _archive_project(normalized)
    if archive is None:
        return None
    return archive[0], {key for key, present in (
        ("parent_contact_fields", contact_rows), ("weekly11", has_weekly),
        ("reflections", reflection_rows), ("family_care", has_care), ("archive", archive[1]),
        ("spec24", has_spec), ("spec25", has_sharing), ("monthly27", has_monthly),
        ("annual28", has_annual), ("fee_bands", has_fee), ("handwriting", handwriting),
        ("billing_bank", has_bank), ("billing_retries", retries),
    ) if present}


def _handwriting_schema():
    from models import HandwritingDraft, HandwritingLayer, HandwritingSharedMap, HandwritingSubmission
    return _indexed_schema((HandwritingDraft, HandwritingLayer, HandwritingSharedMap, HandwritingSubmission))


def _reflection_schema():
    from plan_docs.db_models import PlanReflectionDraftRow, PlanReflectionReviewRow, PlanReflectionNotificationRow
    return _indexed_schema((PlanReflectionDraftRow, PlanReflectionReviewRow, PlanReflectionNotificationRow))


def _indexed_schema(models):
    with closing(sqlite3.connect(":memory:")) as connection:
        for model in models:
            table = model.__table__
            connection.execute(str(CreateTable(table).compile(dialect=dialect())))
            for index in table.indexes:
                connection.execute(str(CreateIndex(index).compile(dialect=dialect())))
        return {row[:3]: _tokens(row[3]) for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")}


def compatible(source_rows, current_rows):
    source, current = _project(source_rows), _project(current_rows)
    return bool(
        source and current and source[0] == current[0] and source[1] <= current[1]
    )


def upgrade_copy(database, current_rows):
    """Only call on the isolated restore copy; never rewrite the original backup."""
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        ).fetchall()
        if rows == current_rows:
            return
        if not compatible(rows, current_rows):
            raise ValueError("Unsupported restore schema")
        missing = _project(current_rows)[1] - _project(rows)[1]
        with connection:
            connection.execute("BEGIN")
            expected = {}
            if "billing_retries" in missing:
                expected.update(_billing_retry_schema())
            if "billing_bank" in missing:
                for table, fields in BANK_COLUMNS.items():
                    for name, kind in fields.items():
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                expected.update(_bank_log_schema())
            if "handwriting" in missing:
                expected.update(_handwriting_schema())
            if "parent_contact_fields" in missing:
                expected.update(_parent_contact_schema())
            if "reflections" in missing:
                expected.update(_reflection_schema())
            if "family_care" in missing:
                expected.update(_family_care_schema())
            if "archive" in missing:
                connection.execute("ALTER TABLE families ADD COLUMN archived_at DATETIME")
                expected.update(_archive_schema())
            if "spec24" in missing:
                for table, fields in SPEC_COLUMNS.items():
                    for name, kind in fields.items():
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                expected.update(_spec_schema())
            if "spec25" in missing:
                for table, fields in SHARING_COLUMNS.items():
                    for name, kind in fields.items():
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            if "monthly27" in missing:
                for name, kind in MONTHLY_COLUMNS.items():
                    connection.execute(f"ALTER TABLE plan_documents ADD COLUMN {name} {kind}")
                for row in current_rows:
                    if row[0] == "index" and row[1] in MONTHLY_INDEXES:
                        connection.execute(row[3])
            if "weekly11" in missing:
                for name, kind in WEEKLY_COLUMNS.items():
                    connection.execute(f"ALTER TABLE plan_documents ADD COLUMN {name} {kind}")
                for row in current_rows:
                    if row[0] == "index" and row[1] in WEEKLY_INDEXES:
                        connection.execute(row[3])
            if "annual28" in missing:
                for name, kind in ANNUAL_COLUMNS.items():
                    connection.execute(f"ALTER TABLE plan_documents ADD COLUMN {name} {kind}")
                for row in current_rows:
                    if row[0] == "index" and row[1] in ANNUAL_INDEXES:
                        connection.execute(row[3])
            if "fee_bands" in missing:
                for table, fields in FEE_COLUMNS.items():
                    for name, kind in fields.items():
                        connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            for row in sorted(current_rows, key=lambda row: row[0] != "table"):
                if row[:3] in expected:
                    connection.execute(row[3])
            upgraded = connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            ).fetchall()
            if _project(upgraded) != _project(current_rows):
                raise ValueError("Restore migration did not reach the approved schema")
