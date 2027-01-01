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
Tests for renpy.pygame.dialogs, the native file dialogs and message boxes.

The tests that show a dialog run against a controlled zenity, the program SDL runs to show dialogs on Linux, so
they need no display server and no person. They do not cover the dialogs of other platforms, SDL's portal driver,
or whether a real dialog honors each option.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from renpy.pygame import dialogs

ROOT: Path = Path(__file__).resolve().parents[2]

# A stand-in for zenity. It answers SDL's version check, appends its other command lines to the log, and then
# behaves as its configuration file says: it waits for a file to exist, prints its output, and exits with a status.
# It is configured through a file because SDL gives the programs it runs a copy of the environment it took earlier.
BACKEND: str = """
import json
import os
import sys
import time

if "--version" in sys.argv:
    print("4.0.1")
    sys.exit(0)

directory = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(directory, "config.json"), encoding="utf-8") as f:
    config = json.load(f)

with open(os.path.join(directory, "log.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")

while config["wait_for"] and not os.path.exists(config["wait_for"]):
    time.sleep(0.005)

sys.stdout.write(config["output"])
sys.stdout.flush()

with open(os.path.join(directory, "finished"), "a", encoding="utf-8") as f:
    f.write("finished\\n")

sys.exit(config["status"])
"""

# Code that starts each scenario. The scenario stores what the test should see in `result`.
PRELUDE: str = """
import json
import os
import sys
import time

from renpy import pygame
from renpy.pygame import dialogs

DIRECTORY = os.environ["RENPY_TEST_DIALOG_DIRECTORY"]
RELEASE = os.path.join(DIRECTORY, "release")

result = {}


def configure(output="", status=0, wait=False):
    # Sets what the backend prints and the status it exits with. If wait is true, it first waits for release().
    with open(os.path.join(DIRECTORY, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"output": output, "status": status, "wait_for": RELEASE if wait else None}, f)


def release():
    # Lets a waiting backend answer.
    open(RELEASE, "w").close()


def commands():
    # Returns the command lines the backend was run with, each a list of arguments.
    try:
        with open(os.path.join(DIRECTORY, "log.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]
    except FileNotFoundError:
        return []


def wait_until_shown(count=1):
    # Waits until the backend has been run to show `count` dialogs, which SDL does from a thread of its own.
    deadline = time.monotonic() + 20
    while len(commands()) < count:
        assert time.monotonic() < deadline, "The dialog was not shown."
        time.sleep(0.005)


def wait_until_finished():
    # Waits until the backend has printed its answer, then gives SDL's thread time to read it and report it.
    deadline = time.monotonic() + 20
    while not os.path.exists(os.path.join(DIRECTORY, "finished")):
        assert time.monotonic() < deadline, "The backend did not finish."
        time.sleep(0.005)
    time.sleep(0.2)


def pump_until(condition, timeout=20):
    # Handles events until condition() is true. Returns false if it is still not true after the timeout.
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        pygame.event.pump()
        time.sleep(0.005)
    return True


def pump_for(seconds):
    # Handles events for a while, so that a callback that is going to be called has been.
    pump_until(lambda: False, seconds)


configure()
"""

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Controlled zenity backend for Linux")


def run_scenario(directory: Path, code: str, video_driver: str = "x11") -> dict[str, Any]:
    """
    Runs a snippet that shows dialogs in a fresh interpreter whose only zenity is the controlled backend, and
    returns the `result` dictionary the snippet filled in.

    A fresh interpreter is needed because SDL chooses its dialog driver, and copies the environment it gives to
    the programs it runs, once per process. The PATH holds only the backend, so a real zenity can never be shown,
    and the video driver is x11 by default because SDL's X11 message box is the one that tries zenity first.
    """

    backend = directory / "zenity"
    backend.write_text("#!" + sys.executable + "\n" + textwrap.dedent(BACKEND), encoding="utf-8")
    backend.chmod(0o700)

    env = {key: value for key, value in os.environ.items() if key not in ("WAYLAND_DISPLAY", "DISPLAY")}
    env.update(
        PATH=str(directory),
        PYTHONPATH=str(ROOT),
        RENPY_TEST_DIALOG_DIRECTORY=str(directory),
        SDL_FILE_DIALOG_DRIVER="zenity",
        SDL_VIDEODRIVER=video_driver,
    )

    output = directory / "result.json"
    epilogue = f"\nwith open({str(output)!r}, 'w', encoding='utf-8') as f:\n    json.dump(result, f)\n"

    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", textwrap.dedent(PRELUDE) + textwrap.dedent(code) + epilogue],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr

    return json.loads(output.read_text(encoding="utf-8"))


