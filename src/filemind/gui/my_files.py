from pathlib import Path
from filemind.gui.tasks import Task, start_worker
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, QSignalBlocker, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QTableView,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from filemind.database.search import last_refresh, refresh, search
from filemind.inventory import inventory
from filemind.gui.file_model import FileTableModel, format_size as _format_size
from filemind.gui.motion import ScanProgress, SnapshotTransition, can_animate
from filemind.gui.theme import fixed_font
from filemind.gui.workers import PreviewWorker
from filemind.gui.components import (
    EmptyState,
    FeedbackButton,
    SurfaceCard,
    add_card_heading,
    detail_label,
    reveal,
)
from filemind.categorizer.classifier import ClassifiedFile


class MyFilesPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search by filename or location")
        self._search.setEnabled(False)
        self.search_mode = QComboBox()
        self.search_mode.setAccessibleName("Search in")
        self.search_mode.addItems(["Name or path", "Contents", "Both"])
        self.extension = QComboBox()
        self.extension.setAccessibleName("File type")
        self.extension.addItem("All types")
        self.database = None
        self._query_task = None
        self._status_task = None
        self._index_task = None
        self._snippets = {}
        self._last_refresh = None
        self._index_label = QLabel("Local content index has never been refreshed")
        self.index_button = FeedbackButton("Build / refresh index")
        self.index_button.setEnabled(False)
        self.index_button.clicked.connect(self._refresh_index)
        self._category_filter = QComboBox()
        self._category_filter.addItem("All categories")
        self._category_filter.setEnabled(False)
        self._results_label = QLabel("No scan results yet")
        self._results_label.setObjectName("MutedText")
        toolbar.addWidget(self.search_mode)
        toolbar.addWidget(self._search, 1)
        toolbar.addWidget(self.extension)
        toolbar.addWidget(self._category_filter)
        self.tools_button = FeedbackButton('Tools')
        self.tools_button.setEnabled(False)
        toolbar.addWidget(self.tools_button)
        self._results_label.setWordWrap(True)
        layout.addLayout(toolbar)
        index_controls = QHBoxLayout()
        index_controls.addWidget(self._index_label, 1)
        index_controls.addWidget(self.index_button)
        layout.addLayout(index_controls)
        layout.addWidget(self._results_label)

        self._model = FileTableModel(self)
        self._table = QTableView()
        self._table.setModel(self._model)
        self._table.setSortingEnabled(True)
        self._table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self._table.setShowGrid(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.verticalHeader().setMinimumSectionSize(24)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._preview_worker = None
        self._pending_preview = None
        self._preview_cache = {}
        self.inventory_generation = 0
        self._closing = False
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        for column, width in enumerate((185, 54, 72, 142, 108)):
            self._table.setColumnWidth(column, width)
        # The inspector shows the full location and the rule explanation.
        self._table.hideColumn(5)
        self._table.hideColumn(6)
        self._table.hideColumn(7)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setMinimumHeight(260)
        self._analyses: list[ClassifiedFile] = []
        self._selected_path: Path | None = None

        self._view_stack = QStackedWidget()
        empty_card = SurfaceCard()
        self._empty_state = EmptyState(
            "No files to display",
            "Choose a folder to browse its files.",
            icon="▤",
        )
        empty_card.content_layout.addWidget(self._empty_state)
        self._view_stack.addWidget(empty_card)
        self._view_stack.addWidget(self._table)
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(self._view_stack)
        self._splitter.setChildrenCollapsible(False)

        self._preview_card = SurfaceCard()
        add_card_heading(
            self._preview_card.content_layout,
            "File inspector",
        )
        self._preview = QPlainTextEdit()
        self._preview.setObjectName("ContentPreview")
        self._preview.setFont(fixed_font())
        self._preview.setReadOnly(True)
        self._preview.setPlaceholderText("Select a file to preview its text.")
        self._preview.setMinimumHeight(105)
        self._file_name = detail_label()
        self._file_name.setObjectName("CardTitle")
        self.file_details = detail_label()
        self.file_details.setFont(fixed_font())
        self._preview_status = QLabel("Select a file")
        self._preview_status.setObjectName("SectionCaption")
        self.preview_progress = ScanProgress(width=None)
        self.preview_progress.setAccessibleName("File preview loading")
        self._copy = FeedbackButton("Copy path")
        self._copy.setEnabled(False)
        self._copy.clicked.connect(self._copy_path)
        self._open_folder = FeedbackButton("Open containing folder")
        self._open_folder.setEnabled(False)
        self._open_folder.clicked.connect(self._show_folder)
        actions = QHBoxLayout()
        actions.addWidget(self._copy)
        actions.addWidget(self._open_folder)
        actions.addStretch()
        self._preview_card.content_layout.addWidget(self._file_name)
        self._preview_card.content_layout.addLayout(actions)
        self._preview_card.content_layout.addWidget(self.file_details)
        self._preview_card.content_layout.addWidget(self._preview_status)
        self._preview_card.content_layout.addWidget(self.preview_progress)
        self._preview_card.content_layout.addWidget(self._preview)
        self.inspector_toggle = FeedbackButton("Inspector")
        self.inspector_toggle.setCheckable(True)
        self.inspector_toggle.setChecked(True)
        self.inspector_toggle.toggled.connect(self._toggle_inspector)
        self.inspector_toggle.setEnabled(False)
        toolbar.addWidget(self.inspector_toggle)
        self._preview_card.setVisible(False)
        self._splitter.addWidget(self._preview_card)
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 2)
        self._splitter.setSizes([680, 420])
        layout.addWidget(self._splitter, 1)
        self._file_transition = SnapshotTransition(self)

        self._table.selectionModel().currentRowChanged.connect(
            lambda current, previous: self._display_selected_file(current.row(), 0, previous.row(), 0)
        )
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._filter_rows)
        self._search.textChanged.connect(lambda: self._search_timer.start())
        self._category_filter.currentTextChanged.connect(self._filter_rows)
        self.extension.currentTextChanged.connect(self._filter_rows)
        self.search_mode.currentTextChanged.connect(self._filter_rows)

    def _toggle_inspector(self, visible):
        self._file_transition.clear()
        self._preview_card.setVisible(visible)
        if visible:
            reveal(self._preview_card, 160)

    def _copy_path(self):
        if self._selected_path is not None:
            QApplication.clipboard().setText(str(self._selected_path))
            reveal(self._copy, 160)

    def _show_folder(self):
        path = self._selected_path
        if path is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            QMessageBox.warning(self, "Could not open folder", str(path.parent))

    def _clear_details(self):
        self._file_transition.clear()
        self._selected_path = None
        self._pending_preview = None
        self._copy.setEnabled(False)
        self._open_folder.setEnabled(False)
        self._preview.clear()
        self._file_name.clear()
        self.file_details.clear()
        self._preview_status.setText("Select a file")
        self.preview_progress.hide()

    def prepare_shutdown(self):
        self._closing = True
        self._pending_preview = None

    def set_orientation(self, orientation):
        self._splitter.setOrientation(orientation)

    def selected_record(self):
        index = self._table.currentIndex()
        return self._model.files[index.row()].metadata if index.isValid() else None

    def show_category(self, category):
        self._search.clear()
        self._category_filter.setCurrentText(category)

    def set_scan_result(
        self,
        directory: Path,
        files: list[ClassifiedFile],
        issues=(), *, workspace=None,
    ) -> None:
        if self._index_task:
            self._index_task.cancel.set()
            self._index_task = None
        if self._query_task:
            self._query_task.cancel.set()
            self._query_task = None
        same_root = getattr(self, "view", None) is not None and self.view.root == directory
        ext = self.extension.currentText() if same_root else "All types"
        category = self._category_filter.currentText() if same_root else "All categories"
        self._analyses = files
        self.view = workspace.view if workspace else inventory(directory, (item.metadata for item in files), issues)
        self.index_button.setEnabled(self.database is not None)
        self._show_refresh_time(None)
        with QSignalBlocker(self.extension):
            self.extension.clear()
            extensions = {item.metadata.extension for item in files if item.metadata.extension}
            self.extension.addItems(["All types", *sorted(extensions)])
            self.extension.setCurrentText(ext)
        self.tools_button.setEnabled(True)
        self.inventory_generation = workspace.generation if workspace else self.inventory_generation + 1
        if self.database is not None:
            self._status_task = self._search_task(lambda _: last_refresh(self.database, directory), self._show_refresh_time)
        self._preview_cache.clear()
        self._pending_preview = None
        categories = {item.classification.category for item in files}
        if not same_root:
            self._search.clear()
        self._search.setEnabled(bool(files))
        self._category_filter.blockSignals(True)
        self._category_filter.clear()
        self._category_filter.addItem("All categories")
        self._category_filter.addItems(sorted(categories, key=str.casefold))
        self._category_filter.setCurrentText(category)
        self._category_filter.setEnabled(bool(files))
        self._category_filter.blockSignals(False)
        self._results_label.setText(f"{len(files):,} files")
        self._results_label.setToolTip(str(directory))
        self.inspector_toggle.setEnabled(bool(files))
        self._preview_card.setVisible(bool(files) and self.inspector_toggle.isChecked())
        if files:
            self._view_stack.setCurrentWidget(self._table)
            self._filter_rows()
        else:
            self._model.set_files([])
            self._empty_state.set_message(
                "No files found",
                f"No files were found in {directory} or its accessible subfolders.",
            )
            self._view_stack.setCurrentIndex(0)
            self._clear_details()

    def _display_selected_file(
        self,
        row: int,
        _column: int,
        previous_row: int,
        _previous_column: int,
        preview_metadata=None,
    ) -> None:
        if not 0 <= row < self._model.rowCount():
            self._clear_details()
            return

        classified_file = self._model.files[row]
        scanned = classified_file.metadata
        metadata = preview_metadata if preview_metadata is not None else scanned
        classification = classified_file.classification
        changed_selection = (preview_metadata is None and previous_row >= 0
                             and self._selected_path != scanned.path)
        self._selected_path = scanned.path
        self._file_name.setText(scanned.name)
        self._copy.setEnabled(True)
        self._open_folder.setEnabled(True)
        size = ("Unavailable" if metadata.size_bytes is None else
                f"{metadata.size_bytes:,} bytes ({_format_size(metadata.size_bytes)})")
        modified = (f"{metadata.modified_at:%Y-%m-%d %H:%M:%S} local"
                    if metadata.modified_at else "Unavailable")
        created = (f"{metadata.created_at:%Y-%m-%d %H:%M:%S} local"
                   if metadata.created_at else "Unavailable")
        changed = preview_metadata is not None and (
            scanned.identity, scanned.size_bytes, scanned.modified_at_ns
        ) != (metadata.identity, metadata.size_bytes, metadata.modified_at_ns)
        details = [
            str(scanned.path),
            f"Type        {metadata.extension or 'No extension'}",
            f"Size        {size}",
            f"Modified    {modified}",
            f"Created     {created}",
            f"Category    {classification.category}",
            f"Rule        {classification.explanation}",
            f"Strength    {classification.confidence:.0%} (heuristic)",
        ]
        if scanned.path in self._snippets:
            details.append(f"Matching text    {self._snippets[scanned.path]}")
        if changed:
            details.append("File differs from the scanned inventory")
        if scanned.analysis_error:
            details.append(f"Scan issue  {scanned.analysis_error}")
        self.file_details.setText("\n".join(details))
        if preview_metadata is None:
            if changed_selection:
                self._animate_file_name(row, scanned.name)
            self._preview_status.setText("PREVIEW  ·  LOADING")
            self.preview_progress.begin()
            self._preview.clear()
            self._pending_preview = metadata.path
            self._start_preview()
            return

        if metadata.content_status == "extracted":
            status = "Truncated" if metadata.content_truncated else "Ready"
            text = metadata.extracted_text or "No text content found."
        elif metadata.content_status == "unsupported":
            status = "Unsupported"
            text = f"No text preview for {metadata.extension or 'files with no extension'}."
        else:
            status = "Skipped" if metadata.content_status == "skipped" else "Unreadable"
            text = metadata.analysis_error or "Content could not be analyzed."
        self._preview_status.setText(f"PREVIEW  ·  {status.upper()}")
        self.preview_progress.hide()
        self._preview.setPlainText(text)
        reveal(self._preview.viewport(), 160, 0.7)

    def _animate_file_name(self, row, name):
        self._file_transition.clear()
        if not can_animate(self._file_name):
            return
        viewport = self._table.viewport()
        cell = self._table.visualRect(self._model.index(row, 0))
        metrics = self._table.fontMetrics()
        cell.setWidth(min(cell.width(), metrics.horizontalAdvance(name) + 10))
        cell.adjust(0, 4, 0, -4)
        cell = cell.intersected(viewport.rect())
        if cell.isEmpty():
            return
        start = QRectF(cell.translated(viewport.mapTo(self, QPoint())))
        title = self._file_name
        end = QRectF(title.rect())
        end.moveTopLeft(title.mapTo(self, QPoint()))
        end.setWidth(min(end.width(), title.fontMetrics().horizontalAdvance(name) + 12))
        self._file_transition.play(viewport.grab(cell), start, end)
        reveal(title, 240, 0.35)

    def _start_preview(self):
        if self._closing or self._preview_worker is not None or self._pending_preview is None:
            return
        path = self._pending_preview
        self._pending_preview = None
        worker = PreviewWorker(path, self._preview_cache.pop(path, None))
        worker.generation = self.inventory_generation
        self._preview_worker = worker
        worker.completed.connect(self._preview_completed)
        worker.finished.connect(self._preview_finished)
        start_worker(self, worker)

    def _preview_completed(self, metadata):
        if self._preview_worker.generation != self.inventory_generation:
            return
        if metadata is not None:
            # A bounded cache avoids retaining text for the entire scan.
            if len(self._preview_cache) >= 8:
                self._preview_cache.pop(next(iter(self._preview_cache)))
            self._preview_cache[metadata.path] = metadata
        current = self._table.currentIndex()
        if current.isValid():
            selected = self._model.files[current.row()].metadata.path
            if metadata is None and selected == self._preview_worker.path:
                self._preview_status.setText("PREVIEW  ·  UNREADABLE")
                self.preview_progress.hide()
                self._preview.setPlainText("Preview could not be loaded.")
                reveal(self._preview.viewport(), 160)
            elif metadata is not None and selected == metadata.path:
                self._display_selected_file(current.row(), 0, -1, -1, metadata)

    def _preview_finished(self):
        self._preview_worker = None
        self._start_preview()

    def _search_task(self, operation, complete):
        task = Task(self, operation)
        generation = self.inventory_generation

        def finished():
            if generation == self.inventory_generation and not task.cancel.is_set() and not self._closing:
                complete(task.value, task.error)

        task.on_finished(self, finished)
        start_worker(self, task)
        return task

    def _show_refresh_time(self, value, error=""):
        self._status_task = None
        self._last_refresh = value
        label = f"Index refreshed {value} UTC" if value else "No recorded index refresh"
        self._index_label.setText(f"{label} · {error}" if error else label)

    def _refresh_index(self):
        view = self.view
        if self._status_task:
            self._status_task.cancel.set()
            self._status_task = None
        self.index_button.setEnabled(False)
        self._index_label.setText("Refreshing local content index…")

        def build(cancel):
            result = refresh(self.database, view, cancel)
            return result, last_refresh(self.database, view.root)

        def complete(value, error):
            self._index_task = None
            self.index_button.setEnabled(True)
            if error:
                self._show_refresh_time(self._last_refresh, error)
            else:
                self._show_refresh_time(value[1])
                self._index_label.setToolTip(value[0])
            self._filter_rows()

        self._index_task = self._search_task(build, complete)

    def _filter_rows(self, _text: str = "") -> None:
        self._search_timer.stop()
        if self._closing:
            return
        if self._query_task:
            self._query_task.cancel.set()
            self._query_task = None
        terms = self._search.text().strip()
        mode = self.search_mode.currentText()
        self._search.setPlaceholderText("Search indexed words" if mode == "Contents" else "Search files")
        if terms and mode != "Name or path" and self.database and hasattr(self, "view"):
            root = self.view.root
            ext = self.extension.currentText() if self.extension.currentIndex() > 0 else ""

            def complete(rows, error):
                self._query_task = None
                self._show_matches(terms, mode, {root / name: snippet for name, snippet in rows or ()})
                if error:
                    self._results_label.setText(f"{self._results_label.text()} · {error}")

            self._query_task = self._search_task(lambda cancel: search(self.database, root, terms, ext, cancel), complete)
            return
        self._show_matches(terms, mode, {})

    def _show_matches(self, terms, mode, snippets):
        self._snippets = snippets
        query = terms.casefold()
        category = self._category_filter.currentText()
        files = self._analyses if category == "All categories" else [
            item for item in self._analyses if item.classification.category == category
        ]
        ext = self.extension.currentText() if self.extension.currentIndex() > 0 else ""
        matches = {item.metadata.path: item for item in files if (not ext or item.metadata.extension == ext)
                   and (not query or item.metadata.path in snippets or
                        mode != "Contents" and query in str(item.metadata.path).casefold())}
        self._model.set_files(matches.values(), snippets)
        self._table.setColumnHidden(7, not bool(snippets))
        count = self._model.rowCount()
        known_sizes = [item.metadata.size_bytes for item in self._model.files
                       if item.metadata.size_bytes is not None]
        coverage = f" ({len(known_sizes):,}/{count:,} sizes)" if len(known_sizes) != count else ""
        self._results_label.setText(
            f"{count:,} of {len(self._analyses):,} files  ·  "
            f"{_format_size(sum(known_sizes))} known{coverage}"
        )
        reveal(self._results_label, 150)
        if count:
            self._table.setCurrentIndex(self._model.index(0, 0))
        else:
            self._clear_details()
