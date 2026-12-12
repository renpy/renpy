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

# This contains various Displayables that handle events.

from __future__ import division, absolute_import, with_statement, print_function, unicode_literals
from renpy.compat import PY2, basestring, bchr, bord, chr, open, pystr, range, round, str, tobytes, unicode  # *
from typing import Any, Callable

from bisect import bisect_right
import json
import math
import re

import renpy.pygame as pygame
import renpy
from renpy.display.render import render, Render

try:
    import emscripten
except ImportError:
    emscripten = None


def compile_event(key, keydown):
    """
    Compiles a keymap entry into a python expression.

    keydown determines if we are dealing with keys going down (press),
    or keys going up (release).
    """

    # Lists or tuples get turned into or expressions.
    if isinstance(key, (list, tuple)):
        if not key:
            return "(False)"

        return "(" + " or ".join([compile_event(i, keydown) for i in key]) + ")"

    # If it's in config.keymap, compile what's in config.keymap.
    if key in renpy.config.keymap:
        return compile_event(renpy.config.keymap[key], keydown)

    if key in renpy.config.default_keymap:
        return compile_event(renpy.config.default_keymap[key], keydown)

    if key is None:
        return "(False)"

    part = key.split("_")

    MODIFIERS = {
        "keydown",
        "keyup",
        "repeat",
        "alt",
        "meta",
        "shift",
        "noshift",
        "ctrl",
        "osctrl",
        "caps",
        "nocaps",
        "num",
        "nonum",
        "any",
        "anyrepeat",
        "anymod",
    }
    modifiers = set()

    while part[0] in MODIFIERS:
        modifiers.add(part.pop(0))

    key = "_".join(part)

    if key in renpy.config.key_aliases:
        part = renpy.config.key_aliases[key].split("_")

        while part[0] in MODIFIERS:
            modifiers.add(part.pop(0))

        key = "_".join(part)

    if "keydown" in modifiers:
        keydown = True
    elif "keyup" in modifiers:
        keydown = False

    # Deal with the Joystick / Gamepad.
    if part[0] == "joy" or part[0] == "pad":
        return "(False)"

    # Determine the type of the event to check.
    mouse = False

    if part[0] == "mouseup":
        mouse = True
        rv = "(ev.type == %d" % pygame.MOUSEBUTTONUP

        if not keydown:
            return "(False)"

    elif part[0] == "mousedown":
        mouse = True

        if keydown:
            rv = "(ev.type == %d" % pygame.MOUSEBUTTONDOWN
        else:
            rv = "(ev.type == %d" % pygame.MOUSEBUTTONUP

    elif keydown:
        rv = "(ev.type == %d" % pygame.KEYDOWN

    else:
        rv = "(ev.type == %d" % pygame.KEYUP

    if not mouse:
        if "repeat" in modifiers:
            rv += " and (ev.repeat)"
        elif "any" in modifiers or "anyrepeat" in modifiers:
            pass
        else:
            rv += " and (not ev.repeat)"

    if not "anymod" in modifiers:
        if key not in ["K_LALT", "K_RALT"]:
            if "alt" in modifiers or (renpy.macintosh and "osctrl" in modifiers):
                rv += " and (ev.mod & %d)" % pygame.KMOD_ALT
            else:
                rv += " and not (ev.mod & %d)" % pygame.KMOD_ALT

        if key not in ["K_LGUI", "K_RGUI"]:
            if "meta" in modifiers:
                rv += " and (ev.mod & %d)" % pygame.KMOD_META
            else:
                rv += " and not (ev.mod & %d)" % pygame.KMOD_META

        if key not in ["K_LCTRL", "K_RCTRL"]:
            if "ctrl" in modifiers or (not renpy.macintosh and "osctrl" in modifiers):
                rv += " and (ev.mod & %d)" % pygame.KMOD_CTRL
            else:
                rv += " and not (ev.mod & %d)" % pygame.KMOD_CTRL

    if key not in ["K_LSHIFT", "K_RSHIFT"]:
        if "shift" in modifiers:
            rv += " and (ev.mod & %d)" % pygame.KMOD_SHIFT

        if "noshift" in modifiers:
            rv += " and not (ev.mod & %d)" % pygame.KMOD_SHIFT

    if key not in ["K_CAPSLOCK"]:
        if "caps" in modifiers:
            rv += " and (ev.mod & %d)" % pygame.KMOD_CAPS

        if "nocaps" in modifiers:
            rv += " and not (ev.mod & %d)" % pygame.KMOD_CAPS

    if key not in ["K_NUMLOCK"]:
        if "num" in modifiers:
            rv += " and (ev.mod & %d)" % pygame.KMOD_NUM

        if "nonum" in modifiers:
            rv += " and not (ev.mod & %d)" % pygame.KMOD_NUM

    if part[0] == "mousedown":
        if len(part) != 2:
            raise Exception("Invalid key specifier %s" % key)

        rv += " and ev.button == %d)" % int(part[1])

    elif part[0] == "mouseup":
        if len(part) != 2:
            raise Exception("Invalid key specifier %s" % key)

        rv += " and ev.button == %d)" % (int(part[1]))

    elif len(part) == 1:
        if len(part[0]) != 1:
            if renpy.config.developer:
                raise Exception("Invalid key specifier %s" % key)
            else:
                return "(False)"

        rv += " and ev.unicode == %r)" % part[0]

    else:
        if part[0] != "K":
            if renpy.config.developer:
                raise Exception("Invalid key specifier %s" % key)
            else:
                return "(False)"

        rv += " and ev.key == %d)" % (getattr(pygame.constants, key))  # type: ignore

    return rv


# These store a lambda for each compiled key in the system.
event_cache = {}
keyup_cache = {}


def init_keymap():
    """
    Initializes the keymap cache. This is called by the display module.
    """

    for binding_list in renpy.config.pad_bindings.values():
        for binding in binding_list:
            renpy.config.keymap.setdefault(binding, [])

    for keysym in renpy.config.keymap:
        check_code = eval("lambda ev : " + compile_event(keysym, True), globals())
        event_cache[keysym] = check_code

        check_code = eval("lambda ev : " + compile_event(keysym, False), globals())
        keyup_cache[keysym] = check_code


def clear_keymap_cache():
    """
    :doc: keymap

    Clears the keymap cache. This allows changes to :var:`config.keymap` to
    take effect without restarting Ren'Py.
    """

    event_cache.clear()
    keyup_cache.clear()


def queue_event(name, up=False, **kwargs):
    """
    :doc: other

    Queues an event with the given name. `Name` should be one of the event
    names in :var:`config.keymap`, or a list of such names.

    `up`
        This should be False when the event begins (for example, when a keyboard
        button is pressed.) It should be True when the event ends (when the
        button is released.)

    The event is queued at the time this function is called. This function will
    not work to replace an event with another - doing so will change event order.
    (Use :var:`config.keymap` instead.)

    This method is threadsafe.
    """

    # Avoid queueing events before we're ready.
    if not renpy.display.interface:
        return

    if not isinstance(name, (list, tuple)):
        name = [name]

    data = {"eventnames": name, "up": up}
    data.update(kwargs)

    ev = pygame.event.Event(renpy.display.core.EVENTNAME, data)
    pygame.event.post(ev)


def map_event(ev, keysym):
    """
    :doc: udd_utility

    Returns true if the pygame event `ev` matches `keysym`

    `keysym`
        One of:

        * The name of a keybinding in :var:`config.keymap`.
        * A keysym, as documented in the :ref:`keymap` section.
        * A list containing one or more keysyms.
    """

    if ev.type == renpy.display.core.EVENTNAME:
        if isinstance(keysym, list):
            for k in keysym:
                if (k in ev.eventnames) and not ev.up:
                    return True
        else:
            if (keysym in ev.eventnames) and not ev.up:
                return True
        return False

    if isinstance(keysym, list):
        keysym = tuple(keysym)

    check_code = event_cache.get(keysym, None)
    if check_code is None:
        check_code = eval("lambda ev : " + compile_event(keysym, True), globals())
        event_cache[keysym] = check_code

    return check_code(ev)


def map_keyup(ev, keysym):
    """Returns true if the event matches the named keycode being released."""

    if ev.type == renpy.display.core.EVENTNAME:
        if (keysym in ev.eventnames) and ev.up:
            return True

    if isinstance(keysym, list):
        keysym = tuple(keysym)

    check_code = keyup_cache.get(keysym, None)
    if check_code is None:
        check_code = eval("lambda ev : " + compile_event(keysym, False), globals())
        keyup_cache[keysym] = check_code

    return check_code(ev)


def skipping(ev):
    """
    This handles setting skipping in response to the press of one of the
    CONTROL keys. The library handles skipping in response to TAB.
    """

    if not renpy.config.allow_skipping:
        return

    if not renpy.store._skipping:
        return

    if map_event(ev, "skip"):
        if (renpy.game.interface.text_rect is None) or renpy.config.skip_during_text:
            renpy.config.skipping = "slow"
            renpy.exports.restart_interaction()

    if map_keyup(ev, "skip") or map_event(ev, "stop_skipping"):
        renpy.config.skipping = None
        renpy.exports.restart_interaction()

    return


def inspector(ev):
    return map_event(ev, "inspector")


##############################################################################
# Utility functions for dealing with actions.


def predict_action(var):
    """
    Predicts some of the actions that may be caused by a variable.
    """

    if var is None:
        return

    if isinstance(var, renpy.ui.Action):
        var.predict()

    if isinstance(var, (list, tuple)):
        for i in var:
            predict_action(i)


def run(action, *args, **kwargs):
    """
    :doc: run
    :name: renpy.run
    :args: (action)

    Run an action or list of actions. A single action is called with no
    arguments, a list of actions is run in order using this function, and
    None is ignored.

    Returns the result of the last action to return a value.
    """

    if action is None:
        return None

    if isinstance(action, (list, tuple)):
        rv = None

        for i in action:
            new_rv = run(i, *args, **kwargs)

            if new_rv is not None:
                rv = new_rv

        return rv

    return action(*args, **kwargs)


def run_unhovered(var):
    """
    Calls the unhovered method on the variable, if it exists.
    """

    if var is None:
        return None

    if isinstance(var, (list, tuple)):
        for i in var:
            run_unhovered(i)

        return

    f = getattr(var, "unhovered", None)
    if f is not None:
        f()


def run_periodic(var, st):
    if isinstance(var, (list, tuple)):
        rv = None

        for i in var:
            v = run_periodic(i, st)

            if (v is not None) and (rv is None or v < rv):
                rv = v

        return rv

    if isinstance(var, renpy.ui.Action):
        return var.periodic(st)


def get_tooltip(action):
    if isinstance(action, (list, tuple)):
        for i in action:
            rv = get_tooltip(i)
            if rv is not None:
                return rv

        return None

    func = getattr(action, "get_tooltip", None)
    if func is None:
        return None

    return func()


def get_mouse(action):
    if isinstance(action, (list, tuple)):
        for i in action:
            rv = get_mouse(i)
            if rv is not None:
                return rv

        return None

    func = getattr(action, "get_mouse", None)
    if func is None:
        return None

    return func()


def is_selected(action):
    """
    :name: renpy.is_selected
    :doc: run

    Returns a true value if the provided action or list of actions
    indicates it is selected, and false otherwise.
    """

    if isinstance(action, (list, tuple)):
        for i in action:
            if isinstance(i, renpy.store.SelectedIf):  # type: ignore
                return i.get_selected()
        return any(is_selected(i) for i in action)

    elif isinstance(action, renpy.ui.Action):
        return action.get_selected()
    else:
        return False


def is_sensitive(action):
    """
    :name: renpy.is_sensitive
    :doc: run

    Returns a true value if the provided action or list of actions
    indicates it is sensitive, and false otherwise.
    """

    if isinstance(action, (list, tuple)):
        for i in action:
            if isinstance(i, renpy.store.SensitiveIf):  # type: ignore
                return i.get_sensitive()
        return all(is_sensitive(i) for i in action)

    elif isinstance(action, renpy.ui.Action):
        return action.get_sensitive()
    else:
        return True


def alt(clicked):
    if isinstance(clicked, (list, tuple)):
        rv = []

        for i in clicked:
            t = alt(i)
            if t is not None:
                rv.append(t)

        if rv:
            return " ".join(rv)
        else:
            return None

    if isinstance(clicked, renpy.ui.Action):
        return clicked.alt
    else:
        return None


##############################################################################
# Special-Purpose Displayables


class Keymap(renpy.display.layout.Null):
    """
    This is a behavior that maps keys to actions that are called when
    the key is pressed. The keys are specified by giving the appropriate
    k_constant from pygame.constants, or the unicode for the key.
    """

    capture = True
    _box_skip = True

    def __init__(self, replaces=None, activate_sound=None, capture=True, **keymap):
        if activate_sound is not None:
            super(Keymap, self).__init__(style="default", activate_sound=activate_sound)
        else:
            super(Keymap, self).__init__(style="default")

        self.keymap = keymap
        self.capture = capture

    def event(self, ev, x, y, st):
        # This field is created by Button.
        if getattr(ev, "_suppressed", False):
            return

        for name, action in self.keymap.items():
            if map_event(ev, name):
                renpy.exports.play(self.style.activate_sound)

                rv = run(action)

                if rv is not None:
                    return rv

                if self.capture:
                    raise renpy.display.core.IgnoreEvent()

    def predict_one_action(self):
        for i in self.keymap.values():
            predict_action(i)


class RollForward(renpy.display.layout.Null):
    """
    This behavior implements rollforward.
    """

    def __init__(self, value, **properties):
        super(RollForward, self).__init__(**properties)
        self.value = value

    def event(self, ev, x, y, st):
        if map_event(ev, "rollforward"):
            return renpy.exports.roll_forward_core(self.value)


