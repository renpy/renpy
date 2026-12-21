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
Tests for renpy/error.py: building the traceback that is reported for an exception.
"""

import renpy
import renpy.error


class Record:
    """
    A game-style class whose missing attributes raise KeyError, not AttributeError, as `return self.d[name]` does.
    """

    def __getattr__(self, name):
        return {}[name]

    def method(self):
        return undefined_name  # noqa: F821


def caught(function):
    """
    Calls `function` and returns the exception it raises.
    """

    try:
        function()
    except Exception as e:
        return e

    raise AssertionError("The function did not raise.")


def test_failing_name_error_suggestion_keeps_the_original_error(mocker):
    """
    A NameError in a method of a class whose __getattr__ raises something other than AttributeError is reported as
    that NameError. The suggestion code looks the name up on `self`, and an exception from that lookup used to escape
    from exception reporting, so the game exited with no error screen. The NameError handler is registered here, as
    engine initialization does, since that isn't run for these tests.
    """

    mocker.patch.object(renpy.config, "error_suggestion_handlers", {NameError: renpy.error.handle_name_error})

    exception = caught(Record().method)

    text = "".join(renpy.error.TracebackException(exception).format())

    assert "NameError: name 'undefined_name' is not defined" in text
    assert "KeyError" not in text


def test_raising_suggestion_handler_falls_through_to_the_next(mocker):
    """
    A suggestion handler that raises gives no suggestion, and a less specific handler for the same exception is
    still asked for one.
    """

    def raising_handler(exception):
        raise RuntimeError("broken handler")

    handlers = {
        Exception: lambda exception: "Did you mean: 'fallback'?",
        ValueError: raising_handler,
    }

    mocker.patch.object(renpy.config, "error_suggestion_handlers", handlers)

    text = "".join(renpy.error.TracebackException(ValueError("bad value")).format())

    assert "ValueError: bad value. Did you mean: 'fallback'?" in text
    assert "broken handler" not in text
