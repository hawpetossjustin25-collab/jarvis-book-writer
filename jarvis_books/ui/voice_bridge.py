"""Connects the laptop microphone and speakers (Qt Multimedia) to a Gemini Live session,
with an optional on-device "Hey Jarvis" wake word."""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QAudioSource, QMediaDevices

from jarvis_books.voice.duplex import DuplexGate, EchoCanceller
from jarvis_books.voice.live import IN_RATE, OUT_RATE, LiveSession

log = logging.getLogger(__name__)

MIC_STALL_S = 5.0  # an open mic sends a block every 0.1 s; this long with nothing means Windows dropped it
SPEAKER_STALL_S = 5.0  # queued sound that hasn't moved on this long means Windows stopped the speaker stream
MIC_STALL_MAX_S = 60.0  # a mic that stays quiet after each reopen is retried less and less often, up to this
MIC_CHECK_S = 2.0


def _format(rate: int) -> QAudioFormat:
    fmt = QAudioFormat()
    fmt.setSampleRate(rate)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return fmt


def _onnx_runtime_dlls() -> None:
    """onnxruntime needs the MSVC C++ runtime. PyQt6 ships those DLLs, so laptops without the
    Visual C++ redistributable can still load it (no admin install needed)."""
    import os
    import sys
    if sys.platform != "win32":
        return
    import PyQt6
    qt_bin = os.path.join(os.path.dirname(PyQt6.__file__), "Qt6", "bin")
    if os.path.isdir(qt_bin):
        os.add_dll_directory(qt_bin)


def ensure_wake_model() -> str:
    """Make sure the 'hey_jarvis' model files are present (downloads them once)."""
    import os
    _onnx_runtime_dlls()
    import openwakeword
    import openwakeword.utils
    folder = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")
    if not os.path.exists(os.path.join(folder, "hey_jarvis_v0.1.onnx")):
        openwakeword.utils.download_models(model_names=["hey_jarvis"])
    return folder


class WakeWord:
    """openWakeWord 'hey_jarvis' detector (runs locally, nothing leaves the laptop).

    The model runs on its own thread: on a busy two-core laptop one prediction can take seconds, and running it
    from the microphone callback froze the window. feed() only hands the sound over and reports a hit the
    detector has found since the last call."""

    FRAME = 1280  # 80 ms at 16 kHz
    MAX_BACKLOG = FRAME * 2 * 25  # 2 s: when the processor falls behind, the oldest sound is dropped

    def __init__(self, threshold: float = 0.5, model=None):
        import numpy as np
        self._np = np
        if model is None:
            ensure_wake_model()
            from openwakeword.model import Model
            try:
                model = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
            except TypeError:
                model = Model(wakeword_models=["hey_jarvis"])
        self.model = model
        self.threshold = threshold
        self._lock = threading.Lock()
        self._pending = bytearray()
        self._heard = False
        self._round = 0  # bumped by clear(), so a prediction already running can't report old sound
        self._wakeup = threading.Event()
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._listen, name="wake-word", daemon=True)
        self._thread.start()

    def feed(self, pcm: bytes) -> bool:
        with self._lock:
            self._pending.extend(pcm)
            extra = len(self._pending) - self.MAX_BACKLOG
            if extra > 0:
                del self._pending[:extra + extra % 2]
            hit, self._heard = self._heard, False
        self._wakeup.set()
        return hit

    def clear(self) -> None:
        """Forget sound and hits from before now (a chat started or ended, or the mic was muted)."""
        with self._lock:
            self._pending.clear()
            self._heard = False
            self._round += 1

    def close(self) -> None:
        self._closed.set()
        self._wakeup.set()

    def _next_frame(self) -> Optional[tuple[bytes, int]]:
        with self._lock:
            if len(self._pending) < self.FRAME * 2:
                return None
            frame = bytes(self._pending[:self.FRAME * 2])
            del self._pending[:self.FRAME * 2]
            return frame, self._round

    def _listen(self) -> None:
        while not self._closed.is_set():
            self._wakeup.wait(1.0)
            self._wakeup.clear()
            while not self._closed.is_set() and (item := self._next_frame()) is not None:
                frame, heard_in = item
                try:
                    scores = self.model.predict(self._np.frombuffer(frame, dtype=self._np.int16))
                except Exception:
                    log.exception("wake word detector failed on a frame")
                    continue
                if any(v >= self.threshold for v in scores.values()):
                    self.model.reset()
                    with self._lock:
                        if heard_in == self._round:
                            self._pending.clear()
                            self._heard = True