class PauseBehavior(renpy.display.layout.Null):
    """
    This is a class implementing the Pause behavior, which is to
    return a value after a certain amount of time has elapsed.
    """

    voice = False
    modal = False
    self_voice = False

    def __init__(self, delay, result=False, voice=False, self_voicing=False, modal=None, **properties):
        super(PauseBehavior, self).__init__(**properties)

        self.delay = delay
        self.result = result
        self.voice = voice
        self.self_voicing = self_voicing
        self.modal = (renpy.config.modal_blocks_pause) if (modal is None) else modal

    def event(self, ev, x, y, st):
        if ev.type == renpy.display.core.TIMEEVENT:
            if ev.modal and self.modal:
                renpy.game.interface.timeout(max(self.delay - st, 0))
                return

            if st >= self.delay:
                if self.self_voicing and renpy.config.nw_voice:
                    if renpy.display.tts.is_active() or not renpy.config.afm_callback():
                        renpy.game.interface.timeout(0.05)
                        return

                if self.voice and renpy.config.nw_voice:
                    if not renpy.config.afm_callback():
                        renpy.game.interface.timeout(0.05)
                        return

                # If we have been drawn since the timeout, simply return
                # true. Otherwise, force a redraw, and return true when
                # it comes back.
                if renpy.game.interface.drawn_since(st - self.delay):
                    return self.result
                else:
                    renpy.game.interface.force_redraw = True

        renpy.game.interface.timeout(max(self.delay - st, 0))


class PredictPauseBehavior(renpy.display.layout.Null):
    """
    This behavior implements a pause that will last until Interface.force_prediction
    becomes False, meaning that everything that can be predicted has been predicted
    and loaded.
    """

    def __init__(self, **properties):
        super(PredictPauseBehavior, self).__init__(**properties)

    def event(self, ev, x, y, st):
        if not renpy.display.interface.force_prediction:
            return False

        renpy.game.interface.timeout(0)


class SoundStopBehavior(renpy.display.layout.Null):
    """
    This is a class implementing the sound stop behavior,
    which is to return False when a sound is no longer playing
    on the named channel.
    """

    def __init__(self, channel, result=False, **properties):
        super(SoundStopBehavior, self).__init__(**properties)

        self.channel = channel
        self.result = result

    def event(self, ev, x, y, st):
        if not renpy.audio.music.get_playing(self.channel):
            return self.result

        renpy.game.interface.timeout(0.025)


class SayBehavior(renpy.display.layout.Null):
    """
    This is a class that implements the say behavior,
    which is to return True (ending the interaction) if
    the user presses space or enter, or clicks the left
    mouse button.
    """

    focusable = True
    text_tuple = None

    dismiss_unfocused = ["dismiss_unfocused"]
    dialogue_pause = None

    def __init__(
        self,
        default=True,
        afm=None,
        dismiss=["dismiss"],
        allow_dismiss=None,
        dismiss_unfocused=["dismiss_unfocused"],
        dialogue_pause=None,
        **properties,
    ):
        super(SayBehavior, self).__init__(default=default, **properties)

        if not isinstance(dismiss, (list, tuple)):
            dismiss = [dismiss]

        if not isinstance(dismiss_unfocused, (list, tuple)):
            dismiss_unfocused = [dismiss_unfocused]

        if afm is not None:
            self.afm_length = len(afm)
        else:
            self.afm_length = None

        # What keybindings lead to dismissal?
        self.dismiss = dismiss
        self.dismiss_unfocused = dismiss_unfocused

        self.allow_dismiss = allow_dismiss

        self.dialogue_pause = dialogue_pause

    def _tts_all(self, raw: bool) -> str:
        raise renpy.display.tts.TTSRoot()

    def set_text(self, *args):
        self.text_tuple = args

        self.afm_length = 1

        for text in args:
            try:
                afm_text = text.text[0][text.afm_start : text.end]
                afm_text = renpy.text.extras.filter_text_tags(afm_text, allow=[])
                self.afm_length += max(len(afm_text), 1)
            except Exception:
                self.afm_length += max(text.end - text.start, 1)

    def event(self, ev, x, y, st):
        if self.afm_length and renpy.game.preferences.afm_time and renpy.game.preferences.afm_enable:
            afm_delay = (
                1.0 * (renpy.config.afm_bonus + self.afm_length) / renpy.config.afm_characters
            ) * renpy.game.preferences.afm_time

            if self.dialogue_pause is not None:
                afm_delay += self.dialogue_pause

            if self.text_tuple is not None:
                max_time = 0

                for t in self.text_tuple:
                    max_time = max(max_time, t.get_time())

                afm_delay += max_time

            if ev.type == renpy.display.core.TIMEEVENT and ev.modal:
                return None

            if st > afm_delay:
                if not renpy.display.tts.is_active() and (not renpy.game.preferences.self_voicing or self.is_focused()):
                    if (not renpy.config.afm_callback) or renpy.config.afm_callback():
                        return True

                renpy.game.interface.timeout(0.1)

            else:
                renpy.game.interface.timeout(afm_delay - st)

        dismiss = [(i, True) for i in self.dismiss] + [(i, False) for i in self.dismiss_unfocused]  # type: ignore

        for dismiss_event, check_focus in dismiss:
            if map_event(ev, dismiss_event):
                if renpy.display.focus.get_grab() is not None:
                    continue

                if check_focus and not self.is_focused():
                    continue

                if renpy.config.skipping:
                    renpy.config.skipping = None
                    renpy.exports.restart_interaction()
                    raise renpy.display.core.IgnoreEvent()

                if not renpy.config.enable_rollback_side:
                    rollback_side = "disable"
                elif renpy.exports.variant("mobile"):
                    rollback_side = renpy.game.preferences.mobile_rollback_side
                else:
                    rollback_side = renpy.game.preferences.desktop_rollback_side

                if ev.type == pygame.MOUSEBUTTONUP:
                    percent = 1.0 * x / renpy.config.screen_width

                    if rollback_side == "left":
                        if percent < renpy.config.rollback_side_size:
                            renpy.exports.rollback()
                            raise renpy.display.core.IgnoreEvent()

                    elif rollback_side == "right":
                        if (1.0 - percent) < renpy.config.rollback_side_size:
                            renpy.exports.rollback()
                            raise renpy.display.core.IgnoreEvent()

                if (
                    renpy.game.preferences.using_afm_enable
                    and renpy.game.preferences.afm_enable
                    and not renpy.game.preferences.afm_after_click
                ):
                    renpy.game.preferences.afm_enable = False
                    renpy.exports.restart_interaction()
                    raise renpy.display.core.IgnoreEvent()

                if self.allow_dismiss:
                    if not self.allow_dismiss():
                        raise renpy.display.core.IgnoreEvent()

                return True

        skip_delay = renpy.config.skip_delay / 1000.0

        if renpy.config.skipping and renpy.config.allow_skipping and renpy.store._skipping:
            if ev.type == renpy.display.core.TIMEEVENT and st >= skip_delay:
                tlid = renpy.game.context().translate_identifier

                if ev.modal:
                    return None
                elif renpy.game.preferences.skip_unseen:
                    return True
                elif renpy.config.skipping == "fast":
                    return True
                elif renpy.game.context().seen_current(True):
                    return True
                elif tlid and renpy.exports.seen_translation(tlid):
                    return True
                else:
                    renpy.config.skipping = None
                    renpy.exports.restart_interaction()

            else:
                renpy.game.interface.timeout(skip_delay - st)

        return None


class DismissBehavior(renpy.display.displayable.Displayable):
    """
    This is used to implement the dismiss screen language statement.
    """

    focusable = True
    keysym = "dismiss"

    def __init__(self, action=None, modal=True, keysym="dismiss", **properties):
        super(DismissBehavior, self).__init__(**properties)

        if action is None:
            raise Exception("Dismiss requires an action.")

        self.action = action
        self.modal = modal
        self.keysym = keysym

    def _tts(self, raw: bool) -> str:
        return ""

    def _tts_all(self, raw: bool) -> str:
        rv = self._tts_common(alt(self.action), raw=raw)
        return rv

    def find_focusable(self, callback, focus_name):
        if self.modal and not callable(self.modal):
            renpy.display.focus.mark_modal()

        super(DismissBehavior, self).find_focusable(callback, focus_name)

    def render(self, width, height, st, at):
        rv = renpy.display.render.Render(0, 0)

        rv.add_focus(self, None, None, None, None, None)  # type: ignore

        if self.modal and not callable(self.modal):
            rv.modal = "default"  # type: ignore

        return rv

    def event(self, ev, x, y, st):
        if self.is_focused() and map_event(ev, self.keysym):
            renpy.exports.play(self.style.activate_sound)
            rv = run(self.action)

            if rv is not None:
                return rv
            else:
                raise renpy.display.core.IgnoreEvent()

        if renpy.display.layout.check_modal(self.modal, ev, x, y, None, None):
            raise renpy.display.layout.IgnoreLayers()


##############################################################################
# Button


KEY_EVENTS = (pygame.KEYDOWN, pygame.KEYUP, pygame.TEXTEDITING, pygame.TEXTINPUT)


# The reprs of focus masks that failed to render and have already been logged,
# so a broken mask doesn't write to the log every time it is rendered.
focus_mask_errors_logged: set[str] = set()


def render_focus_mask(mask, width, height, st, at, true_mask=None):
    """
    Converts the value of the focus_mask style property into a mask suitable
    for :meth:`Render.add_focus`, returning None, a Render, or a callable.

    `true_mask`
        The value returned when `mask` is True.

    A displayable mask is rendered at `width` x `height` with image load
    exceptions enabled, so a missing or broken image is not silently replaced
    with the textual error placeholder. If rendering fails and
    renpy.display.im.thread_local.raise_image_load_exceptions (initialized from
    :var:`config.raise_image_load_exceptions`) is true, the exception is
    re-raised with a note. Otherwise, the error is logged once and None is
    returned, so the focusable area is not limited by the mask.

    Raises TypeError if `mask` is not None, True, a displayable, or a callable.
    """

    if mask is None:
        return None

    if mask is True:
        return true_mask

    # This check comes before callable(), as some displayables (like Transform) are callable.
    if isinstance(mask, renpy.display.displayable.Displayable):
        thread_local = renpy.display.im.thread_local
        raise_image_load_exceptions = thread_local.raise_image_load_exceptions
        thread_local.raise_image_load_exceptions = True

        try:
            return render(mask, width, height, st, at)

        except renpy.game.CONTROL_EXCEPTIONS:
            raise

        except Exception as e:
            if raise_image_load_exceptions:
                e.add_note(f"While rendering the focus_mask {mask!r}.")
                raise

            key = repr(mask)

            if key not in focus_mask_errors_logged:
                focus_mask_errors_logged.add(key)
                renpy.display.log.write("Could not render the focus_mask %s, ignoring it:", key)
                renpy.display.log.exception()

            return None

        finally:
            thread_local.raise_image_load_exceptions = raise_image_load_exceptions

    if callable(mask):
        return mask

    raise TypeError(f"focus_mask must be None, True, a displayable, or a callable, not {mask!r}.")


