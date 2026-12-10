"""Entry point: `uv run python -m phonecam` (or the packaged Pixe11.exe).

Options (all optional):
  --connect HOST[:PORT] --code 1234   connect on start (e.g. from a desktop shortcut)
  --settings FILE.ini                 keep settings in an INI file instead of the registry
  --log FILE                          log file (default: %LOCALAPPDATA%/Pixe11/pixe11.log when
                                      there is no console, as in the packaged windowed exe)
"""
import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from . import appdata, gpu, single_instance, theme
from .ui import MainWindow

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Our options and the remaining (Qt) arguments."""
    ap = argparse.ArgumentParser(prog="Pixe11", add_help=False)
    ap.add_argument("--connect", metavar="HOST[:PORT]")
    ap.add_argument("--code")
    ap.add_argument("--settings", metavar="FILE")
    ap.add_argument("--log", metavar="FILE")
    return ap.parse_known_args(argv)


def default_log_path() -> Path:
    return appdata.data_dir() / "pixe11.log"


def setup_logging(log_file: str | None) -> None:
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:  # None in a windowed (no console) exe
        handlers.append(logging.StreamHandler())
    path = Path(log_file) if log_file else (default_log_path() if sys.stderr is None else None)
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(RotatingFileHandler(path, maxBytes=1_000_000, backupCount=1, encoding="utf-8"))
        except OSError:
            pass
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, handlers=handlers or [logging.NullHandler()])


def main() -> int:
    args, qt_argv = parse_args(sys.argv[1:])
    setup_logging(args.log)
    app = QApplication([sys.argv[0], *qt_argv])
    name = single_instance.server_name(args.settings)
    claim = single_instance.acquire(name, {"connect": args.connect, "code": args.code})
    if claim is None:
        logging.getLogger(__name__).info("Pixe11 is already running: brought it to the front")
        return 0
    app.setOrganizationName("PhoneCam")
    app.setApplicationName("Pixe11")  # settings stay under PhoneCam (QSettings in ui.py), so nothing is lost
    theme.apply(app)
    gpu.prepare()  # the look's optical effects run on the GPU when OpenGL 3.3 is there (else the CPU)
    settings = QSettings(args.settings, QSettings.Format.IniFormat) if args.settings else None
    window = MainWindow(settings=settings)
    window.show()
    instance = single_instance.InstanceServer(name, app)
    instance.message.connect(window.on_second_launch)
    if args.connect:
        window.connect_to(args.connect, args.code or "")
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
