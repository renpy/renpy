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

"""Tests how the launcher's GUI code generator (launcher/game/gui7/code.py) reads and writes script files."""

from __future__ import annotations

import importlib.util
import warnings
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

CODE_PATH = Path(__file__).parents[2] / "launcher" / "game" / "gui7" / "code.py"
"The module under test, which is not in a package the tests can import by name."


@pytest.fixture(scope="module")
def code() -> ModuleType:
    """Loads the launcher's gui7/code.py as a module."""

    spec = importlib.util.spec_from_file_location("_test_launcher_gui7_code", CODE_PATH)
    assert spec is not None and spec.loader is not None

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["unix-endings", "windows-endings"])
def test_generated_file_has_a_bom_and_windows_line_endings(code: ModuleType, tmp_path: Path, ending: str):
    """
    A template with either kind of line ending, with or without a byte order mark, is written out with one byte
    order mark and Windows line endings, without a deprecation warning from Python.

    The second line holds a Unicode line separator, which is text and not the end of a line.
    """

    template = tmp_path / "template"
    template.mkdir()
    prefix = tmp_path / "game"
    prefix.mkdir()

    lines = ["\ufeff# First.", 'define e = "caf\u00e9 \u2028 two"', "", "    indented  "]
    (template / "gui.rpy").write_bytes(ending.join(lines).encode("utf-8") + ending.encode("utf-8"))

    parameters = SimpleNamespace(prefix=str(prefix), template=str(template), replace_code=False, skip_backup=False)
    generator = code.CodeGenerator(parameters)

    with warnings.catch_warnings():
        warnings.simplefilter("error")

        assert generator.load_template("gui.rpy")
        generator.write_target("gui.rpy")

    expected = '\ufeff# First.\r\ndefine e = "caf\u00e9 \u2028 two"\r\n\r\n    indented\r\n'

    assert (prefix / "gui.rpy").read_bytes() == expected.encode("utf-8")


def test_existing_file_is_updated_from_itself_and_backed_up(code: ModuleType, tmp_path: Path):
    """When the target exists and code isn't being replaced, it is its own template, and the old file is kept as a backup."""

    template = tmp_path / "template"
    template.mkdir()
    prefix = tmp_path / "game"
    prefix.mkdir()

    (template / "gui.rpy").write_bytes(b"# From the template.\r\n")
    (prefix / "gui.rpy").write_bytes(b"\xef\xbb\xbf# The game's own.\r\n")

    parameters = SimpleNamespace(prefix=str(prefix), template=str(template), replace_code=False, skip_backup=False)
    generator = code.CodeGenerator(parameters)

    assert generator.load_template("gui.rpy")
    generator.write_target("gui.rpy")

    assert (prefix / "gui.rpy").read_bytes() == b"\xef\xbb\xbf# The game's own.\r\n"
    assert (prefix / "gui.rpy.1.bak").read_bytes() == b"\xef\xbb\xbf# The game's own.\r\n"
