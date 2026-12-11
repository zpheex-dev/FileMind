"""Activity History table and background journal operations."""

from collections import Counter
import json
from pathlib import Path
from time import monotonic

from filemind.analyzer.verified import OperationCancelled
from filemind.gui.tasks import TaskState, Worker
from filemind.gui.components import FeedbackButton, SurfaceCard, add_card_heading, detail_label, reveal
from filemind.gui.log_viewer import LogViewer
from filemind.gui.motion import ScanProgress
from filemind.gui.theme import SUCCESS, AMBER
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtCore import QUrl, QItemSelection, QItemSelectionModel, QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QMessageBox, QTableView, QVBoxLayout, QWidget


class JournalWorker(Worker):
    progress = Signal(int, int)

    def __init__(self, journal, action, args, parent):
        super().__init__(parent)
        self.journal, self.action, self.args = journal, action, args
        self.cancel = self.token
        self.batch = None
        self.error = ""
        self.rows = None
        self.cancelled = False
        self._last_progress = 0.0

    def execute(self):
        try:
            operation = getattr(self.journal, self.action)
            if self.action in ("apply", "undo"):
                self.batch = operation(*self.args, on_progress=self._report_progress)
            elif self.action == "transfer":
                self.batch = operation(*self.args, cancel=self.cancel)
            else:
                self.batch = operation(*self.args)
        except OperationCancelled:
            self.cancelled = True
            self.outcome = TaskState.CANCELLED
        except Exception as error:
            self.outcome = TaskState.FAILED
            self.error = str(error) or type(error).__name__
        try:
            self.rows = self.journal.history()
        except Exception as error:
            self.outcome = TaskState.FAILED
            self.error = " · ".join(filter(None, (self.error, str(error) or type(error).__name__)))

    def _report_progress(self, processed, total):
        now = monotonic()
        if processed == total or now - self._last_progress >= 0.05:
            self._last_progress = now
            self.progress.emit(processed, total)


class HistoryModel(QAbstractTableModel):
    columns = (("created", "Time (UTC)"), ("original", "Original path"), ("destination", "Destination"),
               ("status", "Status"), ("reason", "Details"))

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def data(self, index, role):
        if index.isValid() and index.column() == 3 and role == Qt.ForegroundRole:
            row = self.rows[index.row()]
            if row["reason"] or row["status"] in {"skipped", "ambiguous"}:
                return QColor(AMBER)
            if row["status"] in {"moved", "copied", "undone"}:
                return QColor(SUCCESS)
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            return self.rows[index.row()][self.columns[index.column()][0]]

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section][1]
        return super().headerData(section, orientation, role)


