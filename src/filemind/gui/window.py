"""Main application window and persistent navigation."""

import logging
import sqlite3
from time import monotonic
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QSize, QSettings, QStandardPaths, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from filemind.database.inventory import snapshot_entries
from filemind.gui.saved_workspaces import SavedWorkspacesDialog
from filemind.gui.tasks import TaskManager
from filemind.gui.theme import fixed_font
from filemind.gui.components import FeedbackButton, StatusBadge
from filemind.gui.icons import navigation_icon
from filemind.gui.motion import ScanProgress, SnapshotTransition, can_animate
from filemind.categorizer.classifier import ClassifiedFile
from filemind.duplicate_detector.detector import DuplicateProgress, DuplicateResult
from filemind.gui.inventory_tools import BackupDialog, ComparisonDialog, ToolDialog
from filemind.gui.cleanup import CleanupDialog
from filemind.gui.history import JournalWorker
from filemind.organizer.organizer import MoveJournal
from filemind.gui.pages import (
    DashboardPage,
    DuplicateFinderPage,
    MyFilesPage,
    folder_profile,
    PAGE_FACTORIES,
)
from filemind.workspace import Workspace
from filemind.scanner.scanner import ScanIssue
from filemind.gui.workers import DirectoryScanWorker, DuplicateScanWorker


LOGGER = logging.getLogger(__name__)


def standard_personal_folders():
    locations = {
        "Documents": QStandardPaths.DocumentsLocation,
        "Images": QStandardPaths.PicturesLocation,
        "Audio": QStandardPaths.MusicLocation,
        "Video": QStandardPaths.MoviesLocation,
    }
    folders = {}
    for category, location in locations.items():
        path = QStandardPaths.writableLocation(location)
        if path:
            folders[category] = Path(path)
    return folders


PAGE_LABELS = {
    "Dashboard": "Overview",
    "AI Organizer": "Organizer",
    "Duplicate Finder": "Duplicates",
    "Activity History": "History && undo",
    "Settings": "About",
}

NAV_ITEMS = (
    ("Dashboard", "⌂"),
    ("My Files", "▤"),
    ("AI Organizer", "✦"),
    ("Duplicate Finder", "⧉"),
    ("Downloads inbox", "↓"),
    ("Activity History", "◷"),
    ("Settings", "⚙"),
)


class WorkspacePages(QStackedWidget):
    """Let the scroll area size itself to the visible stage."""
    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else QSize(0, 0)


