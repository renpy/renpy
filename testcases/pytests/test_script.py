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


"""Tests which script files Script.load_script loads after a parse error, and the order it loads them in."""

import collections
from pathlib import Path
from types import SimpleNamespace

import pytest
from pytest_mock import MockerFixture

import renpy
from renpy.script import Script


@pytest.fixture
def load(mocker):
    """
    Returns a function that runs Script.load_script over the given game files and returns the names it loaded.

    The Script is built without calling __init__, so nothing scans the real game. Loading a file is replaced by a
    fake that records its name and, for the files named in errors, adds a parse error, which is the only effect of
    a real parse that load_script looks at. The presence of libs.txt and mods.txt is controlled by the files list.
    """

    mocker.patch.object(renpy.parser, "parse_errors", [])
    mocker.patch.object(renpy.display.presplash, "progress")
    mocker.patch.object(renpy.display.presplash, "pump_window")
    mocker.patch.object(renpy.display, "log", SimpleNamespace(write=lambda *args: None))

    def run(files, errors=(), common=(), loaded=(), filtered=()):
        loaded_names = []

        def load_appropriate_file(compiled, source_extensions, dir, fn, initcode):
            loaded_names.append(fn)

            if fn in errors:
                renpy.parser.parse_errors.append(f"error in {fn}")

        script = Script.__new__(Script)
        script.namemap = {}
        script.initcode = []
        script.script_files = [(fn, "/game") for fn in files]
        script.common_script_files = [(fn, "/common") for fn in common]
        script.loaded_scripts = {(fn, "/game") for fn in loaded}
        script.load_languages = set()
        script.translator = mocker.Mock()
        script.compress = mocker.Mock()
        script.load_appropriate_file = load_appropriate_file
        script.script_filter = lambda fn, dir: fn not in filtered

        has_libs = any(fn.startswith("libs/") for fn in files)
        has_mods = any(fn.startswith("mods/") for fn in files)
        markers = {"libs/libs.txt": has_libs, "mods/mods.txt": has_mods}
        mocker.patch.object(renpy.loader, "loadable", lambda name: markers[name])

        script.load_script()

        return loaded_names

    return run


@pytest.mark.parametrize(
    "files,errors,expected",
    [
        # A parse error stops loading only at the end of the group, so every error in the group gets reported.
        (["a", "b", "c"], ["a"], ["a", "b", "c"]),
        # A numbered file that fails stops the lettered files that might use the statement it defines.
        (["01cds", "02more", "script"], ["01cds"], ["01cds", "02more"]),
        # The same split applies inside libs, where the path always starts with a letter.
        (["libs/x/01cds", "libs/x/bar", "script"], ["libs/x/01cds"], ["libs/x/01cds"]),
        # An error in a lettered lib stops the game files, but not the rest of the libs.
        (["libs/x/bar", "libs/x/baz", "script"], ["libs/x/bar"], ["libs/x/bar", "libs/x/baz"]),
        # An error in the game stops mods.
        (["script", "mods/x/01m", "mods/x/m"], ["script"], ["script"]),
        # The same split applies inside mods.
        (["mods/x/01m", "mods/x/m"], ["mods/x/01m"], ["mods/x/01m"]),
    ],
)
def test_parse_error_stops_at_group_end(load, files, errors, expected):
    """
    Tests that a parse error lets the rest of its group load and stops the groups after it. This is what keeps a
    broken creator-defined statement from burying its own error under one error per use of the statement.
    """

    assert load(files, errors) == expected


def test_common_parse_error_stops_game(load):
    """
    Tests that a parse error in a common file stops the game files, even though common files are not sorted by
    game_key.
    """

    assert load(["script"], ["00common"], common=["00common"]) == ["00common"]


def test_common_parse_error_stops_lettered_libs(load):
    """
    Tests that a parse error in a common file stops lettered libs but not numbered ones, which share priority 0 with
    common files. Loading them can only report more errors, since the script still fails to start.
    """

    files = ["libs/x/01cds", "libs/x/bar", "script"]

    assert load(files, ["00common"], common=["00common"]) == ["00common", "libs/x/01cds"]


@pytest.mark.parametrize("skip", ["loaded", "filtered"])
def test_skipped_file_does_not_end_group(load, skip):
    """
    Tests that a file load_script passes over, because it was loaded by an earlier call or filtered out, does not
    end the group of a parse error before it, and is not loaded itself.
    """

    assert load(["a", "b", "c"], ["a"], **{skip: ["b"]}) == ["a", "c"]


