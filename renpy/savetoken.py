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

from __future__ import division, absolute_import, with_statement, print_function, unicode_literals
from renpy.compat import PY2, basestring, bchr, bord, chr, open, pystr, range, round, str, tobytes, unicode  # *

import base64
import copy
import os
import shutil
import stat
import tempfile
import threading
import zipfile
import zlib

import renpy
import renpy.ecsign as ecdsa
from renpy import mldsakey


# The directory containing the save token information.
token_dir = None  # type: str|None

# A list of the keys used to sign saves, stored as DER-encoded strings.
signing_keys = []  # type: list[bytes]

# A list of the keys used to verify saves, stored as DER-encoded strings.
verifying_keys = []  # type: list[bytes]

# A list of the ML-DSA keys used to sign saves, stored as DER-encoded PKCS#8 strings.
mldsa_signing_keys = []  # type: list[bytes]

# A list of the ML-DSA keys used to verify saves, stored as DER-encoded SubjectPublicKeyInfo strings.
mldsa_verifying_keys = []  # type: list[bytes]

# True if the save files and persistent data should be upgraded from before save tokens existed, so unsigned saves are
# signed and unsigned persistent data is accepted. If there are keys, this is only true if config.save_token_ecdsa is.
should_upgrade = False  # type: bool

# True if config.save_token_ecdsa is true, and this game has not yet been through the one-time upgrade that adds ML-DSA
# signatures to existing saves.
mldsa_upgrade = False  # type: bool

# True if a save file that should have been given ML-DSA signatures could not be rewritten, so the one-time upgrade
# is not recorded as done and is tried again the next time the game runs.
mldsa_upgrade_incomplete = False  # type: bool

# Serializes updates to the lists of trusted keys and appends to security_keys.txt, which happen when the player
# trusts a key in check_load on the main thread and when a token is created.
keys_lock = threading.RLock()


def encode_line(key, a, b=None):  # type (str, bytes, bytes|None) -> str
    """
    This encodes a line that contains a key and up to 2 base64-encoded fields.
    It returns the line with the newline appended, as a string.
    """

    if b is None:
        return key + " " + base64.b64encode(a).decode("ascii") + "\n"
    else:
        return key + " " + base64.b64encode(a).decode("ascii") + " " + base64.b64encode(b).decode("ascii") + "\n"


def decode_line(line):  # type (str) -> (str, bytes, bytes|None)
    """
    This decodes a line that contains a key and up to 2 base64-encoded fields.
    It returns a tuple of the key, the first field, and the second field.
    If the second field is not present, it is None.
    """

    line = line.strip()

    if not line or line[0] == "#":
        return "", b"", None

    parts = line.split(None, 2)

    try:
        if len(parts) == 2:
            return parts[0], base64.b64decode(parts[1]), None
        else:
            return parts[0], base64.b64decode(parts[1]), base64.b64decode(parts[2])
    except Exception:
        return "", b"", None


def sign_data(data):
    """
    Signs `data` with the signing keys and returns the signatures, as text. ML-DSA signatures are always written.
    ECDSA signatures, which let older versions of Ren'Py load the data, are written first if
    config.save_token_ecdsa is true. If there are no signing keys, returns the empty string.
    """

    rv = ""

    if renpy.config.save_token_ecdsa:
        for i in signing_keys:
            sk = ecdsa.SigningKey.from_der(i)

            if sk is not None and sk.verifying_key is not None:
                sig = sk.sign(data)
                rv += encode_line("signature", sk.verifying_key.to_der(), sig)

    return rv + sign_mldsa(data)


def sign_mldsa(data):
    """
    Signs `data` with each of the ML-DSA signing keys, and returns the mldsa-signature lines, as text.
    """

    rv = ""

    for i in mldsa_signing_keys:
        sk = mldsakey.SigningKey.from_der(i)
        rv += encode_line("mldsa-signature", sk.verifying_key.to_der(), sk.sign(data))

    return rv


def verify_mldsa(key, sig, data):
    """
    Returns True if `sig` is a valid ML-DSA signature of `data` by the DER-encoded verifying key `key`. A key that
    can't be decoded is not valid.
    """

    try:
        return mldsakey.VerifyingKey.from_der(key).verify(sig, data)
    except (ValueError, TypeError):
        return False


