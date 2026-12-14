"""Jarvis Voice: the same Jarvis keeps listening with the window closed, hands the voice to the window when it
opens, starts when Windows starts, and only one Jarvis ever runs."""
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from fakes import FakeGemini  # noqa: E402
from jarvis_books import autostart, lifecycle  # noqa: E402
from jarvis_books.assistant.tools import APP_ACTIONS  # noqa: E402
from jarvis_books.computer.desktop import SCRIPTS  # noqa: E402
from jarvis_books.studio import Studio  # noqa: E402
from jarvis_books.ui.background import SingleInstance, instance_name  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def pump(app, until, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if until():
            return True
        time.sleep(0.02)
    return False


# ---- start with Windows ---------------------------------------------------------------------

class FakeRun:
    def __init__(self, value=None):
        self.values = {} if value is None else {autostart.VALUE: value}
        self.writes = 0

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.writes += 1
        self.values[name] = value

    def delete(self, name):
        del self.values[name]


def test_sign_in_command_runs_the_app_folder_quietly_in_the_background(tmp_path):
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    app = tmp_path / "Jarvis App"
    cmd = autostart.command(str(tmp_path / "python.exe"), app)
    assert cmd == f'"{tmp_path / "pythonw.exe"}" "{app / autostart.LAUNCHER}"'


def test_sign_in_command_fits_windows_run_limit_for_a_long_user_name():
    py = "C:\\Users\\" + "a" * 40 + r"\AppData\Local\Programs\Python\Python312\python.exe"
    app = Path("C:\\Users\\" + "a" * 40 + r"\AppData\Local\JarvisBookWriter\app")
    assert len(autostart.command(py, app)) <= autostart.MAX_RUN_COMMAND


def test_the_launcher_ships_with_the_app_and_starts_it_in_the_background():
    launcher = Path(__file__).resolve().parents[1] / autostart.LAUNCHER
    text = launcher.read_text(encoding="utf-8")
    compile(text, str(launcher), "exec")
    assert '"--background"' in text and 'run_module("jarvis_books"' in text
    assert "jarvis_books" in autostart.LAUNCHER  # install scripts find it by '*jarvis_books*'


def test_sign_in_command_keeps_python_when_there_is_no_pythonw(tmp_path):
    (tmp_path / "python.exe").write_text("")
    assert autostart.command(str(tmp_path / "python.exe"), tmp_path).startswith(f'"{tmp_path / "python.exe"}"')


def test_sync_adds_updates_and_removes_the_sign_in_entry():
    run = FakeRun()
    assert autostart.sync(True, run, "win32", cmd="A") is True
    assert run.values == {autostart.VALUE: "A"}
    autostart.sync(True, run, "win32", cmd="A")
    assert run.writes == 1  # unchanged: nothing written
    autostart.sync(True, run, "win32", cmd="B")  # the app moved: the entry follows it
    assert run.values[autostart.VALUE] == "B"
    assert autostart.sync(False, run, "win32", cmd="B") is False
    assert run.values == {}
    assert autostart.sync(False, run, "win32", cmd="B") is False  # already gone is fine


def test_sync_does_nothing_off_windows_or_when_the_registry_refuses():
    run = FakeRun()
    assert autostart.sync(True, run, "linux", cmd="A") is False and run.values == {}

    class Refuses(FakeRun):
        def set(self, name, value):
            raise PermissionError("denied")
    assert autostart.sync(True, Refuses(), "win32", cmd="A") is False


# ---- one Jarvis at a time ---------------------------------------------------------------------

def _second_jarvis(name: str, message: str) -> subprocess.Popen:
    """A real second Jarvis process, the way the desktop icon starts one."""
    code = ("import sys;from PyQt6.QtCore import QCoreApplication;app=QCoreApplication([]);"
            "from jarvis_books.ui.background import SingleInstance;"
            f"sys.exit(0 if SingleInstance({name!r}).claim({message!r}) is False else 3)")
    return subprocess.Popen([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1]))


def test_a_second_jarvis_hands_its_message_to_the_first_and_stops(qapp):
    name = f"jbw-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    heard = []
    first.message.connect(heard.append)
    assert first.claim() is True
    try:
        for message, expected in (("show", ["show"]), ("background", ["show", "background"])):
            proc = _second_jarvis(name, message)
            assert pump(qapp, lambda: heard == expected and proc.poll() is not None, timeout=30), heard
            assert proc.returncode == 0  # it saw the first Jarvis and stopped
    finally:
        first.close()
    again = SingleInstance(name)
    assert again.claim() is True  # the first one is gone, so the next Jarvis runs
    again.close()


