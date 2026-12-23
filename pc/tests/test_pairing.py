import json
from pathlib import Path

import pytest

from phonecam.pairing import commit, digits, parse_qr, proof, qr_text

V = json.loads(
    (Path(__file__).resolve().parents[2] / "protocol" / "pairing_vectors.json").read_text(
        encoding="utf-8"
    )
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


@pytest.mark.parametrize("case", V["extra_digits"])
def test_extra_digits(case):
    # These keep leading zeros. The first hash starts with a byte >= 0x80, so it also
    # checks that the hash is read unsigned.
    assert digits(F, NP, bytes.fromhex(case["nh"])) == case["digits"]


@pytest.mark.parametrize("case", V["names"])
def test_names(case):
    """Percent encoding, and a long name cut between characters."""
    assert qr_text(SECRET, case["name"]) == case["qr"]
    assert parse_qr(case["qr"]) == (SECRET, case["read_back"])


# The long text is built here; it is too big for the vector file.
@pytest.mark.parametrize("text", [*V["rejected"], PREFIX + "a" * 100_000])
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
