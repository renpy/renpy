# This file tests transform and camera transform interpolation and replacement behavior.

# ==============
# == Fixtures ==
# ==============

label transforms__matrixcolor__label:
    scene bg room
    show eileen happy:
        matrixcolor BrightnessMatrix(0.0)
    "Start"
    show eileen happy:
        linear 1.0 matrixcolor BrightnessMatrix(1.0)
    "Brightening"
    show eileen happy:
        linear 1.0 matrixcolor BrightnessMatrix(0.0)
    "Done"
    return

transform transforms__matrixcolor_shared__brighten:
    matrixcolor BrightnessMatrix(0.0) xoffset 0
    linear 0.5 matrixcolor BrightnessMatrix(1.0) xoffset 200

label transforms__matrixcolor_shared__label:
    scene bg room
    show eileen happy
    "Start"
    show eileen happy at transforms__matrixcolor_shared__brighten onlayer master
    "Master brightening"
    show eileen happy at transforms__matrixcolor_shared__brighten onlayer overlay
    "Both brightening"
    show eileen happy at transforms__matrixcolor_shared__brighten onlayer overlay
    "Overlay restarted"
    return

label transforms__matrixcolor_product__label:
    scene bg room
    show eileen happy:
        matrixcolor BrightnessMatrix(0.0) * TintMatrix("#fff")
    "Start"
    show eileen happy:
        linear 0.4 matrixcolor BrightnessMatrix(1.0) * TintMatrix("#fff")
    "Animating"
    return

label camera_transform__replacement_preserves_state__label:
    scene bg room
    show eileen happy
    camera at camera_transform__replacement_preserves_state__zoomin
    "Moving..."
    camera at camera_transform__replacement_preserves_state__zoomout
    "Moving back..."
    return

transform camera_transform__replacement_preserves_state__zoomin:
    linear 1.0 xoffset 100 yoffset 100 zoom 1.5

transform camera_transform__replacement_preserves_state__zoomout:
    linear 0.2 xoffset 0 yoffset 0 zoom 1.0

label camera_transform__perspective_child_offset__label:
    scene bg room
    show eileen happy
    camera:
        subpixel True yoffset 0.25
        # ease 5.0 yoffset 10
    "Offset..."
    return

init python:

    def camera_transform__state():
        """
        Returns the current state of the master layer's camera transform.
        """

        return renpy.game.context().scene_lists.camera_transform["master"].state


transform transforms__inherit__start:
    zoom 2.0 alpha 0.5 xalign 1.0

transform transforms__inherit__all:
    pass

transform transforms__inherit__zoom:
    inherit zoom

transform transforms__inherit__none:
    inherit None

label transforms__inherit_label_all:
    scene bg room
    show eileen happy at transforms__inherit__start
    "Start"
    show eileen happy at transforms__inherit__all
    "Replaced"
    return

label transforms__inherit_label_zoom:
    scene bg room
    show eileen happy at transforms__inherit__start
    "Start"
    show eileen happy at transforms__inherit__zoom
    "Replaced"
    return

label transforms__inherit_label_none:
    scene bg room
    show eileen happy at transforms__inherit__start
    "Start"
    show eileen happy at transforms__inherit__none
    "Replaced"
    return

init python:

    def transforms__inherit__state():
        """
        Returns the transform state of the eileen image on the master layer.
        """

        return renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen").state

    transforms__inherit__save_slot = "_test_display_transform_inherit"


# ==============
# === Tests ====
# ==============

