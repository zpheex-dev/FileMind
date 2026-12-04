from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from filemind.gui.file_model import format_size as _format_size
from filemind.gui.motion import ScanProgress
from filemind.gui.components import EmptyState, FeedbackButton, SurfaceCard, add_card_heading, reveal
from filemind.duplicate_detector.detector import DuplicateProgress, DuplicateResult


class DuplicateFinderPage(QWidget):
    find_requested = Signal()
    review_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        info_card = SurfaceCard()
        toolbar = QHBoxLayout()
        add_card_heading(
            info_card.content_layout,
            "Exact match detection",
            "Read-only SHA-256 check of files with matching sizes.",
        )
        self._summary = QLabel("Scan a folder before checking for duplicates.")
        self._summary.setObjectName("MutedText")
        self._summary.setWordWrap(True)
        self._find_button = FeedbackButton("Find duplicates")
        self._find_button.setObjectName("PrimaryButton")
        self._find_button.setEnabled(False)
        self._find_button.clicked.connect(self.find_requested.emit)
        self.review_button = FeedbackButton("Review in Cleanup")
        self.review_button.setEnabled(False)
        self.review_button.clicked.connect(self.review_requested.emit)
        self._scan_available = False
        toolbar.addWidget(self._summary, 1)
        toolbar.addWidget(self._find_button)
        toolbar.addWidget(self.review_button)
        info_card.content_layout.addLayout(toolbar)
        self.check_progress = ScanProgress(width=None)
        self.check_progress.setAccessibleName("Duplicate check progress")
        info_card.content_layout.addWidget(self.check_progress)

        self._view_stack = QStackedWidget()
        self._empty_state = EmptyState(
            "Scan a folder first",
            "Find files with identical SHA-256 hashes in the current inventory.",
            icon="⧉",
        )
        self._view_stack.addWidget(self._empty_state)
        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(
            ["File or group", "Size", "Redundant", "SHA-256", "Location"]
        )
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setRootIsDecorated(True)
        self._tree.setColumnWidth(0, 240)
        self._tree.setColumnWidth(1, 100)
        self._tree.setColumnWidth(2, 110)
        self._tree.setColumnWidth(3, 300)
        self._tree.header().moveSection(4, 3)
        self._tree.setColumnWidth(4, 340)
        self._tree.header().setStretchLastSection(True)
        self._view_stack.addWidget(self._tree)
        self._tree.setMinimumHeight(200)
        info_card.content_layout.addWidget(self._view_stack, 1)
        self._issues = QTreeWidget()
        self._issues.setHeaderLabels(("SKIPPED PATH", "REASON"))
        self._issues.setRootIsDecorated(False)
        self._issues.setColumnWidth(0, 370)
        self._issues.setMinimumHeight(105)
        self._issues.hide()
        info_card.content_layout.addWidget(self._issues)
        layout.addWidget(info_card, 1)

    def set_scan_available(self, available: bool) -> None:
        self.review_button.setEnabled(False)
        self._scan_available = available
        self.check_progress.hide()
        self._find_button.setEnabled(available)
        self._find_button.setText("Find duplicates")
        self._issues.clear()
        self._issues.hide()
        if not available:
            self._tree.clear()
            self._summary.setText("Scan a folder before checking for duplicates.")
            self._empty_state.set_message(
                "Scan a folder first",
                "Find files with identical SHA-256 hashes in the current inventory.",
            )
            self._view_stack.setCurrentWidget(self._empty_state)
        else:
            self._tree.clear()
            self._summary.setText("Ready to check the latest scan.")
            self._empty_state.set_message(
                "Ready to find duplicates",
                "Only same-size candidates are hashed. No files will be removed.",
            )
            self._view_stack.setCurrentWidget(self._empty_state)

    def set_running(self) -> None:
        self.review_button.setEnabled(False)
        self._find_button.setText("Cancel check")
        self._find_button.setEnabled(True)
        self._summary.setText("Hashing same-size candidates…")
        self.check_progress.begin()

    def set_cancelling(self) -> None:
        self._find_button.setText("Cancelling...")
        self._find_button.setEnabled(False)
        self._summary.setText("Stopping duplicate check...")
        self.check_progress.begin()

    def set_progress(self, progress: DuplicateProgress, value: int) -> None:
        self.check_progress.report(value, 1000)
        if progress.total_files:
            self._summary.setText(
                f"Checking candidate {progress.files_processed} of "
                f"{progress.total_files} · {progress.bytes_hashed:,} bytes hashed"
            )

    def set_failed(self):
        self.set_cancelled()
        self._summary.setText("Check failed; previous results were kept.")

    def set_cancelled(self) -> None:
        self._find_button.setText("Check again")
        self._find_button.setEnabled(self._scan_available)
        self._summary.setText("Check cancelled; previous results were kept.")
        self.check_progress.hide()
        reveal(self._summary, 160)
        if self._tree.topLevelItemCount() == 0:
            self._empty_state.set_message(
                "Duplicate check cancelled",
                "Run the check again when you are ready.",
            )
            self._view_stack.setCurrentWidget(self._empty_state)

    def set_result(self, result: DuplicateResult) -> None:
        self.check_progress.hide()
        self._find_button.setText("Check again")
        self._find_button.setEnabled(self._scan_available)
        self._tree.clear()
        for group in result.groups:
            group_item = QTreeWidgetItem(
                [
                    f"{len(group.files)} identical files",
                    _format_size(group.size_bytes),
                    _format_size(group.redundant_bytes),
                    group.sha256,
                    "",
                ]
            )
            group_item.setToolTip(3, group.sha256)
            for path in group.files:
                file_item = QTreeWidgetItem(
                    [path.name, _format_size(group.size_bytes), "", "", str(path.parent)]
                )
                file_item.setToolTip(0, str(path))
                group_item.addChild(file_item)
            group_item.setExpanded(True)
            self._tree.addTopLevelItem(group_item)

        redundant_bytes = sum(group.redundant_bytes for group in result.groups)
        self._summary.setText(
            f"{len(result.groups)} groups · "
            f"{_format_size(redundant_bytes)} recoverable (estimate) · "
            f"{result.files_hashed:,} files hashed · {len(result.issues):,} skipped"
        )
        self._issues.clear()
        for issue in result.issues:
            row = QTreeWidgetItem((str(issue.path), issue.message))
            row.setToolTip(0, str(issue.path))
            row.setToolTip(1, issue.message)
            self._issues.addTopLevelItem(row)
        self._issues.setVisible(bool(result.issues))
        reveal(self._summary, 180)
        if result.groups:
            self._view_stack.setCurrentWidget(self._tree)
        else:
            title = (
                "No exact duplicates found"
                if not result.issues
                else "No duplicate groups could be confirmed"
            )
            description = (
                f"Hashed {result.files_hashed} same-size candidate file(s). "
                "No files were changed."
            )
            if result.issues:
                description += f" {len(result.issues)} file issue(s) occurred."
            self._empty_state.set_message(title, description)
            self._view_stack.setCurrentWidget(self._empty_state)
