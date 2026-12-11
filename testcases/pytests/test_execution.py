import sys
from types import SimpleNamespace

import pytest

import renpy
import renpy.execution


@pytest.fixture(autouse=True)
def reset_loop_state(mocker):
    """
    Resets the infinite loop detector's module state before and after each test, and controls the clock
    through the returned list so tests are deterministic.
    """

    mocker.patch.object(renpy.execution, "il_statements", 0)
    mocker.patch.object(renpy.execution, "il_first_deadline", 0.0)
    mocker.patch.object(renpy.execution, "il_second_deadline", 0.0)
    mocker.patch.object(renpy.config, "developer", False)

    clock = [1000.0]
    mocker.patch.object(renpy.execution.time, "time", lambda: clock[0])

    return clock


def run_check() -> None:
    """
    Runs enough statements to make check_infinite_loop do a real time check.
    """

    for _ in range(101):
        renpy.execution.check_infinite_loop()


def test_first_detection_gives_grace_period(reset_loop_state):
    """
    When the first deadline has passed, the first check must not raise (the app may have just been
    suspended), and neither must a check within the one-second grace period.
    """

    clock = reset_loop_state

    run_check()

    clock[0] += 0.5
    run_check()


def test_raises_after_grace_period(reset_loop_state):
    """
    If the game is still looping when the one-second grace period ends, the exception is raised, and the
    first deadline is pushed out, so the same loop is not reported again until that deadline has passed.
    """

    clock = reset_loop_state

    run_check()

    clock[0] += 1.5

    with pytest.raises(Exception, match="Possible infinite loop"):
        run_check()

    # Without the pushed-out deadline, this would begin a new grace period that ends, and raises, 1.5 seconds on.
    run_check()

    clock[0] += 1.5
    run_check()


@pytest.mark.parametrize("checked_in_window", [True, False], ids=["checked-in-window", "unchecked-in-window"])
def test_progress_cancels_pending_detection(reset_loop_state, checked_in_window):
    """
    If not_infinite_loop is called during the grace period, no exception is raised afterwards, and the
    cancelled grace period does not carry over to the next detection.

    When no check runs before the new first deadline passes (fewer than 100 statements before the next
    suspend), check_infinite_loop never gets to clear the pending second deadline itself, so
    not_infinite_loop has to. If it did not, the next detection would raise at once instead of getting its
    own grace period.
    """

    clock = reset_loop_state

    run_check()

    clock[0] += 0.5
    renpy.execution.not_infinite_loop(10)

    if checked_in_window:
        run_check()

        clock[0] += 5
        run_check()

    # The new first deadline has passed, and the earlier grace period would have ended long ago.
    clock[0] += 100
    run_check()

    clock[0] += 0.5
    run_check()

    clock[0] += 1.5

    with pytest.raises(Exception, match="Possible infinite loop"):
        run_check()


@pytest.fixture
def unhandled_reporting(mocker):
    """
    Sets up handle_exception so that no handler handles an exception: there is no creator-defined handler, and
    Ren'Py's default handler reports it unhandled, as it does for lint, compile, and RENPY_SIMPLE_EXCEPTIONS. The
    traceback formatter is patched because the real one prints and writes traceback.txt.
    """

    mocker.patch.object(renpy.exports, "is_in_test", return_value=False)
    mocker.patch.object(renpy.config, "exception_handler", None)
    te = renpy.error.TracebackException(ValueError())
    mocker.patch.object(renpy.error, "report_exception", return_value=te)
    mocker.patch.object(renpy.display.error, "report_exception", return_value=True)


class StubContext:
    """
    A context with no handler of its own, using Context's exception handling methods without the rest of a
    context's state.
    """

    exception_handler = None

    handle_exception = renpy.execution.Context.handle_exception
    run_exception_handlers = renpy.execution.Context.run_exception_handlers


def run_handle_exception(exception: Exception) -> None:
    """
    Calls handle_exception on a new context while `exception` is being handled, as the statement loop does.
    """

    try:
        raise exception
    except Exception:
        StubContext().handle_exception()


