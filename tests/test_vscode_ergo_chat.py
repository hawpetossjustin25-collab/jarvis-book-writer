"""The VS Code extension that opens Cline's Ergo chat at start-up (vscode/jarvis-ergo-chat)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

EXT = Path(__file__).resolve().parents[1] / "vscode" / "jarvis-ergo-chat"


def manifest() -> dict:
    return json.loads((EXT / "package.json").read_text(encoding="utf-8"))


def test_starts_with_vs_code_and_points_at_real_code():
    m = manifest()
    assert m["activationEvents"] == ["onStartupFinished"]
    assert (EXT / m["main"]).is_file()
    assert m["engines"]["vscode"].startswith("^1.")
    assert (EXT / "LICENSE").is_file() and (EXT / "README.md").is_file()


def test_contributes_the_open_command_and_the_startup_switch():
    m = manifest()
    assert [c["command"] for c in m["contributes"]["commands"]] == ["jarvisErgoChat.open"]
    setting = m["contributes"]["configuration"]["properties"]["jarvisErgoChat.openOnStartup"]
    assert setting["type"] == "boolean" and setting["default"] is True


def test_opens_clines_own_chat_view():
    source = (EXT / "extension.js").read_text(encoding="utf-8")
    assert '"saoudrizwan.claude-dev"' in source
    assert '"claude-dev.SidebarProvider.focus"' in source
    assert '"cline.focusChatInput"' in source


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js isn't installed")
def test_extension_unit_tests_pass():
    run = subprocess.run(["node", "--test"], cwd=EXT, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "# fail 0" in run.stdout
