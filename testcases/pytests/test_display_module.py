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
Tests for the software image operations in renpy.display.module, which wraps the C code in _renpy.

The blur tests compare the C blur with a pure-Python reference and blur subsurfaces of larger surfaces, so that
reads outside the blurred area change the result and writes outside it change the surrounding pixels.

Only 32-bit surfaces are tested: renpy.pygame can't create 24-bit ones, so the 24-bit blur is only reachable from C.
"""

import math
import struct

import _renpy
import pytest

import renpy
from renpy.display import module

# The width, in pixels, of the border around each blurred subsurface. It is wider than any read or write the
# unfixed blur made past the edge of the tested images.
MARGIN = 32

# Bytes per pixel of the surfaces renpy.pygame creates.
BPP = 4

# The byte that fills the destination and work surfaces around the blurred area. The blur would have to write
# exactly this value everywhere to hide an out-of-bounds write.
SENTINEL = 0x5A

# The byte that fills the source surface around the blurred area. Reading it changes the blurred result.
OUTSIDE = 0xEE

type Image = list[list[list[int]]]
"""An image as rows of pixels, each a list of BPP byte values in memory order."""


def make_pattern(width: int, height: int, seed: int = 0) -> Image:
    """
    Returns a deterministic, non-uniform image, so that blurring changes it and misplaced reads show up.
    """

    return [
        [[(x * 37 + y * 101 + c * 53 + seed * 11 + (x * y) % 7) % 256 for c in range(BPP)] for x in range(width)]
        for y in range(height)
    ]


def make_surface(image: Image) -> renpy.pygame.Surface:
    """
    Returns a new surface holding the image.
    """

    height = len(image)
    width = len(image[0]) if height else 0
    rv = renpy.pygame.Surface((width, height))

    if width and height:
        write_image(rv, image)

    return rv


def write_image(surface: renpy.pygame.Surface, image: Image) -> None:
    """
    Copies the image into the top-left of the surface, a row at a time, respecting its pitch.
    """

    buf = surface.get_buffer()
    pitch = surface.get_pitch()

    for y, row in enumerate(image):
        data = bytes(b for pixel in row for b in pixel)
        buf[y * pitch : y * pitch + len(data)] = data


def read_image(surface: renpy.pygame.Surface) -> Image:
    """
    Returns the pixels of the surface, which may be a subsurface, as an image.
    """

    width, height = surface.get_size()
    data = bytes(surface.get_buffer())
    pitch = surface.get_pitch()

    return [
        [list(data[y * pitch + x * BPP : y * pitch + (x + 1) * BPP]) for x in range(width)] for y in range(height)
    ]


class Bordered:
    """
    A surface surrounded by MARGIN pixels of a fill byte. `inner` is the subsurface that the test blurs; `outer` is
    the whole parent surface.
    """

    def __init__(self, image: Image, fill: int) -> None:
        self.height: int = len(image)
        self.width: int = len(image[0])
        self.fill: int = fill

        outer_width = self.width + 2 * MARGIN
        outer_height = self.height + 2 * MARGIN

        self.outer: renpy.pygame.Surface = make_surface([[[fill] * BPP] * outer_width] * outer_height)
        self.inner: renpy.pygame.Surface = self.outer.subsurface((MARGIN, MARGIN, self.width, self.height))
        write_image(self.inner, image)

    def border_intact(self) -> bool:
        """
        Returns true if every pixel outside `inner` still holds the fill byte.
        """

        outer = read_image(self.outer)

        for y, row in enumerate(outer):
            for x, pixel in enumerate(row):
                if MARGIN <= x < MARGIN + self.width and MARGIN <= y < MARGIN + self.height:
                    continue

                if pixel != [self.fill] * BPP:
                    return False

        return True


def reference_box_line(line: list[int], radius: int) -> list[int]:
    """
    Box-blurs one channel of a line with a kernel of 2 * radius + 1 pixels, treating pixels past either end as copies
    of the end pixel and truncating the average, as the C blur does.
    """

    # Every pixel of a one-pixel line averages copies of itself. This saves time on very large radii.
    if len(line) == 1:
        return list(line)

    extended = [line[0]] * radius + line + [line[-1]] * radius
    divisor = 2 * radius + 1

    prefix = [0]
    for v in extended:
        prefix.append(prefix[-1] + v)

    return [(prefix[c + divisor] - prefix[c]) // divisor for c in range(len(line))]


def reference_linblur(image: Image, radius: int, vertical: bool) -> Image:
    """
    Applies reference_box_line to every row (or, if vertical, every column) of every channel of the image.
    """

    height = len(image)
    width = len(image[0])
    rv = [[[0] * BPP for _x in range(width)] for _y in range(height)]

    for c in range(BPP):
        if vertical:
            for x in range(width):
                column = reference_box_line([image[y][x][c] for y in range(height)], radius)
                for y in range(height):
                    rv[y][x][c] = column[y]
        else:
            for y in range(height):
                row = reference_box_line([image[y][x][c] for x in range(width)], radius)
                for x in range(width):
                    rv[y][x][c] = row[x]

    return rv


def f32(value: float) -> float:
    """
    Rounds a number to the nearest single-precision float, as C does to the result of each float operation.
    """

    return struct.unpack("f", struct.pack("f", value))[0]


def reference_blur(image: Image, sigma: float) -> Image:
    """
    Applies the three pairs of box blurs that module.blur uses to approximate a Gaussian blur, with box sizes from
    Kovesi's "Fast Almost-Gaussian Filtering" as blur_filters in src/core.c computes them. Like the C code, it uses
    the box widths as radii.
    """

    # blur_filters does its arithmetic in single-precision floats, which changes the number of passes with each box
    # size for large radii, so the reference rounds every step the same way.
    n = 3
    s = f32(sigma)
    wl = math.floor(math.sqrt(f32(f32(f32(f32(12 * s) * s) / n) + 1)))

    if wl % 2 == 0:
        wl -= 1

    wu = wl + 2

    t = f32(f32(12 * s) * s)
    t = f32(t - f32(n * wl * wl))
    t = f32(t - f32(4 * n * wl))
    t = f32(t - 3 * n)
    m_exact = f32(t / f32(-4 * wl - 4))

    # C's round() rounds halves away from zero.
    m = int(math.copysign(math.floor(abs(m_exact) + 0.5), m_exact))

    for i in range(n):
        radius = wl if i < m else wu
        image = reference_linblur(image, radius, vertical=False)
        image = reference_linblur(image, radius, vertical=True)

    return image


@pytest.mark.parametrize("vertical", [False, True], ids=["horizontal", "vertical"])
@pytest.mark.parametrize("length", [1, 2, 3, 4, 5, 6])
def test_linblur_matches_reference_for_any_radius(vertical: bool, length: int) -> None:
    """
    A one-dimensional blur of lines of 1 to 6 pixels, with radii from 1 to 12, matches the reference and leaves the
    pixels around the blurred area alone. This covers kernels wider than the line (which used to read and write
    past it), kernels exactly as wide as the line, and narrower kernels.
    """

    across = 3
    width, height = (across, length) if vertical else (length, across)
    image = make_pattern(width, height)

    for radius in range(1, 13):
        src = Bordered(image, OUTSIDE)
        dst = Bordered(make_pattern(width, height, seed=1), SENTINEL)

        _renpy.linblur(src.inner, dst.inner, radius, int(vertical))

        assert read_image(dst.inner) == reference_linblur(image, radius, vertical), f"radius {radius}"
        assert dst.border_intact(), f"radius {radius}"
        assert src.border_intact(), f"radius {radius}"


@pytest.mark.parametrize("size", [(400, 8), (8, 400)], ids=["wide", "tall"])
def test_blur_of_image_narrower_than_kernel(size: tuple[int, int]) -> None:
    """
    Blurring an image that is thinner than the blur's kernel in one direction, as im.Blur("bar.png", 5) does to an
    8-pixel-tall bar, gives the reference result and writes nothing outside the source, work, and destination
    surfaces. The unfixed blur wrote up to 11 pixels past them.
    """

    width, height = size
    image = make_pattern(width, height)

    src = Bordered(image, OUTSIDE)
    wrk = Bordered(make_pattern(width, height, seed=2), SENTINEL)
    dst = Bordered(make_pattern(width, height, seed=3), SENTINEL)

    module.blur(src.inner, wrk.inner, dst.inner, 5)

    assert read_image(dst.inner) == reference_blur(image, 5)
    assert dst.border_intact()
    assert wrk.border_intact()
    assert src.border_intact()


def test_blur_of_subsurface_into_new_surfaces() -> None:
    """
    Blurring a subsurface of a wider surface into new surfaces, as im.Blur does with an im.Crop, reads the
    subsurface's own pixels. The pitches of the source and destination differ, and the blur used to step through the
    source with the destination's pitch.
    """

    width, height = 20, 10
    image = make_pattern(width, height)

    src = Bordered(image, OUTSIDE)
    assert src.inner.get_pitch() != renpy.pygame.Surface((width, height)).get_pitch()

    wrk = renpy.pygame.Surface((width, height))
    dst = renpy.pygame.Surface((width, height))

    module.blur(src.inner, wrk, dst, 1.5)

    assert read_image(dst) == reference_blur(image, 1.5)


@pytest.mark.parametrize("radius", [2, 12], ids=["kernel-fits", "kernel-wider-than-image"])
@pytest.mark.parametrize("vertical", [False, True], ids=["horizontal", "vertical"])
def test_linblur_of_subsurface_into_new_surface(vertical: bool, radius: int) -> None:
    """
    A one-dimensional blur from a subsurface of a wider surface into a new surface reads the subsurface's own pixels
    in both directions, whether or not the kernel fits in the image, since the two cases are blurred by different
    loops. module.blur only ever reads the original source in the horizontal pass, so the vertical case is only
    reachable this way.
    """

    width, height = 20, 10
    image = make_pattern(width, height)

    src = Bordered(image, OUTSIDE)
    dst = renpy.pygame.Surface((width, height))

    _renpy.linblur(src.inner, dst, radius, int(vertical))

    assert read_image(dst) == reference_linblur(image, radius, vertical)


@pytest.mark.parametrize("size", [(0, 4), (4, 0), (0, 0)])
def test_blur_of_empty_surface(size: tuple[int, int]) -> None:
    """
    Blurring a surface with no pixels returns without touching memory. The unfixed blur read the first pixel of
    every line, which crashed when the surface had no pixel data.
    """

    surfaces = [renpy.pygame.Surface(size) for _i in range(3)]
    module.blur(*surfaces, 2)

    assert [s.get_size() for s in surfaces] == [size] * 3


def test_blur_rejects_nan_radius() -> None:
    """
    A NaN radius is rejected like a negative one, rather than reaching the C code, where converting it to an
    integer is undefined.
    """

    surfaces = [make_surface(make_pattern(4, 4)) for _i in range(3)]

    with pytest.raises(Exception, match="positive radius"):
        module.blur(*surfaces, float("nan"))

    with pytest.raises(Exception, match="positive radius"):
        module.blur(*surfaces, 1, float("nan"))


def test_blur_clamps_huge_radius() -> None:
    """
    A blur radius above 4096 blurs as if it were 4096. Larger radii overflowed the integer box widths.

    The image is a 20000-pixel gradient, long enough that blurs with radii of 2048 and 4096 differ, so the test
    checks the value of the limit and not just that one exists.
    """

    width = 20000
    image = [[[x * 256 // width] * BPP for x in range(width)]]

    src = make_surface(image)
    wrk = make_surface(image)
    dst = make_surface(image)
    module.blur(src, wrk, dst, 1e12)

    expected = reference_blur(image, 4096)
    assert expected != reference_blur(image, 2048)
    assert read_image(dst) == expected


def test_linblur_clamps_huge_radius() -> None:
    """
    A one-dimensional blur with the largest C int radius blurs as if the radius were 16384, the largest the blur
    uses. Larger radii overflowed the integer sums.
    """

    image = make_pattern(5, 3)

    def blurred(radius: int) -> Image:
        src = make_surface(image)
        dst = make_surface(image)
        _renpy.linblur(src, dst, radius, 0)
        return read_image(dst)

    assert blurred(2**31 - 1) == blurred(16384) == reference_linblur(image, 16384, vertical=False)
