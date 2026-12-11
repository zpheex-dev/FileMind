"""SQLite operation records and the process lock shared by all file mutations."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import NamedTuple


def stored_text(text):
    # SQLite TEXT requires UTF-8. Preserve other POSIX filenames as raw bytes.
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return os.fsencode(text)
    return text


def _journal_row(cursor, values):
    return sqlite3.Row(cursor, tuple(os.fsdecode(value) if isinstance(value, bytes) else value
                                     for value in values))


class JournalBusyError(RuntimeError):
    pass


class JournalStore:
    def __init__(self, path):
        self.database = Path(path)

    def _connect(self):
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = _journal_row
        db.execute("""CREATE TABLE IF NOT EXISTS moves (
            id INTEGER PRIMARY KEY, batch TEXT NOT NULL, root TEXT NOT NULL,
            original TEXT NOT NULL, destination TEXT NOT NULL, signature TEXT NOT NULL,
            checksum TEXT, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            personal_folder INTEGER NOT NULL DEFAULT 0)""")
        if "personal_folder" not in {column["name"] for column in db.execute("PRAGMA table_info(moves)")}:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if "personal_folder" not in {column["name"] for column in db.execute("PRAGMA table_info(moves)")}:
                    db.execute("ALTER TABLE moves ADD COLUMN personal_folder INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE TABLE IF NOT EXISTS created_folders (
            path TEXT PRIMARY KEY, identity TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS moves_batch_original ON moves(batch, original)")
        db.execute("""CREATE TABLE IF NOT EXISTS recovery_checks (
            id INTEGER PRIMARY KEY REFERENCES moves(id), observation TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS transfers (
        id INTEGER PRIMARY KEY REFERENCES moves(id), kind TEXT, stage TEXT,
        source_dir TEXT, target_dir TEXT, temp TEXT, temp_sig TEXT, dest_sig TEXT, restored_sig TEXT,
        holding TEXT)""")
        return db

    @contextmanager
    def mutation(self):
        # Hold a process lock across the commits on either side of each rename.
        # Closing the file (including process termination) releases the lock.
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.database.with_suffix(".lock").open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise JournalBusyError("Another FileMind instance is processing moves") from error
            with closing(self._connect()) as db:
                yield db

    def history(self):
        if not self.database.exists():
            return []
        with closing(self._connect()) as db:
            return db.execute("""SELECT moves.*, recovery_checks.observation AS recovery_check
                FROM moves LEFT JOIN recovery_checks USING(id) ORDER BY moves.id DESC""").fetchall()

    @contextmanager
    def connection(self):
        with closing(self._connect()) as db:
            yield db


class BackupOutcome(NamedTuple):
    status: str
    detail: str


def record_backup_outcome(db, batch, root, source, target, signature, status, detail):
    """Keep durable transfer stages authoritative when recording a batch outcome."""
    original = stored_text(str(source))
    row = db.execute("SELECT id,status,reason FROM moves WHERE batch=? AND original=?",
                     (batch, original)).fetchone()
    if row is None:
        with db:
            db.execute("""INSERT INTO moves(batch,root,original,destination,signature,status,reason)
                       VALUES(?,?,?,?,?,?,?)""",
                       (batch, stored_text(str(root)), original, stored_text(str(target)),
                        json.dumps(signature), status.lower(), stored_text(detail)))
    elif row["status"] == "transfer pending":
        status, detail = "Recovery required", row["reason"]
    elif row["status"] == "copied":
        status, detail = "Copied", row["reason"]
    else:
        detail = row["reason"] or detail
        with db:
            db.execute("UPDATE moves SET status=?,reason=? WHERE id=?",
                       (status.lower(), stored_text(detail), row["id"]))
    return BackupOutcome(status, detail)
