"""
Tests for ATL analysis that do not need a running game.
"""

import types

import pytest

import renpy


def analyze_atl(source: str) -> renpy.atl.RawBlock:
    """
    Parses `source` as the body of a transform statement, analyzes it, and returns its raw ATL block.
    """

    body = "".join("    " + line + "\n" for line in source.splitlines())

    # Errors accumulate across parses, and parse returns None while there are any.
    renpy.parser.parse_errors.clear()
    nodes = renpy.parser.parse("atl_probe.rpy", "transform atl_probe(child):\n" + body)
    assert nodes is not None, renpy.parser.parse_errors

    # The transform statement is wrapped in an init block.
    atl = nodes[0].block[0].atl
    atl.analyze()

    return atl


@pytest.mark.parametrize(
    "source",
    [
        "pause 1.0 xpos 0.5",
        "pause 1.0",
        "xpos 0.5\npause 0.5\nrepeat",
        "time 1.0",
        "event done",
        "function renpy.curry(print)",
        "parallel:\n    alpha 0.5\nparallel:\n    pause 1.0 xpos 0.5",
    ],
)
def test_no_child(source):
    """
    ATL with no statement that could show a displayable does not need its child statements replaced.
    """

    assert not analyze_atl(source).has_child


@pytest.mark.parametrize(
    "source",
    [
        "child",
        "'img'",
        "alpha 0.5\nchild",
        "parallel:\n    child\nparallel:\n    alpha 0.5",
        "choice:\n    child",
        "on show:\n    'img'",
        "block:\n    child\n    repeat",
        "contains child",
        "contains:\n    'img'",
    ],
)
def test_child(source):
    """
    ATL with a statement that may show a displayable, at any depth, has its child statements replaced.
    """

    assert analyze_atl(source).has_child


def parse_atl_source(source: str) -> tuple[renpy.atl.RawBlock | None, str]:
    """
    Parses `source` as the body of a transform statement, and returns its raw ATL block (None if parsing
    failed) and the text of any parse errors.
    """

    body = "".join("    " + line + "\n" for line in source.splitlines())

    renpy.parser.parse_errors.clear()
    nodes = renpy.parser.parse("atl_probe.rpy", "transform atl_probe:\n" + body)
    errors = "\n".join(renpy.parser.parse_errors)
    renpy.parser.parse_errors.clear()

    if nodes is None:
        return None, errors

    return nodes[0].block[0].atl, errors


@pytest.mark.parametrize(
    "source, expected",
    [
        pytest.param("zoom 2.0", None, id="absent"),
        pytest.param("inherit zoom", ("zoom",), id="one"),
        pytest.param("inherit zoom, align, matrixcolor", ("zoom", "align", "matrixcolor"), id="several"),
        pytest.param("inherit None", (), id="none"),
        pytest.param("zoom 2.0\ninherit u_amount\npause 1.0", ("u_amount",), id="after-statements"),
    ],
)
def test_inherit_statement(source, expected):
    """
    The inherit statement records the names it was given on the top-level block, () for None, and the
    block has None, meaning everything is inherited, when there is no inherit statement.
    """

    atl, errors = parse_atl_source(source)

    assert atl is not None, errors
    assert atl.inherit == expected


@pytest.mark.parametrize(
    "source, message",
    [
        pytest.param("inherit zoomm", "'zoomm' is not a transform property", id="unknown"),
        pytest.param("inherit _reset", "'_reset' is not a transform property", id="reset"),
        pytest.param("block:\n    inherit zoom", "top-level block", id="nested-block"),
        pytest.param("parallel:\n    inherit zoom", "top-level block", id="nested-parallel"),
        pytest.param("inherit zoom\ninherit alpha", "only be used once", id="twice"),
        pytest.param("inherit", "property name or None", id="no-names"),
        pytest.param("inherit zoom,", "property name", id="trailing-comma"),
        pytest.param("inherit zoom, alpha 0.5", "line by itself", id="statement-after-names"),
        pytest.param("inherit None, zoom 2.0", "line by itself", id="statement-after-none"),
        pytest.param("zoom 2.0, inherit alpha", "line by itself", id="statement-before-names"),
        pytest.param("pass, inherit None", "line by itself", id="pass-before-none"),
    ],
)
def test_inherit_statement_errors(source, message):
    """
    Misspelled or uninheritable names, use inside a nested block, and repeated or empty inherit statements
    are parse errors rather than being silently ignored.
    """

    atl, errors = parse_atl_source(source)

    assert atl is None
    assert message in errors


