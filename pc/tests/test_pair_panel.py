import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import segno
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QTextDocument
from PySide6.QtGui import Qt as GuiQt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from phonecam import pair_panel, theme
from phonecam.pair_panel import PairPanel
from phonecam.pairing import qr_text

TEXT = qr_text(bytes(range(16)), "STUDIO-PC")  # a made-up secret
LONG_TEXT = qr_text(bytes(range(16)), "A" * 60)
QUIET = 4
SIGNALS = ("cancelled", "digits_wanted", "qr_wanted", "confirmed", "pair_again", "expired")


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app


@pytest.fixture
def make(qapp):
    """make(width, height) -> (panel over a parent of that size, list of emitted signal names)."""
    kept = []

    def build(width=420, height=480):
        host = QWidget()
        host.resize(width, height)
        panel = PairPanel(host)
        panel.setGeometry(0, 0, width, height)
        seen = []
        for name in SIGNALS:
            getattr(panel, name).connect(lambda name=name: seen.append(name))
        host.show()
        kept.append(host)
        return panel, seen

    yield build
    for host in kept:
        host.hide()


def matrix_of(text):
    qr = segno.make(text, error="m", boost_error=False, micro=False)
    return [[bool(v) for v in row] for row in qr.matrix_iter(scale=1, border=QUIET)]


def check_code(panel, text):
    """The grabbed panel shows every module of `text`'s code, quiet zone included. Returns the code's width
    in logical pixels."""
    QApplication.processEvents()
    image = panel.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
    ratio = image.devicePixelRatio()
    want = matrix_of(text)
    n = len(want)
    module = round(panel.code.width() * ratio / n)
    corner = panel.code.mapTo(panel, QPoint(0, 0))
    left, top = round(corner.x() * ratio), round(corner.y() * ratio)
    assert left >= 0 and top >= 0
    assert left + n * module <= image.width() + 1 and top + n * module <= image.height() + 1
    for y in range(n):
        for x in range(n):
            colour = 0xFF000000 if want[y][x] else 0xFFFFFFFF
            # near all four corners: a module drawn a pixel off or smoothed is caught
            for dx in (1, module - 2):
                for dy in (1, module - 2):
                    got = image.pixel(left + x * module + dx, top + y * module + dy)
                    assert got == colour, f"module {x},{y}: {got:08x}"
    return n * module / ratio


def holds(panel, secret):
    """Whether the panel or anything in it still has `secret` in an attribute, property or text."""
    for w in [panel, *panel.findChildren(QWidget)]:
        texts = [w.accessibleName(), w.accessibleDescription(), w.toolTip(), w.objectName()]
        texts += [str(v) for v in getattr(w, "__dict__", {}).values()]
        names = [bytes(p.data()).decode() for p in w.dynamicPropertyNames()]
        texts += [str(w.property(n)) for n in names if not n.startswith("_")]
        if isinstance(w, (QLabel, QPushButton)):
            texts.append(w.text())
        if any(secret in t for t in texts):
            return True
    return False


def shown(panel):
    return {b.text() for b in panel.findChildren(QPushButton) if b.isVisible()}


# -- the QR code

@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("size", [(420, 480), (460, 640), (900, 520), (1300, 800)])
@pytest.mark.parametrize("text", [TEXT, LONG_TEXT], ids=["short", "long"])
def test_the_code_is_the_text_black_on_white(make, mode, size, text):
    theme.restyle(mode, theme.DEFAULT_ACCENT)
    panel, _ = make(*size)
    panel.show_qr(text, "Pixel 8")
    assert check_code(panel, text) >= 385
    assert panel.scroll.verticalScrollBar().maximum() == 0
    assert panel.scroll.horizontalScrollBar().maximum() == 0
    assert "On the phone, tap Pair a PC and scan this code." in panel.text_label.text()
    assert {"Cancel", "Can't scan? Compare numbers"} <= shown(panel)


