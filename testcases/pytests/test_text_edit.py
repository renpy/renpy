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

from types import SimpleNamespace

import pytest

from renpy.text import edit, textsupport

# ============================================================================
# Characters and words.


@pytest.mark.parametrize(
    ("text", "pos", "expected"),
    [
        ("abc", 1, 2),
        ("abc", 3, 3),
        ("éx", 0, 2),  # e with a combining acute accent.
        ("\U0001f44d\U0001f3fdx", 0, 2),  # Thumbs up with a skin tone.
        ("\U0001f469‍\U0001f4bbx", 0, 3),  # Woman technologist, joined with ZWJ.
        ("\U0001f1ef\U0001f1f5\U0001f1fa\U0001f1f8", 0, 2),  # Two flags.
        ("\U0001f1ef\U0001f1f5\U0001f1fa\U0001f1f8", 2, 4),
        ("a\r\nb", 1, 3),
        ("a‍b", 0, 3),  # A ZWJ joins the letter after it, even a plain one.
    ],
)
def test_next_grapheme(text, pos, expected):
    """
    Moving right steps over a whole user-perceived character:
    accents, emoji sequences, and flags (pairs of regional indicators) are not split.
    """

    assert edit.next_grapheme(text, pos) == expected


@pytest.mark.parametrize(
    ("text", "pos", "expected"),
    [
        ("abc", 2, 1),
        ("abc", 0, 0),
        ("xé", 3, 1),
        ("\U0001f1ef\U0001f1f5\U0001f1fa\U0001f1f8", 4, 2),
    ],
)
def test_prev_grapheme(text, pos, expected):
    """
    Moving left and backspace step over a whole user-perceived character.
    """

    assert edit.prev_grapheme(text, pos) == expected


def test_snap_grapheme_moves_out_of_a_cluster():
    """
    A position inside a character, as a mouse click can produce, moves to the start of that character.
    """

    assert edit.snap_grapheme("xéy", 2) == 1
    assert edit.snap_grapheme("xéy", 3) == 3


@pytest.mark.parametrize(
    ("text", "pos", "expected"),
    [
        ("hello world", 11, 6),
        ("hello world", 8, 6),
        ("hello world", 6, 0),
        ("hello   world", 8, 0),
        ("say, hello", 4, 0),  # Punctuation is skipped like spaces, as in native text boxes.
        ("say, hello", 10, 5),
        ("hello...", 8, 0),
        ("foo.bar", 7, 4),  # Punctuation between letters still ends a word.
        ("one\n...", 7, 3),  # The line break stops the skip.
        ("one\ntwo", 4, 3),  # The start of a line stops at the line break.
        ("漢字ひらがなカタカナ", 10, 6),  # Japanese splits where the script changes.
        ("漢字ひらがなカタカナ", 6, 2),
    ],
)
def test_word_left(text, pos, expected):
    """
    Ctrl+Left moves to the start of the word before the caret, skipping spaces and punctuation first.
    """

    assert edit.word_left(text, pos) == expected


@pytest.mark.parametrize(
    ("text", "pos", "stop_at_end", "expected"),
    [
        ("hello world", 0, False, 6),
        ("hello world", 0, True, 5),
        ("hello world", 5, False, 6),
        ("hello world", 5, True, 11),
        ("say, hello", 0, False, 5),  # Punctuation is skipped like spaces, as in native text boxes.
        ("say, hello", 3, False, 5),
        ("say, hello", 0, True, 3),
        ("say, hello", 3, True, 10),
        ("foo.bar", 0, False, 4),
        ("foo.bar", 0, True, 3),
        ("one\ntwo", 0, False, 3),  # Windows stops at the end of the line first...
        ("one\ntwo", 3, False, 4),  # ...then at the start of the next.
        ("hello", 5, False, 5),
    ],
)
def test_word_right(text, pos, stop_at_end, expected):
    """
    Ctrl+Right follows the platform convention:
    the start of the next word on Windows, the end of the current word elsewhere.
    """

    assert edit.word_right(text, pos, stop_at_end) == expected


