"""Cooperative desktop workers. The UI thread owns registration and shutdown."""
from enum import Enum
from threading import Event
from typing import Callable, Generic, TypeVar

from PySide6.QtCore import QObject, QThread, Qt, SIGNAL, Signal, Slot

from filemind.analyzer.verified import OperationCancelled


class TaskState(Enum):
    PENDING = "pending"
    RUNNING = "running"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Worker(QThread):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.token = Event()
        self.outcome = TaskState.PENDING

    @property
    def state(self):
        if self.outcome == TaskState.RUNNING and self.token.is_set():
            return TaskState.CANCELLING
        return self.outcome

    def request_cancel(self):
        self.token.set()

    def run(self):
        self.outcome = TaskState.RUNNING
        try:
            self.execute()
        except Exception:
            self.outcome = TaskState.FAILED
            raise
        else:
            if self.outcome == TaskState.RUNNING:
                self.outcome = TaskState.COMPLETED


class TaskManager(QObject):
    shutdown_ready = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.active = set()
        self.foreground = None
        self._foreground_finished = None
        self.closing = False

    @property
    def foreground_available(self):
        return not self.closing and self.foreground is None

    def current(self, worker_type):
        return self.foreground if isinstance(self.foreground, worker_type) else None

    def start(self, worker, *, foreground=False, finished=None):
        if self.closing:
            raise RuntimeError("The workspace is closing")
        if worker in self.active:
            raise RuntimeError("Task is already registered")
        if foreground:
            if not self.foreground_available:
                raise RuntimeError("The workspace is busy")
            self.foreground = worker
            self._foreground_finished = finished
        worker.setParent(self)
        self.active.add(worker)
        worker.finished.connect(self.finished, Qt.QueuedConnection)
        worker.start()

    @Slot()
    def finished(self):
        worker = self.sender()
        if worker not in self.active:
            return
        self.active.remove(worker)
        finished = None
        if self.foreground is worker:
            finished = self._foreground_finished
            self.foreground = self._foreground_finished = None
        try:
            if finished is not None:
                finished(worker)
        finally:
            worker.deleteLater()
            if self.closing and not self.active:
                self.shutdown_ready.emit()

    def shutdown(self):
        self.closing = True
        workers = tuple(self.active)
        for worker in workers:
            worker.request_cancel()
        return workers


def start_worker(owner, worker):
    # A modal dialog is its own Qt window. Walk its owner chain to the shell.
    while owner is not None:
        manager = getattr(owner, "task_manager", None)
        if manager is not None:
            manager.start(worker)
            return
        owner = owner.parent()
    worker.finished.connect(worker.deleteLater)
    worker.start()


T = TypeVar("T")


class Task(Worker, Generic[T]):
    def __init__(self, parent, operation: Callable[[Event], T]):
        super().__init__(parent)
        self.operation = operation
        self.cancel = self.token
        self.error = ""
        self.value: T | None = None

    def on_finished(self, owner, callback):
        QObject.connect(self, SIGNAL("finished()"), owner, callback, Qt.QueuedConnection)

    def execute(self):
        try:
            self.value = self.operation(self.token)
        except OperationCancelled as error:
            self.outcome = TaskState.CANCELLED
            self.error = str(error)
        except Exception as error:
            self.outcome = TaskState.FAILED
            self.error = str(error) or type(error).__name__