def test_load_order_without_errors(load):
    """
    Tests the load order: libs, the game, then mods, with libs and mods sorted without their first directory. The
    numbered and lettered groups only decide where a parse error stops, and must not reorder files.
    """

    files = ["mods/x/m", "script", "libs/x/bar", "mods/y/01m", "00early", "libs/y/01cds"]
    expected = ["00common", "libs/y/01cds", "libs/x/bar", "00early", "script", "mods/y/01m", "mods/x/m"]

    assert load(files, common=["00common"]) == expected


@pytest.mark.parametrize(
    ("readonly", "common", "writes"), [(True, True, False), (True, False, True), (False, True, True)]
)
def test_parallel_script_cache(
    mocker: MockerFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readonly: bool, common: bool, writes: bool
) -> None:
    """Parallel test games can parse shared common scripts while still compiling their own game files."""
    common_dir = tmp_path / "common"
    directory = common_dir if common else tmp_path / "game"
    directory.mkdir()
    (directory / "sample.rpy").write_text("label sample:\n    pass\n")
    mocker.patch.object(renpy.config, "basedir", str(tmp_path))
    mocker.patch.object(renpy.config, "renpy_base", str(tmp_path))
    mocker.patch.object(renpy.config, "commondir", str(common_dir))
    mocker.patch.object(renpy, "macapp", False)
    if readonly:
        monkeypatch.setenv("RENPY_TEST_READONLY_COMMON", "1")
    else:
        monkeypatch.delenv("RENPY_TEST_READONLY_COMMON", raising=False)

    script = Script.__new__(Script)
    script.namemap = {}
    script.key = None
    script.serial = 0
    _, statements = script.load_file(str(directory), "sample.rpy")

    assert statements
    assert (directory / "sample.rpyc").exists() == writes


################################################################################
# Script.load_string
#
# The callers of load_string (renpy.load_string, the console, and the interactive director) rely on it to add
# either the whole string to the running game or nothing, and to leave the errors where they can read them.
################################################################################

STRING_FILENAME = "game/loaded.rpy"
"The file the script passed to load_string claims to be from."


@pytest.fixture
def string_script(mocker: MockerFixture) -> Script:
    """
    Installs an empty Script that load_string can add statements to, and returns it.

    The parser and the Python compiler are real. The Script is built without __init__, which would scan the real
    game. The parser's module-level error lists are replaced with fresh ones, so that errors from the test do not
    reach the engine's.
    """

    script = Script.__new__(Script)
    script.namemap = {}
    script.all_stmts = []
    script.all_pycode = []
    script.need_analysis = []
    script.need_compress = []
    script.record_pycode = True
    script.serial = 0
    script.translator = renpy.translation.ScriptTranslator()

    mocker.patch.object(renpy.game, "script", script)
    mocker.patch.object(renpy.parser, "parse_errors", [])
    mocker.patch.object(renpy.parser, "deferred_parse_errors", collections.defaultdict(list))
    # Script.load_string rebinds this module global; patching it lets mocker restore the engine's list.
    mocker.patch.object(renpy.parser, "parsed_expressions", [])

    return script


def test_load_string_adds_statements_with_compiled_python(string_script: Script):
    """A string without errors is added to the game, with its Python compiled and ready to run."""

    stmts, initcode = string_script.load_string(STRING_FILENAME, "$ loaded = 1 + 1\n")

    # The parser adds a return to the end of the string.
    assert stmts is not None and [type(node).__name__ for node in stmts] == ["Python", "Return"]
    assert initcode == []
    assert all(node in string_script.namemap for node in stmts)
    assert stmts[0].code.bytecode is not None
    assert renpy.parser.parse_errors == []


@pytest.mark.parametrize(
    "source, lines",
    [
        ('"A line of dialogue."\n$ 1 = broken\nreturn\n', [2]),
        ("python:\n    fine = 1\n    lazy import json\nreturn\n", [3]),
        ("$ 1 = broken\n$ fine = 1\n$ 2 = broken\n", [1, 3]),
        ("python:\n    1 = broken\n$ 1 = broken\n", [3, 2]),
    ],
    ids=["dollar-line", "lazy-import-in-block", "two-errors", "same-error-on-two-lines"],
)
def test_load_string_python_syntax_error_adds_nothing(string_script: Script, source: str, lines: list[int]):
    """
    A syntax error in the Python of an otherwise valid string is reported like a parse error: nothing is added
    to the game, and each error, naming the file and the line, is left once for the caller to read.

    Without this, the statements were added with Python that had not been compiled, and failed when run.
    """

    assert string_script.load_string(STRING_FILENAME, source) == (None, None)

    assert string_script.namemap == {}
    assert string_script.all_stmts == []
    assert string_script.need_analysis == []

    # A dollar-line is compiled twice, as an expression and as a statement, and must be reported once.
    assert len(renpy.parser.parse_errors) == len(lines), "\n".join(renpy.parser.parse_errors)

    for error, line in zip(renpy.parser.parse_errors, lines):
        assert error.startswith(f'File "{STRING_FILENAME}", line {line}:')


