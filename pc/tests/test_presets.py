import json
import pytest

from phonecam.effects import Adjustments
from phonecam.presets import (
    BUILTINS,
    FRAME_KEYS,
    Preset,
    PresetError,
    PresetStore,
    apply,
    check_name,
    from_adjustments,
    from_json,
    to_json,
)


def test_builtins_match_the_recipe_table():
    assert len(BUILTINS) == 11
    assert all(p.builtin for p in BUILTINS)
    assert [p.name for p in BUILTINS] == [
        "Kodak Gold 200",
        "Kodak Portra 400",
        "Fuji Superia 400",
        "Polaroid Vintage",
        "90s Disposable",
        "Y2K Digicam",
        "CineStill 800T",
        "Black & White",
        "Instax Pastel",
        "Faded 90s Film",
        "Dreamy Soft Focus",
    ]

    by_name = {p.name: p for p in BUILTINS}
    gold = by_name["Kodak Gold 200"].values
    assert gold["exposure"] == pytest.approx(0.20)
    assert gold["contrast"] == 10
    assert gold["highlights"] == -30
    assert gold["shadows"] == 20
    assert gold["whites"] == 10
    assert gold["blacks"] == -12
    assert gold["temperature"] == 18
    assert gold["tint"] == 5
    assert gold["vibrance"] == 15
    assert gold["saturation"] == 5
    assert gold["fx_clarity"] == -5
    assert gold["fx_grain"] == 35
    assert gold["fx_grain_size"] == 25
    assert gold["fx_vignette"] == -12

    bw = by_name["Black & White"].values
    assert bw["saturation"] == -100
    assert bw["temperature"] == 0

    for p in BUILTINS:
        assert not (set(p.values) & FRAME_KEYS)


def test_apply_replaces_and_keeps_frame():
    by_name = {p.name: p for p in BUILTINS}
    current = Adjustments(contrast=50, fx_glow=20, fx_zoom=40, fx_pan_x=-15, fx_pan_y=25)

    applied = apply(by_name["Kodak Gold 200"], current)
    assert applied.contrast == 10
    assert applied.fx_glow == 0
    assert applied.fx_zoom == 40
    assert applied.fx_pan_x == -15
    assert applied.fx_pan_y == 25

    cleared = apply(None, current)
    assert cleared.contrast == 0
    assert cleared.fx_zoom == 40
    assert cleared.fx_pan_x == -15
    assert cleared.fx_pan_y == 25


def test_from_adjustments_keeps_zeros_and_omits_frame():
    adj = Adjustments(contrast=12, fx_zoom=35, fx_pan_x=10)
    p = from_adjustments("Custom", adj)
    assert p.name == "Custom"
    assert not p.builtin
    assert p.values["contrast"] == 12
    assert p.values["exposure"] == 0
    assert not (set(p.values) & FRAME_KEYS)


def test_json_round_trip_clamps_and_ignores():
    p = from_adjustments("My Preset", Adjustments(exposure=0.5, contrast=-20, fx_grain=25))
    assert from_json(to_json(p)) == p

    raw = json.dumps({
        "eyex1_preset": 1,
        "name": "Imported",
        "values": {"contrast": 500, "nope": 3, "fx_zoom": 50},
    })
    loaded = from_json(raw)
    assert loaded.name == "Imported"
    assert not loaded.builtin
    assert loaded.values["contrast"] == 100
    assert "nope" not in loaded.values
    assert "fx_zoom" not in loaded.values


@pytest.mark.parametrize("text", [
    "[]",
    "{}",
    '{"eyex1_preset": 2, "name": "x", "values": {}}',
    "not json",
])
def test_import_rejects_non_preset(text):
    with pytest.raises(PresetError):
        from_json(text)


def test_store_save_rename_delete(tmp_path):
    store = PresetStore(tmp_path)
    warm = Preset("Warm", {"temperature": 25.0, "contrast": 10.0})
    store.save(warm)

    store.rename("Warm", "Warmer")
    assert store.get("Warm") is None
    warmer = store.get("Warmer")
    assert warmer is not None
    assert warmer.values == warm.values

    store.delete("Warmer")
    assert store.user() == []
    assert list(tmp_path.glob("*.json")) == []


def test_store_skips_damaged_files(tmp_path):
    store = PresetStore(tmp_path)
    good = Preset("Good", {"contrast": 15.0})
    store.save(good)
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")

    assert store.user() == [good]


def test_unsafe_names_round_trip(tmp_path):
    store = PresetStore(tmp_path)
    p1 = Preset("Warm: v2?", {"temperature": 12.0})
    p2 = Preset("CON", {"contrast": 20.0})
    store.save(p1)
    store.save(p2)

    reloaded = PresetStore(tmp_path)
    assert reloaded.get("Warm: v2?") == p1
    assert reloaded.get("CON") == p2


