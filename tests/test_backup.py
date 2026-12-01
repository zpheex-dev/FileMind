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
    assert backup.copy_missing(journal, plan, ["sub/a"], event) == 0
    plan = backup.preview(left, right, event)
    assert plan.rows["sub/a"] == "Verified-identical" and "sub/a" not in plan.missing
    assert backup.copy_missing(journal, plan, ["b"], event) == 1
    assert len(journal.history()) == 2 and all(row["status"] == "copied" for row in journal.history())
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
    with pytest.raises(ValueError, match="replaced"):
        backup.copy_missing(journal, plan, ["sub/new"], event)
    assert list(right.iterdir()) == []
    plan = backup.preview(left, right, event)
    (right / "sub").mkdir()
    user_file(right / "sub/new", "another")
    with pytest.raises(FileExistsError):
        backup.copy_missing(journal, plan, ["sub/new"], event)
    assert (right / "sub/new").read_text() == "another"
