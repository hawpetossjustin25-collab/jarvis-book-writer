"""Valve's SteamCMD in Jarvis's own folder: install, Justin's one-time sign-in, and running an app build.

Jarvis never sees or stores the build account's password: Justin types it and the Steam Guard code into SteamCMD's
own window once, and SteamCMD keeps its login token in its config folder for later runs."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.steam.build import ACCOUNT, SteamError, parse_build_log
from jarvis_books.studio_apps.proc import run as run_app

WINDOWS = sys.platform.startswith("win")
URLS = {True: "https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip",
        False: "https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz"}
UPLOAD_TIMEOUT_S = 3 * 3600
CHECK_TIMEOUT_S = 180
_SIGNED_IN = ("Logged in OK", "Waiting for user info...OK")
_NEEDS_SIGNIN = ("Cached credentials not found", "password:", "Steam Guard code", "Two-factor code",
                 "Login Failure", "Invalid Password", "Account Logon Denied")


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:  # Valve's own CDN, https
        return r.read()


def _valve_signed(exe: Path) -> bool:
    """Windows: steamcmd.exe carries a valid Authenticode signature from Valve."""
    ps = ("$s = Get-AuthenticodeSignature -LiteralPath $env:JARVIS_SIGNED_FILE; "
          "if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'Valve') { 'VALVE' }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "JARVIS_SIGNED_FILE": str(exe)},
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.stdout.strip() == "VALVE"


class SteamCmd:
    def __init__(self, home: Path, runner: Callable[..., subprocess.CompletedProcess] = run_app,
                 fetch: Callable[[str], bytes] = _download, signed: Optional[Callable[[Path], bool]] = None,
                 popen: Callable[..., object] = subprocess.Popen, windows: bool = WINDOWS):
        self.home = Path(home) / "steamcmd"
        self.runner, self.fetch, self.popen, self.windows = runner, fetch, popen, windows
        self.signed = signed if signed is not None else (_valve_signed if windows else (lambda exe: True))

    @property
    def exe(self) -> Path:
        return self.home / ("steamcmd.exe" if self.windows else "steamcmd.sh")

    def installed(self) -> bool:
        return self.exe.is_file()

    def install(self, progress: Callable[[float, str], None] = lambda f, t: None) -> dict:
        """Downloads SteamCMD from Valve, checks it (Valve's signature on Windows), unpacks it into a fresh folder
        and lets it update itself once. A bad download leaves the old copy alone."""
        progress(0.1, "Downloading SteamCMD from Valve")
        data = self.fetch(URLS[self.windows])
        new = self.home.with_name("steamcmd.new")
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir(parents=True)
        try:
            if self.windows:
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    if "steamcmd.exe" not in z.namelist():
                        raise SteamError("Valve's download has no steamcmd.exe")
                    z.extract("steamcmd.exe", new)
            else:
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
                    if "steamcmd.sh" not in t.getnames():
                        raise SteamError("Valve's download has no steamcmd.sh")
                    t.extractall(new, filter="data")
            exe = new / self.exe.name
            if not self.signed(exe):
                raise SteamError("steamcmd.exe isn't signed by Valve, so it wasn't installed")
        except (zipfile.BadZipFile, tarfile.TarError) as exc:
            shutil.rmtree(new, ignore_errors=True)
            raise SteamError(f"Valve's SteamCMD download is damaged: {exc}") from exc
        except SteamError:
            shutil.rmtree(new, ignore_errors=True)
            raise
        if self.home.exists():
            keep = self.home / "config"  # the saved sign-in survives a reinstall
            if keep.is_dir():
                shutil.copytree(keep, new / "config", dirs_exist_ok=True)
            shutil.rmtree(self.home)
        new.rename(self.home)
        progress(0.5, "SteamCMD is updating itself")
        proc = self._run(["+quit"], 1800)
        return {"installed": str(self.exe), "updated": proc.returncode in (0, 7), "exit": proc.returncode}

    def _run(self, args: list[str], timeout: int) -> subprocess.CompletedProcess:
        if not self.installed():
            raise SteamError("SteamCMD isn't installed yet")
        try:
            return self.runner([str(self.exe), *args], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, cwd=str(self.home),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if self.windows else 0)
        except subprocess.TimeoutExpired as exc:
            raise SteamError(f"SteamCMD didn't finish within {timeout} seconds") from exc

    @staticmethod
    def _account(account: str) -> str:
        if not ACCOUNT.match(account or ""):
            raise SteamError("the build account is a Steam account name: 3-64 letters, numbers or _")
        return account

    def open_signin(self, account: str) -> dict:
        """SteamCMD in its own window, asking Justin for the password and Steam Guard code. Jarvis reads nothing."""
        account = self._account(account)
        if not self.installed():
            raise SteamError("SteamCMD isn't installed yet")
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if self.windows else 0
        self.popen([str(self.exe), "+login", account], cwd=str(self.home), creationflags=flags)
        return {"opened": True, "say": f"SteamCMD's window is open. Type the password for {account} and the Steam "
                                       "Guard code there, wait for 'OK', then type quit."}

    def signed_in(self, account: str) -> dict:
        """Signs in with SteamCMD's saved login token only (no password; nothing to type, so it can't hang)."""
        proc = self._run(["+login", self._account(account), "+info", "+quit"], CHECK_TIMEOUT_S)
        text = proc.stdout + proc.stderr
        if any(s in text for s in _SIGNED_IN) and not any(s in text for s in _NEEDS_SIGNIN[3:]):
            return {"signed_in": True}
        why = next((s for s in _NEEDS_SIGNIN if s in text), "SteamCMD didn't sign in")
        return {"signed_in": False, "why": why}

    def run_build(self, account: str, script: Path, app_id: str) -> dict:
        proc = self._run(["+login", self._account(account), "+run_app_build", str(Path(script).resolve()), "+quit"],
                         UPLOAD_TIMEOUT_S)
        text = proc.stdout + proc.stderr
        result = parse_build_log(text, app_id)
        result.update(exit=proc.returncode, log=text[-3000:])
        if not result["ok"] and any(s in text for s in _NEEDS_SIGNIN):
            result["error"] = "SteamCMD needs Justin to sign in again (steam_signin)"
        return result
