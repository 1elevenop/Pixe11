import json
import pytest

from phonecam import overlay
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
    assert len(BUILTINS) == 14
    assert all(p.builtin for p in BUILTINS)
    assert [p.name for p in BUILTINS[11:]] == ["Matrix", "Typewriter", "Colour ASCII"]  # the ASCII styles
    assert [p.name for p in BUILTINS[:11]] == [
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
    assert json.loads(to_json(p))["pixe11_preset"] == 1
    assert from_json(json.dumps({"eyex1_preset": 1, "name": "Old", "values": {}})).name == "Old"  # saved before the rename

    raw = json.dumps({
        "pixe11_preset": 1,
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
    '{"pixe11_preset": 2, "name": "x", "values": {}}',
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


def test_ascii_styles_are_builtins_that_switch_ascii_on():
    from phonecam import ascii_fx

    by_name = {p.name: p for p in BUILTINS}
    for name in ("Matrix", "Typewriter", "Colour ASCII"):
        adj = apply(by_name[name], Adjustments(contrast=40, fx_zoom=30))
        assert adj.ascii == 1 and adj.contrast == 0 and adj.fx_zoom == 30, name  # a whole recipe; frame kept
    matrix = ascii_fx.params(apply(by_name["Matrix"], Adjustments()))
    assert matrix.colour == ascii_fx.GREEN and matrix.cell == 6 and matrix.background == ascii_fx.BLACK
    paper = ascii_fx.params(apply(by_name["Typewriter"], Adjustments()))
    assert (paper.fg, paper.bg, paper.background, paper.invert) == (0x1A1A1A, 0xF4F1E8, ascii_fx.CUSTOM_BG, True)
    colour = ascii_fx.params(apply(by_name["Colour ASCII"], Adjustments()))
    assert colour.colour == ascii_fx.ORIGINAL and colour.background == ascii_fx.BLACK
    assert apply(by_name["Kodak Gold 200"], Adjustments(ascii=1)).ascii == 0  # a film recipe turns it off


def test_ascii_settings_and_custom_characters_round_trip(tmp_path):
    adj = Adjustments(exposure=0.3, ascii=1, ascii_chars=3, ascii_colour=1, ascii_fg=float(0xFFFFFF - 0x123456),
                      ascii_background=2, ascii_bg=float(0xABCDEF), ascii_invert=1, ascii_size=6, ascii_contrast=45)
    p = from_adjustments("Mine", adj, " .oO@")
    back = from_json(to_json(p))
    assert back.text == " .oO@" and apply(back, Adjustments()) == adj
    store = PresetStore(tmp_path)
    store.save(p)
    store.rename("Mine", "Mine 2")
    assert store.get("Mine 2").text == " .oO@" and apply(store.get("Mine 2"), Adjustments()) == adj
    out = tmp_path / "out" / "x.json"
    store.export_file("Mine 2", out)
    assert store.import_file(out).text == " .oO@"


def test_old_preset_files_without_ascii_still_load():
    old = json.dumps({"eyex1_preset": 1, "name": "Old", "values": {"exposure": 0.5}})
    p = from_json(old)
    assert p.text == "" and apply(p, Adjustments(ascii=1)).ascii == 0
    assert "ascii_text" not in to_json(p)  # nothing new written when there are no custom characters
    assert from_json(json.dumps({"pixe11_preset": 1, "name": "Bad", "values": {}, "ascii_text": 5})).text == ""


def test_overlays_round_trip():
    layers = (overlay.Layer("C:/x/logo.png"), overlay.Layer("C:/x/clip.mp4", anchor=0, size=40))
    p = Preset("With Overlays", {"contrast": 10.0}, overlays=layers)
    back = from_json(to_json(p))
    assert back == p
    assert back.overlays == layers


def test_preset_without_overlays_omits_key():
    p = Preset("Plain", {"contrast": 5.0})
    assert "overlays" not in json.loads(to_json(p))
    assert from_json(to_json(p)).overlays == ()


def test_from_json_drops_bad_overlays():
    bad_type = json.dumps({"pixe11_preset": 1, "name": "Bad", "values": {}, "overlays": "nonsense"})
    assert from_json(bad_type).overlays == ()

    mixed = json.dumps({
        "pixe11_preset": 1,
        "name": "Mixed",
        "values": {},
        "overlays": [{"path": ""}, {"path": "C:/x/logo.png", "anchor": 2}],
    })
    assert from_json(mixed).overlays == (overlay.Layer("C:/x/logo.png", anchor=2),)


def test_from_adjustments_passes_overlays_through():
    layers = [overlay.Layer("C:/x/logo.png")]
    p = from_adjustments("Custom", Adjustments(contrast=15), overlays=layers)
    assert p.overlays == tuple(layers)


def _preset_file(folder, *paths):
    f = folder / "shared.json"
    f.write_text(to_json(Preset("Shared", {"contrast": 10.0},
                                overlays=tuple(overlay.Layer(p) for p in paths))), encoding="utf-8")
    return f


def test_import_drops_overlays_that_are_not_local(tmp_path):
    store = PresetStore(tmp_path / "store")
    local = overlay.Layer(r"C:\Logos\a.png")
    asked = []

    def keep(layers):
        asked.append(layers)
        return True

    imported = store.import_file(_preset_file(tmp_path, "http://host/a.png", local.path), keep)
    assert asked == [(local,)]
    assert imported.overlays == (local,)
    assert PresetStore(tmp_path / "store").get(imported.name).overlays == (local,)

    asked.clear()
    imported = store.import_file(_preset_file(tmp_path, "http://host/a.png"), keep)
    assert asked == [] and imported.overlays == ()
    assert PresetStore(tmp_path / "store").get(imported.name).overlays == ()


@pytest.mark.parametrize("answer", [(), (lambda layers: False,)], ids=["not asked", "no"])
def test_import_without_consent_keeps_colours_only(tmp_path, answer):
    store = PresetStore(tmp_path / "store")
    imported = store.import_file(_preset_file(tmp_path, r"C:\Logos\a.png"), *answer)
    stored = PresetStore(tmp_path / "store").get(imported.name)
    assert stored.values == {"contrast": 10.0}
    assert stored.overlays == () and imported.overlays == ()


def test_import_keeps_only_picture_gif_and_video_overlays(tmp_path):
    store = PresetStore(tmp_path / "store")
    good = [rf"C:\Logos\a{ext}" for ext in (".PNG", ".jpg", ".jpeg", ".webp", ".gif", ".Mp4", ".webm", ".mov", ".mkv")]
    bad = [r"C:\Logos\list.m3u8", r"C:\Logos\list.txt", r"C:\Logos\png", r"C:\Logos\a.png.m3u8"]
    imported = store.import_file(_preset_file(tmp_path, *bad, *good), lambda layers: True)
    assert [layer.path for layer in imported.overlays] == good

