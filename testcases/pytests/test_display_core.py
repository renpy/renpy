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
Tests for renpy/display/core.py: the cooperative tasks the Interface runs while idle, how it removes the
presplash after drawing the first frame, how the window geometry is held back until it is stable, how long the
mobile reload save is kept after the app returns to the foreground, when queued mouse motion holds back a redraw, and
answering background screenshot requests while the screen redraws every frame.
"""

from types import SimpleNamespace

import pytest

import renpy
import renpy.asynctask
from renpy.display import core
from renpy.display.core import WINDOW_GEOMETRY_STABLE_TIME, Interface, WindowGeometryDebouncer

################################################################################
# Interface.run_tasks: the texture task
################################################################################


class FakeDraw:
    """A draw object with a fixed number of textures waiting to be uploaded."""

    def __init__(self, pending: int) -> None:
        self.pending: int = pending
        self.processed: int = 0

    def ready_one_texture(self) -> bool:
        if not self.pending:
            return False

        self.pending -= 1
        self.processed += 1
        return True


def run_until_texture_task_done(interface: Interface) -> None:
    """Run idle passes until the interface's texture task finishes, giving up after 10 passes."""
    for _ in range(10):
        interface.run_tasks(False)
        if interface.texture_task.done():
            break


class TestTextureTask:
    """Tests for the texture-upload task that the interface advances once per idle pass."""

    @pytest.fixture
    def runner(self):
        """Provide a Runner that is closed at teardown."""
        runner = renpy.asynctask.Runner()
        yield runner
        runner.close()

    @pytest.fixture
    def draw(self) -> FakeDraw:
        """Provide a draw object with two textures waiting to be uploaded."""
        return FakeDraw(2)

    @pytest.fixture
    def interface(self) -> Interface:
        """Provide an Interface without running its constructor, with no texture task and no forced prediction."""
        interface = Interface.__new__(Interface)
        interface.texture_task = None
        interface.force_prediction = False
        return interface

    @pytest.fixture(autouse=True)
    def texture_environment(self, mocker, runner, draw) -> None:
        """Route drawing and the default runner to the fakes, and remove the prediction time floor."""
        mocker.patch.object(renpy.display, "draw", draw)
        mocker.patch.object(renpy.asynctask, "default_runner", runner)
        mocker.patch.object(renpy.config, "minimum_prediction_time_ns", 0)

    def test_texture_work_each_idle_pass(self, interface, draw, runner) -> None:
        """Each idle pass uploads one texture, the task is reused until it finishes, and a new task starts for new work."""
        interface.run_tasks(False)
        first_task = interface.texture_task
        assert not first_task.done()
        assert draw.processed == 1

        interface.run_tasks(False)
        assert interface.texture_task is first_task
        assert draw.processed == 2

        run_until_texture_task_done(interface)
        assert draw.processed == 2
        assert interface.texture_task.done()
        assert not runner.tasks

        draw.pending = 1
        run_until_texture_task_done(interface)
        assert interface.texture_task is not first_task
        assert interface.texture_task.done()
        assert draw.processed == 3
        assert not runner.tasks


################################################################################
# Interface.draw_screen: removing the presplash after the first frame
################################################################################


