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
Tests for renpy.mldsakey: ML-DSA-65 signing and verifying keys with the RFC 9881 DER and PEM encodings, and
verifying_key_from_der, which picks the key class from a public key's algorithm.

The files in testcases/pytests/mldsa/ named below are known answers produced by a different implementation, the
OpenSSL 3.5 command line, so the encoding tests check Ren'Py against OpenSSL and not against itself. With SEED set to
the hex of SEED (the bytes 0 through 31), these commands recreate them exactly, where the string printf writes is the
MESSAGE constant below::

    openssl genpkey -algorithm ML-DSA-65 -pkeyopt hexseed:$SEED -provparam ml-dsa.output_formats=seed-only \
        -out private_seed.pem
    openssl genpkey -algorithm ML-DSA-65 -pkeyopt hexseed:$SEED -provparam ml-dsa.output_formats=seed-priv \
        -out private_both.pem
    openssl pkey -in private_seed.pem -pubout -out public.pem
    printf %s "Ren'Py ML-DSA key encoding test" > message.bin
    openssl dgst -sha512 -binary message.bin > message_digest.bin
    openssl pkeyutl -sign -rawin -inkey private_seed.pem -in message_digest.bin -pkeyopt deterministic:1 \
        -out sha512_signature.bin

private_seed.pem holds only the seed, and private_both.pem holds the seed and the expanded key. The reverse
direction, OpenSSL verifying a signature made by SigningKey.sign, was checked by hand with ``openssl pkeyutl
-verify -pubin -inkey public.pem -rawin -in message_digest.bin -sigfile <signature>``.
"""

import base64
import pathlib

import pytest

from renpy import ecsign, mldsa, mldsakey
from renpy.ecsign import _der_decode_sequence, _der_parse_sequence, _der_tlv

FIXTURES = pathlib.Path(__file__).parent / "mldsa"

# The seed OpenSSL made the fixtures from.
SEED = bytes(range(32))

# The message that sha512_signature.bin is a signature of the SHA-512 digest of.
MESSAGE = b"Ren'Py ML-DSA key encoding test"

# OpenSSL's PEM files and the DER they contain.
PRIVATE_SEED_PEM = (FIXTURES / "private_seed.pem").read_bytes()
PRIVATE_BOTH_PEM = (FIXTURES / "private_both.pem").read_bytes()
PUBLIC_PEM = (FIXTURES / "public.pem").read_bytes()


def pem_to_der(pem: bytes) -> bytes:
    """Returns the DER inside a PEM file, decoded without using the code under test."""

    lines = pem.decode("ascii").splitlines()
    return base64.b64decode("".join(lines[1:-1]), validate=True)


PRIVATE_SEED_DER = pem_to_der(PRIVATE_SEED_PEM)
PRIVATE_BOTH_DER = pem_to_der(PRIVATE_BOTH_PEM)
PUBLIC_DER = pem_to_der(PUBLIC_PEM)

# OpenSSL's deterministic signature of the SHA-512 digest of MESSAGE.
SIGNATURE = (FIXTURES / "sha512_signature.bin").read_bytes()

# The raw public key for SEED, from the independently made known answers of test_mldsa.
PUBLIC_KEY = (FIXTURES / "public_key.bin").read_bytes()

OID = mldsakey.OID_ML_DSA_65
ALGORITHM = _der_tlv(0x30, _der_tlv(0x06, OID))


def private_der(
    private_key: bytes, algorithm: bytes = ALGORITHM, version: bytes = b"\x00", trailer: bytes = b""
) -> bytes:
    """
    Returns a PKCS#8 PrivateKeyInfo around the contents of its privateKey OCTET STRING, followed by `trailer`, the DER
    of any optional OneAsymmetricKey fields.
    """

    return _der_tlv(0x30, _der_tlv(0x02, version) + algorithm + _der_tlv(0x04, private_key) + trailer)


def public_der(public_key: bytes, algorithm: bytes = ALGORITHM, unused_bits: bytes = b"\x00") -> bytes:
    """Returns a SubjectPublicKeyInfo around a public key."""

    return _der_tlv(0x30, algorithm + _der_tlv(0x03, unused_bits + public_key))


def both_form(expanded_key: bytes, seed: bytes = SEED) -> bytes:
    """Returns the contents of a privateKey OCTET STRING in the RFC 9881 seed-and-expandedKey form."""

    return _der_tlv(0x30, _der_tlv(0x04, seed) + _der_tlv(0x04, expanded_key))


# The expanded key OpenSSL derived from SEED.
EXPANDED_KEY = _der_parse_sequence(_der_parse_sequence(_der_decode_sequence(PRIVATE_BOTH_DER)[2][1])[0][1])[1][1]

# A DER attributes field, [0] IMPLICIT SET OF Attribute, holding one attribute (an OID and an empty SET).
ATTRIBUTES = _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a03")) + _der_tlv(0x31, b"")))

# Two attributes, each with values in its SET.
FULL_ATTRIBUTES = _der_tlv(
    0xA0,
    _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a03")) + _der_tlv(0x31, _der_tlv(0x0C, b"name")))
    + _der_tlv(
        0x30, _der_tlv(0x06, bytes.fromhex("2a04")) + _der_tlv(0x31, _der_tlv(0x02, b"\x01") + _der_tlv(0x05, b""))
    ),
)

# The SEED-derived public key as the [1] IMPLICIT BIT STRING of a version 1 OneAsymmetricKey.
PUBLIC_FIELD = _der_tlv(0x81, b"\x00" + PUBLIC_KEY)


class Bytes(bytes):
    """A subclass of bytes, which the compiled renpy.mldsa does not accept directly."""


@pytest.fixture(scope="module")
def signing_key() -> mldsakey.SigningKey:
    """A freshly generated key, shared by the tests that do not need a particular one."""

    return mldsakey.SigningKey.generate()


# Signing and verifying


def test_generate_makes_distinct_valid_keys(signing_key):
    """Generated keys have the FIPS 204 sizes, and each call makes a different key."""

    other = mldsakey.SigningKey.generate()

    assert len(signing_key.to_string()) == mldsa.PRIVATE_KEY_BYTES
    assert len(signing_key.verifying_key.to_string()) == mldsa.PUBLIC_KEY_BYTES
    assert signing_key.to_string() != other.to_string()


def test_sign_and_verify(signing_key):
    """A signature verifies against the matching verifying key and the signed data."""

    signature = signing_key.sign(b"some data")

    assert len(signature) == mldsa.SIGNATURE_BYTES
    assert signing_key.verifying_key.verify(signature, b"some data") is True


def test_sign_and_verify_empty_and_large_data(signing_key):
    """Empty data and data far larger than a digest can be signed and verified."""

    for data in (b"", b"x" * 1_000_000):
        assert signing_key.verifying_key.verify(signing_key.sign(data), data) is True


def test_verify_rejects_other_data(signing_key):
    """A signature does not verify against data other than what was signed."""

    signature = signing_key.sign(b"some data")

    assert signing_key.verifying_key.verify(signature, b"some datb") is False


def test_verify_rejects_tampered_signature(signing_key):
    """A signature with one bit flipped does not verify."""

    signature = signing_key.sign(b"some data")
    tampered = signature[:100] + bytes([signature[100] ^ 1]) + signature[101:]

    assert signing_key.verifying_key.verify(tampered, b"some data") is False


def test_verify_rejects_other_key(signing_key):
    """A signature does not verify against another key's verifying key."""

    other = mldsakey.SigningKey.generate()

    assert other.verifying_key.verify(signing_key.sign(b"some data"), b"some data") is False


