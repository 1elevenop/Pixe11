"""The "update available" strip above the signal path, and the What's new dialog behind it."""
from __future__ import annotations

from urllib.parse import quote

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

ONE_CLICK = ("Update now downloads the new version, closes Pixe11, swaps it in and starts it again. "
             "Your settings and presets stay.")
HOW_TO_UPDATE = ("Download the zip, close Pixe11, then unzip it over your Pixe11 folder. "
                 "Your settings and presets stay. If the notes say the cameras changed, "
                 "run Install cameras.cmd again.")


def open_download(release: Release) -> None:
    QDesktopServices.openUrl(QUrl(release.download_url))


class UpdateBar(QFrame):
    """Hidden until `show_release`. Skip remembers the version; × only hides it until the next start.

    With one-click on (the packaged app in a writable folder) the main button is "Update now" and emits
    `install`; while that runs `set_busy` shows progress and the button emits `cancel`."""

    skip = Signal(str)  # the skipped version
    install = Signal()
    cancel = Signal()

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
        self.download_button.clicked.connect(self._main_clicked)
        self.one_click = False
        self.busy = False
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

    def set_one_click(self, on: bool) -> None:
        self.one_click = on
        if not self.busy:
            self.download_button.setText("Update now" if on else "Download")

    def show_release(self, release: Release) -> None:
        self.release = release
        if not self.busy:
            self.text.setText(f"Pixe11 {release.version} is out. You have {__version__}.")
        self.show()

    def set_busy(self, text: str | None) -> None:
        """Progress text while a one-click update runs; None ends it."""
        self.busy = text is not None
        self.download_button.setText("Cancel" if self.busy else ("Update now" if self.one_click else "Download"))
        for b in (self.notes_button, self.skip_button, self.close_button):
            b.setEnabled(not self.busy)
        if self.busy:
            self.text.setText(text)
        elif self.release is not None:
            self.text.setText(f"Pixe11 {self.release.version} is out. You have {__version__}.")

    def _main_clicked(self) -> None:
        if self.busy:
            self.cancel.emit()
        elif self.one_click:
            self.install.emit()
        elif self.release is not None:
            open_download(self.release)

    def _skip(self) -> None:
        if self.release is not None:
            self.skip.emit(self.release.version)
        self.hide()

    def show_notes(self) -> None:
        if self.release is not None:
            dialog = ReleaseNotesDialog(self.release, self.window(), one_click=self.one_click)
            if dialog.exec() == QDialog.DialogCode.Accepted and self.one_click:
                self.install.emit()


class ReleaseNotesDialog(QDialog):
    def __init__(self, release: Release, parent: QWidget | None = None, one_click: bool = False):
        super().__init__(parent)
        self.setWindowTitle(f"Pixe11 {release.version}")
        self.resize(560, 480)
        lay = QVBoxLayout(self)
        lay.setSpacing(12)
        lay.addWidget(set_props(QLabel(f"What's new in {release.version}"), role="title"))
        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        page = quote(release.page_url, safe=":/?&=#%")  # encoded, so that it stays inside the link
        self.notes.setMarkdown(release.notes or f"No notes. See [the release page]({page}).")
        lay.addWidget(self.notes, 1)
        how = set_props(QLabel(ONE_CLICK if one_click else HOW_TO_UPDATE), role="secondary")
        how.setWordWrap(True)
        lay.addWidget(how)
        buttons = QDialogButtonBox()
        label = "Update now" if one_click else "Download"
        download = set_props(buttons.addButton(label, QDialogButtonBox.ButtonRole.AcceptRole), role="primary")
        if not one_click:
            download.clicked.connect(lambda: open_download(release))
        buttons.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
