import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase, QImage
from PySide6.QtWidgets import QApplication, QPushButton

from phonecam import theme
from phonecam.widgets import Segmented


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_fonts_load_and_stylesheet_uses_tokens(qapp):
    assert theme.load_fonts()
    families = set(QFontDatabase.families())
    assert theme.SANS in families and theme.MONO in families
    qss = theme.stylesheet()
    assert theme.COLORS["accent"] in qss and theme.COLORS["surface"] in qss
    assert "{" in qss and "{{" not in qss  # format braces resolved


def test_segmented_behaves_like_the_combo_api(qapp):
    seg = Segmented()
    seen = []
    seg.currentIndexChanged.connect(seen.append)
    assert seg.currentIndex() == -1 and seg.currentData() is None
    seg.addItem("720p", (1280, 720))
    seg.addItem("1080p", (1920, 1080))
    seg.addItem("2160p", (3840, 2160))
    assert seg.count() == 3 and seg.currentIndex() == 0 and seen == [0]
    assert seg.findData((1920, 1080)) == 1 and seg.findData("x") == -1
    assert seg.findText("2160", Qt.MatchFlag.MatchStartsWith) == 2 and seg.findText("2160") == -1
    seg.setCurrentIndex(2)
    assert seg.currentData() == (3840, 2160) and seg.currentText() == "2160p" and seen == [0, 2]
    seg.setCurrentIndex(2)
    assert seen == [0, 2]  # no signal without a change
    seg.blockSignals(True)
    seg.setCurrentIndex(1)
    seg.blockSignals(False)
    assert seen == [0, 2] and seg.currentIndex() == 1

    # per-item enabled is its own flag, not affected by disabling the whole control
    seg.model().item(2).setEnabled(False)
    seg.setEnabled(False)
    assert seg.model().item(1).isEnabled() and not seg.model().item(2).isEnabled()
    seg.setEnabled(True)

    seg._group.button(0).click()  # a user click selects and emits
    assert seg.currentIndex() == 0 and seen[-1] == 0


def test_card_tab_shows_name_and_toggles_collapse(qapp):
    from phonecam.widgets import Card

    card = Card(3, "Virtual camera")
    assert card.key == "virtual_camera" and card.is_expanded()
    assert card.tab.text().startswith("03  Virtual camera")
    seen = []
    card.toggled.connect(seen.append)
    card.tab.click()  # hidden widget: no animation, settles at once
    assert not card.is_expanded() and card.frame.isHidden() and seen == [False]
    assert card.tab.property("expanded") is False and card.tab.text().endswith("+")
    card.set_expanded(False)
    assert seen == [False]  # no signal without a change
    card.tab.click()
    assert card.is_expanded() and not card.frame.isHidden() and seen == [False, True]


def test_card_animates_height_when_shown(qapp):
    from PySide6.QtTest import QTest

    from phonecam.widgets import QWIDGETSIZE_MAX, Card

    card = Card(1, "Source")
    for _ in range(5):
        card.body.addWidget(QPushButton("x"))
    card.show()
    qapp.processEvents()
    card.set_expanded(False)
    assert card.frame.isVisible() and card._anim.state() == card._anim.State.Running
    QTest.qWait(theme.MOTION["enter"] + 150)
    assert card.frame.isHidden() and card.frame.maximumHeight() == QWIDGETSIZE_MAX
    card.set_expanded(True)
    QTest.qWait(theme.MOTION["enter"] + 150)
    assert card.frame.isVisible() and card.frame.maximumHeight() == QWIDGETSIZE_MAX
    card.close()


def test_on_colour_picks_readable_text():
    assert theme.on_colour("#ffffff") == "#000000" and theme.on_colour("#000000") == "#ffffff"
    assert theme.on_colour(theme.DEFAULT_ACCENT) == "#000000"  # as the original token
    assert theme.on_colour("#3d7bff") == "#000000" and theme.on_colour("#1a237e") == "#ffffff"


def test_set_theme_light_and_custom_accent(qapp):
    theme.set_theme("light", "#1A237E")
    c = theme.COLORS
    assert theme.current_mode() == "light" and c["accent"] == "#1a237e" and c["on_accent"] == "#ffffff"
    assert c["bg"] == theme.PALETTES["light"]["bg"] and c["danger"] != c["accent"]
    qss = theme.stylesheet()
    assert "#1a237e" in qss and theme.PALETTES["light"]["on_tab"] in qss and "{{" not in qss
    theme.set_theme("purple", "not a colour")  # unknown values fall back
    assert theme.current_mode() == "dark" and c["accent"] == theme.DEFAULT_ACCENT
    # every token the stylesheet uses exists in both palettes
    assert set(theme.PALETTES["dark"]) == set(theme.PALETTES["light"])


def test_accent_art_follows_the_accent(qapp, tmp_path):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QLabel

    theme.set_theme("dark", "#3d7bff")
    for name in ("source", "vcam", "stream", "output", "looks", "effects", "timer"):
        pix = theme.tinted_icon(name, size=16)
        assert not pix.isNull() and pix.width() == 32  # drawn at 2x
        img = pix.toImage().convertToFormat(pix.toImage().Format.Format_ARGB32)  # not premultiplied
        solid = [img.pixelColor(x, y) for x in range(32) for y in range(32) if img.pixelColor(x, y).alpha() >= 250]
        assert solid and all(abs(c.red() - 61) + abs(c.green() - 123) + abs(c.blue() - 255) < 12 for c in solid), name
    # the bunny logo is black and white: the accent recolour leaves it as it is
    path = theme.ASSETS_DIR / "eyex1-icon.png"
    assert theme.accent_logo(path) == QImage(str(path)).convertToFormat(QImage.Format.Format_RGBA8888)
    # red art (as in the old X1X logo) still follows the accent; white stays white
    red_art = QImage(4, 1, QImage.Format.Format_RGBA8888)
    for x, col in enumerate(("#f7040d", "#f7040d", "#ffffff", "#000000")):
        red_art.setPixelColor(x, 0, QColor(col))
    red_png = tmp_path / "red.png"
    red_art.save(str(red_png))
    out = theme.accent_logo(red_png)
    assert out.pixelColor(0, 0).blue() > 200 and out.pixelColor(0, 0).red() < 90
    assert out.pixelColor(2, 0).name() == "#ffffff" and out.pixelColor(3, 0).name() == "#000000"
    label = theme.glow(QLabel("x"))
    assert label.graphicsEffect().color().name() == "#3d7bff"
    theme.restyle("light", "#ec4899")
    assert label.graphicsEffect().color().name() == "#ec4899"  # glows follow the accent
