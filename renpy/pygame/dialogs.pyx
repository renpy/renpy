# Copyright 2014-2026 Tom Rothamel <pytom@bishoujo.us>
#
# This software is provided 'as-is', without any express or implied
# warranty.  In no event will the authors be held liable for any damages
# arising from the use of this software.
#
# Permission is granted to anyone to use this software for any purpose,
# including commercial applications, and to alter it and redistribute it
# freely, subject to the following restrictions:
#
# 1. The origin of this software must not be misrepresented; you must not
#    claim that you wrote the original software. If you use this software
#    in a product, an acknowledgment in the product documentation would be
#    appreciated but is not required.
# 2. Altered source versions must be plainly marked as such, and must not be
#    misrepresented as being the original software.
# 3. This notice may not be removed or altered from any source distribution.

"""
Native file dialogs and message boxes, provided by SDL.

This module is a Ren'Py addition, and is not part of the pygame API. The file dialogs (`open_file`, `save_file`,
and `open_folder`) ask the operating system to show its own file chooser, and `message_box` shows a message with a
choice of buttons.

Each platform supports a different subset of the options, and ignores the others. File dialogs are available on
Windows, macOS, and Linux. On Android, iOS, and the web, the file dialog functions report an error.

Linux needs other software to show dialogs. File dialogs need an XDG desktop portal that provides a file chooser, or
the zenity program if there is no portal. Message boxes don't use the portal. They use zenity if it is installed, and
otherwise need an X11 display, which can be XWayland. If SDL_VIDEO_DRIVER limits SDL to Wayland, they need zenity.

The functions here must be called from the main thread.
"""

import os
import operator

try:
    import emscripten
except ImportError:
    emscripten = None

from cpython.exc cimport PyErr_CheckSignals
from cpython.ref cimport Py_INCREF, Py_DECREF
from libc.stdlib cimport calloc, free

from .sdl cimport *
from .color cimport to_sdl_color
from .display cimport Window

from . import display
from . import event
from .error import error


cdef extern from "SDL3/SDL.h" nogil:
    const char *SDL_PROP_FILE_DIALOG_FILTERS_POINTER
    const char *SDL_PROP_FILE_DIALOG_NFILTERS_NUMBER
    const char *SDL_PROP_FILE_DIALOG_WINDOW_POINTER
    const char *SDL_PROP_FILE_DIALOG_LOCATION_STRING
    const char *SDL_PROP_FILE_DIALOG_MANY_BOOLEAN
    const char *SDL_PROP_FILE_DIALOG_TITLE_STRING
    const char *SDL_PROP_FILE_DIALOG_ACCEPT_STRING
    const char *SDL_PROP_FILE_DIALOG_CANCEL_STRING
    const char *SDL_HINT_EMSCRIPTEN_ASYNCIFY


cdef extern from *:
    """
    #ifdef __EMSCRIPTEN__
    #include <emscripten.h>
    /* 2 means JSPI, which can yield from any function. Asyncify, 1, only yields from functions it was told of. */
    #define renpy_web_can_yield() (emscripten_has_asyncify() == 2)
    #else
    #define renpy_web_can_yield() 0
    #endif
    """
    bint renpy_web_can_yield()


# The name SDL gives the platform, such as "Linux", "Android", or "Emscripten".
PLATFORM = SDL_GetPlatform().decode("utf-8")

# True if this is the web, and SDL can yield to the browser while it shows a message box.
WEB_CAN_YIELD = bool(renpy_web_can_yield())


# How long a blocking file dialog sleeps between checks for its result, in milliseconds.
DEF WAIT_INTERVAL = 10


################################################################################
# Argument conversion
################################################################################

cdef bytes encode_text(value, name):
    """
    Returns the string `value`, the argument called `name`, as the UTF-8 that SDL expects.
    """

    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string, not {type(value).__name__}.")

    if "\0" in value:
        raise ValueError(f"{name} must not contain a null character.")

    return value.encode("utf-8", "surrogateescape")


cdef bytes encode_optional_text(value, name):
    """
    As encode_text, but returns None when `value` is None.
    """

    if value is None:
        return None

    return encode_text(value, name)


