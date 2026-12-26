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
Tests of the Canvas displayable's declaration, drawing calls, limits, freezing, pickling, and added displayables.

These check the points and triangles a Canvas produces, through renpy.gl2.canvas.tessellate and build,
which need no GL context, and where added displayables are placed, through renpy.gl2.canvas.placed and
placed_placement. Drawing the mesh with shaders, and drawing added displayables over and under it, is covered
by the runtime testcases in testcases/game/tests/test_gl2_canvas.rpy.
"""

from __future__ import annotations

import array
import math
import random
from collections.abc import Callable

import pytest

import renpy
import renpy.gl2.canvas as canvas_module
from renpy.compat.pickle import dumps, loads
from renpy.display.image import DynamicImage
from renpy.display.imagelike import Solid
from renpy.gl2.canvas import Canvas, build, placed, placed_placement, tessellate_convex

Geometry = tuple[list[tuple[float, float]], list[tuple[float, ...]], list[tuple[int, int, int]], dict[str, int]]

################################################################################
# Helpers
################################################################################


def fringe_motion(half: float, room: float, full: float) -> float:
    """
    Returns how far along its direction the renpy.canvas_fringe shader part puts a point with this `room` and
    `full`, from where it is with no fringe, when half the width of the fringe is `half` units of the canvas.
    """

    return min(half, room) + (1.0 - full) * max(half - room, 0.0)


def shade(geometry: Geometry, antialias: float, scale: float = 1.0, stride: int | None = None) -> Geometry:
    """
    Returns `geometry` as the renpy.canvas_fringe shader part draws it when each unit of the canvas is `scale`
    pixels: each point moved to where the shader moves it, and the coverage the shader computes added to the
    attributes of each point, as a_canvas_coverage. This repeats the arithmetic of the shader, so the tests
    that use it check the mesh and not the shader. `stride` is the number of floats in each point, which is
    needed when there are no points to count them in.
    """

    points, attributes, triangles, offsets = geometry
    fringe = offsets["a_canvas_fringe"]
    nominal = antialias / 2
    half = nominal / scale

    new_points = []
    new_attributes = []

    for (x, y), a in zip(points, attributes):
        dx, dy, room, full = a[fringe : fringe + 4]
        moved = fringe_motion(half, room, full)
        coverage = full * (room / half if half > room else 1.0)

        new_points.append((x + dx * moved, y + dy * moved))
        new_attributes.append(tuple(a) + (coverage,))

    new_offsets = dict(offsets)
    new_offsets["a_canvas_coverage"] = len(attributes[0]) if stride is None else stride

    return new_points, new_attributes, triangles, new_offsets


def tessellate(canvas: Canvas, replay: bool = False, scale: float = 1.0) -> Geometry:
    """
    Returns the geometry of `canvas` as it is drawn when each unit of the canvas is `scale` pixels, with the
    coverage of each point as a_canvas_coverage. `replay` is as for renpy.gl2.canvas.tessellate.
    """

    return shade(canvas_module.tessellate(canvas, replay=replay), canvas.antialias, scale, canvas._layout().stride)


def attribute(geometry: Geometry, name: str, length: int = 1) -> list[tuple[float, ...]]:
    """Returns the `length` floats of the attribute `name` of each point of `geometry`."""

    offset = geometry[3][name]

    return [a[offset : offset + length] for a in geometry[1]]


def covered_area(geometry: Geometry) -> float:
    """
    Returns the area of the triangles of `geometry`, each weighted by its average coverage, which is what a
    shape adds to the screen.
    """

    points, _attributes, triangles, _offsets = geometry
    coverage = [c[0] for c in attribute(geometry, "a_canvas_coverage")]
    rv = 0.0

    for i, j, k in triangles:
        (x0, y0), (x1, y1), (x2, y2) = points[i], points[j], points[k]
        area = abs((x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)) / 2
        rv += area * (coverage[i] + coverage[j] + coverage[k]) / 3

    return rv


def coverage_at(geometry: Geometry, x: float, y: float) -> float:
    """
    Returns the coverage that `geometry` gives the point (`x`, `y`): the most that any triangle holding the
    point gives it, or 0.0 if none holds it.
    """

    points, _attributes, triangles, _offsets = geometry
    coverage = [c[0] for c in attribute(geometry, "a_canvas_coverage")]
    rv = 0.0

    for i, j, k in triangles:
        (x0, y0), (x1, y1), (x2, y2) = points[i], points[j], points[k]
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)

        if area == 0:
            continue

        a = ((x1 - x) * (y2 - y) - (x2 - x) * (y1 - y)) / area
        b = ((x2 - x) * (y0 - y) - (x0 - x) * (y2 - y)) / area
        c = 1 - a - b

        if a >= 0 and b >= 0 and c >= 0:
            rv = max(rv, a * coverage[i] + b * coverage[j] + c * coverage[k])

    return rv


def assert_body_not_inverted(geometry: Geometry) -> None:
    """
    Asserts that the fully covered triangles of `geometry`, or the most covered ones when none are, all go
    the same way around. One that goes the other way has been turned inside out, and lies on top of others.
    """

    points, _attributes, triangles, _offsets = geometry
    coverage = [c[0] for c in attribute(geometry, "a_canvas_coverage")]
    most = max(coverage)
    areas = []

    for i, j, k in triangles:
        if coverage[i] == coverage[j] == coverage[k] == most:
            (x0, y0), (x1, y1), (x2, y2) = points[i], points[j], points[k]
            areas.append((x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0))

    assert areas
    assert all(a >= -1e-3 for a in areas) or all(a <= 1e-3 for a in areas)


def bounds(geometry: Geometry, covered: bool = False) -> tuple[float, float, float, float]:
    """
    Returns (left, top, right, bottom) of the points of `geometry`. If `covered`, only points with a coverage
    of more than 0 are included, which leaves out the far edge of the antialiasing fringe.
    """

    coverage = attribute(geometry, "a_canvas_coverage")
    points = [p for p, c in zip(geometry[0], coverage) if c[0] > 0 or not covered]

    return (min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points))


def assert_well_formed(geometry: Geometry) -> None:
    """Asserts that every number in `geometry` is finite, and every triangle refers to existing points."""

    points, attributes, triangles, _offsets = geometry

    assert len(points) == len(attributes)
    assert all(math.isfinite(v) for p in points for v in p)
    assert all(math.isfinite(v) for a in attributes for v in a)
    assert all(0 <= i < len(points) for t in triangles for i in t)


def assert_unchanged(canvas: Canvas, before: Geometry) -> None:
    """
    Asserts that a failed call left `canvas` drawing `before`, and that what it draws is still what its
    recorded operations produce, so the failed call was not recorded either.
    """

    assert tessellate(canvas) == before
    assert tessellate(canvas, replay=True) == before


def plain_canvas(**kwargs: object) -> Canvas:
    """Returns a 100x100 canvas without antialiasing, whose geometry is exactly what was asked for."""

    kwargs.setdefault("antialias", 0)

    return Canvas((100, 100), **kwargs)


def zigzag(canvas: Canvas, **kwargs: object) -> Canvas:
    """Draws a line with a right angle, a sharp corner, and a different width from the fringe."""

    kwargs.setdefault("width", 6)

    return canvas.polyline([(10, 10), (60, 10), (60, 60), (20, 30)], **kwargs)


################################################################################
# Declaration
################################################################################


def test_declaration_is_read_only():
    """The settings a canvas was created with can be read, but not changed, as the mesh depends on them."""

    c = Canvas((320, 200), tex_coords=Canvas.SHAPE, antialias=2, tolerance=0.5)

    assert (c.size, c.tex_coords, c.antialias, c.tolerance) == ((320.0, 200.0), "shape", 2.0, 0.5)

    for name in ("size", "tex_coords", "antialias", "tolerance"):
        with pytest.raises(AttributeError):
            setattr(c, name, getattr(c, name))


def test_tolerance_is_clamped():
    """A tolerance below 0.01 is raised to it, so that a curve can't ask for unlimited detail."""

    assert Canvas((10, 10), tolerance=0).tolerance == 0.01


@pytest.mark.parametrize(
    "args, kwargs",
    [
        (((0, 10),), {}),
        (((10, -1),), {}),
        (((10, math.inf),), {}),
        (((10,),), {}),
        (((1e-40, 10),), {}),
        (((10, 10),), {"tex_coords": "sideways"}),
        (((10, 10),), {"antialias": -1}),
        (((10, 10),), {"antialias": math.nan}),
        (((10, 10),), {"tolerance": math.inf}),
        (((10, 10),), {"a_position": (0.0, 0.0)}),
        (((10, 10),), {"a_tex_coord": (0.0, 0.0)}),
        (((10, 10),), {"a_canvas_coverage": 1.0}),
        (((10, 10),), {"a_color": 1.0}),
        (((10, 10),), {"a_color": (1.0, 1.0, 1.0)}),
        (((10, 10),), {"a_color": "#nope"}),
        (((10, 10),), {"a_five": (1, 2, 3, 4, 5)}),
        (((10, 10),), {"a_value": math.inf}),
        (((10, 10),), {f"a_{i}": 1.0 for i in range(13)}),
    ],
    ids=[
        "zero_width", "negative_height", "infinite_height", "size_not_pair", "size_too_small", "unknown_tex_coords",
        "negative_antialias", "nan_antialias", "infinite_tolerance", "reserved_position", "reserved_tex_coord",
        "reserved_coverage", "color_not_vec4", "color_vec3", "malformed_color", "five_numbers",
        "infinite_default", "thirteen_attributes",
    ],
)  # fmt: skip
def test_invalid_declaration(args: tuple, kwargs: dict):
    """A canvas that could not be drawn is rejected with ValueError when it is created."""

    with pytest.raises(ValueError):
        Canvas(*args, **kwargs)


@pytest.mark.parametrize("name", ["a_position", "a_tex_coord", "a_canvas_fringe", "a_canvas_coverage"])
def test_reserved_attribute_names(name: str):
    """
    The attributes a canvas supplies itself can't be declared, nor can a_canvas_coverage, which shaders used
    to read where they now read the v_canvas_coverage the canvas's own shader part computes.
    """

    with pytest.raises(ValueError, match="supplied by Canvas"):
        Canvas((10, 10), **{name: 1.0})


def test_fringe_shader_and_uniform_belong_to_the_canvas():
    """
    The mesh is built for the `antialias` the canvas was created with, and only the renpy.canvas_fringe shader
    part draws it as intended, so a canvas refuses to have that part removed or the uniform that carries its
    `antialias` replaced. Naming the part is allowed, as it is used anyway.
    """

    c = Canvas((10, 10))

    with pytest.raises(ValueError, match="can't be removed"):
        c.shader("-renpy.canvas_fringe")

    with pytest.raises(ValueError, match="can't be set"):
        c.uniform("u_canvas_antialias", 4.0)

    assert (c.shaders, c.uniforms) == ([], {})

    c.shader("renpy.canvas_fringe").shader("example.shader")

    assert c.shaders == ["renpy.canvas_fringe", "example.shader"]

    # A canvas from a save can hold what the shader method refuses.
    c.shaders.append("-renpy.canvas_fringe")

    assert c._shaders() == ("renpy.canvas_fringe", "example.shader")


def test_twelve_attributes_allowed():
    """Twelve attributes, the most that can be declared, are accepted and laid out after the built-in ones."""

    c = Canvas((10, 10), **{f"a_{i}": (0.0, 0.0, 0.0, 0.0) for i in range(12)})
    offsets = tessellate(c)[3]

    assert offsets["a_tex_coord"] == 0
    assert offsets["a_color"] == 2
    assert offsets["a_canvas_fringe"] == 6
    assert [offsets[f"a_{i}"] for i in range(12)] == list(range(10, 58, 4))


################################################################################
# Attributes
################################################################################


def test_defaults_and_types():
    """
    A drawing call that gives no attributes uses the declared defaults: a bool is stored as 0.0 or 1.0, a
    color string as premultiplied floats, and a_color is opaque white unless redeclared.
    """

    c = plain_canvas(a_on=True, a_off=False, a_level=0.25, a_pair=(1, 2), a_triple=(1, 2, 3), a_tint="#ff000080")
    g = tessellate(c.line((0, 0), (10, 0)))

    half = 128 / 255

    assert set(attribute(g, "a_color", 4)) == {(1.0, 1.0, 1.0, 1.0)}
    assert set(attribute(g, "a_on")) == {(1.0,)}
    assert set(attribute(g, "a_off")) == {(0.0,)}
    assert set(attribute(g, "a_level")) == {(0.25,)}
    assert set(attribute(g, "a_pair", 2)) == {(1.0, 2.0)}
    assert set(attribute(g, "a_triple", 3)) == {(1.0, 2.0, 3.0)}
    assert all(tint == pytest.approx((half, 0.0, 0.0, half)) for tint in attribute(g, "a_tint", 4))

    assert set(attribute(tessellate(plain_canvas(a_color="#00f").line((0, 0), (1, 0))), "a_color", 4)) == {
        (0.0, 0.0, 1.0, 1.0)
    }


def test_single_values():
    """A single value given to a drawing call applies to every vertex of that call, and to no other call."""

    c = plain_canvas(a_on=False, a_level=0.0, a_pair=(0, 0))
    c.line((0, 0), (10, 0), a_color=renpy.color.Color("#0f0"), a_on=True, a_level=3, a_pair=[5, 6])
    first = len(tessellate(c)[0])
    g = tessellate(c.line((0, 20), (10, 20)))

    assert set(attribute(g, "a_color", 4)[:first]) == {(0.0, 1.0, 0.0, 1.0)}
    assert set(attribute(g, "a_on")[:first]) == {(1.0,)}
    assert set(attribute(g, "a_level")[:first]) == {(3.0,)}
    assert set(attribute(g, "a_pair", 2)[:first]) == {(5.0, 6.0)}

    assert set(attribute(g, "a_color", 4)[first:]) == {(1.0, 1.0, 1.0, 1.0)}
    assert set(attribute(g, "a_level")[first:]) == {(0.0,)}


@pytest.mark.parametrize(
    "method, args, color",
    [
        ("line", ((0, 0), (10, 0)), ["#f00", "#00f8"]),
        ("polyline", ([(0, 0), (10, 0), (10, 10)],), ["#f00", "#0f0", "#00f8"]),
        ("rect", (10, 20, 60, 30), ["#000", "#f00", "#ff0", "#0f08"]),
        ("circle", ((50, 50), 20), "#f008"),
        ("ellipse", ((50, 50), 20, 10), "#f008"),
        ("arc", ((50, 50), 20, 20, 0, 90), "#f008"),
        ("polygon", ([(0, 0), (10, 0), (10, 10)],), ["#f00", "#0f0", "#00f8"]),
        ("bezier", ([(0, 0), (10, 0), (10, 10), (20, 10)],), ["#f00", "#00f8"]),
        ("triangles", ([(0, 0), (10, 0), (10, 10)],), ["#f00", "#0f0", "#00f8"]),
    ],
    ids=["line", "polyline", "rect", "circle", "ellipse", "arc", "polygon", "bezier", "triangles"],
)
def test_color_names_a_color(method: str, args: tuple, color: object):
    """A drawing method given color draws what it draws when given the same value as a_color."""

    named = tessellate(getattr(plain_canvas(), method)(*args, color=color))
    plain = tessellate(getattr(plain_canvas(), method)(*args, a_color=color))

    assert named == plain
    assert (1.0, 1.0, 1.0, 1.0) not in set(attribute(named, "a_color", 4))


def test_color_names_a_color_in_canvas_and_stamp():
    """Canvas takes color as the default of a_color, and stamp takes it as the a_color of what it stamps."""

    g = tessellate(plain_canvas(color="#00f").line((0, 0), (1, 0)))
    assert set(attribute(g, "a_color", 4)) == {(0.0, 0.0, 1.0, 1.0)}

    with pytest.raises(TypeError):
        plain_canvas(color="#00f", a_color="#00f")

    brush = plain_canvas().circle((0, 0), 12)
    g = tessellate(plain_canvas().stamp(brush, [(20, 30)], color="#0f0"))
    assert set(attribute(g, "a_color", 4)) == {(0.0, 1.0, 0.0, 1.0)}

    with pytest.raises(TypeError):
        plain_canvas().stamp(brush, [(20, 30)], color="#0f0", a_color="#0f0")


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("join", ["miter", "bevel", "round"])
@pytest.mark.parametrize("cap", ["butt", "square", "round"])
def test_per_point_values_on_stroke(antialias: float, join: str, cap: str):
    """
    A per-point value is shared by every vertex generated at that point: both sides of the line, its join or
    cap, and the fringe. The points are far apart, so each vertex is nearest the point it was made for.
    """

    colors = [(1.0, 0.0, 0.0, 1.0), (0.0, 1.0, 0.0, 1.0), (0.0, 0.0, 1.0, 1.0)]

    # The path turns one way, then the mirrored path the other, open and then closed.
    for points in ([(100, 100), (500, 100), (500, 500)], [(100, 500), (500, 500), (500, 100)]):
        for closed in (False, True):
            c = Canvas((600, 600), antialias=antialias, a_level=0.0)
            c.polyline(
                points, width=20, cap=cap, join=join, closed=closed, a_level=[1, 2, 3], a_color=["#f00", "#0f0", "#00f"]
            )
            g = tessellate(c)

            for position, level, color in zip(g[0], attribute(g, "a_level"), attribute(g, "a_color", 4)):
                nearest = min(range(3), key=lambda i: math.dist(points[i], position))

                assert level == (nearest + 1.0,)
                assert color == colors[nearest]


@pytest.mark.parametrize(
    "kwargs, exception",
    [
        ({"a_color": "#nope"}, ValueError),
        ({"a_color": "red"}, ValueError),
        ({"a_color": (1.0, 1.0, 1.0)}, ValueError),
        ({"a_level": "1.0"}, TypeError),
        ({"a_level": math.nan}, ValueError),
        ({"a_level": 1e10}, ValueError),
        ({"a_on": math.nan}, ValueError),
        ({"a_on": [1, math.inf]}, ValueError),
        ({"a_level": [1.0]}, ValueError),
        ({"a_level": [1.0, 2.0, 3.0]}, ValueError),
        ({"a_pair": "#fff"}, ValueError),
        ({"a_pair": [(1, 2), (3, 4), (5, 6)]}, ValueError),
        ({"a_pair": [(1, 2), (3, 4, 5)]}, ValueError),
        ({"a_missing": 1.0}, ValueError),
        ({"bogus": 1.0}, TypeError),
        ({"color": "#f00", "a_color": "#f00"}, TypeError),
    ],
    ids=[
        "malformed_color", "color_name", "three_numbers_for_color", "string_for_float", "nan", "too_large", "nan_for_bool", "infinity_for_bool",
        "too_few_per_point", "too_many_per_point", "color_for_vec2", "too_many_vec2", "wrong_vec2_length",
        "undeclared_attribute", "unknown_keyword", "color_and_a_color",
    ],
)  # fmt: skip
def test_invalid_attribute_values(kwargs: dict, exception: type[Exception]):
    """An attribute value that can't be used is rejected, and the call that gave it draws nothing."""

    c = zigzag(plain_canvas(a_level=0.0, a_pair=(0, 0), a_on=False))
    before = tessellate(c)

    with pytest.raises(exception):
        c.line((0, 0), (10, 10), **kwargs)

    assert_unchanged(c, before)


def test_color_conversion_passes_control_flow():
    """
    A color object whose conversion raises one of Ren'Py's control-flow exceptions, as game code may, is not
    reported as a malformed color: the jump goes ahead.
    """

    class JumpingColor(renpy.color.Color):
        @property
        def premultiplied(self) -> tuple[float, float, float, float]:
            raise renpy.game.JumpException("elsewhere")

    with pytest.raises(renpy.game.JumpException):
        plain_canvas().line((0, 0), (10, 10), a_color=JumpingColor("#fff"))


################################################################################
# Strokes
################################################################################


@pytest.mark.parametrize("antialias", [0, 1, 2], ids=["aliased", "antialiased", "wide_fringe"])
@pytest.mark.parametrize(
    "cap, expected",
    [("butt", 80 * 10), ("square", 90 * 10), ("round", 80 * 10 + math.pi * 25)],
    ids=["butt", "square", "round"],
)
def test_line_area(antialias: float, cap: str, expected: float):
    """
    A line covers its length times its width, plus its caps, with or without antialiasing: the fringe fades
    from the edge of the body, which is narrowed to make up for it. The fringe's corners add at most the
    square of its width, and a round cap is a polygon just inside the true semicircle.
    """

    c = Canvas((100, 100), antialias=antialias, tolerance=0.01)
    g = tessellate(c.line((10, 50), (90, 50), width=10, cap=cap))

    assert_well_formed(g)
    assert covered_area(g) == pytest.approx(expected, abs=antialias**2 + 0.5)


@pytest.mark.parametrize(
    "cap, expected",
    [("butt", (10, 45, 90, 55)), ("square", (5, 45, 95, 55))],
    ids=["butt", "square"],
)
def test_line_bounds(cap: str, expected: tuple[float, float, float, float]):
    """Without antialiasing, a line reaches exactly half its width to each side, and a square cap past its ends."""

    g = tessellate(plain_canvas().line((10, 50), (90, 50), width=10, cap=cap))

    assert bounds(g) == pytest.approx(expected)


def test_round_cap_bounds():
    """A round cap is a polygon inside a semicircle of half the line's width, within the tolerance of it."""

    g = tessellate(plain_canvas(tolerance=0.25).line((10, 50), (90, 50), width=10, cap="round"))
    left, top, right, bottom = bounds(g)

    assert (top, bottom) == (45, 55)
    assert 5 <= left <= 5.25 and 94.75 <= right <= 95
    assert all(math.dist(p, (10, 50)) <= 5.0001 for p in g[0] if p[0] < 10)


def test_fringe_surrounds_body():
    """With antialiasing, full coverage stops half a fringe inside the edge, and coverage reaches 0 half outside."""

    g = tessellate(Canvas((100, 100), antialias=2).line((10, 50), (90, 50), width=10))

    assert bounds(g, covered=True) == pytest.approx((11, 46, 89, 54))
    assert bounds(g) == pytest.approx((9, 44, 91, 56))
    assert {c[0] for c in attribute(g, "a_canvas_coverage")} == {0.0, 1.0}


