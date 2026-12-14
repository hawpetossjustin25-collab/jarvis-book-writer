import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from fakes import FakeGemini  # noqa: E402
from jarvis_books.studio import Studio  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def pump(app, until, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if until():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def window(qapp, tmp_path):
    from conftest import hardware
    from jarvis_books.ui.main_window import MainWindow
    studio = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
                    engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    studio.start(probe=False)
    book = studio.library.create_book("Glass City", "science fiction", "a city of glass")
    studio.library.set_outline(book.id, [{"number": 1, "title": "Shatter", "outline": "the first crack"},
                                         {"number": 2, "title": "Echo", "outline": "aftermath"}])
    studio.library.save_chapter_text(studio.library.get_chapter(book.id, 1).id, "The glass sang at dawn.")
    win = MainWindow(studio)
    win.show()
    pump(qapp, lambda: "Ready" in win.statusBar().currentMessage() or win.engine_view.toPlainText().strip())
    yield win, studio, book
    win.close()
    qapp.processEvents()
    win.deleteLater()
    studio.close()
    qapp.processEvents()


def test_tabs_and_library(window, qapp):
    win, studio, book = window
    assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == \
        ["Jarvis", "Chat", "Library", "Write", "Listen", "Settings", "War Room", "Publish",
         "Workshop", "Planner", "Research", "NEXUS", "Games", "InsanePrime", "Sports Betting", "AI Tutor",
         "2 a Million", "Zubzero Studio", "Tell Jarvis"]
    titles = sorted(win.book_list.item(i).text() for i in range(win.book_list.count()))
    assert len(titles) == 2 and any("Imagination" in t for t in titles)  # Jarvis keeps Justin's game's book
    rows = [win.book_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(win.book_list.count())]
    win.book_list.setCurrentRow(rows.index(book.id))
    qapp.processEvents()
    assert win.selected_book_id() == book.id
    assert "Glass City" in win.book_info.toPlainText() and "Shatter" in win.book_info.toPlainText()
    assert "Config v" in win.engine_view.toPlainText()


def test_nexus_tab_shows_live_records_and_keeps_updating(window, qapp):
    win, studio, _ = window
    view = win.nexus_tab.view
    assert pump(qapp, lambda: "Release Center" in view.toPlainText(), timeout=20)
    text = view.toPlainText()
    for heading in ("NEXUS API", "Search (OS1)", "Facts (OS2)", "Tools (OS3)", "Collective", "Self-improvement"):
        assert heading in text
    assert "Couldn't read" not in text
    studio.nexus.store.ensure("https://dash.example/")
    pump(qapp, lambda: not win.nexus_tab._busy.locked())
    assert win.nexus_tab.refresh()
    assert pump(qapp, lambda: "1 pages known" in view.toPlainText(), timeout=20)


def test_editor_autosaves_with_revision_history(window, qapp):
    win, studio, book = window
    win.write_book.setCurrentIndex(win.write_book.findData(book.id))
    win._load_chapters()
    assert win.editor.toPlainText() == "The glass sang at dawn."
    win.editor.setPlainText("The glass sang at dawn. Then it broke.")
    win._save_editor()
    ch = studio.library.get_chapter(book.id, 1)
    assert ch.text.endswith("Then it broke.")
    assert len(studio.library.revisions(ch.id)) >= 1  # the earlier version is kept


def test_chat_round_trip(window, qapp):
    win, studio, book = window
    win.chat_input.setText("hello jarvis")
    win._send_chat()
    assert pump(qapp, lambda: win.chat_send.isEnabled(), timeout=10)
    assert "hello jarvis" in win.chat_view.toPlainText()
    assert [m.role for m in studio.library.recent_messages("chat", 5)][-2:] == ["user", "assistant"]


def test_chat_reply_appears_while_it_is_being_written(window, qapp):
    win, studio, book = window
    shown = []
    real = studio.assistant.send

    def slow_send(text, on_tool=None, on_text=None):
        for part in ("Hel", "Hello the", "Hello there"):
            on_text(part)
        pump(qapp, lambda: False, timeout=0.3)
        shown.append(win.chat_view.toPlainText())
        return real(text, on_tool=on_tool)

    studio.assistant.send = slow_send
    win.chat_input.setText("stream please")
    win._send_chat()
    assert pump(qapp, lambda: win.chat_send.isEnabled(), timeout=10)
    page = win.chat_view.toPlainText()
    assert "Hello there" in shown[0] and "thinking" not in shown[0]  # the partial reply replaced "thinking"
    assert "Hello there" not in page and page.count("Jarvis:") == 1  # the final reply replaced the partial one
    assert "stream please" in page


def test_a_game_queue_note_reaches_jarvis_while_agent_s_has_the_chat(window, qapp):
    win, studio, book = window
    studio.tools._t_switch_assistant("agent_s")
    seen = []
    real = studio.assistant.send

    def send(text, on_tool=None, on_text=None, for_jarvis=False):
        seen.append(for_jarvis)
        return real(text, on_tool=on_tool, for_jarvis=for_jarvis)

    studio.assistant.send = send
    win._insaneprime_to_jarvis("(InsanePrime, game 'Zombie Mall': carry on with work item ab12cd34.)")
    assert pump(qapp, lambda: win.chat_send.isEnabled() and seen, timeout=10)
    assert seen == [True] and studio.tools._agent_s_job is None
    assert "Agent S:" not in win.chat_view.toPlainText()


def test_full_control_switch_in_settings(window, qapp):
    win, studio, book = window
    assert not win.full_control.isChecked() and studio.gate.decide("run_command") == "ask"
    win.full_control.setChecked(True)
    assert studio.settings()["full_control"] == "1" and studio.gate.decide("run_command") == "auto"
    studio.set_setting("full_control", "0")  # Jarvis turned it off: the box follows
    win._refresh_brain()
    assert not win.full_control.isChecked()


def test_listen_loads_unfinished_book(window, qapp):
    win, studio, book = window
    win.listen_book.setCurrentIndex(win.listen_book.findData(book.id))
    assert win.player.load(book.id) == 2  # heading + one passage of the only written chapter


def test_voice_session_is_built_from_live_model(window, qapp):
    win, studio, book = window
    from jarvis_books.llm.gemini import LIVE_URL, GeminiClient
    real = GeminiClient("test-key")  # the real client's interface, not a stand-in
    studio.client.live_url = real.live_url
    studio.client.live_headers = real.live_headers
    session = win._make_live_session()
    assert session.url == LIVE_URL and session.headers == {"x-goog-api-key": "test-key"}
    assert session.model == studio.engine.live_model()
    assert {d["name"] for d in session.tools} >= {"list_books", "read_chapter", "write_chapters"}


def test_closed_window_stops_timers_and_storage_access(qapp, tmp_path):
    from conftest import hardware
    from jarvis_books.ui.main_window import MainWindow
    studio = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
                    engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    studio.start(probe=False)
    win = MainWindow(studio)
    win.show()
    win.editor.setPlainText("unsaved")
    win.close()
    assert not win._refresh_timer.isActive() and not win._autosave.isActive()
    win.refresh_books()  # a late timer tick must not touch the closed database
    win._load_chapters()
    win._on_started(None)  # a late startup callback must not switch on the wake word (real mic on a laptop)
    assert win.voice.wake is None and not win.wake_box.isChecked()
    studio.close()
    win._refresh_cast()  # the delayed cast refresh can fire after storage closed (crashed Qt on Windows)
    win._update_cast_row("any", "Narrator")


def test_war_room_proposals_accept_and_undo_from_the_panel(window, qapp):
    win, studio, book = window
    assert win._war_book_id() == book.id and studio.war_tools.current_book_id == book.id
    p = studio.warroom.propose(book.id, "bible", "Glass oracle", "An oracle who hears the glass sing.",
                               target="character:Oracle")
    assert pump(qapp, lambda: win.war_props.count() == 1)
    assert "Jarvis's idea" in win.war_props.item(0).text()
    assert studio.library.list_bible(book.id, "character") == []
    win.war_props.setCurrentRow(0)
    assert "hears the glass sing" in win.war_detail.toPlainText()
    win._war_decide("accept")
    assert studio.library.list_bible(book.id, "character")[0].name == "Oracle"
    assert win.war_props.count() == 0  # filtered to "waiting for you"
    win.war_filter.setCurrentIndex(win.war_filter.findData(""))
    win.war_props.setCurrentRow(0)
    win._war_decide("undo")
    assert studio.library.list_bible(book.id, "character") == []
    assert studio.library.get_proposal(p.id).status == "undone"
    assert "accepted the idea" in win.war_view.toPlainText()


def test_war_room_briefing_and_recap_share_the_conversation(window, qapp):
    win, studio, book = window
    win._war_briefing()
    assert pump(qapp, lambda: win.war_state.text() == "Ready.")
    msgs = studio.library.recent_messages("warroom", 10, book_id=book.id)
    assert msgs and msgs[-1].role == "assistant"
    sid = studio.war_tools.war_session_id
    assert sid is not None
    win._war_end()
    assert pump(qapp, lambda: win.war_state.text() == "Session saved.")
    assert studio.library.get_war_session(sid).ended_at and win.war_recap.toPlainText().strip()
    assert studio.war_tools.war_session_id is None


def test_war_room_voice_uses_war_tools_and_shared_history(window, qapp):
    win, studio, book = window
    from jarvis_books.llm.gemini import GeminiClient
    real = GeminiClient("test-key")
    studio.client.live_url = real.live_url
    studio.client.live_headers = real.live_headers
    studio.library.add_message("warroom", "user", "Should the oracle be blind?", book.id)
    session = win._make_war_live_session()
    names = {d["name"] for d in session.tools}
    assert {"war_briefing", "find_gaps", "propose_idea", "decide_proposal"} <= names
    assert not names & {"update_story_bible", "change_outline"}
    assert "Glass City" in session.system and "Should the oracle be blind?" in session.system
    win._war_line = {"user": "make the oracle blind", "jarvis": "Pitched it."}
    win._on_war_transcript("turn", "")
    roles = [(m.role, m.text) for m in studio.library.recent_messages("warroom", 5, book_id=book.id)]
    assert roles[-2:] == [("user", "make the oracle blind"), ("assistant", "Pitched it.")]


def test_publish_tab_validates_and_lists_posts(window, qapp, monkeypatch):
    win, studio, book = window
    from PyQt6.QtWidgets import QMessageBox
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    assert "not connected" in win.pub_account.text() and win.pub_connect_btn.isEnabled()  # Studio route needs no client file
    assert win._parse_chapters("1-3, 5") == [1, 2, 3, 5]
    win.pub_book.setCurrentIndex(win.pub_book.findData(book.id))
    win._pub_post()
    assert warnings and "Connect" in warnings[-1]
    studio.library.add_post(book.id, "youtube", "Glass City", "unlisted", [1], {})
    win._pub_refresh_posts()
    assert win.pub_posts.count() == 1 and "unlisted" in win.pub_posts.item(0).text()


class _FakeLive:
    def __init__(self):
        self.sent = []

    def send_audio(self, pcm):
        self.sent.append(pcm)


def test_voice_bridge_drops_the_rest_of_an_answer_after_barge_in(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    bridge._queue_audio(b"\x01\x00" * 100)
    assert bridge._turn_open and bridge._is_playing()
    bridge._barge_in()
    assert not bridge._out and bridge._drop_turn
    bridge._queue_audio(b"\x01\x00" * 100)  # the old answer keeps streaming in: ignored
    assert not bridge._out
    bridge._on_session_state("listening")  # Gemini ended that turn
    bridge._queue_audio(b"\x02\x00" * 10)  # the new answer plays
    assert bytes(bridge._out) == b"\x02\x00" * 10


def test_both_jarvis_voices_follow_the_auto_mute_setting(window):
    win, studio, _ = window
    assert win.voice.auto_mute and win.war_voice.auto_mute
    win.auto_mute_box.setChecked(False)
    assert not win.voice.auto_mute and not win.war_voice.auto_mute
    assert studio.settings()["auto_mute"] == "0"


def test_approval_card_shows_everywhere_and_the_yes_button_runs_the_action(qapp, tmp_path):
    from conftest import hardware
    from jarvis_books.ui.main_window import MainWindow
    studio = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
                    engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    studio.start(probe=False)
    win = MainWindow(studio)
    try:
        lib = studio.library
        b = lib.create_book("Glass City", "mystery", "x")
        lib.set_outline(b.id, [{"number": 1, "title": "Shards", "outline": "x"}])
        asked = studio.tools.call("change_outline", {"book": "Glass", "chapter": 1, "title": "Bells"}, source="voice")
        qapp.processEvents()
        assert asked["needs_approval"] and len(win.approval_bars) == 3
        assert all(bar.request_id == asked["request_id"] for bar in win.approval_bars)
        win._hear_voice("user", " yes")  # Jarvis hasn't finished asking yet
        assert lib.get_chapter(b.id, 1).title == "Shards"
        win._hear_voice("turn", "")
        win._hear_voice("user", " yes please")
        qapp.processEvents()
        assert lib.get_chapter(b.id, 1).title == "Bells"
        assert all(bar.request_id is None for bar in win.approval_bars)
        studio.tools.call("change_outline", {"book": "Glass", "chapter": 1, "title": "Towers"})
        qapp.processEvents()
        win.approval_bars[1].yes_btn.click()
        qapp.processEvents()
        assert lib.get_chapter(b.id, 1).title == "Towers"
        assert win.perm_list.count() == 2 and win.perm_list.item(0).text().startswith("Yes")
    finally:
        win.close()


def test_jarvis_controls_the_window_from_a_worker_thread(window, qapp):
    import threading
    win, studio, _book = window
    results = {}

    def jarvis():
        results["tab"] = studio.tools.call("open_tab", {"tab": "war room"}, source="voice")
        results["mute"] = studio.tools.call("app_action", {"action": "mute_mic"}, source="voice")
        results["status"] = studio.tools.call("app_status", {}, source="voice")
    t = threading.Thread(target=jarvis)
    t.start()
    while t.is_alive():
        qapp.processEvents()
    assert results["tab"]["ok"] and win.tabs.tabText(win.tabs.currentIndex()) == "War Room"
    assert win.mute_box.isChecked() and win.war_mute.isChecked()
    assert results["status"]["tab"] == "War Room" and results["status"]["mic_muted"]

    asked = studio.tools.call("change_setting", {"key": "auto_mute", "value": "off"})
    qapp.processEvents()
    assert asked["needs_approval"] and win.auto_mute_box.isChecked()
    win.approval_bars[0].yes_btn.click()
    qapp.processEvents()
    assert not win.auto_mute_box.isChecked() and not win.voice.auto_mute and not win.war_voice.auto_mute
    assert studio.settings()["auto_mute"] == "0"
    studio.tools.call("undo_last_change")
    studio.gate.answer(True)
    qapp.processEvents()
    assert win.auto_mute_box.isChecked() and studio.settings()["auto_mute"] == "1"


def test_listen_tab_cast_table_changes_a_voice(window, qapp):
    win, studio, book = window
    win.listen_book.setCurrentIndex(win.listen_book.findData(book.id))
    win._refresh_cast()
    assert win.cast_table.rowCount() == 1 and win.cast_table.item(0, 0).text() == "Narrator"
    studio.library.upsert_cast_member(book.id, "Mara", gender="female", age="child", voice="Leda",
                                      edge_voice="en-US-AnaNeural")
    win._refresh_cast()
    assert win.cast_table.rowCount() == 2
    assert win.cast_table.cellWidget(1, 1).currentText() == "Girl"
    voice_box = win.cast_table.cellWidget(1, 2)
    voice_box.setCurrentIndex(voice_box.findData("Kore"))
    assert pump(qapp, lambda: studio.library.get_cast_member(book.id, "Mara")["voice"] == "Kore")
    mara = studio.library.get_cast_member(book.id, "Mara")
    assert mara["locked"] and mara["age"] == "child"
    # the row is updated in place: the combo box that sent the change is never deleted under its own signal
    assert win.cast_table.cellWidget(1, 2) is voice_box and voice_box.currentData() == "Kore"
    assert win.cast_table.item(1, 0).text() == "Mara (your pick)"
    who_box = win.cast_table.cellWidget(1, 1)
    who_box.setCurrentIndex(who_box.findText("Teen girl"))
    assert pump(qapp, lambda: studio.library.get_cast_member(book.id, "Mara")["age"] == "teen")
    assert win.cast_table.cellWidget(1, 1) is who_box and who_box.currentText() == "Teen girl"
    assert win.cast_table.cellWidget(1, 2) is voice_box


class _MicSession:
    def __init__(self):
        self.sent = []

    def send_audio(self, pcm):
        self.sent.append(pcm)


def _frames(level: int, ms: int) -> bytes:
    import array
    return array.array("h", [level, -level] * (16 * ms // 2)).tobytes()


def test_audiobook_holds_the_mic_and_talking_over_it_pauses_it(qapp):
    from jarvis_books.ui.voice_bridge import VoiceBridge
    bridge = VoiceBridge(lambda **kw: None)
    bridge.session = session = _MicSession()
    playing = [True]
    bridge.external_playing = lambda: playing[0]
    paused = []
    bridge.external_barge.connect(lambda: paused.append(True))
    for i in range(50):  # a second of the audiobook leaking into the mic: Gemini hears none of it
        bridge._route_mic(_frames(900, 20), i * 0.02)
    assert not session.sent and not paused
    for i in range(50, 100):  # the author talks over it
        bridge._route_mic(_frames(9000, 20), i * 0.02)
    assert paused and session.sent  # the audiobook pauses and what they said goes to Jarvis
    playing[0] = False
    bridge._route_mic(_frames(900, 20), 3.0)
    bridge._route_mic(_frames(900, 20), 3.5)
    sent = len(session.sent)
    bridge._route_mic(_frames(900, 20), 3.6)
    assert len(session.sent) > sent  # after the audiobook stops the mic is open again


@pytest.mark.skipif(sys.platform == "win32", reason="Qt's offscreen Windows media backend hangs in this test on slow hardware; the speed step logic is covered in test_permissions")
def test_listen_tab_faster_and_slower_buttons(window):
    win, studio, _ = window
    win.speed.setCurrentIndex(win.speed.findData(1.0))
    win.faster_btn.click()
    assert studio.settings()["narration_speed"] == "1.1"
    assert abs(win.player.speed - 1.1) < 1e-6
    win.slower_btn.click()
    win.slower_btn.click()
    assert studio.settings()["narration_speed"] == "0.9"
    win._show_setting("narration_speed", "2.5")  # Jarvis changed it
    assert win.speed.currentData() == 2.5 and studio.settings()["narration_speed"] == "2.5"


class _QuietMedia:
    """Stands in for QMediaPlayer so the test never asks the OS to decode a fake file."""

    def __init__(self, real):
        self.real = real

    def setSource(self, url):
        pass

    def play(self):
        pass

    def __getattr__(self, name):
        return getattr(self.real, name)


class _Bridge:
    def __init__(self):
        self.active, self.sent = True, []

    def send_text(self, text):
        self.sent.append(text)


@pytest.mark.skipif(sys.platform == "win32", reason="Qt's offscreen Windows media backend fails fast in this test on slow hardware; playback logic is covered by test_play_reports_playing_only_with_audio_ready")
def test_jarvis_is_told_the_truth_about_playback(window, qapp, monkeypatch):
    win, studio, book = window
    empty = studio.library.create_book("Blank", "fantasy", "nothing yet")
    result = win._audio_do("play", {"book_id": empty.id, "chapter": 1})
    assert result["ok"] is False and result["playing"] is False and "no written chapters" in result["error"]

    monkeypatch.setattr(win.player.narrator, "cached_path", lambda seg: None)
    monkeypatch.setattr(win.player, "_fetch", lambda i: None)
    result = win._audio_do("play", {"book_id": book.id, "chapter": 2})
    assert result["ok"] and result["playing"] is False and result["recording"] is True
    assert result["chapter"] == 1 and "isn't written yet" in result["note"]

    bridge = _Bridge()
    monkeypatch.setattr(win, "voice", bridge)
    win.player._failed.emit(win.player.index, "Could not record audio: quota")
    pump(qapp, lambda: bridge.sent)
    assert not win.player.playing and not win.player._waiting
    assert "not playing" in bridge.sent[0] and "quota" in bridge.sent[0]
    assert "quota" in win.now_playing.text()


def test_play_reports_playing_only_with_audio_ready(window, qapp, monkeypatch, tmp_path):
    win, studio, book = window
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    monkeypatch.setattr(win.player.narrator, "cached_path", lambda seg: clip)
    monkeypatch.setattr(win.player, "player", _QuietMedia(win.player.player))
    monkeypatch.setattr(win.player, "_fetch", lambda i: None)
    result = win._audio_do("play", {"book_id": book.id, "chapter": 1})
    assert result == {"ok": True, "chapter": 1, "playing": True}
    assert win._audio_do("stop", {}) == {"ok": True, "action": "stop"}


def test_voice_samples_pause_the_book_and_recasts_record_ahead(window, qapp, monkeypatch, tmp_path):
    win, studio, book = window
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    fetched = []
    monkeypatch.setattr(win.player.narrator, "cached_path", lambda seg: clip)
    monkeypatch.setattr(win.player, "player", _QuietMedia(win.player.player))
    monkeypatch.setattr(win.player, "_fetch", fetched.append)
    assert win._audio_do("recast", {"book_id": book.id}) == {"ok": True, "recording_ahead": False}
    win._audio_do("play", {"book_id": book.id, "chapter": 1})
    fetched.clear()
    assert win._audio_do("recast", {"book_id": book.id})["recording_ahead"] is True
    assert fetched == list(range(win.player.index + 1, min(len(win.player.segments), win.player.index + 4)))
    assert win._audio_do("recast", {"book_id": "another book"})["recording_ahead"] is False
    result = win._audio_do("preview", {"path": str(clip)})
    assert result["ok"] and result["playing_sample"] and not win.player.playing and win.player._sample
    win.player.play()
    assert win.player.playing and not win.player._sample


def test_brain_settings_switch_and_switch_notice(window, qapp):
    win, studio, book = window
    assert "LFM3" in win.brain_state.text() and not win.brain_download.isHidden()  # tests use an offline Ollama
    win.brain_choice.setCurrentIndex(win.brain_choice.findData("local"))
    assert studio.settings()["brain"] == "local"
    win.brain_auto.setChecked(False)
    assert studio.settings()["brain_auto"] == "0"
    studio.tools.call("switch_brain", {"use": "gemini", "automatic": "on"})
    win._refresh_settings()
    assert win.brain_choice.currentData() == "gemini" and win.brain_auto.isChecked()
    win._on_brain_switch("local", "gemini", "Gemini: quota used up")
    assert "switched to LFM3" in win.statusBar().currentMessage()
    assert "switched to LFM3" in win.chat_view.toPlainText()
    win._on_brain_switch("gemini", "local", "back")
    assert "working again" in win.statusBar().currentMessage()


def test_speed_waits_for_audio_then_applies(window, tmp_path):
    win, studio, _ = window
    player = win.player
    player.set_speed(1.5)
    assert player.speed == 1.5  # nothing loaded: Qt's rate isn't touched
    wav = tmp_path / "a.wav"
    from jarvis_books.llm.gemini import pcm_to_wav
    wav.write_bytes(pcm_to_wav(b"\x00\x00" * 2400))
    player._set_source(wav)
    assert abs(player.player.playbackRate() - 1.5) < 1e-6
    player.set_speed(2.0)
    assert abs(player.player.playbackRate() - 2.0) < 1e-6
    player.player.setSource(__import__("PyQt6.QtCore", fromlist=["QUrl"]).QUrl())


def _gemini_answers(studio, data):
    import json
    from fakes import body
    studio.engine.client.responder = lambda model, payload: body(json.dumps(data))


# ---- Workshop -------------------------------------------------------------------------------------------
def _project(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "hello.py").write_text("print('hello')\n")
    (proj / "test_hello.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    return proj


def test_workshop_opens_edits_saves_with_backup_and_undo(window, qapp, tmp_path):
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    assert ws.open_folder(str(proj)) and ws.open_file(str(proj / "hello.py"))
    assert ws.editor.toPlainText() == "print('hello')\n" and not ws.save_btn.isEnabled()
    ws.editor.setPlainText("print('bye')\n")
    assert ws.dirty and ws.save_btn.isEnabled() and ws.file_label.text().startswith("●")
    assert not ws.open_file(str(proj / "test_hello.py"))  # unsaved edits block switching files
    assert ws.save() and (proj / "hello.py").read_text() == "print('bye')\n" and not ws.dirty
    studio.tools.run("undo_last_change")
    assert (proj / "hello.py").read_text() == "print('hello')\n"
    (proj / ".env").write_text("KEY=1")
    assert not ws.open_file(str(proj / ".env")) and "passwords" in ws.status.text()


def test_workshop_treats_crlf_files_as_unchanged(window, qapp, tmp_path):
    """Windows text files carry \r\n; Qt shows \n — that must not read as unsaved edits."""
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    (proj / "crlf.py").write_bytes(b"print('hi')\r\n")
    assert ws.open_file(str(proj / "crlf.py"))
    assert not ws.dirty and not ws.save_btn.isEnabled()
    studio.tools.run("write_file", {"path": str(proj / "crlf.py"), "content": "print('new')\n"})
    assert pump(qapp, lambda: ws.editor.toPlainText() == "print('new')\n", timeout=15)


def test_workshop_reloads_a_file_jarvis_changed(window, qapp, tmp_path):
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    ws.open_file(str(proj / "hello.py"))
    studio.tools.run("write_file", {"path": str(proj / "hello.py"), "content": "print('from jarvis')\n"})
    assert pump(qapp, lambda: ws.editor.toPlainText() == "print('from jarvis')\n", timeout=15)


def test_workshop_reloads_a_rewrite_that_kept_the_same_file_time(window, qapp, tmp_path):
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    target = proj / "hello.py"
    ws.open_file(str(target))
    ws.watcher.removePaths(ws.watcher.files())  # like Windows after a replace: only the poll is left
    before = target.stat().st_mtime_ns
    tmp = proj / "hello.py.new"
    tmp.write_text("print('same tick')\n")
    os.replace(tmp, target)
    os.utime(target, ns=(before, before))  # Windows' coarse clock can give the new file the old time
    assert pump(qapp, lambda: ws.editor.toPlainText() == "print('same tick')\n", timeout=5)
    assert "reloaded" in ws.status.text()


def test_workshop_runs_files_commands_and_tests(window, qapp, tmp_path):
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    ws.open_folder(str(proj))
    ws.open_file(str(proj / "hello.py"))
    results = []
    ws.command_finished.connect(results.append)
    ws.run_file()
    assert pump(qapp, lambda: results, timeout=20)
    assert results[-1]["ok"] and "hello" in ws.output.toPlainText()
    ws.run_tests()
    assert pump(qapp, lambda: len(results) == 2, timeout=60)
    assert results[-1]["ok"] and "1 passed" in results[-1]["output"]
    ws.run_command("python3 -c \"import sys; sys.exit(4)\"" if sys.platform != "win32" else "exit 4")
    assert pump(qapp, lambda: len(results) == 3, timeout=20)
    assert results[-1]["exit_code"] == 4 and "failed: exit code 4" in ws.output.toPlainText()


@pytest.mark.skipif(sys.platform == "win32", reason="bash command")
def test_workshop_stop_button_ends_a_long_command(window, qapp, tmp_path):
    win, studio, _ = window
    ws = win.workshop
    results = []
    ws.command_finished.connect(results.append)
    ws.run_command("sleep 30")
    assert ws.stop_btn.isEnabled() and not ws.run_command("echo second")  # one command at a time
    ws.stop()
    assert pump(qapp, lambda: results, timeout=10) and results[0]["stopped"] == "cancelled"


def test_jarvis_proposes_code_as_a_diff_to_apply_or_discard(window, qapp, tmp_path):
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    ws.open_file(str(proj / "hello.py"))
    _gemini_answers(studio, {"summary": "Greets by name.", "content": "name = 'Justin'\nprint('hello', name)\n"})
    ws.ask_edit.setText("greet me by name")
    assert ws.ask_jarvis()
    assert pump(qapp, lambda: ws.pending is not None, timeout=30)
    assert "Greets by name." in ws.change_label.text() and "+print('hello', name)" in ws.change_view.toPlainText()
    assert (proj / "hello.py").read_text() == "print('hello')\n"  # nothing changes before Apply
    assert ws.apply_change(), ws.status.text()
    assert (proj / "hello.py").read_text() == "name = 'Justin'\nprint('hello', name)\n"
    _gemini_answers(studio, {"summary": "x", "content": "```python\nprint(1)\n```"})
    ws.ask_jarvis()
    assert pump(qapp, lambda: ws.pending is not None, timeout=30)
    assert ws.pending["new"] == "print(1)"
    ws.discard_change()
    assert ws.pending is None and ws.change_box.isHidden() and "Justin" in (proj / "hello.py").read_text()


def test_workshop_code_needs_gemini_not_lfm3(window, qapp, tmp_path, monkeypatch):
    win, studio, _ = window
    ws, proj = win.workshop, _project(tmp_path)
    ws.open_file(str(proj / "hello.py"))
    monkeypatch.setattr(studio.engine, "_config", None)
    ws.ask_edit.setText("anything")
    assert not ws.ask_jarvis() and "needs Gemini" in ws.status.text()


def test_api_keys_are_saved_in_settings_and_never_shown(window, qapp):
    win, studio, _ = window
    win.api_name_edit.setText("openweather")
    win.api_value_edit.setText("SECRET-abcdef")
    win._save_api_key()
    assert studio.api_keys.names() == ["openweather"] and win.api_value_edit.text() == ""
    assert "openweather" in win.api_keys_label.text() and "SECRET" not in win.api_keys_label.text()
    win.api_name_edit.setText("openweather")
    win._remove_api_key()
    assert studio.api_keys.names() == [] and "No API keys" in win.api_keys_label.text()


def test_planner_tab_adds_items_reminders_and_a_writing_schedule(window, qapp):
    from PyQt6.QtCore import QDate, Qt
    win, studio, book = window
    tab = win.planner_tab
    tomorrow = QDate.currentDate().addDays(1)
    tab.calendar.setSelectedDate(tomorrow)
    tab.item_title.setText("Edit chapter 2")
    tab.item_remind.setChecked(True)
    tab._add_item()
    assert "Edit chapter 2" in tab.items.item(0).text() and "9:00 AM" in tab.items.item(0).text()
    assert any("Edit chapter 2" in tab.reminders.item(i).text() for i in range(tab.reminders.count()))
    tab.items.item(0).setCheckState(Qt.CheckState.Checked)
    pump(qapp, lambda: studio.planner.items(start=0, end=None)[0].done)
    assert studio.planner.reminders() == []  # done tasks don't ring
    tab.rem_text.setText("Stretch")
    tab._add_reminder()
    assert "Reminder set for" in tab.status.text() and studio.planner.reminders()[0].text == "Stretch"
    tab.sched_book.setCurrentIndex(tab.sched_book.findData(book.id))
    tab._make_schedule()
    assert "Planned 2 writing sessions" in tab.status.text()
    assert "planner" in [win.tabs.tabText(i).lower() for i in range(win.tabs.count())]


def test_a_due_reminder_rings_the_alarm_until_snoozed_or_stopped(window, qapp):
    import time as _time
    win, studio, _ = window
    told = []
    win.alarms.tell_jarvis = told.append
    studio.planner.add_reminder("Send the draft", _time.time())
    studio.planner.fire_due()
    assert pump(qapp, lambda: win.alarms.dialogs)
    rid, dlg = next(iter(win.alarms.dialogs.items()))
    assert dlg.isVisible() and dlg.text.text() == "Send the draft" and win.alarms.sound_on
    assert "Send the draft" in told[0] and win.alarms.notified == ["Reminder: Send the draft"]
    dlg.snooze_btn.click()
    assert pump(qapp, lambda: not win.alarms.dialogs) and not win.alarms.sound_on
    assert studio.planner.get_reminder(rid).status == "pending"
    studio.planner.update_reminder(rid, due_at=_time.time())
    studio.planner.fire_due()
    assert pump(qapp, lambda: win.alarms.dialogs)
    win.alarms.dialogs[rid].stop_btn.click()
    assert pump(qapp, lambda: not win.alarms.dialogs)
    assert studio.planner.get_reminder(rid).status == "done" and not win.alarms.sound_on
    studio.planner.add_reminder("Quiet one", _time.time(), alarm=False)
    studio.planner.fire_due()
    assert pump(qapp, lambda: win.alarms.dialogs) and not win.alarms.sound_on
    assert studio.tools.call("stop_alarm")["stopped"] == [{"text": "Quiet one"}]
    assert pump(qapp, lambda: not win.alarms.dialogs)


def test_alarm_sound_file_is_a_real_wav(tmp_path):
    import wave
    from jarvis_books.ui.planner import make_alarm_sound
    path = make_alarm_sound(tmp_path / "alarm.wav")
    with wave.open(str(path)) as w:
        assert w.getframerate() == 22050 and 1.5 < w.getnframes() / w.getframerate() < 3


def test_chat_links_are_clickable(window, qapp):
    win, studio, book = window
    win._chat_append("Jarvis", "See https://liveauctions.govease.com/ and [Maricopa](https://treasurer.maricopa.gov).")
    page = win.chat_view.toHtml()
    assert 'href="https://liveauctions.govease.com/"' in page and 'href="https://treasurer.maricopa.gov"' in page
    assert win.chat_view.openExternalLinks() and win.voice_log.openExternalLinks() and win.war_view.openExternalLinks()


def test_closing_hides_the_window_at_once_and_stops_the_freeze_watchdog(qapp, tmp_path):
    from conftest import hardware
    from jarvis_books.ui.main_window import MainWindow
    from jarvis_books.watchdog import FreezeWatchdog
    studio = Studio(home=tmp_path / "home", mirror=tmp_path / "mirror", client=FakeGemini(),
                    engine_kwargs={"hardware_probe": hardware, "sleep": lambda s: None})
    studio.start(probe=False)
    fired = []
    dog = FreezeWatchdog(lambda: fired.append(1), dump_after_s=0, restart_after_s=0)
    win = MainWindow(studio, watchdog=dog)
    win.show()
    qapp.processEvents()
    seen = {}
    real_close = studio.close

    def close():
        seen["visible"] = win.isVisible()
        real_close()
    studio.close = close
    win.close()
    qapp.processEvents()
    assert seen == {"visible": False}
    assert dog.check() is None and not fired


def test_game_tab_shows_the_money_meter_and_moves_time(window, qapp):
    win, studio, _ = window
    tab = win.game_tab
    assert "games" in [win.tabs.tabText(i).lower() for i in range(win.tabs.count())]
    assert "Cash $8,000" in tab.meter.text() and "Net worth $8,000" in tab.meter.text()
    before = studio.game.state["today"]
    tab._advance(7)
    assert studio.game.state["today"] > before and "Moved to" in tab.status.text()
    tab._to_sale()
    assert "(TODAY)" in tab.sale.toHtml() and "136 Pryor Street SW" in tab.sale.toHtml()
    studio.tools.run("game_start_company", {"name": "Peach Flip", "industry": "renovation crew"})
    pump(qapp, lambda: (tab.refresh(), "Peach Flip, LLC" in tab.owned.toHtml())[1])
    assert "Cash $7,840" in tab.meter.text()
    assert "$8,000 adds left in" in tab.when.text() and ": 5 of 5" in tab.when.text()
    tab._add_cash()
    assert "Cash $15,840" in tab.meter.text() and ": 4 of 5" in tab.when.text() and "4 add(s) left" in tab.status.text()



def test_game_news_is_announced_and_the_tab_runs_an_auction(window, qapp):
    win, studio, _ = window
    tab = win.game_tab
    heard = []
    tab.announce = lambda text, call: heard.append((text, call["kind"]))
    studio.game._call("offer", "A young couple", "Offers $150,000 for 12 Lee St SW.", property_id="P1", amount=1)
    studio.game.save()
    tab.refresh()
    assert heard == [("A young couple: Offers $150,000 for 12 Lee St SW.", "offer")]
    tab.refresh()
    assert len(heard) == 1  # each call is announced once
    tab._to_sale()
    parcel = studio.game.tax_sale()["parcels"][1]
    tab.parcel.setText(parcel["id"])
    tab._open_bidding()
    assert studio.game.state["auction"] and "Bidding opens" in tab.status.text()
    tab.bid_box.setValue(7900)
    tab._bid()
    assert "SOLD to you" in tab.status.text() or studio.game.state["auction"]["high"] > 7900
    if studio.game.state.get("auction"):
        tab._pass()
    assert studio.game.state["auction"] is None


def test_settings_connects_a_telegram_bot(window, qapp):
    from test_telegram import KEY, FakeTelegram

    win, studio, book = window
    api = FakeTelegram()
    studio.telegram.api_factory = lambda k: api
    win._refresh_telegram()
    assert "BotFather" in win.telegram_state.text()
    win.telegram_edit.setText("not a key")
    from unittest import mock
    with mock.patch("jarvis_books.ui.main_window.QMessageBox.warning") as warned:
        win._save_telegram_key()
    assert warned.called and not studio.telegram.status()["key_saved"]
    win.telegram_edit.setText(KEY)
    win._save_telegram_key()
    assert win.telegram_edit.text() == ""
    pump(qapp, lambda: api.drained.is_set() and (win._refresh_telegram() or "this code" in win.telegram_state.text()))
    code = studio.telegram.status()["pair_code"]
    assert code in win.telegram_state.text() and "@jarvis_test_bot" in win.telegram_state.text()
    assert KEY not in win.telegram_state.text()


def test_settings_adds_tests_and_removes_extra_keys(window, qapp):
    win, studio, book = window
    from test_keypool import Net, Resp
    net = Net()
    studio.keypool.session = net
    secret = "sk-or-" + "q" * 40
    net.models[secret] = Resp(200, {"data": [{"id": "google/gemma-4-31b-it:free"}]})
    net.key_info[secret] = {"free_model_daily_requests": {"used": 1, "limit": 1000, "remaining": 999}}
    win.extra_service.setCurrentIndex(win.extra_service.findData("openrouter"))
    win.extra_key.setText(secret)
    win._add_extra_key()
    assert win.extra_key.text() == "" and win.extra_list.count() == 1
    row = win.extra_list.item(0).text()
    assert "OpenRouter" in row and "gemma-4-31b-it:free" in row and "999 left today" in row and secret not in row
    assert "Extra keys: 1 of 1 keys ready" in win.brain_state.text()
    win.extra_list.setCurrentRow(0)
    win._remove_extra_key()
    assert win.extra_list.count() == 0 and studio.keypool.entries() == []


def test_the_insaneprime_tab_is_in_the_window_and_jarvis_can_open_it(window, qapp):
    win, studio, _ = window
    names = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert "InsanePrime" in names
    assert win.insaneprime_tab.hub is studio.insaneprime is studio.tools.insaneprime
    assert win._app_do("tab", {"tab": "insaneprime"})["ok"]
    assert win.tabs.tabText(win.tabs.currentIndex()) == "InsanePrime"


def test_games_tab_has_atlanta_the_matter_compiler_and_game_tests(window, qapp):
    win, studio, _ = window
    games = win.games_tab
    assert [games.pages.tabText(i) for i in range(games.pages.count())] == [
        "Atlanta Real Estate", "Matter Compiler", "Game Tests"]
    assert games.atlanta is win.game_tab
    assert win._app_do("tab", {"tab": "game"}).get("error") is None  # the old name still opens it
    assert win.tabs.tabText(win.tabs.currentIndex()) == "Games"
    games.pages.setCurrentWidget(games.matter)
    m = games.matter
    assert "Press Start" in m.when.text()
    assert m.start()
    assert pump(qapp, lambda: studio.matter.started and "Day 0" in m.when.text(), timeout=10)
    assert "people have compilers" in m.header.text()
    m.views.setCurrentWidget(m.pages["regions"])
    m.refresh()
    assert "India" in m.pages["regions"].toHtml()
    shown = m.pages["regions"].toHtml()
    m.refresh()
    assert m.pages["regions"].toHtml() == shown  # unchanged: not redrawn
    m.views.setCurrentWidget(m.pages["collective"])
    m.refresh()
    assert "starts its first project" in m.pages["collective"].toPlainText()
    games.pages.setCurrentWidget(games.tests)
    t = games.tests
    assert t.run("economy")
    assert not t.run("economy")  # one run at a time
    assert pump(qapp, lambda: "Everything passed" in t.status.text(), timeout=30)
    assert "PASSED" in t.header.text() or "passed" in t.header.text().lower()


def test_the_categories_wrap_onto_rows_and_every_one_stays_on_screen(window, qapp):
    win, _, _ = window
    bar = win.categories
    assert not win.tabs.tabBar().isVisible()  # Qt's one-line bar is replaced by the wrapping one
    assert [b.text() for b in bar.buttons] == [win.tabs.tabText(i) for i in range(win.tabs.count())]
    for width in (1280, 900):
        win.resize(width, 820)
        qapp.processEvents()
        assert bar.rows() >= 2
        assert all(b.isVisible() and b.geometry().right() <= bar.width() for b in bar.buttons)
        assert bar.height() >= bar.heightForWidth(bar.width()) - 1  # the bar grew to fit its rows
        assert win.tabs.geometry().top() >= bar.geometry().bottom()  # the pages start below the last row
    narrow = bar.rows()
    win.resize(2400, 820)
    qapp.processEvents()
    assert bar.rows() == 2 <= narrow  # a wide screen still gets the two rows, split evenly
    first = [b for b in bar.buttons if b.y() == bar.buttons[0].y()]
    assert len(first) == -(-len(bar.buttons) // 2) and bar.buttons[len(first)].x() == bar.buttons[0].x()
    bar.buttons[[b.text() for b in bar.buttons].index("AI Tutor")].click()
    assert win.tabs.currentWidget() is win.tutor_tab
    assert win._app_do("tab", {"tab": "research"})["ok"]  # Jarvis switching tabs moves the bar's choice too
    assert bar.buttons[win.tabs.currentIndex()].isChecked() and bar.buttons[win.tabs.currentIndex()].text() == "Research"
    assert sum(b.isChecked() for b in bar.buttons) == 1


def test_the_ai_tutor_tab_researches_teaches_quizzes_and_answers(window, qapp):
    from jarvis_books.llm.models import LLMResponse
    from jarvis_books.ui.tutor import TutorTab
    win, studio, _ = window
    assert win._app_do("tab", {"tab": "ai tutor"})["ok"] and win.tabs.currentWidget() is win.tutor_tab
    answers = {"tutor course plan": [{"title": "Fractions", "lessons": [
        {"title": "Parts of a whole", "goal": "read 3/4"}, {"title": "Equal parts", "goal": "1/2 = 2/4"},
        {"title": "Adding", "goal": "add 1/4 + 1/4"}]}],
        "tutor lesson": [{"explanation": "A fraction is a part of a whole.", "examples": ["3/4 of a pizza"],
                          "sources": [1], "questions": [{"prompt": "Bottom number?", "answer": "denominator",
                                                         "explain": "It counts the parts."}]}],
        "tutor question": [{"answer": "Cut it into 8 equal slices.", "sources": [1]}]}

    class Brain:
        def generate(self, req):
            return LLMResponse(text="", model="fake", data=answers[req.purpose].pop(0))

    class Web:
        def research(self, question, pages=4, max_chars=0):
            n = len(question)
            return {"sources": [{"title": f"Page about {question}", "url": f"https://example.com/{n}",
                                 "text": "a fraction is a part of a whole"}]}

    studio.tutor.brain, studio.tutor.web = Brain(), Web()
    asked = []
    def run(fn, ok, failed):  # what run_async does, on this thread
        try:
            result = fn()
        except Exception as exc:
            return failed(str(exc))
        ok(result)

    tab = TutorTab(studio, run=run, confirm=lambda text: asked.append(text) or True)
    assert not tab.teach_btn.isEnabled() and not tab.ask_btn.isEnabled()
    tab.subject.setText("fractions")
    tab.start_btn.click()
    assert "Course 'Fractions' is ready with 3 lessons. Planned from 1 source(s)." in tab.status.text()
    assert tab.lesson_list.count() == 3 and tab.lesson_list.currentItem().text().startswith("○ 1.")
    assert "Not taught yet" in tab.lesson_view.toPlainText() and tab.teach_btn.isEnabled()
    tab.teach_btn.click()
    view = tab.lesson_view.toHtml()
    assert "A fraction is a part of a whole." in view and "https://example.com/" in view and "Sources" in view
    assert tab.quiz.count() == 1 and tab.lesson_list.currentItem().text().startswith("◐ 1.")
    tab.answer.setText("Denominator")
    tab.check_btn.click()
    assert tab.feedback.text().startswith("Right!") and "Lesson mastered" in tab.status.text()
    assert tab.lesson_list.item(0).text().startswith("● 1.") and tab.lesson_list.currentItem().text().startswith("● 1.")
    assert "1/3 mastered" in tab.course_list.currentItem().text()
    tab.question.setText("how do I cut a pizza into eighths?")
    tab.look_up.setChecked(True)
    tab.ask_btn.click()
    reply = tab.reply.toPlainText()
    assert "Cut it into 8 equal slices." in reply and "Looked up 'how do I cut a pizza into eighths?': 1 new" in reply
    assert "Page about how do I cut a pizza" in reply
    answers["tutor lesson"].append({"explanation": "", "questions": []})
    tab.lesson_list.setCurrentRow(1)
    tab.teach_btn.click()
    assert "That didn't work" in tab.status.text() and tab.start_btn.isEnabled()
    tab.delete_btn.click()
    assert asked and "Fractions" in asked[0] and tab.course_list.count() == 0 and studio.tutor.store.courses() == []
    tab.deleteLater()


def test_jarvis_can_run_the_tutor_with_tools(window, qapp):
    from jarvis_books.assistant.permissions import NEEDS_YES, TOOL_LEVELS
    from jarvis_books.assistant.tutor_tools import TUTOR_TOOLS
    win, studio, _ = window
    assert set(TUTOR_TOOLS) <= set(TOOL_LEVELS)
    assert {TOOL_LEVELS["tutor_delete"], TOOL_LEVELS["tutor_reteach"]} <= set(NEEDS_YES)
    # only the two that erase saved work wait for a yes
    assert all(TOOL_LEVELS[t] not in NEEDS_YES for t in TUTOR_TOOLS if t not in ("tutor_delete", "tutor_reteach"))
    assert studio.tools.tutor is studio.tutor is studio.war_tools.tutor
    offered = [d["name"] for d in studio.tools.select("teach me a lesson about fractions")]
    assert {"tutor_start", "tutor_lesson", "tutor_answer"} <= set(offered)
    assert studio.tools.call("tutor_courses", {}) == {"courses": []}
    assert studio.tools.call("open_tab", {"tab": "ai tutor"}).get("error") is None


def test_the_tutor_page_talks_to_jarvis_who_teaches_by_voice(window, qapp):
    from jarvis_books.llm.gemini import GeminiClient
    win, studio, _ = window
    real = GeminiClient("test-key")
    studio.client.live_url, studio.client.live_headers = real.live_url, real.live_headers
    store, tab = studio.tutor.store, win.tutor_tab

    class Session:
        def stop(self):
            pass
    started = []

    def start():
        started.append(win._make_live_session())
        win.voice.session = Session()

    def stop():
        win.voice.session = None
    win.voice.start, win.voice.stop = start, stop
    assert win._app_do("tab", {"tab": "ai tutor"})["ok"] and tab.talk_btn.text() == "Talk to Jarvis"
    tab.talk_btn.click()  # no course yet: Jarvis asks what to learn
    assert win.voice.active and tab.talk_btn.text() == "Stop talking" == win.talk_btn.text()
    assert "AI Tutor page" in started[0].system and "No course is open" in started[0].system
    assert {"tutor_start", "tutor_lesson", "tutor_answer", "tutor_ask", "research_topic"} <= \
        {d["name"] for d in started[0].tools}
    tab.talk_btn.click()
    assert not win.voice.active and tab.talk_btn.text() == "Talk to Jarvis" == win.talk_btn.text()

    course = store.create_course("fractions", "Fractions", "beginner", "", [{"title": "Parts of a whole"},
                                                                            {"title": "Equal parts"}])
    lesson = store.lessons(course["id"])[0]
    store.save_lesson(lesson["id"], "A fraction is a part of a whole.", [], [],
                      [{"prompt": "What is the bottom number called?", "answer": "denominator"},
                       {"prompt": "What is the top number called?", "answer": "numerator"}])
    assert tab.course_list.count() == 0
    win.voice.tool_used.emit("tutor_start", "{}")  # Jarvis made the course by voice: the page shows it
    assert pump(qapp, lambda: tab.course_list.count() == 1)
    assert tab._course_id() == course["id"] and tab._lesson_id() == lesson["id"] and tab.quiz.count() == 2
    tab.quiz.setCurrentRow(1)
    tab.answer.setText("numer")
    win.voice.tool_used.emit("tutor_sources", "{}")  # a refresh keeps the question being answered and its draft
    qapp.processEvents()
    assert tab.quiz.currentRow() == 1 and tab.answer.text() == "numer"
    tab.talk_btn.click()
    system = started[1].system
    assert "'Fractions'" in system and "Lesson 1 'Parts of a whole' is open (taught)" in system
    assert "What is the bottom number called?" in system and "denominator" not in system  # the answer stays secret
    win.voice.state.emit("speaking")
    assert pump(qapp, lambda: tab.voice_state.text() == "Jarvis: speaking")
    tab.talk_btn.click()
    second = store.lessons(course["id"])[1]
    store.save_lesson(second["id"], "Equal parts are the same size.", [], [],
                      [{"prompt": "Are halves equal parts?", "answer": "yes"}])
    studio.tools.call("tutor_lesson", {"course": "Fractions", "number": 2}, source="voice")
    win.voice.tool_used.emit("tutor_lesson", "{}")  # Jarvis taught lesson 2 by voice: the page shows lesson 2
    assert pump(qapp, lambda: tab._lesson_id() == second["id"]) and tab.answer.text() == ""
    assert "Equal parts are the same size." in tab.lesson_view.toPlainText()
    tab.answer.setText("ye")
    tab.talk_btn.click()  # starting voice on lesson 2 keeps the answer being typed there
    assert tab._lesson_id() == second["id"] and tab.answer.text() == "ye"
    assert "Lesson 2 'Equal parts' is open" in started[2].system
    tab.talk_btn.click()
    studio.tools.call("tutor_lesson", {"course": "Fractions", "number": 1}, source="voice")
    win.voice.tool_used.emit("tutor_lesson", "{}")  # Jarvis goes back over lesson 1: the page follows him
    assert pump(qapp, lambda: tab._lesson_id() == lesson["id"])
    store.delete_course(course["id"])  # deleted with no refresh: the next voice chat doesn't trip over it
    tab.talk_btn.click()
    assert "No course is open" in started[3].system and tab.course_list.count() == 0
    tab.talk_btn.click()
    win._app_do("tab", {"tab": "jarvis"})
    win.talk_btn.click()  # the same voice from the Jarvis page isn't turned into a lesson
    assert "AI Tutor page" not in started[4].system and tab.talk_btn.text() == "Stop talking"
    win.talk_btn.click()


def test_the_2_a_million_tab_shows_the_plans_catalog_money_and_runs_rounds(window, qapp):
    from jarvis_books.ui.million_tab import MillionTab
    win, studio, _ = window
    assert win._app_do("tab", {"tab": "2 a million"})["ok"] and win.tabs.currentWidget() is win.million_tab
    m = studio.million
    m._ensure_started(m.clock())
    way = m.store.add_way("Antique flipping", "buy at estate sales, resell online", "reselling", ["USA"], 0, [])
    for i in range(3):
        m.store.add_evidence(way["id"], "case", f"https://site{i}.com/a", who=f"Seller {i}", detail="sold antiques",
                             reached_million=True)
    m.store.update_way(way["id"], cases=3, status="proven")
    m.store.add_plan(m.run(), 1, way["id"], "Estate-sale antiques", "buy and resell", ["find", "buy", "sell"],
                     ["fakes"], "estate sale antiques", "antiques sold", 200000, True,
                     [{"state": "Texas", "why": "most estate sales", "url": "https://site0.com/a"}])
    m._grant(m.clock())
    m._share_pool()

    def run(fn, ok, failed):
        try:
            result = fn()
        except Exception as exc:
            return failed(str(exc))
        ok(result)

    tab = MillionTab(studio, run=run)
    assert "Run 1, month 1: $5,000.00" in tab.headline.text() and "no driver's license" in tab.headline.text()
    assert tab.plan_list.count() == 27  # 8 plans and a heading for each of the 3 tiers
    assert tab.plan_list.item(0).text().startswith("Tier 1 ($5,000.00 a month for 4 months): worth $5,000.00")
    assert tab.plan_list.item(1).text() == "1. Estate-sale antiques - $625.00"
    assert tab.plan_list.item(2).text() == "2. (planning...)"
    assert tab.plan_list.item(9).text().startswith("Tier 2 ($2,000.00 every 2 weeks forever)")
    assert tab.plan_list.item(10).text() == "9. (planning...)" and tab.plan_list.currentRow() == 1
    assert "Tier 1 ($5,000.00 a month for 4 months), running" in tab.plan_view.toPlainText()
    board = tab.leaderboard_view.toPlainText()
    assert "Estate-sale antiques" in board and "Time with money" in board and "Tier 3" in board
    assert "Estate-sale antiques" in tab.plan_view.toPlainText() and "proven by 3" in tab.plan_view.toPlainText()
    assert "Texas: most estate sales" in tab.plan_view.toPlainText()
    assert "Best states: not found on a page yet" in tab.catalog_view.toPlainText()
    assert "crude oil" in tab.imports_view.toPlainText()  # Justin's ideas wait to be priced
    assert "Seller 0" in tab.catalog_view.toPlainText() and "grant" in tab.ledger_view.toPlainText()
    tab.plan_list.setCurrentRow(2)
    assert "This slot fills" in tab.plan_view.toPlainText()
    tab.learn.setText("vending machines")
    tab.learn_btn.click()
    assert "vending machines" in tab.status.text() and m.store.get("focus")[-1] == "vending machines"
    studio.web = m.web = type("W", (), {"research": lambda self, q, pages=3, max_chars=0: {"sources": []}})()
    tab.round_btn.click()  # the queued subject is searched; nothing can be read in a test
    assert tab.status.text().startswith("Round done:")
    tab.learn.setText("Selling coffee from Mexico")
    tab.idea_btn.click()
    assert "gets a plan in each tier" in tab.status.text()
    assert "Selling coffee from Mexico (your idea)" in tab.ways_view.toPlainText()
    tab.on_box.setChecked(False)
    assert studio.settings()["million"] == "0" and "paused" in tab.status.text()
    tab.pace.setValue(30)
    assert studio.settings()["million_pace"] == "30"
    tab.deleteLater()


def test_jarvis_and_the_nexus_bot_can_ask_2_a_million_with_tools(window, qapp):
    from jarvis_books.assistant.million_tools import MILLION_TOOLS
    from jarvis_books.assistant.permissions import NEEDS_YES, READ, TOOL_LEVELS
    win, studio, _ = window
    assert set(MILLION_TOOLS) <= set(TOOL_LEVELS)
    assert all(TOOL_LEVELS[t] not in NEEDS_YES for t in MILLION_TOOLS)  # practice money only: nothing needs a yes
    assert {TOOL_LEVELS[t] for t in ("million_status", "million_plans", "million_catalog")} == {READ}
    assert studio.tools.million is studio.million is studio.war_tools.million
    assert studio.telegram_assistant.tools is studio.tools  # the NEXUS bot on Telegram has the same tools
    offered = [d["name"] for d in studio.tools.select("tell me about all 8 plans to make a million")]
    assert {"million_status", "million_plans", "million_catalog"} <= set(offered)
    status = studio.tools.call("million_status", {})
    assert status["goal"] == "$1,000,000.00" and status["running"] is False
    assert studio.tools.call("million_catalog", {"query": "antiques"})["ways"] == []
    assert studio.tools.call("million_imports", {})["ranked"] == []
    board = studio.tools.call("million_leaderboard", {})
    assert [t["tier"] for t in board["tiers"]] == [1, 2, 3] and board["plans"] == []
    assert "million_leaderboard" in [d["name"] for d in studio.tools.select("show me the 2 a million leaderboard")]
    assert studio.tools.call("million_learn", {"what": "antiques in Hong Kong"})["queued"] == "antiques in Hong Kong"
    assert studio.tools.call("million_round", {})["started"] is False
    assert studio.tools.call("million_idea", {"idea": "Buying gold in other countries and selling it in the USA"})[
        "idea"] == "Buying gold in other countries and selling it in the USA"
    assert "no car" in studio.tools.call("million_limits", {"add_limit": "no car"})["limits"]
    assert studio.tools.call("open_tab", {"tab": "2 a million"}).get("error") is None