class Button(renpy.display.layout.Window):
    _store_transform_event = True

    keymap = {}
    action = None
    alternate = None

    longpress_start = None
    longpress_x = None
    longpress_y = None

    role_parameter = None

    keysym = None
    alternate_keysym = None

    # This locks the displayable against further change.
    locked = False

    def __init__(
        self,
        child=None,
        style="button",
        clicked=None,
        hovered=None,
        unhovered=None,
        action=None,
        role=None,
        time_policy=None,
        keymap={},
        alternate=None,
        selected=None,
        sensitive=None,
        keysym=None,
        alternate_keysym=None,
        **properties,
    ):
        if isinstance(clicked, renpy.ui.Action):
            action = clicked

        # Buttons are never duplicated, so the child is duplicated here instead.
        if child is not None:
            child = renpy.easy.displayable(child)

            if child._duplicatable:
                child = child._duplicate(None)
                child._unique()

        super(Button, self).__init__(child, style=style, **properties)

        self.action = action
        self.selected = selected
        self.sensitive = sensitive
        self.clicked = clicked
        self.hovered = hovered
        self.unhovered = unhovered
        self.alternate = alternate

        self.focusable = True  # (clicked is not None) or (action is not None)
        self.role_parameter = role

        self.keymap = keymap

        self.keysym = keysym
        self.alternate_keysym = alternate_keysym

        self.time_policy_data = None

        self._duplicatable = False

    def _get_tooltip(self):
        if self._tooltip is not None:
            return self._tooltip

        return get_tooltip(self.action)

    def _get_mouse(self):
        if (mouse := super()._get_mouse()) is not None:
            return mouse

        if (mouse := get_mouse(self.action)) is not None:
            return mouse

        return "button"

    def _in_current_store(self):
        rv = self._copy()
        rv.style = self.style.copy()
        rv.set_style_prefix(self.style.prefix, True)
        rv.focusable = False
        rv.locked = True
        return rv

    def predict_one_action(self):
        predict_action(self.clicked)
        predict_action(self.hovered)
        predict_action(self.unhovered)
        predict_action(self.alternate)

        if self.keymap:
            for v in self.keymap.values():
                predict_action(v)

    def render(self, width, height, st, at):
        if self.style.time_policy:
            st, self.time_policy_data = self.style.time_policy(st, self.time_policy_data, self.style)

        rv = super(Button, self).render(width, height, st, at)

        if self.clicked:
            rect = self.style.focus_rect
            if rect is not None:
                fx, fy, fw, fh = rect
            else:
                fx = self.style.left_margin
                fy = self.style.top_margin
                fw = rv.width - self.style.right_margin
                fh = rv.height - self.style.bottom_margin

            mask = render_focus_mask(self.style.focus_mask, rv.width, rv.height, st, at, rv)

            if mask is not None:
                fmx = 0
                fmy = 0
            else:
                fmx = None
                fmy = None

            rv.add_focus(self, None, fx, fy, fw, fh, fmx, fmy, mask)

        return rv

    def focus(self, default=False):
        super(Button, self).focus(default)

        rv = None

        if not default:
            rv = run(self.hovered)

        self.set_transform_event(self.role + "hover")

        if self.child is not None:
            self.child.set_transform_event(self.role + "hover")

        return rv

    def unfocus(self, default=False):
        super(Button, self).unfocus(default)

        self.longpress_start = None

        if not default:
            run_unhovered(self.hovered)
            run(self.unhovered)

        self.set_transform_event(self.role + "idle")

        if self.child is not None:
            self.child.set_transform_event(self.role + "idle")

    def is_selected(self):
        if self.selected is not None:
            return self.selected
        return is_selected(self.action)

    def is_sensitive(self):
        if self.sensitive is not None:
            return self.sensitive
        return is_sensitive(self.action)

    def per_interact(self):
        if not self.locked:
            if self.action is not None:
                if self.is_selected():
                    role = "selected_"
                else:
                    role = ""

                if self.is_sensitive():
                    clicked = self.action
                else:
                    clicked = None

            else:
                role = ""
                clicked = self.clicked

            if self.role_parameter is not None:
                role = self.role_parameter

            if (role != self.role) or (clicked is not self.clicked):
                renpy.display.render.invalidate(self)
                self.role = role
                self.clicked = clicked

            if self.clicked is not None:
                self.set_style_prefix(self.role + "idle_", True)
                self.focusable = True
            else:
                self.set_transform_event(self.role + "insensitive")

                if self.child:
                    self.child.set_transform_event(self.role + "insensitive")

                self.set_style_prefix(self.role + "insensitive_", True)
                self.focusable = False

        super(Button, self).per_interact()

    def event(self, ev, x, y, st):
        if self.locked:
            return None

        def handle_click(action):
            renpy.exports.play(self.style.activate_sound)

            rv = run(action)

            if rv is not None:
                return rv
            else:
                raise renpy.display.core.IgnoreEvent()

        # Call self.action.periodic()
        timeout = run_periodic(self.action, st)

        if timeout is not None:
            renpy.game.interface.timeout(timeout)

        # If we have a child, try passing the event to it. (For keyboard
        # events, this only happens if we're focused.)
        if (not (ev.type in KEY_EVENTS)) or self.style.key_events:
            rv = super(Button, self).event(ev, x, y, st)
            if rv is not None:
                return rv
        else:
            # Used to prevent keymaps (the key statement) from reacting to
            # this event. This is consumed by Keymap.
            try:
                old_suppressed = getattr(ev, "_suppressed", False)
                ev._suppressed = True

                rv = super(Button, self).event(ev, x, y, st)
                if rv is not None:
                    return rv
            finally:
                ev._suppressed = old_suppressed

        if (self.keysym is not None) and (self.clicked is not None):
            if map_event(ev, self.keysym):
                return handle_click(self.clicked)

        if (self.alternate_keysym is not None) and (self.alternate is not None):
            if map_event(ev, self.alternate_keysym):
                return handle_click(self.alternate)

        # If not focused, ignore all events.
        if not self.is_focused():
            return None

        # Check the keymap.
        for name, action in self.keymap.items():
            if map_event(ev, name):
                return run(action)

        # Handle the longpress event, if necessary.
        if (self.alternate is not None) and renpy.display.touch:
            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                self.longpress_start = st
                self.longpress_x = x
                self.longpress_y = y

                renpy.game.interface.timeout(renpy.config.longpress_duration)

            if self.longpress_start is not None:
                if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                    self.longpress_start = None
                elif math.hypot(x - self.longpress_x, y - self.longpress_y) > renpy.config.longpress_radius:
                    self.longpress_start = None
                elif st >= (self.longpress_start + renpy.config.longpress_duration):
                    renpy.exports.vibrate(renpy.config.longpress_vibrate)
                    renpy.display.interface.after_longpress()

                    return handle_click(self.alternate)

        # Ignore as appropriate:
        if (self.clicked is not None) and map_event(ev, "button_ignore"):
            raise renpy.display.core.IgnoreEvent()

        if (self.alternate is not None) and map_event(ev, "button_alternate_ignore"):
            raise renpy.display.core.IgnoreEvent()

        # If clicked,
        if (self.clicked is not None) and map_event(ev, "button_select"):
            if (ev.type == pygame.MOUSEBUTTONUP) and (
                getattr(ev, "_button_press_focus", None) != self.full_focus_name
            ):
                raise renpy.display.core.IgnoreEvent()

            return handle_click(self.clicked)

        if (self.alternate is not None) and map_event(ev, "button_alternate"):
            if (ev.type == pygame.MOUSEBUTTONUP) and (
                getattr(ev, "_button_press_focus", None) != self.full_focus_name
            ):
                raise renpy.display.core.IgnoreEvent()

            return handle_click(self.alternate)

        return None

    def set_style_prefix(self, prefix, root):
        if root:
            super(Button, self).set_style_prefix(prefix, root)

    def _tts(self, raw: bool) -> str:
        return ""

    def _tts_all(self, raw: bool) -> str:
        rv = self._tts_common(alt(self.action), raw=raw)

        if self.style.prefix.startswith("selected_") and (self.style.alt == self.style._hover_alt()):
            rv = ("selected" if raw else renpy.minstore.__("selected")) + " " + rv

        return rv


# Reimplementation of the TextButton widget as a Button and a Text
# widget.


def TextButton(text, style="button", text_style="button_text", clicked=None, **properties):
    text_properties, button_properties = renpy.easy.split_properties(properties, "text_", "")

    text = renpy.text.text.Text(text, style=text_style, **text_properties)
    return Button(text, style=style, clicked=clicked, **button_properties)


class ImageButton(Button):
    """
    Used to implement the guts of an image button.
    """

    imagebutton_child = None
    imagebutton_raw_child = None

    def __init__(
        self,
        idle_image,
        hover_image=None,
        insensitive_image=None,
        activate_image=None,
        selected_idle_image=None,
        selected_hover_image=None,
        selected_insensitive_image=None,
        selected_activate_image=None,
        style="image_button",
        clicked=None,
        hovered=None,
        **properties,
    ):
        hover_image = hover_image or idle_image
        insensitive_image = insensitive_image or idle_image
        activate_image = activate_image or hover_image

        selected_idle_image = selected_idle_image or idle_image
        selected_hover_image = selected_hover_image or hover_image
        selected_insensitive_image = selected_insensitive_image or insensitive_image
        selected_activate_image = selected_activate_image or activate_image

        self.state_children = dict(
            idle_=renpy.easy.displayable(idle_image),
            hover_=renpy.easy.displayable(hover_image),
            insensitive_=renpy.easy.displayable(insensitive_image),
            activate_=renpy.easy.displayable(activate_image),
            selected_idle_=renpy.easy.displayable(selected_idle_image),
            selected_hover_=renpy.easy.displayable(selected_hover_image),
            selected_insensitive_=renpy.easy.displayable(selected_insensitive_image),
            selected_activate_=renpy.easy.displayable(selected_activate_image),
        )

        super(ImageButton, self).__init__(None, style=style, clicked=clicked, hovered=hovered, **properties)

    def visit(self):
        rv = list(self.state_children.values())
        if self.imagebutton_child is not None:
            rv.append(self.imagebutton_child)
        return rv

    def get_child(self):
        raw_child = self.style.child or self.state_children[self.style.prefix]

        if raw_child is not self.imagebutton_raw_child:
            self.imagebutton_raw_child = raw_child

            if raw_child._duplicatable:
                self.imagebutton_child = raw_child._duplicate(None)
                self.imagebutton_child._unique()
            else:
                self.imagebutton_child = raw_child

            self.imagebutton_child.per_interact()

        return self.imagebutton_child


# This is used for an input that takes its focus from a button.
class HoveredProxy(object):
    def __init__(self, a, b):
        self.a = a
        self.b = b

    def __call__(self):
        self.a()
        if self.b:
            return self.b()


# The currently editable input value.
current_input_value = None

# Is the current input value active?
input_value_active = False

# The default input value to use if the currently editable value doesn't
# exist.
default_input_value = None

# A list of input values that exist.
input_values = []

# A list of inputs that exist in the current interaction.
inputs = []

# The keymap entries that move the caret, as (select name, move name, arrow)
# tuples. The select name extends the selection, and the move name doesn't.
# Arrow is true for the moves that are disabled when an input's arrowkeys is false.
INPUT_MOVES = (
    ("input_select_left", "input_left", True),
    ("input_select_right", "input_right", True),
    ("input_select_up", "input_up", True),
    ("input_select_down", "input_down", True),
    ("input_select_word_left", "input_jump_word_left", True),
    ("input_select_word_right", "input_jump_word_right", True),
    ("input_select_home", "input_home", False),
    ("input_select_end", "input_end", False),
    ("input_select_document_start", "input_document_start", False),
    ("input_select_document_end", "input_document_end", False),
    ("input_select_paragraph_up", "input_paragraph_up", True),
    ("input_select_paragraph_down", "input_paragraph_down", True),
)

# The screen position of a mouse press that wasn't on the editable input, or None.
# See input_pre_event().
input_press_position: tuple[int, int] | None = None


def input_pre_per_interact():
    global input_values
    global inputs
    global default_input_value

    input_values = []
    inputs = []
    default_input_value = None


def input_pre_event(ev: renpy.pygame.event.EventType, x: int, y: int) -> None:
    """
    Called by the interface with each event before it is handled.

    An input made editable by a Toggle() or Enable() action stops being
    editable when the player clicks outside of it.
    This is done here, rather than by the input, because the click target can
    consume the event before the input sees it.

    Record mouse position on click, and end editing on release if Input didn't clear it.
    Dragging a viewport does not stop editing. A click on a button whose action belongs
    to the same input value, like the button that toggles it, is left to that button.
    """

    global input_press_position

    if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
        input_press_position = (x, y)
        return

    if ev.type != pygame.MOUSEBUTTONUP or ev.button != 1 or input_press_position is None:
        return

    press_x, press_y = input_press_position
    input_press_position = None

    value = current_input_value

    if value is None or not input_value_active or value.default:
        return

    if math.hypot(x - press_x, y - press_y) >= renpy.config.viewport_drag_radius:
        return

    action = getattr(renpy.display.focus.get_focused(), "action", None)
    actions = action if isinstance(action, (list, tuple)) else [action]

    for a in actions:
        if getattr(a, "input_value", None) == value:
            return

    run(value.Disable())


def input_post_per_interact():
    global current_input_value
    global input_value_active

    for i in input_values:
        if i == current_input_value:
            break

    else:
        current_input_value = default_input_value

        input_value_active = True

    for i in inputs:
        editable = (i.value == current_input_value) and input_value_active and i.value.editable

        content = i.value.get_text()

        if (i.editable != editable) or (content != i.content):
            i.update_text(content, editable)
            i.caret_pos = len(content)
            i.anchor_pos = None


class CaretBlink(renpy.display.displayable.Displayable):
    """
    A displayable that renders the caret.
    """

    def __init__(self, caret, caret_blink, **properties):
        properties.setdefault("yalign", 0.0)

        super(CaretBlink, self).__init__(**properties)
        caret = renpy.easy.displayable(caret)

        if caret._duplicatable:
            caret = caret._duplicate(None)
            caret._unique()

        self.caret = caret
        self.caret_blink = caret_blink

        self.st = 0
        self.st_base = 0

    def get_placement(self):
        return self.caret.get_placement()

    def visit(self):
        return [self.caret]

    def render(self, width, height, st, at):
        self.st = st
        st -= self.st_base

        cr = renpy.display.render.render(self.caret, width, height, st, at)
        rv = renpy.display.render.Render(cr.width, height)

        delay = self.caret_blink / 2.0
        ttl = self.caret_blink - (delay + st) % self.caret_blink

        if st < delay or (ttl > self.caret_blink / 2.0):
            rv.blit(cr, (0, 0))

        renpy.display.render.redraw(self, ttl % (self.caret_blink / 2.0))

        return rv


