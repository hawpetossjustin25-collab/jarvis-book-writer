"""A local model is only loaded when it fits in the memory free right now: on the 2-core, 16 GB laptop a load
that doesn't fit makes Windows page everything out and the whole computer stalls for half a minute."""
import pytest

from jarvis_books.llm import hardware, local
from jarvis_books.llm.errors import LLMError
from jarvis_books.llm.local import LOAD_HEADROOM, OllamaClient

GB = 2 ** 30
KV = 36 * 8 * 128 * 2 * 2
MODEL = "qwen3:4b-instruct-2507-q4_K_M"


class Resp:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class Ollama:
    """Ollama's HTTP API: /api/tags lists the models, /api/ps the ones in memory, /api/chat answers."""

    def __init__(self, loaded=(), size=2.5, ctx=None):
        self.loaded, self.calls, self.size, self.ctx = list(loaded), [], size, ctx

    def get(self, url, timeout=None):
        return Resp({"version": "0.12.0"})

    def request(self, method, url, json=None, stream=False, timeout=None):
        path = url.split("11434", 1)[-1]
        self.calls.append(path)
        if path == "/api/tags":
            return Resp({"models": [{"name": MODEL, "size": int(self.size * GB)}]})
        if path == "/api/show":  # 36 layers x 8 kv heads x 128 x 2 x 2 bytes = 144 KB a token
            return Resp({"model_info": {"qwen3.block_count": 36, "qwen3.attention.head_count_kv": 8,
                                        "qwen3.attention.key_length": 128, "qwen3.embedding_length": 2560,
                                        "qwen3.attention.head_count": 32}})
        if path == "/api/ps":
            return Resp({"models": [dict({"name": m, "size": int(3.4 * GB)},
                                         **({"context_length": self.ctx} if self.ctx else {}))
                                    for m in self.loaded]})
        return Resp({"message": {"role": "assistant", "content": "ok"}, "done": True})


def client(ollama, ram, commit):
    return OllamaClient(session=ollama, launcher=lambda: False, room_probe=lambda: (ram, commit))


def test_a_model_that_does_not_fit_in_free_commit_is_not_loaded():
    ollama = Ollama()
    c = client(ollama, ram=int(3.9 * GB), commit=int(0.4 * GB))  # what the laptop had when it stalled
    with pytest.raises(LLMError) as err:
        c.chat({"model": MODEL, "messages": []})
    assert err.value.kind == "unavailable" and "4.5 GB" in str(err.value) and "0.4 GB free" in str(err.value)
    assert "/api/chat" not in ollama.calls
    with pytest.raises(LLMError):
        c.load(MODEL, "5m")
    assert "/api/chat" not in ollama.calls


def test_low_free_ram_alone_also_stops_the_load():
    ollama = Ollama()
    with pytest.raises(LLMError):
        client(ollama, ram=int(3 * GB), commit=int(9 * GB)).chat({"model": MODEL, "messages": []})
    assert "/api/chat" not in ollama.calls


def test_a_model_that_fits_is_loaded_without_asking_what_is_in_memory():
    ollama = Ollama()
    c = client(ollama, ram=8 * GB, commit=6 * GB)
    assert c.chat({"model": MODEL, "messages": []})["message"]["content"] == "ok"
    c.chat({"model": MODEL, "messages": []})
    assert ollama.calls == ["/api/tags", "/api/show", "/api/chat", "/api/chat"]  # read once, /api/ps never


def test_a_model_already_in_memory_keeps_answering_when_memory_is_low():
    ollama = Ollama(loaded=[MODEL])
    c = client(ollama, ram=int(1 * GB), commit=int(0.5 * GB))  # it is the model holding that memory
    assert c.chat({"model": MODEL, "messages": []})["message"]["content"] == "ok"


def test_the_check_counts_the_headroom_left_for_windows():
    ollama = Ollama()
    just = int(2.5 * GB) + KV * 4096 + LOAD_HEADROOM
    client(ollama, ram=just, commit=just).chat({"model": MODEL, "messages": []})
    with pytest.raises(LLMError):
        client(Ollama(), ram=just - 1, commit=just).chat({"model": MODEL, "messages": []})


def test_the_context_asked_for_counts_its_kv_cache():
    roomy = int(2.5 * GB) + KV * 4096 + LOAD_HEADROOM + GB // 4
    client(Ollama(), ram=roomy, commit=roomy).chat({"model": MODEL, "messages": []})
    big = {"model": MODEL, "messages": [], "options": {"num_ctx": 32768}}  # 4.5 GB of cache more
    with pytest.raises(LLMError) as err:
        client(Ollama(), ram=roomy, commit=roomy).chat(big)
    assert "8.4 GB" in str(err.value)


def test_a_loaded_model_reloaded_for_a_bigger_context_must_fit_too():
    ram = 4 * GB
    same = {"model": MODEL, "messages": [], "options": {"num_ctx": 4096}}
    bigger = {"model": MODEL, "messages": [], "options": {"num_ctx": 65536}}
    assert client(Ollama(loaded=[MODEL], ctx=4096), ram, ram).chat(same)["message"]["content"] == "ok"
    with pytest.raises(LLMError):  # 2.5 GB + 9 GB of cache + headroom, minus the 3.4 GB it gives back
        client(Ollama(loaded=[MODEL], ctx=4096), ram, ram).chat(bigger)
    plenty = 12 * GB
    client(Ollama(loaded=[MODEL], ctx=4096), ram=plenty, commit=plenty).chat(bigger)