@pytest.mark.parametrize(
    "signature",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"\x00" * (mldsa.SIGNATURE_BYTES - 1), id="short"),
        pytest.param(b"\x00" * (mldsa.SIGNATURE_BYTES + 1), id="long"),
        pytest.param(b"\x00" * mldsa.SIGNATURE_BYTES, id="zeros"),
        pytest.param(None, id="none"),
        pytest.param("a string", id="str"),
        pytest.param(bytearray(mldsa.SIGNATURE_BYTES), id="bytearray"),
        pytest.param(Bytes(mldsa.SIGNATURE_BYTES), id="bytes-subclass-zeros"),
    ],
)
def test_verify_returns_false_for_unusable_signature(signing_key, signature):
    """Signatures of the wrong length or type are reported as not verifying, and never raise."""

    assert signing_key.verifying_key.verify(signature, b"some data") is False


def test_verify_returns_false_for_non_bytes_data(signing_key):
    """Data that is not bytes is reported as not verifying, and never raises."""

    signature = signing_key.sign(b"some data")

    assert signing_key.verifying_key.verify(signature, "some data") is False
    assert signing_key.verifying_key.verify(signature, None) is False


def test_verify_accepts_bytes_subclasses(signing_key):
    """A signature or data that is an instance of a bytes subclass verifies like the bytes it holds, without raising."""

    signature = signing_key.sign(b"some data")
    verifier = signing_key.verifying_key

    assert verifier.verify(Bytes(signature), b"some data") is True
    assert verifier.verify(signature, Bytes(b"some data")) is True
    assert verifier.verify(Bytes(signature), Bytes(b"some datb")) is False


