"""Persist Downloads observations and decisions in the operation journal."""
import json
import os
from pathlib import Path

from filemind.analyzer.verified import check_cancel


class InboxRepository:
    def __init__(self, store, root):
        self.store = store
        self.root = os.fsencode(root)

    def decide(self, entry_id, action):
        if action not in ("Keep here", "Decide later"):
            raise ValueError("Unknown inbox decision")
        with self.store.connection() as db, db:
            db.execute("UPDATE inbox SET decision=? WHERE id=? AND root=?",
                       (action, entry_id, self.root))

    def record_observations(self, stable, cancel):
        with self.store.connection() as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS inbox (id INTEGER PRIMARY KEY, root BLOB, path BLOB,
                signature TEXT, decision TEXT DEFAULT 'Pending', batch TEXT, UNIQUE(path,signature))""")
            db.executemany("INSERT OR IGNORE INTO inbox(root,path,signature) VALUES(?,?,?)",
                           ((self.root, os.fsencode(p), json.dumps(sig)) for p, sig in stable.items()))
            pending = db.execute("""SELECT id,path,signature,decision FROM inbox WHERE root=?
                AND decision!='Keep here' AND NOT EXISTS
                (SELECT 1 FROM moves WHERE moves.batch=inbox.batch AND status!='skipped') ORDER BY id""",
                (self.root,)).fetchall()
            check_cancel(cancel)
        return [(entry, Path(path), tuple(json.loads(sig)), state)
                for entry, path, sig, state in pending]


def claim_download(db, batch, entry_id, source, expected):
    """Claim the download inside the same transaction that queues its move."""
    changed = db.execute("""UPDATE inbox SET batch=? WHERE id=? AND path=? AND signature=?
        AND decision IN ('Pending','Decide later') AND NOT EXISTS
        (SELECT 1 FROM moves WHERE moves.batch=inbox.batch AND status!='skipped')""",
        (batch, entry_id, os.fsencode(source), json.dumps(expected))).rowcount
    if not changed:
        raise ValueError("This download has already been handled or changed")