################################################################################
# Blocking file dialogs
################################################################################


@linux_only
def test_open_file_returns_chosen_paths_and_passes_options(tmp_path: Path) -> None:
    """
    A blocking open_file returns every path the user chose, including one that is not ASCII, and gives the
    dialog its title, starting location, button labels, filters, and whether many files may be chosen.
    """

    result = run_scenario(
        tmp_path,
        """
        configure(output="/home/eileen/one.png\\n/home/eileen/caf\\u00e9.jpg\\n")
        result["paths"] = dialogs.open_file(
            title="Ouvrir une image",
            location="/home/eileen",
            filters=[("Images", "png;jpg"), ("Scripts", ["rpy", "rpym"]), ("All files", "*")],
            many=True,
            accept="Choose",
            cancel="Never mind",
        )
        result["command"] = commands()[-1]
        """,
    )

    assert result["paths"] == ["/home/eileen/one.png", "/home/eileen/caf\u00e9.jpg"]

    command = result["command"]
    assert "--multiple" in command
    assert "--save" not in command and "--directory" not in command
    assert command[command.index("--title") + 1] == "Ouvrir une image"
    assert command[command.index("--filename") + 1] == "/home/eileen"
    assert command[command.index("--ok-label") + 1] == "Choose"
    assert command[command.index("--cancel-label") + 1] == "Never mind"
    assert [i for i in command if i.startswith("--file-filter=")] == [
        "--file-filter=Images | *.png *.jpg",
        "--file-filter=Scripts | *.rpy *.rpym",
        "--file-filter=All files | *.*",
    ]


@linux_only
def test_file_dialog_defaults_pass_no_options(tmp_path: Path) -> None:
    """
    A file dialog given no arguments asks for a single file and sets nothing else, rather than passing empty
    titles, locations, or filters. A path-like location is accepted.
    """

    result = run_scenario(
        tmp_path,
        """
        import pathlib
        configure(output="/home/eileen/one.png\\n")
        result["paths"] = dialogs.open_file()
        result["default"] = commands()[-1]
        dialogs.open_file(location=pathlib.Path("/home/eileen"))
        result["pathlike"] = commands()[-1]
        """,
    )

    assert result["paths"] == ["/home/eileen/one.png"]
    assert result["default"] == ["--file-selection", "--separator=\n"]
    assert result["pathlike"] == ["--file-selection", "--separator=\n", "--filename", "/home/eileen"]


@linux_only
def test_save_file_and_open_folder_show_their_own_kind_of_dialog(tmp_path: Path) -> None:
    """
    save_file shows a save dialog and open_folder a folder chooser, each returning what was chosen.
    """

    result = run_scenario(
        tmp_path,
        """
        configure(output="/home/eileen/new.txt\\n")
        result["saved"] = dialogs.save_file(filters=[("Text", "txt")])
        result["save_command"] = commands()[-1]

        configure(output="/home/eileen/a\\n/home/eileen/b\\n")
        result["folders"] = dialogs.open_folder(many=True)
        result["folder_command"] = commands()[-1]
        """,
    )

    assert result["saved"] == ["/home/eileen/new.txt"]
    assert "--save" in result["save_command"]
    assert "--multiple" not in result["save_command"]
    assert "--file-filter=Text | *.txt" in result["save_command"]

    assert result["folders"] == ["/home/eileen/a", "/home/eileen/b"]
    assert "--directory" in result["folder_command"]
    assert "--multiple" in result["folder_command"]


@linux_only
def test_blocking_file_dialog_reports_cancellation_and_failure(tmp_path: Path) -> None:
    """
    A blocking file dialog returns an empty list when the user cancels, which zenity reports with status 1, and
    raises renpy.pygame.error when the dialog fails or SDL rejects a filter.
    """

    result = run_scenario(
        tmp_path,
        """
        configure(status=1)
        result["cancelled"] = dialogs.open_file()

        configure(status=5)
        try:
            dialogs.open_file()
        except pygame.error as e:
            result["failure"] = str(e)

        count = len(commands())
        try:
            dialogs.open_file(filters=[("Bad", "not an extension")])
        except pygame.error as e:
            result["bad_filter"] = str(e)
        result["shown_for_bad_filter"] = len(commands()) - count
        """,
    )

    assert result["cancelled"] == []
    assert "zenity" in result["failure"]
    assert "filter" in result["bad_filter"]
    assert result["shown_for_bad_filter"] == 0


