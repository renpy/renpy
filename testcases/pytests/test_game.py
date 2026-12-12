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


"""Tests for renpy.game.invoke_in_new_context."""

import pytest

import renpy


@pytest.fixture
def outer_context(mocker):
    """
    Installs a real outermost Context as the only entry in renpy.game.contexts, since the test process has no running
    game. A real RollbackLog is installed because contexts register their objects with it; the interface is patched out
    because there is no interaction to notify.
    The context list and the store variables the tests touch are restored afterwards.
    """

    mocker.patch.object(renpy.game, "log", renpy.rollback.RollbackLog())
    mocker.patch.object(renpy.display, "interface", None)
    mocker.patch.object(renpy.game, "interface", None)

    context = renpy.execution.Context(False)
    mocker.patch.object(renpy.game, "contexts", [context])

    store = renpy.store.__dict__
    names = ("_dynamic_test_var", "suppress_overlay", "_return")
    saved = {name: store.get(name, renpy.execution.Delete()) for name in names}

    store["_dynamic_test_var"] = "outer"
    store["suppress_overlay"] = False
    store["_return"] = "outer return"

    yield context

    for name, value in saved.items():
        if isinstance(value, renpy.execution.Delete):
            store.pop(name, None)
        else:
            store[name] = value


def test_invoke_in_new_context_restores_dynamic_variables_on_return(outer_context):
    """
    Variables made dynamic inside the callable, and the variables every new context makes dynamic, are restored to
    the caller's values when the callable returns. Otherwise changes such as a hidden overlay leak out of a prompt.
    """

    def callable():
        renpy.exports.dynamic("_dynamic_test_var")
        renpy.store._dynamic_test_var = "inner"
        renpy.store.suppress_overlay = True
        renpy.store._return = "inner return"

        assert renpy.game.context() is not outer_context

        return "result"

    assert renpy.game.invoke_in_new_context(callable) == "result"

    assert renpy.game.contexts == [outer_context]
    assert renpy.store._dynamic_test_var == "outer"
    assert renpy.store.suppress_overlay is False
    assert renpy.store._return == "outer return"


def test_invoke_in_new_context_restores_dynamic_variables_on_exception(outer_context):
    """
    The dynamic variables are also restored when the callable raises an ordinary exception, which propagates to
    the caller unchanged.
    """

    def callable():
        renpy.exports.dynamic("_dynamic_test_var")
        renpy.store._dynamic_test_var = "inner"
        renpy.store.suppress_overlay = True

        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        renpy.game.invoke_in_new_context(callable)

    assert renpy.game.contexts == [outer_context]
    assert renpy.store._dynamic_test_var == "outer"
    assert renpy.store.suppress_overlay is False