def test_thin_line_is_faint():
    """A line narrower than the fringe is drawn as a fringe whose peak coverage is the fraction it fills."""

    g = tessellate(Canvas((100, 100), antialias=1).line((10, 50), (90, 50), width=0.25))

    assert {c[0] for c in attribute(g, "a_canvas_coverage")} == {0.0, 0.25}
    assert bounds(g)[1::2] == pytest.approx((50 - 0.625, 50 + 0.625))


@pytest.mark.parametrize(
    "join, miter_limit, expected",
    [("miter", 4.0, 3000), ("miter", 1.0, 3000 - 12.5), ("bevel", 4.0, 3000 - 12.5), ("round", 4.0, 3000 - 25 * (1 - math.pi / 4))],
    ids=["miter", "miter_past_limit", "bevel", "round"],
)  # fmt: skip
@pytest.mark.parametrize(
    "points",
    [[(10, 10), (160, 10), (160, 160)], [(10, 160), (160, 160), (160, 10)]],
    ids=["clockwise", "anticlockwise"],
)
def test_join_area(points: list, join: str, miter_limit: float, expected: float):
    """
    Two 150-long, 10-wide segments at a right angle share a 5x5 square inside the corner, which is drawn once,
    so together they cover 3000 less 25. A miter fills the 5x5 square outside the corner, a bevel fills half
    of that, and a round join fills a quarter circle (as a polygon just inside it). A miter past its limit
    is drawn as a bevel. The join is on the outside of the corner whichever way the path turns, so the path
    stays inside the box that the outside of a mitered corner reaches.
    """

    c = Canvas((200, 200), antialias=0, tolerance=0.01)
    g = tessellate(c.polyline(points, width=10, join=join, miter_limit=miter_limit))

    assert_well_formed(g)
    assert covered_area(g) == pytest.approx(expected, abs=0.1)

    left, top, right, bottom = bounds(g)

    assert (left, right) == (10, 165)
    assert (top, bottom) == ((5, 160) if points[0][1] == 10 else (10, 165))


@pytest.mark.parametrize("cap", ["butt", "square"])
@pytest.mark.parametrize("length", [0.01, 0.2, 0.9, 1.0, 3.0])
def test_short_line_area(length: float, cap: str):
    """
    A flat-capped line shorter than the fringe fades towards nothing as it gets shorter, rather than its two
    ends, each of which stops half a fringe short of its point, crossing over and drawing a blob. Its
    coverage is between half and all of its true area, as for a line narrower than the fringe, and is the
    true area (plus a little at the corners of the fringe) once the line is as long as the fringe.
    """

    g = tessellate(Canvas((100, 100), antialias=1).line((10, 50), (10 + length, 50), width=10, cap=cap))
    expected = (length + (10 if cap == "square" else 0)) * 10

    assert_well_formed(g)

    if length >= 1 or cap == "square":
        assert covered_area(g) == pytest.approx(expected, abs=0.5)
    else:
        assert expected / 2 <= covered_area(g) <= expected


def test_short_thin_square_line():
    """
    A square-capped line that is shorter than the fringe even with its caps (0.1 long, 0.2 wide, so 0.3 from
    end to end) also fades rather than folding over itself: it stays within half a fringe of its true ends,
    and covers no more than its true area, and at least a quarter of it, as it is faint in both directions.
    """

    g = tessellate(Canvas((100, 100), antialias=1).line((10, 50), (10.1, 50), width=0.2, cap="square"))

    assert_well_formed(g)
    assert bounds(g) == pytest.approx((9.4, 49.4, 10.7, 50.6))
    assert 0.3 * 0.2 / 4 <= covered_area(g) <= 0.3 * 0.2


def test_short_end_segment():
    """
    When the last segment of a longer line is shorter than the fringe, the body of the flat end stops at the
    middle of that segment instead of passing the join before it. The fade is then shorter than the fringe,
    which adds at most a quarter of the fringe's width times the line's width to the line's true area.
    """

    g = tessellate(Canvas((100, 100), antialias=1).polyline([(10, 50), (50, 50), (50.2, 50)], width=10))

    assert_well_formed(g)
    assert 40.2 * 10 <= covered_area(g) <= 40.2 * 10 + 10 / 4
    assert bounds(g)[2] == pytest.approx(50.7)


def test_closed_polyline_has_no_ends():
    """A closed square outline covers its perimeter times its width, with a mitered corner at every point."""

    g = tessellate(plain_canvas().polyline([(20, 20), (80, 20), (80, 80), (20, 80)], width=10, closed=True))

    assert covered_area(g) == pytest.approx(4 * 60 * 10)
    assert bounds(g) == pytest.approx((15, 15, 85, 85))


def test_zero_width_and_zero_length_draw_nothing():
    """A line with no width, or whose points are all the same, is valid and adds nothing."""

    c = Canvas((100, 100))
    c.line((10, 10), (50, 50), width=0)
    c.line((10, 10), (10, 10), width=5, cap="round")
    c.polyline([(10, 10), (10, 10), (10, 10)], closed=True)

    assert tessellate(c)[:3] == ([], [], [])

    # Half of the smallest positive number is 0.
    assert tessellate(plain_canvas().line((10, 10), (50, 50), width=5e-324))[:3] == ([], [], [])


def test_duplicate_points_keep_first():
    """Points repeated in a row count once, with the attributes of the first of them."""

    c = plain_canvas(a_level=0.0)
    g = tessellate(c.polyline([(10, 50), (10, 50), (90, 50), (90, 50)], width=10, a_level=[1, 2, 3, 4]))

    assert g[:3] == tessellate(plain_canvas(a_level=0.0).line((10, 50), (90, 50), width=10, a_level=[1, 3]))[:3]


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("join", ["miter", "bevel", "round"])
@pytest.mark.parametrize(
    "points, closed",
    [
        ([(10, 50), (90, 50), (10, 50)], False),
        ([(10, 50), (90, 50)], True),
        ([(10, 50), (90, 50), (10, 50.5)], False),
        ([(10, 50), (90, 50), (50, 50), (50, 50.001)], False),
        ([(10, 50), (10.001, 50), (10.002, 50.001), (90, 90)], False),
        ([(10, 50), (50, 50), (90, 50)], True),
    ],
    ids=["reversal", "closed_pair", "sharp_turn", "near_reversal", "tiny_segments", "collinear_closed"],
)
def test_degenerate_strokes(antialias: float, join: str, points: list, closed: bool):
    """
    Paths that turn back on themselves, or have segments shorter than the line is wide, still produce finite
    geometry near the path: nothing is flung away by a miter, however sharp.
    """

    c = Canvas((100, 100), antialias=antialias)
    g = tessellate(c.polyline(points, width=10, join=join, cap="round", closed=closed))

    assert g[2]
    assert_well_formed(g)

    left, top, right, bottom = bounds(g)
    reach = 10 * 4.0 / 2 + 1

    assert left >= 10 - reach and right <= 90 + reach and top >= 50 - reach and bottom <= 90 + reach


################################################################################
# Filled shapes
################################################################################


@pytest.mark.parametrize("antialias", [0, 1, 2], ids=["aliased", "antialiased", "wide_fringe"])
def test_rect_area_and_bounds(antialias: float):
    """
    A filled rectangle covers its width times its height. With antialiasing, full coverage stops half a fringe
    inside its edges and coverage reaches 0 half a fringe outside; the fringe's square corners add a third of
    the square of its width.
    """

    g = tessellate(Canvas((100, 100), antialias=antialias).rect(10, 20, 60, 30))

    assert_well_formed(g)
    assert covered_area(g) == pytest.approx(60 * 30 + antialias**2 / 3)
    assert bounds(g) == pytest.approx((10 - antialias / 2, 20 - antialias / 2, 70 + antialias / 2, 50 + antialias / 2))

    full = [p for p, c in zip(g[0], attribute(g, "a_canvas_coverage")) if c[0] == 1.0]

    assert min(p[0] for p in full) == pytest.approx(10 + antialias / 2)
    assert max(p[1] for p in full) == pytest.approx(50 - antialias / 2)


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("radius, effective", [(10, 10), (15, 15), (1000, 15)], ids=["rounded", "stadium", "oversized"])
def test_rounded_rect_area(antialias: float, radius: float, effective: float):
    """
    Rounding the corners removes the area between a square and its quarter circle at each corner. A radius
    larger than half the shorter side is limited to it.
    """

    c = Canvas((100, 100), antialias=antialias, tolerance=0.01)
    g = tessellate(c.rect(10, 20, 60, 30, radius=radius))

    assert_well_formed(g)
    assert covered_area(g) == pytest.approx(60 * 30 - (4 - math.pi) * effective**2, abs=1.0)
    assert bounds(g, covered=True) == pytest.approx(
        (10 + antialias / 2, 20 + antialias / 2, 70 - antialias / 2, 50 - antialias / 2), abs=0.02
    )


def test_rect_outline():
    """An outlined rectangle is a closed line around it: mitered corners make it its perimeter times its width."""

    g = tessellate(plain_canvas().rect(10, 20, 60, 30, fill=False, width=4))

    assert covered_area(g) == pytest.approx(2 * (60 + 30) * 4)
    assert bounds(g) == pytest.approx((8, 18, 72, 52))
    assert (
        g[:3] == tessellate(plain_canvas().polyline([(10, 20), (70, 20), (70, 50), (10, 50)], width=4, closed=True))[:3]
    )


@pytest.mark.parametrize("radius", [0, 10], ids=["sharp", "rounded"])
def test_rect_corner_values(radius: float):
    """
    Values given for the four corners of a rectangle are blended across it: every vertex has the value a
    bilinear blend gives at its position (so a sharp corner has its own value), and the centre has the average.
    """

    c = plain_canvas(a_level=0.0)
    g = tessellate(
        c.rect(10, 20, 60, 30, radius=radius, a_level=[1, 2, 4, 3], a_color=["#000", "#f00", "#ff0", "#0f0"])
    )

    for (x, y), (level,), color in zip(g[0], attribute(g, "a_level"), attribute(g, "a_color", 4)):
        fx = (x - 10) / 60
        fy = (y - 20) / 30

        assert level == pytest.approx(1 + fx + 2 * fy)
        assert color == pytest.approx((fx, fy, 0.0, 1.0), abs=1e-6)

    assert (40, 35) in g[0]
    assert attribute(g, "a_level")[g[0].index((40, 35))] == (2.5,)

    if not radius:
        assert sorted(attribute(g, "a_level")) == [(1,), (2,), (2.5,), (3,), (4,)]


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
def test_circle_area_and_bounds(antialias: float):
    """
    A filled circle is a polygon just inside the true circle, within the tolerance of it, so it covers
    slightly less than pi times the square of its radius.
    """

    g = tessellate(Canvas((100, 100), antialias=antialias, tolerance=0.05).circle((50, 50), 30))

    assert_well_formed(g)
    assert covered_area(g) == pytest.approx(math.pi * 900, rel=0.005)
    assert covered_area(g) < math.pi * 900 + antialias
    assert bounds(g) == pytest.approx((20 - antialias / 2,) * 2 + (80 + antialias / 2,) * 2, abs=0.05)
    assert all(math.dist(p, (50, 50)) <= 30 + antialias / 2 + 0.01 for p in g[0])


def test_tolerance_sets_detail():
    """
    A smaller tolerance flattens a curve into more lines, each closer to it: the middle of every edge of a
    circle's outline is within the tolerance of the true circle.
    """

    counts = []

    for tolerance in (2.0, 0.5, 0.05):
        g = tessellate(plain_canvas(tolerance=tolerance).circle((50, 50), 40))
        counts.append(len(g[2]))

        for a, b, c in g[2]:
            edge = [p for p in (g[0][a], g[0][b], g[0][c]) if p != (50, 50)]
            middle = ((edge[0][0] + edge[1][0]) / 2, (edge[0][1] + edge[1][1]) / 2)

            assert 40 - tolerance - 1e-4 <= math.dist(middle, (50, 50)) <= 40

    assert counts[0] < counts[1] < counts[2]


def test_ellipse_rotation():
    """
    An ellipse reaches its radii along its axes, and rotating it by 90 degrees swaps them. A rotation of 45
    degrees clockwise, on a screen whose y axis points down, puts its long axis from top left to bottom right.
    """

    g = tessellate(plain_canvas(tolerance=0.01).ellipse((50, 50), 40, 10))

    assert bounds(g) == pytest.approx((10, 40, 90, 60), abs=0.02)
    assert covered_area(g) == pytest.approx(math.pi * 400, rel=0.005)

    g = tessellate(plain_canvas(tolerance=0.01).ellipse((50, 50), 40, 10, rotation=90))

    assert bounds(g) == pytest.approx((40, 10, 60, 90), abs=0.02)

    g = tessellate(plain_canvas(tolerance=0.01).ellipse((50, 50), 40, 10, rotation=45))
    far = max(g[0], key=lambda p: math.dist(p, (50, 50)))

    assert math.dist(far, (50, 50)) == pytest.approx(40, abs=0.01)
    assert (far[0] - 50) * (far[1] - 50) > 0


def test_circle_outline():
    """An outlined circle is a closed line: it covers its circumference times its width, and has no ends."""

    g = tessellate(plain_canvas(tolerance=0.01).circle((50, 50), 30, fill=False, width=4))

    assert covered_area(g) == pytest.approx(2 * math.pi * 30 * 4, rel=0.005)
    assert bounds(g) == pytest.approx((18, 18, 82, 82), abs=0.02)


################################################################################
# Arcs
################################################################################


def test_arc_direction():
    """
    Angles are clockwise from the positive x axis on a screen whose y axis points down, so an arc from 0 to
    90 degrees runs from the right of the centre to below it.
    """

    g = tessellate(plain_canvas(tolerance=0.01).arc((50, 50), 30, 30, 0, 90, width=2))

    assert bounds(g) == pytest.approx((50, 50, 81, 81), abs=0.05)
    assert covered_area(g) == pytest.approx(math.pi * 30 / 2 * 2, rel=0.005)


@pytest.mark.parametrize("fill", [False, True], ids=["line", "fill"])
@pytest.mark.parametrize("close", ["open", "pie", "chord"])
def test_arc_negative_sweep(close: str, fill: bool):
    """An arc from a larger angle to a smaller one covers the same angles, and draws exactly the same thing."""

    forward = plain_canvas().arc((50, 50), 30, 20, 20, 250, rotation=15, fill=fill, close=close, width=3)
    backward = plain_canvas().arc((50, 50), 30, 20, 250, 20, rotation=15, fill=fill, close=close, width=3)

    assert tessellate(forward)[2]
    assert tessellate(forward) == tessellate(backward)


@pytest.mark.parametrize("fill", [False, True], ids=["line", "fill"])
def test_arc_zero_sweep_draws_nothing(fill: bool):
    """An arc whose angles are equal is valid and draws nothing, even as a pie, which would have two edges."""

    c = plain_canvas().arc((50, 50), 30, 20, 45, 45, fill=fill, close="pie", width=3, cap="round")

    assert tessellate(c)[:3] == ([], [], [])


@pytest.mark.parametrize("fill", [False, True], ids=["line", "fill"])
@pytest.mark.parametrize("start, end", [(0, 360), (90, 450), (30, -800)], ids=["full", "offset", "more_than_full"])
@pytest.mark.parametrize("close", ["open", "pie", "chord"])
def test_arc_full_turn_is_the_ellipse(close: str, start: float, end: float, fill: bool):
    """
    An arc of 360 degrees or more is the whole ellipse, drawn once: it covers what the ellipse does, without
    ends and without the lines to the centre that a pie would add, whatever angle it starts at.
    """

    arc = plain_canvas(tolerance=0.01).arc((50, 50), 30, 20, start, end, fill=fill, close=close, width=3, cap="square")
    ellipse = plain_canvas(tolerance=0.01).ellipse((50, 50), 30, 20, fill=fill, width=3)

    assert covered_area(tessellate(arc)) == pytest.approx(covered_area(tessellate(ellipse)), rel=1e-4)
    assert bounds(tessellate(arc)) == pytest.approx(bounds(tessellate(ellipse)), abs=0.02)
    assert len(tessellate(arc)[2]) == len(tessellate(ellipse)[2])


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("sweep", [30, 90, 180, 270, 359], ids=lambda v: f"sweep_{v}")
def test_pie_and_chord_area(sweep: float, antialias: float):
    """
    A filled pie covers its fraction of the circle, including when it is more than half of it, where its
    outline is concave at the centre. A filled chord covers the pie less (or plus, past a half turn) the
    triangle between the centre and the ends of the arc. A fill that is left open is closed as a chord.
    """

    radians = math.radians(sweep)
    pie_area = math.pi * 900 * sweep / 360
    chord_area = 900 / 2 * (radians - math.sin(radians))

    pie = Canvas((100, 100), antialias=antialias, tolerance=0.01).arc(
        (50, 50), 30, 30, 20, 20 + sweep, fill=True, close="pie"
    )
    chord = Canvas((100, 100), antialias=antialias, tolerance=0.01).arc(
        (50, 50), 30, 30, 20, 20 + sweep, fill=True, close="chord"
    )
    opened = Canvas((100, 100), antialias=antialias, tolerance=0.01).arc((50, 50), 30, 30, 20, 20 + sweep, fill=True)

    for c in (pie, chord):
        assert_well_formed(tessellate(c))
        assert all(0.0 <= v[0] <= 1.0 for v in attribute(tessellate(c), "a_canvas_coverage"))

    # The lines an arc is drawn with cut a little off, and a fill fades where it is thinner than its fringe.
    assert covered_area(tessellate(pie)) == pytest.approx(pie_area, abs=1.5 + antialias)
    assert covered_area(tessellate(chord)) == pytest.approx(chord_area, abs=1.5 + antialias)
    assert tessellate(opened) == tessellate(chord)


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("start", [0, 33], ids=lambda v: f"from_{v}")
@pytest.mark.parametrize(
    "sweep",
    [180 + 1e-9, 180.5, 200, 270, 359, 359.9, 360 - 1e-9],
    ids=["just_over_half", "sweep_180.5", "sweep_200", "sweep_270", "sweep_359", "sweep_359.9", "all_but_full"],
)
@pytest.mark.parametrize("radii", [(30, 30), (40, 12), (5, 40)], ids=["circle", "wide", "tall"])
def test_pie_past_half_a_turn(radii: tuple, sweep: float, start: float, antialias: float):
    """
    A pie of more than half a turn, which is not convex, covers its fraction of its ellipse wherever it
    starts, and however little is left out of it, and no part of it lies on top of another. That holds
    within a hair of half a turn, where the places it is divided at all but meet, and within a hair of a
    full turn, where its straight edges do.
    """

    rx, ry = radii
    c = Canvas((100, 100), antialias=antialias, tolerance=0.01)
    g = tessellate(c.arc((50, 50), rx, ry, start, start + sweep, fill=True, close="pie"))

    assert_well_formed(g)
    assert_body_not_inverted(g)
    assert covered_area(g) == pytest.approx(math.pi * rx * ry * sweep / 360, abs=1.5 + antialias)

    left, top, right, bottom = bounds(g)

    assert left >= 50 - rx - antialias and right <= 50 + rx + antialias
    assert top >= 50 - ry - antialias and bottom <= 50 + ry + antialias


@pytest.mark.parametrize("start", [0, 90, 180, 270], ids=lambda v: f"from_{v}")
@pytest.mark.parametrize(
    "centre", [(0, 0), (1, 100), (100.5, 100.5), (33.3, 0.1)], ids=["origin", "by_an_edge", "on_pixels", "off_grid"]
)
@pytest.mark.parametrize(
    "radii, tolerance",
    [((50, 50), 0.25), ((18, 18), 0.25), ((50, 2), 0.25), ((30, 30), 0.01)],
    ids=["24_lines", "15_lines", "flat", "between_points"],
)
def test_pie_divided_at_points_of_its_arc(radii: tuple, tolerance: float, centre: tuple, start: float):
    """
    A pie of more than half a turn is filled in parts, divided a quarter turn from its straight edges. When
    those places are points the arc already has, or within a hair of them, as for three quarters of a circle
    drawn with a number of lines that divides by three, it is still covered once, and all of it: where it is
    put does not matter, and there is no hole in the fringe where the parts meet.
    """

    rx, ry = radii
    cx, cy = centre

    for antialias in (0, 1):
        c = Canvas((300, 300), antialias=antialias, tolerance=tolerance)
        g = tessellate(c.arc(centre, rx, ry, start, start + 270, fill=True, close="pie"))
        aliased = tessellate(
            Canvas((300, 300), antialias=0, tolerance=tolerance).arc(
                centre, rx, ry, start, start + 270, fill=True, close="pie"
            )
        )

        assert_well_formed(g)
        assert_body_not_inverted(g)
        assert covered_area(g) == pytest.approx(covered_area(aliased), abs=1.0 + 0.02 * covered_area(aliased))

        # Every point of the arc is on the edge of the pie, and so about half covered with a fringe, or less
        # where a flat pie is thin. Points a little way in from the arc, away from the straight edges, are
        # fully covered.
        for step in range(1, 270):
            angle = math.radians(start + step)
            x = cx + rx * math.cos(angle)
            y = cy + ry * math.sin(angle)

            if antialias:
                assert coverage_at(g, x, y) > 0.1

            if 3 < step < 267 and ry > 10:
                assert coverage_at(g, cx + 0.9 * (x - cx), cy + 0.9 * (y - cy)) == pytest.approx(1.0)

        # The fringe is outside the pie. Where the parts meet at its centre, none of it is left inside.
        used = {i for triangle in g[2] for i in triangle}

        for i in used:
            x, y = g[0][i]
            turned = (math.degrees(math.atan2((y - cy) / ry, (x - cx) / rx)) - start) % 360
            uncovered = attribute(g, "a_canvas_coverage")[i][0] == 0

            assert not (uncovered and math.hypot((x - cx) / rx, (y - cy) / ry) < 0.9 and 2 < turned < 268)


@pytest.mark.parametrize("y", [20, 20.1, 20.3, 33.7, 0.7], ids=lambda v: f"y_{v}")
@pytest.mark.parametrize("height", [0.2, 0.3, 7.1, 16.2], ids=lambda v: f"height_{v}")
def test_pill_keeps_coverage(y: float, height: float):
    """
    A rectangle whose corners are rounded all the way, so that the arcs at each end meet, is covered as its
    height allows wherever it is put: the ends of the arcs that meet are one point, however their positions
    were rounded.
    """

    def pill(antialias: float) -> Geometry:
        return tessellate(
            Canvas((300, 100), antialias=antialias, tolerance=0.01).rect(10.3, y, 200, height, radius=height)
        )

    g = pill(0.05)

    assert_well_formed(g)
    assert_body_not_inverted(g)
    assert max(c[0] for c in attribute(g, "a_canvas_coverage")) == 1.0
    assert covered_area(g) == pytest.approx(covered_area(pill(0)), abs=0.5)
    assert coverage_at(g, 110, y + height / 2) == pytest.approx(1.0)


