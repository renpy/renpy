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
ML-DSA-65 (FIPS 204) post-quantum public-key signatures.

This is a thin wrapper around the mldsa-native library, which is vendored in
src/mldsa-native. Keys and signatures are bytes, in the encodings FIPS 204
defines:

* A private key is the 32-byte seed the key pair is generated from.
* A public key is 1952 bytes.
* A signature is 3309 bytes.

Signatures are made over a digest that the caller computes, with the hash
function of its choice. The digest is signed as the message of pure ML-DSA,
with an empty context string, so another implementation of FIPS 204 can
verify a signature by treating the digest as the message.
"""

import os

from libc.stdint cimport uint8_t
from libc.stddef cimport size_t

cdef extern from "renpy_mldsa.h" nogil:

    enum:
        MLDSA65_PUBLICKEYBYTES
        MLDSA65_SECRETKEYBYTES
        MLDSA65_BYTES
        MLDSA_SEEDBYTES
        MLDSA_RNDBYTES
        MLD_DOMAIN_SEPARATION_MAX_BYTES
        MLD_PREHASH_NONE

    int renpy_mldsa_keypair_internal(uint8_t *pk, uint8_t *sk, const uint8_t *seed)

    int renpy_mldsa_signature_internal(
        uint8_t *sig, const uint8_t *m, size_t mlen, const uint8_t *pre, size_t prelen,
        const uint8_t *rnd, const uint8_t *sk, int externalmu)

    int renpy_mldsa_verify(
        const uint8_t *sig, const uint8_t *m, size_t mlen, const uint8_t *ctx, size_t ctxlen,
        const uint8_t *pk)

    size_t renpy_mldsa_prepare_domain_separation_prefix(
        uint8_t *prefix, const uint8_t *ph, size_t phlen, const uint8_t *ctx, size_t ctxlen,
        int hashalg)

    void mld_zeroize(void *ptr, size_t len)


# The length of a private key, in bytes.
PRIVATE_KEY_BYTES = MLDSA_SEEDBYTES

# The length of a public key, in bytes.
PUBLIC_KEY_BYTES = MLDSA65_PUBLICKEYBYTES

# The length of a signature, in bytes.
SIGNATURE_BYTES = MLDSA65_BYTES


def generate_private_key():
    """
    Creates a new key pair, and returns its private key. The public key can
    be retrieved by passing the result to `get_public_key`.
    """

    return os.urandom(MLDSA_SEEDBYTES)


def get_public_key(bytes private_key not None):
    """
    Returns the public key of the key pair with the given private key.

    Raises ValueError if `private_key` is not PRIVATE_KEY_BYTES long.
    """

    if len(private_key) != MLDSA_SEEDBYTES:
        raise ValueError("Private key must be %d bytes" % MLDSA_SEEDBYTES)

    cdef uint8_t pk[MLDSA65_PUBLICKEYBYTES]
    cdef uint8_t sk[MLDSA65_SECRETKEYBYTES]
    cdef const uint8_t *seed = <const uint8_t *> <char *> private_key
    cdef int rv

    with nogil:
        rv = renpy_mldsa_keypair_internal(pk, sk, seed)
        mld_zeroize(sk, sizeof(sk))

    if rv != 0:
        raise RuntimeError("ML-DSA key generation failed (%d)" % rv)

    return (<char *> pk)[:MLDSA65_PUBLICKEYBYTES]


def expanded_key_matches(bytes private_key not None, bytes expanded_key not None):
    """
    Returns True if `expanded_key`, the FIPS 204 encoding of a full private key, is the one that expands from the
    seed `private_key`, and False if it is not. The comparison takes the same time whatever the contents.

    Raises ValueError if `private_key` is not PRIVATE_KEY_BYTES long, or `expanded_key` is not the length of an
    expanded private key (4032 bytes).
    """

    if len(private_key) != MLDSA_SEEDBYTES:
        raise ValueError("Private key must be %d bytes" % MLDSA_SEEDBYTES)

    if len(expanded_key) != MLDSA65_SECRETKEYBYTES:
        raise ValueError("Expanded private key must be %d bytes" % MLDSA65_SECRETKEYBYTES)

    cdef uint8_t pk[MLDSA65_PUBLICKEYBYTES]
    cdef uint8_t sk[MLDSA65_SECRETKEYBYTES]
    cdef const uint8_t *seed = <const uint8_t *> <char *> private_key
    cdef const uint8_t *expanded = <const uint8_t *> <char *> expanded_key
    cdef uint8_t difference = 0
    cdef size_t i
    cdef int rv

    with nogil:
        rv = renpy_mldsa_keypair_internal(pk, sk, seed)

        if rv == 0:
            for i in range(MLDSA65_SECRETKEYBYTES):
                difference |= sk[i] ^ expanded[i]

        mld_zeroize(sk, sizeof(sk))

    if rv != 0:
        raise RuntimeError("ML-DSA key generation failed (%d)" % rv)

    return difference == 0


def sign(bytes private_key not None, bytes digest not None):
    """
    Returns a signature of `digest`, made with `private_key`.

    Signing is randomized, so signing the same digest again gives a different
    signature.

    Raises ValueError if `private_key` is not PRIVATE_KEY_BYTES long.
    """

    if len(private_key) != MLDSA_SEEDBYTES:
        raise ValueError("Private key must be %d bytes" % MLDSA_SEEDBYTES)

    cdef bytes random = os.urandom(MLDSA_RNDBYTES)

    if len(random) != MLDSA_RNDBYTES:
        raise RuntimeError("os.urandom returned the wrong number of bytes")

    cdef uint8_t pk[MLDSA65_PUBLICKEYBYTES]
    cdef uint8_t sk[MLDSA65_SECRETKEYBYTES]
    cdef uint8_t sig[MLDSA65_BYTES]
    cdef uint8_t prefix[MLD_DOMAIN_SEPARATION_MAX_BYTES]
    cdef size_t prefix_len

    cdef const uint8_t *seed = <const uint8_t *> <char *> private_key
    cdef const uint8_t *rnd = <const uint8_t *> <char *> random
    cdef const uint8_t *message = <const uint8_t *> <char *> digest
    cdef size_t message_len = len(digest)
    cdef int rv

    with nogil:

        # Expand the seed into the full private key.
        rv = renpy_mldsa_keypair_internal(pk, sk, seed)

        if rv == 0:

            # The prefix that marks this as pure ML-DSA with an empty context string.
            prefix_len = renpy_mldsa_prepare_domain_separation_prefix(prefix, NULL, 0, NULL, 0, MLD_PREHASH_NONE)

            if prefix_len == 0:
                rv = -1
            else:
                rv = renpy_mldsa_signature_internal(sig, message, message_len, prefix, prefix_len, rnd, sk, 0)

        mld_zeroize(sk, sizeof(sk))

    if rv != 0:
        raise RuntimeError("ML-DSA signing failed (%d)" % rv)

    return (<char *> sig)[:MLDSA65_BYTES]


def verify(bytes public_key not None, bytes digest not None, bytes signature not None):
    """
    Returns True if `signature` is a signature of `digest` made with the
    private key that corresponds to `public_key`, and False if it is not.

    Raises ValueError if `public_key` is not PUBLIC_KEY_BYTES long, or
    `signature` is not SIGNATURE_BYTES long.
    """

    if len(public_key) != MLDSA65_PUBLICKEYBYTES:
        raise ValueError("Public key must be %d bytes" % MLDSA65_PUBLICKEYBYTES)

    if len(signature) != MLDSA65_BYTES:
        raise ValueError("Signature must be %d bytes" % MLDSA65_BYTES)

    cdef const uint8_t *pk = <const uint8_t *> <char *> public_key
    cdef const uint8_t *sig = <const uint8_t *> <char *> signature
    cdef const uint8_t *message = <const uint8_t *> <char *> digest
    cdef size_t message_len = len(digest)
    cdef int rv

    with nogil:
        rv = renpy_mldsa_verify(sig, message, message_len, NULL, 0, pk)

    return rv == 0