def test_handle_exception_reraises_original_when_handler_fails(mocker, unhandled_reporting, capsys):
    """
    If config.exception_handler itself raises, the original exception is re-raised, as before Ren'Py 8.4, and the
    handler's error is printed rather than hidden.
    """

    mocker.patch.object(renpy.config, "exception_handler", mocker.Mock(side_effect=KeyError("handler bug")))

    with pytest.raises(ValueError, match="original"):
        run_handle_exception(ValueError("original"))

    assert "handler bug" in capsys.readouterr().err


# Jumps and calls to labels


class StubNode:
    """
    A statement for driving Context.run. Executing it appends its name to `trace`, then calls `behavior`, if any,
    with no arguments. `next_node` is where the context continues afterwards, unless `behavior` changes it.
    """

    filename = "game/script.rpy"
    rollback = "normal"

    def __init__(self, name, trace, next_node=None, behavior=None, linenumber=1):
        self.name = name
        self.trace = trace
        self.next_node = next_node
        self.behavior = behavior
        self.linenumber = linenumber

    def execute(self):
        self.trace.append(self.name)
        renpy.game.context().next_node = self.next_node

        if self.behavior is not None:
            self.behavior()


@pytest.fixture
def label_script(mocker):
    """
    Returns a function that builds a one-label-per-node script from the given nodes, installs it as the game's script
    with Script.lookup's behavior, including config.missing_label_callback and LabelNotFound for a missing label, and
    returns a new real Context for it. The engine state that Context.run reads outside the context is stubbed, as
    there is no running game.
    """

    mocker.patch.object(renpy.game, "log", SimpleNamespace(forward=[], mutated={}))
    mocker.patch.object(renpy.store, "_begin_rollback", False, create=True)
    mocker.patch.object(renpy.store, "_args", None, create=True)
    mocker.patch.object(renpy.store, "_kwargs", None, create=True)

    def build(*nodes):
        namemap = {i.name: i for i in nodes}

        def lookup(label):
            return renpy.script.Script.lookup(SimpleNamespace(namemap=namemap), label)

        mocker.patch.object(renpy.game, "script", SimpleNamespace(lookup=lookup, has_label=namemap.__contains__))

        context = renpy.execution.Context(False)
        mocker.patch.object(renpy.game, "contexts", [context])

        return context

    return build


def raise_jump(label):
    """
    Returns a statement behavior that jumps to `label`.
    """

    def behavior():
        raise renpy.game.JumpException(label)

    return behavior


def raise_call(label):
    """
    Returns a statement behavior that calls `label`, as renpy.call does.
    """

    def behavior():
        raise renpy.game.CallException(label, (), {})

    return behavior


def raise_error():
    """
    A statement behavior that fails with an ordinary error.
    """

    raise ValueError("statement error")


def do_return():
    """
    A statement behavior that returns from a call, as the return statement does.
    """

    context = renpy.game.context()
    context.next_node = context.lookup_return(pop=True)
    context.pop_dynamic()


def assert_no_call_frame(context) -> None:
    """
    Asserts that the context has no call frame, other than its two base dynamic scopes.
    """

    assert context.return_stack == []
    assert context.call_location_stack == []
    assert context.abnormal_stack == []
    assert len(context.dynamic_stack) == 2


class RecordingHandler:
    """
    A config.exception_handler that records the exceptions it is called for and then runs `behavior`, if any. It
    returns `handled`, as the error screen's Ignore does when True. Called more than a few times, the test fails, so
    a handler that is run in a loop is reported rather than hanging.
    """

    def __init__(self) -> None:
        self.errors: list[BaseException | None] = []
        self.behavior = None
        self.handled = True

    def __call__(self, te) -> bool:
        self.errors.append(sys.exception())

        if len(self.errors) > 3:
            pytest.fail("The exception handler was called repeatedly.")

        if self.behavior is not None:
            self.behavior()

        return self.handled


@pytest.fixture
def handler(mocker, unhandled_reporting):
    """
    Installs a RecordingHandler as config.exception_handler, so Context.handle_exception and
    run_exception_handlers run for real. If the handler does not handle an exception, nothing else does.
    """

    recorder = RecordingHandler()
    mocker.patch.object(renpy.config, "exception_handler", recorder)

    return recorder


def test_jump_to_label(label_script) -> None:
    """
    A jump from Python goes to the label's statement, and the statement it was meant to continue to is skipped.
    """

    trace = []

    skipped = StubNode("skipped", trace)
    start = StubNode("start", trace, skipped, raise_jump("target"))
    target = StubNode("target", trace)

    label_script(start, skipped, target).run(start)

    assert trace == ["start", "target"]