def test_pill_as_tall_as_the_fringe():
    """
    The fully covered part of a rounded shape exactly as tall as the fringe is a line along its middle. The
    points at the tips of its round ends are in line with that line, and are still outside it: the fully
    covered part stops half the fringe short of each tip.
    """

    g = tessellate(Canvas((100, 100), tolerance=0.01).rect(10, 40, 60, 1, radius=1))
    coverage = [c[0] for c in attribute(g, "a_canvas_coverage")]
    most = [p for p, c in zip(g[0], coverage) if c == max(coverage)]

    assert_well_formed(g)
    assert max(coverage) == pytest.approx(1.0, abs=0.01)
    assert min(x for x, _y in most) == pytest.approx(10.5, abs=0.05)
    assert max(x for x, _y in most) == pytest.approx(69.5, abs=0.05)
    assert all(y == pytest.approx(40.5, abs=1e-3) for _x, y in most)


@pytest.mark.parametrize("side", [0.5, 0.99999, 1, 1.00001, 1.5, 2, 2.00001], ids=lambda v: f"side_{v}")
def test_coverage_is_continuous_as_a_fill_thins(side: float):
    """
    A square covers the same area, to within a little, as its side passes the width of the fringe, where
    its fully covered part shrinks to a point: its coverage does not jump there.
    """

    def area(side: float) -> float:
        return covered_area(tessellate(Canvas((100, 100)).rect(40, 40, side, side)))

    assert area(side) == pytest.approx(area(side + 1e-4), abs=0.01)

    # The fully covered part is a point at the centre, or a square around it, and never the outline itself.
    g = tessellate(Canvas((100, 100)).rect(40, 40, side, side))
    most = max(c[0] for c in attribute(g, "a_canvas_coverage"))
    inner = max(side / 2 - 0.5, 0)

    reach = max(
        max(abs(px - 40 - side / 2), abs(py - 40 - side / 2))
        for (px, py), c in zip(g[0], attribute(g, "a_canvas_coverage"))
        if c[0] == most
    )

    assert reach == pytest.approx(inner, abs=1e-3)


def test_small_chord_is_drawn():
    """A filled chord across a short, tight arc, which a single line would be close enough to, is drawn."""

    g = tessellate(plain_canvas().arc((50, 50), 5, 5, 0, 30, fill=True))

    assert covered_area(g) > 0
    assert all(math.dist(p, (50, 50)) <= 5 + 1e-3 for p in g[0])


def test_arc_outline_closing():
    """
    As a line, an open arc has two ends, a chord adds the line between them, and a pie adds the two lines to
    the centre. For a half circle of radius 30 those add 60 to its length, either way.
    """

    areas = {}

    for close in ("open", "pie", "chord"):
        c = plain_canvas(tolerance=0.01).arc((50, 50), 30, 30, 0, 180, close=close, width=2, join="bevel")
        areas[close] = covered_area(tessellate(c))

    assert areas["open"] == pytest.approx(math.pi * 30 * 2, rel=0.005)
    assert areas["chord"] == pytest.approx((math.pi * 30 + 60) * 2, rel=0.01)
    assert areas["pie"] == pytest.approx((math.pi * 30 + 60) * 2, rel=0.01)

    # For a quarter circle, the chord is shorter than the two lines to the centre.
    for close, added in (("pie", 60), ("chord", 30 * math.sqrt(2))):
        c = plain_canvas(tolerance=0.01).arc((50, 50), 30, 30, 0, 90, close=close, width=2, join="bevel")

        assert covered_area(tessellate(c)) == pytest.approx((math.pi * 15 + added) * 2, rel=0.01)


################################################################################
# Polygons and beziers
################################################################################

# An L shape, with a concave corner at (40, 40).
L_SHAPE = [(10, 10), (70, 10), (70, 40), (40, 40), (40, 90), (10, 90)]


@pytest.mark.parametrize("reverse", [False, True], ids=["clockwise", "anticlockwise"])
@pytest.mark.parametrize("start", range(6), ids=lambda v: f"start_{v}")
def test_concave_polygon(start: int, reverse: bool):
    """
    A concave polygon is covered exactly, with no triangle crossing its concave corner, whichever point it
    starts at and whichever way round its points are given.
    """

    points = L_SHAPE[start:] + L_SHAPE[:start]

    if reverse:
        points.reverse()

    g = tessellate(plain_canvas().polygon(points))

    assert sorted(g[0]) == sorted(L_SHAPE)
    assert len(g[2]) == 4
    assert covered_area(g) == pytest.approx(60 * 30 + 30 * 50)

    # Every triangle is inside the L: its centre is not in the square the L leaves out.
    for a, b, c in g[2]:
        cx = (g[0][a][0] + g[0][b][0] + g[0][c][0]) / 3
        cy = (g[0][a][1] + g[0][b][1] + g[0][c][1]) / 3

        assert not (cx > 40 and cy > 40)


def test_polygon_fringe_is_outside():
    """
    With antialiasing, a polygon is fully covered up to its outline, and the fringe fades over half its width
    outside it, which adds a quarter of the fringe's width for each unit of the outline's length.
    """

    g = tessellate(Canvas((100, 100), antialias=2).polygon(L_SHAPE))
    full = [p for p, c in zip(g[0], attribute(g, "a_canvas_coverage")) if c[0] == 1.0]

    assert sorted(full) == sorted(L_SHAPE)
    assert bounds(g) == pytest.approx((9, 9, 71, 91))
    assert covered_area(g) == pytest.approx(3300 + 280 * 2 / 4, abs=2)


def test_polygon_values_and_outline():
    """A per-point value belongs to its corner. A polygon that is not filled is a closed line through its points."""

    c = plain_canvas(a_level=0.0)
    g = tessellate(c.polygon(L_SHAPE, a_level=[1, 2, 3, 4, 5, 6]))

    for position, level in zip(g[0], attribute(g, "a_level")):
        assert level == (L_SHAPE.index(position) + 1.0,)

    outline = plain_canvas().polygon(L_SHAPE, fill=False, width=3, join="round")

    assert (
        tessellate(outline)[:3] == tessellate(plain_canvas().polyline(L_SHAPE, width=3, join="round", closed=True))[:3]
    )


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize(
    "points",
    [
        [(10, 10), (90, 90), (90, 10), (10, 90)],
        [(10, 10), (90, 10), (90, 90), (50, 10), (10, 90)],
        [(10, 10), (90, 10), (90, 90), (10, 90), (10, 10), (90, 10), (90, 90), (10, 90)],
        [(50, 50), (50.0001, 50), (50, 50.0001)],
    ],
    ids=["bow_tie", "touching", "traced_twice", "tiny"],
)
def test_degenerate_polygons(points: list, antialias: float):
    """
    Outlines that cross or touch themselves, including a bow tie, whose two halves cancel to no area, have no
    proper triangulation, but drawing them finishes, with two triangles fewer than points, finite numbers,
    and nothing far outside the outline.
    """

    g = tessellate(Canvas((100, 100), antialias=antialias).polygon(points))

    assert_well_formed(g)
    assert len([t for t in g[2] if all(attribute(g, "a_canvas_coverage")[i][0] == 1.0 for i in t)]) == len(points) - 2

    left, top, right, bottom = bounds(g)

    assert (
        left >= 10 - 2 * antialias
        and top >= 10 - 2 * antialias
        and right <= 90 + 2 * antialias
        and bottom <= 90 + 2 * antialias
    )


def test_bezier_matches_curve():
    """
    A cubic and a quadratic bezier are flattened into points on the true curve: every vertex of a thin line
    along one is within half the line's width, and a little, of some point of the curve.
    """

    def cubic(t: float) -> tuple[float, float]:
        mt = 1 - t
        return (
            10 * mt**3 + 3 * 10 * mt**2 * t + 3 * 90 * mt * t**2 + 90 * t**3,
            80 * mt**3 + 3 * 10 * mt**2 * t + 3 * 10 * mt * t**2 + 80 * t**3,
        )

    def quadratic(t: float) -> tuple[float, float]:
        mt = 1 - t
        return (10 * mt**2 + 2 * 50 * mt * t + 90 * t**2, 80 * mt**2 + 2 * 0 * mt * t + 80 * t**2)

    for curve, points, degree in (
        (cubic, [(10, 80), (10, 10), (90, 10), (90, 80)], 3),
        (quadratic, [(10, 80), (50, 0), (90, 80)], 2),
    ):
        g = tessellate(plain_canvas(tolerance=0.05).bezier(points, degree=degree, width=0.5))
        samples = [curve(i / 2000) for i in range(2001)]

        assert len(g[0]) > 20
        assert all(min(math.dist(p, sample) for sample in samples) < 0.25 + 0.06 for p in g[0])
        assert bounds(g)[0] == pytest.approx(9.75, abs=0.05) and bounds(g)[2] == pytest.approx(90.25, abs=0.05)


def test_bezier_segments_are_limited():
    """
    However long a curve is and however small the tolerance, each curve of a bezier is flattened into at most
    256 lines, so the tolerance cannot make one call fill the canvas's limits.
    """

    points = [(0, 0), (1e6, 0), (1e6, 1e6), (0, 1e6), (-1e6, 1e6), (-1e6, 0), (0, 0)]
    counts = [
        len(tessellate(Canvas((100, 100), antialias=0, tolerance=tolerance).bezier(points, width=1))[2])
        for tolerance in (1e-3, 1e-6)
    ]

    # Two triangles for each line, and at most two more where it joins the next.
    assert 2 * 2 * 256 <= counts[0] == counts[1] <= 4 * 2 * 256


def test_bezier_values_blend_along_each_curve():
    """
    A value is given for the start of the first curve and the end of each curve, and blends between them along
    each curve in proportion to the curve's parameter. These two curves are straight, with evenly spaced
    points, so the parameter is the distance along them, and so is the EXPLICIT texture coordinate, which is
    blended by the curve itself.
    """

    c = plain_canvas(tolerance=0.01, a_level=0.0, tex_coords=Canvas.EXPLICIT)
    points = [(10 + 10 * i, 50, 0.1 * i, 1.0) for i in range(7)]
    g = tessellate(c.bezier(points, width=2, a_level=[0, 30, 90]))

    assert len(g[0]) > 12

    for (x, _y), (level,), (u, v) in zip(g[0], attribute(g, "a_level"), attribute(g, "a_tex_coord", 2)):
        expected = (x - 10) if x <= 40 else 30 + (x - 40) * 2

        assert level == pytest.approx(expected, abs=1e-3)
        assert (u, v) == pytest.approx(((x - 10) / 100, 1.0), abs=1e-5)


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
def test_bezier_fill(antialias: float):
    """
    Filling a bezier fills between the curve and the straight line that closes it. A quadratic curve bulges
    half as far as its control point, and encloses two thirds of the box that tall on its base.
    """

    c = Canvas((100, 100), antialias=antialias, tolerance=0.01)
    g = tessellate(c.bezier([(10, 10), (50, 110), (90, 10)], degree=2, fill=True))

    assert_well_formed(g)
    assert covered_area(g) == pytest.approx(2 / 3 * 80 * 50, abs=1 + 60 * antialias)
    assert bounds(g, covered=True) == pytest.approx((10, 10, 90, 60), abs=0.01)


def test_bezier_closed_outline():
    """A closed bezier line adds the straight line back to its start, and has no ends."""

    points = [(10, 10), (50, 110), (90, 10)]
    opened = covered_area(tessellate(plain_canvas(tolerance=0.01).bezier(points, degree=2, width=2, join="bevel")))
    closed = covered_area(
        tessellate(plain_canvas(tolerance=0.01).bezier(points, degree=2, width=2, join="bevel", closed=True))
    )

    assert closed == pytest.approx(opened + 80 * 2, abs=3)


################################################################################
# Shapes: texture coordinates, transforms, and thin shapes
################################################################################

# Calls that fill each kind of shape, as (method name, positional arguments).
FILLS = [
    ("rect", (10, 20, 60, 30)),
    ("ellipse", ((40, 35), 30, 15)),
    ("arc", ((40, 35), 30, 15, 0, 360)),
    ("polygon", ([(10, 20), (70, 20), (70, 50), (10, 50)],)),
]


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("method, args", FILLS, ids=lambda v: v if isinstance(v, str) else None)
def test_fill_tex_coords_shape(method: str, args: tuple, antialias: float):
    """
    In the SHAPE mode, and in the STROKE mode, which a fill has no line to measure along for, a fill's
    texture coordinates run from 0 to 1 across its bounding box. Each point of the outline has the
    coordinates of its place in the box, which the vertices made for it share.
    """

    for mode in (Canvas.SHAPE, Canvas.STROKE):
        g = tessellate(
            getattr(Canvas((100, 100), antialias=antialias, tex_coords=mode, tolerance=0.01), method)(*args, fill=True)
        )
        coords = attribute(g, "a_tex_coord", 2)

        assert min(t[0] for t in coords) == pytest.approx(0, abs=1e-3) and max(t[0] for t in coords) == pytest.approx(
            1, abs=1e-3
        )
        assert min(t[1] for t in coords) == pytest.approx(0, abs=1e-3) and max(t[1] for t in coords) == pytest.approx(
            1, abs=1e-3
        )

        for (x, y), (u, v) in zip(g[0], coords):
            assert (u, v) == pytest.approx(((x - 10) / 60, (y - 20) / 30), abs=(antialias + 0.01) / 30)


@pytest.mark.parametrize("method, args", FILLS[:3], ids=lambda v: v if isinstance(v, str) else None)
def test_fill_tex_coords_explicit(method: str, args: tuple):
    """
    In the EXPLICIT mode, a shape without points of its own maps its bounding box to the texture coordinates
    given as `tex`, or to the whole texture.
    """

    c = plain_canvas(tex_coords=Canvas.EXPLICIT, tolerance=0.01)
    g = tessellate(getattr(c, method)(*args, fill=True, tex=(0.5, 1.0, 1.0, 0.0)))

    for (x, y), (u, v) in zip(g[0], attribute(g, "a_tex_coord", 2)):
        assert (u, v) == pytest.approx((0.5 + (x - 10) / 120, 1 - (y - 20) / 30), abs=1e-3)

    c = plain_canvas(tex_coords=Canvas.EXPLICIT, tolerance=0.01)
    g = tessellate(getattr(c, method)(*args, fill=True))

    for (x, y), (u, v) in zip(g[0], attribute(g, "a_tex_coord", 2)):
        assert (u, v) == pytest.approx(((x - 10) / 60, (y - 20) / 30), abs=1e-3)


def test_explicit_polygon():
    """In the EXPLICIT mode, each point of a polygon carries its own texture coordinates."""

    c = plain_canvas(tex_coords=Canvas.EXPLICIT)
    g = tessellate(c.polygon([(10, 10, 0, 0), (90, 10, 1, 0), (50, 90, 0.5, 1)]))

    assert sorted(zip(g[0], attribute(g, "a_tex_coord", 2))) == [
        ((10, 10), (0, 0)),
        ((50, 90), (0.5, 1)),
        ((90, 10), (1, 0)),
    ]


def test_shapes_are_transformed():
    """
    The transform applies to the size and place of shapes: a circle scaled along one axis is an ellipse, and
    a rounded rectangle rotated a quarter turn swaps its width and height. Curves are flattened after the
    transform, so an enlarged circle is still within the tolerance of round.
    """

    g = tessellate(plain_canvas(tolerance=0.01).translate(50, 50).scale(4, 1).circle((0, 0), 10))

    assert bounds(g) == pytest.approx((10, 40, 90, 60), abs=0.02)
    assert covered_area(g) == pytest.approx(math.pi * 400, rel=0.002)

    g = tessellate(plain_canvas().translate(50, 50).rotate(90).rect(-30, -10, 60, 20, radius=5))

    assert bounds(g) == pytest.approx((40, 20, 60, 80), abs=0.02)

    small = len(tessellate(plain_canvas().circle((50, 50), 10))[2])
    large = len(tessellate(plain_canvas().scale(4).circle((12, 12), 10))[2])

    assert large > small


@pytest.mark.parametrize(
    "method, args, expected",
    [
        ("rect", (10, 50, 80, 0.25), 80 * 0.25),
        ("rect", (10, 50, 0.25, 0.25), 0.25 * 0.25),
        ("ellipse", ((50, 50), 40, 0.125), math.pi * 40 * 0.125),
        ("circle", ((50, 50), 0.125), math.pi * 0.125**2),
    ],
    ids=["thin_rect", "tiny_rect", "thin_ellipse", "tiny_circle"],
)
def test_thin_fills_are_faint(method: str, args: tuple, expected: float):
    """
    A filled shape thinner than the fringe has no fully covered part: its coverage peaks at the fraction of
    the fringe's width that it is thick (a quarter, here, less what a circle's polygon cuts off), and it
    covers between a quarter of its true area
    (for a shape that is small in both directions) and four times it, rather than a pixel-wide band.
    """

    g = tessellate(getattr(Canvas((100, 100), antialias=1, tolerance=0.01), method)(*args))
    coverage = [c[0] for c in attribute(g, "a_canvas_coverage")]

    assert_well_formed(g)
    assert max(coverage) == pytest.approx(0.25, abs=0.02)
    assert min(coverage) == 0.0
    assert expected / 4 <= covered_area(g) <= expected * 4


@pytest.mark.parametrize(
    "scale, radius",
    [
        (1.0, 0.1),
        (1.0, 0.4),
        (1.0, 0.6),
        # Drawn so small that half the fringe is wider than the corners are round, the points of the body
        # around each corner pass each other on the way in, so the thin triangles between them and the
        # middle are turned over and drawn twice. They stay less than a pixel from where they belong. A
        # point of the body moves in a straight line, and one line can't follow a corner that disappears.
        pytest.param(0.25, 1.0, marks=pytest.mark.xfail(strict=True, reason="body points cross at tiny corners")),
        (0.25, 3.0),
    ],
    ids=["tiny", "under_fringe", "over_fringe", "small_window", "small_window_over"],
)
def test_small_corner_radius_keeps_coverage(scale: float, radius: float):
    """
    Corners rounded by less than the width of the fringe leave the rectangle fully covered inside: it
    covers its area, less what the corners cut off, at any window scale. The fringe around a corner is not
    round, which adds a little that grows with the square of its width.
    """

    c = Canvas((300, 300)).rect(20, 20, 200, 100, radius=radius)
    g = tessellate(c, replay=True, scale=scale)

    assert_well_formed(g)
    assert_body_not_inverted(g)
    assert max(c[0] for c in attribute(g, "a_canvas_coverage")) == 1.0
    assert covered_area(g) == pytest.approx(200 * 100 - (4 - math.pi) * radius**2, abs=0.5 + 0.3 / scale**2)


def test_small_corner_radius_is_nearly_covered():
    """
    A rectangle drawn so small that half the fringe is wider than its corners are round still covers its
    area, and no more than 3% over it, which is what the triangles that are drawn twice around its corners
    add.
    """

    g = tessellate(Canvas((300, 300)).rect(20, 20, 200, 100, radius=1.0), replay=True, scale=0.25)
    area = 200 * 100 - (4 - math.pi)

    assert max(c[0] for c in attribute(g, "a_canvas_coverage")) == 1.0
    assert area <= covered_area(g) <= area * 1.03


@pytest.mark.parametrize("scale", [0.1, 0.25, 0.5, 2 / 3, 1.0, 4.0], ids=lambda v: f"scale_{v:.2f}")
@pytest.mark.parametrize("size", [(200, 1), (1, 200), (200, 2), (60, 3)], ids=lambda v: f"{v[0]}x{v[1]}")
def test_thin_rect_fades_like_a_line(size: tuple[float, float], scale: float):
    """
    A long rectangle fades when it is drawn thinner than the fringe, as a line of its width does, however
    long it is: its coverage peaks at its thickness in pixels, or at 1.0 when that is a pixel or more, its
    body is not turned inside out, and it covers what the line does, give or take the fringe at its ends.
    """

    width, height = size
    g = tessellate(Canvas((300, 300)).rect(20, 20, width, height), scale=scale)

    if width > height:
        ends = ((20, 20 + height / 2), (20 + width, 20 + height / 2))
    else:
        ends = ((20 + width / 2, 20), (20 + width / 2, 20 + height))

    line = tessellate(Canvas((300, 300)).line(*ends, width=min(size)), scale=scale)

    assert_well_formed(g)
    assert_body_not_inverted(g)
    assert max(c[0] for c in attribute(g, "a_canvas_coverage")) == pytest.approx(min(1.0, min(size) * scale), rel=1e-3)
    assert covered_area(g) == pytest.approx(covered_area(line), rel=0.02, abs=1.0 / scale**2)


@pytest.mark.parametrize("sweep", [3, 10, 40], ids=lambda v: f"sweep_{v}")
def test_narrow_pie_is_covered(sweep: float):
    """
    A long, narrow pie is fully covered away from its edges: the sharp corner at its centre does not fade
    the rest of it. With a fringe it covers what it does without one, less a few hundredths, as the fringe
    is narrower beside a very sharp corner.
    """

    def pie(antialias: float) -> Geometry:
        c = Canvas((500, 500), antialias=antialias).translate(20, 20)
        return tessellate(c.arc((0, 0), 400, 400, 0, sweep, fill=True, close="pie"))

    assert_body_not_inverted(pie(1))
    assert max(c[0] for c in attribute(pie(1), "a_canvas_coverage")) == 1.0
    assert covered_area(pie(1)) == pytest.approx(covered_area(pie(0)), rel=0.03)


