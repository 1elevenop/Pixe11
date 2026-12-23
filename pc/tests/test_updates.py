"""Update check: version parsing, the GitHub release JSON, and the strip + settings in the window."""
import io
import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from phonecam import installer, updates  # noqa: E402
from phonecam.updates import Release  # noqa: E402
from phonecam.version import __version__  # noqa: E402
from test_ui import make_window, pump, qapp, settings  # noqa: E402,F401

API_JSON = {
    "tag_name": "v9.1.0", "draft": False, "prerelease": False, "body": "## New\n- faster",
    "html_url": "https://github.com/1elevenop/Pixe11/releases/tag/v9.1.0",
    "assets": [{"name": "Pixe11-android.apk", "browser_download_url": "https://x/apk"},
               {"name": "Pixe11-windows-x64.zip", "browser_download_url": "https://x/zip"}],
}
NEWER = Release("9.1.0", "notes", "https://x/page", "https://x/zip")


def test_version_matches_the_version_file():
    root = Path(__file__).resolve().parents[2]
    assert __version__ == (root / "VERSION").read_text().strip()
    assert updates.parse_version(__version__) is not None
    gradle = (root / "android/app/build.gradle.kts").read_text()
    assert "VERSION" in gradle  # the Android build reads the same file


@pytest.mark.parametrize("text, want", [
    ("v0.3.0", (0, 3, 0)), ("0.3", (0, 3, 0)), ("1", (1, 0, 0)), (" v10.2.3 ", (10, 2, 3)),
    ("nightly", None), ("v1.0-beta", None), ("", None),
])
def test_parse_version(text, want):
    assert updates.parse_version(text) == want


def test_is_newer_compares_numbers_not_text():
    assert updates.is_newer("0.10.0", "0.9.9")
    assert updates.is_newer("v1.0.0", "0.99.0")
    assert not updates.is_newer("0.2.0", "0.2.0")
    assert not updates.is_newer("0.1.9", "0.2.0")
    assert not updates.is_newer("garbage", "0.2.0")


def test_release_from_api_picks_the_windows_zip():
    r = updates.release_from_api(API_JSON)
    assert r == Release("9.1.0", "## New\n- faster", API_JSON["html_url"], "https://x/zip")


def test_the_windows_zip_name():
    assert updates.WINDOWS_ASSET == "Pixe11-windows-x64.zip"


def test_release_without_zip_links_the_page_and_drafts_are_ignored():
    r = updates.release_from_api({**API_JSON, "assets": []})
    assert r.download_url == API_JSON["html_url"]
    assert updates.release_from_api({**API_JSON, "draft": True}) is None
    assert updates.release_from_api({**API_JSON, "prerelease": True}) is None
    assert updates.release_from_api({**API_JSON, "tag_name": "latest"}) is None
    assert updates.release_from_api([]) is None


def test_fetch_latest_sends_headers_and_parses():
    seen = {}

    def opener(req, timeout):
        seen["url"], seen["ua"], seen["timeout"] = req.full_url, req.get_header("User-agent"), timeout
        return io.BytesIO(json.dumps(API_JSON).encode())

    assert updates.fetch_latest(opener=opener).version == "9.1.0"
    assert seen["url"] == updates.API_URL and seen["ua"].startswith("Pixe11/") and seen["timeout"] > 0


def test_fetch_latest_raises_when_offline():
    def opener(req, timeout):
        raise OSError("no network")

    with pytest.raises(OSError):
        updates.fetch_latest(opener=opener)


def test_json_round_trip():
    assert updates.from_json(updates.to_json(NEWER)) == NEWER
    assert updates.from_json("") is None and updates.from_json("{bad") is None and updates.from_json("{}") is None


@pytest.fixture
def checking(monkeypatch):
    """The check on, with a fake GitHub that returns `answer[0]` (a Release, None or an exception)."""
    answer = [NEWER]
    calls = []

    def fake_fetch():
        calls.append(1)
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]

    monkeypatch.setattr(updates, "ENABLED", True)
    monkeypatch.setattr(updates, "fetch_latest", fake_fetch)
    return answer, calls


def test_newer_release_shows_the_strip_and_skip_hides_it(qapp, settings, checking):
    win, _ = make_window(settings)
    win.show()
    win.check_updates()
    assert pump(qapp, lambda: win.update_bar.isVisible(), 5)
    assert "9.1.0" in win.update_bar.text.text() and __version__ in win.update_bar.text.text()
    win.update_bar.skip_button.click()
    assert not win.update_bar.isVisible()
    assert settings.value("updates/skipped") == "9.1.0"
    win.close()

    win2, _ = make_window(settings)  # the saved release, skipped: nothing at start
    win2.show()
    qapp.processEvents()
    assert not win2.update_bar.isVisible()
    win2.check_updates(manual=True)  # asking shows it anyway
    assert pump(qapp, lambda: win2.update_bar.isVisible(), 5)
    win2.close()


def test_saved_release_shows_at_start_without_asking(qapp, settings, checking):
    _, calls = checking
    settings.setValue("updates/latest", updates.to_json(NEWER))
    settings.setValue("updates/last_check", time.time())
    win, _ = make_window(settings)
    win.show()
    qapp.processEvents()
    assert win.update_bar.isVisible()
    win.check_updates()  # checked a moment ago: GitHub is not asked again
    qapp.processEvents()
    assert calls == []
    win.close()


