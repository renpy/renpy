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
Tests of py_compile and the stores: source locations, the rewriting of script Python, and store annotations.
"""

import __future__

import itertools
import sys
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

import renpy
from renpy.ast import PyExpr
from renpy.pyanalysis import CompilerCache
from renpy.python import py_compile
from renpy.sl2.slast import compile_expr

FILENAME = "game/x.rpy"
LINE = 42

# === Source locations ===


def test_eval_node_has_pyexpr_line():
    """An expression's AST carries the line of its PyExpr, not a line relative to the expression's source."""

    node = py_compile(PyExpr("a + b", FILENAME, LINE), "eval", ast_node=True)

    assert node.lineno == LINE


def test_exec_nodes_have_pyexpr_line():
    """A block's statement nodes are offset from the PyExpr's line, one source line per statement."""

    nodes = py_compile(PyExpr("x = 1\ny = 2", FILENAME, LINE), "exec", ast_node=True)

    assert [i.lineno for i in nodes] == [LINE, LINE + 1]


def test_eval_node_has_pyexpr_column():
    """The PyExpr's column shifts the first line, so carets in errors point into the .rpy source line."""

    node = py_compile(PyExpr("a + b", FILENAME, LINE, 3, None, 7), "eval", ast_node=True)

    assert (node.col_offset, node.end_col_offset) == (7, 12)


def test_multiline_eval_node_has_pyexpr_line():
    """
    A multi-line expression is compiled wrapped in parentheses on lines of their own. That wrapping must not
    shift the result off the PyExpr's line.
    """

    node = py_compile(PyExpr("a +\nb", FILENAME, LINE), "eval", ast_node=True)

    assert (node.lineno, node.end_lineno) == (LINE, LINE + 1)


def test_syntax_error_reports_pyexpr_location():
    """A syntax error found while building the AST names the PyExpr's file and line."""

    with pytest.raises(SyntaxError) as excinfo:
        py_compile(PyExpr("1 +", FILENAME, LINE), "eval", ast_node=True)

    assert excinfo.value.filename == FILENAME
    assert excinfo.value.lineno == LINE


@pytest.mark.parametrize(
    "source, mode, column, error_line, token",
    [
        ("y = 1\n1 = broken\n", "exec", 8, 1, "1"),
        ("zz = 2; lazy import json\n", "exec", 8, 0, "lazy import json"),
        ("return 5; a = 1\nb = 2\nc = 3\n", "exec", 8, 0, "return 5"),
        ("b = 2\nzzz = 3; return 5; c = 3\n", "exec", 8, 1, "return 5"),
        ("    b = 2\n    zzz = 3; return 5; c = 3\n", "exec", 0, 1, "return 5"),
        (PyExpr("w = 1; return 6; x = 2", FILENAME, LINE, 3, None, 6), "exec", 0, 0, "return 6"),
        (PyExpr("w = 1\nx = 2; return 6", FILENAME, LINE, 3, None, 6), "exec", 0, 1, "return 6"),
        (PyExpr("[1,\n 2, (yield)]", FILENAME, LINE, 3, None, 6), "eval", 0, 1, "yield"),
    ],
    ids=[
        "parser",
        "rewriting",
        "compiler-first-line",
        "compiler-later-line",
        "compiler-indented",
        "compiler-pyexpr",
        "compiler-pyexpr-later-line",
        "compiler-eval-later-line",
    ],
)
def test_syntax_error_text_and_offsets_agree(
    source: str, mode: renpy.python.CompileMode, column: int, error_line: int, token: str
):
    """
    Whichever stage of compiling finds a syntax error, the error's text is the line of the source it is on, and
    its offsets are where the offending code starts and ends in that text. Its line number is the line in the file.

    Code that reports the error draws carets under the text between the offsets. The compiler proper finds its
    errors after the code has been given its place in the file, which is `column` to the right of where it is in
    the source on all lines, or on the first line alone for a PyExpr, and used to report them with the text of
    another line.
    """

    with pytest.raises(SyntaxError) as excinfo:
        py_compile(source, mode, filename=FILENAME, lineno=LINE, column=column, cache=False)

    error = excinfo.value

    assert error.lineno == LINE + error_line
    assert error.text is not None and error.offset is not None and error.end_offset is not None
    assert error.text[error.offset - 1 : error.end_offset - 1] == token


