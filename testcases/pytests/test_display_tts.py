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

"""Tests for how renpy/display/tts.py is imported and initialized: the web build, locating Prism, and the fallback TTS."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import renpy
import renpy.display.tts as tts_module


def test_web_without_ctypes(mocker):
    """Importing tts.py with ctypes unavailable must still let the web backend initialize.

    The module is executed under a private name with ctypes hidden from sys.modules, which simulates the browser
    runtime. The platform flags and sys.platform are faked as emscripten only for the init() call. Those fakes are
    not stopped early, so they remain in effect until the test ends.
    """
    path = Path(__file__).resolve().parents[2] / "renpy" / "display" / "tts.py"
    spec = importlib.util.spec_from_file_location("_test_web_tts", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)

    ctypes_hidden = mocker.patch.dict(sys.modules, {"ctypes": None, "ctypes.util": None})
    spec.loader.exec_module(module)
    mocker.stop(ctypes_hidden)

    assert module.prism is None
    mocker.patch.multiple(
        renpy,
        android=False,
        ios=False,
        macintosh=False,
        linux=False,
        windows=False,
        emscripten=True,
    )
    mocker.patch.object(
        renpy,
        "config",
        SimpleNamespace(tts_substitutions=[], auto_screenreader_voicing=False),
        create=True,
    )
    mocker.patch.object(module.sys, "platform", "emscripten")
    module.init()

    assert isinstance(module.platform_tts, module.WebTTS)


def test_find_and_load_prism_checks_executable_dir(mocker, tmp_path):
    """_find_and_load_prism looks for the Prism library in the directory containing sys.executable first.

    ctypes.CDLL is replaced so no real library is loaded. The fake library sits next to the fake executable, and the
    first path attempted must be that library.
    """
    if sys.platform.startswith("win"):
        dll_name = "prism.dll"
    elif sys.platform.startswith("darwin"):
        dll_name = "libprism.dylib"
    else:
        dll_name = "libprism.so"

    fake_dll_path = str(tmp_path / dll_name)
    (tmp_path / dll_name).write_bytes(b"fake")
    fake_exe = str(tmp_path / "renpy")
    loaded_paths = []

    class DummyCDLL:
        """Records each load path, giving the fake library a prism_init attribute."""

        def __init__(self, path):
            loaded_paths.append(path)
            if path == fake_dll_path:
                self.prism_init = mocker.MagicMock()

    mocker.patch.object(sys, "executable", fake_exe)
    mocker.patch("ctypes.CDLL", side_effect=DummyCDLL)
    mocker.patch.object(tts_module, "_CtypesPrismModule", side_effect=lambda dll: dll)

    res = tts_module._find_and_load_prism()
    assert res is not None
    assert loaded_paths[0] == fake_dll_path


@pytest.mark.parametrize(
    ("flag", "backend"),
    [
        ("android", "AndroidTTS"),
        ("ios", "AppleTTS"),
        ("macintosh", "AppleTTS"),
        ("linux", "LinuxTTS"),
        ("windows", "WindowsTTS"),
        ("emscripten", "WebTTS"),
    ],
)
def test_init_falls_back_when_prism_missing(mocker, flag, backend):
    """
    init() falls back to the legacy TTS class for the current platform when prism is None, without
    creating a PrismTTS.

    Each case sets one platform flag and the legacy backend classes are replaced by factories that return
    a marker, because the real ones would start speech engines. sys.platform is fixed to "linux" so the
    Windows fallback cannot be taken by accident, and check_auto_screenreader is replaced because it
    would query the backend.
    """

    flags = dict.fromkeys(["android", "ios", "macintosh", "linux", "windows", "emscripten"], False)
    flags[flag] = True
    mocker.patch.multiple(renpy, **flags)
    mocker.patch.object(tts_module.sys, "platform", "linux")
    mocker.patch.object(tts_module, "prism", None)
    mocker.patch.object(tts_module, "platform_tts", None)
    mocker.patch.object(tts_module, "check_auto_screenreader")
    prism_tts = mocker.patch.object(tts_module, "PrismTTS")

    marker = object()
    for name in ["AndroidTTS", "AppleTTS", "LinuxTTS", "WindowsTTS", "WebTTS"]:
        mocker.patch.object(tts_module, name, return_value=object())
    mocker.patch.object(tts_module, backend, return_value=marker)

    tts_module.init()

    assert tts_module.platform_tts is marker
    prism_tts.assert_not_called()


# init() runs again on each language change, and quit() runs before a reload.


class FakePrismContext:
    """A Prism context with no backends, which records whether it has been shut down."""

    backends_count = 0

    def __init__(self):
        self.shut_down = False

    def acquire_best(self):
        return None

    def shutdown(self):
        self.shut_down = True


@pytest.fixture
def prism_contexts(mocker):
    """
    Replaces the Prism library with a fake, and starts the test with TTS uninitialized and without substitutions.
    Returns a list that gains each Prism context as it is created.

    Automatic screen reader voicing is turned off, as it would change preferences.
    """

    contexts = []

    def make_context(**kwargs):
        contexts.append(FakePrismContext())
        return contexts[-1]

    mocker.patch.object(tts_module, "prism", SimpleNamespace(Context=make_context))
    mocker.patch.object(tts_module, "platform_tts", None)
    mocker.patch.object(tts_module, "process", None)
    mocker.patch.object(tts_module, "tts_substitutions", [])
    mocker.patch.object(renpy.config, "auto_screenreader_voicing", False)
    return contexts


def test_init_again_keeps_the_prism_context(prism_contexts):
    """
    A Prism context keeps using CPU until it is shut down, so initializing again must not create another one.
    """

    tts_module.init()
    first = tts_module.platform_tts
    tts_module.init()

    assert tts_module.platform_tts is first
    assert len(prism_contexts) == 1


def test_init_applies_the_current_substitutions_once(mocker, prism_contexts):
    """
    A language may change config.tts_substitutions, so each init() must replace the earlier substitutions. The
    first replacement contains its own pattern, so applying it twice is visible.
    """

    mocker.patch.object(renpy.config, "tts_substitutions", [("cat", "big cat")])
    tts_module.init()
    tts_module.init()

    assert tts_module.apply_substitutions("cat") == "big cat"

    mocker.patch.object(renpy.config, "tts_substitutions", [("dog", "puppy")])
    tts_module.init()

    assert tts_module.apply_substitutions("cat dog") == "cat puppy"


def test_quit_shuts_down_the_prism_context(prism_contexts):
    """
    quit() releases the context, as a reload would otherwise discard it while it still runs. A later init() starts
    a new one.
    """

    tts_module.init()
    tts_module.quit()

    assert tts_module.platform_tts is None
    assert [c.shut_down for c in prism_contexts] == [True]

    tts_module.init()

    assert [c.shut_down for c in prism_contexts] == [True, False]


@pytest.mark.parametrize("backend", ["LinuxTTS", "WindowsTTS"])
def test_quit_stops_fallback_speech(mocker, prism_contexts, backend):
    """
    The subprocess backends have nothing to shut down, but quit() must end the speech they started. A fake stands
    in for the speech subprocess.
    """

    class FakeProcess:
        terminated = False

        def terminate(self):
            self.terminated = True

        def wait(self):
            pass

    process = FakeProcess()
    tts = getattr(tts_module, backend)()
    tts.process = process
    mocker.patch.object(tts_module, "platform_tts", tts)

    tts_module.quit()

    assert process.terminated
    assert tts_module.platform_tts is None


def test_quit_releases_the_android_engine(mocker, prism_contexts):
    """
    quit() shuts down Android's TextToSpeech, which holds a connection to the speech service until then. The Java
    object is faked, and __init__ is skipped as it needs jnius.
    """

    class FakeEngine:
        shut_down = False

        def stop(self):
            pass

        def shutdown(self):
            self.shut_down = True

    tts = tts_module.AndroidTTS.__new__(tts_module.AndroidTTS)
    tts.tts = engine = FakeEngine()
    mocker.patch.object(tts_module, "platform_tts", tts)

    tts_module.quit()

    assert engine.shut_down
    assert tts_module.platform_tts is None


@pytest.fixture
def fallback_tts(mocker):
    """
    Returns a function that builds a subprocess-backed TTS backend with its preferences stubbed and
    ``subprocess.Popen`` replaced by a mock, which is returned alongside the backend. The voices ``en-US: O'Brien’s
    voice`` and ``en: english`` are installed.
    """

    popen = mocker.patch.object(tts_module.subprocess, "Popen")
    mocker.patch.object(tts_module.subprocess, "CREATE_NO_WINDOW", 0, create=True)
    mocker.patch.object(tts_module, "get_tts_voices", return_value=["en-US: O'Brien’s voice", "en: english"])

    def make(backend, voice=None):
        prefs = SimpleNamespace(get_mixer=lambda name: 0.5, tts_speed=1.0, tts_voice=voice)
        mocker.patch.object(renpy.game, "preferences", prefs, create=True)
        mocker.patch.object(tts_module, "process", None)
        return getattr(tts_module, backend)(), popen

    return make


@pytest.mark.parametrize("backend", ["LinuxTTS", "WindowsTTS"])
def test_fallback_is_speaking_follows_the_process(fallback_tts, backend):
    """
    is_speaking() is true only while the speech subprocess runs, so auto-forward and {nw} continue after the speech
    ends.
    """

    tts, popen = fallback_tts(backend)
    assert not tts.is_speaking()

    tts.speak("Hello there.")
    popen.return_value.poll.return_value = None
    assert tts.is_speaking()

    popen.return_value.poll.return_value = 0
    popen.return_value.returncode = 0
    assert not tts.is_speaking()


def test_linux_speak_ends_options_before_the_text(fallback_tts):
    """
    espeak treats text starting with a dash as options, so the text follows "--".
    """

    tts, popen = fallback_tts("LinuxTTS")
    tts.speak("-hello there")

    cmd = popen.call_args.args[0]
    assert cmd[0] == "espeak"
    assert cmd[-2:] == ["--", "-hello there"]


def test_windows_speak_passes_text_and_voice_by_environment(fallback_tts):
    """
    The spoken text and voice reach PowerShell through environment variables, exactly as given, rather than being
    formatted into the script, where quotes would break out of the string and run commands.
    """

    text = "It's ’quoted’ '; Remove-Item x; '"
    voice = "en-US: O'Brien’s voice"

    tts, popen = fallback_tts("WindowsTTS", voice=voice)
    tts.speak(text)

    args = popen.call_args.args[0]
    env = popen.call_args.kwargs["env"]
    script = args[-1]

    assert env["RENPY_TTS_TEXT"] == text
    assert env["RENPY_TTS_VOICE"] == "O'Brien’s voice"
    assert "$env:RENPY_TTS_TEXT" in script
    assert "$env:RENPY_TTS_VOICE" in script
    assert "Remove-Item" not in script
    assert "Brien" not in script
    assert "quoted" not in script


def test_windows_speak_without_voice_sets_no_voice(fallback_tts):
    """
    When no voice is selected, the voice variable is neither set nor used by the script.
    """

    tts, popen = fallback_tts("WindowsTTS")
    tts.speak("It's fine.")

    env = popen.call_args.kwargs["env"]

    assert env["RENPY_TTS_TEXT"] == "It's fine."
    assert "RENPY_TTS_VOICE" not in env
    assert "RENPY_TTS_VOICE" not in popen.call_args.args[0][-1]


@pytest.mark.parametrize("backend", ["LinuxTTS", "WindowsTTS"])
def test_failed_speech_is_pending_until_periodic_handles_it(fallback_tts, mocker, backend):
    """
    When the speech process fails, speech stays pending until periodic() has handled the failure, which may speak the
    line again without the failed voice, so a {nw} wait doesn't end before that retry starts.
    """

    tts, popen = fallback_tts(backend)
    mocker.patch.object(tts_module, "platform_tts", tts)
    mocker.patch.object(tts_module, "last_spoken", "Hello there.")

    tts.speak("Hello there.")
    popen.return_value.poll.return_value = 1
    popen.return_value.returncode = 1
    assert tts.is_speaking()

    tts_module.periodic()
    assert not tts.is_speaking()


@pytest.mark.parametrize("backend", ["LinuxTTS", "WindowsTTS"])
def test_stopping_speech_keeps_the_voice_preference(fallback_tts, mocker, backend):
    """
    Stopping speech isn't taken for a failure of the chosen voice. A stopped process exits with a nonzero code, and
    periodic() used to see it as a failed voice, clearing the player's voice preference.
    """

    tts, popen = fallback_tts(backend, voice="en: english")
    renpy.game.preferences.self_voicing = True
    mocker.patch.object(tts_module, "platform_tts", tts)
    mocker.patch.object(tts_module, "last_spoken", "")
    retry = mocker.patch.object(renpy.config, "tts_function", create=True)

    tts.speak("Hello there.")

    # Speaking an empty line stops the current speech, which then exits as terminated.
    tts_module.default_tts_function("")
    popen.return_value.poll.return_value = -15
    popen.return_value.returncode = -15

    tts_module.periodic()

    assert renpy.game.preferences.tts_voice == "en: english"
    assert not retry.called
    assert not tts.is_speaking()


@pytest.mark.parametrize("backend", ["LinuxTTS", "WindowsTTS"])
def test_failed_retry_ends_pending_speech(fallback_tts, mocker, backend):
    """
    If retrying a failed line raises, the error propagates, and the failed speech is no longer pending, so
    auto-forward and {nw} aren't held up forever.
    """

    tts, popen = fallback_tts(backend)
    mocker.patch.object(tts_module, "platform_tts", tts)
    mocker.patch.object(tts_module, "last_spoken", "Hello there.")
    mocker.patch.object(tts_module, "get_voice", return_value=("en: english", "Hello there."))
    mocker.patch.object(renpy.config, "tts_function", side_effect=RuntimeError("retry failed"), create=True)

    tts.speak("Hello there.")
    popen.return_value.poll.return_value = 1
    popen.return_value.returncode = 1

    with pytest.raises(RuntimeError, match="retry failed"):
        tts_module.periodic()

    assert not tts_module.is_active()


def test_tts_command_activity(fallback_tts, mocker, monkeypatch):
    """Auto-forward must wait for a custom command even when the platform backend is idle."""
    tts, popen = fallback_tts("WindowsTTS")
    renpy.game.preferences.self_voicing = True
    mocker.patch.object(tts_module, "platform_tts", tts)
    monkeypatch.setenv("RENPY_TTS_COMMAND", "speak-it")

    tts_module.default_tts_function("First line")
    popen.return_value.poll.return_value = None
    assert tts_module.is_active()

    popen.return_value.poll.return_value = 0
    assert not tts_module.is_active()


def test_tts_command_interrupted(mocker, monkeypatch, tmp_path):
    """Use a silent command to check that replacing a line stops the previous one before it can overlap."""
    mocker.patch.object(renpy.game, "preferences", SimpleNamespace(self_voicing=True))
    mocker.patch.object(tts_module, "platform_tts", tts_module.WindowsTTS())
    mocker.patch.object(tts_module, "process", None)
    monkeypatch.setenv("RENPY_TTS_COMMAND", sys.executable)
    script = tmp_path / "silent.py"
    script.write_text("import time; time.sleep(10)")

    tts_module.default_tts_function(str(script))
    first = tts_module.process
    try:
        assert first.poll() is None
        tts_module.default_tts_function(str(script))
        assert first.poll() is not None
        assert tts_module.is_active()
    finally:
        tts_module.stop_tts()
        if first.poll() is None:
            first.terminate()
            first.wait()


def test_tts_command_ends_options_before_the_text(fallback_tts, mocker, monkeypatch):
    """
    The command named by RENPY_TTS_COMMAND gets the text after "--", so a line starting with a dash isn't read as
    options.
    """

    tts, popen = fallback_tts("LinuxTTS")
    renpy.game.preferences.self_voicing = True
    mocker.patch.object(tts_module, "platform_tts", tts)
    monkeypatch.setenv("RENPY_TTS_COMMAND", "speak-it")

    tts_module.default_tts_function("-hello there")

    assert popen.call_args.args[0] == ["speak-it", "--", "-hello there"]


@pytest.mark.parametrize("backend", ["LinuxTTS", "WindowsTTS"])
def test_failed_retry_is_not_retried_again(fallback_tts, mocker, backend):
    """
    A line whose retry fails too is not retried again, and its speech is no longer pending, so a voice that keeps
    failing, such as one named by an inline tag that stays in the line, doesn't retry on every periodic tick.
    """

    tts, popen = fallback_tts(backend)
    popen.side_effect = lambda *args, **kwargs: mocker.MagicMock(**{"poll.return_value": 1, "returncode": 1})
    mocker.patch.object(tts_module, "platform_tts", tts)
    mocker.patch.object(tts_module, "last_spoken", "Hello there.")
    mocker.patch.object(tts_module, "get_voice", return_value=("en: english", "Hello there."))
    retry = mocker.patch.object(renpy.config, "tts_function", side_effect=tts.speak, create=True)

    tts.speak("Hello there.")

    tts_module.periodic()
    assert retry.call_count == 1

    tts_module.periodic()
    assert retry.call_count == 1
    assert not tts.is_speaking()
