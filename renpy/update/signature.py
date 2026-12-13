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
The ML-DSA part of verifying a downloaded updates.json.

The updater verifies updates.json with ECDSA (and, for the SDK, RSA) so that older versions of Ren'Py can still verify
the updates. If a game ships an ML-DSA-65 public key, however, the ML-DSA signature is required, and the older
signatures are not consulted, so that a break of ECDSA or RSA cannot be used to forge an update. This module is pure
Python and does not need the Ren'Py runtime, so that it can be tested alone.
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Callable
from typing import TextIO

# The name of the file, in the update directory, that holds the game's ML-DSA public key.
KEY_FILENAME = "key_mldsa.pem"

# The name of the file that holds the game's ML-DSA public key in the base directory, when it is shipped with a
# downloader game.
PUBLIC_KEY_FILENAME = "public_key_mldsa.pem"

# The names of the ECDSA public keys that sit next to the ML-DSA keys above, in the update directory and in the base
# directory. The updater uses the first ECDSA key it finds, so find_key must stay in step with it.
ECDSA_KEY_FILENAME = "key.pem"
ECDSA_PUBLIC_KEY_FILENAME = "public_key.pem"

# The name of the signature file, next to updates.json.
SIGNATURE_FILENAME = "updates.mldsa"

# The size of an ML-DSA-65 signature. The signature file is exactly this long.
SIGNATURE_BYTES = 3309


def find_key(update_dir: str, base_dir: str) -> str | None:
    """
    Returns the path of the ML-DSA public key to verify updates with, or None if there is no such key, in which case
    the older signatures are used.

    The keys are looked for in the same order as the ECDSA key, one location (tier) at a time: the one in the update
    directory, which belongs to the current game or a game being updated; the one that comes with a downloader app, to
    seed it; and the one included in this game, which is used for initial downloads. The first tier that has either
    an ML-DSA key or an ECDSA key decides: if it has an ML-DSA key, that is returned. If it has only an ECDSA key,
    None is returned, so that the key of an unrelated game in a later tier can't make the updater require a signature
    that this game's updates don't have.
    """

    for mldsa_name, ecdsa_name, directory in (
        (KEY_FILENAME, ECDSA_KEY_FILENAME, update_dir),
        (PUBLIC_KEY_FILENAME, ECDSA_PUBLIC_KEY_FILENAME, base_dir),
        (KEY_FILENAME, ECDSA_KEY_FILENAME, os.path.join(base_dir, "update")),
    ):
        mldsa_path = os.path.join(directory, mldsa_name)

        if os.path.exists(mldsa_path):
            return mldsa_path

        if os.path.exists(os.path.join(directory, ecdsa_name)):
            return None

    return None


def verify(
    updates_json: bytes,
    key_pem: bytes,
    fetch_signature: Callable[[], bytes],
    log: TextIO | None = None,
) -> bool:
    """
    Returns True if updates.json is signed with the ML-DSA-65 key `key_pem`. The launcher also uses this to verify
    extension manifests, passing a manifest as `updates_json`.

    `updates_json`
        The bytes of updates.json, exactly as downloaded.

    `key_pem`
        The contents of the public key file found by find_key.

    `fetch_signature`
        A callable that downloads the signature file (updates.mldsa) and returns its bytes. It may raise.

    `log`
        If not None, a file that progress and the reason for a failure are written to.

    This never raises: a key that can't be parsed, a signature that can't be fetched, and a signature of the wrong
    size or that doesn't match are all failures, because an update is not trusted unless it is verified. Failing to
    write to the log doesn't change the result.
    """

    def write(message: str) -> None:
        # Logging is best-effort: a closed or unwritable log must not change the result.
        if log is not None:
            try:
                log.write(message)
            except Exception:
                pass

    write("Verifying with ML-DSA.\n")

    try:
        import renpy.mldsakey

        verifying_key = renpy.mldsakey.VerifyingKey.from_pem(key_pem)
        signature = fetch_signature()

        if len(signature) != SIGNATURE_BYTES:
            write(f"The ML-DSA signature is {len(signature)} bytes long, not {SIGNATURE_BYTES}.\n")
            return False

        if not verifying_key.verify(signature, updates_json):
            write("The ML-DSA signature does not match.\n")
            return False

    except Exception:
        if log is not None:
            try:
                traceback.print_exc(None, log)
            except Exception:
                pass

        return False

    write("Verified with ML-DSA.\n")
    return True