@pytest.mark.parametrize("size", [(420, 380), (340, 480), (700, 320), (320, 180), (300, 260)])
def test_a_small_panel_never_cuts_the_code(make, size):
    panel, _ = make(*size)
    panel.show_qr(TEXT, "Pixel 8")
    check_code(panel, TEXT)
    assert panel.scroll.horizontalScrollBar().maximum() == 0
    for button in (panel.cancel_button, panel.compare_button):  # the rest can be scrolled to
        panel.scroll.ensureWidgetVisible(button)
        at = button.mapTo(panel, button.rect().center())
        assert panel.rect().contains(at)


def test_the_code_comes_back_to_full_size_with_the_panel(make):
    panel, _ = make(420, 300)
    panel.show_qr(TEXT, "Pixel 8")
    assert check_code(panel, TEXT) < 385
    panel.resize(420, 480)
    QApplication.processEvents()
    panel.parentWidget().resize(420, 480)
    assert check_code(panel, TEXT) >= 385


def test_level_m_exactly(make, monkeypatch):
    made = []
    real = segno.make
    monkeypatch.setattr(pair_panel.segno, "make", lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    panel, _ = make()
    panel.show_qr("pixe11:1:0", "x")  # short enough for segno to raise the level by itself
    assert [q.error for q in made] == ["M"] and not made[0].is_micro


SCALED = """
import sys
sys.path.insert(0, "tests")
from PySide6.QtWidgets import QApplication
app = QApplication([])
from phonecam import theme
theme.apply(app)
from phonecam.pair_panel import PairPanel
from test_pair_panel import TEXT, LONG_TEXT, check_code
for text in (TEXT, LONG_TEXT):
    for size in ((420, 480), (460, 641), (901, 520), (333, 300)):
        panel = PairPanel()
        panel.resize(*size)
        panel.show_qr(text, "Pixel 8")
        app.processEvents()
        assert panel.devicePixelRatioF() == float(sys.argv[1])
        print(size[0], len(text), check_code(panel, text))
        panel.hide()
"""


@pytest.mark.parametrize("scale", ["1.25", "1.5", "2"])
def test_whole_pixels_and_the_same_size_on_scaled_displays(make, scale):
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": scale, "PIXE11_NORMAL_EXIT": "1"}
    run = subprocess.run([sys.executable, "-c", SCALED, scale], env=env, capture_output=True, text=True,
                         timeout=120, cwd=Path(__file__).resolve().parents[1])
    assert run.returncode == 0, run.stderr
    rows = [line.split() for line in run.stdout.splitlines()]
    assert len(rows) == 8
    for width, length, side in rows:
        if width == "333":
            continue
        text = TEXT if int(length) == len(TEXT) else LONG_TEXT
        panel, _ = make()
        panel.show_qr(text, "Pixel 8")
        full = check_code(panel, text)
        assert float(side) >= 385
        assert abs(float(side) - full) <= len(matrix_of(text)) / float(scale)  # a device pixel per module


# -- its 2 minutes

def test_two_minutes(make):
    panel, _ = make(900, 520)
    assert PairPanel.LIFE_S == 120
    panel.show_qr(TEXT, "Pixel 8")
    assert panel.time_label.isVisible() and panel.time_label.text().endswith("2:00")
    assert 0.98 < panel.countdown.fraction <= 1


def test_the_code_expires_once_and_can_be_renewed_in_the_handler(make, monkeypatch):
    monkeypatch.setattr(PairPanel, "LIFE_S", 0.3)
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    QTest.qWait(700)
    assert seen == ["expired"]
    assert not panel.code.has_code() and not holds(panel, TEXT)
    blank = panel.grab().toImage()
    c = panel.code.mapTo(panel, panel.code.rect().center())
    assert blank.pixelColor(c) not in (QColor("black"), QColor("white"))

    monkeypatch.setattr(PairPanel, "LIFE_S", 60)
    panel.expired.connect(lambda: panel.show_qr(LONG_TEXT, "Pixel 8"))
    panel._expire()
    assert seen == ["expired", "expired"]
    check_code(panel, LONG_TEXT)


def test_no_expiry_after_a_change(make, monkeypatch):
    monkeypatch.setattr(PairPanel, "LIFE_S", 0.2)
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    panel.show_digits("123456", "Pixel 8")
    QTest.qWait(500)
    assert seen == []


# -- the text is forgotten

@pytest.mark.parametrize("change", [
    lambda p: p.hide(),
    lambda p: p.cancel_button.click(),
    lambda p: p.compare_button.click(),
    lambda p: p.show_digits("123456", "x"),
    lambda p: p.show_waiting("x"),
    lambda p: p.show_problem("x"),
    lambda p: p.show_changed_phone("x"),
    lambda p: p.parentWidget().hide(),
], ids=["hide", "cancel", "compare", "digits", "waiting", "problem", "changed", "window hidden"])
def test_the_text_is_forgotten(make, change):
    panel, _ = make()
    panel.show_qr(TEXT, "Pixel 8")
    assert panel.code.has_code()
    assert not holds(panel, TEXT[9:41])  # not even while shown: only its modules are kept
    change(panel)
    assert not panel.code.has_code()
    assert panel.code._image is None and panel.code._rows is None
    assert not panel._timer.isActive()


def test_the_window_comes_back_from_the_tray(make):
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    panel.parentWidget().hide()
    assert seen == []
    panel.parentWidget().show()
    QTest.qWait(50)
    assert seen == ["expired"]  # asks for a new code instead of an empty square


def test_a_code_given_as_the_window_returns_stays(make):
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    panel.parentWidget().hide()
    panel.parentWidget().show()
    panel.show_qr(LONG_TEXT, "Pixel 8")
    QTest.qWait(50)
    assert seen == []
    check_code(panel, LONG_TEXT)


def test_a_minimised_window_keeps_the_code(make):
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    panel._hidden(spontaneous=True)
    assert panel.code.has_code() and seen == []


def test_digits_are_forgotten_too(make):
    panel, _ = make()
    panel.show_digits("123456", "Pixel 8")
    panel.cancel_button.click()
    assert panel.digits_label.text() == ""
    panel.show_digits("123456", "Pixel 8")
    panel.show_waiting("Wait")
    assert panel.digits_label.text() == "" and panel.digits_label.accessibleName() == ""


# -- digits

def test_digits(make):
    panel, seen = make()
    panel.show_digits("012345", "Pixel 8")
    assert panel.digits_label.isVisible() and panel.digits_label.text() == "012 345"
    assert panel.digits_label.fontInfo().family() == theme.MONO
    assert panel.digits_label.fontInfo().pixelSize() >= 40
    assert panel.name_label.text() == "Pixel 8"
    assert panel.text_label.text() == "Is this the same number on the phone?"
    assert {"They match", "Cancel"} <= shown(panel)
    assert not panel.code.isVisible()

    panel.match_button.click()
    assert seen == ["confirmed"]
    assert not panel.match_button.isEnabled() and "phone too" in panel.text_label.text()
    assert panel.digits_label.text() == "012 345"  # still there to compare on the phone
    panel.match_button.click()
    assert seen == ["confirmed"]

    panel.show_digits("999999", "Pixel 8")  # a new attempt starts fresh
    assert panel.match_button.isEnabled()


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_never_confirms(make, key):
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    panel.show_digits("123456", "Pixel 8")
    assert panel.window().focusWidget() is panel.cancel_button
    for target in (panel, panel.window().focusWidget(), panel.match_button):
        target.setFocus()
        QTest.keyClick(target, key)
    assert seen == [] and panel.isVisible()
    assert not any(b.isDefault() or b.autoDefault() for b in panel.findChildren(QPushButton))
    QTest.keyClick(panel.match_button, Qt.Key.Key_Space)
    assert seen == ["confirmed"]


# -- the other states and signals

def test_changed_phone(make):
    panel, seen = make()
    panel.show_changed_phone("Pixel 8")
    assert panel.text_label.text() == ("This is not the phone you paired. "
                                       "Pair again only if you reinstalled Pixe11 on it.")
    assert shown(panel) == {"Pair again", "Cancel"}
    assert panel.window().focusWidget() is panel.cancel_button
    assert panel.again_button.property("role") != "primary"
    QTest.keyClick(panel.again_button, Qt.Key.Key_Return)
    assert seen == []
    panel.again_button.click()
    assert seen == ["pair_again"]


def test_every_other_signal(make):
    panel, seen = make()
    panel.show_qr(TEXT, "Pixel 8")
    panel.compare_button.click()
    assert seen == ["digits_wanted"]
    panel.show_digits("123456", "Pixel 8")
    panel.scan_button.click()
    assert seen == ["digits_wanted", "qr_wanted"]
    panel.show_problem("The phone closed the pairing.")
    assert shown(panel) == {"Close"} and panel.text_label.text() == "The phone closed the pairing."
    panel.cancel_button.click()
    assert seen[2:] == ["cancelled"] and not panel.isVisible()
    panel.show_problem("Too late.", again=True)
    assert shown(panel) == {"Pair again", "Close"}
    panel.again_button.click()
    assert seen[3:] == ["pair_again"]
    panel.show_waiting("Waiting for the phone")
    assert shown(panel) == {"Cancel"}


@pytest.mark.parametrize("state", [
    lambda p: p.show_qr(TEXT, "x"), lambda p: p.show_digits("123456", "x"), lambda p: p.show_waiting("x"),
    lambda p: p.show_problem("x"), lambda p: p.show_changed_phone("x")])
def test_escape_cancels(make, state):
    panel, seen = make()
    state(panel)
    QTest.keyClick(panel.window().focusWidget(), Qt.Key.Key_Escape)
    assert seen == ["cancelled"] and not panel.isVisible()


def test_tab_order(make):
    panel, _ = make()
    panel.show_digits("123456", "x")
    order = []
    for _ in range(3):
        order.append(panel.window().focusWidget().text())
        QTest.keyClick(panel.window().focusWidget(), Qt.Key.Key_Tab)
    assert order == ["Cancel", "Scan the code", "They match"]


def test_a_new_state_does_not_take_the_focus_from_the_window(make):
    panel, _ = make()
    other = QPushButton("other", panel.parentWidget())
    other.show()
    panel.show_qr(TEXT, "x")
    other.setFocus()
    panel.show_qr(LONG_TEXT, "x")  # a renewed code
    assert panel.window().focusWidget() is other


def test_accessible_names(make):
    panel, _ = make()
    panel.show_qr(TEXT, "Pixel 8")
    assert panel.code.accessibleName() == "QR code to pair the phone"
    panel.show_digits("123456", "Pixel 8")
    assert panel.digits_label.accessibleName() == "1 2 3 4 5 6"  # read digit by digit
    for b in panel.findChildren(QPushButton):
        assert b.accessibleName() or b.text()


def test_clicks_stay_in_the_panel(qapp):
    class Under(QWidget):
        presses = 0

        def mousePressEvent(self, _e):
            self.presses += 1

    under = Under()
    under.setCursor(Qt.CursorShape.CrossCursor)
    under.resize(420, 480)
    panel = PairPanel(under)
    panel.resize(420, 480)
    under.show()
    panel.show_qr(TEXT, "Pixel 8")
    QTest.mouseClick(panel.code, Qt.MouseButton.LeftButton)
    QTest.mouseClick(panel, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
    assert under.presses == 0
    assert panel.cursor().shape() == Qt.CursorShape.ArrowCursor
    under.hide()


# -- names from other devices

def test_names_are_plain_text(make):
    panel, _ = make(900, 520)
    evil = "<b>Bob</b>\n<img src=x>\u202e"
    for show in (lambda: panel.show_qr(TEXT, evil), lambda: panel.show_digits("123456", evil),
                 lambda: panel.show_changed_phone(evil)):
        show()
        assert panel.name_label.isVisible()
        assert panel.name_label.text() == "<b>Bob</b> <img src=x>"
        assert not GuiQt.mightBeRichText(panel.name_label.toolTip())
    panel.show_problem("<b>no</b>")
    assert panel.text_label.text() == "<b>no</b>"
    assert all(w.textFormat() == Qt.TextFormat.PlainText for w in panel.findChildren(QLabel))


@pytest.mark.parametrize("size", [(420, 480), (900, 520)])
def test_long_names_are_elided(make, size):
    panel, _ = make(*size)
    for show in (lambda: panel.show_digits("123456", "W" * 300), lambda: panel.show_qr(TEXT, "W" * 300)):
        show()
        QApplication.processEvents()
        assert panel.scroll.horizontalScrollBar().maximum() == 0
        if panel.name_label.isVisible():
            text = panel.name_label.text()
            assert text.endswith("…") and len(text) > 5
            assert panel.name_label.fontMetrics().horizontalAdvance(text) <= panel.name_label.width()


def test_the_tooltip_of_a_long_name_shows_it_literally(make):
    panel, _ = make()
    name = "Tom & Jerry's <b>phone</b> " + "W" * 60
    for name in (name, name.replace("<b>", "").replace("</b>", "")):
        panel.show_digits("123456", name)
        QApplication.processEvents()
        tip = panel.name_label.toolTip()
        assert GuiQt.mightBeRichText(tip)  # else Qt would show the escapes
        shown_tip = QTextDocument()
        shown_tip.setHtml(tip)
        assert shown_tip.toPlainText() == name


def test_a_missing_name(make):
    panel, _ = make()
    panel.show_digits("123456", " \n ")
    assert panel.name_label.text() == "Your phone"


@pytest.mark.parametrize("size", [(420, 480), (800, 520), (1300, 800)])
def test_nothing_is_cut(make, size):
    panel, _ = make(*size)
    text = "The phone closed the pairing. Open Pair a PC on it and try again."
    for show in (lambda: panel.show_qr(TEXT, "x"), panel._expire, lambda: panel.show_digits("123456", "x"),
                 panel.match_button.click, lambda: panel.show_waiting(text),
                 lambda: panel.show_problem(text, again=True), lambda: panel.show_changed_phone("x")):
        show()
        QApplication.processEvents()
        assert panel.scroll.verticalScrollBar().maximum() == 0
        for w in [*panel.findChildren(QPushButton), panel.text_label, panel.digits_label]:
            if w.isVisible():
                need = w.heightForWidth(w.width()) if w is panel.text_label else w.sizeHint().height()
                assert w.height() >= need and w.width() >= w.minimumSizeHint().width(), w.text()
                assert w.parentWidget().rect().contains(w.geometry()), w.text()


# -- the theme

def test_a_theme_change_while_shown(make):
    panel, _ = make(900, 520)
    panel.show_qr(TEXT, "Pixel 8")
    QApplication.processEvents()

    def seen():
        image = panel.grab().toImage()
        bar = panel.countdown.mapTo(panel, QPoint(1, panel.countdown.height() // 2))
        return image.pixelColor(QPoint(panel.width() // 2, 4)).name(), image.pixelColor(bar).name()

    assert seen() == (theme.PALETTES["dark"]["surface"], theme.DEFAULT_ACCENT)
    theme.restyle("light", "#ff7a1a")
    QApplication.processEvents()
    assert seen() == (theme.PALETTES["light"]["surface"], "#ff7a1a")
    check_code(panel, TEXT)


def test_starts_hidden(qapp):
    host = QWidget()
    lay = QVBoxLayout(host)
    panel = PairPanel()
    lay.addWidget(panel)
    host.show()
    assert not panel.isVisible()
    host.hide()