def test_a_restarted_jarvis_takes_over_instead_of_stopping(qapp):
    name = f"jbw-test-{uuid.uuid4().hex}"
    old = SingleInstance(name)
    heard = []
    old.message.connect(heard.append)
    assert old.claim() is True
    new = SingleInstance(name)
    said = []
    say = SingleInstance._say
    new._say = lambda sock, message, wait_ms: said.append(message) or say(sock, message, wait_ms)
    start = time.monotonic()
    try:
        assert new.claim(replace_s=0.5, wait_ms=150) is True
        assert time.monotonic() - start >= 0.5
        qapp.processEvents()
        assert "show" not in heard and "background" not in heard  # a restart doesn't pop the old window up
        assert said.count("quit") > 1  # the old one couldn't answer, so it was asked again (Windows can drop it)
    finally:
        new.close()
        old.close()


def test_a_restart_from_outside_closes_the_old_jarvis(qapp, tmp_path):
    """Starting a fresh Jarvis with --replace while the old one still runs must end the old one."""
    name = f"jbw-test-{uuid.uuid4().hex}"
    ready = tmp_path / "ready"
    code = ("import sys;from PyQt6.QtCore import QCoreApplication;app=QCoreApplication([]);"
            "from jarvis_books.ui.background import SingleInstance;"
            f"old=SingleInstance({name!r});assert old.claim();open({str(ready)!r},'w').close();"
            "old.message.connect(lambda m: (old.close(), app.exit(7)) if m == 'quit' else None);"
            "sys.exit(app.exec())")
    old = subprocess.Popen([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1]))
    new = SingleInstance(name)
    try:
        assert pump(qapp, ready.exists, timeout=30)
        start = time.monotonic()
        assert new.claim(replace_s=20) is True
        assert time.monotonic() - start < 10  # it took over as soon as the old one left, not after the wait
        assert old.wait(timeout=30) == 7  # the old Jarvis heard "quit" and closed
    finally:
        new.close()
        if old.poll() is None:
            old.kill()


def test_the_running_jarvis_quits_when_a_fresh_one_takes_over(monkeypatch):
    from jarvis_books import app

    class Window:
        def __init__(self):
            self.calls = []

        def show_from_background(self):
            self.calls.append("show")

        def quit_app(self):
            self.calls.append("quit")
    timers = []

    class Timer:
        def __init__(self, delay, fn, args):
            timers.append((delay, fn, args, self))
            self.daemon = False

        def start(self):
            self.started = True
    monkeypatch.setattr(app.threading, "Timer", Timer)
    window = Window()
    app.on_message(window, "show")
    app.on_message(window, "background")
    assert window.calls == ["show"] and timers == []
    app.on_message(window, "quit")
    assert window.calls == ["show", "quit"]
    delay, fn, args, timer = timers[0]
    assert (delay, fn, args) == (app.QUIT_GRACE_S, app.exit_now, (0,))
    assert timer.daemon and timer.started  # a stuck background job still can't keep the old copy alive


def test_restart_asks_the_fresh_copy_to_take_over(monkeypatch):
    calls = []
    monkeypatch.setattr(lifecycle.subprocess, "Popen", lambda args, **kw: calls.append(args))
    lifecycle.relaunch()
    assert calls[0][1:] == ["-m", "jarvis_books", "--replace"]


def test_instance_names_are_per_windows_user():
    assert instance_name("Justin Hawpe") == "jarvis-book-writer-Justin_Hawpe"
    assert instance_name("a\\b") != instance_name("c")


# ---- the window and Jarvis Voice ----------------------------------------------------------------

class FakeTray:
    def __init__(self):
        self.states, self.notes, self.listening, self.hidden, self.muted = [], [], None, False, None

    def set_state(self, s):
        self.states.append(s)

    def show_listening(self, on):
        self.listening = on

    def show_muted(self, on):
        self.muted = on

    def notify(self, title, text):
        self.notes.append((title, text))

    def hide(self):
        self.hidden = True


@pytest.fixture
def helper(qapp, tmp_path):
    from conftest import hardware
    from jarvis_books.ui.main_window import MainWindow
    studio = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
                    engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    studio.start(probe=False)
    win = MainWindow(studio)
    wake_calls = []

    def fake_wake(on):  # the real detector needs a microphone and its model
        wake_calls.append(on)
        win.voice.wake = object() if on else None
        return on
    win.voice.enable_wake_word = fake_wake
    tray = FakeTray()
    win.attach_tray(tray)
    win.show()
    pump(qapp, lambda: "Ready" in win.statusBar().currentMessage())
    yield win, studio, tray, wake_calls
    win.tray, win._quitting = None, True
    win.close()
    qapp.processEvents()
    win.deleteLater()
    studio.close()
    qapp.processEvents()