def test_atl_transform_uses_inherit_statement(mocker):
    """
    An ATL transform with an inherit statement takes only those properties from the transform it replaces,
    and a transform without one takes all of them.

    Creating an ATL transform checks whether the current context is in the init phase, and the test process
    has no running game, so a stand-in context outside the init phase is installed.
    """

    mocker.patch.object(renpy.game, "contexts", [types.SimpleNamespace(init_phase=False)])

    old = renpy.display.transform.Transform(zoom=2.0, alpha=0.5)
    old.update_state()

    limited, _ = parse_atl_source("inherit zoom")
    unlimited, _ = parse_atl_source("pass")

    new = renpy.display.motion.ATLTransform(limited)
    new.take_state(old)

    assert (new.state.zoom, new.state.alpha) == (2.0, 1.0)

    new = renpy.display.motion.ATLTransform(unlimited)
    new.take_state(old)

    assert (new.state.zoom, new.state.alpha) == (2.0, 0.5)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("inherit None\nzoom 1.5", id="finished"),
        pytest.param("inherit None\nzoom 1.5\npause 10", id="paused"),
    ],
)
def test_continuing_atl_keeps_properties_it_does_not_inherit(mocker, source):
    """
    A camera, layer, or screen transform is made again from the same ATL at each update, and continues the
    old instance's execution. The properties the ATL has already set carry over even when they are not
    inherited, since the statements that set them will not run again, whether the ATL finished or is paused.

    A stand-in context is installed because the test process has no running game.
    """

    mocker.patch.object(renpy.game, "contexts", [renpy.execution.Context(False)])

    atl, errors = parse_atl_source(source)
    assert atl is not None, errors

    parent = renpy.display.motion.ATLTransform(atl)

    old = parent(child=renpy.display.layout.Null())
    old.update_state()
    assert old.state.zoom == 1.5

    new = parent(child=renpy.display.layout.Null())
    new.take_state(old)
    new.take_execution_state(old)
    new.update_state()

    assert new.state.zoom == 1.5


def test_block_that_gained_a_statement_is_not_continued(mocker):
    """
    When a transform is made again with a parameter that includes a different ATL block, as when a screen
    updates a transform's argument, it does not continue the old instance's execution, even if the old
    block is a prefix of the new one. So it starts fresh, and does not take a property it does not inherit.

    A stand-in context is installed because the test process has no running game.
    """

    mocker.patch.object(renpy.game, "contexts", [renpy.execution.Context(False)])

    def make(source, child=None, **context):
        atl, errors = parse_atl_source(source) if isinstance(source, str) else (source, "")
        assert atl is not None, errors
        return renpy.display.motion.ATLTransform(atl, child=child, context=context)

    # Both instances come from the same transform statement, as in a game. The included transforms have no
    # child, so their blocks are included in the outer block.
    outer, errors = parse_atl_source("inherit None\np\npause 10")
    assert outer is not None, errors

    old = make(outer, renpy.display.layout.Null(), p=make("zoom 1.5"))
    old.update_state()
    assert old.state.zoom == 1.5
    old.state.xoffset = 100

    new = make(outer, renpy.display.layout.Null(), p=make("zoom 1.5\nalpha 0.5"))
    new.take_state(old)
    new.take_execution_state(old)
    new.update_state()

    assert new.state.xoffset == 0
    assert (new.state.zoom, new.state.alpha) == (1.5, 0.5)