testsuite transforms:
    after testcase:
        if not screen "main_menu":
            run MainMenu(confirm=False, save=False)

    testsuite matrixcolor:
        testcase interrupt_preserves_brightness_state:
            description "Matrixcolor continues from interrupted value, not jumping to old target"
            # GH-2591: When a matrixcolor interpolation is interrupted and replaced, the new
            # interpolation must continue from the *current* value, not the target
            # value of the interrupted interpolation.
            # https://github.com/renpy/renpy/issues/2591

            run Start("transforms__matrixcolor__label")
            # The animations take 1.0 s, so that a frame delayed by tens of milliseconds on a loaded machine stays
            # within the tolerances below.
            advance # Begin animation
            pause 1.0 * 0.25 # 25% brightness

            # Verify we're partway through the first animation (25% of 0.0 -> 1.0, within a tolerance of 0.1).
            python:
                d = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                mc = d.state.matrixcolor
                # BrightnessMatrix.get(value) puts value in xdw/ydw/zdw.
                first_brightness = mc.ydw
                assert abs (first_brightness - 0.25) < 0.1, \
                    f"First animation: expected brightness ~0.25, got {first_brightness}"

            # Interrupt by advancing to the next show statement, then let the new
            # reverse animation run partway.
            advance
            pause 1.0 * 0.3  # 30% reverse animation

            # The new animation should be reversing from ~0.25 toward 0.0, not
            # jumping toward the old target (1.0) first.
            python:
                d = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                mc = d.state.matrixcolor
                second_brightness = mc.ydw
                # The reverse animation (1.0 s, from the interrupted value to 0.0) is 30% done, so
                # it has covered 30% of the way from first_brightness back to 0.0.
                expected = first_brightness * (1.0 - 0.3)
                assert abs(second_brightness - expected) < 0.1, \
                    f"Expected brightness ~{expected:.2f} (continuing from {first_brightness:.2f}), got {second_brightness:.2f}"
                assert second_brightness < first_brightness, \
                    f"Expected brightness to decrease from {first_brightness}, got {second_brightness}"

            # Let the reverse animation complete; brightness should reach 0.0 (within 0.05).
            pause 1.0
            python:
                d = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                mc = d.state.matrixcolor
                final_brightness = mc.ydw
                assert abs(final_brightness - 0.0) < 0.05, \
                    f"Expected final brightness near 0.0, got {final_brightness}"


        testcase continuous_interpolation_reaches_target:
            description "A non-interrupted matrixcolor interpolation reaches its target"

            run Start("transforms__matrixcolor__label")
            advance  # start the 0→1 animation
            pause 1.25  # let it complete; linear stops at its target, so waiting longer cannot overshoot

            python:
                d = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                mc = d.state.matrixcolor
                brightness = mc.ydw
                assert abs(brightness - 1.0) < 0.05, \
                    f"Expected brightness near 1.0, got {brightness}"


        testcase shared_callable_not_corrupted:
            description "Interrupting one image does not corrupt a shared matrixcolor callable used by another"

            run Start("transforms__matrixcolor_shared__label")

            # Begin animation on master layer
            advance until "Master brightening"
            pause 0.5 * 0.25  # 25% brightness on master

            # Begin animation on overlay layer (shares the callable).
            advance until "Both brightening"
            pause 0.5 * 0.25  # 25% brightness on overlay, 50% brightness on master

            python:
                m = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                o = renpy.game.context().scene_lists.get_displayable_by_tag("overlay", "eileen")
                m_b = m.state.matrixcolor.ydw
                o_b = o.state.matrixcolor.ydw
                assert abs(m_b - 0.5) < 0.05, f"Expected master brightness ~0.5, got {m_b}"
                assert abs(o_b - 0.25) < 0.05, f"Expected overlay brightness ~0.25, got {o_b}"

            # Restart the overlay transform (interrupts it).
            advance until "Overlay restarted"
            pause 0.5 * 0.1

            python:
                m = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                o = renpy.game.context().scene_lists.get_displayable_by_tag("overlay", "eileen")
                m_b = m.state.matrixcolor.ydw
                o_b = o.state.matrixcolor.ydw
                # Master has been brightening uninterrupted for 60% of the full run.
                assert abs(m_b - 0.6) < 0.05, f"Expected master brightness ~0.6, got {m_b}"
                # Overlay just restarted, 10% into the animation (pause 0.5 * 0.1), so it should be near
                # 0.1, NOT corrupted by master's value.
                assert abs(o_b - 0.1) < 0.05, f"Shared callable corrupted: overlay brightness {o_b} (should be ~0.1 after a fresh restart)"


        testcase product_matrixcolor_interpolates:
            description "A multiplied matrixcolor animates over time instead of snapping to its target"
            # A product such as BrightnessMatrix * TintMatrix is a _MultiplyMatrix.
            # It must interpolate over the duration of the ATL statement, not jump
            # straight to the end value.

            run Start("transforms__matrixcolor_product__label")
            advance  # start the 0->1 product animation
            pause 0.4 * 0.25  # 25% through the animation

            python:
                d = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                mc = d.state.matrixcolor
                brightness = mc.ydw
                # Before the fix this snapped to the target value (1.0) on every frame.
                assert brightness < 0.6, \
                    f"Product matrixcolor snapped to target: brightness {brightness:.2f}"
                assert brightness > 0.05, \
                    f"Product matrixcolor did not animate: brightness {brightness:.2f}"

            pause 0.4  # let the animation complete
            python:
                d = renpy.game.context().scene_lists.get_displayable_by_tag("master", "eileen")
                mc = d.state.matrixcolor
                brightness = mc.ydw
                assert abs(brightness - 1.0) < 0.05, \
                    f"Expected brightness near 1.0, got {brightness:.2f}"


    testsuite inherit:
        after testcase:
            run Function(renpy.unlink_save, transforms__inherit__save_slot)

        testcase replacement:
            description "A replacing transform takes only the properties its inherit statement names"
            parameter (kind, zoom, alpha, xpos) = [("all", 2.0, 0.5, 1.0), ("zoom", 2.0, 1.0, None), ("none", 1.0, 1.0, None)]
            run Start("transforms__inherit_label_" + kind)
            advance until "Replaced"
            pause 0.1
            assert eval (transforms__inherit__state().zoom == zoom)
            assert eval (transforms__inherit__state().alpha == alpha)
            assert eval ((transforms__inherit__state().get_placement()[0] == 1.0) == (xpos == 1.0))

        testcase survives_save:
            description "A transform that inherited some properties keeps its state through save and load"
            run Start("transforms__inherit_label_zoom")
            advance until "Replaced"
            pause 0.1
            run Function(renpy.save, transforms__inherit__save_slot, include_screenshot=False)

            # Change the live state after saving, so the assertions below can only pass if loading
            # restores the saved state.
            $ transforms__inherit__state().zoom = 3.0
            $ transforms__inherit__state().alpha = 0.25

            run Function(renpy.load, transforms__inherit__save_slot)
            pause 0.1
            assert eval (transforms__inherit__state().zoom == 2.0)
            assert eval (transforms__inherit__state().alpha == 1.0)

