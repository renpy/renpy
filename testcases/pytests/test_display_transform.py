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

import types

import renpy
from renpy.display import transform
from renpy.display.image import Solid
from renpy.display.transform import ATLTransform, Transform, TransformState


def _parse_atl(source: str) -> renpy.atl.RawBlock:
    body = "".join("    " + line + "\n" for line in source.splitlines())
    renpy.parser.parse_errors.clear()
    nodes = renpy.parser.parse("transform_probe.rpy", "transform transform_probe():\n" + body)
    assert nodes is not None, renpy.parser.parse_errors
    atl = nodes[0].block[0].atl
    atl.analyze()
    return atl


class _StoreChangingDisplayable(renpy.display.displayable.Displayable):
    """Minimal displayable whose _in_current_store() returns a distinct frozen copy."""

    def _in_current_store(self):
        return Solid("#0f0")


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


def test_in_current_store_does_not_activate_inactive_atl_transform(mocker) -> None:
    """
    Snapshotting an unrendered ATLTransform via _in_current_store() must not run update_state()
    in place on the live transform, which would lock atl_st_offset to 0.0 before its first render.
    """

    mocker.patch.object(renpy.game, "contexts", [types.SimpleNamespace(init_phase=False)])

    atl = _parse_atl("alpha 0.0\npause 1.0 alpha 1.0")
    t = ATLTransform(atl, child=Solid("#fff"))

    assert not t.active
    assert t.atl_st_offset is None
    assert t.atl_state is None

    snapshot = t._in_current_store()

    assert snapshot is not t
    assert snapshot.active
    assert not snapshot._duplicatable
    assert snapshot.child is not None

    # The live transform must remain untouched so its first render anchors atl_st_offset to st.
    assert not t.active
    assert t.atl_st_offset is None
    assert t.atl_state is None

    t.st = 2.0
    t.at = 2.0
    t.update_state()
    assert t.atl_st_offset == 2.0


def test_in_current_store_populates_atl_child_without_mutating_source(mocker) -> None:
    """
    An inactive ATLTransform whose child is produced by an ATL child statement must still yield a
    snapshot with its child frozen in the current store (#6945), while leaving the source inactive.
    """

    mocker.patch.object(renpy.game, "contexts", [types.SimpleNamespace(init_phase=False)])

    dyn = _StoreChangingDisplayable()
    atl = _parse_atl("img")
    t = ATLTransform(atl, child=None, context={"img": dyn})

    assert t.child is None
    assert not t.active

    snapshot = t._in_current_store()

    assert snapshot is not t
    assert not snapshot._duplicatable
    assert isinstance(snapshot.child, Solid)
    assert snapshot.block is not None
    assert snapshot.raw_child is dyn
    assert snapshot.child_in_current_store is snapshot.child
    assert not t.active
    assert t.child is None
    assert t.atl_st_offset is None


def test_in_current_store_preserves_prefixed_kwargs_on_inactive_transform() -> None:
    """
    Snapshotting an inactive Transform with prefixed arguments (such as hover_alpha) must preserve
    those arguments when its child changes in the current store.
    """

    t = Transform(_StoreChangingDisplayable(), alpha=1.0, hover_alpha=0.5)

    snapshot = t._in_current_store()

    assert snapshot is not t
    assert not t.active
    assert not snapshot._duplicatable
    assert snapshot.arguments is not None
    assert snapshot.arguments["hover"]["alpha"] == 0.5