@pytest.mark.parametrize(("windows", "expected"), [(True, 5), (False, 3)])
def test_word_right_platform_default(monkeypatch: pytest.MonkeyPatch, windows: bool, expected: int):
    """
    By default, Ctrl+Right stops at the start of the next word on Windows,
    and at the end of the word elsewhere.
    """

    monkeypatch.setattr(edit.renpy, "windows", windows)
    assert edit.word_right("say, hello", 0) == expected


@pytest.mark.parametrize(
    ("text", "pos", "expected"),
    [
        ("hello world", 2, (0, 5)),
        ("hello world", 5, (5, 6)),  # Before the space, the space is selected.
        ("hello world", 11, (6, 11)),  # At the end, the last word.
        ("a  b", 2, (1, 3)),
        ("say, hello", 3, (3, 4)),  # Punctuation is selected on its own.
        ("one\ntwo", 3, (0, 3)),  # At a line end, the word before it.
        ("one\n\ntwo", 4, (4, 4)),  # An empty line has no word.
        ("", 0, (0, 0)),
    ],
)
def test_word_at(text, pos, expected):
    """
    A double click selects the run of characters of one kind at the click.
    """

    assert edit.word_at(text, pos) == expected


def test_line_at():
    """
    A triple click selects the line, without its line break.
    """

    text = "one\ntwo\nthree"

    assert edit.line_at(text, 0) == (0, 3)
    assert edit.line_at(text, 3) == (0, 3)
    assert edit.line_at(text, 5) == (4, 7)
    assert edit.line_at(text, 13) == (8, 13)


@pytest.mark.parametrize(
    "pos, expected",
    [
        (0, 0),
        (2, 0),
        (4, 0),
        (6, 4),
        (8, 4),
        (13, 8),
    ],
)
def test_paragraph_up(pos, expected):
    """
    Ctrl+Up moves to the start of the paragraph, or to the start of the one before when already there.
    """

    assert edit.paragraph_up("one\ntwo\nthree", pos) == expected


@pytest.mark.parametrize(
    "pos, expected",
    [
        (0, 4),
        (3, 4),
        (4, 8),
        (9, 13),
        (13, 13),
    ],
)
def test_paragraph_down(pos, expected):
    """
    Ctrl+Down moves to the start of the next paragraph, or to the end of the last.
    """

    assert edit.paragraph_down("one\ntwo\nthree", pos) == expected


def test_plain_text_removes_tags_and_escapes():
    """
    The prefix and suffix of an input can contain text tags, which take up no characters on screen.
    """

    assert edit.plain_text("{b}Name:{/b} {{x}") == "Name: {x}"


# ============================================================================
# Undo.


def test_history_groups_changes_of_one_kind():
    """
    Typed characters are undone together, and a different kind of change starts a new group.
    """

    history = edit.EditHistory()

    history.record(("", 0, None), "insert")
    history.record(("a", 1, None), "insert")
    history.record(("ab", 2, None), "backspace")

    assert history.undo(("a", 1, None)) == ("ab", 2, None)
    assert history.undo(("ab", 2, None)) == ("", 0, None)
    assert history.undo(("", 0, None)) is None


def test_history_end_group_separates_changes():
    """
    Moving the caret ends a group, so typing in two places is undone in two steps.
    """

    history = edit.EditHistory()

    history.record(("", 0, None), "insert")
    history.end_group()
    history.record(("ab", 0, None), "insert")

    assert history.undo(("xab", 1, None)) == ("ab", 0, None)


def test_history_redo_and_new_change_clears_redo():
    """
    Redo returns to the undone state, and a change after an undo makes redo unavailable.
    """

    history = edit.EditHistory()
    history.record(("", 0, None), None)

    assert history.undo(("a", 1, None)) == ("", 0, None)
    assert history.redo(("", 0, None)) == ("a", 1, None)

    history.undo(("a", 1, None))
    history.record(("", 0, None), None)

    assert history.redo(("b", 1, None)) is None


def test_history_limit(mocker):
    """
    Old states are dropped once the limit is reached, so a long session does not grow without bound.
    """

    mocker.patch.object(edit.EditHistory, "limit", 3)

    history = edit.EditHistory()

    for i in range(5):
        history.record((str(i), 0, None), None)

    undone = []
    state = ("5", 0, None)

    while (state := history.undo(state)) is not None:
        undone.append(state[0])

    assert undone == ["4", "3", "2"]