def test_screen_expression_traceback_line(mocker):
    """
    An exception raised by a compiled screen expression reports the expression's .rpy line.

    This follows the path screen language uses, from the compiler cache through slast.compile_expr. The traceback is
    checked rather than co_firstlineno, which does not follow the AST for eval code. new_ccache is patched so that the
    test's entry is not written to the analysis cache.
    """

    mocker.patch.object(renpy.pyanalysis, "new_ccache", CompilerCache())

    code = compile_expr((FILENAME, LINE), CompilerCache().ast_eval(PyExpr("undefined_name", FILENAME, LINE)))

    with pytest.raises(NameError) as excinfo:
        eval(code, {})

    # The first entry is this test's frame, and the next is the compiled expression's.
    expression_tb = excinfo.tb.tb_next

    assert expression_tb.tb_frame.f_code.co_filename == FILENAME
    assert expression_tb.tb_lineno == LINE


def test_repeated_expression_on_line_keeps_own_column(mocker):
    """
    The same expression text twice on one line, as in `xpos a ypos a`, gets a separate AST for each column.

    A PyExpr compares as a plain string, so the compiler cache has to key on the column explicitly. Otherwise the second
    expression would reuse the first one's node, and errors in it would point at the first one.
    """

    mocker.patch.object(renpy.pyanalysis, "new_ccache", CompilerCache())

    cache = CompilerCache()

    first = cache.ast_eval(PyExpr("a", FILENAME, LINE, 3, None, 5))
    second = cache.ast_eval(PyExpr("a", FILENAME, LINE, 3, None, 20))

    assert (first.col_offset, second.col_offset) == (5, 20)

    first = cache.ast_exec(PyExpr("a", FILENAME, LINE, 3, None, 5))
    second = cache.ast_exec(PyExpr("a", FILENAME, LINE, 3, None, 20))

    assert (first[0].col_offset, second[0].col_offset) == (5, 20)


# === Script Python in a store ===

store_serial = itertools.count()


class Store:
    """
    A store created for one test.

    `name` is its full name, `values` its StoreDict, and `module` its StoreModule.
    """

    def __init__(self, name: str):
        renpy.python.create_store(name)

        self.name: str = name
        self.values: renpy.python.StoreDict = renpy.python.store_dicts[name]
        self.module: types.ModuleType = sys.modules[name]

    def run(self, source: str, mode: renpy.python.CompileMode = "exec", lineno: int = 1) -> None:
        """Compiles `source` as script Python, without the bytecode cache, and executes it in this store."""

        code = py_compile(source, mode, filename=FILENAME, lineno=lineno, cache=False)
        renpy.python.py_exec_bytecode(code, mode == "hide", store=self.name)


def make_store() -> Store:
    """Creates a store with a name no other test has used."""

    return Store(f"store._test_python_{next(store_serial)}")


def remove_store(store: Store) -> None:
    """Removes every trace of `store`, so tests do not see each other's stores."""

    del renpy.python.store_dicts[store.name]
    del renpy.python.store_modules[store.name]
    del sys.modules[store.name]
    renpy.python.initialized_store_dicts.discard(store.name)
    del renpy.python.store_dicts["store"][store.name.rpartition(".")[2]]


@pytest.fixture
def game_log(mocker) -> None:
    """Gives revertable objects made by script Python a log to record mutations in, without a running game."""

    mocker.patch.object(renpy.game, "log", types.SimpleNamespace(mutated={}))


