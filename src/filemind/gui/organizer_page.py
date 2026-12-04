import hashlib
import json
import os
from pathlib import Path
from filemind.gui.tasks import start_worker
from PySide6.QtCore import Qt, Signal, QSettings, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QInputDialog,
    QMessageBox,
    QTableView,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from filemind.gui.rule_editor import edit_rules
from filemind.organizer.rules import validate_destination, validate_folder
from filemind.gui.proposals import PlanWorker, ProposalModel
from filemind.gui.motion import ScanProgress
from filemind.gui.components import FeedbackButton, SurfaceCard, add_card_heading, detail_label, reveal


def folder_profile_key(directory):
    path = os.fsencode(os.path.normcase(str(directory)))
    return "folders/" + hashlib.sha256(path).hexdigest()


def folder_profile(settings, directory):
    try:
        value = json.loads(settings.value(folder_profile_key(directory), "{}"))
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}



class OrganizerPage(QWidget):
    apply_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        card = SurfaceCard()
        add_card_heading(
            card.content_layout,
            "Review moves",
            "Review the destination for each file and choose which files to move.",
        )
        self._summary = QLabel("Scan a folder to generate a plan.")
        self._summary.setWordWrap(True)
        card.content_layout.addWidget(self._summary)
        self.plan_progress = ScanProgress(width=None)
        self.plan_progress.setAccessibleName("Checking organization destinations")
        card.content_layout.addWidget(self.plan_progress)
        self.personal_folders = {}
        self.use_personal_folders = QCheckBox("Prefer existing personal folders")
        self.use_personal_folders.setToolTip(
            "Use your Documents, Pictures, Music, and Videos folders where available. "
            "Other files go under Organized."
        )
        self.use_personal_folders.setEnabled(False)
        self.use_personal_folders.toggled.connect(self._build_plan)
        card.content_layout.addWidget(self.use_personal_folders)
        controls = QHBoxLayout()
        self._folder_button = FeedbackButton("Destinations…")
        self._folder_button.setEnabled(False)
        self._folder_button.clicked.connect(self._customize_folder)
        controls.addWidget(self._folder_button)
        self.exclude_button = FeedbackButton("Exclusions…")
        self.exclude_button.setEnabled(False)
        self.exclude_button.clicked.connect(self._edit_exclusions)
        controls.addWidget(self.exclude_button)
        self.rules_button = FeedbackButton("Rules…")
        self.rules_button.setEnabled(False)
        self.rules_button.clicked.connect(self._edit_rules)
        controls.addWidget(self.rules_button)
        self.blocked = QCheckBox("Blocked only")
        self.blocked.toggled.connect(self._filter_proposals)
        controls.addWidget(self.blocked)
        self.select_button = FeedbackButton("Clear selection")
        self.select_button.setEnabled(False)
        self.select_button.clicked.connect(self._toggle_selection)
        controls.addWidget(self.select_button)
        self.apply_button = FeedbackButton("Review moves")
        self.apply_button.setObjectName("ReviewButton")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_requested)
        controls.addStretch(1)
        card.content_layout.addLayout(controls)
        self.model = ProposalModel(self)
        self.model.dataChanged.connect(self._update_apply)
        self.model.modelReset.connect(self._update_apply)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.horizontalHeader().setDefaultSectionSize(185)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 225)
        self.table.setColumnWidth(3, 105)
        self.table.hideColumn(2)
        self.table.setMinimumHeight(220)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self._splitter = QSplitter(Qt.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.addWidget(self.table)
        inspector = SurfaceCard()
        add_card_heading(inspector.content_layout, "Move details")
        self.route = detail_label("Select a proposal to inspect its full route.")
        inspector.content_layout.addWidget(self.route)
        rename = FeedbackButton('Edit destination filename…')
        rename.clicked.connect(self._edit_filename)
        inspector.content_layout.addWidget(rename)
        self.keep_button = FeedbackButton("Keep folders together…")
        self.keep_button.setEnabled(False)
        self.keep_button.clicked.connect(self._edit_kept)
        inspector.content_layout.addWidget(self.keep_button)
        inspector.content_layout.addStretch()
        self._splitter.addWidget(inspector)
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 2)
        self._splitter.setSizes([660, 350])
        toggle = FeedbackButton("Inspector")
        toggle.setCheckable(True)
        toggle.setChecked(True)
        toggle.toggled.connect(inspector.setVisible)
        toggle.toggled.connect(lambda visible: reveal(inspector, 160) if visible else None)
        controls.insertWidget(controls.count() - 1, toggle)
        card.content_layout.addWidget(self._splitter, 1)
        footer = QHBoxLayout()
        self.move_status = QLabel("Changes require confirmation")
        self.move_progress = ScanProgress(width=150, height=10)
        self.move_progress.setAccessibleName("File move progress")
        footer.addWidget(self.move_status, 1)
        footer.addWidget(self.move_progress)
        footer.addWidget(self.apply_button)
        card.content_layout.addLayout(footer)
        self.model.modelReset.connect(self._filter_proposals)
        self.table.selectionModel().currentRowChanged.connect(self._inspect_route)
        self.model.modelReset.connect(self._inspect_route)
        layout.addWidget(card)
        self.active = False
        self.dirty = True
        self._kept = set()
        self._projects = ()
        self._excluded_count = 0
        self.generation = 0
        self.workers = set()
        self._rules = []
        self._filenames = {}
        self._folder_names = {}
        self._excluded_types = set()
        self._settings = QSettings("FileMind", "FolderProfiles")
        self._directory = None
        self._files = []

    def begin_moves(self, total):
        self.move_status.setText(f"Moving files  ·  0 / {total:,} processed")
        self.move_progress.begin()

    def update_move_progress(self, processed, total):
        self.move_status.setText(f"Moving files  ·  {processed:,} / {total:,} processed")
        self.move_progress.report(processed, total)

    def end_moves(self):
        self.move_progress.hide()
        self.move_status.setText("Changes require confirmation")

    def _inspect_route(self, index=None, previous=None):
        if index is not None and index.isValid():
            proposal = self.model.rows[index.row()]
            if proposal.kept:
                self.route.setText(f"Kept together\n{proposal.current_path}\n\nFiles in this tree stay in place.")
                return
            status = "; ".join(proposal.conflicts) if proposal.has_conflict else "Ready"
            self.route.setText(
                f"FROM\n{proposal.current_path}\n\nTO\n{proposal.destination}"
                f"\n\nREASON\n{proposal.reason}\n\nSTATUS\n{status}"
            )
        else:
            self.route.setText("Select a proposal to inspect its full route.")

    def _filter_proposals(self):
        for i, row in enumerate(self.model.rows):
            self.table.setRowHidden(i, self.blocked.isChecked() and not row.has_conflict)

    def _edit_rules(self):
        rules = edit_rules(self, self._rules)
        if rules is not None:
            self._rules = rules
            self._save_profile()
            self._build_plan()

    def _edit_filename(self):
        index = self.table.currentIndex()
        if not index.isValid() or self.table.isRowHidden(index.row()):
            return
        row = self.model.rows[index.row()]
        if row.kept:
            return
        name, ok = QInputDialog.getText(self, "Edit destination", "Filename:", text=row.destination.name)
        if ok:
            try:
                validate_folder(name)
            except ValueError as error:
                QMessageBox.warning(self, "Invalid filename", str(error))
                return
            self._filenames[row.current_path] = name
            self._build_plan()

    def _customize_folder(self):
        categories = sorted({item.classification.category for item in self._files})
        category, accepted = QInputDialog.getItem(
            self, "Category folder", "Choose a category:", categories, 0, False
        )
        if not accepted:
            return
        folder, accepted = QInputDialog.getText(
            self, "Category folder", "Folder path inside Organized (use / and optional <year>):",
            text=self._folder_names.get(category, category),
        )
        if not accepted:
            return
        updated = dict(self._folder_names)
        updated[category] = folder
        try:
            validate_destination(folder)
        except ValueError as error:
            QMessageBox.warning(self, "Invalid folder name", str(error))
            return
        self._folder_names = updated
        self._save_profile()
        self._build_plan()

    def _edit_kept(self):
        chosen = QFileDialog.getExistingDirectory(self, "Toggle Keep together for a folder", str(self._directory))
        if not chosen:
            return
        path = Path(chosen)
        if not path.is_relative_to(self._directory):
            QMessageBox.information(self, "Keep together", "Choose a folder inside the scanned folder.")
            return
        if any(path.is_relative_to(project) for project in self._projects):
            QMessageBox.information(self, "Keep together", "This project tree is already protected.")
            return
        self._kept.symmetric_difference_update({path.relative_to(self._directory).as_posix()})
        self._save_profile()
        self._build_plan()

    def _save_profile(self):
        self._settings.setValue(folder_profile_key(self._directory), json.dumps({
            "kept": sorted(self._kept),
            "rules": self._rules, "folders": self._folder_names, "excluded": sorted(self._excluded_types)
        }))

    def _edit_exclusions(self):
        text, ok = QInputDialog.getText(self, "Organizer exclusions",
            "Skip these file extensions in this folder (comma-separated):",
            text=", ".join(sorted(self._excluded_types)))
        if ok:
            self._excluded_types = {part.strip().lower().lstrip(".") for part in text.split(",") if part.strip().lstrip(".")}
            self._save_profile()
            self._build_plan()

    def _toggle_selection(self):
        if self.selected_proposals():
            self.model.unchecked.update(row.current_path for row in self.model.rows if row.eligible)
        else:
            self.model.unchecked.difference_update(row.current_path for row in self.model.rows if row.eligible)
        self.model.replace(self.model.rows)

    def _update_apply(self):
        selected = len(self.selected_proposals())
        self.apply_button.setEnabled(bool(selected))
        self.apply_button.setText(f"Review {selected:,} moves" if selected else "Review moves")
        self.select_button.setEnabled(any(row.eligible for row in self.model.rows))
        self.select_button.setText("Clear selection" if selected else "Select eligible")
        blocked = sum(row.has_conflict for row in self.model.rows)
        self._summary.setText(
            f"{sum(row.kept for row in self.model.rows):,} kept together   ·   "
            f"{sum(not row.kept for row in self.model.rows):,} proposed   ·   {selected:,} selected   ·   "
            f"{blocked:,} blocked   ·   {self._excluded_count:,} excluded"
        )

    def selected_proposals(self):
        return tuple(row for row in self.model.rows
                     if row.eligible and row.current_path not in self.model.unchecked)

    def move_request(self):
        return self._directory, self.selected_proposals(), {item.metadata.path: item.metadata for item in self._files}

    def set_orientation(self, orientation):
        self._splitter.setOrientation(orientation)

    def set_scan_result(self, directory, files, projects=()):
        if directory != self._directory:
            self.model.unchecked.clear()
            with QSignalBlocker(self.use_personal_folders):
                self.use_personal_folders.setChecked(False)
        self._filenames.clear()
        self.rules_button.setEnabled(True)
        self._directory, self._files = directory, files
        self._projects = projects
        self.keep_button.setEnabled(True)
        self.use_personal_folders.setEnabled(False)
        self.model.directory = directory
        try:
            profile = folder_profile(self._settings, directory)
            self._kept = set(profile.get("kept", []))
            self._rules = profile.get("rules", [])
            self._folder_names = dict(profile.get("folders", {}))
            self._excluded_types = set(profile.get("excluded", []))
        except (ValueError, TypeError, AttributeError):
            self._rules, self._folder_names, self._excluded_types, self._kept = [], {}, set(), set()
        self.exclude_button.setEnabled(bool(files))
        self._folder_button.setEnabled(bool(files))
        self._build_plan()

    def set_active(self, active):
        self.active = active
        if not active and self.workers:
            self._build_plan()
        elif active:
            self._start_plan()

    def _build_plan(self):
        self.generation += 1
        self.dirty = True
        for worker in self.workers:
            worker.cancel()
        self.model.replace(())
        if self.active:
            self._summary.setText("Checking destinations…")
            self.plan_progress.begin()
        else:
            self.plan_progress.hide()
        self._start_plan()

    def _start_plan(self):
        if not self.active or not self.dirty or self.workers or self._directory is None:
            return
        self.dirty = False
        included = [item for item in self._files
                    if item.metadata.extension.lstrip(".").lower() not in self._excluded_types]
        self._excluded_count = len(self._files) - len(included)
        self._summary.setText("Checking destinations…")
        self.plan_progress.begin()
        protected = {*self._projects, *(self._directory / name for name in self._kept)}
        worker = PlanWorker(self.generation, self._directory, included, dict(self._folder_names), self,
                            tuple(self._rules), dict(self._filenames), personal_folders=self.personal_folders,
                            prefer_personal=self.use_personal_folders.isChecked(), protected=protected)
        self.workers.add(worker)
        worker.ready.connect(self._accept_plan)
        worker.finished.connect(self._worker_finished)
        start_worker(self, worker)

    def _worker_finished(self):
        worker = self.sender()
        self.workers.discard(worker)
        self._start_plan()

    def _accept_plan(self, generation, rows, error):
        if generation == self.generation:
            available = getattr(self.sender(), "available", {})
            self.use_personal_folders.setEnabled(any(item.classification.category in available for item in self._files))
            self.plan_progress.hide()
            self.model.replace(rows)
            if rows:
                self.table.setCurrentIndex(self.model.index(0, 0))
            if error:
                self._summary.setText(error)
            reveal(self._summary, 160)
