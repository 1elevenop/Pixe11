import json
from pathlib import Path

import pytest

from phonecam.pairing import commit, digits, parse_qr, proof, qr_text

V = json.loads(
    (Path(__file__).resolve().parents[2] / "protocol" / "pairing_vectors.json").read_text()
)
SECRET, F, NP, NH = (bytes.fromhex(V[k]) for k in ("secret", "f", "np", "nh"))
PREFIX = f"pixe11:1:{V['secret']}:"


def test_vectors():
    assert proof(SECRET, "pc", F, NP, NH).hex() == V["pc_proof"]
    assert proof(SECRET, "phone", F, NP, NH).hex() == V["phone_proof"]
    assert commit(NH).hex() == V["commit"]
    assert digits(F, NP, NH) == V["digits"]
    assert qr_text(SECRET, "Desk PC") == V["qr"]
    assert parse_qr(V["qr"]) == (SECRET, "Desk PC")


def test_digits_keep_leading_zeros():
    # The hash starts with a byte >= 0x80, so this also checks that it is read unsigned.
    assert digits(F, NP, (10).to_bytes(32, "big")) == "009767"


def test_name_is_percent_encoded():
    assert qr_text(SECRET, "a b*~+-_.") == PREFIX + "a%20b%2A~%2B-_."
    name = "Desk: आ"
    text = qr_text(SECRET, name)
    assert text == PREFIX + "Desk%3A%20%E0%A4%86"
    assert parse_qr(text) == (SECRET, name)
    assert parse_qr(qr_text(SECRET, "")) == (SECRET, "")


@pytest.mark.parametrize(
    "name, kept",
    [
        ("आ" * 40, "आ" * 2),
        ("a" * 40, "a" * 24),
        ("a" * 23 + "आb", "a" * 23),
        ("\U0001F600" * 3, "\U0001F600" * 2),
    ],
)
def test_long_name_is_cut_between_characters(name, kept):
    assert parse_qr(qr_text(SECRET, name)) == (SECRET, kept)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hello",
        f"pixe12:1:{V['secret']}:PC",
        f"pixe11:2:{V['secret']}:PC",
        f"pixe11:1:{V['secret'][:30]}:PC",
        f"pixe11:1:{V['secret'].upper()}:PC",
        PREFIX + "PC:x",
        PREFIX + "a b",
        PREFIX + "a+b",
        PREFIX + "%2",
        PREFIX + "%FF",
        PREFIX + "%41",
        PREFIX + "%2a",
        PREFIX + "a" * 25,
        PREFIX + "a" * 100_000,
        PREFIX + "PC\n",
        PREFIX + "आ",
        PREFIX + "\ud800",
    ],
)
def test_parse_qr_rejects(text):
    assert parse_qr(text) is None


@pytest.mark.parametrize(
    "call",
    [
        lambda: proof(SECRET[:15], "pc", F, NP, NH),
        lambda: proof(SECRET, "tv", F, NP, NH),
        lambda: proof(SECRET, "pc", F[:31], NP, NH),
        lambda: proof(SECRET, "pc", F, NP + b"0", NH),
        lambda: proof(SECRET, "pc", F, NP, b""),
        lambda: commit(NH[:31]),
        lambda: digits(F[:31], NP, NH),
        lambda: digits(F, NP[:31], NH),
        lambda: digits(F, NP, NH[:31]),
        lambda: qr_text(SECRET[:15], "PC"),
    ],
)
def test_wrong_input_raises(call):
    with pytest.raises(ValueError):
        call()
