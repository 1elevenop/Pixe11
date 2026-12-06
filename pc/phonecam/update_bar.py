"""The "update available" strip above the signal path, and the What's new dialog behind it."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .theme import set_props
from .updates import Release
from .version import __version__

HOW_TO_UPDATE = ("Download the zip, close Pixe11, then unzip it over your Pixe11 folder. "
                 "Your settings and presets stay. If the notes say the cameras changed, "
                 "run Install cameras.cmd again.")


def open_download(release: Release) -> None:
    QDesktopServices.openUrl(QUrl(release.download_url))


class UpdateBar(QFrame):
    """Hidden until `show_release`. Skip remembers the version; × only hides it until the next start."""

    skip = Signal(str)  # the skipped version

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        set_props(self, role="card")
        self.release: Release | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 10, 10)
        lay.setSpacing(10)
        lay.addWidget(set_props(QLabel("Update"), role="eyebrow"))
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.text, 1)
        self.notes_button = QPushButton("What's new")
        self.notes_button.clicked.connect(self.show_notes)
        lay.addWidget(self.notes_button)
        self.download_button = set_props(QPushButton("Download"), role="primary")
        self.download_button.clicked.connect(lambda: self.release and open_download(self.release))
        lay.addWidget(self.download_button)
        self.skip_button = QPushButton("Skip this version")
        self.skip_button.clicked.connect(self._skip)
        lay.addWidget(self.skip_button)
        self.close_button = set_props(QPushButton("✕"), role="icon")
        self.close_button.setFixedSize(28, 26)
        self.close_button.setToolTip("Hide until Pixe11 starts again")
        self.close_button.setAccessibleName("Hide update notice")
        self.close_button.clicked.connect(self.hide)
        lay.addWidget(self.close_button)
        self.hide()

    def show_release(self, release: Release) -> None:
        self.release = release
        self.text.setText(f"Pixe11 {release.version} is out. You have {__version__}.")
        self.show()

    def _skip(self) -> None:
        if self.release is not None:
            self.skip.emit(self.release.version)
        self.hide()

    def show_notes(self) -> None:
        if self.release is not None:
            ReleaseNotesDialog(self.release, self.window()).exec()


class ReleaseNotesDialog(QDialog):
    def __init__(self, release: Release, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"Pixe11 {release.version}")
        self.resize(560, 480)
        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        lay.addWidget(set_props(QLabel(f"What's new in {release.version}"), role="title"))
        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.setMarkdown(release.notes or f"No notes. See [the release page]({release.page_url}).")
        lay.addWidget(self.notes, 1)
        how = set_props(QLabel(HOW_TO_UPDATE), role="secondary")
        how.setWordWrap(True)
        lay.addWidget(how)
        buttons = QDialogButtonBox()
        download = set_props(buttons.addButton("Download", QDialogButtonBox.ButtonRole.AcceptRole), role="primary")
        download.clicked.connect(lambda: open_download(release))
        buttons.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