def test_call_label(label_script) -> None:
    """
    A call from Python goes to the label's statement, and when that returns, execution continues at the statement
    the call was meant to continue to.
    """

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, raise_call("target"))
    target = StubNode("target", trace, None, do_return)

    context = label_script(start, after, target)
    context.run(start)

    assert trace == ["start", "target", "after"]
    assert_no_call_frame(context)


@pytest.mark.parametrize("raise_exception", [raise_jump, raise_call], ids=["jump", "call"])
def test_missing_label_is_handled_as_a_statement_error(label_script, handler, raise_exception) -> None:
    """
    A jump or call to a label that does not exist is given to the exception handlers as an error in the statement,
    so the error screen or exception handler gets to deal with it. If the error is ignored, execution continues with
    the statement the jump or call would have continued to, and the failed call has left no call frame behind.
    """

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, raise_exception("typo"))

    context = label_script(start, after)
    context.run(start)

    assert trace == ["start", "after"]
    assert len(handler.errors) == 1
    assert isinstance(handler.errors[0], renpy.script.LabelNotFound)
    assert_no_call_frame(context)


@pytest.mark.parametrize("raise_exception", [raise_jump, raise_call], ids=["jump", "call"])
def test_unhandled_missing_label_is_raised(label_script, handler, raise_exception) -> None:
    """
    If no handler handles the error for a jump or call to a missing label, the error is raised out of the context.
    """

    handler.handled = False

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, raise_exception("typo"))

    context = label_script(start, after)

    with pytest.raises(renpy.script.LabelNotFound):
        context.run(start)

    assert trace == ["start"]
    assert len(handler.errors) == 1
    assert_no_call_frame(context)


def test_call_with_undefined_next_node_is_handled(label_script, handler) -> None:
    """
    A call from a statement that does not say where it continues is reported as an error, and is handled like one.
    """

    trace = []

    start = StubNode("start", trace, None, raise_call("target"))
    target = StubNode("target", trace)

    context = label_script(start, target)
    context.run(start)

    assert trace == ["start"]
    assert len(handler.errors) == 1
    assert "next node is undefined" in str(handler.errors[0])
    assert_no_call_frame(context)


@pytest.mark.parametrize("raise_exception", [raise_jump, raise_call], ids=["jump", "call"])
def test_handler_can_jump_after_missing_label(label_script, handler, raise_exception) -> None:
    """
    An exception handler that jumps, as the creator's handler for a jump or call to a missing label may, is followed
    to its destination.
    """

    handler.behavior = raise_jump("recovery")

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, raise_exception("typo"))
    recovery = StubNode("recovery", trace)

    context = label_script(start, after, recovery)
    context.run(start)

    assert trace == ["start", "recovery"]
    assert len(handler.errors) == 1
    assert_no_call_frame(context)


@pytest.mark.parametrize("failure", [raise_jump("typo"), raise_error], ids=["missing-label", "statement-error"])
def test_handler_can_call_after_error(label_script, handler, failure) -> None:
    """
    An exception handler that calls a label, for a missing label or for any other error in the statement, is
    followed to it, and returns to the statement the failed statement would have continued to.
    """

    handler.behavior = raise_call("recovery")

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, failure)
    recovery = StubNode("recovery", trace, None, do_return)

    context = label_script(start, after, recovery)
    context.run(start)

    assert trace == ["start", "recovery", "after"]
    assert len(handler.errors) == 1
    assert_no_call_frame(context)


@pytest.mark.parametrize("failure", [raise_jump("typo"), raise_error], ids=["missing-label", "statement-error"])
@pytest.mark.parametrize("handler_exception", [raise_jump, raise_call], ids=["jump", "call"])
def test_handler_to_missing_label_is_raised(label_script, handler, failure, handler_exception) -> None:
    """
    An exception handler that jumps or calls to a label that does not exist does not get another chance to handle
    that error, which would run it forever. The error is raised, whether the handler was run for a missing label or
    for another error in the statement.
    """

    handler.behavior = handler_exception("missing_recovery")

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, failure)

    context = label_script(start, after)

    with pytest.raises(renpy.script.LabelNotFound) as info:
        context.run(start)

    assert info.value.name == "missing_recovery"
    assert trace == ["start"]
    assert len(handler.errors) == 1
    assert_no_call_frame(context)