@pytest.mark.parametrize(
    "source, shown",
    [
        ("label a:\n    python:\n        y = 1\n        1 = broken\n", "    1 = broken\n    ^"),
        ("label a:\n    python:\n        return 5\n        b = 2\n", "    return 5\n    ^^^^^^^^"),
        ("label a:\n    $ w = 1; return 6\n", "    w = 1; return 6\n           ^^^^^^^^"),
    ],
    ids=["block", "block-compiler-error", "dollar-line-compiler-error"],
)
def test_load_string_python_syntax_error_points_at_the_code(string_script: Script, source: str, shown: str):
    """
    The reported syntax error shows the line of Python the error is on, with a caret under the code at fault,
    however far the Python is indented in the script.
    """

    assert string_script.load_string(STRING_FILENAME, source) == (None, None)

    assert len(renpy.parser.parse_errors) == 1
    assert renpy.parser.parse_errors[0].endswith("\n" + shown)


@pytest.mark.parametrize(
    "statement, carets", [("1 = broken", "^"), ("return 5", "^^^^^^^^")], ids=["parser-error", "compiler-error"]
)
def test_load_string_python_syntax_error_in_ren_py_points_at_the_code(
    string_script: Script, tmp_path: Path, statement: str, carets: str
):
    """
    In a _ren.py file, where the Python is written unindented and Ren'Py indents it to make it a block, the caret
    is still under the code at fault. The file is on disk because reporting the error reads it.

    The first line of the Python is long because, for a file that exists, Python limits the offset of an error
    its parser finds to the length of a line of the file other than the one the error is on, here that one.
    """

    lines = [
        "ignored = 1",
        '"""renpy',
        "init python:",
        '"""',
        'fine = "A line that is longer than the one the error is on."',
        "other = 1",
        f"also = 2; {statement}",
    ]
    source = "\n".join(lines) + "\n"
    path = tmp_path / "loaded_ren.py"
    path.write_text(source, encoding="utf-8")

    assert string_script.load_string(str(path), source) == (None, None)

    assert len(renpy.parser.parse_errors) == 1
    assert renpy.parser.parse_errors[0].endswith(f"\n    also = 2; {statement}\n              {carets}")


def test_load_string_python_syntax_error_in_missing_ren_py_is_reported(string_script: Script):
    """
    A syntax error in Python said to be from a _ren.py file that is not on disk, which is where the amount Ren'Py
    indented the Python by is read from, is still reported, with the caret placed as if nothing was indented.
    """

    source = '"""renpy\ninit python:\n"""\nalso = 2; return 5\n'

    assert string_script.load_string("game/missing_ren.py", source) == (None, None)

    assert len(renpy.parser.parse_errors) == 1
    assert renpy.parser.parse_errors[0].endswith("\n    also = 2; return 5\n              ^^^^^^^^")


def test_load_string_after_a_python_syntax_error_starts_clean(string_script: Script):
    """Once the caller has read the errors, a later string without errors loads, and does not report the old error."""

    assert string_script.load_string(STRING_FILENAME, "$ 1 = broken\nreturn\n") == (None, None)
    assert renpy.parser.get_parse_errors()

    stmts, _initcode = string_script.load_string(STRING_FILENAME, "$ fixed = 1\nreturn\n")

    assert stmts is not None and stmts[0].code.bytecode is not None
    assert renpy.parser.parse_errors == []


def test_load_string_keeps_deferred_errors_for_the_caller(string_script: Script, mocker: MockerFixture):
    """
    An error the parser deferred, here one that config.check_conflicting_properties turns on, stops the load and
    is still there for the caller to read afterwards.
    """

    mocker.patch.object(renpy.config, "check_conflicting_properties", True)
    renpy.parser.deferred_parse_errors["check_conflicting_properties"] = ["A deferred error."]

    assert string_script.load_string(STRING_FILENAME, "return\n") == (None, None)

    assert renpy.parser.parse_errors == ["A deferred error."]
    assert string_script.namemap == {}


