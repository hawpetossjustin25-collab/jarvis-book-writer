"""Background children must not flash console windows on Windows."""
import subprocess

from jarvis_books import proc


def test_windows_background_children_get_no_window():
    assert proc.creation_flags("win32") == proc.NO_WINDOW
    assert proc.quiet_kwargs("win32") == {"creationflags": proc.NO_WINDOW}


def test_other_platforms_get_no_flags():
    assert proc.creation_flags("linux") == 0
    assert proc.quiet_kwargs("darwin") == {"creationflags": 0}


def test_quiet_run_uses_the_flag_by_default(monkeypatch):
    seen = {}

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return Done()

    monkeypatch.setattr(proc.subprocess, "run", fake_run)
    proc.quiet_run(["git", "status"])
    assert seen["creationflags"] == proc.creation_flags()


def test_upgrade_pytest_keeps_its_quiet_low_priority_flags(monkeypatch, tmp_path):
    from jarvis_books import upgrade
    seen = {}

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return Done()

    monkeypatch.setattr(upgrade.subprocess, "run", fake_run)
    assert upgrade._pytest("python", tmp_path, {}, [], 10) == (0, "")
    assert seen["creationflags"] == upgrade._test_process_flags()
    if upgrade.sys.platform == "win32":
        assert seen["creationflags"] & upgrade.CREATE_NO_WINDOW
        assert seen["creationflags"] & upgrade.BELOW_NORMAL_PRIORITY_CLASS


def test_game_slot_git_helper_uses_quiet_flags(monkeypatch, tmp_path):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("jb_game_slots_test", Path(__file__).with_name("test_game_slots.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    module.git("-C", str(tmp_path), "status")
    assert seen["creationflags"] == proc.creation_flags()