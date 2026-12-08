from threading import Event
import sqlite3

import pytest

from filemind.database.inventory import scan_inventory
from filemind.database.search import refresh, search


def test_refresh_search_type_stale_partial_and_cancel(tmp_path, monkeypatch):
    root = tmp_path / "docs"
    root.mkdir()
    a, b = root / "a.txt", root / "b.md"
    a.write_text("local alpha")
    b.write_text("beta alpha")
    db, event = tmp_path / "db", Event()
    view = scan_inventory(root, event)
    refresh(db, view, event)
    with monkeypatch.context() as patch:
        patch.setattr("filemind.database.search.extract_text", lambda *a: pytest.fail("unchanged extraction"))
        refresh(db, view, event)
    assert search(db, root, "alpha", ".md", event) == [("b.md", "beta [alpha]")]
    a.unlink()
    b.write_text("replacement")
    view = scan_inventory(root, event)
    view.gaps.add("a.txt")
    event.set()
    with pytest.raises(InterruptedError):
        refresh(db, view, event)
    event.clear()
    assert len(search(db, root, "alpha", "", event)) == 2
    refresh(db, view, event)
    assert [r[0] for r in search(db, root, "alpha", "", event)] == ["a.txt"]
    view.gaps.clear()
    refresh(db, view, event)
    assert not search(db, root, "alpha", "", event)
    assert search(db, root, "replacement", "", event)


def test_unavailable_fts5():
    from filemind.database.search import _schema
    class Missing:
        def execute(self, statement):
            raise sqlite3.OperationalError("no such module: fts5")
    with pytest.raises(ValueError, match="FTS5"):
        _schema(Missing())


def test_cancel_between_pdf_pages_rolls_back_index(tmp_path, monkeypatch):
    import pymupdf
    from filemind.analyzer.verified import OperationCancelled
    root = tmp_path / "docs"
    root.mkdir()
    text = root / "a.txt"
    text.write_text("before", encoding="utf-8")
    db, cancel = tmp_path / "db", Event()
    refresh(db, scan_inventory(root, cancel), cancel)
    text.write_text("after update", encoding="utf-8")
    with pymupdf.open() as document:
        document.new_page()
        document.new_page()
        document.save(root / "b.pdf")
    read = pymupdf.Document.load_page
    pages = []
    def cancel_on_first_page(doc, index):
        pages.append(index)
        cancel.set()
        return read(doc, index)
    monkeypatch.setattr(pymupdf.Document, "load_page", cancel_on_first_page)
    with pytest.raises(OperationCancelled):
        refresh(db, scan_inventory(root, cancel), cancel)
    assert pages == [0]
    cancel.clear()
    assert [name for name, _ in search(db, root, "before", "", cancel)] == ["a.txt"]
    assert not search(db, root, "after", "", cancel)


def test_refresh_discards_content_when_file_metadata_is_unavailable(tmp_path, monkeypatch):
    root = tmp_path / "docs"
    root.mkdir()
    document = root / "report.txt"
    document.write_text("obsolete keyword", encoding="utf-8")
    db, cancel = tmp_path / "db", Event()
    refresh(db, scan_inventory(root, cancel), cancel)
    assert search(db, root, "obsolete", "", cancel) == [("report.txt", "[obsolete] keyword")]

    document.write_text("updated text", encoding="utf-8")
    lstat = type(document).lstat

    def unavailable(path, *args, **kwargs):
        if path == document:
            raise PermissionError("Metadata unavailable")
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(type(document), "lstat", unavailable)
        view = scan_inventory(root, cancel)
    assert view.files["report.txt"] == (None, None, None, None)
    assert not view.uncertain("report.txt")
    refresh(db, view, cancel)
    assert search(db, root, "obsolete", "", cancel) == []

    refresh(db, scan_inventory(root, cancel), cancel)
    assert search(db, root, "updated", "", cancel) == [("report.txt", "[updated] text")]