def test_closing_the_window_leaves_jarvis_voice_listening(helper, qapp):
    win, studio, tray, wake = helper
    win.wake_box.setChecked(False)
    assert win.voice.wake is None
    win.close()
    assert not win.isVisible() and not win._closed  # the same Jarvis is still running
    assert win.voice.wake is not None and tray.listening is True
    assert tray.notes and "Hey Jarvis" in tray.notes[0][1]
    win.show_from_background()
    win.close()
    assert len(tray.notes) == 1  # told once, not every time


def test_opening_the_window_hands_the_voice_back_to_its_own_switch(helper, qapp):
    win, studio, tray, wake = helper
    win.wake_box.setChecked(False)
    win.to_background()
    assert win.voice.wake is not None
    win.show_from_background()
    assert win.isVisible() and win.voice.wake is None and tray.listening is False
    win.wake_box.setChecked(True)
    win.to_background()
    win.show_from_background()
    assert win.voice.wake is not None  # the window's switch was on, so it keeps listening


def test_the_live_voice_chat_is_the_same_one_in_both_places(helper, qapp):
    win, studio, tray, wake = helper
    bridge = win.voice
    win.to_background()
    win.show_from_background()
    assert win.voice is bridge  # one voice, never two talking over each other


def test_voice_states_show_on_the_tray(helper):
    win, studio, tray, wake = helper
    win.voice.state.emit("listening")
    assert tray.states[-1] == "listening"


def test_turning_jarvis_voice_off_makes_closing_quit(helper, qapp, monkeypatch):
    win, studio, tray, wake = helper
    quits = []
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(1)))
    win.helper_box.setChecked(False)
    assert studio.settings()["voice_helper"] == "0" and not win.keeps_running()
    win.close()
    assert win._closed and quits and tray.hidden  # the process ends too, so the desktop icon starts a fresh one


def test_turning_jarvis_voice_off_while_hidden_stops_jarvis(helper, qapp, monkeypatch):
    win, studio, tray, wake = helper
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: None))
    win.to_background()
    win.helper_box.setChecked(False)
    assert pump(qapp, lambda: win._closed, timeout=6)
    assert win.voice.wake is None


def test_the_tests_never_touch_the_real_sign_in_entry(helper):
    win, studio, tray, wake = helper
    assert win.autostart_sync is None  # only app.main sets it
    calls = []
    win.autostart_sync = calls.append
    win.helper_box.setChecked(False)
    win.helper_box.setChecked(True)
    assert calls == [False, True]


def test_hiding_ends_a_war_room_voice_chat_so_only_one_voice_listens(helper, qapp, monkeypatch):
    win, studio, tray, wake = helper
    ended = []
    monkeypatch.setattr(type(win.war_voice), "active", property(lambda self: getattr(self, "_fake_active", False)))
    win.war_voice._fake_active = True
    win._war_toggle_talk = lambda: (ended.append(1), setattr(win.war_voice, "_fake_active", False))
    win.to_background()
    assert ended == [1] and win.voice.wake is not None


def test_quit_from_the_tray_really_quits(helper, qapp, monkeypatch):
    win, studio, tray, wake = helper
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: None))
    win.quit_app()
    assert win._closed and tray.hidden


def test_jarvis_voice_can_open_the_window_and_go_to_a_tab(helper, qapp):
    win, studio, tray, wake = helper
    win.to_background()
    assert win._app_do("tab", {"tab": "library"})["ok"]
    assert win.isVisible() and win.tabs.tabText(win.tabs.currentIndex()).lower() == "library"
    win.to_background()
    assert win._app_do("action", {"action": "show_window"})["ok"] and win.isVisible()


def test_jarvis_can_hide_his_window_and_keep_listening(helper, qapp):
    win, studio, tray, wake = helper
    assert win._app_do("action", {"action": "hide_window"})["ok"]
    assert pump(qapp, lambda: not win.isVisible(), timeout=6)
    assert win.voice.wake is not None and not win._closed


def test_hiding_without_jarvis_voice_is_refused(helper):
    win, studio, tray, wake = helper
    win.tray = None
    assert "error" in win._app_do("action", {"action": "hide_window"})


def test_a_yes_no_question_pops_up_by_the_clock_while_the_window_is_hidden(helper, qapp):
    win, studio, tray, wake = helper
    win.to_background()
    tray.notes.clear()
    studio.gate.request("close_program", {"name": "notepad"}, "Close Notepad", lambda: {"ok": True})
    assert pump(qapp, lambda: tray.notes)
    assert tray.notes[0][0] == "Jarvis needs a yes or no" and "Close Notepad" in tray.notes[0][1]
    studio.gate.answer(False, studio.gate.pending.id)


