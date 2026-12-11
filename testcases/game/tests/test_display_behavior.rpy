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

    testcase input_from_old_save_sets_displayed:
        description "An input from a save made before it had displayed text sets it before it is rendered again."

        run Show("input__editing__screen")
        assert id "editing_input"

        type "hello"
        $ input__d = renpy.get_displayable("input__editing__screen", "editing_input"); input__d.displayed = None; input__d.per_interact()
        assert eval input__d.displayed[0] == "hello"

        run Hide("input__editing__screen")