@pytest.fixture
def store(game_log: None) -> Iterator[Store]:
    """A new, empty store, while the init phase is running."""

    rv = make_store()
    yield rv
    remove_store(rv)


@pytest.fixture
def after_init(mocker) -> None:
    """Makes the engine consider the init phase over, which is when a clean copy of the stores exists."""

    mocker.patch.object(renpy.python, "clean_store_backup", object())


ANNOTATION_NAMES = {"__annotate__", "__conditional_annotations__", "__annotations__"}


def test_init_annotations_are_evaluated_when_read(store: Store):
    """
    Annotations made during init are kept unevaluated, so one may name a class that a later block defines.

    The store itself must hold none of the objects Python creates for module annotations, since anything in a store
    can be saved.
    """

    store.run("x: int = 1\n")
    store.run("y: Later = 2\nz: str\n")
    store.run("class Later: pass\n")

    assert (store.values["x"], store.values["y"]) == (1, 2)
    assert "z" not in store.values
    assert store.module.__annotations__ == {"x": int, "y": store.values["Later"], "z": str}
    assert not ANNOTATION_NAMES & set(store.values)


def test_unevaluable_annotation_raises_only_when_read(store: Store):
    """An annotation naming something undefined raises when the annotations are read, and works once it is defined."""

    store.run("x: Missing = 1\n")

    with pytest.raises(NameError, match="Missing"):
        _ = store.module.__annotations__

    store.run("Missing = bytes\n")

    assert store.module.__annotations__ == {"x": bytes}


def test_only_executed_annotations_are_recorded(store: Store):
    """An annotation in a branch that does not run, or after the statement that raises, is not recorded."""

    store.run("if False:\n    q: str = ''\n")

    with pytest.raises(ZeroDivisionError):
        store.run("a: int = 1\n1 / 0\nb: int = 2\n")

    assert store.module.__annotations__ == {"a": int}


def test_later_annotation_replaces_earlier(store: Store):
    """Annotating a name again, or running the same block twice, leaves one entry holding the latest annotation."""

    block = "x: int = 1\n"

    store.run(block)
    store.run(block)
    assert store.module.__annotations__ == {"x": int}

    store.run("x: str = ''\n")
    assert store.module.__annotations__ == {"x": str}


def test_annotations_after_init_are_ignored(store: Store, after_init: None):
    """
    After init, an annotated assignment only assigns.

    The store's change tracking must report the assigned variable and nothing else, since every changed name is
    saved and rolled back.
    """

    store.values.begin()
    store.run("x: int = 1\ny: str\n")
    changes, _ = store.values.get_changes(True, None)

    assert store.values["x"] == 1
    assert set(changes) == {"x"}
    assert store.module.__annotations__ == {}
    assert not ANNOTATION_NAMES & set(store.values)


def test_init_annotations_survive_the_end_of_init(store: Store, mocker):
    """Annotations made during init are still reported after init, when later ones are ignored."""

    store.run("x: int = 1\n")
    mocker.patch.object(renpy.python, "clean_store_backup", object())
    store.run("y: str = ''\n")

    assert store.module.__annotations__ == {"x": int}


def test_reset_forgets_annotations(store: Store):
    """Resetting a store, as a reload does, forgets its annotations, so a reloaded game does not report stale ones."""

    store.run("x: int = 1\n")
    store.values.reset()

    assert store.module.__annotations__ == {}


def test_attribute_and_hide_annotations_are_not_recorded(store: Store):
    """
    Annotations Python does not record for a module are not recorded for a store.

    These are annotated attribute and parenthesized targets, which still assign, and names in a hide block, which
    are local to the block.
    """

    store.run("class Box: pass\nbox = Box()\nbox.field: int = 3\n(paren): int = 4\nbox.other: int\n")
    store.run("hidden: int = 5\n", mode="hide")

    assert (store.values["box"].field, store.values["paren"]) == (3, 4)
    assert not hasattr(store.values["box"], "other")
    assert "hidden" not in store.values
    assert store.module.__annotations__ == {}
    assert not ANNOTATION_NAMES & set(store.values)


