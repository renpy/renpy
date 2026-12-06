# This file tests how the GL2 renderer recovers its GL context, and how it reuses render-to-texture textures.

# ==============
# == Fixtures ==
# ==============

init python:

    def test_gl2draw__force_new_context():
        """
        Requests what a Windows restore from minimized does: the next display reset destroys the GL context and
        creates a new one.
        """

        renpy.display.interface.gl_context_force_new = True
        renpy.display.interface.display_reset = True

    def test_gl2draw__post(event_type):
        """
        Posts a window event of `event_type`, as SDL would.
        """

        renpy.pygame.event.post(renpy.pygame.event.Event(event_type))

    class test_gl2draw__HeldTexture(renpy.Displayable):
        """
        Draws a texture loaded once with renpy.load_rgba, which is kept across display resets, as a creator-defined
        displayable can. The texture is kept on the class, so the displayable can still be saved, and so dropping it
        isn't recorded in the rollback log, which would keep it alive.
        """

        tex = None

        def render(self, width, height, st, at):
            cls = test_gl2draw__HeldTexture

            if cls.tex is None:
                cls.tex = renpy.load_rgba(b"\xff\x00\x00\xff" * (64 * 64), (64, 64))

            rv = renpy.Render(64, 64)
            rv.blit(cls.tex, (0, 0))
            return rv

    def test_gl2draw__pooled_numbers():
        """
        Returns the set of texture numbers in the render-to-texture pool.
        """

        pool = renpy.display.draw.texture_loader.rtt_pool
        return { entry[0] for entries in pool.values() for entry in entries }

    def test_gl2draw__kill_textures():
        """
        Frees the texture caches, as renpy.free_memory does. Returns a tuple of the texture numbers pooled before,
        those pooled after, the bytes pooled after, and the textures that were pooled before and are still allocated.
        It's all done at once, as the mesh may still be drawn, so another frame could reuse or refill the pool.
        """

        before = test_gl2draw__pooled_numbers()
        renpy.display.interface.kill_textures()

        loader = renpy.display.draw.texture_loader
        return before, test_gl2draw__pooled_numbers(), loader.rtt_pool_bytes, before & loader.allocated

define test_gl2draw__held = test_gl2draw__HeldTexture()

# The color the mesh is drawn in. It's translucent, and its channels are 0 or 255, so premultiplying its alpha when it's
# drawn into a texture is exact. Otherwise rounding there could differ by a level from drawing it without a texture.
default test_gl2draw__mesh_color = "#f008"

# The size of the mesh. Meshes larger than 128x128 are drawn into their textures directly where the driver allows
# it, while smaller ones are drawn elsewhere and copied into their textures.
default test_gl2draw__mesh_size = (256, 192)

init python:

    class test_gl2draw__Redrawn(renpy.Displayable):
        """
        Draws a solid of test_gl2draw__mesh_color at test_gl2draw__mesh_size, and is redrawn every frame. So the mesh
        holding it is re-rendered into a new texture of the same size each frame, as an animated mesh is, which lets
        the texture it replaces be pooled and reused.
        """

        def render(self, width, height, st, at):
            width, height = test_gl2draw__mesh_size

            rv = renpy.Render(width, height)
            rv.blit(renpy.render(Solid(test_gl2draw__mesh_color), width, height, st, at), (0, 0))

            renpy.redraw(self, 0)
            return rv

define test_gl2draw__redrawn = test_gl2draw__Redrawn()

transform test_gl2draw__mesh_transform(mesh):
    mesh mesh

# With `mesh` false, this draws the same thing without rendering to a texture, for comparison.
screen test_gl2draw__mesh_screen(mesh=True):
    fixed xysize test_gl2draw__mesh_size align (0.5, 0.5) at test_gl2draw__mesh_transform(mesh):
        add test_gl2draw__redrawn

# A red solid, then a green one drawn behind it. With the depth test, the red one is in front, and without it, the
# green one covers it. The projections keep z, so this needs no perspective. They fill the mesh, as filtering would
# blur edges inside it. With `mesh` false, this is drawn without rendering to a texture, for comparison. The mesh is
# larger than 128x128, so it's drawn into its texture directly where the driver allows it.
screen test_gl2draw__depth_screen(mesh=True, depth=True):
    fixed xysize (256, 192) align (0.5, 0.5) at test_gl2draw__mesh_transform(mesh):
        fixed at Transform(gl_depth=depth):
            add Solid("#f00") at Transform(matrixtransform=OffsetMatrix(0, 0, -0.5))
            add Solid("#0f0") at Transform(matrixtransform=OffsetMatrix(0, 0, 0.5))