testsuite camera_transform:
    after testcase:
        if not screen "main_menu":
            run MainMenu(confirm=False, save=False)

    testcase replacement_preserves_state:
        description "Preserves interrupted camera-transform state"
        # GH-6994: When a camera transform is interrupted, the next transform continues from the
        # current state, rather than resetting unspecified properties to defaults.
        # https://github.com/renpy/renpy/issues/6994

        # Let the zoomin animation get partway through
        run Start("camera_transform__replacement_preserves_state__label")
        pause 0.3

        $ old_zoom = camera_transform__state().zoom
        assert eval (old_zoom > 1.0)
        assert eval (camera_transform__state().xoffset > 0)

        # Interrupt the transform and replace the transform with zoomout.
        # The zoom should continue interpolation from the interrupted value
        # (not jumping straight to 1.0, and not stuck at old_zoom).
        advance
        pause 0.02

        assert eval (1.0 < camera_transform__state().zoom < old_zoom)

        # Let the zoomout animation complete.
        pause 0.2

        assert eval (abs(camera_transform__state().xoffset) < 0.01)
        assert eval (abs(camera_transform__state().zoom - 1.0) < 0.01)

    testcase perspective_keeps_child_subpixel_offset:
        description "Perspective cameras keep a child's fractional offset subpixel."
        # A transform earlier in a camera at list is the perspective camera's child. Its offset is
        # passed up through the camera's placement, which must stay subpixel, or offsets such as
        # a slow camera bob are rounded to whole pixels and visibly step.
        run Start("camera_transform__perspective_child_offset__label")
        assert "Offset..."
        python:
            _placement = renpy.game.context().scene_lists.camera_transform["master"].get_placement()
            assert _placement[5] == 0.25, f"Expected the child's yoffset 0.25, got {_placement[5]}"
            assert _placement[6] is True, f"Expected a subpixel placement, got {_placement[6]!r}"