class MainWindow(QMainWindow):
    def __init__(self, history_path=None) -> None:
        super().__init__()
        self.setWindowTitle("FileMind")
        self.setMinimumSize(760, 530)
        self.resize(1280, 820)

        root = QWidget()
        root.setObjectName("AppRoot")
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self._buttons: dict[str, QPushButton] = {}
        self._pages: dict[str, QWidget] = {}
        self._stack = WorkspacePages(self)
        self._stack.setObjectName("WorkspacePages")
        self._stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self._page_transition = SnapshotTransition(self._stack)
        self.workspace = Workspace()
        self.task_manager = TaskManager(self)
        self._scan_workspace = self._inventory_workspace = self._failed_workspace = None
        self._workspace_settings = QSettings("FileMind", "FolderProfiles")
        self._scan_started = 0.0
        self._appearance = QSettings("FileMind", "Appearance")
        self.reduce_motion = self._appearance.value("reduceMotion", False, type=bool)
        if history_path is None:
            location = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
            history_path = Path(location) / "moves.sqlite3"
        self._personal_folders = standard_personal_folders()
        self._journal = MoveJournal(history_path, self._personal_folders.values())
        root_layout.addWidget(self._build_header())
        body = QHBoxLayout()
        body.setSpacing(0)
        self.rail = self._build_sidebar()
        body.addWidget(self.rail)
        body.addWidget(self._build_content(), 1)
        root_layout.addLayout(body, 1)
        self.setCentralWidget(root)
        self.statusBar().showMessage("LOCAL WORKSPACE   /   Ready")
        self._show_page("Dashboard")
        if self._journal.database.exists():
            self._run_journal("reconcile")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = event.size().width() < 940
        self.rail.setFixedWidth(56 if narrow else 185)
        for name, button in self._buttons.items():
            label = PAGE_LABELS.get(name, name)
            button.setText("" if narrow else label)
            button.setToolTip(label.replace("&&", "&"))
            button.setAccessibleName(label.replace("&&", "&"))
        orientation = Qt.Vertical if narrow else Qt.Horizontal
        self._pages["My Files"].set_orientation(orientation)
        self._pages["AI Organizer"].set_orientation(orientation)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(185)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(8, 24, 8, 12)
        layout.setSpacing(4)
        for title, _ in NAV_ITEMS:
            if title == "Settings":
                layout.addStretch()
            button = FeedbackButton(PAGE_LABELS.get(title, title))
            button.setIcon(navigation_icon(title))
            button.setIconSize(QSize(17, 17))
            button.setObjectName("NavButton")
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, name=title: self._show_page(name))
            self._buttons[title] = button
            layout.addWidget(button)
        return sidebar

    def _build_content(self) -> QWidget:
        content = QWidget()
        content.setObjectName("ContentArea")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)


        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        page_container = QWidget()
        page_container.setObjectName("PageContainer")
        page_layout = QVBoxLayout(page_container)
        page_layout.setContentsMargins(22, 21, 17, 16)
        page_layout.setSpacing(0)

        for page_name, page_factory in PAGE_FACTORIES.items():
            page = page_factory()
            self._pages[page_name] = page
            self._stack.addWidget(page)
        dashboard = self._pages["Dashboard"]
        if isinstance(dashboard, DashboardPage):
            dashboard.scan_requested.connect(self._choose_directory)
            dashboard.downloads_requested.connect(self._scan_downloads)
            dashboard.category_requested.connect(self._browse_category)
            dashboard.browse_requested.connect(lambda: self._show_page("My Files"))
            dashboard.review_requested.connect(lambda: self._show_page("AI Organizer"))
        duplicate_page = self._pages["Duplicate Finder"]
        if isinstance(duplicate_page, DuplicateFinderPage):
            duplicate_page.find_requested.connect(self._handle_duplicate_button)
            duplicate_page.review_requested.connect(lambda: self._cleanup(mode="duplicates"))

        self._pages["My Files"].database = self._journal.database.with_name("inventory.sqlite3")
        tool_button = self._pages["My Files"].tools_button
        menu = QMenu(tool_button)
        menu.addAction("Snapshots and folder comparison…", self._compare_inventory)
        menu.addAction("Cleanup…", self._cleanup)
        menu.addAction("Review old Downloads…", lambda: self._cleanup(mode="age"))
        menu.addAction("Verified folder backup…", self._backup)
        menu.addAction("Verified copy of selected file…", lambda: self._transfer("copy"))
        menu.addAction("Verified move of selected file…", lambda: self._transfer("move"))
        tool_button.setMenu(menu)
        motion = self._pages["Settings"].reduce_motion
        motion.setChecked(self.reduce_motion)
        motion.toggled.connect(self._set_reduce_motion)
        organizer = self._pages["AI Organizer"]
        organizer.personal_folders = self._personal_folders
        organizer.apply_requested.connect(self._apply_moves)
        inbox = self._pages["Downloads inbox"]
        inbox.configure(self._journal, lambda root: folder_profile(QSettings("FileMind", "FolderProfiles"), root))
        inbox.accept_requested.connect(self._accept_download)
        history = self._pages["Activity History"]
        history.undo_requested.connect(self._undo_moves)
        history.recheck_requested.connect(lambda: self._run_journal("reconcile"))
        history.open_logs.clicked.connect(lambda: history.show_logs(self._journal.log_directory))
        page_layout.addWidget(self._stack)
        scroll_area.setWidget(page_container)
        layout.addWidget(scroll_area, 1)
        return content

    def _build_header(self) -> QFrame:
        header = QFrame()
        header.setObjectName("Header")
        header.setMinimumHeight(61)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(18, 8, 18, 8)

        icon = self.windowIcon()
        if not icon.isNull():
            brand_icon = QLabel()
            brand_icon.setPixmap(icon.pixmap(QSize(28, 28), self.devicePixelRatioF()))
            layout.addWidget(brand_icon)
        brand = QLabel("FileMind")
        brand.setObjectName("BrandName")
        layout.addWidget(brand)
        layout.addSpacing(20)
        heading_layout = QVBoxLayout()
        heading_layout.setSpacing(2)
        self._header_title = QLabel()
        self._header_title.setObjectName("HeaderTitle")
        self._header_subtitle = QLabel()
        self._header_subtitle.setObjectName("HeaderSubtitle")
        self._header_subtitle.setFont(fixed_font())
        self._header_subtitle.setMinimumWidth(0)
        self._header_subtitle.setTextFormat(Qt.PlainText)
        self._header_subtitle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        heading_layout.addWidget(self._header_title)
        heading_layout.addWidget(self._header_subtitle)
        layout.addLayout(heading_layout, 1)

        self._status_badge = StatusBadge("LOCAL ONLY")
        self._rescan_button = FeedbackButton("Rescan")
        self._rescan_button.setEnabled(False)
        self._rescan_button.clicked.connect(self._rescan)
        self._retry_scan_button = FeedbackButton("Retry failed scan")
        self._retry_scan_button.clicked.connect(self._retry_scan)
        self._retry_scan_button.setEnabled(False)
        self._retry_scan_button.hide()
        self._progress_bar = ScanProgress()
        self._scan_button = FeedbackButton("Choose folder")
        self._scan_button.setObjectName("PrimaryButton")
        self._scan_button.clicked.connect(self._handle_scan_button)
        self._scan_button.setShortcut("Ctrl+O")
        self._scan_button.setToolTip("Choose a folder or cancel the current scan (Ctrl+O)")
        layout.addWidget(self._status_badge, 0, Qt.AlignVCenter)
        layout.addWidget(self._progress_bar)
        layout.addWidget(self._rescan_button)
        layout.addWidget(self._retry_scan_button)
        workspaces = FeedbackButton("Workspaces")
        workspaces.clicked.connect(self._show_workspaces)
        layout.addWidget(workspaces)
        layout.addWidget(self._scan_button)
        self.statusBar().addPermanentWidget(QLabel("Ctrl+O"))
        return header

    def _show_page(self, page_name: str) -> None:
        page = self._pages[page_name]
        previous = self._stack.currentIndex()
        current = self._stack.indexOf(page)
        snapshot = None
        if current != previous and can_animate(self._stack):
            self._page_transition.clear()
            area = self._stack.visibleRegion().boundingRect()
            if not area.isEmpty():
                snapshot = self._stack.grab(area)
        self._stack.setCurrentWidget(page)
        self._pages["AI Organizer"].set_active(page_name == "AI Organizer")
        self._pages["Downloads inbox"].set_active(page_name == "Downloads inbox")
        self._stack.updateGeometry()
        self._header_title.setText(PAGE_LABELS.get(page_name, page_name).replace("&&", "&"))
        self._show_root()
        for name, button in self._buttons.items():
            button.setChecked(name == page_name)
        if snapshot is not None:
            start = QRectF(area)
            end = start.translated(-20 if current > previous else 20, 0)
            self._page_transition.play(snapshot, start, end, soften=True)

    def _show_root(self):
        root = self.workspace.root
        if root:
            text = f"INVENTORY  {root}"
        elif self.workspace.attempt:
            text = f"SCAN ROOT  {self.workspace.attempt.root}"
        else:
            text = "No folder scanned"
        self._header_subtitle.setText(text)
        self._header_subtitle.setToolTip(text)
        self._header_subtitle.setAccessibleName(text)

    def _set_reduce_motion(self, enabled):
        self.reduce_motion = enabled
        self._appearance.setValue("reduceMotion", enabled)
        for progress in self.findChildren(ScanProgress):
            progress.refresh_motion()
        self._pages["Dashboard"].scan_artwork.refresh_motion()
        if enabled:
            for transition in self.findChildren(SnapshotTransition):
                transition.clear()
            for effect in self.findChildren(QGraphicsOpacityEffect):
                effect.setEnabled(False)
            self._status_badge.update()

    def _confirm_moves(self, verb, count, details):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(f"{verb} selected moves")
        dialog.setText(f"{verb} {count:,} selected file operation(s)?")
        dialog.setDetailedText(details)
        dialog.setInformativeText("Undo a move restores the original. Undo a copy removes the destination after verifying the original."
                                  if verb == "Undo" else
                                  "Move the selected files to their proposed destinations. You can undo completed moves in History & undo.")
        cancel = dialog.addButton(QMessageBox.Cancel)
        accept = dialog.addButton(verb, QMessageBox.AcceptRole)
        accept.setObjectName("ReviewButton")
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        return dialog.clickedButton() == accept

    def _apply_moves(self):
        page = self._pages["AI Organizer"]
        root, selected, metadata = page.move_request()
        details = "\n".join(f"{p.current_path} → {p.destination}" for p in selected)
        if selected and self._confirm_moves("Apply", len(selected), details):
            self._run_journal("apply", root, selected, metadata)

    def _accept_download(self, entry, record, proposal):
        if not self.task_manager.foreground_available:
            self.statusBar().showMessage("Finish the active operation before accepting a download")
            return
        if self._confirm_moves("Apply", 1, f"{record.path} → {proposal.destination}"):
            self._run_journal("apply", record.path.parent, (proposal,), {record.path: record}, entry)

    def _undo_moves(self, ids):
        selected = set(ids)
        rows = self._pages["Activity History"].model.rows
        details = "\n".join(f"{r['status']}: {r['original']} → {r['destination']}" for r in rows if r["id"] in selected)
        if ids and self._confirm_moves("Undo", len(ids), details):
            self._run_journal("undo", ids)

    def _run_journal(self, action, *args):
        if not self.task_manager.foreground_available:
            return
        worker = JournalWorker(self._journal, action, args, self)
        if action == "apply":
            organizer = self._pages["AI Organizer"]
            self._show_page("AI Organizer")
            organizer.begin_moves(len(args[1]))
            worker.progress.connect(organizer.update_move_progress)
        elif action == "undo":
            history = self._pages["Activity History"]
            self._show_page("Activity History")
            history.begin_undo(len(args[0]))
            worker.progress.connect(history.update_undo_progress)
        else:
            self._progress_bar.setAccessibleName("History check progress")
            self._progress_bar.begin()
        if action == "transfer":
            self._cancel_transfer = QPushButton("Cancel transfer")
            self._cancel_transfer.clicked.connect(worker.cancel.set)
            self.statusBar().addPermanentWidget(self._cancel_transfer)
        self.centralWidget().setEnabled(False)
        self._set_status("CHECKING HISTORY" if action == "reconcile" else "PROCESSING MOVES", muted=True)
        worker.finished.connect(self._journal_finished)
        self.task_manager.start(worker, foreground=True)

    def _journal_finished(self):
        worker = self.task_manager.current(JournalWorker)
        self.task_manager.release(worker)
        if worker.action == "transfer":
            self.statusBar().removeWidget(self._cancel_transfer)
            self._cancel_transfer.deleteLater()
        if self.task_manager.closing:
            QTimer.singleShot(0, self.close)
            return
        history = self._pages["Activity History"]
        if worker.action == "apply":
            self._pages["AI Organizer"].end_moves()
        elif worker.action == "undo":
            history.end_undo()
        else:
            self._progress_bar.hide()
        self.centralWidget().setEnabled(True)
        self._set_status("LOCAL ONLY", muted=False)
        if worker.action != "reconcile":
            self._show_page("Activity History")
        if worker.error:
            QMessageBox.warning(self, "Activity History", worker.error)
        if worker.rows is not None:
            history.show_rows(worker.rows, worker.batch,
                              worker.args[0] if worker.action == "undo" else ())
        if worker.cancelled:
            history.summary.setText("Transfer cancelled before publication")
        if worker.action != "reconcile":
            if self._journal.log_error:
                QMessageBox.warning(self, "Activity logs", self._journal.log_error)
            directory = self.workspace.root
            if directory is not None:
                self._rescan()

    def _show_workspaces(self):
        if not self.task_manager.foreground_available:
            self.statusBar().showMessage("Finish the active operation before opening Workspaces")
            return
        dialog = SavedWorkspacesDialog(self, self._workspace_settings, self.workspace.root,
                                       self._pages["My Files"].database, self._inventory_workspace)
        if dialog.exec() and (workspace := dialog.selected_workspace()) is not None:
            self._start_scan(workspace.root, workspace=workspace)
        dialog.deleteLater()

    def _compare_inventory(self):
        workspace = self._inventory_workspace
        dialog = ComparisonDialog(self, self.workspace.view, self._pages["My Files"].database,
                                  baseline=workspace.baseline if workspace else None)
        dialog.exec()
        dialog.deleteLater()

    def _backup(self):
        dialog = BackupDialog(self, self.workspace.root, self._journal)
        dialog.exec()
        dialog.deleteLater()
        self._run_journal("reconcile")

    def _transfer(self, kind):
        page = self._pages["My Files"]
        record = page.selected_record()
        if record is None:
            self.statusBar().showMessage("Select a file in My Files first")
            return
        folder = QFileDialog.getExistingDirectory(self, f"Destination for verified {kind}")
        if not folder:
            return
        dest = Path(folder) / record.name
        if QMessageBox.question(self, f"Confirm verified {kind}",
                f"{kind.capitalize()} {record.path}\n\nto {dest}?", QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) == QMessageBox.Yes:
            self._run_journal("transfer", record.path, dest, record, kind)

    def _cleanup(self, *, mode="all"):
        if self.workspace.view is None or not self.task_manager.foreground_available:
            return
        result = self.workspace.duplicates
        if mode == "duplicates" and (result is None or not result.groups):
            return
        downloads = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        dialog = CleanupDialog(self, self.workspace.root, self.workspace.records, Path(downloads) if downloads else None,
                               self._journal, duplicate_result=result, mode=mode)
        dialog.exec()
        if dialog.changed:
            self._rescan()
        dialog.deleteLater()

    def _browse_category(self, category):
        page = self._pages["My Files"]
        page.show_category(category)
        self._show_page("My Files")

    def _scan_downloads(self):
        location = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        if location and Path(location).is_dir():
            self._start_scan(Path(location))
        else:
            self._choose_directory()

    def _choose_directory(self) -> None:
        if not self.task_manager.foreground_available:
            return

        selected_directory = QFileDialog.getExistingDirectory(
            self,
            "Choose a folder to scan",
        )
        if selected_directory:
            self._start_scan(Path(selected_directory))

    def _handle_scan_button(self) -> None:
        if self.task_manager.current(DuplicateScanWorker) is not None:
            return
        worker = self.task_manager.current(DirectoryScanWorker)
        if worker is not None:
            if worker.isRunning():
                worker.request_cancel()
                self._scan_button.setText("Cancelling...")
                self._scan_button.setEnabled(False)
                self.workspace.attempt.status = "Cancelling"
                self._pages["Dashboard"].show_attempt(self.workspace.attempt)
                self._set_status("CANCELLING", muted=False)
            return
        self._choose_directory()

    def _rescan(self):
        root = self.workspace.root or (self.workspace.attempt.root if self.workspace.attempt else None)
        if root is not None:
            workspace = self._inventory_workspace if self.workspace.root else self._scan_workspace
            self._start_scan(root, workspace=workspace)

    def _retry_scan(self):
        if self.workspace.failed_scan_root is not None:
            self._start_scan(self.workspace.failed_scan_root, workspace=self._failed_workspace)

    def _start_scan(self, directory: Path, *, workspace=None) -> None:
        if not self.task_manager.foreground_available:
            return
        self._scan_workspace = workspace
        attempt = self.workspace.begin_scan(directory)
        self._scan_started = monotonic()
        self._show_root()
        self._rescan_button.setEnabled(False)
        self._retry_scan_button.setEnabled(False)
        worker = DirectoryScanWorker(directory)
        worker.attempt = attempt
        worker.progress.connect(self._on_scan_progress)
        worker.completed.connect(self._on_scan_completed)
        worker.failed.connect(self._on_scan_failed)
        worker.cancelled.connect(self._on_scan_cancelled)
        worker.finished.connect(self._on_scan_worker_finished)
        self._pages["My Files"].tools_button.setEnabled(False)
        self._pages["Duplicate Finder"].setEnabled(False)
        self._pages["AI Organizer"].setEnabled(False)
        self._pages["Activity History"].setEnabled(False)
        self._scan_button.setText("Cancel scan")
        self._scan_button.setEnabled(True)
        self._progress_bar.setAccessibleName("Workspace scan progress")
        self._progress_bar.begin()
        self._set_status("SCANNING", muted=False)

        dashboard = self._pages["Dashboard"]
        if isinstance(dashboard, DashboardPage):
            dashboard.show_attempt(self.workspace.attempt)
        self.task_manager.start(worker, foreground=True)

    def _from_active_worker(self, worker):
        return worker is not None and self.sender() is worker

    def _on_scan_progress(self, stage: str, current: int, total: int, folders: int) -> None:
        if not self._from_active_worker(self.task_manager.current(DirectoryScanWorker)):
            return
        attempt = self.workspace.attempt
        attempt.folders = folders
        cancelling = attempt.status == "Cancelling"
        if stage == "Analyzing":
            attempt.discovered = total
            attempt.processed = current
            if total:
                self._progress_bar.report(current, total)
            progress = f"Metadata  ·  {current:,} of {total:,} files processed"
        else:
            attempt.discovered = current
            progress = f"Discovery  ·  {current:,} files found  ·  {folders:,} folders visited"
        if not cancelling:
            analyzing = stage == "Analyzing"
            attempt.status = "Reading metadata" if analyzing else "Discovering files"
            self._set_status("ANALYZING" if analyzing else "SCANNING", muted=False)
            self.statusBar().showMessage(progress)
        self._pages["Dashboard"].show_attempt(attempt)

    def _finish_scan_attempt(self, status, error="", files=()):
        worker = self.task_manager.current(DirectoryScanWorker)
        attempt = self.workspace.finish_attempt(
            worker.attempt, worker.scan, status, error=error, files=files,
            elapsed=monotonic() - self._scan_started, log_directory=self._journal.log_directory,
        )
        if attempt is not None:
            self._pages["Dashboard"].show_attempt(attempt)
        return attempt

    def _on_scan_completed(
        self,
        directory: Path,
        files: list[ClassifiedFile],
        issues: tuple[ScanIssue, ...],
    ) -> None:
        if not self._from_active_worker(self.task_manager.current(DirectoryScanWorker)):
            return
        if self.task_manager.closing or self.workspace.attempt.status == "Cancelling":
            self._on_scan_cancelled(directory)
            return
        attempt = self._finish_scan_attempt("Completed", files=files)
        if attempt is None:
            return
        self._inventory_workspace = self._scan_workspace
        if self.workspace.failed_scan_root is None:
            self._failed_workspace = None
        warnings = len(attempt.discovery_issues) + len(attempt.metadata_issues)
        dashboard = self._pages["Dashboard"]
        dashboard.set_scan_result(directory, files, attempt.folders, attempt.finished, warnings)
        self._pages["My Files"].set_scan_result(directory, files, issues, workspace=self.workspace)
        self._pages["AI Organizer"].set_scan_result(directory, files, self.task_manager.current(DirectoryScanWorker).scan.result.projects)
        self._pages["Duplicate Finder"].set_scan_available(True)
        self._show_root()
        self._set_status("SCAN WARNINGS" if warnings else "LOCAL ONLY", muted=bool(warnings))
        if files and not warnings:
            self._status_badge.celebrate()
        message = (f"Scan complete  ·  {len(files):,} files  ·  {attempt.folders:,} folders visited"
                   f"  ·  {warnings:,} warnings")
        workspace = self._inventory_workspace
        if workspace and workspace.baseline is not None:
            try:
                available = workspace.baseline in snapshot_entries(self._pages["My Files"].database, directory)
            except (OSError, sqlite3.Error):
                available = False
            if not available:
                message += "  ·  Saved workspace baseline unavailable"
        self.statusBar().showMessage(message)

    def _on_scan_failed(self, directory: Path, message: str) -> None:
        if not self._from_active_worker(self.task_manager.current(DirectoryScanWorker)):
            return
        self._finish_scan_attempt("Failed", message)
        self._set_status("SCAN FAILED", muted=True)
        self._failed_workspace = self._scan_workspace
        message = "Scan failed  ·  See Overview for the affected root and reason"
        if self._failed_workspace:
            message = "Saved workspace scan failed  ·  Reconnect the folder and use Retry failed scan"
        self.statusBar().showMessage(message)

    def _on_scan_cancelled(self, directory: Path) -> None:
        if not self._from_active_worker(self.task_manager.current(DirectoryScanWorker)):
            return
        self._finish_scan_attempt("Cancelled")
        self._set_status("SCAN CANCELLED", muted=True)
        if self.workspace.root:
            self.statusBar().showMessage("Scan cancelled  ·  Showing the previous completed inventory")

    def _handle_duplicate_button(self) -> None:
        worker = self.task_manager.current(DuplicateScanWorker)
        if worker is not None:
            if worker.isRunning():
                worker.cancel()
                duplicate_page = self._pages["Duplicate Finder"]
                if isinstance(duplicate_page, DuplicateFinderPage):
                    duplicate_page.set_cancelling()
                self._progress_bar.begin()
                self._set_status("CANCELLING", muted=True)
            return
        self._start_duplicate_check()

    def _start_duplicate_check(self) -> None:
        if not self.task_manager.foreground_available:
            return
        if self.workspace.view is None:
            return

        worker = DuplicateScanWorker(self.workspace.records, self.workspace.generation)
        worker.progress.connect(self._on_duplicate_progress)
        worker.completed.connect(self._on_duplicate_completed)
        worker.failed.connect(self._on_duplicate_failed)
        worker.finished.connect(self._on_duplicate_worker_finished)
        self._pages["My Files"].tools_button.setEnabled(False)
        self._scan_button.setEnabled(False)
        self._rescan_button.setEnabled(False)
        self._retry_scan_button.setEnabled(False)
        self._pages["AI Organizer"].setEnabled(False)
        self._pages["Activity History"].setEnabled(False)
        self._progress_bar.setAccessibleName("Workspace duplicate check progress")
        self._progress_bar.begin()
        self._set_status("HASHING", muted=True)

        duplicate_page = self._pages["Duplicate Finder"]
        if isinstance(duplicate_page, DuplicateFinderPage):
            duplicate_page.set_running()
        self.task_manager.start(worker, foreground=True)

    def _on_duplicate_progress(self, progress: DuplicateProgress) -> None:
        duplicate_page = self._pages["Duplicate Finder"]
        worker = self.task_manager.current(DuplicateScanWorker)
        if not self._from_active_worker(worker) or worker.cancel_requested:
            return
        if progress.total_bytes:
            value = int(progress.bytes_hashed * 1000 / progress.total_bytes)
        elif progress.total_files:
            value = int(progress.files_processed * 1000 / progress.total_files)
        else:
            return
        value = min(value, 1000)
        duplicate_page.set_progress(progress, value)
        self._progress_bar.report(value, 1000)
        self._set_status("HASHING", muted=True)

    def _on_duplicate_completed(self, result: DuplicateResult) -> None:
        worker = self.task_manager.current(DuplicateScanWorker)
        if not self._from_active_worker(worker) or worker.generation != self.workspace.generation:
            return
        duplicate_page = self._pages["Duplicate Finder"]
        if isinstance(duplicate_page, DuplicateFinderPage):
            if result.cancelled or worker.cancel_requested:
                duplicate_page.set_cancelled()
            elif self.workspace.accept_duplicates(worker.generation, result):
                duplicate_page.set_result(result)

        if result.cancelled or worker.cancel_requested:
            self._set_status("CHECK CANCELLED", muted=True)
            return

        if result.issues:
            for issue in result.issues:
                LOGGER.warning("Duplicate check skipped %s: %s", issue.path, issue.message)
            self._set_status("CHECK WARNINGS", muted=True)
        else:
            self._set_status("LOCAL ONLY", muted=False)

    def _on_duplicate_failed(self, message: str) -> None:
        if not self._from_active_worker(self.task_manager.current(DuplicateScanWorker)):
            return
        page = self._pages["Duplicate Finder"]
        if isinstance(page, DuplicateFinderPage):
            page.set_failed()
        self._set_status("CHECK FAILED", muted=True)
        QMessageBox.warning(self, "Duplicate check failed", message)

    def _on_duplicate_worker_finished(self) -> None:
        if not self._from_active_worker(self.task_manager.current(DuplicateScanWorker)):
            return
        worker = self.task_manager.current(DuplicateScanWorker)
        self._pages["AI Organizer"].setEnabled(True)
        self._pages["Activity History"].setEnabled(True)
        self.task_manager.release(worker)
        self._pages["My Files"].tools_button.setEnabled(self.workspace.view is not None)
        page = self._pages["Duplicate Finder"]
        page.review_button.setEnabled(bool(self.workspace.duplicates and self.workspace.duplicates.groups))
        page.check_progress.hide()
        self._scan_button.setEnabled(True)
        self._rescan_button.setEnabled(self.workspace.attempt is not None)
        self._retry_scan_button.setEnabled(self.workspace.failed_scan_root is not None)
        self._progress_bar.hide()

    def _on_scan_worker_finished(self) -> None:
        if not self._from_active_worker(self.task_manager.current(DirectoryScanWorker)):
            return
        worker = self.task_manager.current(DirectoryScanWorker)
        self._pages["AI Organizer"].setEnabled(True)
        self._pages["Activity History"].setEnabled(True)
        self.task_manager.release(worker)
        self._pages["My Files"].tools_button.setEnabled(self.workspace.view is not None)
        self._pages["Duplicate Finder"].setEnabled(True)
        self._scan_button.setEnabled(True)
        self._scan_button.setText("Choose folder")
        self._rescan_button.setEnabled(self.workspace.attempt is not None)
        failed = self.workspace.failed_scan_root
        self._retry_scan_button.setEnabled(failed is not None)
        self._retry_scan_button.setVisible(failed is not None)
        self._retry_scan_button.setToolTip(str(failed) if failed is not None else "")
        self._retry_scan_button.setAccessibleDescription(self._retry_scan_button.toolTip())
        self._show_root()
        self._progress_bar.hide()

    def _set_status(self, text: str, muted: bool) -> None:
        self.statusBar().showMessage(f"{len(self.workspace.records):,} files in workspace   ·   {text}")
        self._status_badge.set_status(text, muted)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._pages["My Files"].prepare_shutdown()
        self._pages["AI Organizer"].set_active(False)
        inbox = self._pages["Downloads inbox"]
        inbox.closing = True
        inbox.timer.stop()
        workers = self.task_manager.shutdown()
        if self.task_manager.current(JournalWorker) is not None:
            event.ignore()
            self.statusBar().showMessage("Finishing file operations before closing")
            return
        for dialog in self.findChildren(ToolDialog):
            if dialog.task:
                dialog.cancel()
                dialog.task.finished.connect(self.close, Qt.QueuedConnection)
                if dialog.task.isFinished():
                    QTimer.singleShot(0, self.close)
                event.ignore()
                return
            if dialog.isVisible():
                dialog.reject()
        for worker in workers:
            if worker.isRunning() and not worker.wait(100):
                event.ignore()
                worker.finished.connect(self.close, Qt.QueuedConnection)
                if worker.isFinished():
                    QTimer.singleShot(0, self.close)
                return
        event.accept()