def test_bare_attribute_annotation_evaluates_its_object(store: Store):
    """`missing.field: int` still fails when `missing` is undefined, as it does in Python."""

    with pytest.raises(NameError, match="missing"):
        store.run("missing.field: int\n")


def test_bare_subscript_annotation_evaluates_its_object_and_index(store: Store):
    """
    `a[i, j:k]: int` evaluates `a`, then each part of the index, without subscripting `a`, as it does in Python.

    The object here is None, which can't be subscripted, so a subscription would raise.
    """

    store.run(
        "seen = []\n"
        "def note(value, result=0):\n"
        "    seen.append(value)\n"
        "    return result\n"
        "note('object', None)[note('first'), note('lower'):note('upper'):note('step')]: int\n"
    )

    assert store.values["seen"] == ["object", "first", "lower", "upper", "step"]
    assert store.module.__annotations__ == {}


@pytest.mark.parametrize(
    "annotation",
    ["(yield 1)", "(y := int)"],
    ids=["yield", "assignment-expression"],
)
def test_annotation_python_rejects_is_a_syntax_error(annotation: str):
    """An annotation Python doesn't allow is reported when the block is compiled, at its line in the file."""

    with pytest.raises(SyntaxError) as excinfo:
        py_compile(f"w = 0\nx: {annotation} = 1\n", "exec", filename=FILENAME, lineno=LINE, cache=False)

    assert excinfo.value.filename == FILENAME
    assert excinfo.value.lineno == LINE + 1


def test_global_statement_after_annotation_is_a_syntax_error(store: Store):
    """`global x` after a store-level `x: int` is an error, as in Python; before it, or in a function, it is allowed."""

    with pytest.raises(SyntaxError, match="annotated name 'x' can't be global") as excinfo:
        py_compile("x: int\nglobal x\n", "exec", filename=FILENAME, lineno=LINE, cache=False)

    assert excinfo.value.filename == FILENAME
    assert excinfo.value.lineno == LINE + 1

    store.run("global y\ny: int = 1\nz: int = 2\ndef set_z():\n    global z\n    z = 3\nset_z()\n")

    assert (store.values["y"], store.values["z"]) == (1, 3)


def test_annotation_warning_is_given_once(mocker):
    """A warning Python gives for a store-level annotation is recorded once, at the annotation's place in the file."""

    cache = mocker.patch.object(renpy.python, "compile_cache", renpy.python.CompileCache())

    py_compile("w = 0\nx: int if w is 1 else str = 1\n", "exec", filename=FILENAME, lineno=LINE)

    recorded = [(filename, line) for entries in cache.warnings.values() for filename, line, _text in entries]

    assert recorded == [(FILENAME, LINE + 1)]


SCRIPT_ON_DISK = "label a:\n    python:\n        x = 1\n        also = 2; more = 3; 1 = broken; y = '\\d'\n"
"A script whose python block, on lines 3 and 4, is what the tests below compile. Line 4 is its longest line."


@pytest.mark.parametrize("indent", ["", "    "], ids=["dedented", "indented"])
def test_parser_error_in_a_file_on_disk_is_not_placed_by_another_line(tmp_path: Path, indent: str):
    """
    A syntax error Python's parser finds in a block of a file that exists has the file's name and line, and
    offsets that span the code at fault.

    Python reads the file it is told the code is from while it parses. Line 2 of the block is line 4 of the file,
    and Python used to limit the offsets to the length of an earlier and shorter line of the file, the one with
    the number the line has in the code it was given.
    """

    path = tmp_path / "script.rpy"
    path.write_text(SCRIPT_ON_DISK, encoding="utf-8")
    source = f"{indent}x = 1\n{indent}also = 2; more = 3; 1 = broken; y = 1\n"

    with pytest.raises(SyntaxError) as excinfo:
        py_compile(source, "exec", filename=str(path), lineno=3, cache=False)

    error = excinfo.value

    assert (error.filename, error.lineno) == (str(path), 4)
    assert error.text is not None and error.offset is not None and error.end_offset is not None
    assert error.text[error.offset - 1 : error.end_offset - 1] == "1"