cdef SDL_Window *get_sdl_window(window) except? NULL:
    """
    Returns the SDL window a dialog is shown for, or NULL if it has no parent window.

    `window` is None for the main window, when there is one, False for no window, or a Window.
    """

    if window is None:
        window = display.get_window()

    if window is None or window is False:
        return NULL

    if not isinstance(window, Window):
        raise TypeError(f"window must be a Window, None, or False, not {type(window).__name__}.")

    return (<Window> window).window


################################################################################
# File dialogs
################################################################################

cdef class FileDialog:
    """
    A file dialog that was shown with a callback. The file dialog functions return one when given a `callback`;
    it can't be created directly.
    """

    # The encoded filter names and patterns that `filters` points into.
    cdef list filter_text

    # The filters given to SDL, which must stay valid until SDL calls file_dialog_callback, or NULL.
    cdef SDL_DialogFileFilter *filters

    # The function to call with the result, or None once it has been called, was cancelled, or for a blocking
    # dialog.
    cdef object callback

    # True if the dialog was shown with a callback.
    cdef bint has_callback

    # True once SDL has reported the result.
    cdef bint done

    # True once cancel() has prevented the callback from being called.
    cdef bint cancelled

    # True once the callback has been called.
    cdef bint delivered

    # The paths the user chose. Empty if the user cancelled or the dialog failed.
    cdef list paths

    # The reason the dialog failed, or None if it has not.
    cdef object error_message

    def __init__(self):
        raise TypeError("FileDialog can't be created directly. Pass a callback to a file dialog function.")

    def __dealloc__(self):
        free(self.filters)

    @property
    def pending(self):
        """
        True until the callback has been called or the dialog has been cancelled.
        """

        return not (self.cancelled or self.delivered)

    def cancel(self):
        """
        Prevents the callback from being called. After this returns, the callback will never be called, even if the
        user has already chosen a file.

        SDL can't close a file dialog, so the dialog stays on the screen until the user dismisses it, and what
        they choose is then discarded.

        Returns True if this prevented the callback from being called, or False if the callback had already been
        called or the dialog had already been cancelled. This must be called from the main thread.
        """

        if not SDL_IsMainThread():
            raise error("A file dialog can only be cancelled from the main thread.")

        if self.cancelled or self.delivered:
            return False

        self.cancelled = True
        self.callback = None

        return True

    cdef set_filters(self, filters):
        """
        Converts `filters`, a sequence of (name, pattern) pairs, into the array SDL takes.
        """

        cdef Py_ssize_t i

        if isinstance(filters, str):
            raise TypeError("filters must be a sequence of (name, pattern) pairs, not a string.")

        pairs = [ ]

        for entry in filters:
            try:
                if isinstance(entry, str):
                    raise TypeError()

                name, pattern = entry
            except (TypeError, ValueError):
                raise ValueError(f"Each filter must be a (name, pattern) pair, not {entry!r}.") from None

            if not isinstance(pattern, str):
                pattern = ";".join(pattern)

            pairs.append((encode_text(name, "A filter name"), encode_text(pattern, "A filter pattern")))

        if not pairs:
            return

        self.filters = <SDL_DialogFileFilter *> calloc(len(pairs), sizeof(SDL_DialogFileFilter))

        if self.filters == NULL:
            raise MemoryError()

        self.filter_text = pairs

        for i, (name, pattern) in enumerate(pairs):
            self.filters[i].name = <bytes> name
            self.filters[i].pattern = <bytes> pattern


# The file dialogs that have a result and a callback that has not been called. SDL's callback adds to this from
# whichever thread it runs on, and deliver_results empties it on the main thread.
ready = [ ]


cdef void call_callback(FileDialog request) noexcept:
    """
    Calls the callback of `request` with its result, unless it was cancelled. An exception raised by the callback
    can't propagate, and is reported as unraisable.
    """

    if request.cancelled:
        return

    callback = request.callback

    request.callback = None
    request.delivered = True

    callback(request.paths, request.error_message)


