import os
import time
from threading import Event
from unittest.mock import Mock

import pytest

from filemind.analyzer.metadata import analyze_file
from filemind.duplicate_detector.detector import find_duplicates
from filemind.cleanup import candidates, estimated_bytes, trash_selected
from test_moves import user_file


def test_cleanup_keeper_and_hardlinks(tmp_path):
    a, b, c = (tmp_path / n for n in ("a", "b", "c"))
    user_file(a, "same")
    os.link(a, b)
    user_file(c, "same")
    old = time.time() - 91 * 86400
    os.utime(c, (old, old))
    rows, _ = candidates(tmp_path, list(map(analyze_file, (a, b, c))), tmp_path, Event())
    assert "90 days" in " ".join(rows[c].reasons)
    assert estimated_bytes(rows, [a]) == 0 and estimated_bytes(rows, [a,b]) == 4
    called = []
    keep = {rows[a].group: c}
    c.write_text("changed keeper")
    assert trash_selected(rows, [a], keep, called.append, Event())[0][1] != "Trashed"
    assert not called and a.exists()
    keep[rows[a].group] = b
    assert trash_selected(rows, [a], keep, lambda p: called.append(p) or True, Event()) == [(a, "Trashed")]
    assert called == [a]


def test_large_folder_has_reason_and_no_automatic_selection(tmp_path):
    path = tmp_path / "large" / "sparse"
    path.parent.mkdir()
    with path.open("wb") as stream:
        stream.truncate(101 * 1024**2)
    rows, _ = candidates(tmp_path, [analyze_file(path, extract_content=False)], None, Event())
    assert "Large folder · large" in rows[path].reasons[0]
    assert estimated_bytes(rows, []) == 0


def test_age_only_reviews_old_downloads_without_opening_files(tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    old, recent, outside = downloads / "old", downloads / "recent", tmp_path / "outside"
    for path in (old, recent, outside):
        user_file(path, "same")
    timestamp = time.time() - 91 * 86400
    for path in (old, outside):
        os.utime(path, (timestamp, timestamp))
    records = [analyze_file(path, extract_content=False) for path in (old, recent, outside)]
    with monkeypatch.context() as patch:
        for target in ("os.open", "io.open", "builtins.open", "filemind.cleanup.find_duplicates"):
            patch.setattr(target, Mock(side_effect=AssertionError("Age review opened a file or ran discovery")))
        rows, issues = candidates(tmp_path, records, downloads, Event(), mode="age")
    assert list(rows) == [old]
    assert rows[old].reasons == ["Download last modified over 90 days ago"]
    assert not issues


@pytest.mark.parametrize("changed_copy", ["keeper", "candidate"])
@pytest.mark.parametrize("change", ["rewrite", "remove"])
def test_trash_refuses_changes_after_review(tmp_path, changed_copy, change):
    keeper, candidate = tmp_path / "keeper", tmp_path / "candidate"
    for path in (keeper, candidate):
        user_file(path, "same")
    records = [analyze_file(path, extract_content=False) for path in (keeper, candidate)]
    result = find_duplicates(records)
    rows, _ = candidates(tmp_path, records, None, Event(), duplicate_result=result, mode="duplicates")

    path = tmp_path / changed_copy
    if change == "remove":
        path.unlink()
    else:
        # Preserve the scanned size and mtime so only fresh content verification catches it.
        before = path.stat()
        path.write_text("edit")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    trash = Mock(return_value=True)
    outcomes = trash_selected(rows, [candidate], {rows[candidate].group: keeper}, trash, Event())
    assert len(outcomes) == 1
    refused, reason = outcomes[0]
    assert refused == candidate and reason and reason != "Trashed"
    if change == "rewrite":
        assert "changed" in reason.lower()
    trash.assert_not_called()
