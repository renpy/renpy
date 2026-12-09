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
Tests for the ``config`` proxy in renpy/defaultstore.py: unknown configuration variables and the suggestions
offered for them.
"""

import pathlib
import re

import pytest

import renpy

config = renpy.store.config

ROOT = pathlib.Path(__file__).resolve().parents[2]


def get_error_message(exception: BaseException) -> str:
    """
    Returns the message Ren'Py shows for `exception`, including any "Did you mean" suggestion.
    """

    return str(renpy.error.TracebackException(exception))


@pytest.fixture
def suggestion_handlers(mocker):
    """
    Installs the AttributeError suggestion handler, which config.init() sets up when a game starts but the engine
    startup used by the tests does not.
    """

    mocker.patch.object(renpy.config, "error_suggestion_handlers", {AttributeError: renpy.error.handle_attribute_error})


def test_unknown_variable_raises_attribute_error() -> None:
    """
    Reading an unknown variable raises AttributeError with the usual message, and with name and obj set so that
    Python and Ren'Py can compute suggestions.
    """

    with pytest.raises(AttributeError, match=r"config\.not_a_config_variable is not a known") as excinfo:
        _ = config.not_a_config_variable

    assert excinfo.value.name == "not_a_config_variable"
    assert excinfo.value.obj is config


def test_getattr_default_and_hasattr() -> None:
    """
    getattr with a default and hasattr treat an unknown variable as missing, instead of raising, and still see
    known ones.
    """

    sentinel = object()

    assert getattr(config, "not_a_config_variable", sentinel) is sentinel
    assert not hasattr(config, "not_a_config_variable")
    assert hasattr(config, "rollback_enabled")


def test_setting_unknown_variable_when_locked(mocker) -> None:
    """
    After init, when config is locked, setting an unknown variable raises AttributeError and creates nothing.
    """

    mocker.patch.object(renpy.config, "locked", True)

    with pytest.raises(AttributeError, match=r"config\.not_a_config_variable is not a known") as excinfo:
        config.not_a_config_variable = 1

    assert excinfo.value.name == "not_a_config_variable"
    assert "not_a_config_variable" not in vars(renpy.config)


def test_setting_unknown_variable_when_unlocked(mocker) -> None:
    """
    During init, setting an unknown variable creates it, as games rely on.
    """

    mocker.patch.object(renpy.config, "locked", False)
    mocker.patch.dict(vars(renpy.config))

    config.new_config_variable = 1

    assert config.new_config_variable == 1


@pytest.mark.usefixtures("suggestion_handlers")
@pytest.mark.parametrize("write", [False, True], ids=["read", "write"])
def test_misspelling_suggests_documented_variable(mocker, write: bool) -> None:
    """
    A misspelled documented variable gets a suggestion of the correct name, both when read and when set after
    init.
    """

    mocker.patch.object(renpy.config, "locked", True)

    with pytest.raises(AttributeError) as excinfo:
        if write:
            config.rollback_enabeld = False
        else:
            _ = config.rollback_enabeld

    assert get_error_message(excinfo.value).endswith(
        "config.rollback_enabeld is not a known configuration variable. Did you mean: 'rollback_enabled'?"
    )


@pytest.mark.usefixtures("suggestion_handlers")
def test_misspelling_never_suggests_undocumented_variable() -> None:
    """
    windows_icon is undocumented, so "windows_icn", which is one edit from it, suggests the documented
    window_icon, two edits away.
    """

    assert "windows_icon" in vars(renpy.config)

    with pytest.raises(AttributeError) as excinfo:
        _ = config.windows_icn

    assert get_error_message(excinfo.value).endswith("Did you mean: 'window_icon'?")


def test_dir_lists_only_documented_variables() -> None:
    """
    dir(config), which the suggestions use, lists configuration variables but not imports, functions,
    private names, or undocumented variables.
    """

    names = dir(config)

    assert "rollback_enabled" in names
    assert "window_icon" in names

    for name in ["os", "renpy", "collections", "Any", "division", "init", "post_init", "windows_icon", "locked"]:
        assert name not in names

    assert not [name for name in names if name.startswith("_")]


def test_undocumented_list_matches_sources() -> None:
    """
    Every name on the undocumented list is a real configuration variable, and none is mentioned in the
    documentation. A variable that gets documented must be removed from the list, so it can be suggested.
    """

    common_paths = [
        path for path in (ROOT / "renpy" / "common").rglob("*") if path.name.endswith((".rpy", ".rpym", "_ren.py"))
    ]
    common = "\n".join(path.read_text(encoding="utf-8") for path in common_paths)
    docs = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "sphinx" / "source").glob("*.rst"))

    for name in sorted(renpy.config._undocumented):
        defined_in_config = name in vars(renpy.config)
        defined_in_common = re.search(rf"^\s*config\.{name}\s*=", common, re.MULTILINE) is not None

        assert defined_in_config or defined_in_common, name
        assert re.search(rf"config\.{name}\b", docs) is None, name