@pytest.mark.parametrize("angle", [0, 10, 30, 45, 77], ids=lambda v: f"rotated_{v}")
@pytest.mark.parametrize("shape", ["square", "circle"])
def test_thin_fills_fade_wherever_they_are(shape: str, angle: float):
    """
    A square or circle smaller than the fringe fades by the same amount however it is turned and wherever it
    is, and nothing that is covered at all is outside the fringe around it.
    """

    c = Canvas((100, 100), tolerance=0.01).translate(40.1, 30.7).rotate(angle)

    if shape == "square":
        c.rect(-0.15, -0.15, 0.3, 0.3)
        reach = 0.15 * math.sqrt(2)
    else:
        c.circle((0, 0), 0.15)
        reach = 0.15

    g = tessellate(c)
    coverage = [c[0] for c in attribute(g, "a_canvas_coverage")]

    assert_well_formed(g)
    assert_body_not_inverted(g)
    assert max(coverage) == pytest.approx(0.3, abs=0.03)
    assert all(math.dist(p, (40.1, 30.7)) <= reach + 1e-3 for p, c in zip(g[0], coverage) if c > 0)


@pytest.mark.parametrize(
    "draw",
    [
        lambda c: c.arc((100, 100), 50, 30, 0, 20, fill=True, close="chord"),
        lambda c: c.arc((100, 100), 50, 2, 0, 270, fill=True, close="pie"),
        lambda c: c.arc((100, 100), 50, 2, 45, 100, fill=True, close="pie"),
        lambda c: c.scale(10, 0.1).circle((10, 500), 2),
        lambda c: c.rotate(20).scale(3, 0.2).rect(20, 20, 30, 30, radius=8),
        lambda c: c.ellipse((100, 100), 80, 0.4, rotation=17),
    ],
    ids=["narrow_chord", "flat_pie", "flat_narrow_pie", "squashed_circle", "sheared_rounded_rect", "thin_ellipse"],
)
def test_awkward_fills_are_not_turned_inside_out(draw: Callable[[Canvas], Canvas]):
    """
    The fully covered part of a fill is kept inside the shape, and its triangles are never turned inside out,
    for shapes that are thin, flattened, or sheared by the canvas's transform. With a fringe, such a shape
    covers no more than it does without one, plus the fringe along its edges.
    """

    g = tessellate(draw(Canvas((300, 300), tolerance=0.01)))
    aliased = tessellate(draw(Canvas((300, 300), antialias=0, tolerance=0.01)))
    left, top, right, bottom = bounds(aliased)

    assert_well_formed(g)
    assert_body_not_inverted(g)
    assert covered_area(g) <= covered_area(aliased) + 1.0
    assert covered_area(g) >= covered_area(aliased) / 4

    for (x, y), c in zip(g[0], attribute(g, "a_canvas_coverage")):
        if c[0] > 0:
            assert left - 1e-3 <= x <= right + 1e-3 and top - 1e-3 <= y <= bottom + 1e-3


def test_empty_shapes_draw_nothing():
    """Shapes with no size are valid, and draw nothing, filled or not."""

    c = Canvas((100, 100))
    c.rect(10, 10, 0, 50).rect(10, 10, 50, 0).rect(10, 10, 0, 0, radius=5)
    c.circle((50, 50), 0).ellipse((50, 50), 0, 0).arc((50, 50), 0, 0, 0, 90, fill=True, close="pie")
    c.rect(10, 10, 50, 50, fill=False, width=0).circle((50, 50), 10, fill=False, width=0)
    c.rect(10, 10, 0, 0, fill=False, width=5).circle((50, 50), 0, fill=False, width=5)
    c.polygon([(10, 10), (10, 10), (10, 10)]).bezier([(10, 10), (10, 10), (10, 10)], degree=2, width=3)
    c.bezier([(10, 10), (50, 50), (90, 90)], degree=2, width=0)

    # Flattened into a line, these have distinct points and no area, filled or not.
    c.ellipse((50, 50), 30, 0).arc((50, 50), 0, 30, 0, 90, fill=True, close="pie")
    c.ellipse((50, 50), 30, 0, fill=False, width=5).arc((50, 50), 0, 30, 0, 90, width=5)
    c.polygon([(10, 10), (50, 10), (90, 10)]).polygon([(10, 10), (90, 90), (50, 50), (50, 50)])
    c.bezier([(10, 20), (50, 20), (90, 20)], degree=2, fill=True)

    # So do shapes that the transform flattens.
    c.push().scale(1, 0).rect(10, 10, 50, 50, radius=5).circle((50, 50), 20).pop()
    c.push().scale(0, 1).arc((50, 50), 20, 30, 0, 270, fill=True, close="pie").pop()

    assert tessellate(c)[:3] == ([], [], [])

    # Flattened onto a slanted line, a shape may keep triangles, but none that can be seen.
    for antialias in (0, 1):
        g = tessellate(Canvas((100, 100), antialias=antialias).ellipse((50, 50), 30, 0, rotation=30))

        assert_well_formed(g)
        assert covered_area(g) == pytest.approx(0, abs=0.01)

    with pytest.raises(ValueError):
        c.pop()


################################################################################
# Texture coordinates
################################################################################


def test_tex_coords_canvas():
    """In the CANVAS mode, every vertex has its position divided by the size of the canvas."""

    g = tessellate(zigzag(Canvas((200, 100)), cap="round", join="round"))

    for (x, y), (u, v) in zip(g[0], attribute(g, "a_tex_coord", 2)):
        assert (u, v) == pytest.approx((x / 200, y / 100))


def test_tex_coords_shape():
    """
    In the SHAPE mode, the points of a call span 0 to 1 across their bounding box, before translate and scale
    are applied. A horizontal line has no height, so its v is 0.
    """

    c = plain_canvas(tex_coords=Canvas.SHAPE).translate(5, 5).scale(2)
    g = tessellate(c.polyline([(10, 10), (30, 10), (30, 50)], width=2))

    for (x, y), (u, v) in zip(g[0], attribute(g, "a_tex_coord", 2)):
        nearest = min([(25, 25, 0, 0), (65, 25, 1, 0), (65, 105, 1, 1)], key=lambda i: math.dist(i[:2], (x, y)))
        assert (u, v) == nearest[2:]

    g = tessellate(plain_canvas(tex_coords=Canvas.SHAPE).line((10, 10), (30, 10)))

    assert {t[1] for t in attribute(g, "a_tex_coord", 2)} == {0.0}
    assert {t[0] for t in attribute(g, "a_tex_coord", 2)} == {0.0, 1.0}


def test_tex_coords_stroke_restart_each_call():
    """
    In the STROKE mode, u is the distance along the line and v runs from 0 to 1 across it. The distance
    starts again at 0 in every call, including the per-call override of another mode.
    """

    c = plain_canvas()
    c.line((10, 20), (90, 20), width=10)
    first = len(tessellate(c)[0])
    c.polyline([(10, 50), (60, 50), (60, 90)], width=10, tex_coords=Canvas.STROKE)
    c.line((20, 5), (20, 45), width=4, tex_coords=Canvas.STROKE)
    g = tessellate(c)

    second = [(p, t) for p, t in zip(g[0], attribute(g, "a_tex_coord", 2))][first:]
    line = [i for i in second if 17 < i[0][0] < 23 and i[0][1] < 46]
    path = [i for i in second if i not in line]

    assert line and path

    for (x, y), (u, v) in line:
        assert (u, v) == pytest.approx((y - 5, (22 - x) / 4))

    assert {u for _p, (u, _v) in path} == {0.0, 50.0, 90.0}
    assert {v for _p, (_u, v) in path} == {0.0, 1.0}

    for (x, y), (u, v) in path:
        if u == 0.0:
            assert (x, v) == (10, (y - 45) / 10)
        if u == 90.0:
            assert (y, v) == (90, (65 - x) / 10)


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("join", ["miter", "bevel", "round"])
def test_tex_coords_stroke_closed(antialias: float, join: str):
    """
    Around a closed path, the distance runs from 0 at the first point to the length of the path where the
    last segment returns to it. No triangle spans that jump: within any triangle the distance changes by no
    more than the length of a segment.
    """

    c = Canvas((100, 100), antialias=antialias, tex_coords=Canvas.STROKE)
    g = tessellate(c.polyline([(10, 10), (90, 10), (90, 90), (10, 90)], width=10, join=join, closed=True))
    distance = [t[0] for t in attribute(g, "a_tex_coord", 2)]

    assert set(distance) == {0.0, 80.0, 160.0, 240.0, 320.0}

    for triangle in g[2]:
        assert max(distance[i] for i in triangle) - min(distance[i] for i in triangle) <= 80

    for (x, y), u in zip(g[0], distance):
        assert (
            math.dist((x, y), {0.0: (10, 10), 80.0: (90, 10), 160.0: (90, 90), 240.0: (10, 90), 320.0: (10, 10)}[u])
            < 10
        )


def test_tex_coords_stroke_includes_fringe():
    """With antialiasing, v reaches 0 and 1 at the outside of the fringe, so it is between them at the body."""

    g = tessellate(Canvas((100, 100), antialias=2, tex_coords=Canvas.STROKE).line((10, 50), (90, 50), width=10))

    for (_x, y), (_u, v) in zip(g[0], attribute(g, "a_tex_coord", 2)):
        assert v == pytest.approx((y - 44) / 12)


def test_tex_coords_explicit():
    """In the EXPLICIT mode, each point carries its own coordinates, shared by the vertices made for it."""

    c = plain_canvas(tex_coords=Canvas.EXPLICIT)
    g = tessellate(c.line((10, 50, 0.25, 0.5), (90, 50, 0.75, 1.0), width=10))

    for (x, _y), uv in zip(g[0], attribute(g, "a_tex_coord", 2)):
        assert uv == ((0.25, 0.5) if x < 50 else (0.75, 1.0))

    with pytest.raises(ValueError):
        c.line((10, 50), (90, 50))

    with pytest.raises(ValueError):
        plain_canvas().line((10, 50, 0, 0), (90, 50, 1, 1))


################################################################################
# Triangles and transforms
################################################################################


def test_triangles():
    """Raw triangles are stored as given, at full coverage and without a fringe, even when antialiasing."""

    c = Canvas((100, 100), a_level=0.0)
    c.triangles([(0, 0), (10, 0), (0, 10)], a_level=[1, 2, 3])
    c.triangles([(20, 20), (30, 20), (30, 30), (20, 30)], indices=[0, 1, 2, 0, 2, 3])
    g = tessellate(c)

    assert g[0] == [(0, 0), (10, 0), (0, 10), (20, 20), (30, 20), (30, 30), (20, 30)]
    assert g[2] == [(0, 1, 2), (3, 4, 5), (3, 5, 6)]
    assert attribute(g, "a_level") == [(1,), (2,), (3,), (0,), (0,), (0,), (0,)]
    assert {c[0] for c in attribute(g, "a_canvas_coverage")} == {1.0}


def test_transforms():
    """
    Translate, scale, and rotate apply to later calls, each within the ones before it. Rotation is clockwise
    on a screen whose y axis points down, so +x turns towards +y.
    """

    corner = [(1, 0), (0, 0), (0, 1)]
    c = plain_canvas()
    c.triangles(corner)
    c.translate(10, 20).triangles(corner)
    c.scale(2, 3).triangles(corner)
    c.rotate(90).triangles(corner)
    c.scale(2).triangles(corner)
    points = tessellate(c)[0]

    assert points[0:3] == [(1, 0), (0, 0), (0, 1)]
    assert points[3:6] == [(11, 20), (10, 20), (10, 21)]
    assert points[6:9] == [(12, 20), (10, 20), (10, 23)]
    assert points[9:12] == [pytest.approx((10, 23)), (10, 20), pytest.approx((8, 20))]
    assert points[12:15] == [pytest.approx((10, 26)), (10, 20), pytest.approx((6, 20))]


def test_push_and_pop():
    """Pop returns to the transform in effect at the matching push, and pushes nest."""

    corner = [(1, 0), (0, 0), (0, 1)]
    c = plain_canvas().translate(10, 0)
    c.push().translate(0, 10).push().scale(5).triangles(corner)
    c.pop().triangles(corner)
    c.pop().triangles(corner)
    points = tessellate(c)[0]

    assert points[0:3] == [(15, 10), (10, 10), (10, 15)]
    assert points[3:6] == [(11, 10), (10, 10), (10, 11)]
    assert points[6:9] == [(11, 0), (10, 0), (10, 1)]


def test_line_width_is_not_transformed():
    """Scaling moves the points of a line, but its width stays in canvas pixels."""

    g = tessellate(plain_canvas().scale(2, 4).line((5, 10), (40, 10), width=6))

    assert bounds(g) == pytest.approx((10, 37, 80, 43))


################################################################################
# Invalid calls
################################################################################

# Calls that are rejected, as (method name, positional arguments, keyword arguments, exception).
INVALID_CALLS = [
    ("line", ((0, 0), (1, 1)), {"width": -1}, ValueError),
    ("line", ((0, 0), (1, 1)), {"width": math.nan}, ValueError),
    ("line", ((0, 0), (1, 1)), {"width": "1"}, TypeError),
    ("line", ((0, 0), (1, 1)), {"cap": "pointy"}, ValueError),
    ("line", ((0, 0), (1, 1)), {"tex_coords": "sideways"}, ValueError),
    ("line", ((0, 0), (math.inf, 1)), {}, ValueError),
    ("line", ((0, 0), (2e9, 1)), {}, ValueError),
    ("line", ((0, 0), (1,)), {}, ValueError),
    ("line", ((0, 0), 5), {}, ValueError),
    ("line", ((0, 0), ("a", "b")), {}, TypeError),
    ("polyline", ([(0, 0)],), {}, ValueError),
    ("polyline", ([],), {}, ValueError),
    ("polyline", ([(0, 0), (1, 1)],), {"join": "glued"}, ValueError),
    ("polyline", ([(0, 0), (1, 1)],), {"miter_limit": 0.5}, ValueError),
    ("line", ((0, 0), (1, 1)), {"closed": True}, TypeError),
    ("line", ((0, 0), (1, 1)), {"join": "round"}, TypeError),
    ("triangles", ([(0, 0), (1, 0)],), {}, ValueError),
    ("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": [0, 1]}, ValueError),
    ("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": [0, 1, 3]}, ValueError),
    ("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": [0, 1, -1]}, ValueError),
    ("triangles", ([(0, 0), (1, 0), (math.nan, 1)],), {}, ValueError),
    ("rect", (0, 0, -1, 10), {}, ValueError),
    ("rect", (0, 0, 10, math.nan), {}, ValueError),
    ("rect", (0, 0, 10, 10), {"radius": -1}, ValueError),
    ("rect", (0, 0, 10, 10), {"fill": False, "width": -1}, ValueError),
    ("rect", (0, 0, 10, 10), {"join": "glued"}, ValueError),
    ("rect", (0, 0, 10, 10), {"tex": (0, 0, 1)}, ValueError),
    ("rect", (0, 0, 10, 10), {"tex": (0, 0, 1, math.inf)}, ValueError),
    ("rect", (0, 0, 10, 10), {"a_color": ["#fff", "#000"]}, ValueError),
    ("rect", (0, 0, 10, 10), {"cap": "round"}, TypeError),
    ("circle", ((0, 0), -1), {}, ValueError),
    ("circle", ((0,), 1), {}, ValueError),
    ("circle", ((0, 0), 1), {"a_color": ["#fff", "#000"]}, ValueError),
    ("circle", ((0, 0), 2e9), {}, ValueError),
    ("ellipse", ((0, 0), 5, -1), {}, ValueError),
    ("ellipse", ((0, 0), 5, 5), {"rotation": math.inf}, ValueError),
    ("arc", ((0, 0), 5, 5, 0, math.nan), {}, ValueError),
    ("arc", ((0, 0), 5, 5, 0, 90), {"close": "slammed"}, ValueError),
    ("arc", ((0, 0), 5, 5, 0, 90), {"cap": "pointy"}, ValueError),
    ("arc", ((0, 0), 5, 5, 0, 90), {"a_color": ["#fff"]}, ValueError),
    ("polygon", ([(0, 0), (1, 1)],), {}, ValueError),
    ("polygon", ([(0, 0), (1, 1)],), {"fill": False}, ValueError),
    ("polygon", ([(0, 0), (1, 1), (math.inf, 0)],), {}, ValueError),
    ("polygon", ([(0, 0), (1, 1), (1, 0)],), {"a_color": ["#fff", "#000"]}, ValueError),
    ("polygon", ([(0, 0), (1, 1), (1, 0)],), {"fill": False, "width": -1}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0)],), {}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0), (3, 1), (4, 0)],), {}, ValueError),
    ("bezier", ([(0, 0), (1, 1)],), {"degree": 2}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0), (3, 1)],), {"degree": 2}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0), (3, 1), (4, 0)],), {"degree": 4}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0)],), {"degree": 2.0}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0), (3, 1)],), {"a_color": ["#fff", "#000", "#fff"]}, ValueError),
    ("bezier", ([(0, 0), (1, 1), (2, 0), (3, 1)],), {"width": -1}, ValueError),
    ("translate", (math.inf, 0), {}, ValueError),
    ("translate", ("1", 0), {}, TypeError),
    ("translate", (9e8, 9e8), {}, ValueError),
    ("scale", (1e7,), {}, ValueError),
    ("scale", (math.nan, 1), {}, ValueError),
    ("rotate", (math.inf,), {}, ValueError),
    ("pop", (), {}, ValueError),
]


@pytest.mark.parametrize(
    "method, args, kwargs, exception", INVALID_CALLS, ids=lambda v: v if isinstance(v, str) else None
)
def test_invalid_calls_change_nothing(method: str, args: tuple, kwargs: dict, exception: type[Exception]):
    """
    A drawing or transform call with an argument that can't be used raises, draws nothing, and is not
    recorded. The canvas already has a transform in effect (which makes the large translate and scale
    overflow), and a later call still draws with that transform.
    """

    c = zigzag(Canvas((100, 100)).translate(1e3, 1e3).scale(1e3))
    before = tessellate(c)

    with pytest.raises(exception):
        getattr(c, method)(*args, **kwargs)

    assert_unchanged(c, before)

    c.triangles([(0, 0), (1, 0), (0, 1)])

    assert tessellate(c)[0][-3:] == [(1000, 1000), (2000, 1000), (1000, 2000)]


def test_push_depth_is_limited():
    """The 65th push without a pop is rejected, and the 64 before it can still be popped."""

    c = plain_canvas()

    for _ in range(64):
        c.push()

    before = tessellate(c.line((0, 0), (10, 0)))

    with pytest.raises(ValueError):
        c.push()

    assert_unchanged(c, before)

    for _ in range(64):
        c.pop()

    with pytest.raises(ValueError):
        c.pop()


################################################################################
# Limits
################################################################################


def test_triangle_limit(mocker):
    """
    A call that would take the canvas past its triangle limit raises and draws nothing, even though the
    call had added some of its triangles first. The canvas stays usable, with its transform in effect.
    """

    mocker.patch.object(canvas_module, "MAX_TRIANGLES", 4)

    c = plain_canvas().translate(10, 10)
    c.line((0, 0), (10, 0)).line((0, 5), (10, 5))
    before = tessellate(c)

    assert len(before[2]) == 4

    with pytest.raises(Exception, match="too many points"):
        c.line((0, 9), (10, 9))

    assert_unchanged(c, before)

    # Five triangles between three points are within the limit on points, and over the limit on triangles.
    c = plain_canvas().translate(10, 10)

    with pytest.raises(Exception, match="too many points"):
        c.triangles([(0, 0), (1, 0), (0, 1)], indices=[0, 1, 2] * 5)

    assert_unchanged(c, ([], [], [], before[3]))
    assert len(tessellate(c.triangles([(0, 0), (1, 0), (0, 1)], indices=[0, 1, 2] * 4))[2]) == 4

    mocker.patch.object(canvas_module, "MAX_TRIANGLES", 8)

    c = plain_canvas().translate(10, 10)

    with pytest.raises(Exception, match="too many points"):
        c.polyline([(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)], width=2, closed=True)

    assert_unchanged(c, ([], [], [], before[3]))
    assert tessellate(c.triangles([(0, 0), (1, 0), (0, 1)]))[0] == [(10, 10), (11, 10), (10, 11)]


@pytest.mark.parametrize(
    "method, args, kwargs",
    [
        ("circle", ((50, 50), 30), {}),
        ("rect", (10, 10, 50, 50), {"radius": 10}),
        ("rect", (10, 10, 50, 50), {"fill": False, "radius": 10}),
        ("arc", ((50, 50), 30, 30, 0, 200), {"fill": True, "close": "pie"}),
        ("polygon", ([(10, 10), (70, 10), (70, 40), (40, 40), (40, 90), (10, 90)],), {}),
        ("bezier", ([(10, 80), (10, 10), (90, 10), (90, 80)],), {"fill": True}),
    ],
    ids=["circle", "rounded_rect", "rect_outline", "pie", "polygon", "bezier"],
)
def test_limit_reached_inside_a_shape(mocker, method: str, args: tuple, kwargs: dict):
    """
    A shape that reaches the limit part of the way through being drawn leaves nothing behind, with or without
    antialiasing, and the shape can be drawn once there is room.
    """

    for antialias in (0, 1):
        mocker.patch.object(canvas_module, "MAX_TRIANGLES", 3)

        c = Canvas((100, 100), antialias=antialias).translate(1, 1).triangles([(0, 0), (1, 0), (0, 1)])
        before = tessellate(c)

        with pytest.raises(Exception, match="too many points"):
            getattr(c, method)(*args, **kwargs)

        assert_unchanged(c, before)

        mocker.patch.object(canvas_module, "MAX_TRIANGLES", 8_000_000)

        c = Canvas((100, 100), antialias=antialias).translate(1, 1).triangles([(0, 0), (1, 0), (0, 1)])
        g = tessellate(getattr(c, method)(*args, **kwargs))

        assert len(g[2]) > 3
        assert g[0][:3] == before[0]


def test_point_limit(mocker):
    """
    A canvas may have twice as many points as triangles. Points that no triangle uses count, so a call that
    adds too many raises without reaching the triangle limit, and draws nothing.
    """

    mocker.patch.object(canvas_module, "MAX_TRIANGLES", 4)

    c = plain_canvas().translate(10, 10)
    c.triangles([(i, 0) for i in range(8)], indices=[0, 1, 2])
    before = tessellate(c)

    assert (len(before[0]), len(before[2])) == (8, 1)

    with pytest.raises(Exception, match="too many points"):
        c.triangles([(0, 0)], indices=[])

    assert_unchanged(c, before)
    assert tessellate(plain_canvas().triangles([(i, 0) for i in range(8)], indices=[]))[0][-1] == (7, 0)

    with pytest.raises(Exception, match="too many points"):
        plain_canvas().triangles([(i, 0) for i in range(9)], indices=[])


