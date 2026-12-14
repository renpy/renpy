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

from typing import Any

from concurrent.futures import Future
import os
import copy
import hashlib
import time
import zlib
import weakref

import renpy

from renpy.compat.pickle import dumps, loads, find_bad_reduction

# The class that's used to hold the persistent data.


class Persistent(object):
    _preferences: renpy.preferences.Preferences
    "The preferences object."

    _seen_ever: dict[Any, bool]
    "A dict (used as a set) that maps a hashed or unhashed statement name to True if that label has been seen."

    _seen_images: dict[tuple[str, ...], bool]
    "A dict that maps an image name to True if that image has been seen."

    _chosen: dict[tuple[Any, str], bool]
    "A dict that maps a menu choice to True if that choice has been chosen."

    _seen_audio: dict[str, bool]
    "A dict that maps an audio file name to True if that audio file has been seen."

    _seen_translates: set[Any]
    "A set of hashed or unhashed translation identifiers that have been seen."

    def __init__(self):
        self._version = renpy.config.version
        self._update()

    def __setstate__(self, data):
        self.__dict__.update(data)

    def __getstate__(self):
        return self.__dict__

    # Undefined attributes return None.
    def __getattr__(self, attr):
        if attr.startswith("__") and attr.endswith("__"):
            raise AttributeError("Persistent object has no attribute %r" % attr)

        return None

    def _hasattr(self, field_name):
        return field_name in self.__dict__

    def _clear(self, progress=False):
        """
        Resets the persistent data.

        `progress`
            If true, also resets progress data that Ren'Py keeps.
        """

        keys = list(self.__dict__)

        for i in keys:
            if i[0] == "_":
                continue

            del self.__dict__[i]

        if progress:
            self._seen_ever.clear()
            self._seen_images.clear()
            self._chosen.clear()
            self._seen_audio.clear()
            self._seen_translates.clear()

        self._version = renpy.config.version

        renpy.exports.execute_default_statement()

    def _update(self):
        """
        Updates the persistent data to be the latest version of
        the persistent data.
        """

        if self._preferences is None:
            self._preferences = renpy.preferences.Preferences()

        # Initialize the set of statements seen ever.
        if not self._seen_ever:
            self._seen_ever = {}

        # Initialize the set of images seen ever.
        if not self._seen_images:
            self._seen_images = {}

        # Initialize the set of chosen menu choices.
        if not self._chosen:
            self._chosen = {}

        if not self._seen_audio:
            self._seen_audio = {}

        self._seen_audio = {str(i): True for i in self._seen_audio}

        # The set of seen translate identifiers.
        if not self._seen_translates:
            self._seen_translates = set()

        # A map from the name of a field to the time that field was last
        # changed at.
        if self._changed is None:
            self._changed = {
                "_preferences": 0,
                "_seen_ever": 0,
                "_chosen": 0,
                "_seen_audio": 0,
                "_seen_translates": 0,
            }

        if cb := renpy.config.persistent_callback:
            cb(self)


renpy.game.Persistent = Persistent  # type: ignore
renpy.game.persistent = Persistent()


def safe_deepcopy(o, reduction_name: str):
    """
    A "safe" version of deepcopy. If an object doesn't implement __eq__
    correctly, we replace it with its original.

    This tries to ensure we don't constantly find changes in the same
    field.
    """

    try:
        rv = copy.deepcopy(o)
    except Exception as e:
        if bad := find_bad_reduction(**{f"persistent.{reduction_name}": o}):
            e.add_note(f"Perhaps bad reduction in {bad}")

        raise

    if not (o == rv):
        if renpy.config.developer:
            raise Exception("To be persisted, %r must support equality comparison." % o)
        else:
            rv = o

    return rv


# A map from field names to a backup of the field names in the persistent
# object.
backup = {}