def deliver_results():
    """
    Calls the callbacks of the file dialogs that have a result. The event module calls this each time it has polled
    SDL for events, so that callbacks run on the main thread, outside of SDL's own handling of the dialog.
    """

    if not ready or not SDL_IsMainThread():
        return

    # A callback may handle events itself, and so reach this function again.
    while ready:
        request = ready.pop(0)
        event._expected_wakes -= 1

        call_callback(request)


event._after_poll.append(deliver_results)


cdef void file_dialog_callback(void *userdata, const char *const *filelist, int filter) noexcept with gil:
    """
    Called by SDL with the result of the file dialog `userdata`, a FileDialog that SDL holds a reference to, which
    this releases. This may be called on any thread, and on the main thread may be called before the dialog
    function returns.
    """

    cdef FileDialog request = <FileDialog> userdata
    cdef const char *message
    cdef Py_ssize_t i = 0

    try:
        if filelist == NULL:
            # SDL's error is per-thread, so it has to be read here.
            message = SDL_GetError()

            if message != NULL and message[0]:
                request.error_message = message.decode("utf-8", "replace")
            else:
                request.error_message = "The file dialog failed."

        else:
            paths = [ ]

            while filelist[i] != NULL:
                # SDL's zenity driver reports a cancelled dialog as a single empty path.
                if filelist[i][0]:
                    paths.append(filelist[i].decode("utf-8", "surrogateescape"))

                i += 1

            request.paths = paths

    except Exception as e:
        request.error_message = f"The result of the file dialog could not be read: {e}"

    request.done = True

    # The callback is not called here, as this may be the wrong thread, and SDL may not have finished with the
    # dialog or its window.
    if request.has_callback:
        ready.append(request)
        event._wake()

    Py_DECREF(request)


cdef show_file_dialog(SDL_FileDialogType kind, title, location, filters, many, accept, cancel, window, callback):
    """
    Shows a file dialog of the given kind. Returns the list of chosen paths, or a FileDialog if `callback` is not
    None.
    """

    cdef FileDialog request
    cdef SDL_PropertiesID props
    cdef SDL_Window *sdl_window
    cdef bint ok = True

    if not SDL_IsMainThread():
        raise error("A file dialog can only be shown from the main thread.")

    if callback is not None and not callable(callback):
        raise TypeError("callback must be callable or None.")

    # Until SDL is initialized, it considers every thread to be the main thread, so the callback could be called on
    # any thread that polled for events.
    if callback is not None and not SDL_WasInit(SDL_INIT_EVENTS):
        raise error("The event system must be initialized before a file dialog is given a callback.")

    title = encode_optional_text(title, "title")
    accept = encode_optional_text(accept, "accept")
    cancel = encode_optional_text(cancel, "cancel")

    if location is not None:
        location = os.fspath(location)

        if isinstance(location, bytes):
            location = os.fsdecode(location)

        location = encode_text(location, "location")

    sdl_window = get_sdl_window(window)

    request = FileDialog.__new__(FileDialog)
    request.paths = [ ]
    request.callback = callback
    request.has_callback = callback is not None

    if filters is not None:
        request.set_filters(filters)

    props = SDL_CreateProperties()

    if not props:
        raise error()

    try:
        if request.filters != NULL:
            ok = ok and SDL_SetPointerProperty(props, SDL_PROP_FILE_DIALOG_FILTERS_POINTER, request.filters)
            ok = ok and SDL_SetNumberProperty(props, SDL_PROP_FILE_DIALOG_NFILTERS_NUMBER, len(request.filter_text))

        if sdl_window != NULL:
            ok = ok and SDL_SetPointerProperty(props, SDL_PROP_FILE_DIALOG_WINDOW_POINTER, sdl_window)

        if location is not None:
            ok = ok and SDL_SetStringProperty(props, SDL_PROP_FILE_DIALOG_LOCATION_STRING, <bytes> location)

        if many:
            ok = ok and SDL_SetBooleanProperty(props, SDL_PROP_FILE_DIALOG_MANY_BOOLEAN, True)

        if title is not None:
            ok = ok and SDL_SetStringProperty(props, SDL_PROP_FILE_DIALOG_TITLE_STRING, <bytes> title)

        if accept is not None:
            ok = ok and SDL_SetStringProperty(props, SDL_PROP_FILE_DIALOG_ACCEPT_STRING, <bytes> accept)

        if cancel is not None:
            ok = ok and SDL_SetStringProperty(props, SDL_PROP_FILE_DIALOG_CANCEL_STRING, <bytes> cancel)

        if not ok:
            raise error()

        # This reference belongs to SDL, and is released once file_dialog_callback has been called.
        Py_INCREF(request)

        if PLATFORM == "Android":
            # SDL's Android dialogs give content:// URIs, which can't be opened as files, rather than paths. Fail in
            # the way SDL does on the platforms that have no file dialogs.
            SDL_SetError("That operation is not supported")
            file_dialog_callback(<void *> request, NULL, -1)

        else:
            # Some platforms show a modal dialog here, and only return once the user has closed it.
            with nogil:
                SDL_ShowFileDialogWithProperties(kind, file_dialog_callback, <void *> request, props)

    finally:
        SDL_DestroyProperties(props)

    if request.has_callback:
        # Balanced by deliver_results, once SDL has reported the result.
        event._expected_wakes += 1

        return request

    # Some platforms only report the result while the main thread is handling events.
    while not request.done:
        with nogil:
            SDL_PumpEvents()
            SDL_Delay(WAIT_INTERVAL)

        PyErr_CheckSignals()

    if request.error_message is not None:
        raise error(request.error_message)

    return request.paths