################################################################################
# File dialogs with a callback
################################################################################


@linux_only
def test_callback_receives_paths_when_events_are_processed(tmp_path: Path) -> None:
    """
    A file dialog given a callback returns a pending FileDialog at once, and calls the callback with the paths
    only when events are next processed on the main thread, after which it is no longer pending.

    SDL's zenity driver reports the result on a thread of its own, so the callback records the thread it runs on.
    The backend also answers while the main thread is idle, and the callback must not have run by then.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        configure(output="/home/eileen/one.png\\n", wait=True)
        import threading
        calls = []
        threads = []

        def callback(paths, error):
            calls.append([paths, error])
            threads.append(threading.current_thread() is threading.main_thread())

        dialog = dialogs.open_file(callback=callback)
        result["type"] = type(dialog).__name__
        result["pending_at_first"] = dialog.pending

        release()
        wait_until_finished()
        result["calls_before_pump"] = list(calls)

        result["called"] = pump_until(lambda: calls)
        result["calls"] = calls
        result["on_main_thread"] = threads
        result["pending_at_end"] = dialog.pending
        result["cancel_after_call"] = dialog.cancel()
        """,
    )

    assert result["type"] == "FileDialog"
    assert result["pending_at_first"] is True
    assert result["calls_before_pump"] == []
    assert result["called"] is True
    assert result["calls"] == [[["/home/eileen/one.png"], None]]
    assert result["on_main_thread"] == [True]
    assert result["pending_at_end"] is False
    assert result["cancel_after_call"] is False


@linux_only
def test_callback_receives_error_when_dialog_fails(tmp_path: Path) -> None:
    """
    When a dialog given a callback fails, the callback gets an empty list of paths and the reason, both when the
    backend fails later and when SDL rejects the dialog before showing it. SDL reports the rejection before the
    dialog function returns, but the callback still waits for events to be processed, so the caller always has the
    FileDialog first.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        configure(status=5)
        calls = []
        dialogs.open_file(callback=lambda paths, error: calls.append([paths, error]))
        result["called"] = pump_until(lambda: calls)
        result["calls"] = list(calls)

        del calls[:]
        dialogs.open_file(filters=[("Bad", "not an extension")], callback=lambda paths, error: calls.append([paths, error]))
        result["rejected_calls_at_return"] = list(calls)
        result["rejected"] = pump_until(lambda: calls)
        result["rejected_calls"] = calls
        """,
    )

    assert result["called"] is True
    assert len(result["calls"]) == 1
    assert result["calls"][0][0] == []
    assert "zenity" in result["calls"][0][1]

    assert result["rejected_calls_at_return"] == []
    assert result["rejected"] is True
    assert len(result["rejected_calls"]) == 1
    assert result["rejected_calls"][0][0] == []
    assert "filter" in result["rejected_calls"][0][1]


@linux_only
def test_result_ends_a_wait_for_events(tmp_path: Path) -> None:
    """
    A result that arrives while the main thread is waiting for an event is delivered then, rather than when some
    unrelated event happens to end the wait, and adds no event of its own to the queue.

    Nothing else produces an event in this scenario, so the wait only ends because the callback posts one. If the
    result didn't end the wait, the scenario would hang until its timeout.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        configure(output="/home/eileen/one.png\\n")
        chosen = pygame.event.register("CHOSEN")
        dialogs.open_file(callback=lambda paths, error: pygame.event.post(pygame.event.Event(chosen, paths=paths)))

        event = pygame.event.wait()
        result["type_matches"] = event.type == chosen
        result["paths"] = event.paths
        result["other_events"] = len(pygame.event.get())
        """,
    )

    assert result["type_matches"] is True
    assert result["paths"] == ["/home/eileen/one.png"]
    assert result["other_events"] == 0