def test_handler_call_with_undefined_next_node_is_raised(label_script, handler) -> None:
    """
    An exception handler that calls a label from a statement that does not say where it continues does not get
    another chance to handle the resulting error, which would run it forever. The error is raised.
    """

    handler.behavior = raise_call("recovery")

    trace = []

    start = StubNode("start", trace, None, raise_error)
    recovery = StubNode("recovery", trace)

    context = label_script(start, recovery)

    with pytest.raises(Exception, match="next node is undefined"):
        context.run(start)

    assert trace == ["start"]
    assert len(handler.errors) == 1
    assert_no_call_frame(context)


def test_rollback_from_handler_after_missing_label_propagates(label_script, handler) -> None:
    """
    An exception that is not an Exception, such as the one that performs a rollback, raised while handling a missing
    label propagates out of the context rather than being swallowed.
    """

    def rollback():
        raise renpy.rollback.RollbackException(0)

    handler.behavior = rollback

    trace = []

    start = StubNode("start", trace, None, raise_jump("typo"))

    with pytest.raises(renpy.rollback.RollbackException):
        label_script(start).run(start)


@pytest.mark.parametrize("replacement", ["replacement", "still_missing"])
def test_missing_label_callback_dynamic_is_restored(mocker, label_script, handler, replacement) -> None:
    """
    A variable that config.missing_label_callback makes dynamic with renpy.dynamic belongs to the call, so it has its
    old value after the replacement label returns. If the replacement is also missing, the call fails and the
    variable has its old value at once.
    """

    mocker.patch.object(renpy.store, "orig", "before", create=True)

    def callback(label):
        renpy.exports.dynamic("orig")
        renpy.store.orig = label

        return replacement

    mocker.patch.object(renpy.config, "missing_label_callback", callback)

    trace = []
    seen = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, raise_call("original"))
    target = StubNode("replacement", trace, None, lambda: (seen.append(renpy.store.orig), do_return()))

    context = label_script(start, after, target)
    context.run(start)

    assert renpy.store.orig == "before"
    assert_no_call_frame(context)

    if replacement == "replacement":
        assert trace == ["start", "replacement", "after"]
        assert seen == ["original"]
    else:
        assert trace == ["start", "after"]
        assert len(handler.errors) == 1


def test_missing_label_callback_jump_keeps_call_frame(mocker, label_script, handler) -> None:
    """
    When config.missing_label_callback jumps to a fallback label during a call statement, the call frame stays, so the
    fallback's return continues after the call.
    """

    def callback(label):
        renpy.exports.jump("fallback")

    mocker.patch.object(renpy.config, "missing_label_callback", callback)

    trace = []

    def call_statement() -> None:
        # As the call statement does.
        context = renpy.game.context()
        context.next_node = context.call("original", return_site="after")

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, call_statement)
    fallback = StubNode("fallback", trace, None, do_return)

    context = label_script(start, after, fallback)
    context.run(start)

    assert trace == ["start", "fallback", "after"]
    assert_no_call_frame(context)
    assert handler.errors == []


@pytest.mark.parametrize("fail", [raise_jump, raise_call], ids=["jump", "call"])
def test_missing_label_traceback_shows_script_stack_once(label_script, handler, fail) -> None:
    """
    The traceback reported for a jump or call to a missing label from inside a call lists the script call stack once,
    rather than once for each engine frame between the statement loop and the failed lookup.
    """

    texts = []

    def report() -> None:
        texts.append("".join(renpy.error.TracebackException(sys.exception()).format()))

    handler.behavior = report

    trace = []

    after = StubNode("after", trace)
    start = StubNode("start", trace, after, raise_call("sub"), linenumber=101)
    sub_after = StubNode("sub_after", trace)
    sub = StubNode("sub", trace, sub_after, fail("typo"), linenumber=202)

    label_script(start, sub, sub_after, after).run(start)

    # The traceback of the JumpException that was being handled is chained before the missing label's.
    text = texts[0].rpartition("During handling")[2]

    assert "LabelNotFound" in text
    assert text.count("line 101,") == 1
    assert text.count("line 202,") == 1
