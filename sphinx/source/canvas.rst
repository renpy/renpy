.. _canvas:

Canvas Displayable
==================

The Canvas displayable draws lines and shapes, such as rectangles, circles,
arcs, polygons, and bezier curves. Everything drawn on a canvas becomes part of
a single mesh, which Ren'Py draws in one operation, so a canvas with thousands
of shapes is drawn quickly, and stays sharp when the window is resized or the
canvas is zoomed. A canvas can be drawn with flat or blended colors, with a
texture, or with your own shaders. For example::

    init python:

        def gauge(fraction):
            c = Canvas((200, 200))

            # The track, and then the part of it that is filled.
            c.circle((100, 100), 80, fill=False, width=12, color="#444")
            c.arc((100, 100), 80, 80, -90, -90 + 360 * fraction, width=12,
                cap=Canvas.ROUND, color="#0c8")

            return c

    screen gauge(fraction):
        add gauge(fraction) align (0.5, 0.5)

A canvas is drawn on by calling its methods. Once a canvas has been displayed,
it can't be changed, and calling a method that would change it raises an
exception. To change what's drawn, make a new canvas, or call
:meth:`Canvas.copy` and draw on the copy. Calls that draw on a canvas are not
undone by rollback, so a canvas stored in a variable should be completely
drawn by the statement that creates it.

A canvas is drawn by the model-based renderer. :doc:`model` describes the
meshes, shaders, and attributes that are mentioned here.

.. include:: inc/canvas

Attributes and Colors
---------------------

Each vertex of a canvas's mesh has attributes that are given to the shaders.
Every canvas has the ``a_color`` attribute, the color that the default shaders
draw with. More attributes can be declared by giving the Canvas keyword
arguments that begin with ``a_``. The value given is the default value of the
attribute, and determines its type:

* True or False declares a ``float`` that is 1.0 or 0.0.
* A number declares a ``float``.
* A sequence of 2, 3, or 4 numbers declares a ``vec2``, ``vec3``, or ``vec4``.
* A color, given as a string like ``"#f80"`` or a :class:`Color`, declares a
  ``vec4``.

At most 12 attributes can be declared. ``a_color`` can be declared to change
its default, which is opaque white. A shader that uses an attribute must
declare it with the type given here.

``color`` is another name for ``a_color``, wherever an attribute can be given,
so ``color="#f00"`` draws in red. Only one of the two can be given at a time.

Each method that draws takes the attributes as keyword arguments. A method
that draws a shape uses the default of each attribute it's not given, while
:meth:`Canvas.stamp` leaves an attribute it's not given as it was drawn. An
attribute that is a ``vec4`` can always be given a color, which is converted
to premultiplied alpha.
An attribute given as numbers is used as it is, so a color given as numbers
should already be premultiplied.

Most methods also let an attribute be given a sequence of values, such as one
for each point of a line or each corner of a rectangle, which are blended
between those points::

    # A line that fades out along its length.
    c.line((0, 50), (200, 50), width=4, color=["#fff", "#fff0"])

Texture Coordinates
-------------------

The `tex_coords` argument of Canvas, which each method that draws a shape
can override, selects how the ``a_tex_coord`` attribute of each vertex is
determined:

``Canvas.CANVAS``
    The position of the vertex on the canvas, where (0.0, 0.0) is the top
    left corner of the canvas and (1.0, 1.0) the bottom right. A texture
    added with :meth:`Canvas.texture` shows through whatever is drawn, as if
    the shapes were holes cut in a sheet that covered it. This is the default.

``Canvas.SHAPE``
    The position of the vertex in the bounding box of the points given to the
    call that drew it, before the canvas's transform is applied, so that each
    shape shows the whole texture. When the bounding box has no width or no
    height, that coordinate is 0.0.

``Canvas.STROKE``
    For lines, the first coordinate is the distance along the line, in virtual
    pixels and starting from 0.0 in each call, and the second goes from 0.0 on
    one side of the line to 1.0 on the other. This makes it possible for a
    shader to draw dashes or to repeat a texture along a line. Filled shapes
    and :meth:`Canvas.triangles` use Canvas.SHAPE instead.