class TestFirstFramePresplash:
    """Tests for the web overlay removal that the interface performs after its first drawn frame."""

    @pytest.fixture
    def frame(self, mocker) -> SimpleNamespace:
        """
        Provide an Interface on its first frame with rendering, browser, and focus stubbed out. ``events``
        records draws and browser scripts in order, so tests can assert their relative ordering.
        """
        interface = object.__new__(core.Interface)
        interface.first_frame = True
        interface.frame_times = []
        browser = mocker.Mock()
        renderer = mocker.Mock()
        events = mocker.Mock()
        events.attach_mock(renderer.draw_screen, "draw")
        events.attach_mock(browser.run_script, "script")

        mocker.patch.object(renpy, "emscripten", True)
        mocker.patch.object(renpy, "android", False)
        mocker.patch.object(core, "emscripten", browser)
        mocker.patch.object(renpy.display, "draw", renderer)
        mocker.patch.object(renpy.display.screen, "per_frame")
        mocker.patch.object(renpy.display.render, "per_frame", False)
        mocker.patch.object(renpy.display.render, "render_screen", return_value="frame")
        mocker.patch.object(renpy.display.render, "mark_sweep")
        mocker.patch.object(renpy.display.focus, "take_focuses")

        return SimpleNamespace(interface=interface, browser=browser, renderer=renderer, events=events)

    def test_web_overlay_is_removed_after_drawing_and_only_once(self, frame, mocker) -> None:
        """The web overlay is removed right after the first frame is drawn, and not again on later frames."""
        frame.interface.draw_screen(None, False, True)
        frame.interface.draw_screen(None, False, True)

        assert frame.events.mock_calls == [
            mocker.call.draw("frame"),
            mocker.call.script("presplashEnd();"),
            mocker.call.draw("frame"),
        ]
        assert not frame.interface.first_frame

    def test_failed_render_does_not_remove_overlay(self, frame) -> None:
        """If the first frame fails to render, the overlay stays and the interface remains on its first frame."""
        frame.renderer.draw_screen.side_effect = RuntimeError("Rendering failed")

        with pytest.raises(RuntimeError, match="Rendering failed"):
            frame.interface.draw_screen(None, False, True)

        frame.browser.run_script.assert_not_called()
        assert frame.interface.first_frame

    def test_android_presplash_is_still_removed_after_first_frame(self, frame, mocker) -> None:
        """On Android, the presplash is hidden through the activity once, and the browser is never called."""
        jnius = mocker.Mock()

        mocker.patch.object(renpy, "emscripten", False)
        mocker.patch.object(renpy, "android", True)
        mocker.patch.dict("sys.modules", {"jnius": jnius})
        mocker.patch("builtins.print")

        frame.interface.draw_screen(None, False, True)
        frame.interface.draw_screen(None, False, True)

        jnius.autoclass.assert_called_once_with("org.renpy.android.PythonSDLActivity")
        jnius.autoclass.return_value.mActivity.hidePresplash.assert_called_once_with()
        frame.browser.run_script.assert_not_called()


################################################################################
# WindowGeometryDebouncer: saving the window geometry once it stops changing
################################################################################

WINDOWED = ((640, 400), (100, 100))
ANIMATING = ((2560, 1305), (0, 25))


def run_geometry_steps(steps: list[tuple[float, object]]) -> list[object]:
    """Pass each (time, geometry) step to a new WindowGeometryDebouncer, returning the geometries it reported."""
    debouncer = WindowGeometryDebouncer()
    rv = []

    for now, geometry in steps:
        reported = debouncer.check(geometry, now)

        if reported is not None:
            rv.append(reported)

    return rv


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        pytest.param(
            [(0.0, WINDOWED), (WINDOW_GEOMETRY_STABLE_TIME - 0.01, WINDOWED)],
            [],
            id="not-yet-stable",
        ),
        pytest.param(
            [(0.0, WINDOWED), (WINDOW_GEOMETRY_STABLE_TIME, WINDOWED)],
            [WINDOWED],
            id="stable",
        ),
        pytest.param(
            [(0.0, WINDOWED), (1.5, ANIMATING), (2.5, ANIMATING), (1.5 + WINDOW_GEOMETRY_STABLE_TIME, ANIMATING)],
            [ANIMATING],
            id="change-restarts-timer",
        ),
        pytest.param(
            [(0.0, ANIMATING), (0.5, ANIMATING), (1.0, None), (5.0, None)],
            [],
            id="fullscreen-before-stable",
        ),
        pytest.param(
            [(0.0, WINDOWED), (1.0, None), (2.5, WINDOWED), (3.0, WINDOWED)],
            [],
            id="ineligible-clears-pending",
        ),
        pytest.param(
            [(0.0, WINDOWED), (2.0, WINDOWED), (3.0, WINDOWED), (10.0, WINDOWED)],
            [WINDOWED],
            id="reported-once",
        ),
        pytest.param(
            [(0.0, WINDOWED), (2.0, WINDOWED), (3.0, ANIMATING), (5.0, ANIMATING), (6.0, WINDOWED), (8.0, WINDOWED)],
            [WINDOWED, ANIMATING, WINDOWED],
            id="reported-again-after-change",
        ),
        pytest.param(
            [(0.0, WINDOWED), (2.0, WINDOWED), (3.0, None), (4.0, WINDOWED), (6.0, WINDOWED)],
            [WINDOWED, WINDOWED],
            id="reported-again-after-fullscreen",
        ),
    ],
)
def test_stable_window_geometry(steps: list[tuple[float, object]], expected: list[object]) -> None:
    """
    The window geometry is reported only after it has stayed the same for WINDOW_GEOMETRY_STABLE_TIME while
    eligible (None marks a fullscreen, maximized, minimized, or hidden window). This keeps the desktop-sized
    geometry seen during macOS's asynchronous fullscreen animation from being saved as the windowed size (#7549),
    and keeps the preferences from being rewritten every frame once the geometry is stable.
    """
    assert run_geometry_steps(steps) == expected


