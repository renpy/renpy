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
Text editing support used by Input.

This module contains:

* Boundary functions for caret movement (character, word, line, etc)
* EditHistory for undo / redo
* CaretMap to convert between character position and Layout position
"""

import enum
import unicodedata
from typing import Literal

import renpy
from renpy.text.textsupport import PARAGRAPH, TEXT, Glyph

################################################################################
# Grapheme clusters.
#
# The caret moves over user-perceived characters, so that (for example) a
# letter and its accent, or an emoji with a skin tone are
# stepped over and deleted as one. This is an approximation of the extended
# grapheme cluster rules of Unicode Standard Annex #29.

# Zero width joiner
ZWJ = "‍"

# What a click selects, and what dragging from it extends the selection by.
SelectionUnit = Literal["char", "word", "line"]


def _is_extender(c: str) -> bool:
    """
    Returns true if `c` attaches to the character before it.
    """

    cp = ord(c)

    if unicodedata.category(c) in ("Mn", "Me", "Mc"):
        return True

    return (
        cp == 0x200D                 # Zero width joiner
        or 0xFE00 <= cp <= 0xFE0F    # Variation selectors
        or 0x1F3FB <= cp <= 0x1F3FF  # Emoji modifiers
        or 0xE0020 <= cp <= 0xE007F  # Emoji tags
        or 0xE0100 <= cp <= 0xE01EF  # Variation selectors supplement
    )


def _is_regional_indicator(c: str) -> bool:
    return 0x1F1E6 <= ord(c) <= 0x1F1FF


def is_grapheme_boundary(text: str, pos: int) -> bool:
    """
    Returns true if the caret may be placed at `pos` in `text`.
    """

    if pos <= 0 or pos >= len(text):
        return True

    before = text[pos - 1]
    after = text[pos]

    if (before == ZWJ) or (before == "\r" and after == "\n"):
        return False

    # Nothing below U+0300 attaches to the character before it,
    # so most text takes this shortcut.
    if after < "̀":
        return True

    if _is_extender(after):
        return False

    # Regional indicators pair up into flags.
    if _is_regional_indicator(before) and _is_regional_indicator(after):
        count = 0
        i = pos - 1

        while i >= 0 and _is_regional_indicator(text[i]):
            count += 1
            i -= 1

        return count % 2 == 0

    return True


def next_grapheme(text: str, pos: int) -> int:
    """
    Returns the caret position one character after `pos`.
    """

    pos = min(pos + 1, len(text))

    while not is_grapheme_boundary(text, pos):
        pos += 1

    return pos


def prev_grapheme(text: str, pos: int) -> int:
    """
    Returns the caret position one character before `pos`.
    """

    pos = max(0, pos - 1)

    while not is_grapheme_boundary(text, pos):
        pos -= 1

    return pos


def snap_grapheme(text: str, pos: int) -> int:
    """
    Returns `pos`, moved back to the start of the character it is inside of,
    if any.
    """

    pos = max(0, min(pos, len(text)))

    while not is_grapheme_boundary(text, pos):
        pos -= 1

    return pos


################################################################################
# Words.
#
# Characters are put into classes, and a word is a run of characters of the
# same class. This keeps punctuation apart from letters, and splits Japanese
# text where it changes between kanji, hiragana, and katakana, as editors
# without a dictionary do. Moving the caret by words passes over punctuation
# as it does over spaces, as native text boxes do, but a double click still
# selects a run of punctuation on its own.


class CharClass(enum.Enum):
    """
    The class of a character. A word is a run of characters of the same class.
    """

    SPACE = enum.auto()
    NEWLINE = enum.auto()
    WORD = enum.auto()
    PUNCTUATION = enum.auto()
    HAN = enum.auto()
    HIRAGANA = enum.auto()
    KATAKANA = enum.auto()


# The classes the caret passes over when it moves by words.
SKIPPED_BY_WORD_MOVES = frozenset({CharClass.SPACE, CharClass.PUNCTUATION})


def char_class(c: str) -> CharClass:
    """
    Returns the class of the character `c`, which is used to find word boundaries.
    """

    if c == "\n":
        return CharClass.NEWLINE

    if c.isspace():
        return CharClass.SPACE

    cp = ord(c)

    if 0x3040 <= cp <= 0x309F:
        return CharClass.HIRAGANA

    # The prolonged sound mark is used with both kana, but mostly katakana.
    if 0x30A0 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF or 0xFF66 <= cp <= 0xFF9F:
        return CharClass.KATAKANA

    if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0x20000 <= cp <= 0x2FFFF or 0xF900 <= cp <= 0xFAFF:
        return CharClass.HAN

    category = unicodedata.category(c)

    if category[0] in "LNM" or c == "_":
        return CharClass.WORD

    return CharClass.PUNCTUATION


def word_left(text: str, pos: int) -> int:
    """
    Returns the position the caret moves to when it jumps a word to the left of `pos`:
    the start of the word at or before it. Spaces and punctuation before `pos` are skipped.
    """

    while pos > 0 and char_class(text[pos - 1]) in SKIPPED_BY_WORD_MOVES:
        pos -= 1

    if pos > 0:
        cls = char_class(text[pos - 1])

        if cls == CharClass.NEWLINE:
            return pos - 1

        while pos > 0 and (char_class(text[pos - 1]) == cls or not is_grapheme_boundary(text, pos)):
            pos -= 1

    return pos


def word_right(text: str, pos: int, stop_at_end: bool | None = None) -> int:
    """
    Returns the position the caret moves to when it jumps a word to the right of `pos`.
    Spaces and punctuation between words are skipped.

    `stop_at_end`
        If true, the caret stops at the end of the next word, as on macOS, and in most
        Linux, Android, and iOS text boxes.
        If false, it stops at the start of the word after that, as on Windows.
        If None, the convention of the platform is used.
    """

    if stop_at_end is None:
        stop_at_end = not renpy.windows

    length = len(text)

    def skip_word(pos: int) -> int:
        if pos >= length:
            return pos

        cls = char_class(text[pos])

        if cls == CharClass.NEWLINE:
            return pos + 1

        while pos < length and (char_class(text[pos]) == cls or not is_grapheme_boundary(text, pos)):
            pos += 1

        return pos

    def skip_space(pos: int) -> int:
        while pos < length and char_class(text[pos]) in SKIPPED_BY_WORD_MOVES:
            pos += 1

        return pos

    if stop_at_end:
        return skip_word(skip_space(pos))

    # At a line end, move to the start of the next line, then stop.
    if pos < length and text[pos] == "\n":
        return skip_space(pos + 1)

    return skip_space(skip_word(pos))


def word_at(text: str, pos: int) -> tuple[int, int]:
    """
    Returns the (start, end) of the word at `pos`, which is what a double
    click there selects. A run of spaces counts as a word.
    """

    length = len(text)

    if not length:
        return (0, 0)

    # Use the character after pos, unless pos is at the end of a line.
    if pos >= length or text[pos] == "\n":
        if pos == 0 or text[pos - 1] == "\n":
            return (pos, pos)

        pos -= 1

    cls = char_class(text[pos])

    start = pos
    while start > 0 and (char_class(text[start - 1]) == cls or not is_grapheme_boundary(text, start)):
        start -= 1

    end = pos + 1
    while end < length and (char_class(text[end]) == cls or not is_grapheme_boundary(text, end)):
        end += 1

    return (start, end)


def line_at(text: str, pos: int) -> tuple[int, int]:
    """
    Returns the (start, end) of the line of `text` (as separated by newlines) containing `pos`.
    The end is before the newline.
    """

    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)

    if end == -1:
        end = len(text)

    return (start, end)


def paragraph_up(text: str, pos: int) -> int:
    """
    Returns the start of the paragraph (the text between line breaks, however
    it is wrapped) containing `pos`, or the start of the paragraph before if
    `pos` is already at the start of one.
    """

    if pos > 0 and text[pos - 1] == "\n":
        pos -= 1

    return text.rfind("\n", 0, pos) + 1


def paragraph_down(text: str, pos: int) -> int:
    """
    Returns the start of the paragraph after the one containing `pos`,
    or the end of the text if it is the last.
    """

    end = text.find("\n", pos)

    if end == -1:
        return len(text)

    return end + 1


################################################################################
# Undo history.

EditState = tuple[str, int, int | None]
"The (text, caret_pos, anchor_pos) of an input, as undo restores it."


class EditHistory:
    """
    The undo and redo history of an input.

    The input calls `record` with the state before each change.
    Changes of the same kind made one after another, like typing a run of characters,
    are grouped, so that a single undo removes all of them. Moving the caret ends a group.

    This object is saved as part of an Input, so it must only contain plain data.
    """

    # The most states kept for undo.
    limit: int = 100

    def __init__(self) -> None:
        self.undo_states: list[EditState] = []
        self.redo_states: list[EditState] = []

        self.kind: str | None = None
        "The kind of change being grouped, or None if the next change starts a new group."

    def record(self, state: EditState, kind: str | None) -> None:
        """
        Records `state`, the state before a change of `kind` is made.
        If kind is not None and the last change was of the same kind,
        the change is grouped with it, and nothing is recorded.
        """

        self.redo_states = []

        if kind is not None and kind == self.kind:
            return

        self.kind = kind
        self.undo_states.append(state)

        if len(self.undo_states) > self.limit:
            self.undo_states.pop(0)

    def end_group(self) -> None:
        """
        Ends the current group of changes, so the next change can be undone separately.
        """

        self.kind = None

    def undo(self, state: EditState) -> EditState | None:
        """
        Given the current `state`, returns the state to go back to,
        or None if there is nothing to undo.
        """

        self.kind = None

        if not self.undo_states:
            return None

        self.redo_states.append(state)
        return self.undo_states.pop()

    def redo(self, state: EditState) -> EditState | None:
        """
        Given the current `state`, returns the state to go forward to,
        or None if there is nothing to redo.
        """

        self.kind = None

        if not self.redo_states:
            return None

        self.undo_states.append(state)
        return self.redo_states.pop()


################################################################################
# Mapping between text and layout.


def plain_text(s: str) -> str:
    """
    Returns the text Ren'Py displays for the string `s`, with text tags removed,
    escapes processed, and paragraph breaks as newlines.
    """

    rv: list[str] = []

    for kind, value in renpy.text.textsupport.tokenize(s):
        if kind == TEXT:
            rv.append(value)
        elif kind == PARAGRAPH:
            rv.append("\n")

    return "".join(rv)


def _bidi_class(glyph: Glyph) -> Literal["R", "L", "D", "N"]:
    """
    Returns "R" for a right-to-left letter, "L" for a left-to-right letter,
    "D" for a digit, and "N" for anything else.
    """

    if not glyph.character:
        return "N"

    bidi = unicodedata.bidirectional(chr(glyph.character))

    if bidi in ("R", "AL"):
        return "R"
    elif bidi == "L":
        return "L"
    elif bidi in ("EN", "AN"):
        return "D"

    return "N"


def logical_order(glyphs: list[Glyph]) -> list[tuple[Glyph, bool]]:
    """
    Given the glyphs of a line in the order they appear on screen, from left to right,
    returns a list of (glyph, rtl) tuples in the order of the text,
    where `rtl` is true if the glyph is part of right-to-left text.

    This uses a simplified form of the Unicode Bidirectional Algorithm:
    each glyph gets an embedding level from its character and the characters
    around it, and the reordering of rule L2 is undone. Layout marks every
    glyph of a right-to-left paragraph as rtl, which gives the paragraph's direction.
    """

    if not glyphs:
        return []

    # A line with no right-to-left letters is in text order already.
    # Nothing below U+0590, where Hebrew starts, is written right to left.
    if not any(g.rtl or (g.character >= 0x590 and _bidi_class(g) == "R") for g in glyphs):
        return [(g, False) for g in glyphs]

    base = "R" if any(g.rtl for g in glyphs) else "L"
    base_level = 1 if base == "R" else 0

    classes = [_bidi_class(g) for g in glyphs]
    count = len(classes)

    def neighbor(i: int, step: int) -> str:
        """
        Returns the direction of the closest letter to glyph i,
        in the direction `step`, or of the paragraph if there is none.
        """

        i += step

        while 0 <= i < count:
            if classes[i] in ("R", "L"):
                return classes[i]

            i += step

        return base

    levels: list[int] = []

    for i, cls in enumerate(classes):
        if cls in ("N", "D"):
            before = neighbor(i, -1)
            after = neighbor(i, 1)
            direction = before if before == after else base
        else:
            direction = cls

        if direction == "R":
            level = 1
        elif base_level == 1:
            level = 2
        else:
            level = 0

        # Digits are written left to right, even in right-to-left text.
        if cls == "D" and level % 2:
            level += 1

        levels.append(level)

    # Undo L2, which reversed each run at or above each odd level, from the highest down.
    # Reversing is its own inverse, so the runs are reversed again from the lowest level up.
    order = list(range(count))

    for level in range(1, max(levels) + 1):
        i = 0

        while i < count:
            if levels[order[i]] >= level:
                j = i

                while j < count and levels[order[j]] >= level:
                    j += 1

                order[i:j] = order[i:j][::-1]
                i = j
            else:
                i += 1

    return [(glyphs[i], levels[i] % 2 == 1) for i in order]


# How far ahead in the text a glyph is looked for. Characters skipped over have
# no glyph of their own: they are part of the cluster of the glyph before, like
# combining marks and ligatures, or are spaces removed where a line wraps.
MATCH_WINDOW = 32


class CaretMap:
    """
    Maps character positions in `text` to positions in `layout`,
    the drawable-resolution Layout of a Text that displays `text`, and back.
    Positions are in the virtual coordinates of the Text's render.

    Glyphs record the character they come from but not its position in the text,
    so the map is built by matching glyphs to characters in text order,
    which `logical_order` recovers from the order on screen. Glyphs that match
    no character, like a displayable or the space that fills an empty line,
    are only used as reference points.

    A CaretMap belongs to one layout, and is not saved.
    """

    def __init__(self, layout: renpy.text.text.Layout, text: str) -> None:
        # The layout and text this map was built for.
        # A map can be reused for as long as both are unchanged.
        self.layout = layout
        self.text = text

        length = len(text)

        self.lines: list[tuple[float, float]] = []
        "(top, height) of each line, in virtual pixels."

        self.stops: list[tuple[int, float]] = [(0, 0.0)] * (length + 1)
        "(line number, x) of each caret position."

        self.boxes: list[tuple[int, float, float] | None] = [None] * length
        "(line number, left, right) of each character's glyph, or None if it has no glyph."

        self.line_rtl: list[bool] = []
        "For each line, true if it is part of a right-to-left paragraph."

        self.line_bidi: list[bool] = []
        "For each line, true if it contains right-to-left text, so its order on screen isn't the text's order."

        self._line_stops: list[list[int]] | None = None

        xoffset = layout.xoffset
        yoffset = layout.yoffset

        # Converts drawable to virtual pixels. Scaling is linear, so this is
        # done with a multiplication rather than a call for each glyph.
        xscale = layout.unscale_pair(1.0, 0.0)[0]

        glyphs: list[tuple[Glyph, bool, int]] = []

        # For each line, the (left, right) of its glyphs.
        extents: list[tuple[float, float]] = []

        for line_number, line in enumerate(layout.lines):
            top, height = layout.unscale_pair(line.y + yoffset, line.height)
            self.lines.append((top, height))

            ordered = logical_order(line.glyphs)
            glyphs.extend((g, rtl, line_number) for g, rtl in ordered)

            self.line_rtl.append(any(g.rtl for g in line.glyphs))
            self.line_bidi.append(any(rtl for _g, rtl in ordered))

            if line.glyphs:
                left = min(g.x for g in line.glyphs)
                right = max(g.x + g.advance for g in line.glyphs)
                extents.append(((left + xoffset) * xscale, (right + xoffset) * xscale))
            else:
                extents.append((0.0, 0.0))

        if not self.lines:
            self.lines.append((0.0, 0.0))
            self.line_rtl.append(False)
            self.line_bidi.append(False)
            extents.append((0.0, 0.0))

        # For each character, true if its glyph is right to left, or None if it has no glyph.
        directions: list[bool | None] = [None] * length

        # The (line number, x) of the trailing edge of the last glyph seen.
        last: tuple[int, float] | None = None

        # The position in text of the next character to match.
        pos = 0

        # The line of the last glyph seen.
        current_line = 0

        # This loop runs once per glyph, so the work in it is kept small.
        for g, rtl, line_number in glyphs:
            x0 = (g.x + xoffset) * xscale
            x1 = (g.x + g.advance + xoffset) * xscale

            if rtl:
                leading, trailing = x1, x0
            else:
                leading, trailing = x0, x1

            # A newline ends the previous line, after any spaces before it.
            if line_number != current_line and last is not None:
                end = pos
                while end < length and text[end] in " \t":
                    end += 1

                if end < length and text[end] == "\n":
                    # The characters from pos to the newline have no glyph,
                    # so they are placed at the end of the line.
                    self.stops[pos : end + 1] = [last] * (end + 1 - pos)
                    pos = end + 1

            current_line = line_number

            if g.character and pos < length:
                found = text.find(chr(g.character), pos, pos + MATCH_WINDOW)
            else:
                found = -1

            if found >= 0:
                # Characters skipped over have no glyph,
                # so they are placed where the last glyph ended.
                if found > pos:
                    self.stops[pos:found] = [last if last is not None else (line_number, leading)] * (found - pos)

                self.stops[found] = (line_number, leading)
                self.boxes[found] = (line_number, x0, x1)
                directions[found] = rtl
                pos = found + 1

            last = (line_number, trailing)

        if last is None:
            last = (0, 0.0)

        self.stops[pos:] = [last] * (length + 1 - pos)

        if any(self.line_bidi):
            self._place_direction_changes(directions, extents)

    def _place_direction_changes(self, directions: list[bool | None], extents: list[tuple[float, float]]) -> None:
        """
        Places the caret positions where the direction of the text changes.

        A position between a left-to-right and a right-to-left character is
        at two places on screen, one at the edge of each. It is placed at the
        edge of the character that has the direction of the paragraph, so that
        each edge of a run of text in the other direction has a position, and
        moving the caret across the screen stops at both. A position at the
        start or end of a line, next to text in the other direction, is placed
        at that end of the line.
        """

        boxes = self.boxes
        length = len(directions)

        for p in range(length + 1):
            before = boxes[p - 1] if p > 0 else None
            after = boxes[p] if p < length else None

            if before is not None and after is not None and before[0] != after[0]:
                # p is at a line break made by wrapping, and is on the line of after.
                before = None

            if before is None and after is None:
                continue

            line_number = after[0] if after is not None else before[0]  # type: ignore
            base = self.line_rtl[line_number]
            left, right = extents[line_number]

            before_dir = directions[p - 1] if before is not None else None
            after_dir = directions[p] if after is not None else None

            if before is not None and after is not None:
                if before_dir != after_dir and before_dir == base:
                    # The trailing edge of the character before.
                    self.stops[p] = (line_number, before[1] if before_dir else before[2])

            elif after is not None:
                if after_dir != base:
                    self.stops[p] = (line_number, right if base else left)

            elif before is not None and self.stops[p][0] == line_number and before_dir != base:
                self.stops[p] = (line_number, left if base else right)

    @property
    def line_stops(self) -> list[list[int]]:
        """
        For each line, the caret positions on it.
        Positions inside a character, like between the two halves of a flag, are left out
        so the mouse can't land on them. This is only needed for clicks and moving
        between lines, so it is computed when first used.
        """

        if self._line_stops is None:
            rv: list[list[int]] = [[] for _ in self.lines]

            for i, (line_number, _x) in enumerate(self.stops):
                if is_grapheme_boundary(self.text, i):
                    rv[line_number].append(i)

            self._line_stops = rv

        return self._line_stops

    def position(self, index: int) -> tuple[float, float, float]:
        """
        Returns the (x, top, height) of the caret at `index`.
        """

        index = max(0, min(index, len(self.text)))
        line_number, x = self.stops[index]
        top, height = self.lines[line_number]
        return (x, top, height)

    def line_number(self, index: int) -> int:
        """
        Returns the number of the line the caret at `index` is on.
        """

        index = max(0, min(index, len(self.text)))
        return self.stops[index][0]

    def line_count(self) -> int:
        return len(self.lines)

    def index_on_line(self, line_number: int, x: float) -> int:
        """
        Returns the caret position on line `line_number` that is closest to `x`.
        """

        line_number = max(0, min(line_number, len(self.lines) - 1))
        candidates = self.line_stops[line_number]

        if not candidates:
            # A line with no caret positions, which happens when a line only
            # contains glyphs that match nothing. Use the closest line that has some.
            for i in range(1, len(self.lines)):
                for ln in (line_number - i, line_number + i):
                    if 0 <= ln < len(self.lines) and self.line_stops[ln]:
                        return self.index_on_line(ln, x)

            return 0

        best = candidates[0]
        best_distance = abs(self.stops[best][1] - x)

        for i in candidates[1:]:
            distance = abs(self.stops[i][1] - x)

            if distance < best_distance:
                best = i
                best_distance = distance

        return best

    def index_at(self, x: float, y: float) -> int:
        """
        Returns the caret position closest to (`x`, `y`).
        """

        line_number = len(self.lines) - 1

        for i, (top, height) in enumerate(self.lines):
            if y < top + height:
                line_number = i
                break

        return self.index_on_line(line_number, x)

    def line_range(self, index: int) -> tuple[int, int]:
        """
        Returns the first and last caret positions on the displayed line
        containing the caret at `index`.
        """

        stops = self.line_stops[self.line_number(index)]
        return (stops[0], stops[-1])

    def selection_rects(self, start: int, end: int) -> list[tuple[float, float, float, float]]:
        """
        Returns a list of (x, y, width, height) rectangles that cover
        the characters from `start` to `end`.
        """

        start = max(0, start)
        end = min(end, len(self.text))

        spans: dict[int, tuple[float, float]] = {}

        def add(line_number: int, left: float, right: float) -> None:
            if line_number in spans:
                old_left, old_right = spans[line_number]
                spans[line_number] = (min(left, old_left), max(right, old_right))
            else:
                spans[line_number] = (left, right)

        for i in range(start, end):
            box = self.boxes[i]

            if box is not None:
                add(*box)

            elif self.text[i] == "\n":
                # Show a selected line break as a narrow box at the line end, so
                # that a selected empty line is visible.
                line_number, x = self.stops[i]
                add(line_number, x, x + max(self.lines[line_number][1] / 4.0, 1.0))

        rv: list[tuple[float, float, float, float]] = []

        for line_number in sorted(spans):
            left, right = spans[line_number]
            top, height = self.lines[line_number]
            rv.append((left, top, right - left, height))

        return rv
