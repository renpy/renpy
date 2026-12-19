# Tests for interacting with input fields in various scenarios

# ==============
# == Fixtures ==
# ==============

screen input__mesh_property__screen():
    default show = False
    default input_value = ""

    button:
        at transform:
            mesh True

        action ToggleScreenVariable('show')

        if show:
            input:
                id "transform_input"
                value ScreenVariableInputValue('input_value')

        else:
            text "Click to input":
                id "transform_input_click"


screen input__editing__screen():
    default input_value = ""

    frame:
        xpos 100
        ypos 100

        input:
            id "editing_input"
            value ScreenVariableInputValue("input_value")
            copypaste True


screen input__multiline__screen():
    default input_value = "one\ntwo\nthree\nfour"

    frame:
        xpos 100
        ypos 100

        input:
            id "multiline_input"
            value ScreenVariableInputValue("input_value")
            multiline True


screen input__wrapped__screen():
    default input_value = "one two three four five six seven eight\nlast"

    frame:
        xpos 100
        ypos 100

        input:
            id "wrapped_input"
            value ScreenVariableInputValue("input_value")
            multiline True
            xmaximum 150


screen input__viewport__screen():
    default input_value = "\n".join("Line {}".format(i) for i in range(40))
    default yadj = ui.adjustment()

    viewport:
        id "input_viewport"
        pos (100, 100)
        xysize (400, 200)
        draggable True
        yadjustment yadj

        input:
            id "viewport_input"
            value ScreenVariableInputValue("input_value")
            multiline True


screen input__toggle__screen():
    default input_value = "Page name"
    default value = ScreenVariableInputValue("input_value", default=False)

    hbox:
        pos (100, 100)
        spacing 50

        button:
            id "toggle_button"
            padding (40, 10)
            action value.Toggle()

            input:
                id "toggle_input"
                value value

        textbutton "Other":
            id "other_button"
            action NullAction()


screen input__two_toggles__screen():
    default first = "Eileen"
    default last = "Sylvie"
    default first_value = ScreenVariableInputValue("first", default=False)
    default last_value = ScreenVariableInputValue("last", default=False)

    vbox:
        pos (100, 100)
        spacing 20

        button:
            id "first_button"
            xsize 300
            action first_value.Toggle()

            input:
                id "first_input"
                value first_value
                xfill True

        button:
            id "last_button"
            xsize 300
            action last_value.Toggle()

            input:
                id "last_input"
                value last_value
                xfill True


screen input__bidi__screen(text):
    default input_value = text

    frame:
        xpos 100
        ypos 100

        input:
            id "bidi_input"
            value ScreenVariableInputValue("input_value")


screen input__masked__screen(mask="*"):
    default input_value = ""

    input:
        id "masked_input"
        value ScreenVariableInputValue("input_value")
        copypaste True
        mask mask


