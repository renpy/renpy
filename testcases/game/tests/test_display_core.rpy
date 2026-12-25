# Tests for the interaction loop in renpy/display/core.py.

# ==============
# == Fixtures ==
# ==============

init python:

    class display_core__SlowMotionCounter(renpy.Displayable):
        """
        A displayable that takes longer to render than the timer in display_core__restarting_timer_screen waits
        between restarts, and counts the mouse motion events it receives.
        """

        motion = 0

        def render(self, width, height, st, at):
            import time
            time.sleep(0.04)

            renpy.redraw(self, 0)
            return renpy.Render(width, height)

        def event(self, ev, x, y, st):
            if ev.type == renpy.display.core.pygame.MOUSEMOTION:
                display_core__SlowMotionCounter.motion += 1

    display_core__counter = display_core__SlowMotionCounter()

screen display_core__restarting_timer_screen():
    add display_core__counter
    timer 0.03 repeat True action Function(renpy.restart_interaction)

init python:

    def display_core__press_touch():
        """
        Presses a finger at the test mouse position, as the left button press SDL emulates for a touch.
        """

        import renpy.test.testmouse as testmouse

        pygame = renpy.display.core.pygame
        testmouse.post(pygame.MOUSEBUTTONDOWN, pos=testmouse.mouse_pos, button=1, touch=True)

    def display_core__release_touch(canceled):
        """
        Ends the touch at the test mouse position. If `canceled`, the system took the touch away, so the emulated
        button release is followed by FINGERCANCELED. Otherwise, the finger lifted.
        """

        import renpy.test.testmouse as testmouse

        pygame = renpy.display.core.pygame
        testmouse.post(pygame.MOUSEBUTTONUP, pos=testmouse.mouse_pos, button=1, touch=True)

        if canceled:
            testmouse.post(pygame.FINGERCANCELED)

    def display_core__click_drag(drag):
        """
        The clicked callback of the drag in display_core__touch_screen. Counts the clicks.
        """

        store.display_core__drag_clicks += 1

default display_core__taps = 0
default display_core__drag_clicks = 0
default display_core__bar_value = 0

screen display_core__touch_screen():
    textbutton "Tap":
        id "display_core__tap"
        xpos 100
        ypos 100
        action IncrementVariable("display_core__taps")

    bar:
        id "display_core__bar"
        xpos 100
        ypos 300
        xsize 400
        ysize 40
        value VariableValue("display_core__bar_value", 100)

    drag:
        id "display_core__drag"
        xpos 100
        ypos 400
        clicked display_core__click_drag

        frame:
            xysize (100, 60)


# ==============
# === Tests ====
# ==============

testsuite display_core:

    testcase motion_reaches_displayables_while_timer_restarts:
        description "Mouse motion reaches displayables while a repeating timer restarts the interaction faster than a frame can be drawn."
        # GH-7566: https://github.com/renpy/renpy/issues/7566

        run Show("display_core__restarting_timer_screen")
        assert screen "display_core__restarting_timer_screen"
        $ display_core__SlowMotionCounter.motion = 0

        move pos (100, 100)
        pause 0.2
        move pos (200, 150)
        pause 0.2
        move pos (300, 200)
        pause 0.2

        assert eval display_core__SlowMotionCounter.motion > 0

        run Hide("display_core__restarting_timer_screen")

    testcase touch_tap_clicks:
        description "A touch that ends with the finger lifting clicks the button under it."

        run Show("display_core__touch_screen")
        $ display_core__taps = 0

        move id "display_core__tap"
        $ display_core__press_touch()
        $ display_core__release_touch(False)
        pause 0.2

        assert eval display_core__taps == 1

        run Hide("display_core__touch_screen")

    testcase canceled_touch_does_not_click:
        description "A touch the system cancels doesn't click the button under it, and the next click does."
        # GH-7598: https://github.com/renpy/renpy/issues/7598

        run Show("display_core__touch_screen")
        $ display_core__taps = 0

        move id "display_core__tap"
        $ display_core__press_touch()
        $ display_core__release_touch(True)
        pause 0.2

        assert eval display_core__taps == 0

        click id "display_core__tap"
        pause 0.2

        assert eval display_core__taps == 1

        run Hide("display_core__touch_screen")

    testcase tap_before_canceled_touch_clicks:
        description "A tap still clicks when a later touch at the same place, canceled by the system, is already queued."

        run Show("display_core__touch_screen")
        $ display_core__taps = 0

        move id "display_core__tap"
        python:
            display_core__press_touch()
            display_core__release_touch(False)
            display_core__press_touch()
            display_core__release_touch(True)
        pause 0.2

        assert eval display_core__taps == 1

        run Hide("display_core__touch_screen")

    testcase canceled_touch_ends_drag:
        description "A touch the system cancels while it drags a bar leaves the bar where the finger was, and releases it."

        run Show("display_core__touch_screen")
        $ display_core__bar_value = 0

        move id "display_core__bar" pos (0.25, 0.5)
        $ display_core__press_touch()
        move id "display_core__bar" pos (0.75, 0.5)
        $ display_core__release_touch(True)
        pause 0.2

        assert eval 65 <= display_core__bar_value <= 85
        assert eval renpy.display.focus.get_grab() is None

        move id "display_core__bar" pos (0.25, 0.5)
        pause 0.2

        assert eval 65 <= display_core__bar_value <= 85

        run Hide("display_core__touch_screen")

    testcase touch_tap_clicks_drag:
        description "A touch that ends with the finger lifting, without moving, clicks the drag under it."

        run Show("display_core__touch_screen")
        $ display_core__drag_clicks = 0

        move id "display_core__drag"
        $ display_core__press_touch()
        $ display_core__release_touch(False)
        pause 0.2

        assert eval display_core__drag_clicks == 1

        run Hide("display_core__touch_screen")

    testcase canceled_touch_does_not_click_drag:
        description "A touch the system cancels doesn't click the drag under it, and releases it."

        run Show("display_core__touch_screen")
        $ display_core__drag_clicks = 0

        move id "display_core__drag"
        $ display_core__press_touch()
        $ display_core__release_touch(True)
        pause 0.2

        assert eval display_core__drag_clicks == 0
        assert eval renpy.display.focus.get_grab() is None

        run Hide("display_core__touch_screen")