def find_changes():
    """
    This finds changes in the persistent object. When it finds a change, it
    backs up that changed, and puts the current time for that field into
    persistent._changed.

    This returns True if there was at least one change, and False
    otherwise.
    """

    rv = False

    now = time.time()

    persistent = renpy.game.persistent
    pvars = vars(persistent)

    fields = set(backup.keys()) | set(pvars.keys())

    for f in fields:
        if f == "_changed":
            continue

        old = backup.get(f, None)
        new = pvars.get(f, None)

        if not (new == old):
            persistent._changed[f] = now  # type: ignore
            backup[f] = safe_deepcopy(new, f)

            rv = True

    return rv


# The reasons given by renpy.savetoken.get_rejection_reason for which the player can choose to load a persistent file.
ASKABLE_REASONS = {"unknown_key", "ecdsa_only", "unsigned"}


def back_up_file(filename: str, data: bytes, reason: str = "damaged") -> None:
    """
    Keeps a copy of a persistent file that could not be loaded, as it will be
    overwritten when the persistent data is next saved. `data` is the contents
    of `filename`. `reason` is why it could not be loaded, either "damaged" or
    a reason returned by renpy.savetoken.get_rejection_reason.

    The copy is placed in the same directory, and is named for its contents,
    as the same file is found again each time the save location is scanned.
    The full path of the first copy is stored in
    renpy.session["persistent_backup"], and the reason it was made in
    renpy.session["persistent_backup_reason"]. The original is left in place,
    as the directory may be synced with other devices.

    If the player can choose to load the file, it is also added to
    renpy.session["_persistent_untrusted"]. This maps the name of each such
    copy to its path, or to None once the player has been asked about it. As
    the name comes from the contents, the player is only asked once about a
    file that is in several save locations.

    An error is logged if possible, and not raised, so that the game still
    starts.
    """

    if not data:
        return

    filename = os.path.abspath(filename)
    digest = hashlib.sha256(data).hexdigest()[:16]
    backup_fn = os.path.join(os.path.dirname(filename), f"persistent-{digest}.bak")
    backup_tmp = backup_fn + renpy.savelocation.tmp

    try:
        with renpy.savelocation.disk_lock:
            is_new = not os.path.exists(backup_fn)

            if is_new:
                try:
                    with open(backup_tmp, "wb") as f:
                        f.write(data)

                    # Not every filesystem allows this, and the copy is more important.
                    try:
                        st = os.stat(filename)
                        os.utime(backup_tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
                    except OSError:
                        pass

                    os.replace(backup_tmp, backup_fn)
                except BaseException:
                    renpy.savetoken.remove_temporary_file(backup_tmp)
                    raise

                renpy.util.expose_file(backup_fn)
                renpy.savelocation.syncfs()

            if "persistent_backup" not in renpy.session:
                renpy.session["persistent_backup"] = backup_fn
                renpy.session["persistent_backup_reason"] = reason

            if reason in ASKABLE_REASONS:
                untrusted = renpy.session.setdefault("_persistent_untrusted", {})
                untrusted.setdefault(os.path.basename(backup_fn), backup_fn)

        if is_new:
            renpy.display.log.write("Persistent data in %s was not loaded. It was copied to %s.", filename, backup_fn)

    except Exception:
        # The log can be on the same full disk.
        try:
            renpy.display.log.write("Backing up persistent data in %s:", filename)
            renpy.display.log.exception()
        except Exception:
            pass


# True if a persistent file has been loaded since Ren'Py started or was last reloaded.
loaded: bool = False

# The SHA-256 digests of the contents of the files that `ask_untrusted` has used since Ren'Py started or was last
# reloaded. These aren't loaded again, as merging the same data twice can be wrong. That could happen if the file could
# not be replaced, and is trusted when it's next scanned, or if the player downloads the same sync again.
used_digests: set[bytes] = set()


def is_used(data: bytes) -> bool:
    """
    Returns True if `data`, the contents of a persistent file, has already
    been used by `ask_untrusted`, either since Ren'Py started or was reloaded,
    or just before `ask_untrusted` restarted it.
    """

    digest = hashlib.sha256(data).digest()

    return digest in used_digests or digest in renpy.session.get("_persistent_used_digests", ())


def decode_file(data: bytes) -> tuple[bytes, str]:
    """
    Given the contents of a persistent file, returns the pickled persistent
    data and the text of the signatures. Raises an exception if the file is
    damaged.
    """

    do = zlib.decompressobj()
    pickled = do.decompress(data)

    # Without this, a file that has been cut short seems to be unsigned.
    if not do.eof:
        raise ValueError("The persistent file is incomplete.")

    return pickled, do.unused_data.decode("utf-8")


def load(filename):
    """
    Loads persistence data from `filename`. Returns None if the data
    could not be loaded, or a Persistent object if it could be
    loaded. A file that exists but could not be loaded is backed up.
    """

    if not os.path.exists(filename):
        return None

    try:
        with open(filename, "rb") as f:
            data = f.read()

    except Exception:
        renpy.display.log.write("Reading persistent.")
        renpy.display.log.exception()
        return None

    return load_data(filename, data)


def load_data(filename: str, data: bytes) -> Persistent | None:
    """
    Loads persistent data from `data`, the contents of the persistent file
    `filename`, which doesn't have to exist. If the data could not be loaded,
    it is backed up in the same directory, and None is returned.
    """

    global loaded

    if is_used(data):
        return None

    # Unserialize the persistent data.
    try:
        s, signatures = decode_file(data)

        if not renpy.savetoken.check_persistent(s, signatures):
            back_up_file(filename, data, renpy.savetoken.get_rejection_reason(s, signatures))
            return None

        persistent = loads(s)

    except Exception:
        try:
            renpy.display.log.write("Loading persistent.")
            renpy.display.log.exception()
        except Exception:
            pass

        back_up_file(filename, data)
        return None

    persistent._update()

    loaded = True

    return persistent


def init():
    """
    Loads the persistent data from disk.

    This performs the initial load of persistent data from the local
    disk, so that we can configure the savelocation system.
    """

    global persistent_mtime

    if renpy.config.early_developer:
        init_debug_pickler()

    filename = os.path.join(renpy.config.savedir, "persistent.new")  # type: ignore
    persistent = load(filename)

    if persistent is None:
        filename = os.path.join(renpy.config.savedir, "persistent")  # type: ignore
        persistent = load(filename)

    if persistent is None:
        persistent = Persistent()
    else:
        persistent_mtime = os.path.getmtime(filename)

    # Create the backup of the persistent data.
    for k, v in persistent.__dict__.items():
        backup[k] = safe_deepcopy(v, k)

    return persistent


def init_debug_pickler():
    import io, pickle

    class DebugPickler(pickle.Pickler):
        safe_types: set[type] = set()

        for d in renpy.python.store_dicts.values():
            for v in d.values():
                if isinstance(v, type):
                    safe_types.add(v)

        def reducer_override(self, obj):  # type: ignore
            t = obj if isinstance(obj, type) else type(obj)

            if t not in self.safe_types and t.__module__.startswith("store"):
                cls = (t.__module__ + "." + t.__qualname__)[6:]
                raise TypeError(f"{cls} is not safe for use in persistent.")

            return NotImplemented  # lets normal reducing take place

    global dumps

    def dumps(o, *args, **kwargs):
        DebugPickler(io.BytesIO(), renpy.compat.pickle.PROTOCOL).dump(o)
        return renpy.compat.pickle.dumps(o, *args, **kwargs)


# A map from field name to merge function.
registry = {}


def register_persistent(field, func):
    """
    :doc: persistent

    Registers a function that is used to merge values of a persistent field
    loaded from disk with values of current persistent object.

    `field`
        The name of a field on the persistent object.

    `function`
        A function that is called with three parameters, `old`, `new`, and
        `current`:

        `old`
            The value of the field in the older object. This is None if that
            object doesn't have the field, as when it comes from an earlier
            version of the game.

        `new`
            The value of the field in the newer object. This can also be
            None.

        `current`
            The value of the field in the current persistent object. This is
            provided for cases where the identity of the object referred to
            by the field can't change. This can also be None.

        The function is expected to return the new value of the field in the
        persistent object.
    """

    registry[field] = func


def default_merge(old, new, current):
    return new


def dictset_merge(old, new, current):
    current.update(old)
    current.update(new)
    return current


register_persistent("_seen_ever", dictset_merge)
register_persistent("_seen_images", dictset_merge)
register_persistent("_seen_audio", dictset_merge)
register_persistent("_chosen", dictset_merge)


def merge(other):
    """
    Merges `other` (which must be a persistent object) into the
    current persistent object.
    """

    now = time.time()

    persistent = renpy.game.persistent

    pvars = persistent.__dict__
    ovars = other.__dict__

    fields = set(pvars.keys()) | set(ovars.keys())

    for f in fields:
        pval = pvars.get(f, None)
        oval = ovars.get(f, None)

        if pval == oval:
            continue

        ptime = persistent._changed.get(f, 0)  # type: ignore

        otime = other._changed.get(f, 0)
        otime = min(now, otime)

        if ptime >= otime:
            new = pval
            old = oval
            t = ptime
        else:
            new = oval
            old = pval
            t = otime

        merge_func = registry.get(f, default_merge)

        # The merge function can change this in place before it fails.
        new_copy = safe_deepcopy(new, f) if (f in registry) else new

        try:
            val = merge_func(old, new, pval)
        except renpy.game.CONTROL_EXCEPTIONS:
            raise
        except Exception:
            if renpy.config.developer:
                raise

            # Losing the rest of the fields would be worse than not combining this one.
            renpy.display.log.write("Merging persistent.%s:", f)
            renpy.display.log.exception()
            val = new_copy

        pvars[f] = val
        backup[f] = safe_deepcopy(val, f)
        persistent._changed[f] = t  # type: ignore


def replace(other: Persistent) -> None:
    """
    Replaces the contents of the current persistent object with those of
    `other`, including the times at which the fields were changed.
    """

    # The store also refers to this object, so it has to be changed in place.
    pvars = vars(renpy.game.persistent)
    pvars.clear()
    pvars.update(vars(other))

    backup.clear()

    for k, v in pvars.items():
        backup[k] = safe_deepcopy(v, k)


def adopt_preferences(keep_translations: bool = False) -> None:
    """
    Copies the preferences in the persistent object into the preferences
    object that is in use, which the store and the clean copy of the store
    also refer to, and makes the persistent object refer to that one again.
    This is called after `replace` or `merge` has changed the preferences.

    Mixers that the new preferences don't have, as when they come from an
    earlier version of the game, keep their volumes.

    `keep_translations`
        If True, the language and the resource path translations aren't
        changed. If False, the caller is responsible for applying them if they
        were. A new language needs renpy.change_language, which runs the
        translations of styles and Python, and new resource path translations
        need renpy.free_memory, which clears the images in use.
    """

    persistent = renpy.game.persistent

    if persistent._preferences is renpy.game.preferences:
        return

    old = vars(renpy.game.preferences)
    new = dict(vars(persistent._preferences))

    for k in ("volumes", "mute"):
        for mixer, value in old[k].items():
            new[k].setdefault(mixer, value)

    if keep_translations:
        for k in ("language", "resource_path_translations"):
            new[k] = old[k]

    old.update(new)

    for k in set(old) - set(new):
        del old[k]

    persistent._preferences = renpy.game.preferences

    # What was kept isn't a change made by the player. If it was found as one, two running copies of a game that use
    # different languages would keep replacing each other's preferences.
    backup["_preferences"] = safe_deepcopy(persistent._preferences, "_preferences")


def count_seen_translates() -> None:
    """
    Sets the count of dialogue blocks that have been seen from the persistent
    data.
    """

    seen = renpy.game.persistent._seen_translates

    renpy.game.seen_translates_count = sum(
        1 for i in renpy.game.script.translator.default_translates if i in seen or renpy.astsupport.hash64(i) in seen
    )


def ask_player(message: str) -> bool:
    """
    Asks the player a yes/no question in a new context, and returns True if
    the answer is yes.
    """

    return bool(renpy.exports.invoke_in_new_context(renpy.store.layout.invoke_yesno_prompt, None, message))


def load_untrusted(filename: str, trusted_keys: list[bytes]) -> Persistent | None:
    """
    Asks the player if the persistent data in `filename`, which was not
    trusted when it was found, should be loaded, and if the device that signed
    it should be trusted from now on. Returns the persistent data, or None if
    the player declined or the data could not be loaded.

    The data is not unpickled until the player agrees, as a pickle can run
    arbitrary code.

    `trusted_keys`
        The DER-encoded ML-DSA keys of the devices that the player has chosen
        to trust while being asked. Data signed by these is loaded without
        asking. If the player trusts the device, its keys are added to this.
    """

    try:
        with open(filename, "rb") as f:
            data = f.read()

        pickled, signatures = decode_file(data)
    except Exception:
        renpy.display.log.write("Reading untrusted persistent data from %s:", filename)
        renpy.display.log.exception()
        return None

    _ecdsa_keys, mldsa_keys = renpy.savetoken.get_keys_from_signatures(pickled, signatures)

    is_trusted = renpy.savetoken.check_persistent(pickled, signatures) or any(i in trusted_keys for i in mldsa_keys)

    if not is_trusted:
        if renpy.savetoken.get_rejection_reason(pickled, signatures) not in ASKABLE_REASONS:
            return None

        if not ask_player(renpy.store.gui.UNKNOWN_PERSISTENT):
            return None

    try:
        persistent = loads(pickled)

        if not isinstance(persistent, Persistent):
            raise TypeError(f"Expected a Persistent object, not {type(persistent)!r}.")

    except renpy.game.CONTROL_EXCEPTIONS:
        raise
    except Exception:
        renpy.display.log.write("Loading untrusted persistent data from %s:", filename)
        renpy.display.log.exception()
        return None

    persistent._update()

    if not is_trusted and mldsa_keys and ask_player(renpy.store.gui.TRUST_TOKEN):
        trusted_keys.extend(mldsa_keys)

    used_digests.add(hashlib.sha256(data).digest())

    return persistent


def save_for_restart() -> bool:
    """
    Saves the persistent data. Returns True if it will be loaded, and trusted,
    after Ren'Py restarts.
    """

    if not renpy.config.save_persistent or not should_save_persistent:
        return False

    # This logs errors, and checks that there is somewhere to save to.
    if not renpy.savetoken.resign_persistent():
        return False

    # If there are no signing keys, the data would be rejected.
    return renpy.savetoken.check_persistent(b"", renpy.savetoken.sign_data(b""))


# True while the player is being asked about untrusted persistent data. The interactions that ask must not merge or find
# changes in the persistent data, as that would give default values new change times.
asking: bool = False

# True until the player has been asked, when the game starts, about untrusted persistent data.
starting: bool = True


def should_hold_save() -> bool:
    """
    Returns True if the game is starting, and there are untrusted persistent
    files that the player has yet to be asked about. The persistent data isn't
    saved then, as that would replace the files, and the player would not be
    asked the next time if they quit without answering.
    """

    if not starting:
        return False

    # The scan thread can add files.
    with renpy.savelocation.disk_lock:
        return any(renpy.session.get("_persistent_untrusted", {}).values())


def ask_about_files(trusted_keys: list[bytes]) -> list[Persistent]:
    """
    Asks the player about each untrusted persistent file they have not been
    asked about since Ren'Py started. Returns the data from the files the
    player accepted, and adds the keys the player trusted to `trusted_keys`.
    """

    global asking

    # A prompt would stop unattended tests, and some games, such as the launcher, don't have a way to ask.
    if renpy.exports.is_in_test() or getattr(renpy.store.layout, "yesno_prompt", None) is None:
        return []

    rv: list[Persistent] = []

    # The names of the files in rv.
    accepted: set[str] = set()

    asking = True

    try:
        while True:
            # The scan thread can add files while the player is being asked.
            with renpy.savelocation.disk_lock:
                untrusted = renpy.session.get("_persistent_untrusted", {})
                name = next((k for k, fn in untrusted.items() if fn is not None and k not in accepted), None)

                if name is None:
                    # This waits until every question is answered, as a reload before that loses the accepted data.
                    untrusted.update(dict.fromkeys(accepted))
                    return rv

                filename = untrusted[name]

            other = load_untrusted(filename, trusted_keys)

            if other is not None:
                rv.append(other)
                accepted.add(name)
            else:
                with renpy.savelocation.disk_lock:
                    untrusted[name] = None

    finally:
        asking = False


def ask_untrusted(startup: bool = False, synced: tuple[str, bytes] | None = None) -> bool:
    """
    Asks the player about each persistent file that was not loaded because it
    isn't trusted, and that the player has not been asked about since Ren'Py
    started. The data in the files that the player accepts is then used.

    If no other persistent data has been loaded, the accepted data replaces
    the persistent data, which only has default values, and Ren'Py restarts so
    that init code runs with it. This raises UtterRestartException. Otherwise,
    the accepted data is merged into the persistent data.

    `startup`
        True if the game is starting. If False, the data is always merged if
        the player is in the game or has seen new dialogue, as replacing the
        data and restarting would lose progress.

    `synced`
        If not None, a tuple of the name and contents of a persistent file
        that the player has asked for by downloading a sync. The file doesn't
        have to exist. The player is asked about it if it isn't trusted, and
        it's used without asking if it is.

    Returns True if the persistent data was changed. The caller is responsible
    for changing the language if the language preference has changed.
    """

    global loaded, starting

    # Loading the synced data sets loaded, so decide this first.
    should_replace = not loaded and (startup or (renpy.store.main_menu and not renpy.game.new_translates_count))

    accepted: list[Persistent] = []
    path_translations = dict(renpy.game.preferences.resource_path_translations)

    # If the data isn't trusted, this adds it to the files to ask about.
    if synced is not None:
        other = load_data(*synced)

        if other is not None:
            accepted.append(other)
        else:
            synced = None

    # Save the player's changes, as the game can be closed while asking. This also gives them the right times for the
    # merge. When the game is starting, the changes are mostly default values, which should not replace accepted ones.
    if not startup:
        update(True)

    trusted_keys: list[bytes] = []

    # If the player leaves without answering, this raises an exception. That leaves starting as it is, so the files
    # aren't replaced on the way out.
    accepted.extend(ask_about_files(trusted_keys))

    starting = False

    if not accepted:
        return False

    try:
        if should_replace:
            replace(accepted.pop())

        for other in accepted:
            merge(other)
    finally:
        adopt_preferences()

    loaded = True

    if synced is not None:
        used_digests.add(hashlib.sha256(synced[1]).digest())

    will_restart = False

    try:
        if should_replace:
            will_restart = save_for_restart()
        else:
            update(True)
    finally:
        # Saving can first merge data that was scanned while asking.
        count_seen_translates()

    # This waits until the files have been replaced, so that a scan doesn't find them trusted and merge them again.
    try:
        renpy.savetoken.add_verifying_keys(mldsa_keys=trusted_keys)
    except OSError:
        renpy.display.log.write("Trusting the device that created persistent data:")
        renpy.display.log.exception()

    if will_restart:
        # Safe mode is normally only entered once, but the player has yet to see the screen that chooses the renderer.
        if renpy.display.interface is not None and renpy.display.interface.safe_mode:
            renpy.session["_safe_mode"] = True

        # The data is in the saved file, so it must not be merged into it if the player downloads the same sync again.
        renpy.session.setdefault("_persistent_used_digests", set()).update(used_digests)

        renpy.exports.utter_restart()

    # If the data would not be loaded after a restart, use it as it is.
    if should_replace:
        renpy.exports.execute_default_statement()

    if renpy.game.preferences.resource_path_translations != path_translations:
        renpy.exports.free_memory()

    return True


# The mtime of the most recently processed savefile.
persistent_mtime = 0


def check_update():
    """
    Checks to see if we need to run update. If we do, runs update and
    restarts the interaction.
    """

    return renpy.asynctask.run_sync(check_update_task(background=False))


def check_update_task(*, background=True):
    """
    Cooperatively checks for new persistent data and restarts the interaction
    after merging it.
    """

    if asking:
        return

    for mtime, _data in renpy.loadsave.location.load_persistent():
        if mtime > persistent_mtime:
            break
    else:
        if pending_save:
            yield from update_task(background=background)
        return

    yield from update_task(background=background)
    renpy.exports.restart_interaction()


def update(force_save=False):
    """
    Loads the persistent data from persistent files that are newer than
    persistent_mtime, and merges it into the persistent object.
    """

    return renpy.asynctask.run_sync(update_task(force_save, background=False))


def update_task(force_save=False, *, background=True):
    """
    Cooperatively updates the persistent data, yielding between costly steps.
    This does nothing while the player is being asked about untrusted data.
    """

    if asking:
        return

    global persistent_mtime, pending_save

    # While saves are held, the changes are mostly default values, and giving them new change times would make them
    # replace values in the data the player is about to be asked about. They are found once the player has answered.
    need_save = (not should_hold_save() and find_changes()) or force_save or pending_save
    pending_save = need_save

    yield

    # A list of (mtime, other) pairs, where other is a persistent file
    # we might want to merge in.
    pairs = renpy.loadsave.location.load_persistent(consume=True)
    pairs.sort(key=lambda a: a[0])

    # Deals with the case where we don't have any persistent data for
    # some reason.
    mtime = persistent_mtime

    for mtime, other in pairs:
        if mtime <= persistent_mtime:
            continue

        if other is None:
            continue

        try:
            merge(other)
        finally:
            # Once the game has started, the language can't be changed here, as that has to happen between statements.
            adopt_preferences(keep_translations=not starting)

    with renpy.savelocation.disk_lock:
        persistent_mtime = max(persistent_mtime, mtime)

    if need_save:
        yield
        yield from save_task(background=background, can_hold=True)


should_save_persistent = True

# Retains a write not yet submitted across interaction task cancellation.
pending_save = False


def save():
    """
    Saves the persistent data to disk.
    """

    return renpy.asynctask.run_sync(save_task(background=False))


def _background_save_completed(write):
    global persistent_mtime

    if write.exception() is None:
        mtime = write.result()
        if mtime is not None:
            with renpy.savelocation.disk_lock:
                persistent_mtime = max(persistent_mtime, mtime)


def save_task(*, background=True, can_hold=False):
    """
    Cooperatively saves the persistent data, yielding between costly steps.
    With background enabled, returns after submitting the filesystem write.

    If `can_hold` is true, nothing is written, and the save stays pending,
    while `should_hold_save` returns True.
    """

    global persistent_mtime, pending_save

    if not renpy.config.save_persistent:
        pending_save = False
        return

    if not should_save_persistent:
        pending_save = False
        return

    pending_save = True

    try:
        data = dumps(renpy.game.persistent, bad_reduction_name="persistent")
        yield
        compressed = zlib.compress(data, 3)
        yield
        compressed += renpy.savetoken.sign_data(data).encode("utf-8")
        yield

        # This is checked last, as the scan thread can find an untrusted file at any time.
        if can_hold and should_hold_save():
            return

        if background:
            write = renpy.loadsave.location.save_persistent(compressed, background=True)
            if isinstance(write, Future):
                write.add_done_callback(_background_save_completed)
                pending_save = False
                return
        else:
            renpy.loadsave.location.save_persistent(compressed)
    except Exception:
        if renpy.config.developer:
            raise

        renpy.display.log.write("Writing persistent.")
        renpy.display.log.exception()
        return

    # Prevent updates just after save
    for mtime, _data in renpy.loadsave.location.load_persistent():
        with renpy.savelocation.disk_lock:
            persistent_mtime = max(persistent_mtime, mtime)

    pending_save = False


################################################################################
# MultiPersistent
################################################################################

# `_MultiPersistent` instances from `MultiPersistent` calls.
MP_instances = weakref.WeakSet()


def save_MP():
    """
    Called `save` for each `_MultiPersistent` instance.
    """
    for instance in MP_instances:
        instance.save()


def save_on_quit_MP():
    """
    Called `save` for each `_MultiPersistent` instance to be saved on exit.
    """
    for instance in MP_instances:
        if instance._save_on_quit:
            instance.save()


def get_MP(name):
    """
    Returns `_MultiPersistent` instance if exists.
    """
    for instance in MP_instances:
        if instance._name == name:
            return instance


class _MultiPersistent(object):
    _filename = ""
    _name = ""
    _save_on_quit = False

    def __getstate__(self):
        state = self.__dict__.copy()
        del state["_filename"]
        del state["_name"]
        del state["_save_on_quit"]
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)

    def __getattr__(self, name):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError()

        return None

    def save(self):
        try:
            data = dumps(self, bad_reduction_name=f"MultiPersistent({self._name})")
        except Exception:
            if renpy.config.developer:
                raise
            else:
                renpy.display.log.write("Writing persistent.")
                renpy.display.log.exception()
                return

        try:
            fn = self._filename
            with open(fn + ".new", "wb") as f:
                f.write(data)
        except OSError as e:
            if renpy.config.developer:
                raise e
        else:
            renpy.loadsave.safe_rename(fn + ".new", fn, keep_from=True)