init python:

    import types as input__types

    def input__compose(text, caret=None):
        """
        Makes the input in input__editing__screen show `text` as being composed with an input method,
        as a TEXTEDITING event does.
        """

        d =renpy.get_displayable("input__editing__screen", "editing_input")

        if caret is not None:
            d.set_caret(caret)

        renpy.display.interface.text_editing = input__types.SimpleNamespace(text=text, start=len(text), length=0)
        d.update_text(d.content, d.editable)

    def input__bidi():
        """
        Returns the input in input__bidi__screen.
        """

        return renpy.get_displayable("input__bidi__screen", "bidi_input")

    def input__bidi_caret():
        """
        Returns the (x, position) of the caret of the input in input__bidi__screen.
        """

        d = input__bidi()
        return (d.caret_map.position(d.to_displayed(d.caret_pos))[0], d.caret_pos)

    def input__clipboard():
        """
        Returns the text on the clipboard.
        """

        rv = renpy.pygame.scrap.get(renpy.pygame.scrap.SCRAP_TEXT)
        return rv.decode("utf-8") if rv is not None else None

    def input__editing_value():
        """
        Returns the text of the input in input__editing__screen.
        """

        return renpy.get_screen("input__editing__screen").scope["input_value"]

    def input__screen_value(screen):
        """
        Returns the text of the input in `screen`.
        """

        return renpy.get_screen(screen).scope["input_value"]

    def input__toggle_editable():
        """
        Returns true if the input in input__toggle__screen is editable.
        """

        current, editable = renpy.get_editable_input_value()
        return editable and current == renpy.get_screen("input__toggle__screen").scope["value"]

    def input__two_toggles(name):
        """
        Returns the variable `name` of input__two_toggles__screen.
        """

        return renpy.get_screen("input__two_toggles__screen").scope[name]

    def input__two_toggles_editable():
        """
        Returns "first" or "last", whichever input in input__two_toggles__screen is editable, or None.
        """

        current, editable = renpy.get_editable_input_value()

        if not editable:
            return None

        for name in ("first", "last"):
            if current == input__two_toggles(name + "_value"):
                return name

        return None

    def input__touch(screen, id, points):
        """
        Sends the input with `id` in `screen` a touch that starts at the first of
        `points`, moves through the rest, and ends at the last. Points are relative
        to the input.
        """

        d = renpy.get_displayable(screen, id)
        pg = renpy.pygame

        def send(ev, x, y):
            try:
                d.event(ev, x, y, 0)
            except renpy.display.core.IgnoreEvent:
                pass

        x, y = points[0]
        send(pg.event.Event(pg.MOUSEBUTTONDOWN, pos=(x, y), button=1, clicks=1, touch=True), x, y)

        for x, y in points[1:]:
            send(pg.event.Event(pg.MOUSEMOTION, pos=(x, y), rel=(0, 0), buttons=(1, 0, 0), touch=True), x, y)

        send(pg.event.Event(pg.MOUSEBUTTONUP, pos=(x, y), button=1, clicks=1, touch=True), x, y)

    def input__drawn_scale(r, target, scale=1.0):
        """
        Returns how much the render of `target` is scaled when `r` is drawn, or None if
        it is not inside `r`.
        """

        if r.reverse is not None:
            scale *= r.reverse.xdx

        for child, _x, _y, _focus, _main in r.children:
            if not isinstance(child, renpy.display.render.Render):
                continue

            if target in child.render_of:
                return scale

            rv = input__drawn_scale(child, target, scale)

            if rv is not None:
                return rv

        return None

    def input__selection_scale(draw_per_virt):
        """
        Renders the input in input__editing__screen as if the window were `draw_per_virt`
        times the size of the game, and returns how much its selection is scaled when drawn.
        """

        draw = renpy.display.draw
        old = (draw.draw_per_virt, draw.virt_to_draw, draw.draw_to_virt)

        try:
            draw.draw_per_virt = draw_per_virt
            draw.virt_to_draw = renpy.display.matrix.Matrix2D(draw_per_virt, 0, 0, draw_per_virt)
            draw.draw_to_virt = renpy.display.matrix.Matrix2D(1.0 / draw_per_virt, 0, 0, 1.0 / draw_per_virt)
            renpy.text.text.layout_cache_clear()

            d = renpy.get_displayable("input__editing__screen", "editing_input")
            renpy.display.render.invalidate(d)
            rv = renpy.display.render.render(d, 800, 600, 0, 0)

            return input__drawn_scale(rv, d.style.selection)

        finally:
            draw.draw_per_virt, draw.virt_to_draw, draw.draw_to_virt = old
            renpy.text.text.layout_cache_clear()


# ==============
# === Tests ====
# ==============