class VoiceBridge(QObject):
    state = pyqtSignal(str)
    transcript = pyqtSignal(str, str)
    tool_used = pyqtSignal(str, str)
    level = pyqtSignal(float)
    external_barge = pyqtSignal()  # the user talked over the audiobook: the window pauses it
    muted_changed = pyqtSignal(bool)
    _audio_in = pyqtSignal(bytes)
    _interrupt = pyqtSignal()
    _state_in = pyqtSignal(str)

    def __init__(self, make_session, parent=None):
        super().__init__(parent)
        self.make_session = make_session  # callable(**callbacks) -> LiveSession
        self.session: Optional[LiveSession] = None
        self.source: Optional[QAudioSource] = None
        self.mic_io = None
        self.sink: Optional[QAudioSink] = None
        self.sink_io = None
        self._out = bytearray()
        self.wake: Optional[WakeWord] = None
        self.wake_error = ""
        self._muted = False
        self.unmute_detector = WakeWord  # while muted only this on-device detector hears the mic
        self._unmute_wake = None
        self._unmute_error = ""
        self.external_playing = lambda: False  # other app audio (the audiobook) is playing out loud
        self.gate = DuplexGate(IN_RATE)
        self.aec = EchoCanceller.create(IN_RATE, OUT_RATE)
        self._turn_open = False  # Jarvis audio for the current answer is still arriving
        self._drop_turn = False  # the user barged in: discard the rest of the answer Jarvis was giving
        self._audio_in.connect(self._queue_audio)
        self._interrupt.connect(self._on_interrupted)
        self._state_in.connect(self._on_session_state)
        self._pump = QTimer(self)
        self._pump.setInterval(20)
        self._pump.timeout.connect(self._pump_audio)
        self._mic_seen = 0.0
        self._mic_broken = ""
        self._mic_stall = MIC_STALL_S  # grows while reopening doesn't bring sound back
        self._mic_checked: Optional[float] = None
        self._watch = QTimer(self)
        self._watch.setInterval(int(MIC_CHECK_S * 1000))
        self._watch.timeout.connect(self._check_devices)
        self._sink_pos = -1
        self._sink_moved = 0.0
        self._speaker_broken = ""

    # ---- devices -------------------------------------------------------------------
    def _open_devices(self) -> None:
        if self.source is None:
            self._open_mic()
            self._watch.start()
        if self.sink is None:
            try:
                self._open_speaker()
            except RuntimeError as exc:  # Jarvis still hears; the watchdog opens the speaker once there is one
                log.warning("can't open the speaker: %s", exc)
                self.state.emit(f"error: speaker: {exc}")
                self._speaker_broken = str(exc)
            self._pump.start()

    def _open_speaker(self) -> None:
        out = QMediaDevices.defaultAudioOutput()
        if out.isNull():
            raise RuntimeError("No speaker found")
        self.sink = QAudioSink(out, _format(OUT_RATE), self)
        self.sink.setBufferSize(OUT_RATE)  # ~0.5 s
        self.sink_io = self.sink.start()
        self._sink_pos, self._sink_moved = -1, time.monotonic()

    def _check_devices(self) -> None:
        now = time.monotonic()
        self._check_speaker(now)
        self._check_mic(now)

    def _check_speaker(self, now: Optional[float] = None) -> None:
        """After sleep Windows can stop the speaker stream without an error: Jarvis's answers then sit in it
        unplayed, and since he never "stops talking" the mic is held back from Gemini too. Open it again."""
        now = time.monotonic() if now is None else now
        if self.sink is not None:
            pos = self.sink.processedUSecs()
            queued = self.sink.bufferSize() - self.sink.bytesFree()
            if pos != self._sink_pos or queued <= 0:
                self._sink_pos, self._sink_moved = pos, now  # playing, or nothing to play
                return
            if now - self._sink_moved < SPEAKER_STALL_S:
                return
            log.warning("speaker played nothing for %.0f s with sound waiting; opening it again",
                        now - self._sink_moved)
            self.sink.stop()
            self.sink.deleteLater()  # parented to the bridge, so dropping it alone would keep it alive
            self.sink = self.sink_io = None
            self._drop_turn = self._turn_open  # the rest of that answer is stale now
        elif not self._speaker_broken:
            return
        elif self._out:
            self._drop_turn = self._turn_open  # its start was never heard, so don't play just the end
        self._out.clear()  # nothing plays it while the speaker is gone
        try:
            self._open_speaker()
        except Exception as exc:
            if str(exc) != self._speaker_broken:
                log.warning("can't open the speaker again: %s", exc)
                self.state.emit(f"error: speaker: {exc}")
            self._speaker_broken = str(exc)  # try again on the next check
            return
        if self._speaker_broken:
            self.state.emit("listening" if self.session is not None else "waiting for 'Hey Jarvis'")
        self._speaker_broken = ""

    def _open_mic(self) -> None:
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            raise RuntimeError("No microphone found")
        self.source = QAudioSource(device, _format(IN_RATE), self)
        self.source.setBufferSize(IN_RATE // 5)
        self.mic_io = self.source.start()
        self.mic_io.readyRead.connect(self._on_mic)
        self._mic_seen = time.monotonic()

    def _check_mic(self, now: Optional[float] = None) -> None:
        """After sleep or a USB mic replug Windows stops the stream without an error: open the mic again.
        Sound waiting unread or a check that ran late means this thread was busy, not that the mic died, and a mic
        that stays quiet after a reopen (nobody talking) is retried less often, so reopening can't run in a loop."""
        if self.source is None and not self._mic_broken:
            return
        now = time.monotonic() if now is None else now
        late = self._mic_checked is not None and now - self._mic_checked > 2 * MIC_CHECK_S
        self._mic_checked = now
        if self.source is not None:
            stopped = self.source.state() == QAudio.State.StoppedState
            if not stopped:
                if self._mic_waiting():
                    self._on_mic()
                    self._mic_seen = max(self._mic_seen, now)
                    return
                if late:  # the window was busy: give the mic a fresh stretch before judging it
                    self._mic_seen = max(self._mic_seen, now)
                    return
                if now - self._mic_seen < self._mic_stall:
                    return
            log.warning("microphone sent nothing for %.0f s (%s); opening it again", now - self._mic_seen,
                        "stopped" if stopped else "silent")
            self.source.stop()
            self.source.deleteLater()  # parented to the bridge, so dropping it alone would keep it alive
            self.source = self.mic_io = None
            self._mic_stall = min(MIC_STALL_MAX_S, self._mic_stall * 2)  # back to MIC_STALL_S when sound comes
        began = time.monotonic()
        try:
            self._open_mic()
        except Exception as exc:
            if str(exc) != self._mic_broken:
                log.warning("can't open the microphone again: %s", exc)
                self.state.emit(f"error: microphone: {exc}")
            self._mic_broken = str(exc)  # try again on the next check
            return
        finally:
            took = time.monotonic() - began
            if took > 1.0:
                log.warning("opening the microphone took %.1f s", took)
        self._mic_seen = max(self._mic_seen, now)
        if self._mic_broken:
            self.state.emit("listening" if self.session is not None else "waiting for 'Hey Jarvis'")
        self._mic_broken = ""

    def _mic_waiting(self) -> bool:
        try:
            return self.mic_io is not None and self.mic_io.bytesAvailable() > 0
        except (AttributeError, RuntimeError):
            return False

    def _close_devices(self) -> None:
        self._watch.stop()
        self._mic_broken = self._speaker_broken = ""
        self._mic_stall, self._mic_checked = MIC_STALL_S, None
        self._pump.stop()
        for dev in (self.source, self.sink):
            if dev is not None:
                dev.stop()
                dev.deleteLater()
        self.source = self.sink = None
        self.mic_io = self.sink_io = None
        self._out.clear()

    # ---- mute ----------------------------------------------------------------------
    @property
    def muted(self) -> bool:
        return self._muted

    @muted.setter
    def muted(self, on: bool) -> None:
        on = bool(on)
        if on != self._muted:
            self._muted = on
            if on:
                self._clear_detectors()
            self.muted_changed.emit(on)

    def _clear_detectors(self) -> None:
        """A 'Hey Jarvis' heard before a chat started, ended or the mic was muted must not act later."""
        for detector in (self.wake, self._unmute_wake):
            if hasattr(detector, "clear"):
                detector.clear()

    def _heard_unmute(self, pcm: bytes) -> bool:
        """'Hey Jarvis' while muted turns the mic back on. Only the local detector listens; nothing is sent."""
        detector = self.wake or self._unmute_wake
        if detector is None and not self._unmute_error:
            try:
                detector = self._unmute_wake = self.unmute_detector()
            except Exception as exc:
                self._unmute_error = str(exc)
                log.warning("can't listen for 'Hey Jarvis' while muted: %s", exc)
        return detector is not None and detector.feed(pcm)

    # ---- wake word -----------------------------------------------------------------
    def enable_wake_word(self, on: bool) -> bool:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return False  # headless tests: never open real microphones or speakers
        if not on:
            self._drop_wake()
            if self.session is None:
                self._close_devices()
            return False
        try:
            self._drop_wake()
            self.wake = WakeWord()
            self._open_devices()
            self.state.emit("waiting for 'Hey Jarvis'")
            return True
        except Exception as exc:
            self._drop_wake()
            self.wake_error = str(exc)
            log.warning("wake word unavailable: %s", exc)
            return False

    def _drop_wake(self) -> None:
        if self.wake is not None and hasattr(self.wake, "close"):
            self.wake.close()
        self.wake = None

    # ---- session ---------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self.session is not None

    def start(self) -> None:
        if self.session is not None:
            return
        self._clear_detectors()
        self._open_devices()
        self.session = self.make_session(
            on_audio=self._audio_in.emit, on_interrupted=self._interrupt.emit,
            on_transcript=lambda role, text: self.transcript.emit(role, text),
            on_state=self._state_in.emit,
            on_tool=lambda name, args, result: self.tool_used.emit(name, str(result)[:300]))
        if not self.session.start(wait_s=20):
            self.session.stop()
            self.session = None
            raise RuntimeError("Could not connect to Gemini Live")

    def stop(self) -> None:
        if self.session is not None:
            self.session.stop()
            self.session = None
        self._out.clear()
        self._clear_detectors()
        if self.wake is None:
            self._close_devices()
        else:
            self.state.emit("waiting for 'Hey Jarvis'")
        if self.aec is not None:
            self.aec.close()
            self.aec = None

    def send_text(self, text: str) -> None:
        if self.session is not None:
            self.session.send_text(text)

    @property
    def auto_mute(self) -> bool:
        return self.gate.enabled

    @auto_mute.setter
    def auto_mute(self, on: bool) -> None:
        self.gate.enabled = bool(on)

    def _is_playing(self) -> bool:
        if self.sink is None and self._speaker_broken:
            return False  # no speaker to play on, so don't hold the mic back
        if self._out:
            return True
        return self.sink is not None and self.sink.bufferSize() - self.sink.bytesFree() > 0

    def _barge_in(self) -> None:
        """The user talked over Jarvis: stop him now and drop the rest of that answer."""
        self._drop_turn = self._turn_open
        self._clear_audio()
        self.state.emit("listening")

    def _on_interrupted(self) -> None:
        self._drop_turn = self._turn_open = False
        self._clear_audio()

    def _on_session_state(self, state: str) -> None:
        if state == "listening":  # Gemini finished (or abandoned) its turn
            self._drop_turn = self._turn_open = False
        elif state == "speaking" and self.gate.enabled:
            state = "speaking (talk over me to interrupt)"
        self.state.emit(state)

    def _on_mic(self) -> None:
        if self.mic_io is None:
            return
        data = bytes(self.mic_io.readAll())
        if not data:
            return
        self._mic_seen = time.monotonic()
        self._mic_stall = MIC_STALL_S
        if self.aec is not None and self.session is not None:
            queued = self.sink.bufferSize() - self.sink.bytesFree() if self.sink is not None else 0
            data = self.aec.process(data, delay_ms=queued // (OUT_RATE * 2 // 1000) + 30)
            if not data:
                return
        if len(data) >= 2:
            import array
            samples = array.array("h", data[: len(data) - len(data) % 2])
            peak = max((abs(s) for s in samples[::8]), default=0)
            self.level.emit(min(1.0, peak / 12000))
        if self.session is not None:
            self._route_mic(data, time.monotonic())
        elif self.wake is not None and self.wake.feed(data):
            self.muted = False  # he called Jarvis, so he wants to be heard
            try:
                self.start()
                self.session.send_text("(The user just said 'Hey Jarvis'. Greet them briefly.)")
            except Exception as exc:
                self.state.emit(f"error: {exc}")

    def _route_mic(self, data: bytes, now: float) -> None:
        """Send the mic to Gemini, holding it back while Jarvis or the audiobook is playing out loud."""
        jarvis = self._is_playing()
        book = not jarvis and bool(self.external_playing())
        self.gate.set_playing(jarvis or book, now)
        if self.muted:
            if not jarvis and self._heard_unmute(data):
                self.muted = False
                self.session.send_text("(The user said 'Hey Jarvis' to turn the microphone back on. Say briefly "
                                       "that you can hear them again.)")
            return
        out, barged = self.gate.feed(data)
        if barged:
            if book:
                self.external_barge.emit()
                self.state.emit("listening")
            else:
                self._barge_in()
        if out:
            self.session.send_audio(out)

    def _queue_audio(self, pcm: bytes) -> None:
        if self._drop_turn:
            return
        self._turn_open = True
        self._out.extend(pcm)

    def _clear_audio(self) -> None:  # barge-in: the user started talking over Jarvis
        self._out.clear()
        if self.sink is not None:
            self.sink.reset()
            self.sink_io = self.sink.start()

    def _pump_audio(self) -> None:
        if self.sink is None or self.sink_io is None or not self._out:
            return
        free = self.sink.bytesFree()
        if free <= 0:
            return
        n = min(free - free % 2, len(self._out))
        if n > 0:
            written = self.sink_io.write(bytes(self._out[:n]))
            if written and written > 0:
                chunk = bytes(self._out[:written])
                self.gate.played(chunk)
                if self.aec is not None:
                    self.aec.played(chunk)
                del self._out[:written]