def open_file(*, title=None, location=None, filters=None, many=False, accept=None, cancel=None, window=None, callback=None):
    """
    Shows a dialog that asks the user to choose one or more existing files.

    `title`
        The title of the dialog, a string, or None for the platform's default.

    `location`
        The folder the dialog starts in, or the file that is selected at first. A string or path-like object, or
        None for the platform's default.

    `filters`
        The types of file the user can choose between, or None to allow all files. A sequence of (name, pattern)
        pairs, where the name is shown to the user, and the pattern is either a string of file extensions
        separated by semicolons (like "png;jpg"), a sequence of extensions, or "*" to match all files.
        Extensions consist of letters, digits, hyphens, underscores, and periods.

    `many`
        If true, the user can choose more than one file.

    `accept`
        The label of the button that accepts the choice, or None for the platform's default.

    `cancel`
        The label of the button that cancels the dialog, or None for the platform's default.

    `window`
        The Window the dialog belongs to. None uses the main window, if it exists, and False shows the dialog
        without a parent window.

    `callback`
        If None, this function waits until the user closes the dialog, and returns a list of the paths that were
        chosen, which is empty if the user cancelled. The window is not redrawn while this waits. If the dialog
        fails or isn't supported, a renpy.pygame.error is raised.

        Otherwise, this function returns a FileDialog immediately. Once the user closes the dialog,
        `callback` is called with two arguments: the list of paths (empty if the user cancelled or the dialog
        failed), and None or a string giving the reason the dialog failed. It is called on the main thread, when
        events are next processed, which is always after this function has returned, unless FileDialog.cancel is
        called first. On platforms where the dialog is modal, such as macOS when there is no parent window, this
        function doesn't return until the user has closed the dialog. The callback can't raise an exception to its
        caller, so it must not raise Ren'Py's control-flow exceptions. A callback can only be given once the
        event system has been initialized, which Ren'Py does when it starts.

    Platforms may ignore any of these options. File dialogs are not supported on Android, iOS, and the web.
    """

    return show_file_dialog(SDL_FILEDIALOG_OPENFILE, title, location, filters, many, accept, cancel, window, callback)


def save_file(*, title=None, location=None, filters=None, accept=None, cancel=None, window=None, callback=None):
    """
    Shows a dialog that asks the user to choose the name of a file to save to. The file might not exist, and is
    not created. The arguments and result are those of open_file, except that only one file can be chosen.
    """

    return show_file_dialog(SDL_FILEDIALOG_SAVEFILE, title, location, filters, False, accept, cancel, window, callback)


def open_folder(*, title=None, location=None, many=False, accept=None, cancel=None, window=None, callback=None):
    """
    Shows a dialog that asks the user to choose one or more folders. The arguments and result are those of
    open_file, except that there are no filters.
    """

    return show_file_dialog(SDL_FILEDIALOG_OPENFOLDER, title, location, None, many, accept, cancel, window, callback)