class ActivityHistoryPage(QWidget):
    undo_requested = Signal(object)
    recheck_requested = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        panel = SurfaceCard()
        layout.addWidget(panel)
        add_card_heading(panel.content_layout, "OPERATION HISTORY")
        self.summary = QLabel("No operations recorded.")
        self.summary.setWordWrap(True)
        panel.content_layout.addWidget(self.summary)
        self.model = HistoryModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        for column, width in enumerate((175, 260, 260, 95)):
            self.table.setColumnWidth(column, width)
        self.table.horizontalHeader().moveSection(3, 1)
        self.table.hideColumn(4)
        self.table.setMinimumHeight(220)
        panel.content_layout.addWidget(self.table, 1)
        self.details = detail_label("Select an operation to inspect the paths and outcome.")
        self.details.setTextFormat(Qt.PlainText)
        panel.content_layout.addWidget(self.details)
        review = QHBoxLayout()
        self.locations = QComboBox()
        self.locations.setAccessibleName("Recorded recovery locations")
        review.addWidget(self.locations, 1)
        self.reveal_location = FeedbackButton("Open containing folder")
        self.reveal_location.setEnabled(False)
        self.reveal_location.clicked.connect(self._reveal_location)
        review.addWidget(self.reveal_location)
        self.recheck = FeedbackButton("Recheck interrupted operations")
        self.recheck.setToolTip("Reconnect the drive, then run the journal recovery check again.")
        self.recheck.setEnabled(False)
        self.recheck.clicked.connect(self.recheck_requested.emit)
        review.addWidget(self.recheck)
        panel.content_layout.addLayout(review)
        self.undo_progress = ScanProgress(width=None)
        self.undo_progress.setAccessibleName("Undo progress")
        panel.content_layout.addWidget(self.undo_progress)
        footer = QHBoxLayout()
        self.undo_status = QLabel("Undo restores files to their recorded paths")
        self.undo_status.setWordWrap(True)
        footer.addWidget(self.undo_status, 1)
        self.open_logs = FeedbackButton("Open activity logs")
        footer.addWidget(self.open_logs)
        self.button = FeedbackButton("Undo selected operations")
        self.button.setEnabled(False)
        self.table.selectionModel().selectionChanged.connect(self._update_button)
        self.table.selectionModel().currentRowChanged.connect(self._show_details)
        self.button.clicked.connect(lambda: self.undo_requested.emit(self.selected_ids()))
        self.button.setObjectName("ReviewButton")
        footer.addWidget(self.button)
        panel.content_layout.addLayout(footer)

    def begin_undo(self, total):
        self.undo_status.setText(f"Undoing operations  ·  0 / {total:,} processed")
        self.undo_progress.begin()

    def update_undo_progress(self, processed, total):
        self.undo_status.setText(f"Undoing operations  ·  {processed:,} / {total:,} processed")
        self.undo_progress.report(processed, total)

    def end_undo(self):
        self.undo_progress.hide()
        self.undo_status.setText("Undo restores files to their recorded paths")

    def show_logs(self, directory):
        try:
            files = sorted((path for path in directory.iterdir()
                            if path.suffix == ".json" and path.is_file()), reverse=True)
        except FileNotFoundError:
            files = []
        except OSError as error:
            QMessageBox.warning(self, "Activity logs", f"Could not list the saved logs.\n{error}")
            return
        LogViewer(self, "Activity logs", files).open()

    def _reveal_location(self):
        path = self.locations.currentData()
        if path is None:
            return
        path = Path(path)
        try:
            exists = path.exists()
        except OSError:
            exists = False
        if not exists:
            QMessageBox.warning(self, "Location unavailable", f"This recorded location is unavailable. Reconnect the drive and recheck.\n{path}")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            QMessageBox.warning(self, "Could not open folder", str(path.parent))

    def _show_details(self, current, _previous=None):
        self.locations.clear()
        self.reveal_location.setEnabled(False)
        if not current.isValid():
            self.details.setText("Select an operation to inspect the paths and outcome.")
            return
        row = self.model.rows[current.row()]
        reason = f"\nReason  {row['reason']}" if row["reason"] else ""
        details = (f"{row['status'].upper()}  ·  {row['created']} UTC{reason}\n"
                   f"Recorded source  {row['original']}\nRecorded destination  {row['destination']}")
        if row["status"] in ("transfer pending", "needs review"):
            check = json.loads(row["recovery_check"]) if "recovery_check" in row.keys() and row["recovery_check"] else {}
            observed = {row["original"]: "unknown", row["destination"]: "unknown"}
            observed.update(check.get("locations", {}))
            details += "\nLast recovery check  " + check.get("checked_at", "Not recorded")
            for path, state in observed.items():
                label = {"verified": "Verified at last check", "absent": "Absent at last check",
                         "unknown": "Unknown — not verified"}[state]
                details += f"\n{label}  {path}"
                self.locations.addItem(path, path)
            details += "\nRecorded checks do not guarantee a location is still available."
            self.reveal_location.setEnabled(bool(self.locations.count()))
        self.details.setText(details)

    def selected_ids(self):
        rows = (self.model.rows[i.row()] for i in self.table.selectionModel().selectedRows())
        return [r["id"] for r in rows if r["status"] in ("moved", "copied")]

    def _update_button(self):
        count = len(self.selected_ids())
        self.button.setEnabled(bool(count))
        self.button.setText(f"Undo {count:,} operations" if count else "Undo selected operations")

    def show_rows(self, rows, batch=None, undo_ids=()):
        self.model.replace(rows)
        self.recheck.setEnabled(any(row["status"] in ("transfer pending", "needs review") for row in rows))
        latest_batch = batch if batch is not None else (rows[0]["batch"] if rows else None)
        undo_ids = set(undo_ids)
        batch_rows = []
        selection = QItemSelection()
        focus = QModelIndex()
        for index, row in enumerate(rows):
            in_report = row["id"] in undo_ids if undo_ids else row["batch"] == latest_batch
            if not in_report:
                continue
            batch_rows.append(row)
            cell = self.model.index(index, 0)
            if not focus.isValid():
                focus = cell
            if row["status"] in ("moved", "copied"):
                selection.select(cell, cell)
        selected = self.table.selectionModel()
        selected.select(selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        selected.setCurrentIndex(focus, QItemSelectionModel.NoUpdate)
        if focus.isValid():
            self.table.scrollTo(focus)
        self._show_details(focus)
        self._update_button()
        if batch_rows:
            counts = Counter(
                "blocked" if undo_ids and row["status"] in ("moved", "copied") else row["status"]
                for row in batch_rows
            )
            outcome = "  ·  ".join(f"{count:,} {status}" for status, count in sorted(counts.items()))
            label = "Undo outcome" if undo_ids else "Latest batch"
            self.summary.setText(f"{label}  ·  {outcome}    |    {len(rows):,} operations")
        else:
            self.summary.setText("Confirmed moves appear here. Select moved files to undo.")
        if batch is not None or undo_ids:
            reveal(self.summary, 180)