def test_sign_accepts_bytes_subclass(signing_key):
    """Data that is an instance of a bytes subclass is signed as the bytes it holds."""

    assert signing_key.verifying_key.verify(signing_key.sign(Bytes(b"some data")), b"some data") is True


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(bytearray(b"some data"), id="bytearray"),
        pytest.param(memoryview(b"some data"), id="memoryview"),
        pytest.param("some data", id="str"),
        pytest.param(None, id="none"),
    ],
)
def test_sign_rejects_non_bytes(signing_key, data):
    """Data that is not bytes is rejected with TypeError, as verify rejects it, instead of being signed."""

    with pytest.raises(TypeError):
        signing_key.sign(data)


# Keys and their encodings


def test_keys_accept_bytes_subclasses(signing_key):
    """Seeds and public keys that are instances of a bytes subclass make keys that sign and verify without raising."""

    key = mldsakey.SigningKey(Bytes(signing_key.to_string()))
    verifier = mldsakey.VerifyingKey(Bytes(signing_key.verifying_key.to_string()))

    assert verifier.verify(key.sign(b"some data"), b"some data") is True
    assert type(key.to_string()) is bytes
    assert type(verifier.to_string()) is bytes


@pytest.mark.parametrize("value", [bytearray(32), memoryview(bytes(32)), "a" * 32, None])
def test_signing_key_rejects_non_bytes_seed(value):
    """A seed that is not bytes is rejected with TypeError."""

    with pytest.raises(TypeError):
        mldsakey.SigningKey(value)


def test_string_round_trip(signing_key):
    """Keys survive a round trip through their raw FIPS 204 byte strings."""

    loaded = mldsakey.SigningKey.from_string(signing_key.to_string())
    verifier = mldsakey.VerifyingKey.from_string(signing_key.verifying_key.to_string())

    assert loaded.to_string() == signing_key.to_string()
    assert verifier.to_string() == signing_key.verifying_key.to_string()
    assert verifier.verify(loaded.sign(b"data"), b"data") is True


@pytest.mark.parametrize("length", [0, 31, 33, 64])
def test_signing_key_rejects_wrong_seed_length(length):
    """A seed that is not 32 bytes is rejected."""

    with pytest.raises(ValueError):
        mldsakey.SigningKey(bytes(length))


@pytest.mark.parametrize("length", [0, 1951, 1953])
def test_verifying_key_rejects_wrong_public_key_length(length):
    """A public key that is not 1952 bytes is rejected."""

    with pytest.raises(ValueError):
        mldsakey.VerifyingKey(bytes(length))


def test_der_round_trip(signing_key):
    """DER encodings load back to the same keys."""

    loaded = mldsakey.SigningKey.from_der(signing_key.to_der())
    verifier = mldsakey.VerifyingKey.from_der(signing_key.verifying_key.to_der())

    assert loaded.to_string() == signing_key.to_string()
    assert loaded.verifying_key.to_string() == signing_key.verifying_key.to_string()
    assert verifier.to_string() == signing_key.verifying_key.to_string()


def test_pem_round_trip(signing_key):
    """PEM encodings use the PRIVATE KEY and PUBLIC KEY labels, and load back to the same keys."""

    private_pem = signing_key.to_pem()
    public_pem = signing_key.verifying_key.to_pem()

    assert private_pem.startswith(b"-----BEGIN PRIVATE KEY-----\n")
    assert private_pem.endswith(b"-----END PRIVATE KEY-----\n")
    assert public_pem.startswith(b"-----BEGIN PUBLIC KEY-----\n")
    assert public_pem.endswith(b"-----END PUBLIC KEY-----\n")

    assert mldsakey.SigningKey.from_pem(private_pem).to_string() == signing_key.to_string()
    assert mldsakey.VerifyingKey.from_pem(public_pem).to_string() == signing_key.verifying_key.to_string()
    assert mldsakey.SigningKey.from_pem(private_pem.decode("ascii")).to_string() == signing_key.to_string()


def test_parses_openssl_seed_only_private_key():
    """OpenSSL's seed-only PKCS#8 private key loads with the seed and public key OpenSSL derived."""

    key = mldsakey.SigningKey.from_pem(PRIVATE_SEED_PEM)

    assert key.to_string() == SEED
    assert key.verifying_key.to_string() == PUBLIC_KEY


def test_parses_openssl_seed_and_expanded_private_key():
    """OpenSSL's PKCS#8 private key with both the seed and the expanded key loads using the seed."""

    key = mldsakey.SigningKey.from_der(PRIVATE_BOTH_DER)

    assert key.to_string() == SEED
    assert key.verifying_key.to_string() == PUBLIC_KEY


