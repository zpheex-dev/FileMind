"""Observe completed top-level downloads during one opt-in session."""
from contextlib import closing
from pathlib import Path
import json
import os
import stat

from filemind.analyzer.metadata import analyze_file
from filemind.analyzer.verified import check_cancel, metadata_signature, signature
from filemind.categorizer.classifier import ClassifiedFile, RuleBasedClassifier
from filemind.organizer.planner import propose_organization
from filemind.scanner.scanner import PROJECT_MARKERS


PARTIAL = (".crdownload", ".part", ".partial", ".download", ".tmp", ".opdownload", ".filepart", ".aria2")


class DownloadsInbox:
    def __init__(self, root, journal):
        self.root, self.journal = root, journal
        self.previous = None
        self.seen = {}
        self.baseline = {}
        self.review_key = self.review_rows = None

    def decide(self, entry_id, action):
        if action not in ("Keep here", "Decide later"):
            raise ValueError("Unknown inbox decision")
        with closing(self.journal._connect()) as db, db:
            db.execute("UPDATE inbox SET decision=? WHERE id=? AND root=?",
                       (action, entry_id, os.fsencode(self.root)))

    def _observe(self, cancel):
        current = {}
        partial_targets = set()
        project = False
        with os.scandir(self.root) as entries:
            for entry in entries:
                check_cancel(cancel)
                name = entry.name
                if os.path.normcase(name) in PROJECT_MARKERS:
                    project = True
                if name.lower().endswith(PARTIAL):
                    partial_targets.add(os.path.normcase(name.rsplit(".", 1)[0]))
                    continue
                if name.startswith("."):
                    continue
                try:
                    # Windows directory enumeration can omit the device and inode.
                    info = (self.root / name).lstat()
                except OSError:
                    continue
                if info.st_ino and stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    current[self.root / name] = signature(info)
        current = {p: sig for p, sig in current.items() if os.path.normcase(p.name) not in partial_targets}
        return current, project

    def poll(self, cancel, profile, review=False, *, refresh=False):
        current, project = self._observe(cancel)
        check_cancel(cancel)
        if self.previous is None:
            self.baseline = {p: sig[:2] for p, sig in current.items()}
        else:
            self.baseline = {p: identity for p, identity in self.baseline.items()
                             if p in current and current[p][:2] == identity}
        previous = self.previous or {}
        stable = {p: sig for p, sig in current.items()
                  if p not in self.baseline and previous.get(p) == sig and self.seen.get(p) != sig}
        with closing(self.journal._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS inbox (id INTEGER PRIMARY KEY, root BLOB, path BLOB,
                signature TEXT, decision TEXT DEFAULT 'Pending', batch TEXT, UNIQUE(path,signature))""")
            db.executemany("INSERT OR IGNORE INTO inbox(root,path,signature) VALUES(?,?,?)",
                           ((os.fsencode(self.root), os.fsencode(p), json.dumps(sig)) for p, sig in stable.items()))
            pending = db.execute("""SELECT id,path,signature,decision FROM inbox WHERE root=?
                AND decision!='Keep here' AND NOT EXISTS
                (SELECT 1 FROM moves WHERE moves.batch=inbox.batch AND status!='skipped') ORDER BY id""",
                (os.fsencode(self.root),)).fetchall()
            check_cancel(cancel)
        self.previous = current
        self.seen = {p: sig for p, sig in current.items() if self.seen.get(p) == sig or p in stable}

        items = [(entry, Path(path), state) for entry, path, sig, state in pending
                 if current.get(Path(path)) == tuple(json.loads(sig))]
        if not review:
            self.review_key = self.review_rows = None
            return items
        # A poll with the same pending downloads and folder rules needs no new extraction.
        key = (items, profile, project)
        if not refresh and self.review_key == key:
            return self.review_rows
        records = {}
        files = []
        classifier = RuleBasedClassifier()
        for entry, path, state in items:
            check_cancel(cancel)
            record = analyze_file(path, extract_content=False)
            if metadata_signature(record) != current[path]:
                continue
            records[path] = record
            if record.extension.lstrip(".") not in profile.get("excluded", ()):
                files.append(ClassifiedFile(record, classifier.classify(record)))
        protected = {self.root / name for name in profile.get("kept", ())}
        if project:
            protected.add(self.root)
        plan = propose_organization(self.root, files, profile.get("folders"), profile.get("rules", ()),
                                    protected=protected, cancel=cancel) if files else ()
        proposals = {p.current_path: p for p in plan if not p.kept}
        self.review_rows = [(entry, path, state, records[path], proposals.get(path))
                            for entry, path, state in items if path in records]
        self.review_key = key
        return self.review_rows