################################################################################
# Message boxes
################################################################################

# Maps the `kind` argument of message_box to SDL's flag.
MESSAGE_BOX_KINDS = {
    None: 0,
    "info": SDL_MESSAGEBOX_INFORMATION,
    "warning": SDL_MESSAGEBOX_WARNING,
    "error": SDL_MESSAGEBOX_ERROR,
}

# Maps the `button_order` argument of message_box to SDL's flag.
MESSAGE_BOX_BUTTON_ORDERS = {
    None: 0,
    "left_to_right": SDL_MESSAGEBOX_BUTTONS_LEFT_TO_RIGHT,
    "right_to_left": SDL_MESSAGEBOX_BUTTONS_RIGHT_TO_LEFT,
}

# Maps the keys of the `colors` argument of message_box to SDL's index for that color.
MESSAGE_BOX_COLORS = {
    "background": SDL_MESSAGEBOX_COLOR_BACKGROUND,
    "text": SDL_MESSAGEBOX_COLOR_TEXT,
    "button_border": SDL_MESSAGEBOX_COLOR_BUTTON_BORDER,
    "button_background": SDL_MESSAGEBOX_COLOR_BUTTON_BACKGROUND,
    "button_selected": SDL_MESSAGEBOX_COLOR_BUTTON_SELECTED,
}


cdef get_button_index(value, name, count):
    """
    Returns `value`, the message_box argument called `name`, as an index into `count` buttons, or None.
    """

    if value is None:
        return None

    value = operator.index(value)

    if not 0 <= value < count:
        raise ValueError(f"{name} must be the index of a button, from 0 to {count - 1}, not {value}.")

    return value


