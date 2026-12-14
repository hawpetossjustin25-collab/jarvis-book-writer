"""A game's Steam settings, Valve's app build script (VDF) and SteamCMD's build log.

Uploads only ever go live on a beta branch: Valve doesn't let the default branch be set live from a build script,
and the release itself is Justin's click in Steamworks."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

STEAM_FILE = "steam.json"
ID = re.compile(r"^[1-9][0-9]{0,9}$")
BRANCH = re.compile(r"^[a-z0-9_\-]{1,32}$")
ACCOUNT = re.compile(r"^[A-Za-z0-9_]{3,64}$")
DEFAULT_BRANCH = "testing"
_DONE = re.compile(r"Successfully finished AppID (\d+) build \(BuildID (\d+)\)", re.I)
_FAIL = re.compile(r"^(?:ERROR!.*|.*Login Failure.*|.*FAILED \(.*|.*Invalid Password.*|.*Two-factor code mismatch.*)$",
                   re.I | re.M)


class SteamError(Exception):
    pass


@dataclass
class SteamApp:
    """What Steamworks gave the game (App ID and its Windows depot), the build account's name (never a password)
    and the beta branch builds go live on."""
    app_id: str
    depot_id: str
    account: str
    branch: str = DEFAULT_BRANCH

    def __post_init__(self):
        self.app_id, self.depot_id = str(self.app_id).strip(), str(self.depot_id).strip()
        self.account, self.branch = (self.account or "").strip(), (self.branch or DEFAULT_BRANCH).strip().lower()
        if not ID.match(self.app_id) or not ID.match(self.depot_id):
            raise SteamError("the App ID and depot ID are the numbers Steamworks shows for the game")
        if self.app_id == self.depot_id:
            raise SteamError("the depot ID is a different number from the App ID (usually the App ID + 1)")
        if not ACCOUNT.match(self.account):
            raise SteamError("the build account is a Steam account name: 3-64 letters, numbers or _")
        if self.branch == "default" or not BRANCH.match(self.branch):
            raise SteamError("builds go live on a beta branch (lower-case letters, numbers, - or _), never 'default'")


def settings_path(root: Path) -> Path:
    from jarvis_books.insaneprime.workspace import notes_path
    return notes_path(Path(root), STEAM_FILE)


def load_app(root: Path) -> Optional[SteamApp]:
    path = settings_path(root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return SteamApp(**{k: data[k] for k in ("app_id", "depot_id", "account", "branch") if k in data})
    except (ValueError, TypeError, KeyError) as exc:
        raise SteamError(f"the game's Steam settings ({path}) can't be read: {exc}") from exc


def save_app(root: Path, app: SteamApp) -> Path:
    path = settings_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(app), indent=2), encoding="utf-8")
    return path


def _q(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def check_content(folder: Path) -> list[str]:
    """The exported game's files (relative). Refuses a folder with no .exe, or a link that leads outside it."""
    folder = Path(folder)
    if not folder.is_dir():
        raise SteamError(f"the exported game folder {folder} doesn't exist; export the game first")
    if folder.is_symlink():
        raise SteamError(f"{folder} is a link to another folder; Steam would get the wrong files")
    root = folder.resolve()
    files = []
    for p in sorted(folder.rglob("*")):
        if p.is_symlink() or root not in p.resolve().parents:
            raise SteamError(f"{p} links outside the exported game; Steam would get the wrong files")
        if p.is_file():
            files.append(p.relative_to(folder).as_posix())
    if not any(f.lower().endswith(".exe") for f in files):
        raise SteamError(f"there's no .exe in {folder}; export the game for Windows first")
    return files


def app_build_script(app: SteamApp, content: Path, output: Path, desc: str) -> str:
    """Valve's app build script: every file of `content` into the game's one Windows depot, set live on the beta
    branch (sdk/uploading: AppID, Desc, ContentRoot, BuildOutput, SetLive, Depots/FileMapping)."""
    desc = re.sub(r"[\s\"]+", " ", desc or "").strip()[:200] or "Jarvis build"
    return "\n".join([
        '"AppBuild"', "{",
        f'\t"AppID" {_q(app.app_id)}',
        f'\t"Desc" {_q(desc)}',
        f'\t"ContentRoot" {_q(Path(content).resolve())}',
        f'\t"BuildOutput" {_q(Path(output).resolve())}',
        f'\t"SetLive" {_q(app.branch)}',
        '\t"Depots"', "\t{",
        f"\t\t{_q(app.depot_id)}", "\t\t{",
        '\t\t\t"FileMapping"', "\t\t\t{",
        '\t\t\t\t"LocalPath" "*"', '\t\t\t\t"DepotPath" "."', '\t\t\t\t"recursive" "1"',
        "\t\t\t}", "\t\t}", "\t}", "}", ""])


def write_build_script(app: SteamApp, content: Path, work: Path, desc: str) -> Path:
    check_content(content)
    work = Path(work)
    (work / "output").mkdir(parents=True, exist_ok=True)
    script = work / f"app_build_{app.app_id}.vdf"
    script.write_text(app_build_script(app, content, work / "output", desc), encoding="utf-8")
    return script


def parse_build_log(text: str, app_id: str) -> dict:
    """SteamCMD's answer to +run_app_build: the BuildID when Steam took the build, else the first problem."""
    for m in _DONE.finditer(text or ""):
        if m.group(1) == str(app_id):
            return {"ok": True, "build_id": m.group(2)}
    fail = _FAIL.search(text or "")
    return {"ok": False, "error": fail.group(0).strip() if fail else "SteamCMD didn't say the build finished"}