label test_gl2draw__scene:
    scene expression Solid("#336")
    show expression Text("GL context {b}recovery{/b}", size=60, color="#fc0") as test_gl2draw__text:
        xalign 0.5 yalign 0.4

    pause

    return


label test_gl2draw__held_scene:
    # Each test loads its own texture, rather than using one left by an earlier test.
    $ test_gl2draw__HeldTexture.tex = None

    scene expression Solid("#336")
    show expression test_gl2draw__held as test_gl2draw__held:
        align (0.5, 0.5)

    pause

    # Drop the held texture, so it can be freed.
    hide test_gl2draw__held
    $ test_gl2draw__HeldTexture.tex = None

    pause

    return


label test_gl2draw__mesh_scene:
    $ test_gl2draw__mesh_color = "#f008"

    scene expression Solid("#336")

    # Without the mesh, so tests can set its size before it's shown.
    pause

    show screen test_gl2draw__mesh_screen

    pause

    hide screen test_gl2draw__mesh_screen

    pause

    return


# ==============
# === Tests ====
# ==============

testsuite gl2draw:
    after testcase:
        if not screen "main_menu":
            run MainMenu(confirm=False, save=False)

    testcase force_new_context:
        description "The scene renders the same after the GL context is destroyed and recreated"
        # Shaders and textures from the old context must all be replaced. Programs freed after the new context
        # had reused their numbers once deleted the new solid-color program, so solids stopped drawing.

        run Start("test_gl2draw__scene")
        pause 0.5

        $ test_gl2draw__before = renpy.exports.screenshot_to_bytes(None)

        $ test_gl2draw__force_new_context()
        pause 0.5
        assert eval not renpy.display.interface.gl_context_force_new

        $ test_gl2draw__force_new_context()
        pause 0.5

        assert eval renpy.exports.screenshot_to_bytes(None) == test_gl2draw__before

    testcase kept_context_keeps_held_texture:
        description "A texture a displayable keeps still draws after a display reset that keeps the GL context"
        # Resetting the texture loader once deleted every texture still allocated, so this one drew as black.

        run Start("test_gl2draw__held_scene")
        pause 0.5

        $ test_gl2draw__before = renpy.exports.screenshot_to_bytes(None)

        $ renpy.display.interface.display_reset = True
        pause 0.5

        assert eval renpy.exports.screenshot_to_bytes(None) == test_gl2draw__before

    testcase kept_context_frees_held_texture:
        description "A texture kept across a display reset that keeps the GL context is freed once it's dropped"
        # Treating every full reset as a new context abandoned such textures, leaking their memory.

        run Start("test_gl2draw__held_scene")
        pause 0.3

        $ renpy.display.interface.display_reset = True
        pause 0.3

        $ test_gl2draw__count_before = renpy.get_texture_size()[1]

        click
        pause 0.3

        assert eval renpy.get_texture_size()[1] == test_gl2draw__count_before - 1

    testcase replaced_context_frees_new_texture:
        description "A texture loaded after the GL context is replaced is freed once it's dropped"
        # Textures record the context generation they were loaded in, and only ones from the current generation
        # are deleted, so a texture missing that record would leak.

        $ test_gl2draw__force_new_context()
        pause 0.3

        run Start("test_gl2draw__held_scene")
        pause 0.3

        $ test_gl2draw__count_before = renpy.get_texture_size()[1]

        click
        pause 0.3

        assert eval renpy.get_texture_size()[1] == test_gl2draw__count_before - 1

    testcase minimize_tracking:
        description "A restore or maximize only counts as unminimizing after a minimize"
        # On Windows, unminimizing replaces the GL context; the replacement itself is covered by
        # force_new_context, since it can't be triggered on other platforms.

        run Start("test_gl2draw__scene")
        pause 0.3

        $ test_gl2draw__post(renpy.pygame.WINDOWMAXIMIZED)
        pause 0.2
        assert eval not renpy.display.interface.window_minimized

        $ test_gl2draw__post(renpy.pygame.WINDOWMINIMIZED)
        pause 0.2
        assert eval renpy.display.interface.window_minimized

        $ test_gl2draw__post(renpy.pygame.WINDOWRESTORED)
        pause 0.5
        assert eval not renpy.display.interface.window_minimized
        assert eval not renpy.display.interface.gl_context_force_new

    testcase rtt_pool_reuses_textures:
        description "A mesh re-rendered every frame draws into pooled textures instead of new ones"
        # Creating and deleting a render target each frame is slow on some drivers, notably NVIDIA's. Between
        # frames, the pool holds a texture an earlier frame replaced, which a later frame draws into.
        parameter size = [(256, 192), (96, 64)]

        run Start("test_gl2draw__mesh_scene")
        pause 0.3
        run SetVariable("test_gl2draw__mesh_size", size)
        click
        pause 0.3

        $ test_gl2draw__allocated = set(renpy.display.draw.texture_loader.allocated)
        $ test_gl2draw__count = renpy.get_texture_size()[1]

        $ test_gl2draw__pooled = test_gl2draw__pooled_numbers()
        assert eval len(test_gl2draw__pooled) == 1

        pause 0.1
        $ test_gl2draw__pooled |= test_gl2draw__pooled_numbers()
        pause 0.1
        $ test_gl2draw__pooled |= test_gl2draw__pooled_numbers()
        pause 0.1
        $ test_gl2draw__pooled |= test_gl2draw__pooled_numbers()

        # The mesh keeps drawing into the textures that already existed, rather than new ones.
        assert eval test_gl2draw__pooled <= test_gl2draw__allocated
        assert eval renpy.get_texture_size()[1] == test_gl2draw__count

    testcase rtt_pool_reused_texture_draws_correctly:
        description "A mesh drawn into reused textures looks the same as when it's drawn without a texture"
        # A reused texture still holds what was drawn into it before, so it must be cleared. The mesh is
        # translucent, so anything left in the texture would show through.
        parameter size = [(256, 192), (96, 64)]

        run Start("test_gl2draw__mesh_scene")
        pause 0.3
        run SetVariable("test_gl2draw__mesh_size", size)
        click
        pause 0.3

        $ test_gl2draw__mesh_color = "#0f08"
        pause 0.2
        $ test_gl2draw__mesh_color = "#f008"
        pause 0.2

        assert eval test_gl2draw__pooled_numbers()
        $ test_gl2draw__mesh = renpy.exports.screenshot_to_bytes(None)

        run Show("test_gl2draw__mesh_screen", mesh=False)
        pause 0.2
        assert eval renpy.exports.screenshot_to_bytes(None) == test_gl2draw__mesh

    testcase rtt_pool_expires:
        description "Pooled textures that aren't reused are deleted after a few frames"

        run Start("test_gl2draw__mesh_scene")
        pause 0.3
        click
        pause 0.3

        # The textures the mesh takes turns drawing into.
        $ test_gl2draw__pooled = test_gl2draw__pooled_numbers()
        pause 0.1
        $ test_gl2draw__pooled |= test_gl2draw__pooled_numbers()
        assert eval test_gl2draw__pooled

        # Hiding the mesh stops it reusing the pooled texture. Draw a few more frames.
        click
        pause 0.1
        $ renpy.restart_interaction()
        pause 0.1
        $ renpy.restart_interaction()
        pause 0.1

        assert eval not test_gl2draw__pooled_numbers()
        assert eval renpy.display.draw.texture_loader.rtt_pool_bytes == 0
        assert eval not (test_gl2draw__pooled & renpy.display.draw.texture_loader.allocated)

    testcase rtt_pool_flushed_by_kill_textures:
        description "Freeing the texture caches also deletes the pooled textures"

        run Start("test_gl2draw__mesh_scene")
        pause 0.3
        click
        pause 0.3

        $ test_gl2draw__flush = test_gl2draw__kill_textures()
        assert eval test_gl2draw__flush[0]
        assert eval test_gl2draw__flush[1:] == (set(), 0, set())

    testcase depth_mesh_draws_correctly:
        description "A mesh whose child uses the depth test looks the same as when it's drawn without a texture"
        # Render-to-texture attaches a depth buffer only for renders that enable the depth test. If this one didn't
        # get one, the solid drawn behind would cover the one in front.

        run Start("test_gl2draw__scene")
        pause 0.3

        run Show("test_gl2draw__depth_screen", mesh=False, depth=False)
        pause 0.2
        $ test_gl2draw__no_depth = renpy.exports.screenshot_to_bytes(None)

        run Show("test_gl2draw__depth_screen", mesh=False)
        pause 0.2
        $ test_gl2draw__depth = renpy.exports.screenshot_to_bytes(None)

        # Guards against a scene that looks the same without the depth test, which couldn't catch a missing buffer.
        assert eval test_gl2draw__depth != test_gl2draw__no_depth

        run Show("test_gl2draw__depth_screen")
        pause 0.2
        assert eval renpy.exports.screenshot_to_bytes(None) == test_gl2draw__depth

        # Render the mesh's texture again, after earlier frames invalidated the depth buffer.
        $ renpy.display.interface.kill_textures()
        pause 0.2
        assert eval renpy.exports.screenshot_to_bytes(None) == test_gl2draw__depth
        pause 0.2
        assert eval renpy.exports.screenshot_to_bytes(None) == test_gl2draw__depth
