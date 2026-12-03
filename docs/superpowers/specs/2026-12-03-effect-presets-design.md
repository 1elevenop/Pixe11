# Effect presets (design)

ROADMAP: section 3 "Presets from the slider recipes", and round 4 item 4. Approved by the user 2026-12-03.

## Intent

Name and keep the Effects card's slider settings, apply them any time, and share them as files. The user's
11 film recipes (the table in ROADMAP) come as built-in presets, so picking one sets visible sliders that can
be tweaked and saved as the user's own.

## Approaches

- **A. Presets next to the looks (picked).** The Looks card stays as it is (hand-tuned colour functions
  plus effects); presets live in the Effects card and only set sliders. A look and a preset combine.
  Trade-off: "Portra 400" exists twice, as a tuned look and as a slider recipe.
- B. Presets replace the looks. Everything visible and editable, but the tuned looks are lost and the
  recipes can't express Texture, Dehaze or grain roughness, so the looks would change.

## Behaviour

- A preset holds the Effects sliders except Frame (Zoom, Pan X, Pan Y): framing is not style, and applying
  a preset must not re-crop. Not the look, the LUT or camera settings.
- Applying replaces every non-Frame slider with the preset's values (missing keys = 0); it doesn't add.
- Changing a slider after applying marks the preset modified ("Name •"); the preset itself changes only on Save.
- Built-in presets: the 11 recipes, read-only. Mapping: Exp → exposure; Con, Hi, Sh, Wh, Bl, Temp, Tint,
  Vib, Sat → the same sliders; Clar → Clarity; Grain/Size → Grain, Grain size; Vig → Vignette. Texture,
  Dehaze and grain roughness have no slider and are dropped; "–" is 0.
- User presets: Save as… (new name), Save (overwrite, user presets only), Rename, Delete (asks first),
  Export… (a `.json` file), Import… (adds it; a name clash gets " (2)").
- Storage: one JSON file per user preset in `%LOCALAPPDATA%\EyeX1\presets` (survives app updates, easy to
  back up). QSettings remembers the last applied preset name.
- File format: `{"eyex1_preset": 1, "name": "...", "values": {"<slider key>": number, ...}}`. Unknown keys
  are ignored, values are clamped to the slider's range, Frame keys are ignored, so files from other
  versions load.

## UI (card 08 Effects, top)

```
 Preset  [ Kodak Gold 200 (built-in)  ▾ ]   [Save as…] [Save] [⋯]
                                              ⋯ = Rename · Delete · Export… · Import…
```

The list shows "None" first, then built-ins, then user presets. Save is disabled for built-ins and None;
Rename/Delete for built-ins. "Reset all" sets every slider to 0 and selects None.

## Builder's calls

- Module layout (a `presets.py` with the data and file handling, UI in `controls.py`), dialogs, widget kind.
- Theme tokens only (`theme.py`), as everywhere in the UI.
