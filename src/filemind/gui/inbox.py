from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from filemind.gui.inventory_tools import Task
from filemind.inbox import DownloadsInbox


class InboxPage(QWidget):
    accept_requested = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox("Watch Downloads while FileMind is open")
        layout.addWidget(self.enabled)
        self.status = QLabel("Existing files form the baseline when watching starts.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(["Download", "Proposed destination", "Reason", "Decision"])
        self.table.setRootIsDecorated(False)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.buttons = {}
        for name in ("Accept", "Keep here", "Decide later"):
            button = QPushButton(name)
            button.clicked.connect(lambda _, action=name: self.choose(action))
            self.buttons[name] = button
            buttons.addWidget(button)
        self.table.currentItemChanged.connect(self.selection)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.poll)
        self.task = self.session = None
        self.active = False
        self.refresh_requested = False
        self.closing = False
        self.selection()

    def configure(self, journal, profile):
        self.journal, self.profile = journal, profile
        self.settings = QSettings("FileMind", "DownloadsInbox")
        self.enabled.toggled.connect(self.toggle)
        self.enabled.setChecked(self.settings.value("enabled", False, type=bool))

    def toggle(self, enabled):
        self.settings.setValue("enabled", enabled)
        if self.task:
            self.task.cancel.set()
        self.timer.stop()
        self.session = None
        self.table.clear()
        if enabled:
            location = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
            if location:
                self.session = DownloadsInbox(Path(location), self.journal)
                self.timer.start()
                self.poll()
            else:
                self.status.setText("Downloads folder is unavailable.")
        else:
            self.status.setText("Watching is off. Saved decisions are kept.")

    def set_active(self, active):
        if active and not self.active:
            self.refresh_requested = True
        self.active = active
        if active:
            self.poll()

    def poll(self, decision=None):
        session = self.session
        if not session or self.task or self.closing:
            return
        review = self.active
        refresh = self.refresh_requested
        self.refresh_requested = False

        def observe(cancel):
            profile = self.profile(session.root) if review else {}
            if decision:
                session.decide(*decision)
            return session.poll(cancel, profile, review, refresh=refresh)

        task = Task(self, observe)
        self.task = task
        self.selection()

        def finished():
            self.task = None
            if session is self.session and not self.closing:
                if task.error:
                    self.table.clear()
                    self.status.setText(task.error)
                elif not task.cancel.is_set() and review == self.active and not self.refresh_requested:
                    self.status.setText(f"{len(task.value):,} downloads awaiting a decision in {session.root}")
                    if review:
                        self.show_rows(task.value)
            task.deleteLater()
            self.selection()
            if not self.closing and self.session and (self.refresh_requested or session is not self.session or review != self.active):
                self.poll()

        task.finished.connect(finished)
        task.start()

    def show_rows(self, rows):
        current = self.table.currentItem()
        selected = current.data(0, Qt.UserRole)[0] if current else None
        if self.table.topLevelItemCount() == len(rows) and all(
                self.table.topLevelItem(i).data(0, Qt.UserRole) == row for i, row in enumerate(rows)):
            return
        self.table.clear()
        for row in rows:
            entry, path, state, record, proposal = row
            reason = "Kept together or excluded by folder profile"
            if proposal:
                reason = " · ".join((proposal.reason, *proposal.conflicts))
            item = QTreeWidgetItem([path.name, str(proposal.destination) if proposal else str(path), reason, state])
            item.setData(0, Qt.UserRole, row)
            self.table.addTopLevelItem(item)
            if entry == selected:
                self.table.setCurrentItem(item)
        if not self.table.currentItem():
            self.table.setCurrentItem(self.table.topLevelItem(0))
        self.table.resizeColumnToContents(0)
        self.table.resizeColumnToContents(1)

    def selection(self, *_):
        item = self.table.currentItem()
        row = item.data(0, Qt.UserRole) if item else None
        for name, button in self.buttons.items():
            button.setEnabled(bool(row and not self.task and (name != "Accept" or row[-1] and row[-1].eligible)))

    def choose(self, action):
        row = self.table.currentItem().data(0, Qt.UserRole)
        if action == "Accept":
            self.accept_requested.emit(row[0], row[3], row[4])
        else:
            self.poll((row[0], action))