@pytest.mark.parametrize(
    "source, mode, lineno, shown",
    [
        ("x = 1\nalso = 2; y = '\\d'\n", "exec", 3, "also = 2; y = '\\d'"),
        ("    x = 1\n    also = 2; y = '\\d'\n", "exec", 3, "also = 2; y = '\\d'"),
        ("'\\d'", "eval", 4, "'\\d'"),
        ("['a',\n '\\d']", "eval", 3, "'\\d']"),
        ("('a',\n '\\d')", "eval", 3, "'\\d')"),
        ("x = 'a\u2028b'\nalso = 2; y = '\\d'\n", "exec", 3, "also = 2; y = '\\d'"),
    ],
    ids=["block", "indented-block", "literal", "list-on-a-later-line", "literal-on-a-later-line", "line-separator"],
)
def test_parse_warning_is_recorded_at_its_place_in_the_file(
    mocker, tmp_path: Path, source: str, mode: renpy.python.CompileMode, lineno: int, shown: str
):
    """
    A warning Python gives while parsing, here for an invalid escape sequence on line 4 of a file that exists, is
    recorded for lint with the file's name, that line number, and the line of Python it is about.

    It used to be recorded with its line number within the code compiled, and so with another line of the file.
    A Unicode line separator inside a string does not end a line of Python, and must not be counted as one when
    the line is looked up.
    """

    cache = mocker.patch.object(renpy.python, "compile_cache", renpy.python.CompileCache())
    path = tmp_path / "script.rpy"
    path.write_text(SCRIPT_ON_DISK, encoding="utf-8")

    py_compile(source, mode, filename=str(path), lineno=lineno)

    [(filename, line, text)] = [entry for entries in cache.warnings.values() for entry in entries]

    assert (filename, line) == (str(path), 4)
    assert text.startswith(f"{path}:4: SyntaxWarning: ")
    assert text.rstrip("\n").endswith("\n  " + shown)


def test_annotation_with_its_own_scope_is_accepted(store: Store):
    """A yield inside a lambda in an annotation belongs to the lambda, and is allowed, as it is in Python."""

    store.run("x: (lambda: (yield)) = 1\n")

    assert store.values["x"] == 1
    assert callable(store.module.__annotations__["x"])


def test_future_annotations_are_recorded_the_same_way(store: Store, mocker):
    """With the annotations future import in effect, store annotations are still kept out of the store and evaluated."""

    mocker.patch.dict(renpy.python.file_compiler_flags, {FILENAME: __future__.annotations.compiler_flag})

    store.run("x: int = 1\n")

    assert store.module.__annotations__ == {"x": int}
    assert not ANNOTATION_NAMES & set(store.values)


def test_annotations_item_in_store_is_ignored(store: Store):
    """
    A store variable named __annotations__ does not replace the store's annotations.

    A save made by a Ren'Py that used Python 3.12 can hold such a dict, which is restored into the store on load.
    """

    store.run("x: int = 1\n")
    store.values["__annotations__"] = {"stale": float}

    assert store.module.__annotations__ == {"x": int}


def test_class_and_function_annotations_are_untouched(store: Store):
    """
    Annotations in a class body, on a function, or of a function's locals belong there, not to the store.

    The coroutine is run by hand, since nothing in the engine runs one.
    """

    store.run("class A:\n    x: int = 1\ndef f(a: str) -> bytes: pass\n")
    store.run(
        "def g():\n    local: int = 1\n"
        "async def h():\n    local: int = 1\n"
        "g()\n"
        "try:\n    h().send(None)\nexcept StopIteration:\n    pass\n"
    )

    assert store.values["A"].__annotations__ == {"x": int}
    assert store.values["f"].__annotations__ == {"a": str, "return": bytes}
    assert store.module.__annotations__ == {}


