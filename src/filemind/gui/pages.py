"""Desktop navigation page registry."""
from collections.abc import Callable

from PySide6.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWidget

from filemind.gui.inbox import InboxPage
from filemind.gui.history import ActivityHistoryPage
from filemind.gui.scan_report import DashboardPage
from filemind.gui.components import SurfaceCard, add_card_heading
from filemind.gui.duplicates_page import DuplicateFinderPage
from filemind.gui.my_files import MyFilesPage
from filemind.gui.organizer_page import OrganizerPage, folder_profile, folder_profile_key


class SettingsPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        card = SurfaceCard()
        add_card_heading(card.content_layout, "FileMind", "Local desktop file organizer  ·  Version 0.6.0")
        note = QLabel("Scans and exact duplicate checks run on this device. Review moves in Organizer and restore them from History.")
        note.setWordWrap(True)
        card.content_layout.addWidget(note)
        self.reduce_motion = QCheckBox("Reduce motion")
        card.content_layout.addWidget(self.reduce_motion)
        layout.addWidget(card)
        layout.addStretch(1)


PAGE_FACTORIES: dict[str, Callable[[], QWidget]] = {
    "Dashboard": DashboardPage,
    "My Files": MyFilesPage,
    "AI Organizer": OrganizerPage,
    "Duplicate Finder": DuplicateFinderPage,
    "Downloads inbox": InboxPage,
    "Activity History": ActivityHistoryPage,
    "Settings": SettingsPage,
}
