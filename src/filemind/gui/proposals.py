import logging

from PySide6.QtGui import QColor
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal

from filemind.gui.tasks import TaskState, Worker
from filemind.gui.theme import AMBER, SUCCESS
from filemind.organizer.planner import available_personal_folders, propose_organization


LOGGER = logging.getLogger(__name__)


class PlanWorker(Worker):
    ready = Signal(int, object, str)

    def __init__(self, generation, directory, files, folders, parent, rules=(), filenames=None,
                 *, personal_folders, prefer_personal, protected):
        super().__init__(parent)
        self.args = directory, files, folders, rules, filenames
        self.personal_folders = personal_folders
        self.prefer_personal = prefer_personal
        self.protected = protected
        self.stop = self.token
        self.generation = generation

    def cancel(self):
        self.stop.set()

    def execute(self):
        try:
            self.available = available_personal_folders(self.args[0], self.personal_folders) if self.personal_folders else {}
            rows = propose_organization(*self.args, personal_folders=self.available if self.prefer_personal else {},
                                        protected=self.protected, cancel=self.stop)
        except InterruptedError:
            self.outcome = TaskState.CANCELLED
            return
        except Exception as error:
            self.outcome = TaskState.FAILED
            LOGGER.exception("Could not check organization destinations")
            self.ready.emit(self.generation, (), str(error) or "Could not check destinations.")
        else:
            self.ready.emit(self.generation, rows, "")


class ProposalModel(QAbstractTableModel):
    headings = ("SOURCE", "DESTINATION", "REASON", "STATUS")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()
        self.unchecked = set()
        self.directory = None

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headings)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headings[section]
        return super().headerData(section, orientation, role)

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and index.column() == 0 and self.rows[index.row()].eligible:
            flags |= Qt.ItemIsUserCheckable
        return flags

    def data(self, index, role):
        if not index.isValid():
            return
        row = self.rows[index.row()]
        if role == Qt.CheckStateRole and index.column() == 0 and row.eligible:
            return Qt.Unchecked if row.current_path in self.unchecked else Qt.Checked
        if role == Qt.DisplayRole and self.directory is not None and index.column() < 2:
            path = (row.current_path, row.destination)[index.column()]
            return str(path.relative_to(self.directory) if path.is_relative_to(self.directory) else path)
        if index.column() == 3:
            if role == Qt.ForegroundRole:
                return QColor(AMBER if row.has_conflict else SUCCESS)
            if role == Qt.DisplayRole:
                if row.kept:
                    return "Kept together"
                return "BLOCKED" if row.has_conflict else "READY"
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return (str(row.current_path), str(row.destination), row.reason,
                    "; ".join(row.conflicts) or "No conflict detected")[index.column()]

    def setData(self, index, value, role):
        if role != Qt.CheckStateRole or not (self.flags(index) & Qt.ItemIsUserCheckable):
            return False
        path = self.rows[index.row()].current_path
        if Qt.CheckState(value) == Qt.Checked:
            self.unchecked.discard(path)
        else:
            self.unchecked.add(path)
        self.dataChanged.emit(index, index, [role])
        return True