class Input(renpy.text.text.Text):
    """
    This is a Displayable that takes text as input.
    """

    changed = None
    prefix = ""
    suffix = ""
    caret_pos = 0
    old_caret_pos = 0
    pixel_width = None
    default = ""
    edit_text = ""
    value = None
    shown = False
    multiline = False
    action = None
    arrowkeys = True

    # The end of the selection that stays put while the caret moves,
    # or None if no text is selected.
    anchor_pos: int | None = None
    old_anchor_pos: int | None = None

    # Used to undo and redo changes, created when the first change is made.
    history: renpy.text.edit.EditHistory | None = None

    # The x coordinate the caret keeps to as it moves up and down,
    # so it returns to the same column after passing a short line.
    goal_x: float | None = None

    # What is being selected while the mouse button is held to select text.
    # None when the mouse is not selecting.
    drag_unit: renpy.text.edit.SelectionUnit | None = None

    # The (start, end) of the text selected by the click that started a drag.
    # Dragging extends the selection from this.
    drag_origin: tuple[int, int] = (0, 0)

    # While a finger touches the input, the (x, y, clicks, moved) of the touch,
    # where moved is true once it has moved far enough to be a drag rather
    # than a tap. None otherwise.
    touch_start: tuple[int, int, int, bool] | None = None

    # While a finger touches this input when it isn't editable, the action of
    # the button around it that makes it editable, which is run if the touch
    # is a tap. None otherwise. See start_editing().
    touch_action = None

    # A (text, prefix length, caret position, IME text length) tuple describing
    # the text being displayed, with tags removed. It's used to convert between
    # positions in the content and positions in the displayed text. It's set
    # whenever the text is, and is only None for an input loaded from a save
    # made before it existed, until per_interact sets it.
    displayed: tuple[str, int, int, int] | None = None

    # When a mask is used, the position in the displayed text of each position
    # in the text before it was masked, as a mask may be more or less than one
    # character long. None if there is no mask.
    mask_index: list[int] | None = None

    # The CaretMap of the last render, and the size of that render.
    # These are only valid for one layout, so they are not saved.
    caret_map: renpy.text.edit.CaretMap | None = None
    render_size: tuple[float, float] | None = None

    nosave = ("caret_map", "render_size")

    st = 0

    def __init__(
        self,
        default="",
        length=None,
        style="input",
        allow=None,
        exclude=None,
        prefix="",
        suffix="",
        changed=None,
        button=None,
        replaces=None,
        editable=True,
        pixel_width=None,
        value=None,
        copypaste=False,
        caret_blink=None,
        multiline=False,
        action=None,
        arrowkeys=True,
        **properties,
    ):
        super(Input, self).__init__("", style=style, replaces=replaces, substitute=False, **properties)

        if caret_blink is None:
            caret_blink = renpy.config.input_caret_blink

        if value:
            self.value = value
            changed = value.set_text
            default = value.get_text()

        if default is None:
            if value is not None:
                raise Exception("The data accessed by an InputValue must not be None.")
            else:
                raise Exception("The default value of an input must not be None.")

        self.default = str(default)
        self.content = self.default

        self.length = length

        self.allow = allow
        self.exclude = exclude
        self.prefix = prefix
        self.suffix = suffix
        self.copypaste = copypaste

        self.changed = changed

        self.editable = editable
        self.pixel_width = pixel_width

        self.multiline = multiline

        self.action = action

        self.arrowkeys = arrowkeys

        caretprops = {"color": None}

        for i, v in properties.items():
            if i.endswith("color"):
                caretprops[i] = v

        caret = renpy.display.image.Solid(xysize=(1, renpy.store.preferences.font_size), style=style, **caretprops)

        if caret_blink:
            caret = CaretBlink(caret, caret_blink)

        self.caret = caret
        self.caret_pos = len(self.content)
        self.old_caret_pos = self.caret_pos

        if button:
            self.editable = False
            button.hovered = HoveredProxy(self.enable, button.hovered)
            button.unhovered = HoveredProxy(self.disable, button.unhovered)

        if isinstance(replaces, Input):
            self.content = replaces.content
            self.editable = replaces.editable
            self.caret_pos = replaces.caret_pos
            self.shown = replaces.shown
            self.anchor_pos = replaces.anchor_pos
            self.history = replaces.history
            self.goal_x = replaces.goal_x
            self.drag_unit = replaces.drag_unit
            self.drag_origin = replaces.drag_origin
            self.touch_start = replaces.touch_start
            self.touch_action = replaces.touch_action

        self.update_text(self.content, self.editable)

    def update_text(self, new_content, editable, check_size=False):
        edit = renpy.display.interface.text_editing

        old_content = self.content

        if new_content != self.content or editable != self.editable or edit:
            renpy.display.render.redraw(self, 0)

        self.editable = editable

        # Choose the caret.
        caret = self.style.caret

        if caret is None:
            caret = self.caret

        # Format text being edited by the IME.
        if edit:
            self.edit_text = edit.text

            edit_text_0 = edit.text[: edit.start]
            edit_text_1 = edit.text[edit.start : edit.start + edit.length]
            edit_text_2 = edit.text[edit.start + edit.length :]

            edit_text = ""

            if edit_text_0:
                edit_text += "{u=1}" + edit_text_0.replace("{", "{{") + "{/u}"

            if edit_text_1:
                edit_text += "{u=2}" + edit_text_1.replace("{", "{{") + "{/u}"

            if edit_text_2:
                edit_text += "{u=1}" + edit_text_2.replace("{", "{{") + "{/u}"

        else:
            self.edit_text = ""
            edit_text = ""

        def set_content(content):
            prefix = renpy.text.edit.plain_text(self.prefix)
            suffix = renpy.text.edit.plain_text(self.suffix)

            if editable:
                caret_pos = min(self.caret_pos, len(content))

                if edit_text or self.inline_caret():
                    caret_content = [
                        self.prefix,
                        content[:caret_pos].replace("{", "{{"),
                        edit_text,
                    ]

                    if self.inline_caret():
                        caret_content.append(caret)

                    caret_content += [content[caret_pos:].replace("{", "{{"), self.suffix]

                else:
                    # The caret is drawn over the text by render_caret.
                    # Splitting it at the caret would break kerning and joining of Arabic letters.
                    caret_content = [self.prefix, content.replace("{", "{{"), self.suffix]

                plain = prefix + content[:caret_pos] + self.edit_text + content[caret_pos:] + suffix
                self.displayed = (plain, len(prefix), caret_pos, len(self.edit_text))

            else:
                caret_content = [self.prefix, content.replace("{", "{{"), self.suffix]
                self.displayed = (prefix + content + suffix, len(prefix), len(content), 0)

            if not content:
                caret_content.append("{space=1}")

            if self.mask is not None:
                # Every character but a line break is displayed as the mask, so
                # the displayed text is matched against that.
                # Handles masks longer than one character, and masks that are empty strings.
                plain = self.displayed[0]
                masked: list[str] = []
                self.mask_index = [0]

                for c in plain:
                    masked.append(c if c == "\n" else self.mask)
                    self.mask_index.append(self.mask_index[-1] + len(masked[-1]))

                self.displayed = ("".join(masked),) + self.displayed[1:]

            else:
                self.mask_index = None

            self.set_text(caret_content)

            if isinstance(self.caret, CaretBlink):
                self.caret.st_base = self.caret.st
                renpy.display.render.redraw(self.caret, 0)

        set_content(new_content)

        if check_size and self.pixel_width:
            w, _h = self.size()
            if w > self.pixel_width:
                self.caret_pos = self.old_caret_pos
                self.anchor_pos = self.old_anchor_pos
                set_content(old_content)
                return

        if new_content != old_content:
            self.content = new_content

            if self.changed:
                self.changed(new_content)

    # This is needed to ensure the caret updates properly.
    def set_style_prefix(self, prefix, root):
        if prefix != self.style.prefix:
            self.update_text(self.content, self.editable)

        super(Input, self).set_style_prefix(prefix, root)

    def enable(self):
        self.update_text(self.content, True)

    def disable(self):
        self.update_text(self.content, False)

    def per_interact(self):
        global default_input_value

        if self.value is not None:
            inputs.append(self)
            input_values.append(self.value)

            if self.value.default and (default_input_value is None):
                default_input_value = self.value

        if not self.shown:
            if self.value is not None:
                default = self.value.get_text()
                self.default = str(default)

            self.content = self.default
            self.caret_pos = len(self.content)
            self.anchor_pos = None
            self.history = None
            self.update_text(self.content, self.editable)

            self.shown = True

        elif self.displayed is None:
            self.update_text(self.content, self.editable)

    def get_selection(self) -> tuple[int, int] | None:
        """
        Returns the (start, end) of the selected text, or None if no text is selected.
        """

        if self.anchor_pos is None:
            return None

        anchor = min(self.anchor_pos, len(self.content))
        caret = min(self.caret_pos, len(self.content))

        if anchor == caret:
            return None

        return (min(anchor, caret), max(anchor, caret))

    def select(self, start: int, end: int) -> None:
        """
        Selects the text from `start` to `end`, with the caret at `end`.
        """

        self.set_caret(start)
        self.set_caret(end, select=True)

    def set_caret(self, pos: int, select: bool = False) -> None:
        """
        Moves the caret to `pos`. If `select` is true, the selection is
        extended to it, otherwise the selection is removed.
        """

        pos = max(0, min(pos, len(self.content)))

        if select:
            if self.anchor_pos is None:
                self.anchor_pos = self.caret_pos
        else:
            self.anchor_pos = None

        if self.anchor_pos == pos:
            self.anchor_pos = None

        self.caret_pos = pos

        if self.history is not None:
            self.history.end_group()

        self.update_text(self.content, self.editable)
        renpy.display.render.redraw(self, 0)

    def inline_caret(self) -> bool:
        """
        Returns true if the caret is placed in the text, rather than drawn over it.
        That's needed when positions in the text can't be mapped to the layout,
        which is the case for vertical text.
        """

        return bool(self.style.vertical)

    def get_state(self) -> renpy.text.edit.EditState:
        """
        Returns the state that undo returns to.
        """

        return (self.content, self.caret_pos, self.anchor_pos)

    def replace(self, start: int, end: int, text: str, kind: str | None = None) -> None:
        """
        Replaces the content from `start` to `end` with `text`, leaving the
        caret after it, and records the change for undo. `kind` is passed to
        EditHistory.record, to group changes of the same kind.
        """

        if start == end and not text:
            return

        state = self.get_state()
        content = self.content[:start] + text + self.content[end:]

        self.caret_pos = start + len(text)
        self.anchor_pos = None
        self.goal_x = None

        self.update_text(content, self.editable, check_size=True)

        if self.content == content:
            if self.history is None:
                self.history = renpy.text.edit.EditHistory()

            self.history.record(state, kind)

        renpy.display.render.redraw(self, 0)

    def replace_selection(self, text: str, kind: str | None = None) -> None:
        """
        Replaces the selected text, or inserts at the caret if nothing is selected.
        """

        selection = self.get_selection()

        if selection is None:
            self.replace(self.caret_pos, self.caret_pos, text, kind)
        else:
            if self.history is not None:
                self.history.end_group()

            self.replace(selection[0], selection[1], text, kind)

    def delete(self, start: int, end: int, kind: str | None = None) -> None:
        """
        Deletes the selected text if there is any,
        and otherwise the content from `start` to `end`.
        """

        selection = self.get_selection()

        if selection is not None:
            self.replace(selection[0], selection[1], "")
        else:
            self.replace(max(0, start), min(end, len(self.content)), "", kind)

    def filter_text(self, text: str) -> str:
        """
        Removes the characters `allow` and `exclude` don't permit from `text`,
        and shortens it to fit `length`, given that it replaces the selection.
        """

        rv = ""

        for c in text:
            if self.allow:
                # Allow is regex
                if isinstance(self.allow, re.Pattern):
                    # Character doesn't match
                    if self.allow.search(c) is None:
                        continue

                # Allow is string
                elif c not in self.allow:
                    continue

            if self.exclude:
                # Exclude is regex
                if isinstance(self.exclude, re.Pattern):
                    # Character matches
                    if self.exclude.search(c) is not None:
                        continue

                # Exclude is string
                elif c in self.exclude:
                    continue

            rv += c

        if self.length:
            remaining = self.length - len(self.content)

            selection = self.get_selection()
            if selection is not None:
                remaining += selection[1] - selection[0]

            rv = rv[: max(remaining, 0)]

        return rv

    def undo(self) -> None:
        if self.history is None:
            return

        state = self.history.undo(self.get_state())

        if state is not None:
            self.restore_state(state)

    def redo(self) -> None:
        if self.history is None:
            return

        state = self.history.redo(self.get_state())

        if state is not None:
            self.restore_state(state)

    def restore_state(self, state: renpy.text.edit.EditState) -> None:
        content, self.caret_pos, self.anchor_pos = state
        self.goal_x = None
        self.update_text(content, self.editable)
        renpy.display.render.redraw(self, 0)

    def get_selected_text(self) -> str:
        selection = self.get_selection()

        if selection is None:
            return ""

        return self.content[selection[0] : selection[1]]

    def word_left(self, pos: int) -> int:
        # A masked input, like a password, is one word, as its words can't be seen.
        if self.mask is not None:
            return 0

        return renpy.text.edit.word_left(self.content, pos)

    def word_right(self, pos: int, stop_at_end: bool | None = None) -> int:
        if self.mask is not None:
            return len(self.content)

        return renpy.text.edit.word_right(self.content, pos, stop_at_end)

    def word_at(self, pos: int) -> tuple[int, int]:
        if self.mask is not None:
            return (0, len(self.content))

        return renpy.text.edit.word_at(self.content, pos)

    def to_displayed(self, pos: int, after_edit: bool = False) -> int:
        """
        Converts a position in the content to a position in the displayed text.

        `after_edit`
            If true and `pos` is at the caret, returns the position after the
            text being composed with an input method, rather than before it.
        """

        _text, prefix_length, caret_pos, edit_length = self.displayed

        if pos > caret_pos or (after_edit and pos == caret_pos):
            pos += edit_length

        pos += prefix_length

        if self.mask_index is not None:
            pos = self.mask_index[max(0, min(pos, len(self.mask_index) - 1))]

        return pos

    def unmask(self, pos: int) -> int:
        """
        Converts a position in the displayed text to a position in the
        displayed text before the mask was applied.
        """

        mask_index = self.mask_index

        if mask_index is None:
            return pos

        # Use the closest position before masking. Where the mask is empty,
        # many positions are at the same place, and the last is used.
        i = max(1, bisect_right(mask_index, pos))

        if i < len(mask_index) and mask_index[i] - pos < pos - mask_index[i - 1]:
            return i

        return i - 1

    def from_displayed(self, pos: int) -> int:
        """
        Converts a position in the displayed text to a position in the content.
        """

        _text, prefix_length, caret_pos, edit_length = self.displayed

        pos = self.unmask(pos) - prefix_length

        if pos > caret_pos:
            pos = max(caret_pos, pos - edit_length)

        return renpy.text.edit.snap_grapheme(self.content, pos)

    def vertical_pos(self, delta: int, pos: int | None = None) -> int:
        """
        Returns the position the caret moves to when it moves `delta` lines down
        (or up, if negative) from `pos`, or from the caret if `pos` is None.
        """

        caret_map = self.caret_map

        if caret_map is None:
            # Without a map, which happens for vertical text, the caret moves
            # between the lines of the content rather than the displayed lines,
            # and always from the caret.
            above, below = self.get_caret_above_below_pos()

            rv = above if delta < 0 else below

            if rv is None:
                return self.caret_pos

            return rv

        if pos is None:
            pos = self.caret_pos

        index = self.to_displayed(pos)

        if self.goal_x is None:
            self.goal_x = caret_map.position(index)[0]

        line = caret_map.line_number(index) + delta

        if line < 0:
            return 0

        if line >= caret_map.line_count():
            return len(self.content)

        return self.from_displayed(caret_map.index_on_line(line, self.goal_x))

    def line_pos(self, end: bool) -> int:
        """
        Returns the start of the displayed line the caret is on,
        or the end if `end` is true.
        """

        caret_map = self.caret_map

        if caret_map is None:
            start_pos, end_pos = renpy.text.edit.line_at(self.content, self.caret_pos)
        else:
            start_pos, end_pos = caret_map.line_range(self.to_displayed(self.caret_pos))
            start_pos = self.from_displayed(start_pos)
            end_pos = self.from_displayed(end_pos)

        return end_pos if end else start_pos

    def move_pos(self, move_name: str, select: bool) -> int:
        """
        Returns the position the caret moves to for the keymap entry `move_name`,
        one of the move names in INPUT_MOVES. If `select` is true, the selection
        is being extended.
        """

        content = self.content
        caret_pos = self.caret_pos
        selection = self.get_selection()

        if move_name == "input_left" or move_name == "input_right":
            step = -1 if move_name == "input_left" else 1

            if selection and not select:
                return self.selection_side(selection, step)

            return self.horizontal_pos(step)

        elif move_name == "input_up" or move_name == "input_down":
            delta = -1 if move_name == "input_up" else 1

            if selection and not select:
                # Up moves to the line above the start of the selection, and Down below its end.
                self.goal_x = None
                return self.vertical_pos(delta, selection[0] if delta < 0 else selection[1])

            return self.vertical_pos(delta)

        elif move_name == "input_jump_word_left":
            # In a right-to-left paragraph, the word to the left is the next one,
            # and the caret stops at its end, which is its left edge.
            if self.caret_line_rtl():
                return self.word_right(caret_pos, stop_at_end=True)

            return self.word_left(caret_pos)

        elif move_name == "input_jump_word_right":
            if self.caret_line_rtl():
                return self.word_left(caret_pos)

            return self.word_right(caret_pos)

        elif move_name == "input_home":
            return self.line_pos(False)

        elif move_name == "input_end":
            return self.line_pos(True)

        elif move_name == "input_paragraph_up":
            return renpy.text.edit.paragraph_up(content, caret_pos)

        elif move_name == "input_paragraph_down":
            return renpy.text.edit.paragraph_down(content, caret_pos)

        elif move_name == "input_document_start":
            return 0

        elif move_name == "input_document_end":
            return len(content)

        raise ValueError(f"Unknown move {move_name!r}.")

    def caret_line_rtl(self) -> bool:
        """
        Returns true if the caret is on a line of a right-to-left paragraph.
        """

        caret_map = self.caret_map

        if caret_map is None:
            return False

        return caret_map.line_rtl[caret_map.line_number(self.to_displayed(self.caret_pos))]

    def line_screen_order(self, line_number: int) -> list[int]:
        """
        Returns the caret positions on line `line_number` of the caret map,
        in their order on screen from left to right.
        """

        caret_map = self.caret_map
        content = self.content

        assert caret_map is not None

        stops: list[tuple[float, int]] = []

        for pos in range(len(content) + 1):
            if not renpy.text.edit.is_grapheme_boundary(content, pos):
                continue

            index = self.to_displayed(pos)

            if caret_map.line_number(index) == line_number:
                stops.append((caret_map.position(index)[0], pos))

        # Positions at the same place, like those of characters with no glyph,
        # keep the order of the paragraph's direction.
        if caret_map.line_rtl[line_number]:
            stops.sort(key=lambda stop: (stop[0], -stop[1]))
        else:
            stops.sort()

        return [pos for _x, pos in stops]

    def horizontal_pos(self, step: int) -> int:
        """
        Returns the position the caret moves to when it moves one character to
        the right on screen if `step` is 1, or to the left if it is -1.

        At either end of a line, and in text that is all in one direction, it moves through the text
        forward in the paragraph's direction. When a line is bidirectional, the caret moves to
        the next position on screen, so that it crosses text in the other direction
        from one edge to the other.
        """

        content = self.content
        caret_pos = self.caret_pos
        caret_map = self.caret_map
        rtl = False

        if caret_map is not None:
            line_number = caret_map.line_number(self.to_displayed(caret_pos))
            rtl = caret_map.line_rtl[line_number]

            if caret_map.line_bidi[line_number]:
                order = self.line_screen_order(line_number)

                if caret_pos in order:
                    i = order.index(caret_pos) + step

                    if 0 <= i < len(order):
                        return order[i]

        if (step > 0) != rtl:
            return renpy.text.edit.next_grapheme(content, caret_pos)
        else:
            return renpy.text.edit.prev_grapheme(content, caret_pos)

    def selection_side(self, selection: tuple[int, int], step: int) -> int:
        """
        Determine which end of a selection to move to when the caret moves.
        This handles RTL and LTR characters.
        """

        start, end = selection
        caret_map = self.caret_map

        if caret_map is not None:
            start_line, start_x = caret_map.stops[self.to_displayed(start)]
            end_line, end_x = caret_map.stops[self.to_displayed(end)]

            if start_line == end_line and caret_map.line_bidi[start_line] and start_x != end_x:
                if (end_x > start_x) == (step > 0):
                    return end
                else:
                    return start

            if caret_map.line_rtl[start_line]:
                step = -step

        return end if step > 0 else start

    # Events.

    @property
    def _draggable(self) -> bool:
        # A viewport doesn't start dragging while this holds the grab.
        return self.drag_unit is not None

    def inside(self, x: int, y: int) -> bool:
        """
        Returns true if (`x`, `y`) is inside the input as it was last rendered.
        """

        if self.render_size is None:
            return False

        width, height = self.render_size
        return 0 <= x < width and 0 <= y < height

    def click(
        self, x: int, y: int, clicks: int, extend: bool = False
    ) -> tuple[renpy.text.edit.SelectionUnit, tuple[int, int]]:
        """
        Places the caret for a click at (`x`, `y`), or selects the word or line
        there for a double or triple click. If `extend` is true, a single click
        extends the selection. Returns the (unit, (start, end)) that dragging
        from the click extends the selection by.
        """

        caret_map = self.caret_map

        if caret_map is None:
            raise RuntimeError("Clicking on an input with vertical text is not supported.")

        index = caret_map.index_at(x, y)

        # Close the IME and commit the current text.
        # On mobile platforms and the web, SDL can't close the input method,
        # so a click during composition moves the caret, and the word is finished at
        # the new position. This is untested on Android.
        if self.edit_text and (renpy.windows or renpy.macintosh or renpy.linux):
            pos = self.commit_composition(index)
        else:
            pos = self.from_displayed(index)

        unit: renpy.text.edit.SelectionUnit
        origin: tuple[int, int]

        if clicks >= 3:
            origin = renpy.text.edit.line_at(self.content, pos)
            self.select(*origin)
            unit = "line"

        elif clicks == 2:
            origin = self.word_at(pos)
            self.select(*origin)
            unit = "word"

        else:
            self.set_caret(pos, select=extend)

            anchor = self.anchor_pos if self.anchor_pos is not None else pos
            origin = (anchor, anchor)
            unit = "char"

        self.goal_x = None

        return unit, origin

    def commit_composition(self, index: int) -> int:
        """
        Ends composition with an input method. The text being composed is inserted at the
        caret as if it had been typed, and the input method is closed.

        Returns the position in the new content of `index`,
        a position in the displayed text before the change.
        """

        _text, prefix_length, caret_pos, edit_length = self.displayed

        # A position in the content with the composed text inserted at the caret.
        pos = self.unmask(index) - prefix_length

        text = self.filter_text(self.edit_text)
        start, end = self.get_selection() or (caret_pos, caret_pos)

        interface = renpy.display.interface
        interface.text_editing = None
        interface.set_text_editing_candidates(None)
        pygame.key.clear_composition()

        if text:
            self.replace_selection(text, "insert")
        else:
            self.update_text(self.content, self.editable)
            end = start

        # Positions in the composed text are kept within the inserted text.
        if caret_pos < pos < caret_pos + edit_length:
            return start + min(pos - caret_pos, len(text))

        if pos >= caret_pos + edit_length:
            pos -= edit_length

        # pos is now a position in the old content. Move it past the change.
        if pos <= start:
            rv = pos
        elif pos >= end:
            rv = pos - (end - start) + len(text)
        else:
            rv = start + len(text)

        return renpy.text.edit.snap_grapheme(self.content, rv)

    def editing_action(self, x: int, y: int) -> Any:
        """
        Returns the action of the button that a click at (`x`, `y`) on this input clicks, if that
        action only makes this input editable, as Toggle() and Enable() actions of its value do.
        Otherwise, returns None.
        """

        if self.value is None or self.caret_map is None or not self.inside(x, y):
            return None

        action = getattr(renpy.display.focus.get_focused(), "action", None)
        actions = action if isinstance(action, (list, tuple)) else [action]

        if not actions:
            return None

        for a in actions:
            if getattr(a, "input_value", None) != self.value:
                return None

            if getattr(a, "action", None) not in ("enable", "toggle"):
                return None

        return action

    def start_editing(self, action: Any) -> None:
        """
        Runs `action`, the action of the button around this input that makes it editable,
        and makes this input editable now, rather than when the interaction restarts.
        This lets the click that made it editable place the caret, as clicking on a text box does in other programs.
        """

        focused = renpy.display.focus.get_focused()

        if focused is not None:
            renpy.exports.play(focused.style.activate_sound)

        run(action)

        # The caret map of the last render is kept, as the displayed text doesn't change when the input becomes
        # editable: the caret is drawn over the text.
        self.update_text(self.content, True)

    def click_to_edit(self, ev: renpy.pygame.event.EventType, x: int, y: int) -> bool:
        """
        Called with events while this input isn't editable. When the mouse is pressed on it, and that
        clicks a button that makes it editable, makes it editable and returns true, so that the press
        places the caret and dragging selects text. Otherwise, returns false.
        """

        if ev.type != pygame.MOUSEBUTTONDOWN or ev.button != 1:
            return False

        action = self.editing_action(x, y)

        if action is None:
            return False

        if getattr(ev, "touch", False):
            # A touch may become a drag that scrolls, so the input is made editable when the finger is lifted,
            # if the touch was a tap. The press is left to the button and any viewport around the input.
            self.touch_start = (x, y, getattr(ev, "clicks", 1), False)
            self.touch_action = action
            return False

        self.start_editing(action)
        return True

    def end_drag(self) -> None:
        """
        Stops selecting text with the mouse.
        """

        if self.drag_unit is not None:
            # Render again without the focus region.
            self.drag_unit = None
            renpy.display.render.redraw(self, 0)

        if renpy.display.focus.get_grab() is self:
            renpy.display.focus.set_grab(None)

    def mouse_event(self, ev: renpy.pygame.event.EventType, x: int, y: int) -> bool:
        """
        Handles selecting text with the mouse. Returns true if the event was used.
        """

        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            if self.caret_map is None or not self.inside(x, y):
                return False

            # The press is on this input, so it doesn't end editing.
            global input_press_position
            input_press_position = None

            clicks = getattr(ev, "clicks", 1)

            if getattr(ev, "touch", False):
                # On a touch screen, dragging scrolls, and text isn't selected by dragging.
                # A touch acts when the finger is lifted without moving, as a tap.
                self.end_drag()
                self.touch_start = (x, y, clicks, False)
                return True

            self.touch_start = None

            self.drag_unit, self.drag_origin = self.click(
                x, y, clicks, extend=bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)
            )

            # The click redraws the input, which then adds the focus that keeps
            # the grab. See render.
            renpy.display.focus.set_grab(self)
            return True

        if self.touch_start is not None:
            start_x, start_y, clicks, moved = self.touch_start

            if ev.type == pygame.MOUSEMOTION:
                if math.hypot(x - start_x, y - start_y) >= renpy.config.viewport_drag_radius:
                    self.touch_start = (start_x, start_y, clicks, True)

                return False

            if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                self.touch_start = None
                action, self.touch_action = self.touch_action, None

                if action is not None:
                    # The input isn't editable. After a drag, the release is left to the button,
                    # as it was before the touch reached this input.
                    if moved:
                        return False

                    self.start_editing(action)

                if not moved and self.caret_map is not None:
                    self.click(x, y, clicks)

                # The release is used even after a drag,
                # so that a button around the input isn't clicked.
                return True

            return False

        if self.drag_unit is None:
            return False

        if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
            self.end_drag()
            return True

        if ev.type == pygame.MOUSEMOTION:
            # The button may have been released while the input could not see
            # the event, for example during another interaction.
            buttons = getattr(ev, "buttons", None)

            if buttons is not None and not buttons[0]:
                self.end_drag()
                return False

            if self.caret_map is None:
                return True

            pos = self.from_displayed(self.caret_map.index_at(x, y))
            origin_start, origin_end = self.drag_origin

            if self.drag_unit == "char":
                self.select(origin_start, pos)
            else:
                if self.drag_unit == "word":
                    start, end = self.word_at(pos)
                else:
                    start, end = renpy.text.edit.line_at(self.content, pos)

                if pos < origin_start:
                    self.select(origin_end, start)
                elif pos > origin_end:
                    self.select(origin_start, end)
                else:
                    self.select(origin_start, origin_end)

            return True

        return False

    def event(self, ev, x, y, st):
        self.st = st
        self.old_caret_pos = self.caret_pos
        self.old_anchor_pos = self.anchor_pos

        if not self.editable:
            # A tap that may make this input editable.
            if self.touch_action is not None:
                if self.mouse_event(ev, x, y):
                    raise renpy.display.core.IgnoreEvent()

                return None

            if not self.click_to_edit(ev, x, y):
                return None

        edit_controls = any([
            map_event(ev, "input_jump_word_left"),
            map_event(ev, "input_jump_word_right"),
            map_event(ev, "input_select_word_left"),
            map_event(ev, "input_select_word_right"),
            map_event(ev, "input_delete_word"),
            map_event(ev, "input_delete_word_right"),
            map_event(ev, "input_delete_full"),
            map_event(ev, "input_paragraph_up"),
            map_event(ev, "input_paragraph_down"),
            map_event(ev, "input_select_paragraph_up"),
            map_event(ev, "input_select_paragraph_down"),
        ])

        if (
            (ev.type == pygame.KEYDOWN)
            and (pygame.key.get_mods() & pygame.KMOD_LALT)
            and (not ev.unicode)
            and not edit_controls
        ):
            # On macOS, Option+key types a character, which arrives as a TEXTINPUT after the KEYDOWN. Ignore the
            # KEYDOWN, so it doesn't also trigger an alt_ keybinding.
            if renpy.display.interface.text_event_in_queue():
                raise renpy.display.core.IgnoreEvent()

            return None

        if self.mouse_event(ev, x, y):
            raise renpy.display.core.IgnoreEvent()

        content = self.content
        caret_pos = self.caret_pos
        selection = self.get_selection()

        raw_text = None

        # The caret movements. The select_ events are checked first, as the
        # keys of the others also match with shift held.
        for select_name, move_name, arrow in INPUT_MOVES:
            if arrow and not self.arrowkeys:
                continue

            if map_event(ev, select_name):
                select = True
            elif map_event(ev, move_name):
                select = False
            else:
                continue

            if move_name not in ("input_up", "input_down"):
                self.goal_x = None

            self.set_caret(self.move_pos(move_name, select), select=select)
            raise renpy.display.core.IgnoreEvent()

        if map_event(ev, "input_backspace"):
            self.delete(renpy.text.edit.prev_grapheme(content, caret_pos), caret_pos, "backspace")
            raise renpy.display.core.IgnoreEvent()

        elif self.multiline and map_event(ev, "input_next_line"):
            self.replace_selection("\n", "insert")
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_enter"):
            content = self.content

            if self.edit_text:
                content = content[0 : self.caret_pos] + self.edit_text + self.content[self.caret_pos :]

            if self.action is not None:
                rv = run(self.action)

                if rv is not None:
                    return rv
                else:
                    raise renpy.display.core.IgnoreEvent()

            if self.value:
                return self.value.enter()

            if not self.changed:
                return content

        elif map_event(ev, "input_select_all"):
            self.select(0, len(content))
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_delete"):
            self.delete(caret_pos, renpy.text.edit.next_grapheme(content, caret_pos), "delete")
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_delete_word"):
            self.delete(self.word_left(caret_pos), caret_pos)
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_delete_word_right"):
            self.delete(caret_pos, self.word_right(caret_pos))
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_delete_full"):
            self.delete(self.line_pos(False), caret_pos)
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_undo"):
            self.undo()
            raise renpy.display.core.IgnoreEvent()

        elif map_event(ev, "input_redo"):
            self.redo()
            raise renpy.display.core.IgnoreEvent()

        elif self.copypaste and map_event(ev, "input_cut"):
            # Text hidden by a mask, like a password, is not copied.
            if selection and self.mask is None:
                text = self.get_selected_text()
                pygame.scrap.put(pygame.scrap.SCRAP_TEXT, text.encode("utf-8"))
                self.replace_selection("")

            raise renpy.display.core.IgnoreEvent()

        elif self.copypaste and map_event(ev, "input_copy"):
            # With nothing selected, everything is copied.
            # Text hidden by a mask, like a password, is not copied.
            if self.mask is None:
                text = self.get_selected_text() if selection else self.content
                pygame.scrap.put(pygame.scrap.SCRAP_TEXT, text.encode("utf-8"))

            raise renpy.display.core.IgnoreEvent()

        elif self.copypaste and map_event(ev, "input_paste"):
            text = pygame.scrap.get(pygame.scrap.SCRAP_TEXT)

            if text is None:
                raise renpy.display.core.IgnoreEvent()

            text = text.decode("utf-8")
            text = text.replace("\r\n", "\n").replace("\r", "\n")

            raw_text = ""
            for c in text:
                if ord(c) >= 32 or (c == "\n" and self.multiline):
                    raw_text += c

            text = self.filter_text(raw_text)

            # Pasting nothing, as when every character is filtered out,
            # leaves the selection in place.
            if text:
                if self.history is not None:
                    self.history.end_group()

                self.replace_selection(text)

            raise renpy.display.core.IgnoreEvent()

        elif ev.type == pygame.TEXTEDITING:
            self.update_text(self.content, self.editable, check_size=True)

            raise renpy.display.core.IgnoreEvent()

        elif ev.type == pygame.TEXTINPUT:
            self.edit_text = ""
            raw_text = ev.text

        elif ev.type == pygame.KEYDOWN:
            if ev.unicode and ord(ev.unicode[0]) >= 32:
                raw_text = ev.unicode
            elif renpy.display.interface.text_event_in_queue():
                raise renpy.display.core.IgnoreEvent()
            elif (32 <= ev.key < 127) and not (ev.mod & (pygame.KMOD_ALT | pygame.KMOD_META)):
                # Ignore printable keycodes without unicode.
                raise renpy.display.core.IgnoreEvent()

        if raw_text is not None:
            text = self.filter_text(raw_text)

            if text:
                self.replace_selection(text, "insert")

            raise renpy.display.core.IgnoreEvent()

    def get_caret_above_below_pos(self):
        line_positions = [(0, 0)]

        line_index = -1

        for i, line in enumerate(self.content.splitlines(True)):
            first_line_position = line_positions[-1][1]
            last_line_position = first_line_position + len(line)

            line_positions.append((first_line_position, last_line_position))

            if first_line_position <= self.caret_pos <= last_line_position:
                line_index = i + 1

        line_positions[-1] = (line_positions[-1][0], line_positions[-1][1] + 1)
        line_positions.append(line_positions[-1])

        if line_index == -1:
            caret_above = caret_below = None

        else:
            offset = self.caret_pos - line_positions[line_index][0]

            caret_above = (
                0
                if (line_index - 1 == 0)
                else min(line_positions[line_index - 1][0] + offset, line_positions[line_index - 1][1] - 1)
            )
            caret_below = (
                len(self.content)
                if ((line_index + 1) == len(line_positions) - 1)
                else min(line_positions[line_index + 1][0] + offset, line_positions[line_index + 1][1] - 1)
            )

        return caret_above, caret_below

    def render(self, width, height, st, at):
        self.st = st

        rv = super(Input, self).render(width, height, st, at)

        self.render_size = (max(rv.width, self.pixel_width or 0), rv.height)

        # An input with a value that isn't editable keeps its map too, as a click can make it editable.
        # See start_editing.
        layout = self.get_layout() if (self.editable or self.value is not None) else None

        if layout is None or self.inline_caret():
            self.caret_map = None

        else:
            # Building the map takes time proportional to the length of the text,
            # so it is only rebuilt when the layout or text change,
            # and not when the caret blinks or moves.
            text = self.displayed[0]

            if (
                self.caret_map is None
                or self.caret_map.layout is not layout
                or self.caret_map.text != text
            ):
                self.caret_map = renpy.text.edit.CaretMap(layout, text)

        if self.caret_map is not None and self.editable:
            # Render the selection under the text and caret above the text
            text_render = rv
            rv = renpy.display.render.Render(text_render.width, text_render.height)

            self.render_selection(rv, st, at)
            rv.blit(text_render, (0, 0))
            self.render_caret(rv, width, st, at)

            # While the mouse is selecting text, the input holds the focus grab,
            # so that an enclosing viewport doesn't scroll and gestures aren't
            # recognized. The grab is dropped unless its holder adds a focus, as
            # Drag and AreaPicker do. Nothing takes the focus while the grab is
            # held, so this region is never focused.
            if self.drag_unit is not None:
                rv.add_focus(self, None, 0, 0, rv.width, rv.height)

        if self.editable:
            rv.text_input = True

        return rv

    def render_selection(self, rv: renpy.display.render.Render, st: float, at: float) -> None:
        """
        Draws the selection style property behind the selected text in `rv`.
        """

        selection = self.get_selection()
        highlight = self.style.selection

        if selection is None or highlight is None:
            return

        start = self.to_displayed(selection[0])
        end = self.to_displayed(selection[1])

        for x, y, w, h in self.caret_map.selection_rects(start, end):
            cr = renpy.display.render.render(highlight, w, h, st, at)
            rv.subpixel_blit(cr, (x, y), focus=False, main=False)

    def render_caret(self, rv: renpy.display.render.Render, width: float, st: float, at: float) -> None:
        """
        Draws the caret over the text in `rv`, at its position in the line it is on,
        placed within the height of that line by its position properties.
        """

        caret = self.style.caret

        if caret is None:
            caret = self.caret

        # The caret goes after text being composed with an input method.
        x, y, line_height = self.caret_map.position(self.to_displayed(self.caret_pos, after_edit=True))

        cr = renpy.display.render.render(caret, width, line_height, st, at)
        xo, yo = renpy.display.displayable.place(cr.width, line_height, cr.width, cr.height, caret.get_placement())

        rv.subpixel_blit(cr, (x + xo, y + yo), focus=False, main=False)


