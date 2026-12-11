import os
import json
from pathlib import Path
import tempfile

import pytest

from filemind.analyzer.metadata import analyze_file
from filemind.organizer import transfers
from filemind.organizer.organizer import MoveJournal
from test_moves import user_file


@pytest.fixture
def route(tmp_path):
    source = tmp_path / "source"
    user_file(source, "payload")
    dest = tmp_path / "target" / "copy"
    dest.parent.mkdir()
    return MoveJournal(tmp_path / "journal"), source, dest


@pytest.mark.parametrize("kind", ["copy", "move"])
def test_verified_roundtrip(route, kind):
    journal, source, dest = route
    journal.transfer(source, dest, analyze_file(source), kind)
    row, = journal.history()
    assert row["status"] == ("copied" if kind == "copy" else "moved"), row["reason"]
    assert dest.read_bytes() == b"payload" and source.exists() == (kind == "copy")
    journal.undo([row["id"]])
    assert journal.history()[0]["status"] == "undone"
    assert source.read_bytes() == b"payload" and not dest.exists()


def assert_recovery(journal, src, dest, status, *, source_present, destination_present):
    reopened = MoveJournal(journal.database)
    for _ in range(2):
        reopened.reconcile()
        row, = reopened.history()
        assert row["status"] == status, row["reason"]
        for path, present in ((src, source_present), (dest, destination_present)):
            if present:
                assert path.read_bytes() == b"payload"
            else:
                assert not os.path.lexists(path)
    return reopened


@pytest.mark.parametrize("kind", ["copy", "move"])
@pytest.mark.parametrize("published", [False, True], ids=["before-rename", "after-rename"])
def test_interrupted_publication(route, kind, published, monkeypatch):
    journal, src, dest = route
    publish = transfers.publish

    def interrupt(*args):
        if published:
            publish(*args)
        raise SystemExit()

    with monkeypatch.context() as patch:
        patch.setattr(transfers, "publish", interrupt)
        with pytest.raises(SystemExit):
            journal.transfer(src, dest, analyze_file(src), kind)

    reopened = assert_recovery(journal, src, dest, "copied" if published else "skipped",
                               source_present=True, destination_present=published)
    if published:
        assert list(dest.parent.iterdir()) == [dest]
        reopened.undo([reopened.history()[0]["id"]])
        assert src.read_bytes() == b"payload" and not dest.exists()
    else:
        temp, = dest.parent.iterdir()
        assert temp.suffix == ".part" and temp.read_bytes() == b"payload"
        assert temp.name in reopened.history()[0]["reason"]


@pytest.mark.parametrize("removed", [False, True], ids=["before-isolation", "after-unlink"])
def test_interrupted_source_removal(route, removed, monkeypatch):
    journal, src, dest = route
    rename = transfers.rename_new
    finish = transfers.outcome

    def before_isolation(parent, name, target_parent, target):
        if target.endswith(".holding"):
            raise SystemExit()
        rename(parent, name, target_parent, target)

    def before_history(db, entry, status, reason=""):
        if status == "moved":
            raise SystemExit()
        finish(db, entry, status, reason)

    with monkeypatch.context() as patch:
        if removed:
            patch.setattr(transfers, "outcome", before_history)
        else:
            patch.setattr(transfers, "rename_new", before_isolation)
        with pytest.raises(SystemExit):
            journal.transfer(src, dest, analyze_file(src), "move")

    assert_recovery(journal, src, dest, "moved" if removed else "copied",
                    source_present=not removed, destination_present=True)
    assert not list(src.parent.glob("*.holding"))


@pytest.mark.parametrize("kind,prior,first_stage", [
    ("copy", "copied", "undo removing"), ("move", "moved", "restoring"),
])
@pytest.mark.parametrize("persisted", [False, True], ids=["before-intent", "after-intent"])
def test_interrupted_undo_start(route, kind, prior, first_stage, persisted, monkeypatch):
    journal, src, dest = route
    journal.transfer(src, dest, analyze_file(src), kind)
    entry = journal.history()[0]["id"]
    update = transfers.update

    def interrupt(db, entry, stage, **values):
        assert stage == first_stage
        if persisted:
            update(db, entry, stage, **values)
        raise SystemExit()

    with monkeypatch.context() as patch:
        patch.setattr(transfers, "update", interrupt)
        with pytest.raises(SystemExit):
            journal.undo([entry])

    assert journal.history()[0]["status"] == ("transfer pending" if persisted else prior)
    reopened = assert_recovery(journal, src, dest, prior, source_present=kind == "copy",
                               destination_present=True)
    reopened.undo([entry])
    assert src.read_bytes() == b"payload" and not dest.exists()


@pytest.mark.parametrize("kind,prior", [("copy", "copied"), ("move", "moved")])
def test_legacy_undo_intent_with_forward_stage(route, kind, prior):
    journal, src, dest = route
    journal.transfer(src, dest, analyze_file(src), kind)
    entry = journal.history()[0]["id"]
    # Older releases committed this History change before writing the first undo stage.
    with journal.store.mutation() as db:
        transfers.outcome(db, entry, "transfer pending", "Undo in progress")
    reopened = assert_recovery(journal, src, dest, prior, source_present=kind == "copy",
                               destination_present=True)
    reopened.undo([entry])
    assert not dest.exists() and src.read_bytes() == b"payload"


