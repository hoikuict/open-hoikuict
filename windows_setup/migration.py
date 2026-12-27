"""Copy only data from an existing trial; never execute its source as administrator."""
from __future__ import annotations
from contextlib import closing

from pathlib import Path
import shutil
import sqlite3

from beta_setup.core import SetupError, reject_links
from windows_setup.storage import atomic_json, read_json


# The trial launcher historically left HOIKU_NURSERY_REF unset. Keep its
# original plan scope even if a later application changes its own default.
TRIAL_PLAN_NURSERY = "ひかり保育園"


def _cancel_trial_mail(database: Path) -> dict[str, int]:
    """Retire unsent capture-mode jobs on the copied DB before SMTP starts."""
    reject_links(database)
    cancelled = {}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        for table in ("parent_mail_deliveries", "staff_mail_deliveries"):
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if not columns:
                continue
            if "status" not in columns:
                raise SetupError("試用時のメール送信状態を確認できません。", "migration_invalid")
            # Older versions lack some of the retry/lease fields.
            fields = {"status": "cancelled", "body": "", "failure_code": "trial_migration",
                      "lease_expires_at": None, "next_retry_at": None, "processing_started_at": None}
            updates = {name: value for name, value in fields.items() if name in columns}
            assignments = ", ".join(f"{name}=?" for name in updates)
            unsent = "status IN ('pending', 'processing')"
            cancelled[table] = db.execute(
                f"UPDATE {table} SET {assignments} WHERE {unsent}", tuple(updates.values())
            ).rowcount
            if db.execute(f"SELECT 1 FROM {table} WHERE {unsent} LIMIT 1").fetchone():
                raise SetupError("試用時の未送信メールを停止できません。", "migration_invalid")
    return cancelled


def prepare_trial_for_service(root: Path, *, configured_scope: str | None = None) -> str | None:
    """Support earlier launchers that copied the trial without preparing it."""
    ready = (root / "ready").is_file()
    if ready and configured_scope:
        # The protected service settings are authoritative after activation.
        # The migration record can be archived without blocking a restart.
        return configured_scope
    path = root / "data/windows-migration-baseline.json"
    baseline = read_json(path) if path.exists() else {}
    if "cancelled_trial_mail" not in baseline:
        if ready:
            # An established service may have real queued messages and plans
            # scoped to its instance ID. Do not reinterpret those as trial data.
            return None
        # Copy counts persist for the lifetime of an installation. Only a
        # currently running LAN conversion may cancel mail on the copied DB.
        journal = read_json(root / "operation.json")
        if journal.get("operation") != "lan" or journal.get("state") != "running":
            raise SetupError("試用データの引継ぎ中であることを確認できません。", "migration_invalid")
        baseline["cancelled_trial_mail"] = _cancel_trial_mail(root / "data/hoikuict.db")
        baseline["plan_nursery_ref"] = configured_scope or TRIAL_PLAN_NURSERY
        atomic_json(path, baseline)
    scope = configured_scope or baseline.get("plan_nursery_ref")
    if not isinstance(scope, str) or not scope.strip() or "\x00" in scope:
        raise SetupError("引継ぎ済みの園識別子を確認できません。", "migration_invalid")
    return scope


def copy_database(source: Path, destination: Path) -> dict:
    reject_links(source)
    reject_links(destination)
    if not source.is_file() or destination.exists():
        raise SetupError("引継ぎ元または引継ぎ先のDBを確認してください。", "migration_invalid")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as incoming:
        incoming.execute("BEGIN")
        if incoming.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SetupError("引継ぎ元DBの整合性を確認できませんでした。", "database_invalid")
        with closing(sqlite3.connect(destination)) as outgoing:
            incoming.backup(outgoing)
            if outgoing.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise SetupError("引継ぎ先DBの整合性を確認できませんでした。", "database_invalid")
            counts = {}
            for (table,) in incoming.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                quoted = '"' + table.replace('"', '""') + '"'
                before = incoming.execute("SELECT count(*) FROM " + quoted).fetchone()[0]
                after = outgoing.execute("SELECT count(*) FROM " + quoted).fetchone()[0]
                if before != after:
                    raise SetupError("引継ぎ前後の件数が一致しません。", "migration_invalid")
                counts[table] = before
            return counts


def copy_tree(source: Path, destination: Path) -> None:
    reject_links(source)
    reject_links(destination)
    destination.mkdir(parents=True, exist_ok=False)
    if not source.exists():
        return
    if not source.is_dir():
        raise SetupError("添付の保存場所を確認してください。", "migration_invalid")
    for item in source.iterdir():
        reject_links(item)
        target = destination / item.name
        if item.is_dir():
            copy_tree(item, target)
        elif item.is_file():
            shutil.copyfile(item, target)
        else:
            raise SetupError("通常のファイル以外が含まれています。", "migration_invalid")


def legacy_keys(source: Path) -> dict:
    path = source / "app/.env.beta.local"
    reject_links(path)
    if not path.is_file() or path.stat().st_size > 65536:
        raise SetupError("試用環境の設定を確認できません。", "migration_invalid")
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or key in values:
            raise SetupError("試用環境の設定形式が異なります。", "migration_invalid")
        values[key] = value
    if values.get("HOIKUICT_DATABASE_URL") != "sqlite:///./hoikuict-beta-auth.db":
        raise SetupError("この試用環境のデータ配置は未対応です。", "migration_invalid")
    keys = {key: values.get(key, "") for key in ("HOIKUICT_SECRET_KEY", "HOIKUICT_LOGIN_THROTTLE_HMAC_KEY")}
    if any(len(value) < 32 for value in keys.values()):
        raise SetupError("既存の認証鍵を確認できません。作り直さず停止しました。", "migration_invalid")
    if values.get("HOIKUICT_PARENT_MAIL_TRANSPORT", "capture") != "capture":
        raise SetupError("メールを実送信する環境は試用データの引継ぎ対象外です。", "migration_invalid")
    scope = values.get("HOIKU_PLAN_NURSERY_REF", values.get("HOIKU_NURSERY_REF", TRIAL_PLAN_NURSERY))
    if not scope.strip() or "\x00" in scope:
        raise SetupError("試用環境の園識別子を確認してください。", "migration_invalid")
    keys["HOIKU_PLAN_NURSERY_REF"] = scope
    return keys


def migrate(source: Path, destination: Path) -> dict:
    keys = legacy_keys(source)
    (destination / "data").mkdir(parents=True, exist_ok=False)
    main_counts = copy_database(source / "app/hoikuict-beta-auth.db", destination / "data/hoikuict.db")
    facility_counts = copy_database(source / "app/data/facility.sqlite", destination / "data/facility.sqlite")
    copy_tree(source / "app/storage", destination / "storage")
    atomic_json(destination / "data/windows-migration-baseline.json", {
        "baseline_ref": "windows-migration-" + destination.name,
        "table_counts": {"main": main_counts, "facility": facility_counts},
        "cancelled_trial_mail": _cancel_trial_mail(destination / "data/hoikuict.db"),
        "plan_nursery_ref": keys["HOIKU_PLAN_NURSERY_REF"],
        "source": str(source), "copy_counts_verified": True,
    })
    return keys