# A map from adjustment to lists of displayables that want to be redrawn
# if the adjustment changes.
adj_registered = {}

# This class contains information about an adjustment that can change the
# position of content.


class Adjustment(renpy.object.Object):
    """
    :doc: ui
    :name: ui.adjustment class

    Adjustment objects represent a value that can be adjusted by a bar
    or viewport. They contain information about the value, the range
    of the value, and how to adjust the value in small steps and large
    pages.
    """

    force_step = False

    # The amplitude of the inertia.
    animation_amplitude = None  # type: float|None

    # The target value of the inertia.
    animation_target = None  # type: float|None

    # The time the inertia started
    animation_start = None  # type: float|None

    # The time constant of the inertia.
    animation_delay = None  # type: float|None

    # The warper applied to the animation.
    animation_warper = None  # type (float) -> float|None

    # This causes the interaction to restart when the adjustment hits a limit
    # it hadn't reach before. It's intended for use by the Scroll action, which
    # will set this to true for adjustments it may change.
    restart_interaction_at_limit = False

    # This causes the interaction to restart when the range changes.
    restart_interaction_at_range = False

    # Like changed, but called with the raw value, before it is clamped.
    raw_changed = None

    def __init__(
        self,
        range=1,
        value=0,
        step=None,
        page=None,
        changed=None,
        adjustable=None,
        ranged=None,
        force_step=False,
        raw_changed=None,
    ):  # type: (int|float|None, int|float|None, int|float|None, int|float|None, Callable|None, bool|None, Callable|None, bool, Callable|None) -> None
        """
        The following parameters correspond to fields or properties on
        the adjustment object:

        `range`
            The range of the adjustment, a number.

        `value`
            The value of the adjustment, a number.

        `step`
            The step size of the adjustment, a number. If None, then
            defaults to 1/10th of a page, if set. Otherwise, defaults
            to the 1/20th of the range.

            This is used when scrolling a viewport with the mouse wheel.

        `page`
            The page size of the adjustment. If None, this is set
            automatically by a viewport. If never set, defaults to 1/10th
            of the range.

            It's can be used when clicking on a scrollbar.

        The following parameters control the behavior of the adjustment.

        `adjustable`
            If True, this adjustment can be changed by a bar. If False,
            it can't.

            It defaults to being adjustable if a `changed` function
            is given or if the adjustment is associated with a viewport,
            and not adjustable otherwise.

        `changed`
            This function is called with the new value when the value of
            the adjustment changes.

        `raw_changed`
            This function is called when the value of the adjustment
            changes. Unlike `changed`, this function is called with
            the raw value, which may be out of range. It's called with
            two arguments, the adjustment and the new value.

        `ranged`
            This function is called with the adjustment object when
            the range of the adjustment is set by a viewport.

            This function may be called multiple times, as part of the layout
            process.

        `force_step`
            If True and this adjustment changes by dragging associated
            viewport or a bar, value will be changed only if the drag
            reached next step.
            If "release" and this adjustment changes by dragging associated
            viewport or a bar, after the release, value will be
            rounded to the nearest step.
            If False, this adjustment will changes by dragging, ignoring
            the step value.

        .. method:: change(value)

            Changes the value of the adjustment to `value`, updating
            any bars and viewports that use the adjustment.
        """

        super(Adjustment, self).__init__()

        if adjustable is None:
            if changed:
                adjustable = True

        self._range = range
        self._value = type(range)(value)  # type: ignore
        self._page = page
        self._step = step
        self.changed = changed
        self.adjustable = adjustable
        self.ranged = ranged
        self.force_step = force_step
        self.raw_changed = raw_changed

    def viewport_replaces(self, replaces):  # type: (Adjustment) -> None
        if replaces is self:
            return

        self.range = replaces.range
        self.value = replaces.value

        self.animation_amplitude = replaces.animation_amplitude
        self.animation_target = replaces.animation_target
        self.animation_start = replaces.animation_start
        self.animation_delay = replaces.animation_delay
        self.animation_warper = replaces.animation_warper

    def round_value(self, value, release):
        # Prevent deadlock border points
        if value <= 0:
            return type(self._value)(0)  # type: ignore
        elif value >= self._range:
            return self._range

        if self.force_step is False:
            return value

        if (not release) and self.force_step == "release":
            return value

        return type(self._value)(self.step * round(float(value) / self.step))  # type: ignore

    def get_value(self):
        if self._value <= 0:
            return type(self._value)(0)  # type: ignore
        if self._value >= self._range:  # type: ignore
            return self._range

        return self._value

    def set_value(self, v):
        self._value = v

    value = property(get_value, set_value)

    def get_range(self):
        return self._range

    def set_range(self, v):
        self._range = v
        if self.ranged:
            self.ranged(self)

        if self.restart_interaction_at_range:
            renpy.exports.restart_interaction()

    range = property(get_range, set_range)

    def get_page(self):
        if self._page is not None:
            return self._page

        return self._range / 10

    def set_page(self, v):
        self._page = v

    page = property(get_page, set_page)

    def get_step(self):
        if self._step is not None:
            return self._step

        if self._page is not None and self.page > 0:
            return self._page / 10

        if isinstance(self._range, float):
            return self._range / 10
        else:
            return 1

    def set_step(self, v):
        self._step = v

    step = property(get_step, set_step)

    # Register a displayable to be redrawn when this adjustment changes.
    def register(self, d):
        adj_registered.setdefault(self, []).append(d)

    def change(self, value, end_animation=True):
        if end_animation:
            self.end_animation()

        if self.raw_changed:
            rv = self.raw_changed(self, value)
            if rv is not None:
                return rv

        if value < 0:
            value = 0
        if value > self._range:  # type: ignore
            value = self._range

        if value != self._value:
            if self.restart_interaction_at_limit:
                value_0 = value == 0
                _value_0 = self._value == 0

                value_range = value == self._range
                _value_range = self._value == self._range

                if value_0 != _value_0 or value_range != _value_range:
                    renpy.exports.restart_interaction()

            self._value = value
            for d in adj_registered.setdefault(self, []):
                renpy.display.render.redraw(d, 0)
            if self.changed:
                return self.changed(value)

        return None

    def update(self):
        """
        Updates things that depend on this adjustment without firing the
        changed handler.
        """

        for d in adj_registered.setdefault(self, []):
            renpy.display.render.invalidate(d)

    def inertia_warper(self, done):
        if done < 0.0:
            done = 0.0
        elif done > 1.0:
            done = 1.0

        return 1.0 - math.exp(-done * 6)

    def animate(self, amplitude, delay, warper):
        if not amplitude or not self._range:
            self.end_animation()
        else:
            self.animation_amplitude = amplitude
            self.animation_target = self._value + amplitude

            self.animation_delay = delay
            self.animation_start = None
            self.animation_warper = warper
            self.update()

    def inertia(self, amplitude, time_constant, st):
        self.animate(amplitude, time_constant * 6.0, self.inertia_warper)
        self.periodic(st)

    def end_animation(self, instantly=False):
        if self.animation_target is not None or instantly:
            value = self.animation_target

            self.animation_amplitude = None
            self.animation_target = None
            self.animation_start = None
            self.animation_delay = None
            self.animation_warper = None

            if not instantly:
                self.change(value, end_animation=False)

    def periodic(self, st):
        if self.animation_target is None:
            return

        if self.animation_start is None:
            self.animation_start = st

        if st < self.animation_start:
            self.end_animation(instantly=True)
            return 0

        if not self.animation_delay:
            self.end_animation()
            return 0

        done = (st - self.animation_start) / self.animation_delay
        done = self.animation_warper(done)

        value = self.animation_target - self.animation_amplitude * (1.0 - done)

        self.change(value, end_animation=False)

        if self.animation_start is None or self.animation_delay is None:
            return 0
        elif value < 0 or value > self._range:
            self.end_animation(instantly=True)
            return 0
        elif st > self.animation_start + self.animation_delay:  # type: ignore
            self.end_animation()
            return None
        else:
            return 0