@pytest.mark.parametrize("published", [False, True], ids=["before-rename", "after-rename"])
def test_interrupted_restore_publication(route, published, monkeypatch):
    journal, src, dest = route
    journal.transfer(src, dest, analyze_file(src), "move")
    entry = journal.history()[0]["id"]
    publish = transfers.publish

    def interrupt(*args):
        if published:
            publish(*args)
        raise SystemExit()

    with monkeypatch.context() as patch:
        patch.setattr(transfers, "publish", interrupt)
        with pytest.raises(SystemExit):
            journal.undo([entry])

    reopened = assert_recovery(journal, src, dest, "copied" if published else "moved",
                               source_present=published, destination_present=True)
    temps = list(src.parent.glob("*.part"))
    if published:
        assert not temps
    else:
        temp, = temps
        assert temp.read_bytes() == b"payload" and temp.name in reopened.history()[0]["reason"]
    reopened.undo([entry])
    assert src.read_bytes() == b"payload" and not dest.exists()


def test_missing_drive_and_undo_of_sole_copy(route):
    journal, src, dest = route
    journal.transfer(src, dest, analyze_file(src), "copy")
    row, = journal.history()
    src.unlink()
    journal.undo([row["id"]])
    assert dest.read_bytes() == b"payload" and journal.history()[0]["status"] == "copied"
    with pytest.raises(FileNotFoundError):
        journal.transfer(src, dest, analyze_file(src), "move")


def test_transfer_conflict_never_overwrites(route):
    journal, src, dest = route
    dest.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        journal.transfer(src, dest, analyze_file(src), "move")
    assert src.read_bytes() == b"payload" and dest.read_bytes() == b"existing"


@pytest.mark.parametrize("kind", ["copy", "move"])
def test_interrupted_undo_reconciles_after_removal(route, kind, monkeypatch):
    journal, src, dest = route
    journal.transfer(src, dest, analyze_file(src), kind)
    row, = journal.history()
    finish = transfers.outcome
    def interrupt(db, entry, state, reason=""):
        if state == "undone":
            raise KeyboardInterrupt()
        finish(db, entry, state, reason)
    with monkeypatch.context() as patch:
        patch.setattr(transfers, "outcome", interrupt)
        with pytest.raises(KeyboardInterrupt):
            journal.undo([row["id"]])
    assert_recovery(journal, src, dest, "undone", source_present=True, destination_present=False)


@pytest.mark.parametrize("kind", ["copy", "move"])
def test_two_volumes_when_available(tmp_path, kind):
    other = os.environ.get("FILEMIND_TEST_SECOND_VOLUME")
    if not other:
        pytest.skip("Set FILEMIND_TEST_SECOND_VOLUME to a writable directory on a second volume")
    with tempfile.TemporaryDirectory(dir=Path(other).resolve()) as directory:
        assert Path(directory).stat().st_dev != tmp_path.stat().st_dev
        source = tmp_path / "source"
        target = Path(directory) / "target"
        journal = MoveJournal(tmp_path / "db")
        user_file(source, "payload")
        journal.transfer(source, target, analyze_file(source), kind)
        row, = journal.history()
        assert row["status"] == ("copied" if kind == "copy" else "moved"), row["reason"]
        assert target.read_bytes() == b"payload" and source.exists() == (kind == "copy")
        journal.undo([row["id"]])
        assert journal.history()[0]["status"] == "undone"
        assert not target.exists() and source.read_bytes() == b"payload"



def test_disconnected_volume_recovery_waits_for_same_directory(route, monkeypatch):
    journal, src, dest = route
    publish = transfers.publish
    def crash(*args):
        publish(*args)
        raise SystemExit()
    with monkeypatch.context() as patch:
        patch.setattr(transfers, "publish", crash)
        with pytest.raises(SystemExit):
            journal.transfer(src, dest, analyze_file(src), "move")
    offline = dest.parent.with_name("offline")
    dest.parent.rename(offline)
    dest.parent.mkdir()
    assert_recovery(journal, src, dest, "transfer pending", source_present=True, destination_present=False)
    assert (offline / dest.name).read_bytes() == b"payload"
    dest.parent.rmdir()
    offline.rename(dest.parent)
    assert_recovery(journal, src, dest, "copied", source_present=True, destination_present=True)