def open_keys_for_append(filename):
    """
    Opens the security_keys.txt file `filename` for appending lines, creating it if necessary. If the file doesn't
    end with a newline, as when it was edited by hand, one is written first, so the first appended line is on a
    line of its own.
    """

    needs_newline = False

    try:
        with open(filename, "rb") as f:
            f.seek(0, os.SEEK_END)

            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                needs_newline = f.read(1) != b"\n"
    except FileNotFoundError:
        pass

    rv = open(filename, "a")

    if needs_newline:
        rv.write("\n")

    return rv


def add_verifying_keys(ecdsa_keys=(), mldsa_keys=()):
    """
    Trusts the DER-encoded verifying keys in `ecdsa_keys` and `mldsa_keys` that are not already trusted. They are
    added to the lists of trusted keys, and appended to security_keys.txt if there is a token directory.

    Raises an exception if the file can't be written, after updating the lists for the keys that were written.
    """

    with keys_lock:
        ecdsa_keys = [k for k in dict.fromkeys(ecdsa_keys) if k not in verifying_keys]
        mldsa_keys = [k for k in dict.fromkeys(mldsa_keys) if k not in mldsa_verifying_keys]

        if not ecdsa_keys and not mldsa_keys:
            return

        if token_dir is None:
            verifying_keys.extend(ecdsa_keys)
            mldsa_verifying_keys.extend(mldsa_keys)
            return

        keys_text = os.path.join(token_dir, "security_keys.txt")

        with open_keys_for_append(keys_text) as f:
            for k in ecdsa_keys:
                f.write(encode_line("verifying-key", k))
                f.flush()
                verifying_keys.append(k)

            for k in mldsa_keys:
                f.write(encode_line("mldsa-verifying-key", k))
                f.flush()
                mldsa_verifying_keys.append(k)


def verify_data(data, signatures, check_verifying=True, allow_ecdsa=None):
    """
    Verifies that `data` has been signed by the keys in `signatures`, with either algorithm. This never changes
    which keys are trusted: a valid signature from a key that is not trusted is not accepted, however it is
    accompanied.

    `check_verifying`
        If true, the key must be one that is trusted. If false, any valid signature is accepted.

    `allow_ecdsa`
        If true, ECDSA signatures are accepted. If None, they are accepted if config.save_token_ecdsa is true.
    """

    if allow_ecdsa is None:
        allow_ecdsa = renpy.config.save_token_ecdsa

    for i in signatures.splitlines():
        kind, key, sig = decode_line(i)

        if sig is None:
            continue

        if kind == "mldsa-signature":
            if check_verifying and key not in mldsa_verifying_keys:
                continue

            if verify_mldsa(key, sig, data):
                return True

        elif kind == "signature":
            if not allow_ecdsa:
                continue

            if check_verifying and key not in verifying_keys:
                continue

            try:
                if ecdsa.VerifyingKey.from_der(key).verify(sig, data):
                    return True
            except Exception:
                continue

    return False


def get_keys_from_signatures(data, signatures, allow_ecdsa=True):
    """
    Given a string containing signatures, gets the verification keys of the signatures that are valid for `data`.
    A key whose signature does not match `data` is left out, as are ECDSA keys if `allow_ecdsa` is false. This
    returns a tuple of a list of DER-encoded ECDSA keys and a list of DER-encoded ML-DSA keys.
    """

    ecdsa_keys = []
    mldsa_keys = []

    for l in signatures.splitlines():
        kind, key, sig = decode_line(l)

        if sig is None:
            continue

        if kind == "signature" and allow_ecdsa:
            try:
                valid = ecdsa.VerifyingKey.from_der(key).verify(sig, data)
            except Exception:
                continue

            if valid:
                ecdsa_keys.append(key)

        elif kind == "mldsa-signature" and verify_mldsa(key, sig, data):
            mldsa_keys.append(key)

    return ecdsa_keys, mldsa_keys


