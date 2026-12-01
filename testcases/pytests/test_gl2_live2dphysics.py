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


"""
Tests for loading Live2D physics files.
"""

import pytest
from pytest_mock import MockerFixture

from renpy.gl2 import live2dphysics


@pytest.mark.parametrize("filename", [None, ""], ids=["no-entry", "empty-entry"])
def test_model_without_physics_file_has_no_physics(filename: str | None) -> None:
    """A model whose .model3.json has no Physics entry, or an empty one, is shown without physics."""

    assert live2dphysics.load_physics(object(), "live2d/Mao/", filename) is None


def test_missing_physics_file_disables_physics(mocker: MockerFixture) -> None:
    """
    A model that names a physics file that isn't in the game is shown without physics, rather than failing to load,
    the same way missing motion and expression files are skipped. With Live2D load logging on, the log names the
    missing file, so that a typo in the model doesn't fail silently.
    """

    mocker.patch.object(live2dphysics.renpy.loader, "loadable", return_value=False)
    mocker.patch.object(live2dphysics.renpy.config, "log_live2d_loading", True)
    write = mocker.patch.object(live2dphysics.renpy.display.log, "write")

    assert live2dphysics.load_physics(object(), "live2d/Mao/", "Mao.physics3.json") is None

    logged = [fmt % args for fmt, *args in (c.args for c in write.call_args_list)]
    assert any("live2d/Mao/Mao.physics3.json" in line for line in logged)