def test_parses_openssl_public_key():
    """OpenSSL's SubjectPublicKeyInfo loads as the public key OpenSSL derived."""

    assert mldsakey.VerifyingKey.from_pem(PUBLIC_PEM).to_string() == PUBLIC_KEY


def test_private_key_encoding_matches_openssl():
    """Encoding a private key gives OpenSSL's seed-only DER and PEM, byte for byte."""

    key = mldsakey.SigningKey(SEED)

    assert key.to_der() == PRIVATE_SEED_DER
    assert key.to_pem() == PRIVATE_SEED_PEM


def test_public_key_encoding_matches_openssl():
    """Encoding a public key gives OpenSSL's SubjectPublicKeyInfo DER and PEM, byte for byte."""

    key = mldsakey.SigningKey(SEED).verifying_key

    assert key.to_der() == PUBLIC_DER
    assert key.to_pem() == PUBLIC_PEM


def test_verifies_openssl_signature():
    """A signature OpenSSL made over the SHA-512 digest of the message verifies with the public key."""

    assert mldsakey.VerifyingKey.from_pem(PUBLIC_PEM).verify(SIGNATURE, MESSAGE) is True
    assert mldsakey.VerifyingKey.from_pem(PUBLIC_PEM).verify(SIGNATURE, MESSAGE + b"x") is False


@pytest.mark.parametrize(
    "der",
    [
        pytest.param(PRIVATE_SEED_DER + b"\x00", id="trailing-data"),
        pytest.param(PRIVATE_SEED_DER[:-1], id="truncated"),
        pytest.param(b"", id="empty"),
        pytest.param(private_der(_der_tlv(0x80, SEED), version=b"\x02"), id="version-2"),
        pytest.param(private_der(_der_tlv(0x80, SEED), version=b"\x00\x00"), id="non-canonical-version"),
        pytest.param(
            private_der(_der_tlv(0x80, SEED), algorithm=_der_tlv(0x30, _der_tlv(0x06, OID[:-1] + b"\x13"))),
            id="ml-dsa-87-oid",
        ),
        pytest.param(
            private_der(_der_tlv(0x80, SEED), algorithm=_der_tlv(0x30, _der_tlv(0x06, OID) + _der_tlv(0x05, b""))),
            id="null-parameters",
        ),
        pytest.param(private_der(_der_tlv(0x80, SEED), algorithm=_der_tlv(0x30, b"")), id="empty-algorithm"),
        pytest.param(private_der(_der_tlv(0x80, SEED[:-1])), id="short-seed"),
        pytest.param(private_der(_der_tlv(0x80, SEED + b"\x00")), id="long-seed"),
        pytest.param(private_der(_der_tlv(0x80, SEED) + _der_tlv(0x80, SEED)), id="two-choices"),
        pytest.param(private_der(_der_tlv(0x04, bytes(4032))), id="expanded-key-only"),
        pytest.param(
            private_der(_der_tlv(0x30, _der_tlv(0x04, SEED) + _der_tlv(0x04, bytes(4031)))), id="both-short-expanded"
        ),
        pytest.param(
            private_der(_der_tlv(0x30, _der_tlv(0x04, SEED[:-1]) + _der_tlv(0x04, bytes(4032)))), id="both-short-seed"
        ),
        pytest.param(private_der(_der_tlv(0x30, _der_tlv(0x04, SEED))), id="both-without-expanded"),
        pytest.param(private_der(_der_tlv(0x81, SEED)), id="wrong-choice-tag"),
        pytest.param(PUBLIC_DER, id="public-key"),
    ],
)
def test_signing_key_from_der_rejects(der):
    """Private keys that are malformed, of another algorithm, or without a usable seed are rejected."""

    with pytest.raises(ValueError):
        mldsakey.SigningKey.from_der(der)


@pytest.mark.parametrize("index", [0, 1000, len(EXPANDED_KEY) - 1])
def test_signing_key_from_der_rejects_mismatched_expanded_key(index):
    """A seed-and-expanded-key private key whose expanded key is not the one the seed expands to is rejected, as
    OpenSSL rejects it, wherever the difference is."""

    wrong = bytearray(EXPANDED_KEY)
    wrong[index] ^= 1

    with pytest.raises(ValueError):
        mldsakey.SigningKey.from_der(private_der(both_form(bytes(wrong))))

    # The unmodified expanded key is accepted, so the rejection above is because of the flipped bit.
    assert mldsakey.SigningKey.from_der(private_der(both_form(EXPANDED_KEY))).to_string() == SEED


def test_signing_key_from_der_rejects_expanded_key_of_other_seed():
    """An expanded key made from a different seed than the one stored beside it is rejected."""

    with pytest.raises(ValueError):
        mldsakey.SigningKey.from_der(private_der(both_form(EXPANDED_KEY, seed=bytes(32))))


