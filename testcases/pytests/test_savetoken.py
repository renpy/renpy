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
Tests for renpy/savetoken.py: how persistent data is checked while a game's first session on a device is still
allowed to merge unsigned, pre-token data, and how ECDSA and ML-DSA signatures are written, verified, and upgraded.
"""

import base64
import os
import types
import zipfile
from pathlib import Path

import pytest

import renpy
import renpy.ecsign as ecdsa
from renpy import mldsakey

DATA = b"persistent data"


@pytest.fixture
def tokens(tmp_path, mocker):
    """
    Generates a real signing key in a temporary token directory and loads it, with the upgrade exemption active, as
    on the first launch of a game. The module globals are patched so they are restored after each test.
    """

    keys_fn = os.path.join(str(tmp_path), "security_keys.txt")

    mocker.patch.object(renpy.savetoken, "token_dir", str(tmp_path))
    mocker.patch.object(renpy.savetoken, "signing_keys", [])
    mocker.patch.object(renpy.savetoken, "verifying_keys", [])
    mocker.patch.object(renpy.savetoken, "mldsa_signing_keys", [])
    mocker.patch.object(renpy.savetoken, "mldsa_verifying_keys", [])
    mocker.patch.object(renpy.savetoken, "should_upgrade", True)
    mocker.patch.object(renpy.savetoken, "mldsa_upgrade", False)
    mocker.patch.object(renpy.config, "save_token_ecdsa", True)
    mocker.patch.object(renpy.config, "save_token_ecdsa_sign", False)

    renpy.savetoken.create_token(keys_fn)
    renpy.savetoken.load_tokens(keys_fn)

    assert renpy.savetoken.signing_keys
    assert renpy.savetoken.mldsa_signing_keys


def test_unsigned_persistent_accepted_during_upgrade(tokens):
    """
    The startup merge of pre-token persistent files has no signatures, so it must pass while the upgrade is active.
    """

    assert renpy.savetoken.check_persistent(DATA, "")


def test_unsigned_persistent_rejected_after_finish_upgrade(tokens):
    """
    Once the startup merge is done, unsigned persistent data, such as a later sync download, must be rejected
    even though the game's first session is still running.
    """

    renpy.savetoken.finish_upgrade()

    assert not renpy.savetoken.should_upgrade
    assert not renpy.savetoken.check_persistent(DATA, "")


def test_signed_persistent_accepted_after_finish_upgrade(tokens):
    """
    Data signed by a trusted key is still accepted after the upgrade period ends, and a signature over different
    data is not.
    """

    renpy.savetoken.finish_upgrade()

    signatures = renpy.savetoken.sign_data(DATA)

    assert signatures
    assert renpy.savetoken.check_persistent(DATA, signatures)
    assert not renpy.savetoken.check_persistent(b"other data", signatures)


def test_untrusted_signature_rejected_after_finish_upgrade(tokens, tmp_path):
    """
    A valid signature from a key that is not in the trusted set, such as one from another device's sync upload, is
    rejected once the upgrade period has ended.
    """

    renpy.savetoken.finish_upgrade()

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other_keys_fn = str(other_dir / "security_keys.txt")

    trusted_signing_keys = list(renpy.savetoken.signing_keys)
    trusted_verifying_keys = list(renpy.savetoken.verifying_keys)
    trusted_mldsa_signing_keys = list(renpy.savetoken.mldsa_signing_keys)
    trusted_mldsa_verifying_keys = list(renpy.savetoken.mldsa_verifying_keys)

    renpy.savetoken.create_token(other_keys_fn)
    renpy.savetoken.load_tokens(other_keys_fn)

    untrusted_signatures = renpy.savetoken.sign_data(DATA)
    assert untrusted_signatures
    assert renpy.savetoken.verify_data(DATA, untrusted_signatures, check_verifying=False)

    assert not set(renpy.savetoken.signing_keys) & set(trusted_signing_keys)

    assert not set(renpy.savetoken.mldsa_signing_keys) & set(trusted_mldsa_signing_keys)

    renpy.savetoken.signing_keys[:] = trusted_signing_keys
    renpy.savetoken.verifying_keys[:] = trusted_verifying_keys
    renpy.savetoken.mldsa_signing_keys[:] = trusted_mldsa_signing_keys
    renpy.savetoken.mldsa_verifying_keys[:] = trusted_mldsa_verifying_keys

    assert not renpy.savetoken.check_persistent(DATA, untrusted_signatures)


def test_finish_upgrade_without_token_dir_keeps_exemption(mocker):
    """
    With no token directory (no save directory), there are no keys, so clearing the exemption would reject all
    persistent data. It must stay in effect.
    """

    mocker.patch.object(renpy.savetoken, "token_dir", None)
    mocker.patch.object(renpy.savetoken, "signing_keys", [])
    mocker.patch.object(renpy.savetoken, "verifying_keys", [])
    mocker.patch.object(renpy.savetoken, "should_upgrade", True)

    renpy.savetoken.finish_upgrade()

    assert renpy.savetoken.should_upgrade
    assert renpy.savetoken.check_persistent(DATA, "")


# Helpers for ECDSA signatures and the pre-ML-DSA behavior of Ren'Py.


def sign_ecdsa(data, signing_key_der=None):
    """
    Returns a block holding only an ECDSA signature line of `data`, made with the current token's ECDSA signing key
    or with `signing_key_der`, whatever config.save_token_ecdsa_sign is.
    """

    sk = ecdsa.SigningKey.from_der(signing_key_der or renpy.savetoken.signing_keys[0])
    return renpy.savetoken.encode_line("signature", sk.verifying_key.to_der(), sk.sign(data))


def sign_mldsa_with(data, sk):
    """
    Returns a block holding an ML-DSA signature line of `data` made with the mldsakey.SigningKey `sk`.
    """

    return renpy.savetoken.encode_line("mldsa-signature", sk.verifying_key.to_der(), sk.sign(data))


def old_load_tokens(keys_fn):
    """
    Reads security_keys.txt as the versions of Ren'Py before ML-DSA support did, which know only the ECDSA kinds of
    line and decode every signing-key line with ecsign. Returns the lists of signing and verifying keys.
    """

    signing_keys = []
    verifying_keys = []

    with open(keys_fn, "r") as f:
        for line in f:
            kind, key, _ = renpy.savetoken.decode_line(line)

            if kind == "signing-key":
                sk = ecdsa.SigningKey.from_der(key)
                signing_keys.append(sk.to_der())
                verifying_keys.append(sk.verifying_key.to_der())
            elif kind == "verifying-key":
                verifying_keys.append(key)

    return signing_keys, verifying_keys


def old_verify_data(data, signatures, verifying_keys):
    """
    Verifies `data` as the versions of Ren'Py before ML-DSA support did: only ECDSA signature lines count, from a key
    in `verifying_keys`.
    """

    for line in signatures.splitlines():
        kind, key, sig = renpy.savetoken.decode_line(line)

        if kind == "signature":
            if key is None or sig is None:
                continue

            if key not in verifying_keys:
                continue

            try:
                if ecdsa.VerifyingKey.from_der(key).verify(sig, data):
                    return True
            except Exception:
                continue

    return False


# Signing.


def test_sign_data_writes_only_mldsa_by_default(tokens):
    """
    New data is signed with ML-DSA alone unless config.save_token_ecdsa_sign is set, so that it no longer carries
    the older algorithm.
    """

    kinds = [renpy.savetoken.decode_line(i)[0] for i in renpy.savetoken.sign_data(DATA).splitlines()]

    assert kinds == ["mldsa-signature"]


def test_sign_data_with_ecdsa_sign_is_readable_by_old_engines(tokens):
    """
    With config.save_token_ecdsa_sign, the ECDSA signature comes first and the ML-DSA one follows, and a verifier
    that behaves like the earlier versions of Ren'Py accepts the result, ignoring the ML-DSA line.
    """

    renpy.config.save_token_ecdsa_sign = True

    signatures = renpy.savetoken.sign_data(DATA)
    kinds = [renpy.savetoken.decode_line(i)[0] for i in signatures.splitlines()]

    assert kinds == ["signature", "mldsa-signature"]
    assert old_verify_data(DATA, signatures, renpy.savetoken.verifying_keys)
    assert not old_verify_data(b"other data", signatures, renpy.savetoken.verifying_keys)


# Verifying.


def test_ecdsa_accepted_when_enabled(tokens):
    """
    With config.save_token_ecdsa, data that only has a trusted ECDSA signature is accepted.
    """

    renpy.savetoken.finish_upgrade()

    signatures = sign_ecdsa(DATA)

    assert renpy.savetoken.verify_data(DATA, signatures)
    assert renpy.savetoken.check_persistent(DATA, signatures)
    assert not renpy.savetoken.check_persistent(b"other data", signatures)


def test_ecdsa_rejected_when_disabled(tokens):
    """
    Without config.save_token_ecdsa, a trusted ECDSA signature does not count, but a trusted ML-DSA signature does,
    including when the block also has the ECDSA one. finish_upgrade is called so that neither upgrade exemption
    applies.
    """

    renpy.savetoken.finish_upgrade()
    renpy.config.save_token_ecdsa = False

    ecdsa_only = sign_ecdsa(DATA)

    assert not renpy.savetoken.verify_data(DATA, ecdsa_only)
    assert not renpy.savetoken.check_persistent(DATA, ecdsa_only)

    renpy.config.save_token_ecdsa_sign = True
    both = renpy.savetoken.sign_data(DATA)

    assert renpy.savetoken.check_persistent(DATA, both)
    assert renpy.savetoken.check_persistent(DATA, renpy.savetoken.sign_data(DATA).splitlines()[1] + "\n")
    assert not renpy.savetoken.check_persistent(b"other data", both)


def test_ecdsa_accepted_during_mldsa_upgrade(tokens):
    """
    Until the one-time ML-DSA upgrade is finished, ECDSA signatures are accepted even if config.save_token_ecdsa is
    false, as the existing saves have no other kind.
    """

    renpy.config.save_token_ecdsa = False
    renpy.savetoken.mldsa_upgrade = True

    assert renpy.savetoken.verify_data(DATA, sign_ecdsa(DATA))
    assert not renpy.savetoken.verify_data(DATA, sign_ecdsa(DATA), allow_ecdsa=False)


def test_allow_ecdsa_argument_overrides_config(tokens):
    """
    An explicit allow_ecdsa decides whether ECDSA signatures count, whatever config.save_token_ecdsa is.
    """

    signatures = sign_ecdsa(DATA)

    renpy.config.save_token_ecdsa = False
    assert renpy.savetoken.verify_data(DATA, signatures, allow_ecdsa=True)

    renpy.config.save_token_ecdsa = True
    assert not renpy.savetoken.verify_data(DATA, signatures, allow_ecdsa=False)


def test_untrusted_mldsa_signature_needs_check_verifying_off(tokens):
    """
    An ML-DSA signature from a key that isn't trusted is rejected, unless the caller asks for no key check.
    """

    signatures = sign_mldsa_with(DATA, mldsakey.SigningKey.generate())

    assert not renpy.savetoken.verify_data(DATA, signatures)
    assert renpy.savetoken.verify_data(DATA, signatures, check_verifying=False)
    assert not renpy.savetoken.verify_data(b"other data", signatures, check_verifying=False)


def test_malformed_signature_lines_are_ignored(tokens):
    """
    Signature lines with a bad key or signature don't raise, and don't stop a later valid line from being accepted.
    """

    good = renpy.savetoken.sign_data(DATA)
    bad_key = renpy.savetoken.encode_line("mldsa-signature", b"not a key", b"sig")
    bad_ecdsa_key = renpy.savetoken.encode_line("signature", b"not a key", b"sig")

    assert renpy.savetoken.verify_data(DATA, bad_key + bad_ecdsa_key + "garbage\n" + good)
    assert not renpy.savetoken.verify_data(DATA, bad_key + bad_ecdsa_key + "garbage\n")


# Keys are never trusted because of a signature.


def read_keys_file(keys_fn=None):
    """
    Returns the decoded lines of the current token directory's security_keys.txt, or of `keys_fn`.
    """

    keys_fn = keys_fn or os.path.join(renpy.savetoken.token_dir, "security_keys.txt")

    with open(keys_fn) as f:
        return [renpy.savetoken.decode_line(i) for i in f]


def test_verify_data_never_trusts_an_mldsa_key_next_to_a_trusted_ecdsa_signature(tokens):
    """
    A block with a trusted ECDSA signature and a valid ML-DSA signature from an unknown key is accepted, as ECDSA is
    allowed, but nothing binds that key to the ECDSA signer, so the key is not trusted: not in memory, and not in
    security_keys.txt. Once ECDSA is no longer accepted, ML-DSA-only data from that key is rejected.
    """

    renpy.savetoken.finish_upgrade()

    other = mldsakey.SigningKey.generate()
    other_der = other.verifying_key.to_der()
    keys_fn = os.path.join(renpy.savetoken.token_dir, "security_keys.txt")
    keys_before = Path(keys_fn).read_bytes()

    assert renpy.savetoken.verify_data(DATA, sign_ecdsa(DATA) + sign_mldsa_with(DATA, other))
    assert renpy.savetoken.check_persistent(DATA, sign_ecdsa(DATA) + sign_mldsa_with(DATA, other))

    assert other_der not in renpy.savetoken.mldsa_verifying_keys
    assert Path(keys_fn).read_bytes() == keys_before
    assert ("mldsa-verifying-key", other_der, None) not in read_keys_file()

    renpy.config.save_token_ecdsa = False

    assert not renpy.savetoken.verify_data(b"later", sign_mldsa_with(b"later", other))
    assert not renpy.savetoken.verify_data(DATA, sign_ecdsa(DATA) + sign_mldsa_with(DATA, other))


# security_keys.txt.


@pytest.fixture
def init_env(tmp_path, mocker):
    """
    Patches what init_tokens reads, so it runs on a temporary token directory for a game with a save directory. The
    module globals are patched so they are restored after the test. Returns the token directory.
    """

    token_dir = tmp_path / "tokens"
    token_dir.mkdir()

    mocker.patch.object(renpy.savetoken, "token_dir", None)
    mocker.patch.object(renpy.savetoken, "signing_keys", [])
    mocker.patch.object(renpy.savetoken, "verifying_keys", [])
    mocker.patch.object(renpy.savetoken, "mldsa_signing_keys", [])
    mocker.patch.object(renpy.savetoken, "mldsa_verifying_keys", [])
    mocker.patch.object(renpy.savetoken, "should_upgrade", False)
    mocker.patch.object(renpy.savetoken, "mldsa_upgrade", False)
    mocker.patch.object(renpy.config, "save_directory", "test-game-1")
    mocker.patch.object(renpy.config, "save_token_keys", [])
    mocker.patch.object(renpy.config, "save_token_ecdsa", True)
    mocker.patch.object(renpy.config, "save_token_ecdsa_sign", False)

    fake_main = types.SimpleNamespace(path_to_saves=lambda gamedir, *args: str(token_dir))
    mocker.patch.object(renpy, "__main__", fake_main, create=True)

    return token_dir


def read_key_lines(keys_fn):
    """
    Returns the lines of a security_keys.txt file.
    """

    with open(keys_fn) as f:
        return f.read().splitlines(keepends=True)


def test_init_tokens_adds_mldsa_key_to_ecdsa_only_file(init_env):
    """
    A security_keys.txt written before ML-DSA support gains exactly one ML-DSA signing key, appended after the
    existing lines, which stay as they were because older versions of Ren'Py share the file. Starting again adds
    nothing more.
    """

    keys_fn = str(init_env / "security_keys.txt")
    ecdsa_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    old_lines = [
        renpy.savetoken.encode_line("signing-key", ecdsa_sk.to_der(), ecdsa_sk.verifying_key.to_der()),
        "# a comment\n",
        renpy.savetoken.encode_line("verifying-key", ecdsa.SigningKey.generate().verifying_key.to_der()),
    ]

    with open(keys_fn, "w") as f:
        f.writelines(old_lines)

    renpy.savetoken.init_tokens()

    lines = read_key_lines(keys_fn)

    assert lines[:3] == old_lines
    assert len(lines) == 4
    assert lines[3].startswith("mldsa-signing-key ")
    assert renpy.savetoken.signing_keys == [ecdsa_sk.to_der()]
    assert len(renpy.savetoken.mldsa_signing_keys) == 1

    mldsa_key = renpy.savetoken.mldsa_signing_keys[0]

    renpy.savetoken.init_tokens()

    assert read_key_lines(keys_fn) == lines
    assert renpy.savetoken.mldsa_signing_keys == [mldsa_key]


def test_init_tokens_creates_both_keys(init_env):
    """
    A device with no token gets an ECDSA and an ML-DSA signing key, and renpy.get_save_token_keys reports the
    verifying key of each.
    """

    renpy.savetoken.init_tokens()

    kinds = [renpy.savetoken.decode_line(i)[0] for i in read_key_lines(str(init_env / "security_keys.txt"))]

    assert kinds == ["signing-key", "mldsa-signing-key"]

    keys = [base64.b64decode(i) for i in renpy.savetoken.get_save_token_keys()]

    assert sorted(keys) == sorted(renpy.savetoken.verifying_keys + renpy.savetoken.mldsa_verifying_keys)
    assert len(keys) == 2


def test_old_engines_can_read_new_files(init_env):
    """
    A security_keys.txt with ML-DSA lines, and the signatures written with them, can be read by code that only knows
    the ECDSA kinds of line: it doesn't raise, and it finds the ECDSA key, and its signature when one is written.
    """

    renpy.config.save_token_ecdsa_sign = True
    renpy.savetoken.init_tokens()

    keys_fn = str(init_env / "security_keys.txt")
    other_mldsa = mldsakey.SigningKey.generate()
    renpy.savetoken.add_verifying_keys(mldsa_keys=[other_mldsa.verifying_key.to_der()])

    assert any(i.startswith("mldsa-verifying-key ") for i in read_key_lines(keys_fn))

    old_signing_keys, old_verifying_keys = old_load_tokens(keys_fn)

    assert old_signing_keys == renpy.savetoken.signing_keys
    assert old_verifying_keys == renpy.savetoken.verifying_keys
    assert len(old_verifying_keys) == 1

    assert old_verify_data(DATA, renpy.savetoken.sign_data(DATA), old_verifying_keys)


# config.save_token_keys.


def encode_key(der):
    """
    Returns `der` as base64 text, as config.save_token_keys holds a key.
    """

    return base64.b64encode(der).decode("ascii")


def test_save_token_keys_accepts_both_algorithms(init_env):
    """
    config.save_token_keys takes a verifying key of either algorithm, and trusts it as that algorithm.
    """

    ec_der = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p).verifying_key.to_der()
    ml_der = mldsakey.SigningKey.generate().verifying_key.to_der()

    renpy.config.save_token_keys = [encode_key(ec_der), encode_key(ml_der)]

    renpy.savetoken.init_tokens()

    assert ec_der in renpy.savetoken.verifying_keys
    assert ec_der not in renpy.savetoken.mldsa_verifying_keys
    assert ml_der in renpy.savetoken.mldsa_verifying_keys
    assert ml_der not in renpy.savetoken.verifying_keys


@pytest.mark.parametrize("algorithm", ["ecdsa", "mldsa"])
def test_save_token_keys_rejects_signing_key_helpfully(init_env, algorithm):
    """
    A signing key in config.save_token_keys, of either algorithm, raises an error that names the verifying key to
    use instead.
    """

    sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p) if algorithm == "ecdsa" else mldsakey.SigningKey.generate()

    renpy.config.save_token_keys = [encode_key(sk.to_der())]

    with pytest.raises(Exception, match="verifying key") as excinfo:
        renpy.savetoken.init_tokens()

    assert encode_key(sk.verifying_key.to_der()) in str(excinfo.value)


def test_save_token_keys_rejects_garbage(init_env):
    """
    An entry that is no kind of key raises an error saying that it is not valid.
    """

    renpy.config.save_token_keys = [encode_key(b"not a key")]

    with pytest.raises(Exception, match="not a valid key"):
        renpy.savetoken.init_tokens()


# The one-time ML-DSA upgrade of save files.


def make_save(fn, log, signatures, mtime=1_600_000_000):
    """
    Writes a save file like loadsave's, with a screenshot, json, log, and signatures member, and sets its times.
    Returns nothing.
    """

    with zipfile.ZipFile(fn, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("screenshot.png", b"\x89PNG" + bytes(range(200)) * 3)
        zf.writestr("json", b'{"_save_name": "x"}')
        zf.writestr("renpy_version", b"Ren'Py test")
        zf.writestr("log", log)

        if signatures is not None:
            zf.writestr("signatures", signatures)

    os.utime(fn, (mtime, mtime))


def read_members(fn):
    """
    Returns a dictionary from member name to (bytes, date_time, compress_type) for the zip file `fn`.
    """

    with zipfile.ZipFile(fn) as zf:
        return {i.filename: (zf.read(i), i.date_time, i.compress_type) for i in zf.infolist()}


@pytest.fixture
def saves(init_env, tmp_path, mocker):
    """
    Starts the tokens for a game, and points the save location's file list at a directory of save files. Returns the
    directory. The game is recorded as already upgraded to ECDSA tokens, so that only the ML-DSA upgrade runs.
    """

    save_dir = tmp_path / "saves"
    save_dir.mkdir()

    (init_env / "upgraded.txt").write_text("test-game-1\n")

    renpy.savetoken.init_tokens()

    def list_files():
        return sorted(str(save_dir / i) for i in os.listdir(save_dir) if i.endswith(".save"))

    mocker.patch.object(renpy.loadsave, "location", types.SimpleNamespace(list_files=list_files))

    return save_dir


@pytest.mark.parametrize("ecdsa_sign", [False, True])
def test_upgrade_adds_mldsa_signature_to_trusted_save(saves, ecdsa_sign):
    """
    The one-time upgrade keeps the save's ECDSA line byte for byte and adds an ML-DSA line that verifies, leaves the
    other members, their dates and compression, and the modification time alone. This holds even when ECDSA is
    neither accepted nor written, because the upgrade has to read the old signature.
    """

    renpy.config.save_token_ecdsa = False
    renpy.config.save_token_ecdsa_sign = ecdsa_sign

    assert renpy.savetoken.mldsa_upgrade

    log = b"the log" * 100
    ecdsa_line = sign_ecdsa(log)
    fn = str(saves / "1-1.save")

    make_save(fn, log, ecdsa_line)
    before = read_members(fn)

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    after = read_members(fn)
    signatures = after["signatures"][0].decode()

    assert signatures.startswith(ecdsa_line)
    assert [renpy.savetoken.decode_line(i)[0] for i in signatures.splitlines()] == ["signature", "mldsa-signature"]
    assert renpy.savetoken.verify_data(log, signatures, allow_ecdsa=False)
    assert renpy.savetoken.verify_data(log, signatures.splitlines()[1], allow_ecdsa=False)

    assert list(after) == list(before)

    for name in before:
        if name != "signatures":
            assert after[name] == before[name]

    assert after["signatures"][1:] == before["signatures"][1:]

    assert os.path.getmtime(fn) == 1_600_000_000
    assert not [i for i in os.listdir(saves) if not i.endswith(".save")]


def test_upgrade_adds_newline_before_mldsa_signature(saves):
    """
    If the old signatures have no final newline, the new line starts on a line of its own.
    """

    log = b"the log"
    ecdsa_line = sign_ecdsa(log).rstrip("\n")
    fn = str(saves / "1-1.save")

    make_save(fn, log, ecdsa_line)
    renpy.savetoken.upgrade_all_savefiles_mldsa()

    signatures = read_members(fn)["signatures"][0].decode()

    assert signatures.startswith(ecdsa_line + "\n")
    assert [renpy.savetoken.decode_line(i)[0] for i in signatures.splitlines()] == ["signature", "mldsa-signature"]


def test_upgrade_runs_once_per_game(saves):
    """
    After finish_upgrade, a later start of the game does not upgrade save files again, such as one a sync brought in,
    while a game that hasn't been upgraded still is.
    """

    log = b"the log"
    first = str(saves / "1-1.save")
    second = str(saves / "1-2.save")

    make_save(first, log, sign_ecdsa(log))
    renpy.savetoken.upgrade_all_savefiles_mldsa()
    renpy.savetoken.finish_upgrade()

    assert not renpy.savetoken.mldsa_upgrade

    with open(os.path.join(renpy.savetoken.token_dir, "upgraded_mldsa.txt")) as f:
        assert f.read().splitlines() == ["test-game-1"]

    make_save(second, log, sign_ecdsa(log))
    before = Path(second).read_bytes()

    # The next start of the game.
    renpy.savetoken.init_tokens()
    assert not renpy.savetoken.mldsa_upgrade

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert Path(second).read_bytes() == before

    # Another game on the device is still upgraded.
    renpy.config.save_directory = "test-game-2"
    renpy.savetoken.init_tokens()

    assert renpy.savetoken.mldsa_upgrade

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert b"mldsa-signature" in read_members(second)["signatures"][0]


def test_upgrade_leaves_untrusted_and_unsigned_saves_alone(saves):
    """
    A save whose ECDSA signature is from an unknown key or doesn't match the log, one with no signatures, and one
    that already has a trusted ML-DSA signature are not rewritten.
    """

    log = b"the log"
    other_ecdsa = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p).to_der()

    make_save(str(saves / "untrusted.save"), log, sign_ecdsa(log, other_ecdsa))
    make_save(str(saves / "mismatch.save"), log, sign_ecdsa(b"another log"))
    make_save(str(saves / "unsigned.save"), log, None)
    make_save(str(saves / "done.save"), log, sign_ecdsa(log) + renpy.savetoken.sign_mldsa(log))

    before = {i: (saves / i).read_bytes() for i in os.listdir(saves)}

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert {i: (saves / i).read_bytes() for i in os.listdir(saves)} == before


def test_upgrade_continues_after_a_bad_file(saves):
    """
    A save file that can't be read does not stop the other files from being upgraded.
    """

    log = b"the log"

    (saves / "0-0.save").write_bytes(b"not a zip file")
    make_save(str(saves / "1-1.save"), log, sign_ecdsa(log))

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert b"mldsa-signature" in read_members(str(saves / "1-1.save"))["signatures"][0]
    assert (saves / "0-0.save").read_bytes() == b"not a zip file"

    # A file that isn't a save doesn't keep the upgrade from being recorded.
    assert not renpy.savetoken.mldsa_upgrade_incomplete

    renpy.savetoken.finish_upgrade()

    assert Path(renpy.savetoken.token_dir, "upgraded_mldsa.txt").read_text() == "test-game-1\n"


def test_upgrade_skips_a_file_that_cannot_be_read(saves, mocker):
    """
    A save file that can't be opened, as when its permissions don't allow it, is not one that can be upgraded. It
    doesn't keep the upgrade from being recorded, and doesn't stop the other files from being upgraded.
    """

    log = b"the log"
    unreadable = str(saves / "0-0.save")
    readable = str(saves / "1-1.save")

    make_save(unreadable, log, sign_ecdsa(log))
    make_save(readable, log, sign_ecdsa(log))
    before = Path(unreadable).read_bytes()

    real_zip_file = zipfile.ZipFile

    def zip_file(file, *args, **kwargs):
        if file == unreadable:
            raise PermissionError("Permission denied")

        return real_zip_file(file, *args, **kwargs)

    mocker.patch.object(zipfile, "ZipFile", zip_file)

    assert not renpy.savetoken.upgrade_savefile_mldsa(unreadable)

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert not renpy.savetoken.mldsa_upgrade_incomplete
    assert Path(unreadable).read_bytes() == before
    assert b"mldsa-signature" in read_members(readable)["signatures"][0]
    assert sorted(os.listdir(saves)) == ["0-0.save", "1-1.save"]


@pytest.mark.parametrize("failing", ["sign", "write"])
def test_upgrade_error_after_the_file_is_known_to_need_it_is_retried(saves, mocker, failing):
    """
    Once a save file is known to need ML-DSA signatures, an error while signing it or writing the new file is not
    taken as the file being unreadable: the original is left as it was, no temporary file remains, and the upgrade
    is marked incomplete so that it is tried again.
    """

    log = b"the log"
    fn = str(saves / "0-0.save")

    make_save(fn, log, sign_ecdsa(log))
    before = Path(fn).read_bytes()

    if failing == "sign":
        mocker.patch.object(renpy.savetoken, "sign_mldsa", side_effect=OSError("no randomness"))
    else:
        mocker.patch.object(renpy.savetoken.tempfile, "mkstemp", side_effect=OSError("disk full"))

    with pytest.raises(OSError):
        renpy.savetoken.upgrade_savefile_mldsa(fn)

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert renpy.savetoken.mldsa_upgrade_incomplete
    assert Path(fn).read_bytes() == before
    assert os.listdir(saves) == ["0-0.save"]


# Windows limits the whole path, not just the file name, unless long paths are enabled.
@pytest.mark.skipif(os.name == "nt", reason="needs a file name longer than Windows allows in a path")
def test_upgrade_temporary_file_has_a_short_name_that_scans_ignore(saves, mocker):
    """
    The file is written under a short name that doesn't end with the save suffix, so a save file whose name leaves
    no room for a longer one can still be upgraded, and the scans of the directory don't see the temporary file.
    """

    log = b"the log"
    fn = str(saves / (("x" * 240) + ".save"))

    make_save(fn, log, sign_ecdsa(log))

    real_replace = os.replace
    sources = []

    def replace(src, dst):
        sources.append(os.path.basename(src))
        real_replace(src, dst)

    mocker.patch.object(os, "replace", replace)

    assert renpy.savetoken.upgrade_savefile_mldsa(fn)

    assert len(sources) == 1
    assert len(sources[0]) < 40
    assert not sources[0].endswith(renpy.savegame_suffix)
    assert b"mldsa-signature" in read_members(fn)["signatures"][0]


def test_upgrade_trusts_no_key_from_the_save(saves):
    """
    A trusted save that also carries an ML-DSA signature from an unknown key is given this device's ML-DSA signature,
    since it has no trusted one, and the unknown key is not trusted, in memory or in security_keys.txt.
    """

    log = b"the log"
    other = mldsakey.SigningKey.generate()
    other_der = other.verifying_key.to_der()
    fn = str(saves / "1-1.save")
    keys_before = Path(renpy.savetoken.token_dir, "security_keys.txt").read_bytes()

    make_save(fn, log, sign_ecdsa(log) + sign_mldsa_with(log, other))

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    signatures = read_members(fn)["signatures"][0].decode()

    own_keys = [
        key for kind, key, _ in map(renpy.savetoken.decode_line, signatures.splitlines()) if kind == "mldsa-signature"
    ]

    assert renpy.savetoken.mldsa_verifying_keys[0] in own_keys
    assert renpy.savetoken.verify_data(log, signatures, allow_ecdsa=False)
    assert other_der not in renpy.savetoken.mldsa_verifying_keys
    assert Path(renpy.savetoken.token_dir, "security_keys.txt").read_bytes() == keys_before


def test_untrusted_mldsa_key_stays_untrusted_after_upgrade(saves):
    """
    The key of an ML-DSA signature that rode along with a trusted ECDSA one is still not trusted after the upgrade
    is finished and ECDSA is turned off: data signed only by that key is rejected.
    """

    log = b"the log"
    other = mldsakey.SigningKey.generate()
    fn = str(saves / "1-1.save")

    make_save(fn, log, sign_ecdsa(log) + sign_mldsa_with(log, other))

    assert renpy.savetoken.verify_data(log, read_members(fn)["signatures"][0].decode())

    renpy.savetoken.upgrade_all_savefiles_mldsa()
    renpy.savetoken.finish_upgrade()
    renpy.config.save_token_ecdsa = False

    assert not renpy.savetoken.verify_data(b"later", sign_mldsa_with(b"later", other))
    assert not renpy.savetoken.check_persistent(b"later", sign_mldsa_with(b"later", other))


def test_upgrade_failure_leaves_original_and_is_retried(saves, mocker):
    """
    If the rewritten file can't be moved into place, the original is untouched, no temporary file is left, and the
    upgrade is not recorded, so that the next start tries again and then succeeds.
    """

    log = b"the log"
    fn = str(saves / "1-1.save")
    other_fn = str(saves / "1-2.save")

    make_save(fn, log, sign_ecdsa(log))
    make_save(other_fn, log, sign_ecdsa(log))
    before = Path(fn).read_bytes()

    real_replace = os.replace
    locked = [True]

    def replace(src, dst):
        if locked[0] and dst == fn:
            raise PermissionError("locked")

        real_replace(src, dst)

    mocker.patch.object(os, "replace", replace)

    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert renpy.savetoken.mldsa_upgrade_incomplete
    assert Path(fn).read_bytes() == before
    assert sorted(os.listdir(saves)) == ["1-1.save", "1-2.save"]
    assert b"mldsa-signature" in read_members(other_fn)["signatures"][0]

    renpy.savetoken.finish_upgrade()

    assert not renpy.savetoken.mldsa_upgrade
    assert not os.path.exists(os.path.join(renpy.savetoken.token_dir, "upgraded_mldsa.txt"))

    # The next start.
    locked[0] = False
    renpy.savetoken.init_tokens()

    assert renpy.savetoken.mldsa_upgrade
    assert not renpy.savetoken.mldsa_upgrade_incomplete

    renpy.savetoken.upgrade_all_savefiles_mldsa()
    renpy.savetoken.finish_upgrade()

    assert b"mldsa-signature" in read_members(fn)["signatures"][0]
    assert Path(renpy.savetoken.token_dir, "upgraded_mldsa.txt").read_text() == "test-game-1\n"


def test_upgrade_not_recorded_when_persistent_was_not_signed(saves):
    """
    finish_upgrade does not record the upgrade if the caller says the persistent data could not be re-signed.
    """

    renpy.savetoken.finish_upgrade(record_mldsa=False)

    assert not renpy.savetoken.mldsa_upgrade
    assert not os.path.exists(os.path.join(renpy.savetoken.token_dir, "upgraded_mldsa.txt"))


def test_upgrade_does_nothing_on_the_web(saves, mocker):
    """
    On the web, save files are not verified and the browser's filesystem uses modification times to notice changes,
    so save files are left alone.
    """

    log = b"the log"
    fn = str(saves / "1-1.save")

    make_save(fn, log, sign_ecdsa(log))
    before = Path(fn).read_bytes()

    mocker.patch.object(renpy, "emscripten", True)
    renpy.savetoken.upgrade_all_savefiles_mldsa()

    assert Path(fn).read_bytes() == before


def test_upgrade_preserves_nanosecond_mtime_and_mode(saves):
    """
    The rewritten file has the same modification time, to the nanosecond, and permission bits as the original, so a
    rescan doesn't see it as changed.
    """

    log = b"the log"
    fn = str(saves / "1-1.save")

    make_save(fn, log, sign_ecdsa(log))

    mtime_ns = 1_600_000_000_123_456_789
    os.utime(fn, ns=(mtime_ns, mtime_ns))
    os.chmod(fn, 0o640)

    # What the filesystem stored, which can be coarser than what was asked for, or differ in the mode bits.
    before = os.stat(fn)

    assert renpy.savetoken.upgrade_savefile_mldsa(fn)

    after = os.stat(fn)

    assert after.st_mtime_ns == before.st_mtime_ns
    assert after.st_mode == before.st_mode

    if os.name != "nt":
        assert after.st_mode & 0o777 == 0o640


@pytest.fixture
def resign(tokens, real_location, mocker):
    """
    Starts the ML-DSA upgrade of a game whose persistent data is in two save locations, as when one is the sync
    directory, with ECDSA accepted only because of the upgrade. Returns the two directories.
    """

    other = real_location.parent / "sync-saves"
    renpy.loadsave.location.add(renpy.savelocation.FileLocation(str(other)))

    mocker.patch.object(renpy.savetoken, "mldsa_upgrade", True)
    mocker.patch.object(renpy.config, "save_directory", "test-game-1")
    renpy.config.save_token_ecdsa = False

    # What startup records of the persistent data, to find out what changed.
    backup = {k: renpy.persistent.safe_deepcopy(v, k) for k, v in vars(renpy.game.persistent).items()}
    mocker.patch.object(renpy.persistent, "backup", backup)

    return real_location, other


def load_persistent_file(directory):
    """
    Loads the persistent file in `directory` as the game would, returning None if it isn't accepted.
    """

    return renpy.persistent.load(str(directory / "persistent"))


def test_resign_persistent_signs_every_location(resign):
    """
    Persistent data that only has ECDSA signatures, in each active location, is written again with ML-DSA
    signatures, which are still accepted once ECDSA ones aren't, and the upgrade can be recorded.
    """

    import zlib

    first = resign[0]

    renpy.game.persistent.score = 7
    data = renpy.persistent.dumps(renpy.game.persistent, bad_reduction_name="persistent")

    for directory in resign:
        (directory / "persistent").write_bytes(zlib.compress(data) + sign_ecdsa(data).encode("utf-8"))

    renpy.loadsave.location.scan()

    # The old data is only accepted while the upgrade is under way.
    assert load_persistent_file(first) is not None

    signed = renpy.savetoken.resign_persistent()

    assert signed

    renpy.savetoken.finish_upgrade(record_mldsa=signed)

    for directory in resign:
        loaded = load_persistent_file(directory)

        assert loaded is not None
        assert loaded.score == 7

    assert Path(renpy.savetoken.token_dir, "upgraded_mldsa.txt").read_text() == "test-game-1\n"


@pytest.mark.parametrize("developer", [False, True])
def test_resign_persistent_failure_is_not_recorded_and_does_not_raise(resign, mocker, developer):
    """
    If the persistent data can't be written, the game still starts, even in developer mode, and the upgrade is not
    recorded, so that it is tried again at the next start.
    """

    mocker.patch.object(renpy.config, "developer", developer)
    mocker.patch.object(renpy.savelocation.FileLocation, "_save_persistent", side_effect=OSError("disk full"))

    signed = renpy.savetoken.resign_persistent()

    assert not signed

    renpy.savetoken.finish_upgrade(record_mldsa=signed)

    assert not os.path.exists(os.path.join(renpy.savetoken.token_dir, "upgraded_mldsa.txt"))


def test_resign_persistent_lets_control_exceptions_through(resign, mocker):
    """
    An exception that controls Ren'Py, such as the one renpy.quit raises from a persistent merge function, is not
    taken as a failure to write the persistent data.
    """

    mocker.patch.object(renpy.persistent, "update", side_effect=renpy.game.QuitException())

    with pytest.raises(renpy.game.QuitException):
        renpy.savetoken.resign_persistent()


def test_resign_persistent_without_active_locations_is_not_recorded(resign):
    """
    With no location to write to, the persistent data has not been signed, so the upgrade is not recorded.
    """

    for location in renpy.loadsave.location.locations:
        location.active = False

    assert not renpy.savetoken.resign_persistent()


def test_resign_persistent_is_recorded_when_persistent_is_not_saved(resign, mocker):
    """
    A game that never saves persistent data has none to sign, so the upgrade can be recorded.
    """

    mocker.patch.object(renpy.config, "save_persistent", False)

    assert renpy.savetoken.resign_persistent()

    for directory in resign:
        assert not (directory / "persistent").exists()


def test_finish_upgrade_without_token_dir_keeps_mldsa_upgrade(mocker):
    """
    With no token directory there is nowhere to record the upgrade, and no keys to sign with, so the ML-DSA upgrade
    state is kept, as it is for the ECDSA one.
    """

    mocker.patch.object(renpy.savetoken, "token_dir", None)
    mocker.patch.object(renpy.savetoken, "mldsa_upgrade", True)

    renpy.savetoken.finish_upgrade()

    assert renpy.savetoken.mldsa_upgrade


# check_load.


@pytest.mark.parametrize("trust", [True, False])
def test_check_load_trusts_new_keys_of_both_algorithms(tokens, mocker, trust):
    """
    When the user accepts an unknown token and then chooses to trust it, the ECDSA key is recorded as a
    verifying-key and the ML-DSA key as an mldsa-verifying-key, so the save then loads without a prompt. If the user
    does not trust it, the save still loads, but nothing is recorded.
    """

    prompts = {"unknown": True, "trust": trust}
    asked = []

    def invoke(function, context, prompt):
        asked.append(prompt)
        return prompts[prompt]

    mocker.patch.object(renpy.exports, "invoke_in_new_context", invoke)
    mocker.patch.object(renpy.store, "layout", types.SimpleNamespace(yesno_prompt=None), create=True)
    mocker.patch.object(
        renpy.store, "gui", types.SimpleNamespace(UNKNOWN_TOKEN="unknown", TRUST_TOKEN="trust"), create=True
    )
    mocker.patch.object(renpy, "emscripten", False)

    ec_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    ml_sk = mldsakey.SigningKey.generate()
    ec_der = ec_sk.verifying_key.to_der()
    ml_der = ml_sk.verifying_key.to_der()
    signatures = sign_ecdsa(DATA, ec_sk.to_der()) + sign_mldsa_with(DATA, ml_sk)

    assert renpy.savetoken.check_load(DATA, signatures)
    assert asked == ["unknown", "trust"]

    keys_fn = os.path.join(renpy.savetoken.token_dir, "security_keys.txt")
    lines = [renpy.savetoken.decode_line(i) for i in read_key_lines(keys_fn)]

    assert (("verifying-key", ec_der, None) in lines) == trust
    assert (("mldsa-verifying-key", ml_der, None) in lines) == trust
    assert (ec_der in renpy.savetoken.verifying_keys) == trust
    assert (ml_der in renpy.savetoken.mldsa_verifying_keys) == trust

    asked.clear()

    # Once trusted, the save loads without a prompt, and otherwise the prompts come again.
    assert renpy.savetoken.check_load(DATA, signatures)
    assert asked == ([] if trust else ["unknown", "trust"])


@pytest.fixture
def prompts(tokens, mocker):
    """
    Replaces the yes/no prompts of check_load with ones that answer from the dictionary this returns, which maps
    "unknown" and "trust" to the answers. The prompts that were asked are appended to the list in its "asked" key.
    """

    answers = {"unknown": True, "trust": True, "asked": []}

    def invoke(function, context, prompt):
        answers["asked"].append(prompt)
        return answers[prompt]

    mocker.patch.object(renpy.exports, "invoke_in_new_context", invoke)
    mocker.patch.object(renpy.store, "layout", types.SimpleNamespace(yesno_prompt=None), create=True)
    mocker.patch.object(
        renpy.store, "gui", types.SimpleNamespace(UNKNOWN_TOKEN="unknown", TRUST_TOKEN="trust"), create=True
    )
    mocker.patch.object(renpy, "emscripten", False)

    return answers


def test_check_load_rejects_bad_signature_after_prompts(prompts):
    """
    A signature that does not match the data is rejected even when the user accepts the prompts, and its key is not
    recorded, so a damaged save can't add a key to the trusted set.
    """

    ml_sk = mldsakey.SigningKey.generate()
    ec_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    signatures = sign_mldsa_with(b"other data", ml_sk) + sign_ecdsa(b"other data", ec_sk.to_der())

    keys_fn = os.path.join(renpy.savetoken.token_dir, "security_keys.txt")
    keys_before = Path(keys_fn).read_bytes()

    assert not renpy.savetoken.check_load(DATA, signatures)

    assert prompts["asked"] == ["unknown"]
    assert Path(keys_fn).read_bytes() == keys_before
    assert ml_sk.verifying_key.to_der() not in renpy.savetoken.mldsa_verifying_keys
    assert ec_sk.verifying_key.to_der() not in renpy.savetoken.verifying_keys


def test_check_load_records_only_keys_with_valid_signatures(prompts):
    """
    When a save has a valid signature from one key and a bad one from another, only the key that signed the save is
    offered and recorded, and the save loads.
    """

    good = mldsakey.SigningKey.generate()
    bad = mldsakey.SigningKey.generate()
    signatures = sign_mldsa_with(b"other data", bad) + sign_mldsa_with(DATA, good)

    assert renpy.savetoken.check_load(DATA, signatures)

    assert prompts["asked"] == ["unknown", "trust"]
    assert good.verifying_key.to_der() in renpy.savetoken.mldsa_verifying_keys
    assert bad.verifying_key.to_der() not in renpy.savetoken.mldsa_verifying_keys


@pytest.mark.parametrize(("data", "loads"), [(DATA, True), (b"other data", False)])
def test_check_load_with_ecdsa_disabled_treats_ecdsa_save_as_unsigned(prompts, data, loads):
    """
    With config.save_token_ecdsa false, a save signed only with ECDSA prompts like an unsigned one, without offering to
    trust the ECDSA key, and loads once the user accepts, but an ECDSA signature that does not match the data is still
    rejected. Nothing is recorded in security_keys.txt.
    """

    renpy.config.save_token_ecdsa = False
    renpy.savetoken.finish_upgrade()

    keys_fn = os.path.join(renpy.savetoken.token_dir, "security_keys.txt")
    keys_before = Path(keys_fn).read_bytes()

    ec_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    signatures = sign_ecdsa(data, ec_sk.to_der())

    assert not renpy.savetoken.verify_data(DATA, signatures)
    assert renpy.savetoken.check_load(DATA, signatures) == loads

    assert prompts["asked"] == ["unknown"]
    assert Path(keys_fn).read_bytes() == keys_before
    assert ec_sk.verifying_key.to_der() not in renpy.savetoken.verifying_keys


def test_check_load_with_ecdsa_disabled_still_offers_mldsa_key(prompts):
    """
    With config.save_token_ecdsa false, a save with both kinds of signature offers only its ML-DSA key.
    """

    renpy.config.save_token_ecdsa = False
    renpy.savetoken.finish_upgrade()

    ec_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    ml_sk = mldsakey.SigningKey.generate()
    signatures = sign_ecdsa(DATA, ec_sk.to_der()) + sign_mldsa_with(DATA, ml_sk)

    assert renpy.savetoken.check_load(DATA, signatures)

    assert prompts["asked"] == ["unknown", "trust"]
    assert ml_sk.verifying_key.to_der() in renpy.savetoken.mldsa_verifying_keys
    assert ec_sk.verifying_key.to_der() not in renpy.savetoken.verifying_keys


# Appending to security_keys.txt.


def test_appended_keys_start_on_a_new_line(init_env):
    """
    When the existing last line of security_keys.txt has no newline, ML-DSA keys that are added start on a line of
    their own, so no line is damaged.
    """

    keys_fn = str(init_env / "security_keys.txt")
    ecdsa_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    old_line = renpy.savetoken.encode_line("signing-key", ecdsa_sk.to_der(), ecdsa_sk.verifying_key.to_der())

    Path(keys_fn).write_text(old_line.rstrip("\n"))

    # An ECDSA-only file gains an ML-DSA key.
    renpy.savetoken.init_tokens()

    other = mldsakey.SigningKey.generate().verifying_key.to_der()
    other_ecdsa = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p).verifying_key.to_der()

    Path(keys_fn).write_text(Path(keys_fn).read_text().rstrip("\n"))
    renpy.savetoken.add_verifying_keys([other_ecdsa], [other])

    lines = [renpy.savetoken.decode_line(i) for i in read_key_lines(keys_fn)]

    assert [i[0] for i in lines] == ["signing-key", "mldsa-signing-key", "verifying-key", "mldsa-verifying-key"]
    assert lines[0][1] == ecdsa_sk.to_der()
    assert lines[2][1] == other_ecdsa
    assert lines[3][1] == other

    renpy.savetoken.load_tokens(keys_fn)

    assert other in renpy.savetoken.mldsa_verifying_keys
    assert other_ecdsa in renpy.savetoken.verifying_keys


def test_create_mldsa_key_starts_on_a_new_line(init_env):
    """
    An ML-DSA key added to an ECDSA-only file whose last line has no newline is on a line of its own.
    """

    keys_fn = str(init_env / "security_keys.txt")
    ecdsa_sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)

    Path(keys_fn).write_text(
        renpy.savetoken.encode_line("signing-key", ecdsa_sk.to_der(), ecdsa_sk.verifying_key.to_der()).rstrip("\n")
    )

    renpy.savetoken.init_tokens()

    kinds = [renpy.savetoken.decode_line(i)[0] for i in read_key_lines(keys_fn)]

    assert kinds == ["signing-key", "mldsa-signing-key"]
    assert renpy.savetoken.signing_keys == [ecdsa_sk.to_der()]
    assert len(renpy.savetoken.mldsa_signing_keys) == 1


def test_add_verifying_keys_without_new_keys_does_not_touch_the_file(init_env, mocker):
    """
    Keys that are already trusted are not appended again, and the file isn't even opened when there is nothing to add.
    """

    renpy.savetoken.init_tokens()

    keys_fn = str(init_env / "security_keys.txt")
    before = Path(keys_fn).read_bytes()

    opener = mocker.patch.object(renpy.savetoken, "open_keys_for_append")

    renpy.savetoken.add_verifying_keys(renpy.savetoken.verifying_keys, renpy.savetoken.mldsa_verifying_keys)

    opener.assert_not_called()
    assert Path(keys_fn).read_bytes() == before


# Round trips through the real save and persistent code, with real keys.


@pytest.fixture
def real_location(tmp_path, mocker):
    """
    Points renpy.loadsave at a real FileLocation in a temporary directory, with a real Persistent object, and ends the
    upgrade period so that persistent data is checked strictly. Returns the directory.
    """

    directory = tmp_path / "game-saves"

    location = renpy.savelocation.MultiLocation()
    location.add(renpy.savelocation.FileLocation(str(directory)))

    mocker.patch.object(renpy.loadsave, "location", location)
    mocker.patch.object(renpy.savelocation, "scan_thread", None)
    mocker.patch.object(renpy.config, "save_persistent", True)
    mocker.patch.object(renpy.persistent, "should_save_persistent", True)
    mocker.patch.object(renpy.persistent, "pending_save", False)
    mocker.patch.object(renpy.persistent, "persistent_mtime", 0)
    mocker.patch.object(renpy, "emscripten", False)

    persistent = renpy.persistent.Persistent()
    persistent.score = 42
    mocker.patch.object(renpy.game, "persistent", persistent)

    # No prompt should be needed for data signed by this device.
    def no_prompt(*args):
        raise AssertionError("The player was asked about a save signed by this device.")

    mocker.patch.object(renpy.exports, "invoke_in_new_context", no_prompt)
    mocker.patch.object(renpy.store, "layout", types.SimpleNamespace(yesno_prompt=None), create=True)
    mocker.patch.object(
        renpy.store, "gui", types.SimpleNamespace(UNKNOWN_TOKEN="unknown", TRUST_TOKEN="trust"), create=True
    )

    renpy.savetoken.finish_upgrade()

    return directory


def get_kinds(signatures):
    """
    Returns the kinds of the lines of `signatures`.
    """

    return [renpy.savetoken.decode_line(i)[0] for i in signatures.splitlines()]


@pytest.mark.parametrize(
    ("ecdsa_sign", "kinds"), [(False, ["mldsa-signature"]), (True, ["signature", "mldsa-signature"])]
)
@pytest.mark.parametrize("accept_ecdsa", [True, False])
def test_save_round_trip(tokens, real_location, ecdsa_sign, kinds, accept_ecdsa):
    """
    A save written by SaveRecord through a FileLocation, then loaded from the location, is accepted by check_load
    without a prompt, with the signatures that config.save_token_ecdsa_sign asks for, and whether or not ECDSA
    signatures are accepted.
    """

    renpy.config.save_token_ecdsa_sign = ecdsa_sign
    renpy.config.save_token_ecdsa = accept_ecdsa

    log = b"the log of a real save"
    renpy.loadsave.location.save("1-1", renpy.loadsave.SaveRecord(None, "", "{}", log))

    loaded_log, signatures = renpy.loadsave.location.load("1-1")

    assert loaded_log == log
    assert get_kinds(signatures) == kinds
    assert renpy.savetoken.check_load(loaded_log, signatures)

    # A save that was changed after it was signed is not accepted without asking.
    with pytest.raises(AssertionError, match="was asked"):
        renpy.savetoken.check_load(b"tampered log", signatures)


@pytest.mark.parametrize("ecdsa_sign", [False, True])
@pytest.mark.parametrize("accept_ecdsa", [True, False])
def test_persistent_round_trip(tokens, real_location, ecdsa_sign, accept_ecdsa):
    """
    Persistent data saved through renpy.persistent to a FileLocation loads again, with its value, whatever
    config.save_token_ecdsa_sign and config.save_token_ecdsa are, since it always has an ML-DSA signature.
    """

    renpy.config.save_token_ecdsa_sign = ecdsa_sign
    renpy.config.save_token_ecdsa = accept_ecdsa

    renpy.persistent.save()

    loaded = renpy.persistent.load(str(real_location / "persistent"))

    assert loaded is not None
    assert loaded.score == 42


@pytest.mark.parametrize("accept_ecdsa", [True, False])
def test_persistent_with_only_an_ecdsa_signature(tokens, real_location, accept_ecdsa):
    """
    Persistent data signed only with ECDSA, as the versions of Ren'Py before ML-DSA support wrote it, loads when
    ECDSA signatures are accepted, and is not loaded when they are not.
    """

    import zlib

    data = renpy.persistent.dumps(renpy.game.persistent, bad_reduction_name="persistent")
    (real_location / "persistent").write_bytes(zlib.compress(data) + sign_ecdsa(data).encode("utf-8"))

    renpy.config.save_token_ecdsa = accept_ecdsa

    loaded = renpy.persistent.load(str(real_location / "persistent"))

    assert (loaded is not None) == accept_ecdsa