def test_limit_falls_with_attributes():
    """
    The triangle limit keeps the largest allocation that clipping the mesh can make, 32 points of `stride`
    floats for each triangle, under 2**31 floats. With twelve vec4 attributes (58 floats a vertex) that is
    1,157,049 triangles, which a canvas with only the built-in attributes can exceed.
    """

    limit = (2**31 - 1) // (32 * 58)

    assert limit == 1_157_049

    corner = [(0, 0), (1, 0), (0, 1)]
    wide = {f"a_{i}": (0.0, 0.0, 0.0, 0.0) for i in range(12)}

    c = plain_canvas(**wide).triangles(corner, indices=array.array("I", bytes(4 * 3 * limit)))

    assert len(tessellate(c)[0]) == 3

    with pytest.raises(Exception, match="too many points"):
        c.triangles(corner)

    with pytest.raises(Exception, match="too many points"):
        plain_canvas(**wide).triangles(corner, indices=array.array("I", bytes(4 * 3 * (limit + 1))))

    plain_canvas().triangles(corner, indices=array.array("I", bytes(4 * 3 * (limit + 1)))).triangles(corner)


################################################################################
# Allocation failure
################################################################################


@pytest.mark.parametrize("allocation", [1, 2, 3], ids=["positions", "attributes", "indices"])
def test_buffer_growth_failure(mocker, allocation: int):
    """
    When the system can't supply memory for one of the three buffers a first drawing call grows (positions,
    then attributes, then triangle indices), the call raises MemoryError and draws nothing, and the same call
    then works. The failure is injected, as a real one can't be arranged.
    """

    c = plain_canvas().translate(5, 5)
    empty = tessellate(c)

    mocker.patch.object(canvas_module, "_fail_allocation_at", allocation)

    with pytest.raises(MemoryError):
        c.line((0, 0), (10, 0), width=2)

    assert canvas_module._fail_allocation_at is None
    assert_unchanged(c, empty)

    g = tessellate(c.line((0, 0), (10, 0), width=2))

    assert bounds(g) == (5, 4, 15, 6)
    assert tessellate(c, replay=True) == g


def test_mesh_allocation_failure_keeps_canvas_mutable(mocker):
    """
    If the mesh can't be allocated when a canvas is first built, the canvas is not frozen: it can still be
    drawn to, and the next build succeeds.
    """

    c = zigzag(Canvas((100, 100)))
    before = tessellate(c)

    mocker.patch.object(canvas_module, "_fail_allocation_at", 1)

    with pytest.raises(MemoryError):
        build(c)

    assert_unchanged(c, before)

    c.line((0, 0), (10, 0))
    drawn = tessellate(c)
    build(c)

    assert tessellate(c) == drawn != before

    with pytest.raises(Exception, match="can no longer be changed"):
        c.line((0, 0), (10, 0))


def test_mesh_allocation_failure_keeps_loaded_canvas_frozen(mocker):
    """
    A frozen canvas loaded from a save has no mesh until it is built. If that build fails for want of
    memory, the canvas stays frozen, and the next build succeeds. The first injected allocation is the mesh,
    as replaying into a new tessellator grows its buffers first.
    """

    c = zigzag(Canvas((100, 100)))
    build(c)
    before = tessellate(c)
    loaded = loads(dumps(c))

    mocker.patch.object(canvas_module, "_fail_allocation_at", 4)

    with pytest.raises(MemoryError):
        build(loaded)

    assert canvas_module._fail_allocation_at is None

    with pytest.raises(Exception, match="can no longer be changed"):
        loaded.line((0, 0), (10, 0))

    build(loaded)

    assert tessellate(loaded) == before


################################################################################
# Scale
################################################################################

# Calls that draw each kind of shape, as (method name, positional arguments, keyword arguments).
SHAPES = [
    ("line", ((10, 10), (90, 80)), {"width": 6}),
    ("line", ((10, 10), (90, 80)), {"width": 0.1, "cap": "square"}),
    ("line", ((10, 10), (10.2, 10)), {"width": 6, "cap": "round"}),
    ("polyline", ([(10, 10), (60, 10), (60, 60), (20, 30)],), {"width": 6, "join": "miter"}),
    ("polyline", ([(10, 10), (60, 10), (60, 60), (20, 30)],), {"width": 0.3, "join": "round", "cap": "round"}),
    ("polyline", ([(10, 10), (60, 10), (60, 60), (20, 30)],), {"width": 3, "join": "bevel", "closed": True}),
    ("polyline", ([(10, 50), (10.4, 50), (10.4, 50.4), (90, 50), (10, 50)],), {"width": 2}),
    ("polyline", ([(10, 50), (11.5, 50), (11.5, 51.5), (90, 50)],), {"width": 2}),
    ("triangles", ([(0, 0), (10, 0), (0, 10)],), {}),
    ("rect", (10, 20, 60, 30), {}),
    ("rect", (10, 20, 60, 30), {"radius": 8}),
    ("rect", (10, 20, 60, 0.2), {"radius": 8}),
    ("rect", (10, 20, 0.3, 0.2), {}),
    ("rect", (10, 20, 60, 2), {"fill": False, "width": 3, "radius": 1}),
    ("circle", ((50, 50), 30), {}),
    ("circle", ((50, 50), 0.3), {}),
    ("circle", ((50, 50), 1.2), {"fill": False, "width": 0.4}),
    ("ellipse", ((50, 50), 30, 0.4), {"rotation": 20}),
    ("arc", ((50, 50), 30, 20, 10, 300), {"fill": True, "close": "pie"}),
    ("arc", ((50, 50), 30, 20, 10, 12), {"fill": True, "close": "pie"}),
    ("arc", ((50, 50), 30, 20, 10, 40), {"fill": True}),
    ("arc", ((50, 50), 3, 2, 10, 300), {"width": 2, "close": "pie", "join": "round"}),
    ("polygon", ([(10, 10), (70, 10), (70, 40), (40, 40), (40, 90), (10, 90)],), {}),
    ("polygon", ([(10, 10), (90, 10.3), (10, 10.6)],), {}),
    ("bezier", ([(10, 80), (10, 10), (90, 10), (90, 80)],), {"width": 3}),
    ("bezier", ([(10, 80), (10.5, 79), (11, 80)],), {"degree": 2, "fill": True}),
]


def shape_id(value: object) -> str | None:
    """Returns the method name of a SHAPES entry as part of a test's id."""

    return value if isinstance(value, str) else None


@pytest.mark.parametrize("method, args, kwargs", SHAPES, ids=shape_id)
def test_scale_changes_positions_only(method: str, args: tuple, kwargs: dict):
    """
    The number of points, and the triangles between them, are the same at every scale the canvas is drawn at,
    including for shapes thinner or shorter than the fringe. Only the shader moves points as the scale changes.
    """

    c = Canvas((100, 100), antialias=1.5)
    getattr(c, method)(*args, **kwargs)
    reference = tessellate(c, replay=True, scale=1.0)

    for scale in (0.1, 0.5, 2.0, 3.7, 100.0):
        g = tessellate(c, replay=True, scale=scale)

        assert_well_formed(g)
        assert len(g[0]) == len(reference[0])
        assert g[2] == reference[2]


ZOOMS = [0.25, 0.5, 1.0, 2.0, 4.0, 16.0]


@pytest.mark.parametrize("scale", ZOOMS, ids=lambda v: f"scale_{v}")
@pytest.mark.parametrize("antialias", [1.0, 3.0], ids=lambda v: f"antialias_{v}")
def test_fringe_is_a_fixed_number_of_pixels(scale: float, antialias: float):
    """
    However large a unit of the canvas is drawn, the fringe of a line, a rectangle, a circle, and a concave
    polygon reaches half of `antialias` pixels outside the true edge, and, except for the polygon, whose body
    is its outline, full coverage starts that far inside it. `half` is that distance in units of the canvas.
    """

    half = antialias / 2 / scale

    line = tessellate(Canvas((300, 300), antialias=antialias).line((50, 100), (250, 100), width=40), scale=scale)

    assert bounds(line) == pytest.approx((50 - half, 80 - half, 250 + half, 120 + half), abs=1e-4)
    assert bounds(line, covered=True) == pytest.approx((50 + half, 80 + half, 250 - half, 120 - half), abs=1e-4)

    rect = tessellate(Canvas((300, 300), antialias=antialias).rect(50, 60, 200, 100), scale=scale)

    assert bounds(rect) == pytest.approx((50 - half, 60 - half, 250 + half, 160 + half), abs=1e-4)
    assert bounds(rect, covered=True) == pytest.approx((50 + half, 60 + half, 250 - half, 160 - half), abs=1e-4)
    assert_body_not_inverted(rect)

    circle = tessellate(Canvas((300, 300), antialias=antialias).circle((150, 150), 100), scale=scale)
    radii = [math.hypot(x - 150, y - 150) for x, y in circle[0]]
    covered = [r for r, c in zip(radii, attribute(circle, "a_canvas_coverage")) if c[0] > 0 and r > 1]

    # The fringe is this far from the straight lines the circle is drawn with, and a little further from the
    # corners between them.
    assert 100 + half - 0.01 <= max(radii) <= 100 + half * 1.01 + 0.01
    # The body is this far inside the straight lines the circle is drawn with, so its corners are a little
    # further in.
    assert 100 - half * 1.01 - 0.01 <= min(covered) <= max(covered) <= 100 - half + 0.01
    assert_body_not_inverted(circle)

    polygon = tessellate(Canvas((300, 300), antialias=antialias).polygon(L_SHAPE), scale=scale)

    assert bounds(polygon) == pytest.approx((10 - half, 10 - half, 70 + half, 90 + half), abs=1e-4)
    assert bounds(polygon, covered=True) == pytest.approx((10, 10, 70, 90))


@pytest.mark.parametrize("scale", ZOOMS, ids=lambda v: f"scale_{v}")
def test_thin_line_fades_with_the_scale(scale: float):
    """
    A line fades once it is narrower than the fringe is drawn, and not before: a line 0.5 units wide is fully
    covered when a unit is two pixels or more, and has a coverage of its width in pixels below that, with
    its body on its centre line.
    """

    g = tessellate(Canvas((100, 100)).line((10, 50), (90, 50), width=0.5), scale=scale)
    most = max(c[0] for c in attribute(g, "a_canvas_coverage"))

    assert most == pytest.approx(min(1.0, 0.5 * scale))

    if scale < 2:
        assert bounds(g, covered=True)[1::2] == pytest.approx((50, 50))


@pytest.mark.parametrize("scale", ZOOMS, ids=lambda v: f"scale_{v}")
@pytest.mark.parametrize(
    "method, args, kwargs",
    [
        ("line", ((10, 50), (90, 50)), {"width": 10, "cap": "round"}),
        ("line", ((10, 50), (90, 50)), {"width": 0.2, "cap": "round"}),
        ("rect", (10, 20, 60, 30), {}),
        ("rect", (10, 20, 60, 0.4), {}),
        ("circle", ((50, 50), 0.3), {}),
        ("polygon", (L_SHAPE,), {}),
    ],
    ids=shape_id,
)
def test_clipped_fringe_is_still_a_fringe(method: str, args: tuple, kwargs: dict, scale: float):
    """
    Clipping a mesh adds points between two of its points, with attributes in proportion. A point halfway
    between a point of the body and the point of the fringe outside it has half the coverage of the body,
    including that of a shape so thin that it is faint, and is on the true edge, where it stays at every
    scale. Here the midpoints are made from each pair of such points, which are stored at the same place.
    """

    c = Canvas((100, 100))
    getattr(c, method)(*args, **kwargs)

    points, attributes, _triangles, offsets = canvas_module.tessellate(c)
    fringe = offsets["a_canvas_fringe"]
    directions = [a[fringe : fringe + 2] for a in attributes]

    origins = points

    bodies = [i for i, a in enumerate(attributes) if a[fringe + 3] == 1.0]
    outers = [i for i, a in enumerate(attributes) if a[fringe + 3] == 0.0 and directions[i] != (0.0, 0.0)]
    pairs = []

    for o in outers:
        for b in bodies:
            opposite = directions[o] == pytest.approx(tuple(-v for v in directions[b]), abs=1e-4)

            if origins[o] == pytest.approx(origins[b], abs=1e-4) and (opposite or directions[b] == (0.0, 0.0)):
                pairs.append((b, o))
                break

    assert len(pairs) >= 4

    middle_points = [tuple((p + q) / 2 for p, q in zip(points[b], points[o])) for b, o in pairs]
    middle_attributes = [tuple((p + q) / 2 for p, q in zip(attributes[b], attributes[o])) for b, o in pairs]
    shaded = shade((middle_points, middle_attributes, [], offsets), c.antialias, scale)

    whole = attribute(shade((points, attributes, [], offsets), c.antialias, scale), "a_canvas_coverage")

    for (b, _o), point, coverage in zip(pairs, shaded[0], attribute(shaded, "a_canvas_coverage")):
        assert coverage[0] == pytest.approx(whole[b][0] / 2)

        # A point of a body that does not move is half the fringe from the point outside it.
        if directions[b] != (0.0, 0.0):
            assert point == pytest.approx(origins[b], abs=1e-3)


CLIP = (30.0, 22.0, 62.0, 80.0)


@pytest.mark.parametrize("scale", ZOOMS, ids=lambda v: f"scale_{v}")
@pytest.mark.parametrize("antialias", [1.0, 4.0], ids=lambda v: f"antialias_{v}")
@pytest.mark.parametrize(
    "method, args, kwargs",
    [
        ("rect", (10, 20, 60, 30), {}),
        ("rect", (10, 20, 60, 30), {"radius": 8}),
        ("circle", ((50, 50), 30), {}),
        ("arc", ((50, 50), 80, 80, 20, 250), {"fill": True, "close": "pie"}),
        ("line", ((10, 30), (90, 70)), {"width": 12}),
        ("polyline", (((10, 50), (90, 50), (50, 90)),), {"width": 10, "join": "round", "cap": "round"}),
        ("polyline", (((10, 50), (90, 50), (50, 90)),), {"width": 0.3, "cap": "square"}),
        ("line", ((10, 30), (90, 70)), {"width": 0.2}),
        ("polygon", (L_SHAPE,), {}),
    ],
    ids=shape_id,
)
def test_clipped_canvas_stays_in_the_clip(method: str, args: tuple, kwargs: dict, antialias: float, scale: float):
    """
    The renderer clips the mesh of a canvas before the shader moves its points. However large or small the
    canvas is then drawn, nothing is drawn further outside the rectangle it was clipped to than the fringe is
    wide, with the same allowance for a mitered corner that the fringe has, and nothing is drawn with more
    coverage than the shape has without clipping. The clip here cuts through the bodies and the fringes of
    the shapes.
    """

    c = Canvas((100, 100), antialias=antialias)
    getattr(c, method)(*args, **kwargs)

    stride = c._layout().stride
    most = max(v[0] for v in attribute(tessellate(c, scale=scale), "a_canvas_coverage"))
    g = shade(canvas_module.tessellate(c, crop=CLIP), antialias, scale, stride)

    assert g[2]
    assert_well_formed(g)

    slack = 2 * antialias / scale + 1e-3
    left, top, right, bottom = CLIP

    for (x, y), v in zip(g[0], attribute(g, "a_canvas_coverage")):
        assert left - slack <= x <= right + slack
        assert top - slack <= y <= bottom + slack
        assert -1e-6 <= v[0] <= most + 1e-6


# A point that clipping adds between two points of a mesh moves with them, and the body in a very sharp corner,
# or at the inside of a very sharp turn of a line, moves many times as fast as the fringe widens, so that it
# stays inside both edges. Clipped near such a corner, the shape is drawn well past where it was clipped.
# Bounding that needs the renderer to clip a canvas after its points have moved.
@pytest.mark.xfail(strict=True, reason="points added by clipping move with a sharp corner's body")
@pytest.mark.parametrize(
    "method, args, kwargs",
    [
        ("arc", ((20, 50), 800, 800, 0, 3), {"fill": True, "close": "pie"}),
        ("polyline", (((20, 40), (420, 40), (20, 61)),), {"width": 8}),
    ],
    ids=shape_id,
)
def test_clipped_sharp_corner_stays_in_the_clip(method: str, args: tuple, kwargs: dict):
    """
    A narrow pie, or a line that turns back on itself, that is clipped near its sharp corner is not drawn
    further outside the rectangle it was clipped to than the fringe is wide.
    """

    c = Canvas((500, 100))
    getattr(c, method)(*args, **kwargs)

    g = shade(canvas_module.tessellate(c, crop=(0.0, 0.0, 120.0, 100.0)), c.antialias, 1.0, c._layout().stride)

    assert g[2]
    assert max(x for (x, _y), v in zip(g[0], attribute(g, "a_canvas_coverage")) if v[0] > 0) <= 120 + 2 * c.antialias


def convex_outline(rng: random.Random, count: int) -> list[tuple[float, float]]:
    """Returns `count` points in order around an ellipse of a random size and turn, at random angles."""

    rx = rng.uniform(0.2, 60)
    ry = rng.uniform(0.2, 60)
    turn = rng.uniform(0, math.tau)
    angles = sorted(rng.uniform(0, math.tau) for _ in range(count))

    return [
        (
            100 + rx * math.cos(a) * math.cos(turn) - ry * math.sin(a) * math.sin(turn),
            100 + rx * math.cos(a) * math.sin(turn) + ry * math.sin(a) * math.cos(turn),
        )
        for a in angles
    ]


def is_inside(outline: list[tuple[float, float]], x: float, y: float, slack: float) -> bool:
    """Returns true if (`x`, `y`) is inside the convex `outline`, or within `slack` of being so."""

    sign = 0.0
    count = len(outline)

    for i in range(count):
        ax, ay = outline[i]
        bx, by = outline[(i + 1) % count]
        sign += ax * by - bx * ay

    for i in range(count):
        ax, ay = outline[i]
        bx, by = outline[(i + 1) % count]
        length = math.hypot(bx - ax, by - ay)

        if length and ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) * (1 if sign >= 0 else -1) < -slack * length:
            return False

    return True


@pytest.mark.parametrize("seed", range(40), ids=lambda v: f"seed_{v}")
def test_convex_fill_at_every_scale(seed: int):
    """
    A convex outline of any shape and size, including ones thinner than the fringe and ones with very short
    edges, is filled with a body that reaches full coverage once the outline is drawn much wider than the
    fringe. When a unit is at least a pixel, so the fringe is no wider than the mesh was built for, the body
    stays inside the outline and is not turned inside out. When a unit is less than a pixel, points of the
    body can pass the place they should have stopped at, but stay within half a pixel of the outline. The
    outlines are random, from the seed in the test's id.
    """

    rng = random.Random(seed)
    outline = convex_outline(rng, rng.randint(3, 24))
    centre = (sum(x for x, _ in outline) / len(outline), sum(y for _, y in outline) / len(outline))
    c = Canvas((200, 200))
    raw = tessellate_convex(c, outline + [centre])

    assert raw[2]

    for scale in ZOOMS + [1000.0]:
        g = shade(raw, c.antialias, scale)
        coverage = [v[0] for v in attribute(g, "a_canvas_coverage")]

        assert_well_formed(g)
        slack = 1e-3 if scale >= 1 else 0.5 / scale

        assert all(is_inside(outline, x, y, slack) for (x, y), v in zip(g[0], coverage) if v > 0)

        if scale >= 1:
            assert_body_not_inverted(g)

    assert max(coverage) == 1.0


def test_convex_fill_of_a_sharp_triangle():
    """
    The body of a long, sharp triangle moves away from its sharp corner faster than from its others as the
    fringe widens, so that it stays half the fringe inside every edge: drawn at two pixels a unit, its body
    is the triangle with each edge moved in by a quarter of a unit.
    """

    outline = [(10.0, 50.0), (110.0, 40.0), (110.0, 60.0)]
    g = shade(tessellate_convex(Canvas((200, 200)), outline + [(90.0, 50.0)]), 1.0, 2.0)
    body = [p for p, v in zip(g[0], attribute(g, "a_canvas_coverage")) if v[0] == 1.0]

    def depth(x: float, y: float) -> float:
        """Returns how far inside the nearest edge of the triangle a point is."""

        rv = math.inf

        for i in range(3):
            (ax, ay), (bx, by) = outline[i], outline[(i + 1) % 3]
            rv = min(rv, ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / math.hypot(bx - ax, by - ay))

        return rv

    assert min(depth(x, y) for x, y in body) == pytest.approx(0.25, abs=1e-3)
    assert bounds(g, covered=True)[0] == pytest.approx(10 + 0.25 / math.sin(math.atan2(10, 100)), abs=1e-2)
    assert_body_not_inverted(g)


def test_convex_fill_keeps_shared_edges():
    """
    An edge shared with another outline is not moved in and has no fringe, at any scale: the two points of a
    square's shared edge stay on it, moving along it only as the edges beside it move in.
    """

    outline = [(10.0, 10.0), (50.0, 10.0), (50.0, 50.0), (10.0, 50.0)]
    raw = tessellate_convex(Canvas((100, 100)), outline + [(30.0, 30.0)], shared=1)

    for scale in ZOOMS:
        g = shade(raw, 1.0, scale)
        half = 0.5 / scale
        covered = [p for p, v in zip(g[0], attribute(g, "a_canvas_coverage")) if v[0] == 1.0]

        # The edge from (50, 50) to (10, 50) ends at the last point, and is the shared one.
        assert bounds(g, covered=True) == pytest.approx((10 + half, 10 + half, 50 - half, 50), abs=1e-4)
        assert bounds(g)[3] == pytest.approx(50)
        assert sum(1 for _, y in covered if y == pytest.approx(50)) >= 2


@pytest.mark.parametrize("antialias", [1e9, 1e-300], ids=["huge", "tiny"])
def test_extreme_antialias_builds_at_every_scale(antialias: float):
    """
    The largest antialias setting accepted, and one so small that half of it is 0 as a 32-bit float, can be
    built, and drawn at any scale with the same triangles.
    """

    c = Canvas((100, 100), antialias=antialias).line((10, 50), (90, 50), width=10)
    reference = tessellate(c, replay=True, scale=1.0)

    for scale in (1e-3, 0.5, 2.0, 1e30):
        g = tessellate(c, replay=True, scale=scale)

        assert_well_formed(g)
        assert g[2] == reference[2]

    build(c)

    assert tessellate(c)[2] == reference[2]


