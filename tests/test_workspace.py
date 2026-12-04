from threading import Event

import pytest

from filemind.categorizer.classifier import RuleBasedClassifier
from filemind.duplicate_detector.detector import DuplicateResult
from filemind.scan_workflow import ScanWorkflow
from filemind.workspace import Workspace


def test_workspace_publishes_only_current_completed_attempt(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "note.txt").write_text("one")
    workspace = Workspace()
    first = workspace.begin_scan(root)
    scan = ScanWorkflow(root, RuleBasedClassifier(), Event())
    updates = []
    files = scan.collect(lambda *update: updates.append(update))
    assert updates[-1][:3] == ("Analyzing", 1, 1)
    log = dict(elapsed=1, log_directory=tmp_path / "logs")
    workspace.finish_attempt(first, scan, "Completed", files=files, **log)
    assert workspace.records == [files[0].metadata]
    view = workspace.view
    assert set(view.files) == {"note.txt"}
    duplicates = DuplicateResult((), (), 0, False)
    assert workspace.accept_duplicates(1, duplicates)

    missing = tmp_path / "missing"
    failed = workspace.begin_scan(missing)
    missing_scan = ScanWorkflow(missing, RuleBasedClassifier(), Event())
    with pytest.raises(OSError) as exc:
        missing_scan.collect(lambda *_: None)
    workspace.finish_attempt(failed, missing_scan, "Failed", error=str(exc.value), **log)
    assert workspace.root == root and workspace.view is view
    assert failed.error and failed.log_path.is_file()
    assert workspace.generation == 1 and workspace.duplicates is duplicates

    cancelled = workspace.begin_scan(root)
    token = Event()
    token.set()
    stopped = ScanWorkflow(root, RuleBasedClassifier(), token)
    assert stopped.collect(lambda *_: None) is None
    workspace.finish_attempt(cancelled, stopped, "Cancelled", **log)
    assert workspace.view is view and workspace.duplicates is duplicates

    next_attempt = workspace.begin_scan(root)
    assert workspace.finish_attempt(first, scan, "Completed", files=files, **log) is None
    assert workspace.generation == 1 and next_attempt.finished is None
    workspace.finish_attempt(next_attempt, scan, "Completed", files=files, **log)
    assert workspace.generation == 2 and workspace.duplicates is None
    assert not workspace.accept_duplicates(1, duplicates)
    assert not workspace.accept_duplicates(2, DuplicateResult((), (), 0, True))
    assert workspace.duplicates is None
