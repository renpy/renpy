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
ML-DSA-65 signing and verifying keys, with an interface that follows renpy.ecsign.

Keys are encoded as described in RFC 9881: a verifying key is a SubjectPublicKeyInfo and a signing key is a PKCS#8
PrivateKeyInfo that holds the 32-byte seed, both using the id-ml-dsa-65 algorithm with absent parameters. Data is
signed by signing its SHA-512 digest with renpy.mldsa, so large inputs need not be passed to the signer whole.
"""

from __future__ import annotations

import hashlib

import renpy.ecsign
import renpy.mldsa
from renpy.ecsign import (
    _OID_EC_PUBLIC_KEY,
    _der_decode_integer,
    _der_decode_sequence,
    _der_parse_sequence,
    _der_tlv,
    _unwrap_pem,
    _wrap_pem,
)

# The DER contents of the OBJECT IDENTIFIER id-ml-dsa-65, 2.16.840.1.101.3.4.3.18.
OID_ML_DSA_65 = bytes.fromhex("608648016503040312")

# The size of the expandedKey form of an ML-DSA-65 private key.
_EXPANDED_KEY_BYTES = 4032


def _encode_algorithm() -> bytes:
    """
    Returns the id-ml-dsa-65 AlgorithmIdentifier SEQUENCE, which has no parameters.
    """

    return _der_tlv(0x30, _der_tlv(0x06, OID_ML_DSA_65))


def _is_ml_dsa_algorithm(algorithm_der: bytes) -> bool:
    """
    Returns True if `algorithm_der`, the contents of an AlgorithmIdentifier, is exactly id-ml-dsa-65 with the
    parameters absent. Raises ValueError if it is not valid DER.
    """

    return _der_parse_sequence(algorithm_der) == [(0x06, OID_ML_DSA_65)]


def _check_bytes(value: object, name: str) -> bytes:
    """
    Returns `value` as exactly bytes, which the compiled renpy.mldsa requires, and raises TypeError if it is not an
    instance of bytes. Instances of subclasses of bytes are accepted and converted.
    """

    if not isinstance(value, bytes):
        raise TypeError(f"{name} must be bytes")

    return bytes(value)


def _check_attributes(attributes: bytes) -> None:
    """
    Raises ValueError unless `attributes`, the contents of the [0] IMPLICIT SET OF Attribute field of a PKCS#8
    PrivateKeyInfo, is well-formed. Each Attribute is a SEQUENCE of an OBJECT IDENTIFIER and a SET OF values; the
    SET may be empty, and the order of the elements is not checked.
    """

    for tag, value in _der_parse_sequence(attributes):
        if tag != 0x30:
            raise ValueError("Invalid PKCS#8 private key attribute")

        attribute = _der_parse_sequence(value)

        if len(attribute) != 2 or attribute[0][0] != 0x06 or not attribute[0][1] or attribute[1][0] != 0x31:
            raise ValueError("Invalid PKCS#8 private key attribute")

        _der_parse_sequence(attribute[1][1])


def _decode_bit_string(bit_string: bytes) -> bytes:
    """
    Returns the contents of a BIT STRING with no unused bits, or raises ValueError.
    """

    if not bit_string or bit_string[0] != 0:
        raise ValueError("Invalid public key BIT STRING")

    return bit_string[1:]


class VerifyingKey:
    """
    An ML-DSA-65 public key, which verifies the signatures made by the matching SigningKey.
    """

    def __init__(self, public_key: bytes):
        """
        Creates a verifying key from the raw FIPS 204 public key, which must be PUBLIC_KEY_BYTES long.
        """

        public_key = _check_bytes(public_key, "Public key")

        if len(public_key) != renpy.mldsa.PUBLIC_KEY_BYTES:
            raise ValueError(f"Public key must be {renpy.mldsa.PUBLIC_KEY_BYTES} bytes")

        self.public_key: bytes = public_key

    def to_string(self) -> bytes:
        """
        Returns the raw FIPS 204 public key.
        """

        return self.public_key

    def to_der(self) -> bytes:
        """
        Returns the SubjectPublicKeyInfo DER encoding of this key.
        """

        return _der_tlv(0x30, _encode_algorithm() + _der_tlv(0x03, b"\x00" + self.public_key))

    def to_pem(self) -> bytes:
        """
        Returns the PEM encoding of this key, with the PUBLIC KEY label.
        """

        return _wrap_pem("PUBLIC KEY", self.to_der())

    def verify(self, signature: bytes, data: bytes) -> bool:
        """
        Returns True if `signature` is a valid signature of `data` by the matching signing key, and False if it is
        not, including when the signature has the wrong length or either argument is not bytes.
        """

        if not isinstance(signature, bytes) or not isinstance(data, bytes):
            return False

        signature = bytes(signature)

        if len(signature) != renpy.mldsa.SIGNATURE_BYTES:
            return False

        return renpy.mldsa.verify(self.public_key, hashlib.sha512(bytes(data)).digest(), signature)

    @classmethod
    def from_string(cls, string: bytes) -> VerifyingKey:
        """
        Loads a raw FIPS 204 public key.
        """

        return cls(string)

    @classmethod
    def from_der(cls, der: bytes) -> VerifyingKey:
        """
        Loads a SubjectPublicKeyInfo. Raises ValueError if it is malformed or is not an ML-DSA-65 key.
        """

        der = _check_bytes(der, "DER")

        items = _der_decode_sequence(der)

        if len(items) != 2 or items[0][0] != 0x30 or items[1][0] != 0x03:
            raise ValueError("Invalid SubjectPublicKeyInfo")

        if not _is_ml_dsa_algorithm(items[0][1]):
            raise ValueError("Not an ML-DSA-65 public key")

        return cls(_decode_bit_string(items[1][1]))

    @classmethod
    def from_pem(cls, pem: str | bytes) -> VerifyingKey:
        """
        Loads a PEM-encoded SubjectPublicKeyInfo.
        """

        return cls.from_der(_unwrap_pem(pem, ("PUBLIC KEY",)))


class SigningKey:
    """
    An ML-DSA-65 private key, which is the 32-byte seed from which FIPS 204 derives the full key.
    """

    def __init__(self, seed: bytes):
        """
        Creates a signing key from its seed, which must be PRIVATE_KEY_BYTES long.
        """

        seed = _check_bytes(seed, "Seed")

        if len(seed) != renpy.mldsa.PRIVATE_KEY_BYTES:
            raise ValueError(f"Seed must be {renpy.mldsa.PRIVATE_KEY_BYTES} bytes")

        self.seed: bytes = seed
        self._verifying_key = VerifyingKey(renpy.mldsa.get_public_key(seed))

    @property
    def verifying_key(self) -> VerifyingKey:
        """
        The VerifyingKey that checks this key's signatures.
        """

        return self._verifying_key

    def to_string(self) -> bytes:
        """
        Returns the 32-byte seed.
        """

        return self.seed

    def to_der(self) -> bytes:
        """
        Returns the PKCS#8 PrivateKeyInfo DER encoding of this key, in the seed-only form.
        """

        private_key = _der_tlv(0x80, self.seed)
        return _der_tlv(0x30, _der_tlv(0x02, b"\x00") + _encode_algorithm() + _der_tlv(0x04, private_key))

    def to_pem(self) -> bytes:
        """
        Returns the PEM encoding of this key, with the PRIVATE KEY label.
        """

        return _wrap_pem("PRIVATE KEY", self.to_der())

    def sign(self, data: bytes) -> bytes:
        """
        Returns a SIGNATURE_BYTES long signature of `data`, which must be bytes. Signing is randomized.
        """

        data = _check_bytes(data, "Data")

        return renpy.mldsa.sign(self.seed, hashlib.sha512(data).digest())

    @classmethod
    def generate(cls) -> SigningKey:
        """
        Creates a new random key.
        """

        return cls(renpy.mldsa.generate_private_key())

    @classmethod
    def from_string(cls, string: bytes) -> SigningKey:
        """
        Loads a key from its 32-byte seed.
        """

        return cls(string)

    @classmethod
    def from_der(cls, der: bytes) -> SigningKey:
        """
        Loads a PKCS#8 PrivateKeyInfo, which RFC 9881 defines as a RFC 5958 OneAsymmetricKey. Both the seed-only and
        the seed-and-expanded-key forms are accepted, and the seed is used; an expanded key must be the one that
        expands from the seed. Attributes are ignored, and a public key (which RFC 5958 allows only in version 1)
        must be the one derived from the seed. Raises ValueError if the encoding is malformed, is not an ML-DSA-65
        key, has no seed, or contains inconsistent key material.
        """

        der = _check_bytes(der, "DER")

        items = _der_decode_sequence(der)

        if len(items) < 3 or items[0][0] != 0x02 or items[1][0] != 0x30 or items[2][0] != 0x04:
            raise ValueError("Invalid PKCS#8 private key")

        version = _der_decode_integer(items[0][1])

        if version not in (0, 1):
            raise ValueError("Unsupported PKCS#8 private key version")

        if not _is_ml_dsa_algorithm(items[1][1]):
            raise ValueError("Not an ML-DSA-65 private key")

        private_key = items[2][1]
        choice = _der_parse_sequence(private_key)

        if len(choice) != 1:
            raise ValueError("Invalid ML-DSA private key")

        tag, value = choice[0]

        if tag == 0x80:
            # seed [0] IMPLICIT OCTET STRING
            key = cls(value)
        elif tag == 0x30:
            # both: SEQUENCE { seed OCTET STRING, expandedKey OCTET STRING }
            both = _der_parse_sequence(value)

            if len(both) != 2 or both[0][0] != 0x04 or both[1][0] != 0x04:
                raise ValueError("Invalid ML-DSA private key")

            key = cls(both[0][1])

            if len(both[1][1]) != _EXPANDED_KEY_BYTES:
                raise ValueError("Invalid ML-DSA expanded private key length")

            if not renpy.mldsa.expanded_key_matches(key.seed, both[1][1]):
                raise ValueError("The ML-DSA expanded private key does not match the seed")
        elif tag == 0x04:
            raise ValueError("ML-DSA private keys without a seed are not supported")
        else:
            raise ValueError("Invalid ML-DSA private key")

        # The optional OneAsymmetricKey fields, in order: attributes [0] IMPLICIT SET OF, publicKey [1] IMPLICIT BIT
        # STRING.
        rest = items[3:]

        if rest and rest[0][0] == 0xA0:
            # The attributes are not used, but must be well-formed.
            _check_attributes(rest[0][1])
            rest = rest[1:]

        if rest and rest[0][0] == 0x81:
            if version != 1:
                raise ValueError("A PKCS#8 public key requires version 1")

            if _decode_bit_string(rest[0][1]) != key.verifying_key.public_key:
                raise ValueError("The PKCS#8 public key does not match the seed")

            rest = rest[1:]

        if rest:
            raise ValueError("Invalid PKCS#8 private key")

        return key

    @classmethod
    def from_pem(cls, pem: str | bytes) -> SigningKey:
        """
        Loads a PEM-encoded PKCS#8 PrivateKeyInfo.
        """

        return cls.from_der(_unwrap_pem(pem, ("PRIVATE KEY",)))


def verifying_key_from_der(der: bytes) -> VerifyingKey | renpy.ecsign.VerifyingKey:
    """
    Loads a SubjectPublicKeyInfo of either supported algorithm: an ML-DSA-65 key gives a renpy.mldsakey.VerifyingKey,
    and an elliptic curve key gives a renpy.ecsign.VerifyingKey. Raises ValueError if `der` is malformed or names any
    other algorithm.
    """

    der = _check_bytes(der, "DER")

    items = _der_decode_sequence(der)

    if len(items) != 2 or items[0][0] != 0x30:
        raise ValueError("Invalid SubjectPublicKeyInfo")

    algorithm = _der_parse_sequence(items[0][1])

    if not algorithm or algorithm[0][0] != 0x06:
        raise ValueError("Invalid SubjectPublicKeyInfo algorithm")

    oid = algorithm[0][1]

    if oid == OID_ML_DSA_65:
        return VerifyingKey.from_der(der)

    if oid == _OID_EC_PUBLIC_KEY:
        # Decode strictly as a SubjectPublicKeyInfo, as renpy.ecsign.VerifyingKey.from_der also accepts a raw point.
        if items[1][0] != 0x03:
            raise ValueError("Invalid SubjectPublicKeyInfo")

        curve = renpy.ecsign._decode_algorithm(items[0][1])
        point_bytes = _decode_bit_string(items[1][1])

        # ecsign also accepts a bare x || y point, which an SPKI never holds; require the uncompressed form.
        if len(point_bytes) != 65 or point_bytes[0] != 0x04:
            raise ValueError("Invalid elliptic curve public point")

        point = renpy.ecsign._decode_public_point(curve, point_bytes)

        return renpy.ecsign.VerifyingKey(curve=curve, point=point)

    raise ValueError("Unsupported public key algorithm")


def is_mldsa_der(der: bytes) -> bool:
    """
    Returns True if `der` is a well-formed ML-DSA-65 SubjectPublicKeyInfo or PKCS#8 PrivateKeyInfo.
    """

    for cls in (VerifyingKey, SigningKey):
        try:
            cls.from_der(der)
            return True
        except (ValueError, TypeError):
            pass

    return False
