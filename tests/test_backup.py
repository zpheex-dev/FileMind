import errno
import os
import sqlite3
from threading import Event

import pytest

from filemind import backup
from filemind.organizer import transfers
from filemind.organizer.organizer import MoveJournal
from test_moves import user_file


def test_interrupted_backup_rechecks_and_only_copies_selected_missing(tmp_path, monkeypatch):
    left, right = tmp_path / "source", tmp_path / "destination"
    (left / "sub").mkdir(parents=True)
    right.mkdir()
    for name in ("sub/a", "b", "skip", "conflict", "unreadable"):
        user_file(left / name, "source")
    user_file(right / "conflict", "target")
    user_file(right / "only", "other")
    journal = MoveJournal(tmp_path / "moves.db")
    event = Event()
    real_hash = backup.hash_file
    def read(path, *args):
        if path.name == "unreadable":
            raise PermissionError("read denied")
        return real_hash(path, *args)
    monkeypatch.setattr(backup, "hash_file", read)
    plan = backup.preview(left, right, event)
    assert plan.rows == {"sub/a": "Missing", "b": "Missing", "skip": "Missing",
                         "conflict": "Conflicting", "unreadable": "Unreadable"}
    publish = transfers.publish
    class Crash(BaseException):
        pass
    def crash(*args):
        publish(*args)
        raise Crash()
    with monkeypatch.context() as patch:
        patch.setattr(transfers, "publish", crash)
        with pytest.raises(Crash):
            backup.copy_missing(journal, plan, ["sub/a", "b"], event)
    journal.reconcile()
    assert backup.copy_missing(journal, plan, ["sub/a"], event).outcomes == {"sub/a": ("Already present and verified", "")}
    plan = backup.preview(left, right, event)
    assert plan.rows["sub/a"] == "Verified-identical" and "sub/a" not in plan.missing
    assert backup.copy_missing(journal, plan, ["b"], event).outcomes == {"b": ("Copied", "")}
    assert [row["status"] for row in journal.history()] == ["copied", "already present and verified", "copied"]
    assert (right / "sub/a").read_text() == (right / "b").read_text() == "source"
    assert not (right / "skip").exists()
    assert (right / "only").read_text() == "other" and (right / "conflict").read_text() == "target"


def test_backup_rejects_overlap_replaced_drive_and_late_conflict(tmp_path):
    left, right = tmp_path / "source", tmp_path / "drive"
    right.mkdir()
    (left / "sub").mkdir(parents=True)
    user_file(left / "sub/new", "data")
    event = Event()
    for roots in ((left, left), (left, left / "sub"), (left / "sub", left)):
        with pytest.raises(ValueError, match="overlapping"):
            backup.preview(*roots, event)
    journal = MoveJournal(tmp_path / "history.db")
    plan = backup.preview(left, right, event)
    right.rename(tmp_path / "original")
    right.mkdir()
    stopped = backup.copy_missing(journal, plan, ["sub/new"], event)
    assert "replaced" in stopped.stopped and stopped.outcomes["sub/new"][0] == "Failed"
    assert list(right.iterdir()) == []
    plan = backup.preview(left, right, event)
    (right / "sub").mkdir()
    user_file(right / "sub/new", "another")
    result = backup.copy_missing(journal, plan, ["sub/new"], event)
    assert not result.stopped and result.outcomes["sub/new"][0] == "Destination conflict"
    assert (right / "sub/new").read_text() == "another"


@pytest.fixture
def backup_batch(tmp_path):
    source, dest = tmp_path / "source", tmp_path / "backup"
    source.mkdir()
    dest.mkdir()
    names = ("first", "données", "last")
    for name in names:
        user_file(source / name, "original")
    cancel = Event()
    plan = backup.preview(source, dest, cancel)
    return MoveJournal(tmp_path / "journal.db"), plan, names, cancel


@pytest.mark.parametrize("failure,status", [
    ("rewrite", "Source changed"), ("conflict", "Destination conflict"),
    ("permission", "Permission denied"), ("missing", "Unreadable"),
])
def test_backup_isolates_failed_file_and_preserves_history(backup_batch, monkeypatch, failure, status):
    journal, plan, names, cancel = backup_batch
    name = names[1]
    path = plan.source / name
    if failure == "rewrite":
        before = path.stat()
        path.write_bytes(b"modified")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif failure == "conflict":
        (plan.destination / name).write_bytes(b"existing")
    elif failure == "missing":
        path.unlink()
    else:
        validate = transfers.validate
        def deny(parent, filename, expected):
            if filename == name:
                raise PermissionError("test denial")
            return validate(parent, filename, expected)
        monkeypatch.setattr(transfers, "validate", deny)
    result = backup.copy_missing(journal, plan, names, cancel)
    assert not result.stopped
    assert [state for state, _ in result.outcomes.values()] == ["Copied", status, "Copied"]
    history = journal.history()
    assert [row["status"] for row in history] == ["copied", status.lower(), "copied"]
    assert len({row["batch"] for row in history}) == 1
    assert (plan.destination / names[0]).read_bytes() == (plan.destination / names[2]).read_bytes() == b"original"
    if failure == "conflict":
        assert (plan.destination / name).read_bytes() == b"existing"
    else:
        assert not (plan.destination / name).exists()