class Bar(renpy.display.displayable.Displayable):
    """
    Implements a bar that can display an integer value, and respond
    to clicks on that value.
    """

    _store_transform_event = True
    extra_changed = None
    action = None

    @property
    def _draggable(self):
        return self.focusable

    __version__ = 2

    def after_upgrade(self, version):
        if version < 1:
            self.adjustment = Adjustment(self.range, self.value, changed=self.changed)  # type: ignore
            self.adjustment.register(self)
            del self.range  # type: ignore
            del self.value  # type: ignore
            del self.changed  # type: ignore

        if version < 2:
            self.value = None

    def __init__(
        self,
        range=None,
        value=None,
        width=None,
        height=None,
        changed=None,
        adjustment=None,
        step=None,
        page=None,
        bar=None,
        style=None,
        vertical=False,
        replaces=None,
        hovered=None,
        unhovered=None,
        released=None,
        action=None,
        **properties,
    ):
        self.value = None

        if adjustment is None:
            if isinstance(value, renpy.ui.BarValue):
                if isinstance(replaces, Bar):
                    value.replaces(replaces.value)

                self.value = value
                adjustment = value.get_adjustment()
                self.extra_changed = changed

                if renpy.game.interface is not None:
                    renpy.game.interface.timeout(0)

                tooltip = value.get_tooltip()
                if tooltip is not None:
                    properties.setdefault("tooltip", tooltip)

                mouse = value.get_mouse()
                if mouse is not None:
                    properties.setdefault("mouse", mouse)

            else:
                adjustment = Adjustment(range, value, step=step, page=page, changed=changed)

        if style is None:
            if self.value is not None:
                if vertical:
                    style = self.value.get_style()[1]
                else:
                    style = self.value.get_style()[0]
            else:
                if vertical:
                    style = "vbar"
                else:
                    style = "bar"

        if width is not None:
            properties["xmaximum"] = width

        if height is not None:
            properties["ymaximum"] = height

        super(Bar, self).__init__(style=style, **properties)

        self.adjustment = adjustment
        self.focusable = True

        # These are set when we are first rendered.
        self.thumb_dim = 0
        self.height = 0
        self.width = 0
        self.hidden = False

        self.hovered = hovered
        self.unhovered = unhovered

        self.released = released
        self.action = action

    def per_interact(self):
        if self.value is not None:
            adjustment = self.value.get_adjustment()

            if adjustment.value != self.value:
                renpy.display.render.invalidate(self)

            self.adjustment = adjustment

        self.focusable = self.adjustment.adjustable
        self.adjustment.register(self)

    def visit(self):
        rv = []
        self.style._visit_bar(rv.append)
        return rv

    def render(self, width, height, st, at):
        # Handle redrawing.
        if self.value is not None:
            redraw = self.value.periodic(st)

            if redraw is not None:
                renpy.display.render.redraw(self, redraw)

        xminimum, yminimum = renpy.display.layout.xyminimums(self.style, width, height)

        if xminimum is not None:
            width = max(width, xminimum)

        if yminimum is not None:
            height = max(height, yminimum)

        # Store the width and height for the event function to use.
        self.width = width
        self.height = height
        range = self.adjustment.range
        value = self.adjustment.value
        page = self.adjustment.page

        if range <= 0:
            if self.style.unscrollable == "hide":
                self.hidden = True
                return renpy.display.render.Render(width, height)
            elif self.style.unscrollable == "insensitive":
                self.set_style_prefix("insensitive_", True)
        else:
            if self.style.prefix == "insensitive_":
                self.set_style_prefix("idle_", True)

        self.hidden = False

        if self.style.bar_invert ^ self.style.bar_vertical:
            value = range - value

        bar_vertical = self.style.bar_vertical

        if bar_vertical:
            dimension = height
        else:
            dimension = width

        fore_gutter = self.style.fore_gutter
        aft_gutter = self.style.aft_gutter

        active = dimension - fore_gutter - aft_gutter
        if range:
            thumb_dim = active * page // (range + page)
        else:
            thumb_dim = active

        if isinstance(self.style.thumb_offset, tuple):
            fore_thumb_offset = abs(self.style.thumb_offset[0])
            aft_thumb_offset = abs(self.style.thumb_offset[1])
        else:
            fore_thumb_offset = abs(self.style.thumb_offset)
            aft_thumb_offset = fore_thumb_offset

        if bar_vertical:
            thumb = render(self.style.thumb, width, thumb_dim, st, at)
            thumb_shadow = render(self.style.thumb_shadow, width, thumb_dim, st, at)
            thumb_dim = thumb.height
            thumb_dim2 = thumb.width
        else:
            thumb = render(self.style.thumb, thumb_dim, height, st, at)
            thumb_shadow = render(self.style.thumb_shadow, thumb_dim, height, st, at)
            thumb_dim = thumb.width
            thumb_dim2 = thumb.height

        # Remove the offset from the thumb.
        thumb_dim -= fore_thumb_offset + aft_thumb_offset
        self.thumb_dim = thumb_dim

        active -= thumb_dim

        if range:
            fore_size = active * value // range
        else:
            fore_size = active

        fore_size = int(fore_size)

        aft_size = active - fore_size

        fore_size += fore_gutter
        aft_size += aft_gutter

        thumb_align = self.style.thumb_align

        rv = renpy.display.render.Render(width, height)

        if bar_vertical:
            if self.style.bar_resizing:
                foresurf = render(self.style.fore_bar, width, fore_size, st, at)
                aftsurf = render(self.style.aft_bar, width, aft_size, st, at)
                fore_leftover = (thumb_dim2 - foresurf.width) * thumb_align
                aft_leftover = (thumb_dim2 - aftsurf.width) * thumb_align

                rv.blit(thumb_shadow, (0, fore_size - fore_thumb_offset))
                rv.blit(foresurf, (fore_leftover, 0), main=False)
                rv.blit(aftsurf, (aft_leftover, height - aft_size), main=False)
                rv.blit(thumb, (0, fore_size - fore_thumb_offset))

            else:
                foresurf = render(self.style.fore_bar, width, height, st, at)
                aftsurf = render(self.style.aft_bar, width, height, st, at)
                fore_leftover = (thumb_dim2 - foresurf.width) * thumb_align
                aft_leftover = (thumb_dim2 - aftsurf.width) * thumb_align

                rv.blit(thumb_shadow, (0, fore_size - fore_thumb_offset))
                rv.blit(foresurf.subsurface((0, 0, width, fore_size)), (fore_leftover, 0), main=False)
                rv.blit(
                    aftsurf.subsurface((0, height - aft_size, width, aft_size)),
                    (aft_leftover, height - aft_size),
                    main=False,
                )
                rv.blit(thumb, (0, fore_size - fore_thumb_offset))

        else:
            if self.style.bar_resizing:
                foresurf = render(self.style.fore_bar, fore_size, height, st, at)
                aftsurf = render(self.style.aft_bar, aft_size, height, st, at)
                fore_leftover = (thumb_dim2 - foresurf.height) * thumb_align
                aft_leftover = (thumb_dim2 - aftsurf.height) * thumb_align

                rv.blit(thumb_shadow, (fore_size - fore_thumb_offset, 0))
                rv.blit(foresurf, (0, fore_leftover), main=False)
                rv.blit(aftsurf, (width - aft_size, aft_leftover), main=False)
                rv.blit(thumb, (fore_size - fore_thumb_offset, 0))

            else:
                foresurf = render(self.style.fore_bar, width, height, st, at)
                aftsurf = render(self.style.aft_bar, width, height, st, at)
                fore_leftover = (thumb_dim2 - foresurf.height) * thumb_align
                aft_leftover = (thumb_dim2 - aftsurf.height) * thumb_align

                rv.blit(thumb_shadow, (fore_size - fore_thumb_offset, 0))
                rv.blit(foresurf.subsurface((0, 0, fore_size, height)), (0, fore_leftover), main=False)
                rv.blit(
                    aftsurf.subsurface((width - aft_size, 0, aft_size, height)),
                    (width - aft_size, aft_leftover),
                    main=False,
                )
                rv.blit(thumb, (fore_size - fore_thumb_offset, 0))

        if self.focusable:
            rv.add_focus(self, None, 0, 0, width, height)

        return rv

    def focus(self, default=False):
        super(Bar, self).focus(default)
        self.set_transform_event("hover")

        if not default:
            run(self.hovered)

    def unfocus(self, default=False):
        super(Bar, self).unfocus()
        self.set_transform_event("idle")

        if not default:
            run_unhovered(self.hovered)
            run(self.unhovered)

    def event(self, ev, x, y, st):
        if not self.focusable:
            return None

        if not self.is_focused():
            return None

        if self.hidden:
            return None

        range = self.adjustment.range
        old_value = self.adjustment.value
        value = old_value

        vertical = self.style.bar_vertical
        invert = self.style.bar_invert ^ vertical

        if invert:
            value = range - value
            old_inverted_value = value

        grabbed = renpy.display.focus.get_grab() is self
        just_grabbed = False

        ignore_event = False

        if not grabbed and map_event(ev, "bar_activate"):
            renpy.display.tts.speak(renpy.minstore.__("activate"))
            renpy.display.focus.set_grab(self)
            self.set_style_prefix("hover_", True)
            just_grabbed = True
            grabbed = True
            ignore_event = True
            renpy.exports.play(self.style.activate_sound)

        if grabbed:
            if vertical:
                increase = "bar_down"
                decrease = "bar_up"
            else:
                increase = "bar_right"
                decrease = "bar_left"

            if map_event(ev, decrease):
                renpy.display.tts.speak(renpy.minstore.__("decrease"))
                value -= self.adjustment.step
                ignore_event = True

            if map_event(ev, increase):
                renpy.display.tts.speak(renpy.minstore.__("increase"))
                value += self.adjustment.step
                ignore_event = True

            if ev.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONUP, pygame.MOUSEBUTTONDOWN):
                if vertical:
                    tgutter = self.style.fore_gutter
                    bgutter = self.style.aft_gutter
                    zone_height = self.height - tgutter - bgutter - self.thumb_dim
                    if zone_height:
                        value = (y - tgutter - self.thumb_dim / 2) * range / zone_height
                    else:
                        value = 0

                else:
                    lgutter = self.style.fore_gutter
                    rgutter = self.style.aft_gutter
                    zone_width = self.width - lgutter - rgutter - self.thumb_dim
                    if zone_width:
                        value = (x - lgutter - self.thumb_dim / 2) * range / zone_width
                    else:
                        value = 0

                ignore_event = True

            if isinstance(range, int):
                value = int(value)

            if value < 0:
                renpy.display.tts.speak("")
                value = 0

            if value > range:
                renpy.display.tts.speak("")
                value = range

        if invert:
            if value == old_inverted_value:  # type: ignore
                value = old_value
            else:
                value = range - value

        if grabbed and not just_grabbed and map_event(ev, "bar_deactivate"):
            renpy.display.tts.speak(renpy.minstore.__("deactivate"))
            renpy.display.focus.set_grab(None)
            self.set_style_prefix("hover_", True)

            # Invoke rounding adjustment on bar release
            value = self.adjustment.round_value(value, release=True)
            if value != old_value:
                rv = self.adjustment.change(value)
                if rv is not None:
                    return rv

            rv = run(self.released)
            if rv is not None:
                return rv

            raise renpy.display.core.IgnoreEvent()

        if value != old_value:
            value = self.adjustment.round_value(value, release=False)
            rv = self.adjustment.change(value)
            if rv is not None:
                return rv

            if self.extra_changed is not None:
                rv = run(self.extra_changed, value)
                if rv is not None:
                    return rv

            if self.action is not None:
                rv = run(self.action)
                if rv is not None:
                    return rv

        if ignore_event:
            raise renpy.display.core.IgnoreEvent()
        else:
            return None

    def set_style_prefix(self, prefix, root):
        if root:
            if renpy.display.focus.get_grab() is self:
                prefix = "selected_" + prefix

            super(Bar, self).set_style_prefix(prefix, root)

    def _tts(self, raw: bool) -> str:
        return ""

    def _tts_all(self, raw: bool) -> str:
        if self.value is not None:
            alt = self.value.alt
        else:
            alt = ""

        label = "bar" if raw else renpy.minstore.__("bar")
        return self._tts_common(alt, raw=raw) + label