# RFC 5958 OneAsymmetricKey fields: version 1, attributes, and an embedded public key


@pytest.mark.parametrize(
    ("version", "trailer"),
    [
        pytest.param(b"\x00", ATTRIBUTES, id="v0-attributes"),
        pytest.param(b"\x01", ATTRIBUTES, id="v1-attributes"),
        pytest.param(b"\x01", b"", id="v1-bare"),
        pytest.param(b"\x01", PUBLIC_FIELD, id="v1-public-key"),
        pytest.param(b"\x01", ATTRIBUTES + PUBLIC_FIELD, id="v1-attributes-and-public-key"),
        pytest.param(b"\x01", _der_tlv(0xA0, b""), id="v1-empty-attributes"),
        pytest.param(b"\x00", FULL_ATTRIBUTES, id="v0-attributes-with-values"),
    ],
)
def test_signing_key_from_der_accepts_optional_fields(version, trailer):
    """Attributes and a matching embedded public key, which RFC 9881 permits, are accepted and the seed is used."""

    key = mldsakey.SigningKey.from_der(private_der(_der_tlv(0x80, SEED), version=version, trailer=trailer))

    assert key.to_string() == SEED
    assert key.verifying_key.to_string() == PUBLIC_KEY


def test_signing_key_from_der_accepts_optional_fields_with_expanded_key():
    """The optional fields are accepted after the seed-and-expanded-key form too."""

    der = private_der(both_form(EXPANDED_KEY), version=b"\x01", trailer=ATTRIBUTES + PUBLIC_FIELD)

    assert mldsakey.SigningKey.from_der(der).to_string() == SEED


def test_to_der_stays_seed_only_version_0():
    """Keys are written in the seed-only version 0 form, even when loaded from a version 1 encoding with fields."""

    der = private_der(_der_tlv(0x80, SEED), version=b"\x01", trailer=ATTRIBUTES + PUBLIC_FIELD)

    assert mldsakey.SigningKey.from_der(der).to_der() == PRIVATE_SEED_DER


@pytest.mark.parametrize(
    ("version", "trailer"),
    [
        pytest.param(b"\x01", _der_tlv(0x81, b"\x00" + bytes(1952)), id="v1-mismatched-public-key"),
        pytest.param(
            b"\x01", _der_tlv(0x81, b"\x00" + PUBLIC_KEY[:-1] + bytes([PUBLIC_KEY[-1] ^ 1])), id="v1-one-bit-off"
        ),
        pytest.param(b"\x01", _der_tlv(0x81, b"\x01" + PUBLIC_KEY), id="v1-unused-bits"),
        pytest.param(b"\x01", _der_tlv(0x81, PUBLIC_KEY), id="v1-no-unused-bits-byte"),
        pytest.param(b"\x01", _der_tlv(0x81, b""), id="v1-empty-public-key"),
        pytest.param(b"\x01", _der_tlv(0xA1, b"\x00" + PUBLIC_KEY), id="v1-constructed-public-key-tag"),
        pytest.param(b"\x00", PUBLIC_FIELD, id="v0-public-key"),
        pytest.param(b"\x00", ATTRIBUTES + PUBLIC_FIELD, id="v0-attributes-and-public-key"),
        pytest.param(b"\x01", PUBLIC_FIELD + ATTRIBUTES, id="out-of-order"),
        pytest.param(b"\x01", ATTRIBUTES + ATTRIBUTES, id="duplicate-attributes"),
        pytest.param(b"\x01", PUBLIC_FIELD + PUBLIC_FIELD, id="duplicate-public-key"),
        pytest.param(b"\x01", _der_tlv(0xA0, b"\x30\x05"), id="malformed-attributes"),
        pytest.param(b"\x01", _der_tlv(0xA0, _der_tlv(0x04, b"abc")), id="attributes-octet-string-element"),
        pytest.param(b"\x01", _der_tlv(0xA0, _der_tlv(0x05, b"")), id="attributes-null-element"),
        pytest.param(b"\x01", _der_tlv(0xA0, _der_tlv(0x30, b"\x02\x05")), id="attributes-truncated-attribute"),
        pytest.param(b"\x01", _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x31, b""))), id="attribute-missing-oid"),
        pytest.param(
            b"\x01", _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a03")))), id="attribute-missing-set"
        ),
        pytest.param(
            b"\x01", _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x06, b"") + _der_tlv(0x31, b""))), id="attribute-empty-oid"
        ),
        pytest.param(
            b"\x01",
            _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a03")) + _der_tlv(0x04, b""))),
            id="attribute-value-not-set",
        ),
        pytest.param(
            b"\x01",
            _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a03")) + _der_tlv(0x31, b"\x30\x05"))),
            id="attribute-malformed-set",
        ),
        pytest.param(
            b"\x01",
            _der_tlv(0xA0, _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a03")) + _der_tlv(0x31, b"") + b"\x05\x00")),
            id="attribute-extra-element",
        ),
        pytest.param(b"\x01", ATTRIBUTES[:-1], id="truncated-attributes"),
        pytest.param(b"\x01", _der_tlv(0x82, b"\x00"), id="unknown-field"),
        pytest.param(b"\x01", _der_tlv(0x04, b"\x00"), id="trailing-octet-string"),
        pytest.param(b"\x01", PUBLIC_FIELD + b"\x00", id="trailing-byte"),
    ],
)
def test_signing_key_from_der_rejects_bad_optional_fields(version, trailer):
    """Optional fields that are out of order, repeated, malformed, unknown, not allowed for the version, or not the
    public key of the seed are rejected."""

    with pytest.raises(ValueError):
        mldsakey.SigningKey.from_der(private_der(_der_tlv(0x80, SEED), version=version, trailer=trailer))


