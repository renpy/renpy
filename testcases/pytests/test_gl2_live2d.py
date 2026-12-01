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
Tests that Live2D displayables in saves from before Ren'Py 8.6 load correctly, and that per-displayable settings stored
in the shared model data are kept apart. Old saves hold the filename as it was given to Live2D, which can be a
directory, while newer code expects the path to the .model3.json file.
"""

from types import SimpleNamespace

import pytest
from pytest_mock import MockerFixture

from renpy.compat import pickle
from renpy.gl2 import live2d


def make_old_save(mocker: MockerFixture, filename: str) -> bytes:
    """
    Pickles a Live2D displayable in the shape written before 8.6. Patching the class version is what puts version 0
    in the pickle, and it's stopped before returning so that loading sees the current version.
    """

    displayable = live2d.Live2D.__new__(live2d.Live2D)
    displayable.filename = filename

    patched = mocker.patch.object(live2d.Live2D, "__version__", 0)
    try:
        return pickle.dumps(displayable)
    finally:
        mocker.stop(patched)


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ("Mao", "Mao/Mao.model3.json"),
        ("live2d/Mao", "live2d/Mao/Mao.model3.json"),
        ("live2d/Mao/Mao.model3.json", "live2d/Mao/Mao.model3.json"),
    ],
)
def test_old_save_expands_filename(mocker: MockerFixture, saved: str, expected: str) -> None:
    """Directory names from old saves are expanded, and the json paths saved by 8.6 prereleases are left alone."""

    assert pickle.loads(make_old_save(mocker, saved)).filename == expected


def test_old_save_reuses_common_cache(mocker: MockerFixture) -> None:
    """
    A loaded displayable must find the common data created at init. Building a second copy would lose the aliases,
    nonexclusive attributes, and callbacks that were applied to the cached one, without any error.
    """

    common = object()
    key = ("live2d/Mao/Mao.model3.json", 1.0, None, True, None)

    mocker.patch.object(live2d.renpy.config, "live2d_physics", True)
    mocker.patch.object(live2d, "common_cache", {key: common})
    build = mocker.patch.object(live2d, "Live2DCommon")

    assert pickle.loads(make_old_save(mocker, "live2d/Mao")).common is common
    build.assert_not_called()


@pytest.mark.parametrize("filename", ["Mao", "live2d/Mao", "live2d/Mao/Mao.model3.json"])
def test_expand_filename_is_idempotent(filename: str) -> None:
    """Expansion runs on every old-version load, including saves whose filename was already expanded."""

    once = live2d.expand_filename(filename)

    assert once.endswith(".model3.json")
    assert live2d.expand_filename(once) == once


class FakeCommon:
    """
    Stands in for Live2DCommon, which loads the native model, and records the physics setting it was built with.
    The attributes are the ones Live2D._duplicate reads when resolving attributes to motions.
    """

    def __init__(self, filename: str, default_fade: float, old_beziers: bool | None, use_physics: bool | None) -> None:
        self.use_physics = use_physics
        self.attribute_filter = None
        self.attribute_function = None
        self.motions = {"idle"}
        self.nonexclusive = set()
        self.expressions = set()


@pytest.fixture
def fake_common(mocker: MockerFixture) -> None:
    """Replaces model loading with FakeCommon, and gives each test an empty common cache."""

    mocker.patch.object(live2d, "common_cache", {})
    mocker.patch.object(live2d, "Live2DCommon", FakeCommon)


@pytest.mark.usefixtures("fake_common")
@pytest.mark.parametrize("config_physics", [True, False], ids=["config-on", "config-off"])
def test_physics_setting_decides_sharing(mocker: MockerFixture, config_physics: bool) -> None:
    """
    Physics is loaded into the model data shared between displayables of the same file. Displayables whose physics
    settings differ must not share it, or whichever was defined first decides for both. A displayable that leaves
    physics as None uses config.live2d_physics, and shares with displayables that give that value explicitly.
    """

    mocker.patch.object(live2d.renpy.config, "live2d_physics", config_physics)

    off = live2d.Live2D("Mao/Mao.model3.json", physics=False)
    on = live2d.Live2D("Mao/Mao.model3.json", physics=True)
    default = live2d.Live2D("Mao/Mao.model3.json")

    assert off.common.use_physics is False
    assert on.common.use_physics is True
    assert off.common is not on.common
    assert default.common is (on.common if config_physics else off.common)


@pytest.mark.usefixtures("fake_common")
@pytest.mark.parametrize("physics", [False, True], ids=["off", "on"])
def test_duplicate_keeps_physics_setting(mocker: MockerFixture, physics: bool) -> None:
    """Showing a Live2D image with attributes keeps the physics setting the image was defined with."""

    # The config gives the opposite setting, so a duplicate that lost its setting would get the other common.
    mocker.patch.object(live2d.renpy.config, "live2d_physics", not physics)

    image = live2d.Live2D("Mao/Mao.model3.json", physics=physics)
    shown = image._duplicate(SimpleNamespace(args=("idle",), name=("mao", "idle")))

    assert shown.common.use_physics is physics
