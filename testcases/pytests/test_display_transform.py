# Copyright 2004-2026 Tom Rothamel <pytom@bishoujo.us>
#
# Permission is hereby granted, free of charge, to any person
# obtaining a copy of this software and associated documentation files
# (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge,
# publish, distribute, sublicense, and/or sell copies of the Software,
# and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
#
# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


"""Tests for how transform state is copied between transforms in renpy.display.transform."""

import pytest

import renpy
from renpy.display import transform
from renpy.display.transform import TransformState


def test_take_state_copies_only_uniforms_set_on_the_source(mocker) -> None:
    """
    Taking the state of a transform copies the shader uniforms that were explicitly set on it, and a
    later take from a state that never set the uniform removes it again, so unset uniforms keep the
    shader's default instead of being frozen at a value nobody asked for.

    State only copies the names in the module's set of uniforms, which registering a shader normally adds
    to, so the test adds its name to a patched copy of that set.
    """

    uniform_name = "u_test_transform_amount"
    mocker.patch.object(transform, "uniforms", transform.uniforms | {uniform_name})

    source = TransformState()
    copied = TransformState()

    assert uniform_name not in source.__dict__

    setattr(source, uniform_name, 0.5)
    copied.take_state(source)

    assert copied.__dict__[uniform_name] == 0.5

    copied.take_state(TransformState())

    assert uniform_name not in copied.__dict__


# Inheriting a chosen set of properties from a replaced transform.


def make_source_state() -> TransformState:
    """
    Returns a state with non-default values for the properties the inherit tests check.
    """

    rv = TransformState()
    rv.zoom = 2.0
    rv.alpha = 0.5
    rv.xpos = 0.25
    rv.ypos = 0.75
    rv.xanchor = 0.3
    rv.yanchor = 0.6
    rv.xoffset = 10

    return rv


def test_take_state_with_inherit_resets_properties_not_inherited() -> None:
    """
    With an inherit set, properties in the set come from the source, and the others are reset to their
    defaults, even when the target already held a different value. Position properties that aren't
    inherited are not inherited from the source's placement either, so the child or the default
    placement applies.
    """

    target = TransformState()
    target.alpha = 0.1
    target.xoffset = 5

    target.take_state(make_source_state(), frozenset({"zoom", "xpos", "yanchor"}))

    assert target.zoom == 2.0
    assert target.alpha == 1.0
    assert target.xoffset == 0.0
    assert target.get_placement()[:4] == (0.25, None, None, 0.6)


def test_take_state_with_inherit_drops_uniforms_not_inherited(mocker) -> None:
    """
    A shader uniform set on the source is taken only when it is inherited; otherwise it is removed, so the
    shader's default applies.
    """

    mocker.patch.object(transform, "uniforms", transform.uniforms | {"u_test_a", "u_test_b"})

    source = TransformState()
    source.u_test_a = 0.5  # type: ignore
    source.u_test_b = 0.25  # type: ignore

    target = TransformState()
    target.u_test_b = 1.0  # type: ignore

    target.take_state(source, frozenset({"u_test_a"}))

    assert target.__dict__["u_test_a"] == 0.5
    assert "u_test_b" not in target.__dict__


@pytest.mark.parametrize(
    "inherit, expected",
    [
        pytest.param(True, None, id="true-inherits-all"),
        pytest.param(None, frozenset(), id="none-inherits-nothing"),
        pytest.param("zoom", frozenset({"zoom"}), id="single-string"),
        pytest.param(["align"], frozenset({"xpos", "ypos", "xanchor", "yanchor"}), id="alias-expands"),
        pytest.param(["xcenter", "offset"], frozenset({"xpos", "xanchor", "xoffset", "yoffset"}), id="aliases"),
        pytest.param(["angle", "anchorradius"], frozenset({"xpos", "ypos", "xanchor", "yanchor"}), id="polar"),
        pytest.param(["u_unregistered", "gl_texture_wrap_tex7"], frozenset({"u_unregistered", "gl_texture_wrap_tex7"}),
                     id="prefixed-names"),
        pytest.param([], frozenset(), id="empty-list"),
    ],
)
def test_get_inherit_properties(inherit, expected) -> None:
    """
    The inherit argument expands to the set of real property names, or None for everything. Names with a
    uniform or GL-texture prefix are accepted without being registered, since shaders can be registered
    after scripts are parsed.
    """

    assert transform.get_inherit_properties(inherit) == expected


@pytest.mark.parametrize("inherit", [["zoomm"], ["_reset"], [1], 1], ids=["unknown", "reset", "not-a-name", "number"])
def test_get_inherit_properties_rejects_bad_names(inherit) -> None:
    """
    Names that aren't inheritable transform properties are rejected, so a misspelling is reported instead of
    silently inheriting nothing.
    """

    with pytest.raises(Exception, match="not a transform property|takes property names|not iterable"):
        transform.get_inherit_properties(inherit)


def make_transform(**properties) -> transform.Transform:
    """
    Returns a transform whose state has the values from make_source_state, plus `properties`.
    """

    rv = transform.Transform(**properties)
    rv.state.take_state(make_source_state())

    return rv


def test_transform_take_state_uses_inherit() -> None:
    """
    A transform made with inherit takes only those properties from the transform it replaces.
    """

    new = transform.Transform(inherit=["zoom"])
    new.take_state(make_transform())

    assert new.state.zoom == 2.0
    assert new.state.alpha == 1.0
    assert new.state.get_placement()[:4] == (None, None, None, None)