@pytest.mark.parametrize(
    "der",
    [
        pytest.param(PUBLIC_DER + b"\x00", id="trailing-data"),
        pytest.param(PUBLIC_DER[:-1], id="truncated"),
        pytest.param(b"", id="empty"),
        pytest.param(
            public_der(PUBLIC_KEY, algorithm=_der_tlv(0x30, _der_tlv(0x06, OID[:-1] + b"\x13"))), id="ml-dsa-87-oid"
        ),
        pytest.param(
            public_der(PUBLIC_KEY, algorithm=_der_tlv(0x30, _der_tlv(0x06, OID) + _der_tlv(0x05, b""))),
            id="null-parameters",
        ),
        pytest.param(public_der(PUBLIC_KEY, unused_bits=b"\x01"), id="unused-bits"),
        pytest.param(public_der(PUBLIC_KEY[:-1]), id="short-key"),
        pytest.param(public_der(PUBLIC_KEY + b"\x00"), id="long-key"),
        pytest.param(public_der(b""), id="empty-key"),
        pytest.param(PRIVATE_SEED_DER, id="private-key"),
    ],
)
def test_verifying_key_from_der_rejects(der):
    """Public keys that are malformed, of another algorithm, or the wrong size are rejected."""

    with pytest.raises(ValueError):
        mldsakey.VerifyingKey.from_der(der)


def test_der_loaders_require_bytes():
    """DER given as anything but bytes is rejected with TypeError rather than parsed."""

    for loader in (mldsakey.SigningKey.from_der, mldsakey.VerifyingKey.from_der, mldsakey.verifying_key_from_der):
        with pytest.raises(TypeError):
            loader(bytearray(PUBLIC_DER))

        with pytest.raises(TypeError):
            loader("string")


class SubclassIndexBytes(bytes):
    """A bytes subclass whose slices and items are also instances of the subclass, as when a library wraps bytes."""

    def __getitem__(self, index):
        result = super().__getitem__(index)

        if isinstance(result, bytes):
            return SubclassIndexBytes(result)

        return result


@pytest.mark.parametrize("der", [PRIVATE_BOTH_DER, PRIVATE_SEED_DER])
def test_signing_key_from_der_accepts_bytes_subclass(der):
    """A bytes subclass is normalized before parsing, so its overridden indexing does not reach the parser."""

    assert mldsakey.SigningKey.from_der(SubclassIndexBytes(der)).to_string() == SEED


def test_verifying_key_from_der_accepts_bytes_subclass():
    """Public keys load from a bytes subclass, through both VerifyingKey and verifying_key_from_der."""

    der = SubclassIndexBytes(PUBLIC_DER)

    assert mldsakey.VerifyingKey.from_der(der).to_string() == PUBLIC_KEY
    assert mldsakey.verifying_key_from_der(der).to_string() == PUBLIC_KEY

    ec_der = SubclassIndexBytes(ecsign.SigningKey.generate().verifying_key.to_der())

    assert mldsakey.verifying_key_from_der(ec_der).to_der() == bytes(ec_der)


def test_from_pem_rejects_wrong_label():
    """A key PEM with the other kind of key's label is rejected."""

    with pytest.raises(ValueError):
        mldsakey.SigningKey.from_pem(PUBLIC_PEM)

    with pytest.raises(ValueError):
        mldsakey.VerifyingKey.from_pem(PRIVATE_SEED_PEM)

    with pytest.raises(ValueError):
        mldsakey.VerifyingKey.from_pem(PUBLIC_PEM.replace(b"PUBLIC KEY", b"EC PRIVATE KEY"))


