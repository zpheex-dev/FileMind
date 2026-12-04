from threading import Event

import pytest

from filemind.analyzer.verified import OperationCancelled
from filemind.database.inbox import InboxRepository
from filemind.database.journal import JournalBusyError, JournalStore


def test_separate_journal_owners_share_a_mutation_lock(tmp_path):
    path = tmp_path / "moves.sqlite3"
    first, second = JournalStore(path), JournalStore(path)
    with first.mutation(), pytest.raises(JournalBusyError):
        with second.mutation():
            pytest.fail("A second writer acquired the mutation lock")
    with second.mutation() as db:
        assert db.execute("SELECT COUNT(*) FROM moves").fetchone()[0] == 0


def test_observations_rollback_and_prior_decisions_survive_reopen(tmp_path):
    db = tmp_path / "moves.sqlite3"
    inbox = InboxRepository(JournalStore(db), tmp_path)
    path, signature = tmp_path / "report.pdf", (1, 2, 3, 4)
    stopped = Event()
    stopped.set()
    with pytest.raises(OperationCancelled):
        inbox.record_observations({path: signature}, stopped)
    assert inbox.record_observations({}, None) == []
    (row,) = inbox.record_observations({path: signature}, None)
    entry, *record = row
    assert record == [path, signature, "Pending"]
    inbox.decide(entry, "Decide later")
    reopened = InboxRepository(JournalStore(db), tmp_path)
    assert reopened.record_observations({}, None) == [(entry, path, signature, "Decide later")]
    reopened.decide(entry, "Keep here")
    assert reopened.record_observations({path: signature}, None) == []