def test_a_model_re_pulled_smaller_is_measured_again_before_a_refusal():
    ollama = Ollama(size=3.5)
    room = int(3 * GB) + KV * 4096 + LOAD_HEADROOM
    c = client(ollama, ram=room, commit=room)
    with pytest.raises(LLMError):
        c.chat({"model": MODEL, "messages": []})
    ollama.size = 2.5  # Model Hub pulled a smaller revision under the same tag
    assert c.chat({"model": MODEL, "messages": []})["message"]["content"] == "ok"


def test_unknown_memory_or_an_unknown_model_never_blocks():
    ollama = Ollama()
    client(ollama, ram=None, commit=None).chat({"model": MODEL, "messages": []})
    client(ollama, ram=1, commit=1).chat({"model": "not-listed", "messages": []})
    assert ollama.calls.count("/api/chat") == 2


def test_memory_room_reads_free_ram_and_commit(monkeypatch):
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(hardware, "_windows_memory", lambda: (16 * GB, 4 * GB))
    monkeypatch.setattr(hardware, "_windows_commit_free", lambda: GB)
    assert hardware.memory_room() == (4 * GB, GB)
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "available_ram", lambda: 5 * GB)
    assert hardware.memory_room() == (5 * GB, None)


TASKLIST = '''"System Idle Process","0","Services","0","8 K"
"ollama app.exe","4120","Console","1","21,300 K"
"ollama.exe","5012","Console","1","40,100 K"
"llama-server.exe","7344","Console","1","3,110,000 K"
"pythonw.exe","8800","Console","1","115,000 K"
'''


def test_tasklist_finds_ollamas_server_tray_app_and_runners():
    assert local.parse_tasklist(TASKLIST) == [4120, 5012, 7344]
    assert local.parse_tasklist("INFO: No tasks are running which match the specified criteria.\n") == []


def test_ollama_is_lowered_once_per_process_and_looked_at_once_a_minute():
    now = [0.0]
    pids = [[5012, 7344]]
    lowered = []
    pr = local.RunnerPriority(list_pids=lambda: pids[0], set_low=lambda p: lowered.append(p) or True,
                              clock=lambda: now[0])
    assert pr.lower() == 2 and lowered == [5012, 7344]
    pids[0] = [5012, 7344, 9100]
    assert pr.lower() == 0  # within the minute: no look at all
    now[0] = 61.0
    assert pr.lower() == 1 and lowered == [5012, 7344, 9100]


def test_a_process_that_cant_be_lowered_is_tried_again_and_listing_errors_are_harmless():
    now = [0.0]
    ok = [False]
    pr = local.RunnerPriority(list_pids=lambda: [5012], set_low=lambda p: ok[0], clock=lambda: now[0])
    assert pr.lower() == 0
    ok[0], now[0] = True, 61.0
    assert pr.lower() == 1

    def boom():
        raise OSError("tasklist missing")
    assert local.RunnerPriority(list_pids=boom, set_low=lambda p: True).lower() == 0


def test_every_chat_and_load_first_lowers_ollama():
    class Spy:
        calls = 0

        def lower(self):
            Spy.calls += 1
            return 0
    c = OllamaClient(session=Ollama(), launcher=lambda: False, room_probe=lambda: (None, None), priority=Spy())
    c.chat({"model": MODEL, "messages": []})
    c.load(MODEL, "5m")
    assert Spy.calls == 2


def test_a_memory_refusal_does_not_touch_ollama_at_all():
    class Spy:
        calls = 0

        def lower(self):
            Spy.calls += 1
    c = OllamaClient(session=Ollama(), launcher=lambda: False, room_probe=lambda: (GB, GB), priority=Spy())
    with pytest.raises(LLMError):
        c.chat({"model": MODEL, "messages": []})
    assert Spy.calls == 0


def test_jarvis_starts_ollama_below_normal_on_windows(monkeypatch):
    started = []
    monkeypatch.setattr(local.sys, "platform", "win32")
    monkeypatch.setattr(local, "find_ollama", lambda: "C:/Ollama/ollama.exe")
    monkeypatch.setattr(local, "launch_command", lambda exe: [exe, "serve"])
    monkeypatch.setattr(local.subprocess, "Popen", lambda cmd, **kw: started.append(kw["creationflags"]))
    monkeypatch.setattr(local.time, "sleep", lambda s: None)
    c = OllamaClient(session=Ollama(), room_probe=lambda: (None, None))
    assert c._launch() is True
    assert started and started[0] & local.BELOW_NORMAL_PRIORITY_CLASS


def test_a_per_layer_kv_list_left_out_counts_as_unknown_not_free():
    info = {"lfm2.block_count": 16, "lfm2.embedding_length": 2048, "lfm2.attention.head_count": 32,
            "lfm2.attention.head_count_kv": []}
    assert local._kv_bytes(info) == 128 * 1024
    info["lfm2.attention.head_count_kv"] = [0, 8, 0, 8]
    assert local._kv_bytes(info) == 16 * 64 * 2 * 2