def test_starting_hidden_turns_listening_on_once_jarvis_is_ready(helper, qapp):
    win, studio, tray, wake = helper
    win.wake_box.setChecked(False)
    win.hide()
    win._on_started(None)
    assert win.voice.wake is not None and tray.listening is True


def test_jarvis_can_switch_jarvis_voice_by_voice(helper, qapp):
    win, studio, tray, wake = helper
    studio.tools.app_handler = win._app_tool
    out = studio.tools.call("change_setting", {"key": "voice_helper", "value": "off"})
    assert out["needs_approval"]  # settings changes still wait for a yes
    studio.gate.answer(True, out["request_id"])
    assert pump(qapp, lambda: studio.settings()["voice_helper"] == "0" and not win.helper_box.isChecked())
    assert not win.keeps_running()


def test_the_tools_know_the_window_buttons(helper):
    win, studio, tray, wake = helper
    assert {"show_window", "hide_window"} <= set(APP_ACTIONS)
    for said in ("hide the window and keep listening", "open the Jarvis window"):
        assert "app_action" in [d["name"] for d in studio.tools.select(said)], said
    assert "change_setting" in [d["name"] for d in studio.tools.select("turn off jarvis voice")]


def test_opening_a_program_also_looks_at_taskbar_pins_and_the_desktop():
    script = SCRIPTS["open_app"]
    assert "User Pinned\\TaskBar" in script and 'GetFolderPath("Desktop")' in script


def test_the_installer_stops_jarvis_voice_too():
    text = (Path(__file__).resolve().parents[1] / "scripts" / "install_windows.ps1").read_text(encoding="utf-8")
    assert "-like '*jarvis_books*'" in text  # it runs as `-c ...run_module('jarvis_books')`, not `-m`


def test_the_tray_menu_opens_listens_and_quits(qapp):
    from jarvis_books.ui.background import VoiceTray
    calls = []
    tray = VoiceTray(lambda: calls.append("open"), lambda: calls.append("quit"),
                     lambda on: calls.append(("listen", on)) or on)
    try:
        tray.set_state("listening")
        assert tray.icon.toolTip() == "Jarvis Voice: listening"
        tray.open_action.trigger()
        tray.listen_action.trigger()
        assert tray.listen_action.isChecked()
        tray.show_listening(False)  # the window changed it: no callback loop
        tray.quit_action.trigger()
        assert calls == ["open", ("listen", True), "quit"]
    finally:
        tray.hide()


def test_a_war_room_turn_cut_off_by_hiding_stays_with_its_book(helper, qapp, monkeypatch):
    win, studio, tray, wake = helper
    book = studio.library.create_book("Cut Off", "fantasy")
    win._war_book_id = lambda: book.id
    monkeypatch.setattr(type(win.war_voice), "active", property(lambda self: getattr(self, "_fake_active", False)))
    win.war_voice._fake_active = True
    win.war_voice.stop = lambda: setattr(win.war_voice, "_fake_active", False)
    win._on_war_transcript("user", "what if the bridge")
    win.to_background()
    saved = [m.text for m in studio.library.messages_after("warroom", 0, book.id)]
    assert saved == ["what if the bridge"]
    win._on_war_transcript("user", "next question")
    win._on_war_transcript("turn", "")
    assert [m.text for m in studio.library.messages_after("warroom", 0, book.id)][-1] == "next question"


def test_a_hand_off_socket_that_is_already_gone_never_raises_in_a_qt_slot(qapp):
    """PyQt ends the app when a slot raises; on Windows the last signal of a closed pipe can arrive late."""
    from PyQt6 import sip
    from PyQt6.QtNetwork import QLocalSocket
    name = f"jbw-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.claim() is True
    client = QLocalSocket()
    client.connectToServer(name)
    assert client.waitForConnected(2000)
    deadline = time.monotonic() + 5
    while not first._socks and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    sock = next(iter(first._socks))
    sip.delete(sock)  # what Qt does when the server goes away first
    first._read(sock)
    first._drop(sock)
    assert sock not in first._socks
    client.abort()
    first.close()
    for _ in range(20):
        qapp.processEvents()


def test_closing_with_a_connected_copy_leaves_no_sockets_behind(qapp):
    from PyQt6.QtNetwork import QLocalSocket
    name = f"jbw-test-{uuid.uuid4().hex}"
    first = SingleInstance(name)
    assert first.claim() is True
    clients = []
    for _ in range(3):
        c = QLocalSocket()
        c.connectToServer(name)
        assert c.waitForConnected(2000)
        clients.append(c)
    deadline = time.monotonic() + 5
    while len(first._socks) < 3 and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert len(first._socks) == 3
    first.close()
    assert first._socks == set() and first.server is None
    for c in clients:
        c.abort()
    for _ in range(20):
        qapp.processEvents()