################################################################################
# Interface.check_suspend / check_mobile_unlink: keeping the mobile reload save after a resume
################################################################################


@pytest.mark.parametrize(
    ("on_android", "expected"),
    [
        (True, ["pause_all", "suspend_device", "resume_device", "unpause_all"]),
        (False, ["pause_all", "unpause_all"]),
    ],
    ids=["android", "other-mobile"],
)
def test_suspend_closes_audio_device_only_on_android(mocker, on_android: bool, expected: list[str]) -> None:
    """
    Going to the background on Android closes the audio device once audio is paused, and returning reopens it
    before audio is unpaused, since Android keeps the phone awake for a device that is open, even when paused.
    Other mobile platforms only pause and unpause.

    The audio functions are replaced with recorders, as the order the interface calls them in is what is under
    test. The android module is a mock, so no activity or wakelock is needed, and the wait for the foreground
    returns at once.
    """
    interface = Interface.__new__(Interface)
    interface.display_reset = False
    interface.restart_interaction = False
    interface.mobile_unlink_pending = False

    calls: list[str] = []

    for name in ("pause_all", "suspend_device", "resume_device", "unpause_all"):
        mocker.patch.object(renpy.audio.audio, name, side_effect=lambda name=name: calls.append(name))

    mocker.patch.object(renpy, "mobile", True)
    mocker.patch.object(renpy, "android", on_android)
    mocker.patch.object(core, "android", mocker.MagicMock())
    mocker.patch.object(renpy.config, "quit_on_mobile_background", False)
    mocker.patch.object(renpy.exports, "free_memory")
    mocker.patch.object(core.pygame.time, "set_timer")
    mocker.patch.object(core.pygame.event, "wait", return_value=SimpleNamespace(type=core.pygame.DIDENTERFOREGROUND))
    mocker.patch.object(core.pygame.event, "get", return_value=[])
    mocker.patch.object(Interface, "mobile_save")
    mocker.patch.object(renpy.loadsave, "unlink_save")
    mocker.patch("builtins.print")

    assert interface.check_suspend(SimpleNamespace(type=core.pygame.WILLENTERBACKGROUND))

    assert calls == expected


@pytest.fixture
def resumed(mocker) -> SimpleNamespace:
    """
    Provide an Interface that has gone to the background on a mobile platform and returned to the foreground at
    time 100, by running check_suspend with stubbed audio, timers, and saving. Android is off so check_suspend
    doesn't need jnius or the activity. ``unlink`` records deletions of save slots, and ``clock`` sets the time
    check_mobile_unlink sees.
    """
    interface = Interface.__new__(Interface)
    interface.display_reset = False
    interface.restart_interaction = False
    interface.mobile_unlink_pending = False

    clock = SimpleNamespace(now=100.0)

    mocker.patch.object(renpy, "mobile", True)
    mocker.patch.object(renpy, "android", False)
    mocker.patch.object(renpy.config, "quit_on_mobile_background", False)
    mocker.patch.object(renpy.audio.audio, "pause_all")
    mocker.patch.object(renpy.audio.audio, "unpause_all")
    mocker.patch.object(renpy.exports, "free_memory")
    mocker.patch.object(core.pygame.time, "set_timer")
    mocker.patch.object(core.pygame.event, "wait", return_value=SimpleNamespace(type=core.pygame.DIDENTERFOREGROUND))
    mocker.patch.object(Interface, "mobile_save")
    mocker.patch.object(core, "get_time", side_effect=lambda: clock.now)
    mocker.patch("builtins.print")
    unlink = mocker.patch.object(renpy.loadsave, "unlink_save")

    assert interface.check_suspend(SimpleNamespace(type=core.pygame.WILLENTERBACKGROUND))

    return SimpleNamespace(interface=interface, unlink=unlink, clock=clock)


