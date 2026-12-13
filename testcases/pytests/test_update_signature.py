# Copyright 2004-2026 Tom Rothamel <pytom@bishoujo.us>
#
# Permission is hereby granted, free of charge, to any person
# obtaining a copy of this software and associated documentation files
# (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

"""
Tests for renpy.update.signature, which decides how the updater verifies updates.json when a game has an ML-DSA
public key: the ML-DSA signature is then required, and a valid ECDSA signature can't stand in for it.
"""

from __future__ import annotations

import io
import pathlib
from collections.abc import Callable

import pytest

from renpy import ecsign, mldsakey
from renpy.update import signature

UPDATES_JSON = b'{"pc": {"version": 2, "renpy_version": "8.6.3"}}'

SIGNING_KEY = mldsakey.SigningKey.generate()
OTHER_KEY = mldsakey.SigningKey.generate()
KEY_PEM = SIGNING_KEY.verifying_key.to_pem()


def serve(data: bytes) -> Callable[[], bytes]:
    """Returns a fetch_signature callable that returns `data`."""

    return lambda: data


def fail_to_fetch() -> bytes:
    """A fetch_signature callable for a server that can't be reached."""

    raise OSError("connection refused")


def test_valid_signature_verifies() -> None:
    """A signature made with the private half of the key verifies."""

    assert signature.verify(UPDATES_JSON, KEY_PEM, serve(SIGNING_KEY.sign(UPDATES_JSON)))


def test_signature_size_matches_the_algorithm() -> None:
    """A real ML-DSA-65 signature is as long as the updater expects the signature file to be."""

    assert len(SIGNING_KEY.sign(UPDATES_JSON)) == signature.SIGNATURE_BYTES


def test_valid_ecdsa_signature_is_not_accepted_as_ml_dsa() -> None:
    """A valid ECDSA signature, served as the ML-DSA signature, is rejected."""

    ecdsa_key = ecsign.SigningKey.generate(curve=ecsign.NIST256p)
    ecdsa_signature = ecdsa_key.sign(UPDATES_JSON)

    assert ecdsa_key.verifying_key.verify(ecdsa_signature, UPDATES_JSON)
    assert not signature.verify(UPDATES_JSON, KEY_PEM, serve(ecdsa_signature))


def _flip_a_bit(sig: bytes) -> bytes:
    """Returns `sig` with one bit changed."""

    return sig[:100] + bytes([sig[100] ^ 1]) + sig[101:]


@pytest.mark.parametrize(
    "make_signature",
    [
        pytest.param(lambda sig: b"", id="empty"),
        pytest.param(lambda sig: sig[:-1], id="truncated"),
        pytest.param(lambda sig: sig + b"\0", id="oversize"),
        pytest.param(_flip_a_bit, id="corrupted"),
        pytest.param(lambda sig: OTHER_KEY.sign(UPDATES_JSON), id="other-key"),
        pytest.param(lambda sig: SIGNING_KEY.sign(UPDATES_JSON + b" "), id="other-data"),
        pytest.param(lambda sig: b"<html>404 Not Found</html>", id="error-page"),
    ],
)
def test_bad_signature_is_rejected(make_signature: Callable[[bytes], bytes]) -> None:
    """Signatures that are damaged, for other data, or from another key are rejected."""

    good = SIGNING_KEY.sign(UPDATES_JSON)

    assert not signature.verify(UPDATES_JSON, KEY_PEM, serve(make_signature(good)))


def test_unreachable_signature_is_rejected() -> None:
    """When the signature can't be downloaded, verification fails instead of raising."""

    assert not signature.verify(UPDATES_JSON, KEY_PEM, fail_to_fetch)


@pytest.mark.parametrize("key_pem", [b"", b"not a key", ecsign.SigningKey.generate().verifying_key.to_pem()])
def test_unusable_key_is_rejected(key_pem: bytes) -> None:
    """A damaged key, or an ECDSA key in the ML-DSA file, fails closed instead of raising."""

    assert not signature.verify(UPDATES_JSON, key_pem, serve(SIGNING_KEY.sign(UPDATES_JSON)))


