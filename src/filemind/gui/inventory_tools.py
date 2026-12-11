"""Interactive tools for a completed scan. Disk operations run in a worker."""
from collections import Counter
from pathlib import Path

from filemind import backup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout,
                               QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from filemind.gui.tasks import Task, start_worker
from filemind.database.inventory import compare, scan_inventory, snapshot_diff, snapshots


class ToolDialog(QDialog):
    def __init__(self, parent, title, columns):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(880, 480)
        self.task = None
        self.layout_box = QVBoxLayout(self)
        self.controls = QWidget()
        self.actions = QHBoxLayout(self.controls)
        self.layout_box.addWidget(self.controls)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(columns)
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.layout_box.addWidget(self.table)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.layout_box.addWidget(self.status)
        self.cancel_button = QPushButton("Cancel operation")
        self.cancel_button.clicked.connect(self.cancel)
        self.cancel_button.hide()
        self.layout_box.addWidget(self.cancel_button)

    def action(self, name, slot):
        button = QPushButton(name)
        self.actions.addWidget(button)
        button.clicked.connect(slot)
        return button

    def cancel(self):
        if self.task:
            self.task.cancel.set()

    def reject(self):
        if self.task:
            self.cancel()
        else:
            super().reject()

    def run_task(self, operation, complete, *, mutates=False):
        if self.task:
            return
        self.controls.setEnabled(False)
        self.table.setEnabled(False)
        self.cancel_button.show()
        self.status.setText("Working…")
        self.task = Task(self, operation)
        self.complete = complete
        self.mutates = mutates
        self.task.finished.connect(self.finished_task)
        start_worker(self, self.task)

    def finished_task(self):
        worker, self.task = self.task, None
        self.controls.setEnabled(True)
        self.table.setEnabled(True)
        self.cancel_button.hide()
        error = worker.error
        if not error and worker.cancel.is_set() and not self.mutates:
            error = "Cancelled"
        self.status.setText(error)
        if not error:
            self.complete(worker.value)

    def show_rows(self, rows):
        self.table.clear()
        self.table.addTopLevelItems([QTreeWidgetItem(["—" if x is None else str(x) for x in row])
                                    for row in rows])
        self.table.resizeColumnToContents(0)
        self.status.setText(f"{len(rows):,} results")


class ComparisonDialog(ToolDialog):
    def __init__(self, parent, view, database, baseline=None):
        super().__init__(parent, "Compare scans and folders",
                         ("Relative path", "Before / left bytes", "After / right bytes", "Byte delta", "Status"))
        self.view = view
        self.database = database
        self.right = None
        self.saved_baseline = baseline
        self.baseline = QComboBox()
        self.actions.addWidget(self.baseline)
        self.action("Save snapshot", lambda: self.load_snapshots(True))
        self.diff_button = self.action("Compare snapshot", self.diff)
        self.diff_button.setEnabled(False)
        self.baseline.currentIndexChanged.connect(lambda index: self.diff_button.setEnabled(index >= 0))
        self.action("Compare folder…", self.choose)
        self.verify = self.action("Verify apparent matches", self.verify_matches)
        self.verify.setEnabled(False)
        self.context = QLabel(str(view.root))
        self.layout_box.insertWidget(0, self.context)
        self.load_snapshots(False)

    def load_snapshots(self, save):
        def loaded(rows):
            self.baseline.clear()
            for entry, created in rows:
                self.baseline.addItem(f"{created} UTC · #{entry}", entry)
            if save:
                self.saved_baseline = None
                self.status.setText("Snapshot saved")
            elif self.saved_baseline is not None:
                index = rows.index(self.saved_baseline) if self.saved_baseline in rows else -1
                self.baseline.setCurrentIndex(index)
                self.status.setText("Saved workspace baseline selected" if index >= 0
                                    else "Saved workspace baseline unavailable")
            else:
                self.status.setText(f"{len(rows)} saved snapshots")
        self.run_task(lambda _: snapshots(self.database, self.view, save), loaded, mutates=save)

    def diff(self):
        entry = self.baseline.currentData()
        self.verify.setEnabled(False)
        self.context.setText(f"{self.baseline.currentText()} → current scan of {self.view.root}")
        self.run_task(lambda cancel: snapshot_diff(self.database, self.view, entry, cancel), self.show_rows)

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, "Compare scanned folder with")
        if not folder:
            return
        def load(cancel):
            right = scan_inventory(Path(folder), cancel)
            return right, compare(self.view, right, cancel)
        def loaded(result):
            self.right, rows = result
            self.context.setText(f"Left: {self.view.root}    Right: {folder}")
            self.verify.setEnabled(True)
            self.show_rows(rows)
        self.run_task(load, loaded)

    def verify_matches(self):
        self.run_task(lambda cancel: compare(self.view, self.right, cancel, verify=True), self.show_rows)


class BackupDialog(ToolDialog):
    def __init__(self, parent, source, journal):
        super().__init__(parent, "Verified folder backup", ("Relative path", "Status"))
        self.source, self.journal = source, journal
        self.destination = None
        self.plan = None
        self.context = QLabel(str(source))
        self.context.setWordWrap(True)
        self.layout_box.insertWidget(0, self.context)
        self.action("Choose destination…", self.choose)
        self.preview_button = self.action("Preview again", self.preview)
        self.copy_button = self.action("Copy selected missing files…", self.copy)
        self.preview_button.setEnabled(False)
        self.copy_button.setEnabled(False)

    def choose(self):
        path = QFileDialog.getExistingDirectory(self, "Backup destination")
        if path:
            self.destination = Path(path)
            self.preview()

    def preview(self):
        self.context.setText(f"{self.source} → {self.destination}")
        self.preview_button.setEnabled(True)
        self.copy_button.setEnabled(False)
        self.plan = None
        self.table.clear()
        self.run_task(lambda cancel: backup.preview(self.source, self.destination, cancel), self.loaded)

    def loaded(self, plan):
        self.plan = plan
        self.show_rows(plan.rows.items())
        for i in range(self.table.topLevelItemCount()):
            item = self.table.topLevelItem(i)
            if item.text(0) in plan.missing:
                item.setCheckState(0, Qt.Checked)
        self.copy_button.setEnabled(bool(plan.missing))

    def copy(self):
        names = [item.text(0) for i in range(self.table.topLevelItemCount())
                 if (item := self.table.topLevelItem(i)).checkState(0) == Qt.Checked]
        if not names or QMessageBox.question(self, "Confirm verified backup",
                f"Copy {len(names):,} missing files to {self.destination}?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.copy_button.setEnabled(False)
        def completed(result):
            for name in names:
                status, detail = result.outcomes.get(name, ("Unattempted", ""))
                self.plan.rows[name] = f"{status} · {detail}" if detail else status
                del self.plan.missing[name]
            self.loaded(self.plan)
            for i in range(self.table.topLevelItemCount()):
                item = self.table.topLevelItem(i)
                if item.text(0) in self.plan.missing:
                    item.setCheckState(0, Qt.Unchecked)
            counts = Counter(state for state, _ in result.outcomes.values())
            if len(result.outcomes) < len(names):
                counts["Unattempted"] = len(names) - len(result.outcomes)
            summary = " · ".join(f"{count:,} {state.lower()}" for state, count in counts.items())
            if result.stopped:
                summary += f" · Stopped: {result.stopped}"
                self.copy_button.setEnabled(False)
            self.status.setText(summary)

        self.run_task(lambda cancel: backup.copy_missing(self.journal, self.plan, names, cancel), completed, mutates=True)
