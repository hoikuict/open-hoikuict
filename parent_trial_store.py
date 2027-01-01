"""One isolated, short-lived named-QR rehearsal. Never open the application's database.

The caller resolves and verifies the permitted guardian on each request. A stamp binds
the trial to that snapshot. Staff forms also have a revision, and parent actions require
their own single-use secrets. No normal enrollment, password or session is created.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat

from cryptography.fernet import InvalidToken
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from parent_enrollment import GUARDIAN_ONLY_FIELDS
from parent_named_qr import _cipher
from time_utils import utc_now


_ACTIVE = {"issued", "filling", "pending_review", "approved"}
_DAY = 24 * 60 * 60
_INVALID = "このテスト手続きは使えません。期限と最新の案内をご確認ください。"
_STALE = "テストの状況が変わりました。画面を更新し、対象と宛先を確認してください。"
_UNAVAILABLE = "テスト登録の保存先を確認できません。しばらくしてからもう一度お試しください。"
_FILE = "parent-trial.sqlite3"


def folder() -> Path:
    """Use a dedicated subdirectory alongside the main DB, or an explicit test path."""
    try:
        explicit = os.getenv("HOIKUICT_TRIAL_DIR")
        url = make_url(os.getenv("HOIKUICT_DATABASE_URL", "sqlite:///./hoikuict.db"))
        main = None
        if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
            main = Path(url.database).resolve()
        if not explicit and main is None:
            raise ValueError(_UNAVAILABLE)
        directory = Path(explicit).absolute() if explicit else main.parent / "parent-trial"
        if directory.is_symlink() or directory.resolve() / _FILE == main:
            raise ValueError(_UNAVAILABLE)
        return directory.resolve()
    except (OSError, ArgumentError, RuntimeError) as exc:
        raise ValueError(_UNAVAILABLE) from exc


def _open_file(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError(_UNAVAILABLE)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(_UNAVAILABLE)
        if os.name != "nt" and info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _encrypt(data):
    return _cipher().encrypt(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())


def _audit(db, trial, now, action, actor, reason=""):
    # The quota counts code dispatches even across cancellations and new rounds.
    audit = {"actor": str(getattr(actor, "id", actor)), "reason": reason}
    db.execute("INSERT INTO events (at,trial_id,action,detail) VALUES(?,?,?,?)",
               (now, trial["id"], action, _encrypt(audit)))


def _record(db, trial, now, action, actor, reason=""):
    _audit(db, trial, now, action, actor, reason)
    trial["version"] = secrets.token_urlsafe(24)
    db.execute("INSERT OR REPLACE INTO current_trial(id,body) VALUES(1,?)", (_encrypt(trial),))


def _clear(trial, state):
    trial.update(state=state, token="", code="", values={}, session="", session_until=0, completion="")


@contextmanager
def _transaction():
    """Serialize validation, state transition and dispatch. Failed sends roll back."""
    try:
        path = folder() / _FILE
        _open_file(path)
        with closing(sqlite3.connect(path, isolation_level=None, timeout=10)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS current_trial "
                           "(id INTEGER PRIMARY KEY CHECK(id=1), body BLOB NOT NULL)")
                db.execute("CREATE TABLE IF NOT EXISTS events "
                           "(at REAL NOT NULL, trial_id TEXT NOT NULL, action TEXT NOT NULL, detail BLOB NOT NULL)")
                db.execute("CREATE INDEX IF NOT EXISTS event_time ON events(at)")
                now = utc_now().timestamp()
                row = db.execute("SELECT body FROM current_trial WHERE id=1").fetchone()
                trial = json.loads(_cipher().decrypt(row[0])) if row else None
                if trial and trial["state"] in _ACTIVE:
                    if now >= trial["deadline"]:
                        _clear(trial, "expired")
                        _record(db, trial, now, "expire", "system")
                    elif trial["session"] and now >= trial["session_until"]:
                        if trial["state"] == "filling":
                            # The same paper can be used to request a new code.
                            trial.update(state="issued", session="", session_until=0)
                        else:
                            _clear(trial, "expired")
                        _record(db, trial, now, "session_expire", "system")
                yield db, trial, now
    except (OSError, sqlite3.Error, InvalidToken, json.JSONDecodeError) as exc:
        raise ValueError(_UNAVAILABLE) from exc


def _view(trial):
    result = {key: trial[key] for key in
              ("id", "version", "stamp", "state", "token", "code", "days", "values")}
    result["deadline"] = datetime.fromtimestamp(trial["deadline"], timezone.utc)
    return result


def read():
    if not (folder() / _FILE).exists():
        return None
    with _transaction() as (_, trial, _):
        return _view(trial) if trial else None


def _matches(expected, value):
    return (bool(expected) and isinstance(value, str) and len(value) == len(expected)
            and hmac.compare_digest(expected.encode(), value.encode()))


def _check(trial, stamp, states, *, version=None):
    if not trial or trial["state"] not in states or not _matches(trial["stamp"], stamp):
        raise ValueError(_STALE if version is not None else _INVALID)
    if version is not None and not _matches(trial["version"], version):
        raise ValueError(_STALE)


def _digest(raw):
    if not isinstance(raw, str) or len(raw) != 43 or not raw.isascii():
        raise ValueError(_INVALID)
    return hashlib.sha256(raw.encode()).hexdigest()


def _send_code(db, trial, now, actor, send, *, previous=""):
    count = db.execute("SELECT count(*) FROM events WHERE at>? AND action IN ('issue','resend')",
                       (now - _DAY,)).fetchone()[0]
    if count >= 10:
        raise ValueError("直近24時間に10通送信しました。時間をおいてお試しください。")
    resend = "sent_at" in trial
    if resend and now < trial["sent_at"] + 60:
        raise ValueError("再送は前の送信から60秒以上あけてください。")
    code = f"{secrets.randbelow(1_000_000):06d}"
    while code == previous:
        code = f"{secrets.randbelow(1_000_000):06d}"
    trial.update(state="issued", code=code, attempts=0, session="", session_until=0, sent_at=now)
    _record(db, trial, now, "resend" if resend else "issue", actor)
    send("code", code, trial["days"])


def issue(stamp, version, days, actor, send):
    if days not in (3, 4) or not stamp:
        raise ValueError("テスト対象と用紙の有効期間を確認してください。")
    with _transaction() as (db, old, now):
        if (old and not _matches(old["version"], version)) or (not old and version != ""):
            raise ValueError(_STALE)
        if old and old["state"] in {"approved", "pending_review"} and old["stamp"] == stamp:
            raise ValueError("進行中のテストを取り消してから発行してください。")
        trial = dict(id=secrets.token_urlsafe(18), stamp=stamp, token=secrets.token_urlsafe(32),
                     days=days, deadline=now + days * _DAY, values={}, completion="")
        _send_code(db, trial, now, actor, send, previous=old["code"] if old else "")


def cancel(stamp, version, actor):
    with _transaction() as (db, trial, now):
        _check(trial, stamp, _ACTIVE, version=version or "")
        _clear(trial, "cancelled")
        _record(db, trial, now, "cancel", actor)


def reveal(stamp, version, actor):
    with _transaction() as (db, trial, now):
        _check(trial, stamp, {"issued"}, version=version or "")
        if not trial["code"]:
            raise ValueError("この確認コードは使用済みです。コードを再送してください。")
        _audit(db, trial, now, "reveal", actor)
        return trial["code"]


def resend(stamp, token, send, actor="parent", *, version=None):
    with _transaction() as (db, trial, now):
        _check(trial, stamp, {"issued", "filling"}, version=version)
        if not _matches(trial["token"], token):
            raise ValueError(_INVALID)
        _send_code(db, trial, now, actor, send, previous=trial["code"])


def _start_session(trial, now, seconds):
    raw = secrets.token_urlsafe(32)
    trial.update(session=_digest(raw), session_until=min(trial["deadline"], now + seconds))
    return raw


def verify(stamp, token, code):
    with _transaction() as (db, trial, now):
        _check(trial, stamp, {"issued"})
        if not _matches(trial["token"], token) or not trial["code"]:
            raise ValueError(_INVALID)
        if _matches(trial["code"], code.strip() if isinstance(code, str) else ""):
            trial.update(state="filling", code="")
            raw = _start_session(trial, now, 2 * 3600)
            _record(db, trial, now, "verify", "parent")
            return raw
        trial["attempts"] += 1
        remaining = 5 - trial["attempts"]
        if remaining <= 0:
            _clear(trial, "expired")
        _record(db, trial, now, "wrong_code", "parent")
    # Invalid attempts must be committed before returning an error.
    if remaining <= 0:
        raise ValueError("入力回数が上限に達しました。園でテスト用紙を再発行してください。")
    raise ValueError(f"コードが一致しません。最新のメールをご確認ください。あと{remaining}回入力できます。")


def _check_session(trial, stamp, raw, state):
    _check(trial, stamp, {state})
    if not _matches(trial["session"], _digest(raw)):
        raise ValueError(_INVALID)


def session_data(stamp, raw, purpose="input"):
    if purpose not in ("input", "password"):
        raise ValueError(_INVALID)
    with _transaction() as (_, trial, _):
        _check_session(trial, stamp, raw, "approved" if purpose == "password" else "filling")
        return _view(trial)


def quit_input(stamp, raw):
    with _transaction() as (db, trial, now):
        _check_session(trial, stamp, raw, "filling")
        trial.update(state="issued", session="", session_until=0)
        _record(db, trial, now, "quit", "parent")


def _approve(db, trial, now, actor, action, send):
    _clear(trial, "approved")
    secret = secrets.token_urlsafe(32)
    trial.update(completion=_digest(secret), deadline=now + _DAY)
    _record(db, trial, now, action, actor)
    send("password", secret, 1)


def submit(stamp, raw, values, auto, send):
    with _transaction() as (db, trial, now):
        _check_session(trial, stamp, raw, "filling")
        if auto:
            _approve(db, trial, now, "parent", "auto_approve", send)
        else:
            _clear(trial, "pending_review")
            trial["values"] = {key: values[key] for key in GUARDIAN_ONLY_FIELDS if key in values}
            _record(db, trial, now, "submit", "parent")


def decide(stamp, version, approve, actor, reason, send):
    with _transaction() as (db, trial, now):
        _check(trial, stamp, {"pending_review"}, version=version or "")
        if approve is True:
            _approve(db, trial, now, actor, "approve", send)
        elif approve is False:
            reason = (reason or "").strip()
            if not reason or len(reason) > 500:
                raise ValueError("却下理由を500文字以内で入力してください。")
            _clear(trial, "rejected")
            _record(db, trial, now, "reject", actor, reason)
        else:
            raise ValueError("承認または却下を選んでください。")


def exchange(stamp, token):
    with _transaction() as (db, trial, now):
        _check(trial, stamp, {"approved"})
        if not _matches(trial["completion"], _digest(token)):
            raise ValueError("テスト用のパスワード設定リンクを確認してください。")
        trial["completion"] = ""
        raw = _start_session(trial, now, 15 * 60)
        _record(db, trial, now, "exchange", "parent")
        return raw


def finish(stamp, raw):
    """The caller validates both password inputs. This store never receives them."""
    with _transaction() as (db, trial, now):
        _check_session(trial, stamp, raw, "approved")
        _clear(trial, "completed")
        _record(db, trial, now, "complete", "parent")