testsuite input:
    testcase input_accepts_text_inside_mesh:
        description "Input inside mesh True transform accepts typed text."
        # GH-7177: Input field does not work stably when a parent displayable has `mesh True`.
        # https://github.com/renpy/renpy/issues/7177

        run Show("input__mesh_property__screen")
        assert screen "input__mesh_property__screen"

        click id "transform_input_click"
        assert id "transform_input"

        type "Hello"

        $ value = renpy.exports.get_screen("input__mesh_property__screen").scope.get("input_value", "NOT DEFINED")
        $ assert value == "Hello", f"Expected 'Hello', got '{value}'"

        run Hide("input__mesh_property__screen")

    testcase input_selection_is_replaced_by_typing_and_undone:
        description "Shift+Left selects, typing replaces the selection, and undo and redo restore each step."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello world"
        keysym "input_select_left" repeat 5
        type "there"
        assert eval input__editing_value() == "hello there"

        keysym "input_undo"
        assert eval input__editing_value() == "hello world"

        keysym "input_undo"
        assert eval input__editing_value() == ""

        keysym "input_redo"
        assert eval input__editing_value() == "hello world"

        run Hide("input__editing__screen")

    testcase input_word_and_line_keys:
        description "Word jumps, word deletion, Home, End, and select all edit the expected text."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "one two three"
        keysym "input_jump_word_left"
        keysym "input_delete_word"
        assert eval input__editing_value() == "one three"

        keysym "input_home"
        type ">"
        keysym "input_end"
        type "<"
        assert eval input__editing_value() == ">one three<"

        keysym "input_select_all"
        keysym "input_backspace"
        assert eval input__editing_value() == ""

        run Hide("input__editing__screen")

    testcase input_click_during_composition_inserts_it_first:
        description "A click while an input method composes text inserts that text where it was typed, closes the input method, then moves the caret."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "ab"
        $ input__compose("kana")
        pause 0.1
        click id "editing_input" pos (0.0, 0.5)
        type "X"
        assert eval input__editing_value() == "Xabkana"
        assert eval renpy.display.interface.text_editing is None

        run Hide("input__editing__screen")

    testcase input_click_after_composition_lands_after_it:
        description "A click after the text being composed puts the caret after it, once it is inserted."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "ab"
        $ input__compose("kana", caret=1)
        pause 0.1
        click id "editing_input" pos (0.99, 0.5)
        type "X"
        assert eval input__editing_value() == "akanabX"

        run Hide("input__editing__screen")

    testcase input_right_crosses_rtl_word_on_screen:
        description "In left-to-right text, Right moves the caret right on screen, across an Arabic word from its left edge to its right."

        run Show("input__bidi__screen", text="ab \u0643\u064a\u0641 xy")
        assert id "bidi_input"

        keysym "input_home"
        assert eval input__bidi().caret_map.line_bidi[0]
        $ input__steps = [input__bidi_caret()]
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())
        keysym "input_right"
        $ input__steps.append(input__bidi_caret())

        assert eval [x for x, _pos in input__steps] == sorted(set(x for x, _pos in input__steps))
        assert eval sorted(pos for _x, pos in input__steps) == list(range(10))

        run Hide("input__bidi__screen")

    testcase input_arrows_in_rtl_paragraph:
        description "In a right-to-left paragraph, Left moves forward through the text and Right back, and word moves are swapped."

        run Show("input__bidi__screen", text="\u0643\u064a\u0641 \u062d\u0627\u0644")
        assert id "bidi_input"

        keysym "input_home"
        assert eval input__bidi().caret_map.line_rtl[0]
        assert eval input__bidi().caret_pos == 0

        keysym "input_left"
        assert eval input__bidi().caret_pos == 1

        keysym "input_right"
        assert eval input__bidi().caret_pos == 0

        # Left goes to the end of the word to the left, and Right to the start of the word to the right.
        keysym "input_jump_word_left"
        assert eval input__bidi().caret_pos == 3

        keysym "input_end"
        keysym "input_jump_word_right"
        assert eval input__bidi().caret_pos == 4

        run Hide("input__bidi__screen")

    testcase input_click_places_caret:
        description "Clicking at the start of the text moves the caret there."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello"
        click id "editing_input" pos (0.0, 0.5)
        type "X"
        assert eval input__editing_value() == "Xhello"

        run Hide("input__editing__screen")

    testcase input_drag_selects_text:
        description "Dragging from the end of the text to its start selects it, so typing replaces it."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello world"
        drag id "editing_input" pos (0.99, 0.5) to id "editing_input" pos (0.0, 0.5)
        type "J"
        assert eval input__editing_value() == "J"

        run Hide("input__editing__screen")

    testcase input_selection_is_not_scaled_with_text:
        description "When text is drawn at a resolution other than the game's, the selection keeps its laid out size."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello world"
        keysym "input_select_word_left"
        assert eval input__selection_scale(0.75) == 1.0

        run Hide("input__editing__screen")

    testcase input_caret_map_is_reused:
        description "Moving the caret doesn't rebuild the map from text to layout, which takes time for long text."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello"
        pause 0.1
        $ caret_map = renpy.get_displayable("input__editing__screen", "editing_input").caret_map
        keysym "input_left"
        pause 0.1
        assert eval renpy.get_displayable("input__editing__screen", "editing_input").caret_map is caret_map

        run Hide("input__editing__screen")

    testcase input_up_and_down_leave_selection_from_its_edge:
        description "Up moves above the start of a selection, and Down below its end, wherever the caret is."

        run Show("input__multiline__screen")
        assert id "multiline_input"

        # Select the second and third lines downward, so the caret is at the bottom.
        keysym "input_document_start"
        keysym "input_down"
        keysym "input_select_down" repeat 2
        keysym "input_up"
        type "X"
        assert eval input__screen_value("input__multiline__screen") == "Xone\ntwo\nthree\nfour"

        # Select upward from the last line, so the caret is at the top.
        keysym "input_document_start"
        keysym "input_down" repeat 3
        keysym "input_select_up" repeat 2
        keysym "input_down"
        type "Y"
        assert eval input__screen_value("input__multiline__screen") == "Xone\ntwo\nthree\nfourY"

        run Hide("input__multiline__screen")

    testcase input_ctrl_shift_up_and_down_select_paragraphs:
        description "Ctrl+Shift+Up and Down select to the previous or next line break, past wrapped lines."

        run Show("input__wrapped__screen")
        assert id "wrapped_input"

        keysym "input_document_start"
        keysym "ctrl_shift_K_DOWN"
        type "X"
        assert eval input__screen_value("input__wrapped__screen") == "Xlast"

        run Hide("input__wrapped__screen")
        run Show("input__multiline__screen")
        assert id "multiline_input"

        keysym "input_document_end"
        keysym "ctrl_shift_K_UP"
        keysym "ctrl_shift_K_UP"
        type "Y"
        assert eval input__screen_value("input__multiline__screen") == "one\ntwo\nY"

        run Hide("input__multiline__screen")

    testcase input_mouse_drag_in_viewport_selects_without_scrolling:
        description "Dragging the mouse over an input in a draggable viewport selects text, and doesn't scroll."

        run Show("input__viewport__screen")
        assert id "viewport_input"

        drag id "input_viewport" pos (50, 150) to id "input_viewport" pos (50, 20)
        assert eval renpy.get_screen("input__viewport__screen").scope["yadj"].value == 0
        assert eval renpy.get_displayable("input__viewport__screen", "viewport_input").get_selection() is not None

        run Hide("input__viewport__screen")

    testcase input_touch_taps_and_drags:
        description "A tap places the caret. A touch that moves is a drag, which leaves the text and caret alone."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello world"
        pause 0.1
        $ input__touch("input__editing__screen", "editing_input", [ (200, 5), (1, 5) ])
        assert eval renpy.get_displayable("input__editing__screen", "editing_input").get_selection() is None
        type "!"
        assert eval input__editing_value() == "hello world!"

        $ input__touch("input__editing__screen", "editing_input", [ (1, 5) ])
        type "X"
        assert eval input__editing_value() == "Xhello world!"

        run Hide("input__editing__screen")

    testcase input_toggled_input_ends_on_click_outside:
        description "An input made editable by a button stays editable when clicked, and stops when the player clicks elsewhere."

        run Show("input__toggle__screen")
        assert id "toggle_button"

        # The button's padding toggles the input on and off.
        click id "toggle_button" pos (5, 5)
        assert eval input__toggle_editable()
        click id "toggle_button" pos (5, 5)
        assert eval not input__toggle_editable()

        # A click in the text places the caret, and leaves the input editable.
        click id "toggle_button" pos (5, 5)
        click id "toggle_input" pos (0.0, 0.5)
        type "X"
        assert eval input__toggle_editable()
        assert eval input__screen_value("input__toggle__screen") == "XPage name"

        # A click on another button, or on nothing, ends editing.
        click id "other_button"
        assert eval not input__toggle_editable()

        # The center of the screen is empty. The main menu, with its Help button
        # that opens the documentation in a browser, is at the bottom right.
        click id "toggle_button" pos (5, 5)
        click pos (0.5, 0.5)
        assert eval not input__toggle_editable()

        run Hide("input__toggle__screen")

    testcase input_click_on_toggled_input_places_caret:
        description "Clicking the text of an input in a button that toggles it makes it editable and places the caret where the player clicked, also when another input was being edited."

        run Show("input__two_toggles__screen")
        assert id "first_input"

        click id "first_input" pos (0.0, 0.5)
        type "X"
        assert eval input__two_toggles("first") == "XEileen"

        click id "last_input" pos (0.0, 0.5)
        type "Y"
        assert eval input__two_toggles("first") == "XEileen"
        assert eval input__two_toggles("last") == "YSylvie"

        # The release of the click isn't passed to the button, which would toggle the input off again.
        assert eval input__two_toggles_editable() == "last"

        run Hide("input__two_toggles__screen")

    testcase input_drag_on_toggled_input_selects:
        description "Dragging across the text of an input in a button that toggles it selects text from the press."

        run Show("input__two_toggles__screen")
        assert id "first_input"

        drag id "first_input" pos (0.99, 0.5) to id "first_input" pos (0.0, 0.5)
        type "J"
        assert eval input__two_toggles("first") == "J"

        run Hide("input__two_toggles__screen")

    testcase input_tap_on_toggled_input_places_caret:
        description "Tapping the text of an input in a button that toggles it makes it editable and places the caret, but a touch that moves doesn't."

        run Show("input__two_toggles__screen")
        assert id "first_input"

        # input__touch sends events to the input alone, so the mouse focuses the button. It moves away first, as
        # it may already be there.
        move id "last_input" pos (0.0, 0.5)
        move id "first_input" pos (0.0, 0.5)
        $ input__touch("input__two_toggles__screen", "first_input", [ (1, 5), (100, 5) ])
        assert eval input__two_toggles_editable() is None

        $ input__touch("input__two_toggles__screen", "first_input", [ (1, 5) ])
        type "X"
        assert eval input__two_toggles("first") == "XEileen"

        run Hide("input__two_toggles__screen")

    testcase input_mask_is_not_copied:
        description "Copying from a masked input, like a password, leaves the clipboard unchanged."

        run Show("input__masked__screen")
        assert id "masked_input"

        $ renpy.pygame.scrap.put(renpy.pygame.scrap.SCRAP_TEXT, b"unchanged")

        type "secret"
        keysym "input_select_all"
        keysym "input_copy"
        assert eval input__clipboard() == "unchanged"

        run Hide("input__masked__screen")

    testcase input_long_mask_is_mapped:
        description "With a mask longer than one character, clicking and dragging find the characters under the mouse."

        run Show("input__masked__screen", mask="**")
        assert id "masked_input"

        type "abc"
        click id "masked_input" pos (0.0, 0.5)
        type "X"
        assert eval input__screen_value("input__masked__screen") == "Xabc"

        drag id "masked_input" pos (0.99, 0.5) to id "masked_input" pos (0.0, 0.5)
        type "J"
        assert eval input__screen_value("input__masked__screen") == "J"

        run Hide("input__masked__screen")

    testcase input_empty_mask_is_mapped:
        description "With an empty mask, the caret is drawn over the text rather than placed in it."

        run Show("input__masked__screen", mask="")
        assert id "masked_input"

        type "abc"
        keysym "input_left"
        type "X"
        assert eval input__screen_value("input__masked__screen") == "abXc"

        pause 0.1
        assert eval renpy.get_displayable("input__masked__screen", "masked_input").caret_map is not None

        run Hide("input__masked__screen")

    testcase input_from_old_save_sets_displayed:
        description "An input from a save made before it had displayed text sets it before it is rendered again."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello"
        $ input__d = renpy.get_displayable("input__editing__screen", "editing_input"); input__d.displayed = None; input__d.per_interact()
        assert eval input__d.displayed[0] == "hello"

        run Hide("input__editing__screen")