class Conditional(renpy.display.layout.Container):
    """
    This class renders its child if and only if the condition is
    true. Otherwise, it renders nothing. (Well, a Null).

    Warning: the condition MUST NOT update the game state in any
    way, as that would break rollback.
    """

    def __init__(self, condition, *args, **properties):
        super(Conditional, self).__init__(*args, **properties)

        self.condition = condition
        self.null = renpy.display.layout.Null()

        self.state = eval(self.condition, renpy.store.__dict__)

    def render(self, width, height, st, at):
        if self.state:
            return render(self.child, width, height, st, at)
        else:
            return render(self.null, width, height, st, at)

    def event(self, ev, x, y, st):
        state = eval(self.condition, renpy.store.__dict__)

        if state != self.state:
            renpy.display.render.redraw(self, 0)

        self.state = state

        if state:
            return self.child.event(ev, x, y, st)


class TimerState(renpy.python.AlwaysRollback):
    """
    Stores the state of the timer, which may need to be rolled back.
    """

    started = False
    next_event = None


class Timer(renpy.display.layout.Null):
    __version__ = 1

    started = False
    _box_skip = True
    modal = False

    def after_upgrade(self, version):
        if version < 1:
            self.state = TimerState()
            self.state.started = self.started
            self.state.next_event = self.next_event

    def __init__(self, delay, action=None, repeat=False, args=(), kwargs={}, replaces=None, modal=None, **properties):
        super(Timer, self).__init__(**properties)

        if delay <= 0:
            raise Exception("A timer's delay must be > 0.")

        # The delay.
        self.delay = delay

        # Should we repeat the event?
        self.repeat = repeat

        # The time the next event should occur.
        self.next_event = None

        # The function and its arguments.
        self.function = action
        self.args = args
        self.kwargs = kwargs

        # Did we start the timer?
        self.started = False

        # Should this timer trigger on modal events.
        self.modal = (renpy.config.modal_blocks_timer) if (modal is None) else modal

        if isinstance(replaces, Timer):
            self.state = replaces.state
        else:
            self.state = TimerState()

    def render(self, width, height, st, at):
        if not self.state.started:
            self.state.started = True
            self.state.next_event = st + self.delay
            renpy.game.interface.timeout(st)

        return super(Timer, self).render(width, height, st, at)

    def event(self, ev, x, y, st):
        if ev.type == renpy.display.core.TIMEEVENT and self.modal and ev.modal:
            return

        state = self.state

        if not state.started:
            state.started = True
            state.next_event = st + self.delay

        if state.next_event is None:
            return

        if st < state.next_event:
            renpy.game.interface.timeout(state.next_event - st)
            return

        if not self.repeat:
            state.next_event = None
        else:
            state.next_event = state.next_event + self.delay
            if state.next_event < st:
                state.next_event = st + self.delay

            renpy.game.interface.timeout(state.next_event - st)

        return run(self.function, *self.args, **self.kwargs)


