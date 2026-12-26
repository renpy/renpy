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
The Canvas displayable, which turns 2D vector drawing calls into a single triangle mesh that the model-based
renderer draws with caller-chosen textures, shaders, and per-vertex attributes.

A Canvas records each drawing call as an operation tuple, and a Tessellator turns the operations into
points and triangles. Operations are what is saved; the mesh is rebuilt from them after a load. The mesh does
not depend on how large the canvas is drawn: each vertex says how it moves as the antialiasing fringe widens,
and the renpy.canvas_fringe shader part moves it so that the fringe is a fixed number of pixels wide.
"""

from libc.stdlib cimport realloc, free
from libc.string cimport memcpy, memset
from libc.math cimport hypot, sqrt, cos, sin, acos, atan2, ceil, fabs, isfinite, M_PI, INFINITY

from renpy.gl2.gl2mesh cimport AttributeLayout
from renpy.gl2.gl2mesh2 cimport Mesh2
from renpy.gl2.gl2polygon cimport Point2, Polygon

import array
import math

import renpy

# The most triangles a Canvas may contain. The limit actually used can be lower, as it also depends on the
# number of floats in each vertex. Tests lower this.
MAX_TRIANGLES = 8_000_000

# When not None, the number of allocations (growths of a Tessellator buffer, and allocations of a mesh) until
# one fails as if the system were out of memory. 1 fails the next one. Used by tests.
_fail_allocation_at = None

# The largest magnitude of a number given to a Canvas. This keeps transformed coordinates finite once they
# are stored as 32-bit floats.
cdef double LIMIT = 1e9

# The smallest width or height of a canvas. This keeps texture coordinates, which are positions divided by the
# size, finite as 32-bit floats.
cdef double MIN_SIZE = 1e-9

# The room of a vertex of a body that never fades, and of the fringe outside it. It is stored as a 32-bit
# float.
cdef double BIG = 1e30

# The most declared attributes, not counting a_color.
cdef int MAX_ATTRIBUTES = 12

# The deepest the transform stack may be.
cdef int MAX_STACK = 64

# The miter limit of shapes that do not take one.
cdef double DEFAULT_MITER_LIMIT = 4.0

# The longest a fringe miter may be, as a multiple of half the fringe width.
cdef double FRINGE_MITER_LIMIT = 4.0

# An outline is flat, with no area, when none of its points is further than this fraction of its length from
# the line through its two furthest points. Rounding leaves the points of a flat outline about 1e-16 of it off.
cdef double FLAT = 1e-12

# The edges of a convex outline that it shares with another outline: the edge that ends at its last point, and
# the edge that starts there.
cdef int SHARED_IN = 1
cdef int SHARED_OUT = 2

# Points of a convex outline are at the same place when the square of the distance between them is no more
# than this fraction of the square of the outline's extent.
cdef double NEARNESS = 1e-18

# The number of times the search for how far a thin shape can be shrunk halves its range.
cdef int INSET_STEPS = 24

# How closely the distance at which a convex outline's body disappears is found, as a fraction of it.
cdef double ROOM_PRECISION = 1e-4

# How far the columns of a transform may be from perpendicular and equally long, as a fraction of their squared
# length, for a stamp to treat it as a transform that only rotates, scales evenly, and reflects.
cdef double CONFORMAL = 1e-9

cdef enum:
    TEX_CANVAS
    TEX_SHAPE
    TEX_STROKE
    TEX_EXPLICIT

cdef enum:
    CAP_BUTT
    CAP_SQUARE
    CAP_ROUND

cdef enum:
    JOIN_MITER
    JOIN_BEVEL
    JOIN_ROUND

cdef enum:
    CLOSE_OPEN
    CLOSE_PIE
    CLOSE_CHORD

# Maps from the strings used in the public interface and in recorded operations to the enums above.
cdef dict TEX_MODES = {"canvas": TEX_CANVAS, "shape": TEX_SHAPE, "stroke": TEX_STROKE, "explicit": TEX_EXPLICIT}
cdef dict CAPS = {"butt": CAP_BUTT, "square": CAP_SQUARE, "round": CAP_ROUND}
cdef dict JOINS = {"miter": JOIN_MITER, "bevel": JOIN_BEVEL, "round": JOIN_ROUND}
cdef dict CLOSES = {"open": CLOSE_OPEN, "pie": CLOSE_PIE, "chord": CLOSE_CHORD}

# The number of fields in each operation that changes the transform.
cdef dict TRANSFORM_OPS = {"translate": 4, "scale": 4, "rotate": 3, "push": 2, "pop": 2}

# The number of floats in each kind of attribute.
cdef dict KIND_LENGTH = {"bool": 1, "float": 1, "vec2": 2, "vec3": 3, "vec4": 4}

# The names of attributes that a Canvas supplies itself.
cdef frozenset RESERVED_ATTRIBUTES = frozenset(["a_position", "a_tex_coord", "a_canvas_fringe", "a_canvas_coverage"])

# The floats before the declared attributes in each vertex: a_tex_coord, a_color, and a_canvas_fringe.
cdef int BUILTIN_STRIDE = 10


################################################################################
# Allocation
################################################################################

cdef bint should_fail_allocation() except -1:
    """
    Counts an allocation against _fail_allocation_at, and returns True if this is the one that fails.
    """

    global _fail_allocation_at

    if _fail_allocation_at is None:
        return False

    if _fail_allocation_at <= 1:
        _fail_allocation_at = None
        return True

    _fail_allocation_at -= 1
    return False


cdef int grow(void **buffer, size_t *capacity, size_t needed, size_t item_size) except -1:
    """
    Grows `buffer`, which holds `capacity` items of `item_size` bytes, to hold at least `needed` items. The
    new pointer and capacity are stored only on success. On failure, MemoryError is raised and the buffer is
    as it was.
    """

    cdef size_t new_capacity = capacity[0] * 2
    cdef void *new_buffer

    if new_capacity < needed:
        new_capacity = needed

    if new_capacity < 64:
        new_capacity = 64

    if should_fail_allocation() or new_capacity > (<size_t> -1) / item_size:
        raise MemoryError("Out of memory while drawing to a Canvas.")

    new_buffer = realloc(buffer[0], new_capacity * item_size)

    if new_buffer == NULL:
        raise MemoryError("Out of memory while drawing to a Canvas.")

    buffer[0] = new_buffer
    capacity[0] = new_capacity

    return 0


################################################################################
# Validation of recorded operations
################################################################################

cdef double check_number(object value, str what) except? -1e300:
    """
    Returns `value` as a double, raising TypeError if it is not a number, and ValueError if it is not finite
    or is over LIMIT in magnitude.
    """

    cdef double rv

    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise TypeError("{} must be a number, not {!r}.".format(what, value))

    try:
        rv = float(value)
    except OverflowError:
        raise ValueError("{} is too large.".format(what))

    if not isfinite(rv) or fabs(rv) > LIMIT:
        raise ValueError("{} must be finite, and at most 1e9 in magnitude.".format(what))

    return rv


cdef double check_non_negative(object value, str what) except? -1e300:
    """
    As check_number, but also raises ValueError for a negative number.
    """

    cdef double rv = check_number(value, what)

    if rv < 0:
        raise ValueError("{} must not be negative.".format(what))

    return rv


cdef bint check_bool(object value, str what) except -1:
    """
    Returns `value`, raising TypeError if it is not a bool.
    """

    if type(value) is not bool:
        raise TypeError("{} must be True or False, not {!r}.".format(what, value))

    return value


cdef int check_constant(dict table, object value, str what) except -1:
    """
    Returns the enum that `table` maps `value` to, raising ValueError if there is none.
    """

    if not isinstance(value, str) or value not in table:
        raise ValueError("{!r} is not a known {}.".format(value, what))

    return table[value]


cdef double[::1] check_doubles(object value, str what, int multiple):
    """
    Returns a view of `value`, which must be an array of doubles with a length that is a multiple of
    `multiple`, all finite and at most LIMIT in magnitude.
    """

    cdef double[::1] rv
    cdef Py_ssize_t i
    cdef double v

    if not isinstance(value, array.array) or value.typecode != "d":
        raise TypeError("{} must be an array of doubles.".format(what))

    rv = value

    if rv.shape[0] % multiple:
        raise ValueError("{} must have {} numbers for each entry.".format(what, multiple))

    for i in range(rv.shape[0]):
        v = rv[i]

        if not isfinite(v) or fabs(v) > LIMIT:
            raise ValueError("{} must be finite, and at most 1e9 in magnitude.".format(what))

    return rv


cdef int check_length(tuple op, Py_ssize_t length) except -1:
    """
    Raises ValueError unless the operation `op` has `length` fields.
    """

    if len(op) != length:
        raise ValueError("The Canvas operation {!r} is not valid.".format(op[0]))

    return 0


cdef int check_tex_rect(object value, double *rect) except -1:
    """
    Stores the four numbers of `value`, the texture coordinates a shape's bounding box maps to, in `rect`.
    """

    cdef int i

    if type(value) is not tuple or len(value) != 4:
        raise ValueError("tex must be (u0, v0, u1, v1), not {!r}.".format(value))

    for i in range(4):
        rect[i] = check_number(value[i], "tex")

    return 0


################################################################################
# Paths
################################################################################

cdef object new_doubles(Py_ssize_t count):
    """
    Returns a new array of `count` doubles, all zero.
    """

    return array.array("d", bytes(8 * count))


cdef class Path:
    """
    The points of one shape, after curves have been flattened, with what each needs to become vertices. A
    path is filled in with untransformed positions, and Tessellator.finish_path then transforms it.
    """

    # The number of points in the outline.
    cdef Py_ssize_t n

    # 1 if a centre point, which is not part of the outline, is stored after the outline's points.
    cdef int extra

    # How texture coordinates are assigned, one of the TEX_ constants.
    cdef int tex_mode

    # The number of attribute floats stored for each point.
    cdef int nvals

    # The positions, two doubles for each point.
    cdef double[::1] pos

    # The texture coordinates used in the SHAPE and EXPLICIT modes, two doubles for each point.
    cdef double[::1] uv

    # The attribute values of each point: a_color, then the declared attributes.
    cdef double[::1] vals

    # True if the first point of the outline, and if the point before its last, has its place in the fringe
    # given here, as an offset from the point, because the edges that decide it are not all in this path.
    cdef bint fringe_given[2]
    cdef double fringe_x[2]
    cdef double fringe_y[2]

    def __init__(self, Py_ssize_t n, int extra, int tex_mode, int nvals, object vals=None):
        """
        `vals`
            If not None, an array that already holds the attribute values of each point.
        """

        self.n = n
        self.extra = extra
        self.tex_mode = tex_mode
        self.nvals = nvals
        self.pos = new_doubles(2 * (n + extra))
        self.uv = new_doubles(2 * (n + extra))
        self.vals = new_doubles(nvals * (n + extra)) if vals is None else vals

    cdef void copy_from(self, Path other, Py_ssize_t source, Py_ssize_t target) noexcept:
        """
        Copies everything about the point at `source` in `other`, which has the same attributes, to `target`.
        """

        cdef int k

        self.pos[2 * target] = other.pos[2 * source]
        self.pos[2 * target + 1] = other.pos[2 * source + 1]
        self.uv[2 * target] = other.uv[2 * source]
        self.uv[2 * target + 1] = other.uv[2 * source + 1]

        for k in range(self.nvals):
            self.vals[target * self.nvals + k] = other.vals[source * other.nvals + k]

    cdef void copy_between(self, Path other, Py_ssize_t source, double t, Py_ssize_t target) noexcept:
        """
        Copies the point at `source` in `other` to `target`, with its position and texture coordinates moved
        the fraction `t` of the way to those of the next point in `other`.
        """

        cdef int k

        # At the next point exactly, rather than as near to it as adding the difference comes.
        if t == 1:
            self.copy_from(other, source + 1, target)
            return

        self.copy_from(other, source, target)

        for k in range(2):
            self.pos[2 * target + k] += t * (other.pos[2 * source + 2 + k] - other.pos[2 * source + k])
            self.uv[2 * target + k] += t * (other.uv[2 * source + 2 + k] - other.uv[2 * source + k])

    cdef void copy_point(self, Py_ssize_t source, Py_ssize_t target) noexcept:
        """
        Copies everything about the point at `source` to `target`.
        """

        self.copy_from(self, source, target)

    cdef void remove_duplicates(self, bint closed, double nearness=0.0) noexcept:
        """
        Removes each point that is at the same position as the point before it, and, when `closed`, a last
        point that is at the position of the first. The first point of a run is the one kept.

        `nearness`
            Points are at the same position when the square of the distance between them is no more than
            this.
        """

        cdef Py_ssize_t i
        cdef Py_ssize_t count = 0

        for i in range(self.n):
            if count and (self.pos[2 * i] - self.pos[2 * count - 2]) ** 2 + (self.pos[2 * i + 1] - self.pos[2 * count - 1]) ** 2 <= nearness:
                continue

            if i != count:
                self.copy_point(i, count)

            count += 1

        if closed and count > 1 and (self.pos[2 * count - 2] - self.pos[0]) ** 2 + (self.pos[2 * count - 1] - self.pos[1]) ** 2 <= nearness:
            count -= 1

        if self.extra and count != self.n:
            self.copy_point(self.n, count)

        self.n = count

    cdef void set_vals(self, Py_ssize_t target, double[::1] rows, Py_ssize_t a, Py_ssize_t b, double t) noexcept:
        """
        Sets the attribute values of the point at `target` to those of row `a` of `rows`, moved the
        fraction `t` of the way to those of row `b`.
        """

        cdef int k
        cdef double va

        for k in range(self.nvals):
            va = rows[a * self.nvals + k]
            self.vals[target * self.nvals + k] = va + (rows[b * self.nvals + k] - va) * t


    cdef void set_bilinear(self, Py_ssize_t target, double[::1] rows, double fx, double fy) noexcept:
        """
        Sets the attribute values of the point at `target` from the four rows of `rows`, which are the values
        at the top left, top right, bottom right, and bottom left of a rectangle, for the point the fraction
        `fx` across it and `fy` down it.
        """

        cdef int k
        cdef int nvals = self.nvals
        cdef double top, bottom

        for k in range(nvals):
            top = rows[k] + (rows[nvals + k] - rows[k]) * fx
            bottom = rows[3 * nvals + k] + (rows[2 * nvals + k] - rows[3 * nvals + k]) * fx
            self.vals[target * nvals + k] = top + (bottom - top) * fy


cdef struct Stroke:
    # The nominal offsets of the rails, the lines of vertices that run along a stroke, from its centre line.
    # Rails before the middle are on the negative side.
    double offset[4]

    # The number of rails: 4 when antialiasing, otherwise 2.
    int rails

    # Half the width of the stroke, and the nominal half-widths of the fully covered body and of the stroke
    # with its fringe.
    double half
    double body
    double outer

    # The parameters the stroke was requested with.
    double width
    int join
    double miter_limit


cdef int turn_segments(double radius, double tolerance) noexcept:
    """
    Returns the number of segments used to draw a full turn of an arc of `radius`.
    """

    cdef double rv = 8

    if tolerance < radius:
        rv = ceil(M_PI / acos(1.0 - tolerance / radius))

    if not rv >= 8:
        return 8

    if rv > 1024:
        return 1024

    return <int> rv


cdef int arc_segments(double radius, double angle, double tolerance) noexcept:
    """
    Returns the number of segments used to draw `angle` radians of an arc of `radius`.
    """

    cdef double rv = ceil(turn_segments(radius, tolerance) * angle / (2 * M_PI) - 1e-9)

    if not rv >= 1:
        return 1

    if rv > 1024:
        return 1024

    return <int> rv


################################################################################
# Tessellator
################################################################################

cdef inline double fringe_motion(double half, double room, double full) noexcept nogil:
    """
    Returns how far along its direction a vertex with this `room` and `full` is from where it is with no
    fringe, when half the width of the fringe is `half`, as the Tessellator describes.
    """

    return min(half, room) + (1.0 - full) * max(half - room, 0.0)


cdef class Tessellator:
    """
    Turns the operations of a Canvas into points and triangles.

    Each point is stored where it is when the fringe has no width, on the edge of its shape, along with an
    a_canvas_fringe of (dx, dy, room, full), which the renpy.canvas_fringe shader part uses to draw the
    antialiasing fringe the same number of pixels wide however the canvas is scaled. With `h` half the width
    of the fringe in units of the canvas, the point is drawn at
    stored + (dx, dy) * (min(h, room) + (1 - full) * max(h - room, 0)), with a coverage of
    full * min(1, room / h). So (dx, dy) is how the point moves as the fringe widens, and full is 1.0 for a
    point of the body of a shape and 0.0 for one on the outside of the fringe. room is how far the shape lets
    its body move in, after which the body fades instead: a point of the body stops there, while one outside
    the fringe, which has the room of the body it is outside, keeps moving.

    The points of the body and of the fringe at an edge are so stored at the same place, and the triangles
    between them have no area until the shader moves them. This is so that clipping the mesh, which is done
    before the shader runs and gives a new point attributes in proportion to those of the two it is between,
    puts no point more than half the width of the fringe from where it belongs, and gives it the right
    coverage.

    The nominal position of a point is where it is drawn when a unit of the canvas is one pixel, `h0` being
    half of `antialias`. Texture coordinates are those of the nominal position, and a few choices, such as
    how a join is mitered and how a shape thinner than the fringe is drawn, are made for it.
    """

    # The positions of the points, two floats each, and the number of points there is room for.
    cdef float *position
    cdef size_t position_capacity

    # The attributes of the points, `stride` floats each, and the number of points there is room for.
    cdef float *attribute
    cdef size_t attribute_capacity

    # The triangles, three point indices each, and the number of triangles there is room for.
    cdef unsigned int *index
    cdef size_t index_capacity

    # The number of points and triangles in use, and the most there may be.
    cdef int points
    cdef int triangles
    cdef int max_points
    cdef int max_triangles

    # The number of attribute floats in each vertex, and the number of those that callers supply (a_color and
    # the declared attributes).
    cdef int stride
    cdef int nvals

    # The current transform: x' = m[0] * x + m[1] * y + m[2], y' = m[3] * x + m[4] * y + m[5].
    cdef double m[6]

    # The transforms saved by push, as tuples of six floats.
    cdef list stack

    # The nominal width of the antialiasing fringe, the curve tolerance, and the size of the canvas, all in
    # units of the canvas.
    cdef double aa
    cdef double tolerance
    cdef double width
    cdef double height

    # A map from attribute name to (offset into the caller-supplied values, number of floats).
    cdef dict attr_info

    # The default caller-supplied values, an array of doubles.
    cdef object defaults

    # True if this holds the shapes of a canvas that is being stamped, at the origin of that canvas, rather
    # than what a canvas draws.
    cdef bint is_brush

    # In a brush, whether each point takes its texture coordinates from its position on the canvas, and the
    # number of points there is room for. A stamp gives such a point new coordinates where it ends up.
    cdef unsigned char *canvas_uv
    cdef size_t canvas_uv_capacity

    def __init__(self, canvas):
        cdef int offset = 0
        cdef object limit
        cdef double antialias

        attributes = canvas._attributes

        if type(attributes) is not tuple or not attributes or len(attributes) > MAX_ATTRIBUTES + 1:
            raise ValueError("The attributes of this Canvas are not valid.")

        self.attr_info = {}
        self.defaults = array.array("d")

        for entry in attributes:
            if type(entry) is not tuple or len(entry) != 3:
                raise ValueError("The attributes of this Canvas are not valid.")

            name, kind, default = entry
            length = KIND_LENGTH.get(kind, None) if isinstance(kind, str) else None

            if not isinstance(name, str) or length is None or type(default) is not tuple or len(default) != length:
                raise ValueError("The attributes of this Canvas are not valid.")

            # A canvas that was saved can have attributes that declare_attribute did not check.
            if name in RESERVED_ATTRIBUTES:
                raise ValueError("The attributes of this Canvas are not valid.")

            for value in default:
                self.defaults.append(check_number(value, name))

            self.attr_info[name] = (offset, length)
            offset += length

        if attributes[0][0] != "a_color" or attributes[0][1] != "vec4" or len(self.attr_info) != len(attributes):
            raise ValueError("The attributes of this Canvas are not valid.")

        self.nvals = offset
        self.stride = offset + BUILTIN_STRIDE - 4

        # Clipping a mesh can allocate 32 times as many points as the mesh has triangles, and the size of that
        # allocation is computed as an int.
        limit = min(MAX_TRIANGLES, (2 ** 31 - 1) // (32 * self.stride))

        self.max_triangles = max(limit, 0)
        self.max_points = 2 * self.max_triangles

        self.width, self.height = canvas._size
        self.tolerance = canvas._tolerance
        antialias = canvas._antialias

        # The comparisons are written so that they are false for a NaN.
        if not (0 <= antialias <= LIMIT and 0 < self.tolerance <= LIMIT
                and MIN_SIZE <= self.width <= LIMIT and MIN_SIZE <= self.height <= LIMIT):
            raise ValueError("The settings of this Canvas are not valid.")

        self.aa = antialias

        self.m = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
        self.stack = []

    def __dealloc__(self):
        free(self.position)
        free(self.attribute)
        free(self.index)
        free(self.canvas_uv)

    ############################################################################
    # State

    cdef object snapshot(self):
        """
        Returns the state that restore needs to undo the operations applied after this call.
        """

        return (self.points, self.triangles, (self.m[0], self.m[1], self.m[2], self.m[3], self.m[4], self.m[5]), list(self.stack))

    cdef int restore(self, object state) except -1:
        """
        Returns to the state that `state`, a result of snapshot, was taken in.
        """

        self.points, self.triangles, matrix, self.stack = state
        self.m = matrix

        return 0

    def lists(self):
        """
        Returns (points, attributes, triangles) as lists of tuples.
        """

        cdef int i, j

        points = [(self.position[2 * i], self.position[2 * i + 1]) for i in range(self.points)]
        attributes = [tuple([self.attribute[i * self.stride + j] for j in range(self.stride)]) for i in range(self.points)]
        triangles = [(self.index[3 * i], self.index[3 * i + 1], self.index[3 * i + 2]) for i in range(self.triangles)]

        return points, attributes, triangles

    cdef Mesh2 make_mesh(self, AttributeLayout layout):
        """
        Returns a new mesh that holds a copy of the points and triangles, or None if there are no triangles.
        """

        cdef Mesh2 rv

        if not self.triangles or not self.points:
            return None

        if layout.stride != self.stride:
            raise ValueError("The attributes of this Canvas are not valid.")

        # A shader can declare an attribute with more components than the canvas did, which reads past the
        # end of a point. The spare point keeps that read inside the allocation.
        rv = Mesh2(layout, self.points + 1, self.triangles)

        # Mesh2 does not check its allocations.
        if should_fail_allocation() or rv.point == NULL or rv.attribute == NULL or rv.triangle == NULL:
            raise MemoryError("Out of memory while creating the mesh of a Canvas.")

        memset(rv.point + self.points, 0, sizeof(Point2))
        memset(rv.attribute + self.points * self.stride, 0, self.stride * sizeof(float))

        memcpy(rv.point, self.position, self.points * sizeof(Point2))
        memcpy(rv.attribute, self.attribute, self.points * self.stride * sizeof(float))
        memcpy(rv.triangle, self.index, self.triangles * 3 * sizeof(unsigned int))

        rv.points = self.points
        rv.triangles = self.triangles

        # The mesh never changes, so its buffers can stay on the GPU.
        rv.point_version = 1
        rv.attribute_version = 1
        rv.triangle_version = 1

        return rv

    ############################################################################
    # Output

    cdef int add_point(self, double x, double y, double dx, double dy, double room, double full,
            double u, double v, double *vals) except -1:
        """
        Adds a point at (`x`, `y`), where it is with no fringe, and returns its index. (`dx`, `dy`, `room`, `full`)
        is its a_canvas_fringe, and `vals` points to the `nvals` caller-supplied attribute values.
        """

        cdef float *a
        cdef int i
        cdef int rv = self.points

        if rv >= self.max_points:
            raise Exception("Canvas has too many points.")

        if <size_t> rv >= self.position_capacity:
            grow(<void **> &self.position, &self.position_capacity, rv + 1, 2 * sizeof(float))

        if <size_t> rv >= self.attribute_capacity:
            grow(<void **> &self.attribute, &self.attribute_capacity, rv + 1, self.stride * sizeof(float))

        self.position[2 * rv] = x
        self.position[2 * rv + 1] = y

        a = self.attribute + rv * self.stride

        a[0] = u
        a[1] = v
        a[2] = vals[0]
        a[3] = vals[1]
        a[4] = vals[2]
        a[5] = vals[3]
        a[6] = dx
        a[7] = dy
        a[8] = min(room, BIG)
        a[9] = full

        for i in range(4, self.nvals):
            a[i + 6] = vals[i]

        self.points = rv + 1

        return rv

    cdef int add_triangle(self, int a, int b, int c) except -1:
        """
        Adds a triangle between the points with the given indices.
        """

        cdef unsigned int *t

        if self.triangles >= self.max_triangles:
            raise Exception("Canvas has too many points.")

        if <size_t> self.triangles >= self.index_capacity:
            grow(<void **> &self.index, &self.index_capacity, self.triangles + 1, 3 * sizeof(unsigned int))

        t = self.index + 3 * self.triangles

        t[0] = a
        t[1] = b
        t[2] = c

        self.triangles += 1

        return 0

    cdef int add_quad(self, int a, int b, int c, int d) except -1:
        """
        Adds two triangles that cover the quadrilateral with the given corners, in order around it.
        """

        self.add_triangle(a, b, c)
        self.add_triangle(a, c, d)

        return 0

    cdef int emit(self, Path p, Py_ssize_t i, double bx, double by, double dx, double dy, double room, double full,
            double su, double sv) except -1:
        """
        Adds a vertex generated for point `i` of `p`, and returns its index. The vertex is at (`bx`, `by`)
        when the fringe has no width, and moves by (`dx`, `dy`) times half the width of the fringe, which
        stops at `room` if `full` is 1.0. `full` is 1.0 if it is part of the body of a shape, and 0.0 if it
        is on the outside of the fringe, when `room` is that of the body it is outside. `su` and `sv` are
        the texture coordinates used in the STROKE mode.
        """

        cdef double u, v
        cdef double moved = fringe_motion(self.aa / 2, room, full)
        cdef double x = bx + dx * moved
        cdef double y = by + dy * moved
        cdef int rv

        # The texture coordinates are those of the place the vertex is drawn at with the nominal fringe.

        if p.tex_mode == TEX_CANVAS:
            u = x / self.width
            v = y / self.height
        elif p.tex_mode == TEX_STROKE:
            u = su
            v = sv
        else:
            u = p.uv[2 * i]
            v = p.uv[2 * i + 1]

        rv = self.add_point(bx, by, dx, dy, room, full, u, v, &p.vals[i * p.nvals])

        if self.is_brush:
            if <size_t> rv >= self.canvas_uv_capacity:
                grow(<void **> &self.canvas_uv, &self.canvas_uv_capacity, rv + 1, sizeof(unsigned char))

            self.canvas_uv[rv] = p.tex_mode == TEX_CANVAS

        return rv

    ############################################################################
    # Paths

    cdef object resolve_attrs(self, object attrs, Py_ssize_t npoints, bint per_point_allowed):
        """
        Checks the recorded attribute values `attrs`, and returns an array holding the caller-supplied values
        of each of `npoints` input points (of one point, when `npoints` is 0).
        """

        cdef Py_ssize_t rows = npoints if npoints > 0 else 1
        cdef Py_ssize_t i
        cdef int nvals = self.nvals
        cdef int k, offset, length
        cdef double[::1] out
        cdef double[::1] defaults = self.defaults
        cdef double[::1] source

        if type(attrs) is not tuple:
            raise TypeError("The attributes of a Canvas operation must be a tuple.")

        rv = new_doubles(rows * nvals)
        out = rv

        for i in range(rows):
            for k in range(nvals):
                out[i * nvals + k] = defaults[k]

        for entry in attrs:
            if type(entry) is not tuple or len(entry) != 3:
                raise ValueError("An attribute of a Canvas operation must be (name, per_point, data).")

            name, per_point, data = entry

            if not isinstance(name, str) or name not in self.attr_info:
                raise ValueError("{!r} is not an attribute declared by this Canvas.".format(name))

            check_bool(per_point, name)
            source = check_doubles(data, name, 1)
            offset, length = self.attr_info[name]

            if per_point:
                if not per_point_allowed:
                    raise ValueError("{} must be a single value for this shape.".format(name))

                if source.shape[0] != npoints * length:
                    raise ValueError("{} must have one value of {} numbers for each of the {} points.".format(name, length, npoints))

                for i in range(npoints):
                    for k in range(length):
                        out[i * nvals + offset + k] = source[i * length + k]

            else:
                if source.shape[0] != length:
                    raise ValueError("{} must be a value of {} numbers.".format(name, length))

                for i in range(rows):
                    for k in range(length):
                        out[i * nvals + offset + k] = source[k]

        return rv

    cdef int finish_path(self, Path p, double *tex_rect) except -1:
        """
        Finishes a path that holds untransformed positions: computes the texture coordinates of the SHAPE
        mode, and of the EXPLICIT mode when `tex_rect` is not NULL, and transforms the positions.
        """

        cdef Py_ssize_t i
        cdef Py_ssize_t total = p.n + p.extra
        cdef double x, y, min_x, min_y, max_x, max_y, w, h
        cdef double u0 = 0.0, v0 = 0.0, u1 = 1.0, v1 = 1.0

        if p.n and (p.tex_mode == TEX_SHAPE or (p.tex_mode == TEX_EXPLICIT and tex_rect != NULL)):

            if p.tex_mode == TEX_EXPLICIT:
                u0, v0, u1, v1 = tex_rect[0], tex_rect[1], tex_rect[2], tex_rect[3]

            min_x = max_x = p.pos[0]
            min_y = max_y = p.pos[1]

            for i in range(1, p.n):
                x = p.pos[2 * i]
                y = p.pos[2 * i + 1]

                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)

            w = max_x - min_x
            h = max_y - min_y

            for i in range(total):
                p.uv[2 * i] = u0 + ((p.pos[2 * i] - min_x) / w if w > 0 else 0.0) * (u1 - u0)
                p.uv[2 * i + 1] = v0 + ((p.pos[2 * i + 1] - min_y) / h if h > 0 else 0.0) * (v1 - v0)

        for i in range(total):
            x = p.pos[2 * i]
            y = p.pos[2 * i + 1]

            p.pos[2 * i] = self.m[0] * x + self.m[1] * y + self.m[2]
            p.pos[2 * i + 1] = self.m[3] * x + self.m[4] * y + self.m[5]

        return 0

    cdef double transformed_radius(self, double ux, double uy, double vx, double vy) noexcept:
        """
        Returns the length of the longer of the vectors (`ux`, `uy`) and (`vx`, `vy`) once transformed, which
        is used as the radius of a transformed curve when choosing how many segments to flatten it into.
        """

        return max(
            hypot(self.m[0] * ux + self.m[1] * uy, self.m[3] * ux + self.m[4] * uy),
            hypot(self.m[0] * vx + self.m[1] * vy, self.m[3] * vx + self.m[4] * vy))

    ############################################################################
    # Strokes

    cdef int stroke(self, Path p, bint closed, double width, int cap, int join, double miter_limit) except -1:
        """
        Draws a line of `width` along `p`.
        """

        cdef Stroke st
        cdef Py_ssize_t n, nseg, i, j
        cdef int k
        cdef int start[4]
        cdef int end[4]
        cdef int next_start[4]
        cdef int last_end[4]
        cdef double d0x, d0y, l0, d1x = 0, d1y = 0, l1 = 0, total, u

        p.remove_duplicates(closed)
        n = p.n

        if n < 2 or width <= 0:
            return 0

        st.width = width
        st.join = join
        st.miter_limit = miter_limit

        st.half = width / 2

        if self.aa > 0:
            st.rails = 4
            st.body = max((width - self.aa) / 2, 0.0)
            st.outer = (width + self.aa) / 2
            st.offset = [-st.outer, -st.body, st.body, st.outer]
        else:
            st.rails = 2
            st.body = st.outer = width / 2
            st.offset = [-st.body, st.body, 0.0, 0.0]

        # A width so small that half of it is 0 can't be drawn.
        if not st.outer > 0:
            return 0

        nseg = n if closed else n - 1

        if closed:
            total = 0.0

            for i in range(n):
                segment(p, i, (i + 1) % n, &d0x, &d0y, &l0)
                total += l0

            segment(p, n - 1, 0, &d0x, &d0y, &l0)
            segment(p, 0, 1 % n, &d1x, &d1y, &l1)

            self.join(p, &st, 0, d0x, d0y, l0, d1x, d1y, l1, total, 0.0, last_end, start)

        else:
            segment(p, 0, 1, &d1x, &d1y, &l1)
            self.cap(p, &st, 0, d1x, d1y, l1, n == 2, -1.0, 0.0, cap, start)

        u = 0.0

        for i in range(nseg):
            j = (i + 1) % n

            d0x = d1x
            d0y = d1y
            l0 = l1
            u += l0

            if i < nseg - 1:
                segment(p, j, (j + 1) % n, &d1x, &d1y, &l1)
                self.join(p, &st, j, d0x, d0y, l0, d1x, d1y, l1, u, u, end, next_start)
            elif closed:
                end = last_end
            else:
                self.cap(p, &st, j, d0x, d0y, l0, n == 2, 1.0, u, cap, end)

            for k in range(st.rails - 1):
                self.add_quad(start[k], start[k + 1], end[k + 1], end[k])

            start = next_start

        return 0

    cdef int stroke_point(self, Path p, Stroke *st, Py_ssize_t j, double vx, double vy, double side, bint outer,
            double su, double sv) except -1:
        """
        Adds a vertex of a stroke for point `j`, and returns its index. The vertex is on the edge of the
        stroke, half the width of the stroke from the point along (`vx`, `vy`) times `side`, which is 1.0 or
        -1.0. If `outer` is true it is the outside of the fringe there, and otherwise it is the edge of the
        body, which moves in until it reaches the middle of the stroke.
        """

        cdef double bx = p.pos[2 * j] + side * st.half * vx
        cdef double by = p.pos[2 * j + 1] + side * st.half * vy

        if st.rails != 4:
            return self.emit(p, j, bx, by, 0.0, 0.0, BIG, 1.0, su, sv)

        if outer:
            return self.emit(p, j, bx, by, side * vx, side * vy, st.half, 0.0, su, sv)

        return self.emit(p, j, bx, by, -side * vx, -side * vy, st.half, 1.0, su, sv)

    cdef int cap(self, Path p, Stroke *st, Py_ssize_t j, double dx, double dy, double length, bint single,
            double along, double u, int cap, int *row) except -1:
        """
        Adds the vertices and triangles that end a stroke at point `j`, and stores in `row` the index of
        the vertex on each rail that the adjoining segment connects to.

        `dx`, `dy`, `length`
            The direction and length of the adjoining segment.

        `single`
            True if the adjoining segment is the whole stroke, so its other end is a cap as well.

        `along`
            1.0 if this is the end of the stroke, -1.0 if it is the start.

        `u`
            The distance of point `j` along the stroke.
        """

        cdef double px = p.pos[2 * j]
        cdef double py = p.pos[2 * j + 1]
        cdef double nx = -dy
        cdef double ny = dx
        cdef double ox = along * dx
        cdef double oy = along * dy
        cdef double aa = self.aa
        cdef double extent = st.width / 2 if cap == CAP_SQUARE else 0.0
        cdef double shift, bx, by, a, rx, ry, along_r, across_r, side
        cdef double room = 0.0, reach = 0.0, slow = 1.0, moved = 0.0, along_body = 0.0, across_body = 0.0
        cdef double inset = 0.0
        cdef int rails = st.rails
        cdef int first_body = rails // 2 - 1
        cdef int last_body = rails // 2
        cdef int k, segments, left, right
        cdef int prev_body, prev_outer = 0, cur_body, cur_outer = 0

        # With a fringe, a flat end is drawn by ending the body half a fringe early, and fading out over the
        # fringe's width. With the nominal fringe, the body never ends past the middle of the segment, where
        # the body from the other end of the segment may end, and never passes the middle of the stroke. The
        # body stops moving in, and starts to fade, when the fringe is as wide as the stroke. When the segment
        # is the whole stroke, it does so sooner if the stroke, with its caps, is shorter than the nominal
        # fringe, so that a stroke that is small both ways is faint both ways. How far the end and the sides
        # of the body move for each unit of the fringe's width is chosen to put them, with the nominal
        # fringe, where these rules say.
        if cap == CAP_ROUND:
            shift = 0.0
        elif rails == 4:
            reach = length / 2 + extent
            inset = min(aa / 2, reach)
            shift = extent - inset
            slow = 2 * inset / aa
            room = st.half

            if single:
                room = min(st.half, reach) * min(1.0, 2 * max(st.half, reach) / aa)

            moved = min(aa / 2, room)

            # The end of the body never moves faster than the fringe widens, which keeps a point that
            # clipping adds along the stroke within the fringe of where it belongs. So the body of a stroke
            # thinner than the nominal fringe ends less than half that fringe early.
            if moved > 0:
                along_body = min(1.0, inset / moved)
                across_body = min(aa / 2, st.half) / moved
        else:
            shift = extent

        if cap == CAP_ROUND:
            for k in range(rails):
                row[k] = self.stroke_point(
                    p, st, j, nx, ny, -1.0 if k < rails // 2 else 1.0, k == 0 or k == rails - 1,
                    u, 0.5 + st.offset[k] / (2 * st.outer))

        else:
            bx = px + ox * extent
            by = py + oy * extent

            for k in range(rails):
                side = -1.0 if k < rails // 2 else 1.0
                rx = bx + side * st.half * nx
                ry = by + side * st.half * ny

                if rails != 4:
                    row[k] = self.emit(
                        p, j, rx, ry, 0.0, 0.0, BIG, 1.0, u + along * shift, 0.5 + st.offset[k] / (2 * st.outer))
                elif k == 0 or k == 3:
                    row[k] = self.emit(
                        p, j, rx, ry, -slow * ox + side * nx, -slow * oy + side * ny, room, 0.0,
                        u + along * shift, 0.5 + st.offset[k] / (2 * st.outer))
                else:
                    row[k] = self.emit(
                        p, j, rx, ry, -along_body * ox - side * across_body * nx,
                        -along_body * oy - side * across_body * ny, room, 1.0,
                        u + along * (extent - along_body * moved), 0.5 + st.offset[k] / (2 * st.outer))

            if rails == 4:
                left = self.emit(
                    p, j, bx - st.half * nx, by - st.half * ny, ox - nx, oy - ny, room, 0.0,
                    u + along * (extent + aa / 2), 0.0)
                right = self.emit(
                    p, j, bx + st.half * nx, by + st.half * ny, ox + nx, oy + ny, room, 0.0,
                    u + along * (extent + aa / 2), 1.0)

                self.add_quad(row[1], row[2], right, left)
                self.add_triangle(row[1], row[0], left)
                self.add_triangle(row[2], row[3], right)

            return 0

        # A round cap is a fan around the end of the body, from the negative side to the positive side.
        segments = arc_segments(st.width / 2, M_PI, self.tolerance)

        prev_body = row[first_body]

        if rails == 4:
            prev_outer = row[0]

        for k in range(1, segments + 1):

            if k == segments:
                cur_body = row[last_body]

                if rails == 4:
                    cur_outer = row[3]

            else:
                a = along * M_PI * k / segments
                rx = -nx * cos(a) + ny * sin(a)
                ry = -nx * sin(a) - ny * cos(a)

                along_r = rx * dx + ry * dy
                across_r = rx * nx + ry * ny

                cur_body = self.stroke_point(
                    p, st, j, rx, ry, 1.0, False,
                    u + st.body * along_r, 0.5 + st.body * across_r / (2 * st.outer))

                if rails == 4:
                    cur_outer = self.stroke_point(
                        p, st, j, rx, ry, 1.0, True,
                        u + st.outer * along_r, 0.5 + across_r / 2)

            if k >= 2:
                self.add_triangle(row[first_body], prev_body, cur_body)

            if rails == 4:
                self.add_quad(prev_body, prev_outer, cur_outer, cur_body)

            prev_body = cur_body
            prev_outer = cur_outer

        return 0

    cdef int join(self, Path p, Stroke *st, Py_ssize_t j,
            double d0x, double d0y, double l0, double d1x, double d1y, double l1,
            double u_end, double u_start, int *end, int *start) except -1:
        """
        Adds the vertices and triangles that join the two segments of a stroke that meet at point `j`. The
        index of the vertex on each rail is stored in `end` for the segment that ends at the point, and
        in `start` for the segment that starts there.

        The same number of vertices and triangles is added however the join is drawn, as the choice between
        the two ways of drawing the inner side depends on the width of the fringe.

        `d0x`, `d0y`, `l0`
            The direction and length of the segment that ends at the point.

        `d1x`, `d1y`, `l1`
            The direction and length of the segment that starts at the point.

        `u_end`, `u_start`
            The distance of the point along the stroke, for each of the two segments.
        """

        cdef double px = p.pos[2 * j]
        cdef double py = p.pos[2 * j + 1]
        cdef double n0x = -d0y
        cdef double n0y = d0x
        cdef double n1x = -d1y
        cdef double n1y = d1x

        # Adding 0.0 turns a negative zero into a positive one, so an exact reversal turns one way.
        cdef double cross = d0x * d1y - d0y * d1x + 0.0
        cdef double dot = d0x * d1x + d0y * d1y
        cdef double one_dot = 1.0 + dot

        # The side of the stroke that is on the outside of the turn.
        cdef double s = -1.0 if cross >= 0 else 1.0

        cdef double mx = 0, my = 0, o, v, side, angle = 0, a, rx, ry
        cdef int rails = st.rails
        cdef int k, segments, pivot, body_rail, outer_rail
        cdef int prev_body, prev_outer = 0, cur_body, cur_outer = 0
        cdef bint mitered, outer

        # On the inside of the turn, the edges of the two segments meet at the miter point, so a translucent
        # stroke does not overlap itself. When that point would be past the end of a segment, or the path
        # reverses, the segments are drawn as overlapping rectangles instead.
        mitered = one_dot > 1e-12 and st.outer * fabs(cross) <= one_dot * min(l0, l1)

        if mitered:
            mx = (n0x + n1x) / one_dot
            my = (n0y + n1y) / one_dot

        for k in range(rails):
            o = st.offset[k]
            v = 0.5 + o / (2 * st.outer)

            side = -1.0 if k < rails // 2 else 1.0
            outer = rails == 4 and (k == 0 or k == 3)

            if mitered and side != s:
                end[k] = self.stroke_point(p, st, j, mx, my, side, outer, u_end, v)
                start[k] = self.stroke_point(p, st, j, mx, my, side, outer, u_start, v)
            else:
                end[k] = self.stroke_point(p, st, j, n0x, n0y, side, outer, u_end, v)
                start[k] = self.stroke_point(p, st, j, n1x, n1y, side, outer, u_start, v)

        # The outside of the turn is a fan around a pivot: the inner edge of the body, or the point itself
        # when the segments overlap.
        if mitered:
            pivot = self.stroke_point(p, st, j, mx, my, -s, False, u_start, 0.5 - s * st.body / (2 * st.outer))
        elif rails == 4:
            pivot = self.emit(p, j, px, py, 0.0, 0.0, st.half, 1.0, u_start, 0.5)
        else:
            pivot = self.emit(p, j, px, py, 0.0, 0.0, BIG, 1.0, u_start, 0.5)

        if s > 0:
            body_rail = rails // 2
            outer_rail = rails - 1
        else:
            body_rail = rails // 2 - 1
            outer_rail = 0

        if st.join == JOIN_BEVEL:
            segments = 1
        elif st.join == JOIN_MITER:
            segments = 2
        else:
            angle = atan2(cross, dot)
            segments = arc_segments(st.width / 2, fabs(angle), self.tolerance)

        prev_body = end[body_rail]

        if rails == 4:
            prev_outer = end[outer_rail]

        # Where a closed stroke meets its start, the distance along it jumps from its length back to 0. The
        # fan is on the starting side, so it gets its own copies of the vertices it begins at, rather than
        # stretching the whole range of distances across its first triangle.
        if u_end != u_start:
            prev_body = self.stroke_point(p, st, j, n0x, n0y, s, False, u_start, 0.5 + s * st.body / (2 * st.outer))

            if rails == 4:
                prev_outer = self.stroke_point(p, st, j, n0x, n0y, s, True, u_start, 0.5 + s * 0.5)

        for k in range(1, segments + 1):

            if k == segments:
                cur_body = start[body_rail]

                if rails == 4:
                    cur_outer = start[outer_rail]

            else:
                if st.join == JOIN_ROUND:
                    a = angle * k / segments
                    rx = s * (n0x * cos(a) - n0y * sin(a))
                    ry = s * (n0x * sin(a) + n0y * cos(a))

                elif mitered and 2.0 <= st.miter_limit * st.miter_limit * one_dot:
                    # The tip of the miter, which is sqrt(2 / one_dot) times the half-width from the point.
                    rx = s * mx
                    ry = s * my

                else:
                    # The middle of the bevel.
                    rx = s * (n0x + n1x) / 2
                    ry = s * (n0y + n1y) / 2

                cur_body = self.stroke_point(p, st, j, rx, ry, 1.0, False, u_start, 0.5 + s * st.body / (2 * st.outer))

                if rails == 4:
                    cur_outer = self.stroke_point(p, st, j, rx, ry, 1.0, True, u_start, 0.5 + s * 0.5)

            self.add_triangle(pivot, prev_body, cur_body)

            if rails == 4:
                self.add_quad(prev_body, prev_outer, cur_outer, cur_body)

            prev_body = cur_body
            prev_outer = cur_outer

        return 0

    ############################################################################
    # Fills

    cdef double outline_area(self, Path p) noexcept:
        """
        Returns twice the signed area of the outline of `p`, measured around the outline's first point, which
        keeps it accurate far from the origin.
        """

        cdef Py_ssize_t i, j
        cdef double rv = 0.0
        cdef double x, y

        if p.n == 0:
            return 0.0

        x = p.pos[0]
        y = p.pos[1]

        for i in range(p.n):
            j = (i + 1) % p.n
            rv += (p.pos[2 * i] - x) * (p.pos[2 * j + 1] - y) - (p.pos[2 * j] - x) * (p.pos[2 * i + 1] - y)

        return rv

    cdef bint is_flat(self, Path p) noexcept:
        """
        Returns true if every point of the outline of `p` is on one line, so that the outline has no inside.
        An outline that crosses itself can have no area without being flat.
        """

        cdef Py_ssize_t i
        cdef Py_ssize_t far = 0
        cdef double x, y, fx, fy, distance
        cdef double longest = 0.0

        if p.n < 3:
            return True

        x = p.pos[0]
        y = p.pos[1]

        for i in range(1, p.n):
            distance = (p.pos[2 * i] - x) ** 2 + (p.pos[2 * i + 1] - y) ** 2

            if distance > longest:
                longest = distance
                far = i

        fx = p.pos[2 * far] - x
        fy = p.pos[2 * far + 1] - y

        for i in range(1, p.n):
            if fabs(fx * (p.pos[2 * i + 1] - y) - fy * (p.pos[2 * i] - x)) > FLAT * longest:
                return False

        return True

    cdef void fringe_offset(self, double nax, double nay, double nbx, double nby, double *ox, double *oy) noexcept:
        """
        Stores how far the outside of the fringe is from a corner of an outline, for each unit of half the
        fringe's width, so that it is half the fringe's width out from both edges that meet at the corner,
        which have the outward normals (`nax`, `nay`) and (`nbx`, `nby`). The offset is limited in length, as
        it would be unbounded at a sharp corner.
        """

        cdef double half = 1.0
        cdef double scale = 1.0 + nax * nbx + nay * nby
        cdef double x, y, length

        if scale > 1e-9:
            x = half * (nax + nbx) / scale
            y = half * (nay + nby) / scale
            length = hypot(x, y)

            if length > FRINGE_MITER_LIMIT * half:
                x *= FRINGE_MITER_LIMIT * half / length
                y *= FRINGE_MITER_LIMIT * half / length

        else:
            x = half * nax
            y = half * nay

        ox[0] = x
        oy[0] = y

    cdef Py_ssize_t inset(self, Path p, double sign, double distance, int shared, double[::1] a, double[::1] b) noexcept:
        """
        Stores in `a` the corners of the convex outline of `p` after each of its edges, except the `shared`
        ones, has been moved in by `distance`, and returns how many there are. It returns 0 if nothing is
        left of the outline. `b` is working space the size of `a`.
        """

        cdef Py_ssize_t n = p.n
        cdef Py_ssize_t limit = a.shape[0] // 2
        cdef Py_ssize_t m, count, i, j, k
        cdef double nx, ny, ax, ay, sj, sk, t

        for i in range(n):
            a[2 * i] = p.pos[2 * i]
            a[2 * i + 1] = p.pos[2 * i + 1]

        m = n

        for i in range(n):
            if is_shared(i, n, shared):
                continue

            edge_normal(p, i, (i + 1) % n, sign, &nx, &ny)
            ax = p.pos[2 * i]
            ay = p.pos[2 * i + 1]

            # Keep what is at least the distance inside this edge.
            count = 0

            for j in range(m):
                k = (j + 1) % m
                sj = (a[2 * j] - ax) * nx + (a[2 * j + 1] - ay) * ny + distance
                sk = (a[2 * k] - ax) * nx + (a[2 * k + 1] - ay) * ny + distance

                if sj <= 0 and count < limit:
                    b[2 * count] = a[2 * j]
                    b[2 * count + 1] = a[2 * j + 1]
                    count += 1

                if (sj <= 0) != (sk <= 0) and count < limit:
                    t = sj / (sj - sk)
                    b[2 * count] = a[2 * j] + t * (a[2 * k] - a[2 * j])
                    b[2 * count + 1] = a[2 * j + 1] + t * (a[2 * k + 1] - a[2 * j + 1])
                    count += 1

            m = count

            if m == 0:
                return 0

            for j in range(2 * m):
                a[j] = b[j]

        return m

    cdef bint inset_edge(self, Path p, double sign, double distance, int shared, Py_ssize_t internal, double *first, double *last) noexcept:
        """
        Finds the part of the shared edge that starts at the point `internal` of the convex outline of `p`
        that is left after every edge that is not shared has been moved in by `distance`. If there is one,
        this stores how far along the edge it starts and ends, as fractions, and returns true.
        """

        cdef Py_ssize_t n = p.n
        cdef Py_ssize_t i
        cdef Py_ssize_t end = (internal + 1) % n
        cdef double nx, ny, ax, ay, sa, sb, t
        cdef double low = 0.0
        cdef double high = 1.0

        for i in range(n):
            if is_shared(i, n, shared):
                continue

            edge_normal(p, i, (i + 1) % n, sign, &nx, &ny)
            ax = p.pos[2 * i]
            ay = p.pos[2 * i + 1]

            sa = (p.pos[2 * internal] - ax) * nx + (p.pos[2 * internal + 1] - ay) * ny + distance
            sb = (p.pos[2 * end] - ax) * nx + (p.pos[2 * end + 1] - ay) * ny + distance

            if sa > 0 and sb > 0:
                return False

            if sa > 0:
                low = max(low, sa / (sa - sb))
            elif sb > 0:
                high = min(high, sa / (sa - sb))

        if low > high:
            return False

        first[0] = low
        last[0] = high

        return True

    cdef void nearest(self, double[::1] corners, Py_ssize_t m, double sign, double x, double y, double *ox, double *oy) noexcept:
        """
        Stores the point nearest to (`x`, `y`) that is in the convex shape with the `m` given corners, which
        go around it the way `sign` says the outline does.
        """

        cdef Py_ssize_t j, k
        cdef double ax, ay, ex, ey, length, t, px, py, distance
        cdef double best = INFINITY
        cdef bint inside = m >= 3
        cdef bint has_edge = False

        ox[0] = corners[0]
        oy[0] = corners[1]

        for j in range(m):
            k = (j + 1) % m
            ax = corners[2 * j]
            ay = corners[2 * j + 1]
            ex = corners[2 * k] - ax
            ey = corners[2 * k + 1] - ay
            length = ex * ex + ey * ey

            if length > 0:
                has_edge = True

                # A point on an edge is not inside, so that a shape that has collapsed onto a line has no
                # inside.
                if sign * (ex * (y - ay) - ey * (x - ax)) <= 0:
                    inside = False

                t = min(max(((x - ax) * ex + (y - ay) * ey) / length, 0.0), 1.0)
            else:
                t = 0.0

            px = ax + t * ex
            py = ay + t * ey
            distance = (x - px) ** 2 + (y - py) ** 2

            if distance < best:
                best = distance
                ox[0] = px
                oy[0] = py

        if inside and has_edge:
            ox[0] = x
            oy[0] = y

    cdef int fill_convex(self, Path p, int shared) except -1:
        """
        Fills the convex outline of `p` as a fan of triangles around the centre point stored after it, which
        is inside the outline.

        With a fringe, the fully covered body is what is left of the outline when each edge is moved in by
        half the fringe's width, and the fringe reaches half its width outside the outline. Each point of the
        outline gives the body its nearest point, so points whose part of the outline has shrunk away share a
        corner of the body. When the outline is too thin for anything to be left, the edges are moved in as
        far as they can be, and the body's coverage is that distance as a fraction of half the fringe's
        width, so a shape fades as it becomes thinner than the fringe.

        That gives the nominal positions. Each point of the body moves in a straight line from its point of
        the outline, where it is when the fringe has no width, through its nominal position, which is exact
        while the corner of the outline it came from is still a corner of the body. Past that it is within the
        outline, and less than a pixel from where it should be unless the fringe is drawn much wider than the
        nominal one. The body stops moving, and starts to fade, when the edges have been moved in so far that
        nothing is left of the outline.

        `shared`
            Which of the two edges at the last point of the outline are shared with another outline, that
            is drawn on the other side of them: SHARED_IN for the edge that ends at the last point,
            SHARED_OUT for the one that starts there, both, or 0. A shared edge is not moved in and has no
            fringe. The fringe of the edge next to it ends square to that edge, unless the path gives the
            place of the fringe at that end, as the parts of a pie do where the pie's arc is divided.
        """

        cdef Py_ssize_t n = p.n
        cdef Py_ssize_t i, j, m, before, edge, end
        cdef int centre, body = 0, fringe = 0, index, step, k
        cdef double sign, cx, cy, x, y, half, low, high, middle, length
        cdef double nax, nay, nbx, nby, ox, oy
        cdef double coverage = 1.0
        cdef double extent = 0.0
        cdef double room, vx, vy, length_moved, moved
        cdef double first[2]
        cdef double last[2]
        cdef bint left[2]
        cdef double[::1] corners
        cdef double[::1] work

        if n < 3:
            return 0

        x = p.pos[2 * n - 2]
        y = p.pos[2 * n - 1]

        # Points that are almost at the same place are one point, as the direction of the edge between them
        # is lost to rounding, and the body is found from the directions of the edges.
        for i in range(1, n):
            extent = max(extent, (p.pos[2 * i] - p.pos[0]) ** 2 + (p.pos[2 * i + 1] - p.pos[1]) ** 2)

        p.remove_duplicates(True, NEARNESS * extent)
        n = p.n

        if n < 3 or self.is_flat(p):
            return 0

        # The shared edges are still at the last point unless that point was removed.
        if shared and (p.pos[2 * n - 2] != x or p.pos[2 * n - 1] != y):
            return 0

        sign = 1.0 if self.outline_area(p) >= 0 else -1.0
        cx = p.pos[2 * n]
        cy = p.pos[2 * n + 1]

        if not self.aa > 0:
            centre = self.emit(p, n, cx, cy, 0.0, 0.0, BIG, 1.0, 0.0, 0.0)

            for i in range(n):
                index = self.emit(p, i, p.pos[2 * i], p.pos[2 * i + 1], 0.0, 0.0, BIG, 1.0, 0.0, 0.0)

                if i == 0:
                    body = index

            for i in range(n):
                self.add_triangle(centre, body + i, body + (i + 1) % n)

            return 0

        half = self.aa / 2

        # Moving an edge in adds at most one corner.
        corners = new_doubles(2 * (2 * n + 8))
        work = new_doubles(2 * (2 * n + 8))

        m = self.inset(p, sign, half, shared, corners, work)

        if m == 0:
            low = 0.0
            high = half

            for step in range(INSET_STEPS):
                middle = (low + high) / 2

                if self.inset(p, sign, middle, shared, corners, work):
                    low = middle
                else:
                    high = middle

            m = self.inset(p, sign, low, shared, corners, work)
            coverage = low / half

            if m == 0:
                corners[0] = cx
                corners[1] = cy
                m = 1
                coverage = 0.0

        # How far the edges can be moved in before nothing is left of the outline, which is how wide half the
        # fringe is when the body starts to fade. For an outline that is not thinner than the nominal fringe
        # it is searched for, below twice the outline's area over the length of the edges that move, which it
        # can't be more than.
        if coverage < 1.0:
            room = coverage * half
        else:
            length_moved = 0.0

            for i in range(n):
                if not is_shared(i, n, shared):
                    j = (i + 1) % n
                    length_moved += hypot(p.pos[2 * j] - p.pos[2 * i], p.pos[2 * j + 1] - p.pos[2 * i + 1])

            if length_moved > 0:
                low = half
                high = max(fabs(self.outline_area(p)) / length_moved, half)

                # The most it can be is what it is for a circle, or any outline whose edges all touch one.
                middle = high * (1 - ROOM_PRECISION)

                if middle > low and self.inset(p, sign, middle, shared, corners, work):
                    low = middle

                for step in range(INSET_STEPS):
                    if high - low <= ROOM_PRECISION * high:
                        break

                    middle = (low + high) / 2

                    if self.inset(p, sign, middle, shared, corners, work):
                        low = middle
                    else:
                        high = middle

                room = low
                m = self.inset(p, sign, half, shared, corners, work)
            else:
                room = BIG

        self.nearest(corners, m, sign, cx, cy, &x, &y)
        centre = self.emit(p, n, x, y, 0.0, 0.0, room, 1.0, 0.0, 0.0)

        # The part of each shared edge that the body reaches. The edge that ends at the last point is the
        # first of the two, and the edge that starts there the second.
        for k in range(2):
            left[k] = is_shared(n - 2 + k, n, shared) and self.inset_edge(
                p, sign, coverage * half, shared, n - 2 + k, &first[k], &last[k])

        for i in range(n):
            self.nearest(corners, m, sign, p.pos[2 * i], p.pos[2 * i + 1], &x, &y)

            # The body's point for an end of a shared edge is where the body reaches along that edge, and
            # for the point between two shared edges, the point itself.
            for k in range(2):
                edge = n - 2 + k
                end = (edge + 1) % n

                if not left[k] or (i != edge and i != end):
                    continue

                if shared == SHARED_IN | SHARED_OUT and i == n - 1:
                    length = 1.0 if k == 0 else 0.0
                else:
                    length = first[k] if i == edge else last[k]

                x = p.pos[2 * edge] + length * (p.pos[2 * end] - p.pos[2 * edge])
                y = p.pos[2 * edge + 1] + length * (p.pos[2 * end + 1] - p.pos[2 * edge + 1])

            # The point moves from its point of the outline to here as the fringe widens to the nominal one,
            # or to the widest one that leaves any of the outline, if that is narrower.
            moved = min(half, room)

            if moved > 0:
                vx = (x - p.pos[2 * i]) / moved
                vy = (y - p.pos[2 * i + 1]) / moved
                index = self.emit(p, i, p.pos[2 * i], p.pos[2 * i + 1], vx, vy, room, 1.0, 0.0, 0.0)
            else:
                index = self.emit(p, i, x, y, 0.0, 0.0, room, 1.0, 0.0, 0.0)

            if i == 0:
                body = index

        for i in range(n):
            before = (i + n - 1) % n

            edge_normal(p, before, i, sign, &nax, &nay)
            edge_normal(p, i, (i + 1) % n, sign, &nbx, &nby)

            # An end of a shared edge has the fringe of its other edge alone, if that has one, unless the
            # path says where the fringe of the outline it is part of goes.
            if i == 0 and p.fringe_given[0]:
                ox = p.fringe_x[0]
                oy = p.fringe_y[0]
            elif i == n - 2 and p.fringe_given[1]:
                ox = p.fringe_x[1]
                oy = p.fringe_y[1]
            elif is_shared(before, n, shared) and is_shared(i, n, shared):
                ox = 0.0
                oy = 0.0
            else:
                if is_shared(before, n, shared):
                    nax = nbx
                    nay = nby
                elif is_shared(i, n, shared):
                    nbx = nax
                    nby = nay

                self.fringe_offset(nax, nay, nbx, nby, &ox, &oy)

            index = self.emit(p, i, p.pos[2 * i], p.pos[2 * i + 1], ox, oy, room, 0.0, 0.0, 0.0)

            if i == 0:
                fringe = index

        for i in range(n):
            j = (i + 1) % n

            self.add_triangle(centre, body + i, body + j)

            if not is_shared(i, n, shared):
                self.add_quad(body + i, fringe + i, fringe + j, body + j)

        return 0

    cdef int fill_polygon(self, Path p) except -1:
        """
        Fills the outline of `p`, which may be concave, by cutting ears off it. The outline is fully covered,
        and with a fringe, the fringe reaches half its width outside it.

        An outline that crosses itself has no valid triangulation. It is still covered with triangles between
        its points, so drawing it always finishes and gives finite geometry.
        """

        cdef Py_ssize_t n, i
        cdef int body = 0, fringe = 0, index
        cdef int a, b, c, q, current, remaining, misses
        cdef double sign, nax, nay, nbx, nby, ox, oy
        cdef double ax, ay, bx, by, cx, cy, qx, qy
        cdef bint ear
        cdef int[::1] before
        cdef int[::1] after

        p.remove_duplicates(True)
        n = p.n

        if n < 3:
            return 0

        if self.is_flat(p):
            return 0

        # An outline that crosses itself can have no area, and is still drawn.
        sign = 1.0 if self.outline_area(p) >= 0 else -1.0

        for i in range(n):
            index = self.emit(p, i, p.pos[2 * i], p.pos[2 * i + 1], 0.0, 0.0, BIG, 1.0, 0.0, 0.0)

            if i == 0:
                body = index

        if self.aa > 0:
            for i in range(n):
                edge_normal(p, (i + n - 1) % n, i, sign, &nax, &nay)
                edge_normal(p, i, (i + 1) % n, sign, &nbx, &nby)
                self.fringe_offset(nax, nay, nbx, nby, &ox, &oy)

                index = self.emit(p, i, p.pos[2 * i], p.pos[2 * i + 1], ox, oy, BIG, 0.0, 0.0, 0.0)

                if i == 0:
                    fringe = index

            for i in range(n):
                self.add_quad(body + i, fringe + i, fringe + (i + 1) % n, body + (i + 1) % n)

        # The points still in the outline, as a doubly linked list.
        before = array.array("i", bytes(4 * n))
        after = array.array("i", bytes(4 * n))

        for i in range(n):
            before[i] = (i + n - 1) % n
            after[i] = (i + 1) % n

        current = 0
        remaining = n
        misses = 0

        # Each pass either removes a point or counts a miss, and a run of misses as long as the outline ends
        # the loop, so this finishes.
        while remaining > 3 and misses < remaining:
            a = before[current]
            b = current
            c = after[current]

            ax = p.pos[2 * a]
            ay = p.pos[2 * a + 1]
            bx = p.pos[2 * b]
            by = p.pos[2 * b + 1]
            cx = p.pos[2 * c]
            cy = p.pos[2 * c + 1]

            # An ear is a convex corner whose triangle holds none of the other points.
            ear = sign * ((bx - ax) * (cy - by) - (by - ay) * (cx - bx)) > 0

            if ear:
                q = after[c]

                while q != a:
                    qx = p.pos[2 * q]
                    qy = p.pos[2 * q + 1]

                    if (sign * ((bx - ax) * (qy - ay) - (by - ay) * (qx - ax)) >= 0
                            and sign * ((cx - bx) * (qy - by) - (cy - by) * (qx - bx)) >= 0
                            and sign * ((ax - cx) * (qy - cy) - (ay - cy) * (qx - cx)) >= 0
                            and not (qx == ax and qy == ay) and not (qx == bx and qy == by) and not (qx == cx and qy == cy)):
                        ear = False
                        break

                    q = after[q]

            if ear:
                self.add_triangle(body + a, body + b, body + c)

                after[a] = c
                before[c] = a
                remaining -= 1
                misses = 0
                current = a
            else:
                misses += 1
                current = c

        # What is left is a triangle, or an outline that no ear could be found on.
        a = current
        b = after[a]
        c = after[b]

        for i in range(remaining - 2):
            self.add_triangle(body + a, body + b, body + c)
            b = c
            c = after[c]

        return 0

    ############################################################################
    # Operations

    cdef int op_polyline(self, tuple op) except -1:
        cdef double[::1] source
        cdef double width, miter_limit
        cdef int cap, join, tex_mode, per
        cdef bint closed
        cdef Py_ssize_t n, i
        cdef Path p

        check_length(op, 10)
        _, _, points, width_o, cap_o, join_o, miter_limit_o, closed_o, tex_o, attrs = op

        tex_mode = check_constant(TEX_MODES, tex_o, "texture coordinate mode")
        per = 4 if tex_mode == TEX_EXPLICIT else 2
        source = check_doubles(points, "points", per)
        n = source.shape[0] // per

        if n < 2:
            raise ValueError("A line needs at least 2 points.")

        width = check_non_negative(width_o, "width")
        cap = check_constant(CAPS, cap_o, "cap")
        join = check_constant(JOINS, join_o, "join")
        miter_limit = check_number(miter_limit_o, "miter_limit")
        closed = check_bool(closed_o, "closed")

        if miter_limit < 1:
            raise ValueError("miter_limit must be at least 1.")

        vals = self.resolve_attrs(attrs, n, True)

        if width == 0:
            return 0

        p = Path(n, 0, tex_mode, self.nvals, vals)

        for i in range(n):
            p.pos[2 * i] = source[per * i]
            p.pos[2 * i + 1] = source[per * i + 1]

            if per == 4:
                p.uv[2 * i] = source[per * i + 2]
                p.uv[2 * i + 1] = source[per * i + 3]

        self.finish_path(p, NULL)
        self.stroke(p, closed, width, cap, join, miter_limit)

        return 0

    cdef int op_triangles(self, tuple op) except -1:
        cdef double[::1] source
        cdef unsigned int[::1] index_view
        cdef int tex_mode, per, base = 0
        cdef Py_ssize_t n, i, count
        cdef Path p

        check_length(op, 6)
        _, _, points, indices, tex_o, attrs = op

        tex_mode = check_constant(TEX_MODES, tex_o, "texture coordinate mode")
        per = 4 if tex_mode == TEX_EXPLICIT else 2
        source = check_doubles(points, "points", per)
        n = source.shape[0] // per

        if indices is None:
            if n % 3:
                raise ValueError("triangles needs 3 points for each triangle when indices is not given.")

            count = n

        else:
            if not isinstance(indices, array.array) or indices.typecode != "I":
                raise TypeError("indices must be an array of unsigned ints.")

            index_view = indices
            count = index_view.shape[0]

            if count % 3:
                raise ValueError("indices must have 3 entries for each triangle.")

            for i in range(count):
                if index_view[i] >= n:
                    raise ValueError("indices contains {}, but there are only {} points.".format(index_view[i], n))

        vals = self.resolve_attrs(attrs, n, True)

        # Triangles have no path to measure distance along.
        if tex_mode == TEX_STROKE:
            tex_mode = TEX_SHAPE

        p = Path(n, 0, tex_mode, self.nvals, vals)

        for i in range(n):
            p.pos[2 * i] = source[per * i]
            p.pos[2 * i + 1] = source[per * i + 1]

            if per == 4:
                p.uv[2 * i] = source[per * i + 2]
                p.uv[2 * i + 1] = source[per * i + 3]

        self.finish_path(p, NULL)

        for i in range(n):
            if i == 0:
                base = self.emit(p, i, p.pos[0], p.pos[1], 0.0, 0.0, BIG, 1.0, 0.0, 0.0)
            else:
                self.emit(p, i, p.pos[2 * i], p.pos[2 * i + 1], 0.0, 0.0, BIG, 1.0, 0.0, 0.0)

        for i in range(0, count, 3):
            if indices is None:
                self.add_triangle(base + i, base + i + 1, base + i + 2)
            else:
                self.add_triangle(base + index_view[i], base + index_view[i + 1], base + index_view[i + 2])

        return 0

    cdef int op_polygon(self, tuple op) except -1:
        cdef double[::1] source
        cdef int tex_mode, per
        cdef Py_ssize_t n, i
        cdef Path p

        check_length(op, 5)
        _, _, points, tex_o, attrs = op

        tex_mode = check_constant(TEX_MODES, tex_o, "texture coordinate mode")
        per = 4 if tex_mode == TEX_EXPLICIT else 2
        source = check_doubles(points, "points", per)
        n = source.shape[0] // per

        if n < 3:
            raise ValueError("A polygon needs at least 3 points.")

        vals = self.resolve_attrs(attrs, n, True)

        # A fill has no path to measure distance along.
        if tex_mode == TEX_STROKE:
            tex_mode = TEX_SHAPE

        p = Path(n, 0, tex_mode, self.nvals, vals)

        for i in range(n):
            p.pos[2 * i] = source[per * i]
            p.pos[2 * i + 1] = source[per * i + 1]

            if per == 4:
                p.uv[2 * i] = source[per * i + 2]
                p.uv[2 * i + 1] = source[per * i + 3]

        self.finish_path(p, NULL)
        self.fill_polygon(p)

        return 0

    cdef int op_rect(self, tuple op) except -1:
        cdef double x, y, w, h, radius, width, angle, px, py
        cdef double corner_x[4]
        cdef double corner_y[4]
        cdef double tex_rect[4]
        cdef double[::1] rows
        cdef int join, tex_mode, corner, k, segments = 0
        cdef bint fill
        cdef Py_ssize_t count, i
        cdef Path p

        check_length(op, 13)
        _, _, x_o, y_o, w_o, h_o, fill_o, radius_o, width_o, join_o, tex_o, tex_rect_o, attrs = op

        x = check_number(x_o, "x")
        y = check_number(y_o, "y")
        w = check_non_negative(w_o, "w")
        h = check_non_negative(h_o, "h")
        fill = check_bool(fill_o, "fill")
        radius = check_non_negative(radius_o, "radius")
        width = check_non_negative(width_o, "width")
        join = check_constant(JOINS, join_o, "join")
        tex_mode = check_constant(TEX_MODES, tex_o, "texture coordinate mode")
        check_tex_rect(tex_rect_o, tex_rect)

        rows = self.resolve_attrs(attrs, 4, True)

        if fill:
            if tex_mode == TEX_STROKE:
                tex_mode = TEX_SHAPE
        elif width == 0:
            return 0

        radius = min(radius, w / 2, h / 2)

        if radius > 0:
            segments = arc_segments(self.transformed_radius(radius, 0.0, 0.0, radius), M_PI / 2, self.tolerance)
            count = 4 * (segments + 1)
        else:
            count = 4

        p = Path(count, 1 if fill else 0, tex_mode, self.nvals)

        # The corners, clockwise from the top left, or the centres of the arcs that round them.
        corner_x = [x + radius, x + w - radius, x + w - radius, x + radius]
        corner_y = [y + radius, y + radius, y + h - radius, y + h - radius]

        i = 0

        for corner in range(4):
            for k in range(segments + 1):
                if radius > 0:
                    angle = M_PI + (corner + <double> k / segments) * M_PI / 2
                    px = corner_x[corner] + radius * cos(angle)
                    py = corner_y[corner] + radius * sin(angle)
                else:
                    px = corner_x[corner]
                    py = corner_y[corner]

                # Rounding can put a point of an arc just outside the rectangle.
                px = min(max(px, x), x + w)
                py = min(max(py, y), y + h)

                p.pos[2 * i] = px
                p.pos[2 * i + 1] = py
                p.set_bilinear(i, rows, (px - x) / w if w > 0 else 0.0, (py - y) / h if h > 0 else 0.0)

                i += 1

        if fill:
            p.pos[2 * count] = x + w / 2
            p.pos[2 * count + 1] = y + h / 2
            p.set_bilinear(count, rows, 0.5, 0.5)

        self.finish_path(p, tex_rect if tex_mode == TEX_EXPLICIT else NULL)

        if fill:
            self.fill_convex(p, 0)
        else:
            self.stroke(p, True, width, CAP_BUTT, join, DEFAULT_MITER_LIMIT)

        return 0

    cdef Path part_of_pie(self, Path p, Py_ssize_t before, double before_t, Py_ssize_t first, Py_ssize_t last, Py_ssize_t after, double after_t):
        """
        Returns a path with the outline of part of the finished pie `p`, the last point of whose outline is
        the centre of the pie: a point the fraction `before_t` of the way from the point `before` of the arc
        to the next, if `before` is not -1, the points `first` to `last` of the arc, a point `after_t` of the
        way from the point `after` to the next, if `after` is not -1, and the centre of the pie. The centre
        point that the path is filled around is between its first point, the last of its arc, and the centre
        of the pie.
        """

        cdef Py_ssize_t count = last - first + 2 + (before >= 0) + (after >= 0)
        cdef Py_ssize_t i = 0
        cdef Py_ssize_t j
        cdef int k
        cdef Path rv = Path(count, 1, p.tex_mode, p.nvals)

        if before >= 0:
            rv.copy_between(p, before, before_t, i)
            i += 1

        for j in range(first, last + 1):
            rv.copy_from(p, j, i)
            i += 1

        if after >= 0:
            rv.copy_between(p, after, after_t, i)
            i += 1

        rv.copy_from(p, p.n - 1, i)
        rv.copy_from(p, p.n - 1, count)

        for k in range(2):
            rv.pos[2 * count + k] = (rv.pos[k] + rv.pos[2 * (count - 2) + k] + rv.pos[2 * (count - 1) + k]) / 3
            rv.uv[2 * count + k] = (rv.uv[k] + rv.uv[2 * (count - 2) + k] + rv.uv[2 * (count - 1) + k]) / 3

        return rv

    cdef int fill_reflex_pie(self, Path p, Py_ssize_t segments) except -1:
        """
        Fills the finished pie `p`, which is more than half a turn and so is not convex, whose arc has
        `segments` lines, and returns 1, or returns 0 if it can't be filled this way.

        The pie is filled as three convex pies that share edges. The first and the last reach a quarter turn,
        as it is drawn, from the straight edges of the pie. That is as far as a straight edge is the nearest
        part of the outline, so moving that edge in leaves the right body, and it leaves the middle pie less
        than half a turn.
        """

        cdef Py_ssize_t centre = p.n - 1
        cdef Py_ssize_t k
        cdef Py_ssize_t first = -1, last = -1
        cdef double cx = p.pos[2 * centre]
        cdef double cy = p.pos[2 * centre + 1]
        cdef double ax = p.pos[0] - cx
        cdef double ay = p.pos[1] - cy
        cdef double bx = p.pos[2 * segments] - cx
        cdef double by = p.pos[2 * segments + 1] - cy
        cdef double sign = 1.0 if self.outline_area(p) >= 0 else -1.0
        cdef double here, there, first_t = 0.0, last_t = 0.0
        cdef double fx, fy, lx, ly
        cdef Path part

        # The line of the arc that crosses the quarter turn from the first straight edge, and where.
        for k in range(segments):
            there = ax * (p.pos[2 * k + 2] - cx) + ay * (p.pos[2 * k + 3] - cy)

            if there < 0:
                here = ax * (p.pos[2 * k] - cx) + ay * (p.pos[2 * k + 1] - cy)
                first = k
                first_t = snap_fraction(here / (here - there))
                break

        # The same, a quarter turn back from the last straight edge.
        for k in range(segments - 1, -1, -1):
            here = bx * (p.pos[2 * k] - cx) + by * (p.pos[2 * k + 1] - cy)

            if here < 0:
                there = bx * (p.pos[2 * k + 2] - cx) + by * (p.pos[2 * k + 3] - cy)
                last = k
                last_t = snap_fraction(here / (here - there))
                break

        if first < 0 or last < first or (last == first and last_t < first_t):
            return 0

        # The lines of a very flat pie can turn so far that these are not quarter turns.
        fx = p.pos[2 * first] + first_t * (p.pos[2 * first + 2] - p.pos[2 * first]) - cx
        fy = p.pos[2 * first + 1] + first_t * (p.pos[2 * first + 3] - p.pos[2 * first + 1]) - cy
        lx = p.pos[2 * last] + last_t * (p.pos[2 * last + 2] - p.pos[2 * last]) - cx
        ly = p.pos[2 * last + 1] + last_t * (p.pos[2 * last + 3] - p.pos[2 * last + 1]) - cy

        if not (sign * (ax * fy - ay * fx) > 0 and sign * (lx * by - ly * bx) > 0 and sign * (fx * ly - fy * lx) >= 0):
            return 0

        # Where the fringe goes at each place the pie is divided, from the lines of the arc on both sides of
        # it, so that the parts on either side agree.
        self.split_fringe(p, sign, first, first_t, segments, &fx, &fy)
        self.split_fringe(p, sign, last, last_t, segments, &lx, &ly)

        part = self.part_of_pie(p, -1, 0.0, 0, first, first, first_t)
        part.fringe_given[1] = True
        part.fringe_x[1] = fx
        part.fringe_y[1] = fy
        self.fill_convex(part, SHARED_IN)

        part = self.part_of_pie(p, first, first_t, first + 1, last, last, last_t)
        part.fringe_given[0] = True
        part.fringe_x[0] = fx
        part.fringe_y[0] = fy
        part.fringe_given[1] = True
        part.fringe_x[1] = lx
        part.fringe_y[1] = ly
        self.fill_convex(part, SHARED_IN | SHARED_OUT)

        part = self.part_of_pie(p, last, last_t, last + 1, segments, -1, 0.0)
        part.fringe_given[0] = True
        part.fringe_x[0] = lx
        part.fringe_y[0] = ly
        self.fill_convex(part, SHARED_OUT)

        return 1

    cdef void split_fringe(self, Path p, double sign, Py_ssize_t line, double t, Py_ssize_t segments, double *ox, double *oy) noexcept:
        """
        Stores the offset to the outside of the fringe, for each unit of half its width, from the point the
        fraction `t` of the way along the line that starts at the point `line` of the arc of the pie `p`, which
        has `segments` lines. A point at an end of the line is a corner of the arc, between that line and the
        one it meets there.
        """

        cdef Py_ssize_t a = line
        cdef Py_ssize_t b = line
        cdef double nax, nay, nbx, nby

        ox[0] = 0.0
        oy[0] = 0.0

        if not self.aa > 0:
            return

        if t == 0 and line > 0:
            a = line - 1
        elif t == 1 and line < segments - 1:
            b = line + 1

        edge_normal(p, a, a + 1, sign, &nax, &nay)
        edge_normal(p, b, b + 1, sign, &nbx, &nby)

        self.fringe_offset(nax, nay, nbx, nby, ox, oy)

    cdef int op_arc(self, tuple op) except -1:
        cdef double cx, cy, rx, ry, start, end, sweep, rotation, width, angle, middle
        cdef double ux, uy, vx, vy
        cdef double tex_rect[4]
        cdef double[::1] rows
        cdef int close, cap, join, tex_mode, segments, k
        cdef bint fill, full, pie
        cdef Py_ssize_t count, arc_points
        cdef Path p

        check_length(op, 17)
        _, _, cx_o, cy_o, rx_o, ry_o, start_o, end_o, rotation_o, fill_o, close_o, width_o, cap_o, join_o, tex_o, tex_rect_o, attrs = op

        cx = check_number(cx_o, "center")
        cy = check_number(cy_o, "center")
        rx = check_non_negative(rx_o, "rx")
        ry = check_non_negative(ry_o, "ry")
        start = check_number(start_o, "start")
        end = check_number(end_o, "end")
        rotation = check_number(rotation_o, "rotation") * M_PI / 180.0
        fill = check_bool(fill_o, "fill")
        close = check_constant(CLOSES, close_o, "way of closing an arc")
        width = check_non_negative(width_o, "width")
        cap = check_constant(CAPS, cap_o, "cap")
        join = check_constant(JOINS, join_o, "join")
        tex_mode = check_constant(TEX_MODES, tex_o, "texture coordinate mode")
        check_tex_rect(tex_rect_o, tex_rect)

        rows = self.resolve_attrs(attrs, 0, False)

        # A negative sweep covers the same angles as its reverse.
        sweep = end - start

        if sweep < 0:
            start = end
            sweep = -sweep

        if sweep == 0 or rx == 0 or ry == 0:
            return 0

        full = sweep >= 360

        if fill:
            if close == CLOSE_OPEN:
                close = CLOSE_CHORD

            if tex_mode == TEX_STROKE:
                tex_mode = TEX_SHAPE

        elif width == 0:
            return 0

        # A point of the ellipse is the centre, plus u times the cosine of its angle and v times the sine.
        ux = rx * cos(rotation)
        uy = rx * sin(rotation)
        vx = -ry * sin(rotation)
        vy = ry * cos(rotation)

        if full:
            sweep = 360.0
            segments = turn_segments(self.transformed_radius(ux, uy, vx, vy), self.tolerance)
            arc_points = segments
        else:
            segments = arc_segments(self.transformed_radius(ux, uy, vx, vy), sweep * M_PI / 180.0, self.tolerance)

            # A chord needs two lines to have an inside, and so does a pie that is filled in parts.
            if fill and segments < 2:
                segments = 2

            arc_points = segments + 1

        pie = not full and close == CLOSE_PIE
        count = arc_points + (1 if pie else 0)

        p = Path(count, 1 if fill else 0, tex_mode, self.nvals)

        for k in range(arc_points):
            angle = (start + sweep * k / segments) * M_PI / 180.0

            p.pos[2 * k] = cx + ux * cos(angle) + vx * sin(angle)
            p.pos[2 * k + 1] = cy + uy * cos(angle) + vy * sin(angle)
            p.set_vals(k, rows, 0, 0, 0.0)

        if pie:
            p.pos[2 * arc_points] = cx
            p.pos[2 * arc_points + 1] = cy
            p.set_vals(arc_points, rows, 0, 0, 0.0)

        if fill:
            # A point that the whole outline can be seen from, for the fan to be drawn around.
            middle = (start + sweep / 2) * M_PI / 180.0

            if full:
                p.pos[2 * count] = cx
                p.pos[2 * count + 1] = cy
            elif pie:
                p.pos[2 * count] = cx + (ux * cos(middle) + vx * sin(middle)) / 2
                p.pos[2 * count + 1] = cy + (uy * cos(middle) + vy * sin(middle)) / 2
            else:
                p.pos[2 * count] = ((p.pos[0] + p.pos[2 * arc_points - 2]) / 2 + cx + ux * cos(middle) + vx * sin(middle)) / 2
                p.pos[2 * count + 1] = ((p.pos[1] + p.pos[2 * arc_points - 1]) / 2 + cy + uy * cos(middle) + vy * sin(middle)) / 2

            p.set_vals(count, rows, 0, 0, 0.0)

        self.finish_path(p, tex_rect if tex_mode == TEX_EXPLICIT else NULL)

        if not fill:
            self.stroke(p, full or close != CLOSE_OPEN, width, cap, join, DEFAULT_MITER_LIMIT)
        elif pie and sweep > 180:
            if not self.fill_reflex_pie(p, segments):
                self.fill_polygon(p)
        else:
            self.fill_convex(p, 0)

        return 0

    cdef int op_bezier(self, tuple op) except -1:
        cdef double[::1] source
        cdef double[::1] rows
        cdef int[::1] counts
        cdef double width, length, t, mt, x, y, value
        cdef double weight[4]
        cdef int cap, join, tex_mode, per, degree, k, c, w, steps
        cdef bint fill, closed
        cdef Py_ssize_t n, curves, curve, total, i, first
        cdef Path p

        check_length(op, 11)
        _, _, points, degree_o, fill_o, closed_o, width_o, cap_o, join_o, tex_o, attrs = op

        tex_mode = check_constant(TEX_MODES, tex_o, "texture coordinate mode")
        per = 4 if tex_mode == TEX_EXPLICIT else 2
        source = check_doubles(points, "points", per)
        n = source.shape[0] // per

        if type(degree_o) is not int or degree_o not in (2, 3):
            raise ValueError("The degree of a bezier curve must be 2 or 3, not {!r}.".format(degree_o))

        degree = degree_o

        if n < degree + 1 or (n - 1) % degree:
            raise ValueError("A bezier curve of degree {} needs {} points for each curve, plus 1.".format(degree, degree))

        fill = check_bool(fill_o, "fill")
        closed = check_bool(closed_o, "closed")
        width = check_non_negative(width_o, "width")
        cap = check_constant(CAPS, cap_o, "cap")
        join = check_constant(JOINS, join_o, "join")

        curves = (n - 1) // degree
        rows = self.resolve_attrs(attrs, curves + 1, True)

        if fill:
            if tex_mode == TEX_STROKE:
                tex_mode = TEX_SHAPE
        elif width == 0:
            return 0

        # The number of lines each curve is flattened into, from the transformed length of the lines between
        # its points, which is at least the length of the curve.
        counts = array.array("i", bytes(4 * curves))
        total = 1

        for curve in range(curves):
            first = curve * degree
            length = 0.0

            for k in range(degree):
                x = source[per * (first + k + 1)] - source[per * (first + k)]
                y = source[per * (first + k + 1) + 1] - source[per * (first + k) + 1]
                length += hypot(self.m[0] * x + self.m[1] * y, self.m[3] * x + self.m[4] * y)

            length = ceil(sqrt(length / (2 * self.tolerance)))

            if not length >= 1:
                steps = 1
            elif length > 256:
                steps = 256
            else:
                steps = <int> length

            counts[curve] = steps
            total += steps

        p = Path(total, 0, tex_mode, self.nvals)
        i = 0

        for curve in range(curves + 1):

            # The last anchor is a point of its own, after the points of the last curve.
            if curve == curves:
                first = (curves - 1) * degree
                steps = 1
            else:
                first = curve * degree
                steps = counts[curve]

            for k in range(steps):
                t = 1.0 if curve == curves else <double> k / steps
                mt = 1.0 - t

                if degree == 2:
                    weight = [mt * mt, 2 * mt * t, t * t, 0.0]
                else:
                    weight = [mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t]

                for c in range(per):
                    value = 0.0

                    for w in range(degree + 1):
                        value += weight[w] * source[per * (first + w) + c]

                    if c < 2:
                        p.pos[2 * i + c] = value
                    else:
                        p.uv[2 * i + c - 2] = value

                if curve == curves:
                    p.set_vals(i, rows, curves, curves, 0.0)
                else:
                    p.set_vals(i, rows, curve, curve + 1, t)

                i += 1

        self.finish_path(p, NULL)

        if fill:
            self.fill_polygon(p)
        else:
            self.stroke(p, closed, width, cap, join, DEFAULT_MITER_LIMIT)

        return 0

    cdef Tessellator brush(self, tuple ops, double a, double b, double c, double d):
        """
        Returns a new Tessellator with the settings of this one, that the operations `ops` of a canvas being
        stamped have been applied to. It starts with the transform that has the linear part (`a`, `b`, `c`,
        `d`) and no translation, and with no saved transforms, so what the operations do to the transform
        never reaches this Tessellator.
        """

        cdef Tessellator rv = Tessellator.__new__(Tessellator)

        rv.attr_info = self.attr_info
        rv.defaults = self.defaults
        rv.nvals = self.nvals
        rv.stride = self.stride
        rv.max_points = self.max_points
        rv.max_triangles = self.max_triangles
        rv.width = self.width
        rv.height = self.height
        rv.tolerance = self.tolerance
        rv.aa = self.aa

        rv.is_brush = True
        rv.stack = []
        rv.set_matrix(a, b, 0.0, c, d, 0.0)

        for op in ops:
            rv.apply(op)

        return rv

    cdef int op_stamp(self, tuple op) except -1:
        cdef double[::1] source, turns, values
        cdef unsigned char[::1] given
        cdef Py_ssize_t n, i
        cdef int j, k, base, count, offset, length
        cdef int nvals = self.nvals
        cdef int stride = self.stride
        cdef double *m = self.m
        cdef double turn, c, s, la, lb, lc, ld, tx, ty, x, y, bx, by, dx, dy, moved
        cdef double last_turn = 0.0
        cdef bint conformal, reflected
        cdef Tessellator brush = None
        cdef float *target

        # Stamps inside a stamp would multiply the work of each level, without a limit being reached.
        if self.is_brush:
            raise ValueError("A Canvas that has been stamped on can't be used as a stamp.")

        check_length(op, 6)
        _, _, ops, points, rotations, attrs = op

        if type(ops) is not tuple:
            raise TypeError("The operations of a stamp must be a tuple.")

        source = check_doubles(points, "points", 2)
        n = source.shape[0] // 2

        turns = check_doubles(rotations, "rotation", 1)

        if turns.shape[0] != 1 and turns.shape[0] != n:
            raise ValueError("rotation must be a number, or have one number for each of the {} points.".format(n))

        values = self.resolve_attrs(attrs, n, True)

        # Which of the caller-supplied values this call gives. The rest are those the stamped canvas drew with.
        given = bytearray(nvals)

        for entry in attrs:
            offset, length = self.attr_info[entry[0]]

            for k in range(length):
                given[offset + k] = 1

        if not n:
            return 0

        # Turning a point and then applying a transform that treats every direction alike gives what applying
        # it and then turning the result does, so one set of shapes can be turned for each stamp. Under any
        # other transform a turned shape is a different shape, and has to be made again.
        conformal = is_conformal(m[0], m[1], m[3], m[4])
        reflected = m[0] * m[4] - m[1] * m[3] < 0

        for i in range(n):
            turn = turns[i if turns.shape[0] != 1 else 0]
            c = cos(turn * M_PI / 180.0)
            s = sin(turn * M_PI / 180.0)

            # The transform this stamp is drawn with, as translate and then rotate would have left it.
            la = m[0] * c + m[1] * s
            lb = m[1] * c - m[0] * s
            lc = m[3] * c + m[4] * s
            ld = m[4] * c - m[3] * s
            tx = m[0] * source[2 * i] + m[1] * source[2 * i + 1] + m[2]
            ty = m[3] * source[2 * i] + m[4] * source[2 * i + 1] + m[5]

            check_matrix(la, lb, tx, lc, ld, ty)

            if conformal:
                if brush is None:
                    brush = self.brush(ops, m[0], m[1], m[3], m[4])

                # A reflection reverses the direction things turn in.
                if reflected:
                    s = -s

            elif brush is None or turn != last_turn:
                brush = None
                brush = self.brush(ops, la, lb, lc, ld)
                last_turn = turn

            if self.points + brush.points > self.max_points or self.triangles + brush.triangles > self.max_triangles:
                raise Exception("Canvas has too many points.")

            base = self.points

            # grow always makes a buffer larger, so it is only called for one that is too small.
            if <size_t> (base + brush.points) > self.position_capacity:
                grow(<void **> &self.position, &self.position_capacity, base + brush.points, 2 * sizeof(float))

            if <size_t> (base + brush.points) > self.attribute_capacity:
                grow(<void **> &self.attribute, &self.attribute_capacity, base + brush.points, stride * sizeof(float))

            if <size_t> (self.triangles + brush.triangles) > self.index_capacity:
                grow(<void **> &self.index, &self.index_capacity, self.triangles + brush.triangles, 3 * sizeof(unsigned int))

            for j in range(brush.points):
                bx = brush.position[2 * j]
                by = brush.position[2 * j + 1]

                if conformal:
                    x = c * bx - s * by + tx
                    y = s * bx + c * by + ty
                else:
                    x = bx + tx
                    y = by + ty

                self.position[2 * (base + j)] = x
                self.position[2 * (base + j) + 1] = y

                target = self.attribute + (base + j) * stride
                memcpy(target, brush.attribute + j * stride, stride * sizeof(float))

                # The way a point moves as the fringe widens turns with the stamp.
                if conformal:
                    dx = target[6]
                    dy = target[7]
                    target[6] = c * dx - s * dy
                    target[7] = s * dx + c * dy

                # a_canvas_fringe is between the fourth and fifth caller-supplied values, as add_point stores it.
                for k in range(nvals):
                    if given[k]:
                        target[k + 2 if k < 4 else k + 6] = values[i * nvals + k]

                # As in emit, from where the point is drawn with the nominal fringe.
                if brush.canvas_uv[j]:
                    moved = fringe_motion(self.aa / 2, target[8], target[9])
                    target[0] = (x + target[6] * moved) / self.width
                    target[1] = (y + target[7] * moved) / self.height

            count = 3 * brush.triangles

            for j in range(count):
                self.index[3 * self.triangles + j] = brush.index[j] + base

            self.points += brush.points
            self.triangles += brush.triangles

        return 0

    cdef object transform_point(self, double x, double y):
        """
        Returns the point (`x`, `y`) as the current transform places it on the canvas, raising ValueError if
        that is not a place something can be put.
        """

        cdef double tx = self.m[0] * x + self.m[1] * y + self.m[2]
        cdef double ty = self.m[3] * x + self.m[4] * y + self.m[5]

        if not (isfinite(tx) and isfinite(ty) and fabs(tx) <= LIMIT and fabs(ty) <= LIMIT):
            raise ValueError("The position is too far from the canvas.")

        return tx, ty

    cdef int set_matrix(self, double a, double b, double c, double d, double e, double f) except -1:
        """
        Makes the current transform the one with the given entries, after checking that they are usable.
        """

        check_matrix(a, b, c, d, e, f)

        self.m = [a, b, c, d, e, f]

        return 0

    cdef int op_transform(self, str name, tuple op) except -1:
        cdef double x, y, c, s
        cdef double *m = self.m

        check_length(op, TRANSFORM_OPS[name])

        if name == "translate":
            _, _, x_o, y_o = op
            x = check_number(x_o, "x")
            y = check_number(y_o, "y")

            self.set_matrix(m[0], m[1], m[0] * x + m[1] * y + m[2], m[3], m[4], m[3] * x + m[4] * y + m[5])

        elif name == "scale":
            _, _, x_o, y_o = op
            x = check_number(x_o, "sx")
            y = check_number(y_o, "sy")

            self.set_matrix(m[0] * x, m[1] * y, m[2], m[3] * x, m[4] * y, m[5])

        elif name == "rotate":
            _, _, x_o = op
            x = check_number(x_o, "degrees") * M_PI / 180.0
            c = cos(x)
            s = sin(x)

            self.set_matrix(m[0] * c + m[1] * s, m[1] * c - m[0] * s, m[2], m[3] * c + m[4] * s, m[4] * c - m[3] * s, m[5])

        elif name == "push":
            _, _ = op

            if len(self.stack) >= MAX_STACK:
                raise ValueError("Canvas.push was called more than {} times without a pop.".format(MAX_STACK))

            self.stack.append((m[0], m[1], m[2], m[3], m[4], m[5]))

        else:
            _, _ = op

            if not self.stack:
                raise ValueError("Canvas.pop was called without a matching push.")

            self.m = self.stack.pop()

        return 0

    cdef int apply(self, object op) except -1:
        """
        Checks the operation `op`, and adds what it draws. This is the only way geometry is produced, so
        an operation loaded from a save gets the same checks as one made by a drawing call.

        Raises ValueError or TypeError if `op` is not valid. When this raises, points and triangles may
        have been added, and the caller is responsible for restoring a snapshot.
        """

        if type(op) is not tuple or len(op) < 2:
            raise ValueError("{!r} is not a Canvas operation.".format(op))

        name = op[0]
        version = op[1]

        if version != 1 or type(version) is not int or not isinstance(name, str):
            pass
        elif name == "polyline":
            return self.op_polyline(op)
        elif name == "triangles":
            return self.op_triangles(op)
        elif name == "polygon":
            return self.op_polygon(op)
        elif name == "rect":
            return self.op_rect(op)
        elif name == "arc":
            return self.op_arc(op)
        elif name == "bezier":
            return self.op_bezier(op)
        elif name == "stamp":
            return self.op_stamp(op)
        elif name in TRANSFORM_OPS:
            return self.op_transform(name, op)

        raise ValueError("Unknown Canvas operation {!r}, version {!r}. It may be from a newer version of Ren'Py.".format(name, version))


cdef int check_matrix(double a, double b, double c, double d, double e, double f) except -1:
    """
    Raises ValueError unless the transform x' = a * x + b * y + c, y' = d * x + e * y + f is one a Canvas can
    have: every entry finite, and at most LIMIT in magnitude.
    """

    cdef double[6] m = [a, b, c, d, e, f]
    cdef int i

    for i in range(6):
        if not isfinite(m[i]) or fabs(m[i]) > LIMIT:
            raise ValueError("The transform of a Canvas must stay finite, and at most 1e9 in magnitude.")

    return 0


cdef bint is_conformal(double a, double b, double c, double d) noexcept:
    """
    Returns True if the linear transform x' = a * x + b * y, y' = c * x + d * y treats every direction alike:
    it is a rotation, a uniform scale, a reflection, or several of those, to within a billionth. Its columns
    are then perpendicular and equally long.
    """

    cdef double first = a * a + c * c
    cdef double second = b * b + d * d
    cdef double largest = max(first, second)

    if a * d - b * c == 0:
        return False

    return fabs(first - second) <= CONFORMAL * largest and fabs(a * b + c * d) <= CONFORMAL * largest


cdef void segment(Path p, Py_ssize_t a, Py_ssize_t b, double *dx, double *dy, double *length) noexcept:
    """
    Stores the direction and length of the line from point `a` to point `b` of `p`.
    """

    cdef double x = p.pos[2 * b] - p.pos[2 * a]
    cdef double y = p.pos[2 * b + 1] - p.pos[2 * a + 1]
    cdef double l = hypot(x, y)

    length[0] = l

    if l > 0:
        dx[0] = x / l
        dy[0] = y / l
    else:
        dx[0] = 1.0
        dy[0] = 0.0


cdef double snap_fraction(double t) noexcept:
    """
    Returns `t`, a fraction of the way along a line, as exactly 0.0 or 1.0 if it is within a billionth of it,
    so that a point made from it is either at an end of the line or clear of it.
    """

    if t < 1e-9:
        return 0.0

    if t > 1 - 1e-9:
        return 1.0

    return t


cdef bint is_shared(Py_ssize_t edge, Py_ssize_t n, int shared) noexcept:
    """
    Returns true if the edge that starts at the point `edge` of an outline of `n` points is one of those that
    `shared`, a combination of SHARED_IN and SHARED_OUT, says is shared with another outline.
    """

    return (shared & SHARED_IN and edge == n - 2) or (shared & SHARED_OUT and edge == n - 1)


cdef void edge_normal(Path p, Py_ssize_t a, Py_ssize_t b, double sign, double *nx, double *ny) noexcept:
    """
    Stores the unit normal of the edge from point `a` to point `b` of the outline `p`, pointing out of the
    outline. `sign` is 1.0 if twice the outline's area is positive, and -1.0 if it is negative.
    """

    cdef double dx, dy, length

    segment(p, a, b, &dx, &dy, &length)

    nx[0] = sign * dy
    ny[0] = -sign * dx


################################################################################
# Conversion of arguments
################################################################################

def convert_number(value, what):
    """
    Returns `value` as a float, raising TypeError if it is not a number.
    """

    if isinstance(value, (str, bytes)):
        raise TypeError("{} must be a number, not {!r}.".format(what, value))

    try:
        return float(value)
    except TypeError:
        raise TypeError("{} must be a number, not {!r}.".format(what, value))
    except OverflowError:
        raise ValueError("{} is too large.".format(what))


def convert_point(value, what):
    """
    Returns the point `value` as a pair of floats.
    """

    try:
        x, y = value
    except (TypeError, ValueError):
        raise ValueError("{} must be an (x, y) pair, not {!r}.".format(what, value))

    return convert_number(x, what), convert_number(y, what)


def convert_anchor(value):
    """
    Returns the anchor `value` as an (xanchor, yanchor) tuple, each an int, a float, an absolute, or a
    position as it was given, since which it is decides whether it is a number of pixels or a fraction of
    a size.
    """

    try:
        xanchor, yanchor = value
    except (TypeError, ValueError):
        raise ValueError("anchor must be an (xanchor, yanchor) pair, not {!r}.".format(value))

    for i in (xanchor, yanchor):
        if isinstance(i, renpy.display.position.position):
            check_number(convert_number(i.absolute, "anchor"), "anchor")
            check_number(convert_number(i.relative, "anchor"), "anchor")
            continue

        if isinstance(i, bool) or not isinstance(i, (int, float)):
            raise TypeError("anchor must be made of numbers, not {!r}.".format(i))

        check_number(convert_number(i, "anchor"), "anchor")

    # Text works out where its baseline is only when the anchor is its own, so given here it would be taken
    # as a number of pixels.
    if type(yanchor) is int and yanchor == renpy.text.text.BASELINE:
        raise ValueError("anchor can't be renpy.BASELINE. Give the text the yanchor property instead.")

    return xanchor, yanchor


def convert_points(points, explicit):
    """
    Returns `points`, an iterable of (x, y) points, or of (x, y, u, v) points when `explicit` is true, as a
    flat array of doubles.
    """

    per = 4 if explicit else 2
    rv = array.array("d")

    for point in points:
        try:
            point = tuple(point)
        except TypeError:
            point = ()

        if len(point) != per:
            raise ValueError("Each point must be {}, not {!r}.".format("(x, y, u, v)" if explicit else "(x, y)", point))

        for value in point:
            rv.append(convert_number(value, "A coordinate"))

    return rv


def convert_tex_rect(value):
    """
    Returns `value`, the (u0, v0, u1, v1) texture coordinates a shape's bounding box maps to, as a tuple of
    four floats.
    """

    try:
        value = tuple(value)
    except TypeError:
        value = ()

    if len(value) != 4:
        raise ValueError("tex must be (u0, v0, u1, v1), not {!r}.".format(value))

    return tuple(convert_number(i, "tex") for i in value)


def is_color(value):
    """
    Returns true if `value` is something only a vec4 attribute accepts, a color string or Color object.
    """

    return isinstance(value, (str, renpy.color.Color))


def convert_value(name, kind, value):
    """
    Returns `value`, a single value of the attribute `name` of `kind`, as a tuple of floats.
    """

    if kind == "bool":
        if isinstance(value, bool):
            return (1.0 if value else 0.0,)

        return (1.0 if check_number(convert_number(value, name), name) else 0.0,)

    if kind == "float":
        return (convert_number(value, name),)

    length = KIND_LENGTH[kind]

    if is_color(value):
        if length != 4:
            raise ValueError("{} is a {}, so it can't be given the color {!r}.".format(name, kind, value))

        try:
            return tuple(renpy.color.Color(value).premultiplied)
        except renpy.game.CONTROL_EXCEPTIONS:
            raise
        except Exception:
            raise ValueError("{!r} is not a color that {} can be given.".format(value, name))

    try:
        value = tuple(value)
    except TypeError:
        value = None

    if value is None or len(value) != length:
        raise ValueError("{} must be given {} numbers, not {!r}.".format(name, length, value))

    return tuple(convert_number(i, name) for i in value)


def is_single_value(kind, value):
    """
    Returns true if `value` is a single value for an attribute of `kind`, and false if it is a sequence with
    a value for each point.
    """

    if is_color(value):
        return True

    try:
        value = iter(value)
    except TypeError:
        return True

    if KIND_LENGTH[kind] == 1:
        return False

    for first in value:
        if is_color(first):
            return False

        try:
            iter(first)
        except TypeError:
            return True

        return False

    return False


def rename_color(kwargs):
    """
    Replaces the `color` keyword argument in `kwargs`, which is another name for a_color, with a_color.
    """

    if "color" not in kwargs:
        return

    if "a_color" in kwargs:
        raise TypeError("color is another name for a_color, so only one of them can be given.")

    kwargs["a_color"] = kwargs.pop("color")


def declare_attribute(name, value):
    """
    Returns the (name, kind, default) that declares the attribute `name` with the default `value`.
    """

    if name in RESERVED_ATTRIBUTES:
        raise ValueError("{} is supplied by Canvas, and can't be declared.".format(name))

    if isinstance(value, bool):
        kind = "bool"
    elif is_color(value):
        kind = "vec4"
    else:
        try:
            length = len(value)
        except TypeError:
            kind = "float"
        else:
            if not 2 <= length <= 4:
                raise ValueError("The default of {} must be a bool, a number, 2 to 4 numbers, or a color, not {!r}.".format(name, value))

            kind = "vec{}".format(length)

    if name == "a_color" and kind != "vec4":
        raise ValueError("a_color must be a color or 4 numbers, not {!r}.".format(value))

    default = convert_value(name, kind, value)

    for i in default:
        check_number(i, name)

    return (name, kind, default)


################################################################################
# Canvas
################################################################################

def replay(canvas):
    """
    Returns a new Tessellator that all the operations of `canvas` have been applied to.
    """

    cdef Tessellator rv = Tessellator(canvas)

    ops = canvas._ops

    if type(ops) is not list:
        raise ValueError("The operations of this Canvas are not valid.")

    for op in list(ops):
        rv.apply(op)

    return rv


def tessellate(canvas, replay=False, crop=None):
    """
    :undocumented:

    Returns the geometry of `canvas` as (points, attributes, triangles, layout_offsets). The first three are
    lists with an (x, y) tuple for each point, a tuple of the attribute floats of each point, and a tuple of
    three point indices for each triangle. The last maps each attribute name to the offset of its first
    float. This is for tests.

    `replay`
        If false, the result is the geometry the canvas has now: that of its mesh if one has been built,
        otherwise what its drawing calls have produced so far. If true, the operations of the canvas are
        applied again, and the canvas is not changed.

    `crop`
        If not None, a (left, top, right, bottom) rectangle, and the result is the geometry of the mesh of
        the canvas after the renderer has clipped it to that rectangle.
    """

    cdef Tessellator tess = None
    cdef Mesh2 mesh
    cdef int i, j

    offsets = canvas._layout().offset

    if replay:
        tess = globals()["replay"](canvas)
    elif not canvas._frozen:
        tess = canvas._ensure_tess()
    elif not canvas._built:
        tess = globals()["replay"](canvas)

    if tess is None:
        mesh = canvas._mesh
    elif crop is None:
        return tess.lists() + (offsets,)
    else:
        mesh = tess.make_mesh(canvas._layout())

    if mesh is not None and crop is not None:
        mesh = mesh.crop(Polygon.rectangle(crop[0], crop[1], crop[2], crop[3]))

    if mesh is None:
        return [], [], [], offsets

    stride = mesh.layout.stride

    points = [(mesh.point[i].x, mesh.point[i].y) for i in range(mesh.points)]
    attributes = [tuple([mesh.attribute[i * stride + j] for j in range(stride)]) for i in range(mesh.points)]
    triangles = [(mesh.triangle[3 * i], mesh.triangle[3 * i + 1], mesh.triangle[3 * i + 2]) for i in range(mesh.triangles)]

    return points, attributes, triangles, offsets


def placed(canvas):
    """
    :undocumented:

    Returns a list with a (displayable, pos, anchor, rotate, below) tuple for each displayable that has
    been added to `canvas`, in the order they were added. `pos` is None or the (x, y) point on the canvas
    the displayable was added at, after the transform that was current. `anchor` is None or the anchor
    that was given. This is for tests.
    """

    return list(canvas._placed)


def placed_placement(placement, pos, anchor):
    """
    :undocumented:

    Returns the placement a displayable added to a canvas is laid out with.

    `placement`
        What the get_placement method of the displayable returned.

    `pos`
        None, or the (x, y) point on the canvas that replaces the position of the displayable.

    `anchor`
        None, or the (xanchor, yanchor) that replaces the anchor of the displayable.
    """

    xpos, ypos, xanchor, yanchor, xoffset, yoffset, subpixel = placement

    if pos is not None:
        xpos = renpy.display.core.absolute(pos[0])
        ypos = renpy.display.core.absolute(pos[1])

    if anchor is not None:
        xanchor, yanchor = anchor

    return xpos, ypos, xanchor, yanchor, xoffset, yoffset, subpixel


def build(canvas):
    """
    :undocumented:

    Builds the mesh of `canvas`, as rendering it would, which freezes it. This is for tests.
    """

    canvas._build()


def tessellate_convex(canvas, points, shared=0):
    """
    :undocumented:

    Returns what filling a convex outline adds to an empty canvas with the settings of `canvas`, as
    tessellate returns the geometry of a canvas. This is for tests, as no drawing call fills an arbitrary
    convex outline this way.

    `points`
        The (x, y) points of the outline, in order, followed by a point inside it.

    `shared`
        Which of the edges at the last point of the outline are shared with another outline: 1 for the edge
        that ends there, 2 for the edge that starts there, or 3 for both.
    """

    cdef Tessellator tess = Tessellator(canvas)
    cdef Path p
    cdef Py_ssize_t i

    points = [convert_point(point, "points") for point in points]

    if len(points) < 4:
        raise ValueError("points must have at least three points and a centre.")

    p = Path(len(points) - 1, 1, TEX_CANVAS, tess.nvals, tess.resolve_attrs((), len(points), True))

    for i in range(len(points)):
        p.pos[2 * i] = points[i][0]
        p.pos[2 * i + 1] = points[i][1]

    tess.fill_convex(p, shared)

    return tess.lists() + (canvas._layout().offset,)


class Canvas(renpy.display.displayable.Displayable):
    """
    :doc: canvas class
    :args: (size, tex_coords=Canvas.CANVAS, antialias=1.0, tolerance=0.25, **kwargs)

    A displayable that draws lines and shapes. The drawing methods turn what they draw into a single mesh
    of triangles, which is drawn in one operation by the model-based renderer, using the textures,
    shaders, and uniforms given here or by an enclosing Transform.

    `size`
        A (width, height) tuple giving the size of the canvas, in virtual pixels. Both must be more than 0
        (at least 1e-9).

    `tex_coords`
        How ``a_tex_coord`` is assigned to what is drawn, one of Canvas.CANVAS, Canvas.SHAPE,
        Canvas.STROKE, or Canvas.EXPLICIT. Each method that draws a shape can override this.

    `antialias`
        The width of the fringe drawn around the edges of shapes to smooth them, in pixels of the window. 0
        disables antialiasing.

    `tolerance`
        The largest distance, in virtual pixels, a curve should be from the straight lines that are drawn
        to approximate it. This is a target, as a curve is drawn with a limited number of lines. A
        tolerance less than 0.01 is treated as 0.01.

    Keyword arguments beginning with ``a_`` declare attributes that are supplied to shaders for each vertex.
    The value is the default value of the attribute, and determines its type. ``color`` is another name
    for ``a_color``, here and in the methods that draw. Other keyword arguments are properties, as with
    other displayables.

    All methods except :meth:`copy` return the canvas, making it possible to chain calls.
    """

    CANVAS = "canvas"
    SHAPE = "shape"
    STROKE = "stroke"
    EXPLICIT = "explicit"

    BUTT = "butt"
    SQUARE = "square"
    ROUND = "round"

    MITER = "miter"
    BEVEL = "bevel"

    OPEN = "open"
    PIE = "pie"
    CHORD = "chord"

    # The mesh and what it was built from are rebuilt from the operations after a load.
    nosave = ["_tess", "_mesh", "_built"]

    # Class-level defaults, so that fields added later have a value in a Canvas loaded from an older save.

    # The (width, height) of the canvas.
    _size = (1.0, 1.0)

    # The default texture coordinate mode.
    _tex_coords = "canvas"

    # The width of the fringe, in pixels of what the canvas is drawn to.
    _antialias = 1.0

    # The curve tolerance, in units of the canvas.
    _tolerance = 0.25

    # A tuple of (name, kind, default) for a_color and then each declared attribute, where default is a
    # tuple of floats.
    _attributes = (("a_color", "vec4", (1.0, 1.0, 1.0, 1.0)),)

    # True once the mesh has been built, after which the canvas can't be changed.
    _frozen = False

    # The Tessellator that the drawing calls made so far have been applied to, or None if there is none.
    _tess = None

    # The mesh, or None if it has not been built or there is nothing to draw.
    _mesh = None

    # True once _mesh has been built from the operations, even if there was nothing to draw.
    _built = False

    # A tuple with a (displayable, pos, anchor, rotate, below) tuple for each displayable added to the
    # canvas, as renpy.gl2.canvas.placed describes. The tuple is replaced when one is added, and never
    # changed, so that a save being pickled on another thread, and a copy, see all of an entry or none of it.
    _placed = ()

    # Every canvas also has these fields, which have no class-level default as they are changed in place:
    #
    # _ops
    #     The recorded operations, a list of tuples that start with a name and a version.
    #
    # textures, shaders, uniforms, properties
    #     The renpy.display.model.Texture objects, shader names, uniforms, and GL properties used to draw.

    def __init__(self, size, tex_coords="canvas", antialias=1.0, tolerance=0.25, **kwargs):
        rename_color(kwargs)
        declared = {k: kwargs.pop(k) for k in list(kwargs) if k.startswith("a_")}

        super(Canvas, self).__init__(**kwargs)

        try:
            width, height = size
        except (TypeError, ValueError):
            raise ValueError("The size of a Canvas must be (width, height), not {!r}.".format(size))

        width = check_number(convert_number(width, "width"), "width")
        height = check_number(convert_number(height, "height"), "height")

        if width < MIN_SIZE or height < MIN_SIZE:
            raise ValueError("The width and height of a Canvas must be at least 1e-9.")

        check_constant(TEX_MODES, tex_coords, "texture coordinate mode")
        antialias = check_non_negative(convert_number(antialias, "antialias"), "antialias")
        tolerance = check_number(convert_number(tolerance, "tolerance"), "tolerance")

        attributes = {"a_color": declare_attribute("a_color", (1.0, 1.0, 1.0, 1.0))}

        for name, value in declared.items():
            attributes[name] = declare_attribute(name, value)

        if len(attributes) > MAX_ATTRIBUTES + 1:
            raise ValueError("A Canvas can declare at most {} attributes.".format(MAX_ATTRIBUTES))

        self._size = (width, height)
        self._tex_coords = tex_coords
        self._antialias = antialias
        self._tolerance = max(tolerance, 0.01)
        self._attributes = tuple(attributes.values())

        self._ops = []
        self._placed = ()
        self._frozen = False
        self._tess = None
        self._mesh = None
        self._built = False

        self.textures = []
        self.shaders = []
        self.uniforms = {}
        self.properties = {}

    # These are defined before the property method, which hides the builtin of that name.

    @property
    def size(self):
        """
        The (width, height) of the canvas, in virtual pixels.
        """

        return self._size

    @property
    def tex_coords(self):
        """
        The default texture coordinate mode.
        """

        return self._tex_coords

    @property
    def antialias(self):
        """
        The width of the antialiasing fringe, in pixels of the window.
        """

        return self._antialias

    @property
    def tolerance(self):
        """
        The curve tolerance, in virtual pixels.
        """

        return self._tolerance

    ############################################################################
    # Setup

    def texture(self, displayable, focus=False, main=False, texture_wrap=None):
        """
        :doc: canvas method

        Adds a texture to this canvas, by rendering the given displayable at the size of the canvas. The
        first texture added will be ``tex0``, the second ``tex1``, and so on.

        `focus`
            If true, focus events are passed to the displayable. It's assumed that coordinates relative to
            the canvas map 1:1 with coordinates relative to the displayable.

        `main`
            If true, this is marked as a main child of this displayable, which allows it to be inspected
            using the displayable inspector.

        `texture_wrap`
            If not None, this is the :ref:`gl_texture_wrap GL property <gl-properties>` that will be
            applied to this texture.
        """

        self._check_mutable()
        self.textures.append(renpy.display.model.Texture(displayable, focus, main, False, texture_wrap, True))
        return self

    def shader(self, shader):
        """
        :doc: canvas method

        Adds a shader to this canvas. Once this has been called, the shaders a canvas uses by default are
        no longer used.

        `shader`
            A string giving the name of a shader to use with this canvas.
        """

        self._check_mutable()

        if shader == "-renpy.canvas_fringe":
            raise ValueError("The renpy.canvas_fringe shader can't be removed from a Canvas.")

        self.shaders.append(shader)
        return self

    def uniform(self, name, value):
        """
        :doc: canvas method

        Sets the value of a uniform that is passed to the shaders.

        `name`
            A string giving the name of the uniform to set, including the "u\\_" prefix.

        `value`
            The value of the uniform. Either a float, a 2, 3, or 4 element tuple of floats, or a Matrix.
        """

        self._check_mutable()

        if name == "u_canvas_antialias":
            raise ValueError("u_canvas_antialias is supplied by Canvas, and can't be set.")

        self.uniforms[name] = value
        return self

    def property(self, name, value):
        """
        :doc: canvas method

        Sets the value of a GL property.

        `name`
            A string giving the name of the GL property, including the "gl\\_" prefix.

        `value`
            The value of the GL property.
        """

        self._check_mutable()
        self.properties[name] = value
        return self

    ############################################################################
    # Transforms

    def translate(self, x, y):
        """
        :doc: canvas method

        Moves the origin used by later drawing calls to (`x`, `y`).
        """

        return self._record(("translate", 1, convert_number(x, "x"), convert_number(y, "y")))

    def scale(self, sx, sy=None):
        """
        :doc: canvas method

        Scales the positions and sizes given to later drawing calls by `sx` horizontally and `sy` vertically.
        If `sy` is None, `sx` is used for both. The widths of lines are not scaled.
        """

        if sy is None:
            sy = sx

        return self._record(("scale", 1, convert_number(sx, "sx"), convert_number(sy, "sy")))

    def rotate(self, degrees):
        """
        :doc: canvas method

        Rotates what later drawing calls draw by `degrees` clockwise, around the origin.
        """

        return self._record(("rotate", 1, convert_number(degrees, "degrees")))

    def push(self):
        """
        :doc: canvas method

        Saves the effect of the translate, scale, and rotate calls made so far, so that :meth:`pop` can
        return to it.
        """

        return self._record(("push", 1))

    def pop(self):
        """
        :doc: canvas method

        Returns to what the translate, scale, and rotate calls had done when the matching :meth:`push`
        was called.
        """

        return self._record(("pop", 1))

    ############################################################################
    # Drawing

    def line(self, p0, p1, width=1.0, cap="butt", tex_coords=None, **attrs):
        """
        :doc: canvas method
        :args: (p0, p1, width=1.0, cap=Canvas.BUTT, tex_coords=None, **attrs)

        Draws a line from `p0` to `p1`. An attribute may be given a sequence of two values, one for each end.

        `width`
            The width of the line.

        `cap`
            How the ends are drawn. Canvas.BUTT ends the line at the points, Canvas.SQUARE extends it by
            half its width, and Canvas.ROUND adds a semicircle.
        """

        return self.polyline((p0, p1), width, cap, "miter", 4.0, False, tex_coords, **attrs)

    def polyline(self, points, width=1.0, cap="butt", join="miter", miter_limit=4.0, closed=False, tex_coords=None, **attrs):
        """
        :doc: canvas method
        :args: (points, width=1.0, cap=Canvas.BUTT, join=Canvas.MITER, miter_limit=4.0, closed=False, tex_coords=None, **attrs)

        Draws a line through each of `points` in turn. An attribute may be given a sequence with a value
        for each point.

        `width`
            The width of the line.

        `cap`
            How the ends are drawn, as for :meth:`line`.

        `join`
            How the corners are drawn. Canvas.MITER extends the edges until they meet, Canvas.BEVEL cuts
            the corner off, and Canvas.ROUND rounds it.

        `miter_limit`
            A Canvas.MITER corner that would extend more than this many times half the width from its
            point is drawn as Canvas.BEVEL instead.

        `closed`
            If true, the last point is joined to the first, and there are no ends.
        """

        tex = self._tex_coords if tex_coords is None else tex_coords
        points = convert_points(points, tex == "explicit")

        return self._record((
            "polyline", 1, points, convert_number(width, "width"), cap, join,
            convert_number(miter_limit, "miter_limit"), bool(closed), tex, self._convert_attrs(attrs)))

    def rect(self, x, y, w, h, fill=True, radius=0.0, width=1.0, join="miter", tex_coords=None, tex=(0.0, 0.0, 1.0, 1.0), **attrs):
        """
        :doc: canvas method
        :args: (x, y, w, h, fill=True, radius=0.0, width=1.0, join=Canvas.MITER, tex_coords=None, tex=(0.0, 0.0, 1.0, 1.0), **attrs)

        Draws a rectangle with its top left corner at (`x`, `y`), that is `w` wide and `h` high. An
        attribute may be given a sequence of four values, for the top left, top right, bottom right, and
        bottom left corners, which are blended across the rectangle.

        `fill`
            If true, the rectangle is filled. Otherwise, its outline is drawn as a line.

        `radius`
            The radius of the rectangle's rounded corners. This is limited to half of the smaller of `w`
            and `h`. If 0, the corners are sharp.

        `width`, `join`
            The width of the outline, and how its corners are drawn, as for :meth:`polyline`. These
            are used when `fill` is false.

        `tex`
            In the Canvas.EXPLICIT mode, the (u0, v0, u1, v1) texture coordinates of the top left and bottom
            right corners.
        """

        return self._record((
            "rect", 1, convert_number(x, "x"), convert_number(y, "y"), convert_number(w, "w"), convert_number(h, "h"),
            bool(fill), convert_number(radius, "radius"), convert_number(width, "width"), join,
            self._tex_coords if tex_coords is None else tex_coords, convert_tex_rect(tex), self._convert_attrs(attrs)))

    def circle(self, center, radius, fill=True, width=1.0, tex_coords=None, tex=(0.0, 0.0, 1.0, 1.0), **attrs):
        """
        :doc: canvas method

        Draws a circle of `radius` around `center`, an (x, y) point. Attributes must be single values.

        `fill`
            If true, the circle is filled. Otherwise, its outline is drawn as a line, `width` wide.

        `tex`
            In the Canvas.EXPLICIT mode, the (u0, v0, u1, v1) texture coordinates of the top left and bottom
            right corners of the square around the circle.
        """

        return self._arc(center, radius, radius, 0.0, 360.0, 0.0, fill, "open", width, "butt", "miter", tex_coords, tex, attrs)

    def ellipse(self, center, rx, ry, rotation=0.0, fill=True, width=1.0, tex_coords=None, tex=(0.0, 0.0, 1.0, 1.0), **attrs):
        """
        :doc: canvas method

        Draws an ellipse around `center`, an (x, y) point, with the horizontal radius `rx` and the vertical
        radius `ry`. Attributes must be single values.

        `rotation`
            The number of degrees the ellipse is rotated clockwise around its center.

        `fill`
            If true, the ellipse is filled. Otherwise, its outline is drawn as a line, `width` wide.

        `tex`
            In the Canvas.EXPLICIT mode, the (u0, v0, u1, v1) texture coordinates of the top left and bottom
            right corners of the box around the ellipse.
        """

        return self._arc(center, rx, ry, 0.0, 360.0, rotation, fill, "open", width, "butt", "miter", tex_coords, tex, attrs)

    def arc(self, center, rx, ry, start, end, rotation=0.0, fill=False, close="open", width=1.0, cap="butt", join="miter", tex_coords=None, tex=(0.0, 0.0, 1.0, 1.0), **attrs):
        """
        :doc: canvas method
        :args: (center, rx, ry, start, end, rotation=0.0, fill=False, close=Canvas.OPEN, width=1.0, cap=Canvas.BUTT, join=Canvas.MITER, tex_coords=None, tex=(0.0, 0.0, 1.0, 1.0), **attrs)

        Draws part of the ellipse around `center`, an (x, y) point, with the horizontal radius `rx` and the
        vertical radius `ry`. Attributes must be single values.

        `start`, `end`
            The angles the arc runs between, in degrees clockwise from the positive x axis. The arc covers the
            same part of the ellipse whichever of the two is larger. If they are equal, nothing is drawn, and
            if they differ by 360 or more, the whole ellipse is drawn, without ends.

        `rotation`
            The number of degrees the ellipse is rotated clockwise around its center.

        `fill`
            If true, the shape is filled. Otherwise, it is drawn as a line, using `width`, `cap`, and `join`
            as :meth:`polyline` does.

        `close`
            Canvas.OPEN draws only the arc. Canvas.PIE joins both ends of the arc to the center, making a
            slice of a pie. Canvas.CHORD joins the ends to each other. When `fill` is true, Canvas.OPEN is
            treated as Canvas.CHORD.

        `tex`
            In the Canvas.EXPLICIT mode, the (u0, v0, u1, v1) texture coordinates of the top left and bottom
            right corners of the box around what is drawn.
        """

        return self._arc(center, rx, ry, start, end, rotation, fill, close, width, cap, join, tex_coords, tex, attrs)

    def polygon(self, points, fill=True, width=1.0, join="miter", tex_coords=None, **attrs):
        """
        :doc: canvas method
        :args: (points, fill=True, width=1.0, join=Canvas.MITER, tex_coords=None, **attrs)

        Draws the polygon with corners at each of `points`. The polygon may be concave, but its edges may
        not cross each other. An attribute may be given a sequence with a value for each point.

        `fill`
            If true, the polygon is filled. Otherwise, its outline is drawn as a line, using `width` and
            `join` as :meth:`polyline` does.
        """

        tex = self._tex_coords if tex_coords is None else tex_coords

        if not fill:
            self._check_mutable()
            points = list(points)

            if len(points) < 3:
                raise ValueError("A polygon needs at least 3 points.")

            return self.polyline(points, width, "butt", join, 4.0, True, tex_coords, **attrs)

        return self._record(("polygon", 1, convert_points(points, tex == "explicit"), tex, self._convert_attrs(attrs)))

    def bezier(self, points, degree=3, fill=False, closed=False, width=1.0, cap="butt", join="miter", tex_coords=None, **attrs):
        """
        :doc: canvas method
        :args: (points, degree=3, fill=False, closed=False, width=1.0, cap=Canvas.BUTT, join=Canvas.MITER, tex_coords=None, **attrs)

        Draws one or more bezier curves, each starting where the one before it ends.

        `points`
            The points of the curves. The first curve starts at the first point, and each curve is then given
            by `degree` more points: its control points, and then the point it ends at.

        `degree`
            3 for cubic curves, which have two control points each, or 2 for quadratic curves, which have one.

        `fill`
            If true, the area inside the curves is filled, which must not cross itself. Otherwise, the curves
            are drawn as a line, using `width`, `cap`, and `join` as :meth:`polyline` does.

        `closed`
            If true, a straight line joins the end of the last curve to the start of the first.

        An attribute may be given a sequence with a value for the start of the first curve, and for the end of
        each curve. The values are blended along each curve.
        """

        tex = self._tex_coords if tex_coords is None else tex_coords

        return self._record((
            "bezier", 1, convert_points(points, tex == "explicit"), degree, bool(fill), bool(closed),
            convert_number(width, "width"), cap, join, tex, self._convert_attrs(attrs)))

    def triangles(self, points, indices=None, tex_coords=None, **attrs):
        """
        :doc: canvas method

        Draws triangles between `points`, without antialiasing. An attribute may be given a sequence with
        a value for each point.

        `indices`
            If None, each three points make a triangle. Otherwise, a sequence of indexes into `points`, each
            three of which make a triangle.
        """

        tex = self._tex_coords if tex_coords is None else tex_coords
        points = convert_points(points, tex == "explicit")

        if indices is not None:
            try:
                indices = array.array("I", indices)
            except OverflowError:
                raise ValueError("indices must not be negative, or too large.")

        return self._record(("triangles", 1, points, indices, tex, self._convert_attrs(attrs)))

    def stamp(self, canvas, points, rotation=0.0, **attrs):
        """
        :doc: canvas method

        Draws what has been drawn on `canvas`, another Canvas, once at each of `points`. The shapes are made
        once and then copied, so this is much faster than drawing them again for each point, and is the way
        to draw many copies of a shape. The exception is a canvas that has been scaled by different amounts
        horizontally and vertically, where the shapes are made again whenever the rotation differs from that
        of the stamp before, so stamps with the same rotation should be next to each other.

        `canvas`
            The Canvas to stamp. Only what has been drawn on it so far is used, with the origin of that
            canvas placed at each point. Its size, antialiasing, tolerance, textures, shaders, uniforms, and
            properties are ignored, and those of this canvas apply, but its shapes keep the texture
            coordinate mode they were drawn with. It must declare the same attributes, with
            the same defaults, as this canvas, and nothing may have been stamped on it. Stamping a canvas
            does not display it, so it can still be drawn on, which doesn't change what was stamped.

        `points`
            The (x, y) points to stamp at. These are always pairs, as texture coordinates come from `canvas`.

        `rotation`
            The number of degrees each stamp is rotated clockwise around its point. Either a number, or a
            sequence with a number for each point.

        An attribute may be given a single value, or a sequence with a value for each point. An attribute
        that is given replaces the value everything in the stamp was drawn with. One that is not given keeps
        the values `canvas` was drawn with.

        Each stamp looks as if :meth:`translate` and :meth:`rotate` had been called and the shapes drawn
        again, apart from the following. Calls to translate, scale, rotate, push, and pop that were made on
        `canvas` have no effect on this canvas. A curve may be drawn with slightly more or fewer lines. And
        the shapes are made near the origin with limited precision, so `canvas` should be drawn on near its
        origin. With Canvas.CANVAS, texture coordinates are those of where each stamp is on this canvas.
        """

        self._check_mutable()

        if not isinstance(canvas, Canvas):
            raise ValueError("stamp must be given a Canvas, not {!r}.".format(canvas))

        # The operations are drawn with the attributes of this canvas, so a default that differed would change
        # what an operation that does not give the attribute draws.
        if {name: (kind, default) for name, kind, default in canvas._attributes} != {name: (kind, default) for name, kind, default in self._attributes}:
            raise ValueError("A Canvas that is stamped must declare the same attributes, with the same defaults, as the Canvas it is stamped on.")

        # The tuples in the list are never changed, so this is what the canvas draws now.
        ops = tuple(canvas._ops)

        for op in ops:
            if type(op) is tuple and op and op[0] == "stamp":
                raise ValueError("A Canvas that has been stamped on can't be used as a stamp.")

        points = convert_points(points, False)

        try:
            each = iter(rotation) if not isinstance(rotation, (str, bytes)) else None
        except TypeError:
            each = None

        if each is None:
            rotations = array.array("d", [convert_number(rotation, "rotation")])
        else:
            rotations = array.array("d", [convert_number(i, "rotation") for i in each])

            if len(rotations) != len(points) // 2:
                raise ValueError("rotation must be a number, or have one number for each of the {} points.".format(len(points) // 2))

        return self._record(("stamp", 1, ops, points, rotations, self._convert_attrs(attrs)))

    def add(self, displayable, pos=None, anchor=None, rotate=0.0, below=False):
        """
        :doc: canvas method

        Adds a displayable to the canvas, drawn over or under everything the drawing methods draw. This
        is how text and images are put on a canvas, such as the labels of a graph.

        `displayable`
            The displayable to add. It is not interactive, and is offered the size of the canvas.
            Shaders and uniforms given to the canvas are not used to draw it, but those of a Transform
            the canvas is in are.

        `pos`
            If not None, the (x, y) point to place the displayable at. As with the drawing methods, the
            current transform applies to the point. It does not apply to the displayable, which is not
            scaled or rotated by it, and transforms made later do not move it. This replaces the
            :propref:`xpos` and :propref:`ypos` of the displayable.

            If None, the displayable is placed inside the canvas using its own position, as it would be
            in a fixed the size of the canvas. The current transform has no effect on that.

        `anchor`
            If not None, an (xanchor, yanchor) tuple giving the point of the displayable that is placed
            at its position, replacing its :propref:`xanchor` and :propref:`yanchor`. As usual, a float
            is a fraction of the size of the displayable, and an integer is a number of pixels. If None,
            the anchor of the displayable is used. To place text by its baseline, give the text a
            :propref:`yanchor` of renpy.BASELINE, and leave this as None.

        `rotate`
            The number of degrees the displayable is rotated clockwise, around its anchor.

        `below`
            If true, the displayable is drawn under what the drawing methods draw. If false, the
            default, it is drawn over it. In both cases, a displayable is drawn over those added before
            it.

        The :propref:`xoffset`, :propref:`yoffset`, and :propref:`subpixel` properties of the displayable
        always apply. Displayables that have been added to a canvas are not drawn when :meth:`stamp` is
        given that canvas.
        """

        cdef Tessellator tess

        self._check_mutable()

        displayable = renpy.easy.displayable(displayable)

        if not isinstance(displayable, renpy.display.displayable.Displayable):
            raise ValueError("add must be given a displayable, not {!r}.".format(displayable))

        if anchor is not None:
            anchor = convert_anchor(anchor)

        rotate = check_number(convert_number(rotate, "rotate"), "rotate")
        below = bool(check_bool(below, "below"))

        if pos is not None:
            x, y = convert_point(pos, "pos")
            tess = self._ensure_tess()
            pos = tess.transform_point(check_number(x, "pos"), check_number(y, "pos"))

        self._placed = self._placed + ((displayable, pos, anchor, rotate, below),)

        return self

    def text(self, text, pos=None, anchor=None, rotate=0.0, below=False, **properties):
        """
        :doc: canvas method

        Adds text to the canvas. This creates a :func:`Text` displayable from `text` and `properties`,
        and gives it to :meth:`add` with the other arguments, which are described there. ::

            canvas.text("Sales", (200, 10), anchor=(0.5, 0.0), size=18, color="#000")

        As `properties` are those of the Text, ``color`` here is the color of the text, not ``a_color``.
        """

        self._check_mutable()

        return self.add(renpy.text.text.Text(text, **properties), pos, anchor, rotate, below)

    def copy(self):
        """
        :doc: canvas method

        Returns a new canvas that draws what this one does, and that can be drawn to even if this one has
        been displayed.
        """

        rv = self._copy()
        rv._frozen = False

        return rv

    ############################################################################
    # Internals

    def _check_mutable(self):
        """
        Raises an exception if this canvas can no longer be changed.
        """

        if self._frozen:
            raise Exception("This Canvas has been rendered, and can no longer be changed. Use copy() to make a new one.")

    def _convert_attrs(self, attrs):
        """
        Returns the attribute keyword arguments `attrs` of a drawing call as they are recorded: a tuple of
        (name, per_point, array of doubles).
        """

        kinds = {name: kind for name, kind, _default in self._attributes}
        rv = []

        rename_color(attrs)

        for name, value in attrs.items():
            if name not in kinds:
                if name.startswith("a_"):
                    raise ValueError("{} is not an attribute declared by this Canvas.".format(name))

                raise TypeError("{!r} is not an argument of this Canvas method.".format(name))

            kind = kinds[name]
            data = array.array("d")

            # An iterator can only be looked at once.
            if not is_color(value) and not isinstance(value, (list, tuple)):
                try:
                    value = list(value)
                except TypeError:
                    pass

            if is_single_value(kind, value):
                data.extend(convert_value(name, kind, value))
                rv.append((name, False, data))
            else:
                for i in value:
                    data.extend(convert_value(name, kind, i))

                rv.append((name, True, data))

        return tuple(rv)

    def _arc(self, center, rx, ry, start, end, rotation, fill, close, width, cap, join, tex_coords, tex, attrs):
        """
        Records the operation that circle, ellipse, and arc share.
        """

        cx, cy = convert_point(center, "center")

        return self._record((
            "arc", 1, cx, cy, convert_number(rx, "rx"), convert_number(ry, "ry"), convert_number(start, "start"),
            convert_number(end, "end"), convert_number(rotation, "rotation"), bool(fill), close,
            convert_number(width, "width"), cap, join, self._tex_coords if tex_coords is None else tex_coords,
            convert_tex_rect(tex), self._convert_attrs(attrs)))

    def _ensure_tess(self):
        """
        Returns the Tessellator that drawing calls are applied to, creating it from the recorded operations
        if there is none.
        """

        if self._tess is None:
            self._tess = replay(self)

        return self._tess

    def _record(self, op):
        """
        Applies the operation `op` and records it. If that fails, the canvas is left as it was.
        """

        cdef Tessellator tess

        self._check_mutable()

        tess = self._ensure_tess()
        state = tess.snapshot()

        try:
            tess.apply(op)
            self._ops.append(op)
        except BaseException:
            tess.restore(state)
            raise

        return self

    def _layout(self):
        """
        Returns a new AttributeLayout that describes the attributes of each vertex.
        """

        rv = AttributeLayout()
        rv.add_attribute("a_tex_coord", 2)

        for i, (name, kind, _default) in enumerate(self._attributes):
            rv.add_attribute(name, KIND_LENGTH[kind])

            if not i:
                rv.add_attribute("a_canvas_fringe", 4)

        return rv

    def _build(self):
        """
        Builds the mesh, if it has not been built, and freezes the canvas. If this fails, nothing is changed.
        """

        cdef Tessellator tess

        if self._built:
            return

        tess = self._tess

        if tess is None:
            tess = replay(self)

        mesh = tess.make_mesh(self._layout())

        if not self._frozen:
            self._placed = self._duplicate_placed()

        self._mesh = mesh
        self._built = True
        self._frozen = True
        self._tess = None

    def _duplicate_placed(self):
        """
        Returns what _placed should be once the canvas is displayed. A displayable that keeps state as it is
        shown, such as text that is displayed slowly, is replaced by a copy, so that the state is not shared
        with the other places the displayable is used. This waits until the canvas is displayed, as
        duplicating a reference to an image looks the image up, and a canvas can be made before the image
        is defined.
        """

        rv = []

        for entry in self._placed:
            d = entry[0]

            if d._duplicatable:
                d = d._duplicate(None)
                d._unique()

            rv.append((d,) + entry[1:])

        return tuple(rv)

    def _shaders(self):
        """
        Returns a tuple of the names of the shaders that are used to draw the canvas.
        """

        if self.shaders:
            # A canvas that was saved can have a shader that the shader method did not check.
            return tuple(dict.fromkeys(
                ["renpy.canvas_fringe"] + [i for i in self.shaders if i != "-renpy.canvas_fringe"]))

        if self.textures:
            return ("renpy.canvas_fringe", "renpy.canvas", "renpy.canvas_texture")

        return ("renpy.canvas_fringe", "renpy.canvas")

    def __getstate__(self):
        rv = super(Canvas, self).__getstate__()

        # A save is pickled on another thread, which must not iterate a container that a drawing call is
        # adding to.
        rv["_ops"] = list(self._ops)
        rv["textures"] = list(self.textures)
        rv["shaders"] = list(self.shaders)
        rv["uniforms"] = dict(self.uniforms)
        rv["properties"] = dict(self.properties)

        return rv

    def after_setstate(self):
        self._tess = None
        self._mesh = None
        self._built = False

    def predict_shaders(self, shaders):
        renpy.gl2.gl2shadercache.predict_shader(shaders + self._shaders())

        if not self._placed:
            return ()

        # Textures are drawn with no shaders from outside the canvas, and added displayables with all of
        # them. The textures are queued here, with no shaders, so that what is returned only reaches the
        # added displayables.
        for i in self.textures:
            renpy.display.predict.displayable(i.displayable)

        return shaders

    def find_focusable(self, callback, focus_name):
        # Added displayables get no events, so they must not be found, and so given the focus. This is
        # Displayable.find_focusable, without them.
        focus_name = self.focus_name or focus_name

        if self.focusable:
            callback(self, focus_name)
        elif self.focusable is not None:
            callback(None, focus_name)

        for i in self.textures:
            i.displayable.find_focusable(callback, focus_name)

    def _handles_event(self, event):
        for i in self.textures:
            if i.displayable._handles_event(event):
                return True

        return False

    def set_style_prefix(self, prefix, root):
        super(Canvas, self).set_style_prefix(prefix, root)

        for i in self.textures:
            i.displayable.set_style_prefix(prefix, False)

        for entry in self._placed:
            entry[0].set_style_prefix(prefix, False)

    def _in_current_store(self):
        textures = []

        changed = False

        for old in self.textures:
            new = old._in_current_store()
            changed |= old is not new
            textures.append(new)

        placed = []

        for entry in self._placed:
            new = entry[0]._in_current_store()
            changed |= entry[0] is not new
            placed.append((new,) + entry[1:])

        if not changed:
            return self

        rv = self._copy()
        rv.textures = textures
        rv._placed = tuple(placed)

        # Copying drops the mesh, which never changes and so can be shared.
        rv._mesh = self._mesh
        rv._built = self._built

        return rv

    def visit(self):
        return [i.displayable for i in self.textures] + [entry[0] for entry in self._placed]

    def render(self, width, height, st, at):
        model = self._render_model(st, at)

        # A render with a mesh draws its children as the textures of that mesh, so displayables that are
        # drawn over or under the mesh have to be children of another render.
        if not self._placed:
            return model

        width, height = self._size
        rv = renpy.display.render.Render(width, height)

        for entry in self._placed:
            if entry[4]:
                self._blit_placed(rv, entry, st, at)

        rv.blit(model, (0, 0))

        for entry in self._placed:
            if not entry[4]:
                self._blit_placed(rv, entry, st, at)

        return rv

    def _blit_placed(self, rv, entry, st, at):
        """
        Renders the displayable of `entry`, an entry of _placed, and draws it to the Render `rv`, which is
        the size of the canvas.
        """

        d, pos, anchor, rotate, _below = entry

        width, height = self._size
        cr = renpy.display.render.render(d, width, height, st, at)

        placement = placed_placement(d.get_placement(), pos, anchor)
        x, y = renpy.display.displayable.place(width, height, cr.width, cr.height, placement)

        subpixel = placement[6]

        if not rotate:
            if subpixel:
                rv.subpixel_blit(cr, (x, y), focus=False, main=False)
            else:
                rv.blit(cr, (x, y), focus=False, main=False)

            return

        # The displayable is laid out as it would be without the rotation, including being moved to whole
        # pixels, and then turned around the point of it that its anchor gives.
        if not subpixel:
            x = int(x)
            y = int(y)

        compute_raw = renpy.display.core.absolute.compute_raw

        ax = compute_raw(placement[2] or 0, cr.width)
        ay = compute_raw(placement[3] or 0, cr.height)

        Matrix = renpy.display.matrix.Matrix

        turned = renpy.display.render.Render(width, height)
        turned.reverse = Matrix.offset(x + ax, y + ay, 0) * Matrix.rotate(0, 0, rotate) * Matrix.offset(-ax, -ay, 0)
        turned.forward = turned.reverse.inverse()
        turned.subpixel_blit(cr, (0, 0), focus=False, main=False)

        rv.blit(turned, (0, 0), focus=False, main=False)

    def _render_model(self, st, at):
        """
        Returns the Render that draws the mesh of this canvas.
        """

        if not renpy.display.render.models:
            raise Exception("The Canvas displayable may only be used when model-based rendering is active.")

        self._build()

        width, height = self._size
        rv = renpy.display.render.Render(width, height)

        if self._mesh is None:
            return rv

        renders = [renpy.display.im.render_for_texture(i.displayable, width, height, st, at) for i in self.textures]

        for i, (cr, t) in enumerate(zip(renders, self.textures)):
            rv.blit(cr, (0, 0), focus=t.focus, main=t.main)

            if t.texture_wrap is not None:
                rv.add_property("texture_wrap_tex{}".format(i), t.texture_wrap)

        rv.mesh = self._mesh

        for i in self._shaders():
            rv.add_shader(i)

        for k, v in self.uniforms.items():
            rv.add_uniform(k, v)

        # The width of the fringe the mesh was built with, which the shader needs to move its points.
        rv.add_uniform("u_canvas_antialias", self._antialias)

        for k, v in self.properties.items():
            rv.add_property(k, v)

        return rv