def test_load_string_repeated_dialogue_does_not_spoil_the_next(string_script: Script, mocker: MockerFixture):
    """
    A string whose dialogue is given the translation identifier of a line already in the game, as when a line
    with an id clause is loaded a second time, loads, and is not reported as an error in a later, unrelated string.

    A duplicate identifier is only an error in developer mode, so the test turns that on. Without an id clause,
    the parser gives the second line an identifier of its own.
    """

    mocker.patch.object(renpy.config, "early_developer", True)
    repeated = '"A repeated line." id repeated_line\n'

    for source in [repeated, repeated, "$ unrelated = 1\n"]:
        stmts, _initcode = string_script.load_string(STRING_FILENAME, source)

        assert stmts is not None and all(node in string_script.namemap for node in stmts)
        assert renpy.parser.get_parse_errors() == []


def test_load_string_repeated_dialogue_does_not_spoil_a_nested_load(string_script: Script, mocker: MockerFixture):
    """
    A string that repeats a translation identifier may also hold a `python early` block, which runs while the
    string is being loaded. A string that block loads is not rejected for the repeated identifier.
    """

    mocker.patch.object(renpy.config, "early_developer", True)
    mocker.patch.dict(renpy.python.store_dicts["store"])
    repeated = '"A repeated line." id repeated_line\n'
    nested = 'python early:\n    _test_nested = renpy.game.script.load_string("game/nested.rpy", "$ nested = 1\\n")\n'

    assert string_script.load_string(STRING_FILENAME, repeated)[0] is not None
    assert string_script.load_string(STRING_FILENAME, repeated + nested)[0] is not None

    nested_stmts, _initcode = renpy.python.store_dicts["store"]["_test_nested"]

    assert nested_stmts is not None
    assert renpy.parser.get_parse_errors() == []


def test_load_string_with_parse_and_python_errors_does_not_spoil_the_next(string_script: Script):
    """
    A string rejected for a parse error may also hold Python that doesn't compile. That Python is dropped with
    the string, and is not reported as an error in the next string loaded.
    """

    assert string_script.load_string(STRING_FILENAME, "$ 1 = broken\nlabel :\n    pass\n") == (None, None)
    assert renpy.parser.get_parse_errors()

    stmts, _initcode = string_script.load_string(STRING_FILENAME, "$ fixed = 1\n")

    assert stmts is not None and stmts[0].code.bytecode is not None
    assert renpy.parser.parse_errors == []


def test_load_string_compiles_only_its_own_python(string_script: Script):
    """
    Python and expressions parsed before the string, and still waiting to be compiled, do not make the string fail
    when they have a syntax error, and are still waiting afterwards. They come from a file being parsed by a
    statement that loads the string, or from lines the console lexed as commands.
    """

    assert renpy.parser.parse("game/other.rpy", "$ 1 = broken\n") is not None
    pending = list(string_script.all_pycode)
    queued = list(renpy.parser.parsed_expressions)
    assert len(pending) == 1 and len(queued) == 1

    stmts, _initcode = string_script.load_string(STRING_FILENAME, "$ fixed = 1\n")

    assert stmts is not None and stmts[0].code.bytecode is not None
    assert renpy.parser.parse_errors == []
    assert string_script.all_pycode == pending
    assert renpy.parser.parsed_expressions == queued


def test_load_string_python_syntax_error_registers_no_translation(string_script: Script):
    """
    A translate python block that doesn't compile is not left with the translations, where a change of language
    would run it.
    """

    assert string_script.load_string(STRING_FILENAME, "translate french python:\n    1 = broken\n") == (None, None)

    translator = string_script.translator

    assert renpy.parser.parse_errors
    assert "french" not in translator.languages
    assert not translator.python["french"] and not translator.early_block["french"] and not translator.block["french"]


def test_load_string_python_syntax_error_forgets_compiler_flags(string_script: Script, mocker: MockerFixture):
    """
    An `rpy python` statement in a rejected string does not change how later Python from that filename is
    compiled, while one in a string that loads does.
    """

    mocker.patch.dict(renpy.python.file_compiler_flags, clear=True)
    source = "rpy python annotations\n$ {}\n"

    assert string_script.load_string(STRING_FILENAME, source.format("1 = broken")) == (None, None)
    assert dict(renpy.python.file_compiler_flags) == {}

    renpy.parser.get_parse_errors()
    stmts, _initcode = string_script.load_string(STRING_FILENAME, source.format("fixed = 1"))

    assert stmts is not None
    assert renpy.python.file_compiler_flags[STRING_FILENAME] != 0