@pytest.mark.parametrize("occupied", [False, True])
def test_recovery_restores_verified_holding_file(route, monkeypatch, occupied):
    journal, src, dest = route
    rename = transfers.rename_new
    def crash_after_isolation(parent, name, target_parent, target):
        rename(parent, name, target_parent, target)
        if target.endswith(".holding"):
            raise SystemExit()
    with monkeypatch.context() as patch:
        patch.setattr(transfers, "rename_new", crash_after_isolation)
        with pytest.raises(SystemExit):
            journal.transfer(src, dest, analyze_file(src), "move")
    assert not src.exists() and dest.exists()
    if occupied:
        src.write_bytes(b"new occupant")
        held, = src.parent.glob("*.holding")
        reopened = MoveJournal(journal.database)
        for _ in range(2):
            reopened.reconcile()
            row = reopened.history()[0]
            assert row["status"] == "transfer pending"
            observed = json.loads(row["recovery_check"])["locations"]
            assert observed[str(held)] == "verified"
            assert observed[str(src)] == "unknown"
            assert src.read_bytes() == b"new occupant"
            assert held.read_bytes() == dest.read_bytes() == b"payload"
        src.unlink()
    assert_recovery(journal, src, dest, "copied", source_present=True, destination_present=True)
    assert not list(src.parent.glob("*.holding"))


def test_failed_verification_leaves_source_and_target_untouched(route, monkeypatch):
    journal, src, dest = route
    hash_file = transfers.hash_file
    def corrupt(path, expected, **kwargs):
        digest = hash_file(path, expected, **kwargs)
        if kwargs.get("output"):
            kwargs["output"].write(b"corruption")
        return digest
    monkeypatch.setattr(transfers, "hash_file", corrupt)
    journal.transfer(src, dest, analyze_file(src), "move")
    row, = journal.history()
    assert src.read_bytes() == b"payload" and not dest.exists()
    assert row["status"] == "skipped" and "verification" in row["reason"]


def test_cancel_after_publish_keeps_both_verified_files_and_undo(route, monkeypatch):
    from threading import Event
    journal, src, dest = route
    cancel = Event()
    publish = transfers.publish
    def stop_after_publish(*args):
        publish(*args)
        cancel.set()
    monkeypatch.setattr(transfers, "publish", stop_after_publish)
    journal.transfer(src, dest, analyze_file(src), "move", cancel=cancel)
    row, = journal.history()
    assert row["status"] == "copied" and "Cancelled" in row["reason"]
    assert src.read_bytes() == dest.read_bytes() == b"payload"
    journal.undo([row["id"]])
    assert not dest.exists() and src.read_bytes() == b"payload"


def test_cancel_after_source_isolation_finishes_move(route, monkeypatch):
    from threading import Event
    journal, src, dest = route
    cancel = Event()
    rename = transfers.rename_new
    def stop_after_isolation(parent, name, other, target):
        rename(parent, name, other, target)
        if target.endswith(".holding"):
            cancel.set()
    monkeypatch.setattr(transfers, "rename_new", stop_after_isolation)
    journal.transfer(src, dest, analyze_file(src), "move", cancel=cancel)
    assert cancel.is_set() and journal.history()[0]["status"] == "moved"
    assert dest.read_bytes() == b"payload" and not src.exists()


def test_hash_stops_between_written_chunks(tmp_path):
    from threading import Event
    from filemind.analyzer.verified import OperationCancelled, hash_file, signature
    path = tmp_path / "large"
    path.write_bytes(b"a" * (2 * 1024 * 1024))
    cancel = Event()
    class Sink:
        size = 0
        def write(self, data):
            self.size += len(data)
            cancel.set()
    sink = Sink()
    with pytest.raises(OperationCancelled):
        hash_file(path, signature(path.stat()), cancel, output=sink)
    assert 0 < sink.size < path.stat().st_size


def test_verified_copy_preserves_source_mtime(route):
    journal, src, dest = route
    timestamp = 1_700_000_000_123_456_700
    os.utime(src, ns=(timestamp, timestamp))
    journal.transfer(src, dest, analyze_file(src), "copy")
    assert dest.stat().st_mtime_ns == src.stat().st_mtime_ns


def test_held_file_edit_after_hash_is_blocked_or_retained(route, monkeypatch):
    journal, src, dest = route
    read = transfers.hash_file
    attempted = []
    if os.name != "nt":
        # Some filesystems give the rename and the following edit the same ctime.
        lstat = Path.lstat

        class CoarseStat:
            st_ctime_ns = 0

            def __init__(self, info):
                self.info = info

            def __getattr__(self, name):
                return getattr(self.info, name)

        def coarse_lstat(path):
            info = lstat(path)
            return CoarseStat(info) if path.suffix == ".holding" else info

        monkeypatch.setattr(Path, "lstat", coarse_lstat)

    def edit_after_hash(path, expected, **kwargs):
        checksum = read(path, expected, **kwargs)
        if path.suffix == ".holding" and path.read_bytes() == b"payload":
            attempted.append(path)
            if os.name == "nt":
                with pytest.raises(PermissionError):
                    path.write_bytes(b"changed")
            else:
                info = path.stat()
                path.write_bytes(b"changed")
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        return checksum
    monkeypatch.setattr(transfers, "hash_file", edit_after_hash)
    journal.transfer(src, dest, analyze_file(src), "move")
    row, = journal.history()
    assert attempted
    if os.name == "nt":
        assert row["status"] == "moved" and not src.exists() and dest.read_bytes() == b"payload"
        return
    held, = src.parent.glob("*.holding")
    assert row["status"] == "transfer pending" and held.name in row["reason"]
    assert held.read_bytes() == b"changed" and dest.read_bytes() == b"payload"
