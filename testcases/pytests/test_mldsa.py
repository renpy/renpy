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
Tests for the ML-DSA-65 signature wrapper in renpy.mldsa: key creation, signing and verifying digests, and the
rejection of keys and signatures of the wrong length.

The files in testcases/pytests/mldsa/ are known answers produced by a different implementation, the OpenSSL 3.5
command line, so these tests check Ren'Py against the standard and not against itself. With SEED set to the hex of
PRIVATE_KEY, these commands recreate them exactly::

    openssl genpkey -algorithm ML-DSA-65 -pkeyopt hexseed:$SEED -out sk.pem
    openssl pkey -in sk.pem -pubout -outform DER | tail -c 1952 > public_key.bin
    printf %s "Ren'Py ML-DSA known-answer test" | openssl dgst -sha256 -binary > digest.bin
    openssl pkeyutl -sign -rawin -inkey sk.pem -in digest.bin -pkeyopt deterministic:1 -out signature.bin
"""

import hashlib
import os
import pathlib

import pytest

from renpy import mldsa

FIXTURES = pathlib.Path(__file__).parent / "mldsa"

# The private key (seed) the known answers were made with.
PRIVATE_KEY = bytes(range(32))

# OpenSSL's public key for PRIVATE_KEY.
PUBLIC_KEY = (FIXTURES / "public_key.bin").read_bytes()

# The digest the known signature is of.
DIGEST = hashlib.sha256(b"Ren'Py ML-DSA known-answer test").digest()

# OpenSSL's deterministic signature of DIGEST, made with PRIVATE_KEY.
SIGNATURE = (FIXTURES / "signature.bin").read_bytes()


def test_public_key_matches_openssl():
    """The public key derived from a private key is the one OpenSSL derives from the same seed."""

    assert mldsa.get_public_key(PRIVATE_KEY) == PUBLIC_KEY


def test_verify_accepts_openssl_signature():
    """A signature OpenSSL made over a digest verifies against the matching public key and digest."""

    assert mldsa.verify(PUBLIC_KEY, DIGEST, SIGNATURE) is True


def test_verify_rejects_modified_signature():
    """A signature with one bit flipped does not verify."""

    modified = bytes([SIGNATURE[0] ^ 1]) + SIGNATURE[1:]

    assert mldsa.verify(PUBLIC_KEY, DIGEST, modified) is False


def test_verify_rejects_other_digest():
    """A signature does not verify against a digest other than the one that was signed."""

    other = hashlib.sha256(b"something else").digest()

    assert mldsa.verify(PUBLIC_KEY, other, SIGNATURE) is False


def test_verify_rejects_other_key():
    """A signature does not verify against the public key of a different key pair."""

    other = mldsa.get_public_key(bytes(range(1, 33)))

    assert mldsa.verify(other, DIGEST, SIGNATURE) is False


def test_sign_matches_openssl_deterministic_signature(mocker):
    """
    With all-zero randomness, sign produces exactly OpenSSL's deterministic signature.

    FIPS 204 defines deterministic signing as hedged signing with 32 zero bytes in place of the random ones, so
    patching os.urandom to return zeros makes the output comparable, byte for byte, with another implementation.
    This checks the expansion of the private key and the encoding of the digest as a message with an empty context.
    """

    mocker.patch("os.urandom", side_effect=bytes)

    assert mldsa.sign(PRIVATE_KEY, DIGEST) == SIGNATURE


def test_sign_is_randomized():
    """Two signatures of the same digest with the same key differ, and both verify."""

    first = mldsa.sign(PRIVATE_KEY, DIGEST)
    second = mldsa.sign(PRIVATE_KEY, DIGEST)

    assert first != second
    assert mldsa.verify(PUBLIC_KEY, DIGEST, first)
    assert mldsa.verify(PUBLIC_KEY, DIGEST, second)


def test_generated_key_signs_and_verifies():
    """A newly created key pair signs a digest that verifies with its public key, and not with another key's."""

    private_key = mldsa.generate_private_key()
    public_key = mldsa.get_public_key(private_key)
    signature = mldsa.sign(private_key, DIGEST)

    assert len(private_key) == mldsa.PRIVATE_KEY_BYTES
    assert len(public_key) == mldsa.PUBLIC_KEY_BYTES
    assert len(signature) == mldsa.SIGNATURE_BYTES
    assert mldsa.verify(public_key, DIGEST, signature)
    assert not mldsa.verify(PUBLIC_KEY, DIGEST, signature)