def test_failure_is_logged() -> None:
    """The updater writes the reason to its log, so a failure can be diagnosed."""

    log = io.StringIO()

    assert not signature.verify(UPDATES_JSON, KEY_PEM, fail_to_fetch, log)
    assert "connection refused" in log.getvalue()


def test_success_is_logged() -> None:
    """The updater's log records that the ML-DSA signature was verified."""

    log = io.StringIO()

    assert signature.verify(UPDATES_JSON, KEY_PEM, serve(SIGNING_KEY.sign(UPDATES_JSON)), log)
    assert "Verified with ML-DSA." in log.getvalue()


class BrokenLog(io.StringIO):
    """A log file that can't be written to, like one that has been closed."""

    def write(self, message: str) -> int:
        raise ValueError("I/O operation on closed file.")


def test_unwritable_log_does_not_change_the_result() -> None:
    """Logging is best-effort, so a log that raises neither fails a good update nor raises on a bad one."""

    good = SIGNING_KEY.sign(UPDATES_JSON)

    assert signature.verify(UPDATES_JSON, KEY_PEM, serve(good), BrokenLog())
    assert not signature.verify(UPDATES_JSON, KEY_PEM, serve(good[:-1]), BrokenLog())
    assert not signature.verify(UPDATES_JSON, KEY_PEM, fail_to_fetch, BrokenLog())


def _touch(path: pathlib.Path) -> str:
    """Writes an ML-DSA public key (or, for the tests that don't read it, any key) to `path` and returns the path."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(KEY_PEM)
    return str(path)


def test_find_key_without_a_key_selects_the_older_signatures(tmp_path: pathlib.Path) -> None:
    """With no ML-DSA key anywhere, None tells the updater to use ECDSA and RSA as before."""

    # An ECDSA key does not count.
    (tmp_path / "update").mkdir()
    (tmp_path / "update" / "key.pem").write_bytes(b"ecdsa")
    (tmp_path / "public_key.pem").write_bytes(b"ecdsa")

    assert signature.find_key(str(tmp_path / "update"), str(tmp_path)) is None


def test_find_key_prefers_update_directory_then_downloader_key_then_game_key(tmp_path: pathlib.Path) -> None:
    """The ML-DSA keys are looked for in the same order as the ECDSA key."""

    update_dir = tmp_path / "downloaded"
    base_dir = tmp_path / "base"

    game_key = _touch(base_dir / "update" / "key_mldsa.pem")
    assert signature.find_key(str(update_dir), str(base_dir)) == game_key

    downloader_key = _touch(base_dir / "public_key_mldsa.pem")
    assert signature.find_key(str(update_dir), str(base_dir)) == downloader_key

    updated_key = _touch(update_dir / "key_mldsa.pem")
    assert signature.find_key(str(update_dir), str(base_dir)) == updated_key


def test_find_key_stops_at_a_tier_that_has_only_an_ecdsa_key(tmp_path: pathlib.Path) -> None:
    """An ECDSA key in a higher tier shadows the ML-DSA key of a lower tier, which may belong to another game."""

    update_dir = tmp_path / "downloaded"
    base_dir = tmp_path / "base"

    _touch(base_dir / "update" / "key_mldsa.pem")

    # The update directory has only an ECDSA key.
    update_dir.mkdir()
    (update_dir / "key.pem").write_bytes(b"ecdsa")
    assert signature.find_key(str(update_dir), str(base_dir)) is None

    # The downloader has only an ECDSA key (and no update directory key).
    (update_dir / "key.pem").unlink()
    (base_dir / "public_key.pem").write_bytes(b"ecdsa")
    assert signature.find_key(str(update_dir), str(base_dir)) is None

    # A tier with both keys uses the ML-DSA key.
    downloader_key = _touch(base_dir / "public_key_mldsa.pem")
    assert signature.find_key(str(update_dir), str(base_dir)) == downloader_key