@linux_only
def test_result_is_delivered_when_the_wake_up_is_missed(tmp_path: Path) -> None:
    """
    A result is still delivered to a main thread that is waiting for an event when the wake-up doesn't reach it,
    because a wait polls regularly while a dialog is open. Without that, the scenario would hang until its timeout.

    SDL can miss a wake-up that arrives just as a wait begins. That can't be timed from a test, so the wake-up is
    replaced with a function that does nothing.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        import threading
        pygame.event._wake = lambda: None
        configure(output="/home/eileen/one.png\\n", wait=True)
        chosen = pygame.event.register("CHOSEN")
        dialogs.open_file(callback=lambda paths, error: pygame.event.post(pygame.event.Event(chosen, paths=paths)))

        # The backend answers once the main thread is waiting, so the poll that starts the wait can't deliver it.
        threading.Timer(0.2, release).start()
        result["paths"] = pygame.event.wait().paths
        """,
    )

    assert result["paths"] == ["/home/eileen/one.png"]


@linux_only
def test_cancel_while_dialog_is_open_prevents_callback(tmp_path: Path) -> None:
    """
    Cancelling a dialog that is still open means its callback is never called, even though the user then chooses
    a file. A second cancel reports that there was nothing left to prevent.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        configure(output="/home/eileen/one.png\\n", wait=True)
        calls = []
        dialog = dialogs.open_file(callback=lambda paths, error: calls.append([paths, error]))

        result["cancel"] = dialog.cancel()
        result["pending"] = dialog.pending
        result["second_cancel"] = dialog.cancel()

        release()
        wait_until_finished()
        pump_for(0.3)
        result["calls"] = calls
        """,
    )

    assert result["cancel"] is True
    assert result["pending"] is False
    assert result["second_cancel"] is False
    assert result["calls"] == []


@linux_only
def test_cancel_after_result_is_reported_prevents_callback(tmp_path: Path) -> None:
    """
    Cancelling after the user has chosen a file, but before events have been processed, still prevents the
    callback.

    The wait before cancelling gives SDL's thread time to report the result, so the callback is already waiting
    for the main thread when it is cancelled. If that thread were slow, this would repeat the previous test.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        configure(output="/home/eileen/one.png\\n")
        calls = []
        dialog = dialogs.open_file(callback=lambda paths, error: calls.append([paths, error]))

        wait_until_finished()
        result["cancel"] = dialog.cancel()
        pump_for(0.3)
        result["calls"] = calls
        result["pending"] = dialog.pending
        """,
    )

    assert result["cancel"] is True
    assert result["calls"] == []
    assert result["pending"] is False


@linux_only
def test_callback_requires_the_event_system(tmp_path: Path) -> None:
    """
    A callback is refused, without showing a dialog, before the event system is initialized. Until then SDL has
    no main thread to call it on, and would call it from the thread that ran the dialog.
    """

    result = run_scenario(
        tmp_path,
        """
        try:
            dialogs.open_file(callback=lambda paths, error: None)
        except pygame.error as e:
            result["error"] = str(e)
        result["shown"] = os.path.exists(os.path.join(DIRECTORY, "log.jsonl"))
        """,
    )

    assert "event system" in result["error"]
    assert result["shown"] is False


################################################################################
# Message boxes
################################################################################