def test_resume_keeps_reload_save_until_display_reset(resumed) -> None:
    """
    Returning to the foreground requests a display reset but doesn't delete the reload save, and frames drawn while
    that reset is still pending don't count, since the reset (which recreates the GL context on Android) can still
    fail or be interrupted by the activity being destroyed.
    """
    assert resumed.interface.display_reset

    resumed.clock.now = 200.0

    for _ in range(core.MOBILE_UNLINK_FRAMES * 2):
        resumed.interface.check_mobile_unlink()

    resumed.unlink.assert_not_called()


@pytest.mark.parametrize(
    ("frames", "elapsed", "deleted"),
    [
        (core.MOBILE_UNLINK_FRAMES - 1, 10.0, False),
        (core.MOBILE_UNLINK_FRAMES, core.MOBILE_UNLINK_DELAY / 2, False),
        (core.MOBILE_UNLINK_FRAMES, core.MOBILE_UNLINK_DELAY, True),
        (core.MOBILE_UNLINK_FRAMES * 3, 10.0, True),
    ],
)
def test_reload_save_deleted_once_stable(resumed, frames: int, elapsed: float, deleted: bool) -> None:
    """
    After the display reset has run, the reload save is deleted only once enough frames have been drawn and enough
    time has passed since the resume, and only once. Either condition alone keeps it, so a fast device drawing many
    frames quickly and a slow device that takes a while to draw both keep the save while the game settles.
    """
    resumed.interface.display_reset = False
    resumed.clock.now = 100.0 + elapsed

    for _ in range(frames):
        resumed.interface.check_mobile_unlink()

    if deleted:
        resumed.unlink.assert_called_once_with("_reload-1")
    else:
        resumed.unlink.assert_not_called()


def test_new_display_reset_restarts_frame_count(resumed) -> None:
    """
    A display reset requested during the countdown, such as after a failed buffer swap, means the display isn't
    stable yet. Frames drawn before it no longer count, so a single good frame after it can't delete the save.
    """
    resumed.interface.display_reset = False
    resumed.clock.now = 200.0

    for _ in range(core.MOBILE_UNLINK_FRAMES - 1):
        resumed.interface.check_mobile_unlink()

    resumed.interface.display_reset = True
    resumed.interface.check_mobile_unlink()
    resumed.interface.display_reset = False

    resumed.interface.check_mobile_unlink()
    resumed.unlink.assert_not_called()

    for _ in range(core.MOBILE_UNLINK_FRAMES - 1):
        resumed.interface.check_mobile_unlink()

    resumed.unlink.assert_called_once_with("_reload-1")


################################################################################
# Interface.motion_blocks_redraw: handling one mouse motion before each frame
################################################################################


@pytest.fixture
def motion_queue():
    """
    Provides an empty event queue, with SDL's event subsystem initialized so events can be pushed onto it, and empties
    it afterwards.
    """

    pygame = core.pygame
    pygame.event.init()
    pygame.event.get()

    yield pygame

    pygame.event.get()