def get_rejection_reason(data, signatures):
    """
    Returns a string giving the reason that `data`, which was not accepted with `signatures`, isn't trusted:

    "unknown_key"
        It has a valid ML-DSA signature, from a key that isn't trusted.
    "ecdsa_only"
        It has a valid ECDSA signature, but no valid ML-DSA signature.
    "unsigned"
        It has no signatures.
    "bad_signature"
        It has signatures, but none are valid, so the data or the signatures have been changed.
    """

    if not signatures.strip():
        return "unsigned"

    ecdsa_keys, mldsa_keys = get_keys_from_signatures(data, signatures)

    if mldsa_keys:
        return "unknown_key"
    elif ecdsa_keys:
        return "ecdsa_only"
    else:
        return "bad_signature"


def check_load(log, signatures):
    """
    This checks the token that was loaded from a save file to see if it's
    valid. If not, it will prompt the user to confirm the load.

    Only the keys whose signatures are valid for the file are offered to the player to trust, so a damaged or
    forged file does not add a key. ECDSA keys are only offered when ECDSA signatures are accepted, as otherwise
    a file signed only with ECDSA is treated like an unsigned one.
    """

    if token_dir is None:
        return True

    if not signing_keys and not mldsa_signing_keys:
        return True

    # The web sandbox should be enough.
    if renpy.emscripten:
        return True

    if verify_data(log, signatures):
        return True

    def ask(prompt):
        """
        Asks the user a yes/no question. Returns True if the user says yes,
        and false otherwise.
        """

        return renpy.exports.invoke_in_new_context(renpy.store.layout.yesno_prompt, None, prompt)

    if not ask(renpy.store.gui.UNKNOWN_TOKEN):
        return False

    sig_ecdsa_keys, sig_mldsa_keys = get_keys_from_signatures(log, signatures, renpy.config.save_token_ecdsa)

    new_ecdsa_keys = [i for i in sig_ecdsa_keys if i not in verifying_keys]
    new_mldsa_keys = [i for i in sig_mldsa_keys if i not in mldsa_verifying_keys]

    if (new_ecdsa_keys or new_mldsa_keys) and ask(renpy.store.gui.TRUST_TOKEN):
        add_verifying_keys(new_ecdsa_keys, new_mldsa_keys)

    if not signatures:
        return True

    # This check catches the case where the signature is not correct. The player has agreed to load the file, so an
    # ECDSA signature counts even when config.save_token_ecdsa is false, as the file would load if it were unsigned.
    return verify_data(log, signatures, False, allow_ecdsa=True)


def check_persistent(data, signatures):
    """
    This checks a persistent file to see if the token is valid.
    """

    if should_upgrade:
        return True

    if verify_data(data, signatures):
        return True

    return False


def create_mldsa_key(filename):
    """
    Generates an ML-DSA signing key and appends it to `filename`, creating the file if necessary.
    """

    try:
        os.makedirs(os.path.dirname(filename))
    except Exception:
        pass

    sk = mldsakey.SigningKey.generate()
    line = encode_line("mldsa-signing-key", sk.to_der(), sk.verifying_key.to_der())

    with keys_lock, open_keys_for_append(filename) as f:
        f.write(line)


def create_token(filename):
    """
    Creates a token, which is an ECDSA and an ML-DSA signing key, and writes it to `filename`, if possible.
    """

    try:
        os.makedirs(os.path.dirname(filename))
    except Exception:
        pass

    sk = ecdsa.SigningKey.generate(curve=ecdsa.NIST256p)
    vk = sk.verifying_key
    if vk is not None:
        line = encode_line("signing-key", sk.to_der(), vk.to_der())

        with keys_lock, open_keys_for_append(filename) as f:
            f.write(line)

    create_mldsa_key(filename)


def upgrade_savefile(fn):
    """
    Given a savegame, fn, upgrades it to include the token.
    """

    if signing_keys is None:
        return

    atime = os.path.getatime(fn)
    mtime = os.path.getmtime(fn)

    with zipfile.ZipFile(fn, "a") as zf:
        if "signatures" in zf.namelist():
            return

        log = zf.read("log")
        zf.writestr("signatures", sign_data(log))

    os.utime(fn, (atime, mtime))


def upgrade_all_savefiles():
    if token_dir is None:
        return

    if not should_upgrade:
        return

    upgraded_txt = os.path.join(token_dir, "upgraded.txt")

    for fn in renpy.loadsave.location.list_files():
        try:
            upgrade_savefile(fn)
        except:
            renpy.display.log.write("Error upgrading save file:")
            renpy.display.log.exception()

    with open(upgraded_txt, "a") as f:
        f.write(renpy.config.save_directory + "\n")