@linux_only
def test_message_box_returns_index_of_chosen_button(tmp_path: Path) -> None:
    """
    message_box shows its title, message, kind, and buttons, and returns the index of the button the user chose,
    or None when the box is closed without choosing one. With no buttons given, it has a single OK button.
    """

    result = run_scenario(
        tmp_path,
        """
        configure(output="Discard\\n")
        result["chosen"] = dialogs.message_box(
            "Unsaved changes", "Save before quitting?", ["Save", "Discard", "Cancel"],
            kind="warning", default=0, cancel=2, button_order="left_to_right",
        )
        result["command"] = commands()[-1]

        configure(output="Save\\n")
        result["first"] = dialogs.message_box("Unsaved changes", "Save before quitting?", ["Save", "Discard"])

        configure(output="", status=1)
        result["closed"] = dialogs.message_box("Unsaved changes", "Save before quitting?", ["Save", "Discard"])

        configure(output="OK\\n")
        result["simple"] = dialogs.message_box("Done", "The project was built.", kind="error")
        result["simple_command"] = commands()[-1]

        colors = {
            "background": "#000", "text": "#fff", "button_border": "#888",
            "button_background": (34, 34, 34), "button_selected": "#44f",
        }
        result["colored"] = dialogs.message_box(None, "No title.", ["Yes", "OK"], colors=colors, window=False)
        result["colored_command"] = commands()[-1]
        """,
    )

    assert result["chosen"] == 1
    assert result["first"] == 0
    assert result["closed"] is None
    assert result["simple"] == 0

    command = result["command"]
    assert command[command.index("--title") + 1] == "Unsaved changes"
    assert command[command.index("--text") + 1] == "Save before quitting?"
    assert "dialog-warning" in command
    assert [command[i + 1] for i, argument in enumerate(command) if argument == "--extra-button"] == [
        "Save",
        "Discard",
        "Cancel",
    ]

    simple = result["simple_command"]
    assert "dialog-error" in simple
    assert [simple[i + 1] for i, argument in enumerate(simple) if argument == "--extra-button"] == ["OK"]

    # A box with colors and no title is still shown, with its own message and buttons.
    assert result["colored"] == 1
    assert "--title=" in result["colored_command"]
    assert "No title." in result["colored_command"]


@linux_only
def test_message_box_raises_when_it_cannot_be_shown(tmp_path: Path) -> None:
    """
    message_box raises renpy.pygame.error when no message box could be shown, rather than returning as if the
    user had closed it.

    The scenario uses SDL's dummy video driver, which has no message boxes. SDL's X11 driver isn't used for this,
    because when zenity fails it falls back to drawing a message box itself, which needs a display server.
    """

    result = run_scenario(
        tmp_path,
        """
        try:
            result["returned"] = dialogs.message_box("Title", "Message")
        except pygame.error as e:
            result["error"] = str(e)
        """,
        video_driver="dummy",
    )

    assert "returned" not in result
    assert result["error"]


@linux_only
def test_dialogs_are_refused_off_the_main_thread(tmp_path: Path) -> None:
    """
    Showing a file dialog or a message box, or cancelling a file dialog, from a thread other than the main thread
    raises renpy.pygame.error and shows nothing, since SDL only allows these on the main thread.
    """

    result = run_scenario(
        tmp_path,
        """
        import threading
        pygame.event.init()
        configure(output="/home/eileen/one.png\\n", wait=True)
        dialog = dialogs.open_file(callback=lambda paths, error: None)
        wait_until_shown()
        shown = len(commands())

        def attempt(name, function):
            try:
                function()
                result[name] = "no error"
            except pygame.error as e:
                result[name] = "error"

        def worker():
            attempt("open_file", dialogs.open_file)
            attempt("message_box", lambda: dialogs.message_box("Title", "Message"))
            attempt("cancel", dialog.cancel)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()

        result["shown_by_worker"] = len(commands()) - shown
        result["still_pending"] = dialog.pending
        dialog.cancel()
        release()
        """,
    )

    assert result["open_file"] == "error"
    assert result["message_box"] == "error"
    assert result["cancel"] == "error"
    assert result["shown_by_worker"] == 0
    assert result["still_pending"] is True


################################################################################
# Platforms with limited dialogs
################################################################################


@linux_only
def test_file_dialogs_are_unsupported_on_android(tmp_path: Path) -> None:
    """
    On Android, where SDL gives URIs rather than paths, every file dialog function raises renpy.pygame.error and
    shows nothing. Given a callback, the function returns first, and the callback gets no paths and the reason.
    """

    result = run_scenario(
        tmp_path,
        """
        pygame.event.init()
        configure(output="content://media/1\\n")
        dialogs.PLATFORM = "Android"

        result["errors"] = []
        for function in (dialogs.open_file, dialogs.save_file, dialogs.open_folder):
            try:
                function()
            except pygame.error as e:
                result["errors"].append(str(e))

        calls = []
        dialog = dialogs.open_file(callback=lambda paths, error: calls.append([paths, error]))
        result["calls_at_return"] = list(calls)
        result["called"] = pump_until(lambda: calls)
        result["calls"] = calls
        result["pending"] = dialog.pending
        result["commands"] = commands()
        """,
    )

    assert len(result["errors"]) == 3
    assert all("not supported" in i for i in result["errors"])

    assert result["calls_at_return"] == []
    assert result["called"] is True
    assert len(result["calls"]) == 1
    assert result["calls"][0][0] == []
    assert "not supported" in result["calls"][0][1]
    assert result["pending"] is False

    assert result["commands"] == []


