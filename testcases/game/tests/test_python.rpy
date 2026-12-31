## This file tests Python statements whose effects on a store have to survive saving, loading, and rollback.

# ==============
# == Fixtures ==
# ==============

init python:
    python__init_annotated: int = 1

define python__save_slot = "987655-1"

label python__annotated_start:
    "Before"

    $ python__game_annotated: str = "assigned"

    "Assigned"

    $ python__game_annotated = "changed"

    "Changed"
    return

# ==============
# === Tests ====
# ==============

testsuite python_annotations:
    description "Tests annotated assignments at the top level of a store."

    after testcase:
        run Function(renpy.unlink_save, python__save_slot)

        if not screen "main_menu":
            run MainMenu(confirm=False, save=False)

    testcase survives_load:
        description "A game that ran an annotated assignment can be saved and loaded, and the load restores the variable."

        run Start("python__annotated_start")
        advance until "Assigned"
        assert eval python__game_annotated == "assigned"
        run Function(renpy.save, python__save_slot, include_screenshot=False)

        # Change the variable after saving, so the assertion below can only pass if loading restores it.
        advance until "Changed"
        assert eval python__game_annotated == "changed"

        run Function(renpy.load, python__save_slot)
        assert eval python__game_annotated == "assigned" timeout 1.0

    testcase survives_rollback:
        description "Rolling back past an annotated assignment removes the variable, and rolling forward assigns it again."

        run Start("python__annotated_start")
        advance until "Assigned"
        assert eval python__game_annotated == "assigned"

        run Rollback()
        assert eval (not hasattr(store, "python__game_annotated")) timeout 1.0

        advance until "Assigned"
        assert eval python__game_annotated == "assigned"

    testcase only_init_annotations_are_reported:
        description "The store's annotations list a variable annotated during init, and not one annotated while the game runs."

        run Start("python__annotated_start")
        advance until "Assigned"
        assert eval store.__annotations__["python__init_annotated"] is int
        assert eval "python__game_annotated" not in store.__annotations__