def remove_temporary_file(fn):
    """
    Removes the temporary file `fn`, ignoring errors so that they don't hide the exception being handled. A file
    that is read-only, as it can be on Windows, is made writable first.
    """

    try:
        os.unlink(fn)
    except OSError:
        try:
            os.chmod(fn, stat.S_IWRITE)
            os.unlink(fn)
        except OSError:
            pass


def upgrade_savefile_mldsa(fn):
    """
    Adds ML-DSA signatures to the save file `fn`, if it has a trusted ECDSA signature and no trusted ML-DSA
    signature. The existing signatures are kept as they are, so older versions of Ren'Py can still load the file.
    Other save files, including ones that are damaged, are not changed. No key is trusted because of what the file
    contains.

    The file is replaced as a whole, since a member of a zip file can't be rewritten in place. The new file keeps
    the members, their metadata, and the modification time of the old one. It is written to a uniquely named
    temporary file and moved over the old one, so the old one is left as it was if anything goes wrong.

    Returns True if the file was changed. A file that can't be opened or read is not one that can be upgraded, so
    False is returned for it. Raises an exception, with the file unchanged, if the file should have been changed but
    the new one could not be written or moved into place.
    """

    with renpy.savelocation.disk_lock:
        try:
            st = os.stat(fn)
        except OSError:
            # A file that has gone, or can't be examined, can't be upgraded.
            return False

        tmp_fn = None
        eligible = False

        try:
            try:
                with zipfile.ZipFile(fn, "r") as zf:
                    names = zf.namelist()

                    if "log" not in names or "signatures" not in names:
                        return False

                    log = zf.read("log")
                    old_signatures = zf.read("signatures")
                    signatures_text = old_signatures.decode("utf-8")

                    if not verify_data(log, signatures_text, allow_ecdsa=True):
                        return False

                    for i in signatures_text.splitlines():
                        kind, key, sig = decode_line(i)

                        if kind == "mldsa-signature" and key in mldsa_verifying_keys and verify_mldsa(key, sig, log):
                            return False

                    # The file needs the upgrade, so from here on a failure is an error, and the upgrade is retried.
                    eligible = True

                    new_signatures = old_signatures

                    if new_signatures and not new_signatures.endswith(b"\n"):
                        new_signatures += b"\n"

                    new_signatures += sign_mldsa(log).encode("ascii")

                    # A short name, as the save file's name might leave no room in the filesystem's limit for a
                    # longer one. It doesn't end in the save suffix, so scans of the directory ignore it.
                    fd, tmp_fn = tempfile.mkstemp(dir=os.path.dirname(fn), prefix=".mldsa-", suffix=".new")

                    with os.fdopen(fd, "wb") as tmp_file, zipfile.ZipFile(tmp_file, "w") as out:
                        for info in zf.infolist():
                            data = new_signatures if info.filename == "signatures" else zf.read(info)

                            # writestr updates the ZipInfo it is given, so give it a copy.
                            out.writestr(copy.copy(info), data)

            except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, zlib.error, EOFError, NotImplementedError):
                # Not a save file that can be upgraded.
                return False

            except OSError:
                # A file that can't be opened or read, as when its permissions don't allow it, can't be upgraded.
                # Once it is known to need the upgrade, a failure to write the new file is an error.
                if eligible:
                    raise

                return False

            # Set the times first, with the precision of the filesystem, so that a rescan sees no change. Copying
            # the mode can make the file read-only on Windows.
            os.utime(tmp_fn, ns=(st.st_atime_ns, st.st_mtime_ns))
            shutil.copymode(fn, tmp_fn)

            # Not safe_rename, as its fallback on Windows can discard the old file when it can't be replaced.
            os.replace(tmp_fn, fn)
            tmp_fn = None

            # No renpy.util.expose_file: copymode has given the file the mode of the old one, which expose_file
            # would widen on Android.

        finally:
            if tmp_fn is not None:
                remove_temporary_file(tmp_fn)

    return True