def test_fringe_keeps_its_width_at_every_scale():
    """
    The mesh is built once, and the fringe it draws is `antialias` pixels wide whatever a unit of the canvas
    is in pixels: when a unit is two pixels, the fringe is half as wide in units. The points and triangles
    are the same, and the canvas stays frozen.
    """

    c = Canvas((100, 100), antialias=2).line((10, 50), (90, 50), width=10)

    build(c)
    first = tessellate(c)
    second = tessellate(c, scale=2.0)

    assert bounds(first) == pytest.approx((9, 44, 91, 56))
    assert bounds(second) == pytest.approx((9.5, 44.5, 90.5, 55.5))
    assert bounds(second, covered=True) == pytest.approx((10.5, 45.5, 89.5, 54.5))
    assert len(second[0]) == len(first[0])
    assert second[2] == first[2]

    with pytest.raises(Exception, match="can no longer be changed"):
        c.line((0, 0), (10, 0))


@pytest.mark.parametrize("empty", [False, True], ids=["drawn_on", "empty"])
def test_mesh_is_built_once(mocker, empty: bool):
    """
    Building a canvas that has been built does nothing, even when the canvas has nothing to draw and so has
    no mesh: its operations are not applied again. `replay` is patched to see that.
    """

    c = Canvas((100, 100)) if empty else zigzag(Canvas((100, 100)))
    build(c)
    first = tessellate(c)

    replay = mocker.patch.object(canvas_module, "replay", side_effect=AssertionError("The canvas was rebuilt."))

    build(c)

    assert tessellate(c) == first
    assert not replay.called


def test_failed_build_changes_nothing(mocker):
    """
    If the mesh can't be allocated, the canvas is not frozen and keeps what was drawn, so it can be drawn on
    and built later. The only allocation of this build is the mesh, as the drawing calls made the rest.
    """

    c = zigzag(Canvas((100, 100)))
    before = tessellate(c)

    mocker.patch.object(canvas_module, "_fail_allocation_at", 1)

    with pytest.raises(MemoryError):
        build(c)

    assert tessellate(c) == before

    c.line((0, 0), (10, 0))
    build(c)

    assert tessellate(c) == tessellate(c, replay=True) != before


################################################################################
# Freezing and copying
################################################################################

# Calls that change a canvas, as (method name, positional arguments).
MUTATORS = [
    ("line", ((0, 0), (1, 1))),
    ("polyline", ([(0, 0), (1, 1)],)),
    ("triangles", ([(0, 0), (1, 0), (0, 1)],)),
    ("rect", (0, 0, 10, 10)),
    ("circle", ((5, 5), 5)),
    ("ellipse", ((5, 5), 5, 3)),
    ("arc", ((5, 5), 5, 3, 0, 90)),
    ("polygon", ([(0, 0), (1, 0), (0, 1)],)),
    ("bezier", ([(0, 0), (1, 1), (2, 0)], 2)),
    ("translate", (1, 1)),
    ("scale", (2,)),
    ("rotate", (90,)),
    ("push", ()),
    ("pop", ()),
    ("shader", ("renpy.canvas",)),
    ("uniform", ("u_example", 1.0)),
    ("property", ("gl_depth", True)),
    ("texture", ("#fff",)),
]


@pytest.mark.parametrize("method, args", MUTATORS, ids=shape_id)
def test_frozen_canvas_rejects_changes(method: str, args: tuple):
    """
    Once the mesh has been built, every method that would change what is drawn raises, and the mesh holds
    exactly what was drawn before. The pop would be valid if the canvas were not frozen.
    """

    c = zigzag(Canvas((100, 100)).push())
    before = tessellate(c)
    build(c)

    with pytest.raises(Exception, match="can no longer be changed"):
        getattr(c, method)(*args)

    assert tessellate(c) == before
    assert tessellate(c, replay=True) == before


def test_copy_is_mutable_and_independent():
    """
    A copy of a frozen canvas can be drawn to and given shaders, without changing the original, and keeps
    the original's transform. A copy of a canvas that is not frozen is independent in the same way.
    """

    c = zigzag(Canvas((100, 100), a_level=0.0).translate(10, 10)).uniform("u_example", 1.0)
    build(c)
    before = tessellate(c)

    copied = c.copy()
    copied.shader("example.shader").uniform("u_example", 2.0).triangles([(0, 0), (1, 0), (0, 1)], a_level=1)

    assert tessellate(c) == before
    assert tessellate(copied)[0][: len(before[0])] == before[0]
    assert tessellate(copied)[0][-3:] == [(10, 10), (11, 10), (10, 11)]
    assert (c.shaders, c.uniforms) == ([], {"u_example": 1.0})
    assert (copied.shaders, copied.uniforms) == (["example.shader"], {"u_example": 2.0})

    again = copied.copy().line((0, 0), (5, 5))

    assert len(tessellate(again)[0]) > len(tessellate(copied)[0])


def test_empty_canvas():
    """A canvas nothing was drawn to builds, reports no geometry, and is frozen like any other."""

    c = Canvas((100, 100)).translate(5, 5).line((0, 0), (0, 0))
    build(c)

    assert tessellate(c)[:3] == ([], [], [])

    with pytest.raises(Exception, match="can no longer be changed"):
        c.line((0, 0), (10, 0))


def test_in_current_store_shares_mesh(mocker):
    """
    When a texture depends on the store, a frozen canvas is copied for the current store. The copy draws
    the mesh that was already built, without applying the operations again, which patching `replay` shows,
    and is frozen too. That holds for a canvas with nothing to draw, which has no mesh. A canvas whose
    textures don't depend on the store is returned as it is.
    """

    c = zigzag(Canvas((100, 100))).texture(DynamicImage("[image]"))
    build(c)
    built = tessellate(c)

    empty = Canvas((100, 100)).texture(DynamicImage("[image]"))
    build(empty)

    mocker.patch.object(canvas_module, "replay", side_effect=AssertionError("The canvas was rebuilt."))

    copied = c._in_current_store()

    assert copied is not c
    assert copied.textures[0] is not c.textures[0]
    assert tessellate(copied) == built
    assert tessellate(empty._in_current_store())[:3] == ([], [], [])

    mocker.stopall()

    with pytest.raises(Exception, match="can no longer be changed"):
        copied.line((0, 0), (10, 0))

    static = zigzag(Canvas((100, 100))).texture("#fff")

    assert static._in_current_store() is static


################################################################################
# Pickling
################################################################################


def drawn_canvas() -> Canvas:
    """Returns a canvas that uses each kind of operation and each way of giving an attribute."""

    c = Canvas((100, 100), tex_coords=Canvas.SHAPE, antialias=1.5, tolerance=0.1, a_level=0.5, a_on=False)
    c.shader("example.shader").uniform("u_example", (1.0, 2.0)).property("gl_depth", True)
    c.translate(5, 5).push().scale(2, 1).rotate(30)
    c.polyline([(10, 10), (60, 10), (60, 60)], width=6, cap="round", join="round", a_level=[0, 1, 2], a_color="#f008")
    c.pop()
    c.line((0, 0, 0.5, 0.5), (10, 10, 1, 1), tex_coords=Canvas.EXPLICIT, a_on=True)
    c.triangles([(0, 0), (10, 0), (0, 10), (10, 10)], indices=[0, 1, 2, 1, 2, 3])
    c.rect(10, 20, 60, 30, radius=5, a_level=[1, 2, 3, 4])
    c.rect(10, 20, 60, 30, fill=False, width=2, join="bevel", tex_coords=Canvas.EXPLICIT, tex=(0, 0, 0.5, 0.5))
    c.circle((50, 50), 20, a_color="#0f0")
    c.ellipse((50, 50), 30, 10, rotation=30, fill=False, width=3)
    c.arc((50, 50), 30, 20, 10, 200, rotation=5, fill=True, close="pie", a_on=True)
    c.arc((50, 50), 30, 20, 200, 10, width=2, cap="round", join="round", close="chord")
    c.polygon([(10, 10), (70, 10), (40, 40)], a_level=[1, 2, 3])
    c.bezier([(10, 80), (10, 10), (90, 10), (90, 80)], width=3, cap="square", a_level=[0, 1])
    c.bezier([(10, 80, 0, 0), (50, 0, 0.5, 1), (90, 80, 1, 0)], degree=2, fill=True, tex_coords=Canvas.EXPLICIT)

    return c


@pytest.mark.parametrize("frozen", [False, True], ids=["mutable", "frozen"])
def test_pickle_round_trip(frozen: bool):
    """
    A canvas loaded from a pickle draws exactly what the saved one did, with the same settings, and is
    frozen if the saved one was. One that was not frozen continues from the saved transform.
    """

    c = drawn_canvas()

    if frozen:
        build(c)

    loaded = loads(dumps(c))

    assert tessellate(loaded) == tessellate(c)
    assert (loaded.size, loaded.tex_coords, loaded.antialias, loaded.tolerance) == ((100, 100), "shape", 1.5, 0.1)
    assert (loaded.shaders, loaded.uniforms, loaded.properties) == (c.shaders, c.uniforms, c.properties)

    if frozen:
        with pytest.raises(Exception, match="can no longer be changed"):
            loaded.line((0, 0), (10, 0))

        build(loaded)

        assert tessellate(loaded) == tessellate(c)

    else:
        loaded.triangles([(0, 0), (1, 0), (0, 1)])
        c.triangles([(0, 0), (1, 0), (0, 1)])

        assert tessellate(loaded) == tessellate(c)
        assert tessellate(loaded)[0][-3:] == [(5, 5), (6, 5), (5, 6)]


def test_pickled_state_is_a_snapshot():
    """
    The state taken for a pickle is not changed by drawing calls made afterwards, as a save is written by
    another thread while the game continues.
    """

    c = zigzag(Canvas((100, 100)))
    before = tessellate(c)
    state = c.__getstate__()

    c.line((0, 0), (10, 10)).shader("example.shader").uniform("u_example", 1.0).property("gl_depth", True)

    loaded = Canvas.__new__(Canvas)
    loaded.__setstate__(state)

    assert tessellate(loaded) == before
    assert (loaded.shaders, loaded.uniforms, loaded.properties) == ([], {}, {})


def doubles_of(*values: float) -> array.array:
    """Returns an array of doubles, as recorded operations hold."""

    return array.array("d", values)


def with_ops(canvas: Canvas, ops: list[tuple]) -> Canvas:
    """Returns a canvas loaded from a pickle of `canvas` in which the recorded operations are `ops`."""

    state = canvas.__getstate__()
    state["_ops"] = ops

    rv = Canvas.__new__(Canvas)
    rv.__setstate__(state)

    return loads(dumps(rv))


def test_version_1_operations_load():
    """
    Operations written out by hand in the version 1 format load, and draw what the calls that record them
    draw. This is the format in saves, so a change that breaks this test breaks existing saves.
    """

    ops = [
        ("translate", 1, 5.0, 5.0),
        ("push", 1),
        ("scale", 1, 2.0, 1.0),
        ("rotate", 1, 30.0),
        (
            "polyline", 1, doubles_of(10, 10, 60, 10, 60, 60), 6.0, "round", "round", 4.0, False, "shape",
            (("a_level", True, doubles_of(0, 1, 2)), ("a_color", False, doubles_of(136 / 255, 0, 0, 136 / 255))),
        ),
        ("pop", 1),
        ("polyline", 1, doubles_of(0, 0, 0.5, 0.5, 10, 10, 1, 1), 1.0, "butt", "miter", 4.0, False, "explicit", (("a_on", False, doubles_of(1)),)),
        ("triangles", 1, doubles_of(0, 0, 10, 0, 0, 10, 10, 10), array.array("I", [0, 1, 2, 1, 2, 3]), "shape", ()),
        ("rect", 1, 10.0, 20.0, 60.0, 30.0, True, 5.0, 1.0, "miter", "shape", (0.0, 0.0, 1.0, 1.0), (("a_level", True, doubles_of(1, 2, 3, 4)),)),
        ("rect", 1, 10.0, 20.0, 60.0, 30.0, False, 0.0, 2.0, "bevel", "explicit", (0.0, 0.0, 0.5, 0.5), ()),
        ("arc", 1, 50.0, 50.0, 20.0, 20.0, 0.0, 360.0, 0.0, True, "open", 1.0, "butt", "miter", "shape", (0.0, 0.0, 1.0, 1.0), (("a_color", False, doubles_of(0, 1, 0, 1)),)),
        ("arc", 1, 50.0, 50.0, 30.0, 10.0, 0.0, 360.0, 30.0, False, "open", 3.0, "butt", "miter", "shape", (0.0, 0.0, 1.0, 1.0), ()),
        ("arc", 1, 50.0, 50.0, 30.0, 20.0, 10.0, 200.0, 5.0, True, "pie", 1.0, "butt", "miter", "shape", (0.0, 0.0, 1.0, 1.0), (("a_on", False, doubles_of(1)),)),
        ("arc", 1, 50.0, 50.0, 30.0, 20.0, 200.0, 10.0, 0.0, False, "chord", 2.0, "round", "round", "shape", (0.0, 0.0, 1.0, 1.0), ()),
        ("polygon", 1, doubles_of(10, 10, 70, 10, 40, 40), "shape", (("a_level", True, doubles_of(1, 2, 3)),)),
        ("bezier", 1, doubles_of(10, 80, 10, 10, 90, 10, 90, 80), 3, False, False, 3.0, "square", "miter", "shape", (("a_level", True, doubles_of(0, 1)),)),
        ("bezier", 1, doubles_of(10, 80, 0, 0, 50, 0, 0.5, 1, 90, 80, 1, 0), 2, True, False, 1.0, "butt", "miter", "explicit", ()),
        ("triangles", 1, doubles_of(0, 0, 10, 0, 0, 10), None, "canvas", ()),
    ]  # fmt: skip

    expected = drawn_canvas().triangles([(0, 0), (10, 0), (0, 10)], tex_coords=Canvas.CANVAS)
    loaded = with_ops(
        Canvas((100, 100), tex_coords=Canvas.SHAPE, antialias=1.5, tolerance=0.1, a_level=0.5, a_on=False), ops
    )

    assert tessellate(loaded) == tessellate(expected)


@pytest.mark.parametrize(
    "op, exception",
    [
        (("sparkle", 1, 1.0), ValueError),
        (("polyline", 2, doubles_of(0, 0, 1, 1), 1.0, "butt", "miter", 4.0, False, "canvas", ()), ValueError),
        (("polyline", 1, doubles_of(0, 0, 1, 1), 1.0, "butt", "miter", 4.0, False, "canvas"), ValueError),
        (("polyline", 1, [0.0, 0.0, 1.0, 1.0], 1.0, "butt", "miter", 4.0, False, "canvas", ()), TypeError),
        (("polyline", 1, array.array("f", [0, 0, 1, 1]), 1.0, "butt", "miter", 4.0, False, "canvas", ()), TypeError),
        (("polyline", 1, doubles_of(0, 0, 1), 1.0, "butt", "miter", 4.0, False, "canvas", ()), ValueError),
        (("polyline", 1, doubles_of(0, 0, 1, math.inf), 1.0, "butt", "miter", 4.0, False, "canvas", ()), ValueError),
        (("polyline", 1, doubles_of(0, 0, 1, 1), 1.0, "butt", "miter", 4.0, False, "canvas", (("a_color", False, doubles_of(1)),)), ValueError),
        (("polyline", 1, doubles_of(0, 0, 1, 1), 1.0, "butt", "miter", 4.0, False, "canvas", (("a_color", True, doubles_of(1, 1, 1, 1)),)), ValueError),
        (("polyline", 1, doubles_of(0, 0, 1, 1), 1.0, "butt", "miter", 4.0, False, "canvas", (("a_other", False, doubles_of(1)),)), ValueError),
        (("polyline", 1, doubles_of(0, 0, 1, 1), 1.0, "butt", "miter", 4.0, False, "canvas", [("a_color", False, doubles_of(1, 1, 1, 1))]), TypeError),
        (("triangles", 1, doubles_of(0, 0, 1, 0, 0, 1), array.array("I", [0, 1, 3]), "canvas", ()), ValueError),
        (("triangles", 1, doubles_of(0, 0, 1, 0, 0, 1), [0, 1, 2], "canvas", ()), TypeError),
        (("rect", 1, 10.0, 20.0, 60.0, 30.0, True, 5.0, 1.0, "miter", "shape", (0.0, 0.0, 1.0, 1.0)), ValueError),
        (("rect", 1, 10.0, 20.0, -60.0, 30.0, True, 5.0, 1.0, "miter", "shape", (0.0, 0.0, 1.0, 1.0), ()), ValueError),
        (("rect", 1, 10.0, 20.0, 60.0, 30.0, 1, 5.0, 1.0, "miter", "shape", (0.0, 0.0, 1.0, 1.0), ()), TypeError),
        (("rect", 1, 10.0, 20.0, 60.0, 30.0, True, 5.0, 1.0, "miter", "shape", [0.0, 0.0, 1.0, 1.0], ()), ValueError),
        (("rect", 1, 10.0, 20.0, 60.0, 30.0, True, 5.0, 1.0, "miter", "shape", (0.0, 0.0, 1.0, 1.0), (("a_color", True, doubles_of(1, 1, 1, 1)),)), ValueError),
        (("arc", 1, 50.0, 50.0, 20.0, math.inf, 0.0, 360.0, 0.0, True, "open", 1.0, "butt", "miter", "shape", (0.0, 0.0, 1.0, 1.0), ()), ValueError),
        (("arc", 1, 50.0, 50.0, 20.0, 20.0, 0.0, 360.0, 0.0, True, "ajar", 1.0, "butt", "miter", "shape", (0.0, 0.0, 1.0, 1.0), ()), ValueError),
        (("arc", 1, 50.0, 50.0, 20.0, 20.0, 0.0, 360.0, 0.0, True, "open", 1.0, "butt", "miter", "shape", (0.0, 0.0, 1.0, 1.0), (("a_color", True, doubles_of(1, 1, 1, 1)),)), ValueError),
        (("polygon", 1, doubles_of(10, 10, 70, 10), "shape", ()), ValueError),
        (("polygon", 1, doubles_of(10, 10, 70, 10, 40, 40), "explicit", ()), ValueError),
        (("bezier", 1, doubles_of(10, 80, 10, 10, 90, 10, 90, 80), 4, False, False, 3.0, "square", "miter", "shape", ()), ValueError),
        (("bezier", 1, doubles_of(10, 80, 10, 10, 90, 10, 90, 80), True, False, False, 3.0, "square", "miter", "shape", ()), ValueError),
        (("bezier", 1, doubles_of(10, 80, 10, 10, 90, 10), 3, False, False, 3.0, "square", "miter", "shape", ()), ValueError),
        (("bezier", 1, doubles_of(10, 80, 10, 10, 90, 10, 90, 80), 3, False, False, 3.0, "square", "miter", "shape", (("a_color", True, doubles_of(1, 1, 1, 1)),)), ValueError),
        (("translate", 1, math.nan, 0.0), ValueError),
        (("translate", 1, 0.0), ValueError),
        (("pop", 1), ValueError),
        ("polyline", ValueError),
        ((), ValueError),
    ],
    ids=[
        "unknown_name", "unknown_version", "missing_field", "points_list", "points_floats", "odd_points",
        "infinite_point", "short_attribute", "per_point_count", "undeclared_attribute", "attributes_list",
        "index_out_of_range", "indices_list", "rect_missing_field", "rect_negative_width", "rect_fill_not_bool",
        "rect_tex_list", "rect_attribute_count", "arc_infinite_radius", "arc_unknown_close", "arc_per_point",
        "polygon_two_points", "polygon_odd_explicit", "bezier_degree_4", "bezier_degree_bool", "bezier_point_count",
        "bezier_attribute_count", "nan_translate", "short_translate", "pop_without_push",
        "not_a_tuple", "empty_tuple",
    ],
)  # fmt: skip
def test_damaged_operations_are_rejected(op: object, exception: type[Exception]):
    """
    A saved operation that is damaged, or that a newer version of Ren'Py recorded, is rejected when the
    canvas is built rather than being drawn from unchecked. This holds whether the saved canvas was frozen
    or not, and a canvas that was not frozen also rejects further drawing, which needs the same replay.
    """

    ops = [("translate", 1, 5.0, 5.0), op]

    loaded = with_ops(Canvas((100, 100)), ops)

    with pytest.raises(exception):
        build(loaded)

    with pytest.raises(exception):
        loaded.line((0, 0), (10, 0))

    with pytest.raises(exception):
        build(loaded)

    frozen = Canvas((100, 100))
    build(frozen)
    loaded = with_ops(frozen, ops)

    with pytest.raises(exception):
        build(loaded)

    with pytest.raises(Exception, match="can no longer be changed"):
        loaded.line((0, 0), (10, 0))


@pytest.mark.parametrize(
    "field, value",
    [
        ("_antialias", 1e300),
        ("_antialias", -1.0),
        ("_tolerance", math.nan),
        ("_size", (1e-30, 100.0)),
        ("_size", (100.0, math.inf)),
        ("_attributes", (("a_color", "vec3", (1.0, 1.0, 1.0)),)),
        ("_attributes", (("a_color", "vec4", (1.0, 1.0, 1.0, math.inf)),)),
        ("_attributes", (("a_color", "vec4", (1.0, 1.0, 1.0, 1.0)), ("a_level", "mat4", (1.0,)))),
        ("_attributes", ()),
        ("_attributes", (("a_color", "vec4", (1.0, 1.0, 1.0, 1.0)), ("a_canvas_fringe", "vec4", (0.0, 0.0, 0.0, 0.0)))),
    ],
    ids=[
        "huge_antialias", "negative_antialias", "nan_tolerance", "tiny_size", "infinite_size", "color_not_vec4",
        "infinite_default", "unknown_kind", "no_attributes", "reserved_name",
    ],
)  # fmt: skip
def test_damaged_settings_are_rejected(field: str, value: object):
    """
    A saved canvas whose settings could produce numbers that are not finite, or a vertex layout the mesh was
    not sized for, is rejected when it is built or drawn to.
    """

    c = zigzag(Canvas((100, 100)))
    state = c.__getstate__()
    state[field] = value

    loaded = Canvas.__new__(Canvas)
    loaded.__setstate__(state)
    loaded = loads(dumps(loaded))

    with pytest.raises(ValueError):
        build(loaded)

    with pytest.raises(ValueError):
        loaded.line((0, 0), (10, 0))


