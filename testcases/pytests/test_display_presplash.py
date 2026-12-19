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

"""Tests for renpy/display/presplash.py: ending the presplash, and combining yields to the browser on the web."""

from collections.abc import Iterator
from unittest.mock import Mock

import pytest
from pytest_mock import MockerFixture

import renpy
from renpy.display import presplash


def test_web_overlay_remains_during_display_initialization(mocker) -> None:
    """On the web, ending presplash marks it done without asking the browser to remove the overlay."""
    browser = mocker.Mock()

    mocker.patch.object(renpy, "emscripten", True)
    mocker.patch.object(presplash, "emscripten", browser, create=True)
    mocker.patch.object(presplash, "window", None)
    mocker.patch.object(presplash, "done", False)

    presplash.end()

    assert presplash.done
    browser.run_script.assert_not_called()


def test_desktop_window_and_images_are_released(mocker) -> None:
    """On desktop, ending presplash destroys the window, quits pygame's display, and clears the window and progress bar."""
    window = mocker.Mock()

    mocker.patch.object(renpy, "emscripten", False)
    mocker.patch.object(presplash, "window", window)
    mocker.patch.object(presplash, "progress_bar", mocker.Mock())
    mocker.patch.object(presplash, "done", False)
    quit_display = mocker.patch.object(presplash.pygame.display, "quit")

    presplash.end()

    window.destroy.assert_called_once_with()
    quit_display.assert_called_once_with()
    assert presplash.window is None
    assert presplash.progress_bar is None
    assert presplash.done


# Combining yields to the browser.


@pytest.fixture
def web(mocker: MockerFixture) -> Iterator[tuple[Mock, list[float]]]:
    """
    Fakes the web platform with a mocked emscripten module and a controllable clock. Yields (browser, clock), where
    `clock` is a one-element list holding the time, in seconds, that perf_counter returns. Starts with no earlier yield.
    """

    browser = mocker.Mock()
    clock = [0.0]

    mocker.patch.object(renpy, "emscripten", True)
    mocker.patch.object(presplash, "emscripten", browser, create=True)
    mocker.patch.object(presplash, "window", None)
    mocker.patch.object(presplash, "last_yield_time", None)
    mocker.patch.object(presplash, "progress_kind", None)
    mocker.patch.object(presplash.time, "perf_counter", lambda: clock[0])

    yield browser, clock


def test_progress_and_pump_in_one_step_yield_once(web: tuple[Mock, list[float]]) -> None:
    """
    Script loading calls progress() and pump_window() for every file. Without time passing between them, only the first
    yields to the browser, rather than both (issue #7600).
    """
    browser, _clock = web

    presplash.progress("Loading script...", 1, 10)
    presplash.pump_window()

    assert browser.sleep.call_count == 1


@pytest.mark.parametrize(
    ("elapsed", "yields"),
    [
        (0.010, False),
        (0.015, False),
        (0.016, True),
    ],
)
def test_yield_waits_for_interval_since_last_yield(web: tuple[Mock, list[float]], elapsed: float, yields: bool) -> None:
    """A yield is skipped until more than 15 ms have passed since the previous yield returned."""
    browser, clock = web

    presplash.yield_to_browser()
    clock[0] += elapsed
    presplash.yield_to_browser()

    assert browser.sleep.call_count == (2 if yields else 1)


def test_interval_counts_from_when_the_yield_returned(web: tuple[Mock, list[float]]) -> None:
    """The interval starts when the browser hands control back, so time spent in the browser isn't counted as work."""
    browser, clock = web

    def slow_sleep(ms: int) -> None:
        clock[0] += 0.100

    browser.sleep.side_effect = slow_sleep

    presplash.yield_to_browser()
    clock[0] += 0.010
    presplash.yield_to_browser()

    assert browser.sleep.call_count == 1


def test_forced_yield_ignores_interval(web: tuple[Mock, list[float]]) -> None:
    """A forced yield, used by loops that only wait, always reaches the browser."""
    browser, _clock = web

    presplash.yield_to_browser()
    presplash.yield_to_browser(force=True)

    assert browser.sleep.call_count == 2


def test_minimum_presplash_wait_yields_once_per_iteration(web: tuple[Mock, list[float]], mocker: MockerFixture) -> None:
    """
    The wait for config.minimum_presplash_time only waits, so each pass of its loop must yield to the browser, even
    though passes are much less than 15 ms apart, and must yield only once. Reading the wall clock and yielding each
    advance the fake clock, so the loop ends; without a yield in every pass, the passes would outnumber the yields.
    """
    browser, clock = web
    passes = [0]

    def wall_time() -> float:
        passes[0] += 1
        clock[0] += 0.001
        return clock[0]

    def browser_sleep(ms: int) -> None:
        clock[0] += 0.002

    browser.sleep.side_effect = browser_sleep

    mocker.patch.object(renpy, "mobile", True)
    mocker.patch.object(renpy.config, "minimum_presplash_time", 0.030)
    mocker.patch.object(presplash, "start_time", 0.0)
    mocker.patch.object(presplash.time, "time", wall_time)

    presplash.sleep()

    # The last read of the wall clock ends the loop without a pass.
    assert browser.sleep.call_count == passes[0] - 1
    assert browser.sleep.call_count > 1


def test_yield_does_nothing_off_the_web(mocker: MockerFixture) -> None:
    """Off the web there is no browser to yield to, and the emscripten module isn't imported."""
    browser = mocker.Mock()

    mocker.patch.object(renpy, "emscripten", False)
    mocker.patch.object(presplash, "emscripten", browser, create=True)
    mocker.patch.object(presplash, "last_yield_time", None)

    presplash.yield_to_browser(force=True)

    browser.sleep.assert_not_called()