def upgrade_all_savefiles_mldsa():
    """
    Adds ML-DSA signatures to the save files that have trusted ECDSA signatures, once per game on each device. The
    upgrade is recorded by finish_upgrade, once the persistent data has been merged and signed. This can be called
    again after the save locations change, and only upgrades files that haven't been upgraded.

    If a save file that should be upgraded can't be, mldsa_upgrade_incomplete is set, so that the upgrade is not
    recorded and is tried again when the game next runs.
    """

    global mldsa_upgrade_incomplete

    if token_dir is None:
        return

    if not mldsa_upgrade:
        return

    if not mldsa_signing_keys:
        return

    # Verification is skipped on the web, where the browser sandbox is enough, and the browser's filesystem uses
    # the modification time to notice changes, so a file rewritten with its old time might not be stored.
    if renpy.emscripten:
        return

    for fn in renpy.loadsave.location.list_files():
        try:
            upgrade_savefile_mldsa(fn)
        except Exception:
            mldsa_upgrade_incomplete = True

            renpy.display.log.write("Error adding ML-DSA signatures to save file:")
            renpy.display.log.exception()


def resign_persistent():
    """
    Writes the persistent data to every active save location, signed with this device's keys, at the end of the
    one-time ML-DSA upgrade, so that it is still accepted if the game later sets config.save_token_ecdsa to False.

    Returns True if the upgrade can be recorded as done, and False if the persistent data could not be signed in
    every location, there is no location to write to, or the player has yet to be asked about an untrusted file, so that
    the upgrade is tried again at the next start. An error while writing is logged, rather than raised even when
    config.developer is true, so that the game still starts.
    """

    if not renpy.loadsave.location.active_locations():
        return False

    # Nothing is ever written to the save locations, so there are no signatures to replace.
    if not renpy.config.save_persistent:
        return True

    try:
        renpy.persistent.update(True)
    except renpy.game.CONTROL_EXCEPTIONS:
        raise
    except Exception:
        renpy.display.log.write("Signing the persistent data with ML-DSA:")
        renpy.display.log.exception()
        return False

    return not renpy.persistent.pending_save


def finish_upgrade(record_mldsa=True):
    """
    Ends the upgrade period, after the startup scans of the save locations have upgraded and merged the pre-token
    save files and persistent data. From then on, persistent data must be signed by a trusted key.

    If there is no token directory, there are no keys to sign or verify with, so the exemption is kept.

    If the one-time ML-DSA upgrade was under way, this also records that the game's save files have been given ML-DSA
    signatures. The record is not made, so that the upgrade is tried again at the next start, if `record_mldsa` is
    false, as when the persistent data could not be signed, or if a save file could not be upgraded.
    """

    global should_upgrade
    global mldsa_upgrade

    if token_dir is not None:
        should_upgrade = False

        if mldsa_upgrade:
            mldsa_upgrade = False

            if record_mldsa and not mldsa_upgrade_incomplete and renpy.config.save_directory is not None:
                with open(os.path.join(token_dir, "upgraded_mldsa.txt"), "a") as f:
                    f.write(renpy.config.save_directory + "\n")


def load_tokens(keys_fn):
    """
    Loads the tokens from the file `keys_fn`, which is expected to be in the
    format produced by `create_token`.
    """

    global signing_keys
    global verifying_keys
    global mldsa_signing_keys
    global mldsa_verifying_keys

    signing_keys = []
    verifying_keys = []
    mldsa_signing_keys = []
    mldsa_verifying_keys = []

    # Load the signing and verifying keys. The ML-DSA kinds are separate from the ECDSA ones, as older versions of
    # Ren'Py read every signing-key line as ECDSA, and the file is shared with them.
    with open(keys_fn, "r") as f:
        for l in f:
            kind, key, _ = decode_line(l)

            if kind == "signing-key":
                sk = ecdsa.SigningKey.from_der(key)
                if sk is not None and sk.verifying_key is not None:
                    signing_keys.append(sk.to_der())  # type: ignore
                    verifying_keys.append(sk.verifying_key.to_der())
            elif kind == "verifying-key":
                verifying_keys.append(key)  # type: ignore
            elif kind == "mldsa-signing-key":
                try:
                    msk = mldsakey.SigningKey.from_der(key)
                except (ValueError, TypeError):
                    continue

                mldsa_signing_keys.append(msk.to_der())
                mldsa_verifying_keys.append(msk.verifying_key.to_der())
            elif kind == "mldsa-verifying-key":
                mldsa_verifying_keys.append(key)  # type: ignore


