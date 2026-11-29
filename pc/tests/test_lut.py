import numpy as np
import pytest

from phonecam.lut import (
    CubeError,
    Nv12Lut,
    load_cube,
    nv12_to_rgb,
    parse_cube,
    rgb_to_nv12,
)


def cube_text(size, fn, header=""):
    """A .cube file whose entry at (r, g, b) grid coordinates in [0, 1] is fn(r, g, b).
    Red changes fastest, as the format requires."""
    lines = [header, f"LUT_3D_SIZE {size}"]
    steps = [i / (size - 1) for i in range(size)]
    for b in steps:
        for g in steps:
            for r in steps:
                lines.append("%.6f %.6f %.6f" % fn(r, g, b))
    return "\n".join(lines) + "\n"


IDENTITY = lambda r, g, b: (r, g, b)  # noqa: E731
INVERT = lambda r, g, b: (1 - r, 1 - g, 1 - b)  # noqa: E731


def in_gamut_frame(w=64, h=32, seed=0):
    """NV12 frame whose YUV values all map to RGB inside [0, 1] (no clipping)."""
    rng = np.random.default_rng(seed)
    y = rng.integers(64, 193, (h, w), dtype=np.uint8)
    uv = rng.integers(112, 145, (h // 2, w), dtype=np.uint8)
    return np.concatenate([y, uv])


# -- parser -------------------------------------------------------------------


def test_parse_identity_with_title_comments_and_blank_lines():
    text = '# made by hand\n\nTITLE "Tiny identity"\n' + cube_text(2, IDENTITY) + "\n# trailing comment\n"
    lut = parse_cube(text)
    assert lut.size == 2
    assert lut.title == "Tiny identity"
    assert lut.table.shape == (2, 2, 2, 3)  # [b, g, r, channel]
    assert np.allclose(lut.domain_min, 0) and np.allclose(lut.domain_max, 1)
    # red fastest: the second data line is r=1, g=0, b=0
    assert np.allclose(lut.table[0, 0, 1], (1, 0, 0))
    assert np.allclose(lut.table[1, 0, 0], (0, 0, 1))


def test_parse_domain_and_apply_rgb_maps_through_domain():
    text = "DOMAIN_MIN 0 0 0\nDOMAIN_MAX 2 2 2\n" + cube_text(2, IDENTITY)
    lut = parse_cube(text)
    assert np.allclose(lut.domain_max, 2)
    out = lut.apply_rgb(np.array([[1.0, 0.5, 2.0]]))
    assert np.allclose(out, [[0.5, 0.25, 1.0]])


def test_apply_rgb_trilinear_on_33_identity_and_invert():
    pts = np.random.default_rng(1).random((500, 3))
    assert np.allclose(parse_cube(cube_text(33, IDENTITY)).apply_rgb(pts), pts, atol=1e-5)
    assert np.allclose(parse_cube(cube_text(5, INVERT)).apply_rgb(pts), 1 - pts, atol=1e-5)


def test_parse_accepts_crlf_and_scientific_numbers():
    text = cube_text(2, IDENTITY).replace("1.000000", "1e0").replace("\n", "\r\n")
    assert parse_cube(text).size == 2


@pytest.mark.parametrize(
    "text, message",
    [
        ("LUT_1D_SIZE 4\n0 0 0\n0.3 0.3 0.3\n0.6 0.6 0.6\n1 1 1\n", "1D"),
        ("0 0 0\n", "LUT_3D_SIZE"),
        ("LUT_3D_SIZE 1\n0 0 0\n", "2"),
        ("LUT_3D_SIZE 66\n", "65"),
        ("LUT_3D_SIZE big\n", "LUT_3D_SIZE"),
        ("LUT_3D_SIZE 2\n" + "0 0 0\n" * 7, "8"),  # size mismatch: too few
        ("LUT_3D_SIZE 2\n" + "0 0 0\n" * 9, "8"),  # too many
        ("LUT_3D_SIZE 2\n" + "0 0 0\n" * 7 + "0 zero 0\n", "line 9"),  # bad number
        ("LUT_3D_SIZE 2\n" + "0 0 0\n" * 7 + "0 0\n", "line 9"),  # wrong count
        ("LUT_3D_SIZE 2\n" + "0 0 0\n" * 7 + "0 nan 0\n", "line 9"),
        ("DOMAIN_MIN 1 1 1\nDOMAIN_MAX 0 0 0\n" + cube_text(2, IDENTITY), "DOMAIN"),
        ("LUT_3D_SIZE 2\nLUT_3D_SIZE 2\n" + "0 0 0\n" * 8, "twice"),
    ],
)
def test_parse_rejects_malformed(text, message):
    with pytest.raises(CubeError, match=message):
        parse_cube(text)


def test_load_cube_reads_files_and_reports_missing(tmp_path):
    p = tmp_path / "id.cube"
    p.write_text(cube_text(3, IDENTITY), encoding="utf-8")
    assert load_cube(p).size == 3
    with pytest.raises(CubeError):
        load_cube(tmp_path / "missing.cube")
    (tmp_path / "bin.cube").write_bytes(b"\xff\xfe\x00garbage")
    with pytest.raises(CubeError):
        load_cube(tmp_path / "bin.cube")


# -- colour pipeline ----------------------------------------------------------


def test_bt709_limited_round_trip():
    frame = in_gamut_frame()
    rgb = nv12_to_rgb(frame, 64, 32)
    assert rgb.shape == (32, 64, 3) and rgb.min() >= 0 and rgb.max() <= 1
    back = rgb_to_nv12(rgb)
    assert np.abs(back.astype(int) - frame).max() <= 1
    # reference white / black of limited range
    white = np.full((2, 2, 3), 1.0)
    assert rgb_to_nv12(white)[:2].min() == 235 and set(rgb_to_nv12(white)[2:].ravel()) == {128}
    assert rgb_to_nv12(np.zeros((2, 2, 3)))[:2].max() == 16


@pytest.mark.parametrize("size", [2, 33])
def test_identity_lut_leaves_frame_unchanged(size):
    frame = in_gamut_frame(w=128, h=64)
    tables = Nv12Lut(parse_cube(cube_text(size, IDENTITY))).tables(1.0)
    out = tables.apply(frame, 128, 64)
    assert out.shape == frame.shape and out.dtype == np.uint8
    assert np.abs(out.astype(int) - frame).max() <= 2


def test_identity_lut_on_full_range_frame_only_clips_out_of_gamut_colours():
    """Every possible NV12 value: identity equals the plain YUV -> RGB (clipped) -> YUV round trip."""
    rng = np.random.default_rng(3)
    frame = rng.integers(0, 256, (96, 128), dtype=np.uint8)
    out = Nv12Lut(parse_cube(cube_text(2, IDENTITY))).tables(1.0).apply(frame, 128, 64)
    ref = rgb_to_nv12(nv12_to_rgb(frame, 128, 64))
    assert np.abs(out[:64].astype(int) - ref[:64]).max() <= 2
    # chroma is taken from the cosited luma, so compare it on flat luma only (below)


def test_invert_lut_inverts():
    frame = in_gamut_frame(w=128, h=64, seed=2)
    out = Nv12Lut(parse_cube(cube_text(2, INVERT))).tables(1.0).apply(frame, 128, 64)
    y, uv = frame[:64].astype(int), frame[64:].astype(int)
    assert np.abs(out[:64] - (251 - y)).max() <= 2  # 16 + 235 - Y
    assert np.abs(out[64:] - (256 - uv)).max() <= 2  # 128 - (C - 128)


def test_strength_blends_and_zero_is_identity():
    frame = in_gamut_frame(w=64, h=32, seed=4)
    lut = Nv12Lut(parse_cube(cube_text(2, INVERT)))
    assert np.abs(lut.tables(0.0).apply(frame, 64, 32).astype(int) - frame).max() <= 2
    half = lut.tables(0.5).apply(frame, 64, 32)
    assert np.abs(half[:32].astype(int) - 125.5).max() <= 2  # (Y + 251 - Y) / 2
    assert np.abs(half[32:].astype(int) - 128).max() <= 2
    with pytest.raises(ValueError):
        lut.tables(1.5)


def test_apply_does_not_modify_input_and_handles_large_frames_in_stripes():
    rng = np.random.default_rng(5)
    w, h = 1920, 1080
    frame = rng.integers(0, 256, (h * 3 // 2, w), dtype=np.uint8)
    keep = frame.copy()
    tables = Nv12Lut(parse_cube(cube_text(9, INVERT))).tables(0.8)
    out = tables.apply(frame, w, h)
    assert np.array_equal(frame, keep)
    # striped (threaded) result equals the single-pass result
    assert np.array_equal(out, tables.apply(frame, w, h, threads=1))


def test_apply_accepts_non_contiguous_input():
    frame = in_gamut_frame(w=64, h=32)
    padded = np.zeros((48, 80), np.uint8)
    padded[:, :64] = frame
    view = padded[:, :64]
    tables = Nv12Lut(parse_cube(cube_text(2, IDENTITY))).tables(1.0)
    assert np.array_equal(tables.apply(view, 64, 32), tables.apply(frame, 64, 32))


def test_apply_rejects_wrong_shape():
    tables = Nv12Lut(parse_cube(cube_text(2, IDENTITY))).tables(1.0)
    with pytest.raises(ValueError):
        tables.apply(np.zeros((10, 10), np.uint8), 10, 10)


def test_fast_bake_matches_the_exact_table_on_real_colours():
    from phonecam import effects, looks
    from phonecam.lut import Nv12Lut, rgb_to_yuv, yuv_to_rgb

    c = np.arange(64) * 4 + 1.5
    u, v, y = np.meshgrid(c, c, np.arange(256), indexing="ij")
    rgb = yuv_to_rgb(y, u, v)
    real = np.abs(rgb_to_yuv(rgb) - np.stack([y, u, v], -1)).max(-1) < 0.6  # in gamut, not clipped
    adj = effects.Adjustments(exposure=0.3, contrast=-15, shadows=30, blacks=18, mix_red_hue=40,
                              grade_shadows_hue=200, grade_shadows_sat=30)
    for cube in (looks._GradeCube(looks.LOOKS_BY_KEY["portra400"]), effects._GradeFn(effects.grade(adj))):
        exact, fast = Nv12Lut(cube, exact=True), Nv12Lut(cube)
        d = np.abs(np.rint(exact._plain + exact._delta) - np.rint(fast._plain + fast._delta)).max(-1)
        assert d[real].max() <= 2