# ============================================================================
# CaretMap.
#
# A real Layout needs a running game, so these tests build the parts of one that CaretMap reads:
# lines of glyphs at drawable resolution, with an oversample of 2.

OVERSAMPLE = 2

# The zero width space Layout puts on an empty line.
FILL = chr(0x200B)
ADVANCE = 20
LINE_HEIGHT = 40


def make_glyph(character, x, rtl=False):
    g = textsupport.Glyph()
    g.character = character
    g.x = x
    g.advance = 0 if character == 0x200B else ADVANCE
    g.rtl = rtl
    return g


def make_layout(lines, rtl=False):
    """
    Returns a stand-in for a Layout. `lines` is a list of strings,
    each giving the characters of the glyphs on a line, left to right.
    A "\0" is a glyph that matches no character, like an inline displayable.
    """

    layout_lines = []

    for i, chars in enumerate(lines):
        glyphs = [make_glyph(ord(c), j * ADVANCE, rtl) for j, c in enumerate(chars)]
        layout_lines.append(SimpleNamespace(y=i * LINE_HEIGHT, height=LINE_HEIGHT, glyphs=glyphs))

    return SimpleNamespace(
        lines=layout_lines,
        xoffset=0,
        yoffset=0,
        unscale_pair=lambda x, y: (x / OVERSAMPLE, y / OVERSAMPLE),
    )


def test_caret_map_positions_on_one_line():
    """
    Each caret position is at the left edge of the character after it, in virtual pixels.
    """

    cm = edit.CaretMap(make_layout(["abc"]), "abc")

    assert [cm.position(i) for i in range(4)] == [(0, 0, 20), (10, 0, 20), (20, 0, 20), (30, 0, 20)]


def test_caret_map_wrapped_line_without_space_glyph():
    """
    When a line wraps at a space that the layout leaves out, the position
    before the space ends the first line and the position after it starts the second.
    """

    cm = edit.CaretMap(make_layout(["ab", "cd"]), "ab cd")

    assert cm.position(2) == (20, 0, 20)
    assert cm.position(3) == (0, 20, 20)
    assert cm.line_range(0) == (0, 2)
    assert cm.line_range(4) == (3, 5)


def test_caret_map_newlines_and_empty_lines():
    """
    A line break belongs to the end of its line, and the caret on an empty line sits on that line.
    The layout fills an empty line with a zero width space glyph, which is not in the text.
    """

    cm = edit.CaretMap(make_layout(["a", FILL, "b", FILL]), "a\n\nb\n")

    assert [cm.line_number(i) for i in range(6)] == [0, 0, 1, 2, 2, 3]
    assert cm.position(1) == (10, 0, 20)


def test_caret_map_skips_unmatched_glyphs():
    """
    A glyph that matches no character, like the inline caret, does not shift the positions after it.
    """

    cm = edit.CaretMap(make_layout(["a\0b"]), "ab")

    assert cm.position(1) == (20, 0, 20)
    assert cm.position(2) == (30, 0, 20)


def test_caret_map_ligature():
    """
    Characters shaped into one glyph share it: the positions inside the ligature are
    at its trailing edge, and the next character keeps its own position.
    """

    cm = edit.CaretMap(make_layout(["fx"]), "ffix")

    assert cm.position(3) == (10, 0, 20)
    assert cm.position(4) == (20, 0, 20)


def test_caret_map_rtl_line():
    """
    A right-to-left line lists its glyphs left to right, which is the reverse of the text.
    The caret before the first character is at the right edge.
    """

    cm = edit.CaretMap(make_layout(["גבא"], rtl=True), "אבג")

    assert cm.position(0) == (30, 0, 20)
    assert cm.position(3) == (0, 0, 20)


def test_caret_map_index_at_rounds_to_nearest_edge():
    """
    A click on the left half of a character puts the caret before it,
    and on the right half after it. A click below the last line uses the last line.
    """

    cm = edit.CaretMap(make_layout(["abc", "de"]), "abc\nde")

    assert cm.index_at(14, 5) == 1
    assert cm.index_at(16, 5) == 2
    assert cm.index_at(100, 5) == 3
    assert cm.index_at(0, 25) == 4
    assert cm.index_at(100, 500) == 6