def test_import_name_clash(tmp_path):
    store_dir = tmp_path / "store"
    export_dir = tmp_path / "export"
    store = PresetStore(store_dir)

    warm = Preset("Warm", {"temperature": 15.0})
    store.save(warm)
    exported_warm = export_dir / "warm.json"
    store.export_file("Warm", exported_warm)

    first = store.import_file(exported_warm)
    second = store.import_file(exported_warm)
    assert first.name == "Warm (2)"
    assert second.name == "Warm (3)"

    gold_file = export_dir / "gold.json"
    gold_file.write_text(to_json(Preset("Kodak Gold 200", {"contrast": 5.0})), encoding="utf-8")
    imported_gold = store.import_file(gold_file)
    assert imported_gold.name == "Kodak Gold 200 (2)"


def test_names_are_validated(tmp_path):
    store = PresetStore(tmp_path)
    assert check_name(store, "") is not None
    assert check_name(store, "   ") is not None
    assert check_name(store, "Kodak Gold 200") is not None
    assert check_name(store, "Warm") is None


def _hand_file(folder, filename, name, values=None, *, bom=False):
    folder.mkdir(parents=True, exist_ok=True)
    text = to_json(Preset(name, values or {"contrast": 7.0}))
    (folder / filename).write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


def test_hand_named_file_is_one_entry_save_and_delete(tmp_path):
    _hand_file(tmp_path, "my warm.json", "Warm")
    store = PresetStore(tmp_path)
    assert [p.name for p in store.user()] == ["Warm"]
    store.save(Preset("Warm", {"contrast": 9.0}))
    assert [p.name for p in store.user()] == ["Warm"]
    assert store.get("Warm").values["contrast"] == 9.0
    assert len(list(tmp_path.glob("*.json"))) == 1
    store.delete("Warm")
    assert store.user() == []
    assert PresetStore(tmp_path).user() == []


def test_two_files_same_name_are_one_entry_and_delete_removes_all(tmp_path):
    _hand_file(tmp_path, "a.json", "Warm")
    _hand_file(tmp_path, "b.json", "warm")
    store = PresetStore(tmp_path)
    assert len(store.user()) == 1
    store.delete("Warm")
    assert list(tmp_path.glob("*.json")) == []


def test_rename_hand_named_file(tmp_path):
    _hand_file(tmp_path, "x.json", "Warm")
    store = PresetStore(tmp_path)
    store.rename("Warm", "Cool")
    assert [p.name for p in PresetStore(tmp_path).user()] == ["Cool"]
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_hand_file_named_like_builtin_is_not_listed(tmp_path, caplog):
    _hand_file(tmp_path, "gold.json", "Kodak Gold 200", {"contrast": 99.0})
    store = PresetStore(tmp_path)
    assert store.user() == []
    assert store.get("Kodak Gold 200").builtin


def test_bom_file_imports_and_lists(tmp_path):
    _hand_file(tmp_path / "in", "bom.json", "Bomb", bom=True)
    store = PresetStore(tmp_path / "store")
    assert store.import_file(tmp_path / "in" / "bom.json").name == "Bomb"
    _hand_file(tmp_path / "store", "bom2.json", "Other", bom=True)
    store.refresh()
    assert {p.name for p in store.user()} == {"Bomb", "Other"}


def test_names_are_stripped(tmp_path):
    assert from_json(to_json(Preset(" Warm ", {}))).name == "Warm"
    _hand_file(tmp_path / "in", "g.json", "Kodak Gold 200 ")
    store = PresetStore(tmp_path / "store")
    assert store.import_file(tmp_path / "in" / "g.json").name == "Kodak Gold 200 (2)"
    store.save(Preset("Warm", {}))
    _hand_file(tmp_path / "store", "sp.json", " Warm")
    store.refresh()
    assert [p.name for p in store.user() if p.name.strip() == "Warm"] == ["Warm"]


def test_values_round_to_slider_step():
    p = from_json(to_json(Preset("R", {"contrast": 10.5, "exposure": 0.123})))
    assert p.values["contrast"] in (10.0, 11.0)
    assert p.values["exposure"] == 0.12


def test_store_listing_is_cached(tmp_path, caplog):
    store = PresetStore(tmp_path)
    store.save(Preset("Good", {}))
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    store.refresh()
    caplog.clear()
    for _ in range(5):
        store.get("Good")
        store.user()
    assert not caplog.records
    store.refresh()
    assert len(caplog.records) == 1