def test_transform_inherit_none_takes_nothing() -> None:
    """
    inherit=None makes a replacing transform start from the default state.
    """

    new = transform.Transform(inherit=None)
    new.take_state(make_transform())

    assert new.state.zoom == 1.0
    assert new.state.alpha == 1.0


def test_transform_copies_take_full_state_and_keep_inherit() -> None:
    """
    Copying a transform, or calling it on a new child, takes its full state regardless of inherit, and the
    result keeps the inherit setting for when it later replaces another transform.
    """

    original = make_transform(inherit=["zoom"])

    for copied in (original.copy(), original()):
        assert copied.state.zoom == 2.0
        assert copied.state.alpha == 0.5
        assert copied.state.get_placement()[:4] == (0.25, 0.75, 0.3, 0.6)

        other = make_transform()
        other.state.zoom = 3.0
        copied.take_state(other)

        assert copied.state.zoom == 3.0
        assert copied.state.alpha == 1.0


def test_take_execution_state_uses_inherit() -> None:
    """
    take_execution_state copies the raw position only for inherited position properties, unless the target
    is a copy.
    """

    old = transform.Transform(xpos=0.25, ypos=0.75)

    new = transform.Transform(inherit=["xpos"])
    new.take_execution_state(old)

    assert (new.state.xpos, new.state.ypos) == (0.25, None)

    with transform.full_state(new, old):
        new.take_execution_state(old)

    assert (new.state.xpos, new.state.ypos) == (0.25, 0.75)


def test_transform_from_old_save_inherits_everything() -> None:
    """
    A transform loaded from a save made before inherit existed has no inherit_properties of its own, and
    inherits every property, as before.
    """

    new = transform.Transform()
    del new.__dict__["inherit_properties"]

    new.take_state(make_transform())

    assert new.state.alpha == 0.5
    assert new.state.zoom == 2.0


def test_take_state_inherits_position_from_perspective_transform() -> None:
    """
    A perspective transform's placement is always 0, so a transform that inherits the position but not the
    perspective takes the position the perspective transform was given, rather than 0.
    """

    source = TransformState()
    source.perspective = True
    source.xpos = 100
    source.ypos = 200

    target = TransformState()
    target.take_state(source, frozenset({"xpos", "ypos"}))

    assert target.get_placement()[:2] == (100, 200)


def test_replacing_nested_transform_works_with_old_style_take_state_override() -> None:
    """
    A game's Transform subclass may override take_state and take_execution_state with the signature they
    had before inherit existed. Replacing a transform whose child is such a subclass still calls them.
    """

    calls = []

    class OldStyle(transform.Transform):
        def take_state(self, t):
            calls.append("state")
            super().take_state(t)

        def take_execution_state(self, t):
            calls.append("execution")
            super().take_execution_state(t)

    old = transform.Transform(child=OldStyle())
    new = transform.Transform(child=OldStyle())

    new.take_state(old)
    new.take_execution_state(old)

    assert calls == ["state", "execution"]


def test_copying_transform_works_with_old_style_take_state_override(mocker) -> None:
    """
    Copying a transform whose child overrides take_state and take_execution_state with their old signature,
    and restoring an image reference whose target does, call the overrides, and the copy takes the full state
    even though the subclass inherits nothing when it replaces another transform.

    OldStyle.__call__ returns an OldStyle, as a game's subclass would, so the copies are new objects that must
    take the state from the originals.
    """

    calls = []

    class OldStyle(transform.Transform):
        def __call__(self, child=None, take_state=True, _args=None):
            rv = OldStyle(child=child if child is not None else self.child, inherit=None)
            rv.take_state(self)
            return rv

        def take_state(self, t):
            calls.append("state")
            super().take_state(t)

        def take_execution_state(self, t):
            calls.append("execution")
            super().take_execution_state(t)

    child = OldStyle(inherit=None)
    child.state.zoom = 2.0

    copied = transform.Transform(child=child).copy()

    assert isinstance(copied.child, OldStyle) and copied.child is not child
    assert copied.child.state.zoom == 2.0
    assert "state" in calls and "execution" in calls

    calls.clear()

    mocker.patch.dict(renpy.display.image.images, {("test_inherit_old_style",): OldStyle(inherit=None)})

    ref = renpy.display.image.ImageReference("test_inherit_old_style")
    ref.find_target()
    first = ref.target
    first.state.zoom = 2.0

    ref.target = None
    ref.find_target()

    assert ref.target is not first
    assert ref.target.state.zoom == 2.0
    assert "state" in calls


def test_image_reference_restores_full_transform_state(mocker) -> None:
    """
    When an image reference finds its target again, as after a save is loaded, the transform it resolves to
    takes the full state of the one it had before, since it is the same transform restored, not a different
    one replacing it.
    """

    mocker.patch.dict(renpy.display.image.images, {("test_inherit_restore",): transform.Transform(inherit=None)})

    ref = renpy.display.image.ImageReference("test_inherit_restore")
    ref.find_target()
    ref.target.state.zoom = 2.0

    ref.target = None
    ref.find_target()

    assert ref.target.state.zoom == 2.0


def test_replacement_during_copy_keeps_its_inherit_filter() -> None:
    """
    While one transform takes the full state of another, as when it is copied, a different transform that
    replaces another one at the same time (for example, from Python that ATL evaluates during the copy) still
    takes only the properties it inherits.
    """

    copy_destination = transform.Transform()
    copy_source = transform.Transform()

    replacing = transform.Transform(inherit=None)

    with transform.full_state(copy_destination, copy_source):
        replacing.take_state(make_transform())

    assert replacing.state.zoom == 1.0