def test_up_to_date_and_offline_are_quiet(qapp, settings, checking):
    answer, calls = checking
    answer[0] = Release(__version__, "", "https://x", "https://x")
    win, _ = make_window(settings)
    win.show()
    win.check_updates(manual=True)
    assert pump(qapp, lambda: win._update_status.startswith("Up to date"), 5)
    assert not win.update_bar.isVisible()
    answer[0] = OSError("offline")
    win.check_updates(manual=True)
    assert pump(qapp, lambda: "Couldn't reach" in win._update_status, 5)
    assert not win.update_bar.isVisible()
    win.close()


def test_auto_check_can_be_switched_off(qapp, settings, checking):
    _, calls = checking
    win, _ = make_window(settings)
    win.show()
    win.show_settings()
    win.settings_panel.auto_updates.setChecked(False)
    assert settings.value("updates/auto", type=bool) is False
    win.check_updates()
    qapp.processEvents()
    assert calls == []
    win.settings_panel.check_button.click()  # "Check now" still works
    assert pump(qapp, lambda: calls == [1] and win.update_bar.isVisible(), 5)
    win.settings_panel.hide()
    win.close()


@pytest.mark.parametrize("kept", ["", r"C:\Apps\Pixe11.old-0.5.1"])
def test_update_message_names_a_kept_old_folder(qapp, settings, kept):
    win, _ = make_window(settings)
    win._report_last_update(installer.Result(True, "9.1.0", False, "", kept=kept))
    status = win._update_status
    assert status.startswith("Updated to Pixe11 9.1.0.")
    if kept:
        assert status.endswith(f" The old copy is still in {kept}: it may have files that are not Pixe11's own. "
                               "Check it, then delete it.")
    else:
        assert "old copy" not in status
    win.close()


@pytest.mark.parametrize("kept", ["", r"C:\Apps\Pixe11.old-0.5.1"])
def test_message_after_an_update_that_did_not_finish(qapp, settings, kept):
    win, _ = make_window(settings)
    win.update_bar.set_one_click(True)
    win._report_last_update(installer.Result(False, "9.1.0", False, "failed: a file is in use", kept=kept))
    assert win.update_bar.download_button.text() == "Download"  # the message sends the user to it
    status = win._update_status
    assert status.startswith("The update to 9.1.0 did not finish (failed: a file is in use).")
    if kept:  # the app folder may have parts of both versions
        assert f"The old files are in {kept}." in status
        assert "Download Pixe11 again" in status and "unzip it over your Pixe11 folder" in status
        assert "still the old version" not in status
    else:
        assert "Pixe11 is still the old version" in status
    win.close()


@pytest.mark.parametrize("error, button", [("wrong checksum", "Download"), ("cancelled", "Update now")])
def test_download_button_after_a_failed_download(qapp, settings, error, button):
    win, _ = make_window(settings)
    win.update_bar.show_release(NEWER)
    win.update_bar.set_one_click(True)
    win.update_bar.set_busy("Downloading…")
    win._on_update_staged(None, error)
    assert win.update_bar.download_button.text() == button
    win.close()


@pytest.fixture
def after_an_update(monkeypatch, tmp_path):
    """The packaged app's first start after an update that kept the old folder; returns that folder."""
    kept = r"C:\Apps\Pixe11's [1] आ.old-0.5.1"
    result = installer.Result(False, "9.1.0", False, "failed: a file is in use", kept=kept)
    monkeypatch.setattr(installer, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(installer, "take_result", lambda: result)
    return kept


def test_update_notice_stays_until_it_is_closed(qapp, settings, checking, after_an_update):
    settings.setValue("updates/latest", updates.to_json(NEWER))
    win, _ = make_window(settings)
    win.show()
    qapp.processEvents()
    assert win.update_notice.isVisible() and after_an_update in win.update_notice_label.text()
    assert after_an_update in win._update_status  # in Settings too
    assert win.update_bar.isVisible()  # Download stays next to it
    win.check_updates()  # the automatic check, a moment after the start
    assert pump(qapp, lambda: "available" in win._update_status, 5)
    win._on_message("something else")
    win.source_seg.setCurrentIndex(win.source_seg.findData("image"))  # clears the message under Connect
    assert win.update_notice.isVisible() and after_an_update in win.update_notice_label.text()
    win.update_notice_close.click()
    assert not win.update_notice.isVisible() and win.update_bar.isVisible()
    win.close()


def test_update_notice_closes_when_the_user_checks_for_updates(qapp, settings, checking, after_an_update):
    win, _ = make_window(settings)
    win.show()
    qapp.processEvents()
    assert win.update_notice.isVisible()
    win.check_updates(manual=True)
    assert not win.update_notice.isVisible()
    assert pump(qapp, lambda: "available" in win._update_status, 5)
    win.close()


def test_no_update_notice_without_an_update(qapp, settings):
    win, _ = make_window(settings)
    win.show()
    qapp.processEvents()
    assert not win.update_notice.isVisible()
    win.close()