# verifying_key_from_der, which dispatches on the algorithm


def test_verifying_key_from_der_returns_mldsa_key():
    """An ML-DSA-65 public key gives an mldsakey.VerifyingKey."""

    key = mldsakey.verifying_key_from_der(PUBLIC_DER)

    assert isinstance(key, mldsakey.VerifyingKey)
    assert key.to_string() == PUBLIC_KEY


@pytest.mark.parametrize("curve", [ecsign.NIST256p, ecsign.SECP256k1], ids=lambda curve: curve.name)
def test_verifying_key_from_der_returns_ecdsa_key(curve):
    """An elliptic curve public key gives an ecsign.VerifyingKey that verifies that key's signatures."""

    signing_key = ecsign.SigningKey.generate(curve=curve)
    key = mldsakey.verifying_key_from_der(signing_key.verifying_key.to_der())

    assert isinstance(key, ecsign.VerifyingKey)
    assert key.curve is curve
    assert key.verify(signing_key.sign(b"data"), b"data") is True


@pytest.mark.parametrize(
    "der",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"garbage", id="garbage"),
        pytest.param(b"\x30\x00", id="empty-sequence"),
        pytest.param(
            public_der(PUBLIC_KEY, algorithm=_der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2b6570")))), id="ed25519"
        ),
        pytest.param(public_der(PUBLIC_KEY, algorithm=_der_tlv(0x30, b"")), id="no-algorithm-oid"),
        pytest.param(PUBLIC_DER[:-1], id="truncated-mldsa"),
        pytest.param(PUBLIC_DER + b"\x00", id="trailing-data"),
        pytest.param(PRIVATE_SEED_DER, id="private-key"),
    ],
)
def test_verifying_key_from_der_rejects_unknown(der):
    """DER that is malformed, or names an algorithm other than ML-DSA-65 and EC keys, is rejected."""

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(der)


def ec_spki(algorithm_der: bytes, subject_public_key: bytes) -> bytes:
    """Returns an SPKI whose algorithm is the given AlgorithmIdentifier, and whose key is the given BIT STRING."""

    return _der_tlv(0x30, algorithm_der + subject_public_key)


EC_ALGORITHM = _der_tlv(
    0x30, _der_tlv(0x06, bytes.fromhex("2a8648ce3d0201")) + _der_tlv(0x06, bytes.fromhex("2a8648ce3d030107"))
)


def test_verifying_key_from_der_ec_key_matches_ecsign():
    """The elliptic curve key it returns is the one ecsign loads from the same SPKI, with the same default hash."""

    der = ecsign.SigningKey.generate().verifying_key.to_der()

    key = mldsakey.verifying_key_from_der(der)
    expected = ecsign.VerifyingKey.from_der(der)

    assert key.curve is expected.curve
    assert key.pubkey == expected.pubkey
    assert key.default_hashfunc is expected.default_hashfunc
    assert key.to_der() == der