def test_generated_keys_differ():
    """Each call to generate_private_key gives a different key."""

    assert mldsa.generate_private_key() != mldsa.generate_private_key()


@pytest.mark.parametrize("digest", [b"", os.urandom(20), os.urandom(64), os.urandom(1000)], ids=[0, 20, 64, 1000])
def test_digest_of_any_length(digest: bytes):
    """Digests of any length, including empty, can be signed and verified, since the caller picks the hash."""

    signature = mldsa.sign(PRIVATE_KEY, digest)

    assert mldsa.verify(PUBLIC_KEY, digest, signature)
    assert not mldsa.verify(PUBLIC_KEY, digest + b"\0", signature)


@pytest.mark.parametrize("length", [0, 31, 33])
def test_private_key_of_wrong_length(length: int):
    """A private key that is not 32 bytes is rejected with ValueError by both functions that take one."""

    with pytest.raises(ValueError):
        mldsa.get_public_key(bytes(length))

    with pytest.raises(ValueError):
        mldsa.sign(bytes(length), DIGEST)


@pytest.mark.parametrize("length", [0, 1951, 1953])
def test_public_key_of_wrong_length(length: int):
    """A public key that is not 1952 bytes is rejected with ValueError, instead of being read past its end."""

    with pytest.raises(ValueError):
        mldsa.verify(PUBLIC_KEY[:length].ljust(length, b"\0"), DIGEST, SIGNATURE)


@pytest.mark.parametrize("length", [0, 3308, 3310])
def test_signature_of_wrong_length(length: int):
    """A signature that is not 3309 bytes is rejected with ValueError, instead of being read past its end."""

    with pytest.raises(ValueError):
        mldsa.verify(PUBLIC_KEY, DIGEST, SIGNATURE[:length].ljust(length, b"\0"))


def test_none_is_rejected():
    """Passing None for a key, digest, or signature raises TypeError, instead of crashing."""

    with pytest.raises(TypeError):
        mldsa.get_public_key(None)

    with pytest.raises(TypeError):
        mldsa.sign(PRIVATE_KEY, None)

    with pytest.raises(TypeError):
        mldsa.verify(PUBLIC_KEY, DIGEST, None)


@pytest.mark.parametrize(("seed_length", "expanded_length"), [(31, 4032), (33, 4032), (32, 4031), (32, 4033), (0, 0)])
def test_expanded_key_matches_wrong_lengths(seed_length: int, expanded_length: int):
    """A seed that is not 32 bytes, or an expanded key that is not 4032 bytes, is rejected with ValueError."""

    with pytest.raises(ValueError):
        mldsa.expanded_key_matches(bytes(seed_length), bytes(expanded_length))


def test_expanded_key_matches_none_is_rejected():
    """Passing None for the seed or the expanded key raises TypeError, instead of crashing."""

    with pytest.raises(TypeError):
        mldsa.expanded_key_matches(None, bytes(4032))

    with pytest.raises(TypeError):
        mldsa.expanded_key_matches(PRIVATE_KEY, None)


def test_expanded_key_matches_rejects_wrong_key():
    """An expanded key of the right length that is not the seed's expansion does not match. The positive case, with
    OpenSSL's expanded key, is covered in test_mldsakey."""

    assert mldsa.expanded_key_matches(PRIVATE_KEY, bytes(4032)) is False