################################################################################
# Stamps
################################################################################

# Calls that draw a canvas to stamp, around its origin, as (method name, positional arguments, keyword arguments).
BRUSH_CALLS = [
    ("circle", ((0, 0), 12), {}),
    ("rect", (-10, -6, 20, 12), {"fill": False, "radius": 3, "width": 2}),
    ("line", ((-8, 4), (9, -5)), {"width": 3, "cap": "round"}),
    ("polygon", ([(-10, -10), (10, -10), (10, 0), (2, 1), (0, 10), (-10, 10)],), {}),
]

# Where the stamps of a test go, and a rotation for each.
STAMP_POINTS = [(20, 30), (70, 40), (45, 80), (-15, 60)]
STAMP_TURNS = [0, 35, -120, 250]


def draw_calls(canvas: Canvas, calls: list = BRUSH_CALLS) -> Canvas:
    """Makes each of `calls` on `canvas`, and returns it."""

    for method, args, kwargs in calls:
        getattr(canvas, method)(*args, **kwargs)

    return canvas


def transform_matrix(transforms: list) -> tuple[float, float, float, float, float, float]:
    """
    Returns (a, b, c, d, e, f) of the transform x' = a * x + b * y + c, y' = d * x + e * y + f that the calls
    in `transforms`, a list of (method name, arguments), leave a canvas with.
    """

    a, b, c, d, e, f = 1.0, 0.0, 0.0, 0.0, 1.0, 0.0

    for method, args in transforms:
        if method == "translate":
            x, y = args
            c, f = a * x + b * y + c, d * x + e * y + f
        elif method == "scale":
            x, y = args if len(args) == 2 else (args[0], args[0])
            a, b, d, e = a * x, b * y, d * x, e * y
        else:
            cos = math.cos(math.radians(args[0]))
            sin = math.sin(math.radians(args[0]))
            a, b, d, e = a * cos + b * sin, b * cos - a * sin, d * cos + e * sin, e * cos - d * sin

    return a, b, c, d, e, f


def apply_transforms(canvas: Canvas, transforms: list, linear: bool = False) -> Canvas:
    """Makes the transform calls in `transforms` on `canvas`, leaving out the translations if `linear`."""

    for method, args in transforms:
        if method != "translate" or not linear:
            getattr(canvas, method)(*args)

    return canvas


def drawn_in_place(canvas: Canvas, points: list, turns: list, calls: list = BRUSH_CALLS) -> Canvas:
    """Draws `calls` on `canvas` at each of `points`, turned by each of `turns`, without stamping."""

    for (x, y), turn in zip(points, turns):
        draw_calls(canvas.push().translate(x, y).rotate(turn), calls).pop()

    return canvas


def assert_same_geometry(actual: Geometry, expected: Geometry) -> None:
    """Asserts that two geometries have the same triangles, and the same points to within rounding."""

    assert actual[2] == expected[2]
    assert len(actual[0]) == len(expected[0])

    for got, wanted in zip(actual[0], expected[0]):
        assert got == pytest.approx(wanted, abs=2e-3)

    for got, wanted in zip(actual[1], expected[1]):
        assert got == pytest.approx(wanted, abs=1e-4)


CONFORMAL_TRANSFORMS = [
    [],
    [("translate", (30, 40)), ("rotate", (25,)), ("scale", (1.5,))],
    [("translate", (90, 5)), ("scale", (-1, 1))],
    [("rotate", (-70,)), ("scale", (2, -2)), ("translate", (-20, 10))],
]


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize("each", [False, True], ids=["one_rotation", "rotation_each"])
@pytest.mark.parametrize(
    "transforms", CONFORMAL_TRANSFORMS, ids=["identity", "turned_and_scaled", "mirrored", "flipped"]
)
def test_stamp_turns_and_moves_the_shapes(transforms: list, each: bool, antialias: float):
    """
    Under a transform that only moves, turns, scales evenly, and mirrors, each stamp is the stamped canvas's
    shapes, as they are made at the origin under that transform, turned by the stamp's rotation and moved to
    its point: the same triangles, and each point where turning and moving puts it. A mirrored canvas turns
    the other way. The expected points are worked out here from the shapes drawn once.
    """

    turns = STAMP_TURNS if each else [35] * len(STAMP_POINTS)

    brush = draw_calls(Canvas((50, 50)))
    c = apply_transforms(Canvas((100, 100), antialias=antialias), transforms)
    g = tessellate(c.stamp(brush, STAMP_POINTS, turns if each else 35))

    once = tessellate(draw_calls(apply_transforms(Canvas((100, 100), antialias=antialias), transforms, linear=True)))
    a, b, tx, d, e, ty = transform_matrix(transforms)
    direction = -1 if a * e - b * d < 0 else 1

    points = []
    triangles = []

    for (x, y), turn in zip(STAMP_POINTS, turns):
        cos = math.cos(math.radians(turn))
        sin = math.sin(math.radians(turn)) * direction
        base = len(points)

        points.extend(
            (cos * px - sin * py + a * x + b * y + tx, sin * px + cos * py + d * x + e * y + ty) for px, py in once[0]
        )
        triangles.extend((i + base, j + base, k + base) for i, j, k in once[2])

    assert_well_formed(g)
    assert g[2] == triangles
    assert len(g[0]) == len(points)

    for got, wanted in zip(g[0], points):
        assert got == pytest.approx(wanted, abs=2e-3)

    # Everything but the texture coordinates, which depend on where a stamp is, and the direction each point
    # moves in as the fringe widens, which turns with the stamp, is as it was drawn.
    fringe = g[3]["a_canvas_fringe"]
    wanted_rows = []

    for turn in turns:
        cos = math.cos(math.radians(turn))
        sin = math.sin(math.radians(turn)) * direction

        for row in once[1]:
            dx, dy = row[fringe : fringe + 2]
            wanted_rows.append(row[2:fringe] + (cos * dx - sin * dy, sin * dx + cos * dy) + row[fringe + 2 :])

    assert len(g[1]) == len(wanted_rows)

    for got_row, wanted_row in zip(g[1], wanted_rows):
        assert got_row[2:] == pytest.approx(wanted_row, abs=1e-5)


UNEVEN_TRANSFORMS = [
    [("scale", (2, 0.5))],
    [("translate", (10, 20)), ("rotate", (30,)), ("scale", (0.5, 1.5))],
]


@pytest.mark.parametrize("antialias", [0, 1], ids=["aliased", "antialiased"])
@pytest.mark.parametrize(
    "turns",
    [35, [10, 10, 40, 40], [10, 40, 10, 40], [0, 35, -120, 250]],
    ids=["one_rotation", "repeated_together", "repeated_apart", "all_different"],
)
@pytest.mark.parametrize("transforms", UNEVEN_TRANSFORMS, ids=["stretched", "turned_and_stretched"])
def test_stamp_under_an_uneven_scale(transforms: list, turns: object, antialias: float):
    """
    Under a transform that stretches one direction more than another, a turned shape is a different shape,
    so each stamp is what drawing the shapes at its point with its rotation gives, whether or not the stamp
    before it had the same rotation.
    """

    brush = draw_calls(Canvas((50, 50)))
    c = apply_transforms(Canvas((100, 100), antialias=antialias), transforms)
    g = tessellate(c.stamp(brush, STAMP_POINTS, turns))

    each = turns if isinstance(turns, list) else [turns] * len(STAMP_POINTS)
    expected = drawn_in_place(apply_transforms(Canvas((100, 100), antialias=antialias), transforms), STAMP_POINTS, each)

    assert_well_formed(g)
    assert_same_geometry(g, tessellate(expected))


@pytest.mark.parametrize(
    "transforms", CONFORMAL_TRANSFORMS + UNEVEN_TRANSFORMS, ids=["identity", "turned_and_scaled", "mirrored", "flipped", "stretched", "turned_and_stretched"]
)  # fmt: skip
def test_stamp_covers_what_drawing_in_place_covers(transforms: list):
    """
    Whatever the transform, stamps cover the area, and reach the edges, that drawing the same shapes at each
    point does.
    """

    brush = draw_calls(Canvas((50, 50)))
    g = tessellate(apply_transforms(Canvas((100, 100)), transforms).stamp(brush, STAMP_POINTS, STAMP_TURNS))
    expected = tessellate(drawn_in_place(apply_transforms(Canvas((100, 100)), transforms), STAMP_POINTS, STAMP_TURNS))

    assert covered_area(g) == pytest.approx(covered_area(expected), rel=1e-3)
    assert bounds(g) == pytest.approx(bounds(expected), abs=0.05)


@pytest.mark.parametrize("mode", ["shape", "stroke", "explicit"])
def test_stamp_keeps_texture_coordinates_of_shapes(mode: str):
    """
    Texture coordinates that come from a shape, from the length of a line, or from the caller are part of
    what was drawn, so every stamp has the ones the shapes were drawn with.
    """

    calls = [
        ("circle", ((0, 0), 12), {"tex": (0.2, 0.3, 0.8, 0.9)}),
        ("rect", (-9, -4, 15, 10), {"fill": False, "width": 3, "tex": (0.5, 0.0, 1.0, 0.4)}),
    ]

    brush = draw_calls(Canvas((50, 50), tex_coords=mode), calls)
    g = tessellate(Canvas((200, 100)).stamp(brush, [(20, 30), (150, 60)], [0, 90]))
    once = attribute(tessellate(draw_calls(Canvas((200, 100), tex_coords=mode), calls)), "a_tex_coord", 2)

    assert len(set(once)) > 4
    assert attribute(g, "a_tex_coord", 2) == once * 2


def test_stamp_takes_canvas_texture_coordinates_from_where_it_is():
    """
    With Canvas.CANVAS, a point's texture coordinates are its position on the canvas, so each stamp has those
    of the place it was stamped at on the canvas it was stamped on, whatever the size of the stamped canvas.
    Shapes drawn another way in the same stamped canvas keep theirs.
    """

    brush = Canvas((50, 50)).circle((0, 0), 12).circle((0, 0), 6, tex_coords=Canvas.SHAPE)
    g = tessellate(Canvas((200, 100)).scale(2, 0.5).stamp(brush, [(20, 30), (70, 160)], [0, 90]))

    half = len(g[0]) // 2
    first = len(tessellate(Canvas((200, 100)).scale(2, 0.5).circle((0, 0), 12))[0])
    tex = attribute(g, "a_tex_coord", 2)

    for start in (0, half):
        for (x, y), (u, v) in zip(g[0][start : start + first], tex[start : start + first]):
            assert (u, v) == pytest.approx((x / 200, y / 100), abs=1e-5)

    assert tex[:first] != tex[half : half + first]
    assert tex[first:half] == tex[half + first :]
    assert all(0.0 <= u <= 1.0 and 0.0 <= v <= 1.0 for u, v in tex[first:half])


def test_stamp_attributes_replace_those_given():
    """
    An attribute given to stamp replaces that attribute on every point of each stamp, with one value for all
    or one for each point. Attributes that are not given, and the coverage, stay as the shapes were drawn.
    """

    declared = {"a_level": 0.5, "a_pair": (0.0, 0.0)}

    brush = Canvas((50, 50), **declared)
    brush.circle((0, 0), 12, a_color="#f00", a_level=0.25, a_pair=(1, 2))
    brush.rect(-5, -5, 10, 10, a_color="#00f", a_pair=(3, 4))

    once = tessellate(Canvas((100, 100), **declared).stamp(brush, [(0, 0)]))
    colors = attribute(once, "a_color", 4)
    levels = attribute(once, "a_level")
    pairs = attribute(once, "a_pair", 2)
    coverage = attribute(once, "a_canvas_coverage")
    count = len(once[0])

    assert len(set(colors)) == 2 and len(set(levels)) == 2 and len(set(pairs)) == 2 and len(set(coverage)) > 1

    plain = tessellate(Canvas((100, 100), **declared).stamp(brush, [(20, 30), (60, 70)]))

    assert attribute(plain, "a_color", 4) == colors * 2
    assert attribute(plain, "a_pair", 2) == pairs * 2

    each = tessellate(Canvas((100, 100), **declared).stamp(brush, [(20, 30), (60, 70)], a_pair=[(5, 6), (7, 8)]))

    assert attribute(each, "a_pair", 2) == [(5, 6)] * count + [(7, 8)] * count
    assert attribute(each, "a_color", 4) == colors * 2
    assert attribute(each, "a_level") == levels * 2
    assert attribute(each, "a_canvas_coverage") == coverage * 2

    single = tessellate(
        Canvas((100, 100), **declared).stamp(brush, [(20, 30), (60, 70)], a_color="#0f08", a_level=[1, 2])
    )

    assert attribute(single, "a_color", 4) == [pytest.approx((0, 136 / 255, 0, 136 / 255))] * (2 * count)
    assert attribute(single, "a_level") == [(1,)] * count + [(2,)] * count
    assert attribute(single, "a_pair", 2) == pairs * 2
    assert attribute(single, "a_canvas_coverage") == coverage * 2


def test_stamp_with_attributes_declared_in_another_order():
    """
    A canvas can be stamped on one that declares the same attributes in a different order, and each
    attribute keeps its own values.
    """

    brush = Canvas((50, 50), a_level=0.5, a_pair=(0.0, 0.0)).triangles(
        [(0, 0), (1, 0), (0, 1)], a_level=3, a_pair=(4, 5)
    )
    g = tessellate(Canvas((100, 100), a_pair=(0.0, 0.0), a_level=0.5).stamp(brush, [(10, 10)]))

    assert attribute(g, "a_level") == [(3,)] * 3
    assert attribute(g, "a_pair", 2) == [(4, 5)] * 3


def stamp_target() -> Canvas:
    """Returns a canvas with a transform and one triangle, to check that a failed stamp changes nothing."""

    return plain_canvas().translate(1, 1).triangles([(0, 0), (1, 0), (0, 1)])


@pytest.mark.parametrize(
    "limit, calls, points, fits",
    [
        (4, [("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": [0, 1, 2] * 4})], 1, 0),
        (8, [("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": [0, 1, 2] * 3})], 3, 2),
        (4, [("triangles", ([(0, 0), (1, 0), (0, 1)] * 2,), {"indices": []})], 1, 0),
        (4, [("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": []})], 2, 1),
        (4, [("triangles", ([(0, 0), (1, 0), (0, 1)],), {"indices": [0, 1, 2] * 5})], 1, 0),
    ],
    ids=["triangles_at_first_stamp", "triangles_at_a_later_stamp", "points_at_first_stamp", "points_at_a_later_stamp", "inside_the_shapes"],
)  # fmt: skip
def test_stamp_reaching_a_limit_draws_nothing(mocker, limit: int, calls: list, points: int, fits: int):
    """
    A stamp call that would take the canvas past its limit of `limit` triangles, or twice as many points,
    raises and leaves the canvas as it was, wherever in the call the limit is reached: in the first stamp, in
    a later one, or while the shapes to stamp are being made. Each case reaches only the limit it is named
    for. Points that no triangle uses count. The most stamps that fit can then be made.
    """

    # The shapes are drawn before the limit is lowered, as some are over it by themselves. A stamp is held to
    # the limit of the canvas it is made on.
    brush = draw_calls(plain_canvas(), calls)
    one = tessellate(brush)

    mocker.patch.object(canvas_module, "MAX_TRIANGLES", limit)

    c = stamp_target()
    before = tessellate(c)

    with pytest.raises(Exception, match="too many points"):
        c.stamp(brush, [(i, i) for i in range(points)])

    assert_unchanged(c, before)

    g = tessellate(c.stamp(brush, [(i, i) for i in range(fits)]))

    assert g[0][:3] == before[0]
    assert len(g[0]) == 3 + fits * len(one[0])
    assert len(g[2]) == 1 + fits * len(one[2])
    assert tessellate(c, replay=True) == g


@pytest.mark.parametrize("allocation", range(1, 9))
def test_stamp_allocation_failure_draws_nothing(mocker, allocation: int):
    """
    A stamp call grows four buffers while the shapes are made, and three of the canvas's own when the stamps
    don't fit in them, as these 22 stamps of three points and three triangles don't. If any of those seven
    can't be grown, the call raises MemoryError and the canvas is as it was. There is no eighth to fail.
    """

    brush = plain_canvas().triangles([(0, 0), (1, 0), (0, 1)], indices=[0, 1, 2] * 3)
    points = [(i, i) for i in range(22)]
    c = stamp_target()
    before = tessellate(c)

    mocker.patch.object(canvas_module, "_fail_allocation_at", allocation)

    if allocation == 8:
        c.stamp(brush, points)

        assert canvas_module._fail_allocation_at == 1
        assert len(tessellate(c)[2]) == 67

        return

    with pytest.raises(MemoryError):
        c.stamp(brush, points)

    assert canvas_module._fail_allocation_at is None
    assert_unchanged(c, before)

    assert len(tessellate(c.stamp(brush, points))[2]) == 67


def test_stamp_on_a_displayed_canvas():
    """
    A canvas that has been displayed can't be stamped on, and says so even when the other arguments are wrong
    as well.
    """

    c = stamp_target()
    build(c)
    before = tessellate(c)

    with pytest.raises(Exception, match="can no longer be changed"):
        c.stamp(None, [(0, 0)], rotation="around")

    with pytest.raises(Exception, match="can no longer be changed"):
        c.stamp(plain_canvas().circle((0, 0), 5), [(0, 0)])

    assert tessellate(c) == before


def stamped_canvas() -> Canvas:
    """Returns a canvas that has been stamped on."""

    return plain_canvas().stamp(plain_canvas().circle((0, 0), 5), [(10, 10)])


@pytest.mark.parametrize(
    "make",
    [
        lambda: None,
        lambda: "brush",
        lambda: [("circle", 1)],
        lambda: plain_canvas(a_level=1.0).circle((0, 0), 5),
        lambda: plain_canvas(a_color="#f00").circle((0, 0), 5),
        stamped_canvas,
    ],
    ids=["none", "string", "list", "more_attributes", "another_default", "stamped_on"],
)
def test_stamp_rejects_what_it_cannot_stamp(make: Callable[[], object]):
    """
    Only a canvas can be stamped, and only one that declares the attributes of the canvas it is stamped on,
    with the same defaults, and that has not been stamped on. Anything else raises and draws nothing.
    """

    c = stamp_target()
    before = tessellate(c)

    with pytest.raises(ValueError):
        c.stamp(make(), [(5, 5)])

    # It is refused for what it is, even when there is nowhere to stamp it.
    with pytest.raises(ValueError):
        c.stamp(make(), [])

    assert_unchanged(c, before)


def test_stamp_needs_the_same_kind_of_attribute():
    """
    An attribute with the same name and a different type is a different attribute, even when the two have
    the same default, as a number and True do.
    """

    c = plain_canvas(a_level=1.0)

    with pytest.raises(ValueError):
        c.stamp(plain_canvas(a_level=True).circle((0, 0), 5), [(5, 5)])

    with pytest.raises(ValueError):
        c.stamp(plain_canvas(a_level=(1.0, 1.0)).circle((0, 0), 5), [(5, 5)])

    assert_unchanged(c, tessellate(plain_canvas(a_level=1.0)))


@pytest.mark.parametrize(
    "points, kwargs, exception",
    [
        ([(5, 5), (9, 9)], {"rotation": [10]}, ValueError),
        ([(5, 5), (9, 9)], {"rotation": [10, 20, 30]}, ValueError),
        ([(5, 5)], {"rotation": []}, ValueError),
        ([(5, 5)], {"rotation": "10"}, TypeError),
        ([(5, 5)], {"rotation": math.inf}, ValueError),
        ([(5, 5), (9, 9)], {"rotation": [10, math.nan]}, ValueError),
        ([(5, 5), (9, 9)], {"a_color": ["#fff"]}, ValueError),
        ([(5, 5)], {"a_missing": 1.0}, ValueError),
        ([(5, 5)], {"a_tex_coord": (0, 0)}, ValueError),
        ([(5, 5)], {"tex_coords": "shape"}, TypeError),
        ([(5, math.inf)], {}, ValueError),
        ([(2e9, 5)], {}, ValueError),
        ([(5,)], {}, ValueError),
        ([5], {}, ValueError),
        (5, {}, TypeError),
    ],
    ids=[
        "one_rotation_in_a_list", "too_many_rotations", "no_rotations", "rotation_string", "infinite_rotation",
        "nan_rotation", "too_few_colors", "undeclared", "reserved", "not_an_argument", "infinite_point",
        "huge_point", "short_point", "number_for_a_point", "number_for_points",
    ],
)  # fmt: skip
def test_invalid_stamp_calls_change_nothing(points: object, kwargs: dict, exception: type[Exception]):
    """
    A stamp call with an argument that can't be used raises, draws nothing, and is not recorded. A sequence
    of rotations must have one for each point, even when it holds a single rotation.
    """

    c = stamp_target()
    before = tessellate(c)

    with pytest.raises(exception):
        c.stamp(plain_canvas().circle((0, 0), 5), points, **kwargs)

    assert_unchanged(c, before)


@pytest.mark.parametrize("scale", [(2,), (2, 0.5)], ids=["even", "uneven"])
@pytest.mark.parametrize(
    "points", [[(6e8, 0)], [(6e8, 0), (1, 1)], [(1, 1), (6e8, 0)], [(1, -9e8)]], ids=["only", "first", "later", "down"]
)
def test_stamp_past_the_transform_limit(points: list, scale: tuple):
    """
    A stamp at a point the canvas's transform moves past 1e9 is refused as moving the origin there would be,
    whichever stamp of the call it is, and nothing is drawn.
    """

    scale = (2, 2) if points[0][1] < 0 and len(scale) == 1 else scale
    scale = (0.5, 2) if points[0][1] < 0 and scale == (2, 0.5) else scale

    c = stamp_target().scale(*scale)
    before = tessellate(c)

    with pytest.raises(ValueError, match="transform"):
        c.stamp(plain_canvas().circle((0, 0), 5), points)

    assert_unchanged(c, before)

    with pytest.raises(ValueError, match="transform"):
        c.translate(*points[-1] if points[-1][0] != 1 else points[0])


def with_operations(operations: list) -> Canvas:
    """Returns a canvas as loaded from a save in which its recorded operations were `operations`."""

    state = plain_canvas().__getstate__()
    state["_ops"] = operations

    rv = Canvas.__new__(Canvas)
    rv.__setstate__(state)

    return loads(dumps(rv))


