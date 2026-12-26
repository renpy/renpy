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
Tests for renpysound's audio device handling: closing the device while the game is in the background and reopening
it afterwards, and the software pump that keeps channels advancing while the device can't be reopened.

The mixer runs on SDL's disk audio driver, which plays in real time into a file, so that the device plays by itself
and can be made to fail to open by pointing it at a file that can't be created. These tests pause only through
renpysound.global_pause, which the mixer tracks, and never read the stream themselves.
"""

import ctypes
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from renpy.audio import renpysound

from .audio_harness import AudioHarness, wav

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Native audio symbol inspection requires POSIX shared-library exports."
)

DRIVER_HINT = b"SDL_AUDIO_DRIVER"
OUTPUT_HINT = b"SDL_AUDIO_DISK_OUTPUT_FILE"

# The renpysound channel states used here.
PLAYING = 1
ENDED = 3


class DeviceHarness(AudioHarness):
    """
    An AudioHarness whose mixer plays through SDL's disk driver, with the means to make the device fail to open.
    """

    def __init__(self, directory: Path) -> None:
        """
        Bind the native symbols. `directory` is where the disk driver writes its output.
        """

        super().__init__()
        self.output: Path = directory / "audio.raw"

    def start(self) -> None:
        """
        Open the mixer, leaving the device running, and remember its stream.
        """

        renpysound.init(48000, 2, 256)
        self.stream = ctypes.c_void_p.in_dll(self.native, "audio_stream")

    @property
    def device(self) -> int:
        """
        The id of the device the mixer's stream is bound to, or 0 when the device is closed.
        """

        return self.native.SDL_GetAudioStreamDevice(self.stream)

    def set_openable(self, openable: bool) -> None:
        """
        Let the next attempt to open the device succeed, or make it fail by naming an output file in a directory
        that doesn't exist.
        """

        path = self.output if openable else self.output.parent / "missing" / "audio.raw"
        assert self.native.SDL_SetHint(OUTPUT_HINT, os.fsencode(path))

    def set_retry_interval(self, nanoseconds: int) -> None:
        """
        Set how long the mixer waits between attempts to reopen the device. It applies to waits that start later.
        """

        ctypes.c_uint64.in_dll(self.native, "RPS_device_retry_ns").value = nanoseconds

    def play_tone(self, seconds: float = 10.0) -> None:
        """
        Start a clip of `seconds` on channel 0, and wait for its decoder, so that it plays as soon as it is mixed.
        """

        renpysound.play(0, wav(samples=int(seconds * 48000)), "tone.wav", end=-1)
        self.wait_ready(self.channel.playing)

    def fail_reopen(self) -> None:
        """
        Close the device and fail to reopen it, leaving the mixer wanting a device it doesn't have.
        """

        renpysound.suspend_device()
        self.set_openable(False)

        with pytest.raises(Exception, match="audio.raw"):
            renpysound.resume_device()

        assert self.device == 0


def wait_until(condition: Callable[[], bool], step: Callable[[], object] | None = None, timeout: float = 5.0) -> bool:
    """
    Poll until `condition` is true, calling `step` before each check. Returns whether it became true within
    `timeout` seconds. Polling sleeps on an Event, so the audio threads can run between checks.
    """

    deadline = time.monotonic() + timeout
    event = threading.Event()

    while True:
        if step is not None:
            step()

        if condition():
            return True

        if time.monotonic() >= deadline:
            return False

        event.wait(0.002)


def position_advances(step: Callable[[], object] | None = None, timeout: float = 5.0) -> bool:
    """
    Return whether channel 0's position moves forward within `timeout` seconds, while calling `step` repeatedly.
    """

    start = renpysound.get_pos(0)
    return wait_until(lambda: renpysound.get_pos(0) > start, step, timeout)


@pytest.fixture
def device(tmp_path: Path) -> Iterator[DeviceHarness]:
    """
    Provide a DeviceHarness with the mixer open on SDL's disk audio driver, and close the mixer afterwards.

    The driver and output-file hints are restored after the test. Skips when this SDL build has no disk driver. Any
    other failure to open the mixer fails the test.
    """

    harness = DeviceHarness(tmp_path)
    drivers = {harness.native.SDL_GetAudioDriver(i) for i in range(harness.native.SDL_GetNumAudioDrivers())}

    if b"disk" not in drivers:
        pytest.skip("This SDL build has no disk audio driver.")

    originals = {hint: harness.native.SDL_GetHint(hint) for hint in (DRIVER_HINT, OUTPUT_HINT)}

    assert harness.native.SDL_SetHint(DRIVER_HINT, b"disk")
    harness.set_openable(True)

    try:
        harness.start()

        try:
            yield harness
        finally:
            renpysound.quit()
    finally:
        for hint, original in originals.items():
            if original is None:
                harness.native.SDL_ResetHint(hint)
            else:
                harness.native.SDL_SetHint(hint, original)


# -----------------------------------------------------------------------------
# Closing and reopening the device
# -----------------------------------------------------------------------------


def test_suspend_closes_device_and_resume_continues_playback(device: DeviceHarness) -> None:
    """
    Suspending closes the device, so nothing plays, and resuming reopens it, so the clip that was playing carries
    on to its end.

    The 50 ms without progress is long against the device's 5 ms buffers, which would otherwise have moved the
    position several times.
    """

    device.play_tone(0.5)
    assert position_advances()

    renpysound.suspend_device()

    assert device.device == 0
    assert not position_advances(timeout=0.05)
    assert renpysound.get_state(0) == PLAYING

    renpysound.resume_device()

    assert device.device != 0
    assert wait_until(lambda: renpysound.get_state(0) == ENDED, renpysound.periodic)


def test_repeated_suspend_and_resume_change_nothing(device: DeviceHarness) -> None:
    """
    A second suspend leaves the device closed, and a second resume keeps the device the first one opened, rather
    than opening another.
    """

    renpysound.suspend_device()
    renpysound.suspend_device()

    assert device.device == 0

    renpysound.resume_device()
    opened = device.device
    renpysound.resume_device()

    assert opened != 0
    assert device.device == opened


@pytest.mark.parametrize("unpause_while_closed", [False, True], ids=["still-paused", "unpaused-while-closed"])
def test_reopened_device_follows_global_pause(device: DeviceHarness, unpause_while_closed: bool) -> None:
    """
    A device reopened by resume is paused if the mixer is globally paused at that time, and running if the pause
    was lifted while the device was closed. A reopened device that is paused then starts on the next unpause.
    """

    renpysound.global_pause(1)
    renpysound.suspend_device()

    if unpause_while_closed:
        renpysound.global_pause(0)

    renpysound.resume_device()

    assert device.native.SDL_AudioDevicePaused(device.device) == (not unpause_while_closed)

    renpysound.global_pause(0)

    assert not device.native.SDL_AudioDevicePaused(device.device)


def test_quit_while_suspended_then_init(device: DeviceHarness) -> None:
    """
    The mixer can be shut down while its device is closed, as when a backgrounded game is terminated, and opened
    again afterwards with a device. Between the two, suspend and resume have no mixer to act on and do nothing,
    rather than failing.
    """

    renpysound.suspend_device()
    renpysound.quit()

    renpysound.suspend_device()
    renpysound.resume_device()

    device.start()

    assert device.device != 0

    device.play_tone(0.5)
    assert position_advances()


# -----------------------------------------------------------------------------
# A device that will not reopen
# -----------------------------------------------------------------------------


def test_failed_resume_reports_once(device: DeviceHarness) -> None:
    """
    A resume that can't open the device raises with SDL's reason, which names the file the disk driver could not
    create. Resuming again is not an error and does not try the device, which is still closed, as retries are
    left to the pump.
    """

    device.fail_reopen()
    device.set_openable(True)

    renpysound.resume_device()

    assert device.device == 0


@pytest.mark.parametrize(
    "pump",
    [renpysound.periodic, lambda: renpysound.video_ready(0)],
    ids=["periodic", "video_ready"],
)
def test_pump_advances_playback_without_device(device: DeviceHarness, pump: Callable[[], object]) -> None:
    """
    While the device can't be reopened, the periodic call and the video-ready check each keep a playing clip
    advancing, so that a game waiting on audio or a movie doesn't hang. Without those calls, nothing advances.

    The retry interval is zero, so every pump also tries the device, which shows that a failed retry doesn't stop
    the pump.
    """

    device.set_retry_interval(0)
    device.play_tone()
    device.fail_reopen()

    assert not position_advances(timeout=0.05)
    assert position_advances(pump)
    assert device.device == 0


def test_pump_holds_while_globally_paused(device: DeviceHarness) -> None:
    """
    While the mixer is globally paused, the pump does not advance playback, and the time spent paused is not
    played in a burst once the pause is lifted, whether or not the pump ran during the pause.

    After the unpause, the first pump may only cover the instant since the unpause. The check allows 100 ms,
    against the 200 ms that was spent paused without a pump.
    """

    device.play_tone()
    device.fail_reopen()
    assert position_advances(renpysound.periodic)

    renpysound.global_pause(1)

    assert not position_advances(renpysound.periodic, timeout=0.05)

    paused_at = renpysound.get_pos(0)
    threading.Event().wait(0.2)
    renpysound.global_pause(0)
    renpysound.periodic()

    assert renpysound.get_pos(0) - paused_at < 0.1
    assert position_advances(renpysound.periodic)


def test_pump_reopens_device_after_retry_interval(device: DeviceHarness) -> None:
    """
    Once the device can be opened again, the pump reopens it, but not before the retry interval has passed since
    the last failure. The clip then plays through the device, without the pump.

    The first failure waits the default interval of a second, so the pump right after it must not open the device.
    The interval is then shortened, and the pump after the next failed retry opens it.
    """

    device.play_tone()
    device.fail_reopen()
    device.set_openable(True)

    renpysound.periodic()

    assert device.device == 0

    renpysound.suspend_device()
    device.set_retry_interval(0)
    device.fail_reopen()
    device.set_openable(True)

    renpysound.periodic()

    assert device.device != 0
    assert position_advances()


def test_failed_retry_waits_for_next_interval(device: DeviceHarness) -> None:
    """
    A retry that fails starts a new wait, so that a device that stays unavailable is tried once an interval and
    not on every pump.

    The interval is zero for the failed resume, so the first pump retries, and fails. The interval is ten seconds
    by then, so the second pump, moments later, must not open the device, though it could.
    """

    device.set_retry_interval(0)
    device.fail_reopen()
    device.set_retry_interval(10_000_000_000)

    renpysound.periodic()
    device.set_openable(True)
    renpysound.periodic()

    assert device.device == 0


def test_suspend_stops_pump_and_retries(device: DeviceHarness) -> None:
    """
    Suspending while the device can't be reopened stops the pump and the retries, so that a game in the background
    neither plays on nor takes the device back.
    """

    device.set_retry_interval(0)
    device.play_tone()
    device.fail_reopen()
    assert position_advances(renpysound.periodic)

    renpysound.suspend_device()
    device.set_openable(True)

    assert not position_advances(renpysound.periodic, timeout=0.05)
    assert device.device == 0


# -----------------------------------------------------------------------------
# How much the pump consumes
# -----------------------------------------------------------------------------


def pump_step(harness: AudioHarness, now: int, consumed_to: int, paused: bool, rate: int) -> tuple[int, int]:
    """
    Call the mixer's pump decision. Returns the frames to consume and the time the pump has then consumed up to.
    Times are in nanoseconds.
    """

    consumed = ctypes.c_uint64(consumed_to)
    frames = harness.native.RPS_pump_step(now, ctypes.byref(consumed), int(paused), rate)
    return frames, consumed.value


@pytest.mark.parametrize(
    ("now", "consumed_to", "paused", "frames", "consumed_after"),
    [
        (10_000_000, 0, False, 480, 10_000_000),
        (5_000_000_000, 1_000_000_000, True, 0, 5_000_000_000),
        (249_000_000, 0, False, 11952, 249_000_000),
        (250_000_000, 0, False, 12000, 250_000_000),
        (10_000_000_000, 0, False, 12000, 10_000_000_000),
        (1_000_000, 2_000_000, False, 0, 1_000_000),
    ],
    ids=["ordinary", "paused", "below-limit", "at-limit", "long-gap", "clock-behind"],
)
def test_pump_step(now: int, consumed_to: int, paused: bool, frames: int, consumed_after: int) -> None:
    """
    At 48 kHz the pump consumes the frames that fit in the time since it last ran, and none while paused, when
    the paused time is skipped. A gap of a quarter second or more consumes a quarter second and drops the rest, so
    a stalled game doesn't mix a long burst. A clock behind the consumed time consumes nothing.
    """

    assert pump_step(AudioHarness(), now, consumed_to, paused, 48000) == (frames, consumed_after)


def test_pump_step_carries_partial_frames() -> None:
    """
    Time too short to make a whole frame is kept for the next call, so that pumping every millisecond at 44.1 kHz,
    which is 44.1 frames a time, consumes a second's worth in a second rather than 44 000.

    One frame of slack allows for the fraction still carried at the end.
    """

    harness = AudioHarness()
    consumed_to = 0
    total = 0

    for millisecond in range(1, 1001):
        frames, consumed_to = pump_step(harness, millisecond * 1_000_000, consumed_to, False, 44100)
        total += frames

    assert 44099 <= total <= 44100