class MouseArea(renpy.display.displayable.Displayable):
    # The offset between st and at.
    at_st_offset = 0

    def __init__(self, hovered=None, unhovered=None, replaces=None, **properties):
        super(MouseArea, self).__init__(**properties)

        self.hovered = hovered
        self.unhovered = unhovered

        # Are we hovered right now?
        self.is_hovered = False

        if isinstance(replaces, MouseArea):
            self.is_hovered = replaces.is_hovered

        # Taken from the render.
        self.width = 0
        self.height = 0

    def render(self, width, height, st, at):
        self.width = width
        self.height = height

        self.at_st_offset = at - st

        return Render(width, height)

    def event(self, ev, x, y, st):
        # Mouseareas should not handle events when something else is grabbing.
        if renpy.display.focus.get_grab():
            return

        if renpy.display.focus.pending_focus_type == "keyboard":
            is_hovered = False

        elif (ev.type == renpy.display.core.TIMEEVENT) and ev.modal:
            is_hovered = False

        else:
            mask = render_focus_mask(self.style.focus_mask, self.width, self.height, st, self.at_st_offset + st)

            if isinstance(mask, Render):
                is_hovered = mask.is_pixel_opaque(x, y)
            elif mask is not None:
                is_hovered = False

                if 0 <= x < self.width and 0 <= y < self.height:
                    mask_result = mask(x, y)

                    if callable(mask_result):
                        mask_result = mask_result(x, y, self.width, self.height)

                    is_hovered = bool(mask_result)

            elif 0 <= x < self.width and 0 <= y < self.height:
                is_hovered = True
            else:
                is_hovered = False

        if is_hovered and not self.is_hovered:
            self.is_hovered = True

            return run(self.hovered)

        elif not is_hovered and self.is_hovered:
            self.is_hovered = False

            run_unhovered(self.hovered)
            run(self.unhovered)


class OnEvent(renpy.display.displayable.Displayable):
    """
    This is a displayable that runs an action in response to a transform
    event. It's used to implement the screen language on statement.
    """

    def __init__(self, event, action=[]):
        """
        `event`
            A string giving the event name.

        `action`
            An action or list of actions that are run when the event occurs.
        """

        super(OnEvent, self).__init__()

        self.event_name = event
        self.action = action

    def is_event(self, event):
        if isinstance(self.event_name, str):
            return self.event_name == event
        else:
            return event in self.event_name

    def _handles_event(self, event):
        if self.is_event(event):
            return True
        else:
            return False

    def set_transform_event(self, event):
        if self.is_event(event):
            rv = run(self.action)

            if rv is not None:
                raise renpy.display.core.EndInteraction(rv)

    def render(self, width, height, st, at):
        return renpy.display.render.Render(0, 0)


class AreaPicker(renpy.display.layout.Container):
    """
    This is a displayable that allows the user to pick an area of the screen,
    using two clicks - one to start the selection, and one to end it. It
    will display its child as the selection is made, and calls a callback
    to let Ren'Py know what's going on.
    """

    def __init__(self, rows=None, cols=None, position=None, changed=None, finished=None, persist=False, **properties):
        super(AreaPicker, self).__init__(**properties)

        # The number of entries in the x and y grids, or None
        # to disable gridding.
        self.rows = rows
        self.cols = cols

        # Two rectangles, representing the start and end.
        self.rect0 = None

        # The rectangle-location of the second click.
        self.rect1 = None

        # The width and height of this displayable.
        self.width = 1
        self.height = 1

        # Functions that are called when the size changes, or when the
        # release event occurs.
        self.position = position
        self.changed = changed
        self.finished = finished

        self.persist = persist

    def round_to_grid(self, x, y, current):
        if x == -1 and y == -1:
            return current

        if self.rows is not None:
            xgrid = self.width / self.rows
            w = xgrid
        else:
            xgrid = 1
            w = 0

        if self.cols is not None:
            ygrid = self.height / self.cols
            h = ygrid
        else:
            ygrid = 1
            h = 0

        # Round x and y to the grid.
        px = xgrid * round(x / xgrid)
        py = ygrid * round(y / ygrid)

        if x < px:
            px -= xgrid

        if y < py:
            py -= ygrid

        return (px, py, w, h)

    def get_rect(self):
        if self.rect0 is None or self.rect1 is None:
            return None

        p0x, p0y, p0w, p0h = self.rect0  # type: ignore
        p1x, p1y, p1w, p1h = self.rect1  # type: ignore

        x = min(p0x, p1x)
        y = min(p0y, p1y)
        w = max(p0x + p0w, p1x + p1w) - x
        h = max(p0y + p0h, p1y + p1h) - y

        return (int(x), int(y), int(w), int(h))

    def render(self, width, height, st, at):
        self.width = width
        self.height = height

        rv = renpy.display.render.Render(width, height)
        rv.add_focus(self, None, 0, 0, width, height)

        rect = self.get_rect()

        if rect is not None:
            px, py, pw, ph = rect
            rv.place(self.child, px, py, pw, ph)

        return rv

    def event(self, ev, x, y, st):
        old_rect = self.get_rect()
        grabbed = renpy.display.focus.get_grab()

        finished = False

        if self.is_focused():
            if map_event(ev, "drag_activate"):
                self.rect0 = self.round_to_grid(x, y, self.rect0)
                self.rect1 = self.rect0
                renpy.display.focus.set_grab(self)

            elif map_event(ev, "drag_deactivate"):
                renpy.display.focus.set_grab(None)
                finished = True

            elif not grabbed and not self.persist:
                self.rect0 = self.round_to_grid(x, y, self.rect0)

            if grabbed or not self.persist:
                self.rect1 = self.round_to_grid(x, y, self.rect1)

            run(self.position, (x, y))

            rect = self.get_rect()

            old_showing = old_rect and old_rect[2] and old_rect[3]
            new_showing = rect and rect[2] and rect[3]

            if rect != old_rect:
                if old_showing or new_showing:
                    renpy.display.render.redraw(self, 0)

                run(self.changed, rect)

            if finished and rect:
                renpy.display.render.redraw(self, 0)
                run(self.finished, rect)

                if not self.persist:
                    self.rect0 = self.rect1

        else:
            self.rect0 = None
            self.rect1 = None

            if renpy.display.focus.get_grab() is self:
                renpy.display.focus.set_grab(None)


class WebInput(renpy.display.displayable.Displayable):
    """
    A displayable meant to pull input from an input tag in the web browser.
    """

    # The active input, if any.
    active = None

    def __init__(self, prompt, default="", allow=None, exclude="{}", mask=False, **properties):
        super(WebInput, self).__init__(**properties)

        self.prompt = prompt
        self.default = default
        self.allow = allow
        self.exclude = exclude
        self.mask = mask

        self.value = self.default

    @staticmethod
    def pre_find_focusable():
        WebInput.active = None

    def find_focusable(self, callback, focus_name):
        WebInput.active = self

    @staticmethod
    def post_find_focusable():
        if not renpy.emscripten:
            return

        if WebInput.active is None:
            emscripten.run_script("""endInput();""")
        else:
            WebInput.active.activate()

    def activate(self):
        """
        Makes the input active.
        """

        emscripten.run_script(
            """startInput({0}, {1}, {2}, {3}, {4});""".format(
                json.dumps(self.prompt),
                json.dumps(self.value),
                json.dumps(self.allow),
                json.dumps(self.exclude),
                json.dumps(self.mask),
            )
        )

    def event(self, ev, x, y, st):
        if not emscripten:
            return None

        data = emscripten.run_script_string("""JSON.stringify(inputResult)""")
        data = json.loads(data)

        if data is None:
            renpy.game.interface.timeout(0.05)

        return data

    def render(self, width, height, st, at):
        return renpy.display.render.Render(0, 0)