CIRCLE_OPS = tuple(plain_canvas().circle((0, 0), 5).__getstate__()["_ops"])
DOUBLES = array.array


@pytest.mark.parametrize(
    "operation, exception",
    [
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [0])), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [0]), (), None), ValueError),
        (("stamp", 1, list(CIRCLE_OPS), DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()), TypeError),
        (("stamp", 1, CIRCLE_OPS, [5, 5], DOUBLES("d", [0]), ()), TypeError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5, 9]), DOUBLES("d", [0]), ()), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, math.inf]), DOUBLES("d", [0]), ()), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5, 9, 9, 3, 3]), DOUBLES("d", [0, 10]), ()), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", []), ()), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [math.nan]), ()), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), [0], ()), TypeError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [0]), []), TypeError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [0]), (("a_missing", False, DOUBLES("d", [1])),)), ValueError),
        (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5, 9, 9]), DOUBLES("d", [0]), (("a_color", True, DOUBLES("d", [1, 1, 1, 1])),)), ValueError),
        (("stamp", 1, (("stamp", 1, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()),), DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()), ValueError),
        (("stamp", 1, (("circle", 1),), DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()), ValueError),
        (("stamp", 1, ("circle",), DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()), ValueError),
        (("stamp", 1, (("pop", 1),), DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()), ValueError),
        (("stamp", 2, CIRCLE_OPS, DOUBLES("d", [5, 5]), DOUBLES("d", [0]), ()), ValueError),
    ],
    ids=[
        "too_short", "too_long", "operations_in_a_list", "points_in_a_list", "odd_points", "infinite_point",
        "two_rotations_for_three", "no_rotations", "nan_rotation", "rotations_in_a_list", "attributes_in_a_list",
        "undeclared", "too_few_values", "stamp_in_a_stamp", "unknown_operation", "operation_not_a_tuple",
        "pop_without_push", "newer_version",
    ],
)  # fmt: skip
def test_damaged_stamp_operations_are_rejected(operation: tuple, exception: type[Exception]):
    """
    A recorded stamp that the stamp method could not have made, as from a damaged save, is rejected when the
    canvas is built or drawn to, like every other operation. That includes a stamp inside a stamp, and shapes
    that undo a push made by the canvas they are stamped on, which they can't reach.
    """

    loaded = with_operations([("push", 1), operation])

    with pytest.raises(exception):
        tessellate(loaded, replay=True)

    with pytest.raises(exception):
        build(loaded)


def test_stamp_with_no_points_does_not_look_at_its_shapes():
    """
    The operations inside a stamp are only looked at when they are drawn, so a stamp at no points draws
    nothing whatever they are, and the same operations with a point are rejected.
    """

    nowhere = ("stamp", 1, (("circle", 1),), array.array("d"), array.array("d", [0]), ())
    somewhere = ("stamp", 1, (("circle", 1),), array.array("d", [5, 5]), array.array("d", [0]), ())

    assert tessellate(with_operations([nowhere]), replay=True)[:3] == ([], [], [])

    with pytest.raises(ValueError):
        tessellate(with_operations([somewhere]), replay=True)


def test_stamp_is_what_the_canvas_drew_when_stamped():
    """
    A stamp is what the stamped canvas drew when stamp was called. Drawing on that canvas afterwards, which
    stamping still allows, or displaying it, changes nothing that was stamped, and a canvas that has been
    displayed can be stamped. A canvas can be stamped on itself.
    """

    brush = plain_canvas().circle((0, 0), 5)
    one = len(tessellate(brush)[0])

    c = plain_canvas().stamp(brush, [(10, 10), (30, 30)])
    before = tessellate(c)

    assert len(before[0]) == 2 * one

    more = len(tessellate(brush.rect(0, 0, 50, 50))[0])

    assert more > one
    assert_unchanged(c, before)

    build(brush)

    assert_unchanged(c, before)
    assert len(tessellate(plain_canvas().stamp(brush, [(10, 10)]))[0]) == more

    itself = plain_canvas().circle((20, 20), 5)
    g = tessellate(itself.stamp(itself, [(40, 0), (0, 40)]))

    assert len(g[0]) == 3 * one
    assert bounds(g)[0::2] == pytest.approx((15, 65), abs=1e-3)
    assert tessellate(itself, replay=True) == g


def test_stamp_keeps_transforms_to_itself():
    """
    The transform calls that were made on a stamped canvas, and what it pushed, stay in the stamp: the next
    call on the canvas that was stamped on draws where it would have, a later pop returns to what that canvas
    pushed, and a stamp can be made when that canvas has pushed as often as it may.
    """

    brush = plain_canvas().translate(50, 50).push().scale(3).circle((0, 0), 2).push()

    c = plain_canvas().translate(5, 5).push().translate(10, 10)
    c.stamp(brush, [(0, 0)]).triangles([(0, 0), (1, 0), (0, 1)])

    assert tessellate(c)[0][-3:] == [(15, 15), (16, 15), (15, 16)]
    assert bounds(tessellate(c))[2] == pytest.approx(71, abs=1e-3)

    c.pop().triangles([(0, 0), (1, 0), (0, 1)])

    assert tessellate(c)[0][-3:] == [(5, 5), (6, 5), (5, 6)]

    with pytest.raises(ValueError):
        c.pop()

    deep = plain_canvas()

    for _ in range(64):
        deep.push()

    assert len(tessellate(deep.stamp(brush, [(0, 0)]))[2]) == len(
        tessellate(plain_canvas().scale(3).circle((0, 0), 2))[2]
    )

    for _ in range(64):
        deep.pop()


@pytest.mark.parametrize(
    "transforms", [CONFORMAL_TRANSFORMS[1], UNEVEN_TRANSFORMS[1]], ids=["turned_and_scaled", "turned_and_stretched"]
)
def test_stamp_is_replayed_the_same(transforms: list):
    """
    A stamped canvas has the same number of points and the same triangles at every scale it is drawn at, and
    one that is copied, or saved and loaded, draws what the original does.
    """

    brush = draw_calls(Canvas((50, 50)))
    c = apply_transforms(Canvas((100, 100)), transforms).stamp(
        brush, STAMP_POINTS, STAMP_TURNS, a_color=["#f00", "#0f0", "#00f", "#fff"]
    )
    g = tessellate(c)

    assert tessellate(c, replay=True) == g
    assert tessellate(c.copy()) == g
    assert tessellate(loads(dumps(c)), replay=True) == g

    for scale in (0.5, 3.0):
        scaled = tessellate(c, replay=True, scale=scale)

        assert scaled[2] == g[2]
        assert len(scaled[0]) == len(g[0])
        assert scaled[0] != g[0]


def test_stamp_of_nothing():
    """
    Stamping a canvas nothing was drawn on, or stamping at no points, draws nothing, and the next call draws
    as usual. Points that no triangle uses are stamped like any others.
    """

    c = plain_canvas().stamp(plain_canvas(), [(10, 10), (20, 20)]).stamp(plain_canvas().circle((0, 0), 5), [])

    assert tessellate(c)[:3] == ([], [], [])
    assert tessellate(c.triangles([(0, 0), (1, 0), (0, 1)]))[0] == [(0, 0), (1, 0), (0, 1)]
    assert tessellate(c, replay=True) == tessellate(c)

    unused = plain_canvas().triangles([(0, 0), (1, 0), (0, 1)], indices=[])
    g = tessellate(plain_canvas().stamp(unused, [(10, 10), (20, 20)]))

    assert g[0] == [(10, 10), (11, 10), (10, 11), (20, 20), (21, 20), (20, 21)]
    assert g[2] == []


################################################################################
# Added displayables
################################################################################


def block(**properties: object) -> Solid:
    """
    Returns a displayable to add to a canvas, with the position properties given.
    """

    return Solid("#fff", **properties)


@pytest.fixture
def default_style(mocker) -> None:
    """
    Defines the default style, which a displayable's position properties are read through, and which is
    normally created by renpy/common/00style.rpy, a file the pytest engine doesn't run.
    """

    mocker.patch.dict(renpy.style.styles, {("default",): renpy.style.Style(None, {})})


class Label(Solid):
    """
    Stands in for Text, which can only be created in a running game, where it needs an execution context,
    the preferences, and the loaded translations. It keeps what it was created from.
    """

    def __init__(self, text: str, **properties: object) -> None:
        super().__init__("#fff", **{k: v for k, v in properties.items() if k != "size"})

        self.text = text
        self.properties = properties


@pytest.fixture
def label_text(mocker) -> None:
    """
    Makes the text method of a canvas create a Label where it would create a Text. That real text is drawn
    is checked by the runtime testcases.
    """

    mocker.patch.object(renpy.text.text, "Text", Label)


def test_add_places_the_point_with_the_current_transform():
    """
    The point a displayable is added at is moved by the transform that is current when it is added, as the
    points of a shape are, and transforms made afterwards do not move it. The rotation is clockwise, so
    (10, 0) turned by 90 degrees is (0, 10), which is then doubled and translated.
    """

    c = Canvas((100, 100)).translate(10, 20).scale(2)
    c.add(block(), (5, 5))
    c.push().rotate(90).add(block(), (10, 0)).pop()
    c.add(block(), (0, 1))
    c.translate(50, 50)

    assert [entry[1] for entry in placed(c)] == [
        pytest.approx((20, 30)),
        pytest.approx((10, 40)),
        pytest.approx((10, 22)),
    ]


@pytest.mark.parametrize(
    "properties, pos, anchor, expected",
    [
        ({}, (50, 50), (0.5, 0.5), (40, 45)),
        ({"xanchor": 1.0, "yanchor": 1.0}, (50, 50), None, (30, 40)),
        ({"xpos": 0.5, "ypos": 10}, None, (0, 1.0), (50, 0)),
        ({"xalign": 0.5, "yalign": 1.0}, None, None, (40, 90)),
        ({"xalign": 0.5, "yalign": 1.0}, (50, 50), None, (40, 40)),
        ({"xalign": 0.5, "yalign": 1.0}, (50, 50), (0, 0), (50, 50)),
        ({}, (50, 50), (5, 2), (45, 48)),
        ({}, (50, 50), (renpy.display.position.position(-4, 1.0), 0.5), (34, 45)),
        ({"xoffset": 3, "yoffset": -4}, (50, 50), (0.5, 0.5), (43, 41)),
        ({"xoffset": 3, "yoffset": -4}, None, None, (3, -4)),
        ({}, (0.5, 0.25), None, (0.5, 0.25)),
    ],
    ids=[
        "pos-and-anchor",
        "pos-with-own-anchor",
        "anchor-with-own-pos",
        "own-alignment",
        "pos-replaces-own-pos-only",
        "both-replace-alignment",
        "anchor-in-pixels",
        "anchor-pixels-and-fraction",
        "offset-applies-to-given-pos",
        "offset-applies-to-own-pos",
        "pos-is-pixels-even-when-a-float",
    ],
)
def test_add_lays_out_with_what_is_given_and_the_displayables_own(
    default_style: None, properties: dict, pos: tuple | None, anchor: tuple | None, expected: tuple
):
    """
    A displayable 20 by 10 added to a canvas 100 by 100 is laid out as Ren'Py lays out any displayable in
    an area that size, with a `pos` that is given replacing its position, and an `anchor` that is given
    replacing its anchor. What is not given comes from the displayable's own properties, and its offsets
    always apply. A given `pos` is a point on the canvas, never a fraction of its size.
    """

    d = block(**properties)
    c = Canvas((100, 100)).add(d, pos, anchor)

    [(displayable, recorded_pos, recorded_anchor, _rotate, _below)] = placed(c)
    placement = placed_placement(d.get_placement(), recorded_pos, recorded_anchor)

    assert displayable is d
    assert renpy.display.displayable.place(100, 100, 20, 10, placement) == pytest.approx(expected)


def test_text_adds_a_text_displayable(default_style: None, label_text: None):
    """
    The text method adds the displayable it makes from the string and the properties, placed, turned, and ordered by
    the other arguments as add does. Position properties reach that displayable, so they place it when no `pos`
    or `anchor` is given.
    """

    c = Canvas((100, 100)).translate(10, 10)
    c.text("Sales", (5, 5), anchor=(0.5, 0.0), rotate=30, below=True, size=18)
    c.text("Title", xalign=0.5)

    (first, pos, anchor, rotate, below), (second, own_pos, own_anchor, own_rotate, own_below) = placed(c)

    assert isinstance(first, Label) and first.text == "Sales" and first.properties == {"size": 18}
    assert (pos, anchor, rotate, below) == (pytest.approx((15, 15)), (0.5, 0.0), 30.0, True)

    assert isinstance(second, Label) and second.text == "Title"
    assert (own_pos, own_anchor, own_rotate, own_below) == (None, None, 0.0, False)
    assert second.get_placement()[0] == second.get_placement()[2] == 0.5


def test_added_displayables_keep_their_order():
    """
    Displayables are kept in the order they were added, whether they go over or under the shapes, and all
    of them are reported to Ren'Py as children of the canvas, along with its textures.
    """

    first, second, third = block(), block(), block()
    c = Canvas((100, 100)).texture("#fff").add(first, (1, 1)).add(second, (2, 2), below=True).add(third)

    assert [(entry[0], entry[4]) for entry in placed(c)] == [(first, False), (second, True), (third, False)]
    assert c.visit()[1:] == [first, second, third]
    assert c.visit()[0] is c.textures[0].displayable


def test_adding_draws_no_shapes(label_text: None):
    """Adding a displayable leaves the mesh of the canvas, and the current transform, as they were."""

    c = zigzag(Canvas((100, 100)).translate(10, 10))
    before = tessellate(c)

    c.add(block(), (5, 5)).text("Label", (5, 5))

    assert tessellate(c) == before
    assert tessellate(c.triangles([(0, 0), (1, 0), (0, 1)]))[0][-3:] == [(10, 10), (11, 10), (10, 11)]


def test_add_on_a_displayed_canvas():
    """
    A canvas that has been displayed can't be added to, and says so whatever the other arguments are. A
    copy of it has the displayables that were added, and can be added to without changing the original.
    """

    d = block()
    c = Canvas((100, 100)).add(d, (5, 5))
    build(c)

    with pytest.raises(Exception, match="can no longer be changed"):
        c.add(None, "nowhere")

    with pytest.raises(Exception, match="can no longer be changed"):
        c.text(None, "nowhere", size="large")

    copied = c.copy().add(block(), (6, 6))

    assert [entry[0] for entry in placed(c)] == [d]
    assert [entry[1] for entry in placed(copied)] == [(5, 5), (6, 6)]
    assert placed(copied)[0][0] is d


def test_added_displayables_survive_pickling(default_style: None):
    """A pickled canvas comes back with the displayables that were added, placed as they were."""

    c = Canvas((100, 100)).translate(10, 10)
    c.add(block(xoffset=7), (5, 5), anchor=(0.5, 2), rotate=45, below=True).add(block())

    (solid, pos, anchor, rotate, below), (other, *rest) = placed(loads(dumps(c)))

    assert isinstance(solid, Solid) and solid.get_placement()[4] == 7
    assert (pos, anchor, rotate, below) == ((15, 15), (0.5, 2), 45.0, True)
    assert isinstance(anchor[0], float) and isinstance(anchor[1], int)
    assert isinstance(other, Solid) and rest == [None, None, 0.0, False]


def test_added_displayables_follow_the_store():
    """
    When an added displayable depends on the store, the canvas is copied for the current store with that
    displayable replaced and placed as before. A canvas whose displayables don't is returned as it is.
    """

    c = Canvas((100, 100)).add(block(), (1, 1)).add(DynamicImage("[image]"), (5, 5), anchor=(0.5, 0.5), rotate=90)
    build(c)

    copied = c._in_current_store()

    assert copied is not c
    assert placed(copied)[0] == placed(c)[0]
    assert placed(copied)[1][0] is not placed(c)[1][0]
    assert placed(copied)[1][1:] == placed(c)[1][1:] == ((5, 5), (0.5, 0.5), 90.0, False)

    static = Canvas((100, 100)).add(block(), (1, 1))

    assert static._in_current_store() is static


class Stateful(Solid):
    """
    A displayable that asks to be duplicated where it is used, as displayables that keep state while they
    are shown do, and that records the style prefix it is given and can take the focus.
    """

    _duplicatable = True
    focusable = True
    prefix: str | None = None

    def _duplicate(self, args: object) -> Stateful:
        return self._copy(args)

    def set_style_prefix(self, prefix: str, root: bool) -> None:
        self.prefix = prefix


def test_displaying_duplicates_added_displayables_that_keep_state():
    """
    A displayable that asks to be duplicated is copied when the canvas it was added to is displayed, so
    that two canvases it is added to, and the caller, each have their own, placed as the original was.
    One that does not ask is kept as it is.
    """

    d = Stateful("#fff")
    plain = block()

    canvases = [Canvas((100, 100)).add(d, (1, 1), anchor=(0.5, 0.5)).add(plain) for _ in range(2)]

    for c in canvases:
        build(c)

    (first, *first_placement), (first_plain, *_rest) = placed(canvases[0])
    second = placed(canvases[1])[0][0]

    assert isinstance(first, Stateful) and isinstance(second, Stateful)
    assert first is not d and second is not d and first is not second
    assert first_placement == [(1, 1), (0.5, 0.5), 0.0, False]
    assert first_plain is plain


def test_added_image_is_looked_up_when_displayed(mocker):
    """
    An image added by name is looked up when the canvas is displayed, not when it is added, so a canvas
    can be made before the image is defined, as one made in an init block is.
    """

    c = Canvas((100, 100)).add("canvas test logo", (1, 1))

    logo = block()
    mocker.patch.dict(renpy.display.image.images, {("canvas", "test", "logo"): logo})

    build(c)

    assert placed(c)[0][0].target is logo


def test_textures_are_predicted_without_outside_shaders(mocker):
    """
    A texture of a canvas is drawn without the shaders of what the canvas is in, and an added displayable
    with them. When both are present, prediction queues the texture with no shaders, and gives the outside
    shaders to the added displayable.
    """

    mocker.patch.object(renpy.display.predict, "predicted", set())
    mocker.patch.object(renpy.display.predict, "predicted_displayables", [])
    mocker.patch.object(renpy.display.predict, "pending", [])

    added = block()
    c = Canvas((100, 100)).texture("#fff").add(added, (1, 1))
    texture = c.textures[0].displayable

    seen = {}
    mocker.patch.object(type(texture), "predict_shaders", lambda self, shaders: seen.setdefault(self, shaders))

    renpy.display.predict.pending.append((c, ("example.outside",)))

    for _ in renpy.display.predict.predict_pending():
        pass

    assert seen == {texture: (), added: ("example.outside",)}


def test_added_displayables_get_the_style_prefix_but_not_the_focus(default_style: None):
    """
    Added displayables are given the style prefix of the canvas, as its textures are, so that they change
    with it. They get no events, so they are not found when Ren'Py looks for what can be focused, while a
    focusable displayable used as a texture still is.
    """

    c = Canvas((100, 100)).texture(Stateful("#fff")).add(Stateful("#fff"), (1, 1))
    texture, added = c.textures[0].displayable, placed(c)[0][0]

    c.set_style_prefix("hover_", True)

    assert (texture.prefix, added.prefix) == ("hover_", "hover_")

    found = []
    c.find_focusable(lambda d, name: found.append(d), "name")

    assert found == [texture]


INVALID_ADDS = [
    ((None,), {}, Exception),
    ((True,), {}, ValueError),
    ((block(), (1,)), {}, ValueError),
    ((block(), 5), {}, ValueError),
    ((block(), ("a", 1)), {}, TypeError),
    ((block(), (float("nan"), 0)), {}, ValueError),
    ((block(), (2e9, 0)), {}, ValueError),
    ((block(), (600, 0)), {}, ValueError),
    ((block(),), {"anchor": (1,)}, ValueError),
    ((block(),), {"anchor": 0.5}, ValueError),
    ((block(),), {"anchor": (True, 0)}, TypeError),
    ((block(),), {"anchor": ("a", 0)}, TypeError),
    ((block(),), {"anchor": (float("inf"), 0)}, ValueError),
    ((block(),), {"anchor": (renpy.display.position.position(float("nan"), 0.5), 0)}, ValueError),
    ((block(),), {"anchor": (0.5, renpy.text.text.BASELINE)}, ValueError),
    ((block(),), {"rotate": "x"}, TypeError),
    ((block(),), {"rotate": float("inf")}, ValueError),
    ((block(),), {"below": 1}, TypeError),
]


@pytest.mark.parametrize(
    "args, kwargs, exception",
    INVALID_ADDS,
    ids=[
        "no-displayable",
        "bool-for-displayable",
        "pos-too-short",
        "pos-not-a-pair",
        "pos-not-numbers",
        "pos-not-finite",
        "pos-too-large",
        "pos-too-large-once-transformed",
        "anchor-too-short",
        "anchor-not-a-pair",
        "anchor-bool",
        "anchor-not-numbers",
        "anchor-not-finite",
        "anchor-position-not-finite",
        "anchor-baseline",
        "rotate-not-a-number",
        "rotate-not-finite",
        "below-not-a-bool",
    ],
)
def test_invalid_adds_change_nothing(args: tuple, kwargs: dict, exception: type[Exception]):
    """
    An add with an argument that can't be used raises, and adds nothing, so that the canvas has only what
    was added before, and can still be added to. The canvas is scaled so that 600 is past the limit of 1e9.
    """

    first = block()
    c = Canvas((100, 100)).add(first, (1, 1)).scale(2e6)

    with pytest.raises(exception):
        c.add(*args, **kwargs)

    assert placed(c) == [(first, (1, 1), None, 0.0, False)]
    assert len(placed(c.add(block(), (0, 0)))) == 2


def test_stamp_ignores_added_displayables(label_text: None):
    """
    Stamping a canvas draws its shapes, and not the displayables added to it: the canvas stamped on has
    none, and gets the geometry it would from a brush that nothing was added to.
    """

    brush = draw_calls(Canvas((50, 50)))
    labelled = draw_calls(Canvas((50, 50))).add(block(), (5, 5)).text("Label", (0, 0), below=True)

    c = Canvas((100, 100)).stamp(labelled, [(20, 20), (60, 60)])

    assert placed(c) == []
    assert tessellate(c) == tessellate(Canvas((100, 100)).stamp(brush, [(20, 20), (60, 60)]))