@pytest.mark.parametrize(
    "source, mode, error_line",
    [
        ("x = 1\nlazy import json\n", "exec", 1),
        ("x = 1\nlazy from json import dumps\n", "exec", 1),
        ("x = 1\nlazy import json\n", "hide", 1),
        ("    x = 1\n    lazy import json\n", "exec", 1),
        ("def f():\n    lazy import json\n", "exec", 1),
        ("class A:\n    x = 1\n    lazy from json import dumps\n", "exec", 2),
    ],
    ids=["import", "from", "hide", "indented", "function", "class"],
)
def test_lazy_import_is_a_syntax_error(source: str, mode: renpy.python.CompileMode, error_line: int):
    """
    A lazy import in script Python is rejected when compiled, with the file and line of the import statement.

    A lazy import would leave a proxy object in the store that cannot be saved. `error_line` is the statement's
    offset from the first line of the source.
    """

    with pytest.raises(SyntaxError, match="lazy imports are not supported") as excinfo:
        py_compile(source, mode, filename=FILENAME, lineno=LINE, cache=False)

    error = excinfo.value

    assert error.filename == FILENAME
    assert (error.lineno, error.end_lineno) == (LINE + error_line, LINE + error_line)
    assert error.text is not None and "lazy" in error.text


def test_syntax_error_end_line_is_in_file_coordinates():
    """A syntax error Python reports with an end line has that line shifted to the file's numbering, like the start."""

    with pytest.raises(SyntaxError) as excinfo:
        py_compile("x = 1\ny = (1 +\n", "exec", filename=FILENAME, lineno=LINE, cache=False)

    assert excinfo.value.lineno == LINE + 1
    assert excinfo.value.end_lineno is not None and excinfo.value.end_lineno >= excinfo.value.lineno


def test_rejected_lazy_import_does_not_affect_later_compiles(store: Store):
    """
    After a lazy import inside a function is rejected, a later store-level import is still tracked for constness.

    The compiler notes whether it is inside a function while walking the code. An error raised partway through must
    not leave that note set for the next compile, which would stop `from ... import` from carrying const
    declarations over to the importing store.
    """

    with pytest.raises(SyntaxError):
        py_compile("def f():\n    lazy import json\n", "exec", filename=FILENAME, cache=False)

    source = make_store()
    source_name = source.name.removeprefix("store.")
    constant = f"{source_name}.VALUE"
    imported = f"{store.name.removeprefix('store.')}.VALUE"

    try:
        source.run("VALUE = 1\n")
        renpy.pyanalysis.const(constant)

        store.run(f"from store.{source_name} import VALUE\n")

        assert imported in renpy.pyanalysis.constants
    finally:
        renpy.pyanalysis.constants.discard(constant)
        renpy.pyanalysis.constants.discard(imported)
        remove_store(source)


@pytest.mark.parametrize(
    "statement, imported_name",
    [("from .child import VALUE", "VALUE"), ("from . import child as alias\nVALUE = alias.VALUE", "alias.VALUE")],
    ids=["from-relative-module", "from-package"],
)
def test_relative_import_binds_and_tracks_constness(store: Store, statement: str, imported_name: str):
    """
    `from .child import VALUE` and `from . import child as alias` in a store import from the store's own substore,
    and a constant of that substore is constant under the name it can be reached by in the importing store.
    """

    child = f"{store.name}.child"
    renpy.python.create_store(child)

    short_name = store.name.removeprefix("store.")
    declared = f"{short_name}.child.VALUE"
    imported = f"{short_name}.{imported_name}"

    try:
        renpy.python.store_dicts[child]["VALUE"] = 7
        renpy.pyanalysis.const(declared)

        store.run(statement + "\n")

        assert store.values["VALUE"] == 7
        assert imported in renpy.pyanalysis.constants

    finally:
        renpy.pyanalysis.constants.discard(declared)
        renpy.pyanalysis.constants.discard(imported)
        del renpy.python.store_dicts[child]
        del renpy.python.store_modules[child]
        del sys.modules[child]
        renpy.python.initialized_store_dicts.discard(child)


