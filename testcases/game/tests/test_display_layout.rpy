## This file tests AlphaMask's placement of its child in the running game.

# ==============
# == Fixtures ==
# ==============

default alphamask_clicks = 0

screen alphamask_moved_button(**arguments):
    add AlphaMask(
        Button(Solid("#f00"), xysize=(100, 100), xoffset=200, action=IncrementVariable("alphamask_clicks")),
        Transform(Solid("#fff"), xysize=(400, 100)),
        **arguments
    ):
        pos (50, 50)

screen alphamask_cropped_button():
    add AlphaMask(
        Button(Solid("#f00"), xysize=(100, 100), xoffset=-50, action=IncrementVariable("alphamask_clicks")),
        Transform(Solid("#fff"), xysize=(100, 100)),
        place_child=True,
    ):
        pos (200, 50)

screen alphamask_perspective_child():
    add AlphaMask(
        Transform(Transform(Solid("#f00"), xysize=(100, 100)), perspective=True),
        Transform(Solid("#fff"), xysize=(100, 100)),
        place_child=True,
    ):
        pos (200, 50)

init python:
    def alphamask_pixel(x, y):
        """
        Returns the color drawn at a position on the virtual screen.
        """

        surf = renpy.display.draw.screenshot(renpy.game.interface.surftree)
        w, h = surf.get_size()

        return tuple(surf.get_at((x * w // config.screen_width, y * h // config.screen_height)))

# ==============
# === Tests ====
# ==============

testsuite alphamask:
    before testcase:
        $ alphamask_clicks = 0

    testcase moved_child_is_clicked_where_it_is_drawn:
        description "With place_child=True, a child is focused and clicked at its position in the AlphaMask."

        run Show("alphamask_moved_button", place_child=True)
        pause 0.1

        click pos (100, 100)
        assert eval (alphamask_clicks == 0)

        click pos (300, 100)
        assert eval (alphamask_clicks == 1)

        run Hide("alphamask_moved_button")

    testcase cropped_part_of_child_is_not_clickable:
        description "The part of a moved child outside the AlphaMask is cropped, so it can't be clicked."

        run Show("alphamask_cropped_button")
        pause 0.1

        click pos (175, 100)
        assert eval (alphamask_clicks == 0)

        click pos (225, 100)
        assert eval (alphamask_clicks == 1)

        run Hide("alphamask_cropped_button")

    testcase perspective_child_is_drawn:
        description "A child that uses perspective is drawn, as cropping must not clip it in screen coordinates."

        run Show("alphamask_perspective_child")
        pause 0.1

        assert eval (alphamask_pixel(250, 100) == (255, 0, 0, 255))

        run Hide("alphamask_perspective_child")

    testcase child_stays_at_the_corner_by_default:
        description "By default, the child's position properties are ignored."

        run Show("alphamask_moved_button")
        pause 0.1

        click pos (300, 100)
        assert eval (alphamask_clicks == 0)

        click pos (100, 100)
        assert eval (alphamask_clicks == 1)

        run Hide("alphamask_moved_button")


# ==============
# === Layer ====
# ==============

image layer_snapshot_red = Solid("#f00")
image layer_snapshot_blue = Solid("#00f")
image layer_snapshot_left_half = Solid("#f00", xysize=(config.screen_width // 2, config.screen_height))

transform layer_snapshot_shift_right:
    xoffset (config.screen_width // 2)

transform layer_snapshot_moving:
    xoffset 0
    linear 10.0 xoffset 100

default layer_snapshot_results = None

init python:
    def layer_snapshot_pixels(layer, *points):
        """
        Renders `layer`, a Layer displayable that has not been shown or the name of a layer to make
        one for, and returns the colors at `points`, given as fractions of the screen size. Each
        color is "red", "blue", "clear", or the RGBA tuple, since resizing the surface can round
        255 down.
        """

        if not isinstance(layer, Layer):
            layer = Layer(layer, clipping=False)

        surf = renpy.render_to_surface(layer, resize=True)
        w, h = surf.get_size()

        assert (w, h) == (config.screen_width, config.screen_height), (w, h)

        rv = [ ]

        for x, y in points:
            r, g, b, a = surf.get_at((int(x * (w - 1)), int(y * (h - 1))))

            if a < 5:
                rv.append("clear")
            elif r > 250 and g < 5 and b < 5 and a > 250:
                rv.append("red")
            elif r < 5 and g < 5 and b > 250 and a > 250:
                rv.append("blue")
            else:
                rv.append((r, g, b, a))

        return rv

    def layer_snapshot_record_st(trans, st, at):
        """
        A Transform function that records the shown time it is rendered with in layer_snapshot_sts.
        """

        layer_snapshot_sts.append(st)
        return None


default layer_snapshot_sts = [ ]


label layer_snapshot_current_contents:
    scene layer_snapshot_red
    pause 0.1

    python:
        layer_snapshot_results = layer_snapshot_pixels("master", (0.5, 0.5))
        renpy.show("layer_snapshot_blue")
        layer_snapshot_results += layer_snapshot_pixels("master", (0.5, 0.5))

    "Layer snapshot done."
    return


label layer_snapshot_layer_transform:
    scene layer_snapshot_left_half at topleft
    show layer master at layer_snapshot_shift_right
    pause 0.1

    $ layer_snapshot_results = layer_snapshot_pixels("master", (0.25, 0.5), (0.75, 0.5))

    show layer master
    "Layer snapshot done."
    return


label layer_snapshot_reused:
    scene layer_snapshot_red
    pause 0.1

    $ layer_snapshot_layer = Layer("master", clipping=False)
    $ layer_snapshot_results = layer_snapshot_pixels(layer_snapshot_layer, (0.5, 0.5))

    show layer_snapshot_blue
    pause 0.1

    $ layer_snapshot_results += layer_snapshot_pixels(layer_snapshot_layer, (0.5, 0.5))
    $ layer_snapshot_layer = None

    "Layer snapshot done."
    return


label layer_snapshot_new_animation:
    # The moving image keeps frames drawing, so the frame time moves past the time the pause
    # started. Hard pauses aren't skipped by the test runner.
    scene layer_snapshot_blue at layer_snapshot_moving
    $ renpy.pause(1.0, hard=True)

    python:
        layer_snapshot_sts = [ ]

        renpy.show("layer_snapshot_timed", what=Transform(Solid("#f00"), function=layer_snapshot_record_st))
        layer_snapshot_pixels("master", (0.5, 0.5))

        # Copied, as later interactions also call the function.
        layer_snapshot_results = list(layer_snapshot_sts)

    "Layer snapshot done."
    return


label layer_snapshot_keeps_transforms:
    scene layer_snapshot_red
    show layer master at layer_snapshot_moving
    camera master at layer_snapshot_moving
    pause 0.1

    python:
        layer_snapshot_before = (
            renpy.game.context().scene_lists.layer_transform["master"],
            renpy.game.context().scene_lists.camera_transform["master"],
            )

        layer_snapshot_pixels("master", (0.5, 0.5))

        layer_snapshot_results = [
            layer_snapshot_before[0] is renpy.game.context().scene_lists.layer_transform["master"],
            layer_snapshot_before[1] is renpy.game.context().scene_lists.camera_transform["master"],
            ]

        layer_snapshot_before = None

    show layer master
    camera master
    "Layer snapshot done."
    return


testsuite layer_snapshot:
    before testcase:
        $ layer_snapshot_results = None

    testcase renders_current_contents:
        description "A Layer that isn't shown renders the layer's contents at the time of the call."

        run Jump("layer_snapshot_current_contents")
        advance until "Layer snapshot done."

        assert eval (layer_snapshot_results == [ "red", "blue" ])

    testcase applies_layer_transforms:
        description "A Layer that isn't shown applies the layer's show layer transform."

        run Jump("layer_snapshot_layer_transform")
        advance until "Layer snapshot done."

        assert eval (layer_snapshot_results == [ "clear", "red" ])

    testcase reused_layer_renders_current_contents:
        description "A Layer that isn't shown renders the layer's current contents each time it's rendered."

        run Jump("layer_snapshot_reused")
        advance until "Layer snapshot done."

        assert eval (layer_snapshot_results == [ "red", "blue" ])

    testcase new_animation_starts_at_zero:
        description "An image shown since the last interaction is rendered at the start of its timebase."

        run Jump("layer_snapshot_new_animation")
        advance until "Layer snapshot done."

        assert eval (len(layer_snapshot_results) >= 1)
        assert eval (layer_snapshot_results[0] < 0.1)

    testcase keeps_shown_transforms:
        description "Rendering a Layer leaves the show layer and camera transforms the next interaction uses."

        run Jump("layer_snapshot_keeps_transforms")
        advance until "Layer snapshot done."

        assert eval (layer_snapshot_results == [ True, True ])
