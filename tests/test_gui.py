import json
import os
from unittest.mock import Mock
from pathlib import Path
from threading import Event
from collections.abc import Callable

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from shiboken6 import isValid
from PySide6.QtCore import QAbstractAnimation, QEventLoop, QSettings, QThread, QTimer, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit, QPushButton

from filemind.gui.history import JournalWorker
from filemind.analyzer.metadata import analyze_file
from filemind.categorizer.classifier import ClassifiedFile, RuleBasedClassifier
from filemind.gui.pages import DashboardPage, DuplicateFinderPage, MyFilesPage
from filemind.gui.window import MainWindow, NAV_ITEMS
from filemind.gui.workers import DirectoryScanWorker, DuplicateScanWorker
from filemind.scanner.scanner import ScanProgress, ScanResult


def test_scan_worker_reports_unexpected_analysis_failure(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("notes")
    def fail(*args, **kwargs):
        raise RuntimeError("analysis failed")
    monkeypatch.setattr("filemind.scan_workflow.analyze_file", fail)
    worker = DirectoryScanWorker(tmp_path)
    failed = QSignalSpy(worker.failed)
    worker.run()
    assert failed.count() == 1
    assert failed.at(0)[1] == "analysis failed"


def test_duplicate_worker_reports_unexpected_failure(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("hashing failed")
    monkeypatch.setattr("filemind.gui.workers.find_duplicates", fail)
    worker = DuplicateScanWorker([])
    failed = QSignalSpy(worker.failed)
    worker.run()
    assert failed.count() == 1
    assert failed.at(0)[0] == "hashing failed"


def test_sorted_filtered_selection_previews_the_correct_file(application, tmp_path):
    window = MainWindow()
    page = window._pages["My Files"]
    files = []
    for name, content in (("small.txt", "tiny"), ("large.py", "print('large content')")):
        path = tmp_path / name
        path.write_text(content)
        metadata = analyze_file(path, extract_content=False)
        files.append(ClassifiedFile(metadata, RuleBasedClassifier().classify(metadata)))
    page.set_scan_result(tmp_path, files)
    page._table.setCurrentIndex(page._model.index(1, 0))
    assert page._table.currentIndex().data() == "small.txt"
    page._table.sortByColumn(2, Qt.SortOrder.DescendingOrder)
    assert page._table.currentIndex().data() == "small.txt"
    page._table.setCurrentIndex(page._model.index(0, 0))
    # Drain the active request and the latest queued selection.
    for _ in range(3):
        if page._preview_worker is not None:
            _wait_for_worker(application, page._preview_worker)
    assert page._model.index(0, 0).data() == "large.py"
    assert "large content" in page._preview.toPlainText()
    page._category_filter.setCurrentText("Documents")
    for _ in range(3):
        if page._preview_worker is not None:
            _wait_for_worker(application, page._preview_worker)
    assert page._model.rowCount() == 1
    assert "tiny" in page._preview.toPlainText()
    window.close()


@pytest.fixture
def application():
    from PySide6.QtCore import QCoreApplication, QEvent
    app = QApplication.instance() or QApplication([])
    yield app
    for widget in app.topLevelWidgets():
        if isinstance(widget, MainWindow):
            _close_window(widget)
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _close_window(window):
    loop = QEventLoop()
    window.task_manager.shutdown_ready.connect(loop.quit)
    if not window.close():
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        assert window.close(), "Window tasks did not finish during teardown"


def _wait_for_worker(application: QApplication, worker: QThread) -> None:
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    worker.finished.connect(loop.quit)
    if not worker.isFinished():
        timeout.start(5000)
        loop.exec()
    timeout.stop()
    assert not isValid(worker) or not worker.isRunning(), "Background task did not finish before the timeout"
    application.processEvents()


def test_window_builds_every_navigation_page(application: QApplication) -> None:
    window = MainWindow()

    assert set(window._pages) == {name for name, _ in NAV_ITEMS}
    assert window._stack.currentWidget() is window._pages["Dashboard"]
    assert len(window._buttons) == len(NAV_ITEMS)


def test_navigation_changes_the_visible_page(application: QApplication) -> None:
    window = MainWindow()
    target_page = "Duplicate Finder"

    window._buttons[target_page].click()

    assert window._stack.currentWidget() is window._pages[target_page]
    assert window._header_title.text() == "Duplicates"


def test_reduce_motion_stops_transitions_and_keeps_scan_progress(application, tmp_path):
    window = MainWindow(tmp_path / "history.db")
    window._appearance = QSettings(str(tmp_path / "appearance.ini"), QSettings.Format.IniFormat)
    preference = window._pages["Settings"].reduce_motion
    preference.setChecked(False)
    window.show()
    application.processEvents()

    progress = window._progress_bar
    progress.begin()
    assert progress._sweep.state() == QAbstractAnimation.State.Running
    window._buttons["My Files"].click()
    window._buttons["Settings"].click()
    assert window._stack.currentWidget() is window._pages["Settings"]
    assert window._page_transition.isVisible()

    preference.setChecked(True)
    assert progress.isVisible()
    assert progress._sweep.state() == QAbstractAnimation.State.Stopped
    assert not window._page_transition.isVisible()
    progress.report(3, 12)
    assert progress.value() == 3
    preference.setChecked(False)
    assert progress._fill.currentValue() == 0.25
    progress.hide()


def test_scan_updates_dashboard_and_file_explorer(
    application: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "meeting-notes.txt"
    file_path.write_text("unchanged", encoding="utf-8")
    nested_directory = tmp_path / "nested"
    nested_directory.mkdir()
    (nested_directory / "nested.py").write_text(
        "print('nested')",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "filemind.gui.window.QFileDialog.getExistingDirectory",
        lambda *args: str(tmp_path),
    )
    window = MainWindow()
    window._scan_button.click()
    worker = window.task_manager.current(DirectoryScanWorker)
    assert worker is not None

    _wait_for_worker(application, worker)

    assert window.task_manager.current(DirectoryScanWorker) is None
    assert window._scan_button.isEnabled()
    assert window._scan_button.text() == "Choose folder"
    assert not window._progress_bar.isVisible()
    files_page = window._pages["My Files"]
    dashboard = window._pages["Dashboard"]
    assert isinstance(files_page, MyFilesPage)
    assert isinstance(dashboard, DashboardPage)
    assert window._stack.currentWidget() is dashboard
    assert dashboard.scan_status.text() == "✓ Completed"
    assert dashboard.metadata_count.text() == "2 / 2"
    assert files_page._model.rowCount() == 2
    assert files_page._model.index(0, 0).data() == "meeting-notes.txt"
    assert files_page._model.index(0, 4).data() == "Documents"
    assert files_page._model.index(1, 4).data() == "Code"
    assert "2 files" in dashboard.inventory_details.text()
    assert "2 folders visited" in dashboard.inventory_details.text()
    assert {dashboard.categories.topLevelItem(i).text(0)
            for i in range(2)} == {"Documents", "Code"}
    dashboard.browse_button.click()
    assert window._stack.currentWidget() is files_page

    files_page._search.setText("not found")
    QTest.qWait(160)
    assert files_page._model.rowCount() == 0
    files_page._search.setText("meeting")
    QTest.qWait(160)
    assert files_page._model.rowCount() == 1
    files_page._search.clear()
    files_page._category_filter.setCurrentText("Code")
    assert files_page._model.rowCount() == 1
    assert files_page._model.index(0, 4).data() == "Code"
    window.close()


def test_duplicate_finder_uses_scan_results_without_changing_files(
    application: QApplication,
    tmp_path: Path,
) -> None:
    first = tmp_path / "first.bin"
    second = tmp_path / "second.bin"
    content = b"identical local file contents"
    first.write_bytes(content)
    second.write_bytes(content)
    window = MainWindow()

    window._start_scan(tmp_path)
    scan_worker = window.task_manager.current(DirectoryScanWorker)
    assert scan_worker is not None
    _wait_for_worker(application, scan_worker)
    assert (window.workspace.view is not None)

    duplicate_page = window._pages["Duplicate Finder"]
    assert isinstance(duplicate_page, DuplicateFinderPage)
    assert duplicate_page._find_button.isEnabled()
    duplicate_page._find_button.click()
    assert not duplicate_page.check_progress.isHidden()
    assert duplicate_page.check_progress.maximum() == 0
    duplicate_worker = window.task_manager.current(DuplicateScanWorker)
    assert duplicate_worker is not None
    _wait_for_worker(application, duplicate_worker)

    assert window.task_manager.current(DuplicateScanWorker) is None
    assert duplicate_page.check_progress.isHidden()
    assert duplicate_page.check_progress.value() == 1000
    assert duplicate_page._tree.topLevelItemCount() == 1
    group = duplicate_page._tree.topLevelItem(0)
    assert group.childCount() == 2
    assert "1 groups" in duplicate_page._summary.text()
    assert first.read_bytes() == second.read_bytes() == content
    assert "2 files hashed" in duplicate_page._summary.text()
    window.close()


def test_scan_can_be_cancelled_from_the_header(
    application: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from filemind.scanner.scanner import scan_directory

    started = Event()
    inventory_root = tmp_path / "completed"
    inventory_root.mkdir()
    (inventory_root / "previous.txt").write_text("previous scan", encoding="utf-8")
    (inventory_root / "copy.txt").write_text("previous scan", encoding="utf-8")
    cancelled_root = tmp_path / "cancelled"
    cancelled_root.mkdir()

    def wait_for_cancellation(
        directory: Path,
        progress_callback: Callable[[ScanProgress], None],
        cancellation_event: Event,
    ) -> ScanResult:
        if directory == inventory_root:
            return scan_directory(directory, progress_callback=progress_callback,
                                  cancellation_event=cancellation_event)
        started.set()
        progress_callback(ScanProgress(1, 0))
        cancellation_event.wait(2)
        return ScanResult(directory, (), (), 1, cancellation_event.is_set())

    monkeypatch.setattr("filemind.scan_workflow.scan_directory", wait_for_cancellation)
    window = MainWindow(tmp_path / "history.db")
    files_page = window._pages["My Files"]
    window._start_scan(inventory_root)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    window._start_duplicate_check()
    _wait_for_worker(application, window.task_manager.current(DuplicateScanWorker))
    duplicates = window._pages["Duplicate Finder"]
    result = window.workspace.duplicates
    window._start_scan(cancelled_root)
    assert not duplicates.review_button.isEnabled()
    worker = window.task_manager.current(DirectoryScanWorker)
    assert worker is not None
    assert started.wait(1)

    window._handle_scan_button()
    _wait_for_worker(application, worker)

    assert window.task_manager.current(DirectoryScanWorker) is None
    assert window._status_badge.text() == "SCAN CANCELLED"
    assert window._scan_button.isEnabled()
    assert not window._progress_bar.isVisible()
    assert files_page._model.rowCount() == 2
    assert window.workspace.duplicates is result and duplicates.review_button.isEnabled()
    dashboard = window._pages["Dashboard"]
    assert str(cancelled_root) in dashboard.run_details.text()
    assert str(inventory_root) in dashboard.inventory_details.text()
    assert str(inventory_root) in window._header_subtitle.text()


def test_scan_worker_reports_filesystem_errors(tmp_path: Path) -> None:
    directory = tmp_path / "missing"
    worker = DirectoryScanWorker(directory)
    failures = QSignalSpy(worker.failed)

    worker.run()

    assert failures.count() == 1
    assert failures.at(0)[0] == directory
    assert "Directory not found" in failures.at(0)[1]


@pytest.mark.parametrize("change", ["size", "mtime", "replacement", "missing", "unreadable"])
def test_preview_refreshes_after_external_change(application, tmp_path, monkeypatch, change):
    original = tmp_path / "a.txt"
    other = tmp_path / "b.txt"
    original.write_text("old content")
    other.write_text("other")
    files = []
    for path in (original, other):
        metadata = analyze_file(path, extract_content=False)
        files.append(ClassifiedFile(metadata, RuleBasedClassifier().classify(metadata)))
    window = MainWindow()
    page = window._pages["My Files"]

    def drain():
        for _ in range(5):
            if page._preview_worker is not None:
                _wait_for_worker(application, page._preview_worker)

    try:
        page.set_scan_result(tmp_path, files)
        assert not page.preview_progress.isHidden()
        drain()
        assert page.preview_progress.isHidden()
        assert "old content" in page._preview.toPlainText()
        old_stat = original.stat()
        if change == "size":
            original.write_text("updated longer content")
            os.utime(original, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        elif change == "mtime":
            original.write_text("new content")
            os.utime(original, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))
        elif change == "replacement":
            replacement = tmp_path / "replacement"
            replacement.write_text("new content")
            os.utime(replacement, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            replacement.replace(original)
        elif change == "missing":
            original.unlink()
        else:
            real_open = os.open
            def denied(path, *args, **kwargs):
                if path == original:
                    raise PermissionError("Access denied")
                return real_open(path, *args, **kwargs)
            monkeypatch.setattr(os, "open", denied)
        page._table.setCurrentIndex(page._model.index(1, 0))
        drain()
        page._table.setCurrentIndex(page._model.index(0, 0))
        drain()
        text = page._preview.toPlainText()
        assert "old content" not in text
        assert {"size": "updated longer content", "mtime": "new content", "replacement": "new content",
                "missing": "Could not read", "unreadable": "Could not read"}[change] in text
    finally:
        window.close()


def test_organizer_replaces_plan_after_completed_scan(application, tmp_path, monkeypatch):
    from test_moves import user_file
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    user_file(first / "report.txt", "report")
    window = MainWindow()
    try:
        window._show_page("AI Organizer")
        page = window._pages["AI Organizer"]
        window._start_scan(first)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        wait_plan(application, page)
        assert page.model.rowCount() == 1
        row = lambda col: page.model.index(0, col).data()
        assert row(0) == "report.txt"
        assert row(1) == str(Path("Organized") / "Documents" / "report.txt")
        assert row(3) == "READY"
        assert not (first / "Organized").exists()
        window._start_scan(second)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        wait_plan(application, page)
        assert page.model.rowCount() == 0
        assert page.model.rows == ()
    finally:
        window.close()


def test_dashboard_distribution_details_refresh(application, tmp_path):
    from dataclasses import replace

    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    code = tmp_path / "script.py"
    first.write_text("abc")
    second.write_text("longer")
    code.write_text("pass")
    classifier = RuleBasedClassifier()
    files = []
    for path in (first, second, code):
        metadata = analyze_file(path, extract_content=False)
        if path == second:
            metadata = replace(metadata, size_bytes=None)
        files.append(ClassifiedFile(metadata, classifier.classify(metadata)))
    dashboard = DashboardPage()
    from datetime import datetime

    dashboard.set_scan_result(tmp_path, files, 1, datetime.now(), 0)
    documents = dashboard.categories.topLevelItem(0)
    assert documents.text(0) == "Documents"
    assert documents.text(1) == "2"
    assert documents.text(2) == "3 B (1/2)"
    assert documents.text(3) == ".txt (2)"
    graphs = dashboard.graphs
    assert graphs.canvas.mode == "Donut"
    assert graphs.canvas.total_label == "7 B"
    assert graphs.legend.topLevelItem(0).text(0) == "Code"
    assert graphs.insight.text() == "Code uses 57% of\nscanned storage"
    controls = {button.text(): button for button in graphs.findChildren(QPushButton)}
    controls["File count"].click()
    assert graphs.canvas.total_label == "3"
    assert graphs.legend.topLevelItem(0).text(0) == "Documents"
    assert graphs.insight.text() == "67% of scanned files\nare in Documents"
    for mode in ("Bar", "Treemap"):
        controls[mode].click()
        assert graphs.canvas.mode == mode
    dashboard.set_scan_result(tmp_path, [], 1, datetime.now(), 0)
    assert dashboard.categories.topLevelItem(0).text(1) == "0"
    assert "0 files" in dashboard.inventory_details.text()
    assert graphs.canvas.entries == []
    assert "No files" in graphs.empty.text()


def test_overview_chart_and_tree_use_completed_inventory(application, tmp_path):
    from datetime import datetime
    from filemind.categorizer.classifier import KNOWN_CATEGORIES

    folder = tmp_path / "Downloads"
    nested = folder / "test files"
    nested.mkdir(parents=True)
    files = []
    for path in (nested / "test1.txt", folder / "other.txt", folder / "model.glb"):
        path.touch()
        metadata = analyze_file(path, extract_content=False)
        files.append(ClassifiedFile(metadata, RuleBasedClassifier().classify(metadata)))

    dashboard = DashboardPage()
    dashboard.set_scan_result(folder, files, 2, datetime.now(), 0)
    chart = dashboard.categories
    rows = {chart.topLevelItem(index).text(0): chart.topLevelItem(index)
            for index in range(chart.topLevelItemCount())}
    assert rows.keys() == KNOWN_CATEGORIES
    assert rows["Documents"].text(1) == "2"
    assert rows["Documents"].text(4) == "█" * 12
    assert rows["3D Models"].text(4) == "█" * 6 + "░" * 6
    assert "66.7%" in rows["Documents"].toolTip(4)
    assert rows["Fonts"].text(1) == "0"
    assert rows["Fonts"].text(4) == "░" * 12

    tree = dashboard.file_tree.model()
    root = tree.index(0, 0)
    assert root.data() == "Downloads/"
    assert dashboard.file_tree.isExpanded(root)
    branch = tree.index(0, 0, root)
    assert branch.data() == "test files/"
    leaf = tree.index(0, 0, branch)
    assert leaf.data() == "test1.txt"
    assert leaf.data(Qt.ItemDataRole.ToolTipRole) == str(nested / "test1.txt")
    assert tree.parent(leaf) == branch
    assert tree.rowCount(leaf) == 0
    assert tree.rowCount(root) == 3

    dashboard.set_scan_result(tmp_path, [], 1, datetime.now(), 0)
    assert tree.rowCount(tree.index(0, 0)) == 0


def test_scan_warning_report_and_failed_rescan_keep_inventory(application, tmp_path, monkeypatch):
    from filemind.scanner.scanner import ScanIssue, scan_directory

    root = tmp_path / "inventory"
    root.mkdir()
    missing_file = root / "missing.txt"
    unreadable_folder = root / "private"
    issue = ScanIssue(unreadable_folder, "Permission denied")

    def scan_with_warnings(directory, **kwargs):
        if directory == root:
            return ScanResult(root, (missing_file,), (issue,), 2, False)
        return scan_directory(directory, **kwargs)

    monkeypatch.setattr("filemind.scan_workflow.scan_directory", scan_with_warnings)
    window = MainWindow(tmp_path / "history.db")
    try:
        dashboard = window._pages["Dashboard"]
        window._start_scan(root)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window._stack.currentWidget() is dashboard
        assert dashboard.warnings.topLevelItem(0).text(1) == str(unreadable_folder)
        assert dashboard.warnings.topLevelItem(1).text(0) == "Metadata"
        assert "0/1 sizes" in dashboard.inventory_details.text()
        log = json.loads(window.workspace.attempt.log_path.read_text(encoding="utf-8"))
        assert log["status"] == "Completed with warnings"
        assert log["warnings"][0] == {
            "stage": "discovery", "path": str(unreadable_folder), "reason": "Permission denied",
        }

        failed = tmp_path / "unavailable"
        failed.mkdir()
        import os
        original = os.scandir

        def deny_root(path):
            if path == failed:
                raise PermissionError("denied at enumeration")
            return original(path)

        monkeypatch.setattr(os, "scandir", deny_root)
        window._start_scan(failed)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert dashboard.scan_status.text() == "Failed"
        log = json.loads(window.workspace.attempt.log_path.read_text(encoding="utf-8"))
        assert log["status"] == "Failed" and log["scan_root"] == str(failed) and log["error"]
        dashboard.open_scan_log.click()
        dialog = dashboard.findChild(QDialog)
        assert dialog is not None and dialog.isVisible()
        preview = dialog.findChild(QPlainTextEdit)
        assert preview.isReadOnly()
        assert json.loads(preview.toPlainText()) == log
        dialog.close()
        assert dashboard.run_error.text()
        assert str(failed) in dashboard.run_details.text()
        assert str(root) in dashboard.inventory_details.text()
        assert window.workspace.root == root
        assert window._pages["My Files"]._model.rowCount() == 1

        window._rescan_button.click()
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window.workspace.attempt.root == root
        empty = tmp_path / 'empty'
        empty.mkdir()
        window._start_scan(empty)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window.workspace.root == empty and not window.workspace.records
    finally:
        window.close()


def test_retry_failed_folder_preserves_inventory_and_rescan_target(application, tmp_path):
    current, failed = tmp_path / "folder-a", tmp_path / "folder-b"
    current.mkdir()
    first = current / "first.txt"
    first.write_text("current inventory")
    window = MainWindow(tmp_path / "history.db")
    try:
        window.show()
        window._start_scan(current)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        window._start_scan(failed)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window.workspace.attempt.status == "Failed"
        assert window.workspace.root == current
        assert [item.path for item in window.workspace.records] == [first]
        assert window._retry_scan_button.isVisible() and window._retry_scan_button.isEnabled()

        window._retry_scan_button.click()
        assert window.workspace.attempt.root == failed
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window.workspace.attempt.status == "Failed"
        assert window.workspace.root == current

        window._rescan_button.click()
        assert window.workspace.attempt.root == current
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window.workspace.attempt.status == "Completed"
        assert window._retry_scan_button.isEnabled()
        assert window._retry_scan_button.toolTip() == str(failed)

        failed.mkdir()
        second = failed / "second.txt"
        second.write_text("replacement inventory")
        window._retry_scan_button.click()
        assert window.workspace.attempt.root == failed
        assert window.workspace.root == current
        assert [item.path for item in window.workspace.records] == [first]
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window.workspace.attempt.status == "Completed"
        assert window.workspace.root == failed
        assert [item.path for item in window.workspace.records] == [second]
        assert str(failed) in window._pages["Dashboard"].inventory_details.text()
        assert window._retry_scan_button.isHidden()
    finally:
        window.close()


def test_organizer_selection_and_custom_folder(application, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from test_moves import user_file
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / "report.txt"
    user_file(path, "report")
    metadata = analyze_file(path, extract_content=False)
    window = MainWindow()
    window._show_page("AI Organizer")
    page = window._pages["AI Organizer"]
    page.set_scan_result(tmp_path, [ClassifiedFile(metadata, RuleBasedClassifier().classify(metadata))])
    wait_plan(application, page)
    assert len(page.selected_proposals()) == 1
    page.model.setData(page.model.index(0, 0), Qt.Unchecked, Qt.CheckStateRole)
    assert not page.selected_proposals()
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args, **kwargs: ("Documents", True))
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Paperwork", True))
    page._customize_folder()
    wait_plan(application, page)
    assert not page.selected_proposals()
    assert page.model.rows[0].destination == tmp_path / "Organized" / "Paperwork" / "report.txt"
    assert not (tmp_path / "Organized").exists()


def wait_plan(application, page):
    while page.workers:
        worker = next(iter(page.workers))
        _wait_for_worker(application, worker)
    application.processEvents()


def test_old_plan_completion_cannot_replace_new_scan(application, tmp_path):
    from filemind.gui.pages import OrganizerPage

    page = OrganizerPage()
    page.set_active(True)
    page.set_scan_result(tmp_path, [])
    old_generation = page.generation
    page.set_scan_result(tmp_path, [])
    assert not page.plan_progress.isHidden()
    page._accept_plan(old_generation, ("obsolete",), "")
    assert not page.plan_progress.isHidden()
    wait_plan(application, page)
    assert page.plan_progress.isHidden()
    assert page.model.rowCount() == 0


@pytest.mark.parametrize("use_personal", [False, True])
def test_apply_and_undo_through_reopened_history(application, tmp_path, monkeypatch, use_personal):
    from PySide6.QtWidgets import QMessageBox
    from test_moves import user_file

    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, message: pytest.fail(f"{title}: {message}"))

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "Downloads"
    folder.mkdir()
    for name in ("a.pdf", "b.pdf"):
        user_file(folder / name, name)
    documents = tmp_path / "Documents"
    documents.mkdir()
    monkeypatch.setattr("filemind.gui.window.standard_personal_folders", lambda: {"Documents": documents})
    history_path = tmp_path / "history.db"
    window = MainWindow(history_path)
    window._start_scan(folder)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    window._show_page("AI Organizer")
    page = window._pages["AI Organizer"]
    wait_plan(application, page)
    scan_log = json.loads(window.workspace.attempt.log_path.read_text(encoding="utf-8"))
    assert scan_log["scan_root"] == str(folder)
    assert scan_log["files_found"] == 2 and scan_log["categories"] == {"Documents": 2}
    assert not window._pages["Dashboard"].open_scan_log.isHidden()
    assert page.use_personal_folders.isEnabled()
    assert page.model.rows[0].destination == folder / "Organized/Documents/a.pdf"
    if use_personal:
        page.use_personal_folders.click()
        wait_plan(application, page)
        assert page.model.index(0, 1).data() == str(documents / "a.pdf")
    destination = (documents if use_personal else folder / "Organized/Documents") / "a.pdf"
    page.model.setData(page.model.index(1, 0), Qt.Unchecked, Qt.CheckStateRole)
    prompts = []
    responses = iter([QMessageBox.No, QMessageBox.Yes, QMessageBox.Yes])

    def confirm(dialog):
        prompts.append(dialog.text())
        role = QMessageBox.AcceptRole if next(responses) == QMessageBox.Yes else QMessageBox.RejectRole
        QTimer.singleShot(0, next(button for button in dialog.buttons() if dialog.buttonRole(button) == role).click)
        return real_exec(dialog)
    real_exec = QMessageBox.exec
    monkeypatch.setattr(QMessageBox, "exec", confirm)
    page.apply_button.click()
    assert not history_path.exists() and not (folder / "Organized").exists()
    window.reduce_motion = use_personal
    window.show()
    page.apply_button.click()
    assert window._stack.currentWidget() is page
    assert page.move_progress.isVisible()
    expected_animation = QAbstractAnimation.State.Stopped if use_personal else QAbstractAnimation.State.Running
    assert page.move_progress._sweep.state() == expected_animation
    assert "0 / 1 processed" in page.move_status.text()
    _wait_for_worker(application, window.task_manager.current(JournalWorker))
    assert page.move_progress.value() == 1
    assert page.move_progress.isHidden()
    assert page.move_progress._sweep.state() == QAbstractAnimation.State.Stopped
    if window.task_manager.current(DirectoryScanWorker) is not None:
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    wait_plan(application, page)
    assert destination.read_text() == "a.pdf"
    assert (folder / "b.pdf").read_text() == "b.pdf"
    logs = window._journal.log_directory
    log = json.loads(next(logs.glob("*-organize-*.json")).read_text(encoding="utf-8"))
    assert log["files"] == [{
        "source": str(folder / "a.pdf"), "destination": str(destination), "status": "moved", "reason": "",
    }]
    from filemind.gui.log_viewer import LogViewer

    history_page = window._pages["Activity History"]
    history_page.open_logs.click()
    viewer = history_page.findChild(LogViewer)
    assert viewer.isVisible() and viewer.preview.isReadOnly()
    assert (viewer.preview.viewport().graphicsEffect() is None) == use_personal
    assert viewer.files.count() >= 2
    organize_index = viewer.files.findText(next(logs.glob("*-organize-*.json")).name)
    assert organize_index >= 0
    viewer.files.setCurrentIndex(organize_index)
    assert json.loads(viewer.preview.toPlainText()) == log
    viewer.close()
    _close_window(window)
    monkeypatch.setattr("filemind.gui.window.standard_personal_folders", lambda: {})
    reopened = MainWindow(history_path)
    assert not reopened._progress_bar.isHidden()
    assert reopened._progress_bar.accessibleName() == "History check progress"
    _wait_for_worker(application, reopened.task_manager.current(JournalWorker))
    assert reopened._progress_bar.isHidden()
    reopened._buttons["Activity History"].click()
    history = reopened._pages["Activity History"]
    assert history.selected_ids() == [history.model.rows[0]["id"]]
    assert history.button.isEnabled()
    history.button.click()
    assert not history.undo_progress.isHidden()
    assert "0 / 1 processed" in history.undo_status.text()
    _wait_for_worker(application, reopened.task_manager.current(JournalWorker))
    assert history.undo_progress.isHidden()
    assert history.undo_progress.value() == 1
    assert history.model.rows[0]["status"] == "undone"
    assert (folder / "a.pdf").read_text() == "a.pdf"
    assert not destination.exists()
    assert documents.is_dir()
    assert not (folder / "Organized").exists()
    log = json.loads(next(logs.glob("*-undo-*.json")).read_text(encoding="utf-8"))
    assert log["files"][0]["status"] == "undone"
    assert all("1 selected file" in prompt for prompt in prompts)
    assert len(prompts) == 3
    _close_window(reopened)


def test_category_navigation_and_per_folder_preferences(application, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from PySide6.QtCore import QSettings
    from test_moves import user_file

    settings = QSettings(str(tmp_path / "profiles.ini"), QSettings.IniFormat)
    monkeypatch.setattr("filemind.gui.organizer_page.QSettings", lambda *_: settings)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "Documents"
    folder.mkdir()
    user_file(folder / "paper.txt", "document")
    user_file(folder / "app.py", "code")
    window = MainWindow(tmp_path / "history.db")
    window._start_scan(folder)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    window._show_page("AI Organizer")
    page = window._pages["AI Organizer"]
    wait_plan(application, page)
    dashboard = window._pages["Dashboard"]
    node = next(dashboard.categories.topLevelItem(i)
                for i in range(dashboard.categories.topLevelItemCount())
                if dashboard.categories.topLevelItem(i).text(0) == "Documents")
    dashboard.categories.itemActivated.emit(node, 0)
    files = window._pages["My Files"]
    assert window._stack.currentWidget() is files and files._model.rowCount() == 1
    dashboard.review_button.click()
    assert window._stack.currentWidget() is page
    page.select_button.click()
    assert not page.selected_proposals()
    page.select_button.click()
    assert len(page.selected_proposals()) == 2
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: (".py", True))
    page.exclude_button.click()
    wait_plan(application, page)
    assert "1 excluded" in page._summary.text()
    window.close()
    reopened = MainWindow(tmp_path / "history.db")
    reopened._start_scan(folder)
    _wait_for_worker(application, reopened.task_manager.current(DirectoryScanWorker))
    reopened._show_page("AI Organizer")
    page = reopened._pages["AI Organizer"]
    wait_plan(application, page)
    assert [r.current_path.name for r in page.selected_proposals()] == ["paper.txt"]
    page.set_scan_result(tmp_path, [])
    wait_plan(application, page)
    assert not page._excluded_types
    reopened.close()


def test_chart_and_keyboard_legend_choose_category(application):
    from PySide6.QtCore import QPointF
    from filemind.gui.inventory_graphs import InventoryGraphs
    graphs = InventoryGraphs()
    graphs.set_totals({"Documents": (2, 100), "Code": (1, 10)})
    graphs.show()
    spy = QSignalSpy(graphs.canvas.category_requested)
    for button in graphs._mode.buttons():
        button.click()
        application.processEvents()
        canvas = graphs.canvas
        canvas.grab()
        name, region = canvas.regions[0]
        point = next(QPointF(x, y) for x in range(0, canvas.width(), 2)
                     for y in range(0, canvas.height(), 2) if region.contains(QPointF(x, y)))
        QTest.mouseClick(canvas, Qt.LeftButton, pos=point.toPoint())
        assert spy.at(spy.count() - 1) == [name]
    graphs.legend.setCurrentItem(graphs.legend.topLevelItem(1))
    QTest.keyClick(graphs.legend, Qt.Key_Return)
    assert spy.at(spy.count() - 1) == ["Code"]
    graphs.close()


def test_rename_resolves_blocked_rows_and_persists_priority(application, tmp_path, monkeypatch):
    from filemind.gui.pages import OrganizerPage
    from PySide6.QtWidgets import QInputDialog
    from test_moves import classified, user_file
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    page = OrganizerPage()
    page.set_active(True)
    page._settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    paths = [tmp_path / part / "a.txt" for part in ("first", "second")]
    for path in paths:
        path.parent.mkdir()
        user_file(path, "item")
    files = list(map(classified, paths))
    page.set_scan_result(tmp_path, files)
    rules = [{"name": "First", "destination": "Nested/Folder"}, {"name": "Second", "destination": "Other"}]
    monkeypatch.setattr("filemind.gui.organizer_page.edit_rules", lambda *_: rules)
    page.rules_button.click()
    wait_plan(application, page)
    page.blocked.setChecked(True)
    assert all(r.has_conflict for r in page.model.rows)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("renamed.txt", True))
    page._edit_filename()
    wait_plan(application, page)
    assert len(page.selected_proposals()) == 2
    assert all(page.table.isRowHidden(i) for i in range(2))
    assert any(r.destination.name == "renamed.txt" for r in page.selected_proposals())
    page.set_scan_result(tmp_path, files)
    wait_plan(application, page)
    assert page._rules == rules and all("First" in r.reason for r in page.model.rows)


def test_snapshot_dialog_uses_completed_inventory(application, tmp_path):
    from filemind.database.inventory import scan_inventory
    from filemind.gui.inventory_tools import ComparisonDialog
    root = tmp_path / "docs"
    root.mkdir()
    file = root / "letter.txt"
    file.write_text("searchable phrase")
    view = scan_inventory(root, Event())
    db = tmp_path / "inventory.sqlite3"
    dialog = ComparisonDialog(None, view, db)
    _wait_for_worker(application, dialog.task)
    dialog.load_snapshots(True)
    _wait_for_worker(application, dialog.task)
    assert dialog.baseline.count() == 1
    dialog.diff()
    _wait_for_worker(application, dialog.task)
    assert dialog.status.text() == "0 results"
    dialog.close()

def test_duplicate_worker_checks_cancellation_before_publication(application, monkeypatch):
    from filemind.duplicate_detector.detector import DuplicateResult
    worker = DuplicateScanWorker([])
    def cancel_after_grouping(*args, **kwargs):
        worker.cancel()
        return DuplicateResult(("unpublished",), (), 2, False)
    monkeypatch.setattr("filemind.gui.workers.find_duplicates", cancel_after_grouping)
    results = QSignalSpy(worker.completed)
    worker.run()
    result, = results.at(0)
    assert result.cancelled and not result.groups


def test_denied_root_keeps_graph_duplicates_and_organizer(application, tmp_path, monkeypatch):
    from test_moves import user_file
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "files"
    root.mkdir()
    for name in ("a.txt", "b.txt"):
        user_file(root / name, "same")
    window = MainWindow(tmp_path / "moves.db")
    window._start_scan(root)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    window._show_page("AI Organizer")
    page = window._pages["AI Organizer"]
    wait_plan(application, page)
    window._start_duplicate_check()
    _wait_for_worker(application, window.task_manager.current(DuplicateScanWorker))
    duplicates = window._pages["Duplicate Finder"]._tree
    graph = window._pages["Dashboard"].graphs.canvas
    assert duplicates.topLevelItemCount() == 1 and graph.entries and len(page.model.rows) == 2
    inventory, entries, plan = window.workspace.records, list(graph.entries), page.model.rows
    scandir = os.scandir

    def denied(path):
        if path == root:
            raise PermissionError("enumeration denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    window._start_scan(root)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    assert window.workspace.attempt.status == "Failed"
    assert window.workspace.records is inventory and graph.entries == entries
    assert duplicates.topLevelItemCount() == 1 and page.model.rows is plan
    assert window._pages["Duplicate Finder"].review_button.isEnabled()
    window.close()


def test_same_root_rescan_ignores_late_duplicate_result(application, tmp_path, monkeypatch):
    from filemind.gui.cleanup import CleanupDialog

    root = tmp_path / "files"
    root.mkdir()
    first, second = root / "a.bin", root / "b.bin"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    window = MainWindow(tmp_path / "history.db")
    page = window._pages["Duplicate Finder"]
    window._start_scan(root)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    page._find_button.click()
    old_worker = window.task_manager.current(DuplicateScanWorker)
    # Keep the real signal connection alive to deliver a superseded result.
    monkeypatch.setattr(old_worker, "deleteLater", lambda: None)
    _wait_for_worker(application, old_worker)
    old_result = window.workspace.duplicates
    assert old_result.groups and page.review_button.isEnabled()

    second.unlink()
    window._rescan_button.click()
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    assert window.workspace.duplicates is None and not page.review_button.isEnabled()
    page._find_button.click()
    old_worker.completed.emit(old_result)
    assert window.workspace.duplicates is None
    _wait_for_worker(application, window.task_manager.current(DuplicateScanWorker))
    assert window.workspace.duplicates is not None and not window.workspace.duplicates.groups
    assert not page.review_button.isEnabled()

    def review_empty(dialog):
        _wait_for_worker(application, dialog.task)
        assert not dialog.rows and not dialog.selected()

    discovery = Mock(side_effect=AssertionError("Retried an empty duplicate check"))
    monkeypatch.setattr("filemind.cleanup.find_duplicates", discovery)
    opened = Mock(side_effect=review_empty)
    monkeypatch.setattr(CleanupDialog, "exec", lambda dialog: opened(dialog))
    menu = window._pages["My Files"].tools_button.menu()
    next(action for action in menu.actions() if action.text() == "Cleanup…").trigger()
    opened.assert_called_once()
    discovery.assert_not_called()
    window.close()


@pytest.mark.parametrize("replace_at_handoff", [False, True])
def test_review_in_cleanup_reuses_discovery_and_verifies_before_trash(application, tmp_path, monkeypatch, replace_at_handoff):
    from PySide6.QtCore import QFile
    from filemind.cleanup import hash_file
    from filemind.duplicate_detector.detector import find_duplicates
    from filemind.gui.cleanup import CleanupDialog
    from test_moves import user_file

    discovery = Mock(wraps=find_duplicates)
    verification = Mock(wraps=hash_file)
    monkeypatch.setattr("filemind.gui.workers.find_duplicates", discovery)
    monkeypatch.setattr("filemind.cleanup.find_duplicates", discovery)
    monkeypatch.setattr("filemind.cleanup.hash_file", verification)
    trash = Mock(side_effect=AssertionError("Qt received a pathname for Trash"))
    monkeypatch.setattr(QFile, "moveToTrash", trash)
    root = tmp_path / "files"
    root.mkdir()
    first, second, missing = (root / name for name in ("one.bin", "two.bin", "missing.bin"))
    for path in (first, second, missing):
        user_file(path, "same")
    window = MainWindow(tmp_path / "history.db")
    window._start_scan(root)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    missing.unlink()
    window._show_page("Duplicate Finder")
    page = window._pages["Duplicate Finder"]
    assert not page.review_button.isEnabled()
    page._find_button.click()
    _wait_for_worker(application, window.task_manager.current(DuplicateScanWorker))
    assert page.review_button.isEnabled()

    def review(dialog):
        _wait_for_worker(application, dialog.task)
        discovery.assert_called_once()
        verification.assert_not_called()
        assert set(dialog.items) == {first, second}
        assert not dialog.selected()
        trash.assert_not_called()
        assert [issue.path for issue in dialog.issues] == [missing]
        assert first.read_text() == second.read_text() == "same"

        candidate = next(iter(dialog.keepers.values()))
        keeper = next(path for path in dialog.items if path != candidate)
        dialog.table.setCurrentItem(dialog.items[keeper])
        dialog.keep()
        assert not dialog.items[keeper].flags() & Qt.ItemIsUserCheckable
        assert dialog.items[candidate].toolTip(3) == str(keeper)
        dialog.items[candidate].setCheckState(0, Qt.Checked)
        keeper_info = keeper.stat()
        if replace_at_handoff:
            replacement = tmp_path / "replacement"
            user_file(replacement, "unreviewed")
            replacement_info = replacement.stat()
            # This cancellation checkpoint follows the final candidate lstat.
            monkeypatch.setattr("filemind.cleanup.check_cancel", lambda _: replacement.replace(candidate))
        dialog.recheck()
        _wait_for_worker(application, dialog.task)
        assert [call.args[0] for call in verification.call_args_list] == [candidate, keeper]
        trash.assert_not_called()
        assert "Skipped" in dialog.table.topLevelItem(0).text(1)
        assert not dialog.changed
        assert keeper.read_text() == "same" and os.path.samestat(keeper_info, keeper.stat())
        if replace_at_handoff:
            assert candidate.read_text() == "unreviewed"
            assert os.path.samestat(replacement_info, candidate.stat())
        else:
            assert candidate.read_text() == "same"

    monkeypatch.setattr(CleanupDialog, "exec", review)
    page.review_button.click()
    assert first.exists() and second.exists()
    assert window.task_manager.current(DirectoryScanWorker) is None
    discovery.assert_called_once()
    window.close()


def test_closed_organizer_zero_checks_and_rapid_rule_edits(application, tmp_path, monkeypatch):
    from filemind.gui import proposals
    from test_moves import user_file
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "Downloads"
    root.mkdir()
    user_file(root / "note.txt", "hello")
    started, release = Event(), Event()
    plans, checks = [], []
    build = proposals.propose_organization
    availability = proposals.available_personal_folders

    def plan(*args, **kwargs):
        plans.append(kwargs["cancel"])
        if len(plans) == 1:
            started.set()
            assert release.wait(5)
        return build(*args, **kwargs)

    def available(*args):
        checks.append(QThread.currentThread())
        return availability(*args)

    monkeypatch.setattr(proposals, "propose_organization", plan)
    monkeypatch.setattr(proposals, "available_personal_folders", available)
    window = MainWindow(tmp_path / "moves.db")
    page = window._pages["AI Organizer"]
    try:
        window._start_scan(root)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert not plans and not checks and not page.workers
        window._show_page("AI Organizer")
        assert started.wait(3)
        for dest in ("First", "Latest"):
            rules = [dict(name=dest, destination=dest)]
            monkeypatch.setattr("filemind.gui.organizer_page.edit_rules", lambda *_: rules)
            page.rules_button.click()
            assert not page.apply_button.isEnabled()
        assert plans[0].is_set()
        release.set()
        wait_plan(application, page)
        assert len(plans) == 2 and all(t != application.thread() for t in checks)
        assert page.selected_proposals()[0].destination.parent.name == "Latest"
        assert page.apply_button.isEnabled()
    finally:
        release.set()
        window.close()


def test_manual_folder_protection_is_scoped_and_searchable(application, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from test_moves import user_file
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "items"
    folder = root / "photos"
    folder.mkdir(parents=True)
    user_file(folder / "bird.jpg", "bird")
    settings = QSettings(str(tmp_path / "profiles.ini"), QSettings.IniFormat)
    monkeypatch.setattr("filemind.gui.organizer_page.QSettings", lambda *_: settings)
    for first in (True, False):
        window = MainWindow(tmp_path / "moves.db")
        window._start_scan(root)
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        window._show_page("AI Organizer")
        page = window._pages["AI Organizer"]
        wait_plan(application, page)
        if first:
            monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(folder))
            page.keep_button.click()
            wait_plan(application, page)
        assert page.model.index(0, 3).data() == "Kept together"
        assert not page.selected_proposals() and not page.apply_button.isEnabled()
        assert window._pages["My Files"]._model.files[0].metadata.path == folder / "bird.jpg"
        assert window._pages["Dashboard"].graphs.canvas.entries
        page.set_scan_result(folder, [])
        assert not page._kept
        window.close()


def test_unified_search_deduplicates_and_preserves_filters(application, tmp_path, monkeypatch):
    from test_moves import classified
    root = tmp_path / "files"
    root.mkdir()
    for name, body in (("quartz.txt", "quartz here"), ("memo.txt", "quartz too"), ("code.py", "quartz")):
        (root / name).write_text(body)
    window = MainWindow(tmp_path / "moves.db")
    window._show_page("My Files")
    page = window._pages["My Files"]
    def drain():
        while window.task_manager.active:
            _wait_for_worker(application, next(iter(window.task_manager.active)))
    try:
        page.set_scan_result(root, list(map(classified, root.iterdir())))
        drain()
        page._search.setText("quartz")
        page.search_mode.setCurrentText("Both")
        drain()
        assert [i.metadata.name for i in page._model.files] == ["quartz.txt"]
        assert not page.database.exists()
        page.index_button.click()
        drain()
        assert "UTC" in page._index_label.text()
        assert page._model.rowCount() == 3
        page._category_filter.setCurrentText("Documents")
        page.extension.setCurrentText(".txt")
        drain()
        assert [i.metadata.name for i in page._model.files] == ["memo.txt", "quartz.txt"]
        assert "[quartz]" in page._model.index(1, 7).data()
        page._table.setCurrentIndex(page._model.index(1, 0))
        assert "[quartz]" in page.file_details.text()
        page.search_mode.setCurrentText("Contents")
        drain()
        assert page._model.rowCount() == 2 and page.extension.currentText() == ".txt"
        def unavailable(*args):
            raise ValueError("SQLite FTS5 unavailable")
        monkeypatch.setattr("filemind.gui.my_files.search", unavailable)
        page.search_mode.setCurrentText("Both")
        drain()
        assert page._model.rowCount() == 1 and "FTS5" in page._results_label.text()
        page.search_mode.setCurrentText("Name or path")
        assert page._model.files[0].metadata.name == "quartz.txt"
    finally:
        window.close()


def test_folder_backup_dialog_confirms_selected_missing(application, tmp_path, monkeypatch):
    from filemind.gui.inventory_tools import BackupDialog
    from filemind.organizer.organizer import MoveJournal
    from PySide6.QtWidgets import QMessageBox
    from test_moves import user_file
    left, right = tmp_path / "one", tmp_path / "two"
    left.mkdir()
    right.mkdir()
    for name in ("a", "b"):
        user_file(left / name, name)
    dialog = BackupDialog(None, left, MoveJournal(tmp_path / "moves.db"))
    monkeypatch.setattr("filemind.gui.inventory_tools.QFileDialog.getExistingDirectory", lambda *_: str(right))
    dialog.choose()
    _wait_for_worker(application, dialog.task)
    assert dialog.copy_button.isEnabled()
    dialog.table.topLevelItem(0).setCheckState(0, Qt.Unchecked)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
    dialog.copy_button.click()
    assert not list(right.iterdir())
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    dialog.copy_button.click()
    _wait_for_worker(application, dialog.task)
    assert [p.name for p in right.iterdir()] == ["b"]
    dialog.close()


def test_inbox_duplicate_events_decisions_restart_accept_and_undo(application, tmp_path, monkeypatch):
    from test_moves import user_file
    root = tmp_path / "Downloads"
    root.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings = QSettings(str(tmp_path / "inbox.ini"), QSettings.IniFormat)
    monkeypatch.setattr("filemind.gui.inbox.QSettings", lambda *_: settings)
    from PySide6.QtCore import QStandardPaths
    paths = Mock()
    paths.DownloadLocation = QStandardPaths.DownloadLocation
    paths.writableLocation.return_value = str(root)
    monkeypatch.setattr("filemind.gui.inbox.QStandardPaths", paths)
    user_file(root / "existing.txt", "baseline")
    user_file(root / "part.txt.crdownload", "partial")
    db = tmp_path / "moves.db"
    window = MainWindow(db)
    window._show_page("Downloads inbox")
    inbox = window._pages["Downloads inbox"]
    assert not inbox.enabled.isChecked() and inbox.task is None
    def drain():
        while inbox.task:
            _wait_for_worker(application, inbox.task)
    def poll():
        inbox.poll()
        drain()
    def select(name):
        item, = inbox.table.findItems(name, Qt.MatchExactly, 0)
        inbox.table.setCurrentItem(item)
        return item
    inbox.enabled.click()
    inbox.timer.stop()
    drain()
    assert inbox.table.topLevelItemCount() == 0
    user_file(root / "existing.txt", "edited baseline")
    user_file(root / "keep.txt", "still being written")
    user_file(root / "later.txt", "later")
    poll()
    assert not inbox.table.topLevelItemCount()
    user_file(root / "keep.txt", "complete")
    poll()
    assert inbox.table.topLevelItemCount() == 1 and select("later.txt")
    (root / "part.txt.crdownload").rename(root / "part.txt")
    poll()
    poll()
    poll()
    assert inbox.table.topLevelItemCount() == 3
    select("keep.txt")
    inbox.buttons["Keep here"].click()
    drain()
    select("later.txt")
    inbox.buttons["Decide later"].click()
    drain()
    assert select("later.txt").text(3) == "Decide later"
    window.close()

    window = MainWindow(db)
    if window.task_manager.current(JournalWorker):
        _wait_for_worker(application, window.task_manager.current(JournalWorker))
    inbox = window._pages["Downloads inbox"]
    inbox.timer.stop()
    drain()
    window._show_page("Downloads inbox")
    drain()
    assert inbox.enabled.isChecked() and inbox.table.topLevelItemCount() == 2
    assert select("later.txt").text(3) == "Decide later"
    item = select("part.txt")
    assert item.text(1) == str(root / "Organized/Documents/part.txt") and item.text(2)
    monkeypatch.setattr(window, "_confirm_moves", lambda *_: False)
    inbox.buttons["Accept"].click()
    assert window.task_manager.current(JournalWorker) is None and (root / "part.txt").exists()
    monkeypatch.setattr(window, "_confirm_moves", lambda *_: True)
    inbox.buttons["Accept"].click()
    _wait_for_worker(application, window.task_manager.current(JournalWorker))
    history = window._pages["Activity History"]
    assert history.model.rows[0]["status"] == "moved"
    history.button.click()
    _wait_for_worker(application, window.task_manager.current(JournalWorker))
    assert (root / "part.txt").read_text() == "partial"
    window._show_page("Downloads inbox")
    drain()
    poll()
    assert inbox.table.topLevelItemCount() == 1 and select("later.txt")
    window.close()


def test_phrase_editor_loads_legacy_rule_and_shows_match_in_preview(application, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialogButtonBox, QTableWidget
    from test_moves import classified, user_file
    from filemind.gui.pages import OrganizerPage, folder_profile_key
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "Downloads"
    root.mkdir()
    path = root / "note.txt"
    user_file(path, "Invoice PAID in full")
    page = OrganizerPage()
    page._settings = QSettings(str(tmp_path / "rules.ini"), QSettings.IniFormat)
    page._settings.setValue(folder_profile_key(root), json.dumps({
        "rules": [{"name": "Invoices", "destination": "Paid"}]}))
    page.set_active(True)
    page.set_scan_result(root, [classified(path)])
    wait_plan(application, page)
    def enter_phrase():
        dialog = application.activeModalWidget()
        table = dialog.findChild(QTableWidget)
        column = next(c for c in range(table.columnCount()) if table.horizontalHeaderItem(c).text() == "Contains phrase")
        assert table.item(0, column).text() == ""
        table.item(0, column).setText("paid in full")
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Save).click()
    QTimer.singleShot(0, enter_phrase)
    page.rules_button.click()
    wait_plan(application, page)
    assert page.selected_proposals()[0].destination == root / "Organized/Paid/note.txt"
    assert "paid in full" in page.route.text()
    page.close()


def test_inbox_uses_live_identity_and_waits_for_partial_sibling(tmp_path, monkeypatch):
    from contextlib import contextmanager
    import os
    from types import SimpleNamespace
    from filemind.inbox import DownloadsInbox
    from filemind.organizer.organizer import MoveJournal
    from filemind.analyzer.verified import metadata_signature

    root = tmp_path / "Downloads"
    root.mkdir()
    journal = MoveJournal(tmp_path / "moves.db")
    inbox = DownloadsInbox(root, journal)
    real_scandir = os.scandir
    @contextmanager
    def windows_entries(path):
        with real_scandir(path) as entries:
            def entry(item):
                info = item.stat(follow_symlinks=False)
                enumeration = SimpleNamespace(st_mode=info.st_mode, st_dev=0, st_ino=0,
                    st_size=info.st_size, st_mtime_ns=info.st_mtime_ns, st_file_attributes=0)
                return SimpleNamespace(name=item.name, stat=lambda **_: enumeration)
            yield (entry(item) for item in entries)
    monkeypatch.setattr(os, "scandir", windows_entries)
    event = Event()
    assert inbox.poll(event, {}) == []
    path = root / "café.txt"
    path.write_text("Straße", encoding="utf-8")
    partial = root / "café.txt.part"
    partial.touch()
    assert inbox.poll(event, {}) == inbox.poll(event, {}) == []
    partial.unlink()
    assert inbox.poll(event, {}) == []
    item, = inbox.poll(event, {}, review=True)
    assert item[1] == path and metadata_signature(item[3]) == inbox.previous[path]
    assert inbox.poll(event, {}, review=True) == [item]
    inbox.decide(item[0], "Decide later")
    restarted = DownloadsInbox(root, journal)
    resumed, = restarted.poll(event, {}, review=True)
    assert resumed[:3] == (item[0], path, "Decide later")


@pytest.mark.parametrize("operation", ["scan", "journal"])
def test_foreground_close_waits_for_worker(application, tmp_path, monkeypatch, operation):
    window = MainWindow(tmp_path / "journal.db")
    window.show()
    entered, finish = Event(), Event()
    ready = QSignalSpy(window.task_manager.shutdown_ready)

    def hold():
        entered.set()
        assert finish.wait(5)

    if operation == "journal":
        monkeypatch.setattr(window._journal, "reconcile", hold)
        window._run_journal("reconcile")
        worker = window.task_manager.current(JournalWorker)
        cancelled = worker.cancel
    else:
        def scan(directory, *, cancellation_event, **kwargs):
            hold()
            return ScanResult(directory, (), (), 1, cancellation_event.is_set())

        monkeypatch.setattr("filemind.scan_workflow.scan_directory", scan)
        window._start_scan(tmp_path)
        worker = window.task_manager.current(DirectoryScanWorker)
        cancelled = worker.token

    destroyed = QSignalSpy(worker.destroyed)
    try:
        assert entered.wait(5)
        assert not window.close()
        assert not window.close()
        application.processEvents()
        assert cancelled.is_set() and window.isVisible()
        assert ready.count() == 0 and not window.task_manager.foreground_available
        window._start_scan(tmp_path)
        assert window.task_manager.current(type(worker)) is worker
    finally:
        finish.set()
        _wait_for_worker(application, worker)
    application.processEvents()
    assert ready.count() == 1 and not window.isVisible()
    assert window.workspace.root is None
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert destroyed.count() == 1


def test_journal_followup_scan_ignores_stale_workers(application, tmp_path, monkeypatch):
    from filemind.scanner.scanner import scan_directory
    root = tmp_path / "files"
    root.mkdir()
    first = root / "first.txt"
    first.write_text("first")
    window = MainWindow(tmp_path / "journal.db")
    window._start_scan(root)
    old_scan = window.task_manager.current(DirectoryScanWorker)
    # Keep the old signal senders alive to deliver callbacks after replacement.
    monkeypatch.setattr(old_scan, "deleteLater", lambda: None)
    _wait_for_worker(application, old_scan)
    second = root / "second.txt"
    second.write_text("second")
    entered, finish = Event(), Event()

    def hold(directory, **kwargs):
        entered.set()
        assert finish.wait(5)
        return scan_directory(directory, **kwargs)

    monkeypatch.setattr("filemind.scan_workflow.scan_directory", hold)
    window._run_journal("undo", [])
    journal_worker = window.task_manager.current(JournalWorker)
    monkeypatch.setattr(journal_worker, "deleteLater", lambda: None)
    _wait_for_worker(application, journal_worker)
    current = window.task_manager.current(DirectoryScanWorker)
    try:
        assert current is not None and current is not old_scan and entered.wait(5)
        old_scan.completed.emit(tmp_path, [], ())
        old_scan.finished.emit()
        journal_worker.finished.emit()
        application.processEvents()
        assert window.task_manager.current(DirectoryScanWorker) is current and not window.task_manager.foreground_available
        assert window.workspace.root == root
        assert [record.path for record in window.workspace.records] == [first]
    finally:
        finish.set()
        if current is not None:
            _wait_for_worker(application, current)
    old_scan.completed.emit(tmp_path, [], ())
    application.processEvents()
    assert window.task_manager.foreground_available and window.workspace.root == root
    assert {record.path for record in window.workspace.records} == {first, second}
    window.close()


def test_close_during_transfer_cancels_and_finishes_shutdown(application, tmp_path, monkeypatch):
    from filemind.analyzer.verified import check_cancel
    window = MainWindow(tmp_path / "journal.db")
    window.show()
    entered = Event()
    def transfer(*args, cancel):
        entered.set()
        assert cancel.wait(5)
        check_cancel(cancel)
    monkeypatch.setattr(window._journal, "transfer", transfer)
    window._run_journal("transfer")
    worker = window.task_manager.current(JournalWorker)
    assert entered.wait(5)
    assert not window.close()
    _wait_for_worker(application, worker)
    application.processEvents()
    assert worker.cancel.is_set() and window.task_manager.current(JournalWorker) is None and not window.isVisible()


def test_backup_dialog_reports_partial_success(application, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from filemind.gui.inventory_tools import BackupDialog
    from filemind.organizer.organizer import MoveJournal
    from test_moves import user_file
    left, right = tmp_path / "source", tmp_path / "destination"
    left.mkdir()
    right.mkdir()
    for name in ("a", "b"):
        user_file(left / name, "original")
    dialog = BackupDialog(None, left, MoveJournal(tmp_path / "journal.db"))
    dialog.destination = right
    dialog.preview()
    _wait_for_worker(application, dialog.task)
    (right / "a").write_bytes(b"other")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    dialog.copy()
    _wait_for_worker(application, dialog.task)
    assert "1 copied" in dialog.status.text() and "1 destination conflict" in dialog.status.text()
    assert dialog.table.topLevelItem(0).text(1).startswith("Destination conflict")
    assert dialog.table.topLevelItem(1).text(1) == "Copied"
    assert dialog.preview_button.isEnabled() and not dialog.copy_button.isEnabled()
    assert (right / "a").read_bytes() == b"other"
    dialog.close()


def test_close_with_modal_backup_waits_for_outcome(application, tmp_path):
    from filemind.gui.inventory_tools import BackupDialog
    window = MainWindow(tmp_path / "journal.db")
    window.show()
    dialog = BackupDialog(window, tmp_path, window._journal)
    entered, completed = Event(), []
    def copy(cancel):
        entered.set()
        assert cancel.wait(5)
        return "partial result"
    dialog.run_task(copy, completed.append, mutates=True)
    worker = dialog.task
    assert entered.wait(5)
    QTimer.singleShot(0, window.close)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(dialog.reject)
    timeout.start(5000)
    dialog.exec()
    assert timeout.isActive(), "Closing the main window should dismiss the completed dialog"
    timeout.stop()
    application.processEvents()
    assert worker.cancel.is_set() and completed == ["partial result"]
    assert dialog.task is None and not window.isVisible()



def test_task_manager_conflict_safe_point_and_shutdown(application):
    from filemind.analyzer.verified import check_cancel
    from filemind.gui.tasks import Task, TaskManager, TaskState

    manager = TaskManager()
    entered, finish = Event(), Event()

    def hold(cancel):
        entered.set()
        assert finish.wait(5)
        check_cancel(cancel)

    active = Task(None, hold)
    other = Task(None, lambda _: 42)
    assert active.state == TaskState.PENDING
    manager.start(active, foreground=True)
    try:
        assert entered.wait(5) and active.state == TaskState.RUNNING
        with pytest.raises(RuntimeError, match="busy"):
            manager.start(other, foreground=True)
        assert other.state == TaskState.PENDING
        manager.start(other)
        assert other.wait(5000) and other.value == 42 and other.state == TaskState.COMPLETED
        assert active in manager.shutdown()
        assert active.state == TaskState.CANCELLING
        with pytest.raises(RuntimeError, match="closing"):
            manager.start(Task(None, lambda _: None))
    finally:
        finish.set()
        assert active.wait(5000)
    application.processEvents()
    assert active.state == TaskState.CANCELLED and active.error == "Cancelled"
    assert not manager.active and manager.foreground is None

    def fail(_):
        raise ValueError("read failed")

    failed = Task(None, fail)
    failed.run()
    assert failed.state == TaskState.FAILED and failed.error == "read failed"


def test_task_manager_owns_worker_until_ui_completion(application):
    from PySide6.QtCore import QCoreApplication, QEvent, QObject
    from filemind.gui.tasks import Task, TaskManager

    manager, owner = TaskManager(), QObject()
    worker = Task(owner, lambda _: 17)
    observed = []
    worker.on_finished(owner, lambda: observed.append((worker.value, QThread.currentThread())))
    manager.start(worker)
    assert worker.parent() is manager
    assert worker.wait(5000)
    application.processEvents()
    assert observed == [(17, application.thread())]
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not isValid(worker) and not manager.active
    assert manager.shutdown() == ()


@pytest.mark.parametrize("ambiguous", [False, True], ids=["offline-reconnect", "ambiguous"])
def test_history_rechecks_interrupted_transfer(application, tmp_path, monkeypatch, ambiguous):
    from filemind.organizer import transfers
    from filemind.organizer.organizer import MoveJournal
    from test_moves import user_file

    source = tmp_path / "source.txt"
    user_file(source, "payload")
    destination = tmp_path / "drive" / "copy.txt"
    destination.parent.mkdir()
    journal = MoveJournal(tmp_path / "history.db")
    publish = transfers.publish

    def interrupted(*args):
        publish(*args)
        raise SystemExit()

    with monkeypatch.context() as patch:
        patch.setattr(transfers, "publish", interrupted)
        with pytest.raises(SystemExit):
            journal.transfer(source, destination, analyze_file(source), "move")
    offline = tmp_path / "disconnected"
    if ambiguous:
        destination.write_text("replacement")
    else:
        destination.parent.rename(offline)

    window = MainWindow(journal.database)
    _wait_for_worker(application, window.task_manager.current(JournalWorker))
    page = window._pages["Activity History"]
    assert page.model.rows[0]["status"] == "transfer pending"
    assert page.recheck.isEnabled() and not page.button.isEnabled()
    assert str(source) in page.details.text() and str(destination) in page.details.text()
    assert page.model.rows[0]["reason"] in page.details.text()
    assert "Unknown — not verified" in page.details.text()
    if ambiguous:
        assert "Verified at last check" in page.details.text()
    else:
        assert "Verified at last check" not in page.details.text()

    opened = []
    warnings = []
    monkeypatch.setattr("filemind.gui.history.QDesktopServices.openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True)
    monkeypatch.setattr("filemind.gui.history.QMessageBox.warning", lambda *args: warnings.append(args))
    page.locations.setCurrentIndex(page.locations.findData(str(destination)))
    page.reveal_location.click()
    assert opened == ([destination.parent] if ambiguous else [])
    assert bool(warnings) is (not ambiguous)

    # The same action must respect the journal lock while another operation owns it.
    snapshot = page.model.rows[0]["recovery_check"]
    with journal.store.mutation():
        page.recheck.click()
        _wait_for_worker(application, window.task_manager.current(JournalWorker))
    assert page.model.rows[0]["recovery_check"] == snapshot
    if not ambiguous:
        offline.rename(destination.parent)
    for _ in range(2):
        page.recheck.click() if page.recheck.isEnabled() else window._run_journal("reconcile")
        _wait_for_worker(application, window.task_manager.current(JournalWorker))
        row = page.model.rows[0]
        assert row["status"] == ("transfer pending" if ambiguous else "copied")
        observed = json.loads(row["recovery_check"])["locations"]
        assert observed[str(source)] == "verified"
        assert observed[str(destination)] == ("unknown" if ambiguous else "verified")
        assert source.read_text() == "payload"
        assert destination.read_text() == ("replacement" if ambiguous else "payload")
    assert page.recheck.isEnabled() is ambiguous
    assert page.button.isEnabled() is (not ambiguous)
    window.close()



def test_history_legacy_review_has_no_invented_locations(application):
    from filemind.gui.history import ActivityHistoryPage
    page = ActivityHistoryPage()
    page.show_rows([{"id": 1, "batch": "old", "created": "2026-01-01",
                     "original": "/recorded/<source>", "destination": "/recorded/destination",
                     "status": "needs review", "reason": "Inspect uncertain operation"}])
    assert page.recheck.isEnabled() and not page.button.isEnabled()
    assert "Inspect uncertain operation" in page.details.text()
    assert "Not recorded" in page.details.text()
    assert page.details.text().count("Unknown ") == 2
    assert "Verified at last check" not in page.details.text()
    assert page.details.textFormat() == Qt.PlainText
    page.show_rows([])
    assert not page.recheck.isEnabled() and not page.reveal_location.isEnabled()
    page.close()


def _use_workspaces(window, monkeypatch, action):
    from filemind.gui.saved_workspaces import SavedWorkspacesDialog

    def interact(dialog):
        action(dialog)
        return dialog.result()

    with monkeypatch.context() as patch:
        patch.setattr(SavedWorkspacesDialog, "exec", interact)
        window._show_workspaces()


def test_saved_workspace_persists_and_reopens_with_selected_snapshot(application, tmp_path, monkeypatch):
    from filemind.database.inventory import snapshots
    from filemind.gui.inventory_tools import ComparisonDialog

    settings_path = str(tmp_path / "folder-profiles.ini")
    folder = tmp_path / "Documents"
    folder.mkdir()
    original = folder / "letter.txt"
    original.write_text("before")
    window = MainWindow(tmp_path / "history.sqlite3")
    window._workspace_settings = QSettings(settings_path, QSettings.IniFormat)
    window._start_scan(folder)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    database = window._pages["My Files"].database
    first = snapshots(database, window.workspace.view, True)[0]
    snapshots(database, window.workspace.view, True)

    monkeypatch.setattr("filemind.gui.saved_workspaces.QInputDialog.getText",
                        lambda *args, **kwargs: ("Letters & notes", True))

    def save(dialog):
        dialog.baseline.setCurrentIndex(dialog.baseline.findData(first[0]))
        assert dialog.baseline.currentData() == first[0]
        dialog.save.click()
        assert dialog.table.currentItem().text(0) == "Letters & notes"

    _use_workspaces(window, monkeypatch, save)
    window.close()
    original.unlink()
    new = folder / "notes.txt"
    new.write_text("after")
    reopened = MainWindow(tmp_path / "history.sqlite3")
    reopened._workspace_settings = QSettings(settings_path, QSettings.IniFormat)

    def start(dialog):
        assert not dialog.save.isEnabled()
        assert dialog.table.currentItem().text(0) == "Letters & notes"
        assert dialog.table.currentItem().text(1) == str(folder)
        dialog.reopen.click()

    _use_workspaces(reopened, monkeypatch, start)
    _wait_for_worker(application, reopened.task_manager.current(DirectoryScanWorker))
    assert reopened.workspace.root == folder
    assert [file.path for file in reopened.workspace.records] == [new]

    def compare(dialog):
        _wait_for_worker(application, dialog.task)
        assert dialog.baseline.currentData() == first[0]
        dialog.diff_button.click()
        _wait_for_worker(application, dialog.task)
        assert dialog.status.text() == "2 results"
        return 0

    with monkeypatch.context() as patch:
        patch.setattr(ComparisonDialog, "exec", compare)
        reopened._compare_inventory()

    _use_workspaces(reopened, monkeypatch, lambda dialog: dialog.remove.click())
    reopened.close()
    restarted = MainWindow(tmp_path / "history.sqlite3")
    restarted._workspace_settings = QSettings(settings_path, QSettings.IniFormat)

    def empty(dialog):
        assert dialog.table.topLevelItemCount() == 0
        assert not dialog.reopen.isEnabled()

    _use_workspaces(restarted, monkeypatch, empty)
    assert len(snapshots(database, window.workspace.view)) == 2
    assert new.read_text() == "after"
    restarted.close()


@pytest.mark.parametrize("missing", ["folder", "snapshot"])
def test_saved_workspace_with_unavailable_folder_or_baseline(application, tmp_path, monkeypatch, missing):
    import sqlite3
    from contextlib import closing

    from filemind.database.inventory import snapshots
    from filemind.gui.inventory_tools import ComparisonDialog

    folder = tmp_path / "drive"
    folder.mkdir()
    (folder / "test.txt").write_text("data")
    current = tmp_path / "scan-a"
    current.mkdir()
    window = MainWindow(tmp_path / "history.sqlite3")
    window._workspace_settings = QSettings(str(tmp_path / "profiles.ini"), QSettings.IniFormat)
    window._start_scan(folder)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    view = window.workspace.view
    database = window._pages["My Files"].database
    baseline = snapshots(database, view, True)[0]
    other = snapshots(database, view, True)[0]
    monkeypatch.setattr("filemind.gui.saved_workspaces.QInputDialog.getText",
                        lambda *args, **kwargs: ("Saved drive", True))

    def save(dialog):
        dialog.baseline.setCurrentIndex(dialog.baseline.findData(baseline[0]))
        dialog.save.click()

    _use_workspaces(window, monkeypatch, save)
    window._start_scan(current)
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))

    offline = tmp_path / "offline"
    if missing == "folder":
        folder.rename(offline)
    else:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DELETE FROM snapshots WHERE id=?", (baseline[0],))

    _use_workspaces(window, monkeypatch, lambda dialog: dialog.reopen.click())
    _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
    if missing == "folder":
        assert window.workspace.root == current
        assert window._retry_scan_button.isEnabled() and not window._retry_scan_button.isHidden()
        assert "Retry failed scan" in window.statusBar().currentMessage()

        def retained(dialog):
            assert dialog.selected_workspace().root == folder
            assert dialog.selected_workspace().baseline == baseline

        _use_workspaces(window, monkeypatch, retained)
        offline.rename(folder)
        window._retry_scan_button.click()
        _wait_for_worker(application, window.task_manager.current(DirectoryScanWorker))
        assert window._retry_scan_button.isHidden()
    else:
        assert "baseline unavailable" in window.statusBar().currentMessage()

    assert window.workspace.root == folder
    assert window._inventory_workspace.baseline == baseline

    def compare(dialog):
        _wait_for_worker(application, dialog.task)
        if missing == "folder":
            assert dialog.baseline.currentData() == baseline[0]
        else:
            assert dialog.baseline.findData(other[0]) >= 0
            assert dialog.baseline.currentIndex() == -1
            assert not dialog.diff_button.isEnabled()
            assert "baseline unavailable" in dialog.status.text()
        return 0

    with monkeypatch.context() as patch:
        patch.setattr(ComparisonDialog, "exec", compare)
        window._compare_inventory()
    window.close()
