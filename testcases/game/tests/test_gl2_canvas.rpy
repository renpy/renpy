## This file tests the Canvas displayable of renpy/gl2/canvas.pyx in the running game: that what is drawn on a
## canvas reaches the screen with the default shaders, a texture, a custom shader, and as stamps of another
## canvas, and is still drawn after a load and a rollback.

# ==============
# == Fixtures ==
# ==============

default canvas__stored = None

init python:

    canvas__save_slot = "_test_gl2_canvas"

    # Draws each shape in the color given by an attribute that the canvas declares.
    renpy.register_shader("test_canvas.tint", variables="""
        in float a_canvas_coverage;
        in vec4 a_test_canvas_tint;
        out vec4 v_test_canvas_tint;
    """, vertex_300="""
        v_test_canvas_tint = a_test_canvas_tint * a_canvas_coverage;
    """, fragment_300="""
        fragment_color = v_test_canvas_tint;
    """)

    def canvas__plain():
        """
        Returns a canvas drawn with the default shader: a yellow circle on a red square.
        """

        c = Canvas((200, 200))
        c.rect(0, 0, 200, 200, a_color="#f00")
        c.circle((100, 100), 50, a_color="#ff0")

        return c

    def canvas__textured():
        """
        Returns a canvas that draws a circle through a texture that is blue on the left and green on the right.
        """

        halves = Fixed(
            Solid("#00f", xysize=(100, 200)),
            Solid("#0f0", xysize=(100, 200), xpos=100),
            xysize=(200, 200))

        c = Canvas((200, 200))
        c.texture(halves)
        c.circle((100, 100), 80)

        return c

    def canvas__tinted():
        """
        Returns a canvas drawn with a custom shader, which colors each shape using a declared attribute: cyan,
        the default, on the left, and magenta on the right.
        """

        c = Canvas((200, 200), a_test_canvas_tint="#0ff")
        c.shader("test_canvas.tint")
        c.rect(0, 0, 100, 200)
        c.rect(100, 0, 100, 200, a_test_canvas_tint="#f0f")

        return c

    def canvas__stamped():
        """
        Returns a canvas on which a white circle drawn on another canvas is stamped twice: in red on the left,
        and in blue on the right.
        """

        brush = Canvas((80, 80))
        brush.circle((0, 0), 40)

        c = Canvas((200, 200))
        c.stamp(brush, [(50, 100), (150, 100)], rotation=[0, 90], a_color=["#f00", "#00f"])

        return c

    # The canvases are shown in two rows, 200 pixels square, with their top left corners here.
    canvas__positions = { "plain" : (20, 20), "textured" : (280, 20), "tinted" : (540, 20), "stamped" : (20, 280) }

    # For each place that is checked, the canvas it is on, its position on that canvas, and the color that is
    # drawn there.
    canvas__places = [
        ("plain", 100, 100, (255, 255, 0)),
        ("plain", 20, 20, (255, 0, 0)),
        ("textured", 60, 100, (0, 0, 255)),
        ("textured", 140, 100, (0, 255, 0)),
        ("textured", 10, 10, (0, 0, 0)),
        ("tinted", 50, 100, (0, 255, 255)),
        ("tinted", 150, 100, (255, 0, 255)),
        ("stamped", 50, 100, (255, 0, 0)),
        ("stamped", 150, 100, (0, 0, 255)),
        ("stamped", 100, 20, (0, 0, 0)),
    ]

    def canvas__pixel(name, x, y):
        """
        Returns the (r, g, b) color of the last frame drawn at (`x`, `y`) on the canvas `name`.
        """

        surf = renpy.display.draw.screenshot(renpy.game.interface.surftree)
        w, h = surf.get_size()
        left, top = canvas__positions[name]

        return tuple(surf.get_at(((left + x) * w // config.screen_width, (top + y) * h // config.screen_height)))[:3]

    def canvas__is(name, x, y, color):
        """
        Returns true if the last frame drawn has about `color` at (`x`, `y`) on the canvas `name`.
        """

        return all(abs(a - b) <= 8 for a, b in zip(canvas__pixel(name, x, y), color))

    def canvas__drawn(name):
        """
        Returns true if every checked place on the canvas `name` has the color that canvas draws there.
        """

        return all(canvas__is(*place) for place in canvas__places if place[0] == name)

    def canvas__all_drawn():
        """
        Returns true if every checked place has the color its canvas draws there.
        """

        return all(canvas__is(*place) for place in canvas__places)

    def canvas__none_drawn():
        """
        Returns true if every checked place is black, as when no canvas is shown.
        """

        return all(canvas__is(name, x, y, (0, 0, 0)) for name, x, y, _color in canvas__places)

transform canvas__at(name):
    anchor (0, 0)
    pos canvas__positions[name]

label canvas__start:
    scene expression Solid("#000")

    # This canvas is kept in a variable, so the same canvas is shown again when the game rolls forward.
    $ canvas__stored = canvas__tinted()

    "Before"

    show expression canvas__plain() as canvas__plain at canvas__at("plain")
    show expression canvas__textured() as canvas__textured at canvas__at("textured")
    show expression canvas__stored as canvas__tinted at canvas__at("tinted")
    show expression canvas__stamped() as canvas__stamped at canvas__at("stamped")

    "Shown"

    hide canvas__plain
    hide canvas__textured
    hide canvas__tinted
    hide canvas__stamped

    "Hidden"

    return

# ==============
# === Tests ====
# ==============

testsuite canvas:
    after testcase:
        run Function(renpy.unlink_save, canvas__save_slot)

        if not screen "main_menu":
            run MainMenu(confirm=False, save=False)

    testcase draws:
        description "A canvas draws its shapes with the default shader, through a texture, with a custom shader that uses a declared attribute, and as stamps of another canvas."
        parameter name = [ "plain", "textured", "tinted", "stamped" ]

        run Start("canvas__start")
        assert eval canvas__none_drawn() timeout 1.0
        advance until "Shown"
        assert eval canvas__drawn(name) timeout 1.0

    testcase survives_load:
        description "Canvases that were displayed when the game was saved are drawn again when it is loaded."

        run Start("canvas__start")
        advance until "Shown"
        assert eval canvas__all_drawn() timeout 1.0
        run Function(renpy.save, canvas__save_slot, include_screenshot=False)

        # Hide the canvases after saving, so the assertion below can only pass if loading draws them.
        advance until "Hidden"
        assert eval canvas__none_drawn() timeout 1.0

        run Function(renpy.load, canvas__save_slot)
        assert eval canvas__all_drawn() timeout 1.0

    testcase survives_rollback:
        description "Canvases are drawn again when the game rolls back to where they were shown, and when it rolls back past the statements that showed them and then forward."

        run Start("canvas__start")
        advance until "Hidden"
        assert eval canvas__none_drawn() timeout 1.0

        run Rollback()
        assert eval canvas__all_drawn() timeout 1.0

        run Rollback()
        assert eval canvas__none_drawn() timeout 1.0

        advance until "Shown"
        assert eval canvas__all_drawn() timeout 1.0