@pytest.mark.parametrize(
    "queued, taken_since_draw, blocks",
    [
        pytest.param(["motion"], False, True, id="motion-queued-none-taken"),
        pytest.param(["user", "motion"], False, True, id="motion-behind-other-event"),
        pytest.param(["motion"], True, False, id="motion-queued-one-taken"),
        pytest.param(["user"], False, False, id="no-motion-queued"),
        pytest.param([], False, False, id="empty-queue"),
        pytest.param(["pushed-motion"], False, True, id="motion-pushed-back-by-peek"),
        pytest.param(["pushed-motion"], True, False, id="motion-pushed-back-one-taken"),
        pytest.param(["pushed-user"], False, False, id="other-event-pushed-back"),
    ],
)
def test_motion_blocks_redraw(motion_queue, queued: list[str], taken_since_draw: bool, blocks: bool) -> None:
    """
    Queued mouse motion is handled before the next frame is drawn, so the mouse cursor and hover state are drawn where
    the mouse is (GH-7586). Only one motion event is waited for per frame: once one has been taken from the queue
    since the last frame, newer motion doesn't hold the frame back, so a high polling rate mouse can't keep the screen
    from being redrawn. The real event queue is used so that motion is found the way the interaction loop sees it.
    "pushed-" events are taken from the queue by Interface.event_peek, which holds them until they are delivered,
    as it does when checking for AltGr or when an input peeks at the next event.
    """

    pygame = motion_queue

    for kind in queued:
        if kind.endswith("motion"):
            pygame.event._push_mousemotion_event(10.0, 20.0, 1.0, 1.0)
        else:
            pygame.event._push_user_event(pygame.USEREVENT)

    interface = Interface.__new__(Interface)
    interface.pushed_event = None
    interface.motion_since_draw = taken_since_draw

    if queued and queued[0].startswith("pushed-"):
        interface.event_peek(sleep=False)

    assert interface.motion_blocks_redraw() is blocks


################################################################################
# Interface.event_poll: answering background screenshot requests
################################################################################


@pytest.mark.parametrize("pushed", [False, True], ids=["queue", "pushed-event"])
def test_event_poll_answers_background_screenshot(mocker, pushed: bool) -> None:
    """
    While the screen redraws every frame, the interaction loop gets events only from event_poll, so event_poll must
    answer a background thread's screenshot request, or an autosave taken during an animation times out. The request
    is answered whether the event comes from the queue or was pushed back by event_peek. There is no window, so the
    OpenGL context check doesn't hold the request back.
    """

    mocker.patch.object(renpy, "emscripten", False)
    mocker.patch.object(core.pygame.display, "get_window", return_value=None)
    draw = mocker.patch.object(renpy.display, "draw")
    draw.screenshot.return_value = "surface"

    interface = Interface.__new__(Interface)
    interface.pushed_event = SimpleNamespace(type=core.pygame.USEREVENT) if pushed else None
    interface.surftree = "surftree"
    interface.bgscreenshot_needed = True
    interface.bgscreenshot_surface = None
    interface.bgscreenshot_event = core.threading.Event()

    interface.event_poll()

    assert interface.bgscreenshot_event.is_set()
    assert interface.bgscreenshot_surface == "surface"
    assert not interface.bgscreenshot_needed


def test_background_screenshot_waits_for_gl_context(mocker) -> None:
    """
    A background screenshot request isn't answered while the OpenGL window has no current context, as when Android
    releases it while pausing the app: reading back the screen then would give a blank or garbage image. The request
    stays pending, so it's answered once the context is back, or times out.
    """

    mocker.patch.object(renpy, "emscripten", False)
    draw = mocker.patch.object(renpy.display, "draw")
    window = mocker.Mock()
    window.get_window_flags.return_value = core.pygame.WINDOW_OPENGL
    mocker.patch.object(core.pygame.display, "get_window", return_value=window)
    context = mocker.patch.object(core.pygame.display, "gl_has_current_context", return_value=False)

    interface = Interface.__new__(Interface)
    interface.pushed_event = None
    interface.surftree = "surftree"
    interface.bgscreenshot_needed = True
    interface.bgscreenshot_surface = None
    interface.bgscreenshot_event = core.threading.Event()

    interface.event_poll()

    assert not interface.bgscreenshot_event.is_set()
    assert interface.bgscreenshot_needed
    draw.screenshot.assert_not_called()

    context.return_value = True
    draw.screenshot.return_value = "surface"
    interface.event_poll()

    assert interface.bgscreenshot_event.is_set()
    assert interface.bgscreenshot_surface == "surface"
