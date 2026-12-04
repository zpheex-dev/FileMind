"""Background tasks used by the desktop interface."""

from dataclasses import replace
import logging
from pathlib import Path

from PySide6.QtCore import Signal

from filemind.analyzer.metadata import FileMetadata, analyze_file
from filemind.analyzer.verified import metadata_signature, recorded_stream
from filemind.categorizer.classifier import (
    Classifier,
    RuleBasedClassifier,
)
from filemind.duplicate_detector.detector import find_duplicates
from filemind.gui.tasks import TaskState, Worker
from filemind.scan_workflow import ScanWorkflow


LOGGER = logging.getLogger(__name__)


class DirectoryScanWorker(Worker):
    """Scan and analyze a directory without blocking the GUI thread."""

    progress = Signal(str, int, int, int)
    completed = Signal(object, object, object)
    failed = Signal(object, str)
    cancelled = Signal(object)

    def __init__(
        self,
        directory: Path,
        classifier: Classifier | None = None,
    ) -> None:
        super().__init__()
        self.directory = directory
        classifier = (
            RuleBasedClassifier() if classifier is None else classifier
        )
        self.scan = ScanWorkflow(directory, classifier, self.token)

    def cancel(self) -> None:
        self.token.set()

    def execute(self) -> None:
        try:
            files = self.scan.collect(self.progress.emit)
            if files is None:
                self.outcome = TaskState.CANCELLED
                self.cancelled.emit(self.directory)
            else:
                self.completed.emit(self.directory, files, self.scan.result.issues)
        except Exception as error:
            self.outcome = TaskState.FAILED
            LOGGER.exception("Scan failed")
            self.failed.emit(self.directory, str(error))


class DuplicateScanWorker(Worker):
    """Hash duplicate candidates in the background."""

    progress = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, files: list[FileMetadata], generation: int = 0) -> None:
        super().__init__()
        self.generation = generation
        self._files = tuple(files)

    def cancel(self) -> None:
        self.token.set()

    @property
    def cancel_requested(self):
        return self.token.is_set()

    def execute(self) -> None:
        try:
            result = find_duplicates(
                self._files,
                progress_callback=self.progress.emit,
                cancellation_event=self.token,
            )
            if self.token.is_set():
                result = replace(result, groups=(), cancelled=True)
            if result.cancelled:
                self.outcome = TaskState.CANCELLED
            self.completed.emit(result)
        except Exception as error:
            self.outcome = TaskState.FAILED
            LOGGER.exception("Duplicate check failed")
            self.failed.emit(str(error))


class PreviewWorker(Worker):
    completed = Signal(object)

    def __init__(self, path: Path, cached: FileMetadata | None = None) -> None:
        super().__init__()
        self.path = path
        self.cached = cached
        self.stop = self.token

    def cancel(self):
        self.stop.set()

    def execute(self) -> None:
        try:
            cached = self.cached
            if cached is not None and cached.content_status != "error":
                try:
                    with recorded_stream(self.path, metadata_signature(cached)):
                        pass
                    self.completed.emit(cached)
                    return
                except (OSError, ValueError):
                    pass
            self.completed.emit(analyze_file(self.path, cancel=self.stop))
        except InterruptedError:
            self.outcome = TaskState.CANCELLED
            return
        except Exception:
            self.outcome = TaskState.FAILED
            LOGGER.exception("Preview failed for %s", self.path)
            self.completed.emit(None)