def make_ec_der_that_is_a_raw_point() -> bytes:
    """
    Returns a 64-byte SEQUENCE that names id-ecPublicKey on P-256, has a malformed BIT STRING, and whose 64 bytes read
    as a raw (x, y) point are a valid point on the curve. The first 25 bytes (the SEQUENCE and AlgorithmIdentifier
    headers) and the BIT STRING header fix the first 26 bytes of x. The remaining 6 bytes of x are searched for one
    with a y, which can be any 32 bytes, and y is found by a square root, as the P-256 prime is 3 mod 4.
    """

    curve = ecsign.NIST256p
    prefix = _der_tlv(0x30, b"\x00" * 62)[:2] + EC_ALGORITHM + b"\x03\x27\x00"

    # The BIT STRING holds a zero unused-bits byte, so the prefix is the whole of the first 26 bytes of x.
    assert len(prefix) == 26

    for counter in range(1000):
        x = int.from_bytes(prefix + counter.to_bytes(6, "big"), "big")
        y_squared = (x**3 + curve.a * x + curve.b) % curve.p
        y = pow(y_squared, (curve.p + 1) // 4, curve.p)

        if y * y % curve.p == y_squared and x < curve.p:
            der = prefix + counter.to_bytes(6, "big") + y.to_bytes(32, "big")
            assert len(der) == 64
            return der

    raise AssertionError("no point found")


def test_verifying_key_from_der_ec_never_reads_raw_point():
    """A 64-byte SEQUENCE that is also a valid raw P-256 point is rejected, because its BIT STRING is malformed.
    ecsign.VerifyingKey.from_der takes any 64-byte input as a raw point before parsing it as DER, so loading this
    through it is the bug that verifying_key_from_der must not have."""

    der = make_ec_der_that_is_a_raw_point()

    # Confirms that the input is the trap it is meant to be.
    assert ecsign.VerifyingKey.from_der(der).curve is ecsign.NIST256p

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(der)


def test_verifying_key_from_der_ec_rejects_65_byte_malformed_der():
    """A 65-byte SEQUENCE naming id-ecPublicKey with a malformed BIT STRING is rejected."""

    der = _der_tlv(0x30, EC_ALGORITHM + _der_tlv(0x03, b"\x00" + bytes(39)))

    assert len(der) == 65

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(der)


def test_verifying_key_from_der_ec_requires_bit_string():
    """The elliptic curve branch decodes strictly as an SPKI, so a valid algorithm followed by an OCTET STRING holding
    the point is rejected."""

    key = ecsign.SigningKey.generate().verifying_key
    der = ec_spki(EC_ALGORITHM, _der_tlv(0x04, b"\x00\x04" + key.to_string()))

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(der)

    # The same SPKI with a BIT STRING loads, so only the tag was wrong.
    good = ec_spki(EC_ALGORITHM, _der_tlv(0x03, b"\x00\x04" + key.to_string()))

    assert mldsakey.verifying_key_from_der(good).pubkey == key.pubkey


def test_verifying_key_from_der_ec_rejects_raw_point_in_bit_string():
    """The BIT STRING must hold an uncompressed point with its 0x04 prefix; a bare x || y point is rejected even
    though ecsign accepts it."""

    key = ecsign.SigningKey.generate().verifying_key
    good = ec_spki(EC_ALGORITHM, _der_tlv(0x03, b"\x00\x04" + key.to_string()))
    bare = ec_spki(EC_ALGORITHM, _der_tlv(0x03, b"\x00" + key.to_string()))

    assert mldsakey.verifying_key_from_der(good).pubkey == key.pubkey

    # Confirms that the input is the trap it is meant to be.
    assert ecsign.VerifyingKey.from_der(bare).pubkey == key.pubkey

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(bare)


@pytest.mark.parametrize(
    "subject_public_key",
    [
        pytest.param(_der_tlv(0x03, b""), id="empty-bit-string"),
        pytest.param(_der_tlv(0x03, b"\x01" + bytes(65)), id="unused-bits"),
        pytest.param(_der_tlv(0x03, b"\x00\x04" + bytes(64)), id="off-curve-point"),
        pytest.param(_der_tlv(0x03, b"\x00" + bytes(10)), id="short-point"),
        pytest.param(_der_tlv(0x03, b"\x00\x04" + bytes(64)) + b"\x00", id="trailing-byte"),
        pytest.param(b"", id="missing-key"),
    ],
)
def test_verifying_key_from_der_ec_rejects_malformed(subject_public_key):
    """A malformed elliptic curve SPKI raises ValueError and nothing else."""

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(ec_spki(EC_ALGORITHM, subject_public_key))


@pytest.mark.parametrize(
    "algorithm",
    [
        pytest.param(_der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a8648ce3d0201"))), id="no-curve"),
        pytest.param(
            _der_tlv(
                0x30, _der_tlv(0x06, bytes.fromhex("2a8648ce3d0201")) + _der_tlv(0x06, bytes.fromhex("2b8104000a"))
            )
            + b"\x00",
            id="trailing-byte-in-sequence",
        ),
        pytest.param(
            _der_tlv(0x30, _der_tlv(0x06, bytes.fromhex("2a8648ce3d0201")) + _der_tlv(0x06, bytes.fromhex("2a03"))),
            id="unknown-curve",
        ),
    ],
)
def test_verifying_key_from_der_ec_rejects_bad_algorithm(algorithm):
    """An id-ecPublicKey algorithm without a supported curve raises ValueError."""

    good_key = _der_tlv(0x03, b"\x00\x04" + ecsign.SigningKey.generate().verifying_key.to_string())

    with pytest.raises(ValueError):
        mldsakey.verifying_key_from_der(ec_spki(algorithm, good_key))


# is_mldsa_der


def test_is_mldsa_der():
    """is_mldsa_der recognizes ML-DSA-65 public and private keys and nothing else."""

    ec_key = ecsign.SigningKey.generate()

    assert mldsakey.is_mldsa_der(PUBLIC_DER) is True
    assert mldsakey.is_mldsa_der(PRIVATE_SEED_DER) is True
    assert mldsakey.is_mldsa_der(ec_key.verifying_key.to_der()) is False
    assert mldsakey.is_mldsa_der(ec_key.to_der()) is False
    assert mldsakey.is_mldsa_der(b"garbage") is False