@linux_only
def test_message_box_on_web_that_cannot_yield(tmp_path: Path) -> None:
    """
    On a web runtime that can't yield, SDL shows an alert that reports no choice. A message box with one button
    returns that button, and one with a choice of buttons raises renpy.pygame.error and shows nothing.

    The backend stands in for the alert by not reporting a button. The dialog shown by runtimes that can yield needs
    a browser, and isn't covered here.
    """

    result = run_scenario(
        tmp_path,
        """
        configure(output="", status=1)
        dialogs.PLATFORM = "Emscripten"

        result["single"] = dialogs.message_box("Done", "The project was built.")
        result["shown_for_single"] = len(commands())

        try:
            result["returned"] = dialogs.message_box("Quit", "Really quit?", ["Yes", "No"])
        except pygame.error as e:
            result["error"] = str(e)
        result["shown"] = len(commands())
        """,
    )

    assert result["single"] == 0
    assert result["shown_for_single"] == 1

    assert "returned" not in result
    assert "button" in result["error"]
    assert result["shown"] == 1


@linux_only
@pytest.mark.parametrize("can_yield", [True, False])
def test_message_box_on_web_controls_whether_sdl_yields(tmp_path: Path, can_yield: bool) -> None:
    """
    On the web, message_box works whether or not SDL was already told to yield, as it may be shown before Ren'Py
    tells SDL not to, and leaves SDL's setting as it was. If SDL is forced to do what the runtime can't, or not to do
    what the message box needs, it raises renpy.pygame.error and shows nothing, rather than crashing or losing the
    choice of button.
    """

    result = run_scenario(
        tmp_path,
        f"""
        import ctypes
        sdl = ctypes.CDLL("libSDL3.so.0")
        sdl.SDL_GetHint.restype = ctypes.c_char_p
        HINT = "SDL_EMSCRIPTEN_ASYNCIFY"
        can_yield = {can_yield}
        configure(output="OK\\n")
        dialogs.PLATFORM = "Emscripten"
        dialogs.WEB_CAN_YIELD = can_yield

        result["unset"] = dialogs.message_box("Done", "The project was built.")
        result["hint_after_unset"] = sdl.SDL_GetHint(HINT.encode()) is not None
        pygame.display.hint(HINT, "0" if can_yield else "1")
        result["opposite"] = dialogs.message_box("Done", "The project was built.")
        result["hint_after_opposite"] = sdl.SDL_GetHint(HINT.encode()).decode()
        shown = len(commands())

        # Priority 2 is SDL_HINT_OVERRIDE, which message_box can't change.
        pygame.display.hint(HINT, "0" if can_yield else "1", 2)
        try:
            dialogs.message_box("Done", "The project was built.")
        except pygame.error as e:
            result["error"] = str(e)
        result["shown_when_forced"] = len(commands()) - shown
        """,
    )

    assert result["unset"] == 0
    assert result["hint_after_unset"] is False
    assert result["opposite"] == 0
    assert result["hint_after_opposite"] == ("0" if can_yield else "1")
    assert "SDL_EMSCRIPTEN_ASYNCIFY" in result["error"]
    assert result["shown_when_forced"] == 0


