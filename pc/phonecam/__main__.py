"""Entry point: `uv run python -m phonecam`."""
import logging
import sys

from PySide6.QtWidgets import QApplication

from .ui import MainWindow


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = QApplication(sys.argv)
    app.setOrganizationName("PhoneCam")
    app.setApplicationName("PhoneCam")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
