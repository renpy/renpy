## This file tests screen-language displayable execution.

# ==============
# == Fixtures ==
# ==============

init python:

    def sl2_slast_text(screen, widget_id=None):
        """
        The text that a Text displayable of `screen` shows, after interpolation, or None if it is not shown. The
        displayable is the widget `widget_id`, or if that is None, the only Text in the screen. (Giving a displayable
        an id stops it from being constant, so constant displayables are found by type.)
        """

        if widget_id is not None:
            widget = renpy.get_widget(screen, widget_id)
        else:
            shown = renpy.get_screen(screen)
            found = [ ]

            if shown is not None:
                shown.visit_all(lambda d: found.append(d) if isinstance(d, Text) else None)

            if len(found) > 1:
                raise Exception("Screen {} shows more than one Text.".format(screen))

            widget = found[0] if found else None

        if widget is None:
            return None

        return widget.get_all_text()

# Changed by the tests to make shown screens update.
default sl2_slast_store = "store-a"
default sl2_slast_given = "given-a"

## A constant scope that supplies a name the screen does not define.
screen sl2_slast_scope_only():
    text "[x]" id "t" scope {"x": "given"}

## A constant scope that overrides a screen parameter, while other screen and store names stay visible. The
## displayable has no id, so it is constant, and updates re-scope the cached displayable.
screen sl2_slast_scope_precedence(x="screen"):
    default y = "screen-y"
    text "[x] [y] [sl2_slast_store]" scope {"x": "given"}

## A textbutton passes the scope on to its label.
screen sl2_slast_scope_textbutton():
    textbutton "[x]" id "b" action NullAction() scope {"x": "given"}

## A scope that depends on a store variable, so the displayable is not constant. An update that changes only the
## store variable reuses the displayable with the same scope keyword, and one that changes the scope recreates it.
screen sl2_slast_scope_dynamic(x="screen"):
    text "[x] [sl2_slast_store]" id "t" scope {"x": sl2_slast_given}

## The child of a `use ... as` statement, which names its main displayable.
screen sl2_slast_use_as_child():
    text "child-main" as main

## A screen with a transclude that uses another screen with `as`, and shows what the variable was given.
screen sl2_slast_use_as_wrapper():
    vbox:
        use sl2_slast_use_as_child as child
        text "[child.text[0]]" id "t"
        transclude

## Using the wrapper with a block that is not constant makes it run the not-constant copy of the wrapper. (The id
## stops the block from being constant.)
screen sl2_slast_use_as_transclude():
    use sl2_slast_use_as_wrapper:
        text "block" id "block"


# ==============
# === Tests ====
# ==============

testsuite sl2_slast_scope:

    before testcase:
        $ sl2_slast_store = "store-a"
        $ sl2_slast_given = "given-a"

    testcase scope_only:
        run Show("sl2_slast_scope_only")
        assert eval sl2_slast_text("sl2_slast_scope_only", "t") == "given"
        run Hide("sl2_slast_scope_only")

    testcase given_scope_wins:
        run Show("sl2_slast_scope_precedence")
        assert eval sl2_slast_text("sl2_slast_scope_precedence") == "given screen-y store-a"

        run SetVariable("sl2_slast_store", "store-b")
        assert eval (sl2_slast_text("sl2_slast_scope_precedence") == "given screen-y store-b") timeout 2.0
        run Hide("sl2_slast_scope_precedence")

    testcase textbutton:
        run Show("sl2_slast_scope_textbutton")
        assert eval sl2_slast_text("sl2_slast_scope_textbutton", "b") == "given"
        run Hide("sl2_slast_scope_textbutton")

    testcase dynamic_scope:
        run Show("sl2_slast_scope_dynamic")
        assert eval sl2_slast_text("sl2_slast_scope_dynamic", "t") == "given-a store-a"

        run SetVariable("sl2_slast_store", "store-b")
        assert eval (sl2_slast_text("sl2_slast_scope_dynamic", "t") == "given-a store-b") timeout 2.0

        run SetVariable("sl2_slast_given", "given-b")
        assert eval (sl2_slast_text("sl2_slast_scope_dynamic", "t") == "given-b store-b") timeout 2.0
        run Hide("sl2_slast_scope_dynamic")


testsuite sl2_slast_use_as:

    testcase in_transcluding_screen:
        run Show("sl2_slast_use_as_transclude")
        assert eval sl2_slast_text("sl2_slast_use_as_transclude", "t") == "child-main"
        run Hide("sl2_slast_use_as_transclude")