def message_box(title, message, buttons=("OK",), *, kind=None, default=None, cancel=None, button_order=None, colors=None, window=None):
    """
    Shows a message box, and waits for the user to close it. The window is not redrawn while this waits.

    `title`
        The title of the message box, a string. None is the same as the empty string.

    `message`
        The message to show, a string.

    `buttons`
        A sequence of strings giving the labels of the buttons. By default, there is a single "OK" button.

    `kind`
        One of "info", "warning", or "error" to show the message as that kind of message, usually with an icon, or
        None.

    `default`
        The index of the button that the return key selects, or None.

    `cancel`
        The index of the button that the escape key selects, or None.

    `button_order`
        "left_to_right" to place the first button on the left, "right_to_left" to place it on the right, or None
        for the platform's default.

    `colors`
        None, or a dictionary giving the colors of the message box on the platforms that support it. It must have
        the keys "background", "text", "button_border", "button_background", and "button_selected", each with a
        color as its value.

    `window`
        The Window the message box belongs to. None uses the main window, if it exists, and False shows the
        message box without a parent window.

    Returns the index of the button the user chose, or None if the message box was closed without a button being
    chosen. Raises a renpy.pygame.error if the message box can't be shown.

    Platforms may ignore `kind`, `default`, `cancel`, `button_order`, and `colors`.

    On the web, a message box with more than one button needs a web runtime built with JSPI, which is the default.
    With other runtimes, it raises a renpy.pygame.error, and a message box with one button is shown as a browser
    alert, which ignores the label of the button.
    """

    cdef SDL_MessageBoxData data
    cdef SDL_MessageBoxButtonData *button_data
    cdef SDL_MessageBoxColorScheme scheme
    cdef SDL_Color color
    cdef int button_id = -1
    cdef int color_index
    cdef cbool shown
    cdef Py_ssize_t i
    cdef const char *old_hint
    cdef bytes old_asyncify = None
    cdef bint can_yield = WEB_CAN_YIELD

    if not SDL_IsMainThread():
        raise error("A message box can only be shown from the main thread.")

    title = encode_text("" if title is None else title, "title")
    message = encode_text(message, "message")

    if isinstance(buttons, str):
        raise TypeError("buttons must be a sequence of strings, not a string.")

    labels = [ encode_text(label, "A button label") for label in buttons ]

    if not labels:
        raise ValueError("A message box needs at least one button.")

    default = get_button_index(default, "default", len(labels))
    cancel = get_button_index(cancel, "cancel", len(labels))

    try:
        data.flags = MESSAGE_BOX_KINDS[kind]
    except (KeyError, TypeError):
        raise ValueError(f"kind must be 'info', 'warning', 'error', or None, not {kind!r}.") from None

    try:
        data.flags |= MESSAGE_BOX_BUTTON_ORDERS[button_order]
    except (KeyError, TypeError):
        raise ValueError(f"button_order must be 'left_to_right', 'right_to_left', or None, not {button_order!r}.") from None

    data.colorScheme = NULL

    if colors is not None:
        if not isinstance(colors, dict):
            raise TypeError(f"colors must be a dictionary or None, not {type(colors).__name__}.")

        if set(colors) != set(MESSAGE_BOX_COLORS):
            raise ValueError(f"colors must have exactly the keys {', '.join(MESSAGE_BOX_COLORS)}.")

        for name, value in colors.items():
            to_sdl_color(value, &color)

            color_index = MESSAGE_BOX_COLORS[name]
            scheme.colors[color_index].r = color.r
            scheme.colors[color_index].g = color.g
            scheme.colors[color_index].b = color.b

        data.colorScheme = &scheme

    data.window = get_sdl_window(window)

    on_web = PLATFORM == "Emscripten"

    # Without yielding, SDL can only use the browser's alert function, which has one button and reports no choice.
    web_alert = on_web and not can_yield

    if web_alert and len(labels) > 1:
        raise error("This web runtime can't show a message box with more than one button.")

    data.title = <bytes> title
    data.message = <bytes> message
    data.numbuttons = len(labels)

    button_data = <SDL_MessageBoxButtonData *> calloc(len(labels), sizeof(SDL_MessageBoxButtonData))

    if button_data == NULL:
        raise MemoryError()

    try:
        for i, label in enumerate(labels):
            # Some platforms report 0 when the message box is closed without a button being chosen, so 0 isn't used.
            button_data[i].buttonID = i + 1
            button_data[i].text = <bytes> label

        if default is not None:
            button_data[<Py_ssize_t> default].flags |= SDL_MESSAGEBOX_BUTTON_RETURNKEY_DEFAULT

        if cancel is not None:
            button_data[<Py_ssize_t> cancel].flags |= SDL_MESSAGEBOX_BUTTON_ESCAPEKEY_DEFAULT

        data.buttons = button_data

        if on_web:
            # SDL has to yield to the browser to wait for a choice of button, which Ren'Py otherwise stops it from
            # doing. A runtime that can't yield would crash, and Ren'Py only stops SDL once init is over.
            old_hint = SDL_GetHint(SDL_HINT_EMSCRIPTEN_ASYNCIFY)
            old_asyncify = old_hint if old_hint != NULL else None
            SDL_SetHint(SDL_HINT_EMSCRIPTEN_ASYNCIFY, "1" if can_yield else "0")

        try:
            # The environment or a hint with a higher priority can prevent the change.
            if on_web and SDL_GetHintBoolean(SDL_HINT_EMSCRIPTEN_ASYNCIFY, True) != can_yield:
                raise error("The SDL_EMSCRIPTEN_ASYNCIFY hint prevents message boxes from being shown.")

            with nogil:
                shown = SDL_ShowMessageBox(&data, &button_id)

            # Restoring the hint can replace SDL's error, so this has to come first.
            if not shown:
                raise error()

        finally:
            if on_web:
                if old_asyncify is None:
                    SDL_ResetHint(SDL_HINT_EMSCRIPTEN_ASYNCIFY)
                else:
                    SDL_SetHint(SDL_HINT_EMSCRIPTEN_ASYNCIFY, old_asyncify)

        if emscripten is not None:
            # SDL leaves the elements of closed message boxes in the page.
            emscripten.run_script(
                "document.querySelectorAll('dialog.SDL3_messagebox:not([open])').forEach((e) => e.remove());"
            )

    finally:
        free(button_data)

    if web_alert:
        return 0

    if not 1 <= button_id <= len(labels):
        return None

    return button_id - 1