def MultiPersistent(name, save_on_quit=False):
    """
    Returns `_MultiPersistent` object.
    """

    if not renpy.game.context().init_phase:
        raise Exception("MultiPersistent objects must be created during the init phase.")

    rv = get_MP(name)
    if rv is not None:
        return rv

    if "RENPY_MULTIPERSISTENT" in os.environ:
        files = [os.environ["RENPY_MULTIPERSISTENT"]]

    elif renpy.android or renpy.ios:
        # Due to the security policy of mobile devices, we store MultiPersistent
        # in the same place as common persistent.
        # This is better than not working at all.
        files = [renpy.config.savedir]

    elif renpy.windows:
        files = [os.path.expanduser("~/RenPy/Persistent")]

        if "APPDATA" in os.environ:
            files.append(os.path.join(os.environ["APPDATA"], "RenPy", "persistent"))

    elif renpy.macintosh:
        files = [os.path.expanduser("~/.renpy/persistent"), os.path.expanduser("~/Library/RenPy/persistent")]
    else:
        files = [os.path.expanduser("~/.renpy/persistent")]

    # Make the new persistent directory, why not?
    try:
        os.makedirs(files[-1])  # type: ignore
    except Exception:
        pass

    data = None

    # Find the first file that actually exists. Otherwise, use the last
    # file.
    for fn in files:
        fn = os.path.join(fn, name)  # type: ignore
        if os.path.isfile(fn):
            try:
                with open(fn, "rb") as mpf:
                    data = mpf.read()
                break
            except Exception:
                pass

    rv = _MultiPersistent()

    if data is not None:
        try:
            rv = loads(data)
        except Exception:
            renpy.display.log.write("Loading MultiPersistent at %r:" % fn)  # type: ignore
            renpy.display.log.exception()

    rv._filename = fn  # type: ignore
    rv._name = name
    rv._save_on_quit = save_on_quit

    MP_instances.add(rv)

    return rv


renpy.loadsave._MultiPersistent = _MultiPersistent  # type: ignore
renpy.loadsave.MultiPersistent = MultiPersistent  # type: ignore
