"""Durable per-file move intents. Recovery observes paths and never renames them."""

from collections import Counter
from datetime import datetime, timezone
import errno
import json
import logging
import os
from pathlib import Path
from uuid import uuid4

from filemind.activity_log import write_action_log
from filemind.analyzer.verified import metadata_signature
from filemind.database.inbox import claim_download
from filemind.database.journal import JournalBusyError, JournalStore, stored_text
from filemind.organizer import transfers
from filemind.organizer.filesystem import (
    FILE_ERRORS, MoveNeedsReviewError, digest, directory_identity, move, parent_handle, personal_parts,
    remove_empty_directory,
)

LOGGER = logging.getLogger(__name__)

class MoveJournal:
    def __init__(self, database, personal_folders=()):
        self.store = JournalStore(database)
        self.database = self.store.database
        self.home = Path.home()
        self.personal_folders = frozenset(personal_folders)
        self.log_directory = self.database.parent / "logs"
        self.log_error = ""

    def history(self):
        return self.store.history()

    def _digest(self, path, expected):
        personal_parts(path, self.home)
        with parent_handle(path.parent, self.home) as directory:
            checksum, _ = digest(directory, path.name, expected)
            return checksum

    def apply(self, root, selected, metadata, inbox_entry=None, *, on_progress=None):
        self.log_error = ""
        started = datetime.now(timezone.utc)
        batch = uuid4().hex
        rows = []
        for proposal in selected:
            if not proposal.eligible:
                continue
            source = proposal.current_path
            record = metadata[source]
            expected = metadata_signature(record)
            use_personal = proposal.personal_folder and proposal.destination.parent in self.personal_folders
            rows.append((batch, stored_text(str(root)), stored_text(str(source)),
                         stored_text(str(proposal.destination)), json.dumps(expected), use_personal))
        with self.store.mutation() as db:
            with db:
                if inbox_entry is not None:
                    if len(rows) != 1:
                        raise ValueError("Select one eligible inbox file")
                    claim_download(db, batch, inbox_entry, source, expected)
                db.executemany("""INSERT INTO moves(batch,root,original,destination,signature,personal_folder,status)
                               VALUES(?,?,?,?,?,?,'queued')""", rows)
            queued = db.execute("SELECT * FROM moves WHERE batch=? ORDER BY id", (batch,)).fetchall()
            for processed, row in enumerate(queued, start=1):
                try:
                    checksum = self._digest(Path(row["original"]), json.loads(row["signature"]))
                except FILE_ERRORS as error:
                    LOGGER.warning("Skipping %s: %s", row["original"], error)
                    with db:
                        db.execute("UPDATE moves SET status='skipped',reason=? WHERE id=? AND status='queued'",
                                   (stored_text(str(error)), row["id"]))
                else:
                    with db:
                        db.execute("UPDATE moves SET status='moving',checksum=? WHERE id=? AND status='queued'",
                                   (checksum, row["id"]))
                    self._finish(db, row["id"], undo=False)
                if on_progress is not None:
                    on_progress(processed, len(queued))
            report = db.execute("SELECT * FROM moves WHERE batch=? ORDER BY id", (batch,))
            self._log_moves("organize", started, report, batch=batch, scan_root=str(root))
        return batch

    def transfer(self, source, destination, metadata, kind, *, cancel=None):
        with self.store.mutation() as db:
            return transfers.start(db, source, destination, metadata, kind, cancel=cancel)

    def undo(self, ids, *, on_progress=None):
        ids = tuple(ids)
        self.log_error = ""
        started = datetime.now(timezone.utc)
        report = []
        with self.store.mutation() as db:
            for processed, entry_id in enumerate(ids, start=1):
                if db.execute('SELECT 1 FROM transfers WHERE id=?', (entry_id,)).fetchone():
                    transfers.undo(db, entry_id)
                    report.append(db.execute("SELECT * FROM moves WHERE id=?", (entry_id,)).fetchone())
                else:
                    with db:
                        eligible = db.execute(
                            "UPDATE moves SET status='undoing',reason='' WHERE id=? AND status='moved'",
                            (entry_id,),
                        ).rowcount
                    if eligible:
                        self._finish(db, entry_id, undo=True)
                        report.append(db.execute("SELECT * FROM moves WHERE id=?", (entry_id,)).fetchone())
                if on_progress is not None:
                    on_progress(processed, len(ids))
            self._log_moves("undo", started, report)

    def _log_moves(self, action, started, rows, **details):
        moves = []
        for row in rows:
            original, destination = row["original"], row["destination"]
            status = row["status"]
            if action == "undo":
                original, destination = destination, original
                if status in ("moved", "copied"):
                    status = "blocked"
            moves.append({
                "source": original, "destination": destination,
                "status": status, "reason": row["reason"],
            })
        try:
            write_action_log(self.log_directory, action, started_at=started.isoformat(),
                             outcomes=dict(Counter(move["status"] for move in moves)),
                             files=moves, **details)
        except OSError as error:
            self.log_error = f"Could not save the activity log: {error}"
            LOGGER.warning("%s", self.log_error)

    def _record_folder(self, db, path, info):
        if info.st_ino:
            db.execute("INSERT OR REPLACE INTO created_folders VALUES (?,?)",
                       (stored_text(os.path.normcase(path)), json.dumps(directory_identity(info))))

    def _remove_empty_folders(self, db, category, root):
        for folder in (category, *category.parents):
            if not folder.is_relative_to(root / "Organized"):
                break
            key = stored_text(os.path.normcase(folder))
            record = db.execute("SELECT identity FROM created_folders WHERE path=?", (key,)).fetchone()
            if record is None:
                break
            try:
                removed = remove_empty_directory(folder, self.home, json.loads(record["identity"]))
            except FileNotFoundError:
                removed = True
            except FILE_ERRORS as error:
                if getattr(error, "errno", None) not in (errno.ENOTEMPTY, errno.EEXIST):
                    LOGGER.info("Could not remove empty folder %s: %s", folder, error)
                break
            if not removed:
                break
            db.execute("DELETE FROM created_folders WHERE path=?", (key,))

    def _finish(self, db, entry_id, undo):
        # The intent is already committed. Hold the writer lock across rename and
        # status update so another instance cannot reconcile between those steps.
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM moves WHERE id=?", (entry_id,)).fetchone()
            if row["status"] != ("undoing" if undo else "moving"):
                return
            destination = Path(row["destination"])
            try:
                move(Path(row["root"]), self.home, Path(row["original"]), destination,
                     json.loads(row["signature"]), row["checksum"], undo,
                     on_create=lambda path, info: self._record_folder(db, path, info),
                     personal_folder=bool(row["personal_folder"]))
            except MoveNeedsReviewError as error:
                status, reason = "needs review", str(error)
            except FILE_ERRORS as error:
                status, reason = ("moved" if undo else "skipped"), str(error)
                if undo:
                    reason = "Undo blocked: " + reason
                LOGGER.warning("%s: %s", row["original"], reason)
            else:
                status, reason = ("undone" if undo else "moved"), ""
                if undo and not row["personal_folder"]:
                    self._remove_empty_folders(db, destination.parent, Path(row["root"]))
            db.execute("UPDATE moves SET status=?,reason=? WHERE id=?", (status, stored_text(reason), entry_id))

    def _location(self, path, row):
        try:
            checksum = self._digest(Path(path), json.loads(row["signature"]))
        except FileNotFoundError:
            return "absent"
        except FILE_ERRORS:
            return "unknown"
        return "matches" if checksum == row["checksum"] else "unknown"

    def reconcile(self):
        if not self.database.exists():
            return
        try:
            with self.store.mutation() as db, db:
                self._recover(db)
                db.commit()
                for row in db.execute("SELECT id FROM moves WHERE status='transfer pending'").fetchall():
                    transfers.recover(db, row['id'])
        except JournalBusyError:
            # The other instance still owns its intents.
            return

    def _recover(self, db):
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE moves SET status='skipped',reason='Interrupted before move' WHERE status='queued'")
        for row in db.execute("""SELECT moves.*, recovery_checks.observation AS recovery_check
                FROM moves LEFT JOIN recovery_checks USING(id)
                WHERE status IN ('moving','undoing','needs review')""").fetchall():
            previous = json.loads(row["recovery_check"]) if row["recovery_check"] else {}
            intent = row["status"] if row["status"] != "needs review" else previous.get("intent")
            locations = self._location(row["original"], row), self._location(row["destination"], row)
            if locations == ("absent", "matches"):
                status = "moved"
            elif locations == ("matches", "absent") and intent in ("moving", "undoing"):
                status = "undone" if intent == "undoing" else "skipped"
            else:
                status = "needs review"
            if status == "undone" and not row["personal_folder"]:
                category = Path(row["destination"]).parent
                self._remove_empty_folders(db, category, Path(row["root"]))
            observed = {path: "verified" if state == "matches" else state
                        for path, state in zip((row["original"], row["destination"]), locations)}
            transfers.save_check(db, row["id"], observed, intent)
            reason = row["reason"] if row["status"] == "needs review" else "Recovered after interruption"
            db.execute("UPDATE moves SET status=?,reason=? WHERE id=?",
                       (status, stored_text(reason), row["id"]))
