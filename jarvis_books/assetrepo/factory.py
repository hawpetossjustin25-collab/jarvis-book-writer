"""The asset factory: works through the repository's asset requests one at a time. An approved asset that already
fits is reused; otherwise the free picture maker (SDXS) and image-to-3D maker (TripoSR) on this computer make a new
one. It is checked (geometry for models, image integrity for pictures), stored with its prompt and licence
("original": made here), and copied into the game that asked for it."""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.assetrepo.repo import AssetRepoError, AssetRepository

CREATOR = "Zubzero Studio asset factory"
PICTURE_MAKER = "SDXS-512 DreamShaper (free, on this computer)"
MODEL_MAKER = "TripoSR (free, on this computer)"
MAX_TRIES = 3
REUSE_SHARE = 0.6  # an existing asset is reused when it names at least this share of the request's words
_STOP = {"a", "an", "the", "of", "with", "and", "for", "to", "in", "on", "game", "asset", "model", "3d", "picture"}


def check_file(path: Path) -> tuple[bool, str]:
    """The quality suite's own checks: mesh geometry for models, image integrity for pictures."""
    from jarvis_books.quality.assets import mesh_geometry, texture_image
    suffix = path.suffix.lower()
    if suffix in (".glb", ".gltf"):
        c = mesh_geometry(path)
    elif suffix in (".png", ".jpg", ".jpeg"):
        c = texture_image(path)
    else:
        return True, "no automatic check for this file type"
    return c.state.startswith("PASSED"), f"{c.state}: {c.actual}"


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 1}


def fits(request: str, asset: dict) -> float:
    want = words(request)
    if not want:
        return 0.0
    have = words(f"{asset['name']} {asset.get('description', '')} {' '.join(asset.get('tags', []))}")
    return len(want & have) / len(want)


class AssetFactory:
    def __init__(self, repo: AssetRepository, kit, game_folder: Callable[[str], Optional[Path]],
                 check: Callable[[Path], tuple[bool, str]] = check_file,
                 notify: Optional[Callable[[str], object]] = None, components=None,
                 godot: Callable[[], Optional[str]] = lambda: None):
        self.repo = repo
        self.kit = kit
        self.game_folder = game_folder
        self.check = check
        self.notify = notify
        self.components = components  # the Universal Creative Component Engine (components.py), when connected
        self.godot = godot

    def waiting(self) -> int:
        """Requests in line, plus one when the component engine has (or just lined up) work."""
        queued = len(self.repo.requests("queued"))
        if queued or self.components is None:
            return queued
        return int(self.components.find_work())

    def learn(self, project: Path, license: str = "") -> Optional[dict]:
        """Lines up a game or film the slots just improved, so its new parts join the component catalog."""
        if self.components is None:
            return None
        return self.components.enqueue("scan_project", str(project), {"license": license})

    def tick(self) -> Optional[dict]:
        """Fills the next request, or else does one bounded piece of component work (take one asset apart, scan
        the next batch of a project, or check one found part in Godot); None when there's nothing to do."""
        req = self.repo.take_request()
        if req is None:
            if self.components is not None and self.components.find_work():
                return self.components.tick(self.godot())
            return None
        try:
            return self._fill(req)
        except AssetRepoError as exc:
            self.repo.finish_request(req["id"], error=str(exc))
            return {"request_id": req["id"], "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - one bad request never stops the factory
            retry = req["tries"] + 1 < MAX_TRIES
            self.repo.finish_request(req["id"], error=str(exc), retry=retry)
            return {"request_id": req["id"], "error": str(exc), "retry": retry}

    def _fill(self, req: dict) -> dict:
        kind = "3d" if req["kind"] == "3d" else "image"
        game = self.game_folder(req["game"]) if req["game"] else None
        best = max(self.repo.search(req["description"], kind=kind, releasable_only=True, limit=10),
                   key=lambda a: fits(req["description"], a), default=None)
        if best is not None and fits(req["description"], best) >= REUSE_SHARE:
            used = self.repo.use(best["id"], game, requester=req["requester"]) if game else None
            self.repo.finish_request(req["id"], asset_id=best["id"])
            return {"request_id": req["id"], "reused": best["id"], "used": used}
        if not self.kit.images_ready() or (kind == "3d" and not self.kit.models_ready()):
            self.repo.finish_request(req["id"], error="waiting for the free asset makers to be installed "
                                                      "(assets_install)", retry=True, counted=False)
            return {"request_id": req["id"], "waiting": "asset makers not installed"}
        work = self.repo.root / "work" / f"request-{req['id']}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        try:
            made = self._make(req, kind, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        asset_id = made["asset_id"]
        checked = self.repo.validate(asset_id, self.check)
        used = None
        if checked["state"] == "approved" and game:
            used = self.repo.use(asset_id, game, requester=req["requester"])
        self.repo.finish_request(req["id"], asset_id=asset_id,
                                 error="" if checked["state"] == "approved" else checked["detail"])
        if self.components is not None and checked["state"] == "approved":
            self.components.enqueue("scan_asset", asset_id)
        out = {"request_id": req["id"], "made": asset_id, "check": checked, "used": used}
        if self.notify is not None:
            try:
                self.notify(f"Asset factory made {asset_id} ({req['description'][:80]}) for "
                            f"{req['game'] or 'the repository'}: check {checked['state']}.")
            except Exception:  # noqa: BLE001 - a lost Telegram message never stops the factory
                pass
        return out

    def _make(self, req: dict, kind: str, work: Path) -> dict:
        name = req["description"][:80]
        picture_kind = req["kind"] if req["kind"] in ("texture", "sky") else ("object" if kind == "3d" else "picture")
        pic = work / f"{_file_stem(name)}.png"
        drawn = self.kit.image(req["description"], pic, kind=picture_kind)
        picture = self.repo.add(pic, name if kind == "image" else f"{name} (reference picture)", req["category"],
                                req["description"], tags=sorted(words(req["description"])), license="original",
                                creator=CREATOR, generator=PICTURE_MAKER, prompt=drawn.get("prompt", ""))
        if kind == "image":
            return picture
        glb = work / f"{_file_stem(name)}.glb"
        self.kit.model(pic, glb)
        return self.repo.add(glb, name, req["category"], req["description"], tags=sorted(words(req["description"])),
                             license="original", creator=CREATOR, generator=MODEL_MAKER,
                             prompt=drawn.get("prompt", ""), parent=picture["asset_id"])


def _file_stem(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:48] or "asset"