def test_relative_import_may_rebind_a_builtin_name(store: Store):
    """
    A relative import that binds a name the engine's own bookkeeping could be tempted to use, here `globals`, still
    succeeds: the code that tracks constness after the import does not look that name up in the store.
    """

    child = f"{store.name}.child"
    renpy.python.create_store(child)

    try:
        store.run("from . import child as globals\n")

        assert store.values["globals"] is sys.modules[child]

    finally:
        del renpy.python.store_dicts[child]
        del renpy.python.store_modules[child]
        del sys.modules[child]
        renpy.python.initialized_store_dicts.discard(child)


@pytest.mark.parametrize(
    "package_globals, module_name, has_path, has_spec",
    [({}, "", True, False), ({"__package__": None}, ".module", False, False), ({}, ".module.deeper", False, True)],
    ids=["no-package-in-a-package", "package-is-none-in-a-module", "spec-names-the-package"],
)
@pytest.mark.filterwarnings("ignore:can't resolve package:ImportWarning")
def test_relative_import_without_a_package_uses_the_name(
    store: Store, package_globals: dict[str, None], module_name: str, has_path: bool, has_spec: bool
):
    """
    Script Python run in globals that are not a store, and have no `__package__` or a None one, resolves a
    relative import as Python does: against the parent its `__spec__` gives, or without one against `__name__`,
    which names the package itself when there is a `__path__` and a module inside the package otherwise. The
    import binds the name and tracks its constness, where it used to raise after binding it.

    Python warns that it had to fall back on `__name__`, which is the case being tested.
    """

    child = f"{store.name}.child"
    renpy.python.create_store(child)

    short_name = store.name.removeprefix("store.")
    declared = f"{short_name}.child.VALUE"
    imported = f"{short_name}{module_name}.VALUE"

    module_globals: dict[str, object] = {
        "__name__": store.name + module_name,
        "_renpy_exports": renpy.exports,
        **package_globals,
    }

    if has_path:
        module_globals["__path__"] = []

    if has_spec:
        # The name is then of no use in finding the package, being two levels below it.
        module_globals["__spec__"] = types.SimpleNamespace(parent=store.name)

    try:
        renpy.python.store_dicts[child]["VALUE"] = 7
        renpy.pyanalysis.const(declared)

        code = py_compile("from .child import VALUE\n", "exec", filename=FILENAME, cache=False)
        renpy.python.py_exec_bytecode(code, globals=module_globals)

        assert module_globals["VALUE"] == 7
        assert imported in renpy.pyanalysis.constants

    finally:
        renpy.pyanalysis.constants.discard(declared)
        renpy.pyanalysis.constants.discard(imported)
        del renpy.python.store_dicts[child]
        del renpy.python.store_modules[child]
        del sys.modules[child]
        renpy.python.initialized_store_dicts.discard(child)


def test_import_from_default_store_tracks_constness(store: Store):
    """
    A constant of the default store imported into another store, as `from store import` or, from a store directly
    under it, `from . import`, is constant there. Constants of the default store are named without a prefix.
    """

    short_name = store.name.removeprefix("store.")
    imported = {f"{short_name}.absolute", f"{short_name}.relative"}

    try:
        renpy.python.store_dicts["store"]["_test_python_constant"] = 7
        renpy.pyanalysis.const("_test_python_constant")

        store.run("from store import _test_python_constant as absolute\n")
        store.run("from . import _test_python_constant as relative\n")

        assert (store.values["absolute"], store.values["relative"]) == (7, 7)
        assert imported <= renpy.pyanalysis.constants

    finally:
        renpy.pyanalysis.constants.difference_update(imported | {"_test_python_constant"})
        del renpy.python.store_dicts["store"]["_test_python_constant"]


