"""Saved scan shortcuts stored alongside the folder profiles."""
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QInputDialog, QLabel,
                               QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from filemind.database.inventory import snapshot_entries


@dataclass(frozen=True)
class SavedWorkspace:
    name: str
    root: Path
    baseline: tuple[int, str] | None = None


class SavedWorkspacesDialog(QDialog):
    key = "scanWorkspaces"

    def __init__(self, parent, settings, root, database, active):
        super().__init__(parent)
        self.setWindowTitle("Saved scan workspaces")
        self.resize(680, 380)
        self.settings = settings
        self.root = root
        self.entries = []
        self.snapshot_dates = {}
        self.table = QTreeWidget()
        self.table.setHeaderLabels(("Workspace", "Scan folder", "Comparison baseline"))
        self.table.setRootIsDecorated(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)

        actions = QHBoxLayout()
        self.reopen = QPushButton("Reopen and scan")
        self.remove = QPushButton("Remove saved entry")
        self.reopen.clicked.connect(self.accept)
        self.remove.clicked.connect(self._remove)
        actions.addWidget(self.reopen)
        actions.addWidget(self.remove)
        actions.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)

        self.status = QLabel("Scan a folder before saving a workspace." if root is None
                             else f"Current scan folder: {root}")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        save_actions = QHBoxLayout()
        self.baseline = QComboBox()
        self.baseline.setAccessibleName("Comparison baseline for the new workspace")
        self.baseline.addItem("No comparison baseline")
        self.baseline.setEnabled(root is not None)
        save_actions.addWidget(self.baseline, 1)
        self.save = QPushButton("Save current workspace…")
        self.save.setEnabled(root is not None)
        self.save.clicked.connect(self._save)
        save_actions.addWidget(self.save)
        layout.addLayout(save_actions)

        if root is not None:
            try:
                self.snapshot_dates = dict(snapshot_entries(database, root))
                for entry, created in self.snapshot_dates.items():
                    self.baseline.addItem(f"Snapshot #{entry} · {created} UTC", entry)
                    if active is not None and active.baseline == (entry, created):
                        self.baseline.setCurrentIndex(self.baseline.count() - 1)
            except (OSError, sqlite3.Error):
                self.status.setText("Could not list comparison snapshots. You can save the folder without one.")

        try:
            rows = json.loads(settings.value(self.key, "[]"))
            self.entries = [SavedWorkspace(name, Path(root), tuple(baseline) if baseline else None)
                            for name, root, baseline in rows]
        except (TypeError, ValueError):
            self.status.setText("Could not read the saved workspaces.")
            self.save.setEnabled(False)
        self.table.currentItemChanged.connect(self._update_actions)
        self._show_entries()

    def _show_entries(self, index=0):
        self.table.clear()
        for entry in self.entries:
            baseline = f"#{entry.baseline[0]} · {entry.baseline[1]} UTC" if entry.baseline else "None"
            self.table.addTopLevelItem(QTreeWidgetItem([entry.name, str(entry.root), baseline]))
        if self.entries:
            self.table.setCurrentItem(self.table.topLevelItem(index))
        self._update_actions()

    def _update_actions(self):
        selected = self.table.currentItem() is not None
        self.reopen.setEnabled(selected)
        self.remove.setEnabled(selected)

    def selected_workspace(self):
        item = self.table.currentItem()
        return self.entries[self.table.indexOfTopLevelItem(item)] if item is not None else None

    def _store(self, entries, index):
        self.settings.setValue(self.key, json.dumps([(entry.name, str(entry.root), entry.baseline) for entry in entries]))
        self.settings.sync()
        if self.settings.status() != QSettings.NoError:
            QMessageBox.warning(self, "Saved scan workspaces", "Could not save changes to the workspace list.")
            return
        self.entries = entries
        self._show_entries(index)

    def _save(self):
        name, accepted = QInputDialog.getText(self, "Save scan workspace", "Workspace name",
                                              text=self.root.name or str(self.root))
        if accepted and name.strip():
            entry = self.baseline.currentData()
            baseline = (entry, self.snapshot_dates[entry]) if entry is not None else None
            self._store([*self.entries, SavedWorkspace(name.strip(), self.root, baseline)], len(self.entries))

    def _remove(self):
        index = self.table.indexOfTopLevelItem(self.table.currentItem())
        self._store(self.entries[:index] + self.entries[index + 1:], max(0, index - 1))
