"""Jarvis's Steam tools (mixed into the ToolBox): a game's Steam settings, SteamCMD, Justin's one-time sign-in, and
uploading a game's Windows export to its beta branch. Releasing to buyers stays Justin's click in Steamworks."""
from __future__ import annotations

import functools
from typing import Optional

from jarvis_books.insaneprime.workspace import InsanePrimeError
from jarvis_books.openclaw import BUSINESS

from jarvis_books.steam.build import SteamApp, SteamError, check_content, load_app, save_app, write_build_script

S = {"type": "STRING"}
GAME = {"type": "STRING", "description": "Which game: an InsanePrime game's name or folder."}
STEAM_WORDS = ("steam", "steamworks", "steamcmd", "upload my game", "sell my game", "publish my game")
EXPORT_DIR = "exports/steam/windows"
BUILD_DIR = "exports/steam/build"


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


STEAM_DECLARATIONS = [
    _decl("steam_status", "Where a game stands for Steam: SteamCMD installed, the game's App ID, depot, build "
          "account and beta branch, and its last Windows export.", {"game": GAME}),
    _decl("steam_setup", "Save a game's Steam settings from Steamworks: app_id, depot_id (its Windows depot), "
          "account (the Steam build account's name, never a password) and branch (the beta branch builds go live "
          "on; default 'testing').", {"game": GAME, "app_id": S, "depot_id": S, "account": S, "branch": S},
          ["game", "app_id", "depot_id", "account"]),
    _decl("steam_install", "Install Valve's SteamCMD (the upload tool) into Jarvis's folder, checked as Valve's."),
    _decl("steam_signin", "Open SteamCMD's window so the author types the build account's password and Steam Guard "
          "code himself (once; Jarvis never sees them). Then steam_status says whether it's signed in.",
          {"account": S}, ["account"]),
    _decl("steam_upload", "Export a game for Windows and upload it to Steam with SteamCMD, set live on its beta "
          "branch only (never the store's default branch). Runs in the background; the BuildID comes back on "
          "Telegram.", {"game": GAME, "note": S}, ["game"]),
]


def _plain_errors(fn):
    """A Steam or game problem comes back as {'error': ...} in plain words, not as a crash in the log."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (SteamError, InsanePrimeError) as exc:
            return {"error": str(exc)}
    return wrapper


class SteamTools:
    """Mixed into ToolBox; `self.steam` (a SteamCmd) is set by the Studio, the game hub is `self.insaneprime`."""
    steam = None

    def _steam(self):
        if self.steam is None:
            raise SteamError("Steam isn't part of this Jarvis")
        return self.steam

    def _steam_game(self, game: str):
        hub = getattr(self, "insaneprime", None)
        if hub is None:
            raise SteamError("InsanePrime isn't part of this Jarvis")
        return hub.find_project(game)

    @_plain_errors
    def _t_steam_status(self, game: str = "") -> dict:
        steam = self._steam()
        out: dict = {"steamcmd": str(steam.exe) if steam.installed() else "not installed"}
        if game or getattr(self, "insaneprime", None) is not None:
            project = self._steam_game(game)
            app = load_app(project.root)
            out["game"] = project.name
            out["steam"] = vars(app) if app else "not set up (steam_setup)"
            export = project.root / EXPORT_DIR
            out["windows_export"] = str(export) if export.is_dir() else "none yet"
            if app and steam.installed():
                out.update(steam.signed_in(app.account))
        return out

    @_plain_errors
    def _t_steam_setup(self, game: str, app_id: str, depot_id: str, account: str, branch: str = "") -> dict:
        project = self._steam_game(game)
        app = SteamApp(app_id, depot_id, account, branch)
        path = save_app(project.root, app)
        return {"saved": str(path), "game": project.name, **vars(app)}

    @_plain_errors
    def _t_steam_install(self) -> dict:
        steam = self._steam()
        job = self.jobs.submit("steam", "Installing SteamCMD", lambda progress, cancel: steam.install(progress))
        return {"started": True, "job_id": job.id, "say": "Installing Valve's SteamCMD."}

    @_plain_errors
    def _t_steam_signin(self, account: str) -> dict:
        return self._steam().open_signin(account)

    @_plain_errors
    def _t_steam_upload(self, game: str, note: str = "") -> dict:
        steam = self._steam()
        project = self._steam_game(game)
        app = load_app(project.root)
        if app is None:
            raise SteamError(f"{project.name} has no Steam settings yet: run steam_setup with its App ID and depot")
        if not steam.installed():
            raise SteamError("SteamCMD isn't installed yet (steam_install)")
        notify = getattr(self, "openclaw_notify", None) or (lambda text: None)
        apps = self.studio_apps.for_game(str(project.root))

        def upload(progress, cancel):
            from jarvis_books.insaneprime.workspace import log_activity
            from jarvis_books.studio_apps.proc import cancelling
            with cancelling(cancel):
                progress(0.1, "Checking the Steam sign-in")
                who = steam.signed_in(app.account)
                if not who["signed_in"]:
                    raise SteamError(f"SteamCMD isn't signed in as {app.account} ({who['why']}): run steam_signin")
                progress(0.2, "Exporting the game for Windows")
                export = project.root / EXPORT_DIR
                if project.root.resolve() not in export.resolve().parents:
                    raise SteamError(f"{export} leads outside the game's folder; Steam would get the wrong files")
                exe = export / f"{project.name}.exe"
                made = apps.godot().export("Windows Desktop", str(exe))
                if not made["ok"]:
                    raise SteamError(made.get("error") or "Godot's Windows export failed: " + made["output"][-500:])
                files = check_content(export)
                progress(0.4, f"Uploading {len(files)} files to Steam")
                script = write_build_script(app, export, project.root / BUILD_DIR, note or f"{project.name} by {BUSINESS}")
                result = steam.run_build(app.account, script, app.app_id)
            log_activity(project.root, "steam_upload", result["ok"], result.get("build_id") or result.get("error"))
            if not result["ok"]:
                notify(f"Steam upload of {project.name} failed: {result['error']}")
                raise SteamError(result["error"])
            notify(f"{project.name} is on Steam: BuildID {result['build_id']}, live on the '{app.branch}' beta branch. "
                   "Buyers don't get it until you set it live on the default branch in Steamworks.")
            return {"game": project.name, "build_id": result["build_id"], "branch": app.branch, "files": len(files)}
        job = self.jobs.submit("steam", f"Uploading {project.name} to Steam", upload)
        return {"started": True, "job_id": job.id,
                "say": f"Exporting {project.name} and uploading it to Steam's '{app.branch}' branch."}