def test_caret_map_vertical_movement_keeps_column():
    """
    Moving to another line picks the position closest to the goal x, which can be
    the end of a shorter line.
    """

    cm = edit.CaretMap(make_layout(["abcd", "e", "fghi"]), "abcd\ne\nfghi")

    assert cm.index_on_line(1, 30) == 6
    assert cm.index_on_line(2, 30) == 10


def test_caret_map_selection_rects():
    """
    A selection over several lines gives one rectangle per line, and a selected line break
    shows as a narrow box so that selected empty lines are visible.
    """

    cm = edit.CaretMap(make_layout(["abc", FILL, "de"]), "abc\n\nde")

    assert cm.selection_rects(1, 7) == [(10, 0, 25, 20), (0, 20, 5, 20), (0, 40, 20, 20)]


def test_caret_map_hit_test_skips_positions_inside_characters():
    """
    A flag is two characters drawn as one glyph. A click just past it lands at the
    start of the next flag, not at the position between its two characters,
    which would move back to the start of the first flag.
    """

    cm = edit.CaretMap(make_layout(["a🇯🇫b"]), "a🇯🇵🇫🇷b")

    assert cm.index_at(19, 5) == 3
    assert cm.index_at(21, 5) == 3
    assert cm.index_at(14, 5) == 1


def test_caret_map_rtl_word_in_ltr_line():
    """
    An Arabic word in a left-to-right paragraph is laid out right to left,
    though its glyphs are not marked rtl. Where the direction changes, the caret
    is at the edge of the left-to-right text, so the position after the space is
    at the word's left edge, and the end of the line at its right edge. Each
    edge of the word has a position.
    """

    # Text order is kaf, yeh, feh; on screen, feh is leftmost.
    cm = edit.CaretMap(make_layout(["ab فيك"]), "ab كيف")

    assert [cm.position(i)[0] for i in range(7)] == [0, 10, 20, 30, 50, 40, 60]

    # The space after the word is left to right, so the position before it is at the word's right edge.
    cm = edit.CaretMap(make_layout(["ab فيك xy"]), "ab كيف xy")

    assert [cm.position(i)[0] for i in range(10)] == [0, 10, 20, 30, 50, 40, 60, 70, 80, 90]


def test_caret_map_ltr_word_in_rtl_line():
    """
    English in a right-to-left paragraph keeps its left-to-right order,
    while the Arabic around it is right to left. Where the direction changes, the
    caret is at the edge of the right-to-left text, so each gap on screen has a
    position, and the end of the line is at its left end.
    """

    # Text order is alef, space, a, b. On screen, from the left: a, b, space, alef.
    cm = edit.CaretMap(make_layout(["ab ا"], rtl=True), "ا ab")

    assert [cm.position(i)[0] for i in range(5)] == [40, 30, 20, 10, 0]


def test_caret_map_selection_rects_cover_rtl_text():
    """
    Selecting all of a right-to-left line that contains English covers every glyph,
    including the Arabic letter at the right edge.
    """

    cm = edit.CaretMap(make_layout(["ab ا"], rtl=True), "ا ab")

    assert cm.selection_rects(0, 4) == [(0, 0, 40, 20)]
    assert cm.selection_rects(0, 1) == [(30, 0, 10, 20)]


def test_logical_order_digits_in_rtl_text():
    """
    Digits in right-to-left text are written left to right, so they are
    not reversed with the letters around them.
    """

    glyphs = [make_glyph(ord(c), i * ADVANCE) for i, c in enumerate("ب12ا")]

    order = [chr(g.character) for g, _rtl in edit.logical_order(glyphs)]

    assert order == ["ا", "1", "2", "ب"]


def test_logical_order_keeps_left_to_right_lines():
    """
    A line with no right-to-left letters, including digits and punctuation, is already in text order.
    """

    glyphs = [make_glyph(ord(c), i * ADVANCE) for i, c in enumerate("ab 12, cd")]

    assert edit.logical_order(glyphs) == [(g, False) for g in glyphs]


def test_caret_map_line_stops_are_computed_when_used():
    """
    The caret positions of each line are only needed for clicks and moving between lines,
    and are computed on first use.
    """

    cm = edit.CaretMap(make_layout(["ab", "cd"]), "ab\ncd")

    assert cm._line_stops is None
    assert cm.line_stops == [[0, 1, 2], [3, 4, 5]]