def check_save_token_key(tk):
    """
    Checks one entry of config.save_token_keys, a base64-encoded verifying key of either algorithm. Returns a tuple of
    the DER encoding of the key and True if the key is ML-DSA. Raises an exception with a helpful message if the entry
    is not a verifying key.
    """

    try:
        k = base64.b64decode(tk)
        vk = mldsakey.verifying_key_from_der(k)

        if isinstance(vk, mldsakey.VerifyingKey):
            return vk.to_der(), True
        else:
            return k, False

    except Exception:
        pass

    for key_class in (mldsakey.SigningKey, ecdsa.SigningKey):
        try:
            sk = key_class.from_der(base64.b64decode(tk))
        except Exception:
            continue

        if sk.verifying_key is not None:
            vk = base64.b64encode(sk.verifying_key.to_der()).decode("utf-8")
        else:
            vk = ""

        raise Exception(
            "In config.save_token_keys, the signing key {!r} was provided, but the verifying key {!r} is required.".format(
                tk, vk
            )
        )

    raise Exception("In config.save_token_keys, the key {!r} is not a valid key.".format(tk))


def init_tokens():
    global token_dir
    global signing_keys
    global verifying_keys
    global should_upgrade
    global mldsa_upgrade
    global mldsa_upgrade_incomplete

    mldsa_upgrade_incomplete = False

    if renpy.config.save_directory is None:
        should_upgrade = True
        return

    # Determine the current save token, and the list of accepted save tokens.
    token_dir = renpy.__main__.path_to_saves(renpy.config.gamedir, "tokens")

    if token_dir is None:
        return

    keys_fn = os.path.join(token_dir, "security_keys.txt")

    if os.path.exists(keys_fn):
        load_tokens(keys_fn)

    if not signing_keys and not mldsa_signing_keys:
        # If there are no signing keys, we create a new token.
        create_token(keys_fn)
        load_tokens(keys_fn)

    elif not mldsa_signing_keys:
        # The file was written by a version of Ren'Py that only had ECDSA keys. Add an ML-DSA key to it, without
        # changing the rest of the file, which those versions also read.
        create_mldsa_key(keys_fn)
        load_tokens(keys_fn)

    # Process config.save_token_keys

    for tk in renpy.config.save_token_keys:
        k, is_mldsa = check_save_token_key(tk)

        if is_mldsa:
            mldsa_verifying_keys.append(k)
        else:
            verifying_keys.append(k)  # type: ignore

    # If the game doesn't use ECDSA, neither upgrade is done. Nothing is recorded, so they're done if that changes.

    if not renpy.config.save_token_ecdsa:
        mldsa_upgrade = False
        should_upgrade = False
        return

    # Determine if we need to add ML-DSA signatures to the current game's saves.

    upgraded_mldsa_txt = os.path.join(token_dir, "upgraded_mldsa.txt")

    if os.path.exists(upgraded_mldsa_txt):
        with open(upgraded_mldsa_txt, "r") as f:
            upgraded_mldsa_games = f.read().splitlines()
    else:
        upgraded_mldsa_games = []

    mldsa_upgrade = renpy.config.save_directory not in upgraded_mldsa_games

    # Determine if we need to upgrade the current game.

    upgraded_txt = os.path.join(token_dir, "upgraded.txt")

    if os.path.exists(upgraded_txt):
        with open(upgraded_txt, "r") as f:
            upgraded_games = f.read().splitlines()
    else:
        upgraded_games = []

    should_upgrade = renpy.config.save_directory not in upgraded_games


def init():
    try:
        init_tokens()
    except Exception:
        renpy.display.log.write("Initializing save token:")
        renpy.display.log.exception()

        import traceback

        traceback.print_exc()


def get_save_token_keys():
    """
    :undocumented:

    Returns the list of save token keys.
    """

    rv = []

    for i in signing_keys:
        sk = ecdsa.SigningKey.from_der(i)

        if sk.verifying_key is not None:
            rv.append(base64.b64encode(sk.verifying_key.to_der()).decode("utf-8"))

    for i in mldsa_signing_keys:
        msk = mldsakey.SigningKey.from_der(i)
        rv.append(base64.b64encode(msk.verifying_key.to_der()).decode("utf-8"))

    return rv