@linux_only
def test_message_box_on_web_reports_why_it_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    When a message box can't be shown on the web, the error is the reason SDL gave, even if the environment fixes
    whether SDL yields, which makes SDL report another error when message_box puts its setting back.

    The dummy video driver is used for the reason given in test_message_box_raises_when_it_cannot_be_shown.
    """

    monkeypatch.setenv("SDL_EMSCRIPTEN_ASYNCIFY", "0")

    result = run_scenario(
        tmp_path,
        """
        dialogs.PLATFORM = "Emscripten"
        try:
            dialogs.message_box("Title", "Message")
        except pygame.error as e:
            result["error"] = str(e)
        """,
        video_driver="dummy",
    )

    assert "message system" in result["error"]


################################################################################
# Argument validation
################################################################################

COLORS: dict[str, str] = {
    "background": "#000",
    "text": "#fff",
    "button_border": "#888",
    "button_background": "#222",
    "button_selected": "#44f",
}


@pytest.mark.parametrize(
    "arguments, exception",
    [
        pytest.param({"buttons": []}, ValueError, id="no-buttons"),
        pytest.param({"buttons": "OK"}, TypeError, id="buttons-is-a-string"),
        pytest.param({"buttons": ["OK", 2]}, TypeError, id="label-is-not-a-string"),
        pytest.param({"kind": "question"}, ValueError, id="unknown-kind"),
        pytest.param({"button_order": "up"}, ValueError, id="unknown-button-order"),
        pytest.param({"buttons": ["Yes", "No"], "default": 2}, ValueError, id="default-past-the-end"),
        pytest.param({"buttons": ["Yes", "No"], "cancel": -1}, ValueError, id="cancel-negative"),
        pytest.param({"default": "OK"}, TypeError, id="default-is-a-label"),
        pytest.param({"colors": {"text": "#fff"}}, ValueError, id="colors-incomplete"),
        pytest.param({"colors": {**COLORS, "border": "#fff"}}, ValueError, id="colors-unknown-key"),
        pytest.param({"colors": {**COLORS, "text": "no such color"}}, ValueError, id="color-invalid"),
        pytest.param({"colors": list(COLORS)}, TypeError, id="colors-is-not-a-dictionary"),
        pytest.param({"window": "main"}, TypeError, id="window-is-not-a-window"),
        pytest.param({"message": None}, TypeError, id="message-is-none"),
    ],
)
def test_message_box_rejects_bad_arguments(mocker, arguments: dict[str, Any], exception: type[Exception]) -> None:
    """
    message_box raises for arguments it can't use, instead of showing a box that differs from what was asked for.

    Nothing is shown, because the arguments are checked before SDL is called. PATH is emptied so that a defect in
    that order can't put a real message box on the screen of the person running the tests.
    """

    mocker.patch.dict(os.environ, {"PATH": ""})

    parameters: dict[str, Any] = {"title": "Title", "message": "Message", **arguments}

    with pytest.raises(exception):
        dialogs.message_box(**parameters)


@pytest.mark.parametrize(
    "function, arguments, exception",
    [
        pytest.param(dialogs.open_file, {"filters": ["png"]}, ValueError, id="filter-is-not-a-pair"),
        pytest.param(dialogs.open_file, {"filters": ["ab"]}, ValueError, id="filter-is-a-two-character-string"),
        pytest.param(dialogs.open_file, {"filters": "ab"}, TypeError, id="filters-is-a-string"),
        pytest.param(dialogs.open_file, {"filters": [("Images", "png", "jpg")]}, ValueError, id="filter-is-a-triple"),
        pytest.param(dialogs.save_file, {"filters": [(1, "png")]}, TypeError, id="filter-name-is-not-a-string"),
        pytest.param(dialogs.open_file, {"title": 1}, TypeError, id="title-is-not-a-string"),
        pytest.param(dialogs.open_folder, {"location": 1}, TypeError, id="location-is-not-a-path"),
        pytest.param(dialogs.open_file, {"title": "a\0b"}, ValueError, id="title-has-a-null"),
        pytest.param(dialogs.open_folder, {"window": "main"}, TypeError, id="window-is-not-a-window"),
        pytest.param(dialogs.open_file, {"callback": "not callable"}, TypeError, id="callback-is-not-callable"),
        pytest.param(dialogs.open_folder, {"filters": [("Images", "png")]}, TypeError, id="folder-with-filters"),
        pytest.param(dialogs.save_file, {"many": True}, TypeError, id="save-with-many"),
    ],
)
def test_file_dialogs_reject_bad_arguments(
    mocker, function, arguments: dict[str, Any], exception: type[Exception]
) -> None:
    """
    The file dialog functions raise for arguments they can't use, including the options that a kind of dialog
    doesn't have, instead of showing a dialog.

    PATH is emptied for the reason given in test_message_box_rejects_bad_arguments.
    """

    mocker.patch.dict(os.environ, {"PATH": ""})

    with pytest.raises(exception):
        function(**arguments)


def test_file_dialog_cannot_be_created_directly() -> None:
    """
    FileDialog objects only come from the file dialog functions, so one can't exist without a dialog behind it.
    """

    with pytest.raises(TypeError):
        dialogs.FileDialog()