def test_import_into_default_store_tracks_constness_except_in_hide_block(store: Store):
    """
    A constant imported into the default store is constant there, under its unprefixed name. The same import in a
    hide block binds a local variable, and must not make a store variable of that name constant.
    """

    short_name = store.name.removeprefix("store.")
    declared = f"{short_name}.VALUE"
    imported = {"_test_python_imported", "_test_python_hidden"}

    try:
        store.run("VALUE = 7\n")
        renpy.pyanalysis.const(declared)

        default = "from store.{} import VALUE as {}\n"
        code = py_compile(default.format(short_name, "_test_python_imported"), "exec", filename=FILENAME, cache=False)
        renpy.python.py_exec_bytecode(code, False, store="store")

        code = py_compile(default.format(short_name, "_test_python_hidden"), "hide", filename=FILENAME, cache=False)
        renpy.python.py_exec_bytecode(code, True, store="store")

        assert renpy.python.store_dicts["store"]["_test_python_imported"] == 7
        assert imported & renpy.pyanalysis.constants == {"_test_python_imported"}

    finally:
        renpy.pyanalysis.constants.difference_update(imported | {declared})
        renpy.python.store_dicts["store"].pop("_test_python_imported", None)


def test_regular_import_still_works(store: Store):
    """An import without `lazy` binds the module."""

    store.run("import json\n")

    assert store.values["json"] is sys.modules["json"]


@pytest.mark.parametrize(
    "expression, expected_type, expected",
    [
        ("[*x for x in data]", renpy.revertable.RevertableList, [1, 2, 3]),
        ("{*x for x in data}", renpy.revertable.RevertableSet, {1, 2, 3}),
        ("{**d for d in dicts}", renpy.revertable.RevertableDict, {"a": 1, "b": 2}),
        ("t'{[1, 2]}'.interpolations[0].value", renpy.revertable.RevertableList, [1, 2]),
    ],
    ids=["list-unpacking", "set-unpacking", "dict-unpacking", "template-string"],
)
def test_newer_syntax_makes_revertable_containers(store: Store, expression: str, expected_type: type, expected: object):
    """
    Containers made by comprehension unpacking and inside template strings are revertable, at store level and in a function.
    """

    store.run(
        "data = [[1], [2, 3]]\n"
        "dicts = [{'a': 1}, {'b': 2}]\n"
        f"top = {expression}\n"
        "def make(data, dicts):\n"
        f"    return {expression}\n"
        "inner = make(data, dicts)\n"
    )

    for name in ("top", "inner"):
        assert type(store.values[name]) is expected_type
        assert store.values[name] == expected


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("[*(x + tail) for x in data]", [1, 0, 2, 0]),
        ("{*(x + tail) for x in data}", {0, 1, 2}),
        ("{**(d | extra) for d in dicts}", {"a": 1, "b": 2, "c": 3}),
        ("tuple((*(x + tail) for x in data))", (1, 0, 2, 0)),
    ],
    ids=["list-unpacking", "set-unpacking", "dict-unpacking", "generator-unpacking"],
)
def test_unpacking_comprehension_reads_locals_of_an_expression(store: Store, expression: str, expected: object):
    """
    An unpacking comprehension in an expression evaluated with local variables can use them in its body.

    The locals here aren't in the store. Python gives a generator expression its own scope, which sees the globals
    but not the locals passed to eval, so the compiler passes the variables it reads in as arguments.
    """

    scope = {"data": [[1], [2]], "dicts": [{"a": 1}, {"b": 2}], "tail": [0], "extra": {"c": 3}}

    code = py_compile(expression, "eval", filename=FILENAME, cache=False)

    assert renpy.python.py_eval_bytecode(code, store.values, scope) == expected
