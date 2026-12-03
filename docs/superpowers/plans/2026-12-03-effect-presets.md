# Effect Presets Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Named presets of the Effects card's sliders: 11 built-in recipes plus the user's own, which can be saved, renamed, deleted, exported and imported.

**Architecture:** A new `pc/phonecam/presets.py` holds the preset data, the built-in recipes and the JSON files (no Qt). `controls.py` adds a preset row to card 08 and emits signals for each action. `ui.py` owns the store, the dialogs and the remembered preset name.

**Tech Stack:** Python 3.14, PySide6, pytest (UI tests on Qt's `offscreen` platform).

**Spec:** `docs/superpowers/specs/2026-12-03-effect-presets-design.md`

## Global Constraints

- A preset holds every Effects slider except Frame: `fx_zoom`, `fx_pan_x`, `fx_pan_y`. Applying one replaces all non-Frame sliders (missing keys = 0) and leaves Frame as it was.
- File format: `{"eyex1_preset": 1, "name": "...", "values": {"<slider key>": number}}`. Unknown keys and Frame keys are ignored, values are clamped (`Adjustments.with_value`).
- User presets: one file each in `%LOCALAPPDATA%\EyeX1\presets` (`Path.home()` if LOCALAPPDATA is unset, as `__main__._default_log` does).
- The last applied preset name goes in QSettings key `effects/preset` ("" = None).
- Colours, spacing and sizes come from `theme.py` tokens only.
- User-facing name is EyeX1; code keeps the `phonecam` names.

## Review Focus

- A damaged or non-preset `.json` in the presets folder (or picked for Import): it is skipped with a log line (Import shows a message), and the app still starts. Tests: `test_store_skips_damaged_files`, `test_import_rejects_non_preset`.
- A name Windows can't use as a file name (`Warm: v2?`, `CON`): saved anyway. The file name is made safe and the real name lives inside the JSON. Test: `test_unsafe_names_round_trip`.
- A blank name, or one equal to a built-in's: Save as / Rename refuse it. Saving as an existing user preset's name asks before overwriting. Tests: `test_names_are_validated`, `test_save_as_existing_asks`.
- The remembered preset was deleted, renamed or its file removed outside the app: startup shows the saved slider values with "None" selected and doesn't crash. Test: `test_missing_remembered_preset`.
- Applying a preset while zoomed in: the zoom and pan stay. Test: `test_apply_keeps_frame`.

---

### Task 1: Preset data, built-in recipes and files

**Files:**
- Create: `pc/phonecam/presets.py`
- Test: `pc/tests/test_presets.py`

**Interfaces:**
- Produces:
  - `FRAME_KEYS: frozenset[str]` = `{"fx_zoom", "fx_pan_x", "fx_pan_y"}`
  - `@dataclass(frozen=True) class Preset: name: str; values: dict[str, float]; builtin: bool = False`
  - `def from_adjustments(name: str, adj: Adjustments) -> Preset`: every non-Frame slider, zeros included
  - `def apply(preset: Preset | None, current: Adjustments) -> Adjustments`: `None` means all non-Frame sliders at 0; Frame values always come from `current`
  - `BUILTINS: list[Preset]`: the 11 recipes, in the ROADMAP table's order, named as the table names them
  - `class PresetError(Exception)`
  - `def to_json(p: Preset) -> str` and `def from_json(text: str) -> Preset` (raises `PresetError` on bad JSON, a missing or other `eyex1_preset` version, or a blank name)
  - `class PresetStore(folder: Path)`, with:
    - `.user() -> list[Preset]`, sorted by name, case-insensitive
    - `.all() -> list[Preset]`: BUILTINS, then user
    - `.get(name) -> Preset | None`
    - `.save(p: Preset)`: create or overwrite, by name
    - `.rename(old, new)` and `.delete(name)`
    - `.import_file(path: Path) -> Preset`: adds a copy; a clashing name gets " (2)", " (3)" and so on
    - `.export_file(name, path: Path)`
  - `def check_name(store: PresetStore, name: str) -> str | None`: returns an error message, or None if the name is fine

- [ ] **Step 1: Write the failing tests** in `pc/tests/test_presets.py`:
  - `test_builtins_match_the_recipe_table`:
    - 11 presets, all `builtin=True`;
    - Kodak Gold 200 has `exposure == 0.20`, `contrast == 10`, `highlights == -30`, `shadows == 20`, `whites == 10`, `blacks == -12`, `temperature == 18`, `tint == 5`, `vibrance == 15`, `saturation == 5`, `fx_clarity == -5`, `fx_grain == 35`, `fx_grain_size == 25` and `fx_vignette == -12`;
    - Black & White has `saturation == -100` and `temperature == 0`;
    - no built-in has a Frame key.
  - `test_apply_replaces_and_keeps_frame` (also covers `test_apply_keeps_frame`):
    - `current` has `contrast=50`, `fx_glow=20`, `fx_zoom=40`;
    - applying Gold gives `contrast == 10`, `fx_glow == 0`, `fx_zoom == 40`;
    - `apply(None, current)` gives `contrast == 0` and `fx_zoom == 40`.
  - `test_json_round_trip_clamps_and_ignores`:
    - `from_json(to_json(p)) == p` for a user preset;
    - a file with `"contrast": 500`, `"nope": 3` and `"fx_zoom": 50` loads as `contrast == 100`, with no `nope` and no `fx_zoom` key.
  - `test_import_rejects_non_preset`: `from_json` raises `PresetError` for each of `"[]"`, `"{}"`, `'{"eyex1_preset": 2, "name": "x", "values": {}}'` and `"not json"`.
  - `test_store_save_rename_delete(tmp_path)`:
    - save "Warm", then rename it to "Warmer": `.get("Warm") is None` and `.get("Warmer")` has the same values;
    - delete it: `.user() == []`, and the folder has no `.json` files.
  - `test_store_skips_damaged_files(tmp_path)`: with a file `bad.json` containing `"{"` next to a good preset, `.user()` returns only the good one.
  - `test_unsafe_names_round_trip(tmp_path)`: "Warm: v2?" and "CON" save, reload from a new `PresetStore(tmp_path)`, and keep their exact names.
  - `test_import_name_clash(tmp_path)`:
    - export "Warm", then import it twice: the names are "Warm (2)" and "Warm (3)";
    - importing a file named "Kodak Gold 200" gives "Kodak Gold 200 (2)".
  - `test_names_are_validated(tmp_path)`: `check_name` returns an error for `""`, `"   "` and `"Kodak Gold 200"`, and returns None for `"Warm"`.

- [ ] **Step 2: Run them to see them fail**
  Run: `uv run pytest -q tests/test_presets.py` (from `pc/`)
  Expected: FAIL, `ModuleNotFoundError: phonecam.presets`

- [ ] **Step 3: Implement `pc/phonecam/presets.py`**
  - Built-in values are the ROADMAP table; columns map as in the spec. Texture, Dehaze and Roughness are dropped, and "–" is 0.
  - File names: the name with characters outside `[A-Za-z0-9 _.-]` replaced by `_`, with a short hash of the name appended, plus `.json`. This makes a reserved name like `CON` safe and keeps two names that clean to the same text apart.
  - Writes go to a temp file first, then `os.replace` it into place.

- [ ] **Step 4: Run the tests**
  Run: `uv run pytest -q tests/test_presets.py`. Expected: all PASS.

- [ ] **Step 5: Commit**
  `git add pc/phonecam/presets.py pc/tests/test_presets.py`, then `git commit -m "feat(pc): effect presets: built-in recipes and preset files"`

### Task 2: Preset row in card 08 Effects

**Files:**
- Modify: `pc/phonecam/controls.py` (`_build_effects`, `_reset_effects`; new methods next to `set_effects`)
- Test: `pc/tests/test_ui.py`

**Interfaces:**
- Consumes: `Preset` and `apply` from Task 1.
- Produces, on `ControlPanel`:
  - signals `preset_selected = Signal(str)` ("" = None), `preset_save_as = Signal()`, `preset_save = Signal()`, `preset_rename = Signal()`, `preset_delete = Signal()`, `preset_export = Signal()` and `preset_import = Signal()`;
  - widgets `preset_combo: QComboBox`, `preset_save_as_button`, `preset_save_button` and `preset_menu_button: QToolButton` (a menu with the Rename, Delete, Export… and Import… actions in `preset_actions: dict[str, QAction]`, keyed `rename`, `delete`, `export`, `import`);
  - `set_presets(presets: list[Preset], current: str)`: fills the combo with "None", then built-ins labelled "<name> (built-in)", then user presets. The item data is the name ("" for None). It does not emit `preset_selected`;
  - `current_preset() -> str`;
  - `set_preset_modified(on: bool)`: appends " •" to the current item's text, or removes it.
- Behaviour:
  - Choosing a combo item emits `preset_selected(name)`.
  - Save is enabled only for a user preset. Rename and Delete are disabled for built-ins and None.
  - "Reset all" also selects None, without emitting `preset_selected`.

- [ ] **Step 1: Write the failing tests** in `pc/tests/test_ui.py`, on `make_window(settings).controls` (pytest-qt is not installed: catch signals by connecting them to a list's `append`):
  - `test_preset_row_lists_and_enables`:
    - after `set_presets(BUILTINS + [Preset("Warm", {})], "")` the combo has 13 items, the first "None";
    - choosing "Kodak Gold 200 (built-in)" disables `preset_save_button` and `preset_actions["rename"]`;
    - choosing "Warm" enables both.
  - `test_preset_selected_signal`: setting the combo's current index to Warm emits `preset_selected` with "Warm" (collected in a list), and to None with "".
  - `test_reset_all_selects_none`: with "Warm" current, clicking `effects_reset_button` makes `current_preset() == ""`.
  - `test_modified_marker`: `set_preset_modified(True)` makes the current text end with " •", and `False` restores it.

- [ ] **Step 2: Run them to see them fail**
  Run: `uv run pytest -q tests/test_ui.py -k preset`. Expected: FAIL (`AttributeError: set_presets`).

- [ ] **Step 3: Implement the row in `_build_effects`, above the first section, as in the spec's sketch.**

- [ ] **Step 4: Run the tests**
  Run: `uv run pytest -q tests/test_ui.py`. Expected: all PASS.

- [ ] **Step 5: Commit**
  `git commit -am "feat(pc): preset row in the Effects card"`

### Task 3: Wire presets into the app

**Files:**
- Modify: `pc/phonecam/ui.py` (the restore at ~line 262, `apply_effects` at ~line 759, plus new `_on_preset_*` handlers)
- Modify: `ROADMAP.md` (section 3 "Presets from the slider recipes", round 4 item 4: ✅ with the date), `README.md` (one short paragraph on presets)
- Test: `pc/tests/test_ui.py`

**Interfaces:**
- Consumes: `PresetStore`, `apply`, `from_adjustments` and `check_name` from Task 1, and the Task 2 signals and methods.
- Produces:
  - `MainWindow.presets: PresetStore`. The constructor takes `presets_dir: Path | None = None`; None means the default folder from Global Constraints. `tests/test_ui.py::make_window` passes a folder next to the settings file, so no test touches the real presets folder.
  - The dialogs go through `MainWindow._ask_text(title, label, text="") -> str | None`, `_ask_yes(title, text) -> bool`, `_ask_open_path() -> str` and `_ask_save_path(name) -> str`, so tests can monkeypatch them.
- Behaviour:
  - **Selecting a preset:** `controls.set_effects(apply(preset, controls.effects()))`, then `apply_effects`, then store `effects/preset`, then clear the modified marker.
  - **A slider change:** if the sliders no longer equal `apply(current preset, sliders)`, set the marker; if they do again, clear it.
  - **Save as…:** ask for a name. `check_name` errors are shown with `_ask_text` asked again. An existing user name needs `_ask_yes` to overwrite. Then save and select the new preset.
  - **Save:** overwrite the current user preset.
  - **Rename:** ask for a name and check it as in Save as.
  - **Delete:** `_ask_yes` first; then None is selected and the sliders keep their values.
  - **Export / Import:** through the path dialogs. A `PresetError` on import is shown with `QMessageBox.warning`.
  - **Startup:** the sliders come from `effects/<key>` as today. The combo selects `effects/preset` if that preset exists, otherwise None.

- [ ] **Step 1: Write the failing tests** in `pc/tests/test_ui.py`, each with `make_window(settings)`:
  - `test_apply_preset_sets_sliders_and_remembers`: selecting Kodak Gold 200 makes `controls.effects().contrast == 10` and saves `effects/preset == "Kodak Gold 200"`.
  - `test_save_as_then_modified_marker`:
    - `_ask_text` returns "Warm", so "Warm" exists in the store and is current;
    - moving the contrast slider adds " •";
    - Save writes the new contrast and clears the marker.
  - `test_save_as_existing_asks`: with "Warm" already saved, `_ask_yes` returning False leaves the stored values unchanged.
  - `test_delete_keeps_sliders`: deleting "Warm" (`_ask_yes` True) selects None and leaves `controls.effects()` unchanged.
  - `test_import_bad_file_warns`: `_ask_open_path` returns a file containing "nope", and `QMessageBox.warning` (monkeypatched) is called once.
  - `test_missing_remembered_preset`: with `effects/preset = "Gone"` in settings, the window starts with `current_preset() == ""`.

- [ ] **Step 2: Run them to see them fail**
  Run: `uv run pytest -q tests/test_ui.py -k preset`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement the wiring in `ui.py`, and update ROADMAP and README.**

- [ ] **Step 4: Run the full suite**
  Run: `uv run pytest -q`. Expected: all pass (405 earlier, plus the new tests).

- [ ] **Step 5: Check it in the running app**
  Run `uv run python -m phonecam --settings <scratch>.ini`. Pick Kodak Gold 200 and see the sliders move. Save as "Test", rename, export and import it, then delete. Take a screenshot of card 08.

- [ ] **Step 6: Commit**
  `git commit -am "feat(pc): effect presets in the app; ROADMAP"`
