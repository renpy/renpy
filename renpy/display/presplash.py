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

# Pre-splash code. The goal of this code is to try to get a pre-splash
# screen up as soon as possible, to let the user know something is
# going on.

from __future__ import division, absolute_import, with_statement, print_function, unicode_literals
from renpy.compat import PY2, basestring, bchr, bord, chr, open, pystr, range, round, str, tobytes, unicode  # *


import os
import sys
import time

import renpy
import renpy.pygame as pygame

if renpy.emscripten:
    import emscripten

# The window.
window = None

# The progress bar (if exists).
progress_bar = None

# The start time.
start_time = time.time()

# The time.perf_counter() value when the last yield to the browser returned, or None if there hasn't been one.
last_yield_time: float | None = None

# The minimum time, in seconds, between yields to the browser that aren't forced.
YIELD_INTERVAL = 0.015


def yield_to_browser(force: bool = False) -> None:
    """
    On the web, yields to the browser, so that it can update the page and handle events.

    Unless `force` is true, this does nothing if the last yield was YIELD_INTERVAL seconds ago or less. This combines
    the yields that loading makes for each script file, which would otherwise spend most of the loading time waiting for
    the browser. Loops that only wait for time to pass should force the yield.
    """

    global last_yield_time

    if not renpy.emscripten:
        return

    if not force and last_yield_time is not None and time.perf_counter() - last_yield_time <= YIELD_INTERVAL:
        return

    emscripten.sleep(0)

    last_yield_time = time.perf_counter()


class ProgressBar(object):
    def __init__(self, foreground, background):
        super(ProgressBar, self).__init__()
        self.foreground = pygame.image.load(foreground)
        self.background = pygame.image.load(background)
        self.width, self.height = self.background.get_size()

    def convert_alpha(self, surface=None):
        self.foreground = self.foreground.convert_alpha(surface)
        self.background = self.background.convert_alpha(surface)

    def get_size(self):
        return (self.width, self.height)

    def get_at(self, pos):
        return self.background.get_at(pos)

    def draw(self, target, done):
        width = self.width * min(done, 1)
        foreground = self.foreground.subsurface(0, 0, width, self.height)
        target.blit(self.background, (0, 0))
        target.blit(foreground, (0, 0))


def find_file(base_name, root):
    allowed_exts = [".png", ".jpg", ".webp", ".avif"]
    for ext in allowed_exts:
        fn = os.path.join(root, base_name + ext)
        if os.path.exists(fn):
            return fn
    return None


def start(basedir, gamedir):
    """
    Called to display the presplash when necessary.
    """

    if "RENPY_LESS_UPDATES" in os.environ:
        return

    foreground_fn = find_file("presplash_foreground", root=gamedir)
    background_fn = find_file("presplash_background", root=gamedir)

    if not foreground_fn or not background_fn:
        presplash_fn = find_file("presplash", root=gamedir)

        if not presplash_fn:
            return

    if renpy.windows:
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()  # type: ignore

    pygame.display.init()

    global progress_bar

    if foreground_fn and background_fn:
        presplash = ProgressBar(foreground_fn, background_fn)  # type: ignore
        progress_bar = presplash
    else:
        presplash = pygame.image.load(presplash_fn)

    global window

    bounds = pygame.display.get_display_bounds()[0]

    sw, sh = presplash.get_size()
    x = bounds[0] + bounds[2] // 2 - sw // 2
    y = bounds[1] + bounds[3] // 2 - sh // 2

    if presplash.get_at((0, 0))[3] == 0:
        shape = presplash
    else:
        shape = None

    if isinstance(shape, ProgressBar):
        shape = shape.background

    window = pygame.display.Window(sys.argv[0], (sw, sh), flags=pygame.WINDOW_BORDERLESS, pos=(x, y), shape=shape)

    if foreground_fn and background_fn:
        presplash.convert_alpha(window.get_surface())
        presplash.draw(window.get_surface(), 0)
    else:
        presplash = presplash.convert_alpha(window.get_surface())
        window.get_surface().blit(presplash, (0, 0))

    window.update()


# The last time the progress bar was updated.
last_pump_time = 0

# The number of times the progress was pumped.
pump_count = 0
pump_clock = 21
pump_total = 0


def pump_window(force_yield: bool = False) -> None:
    """
    Keeps the presplash responsive: yields to the browser on the web (see yield_to_browser, which `force_yield` is passed
    to), and on desktop handles window events and redraws the progress bar at most 24 times a second.
    """

    global last_pump_time
    global pump_count, pump_total

    pump_count += 1

    yield_to_browser(force=force_yield)

    if window is None:
        return

    if last_pump_time + 1 / 24 > time.time():
        return

    last_pump_time = time.time()

    for ev in pygame.event.get():
        if ev.type == pygame.QUIT:
            raise renpy.game.QuitException(relaunch=False, status=0)

    if not progress_bar:
        return

    if not pump_total:
        if not renpy.game.script:
            return

        pump_total = (len(renpy.game.script.common_script_files) + len(renpy.game.script.script_files)) + pump_clock

    progress_bar.draw(window.get_surface(), pump_count / pump_total)
    window.update()


# Becomes true when the presplash is done.
done = False


def end():
    """
    Called just before we initialize the display to hide the presplash.
    """

    global window
    global done

    done = True

    if window is None:
        return

    window.destroy()
    window = None

    # Remove references to presplash images
    global progress_bar
    progress_bar = None

    pygame.display.quit()


def sleep():
    """
    Pump window to the end of config.minimum_presplash_time.
    """

    if not (window or renpy.mobile):
        return

    end_time = start_time + renpy.config.minimum_presplash_time

    while end_time - time.time() > 0:
        # This loop only waits, so yield every time, rather than spinning between combined yields.
        pump_window(force_yield=True)


progress_kind = None


def progress(kind, done, total):
    """
    Reports progress to emscripten.

    `kind`
        The kind of progress being reported. This is printed each time
        it changes.

    `done`
        The number of units of progress that are complete.

    `total`
        The total number of units of progress.
    """

    global progress_kind

    if not renpy.emscripten:
        return

    if done == total:
        return

    if progress_kind != kind:
        print()
        print(kind)
        progress_kind = kind
        sys.stdout.flush()

    emscripten.run_script(r"""progress(%d, %d);""" % (done, total))

    yield_to_browser()