``Canvas.EXPLICIT``
    The coordinates are given by the caller. Each point given to a method
    that draws a shape is (x, y, u, v) rather than (x, y), and methods that
    are not given points,
    like :meth:`Canvas.rect` and :meth:`Canvas.circle`, take a `tex` argument
    giving the coordinates of the corners of the shape's bounding box.

Stamps
------

:meth:`Canvas.stamp` draws everything that has been drawn on another canvas
at each of a list of points, optionally rotated, and optionally with its own
attribute values at each point. The shapes are only worked out once, so this
is the fastest way to draw many copies of the same thing, such as the
particles of an effect or the points of a chart. The result is still part of
the one mesh::

    init python:

        def stars(points, colors):
            star = Canvas((40, 40))
            star.polygon([ (0, -20), (6, -6), (20, 0), (6, 6),
                (0, 20), (-6, 6), (-20, 0), (-6, -6) ])

            c = Canvas((1280, 720))
            c.stamp(star, points, color=colors)

            return c

The canvas that is stamped should be drawn around its origin, (0, 0), which
is placed at each point. Only what has been drawn on it is used. Its size,
`antialias`, `tolerance`, textures, and shaders are ignored, and those of the
canvas it's stamped on apply, though its shapes keep the texture coordinate
mode they were drawn with. Text and displayables that were added to it are
not stamped. The two canvases must declare the same attributes, with the same
defaults, and a canvas that has itself been stamped on can't be stamped.

A stamp looks the same as its shapes would if they had been drawn in place,
though a curve may be made of slightly more or fewer lines. When the canvas
that's stamped on has been scaled by different amounts horizontally and
vertically, the shapes have to be worked out again each time the rotation
changes from one stamp to the next, so stamps with the same rotation should
be next to each other in the list.

Text and Displayables
---------------------

A canvas draws shapes, not text. To label what's been drawn,
:meth:`Canvas.text` adds text to the canvas, and :meth:`Canvas.add` adds any
other displayable, such as an image. Both take the point to place it at, which
the current transform applies to, like the points of a shape. This makes it
possible to use the same coordinates for the shapes and for their labels::

    init python:

        def chart(values):
            c = Canvas((440, 260))

            c.text("Sales", xalign=0.5, size=18)
            c.text("Units", (12, 130), anchor=(0.5, 0.5), rotate=-90, size=14)

            # From here on, (0, 0) is the bottom left of the chart, and y
            # increases upwards.
            c.translate(40, 230)
            c.scale(1, -1)

            c.polyline([ (0, 200), (0, 0), (380, 0) ], width=2)

            for i in range(0, 201, 50):
                c.line((-5, i), (0, i), width=2)
                c.text(str(i), (-8, i), anchor=(1.0, 0.5), size=14)

            for i, value in enumerate(values):
                c.rect(20 + 60 * i, 0, 40, value, color="#0c8")
                c.text(str(value), (40 + 60 * i, value + 4), anchor=(0.5, 1.0), size=14)

            return c

The transform only moves the point. What is added is never scaled, flipped, or
rotated by it, so text stays upright and at its own size, as it does in the
example even though the canvas has been flipped. The `rotate` argument turns
what is added around its anchor.

The `anchor` argument gives the point of the text or displayable that goes at
the position, as the :propref:`anchor` style property does. When `anchor` or
the position is not given, the displayable's own position properties are used
in its place, with the displayable placed inside the canvas as it would be in a
:ref:`fixed <sl-fixed>` of the same size. The title in the example is placed
by its :propref:`xalign`. Text is placed by its baseline by giving it a
:propref:`yanchor` of renpy.BASELINE, and no `anchor`.

Everything added to a canvas is drawn either over or under all of the shapes,
which the `below` argument chooses, and can't be drawn between two shapes.
What is added is not interactive, so a button added to a canvas can't be
clicked. Text wraps at the width of the canvas.

The shaders, uniforms, and textures given to a canvas only draw its shapes.
Those of a :func:`Transform` that the canvas is shown in apply to what was
added as well, as they would to the children of any displayable. A shader that
uses ``v_canvas_coverage``, or an attribute the canvas declares, can't draw
text or images, so it must be given with :meth:`Canvas.shader` when anything
has been added to the canvas.

Shaders and Antialiasing
------------------------