# ---- mute and unmute ----------------------------------------------------------------------------

class _Detector:
    def __init__(self, hits=()):
        self.hits, self.fed = list(hits), 0

    def feed(self, pcm):
        self.fed += 1
        return self.hits.pop(0) if self.hits else False


class _TalkSession:
    def __init__(self):
        self.audio, self.texts = [], []

    def send_audio(self, pcm):
        self.audio.append(pcm)

    def send_text(self, text):
        self.texts.append(text)


def _loud(ms=20):
    import array
    return array.array("h", [9000, -9000] * (16 * ms // 2)).tobytes()


def test_the_tray_menu_mutes_and_unmutes_the_mic(qapp):
    from jarvis_books.ui.background import VoiceTray
    calls = []
    tray = VoiceTray(lambda: None, lambda: None, lambda on: on, set_muted=calls.append)
    try:
        assert tray.mute_action in tray.menu.actions()
        tray.set_state("listening")
        tray.mute_action.trigger()
        assert calls == [True] and tray.mute_action.isChecked() and "unmute" in tray.icon.toolTip()
        tray.mute_action.trigger()
        assert calls == [True, False] and tray.icon.toolTip() == "Jarvis Voice: listening"
        tray.show_muted(True)  # the window changed it: no callback loop
        assert calls == [True, False] and tray.mute_action.isChecked()
    finally:
        tray.hide()


def test_muting_from_the_tray_and_unmuting_by_voice_keep_every_switch_in_step(helper, qapp):
    win, studio, tray, _ = helper
    win.set_muted(True)
    assert win.mute_box.isChecked() and win.war_mute.isChecked() and win.voice.muted and tray.muted
    win.voice.muted = False  # he said "Hey Jarvis"
    assert not win.mute_box.isChecked() and not tray.muted
    assert not win.war_mute.isChecked() and not win.war_voice.muted  # the War Room mic is back on too
    win.war_mute.setChecked(True)
    assert win.mute_box.isChecked() and win.voice.muted and tray.muted
    win.war_voice.muted = False
    assert not win.mute_box.isChecked() and not win.voice.muted and not tray.muted
    win._app_do("action", {"action": "mute_mic"})
    win._app_do("action", {"action": "unmute_mic"})
    assert not win.voice.muted and not tray.muted


def test_saying_hey_jarvis_while_muted_turns_the_mic_back_on(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    bridge.session = session = _TalkSession()
    detector = _Detector(hits=[False, False, True])
    bridge.unmute_detector = lambda: detector
    seen = []
    bridge.muted_changed.connect(seen.append)
    bridge.muted = True
    for i in range(2):
        bridge._route_mic(_loud(), i * 0.02)
    assert bridge.muted and not session.audio and not session.texts  # muted: Jarvis hears nothing
    bridge._route_mic(_loud(), 0.04)
    assert not bridge.muted and seen == [True, False] and "back on" in session.texts[0]
    for i in range(3, 40):
        bridge._route_mic(_loud(), i * 0.02)
    assert session.audio  # what he says now reaches Jarvis


def test_muted_without_a_detector_stays_muted_and_says_why(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    bridge.session = _TalkSession()

    def broken():
        raise RuntimeError("no wake model")
    bridge.unmute_detector = broken
    bridge.muted = True
    bridge._route_mic(_loud(), 0.0)
    bridge._route_mic(_loud(), 0.02)
    assert bridge.muted and bridge._unmute_error == "no wake model"


def test_hey_jarvis_from_waiting_unmutes_before_the_chat_starts(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    bridge.aec = None

    class Mic:
        def readAll(self):
            return _loud()
    bridge.mic_io = Mic()
    bridge.wake = _Detector(hits=[True])
    started = []

    def start():
        started.append(bridge.muted)
        bridge.session = _TalkSession()
    bridge.start = start
    bridge.muted = True
    bridge._on_mic()
    assert started == [False] and bridge.session.texts


class _SlowWakeModel:
    """Stands in for openWakeWord: each prediction waits for the test, like a starved two-core laptop."""

    def __init__(self, hit_on=None):
        self.go = threading.Event()
        self.threads, self.frames, self.resets = [], 0, 0
        self.hit_on = hit_on

    def predict(self, frame):
        self.threads.append(threading.current_thread().name)
        self.go.wait(5)
        self.frames += 1
        return {"hey_jarvis": 0.9 if self.frames == self.hit_on else 0.1}

    def reset(self):
        self.resets += 1


def _wait_for(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False


def test_the_wake_word_model_never_runs_on_the_window_thread():
    from jarvis_books.ui.voice_bridge import WakeWord
    model = _SlowWakeModel(hit_on=2)
    wake = WakeWord(model=model)
    try:
        began = time.monotonic()
        assert wake.feed(b"\x01\x00" * WakeWord.FRAME * 2) is False
        assert time.monotonic() - began < 0.5  # the mic callback returns while the model is still busy
        assert _wait_for(lambda: model.threads) and model.threads[0] == "wake-word"
        model.go.set()
        assert _wait_for(lambda: model.resets == 1)
        assert wake.feed(b"") is True  # the hit found in the background reaches the next mic callback
        assert wake.feed(b"") is False
    finally:
        wake.close()
    assert _wait_for(lambda: not wake._thread.is_alive())


def test_a_wake_word_backlog_drops_the_oldest_sound():
    from jarvis_books.ui.voice_bridge import WakeWord
    model = _SlowWakeModel()
    wake = WakeWord(model=model)
    try:
        for _ in range(100):  # 8 s of sound arrives while the processor is stuck on one frame
            wake.feed(b"\x02\x00" * WakeWord.FRAME)
            assert len(wake._pending) <= WakeWord.MAX_BACKLOG and len(wake._pending) % 2 == 0
        model.go.set()
        assert _wait_for(lambda: len(wake._pending) < WakeWord.FRAME * 2)
        assert model.frames <= 1 + WakeWord.MAX_BACKLOG // (WakeWord.FRAME * 2)
    finally:
        wake.close()


def test_turning_the_wake_word_off_stops_its_thread(qapp, monkeypatch):
    from jarvis_books.ui import voice_bridge
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")  # let the switch through; devices are faked below

    class Detector:
        closed = False

        def close(self):
            self.closed = True
    first, second = Detector(), Detector()
    queue = [first, second]
    monkeypatch.setattr(voice_bridge, "WakeWord", lambda: queue.pop(0))
    bridge = voice_bridge.VoiceBridge(lambda **kw: None)
    bridge._open_devices = bridge._close_devices = lambda: None
    assert bridge.enable_wake_word(True) and bridge.wake is first
    assert bridge.enable_wake_word(True) and first.closed and bridge.wake is second
    assert bridge.enable_wake_word(False) is False and second.closed and bridge.wake is None


def test_a_hey_jarvis_heard_before_a_chat_cannot_restart_it_after_stop(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge, WakeWord
    model = _SlowWakeModel(hit_on=1)
    wake = WakeWord(model=model)
    try:
        wake.feed(b"\x01\x00" * WakeWord.FRAME)  # the model is still deciding when he clicks Talk
        assert _wait_for(lambda: model.threads)
        session = _TalkSession()
        session.start, session.stop = (lambda wait_s=0: True), (lambda: None)
        bridge = VoiceBridge(lambda **kw: session)
        bridge._open_devices = bridge._close_devices = lambda: None
        bridge.wake = wake
        bridge.start()  # he clicked Talk
        model.go.set()  # the old prediction finishes during the chat
        assert _wait_for(lambda: model.resets == 1)
        bridge.stop()
        assert wake.feed(b"") is False  # so the next mic callback after Stop starts nothing
        bridge.muted = True
        assert wake.feed(b"") is False
    finally:
        wake.close()


class _Source:
    def __init__(self, state=None):
        from PyQt6.QtMultimedia import QAudio
        self._state = state or QAudio.State.ActiveState
        self.stopped = self.deleted = False

    def state(self):
        return self._state

    def stop(self):
        self.stopped = True

    def deleteLater(self):
        self.deleted = True


def _watched_bridge(opens):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)

    def open_mic():
        result = opens.pop(0)
        if isinstance(result, Exception):
            raise result
        bridge.source, bridge.mic_io, bridge._mic_seen = result, object(), 100.0
    bridge._open_mic = open_mic
    return bridge


def test_a_mic_that_went_quiet_after_sleep_is_opened_again(qapp):
    from jarvis_books.ui import voice_bridge
    old, new = _Source(), _Source()
    bridge = _watched_bridge([new])
    bridge.source, bridge._mic_seen = old, 100.0
    bridge._check_mic(now=100.0 + voice_bridge.MIC_STALL_S - 1)
    assert bridge.source is old and not old.stopped  # still sending: left alone
    bridge._check_mic(now=100.0 + voice_bridge.MIC_STALL_S + 1)
    assert old.stopped and old.deleted and bridge.source is new


def test_a_mic_windows_stopped_is_opened_again_at_once(qapp):
    from PyQt6.QtMultimedia import QAudio
    old, new = _Source(QAudio.State.StoppedState), _Source()
    bridge = _watched_bridge([new])
    bridge.source, bridge._mic_seen = old, 100.0
    bridge._check_mic(now=100.5)
    assert old.stopped and bridge.source is new


def test_a_mic_that_cant_reopen_says_so_once_and_keeps_trying(qapp):
    from jarvis_books.ui import voice_bridge
    new = _Source()
    bridge = _watched_bridge([RuntimeError("No microphone found"), RuntimeError("No microphone found"), new])
    states = []
    bridge.state.connect(states.append)
    bridge.source, bridge._mic_seen = _Source(), 0.0
    late = voice_bridge.MIC_STALL_S + 1
    bridge._check_mic(now=late)
    bridge._check_mic(now=late + 2)
    assert bridge.source is None and states == ["error: microphone: No microphone found"]
    bridge._check_mic(now=late + 4)
    assert bridge.source is new and states[-1] == "waiting for 'Hey Jarvis'"


class _Sink:
    def __init__(self, queued=0, pos=0):
        self.queued, self.pos = queued, pos
        self.stopped = self.deleted = False

    def bufferSize(self):
        return 1000

    def bytesFree(self):
        return 1000 - self.queued

    def processedUSecs(self):
        return self.pos

    def stop(self):
        self.stopped = True

    def deleteLater(self):
        self.deleted = True


def _speaker_bridge(*opens):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    opened = []
    queue = list(opens)

    def open_speaker():
        new = queue.pop(0)
        if isinstance(new, Exception):
            raise new
        bridge.sink, bridge.sink_io = new, object()
        bridge._sink_pos, bridge._sink_moved = -1, 0.0
        opened.append(new)
    bridge._open_speaker = open_speaker
    return bridge, opened


def test_a_speaker_that_stopped_playing_after_sleep_is_opened_again(qapp):
    """Windows stopped the speaker: Jarvis's answer sat unplayed and held the mic back from Gemini."""
    from jarvis_books.ui import voice_bridge
    old, new = _Sink(queued=800, pos=4000), _Sink()
    bridge, opened = _speaker_bridge(new)
    bridge.sink, bridge._out = old, bytearray(b"\0" * 3200)
    bridge._turn_open = True
    assert bridge._is_playing()  # so the mic is held back while it is "speaking"
    bridge._check_speaker(now=100.0)
    bridge._check_speaker(now=100.0 + voice_bridge.SPEAKER_STALL_S - 1)
    assert bridge.sink is old and not old.stopped  # not long enough yet
    bridge._check_speaker(now=100.0 + voice_bridge.SPEAKER_STALL_S + 1)
    assert old.stopped and old.deleted and opened == [new]
    assert not bridge._is_playing() and bridge._drop_turn  # the mic flows again; the stale answer is dropped


def test_a_speaker_that_is_playing_or_idle_is_left_alone(qapp):
    from jarvis_books.ui import voice_bridge
    playing, idle = _Sink(queued=800, pos=0), _Sink(queued=0, pos=7)
    bridge, opened = _speaker_bridge(_Sink())
    bridge.sink = playing
    for i in range(10):
        playing.pos += 20_000  # sound is coming out
        bridge._check_speaker(now=100.0 + i * voice_bridge.SPEAKER_STALL_S)
    bridge.sink = idle
    for i in range(10):
        bridge._check_speaker(now=200.0 + i * voice_bridge.SPEAKER_STALL_S)  # nothing to say, nothing queued
    assert opened == [] and not playing.stopped and not idle.stopped


def test_a_speaker_that_cant_reopen_says_so_once_and_keeps_trying(qapp):
    from jarvis_books.ui import voice_bridge
    gone = RuntimeError("No speaker found")
    new = _Sink()
    bridge, opened = _speaker_bridge(gone, gone, new)
    states = []
    bridge.state.connect(states.append)
    bridge.sink = _Sink(queued=500, pos=1)
    bridge._check_speaker(now=0.0)
    late = voice_bridge.SPEAKER_STALL_S + 1
    bridge._check_speaker(now=late)
    bridge._drop_turn = False
    bridge._queue_audio(b"\0" * 640)  # an answer starts while there is no speaker
    assert not bridge._is_playing()  # so it doesn't hold the mic back
    bridge._check_speaker(now=late + 2)
    assert bridge.sink is None and states == ["error: speaker: No speaker found"]
    bridge._check_speaker(now=late + 4)  # the speaker is back
    assert opened == [new] and states[-1] == "waiting for 'Hey Jarvis'" and not bridge._out
    bridge._queue_audio(b"\0" * 640)  # the rest of that answer
    assert not bridge._out  # isn't played without its start


def test_a_missing_speaker_is_never_opened_as_a_dead_stream(qapp, monkeypatch):
    from PyQt6.QtMultimedia import QAudioDevice
    from jarvis_books.ui import voice_bridge
    monkeypatch.setattr(voice_bridge.QMediaDevices, "defaultAudioOutput", staticmethod(lambda: QAudioDevice()))
    bridge = voice_bridge.VoiceBridge(lambda **kw: None)
    with pytest.raises(RuntimeError, match="No speaker found"):
        bridge._open_speaker()
    assert bridge.sink is None
    bridge._open_mic = lambda: setattr(bridge, "source", _Source())
    states = []
    bridge.state.connect(states.append)
    bridge._open_devices()  # Jarvis still opens the mic, and the watchdog keeps trying the speaker
    try:
        assert bridge.sink is None and bridge._speaker_broken == "No speaker found"
        assert states == ["error: speaker: No speaker found"]
    finally:
        bridge._close_devices()


def test_mic_blocks_keep_the_watchdog_quiet(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    bridge.aec = None

    class Mic:
        def readAll(self):
            return _loud()
    bridge.mic_io = Mic()
    bridge._mic_seen = 0.0
    bridge._on_mic()
    assert bridge._mic_seen > 0.0
    bridge._close_devices()
    assert not bridge._watch.isActive()


def test_a_late_check_means_the_window_was_busy_not_that_the_mic_died(qapp):
    from jarvis_books.ui import voice_bridge
    old, new = _Source(), _Source()
    bridge = _watched_bridge([new])
    bridge.source, bridge._mic_seen = old, 100.0
    bridge._check_mic(now=101.0)
    bridge._check_mic(now=101.0 + 25)  # the window thread was stuck 25 s: no mic callbacks and no checks ran
    assert bridge.source is old and not old.stopped
    bridge._check_mic(now=126.0 + voice_bridge.MIC_CHECK_S)
    assert bridge.source is old  # judged again from when checks resumed
    t = 126.0
    while t < 126.0 + voice_bridge.MIC_STALL_S:
        t += voice_bridge.MIC_CHECK_S
        bridge._check_mic(now=t)
    assert old.stopped and bridge.source is new  # really quiet while checks ran on time: reopened


def test_sound_waiting_unread_is_read_instead_of_reopening_the_mic(qapp):
    from jarvis_books.ui import voice_bridge
    bridge = _watched_bridge([])
    bridge.aec = None
    old = _Source()

    class Mic:
        def __init__(self):
            self.waiting = 3200

        def bytesAvailable(self):
            return self.waiting

        def readAll(self):
            self.waiting = 0
            return _loud()
    bridge.source, bridge.mic_io, bridge._mic_seen = old, Mic(), 100.0
    bridge._check_mic(now=100.0 + voice_bridge.MIC_STALL_S + 1)
    assert bridge.source is old and not old.stopped and bridge.mic_io.waiting == 0


def test_a_mic_that_stays_quiet_after_reopening_is_retried_less_often(qapp):
    from jarvis_books.ui import voice_bridge
    sources = [_Source() for _ in range(8)]
    bridge = _watched_bridge(list(sources))
    bridge.source, bridge._mic_seen = _Source(), 0.0
    t, reopen_times = 0.0, []
    while t < 200:
        t += voice_bridge.MIC_CHECK_S
        before = bridge.source
        bridge._check_mic(now=t)
        if bridge.source is not before:
            reopen_times.append(t)
            bridge._mic_seen = t  # _open_mic's own stamp, in this test's clock
    gaps = [b - a for a, b in zip(reopen_times, reopen_times[1:])]
    assert gaps == sorted(gaps) and gaps[-1] >= voice_bridge.MIC_STALL_MAX_S  # 10, 20, 40, 60, 60 s apart
    assert len(reopen_times) <= 6  # not one every 5 s (that would be 40)

    class Mic:
        def readAll(self):
            return _loud()
    bridge.aec, bridge.mic_io = None, Mic()
    bridge._on_mic()  # sound came back: a later stop is noticed quickly again
    assert bridge._mic_stall == voice_bridge.MIC_STALL_S


def test_a_slow_microphone_open_is_logged(qapp, monkeypatch, caplog):
    from jarvis_books.ui import voice_bridge
    bridge = _watched_bridge([_Source()])
    clock = iter([50.0, 53.5])
    monkeypatch.setattr(voice_bridge.time, "monotonic", lambda: next(clock))
    bridge.source, bridge._mic_broken = None, "No microphone found"
    with caplog.at_level("WARNING", logger="jarvis_books.ui.voice_bridge"):
        bridge._check_mic(now=10.0)
    assert "opening the microphone took 3.5 s" in caplog.text