@pytest.mark.parametrize("point", ["source hash", "temp write", "temp hash", "before rename", "after rename"])
def test_backup_cancellation_boundaries(backup_batch, monkeypatch, point):
    journal, plan, names, cancel = backup_batch
    real_hash, update, publish = transfers.hash_file, transfers.update, transfers.publish
    def hash_at_boundary(path, expected, **kwargs):
        copying_second = (plan.destination / names[0]).exists()
        if copying_second and (
            point == "source hash" and path.name == names[1] and "output" not in kwargs
            or point == "temp write" and "output" in kwargs
            or point == "temp hash" and path.suffix == ".part"
        ):
            cancel.set()
        return real_hash(path, expected, **kwargs)
    def verified(db, entry, stage, **values):
        update(db, entry, stage, **values)
        if point == "before rename" and stage == "verified" and (plan.destination / names[0]).exists():
            cancel.set()
    def published(parent, temp, target):
        publish(parent, temp, target)
        if point == "after rename" and target == names[1]:
            cancel.set()
    monkeypatch.setattr(transfers, "hash_file", hash_at_boundary)
    monkeypatch.setattr(transfers, "update", verified)
    monkeypatch.setattr(transfers, "publish", published)
    result = backup.copy_missing(journal, plan, names, cancel)
    assert result.stopped == "Cancelled"
    statuses = [state for state, _ in result.outcomes.values()]
    assert statuses == (["Copied", "Copied", "Cancelled"] if point == "after rename" else ["Copied", "Cancelled"])
    assert [r["status"] for r in reversed(journal.history())] == [s.lower() for s in statuses]
    assert {p.name for p in plan.destination.iterdir()} == set(names[:statuses.count("Copied")])
    assert all((plan.source / name).read_bytes() == b"original" for name in names)


@pytest.mark.parametrize("failure", ["space", "journal"])
def test_backup_batch_failure_preserves_completed_results(backup_batch, monkeypatch, failure):
    journal, plan, names, cancel = backup_batch
    write = transfers.hash_file
    def fail(path, expected, **kwargs):
        if path.name == names[1] and "output" in kwargs:
            if failure == "space":
                raise OSError(errno.ENOSPC, "disk full")
        return write(path, expected, **kwargs)
    monkeypatch.setattr(transfers, "hash_file", fail)
    update = transfers.update
    def fail_journal(db, entry, stage, **values):
        if failure == "journal" and stage == "published" and (plan.destination / names[1]).exists():
            raise sqlite3.OperationalError("injected journal failure")
        update(db, entry, stage, **values)
    monkeypatch.setattr(transfers, "update", fail_journal)
    result = backup.copy_missing(journal, plan, names, cancel)
    assert result.stopped and result.outcomes[names[0]][0] == "Copied"
    assert result.outcomes[names[1]][0] == ("Failed" if failure == "space" else "Recovery required")
    assert names[2] not in result.outcomes and not (plan.destination / names[2]).exists()
    journal.reconcile()
    assert journal.history()[0]["status"] == ("failed" if failure == "space" else "copied")
    assert (plan.source / names[1]).read_bytes() == b"original"


def test_backup_conflict_during_publication_continues_batch(backup_batch, monkeypatch):
    journal, plan, names, cancel = backup_batch
    publish = transfers.publish
    def late_conflict(parent, temp, target):
        if target == names[1]:
            (plan.destination / target).write_bytes(b"other")
        publish(parent, temp, target)
    monkeypatch.setattr(transfers, "publish", late_conflict)
    result = backup.copy_missing(journal, plan, names, cancel)
    assert not result.stopped and result.outcomes[names[1]][0] == "Destination conflict"
    assert (plan.destination / names[1]).read_bytes() == b"other"
    assert {p.name for p in plan.destination.iterdir()} == set(names)
    assert journal.history()[0]["status"] == "copied"

@pytest.mark.parametrize("replaced", [True, False])
def test_missing_or_replaced_nested_destination_stops_batch(tmp_path, replaced):
    src, dest = tmp_path / "source", tmp_path / "drive"
    (src / "nested").mkdir(parents=True)
    (dest / "nested").mkdir(parents=True)
    for name in ("nested/file", "last"):
        user_file(src / name, "original")
    cancel = Event()
    plan = backup.preview(src, dest, cancel)
    (dest / "nested").rename(dest / "offline")
    if replaced:
        (dest / "nested").mkdir()
    result = backup.copy_missing(MoveJournal(tmp_path / "journal.db"), plan, ["nested/file", "last"], cancel)
    assert result.stopped and set(result.outcomes) == {"nested/file"}
    assert not (dest / "nested/file").exists() and not (dest / "last").exists()
    assert (dest / "nested").exists() == replaced