A canvas that has not been given a shader is drawn with the ``renpy.canvas``
shader part, which draws each shape in its ``a_color``. If the canvas has been
given a texture, the ``renpy.canvas_texture`` part is also used, which
multiplies the color by ``tex0``. Calling :meth:`Canvas.shader` replaces both,
though either can be given to it by name.

The edges of what's drawn are smoothed by surrounding them with a narrow
fringe. Every canvas is also drawn with the ``renpy.canvas_fringe`` shader
part, whatever other shaders it has been given. This part moves the vertices
of the fringe so that it's the same number of pixels wide however large the
canvas is drawn, and sets ``v_canvas_coverage``, a ``float`` that goes from
1.0 to 0.0 across the fringe. It's also less than 1.0 for a line that is
thinner than the fringe, and for a rectangle, circle, ellipse, or filled arc
that is, so that these fade as they become too small to see. A filled polygon
or bezier curve doesn't fade this way. The ``renpy.canvas`` shader part
multiplies the color by it. A shader that replaces ``renpy.canvas`` should do
the same to its own premultiplied color, in its fragment shader or in a
vertex shader with a priority of more than 10, or the fringe will make
everything a little larger::

    init python:

        renpy.register_shader("example.stripes", variables="""
            out float v_canvas_coverage;
            in float a_stripes;
            in vec2 a_tex_coord;
            out float v_stripes;
            out vec2 v_tex_coord;
        """, vertex_300="""
            v_stripes = a_stripes;
            v_tex_coord = a_tex_coord;
        """, fragment_300="""
            float stripe = step(0.5, fract(v_tex_coord.x * v_stripes));
            fragment_color = vec4(stripe, stripe, stripe, 1.0) * v_canvas_coverage;
        """)

        def striped():
            c = Canvas((300, 100), tex_coords=Canvas.SHAPE, a_stripes=4.0)
            c.shader("example.stripes")
            c.rect(0, 0, 140, 100, radius=20)
            c.rect(160, 0, 140, 100, radius=20, a_stripes=8.0)
            return c

The `antialias` argument is the width of the fringe, in pixels of the window
the game is drawn in, or of the texture when the canvas is drawn into one. The
fringe stays that wide when the window changes size, and when a
:func:`Transform` zooms the canvas, so a canvas that is zoomed in keeps sharp
edges. There are a few limits to this:

* When a canvas is stretched by different amounts horizontally and vertically,
  or is shown in perspective, the fringe is only about that wide, and is wider
  along some edges than others.
* A line with flat or square ends that is shorter than `antialias` units of
  the canvas has softer edges than it should when it's zoomed in, and is
  faint if it's also thinner than that. Draw longer lines, or use round
  ends, for what will be zoomed.
* Where a :tpref:`crop` or a viewport cuts through a shape, the cut can be up
  to the width of the fringe to either side of where it should be. It can be
  several pixels past it where it cuts through a corner sharper than about 30
  degrees, such as the point of a narrow pie slice or the inside of a line
  that turns back on itself.
* When a canvas is drawn much smaller than its size, rounded corners smaller
  than a pixel may be drawn a little too dark in colors that aren't opaque.

The ``renpy.canvas_fringe`` shader part can't be removed from a canvas, and
the ``u_canvas_antialias`` uniform it uses can't be set with
:meth:`Canvas.uniform`. A Transform that removes the part from a canvas it
contains makes the edges of the canvas the wrong width.

Limits
------

* A canvas that declares no attributes can have about 6,700,000 triangles and
  13,400,000 vertices. Each component of a declared attribute lowers both
  limits, to about 1,150,000 triangles and 2,300,000 vertices for a canvas
  that declares twelve ``vec4`` attributes. A call that would go over
  either limit raises an exception, and draws nothing.
* Coordinates, sizes, and attribute values must be finite, and no more than
  1e9 in magnitude.
* :meth:`Canvas.push` can save up to 64 transforms at a time.
* The edges of a filled polygon or bezier curve must not cross each other. If
  they do, something is drawn, but not the shape that was wanted. The time
  taken to fill one grows quickly with the number of points, so shapes with
  thousands of points should be drawn in pieces, or with
  :meth:`Canvas.triangles`.
* The `tolerance` is a target. Each curve is drawn with a limited number of
  lines, so a very large curve can be further from its true shape.
