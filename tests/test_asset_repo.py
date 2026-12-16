"""The asset repository and the asset factory."""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest

from jarvis_books.assetrepo import AssetRepoError, AssetRepository
from jarvis_books.assetrepo.factory import AssetFactory, check_file, fits
from jarvis_books.assetrepo.repo import REVIEW, bump, kind_of, license_of


def png(path: Path, w: int = 4, h: int = 4, colour=(200, 40, 40)) -> Path:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes(colour) * w for _ in range(h))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return path


def glb(path: Path, size: float = 1.0) -> Path:
    """A real one-triangle glTF binary."""
    pos = struct.pack("<9f", 0, 0, 0, size, 0, 0, 0, size, 0)
    idx = struct.pack("<3H", 0, 1, 2) + b"\x00\x00"
    binary = pos + idx
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
           "buffers": [{"byteLength": len(binary)}],
           "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 36},
                           {"buffer": 0, "byteOffset": 36, "byteLength": 6}],
           "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                          "min": [0, 0, 0], "max": [size, size, 0]},
                         {"bufferView": 1, "componentType": 5123, "count": 3, "type": "SCALAR"}]}
    js = json.dumps(doc).encode()
    js += b" " * (-len(js) % 4)
    body = struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(binary), b"BIN\x00") + binary
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body)
    return path


@pytest.fixture
def repo(tmp_path):
    r = AssetRepository(tmp_path / "home")
    yield r
    r.close()


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "games" / "Starship Outbreak"
    folder.mkdir(parents=True)
    (folder / "project.godot").write_text("config_version=5\n")
    return folder


def test_licences_are_never_made_up():
    assert license_of("CC0") == "cc0" and license_of("original") == "original" and license_of("CC BY 4.0") == "cc-by"
    for unsure in ("", "free", "found it online", "MIT?", "all rights reserved"):
        assert license_of(unsure) == REVIEW
    assert bump("1.0.0") == "1.1.0" and bump("1.4.0", major=True) == "2.0.0"
    assert kind_of(Path("a.glb")) == "3d" and kind_of(Path("a.PNG")) == "image"
    with pytest.raises(AssetRepoError):
        kind_of(Path("virus.exe"))


def test_adding_gives_a_permanent_id_full_record_and_a_manifest(repo, tmp_path):
    src = glb(tmp_path / "in" / "regulator.glb")
    out = repo.add(src, "Plasma Regulator", "Engineering", "Original machine", tags="engineering, machinery",
                   license="original", generator="TripoSR")
    assert out["added"] and out["asset_id"] == "ZG-3D-ENGINEERING-000001"
    a = out["asset"]
    assert a["version"] == "1.0.0" and a["license"] == "original" and a["releasable"]
    assert a["tags"] == ["engineering", "machinery"] and Path(a["file"]).is_file() and len(a["sha256"]) == 64
    assert src.is_file()  # copied, never moved
    manifest = json.loads((repo.manifests / f"{a['id']}.json").read_text())
    assert manifest["generator"] == "TripoSR" and manifest["versions"][0]["sha256"] == a["sha256"]
    second = repo.add(png(tmp_path / "in" / "panel.png"), "Wall panel", "Engineering", license="cc0")
    assert second["asset_id"] == "ZG-IMAGE-ENGINEERING-000001"
    same_bytes = repo.add(glb(tmp_path / "other" / "copy.glb"), "Other", "Engineering")
    assert same_bytes["duplicate"] and same_bytes["asset_id"] == "ZG-3D-ENGINEERING-000001"
    look_alike = repo.add(glb(tmp_path / "big.glb", 2.0), "Plasma Regulator large", "Engineering", license="original")
    assert look_alike["asset_id"] == "ZG-3D-ENGINEERING-000002" and look_alike["similar"] == [a["id"]]


def test_unknown_licence_is_flagged_and_kept_out_of_release_builds(repo, tmp_path, game):
    out = repo.add(png(tmp_path / "found.png"), "Found texture", "Walls", license="found it online")
    assert out["license"] == REVIEW and "license_review_required" in out["warning"]
    assert not out["asset"]["releasable"]
    assert repo.search("texture", releasable_only=True) == []
    with pytest.raises(AssetRepoError, match="licence needs checking"):
        repo.use(out["asset_id"], game, release=True)
    assert repo.use(out["asset_id"], game)["used"]  # fine while developing
    repo.set_license(out["asset_id"], "cc0", "https://example.org/texture")
    assert repo.use(out["asset_id"], game, release=True)["used"]


def test_versions_never_overwrite_and_restore_makes_a_new_version(repo, tmp_path):
    a = repo.add(png(tmp_path / "v1.png", colour=(1, 2, 3)), "Hull", "Ship", license="original")["asset_id"]
    first_file = Path(repo.get(a)["file"])
    v2 = repo.add_version(a, png(tmp_path / "v2.png", colour=(9, 9, 9)), "brighter")
    assert v2["version"] == "1.1.0" and first_file.is_file()
    assert repo.add_version(a, png(tmp_path / "v3.png", colour=(5, 5, 5)), major=True)["version"] == "2.0.0"
    assert repo.restore(a, "1.0.0")["version"] == "2.1.0"
    info = repo.info(a)
    assert [v["version"] for v in info["versions"]] == ["1.0.0", "1.1.0", "2.0.0", "2.1.0"]
    assert info["sha256"] == info["versions"][0]["sha256"] and first_file.is_file()
    with pytest.raises(AssetRepoError):
        repo.add_version(a, glb(tmp_path / "m.glb"))  # a picture asset can't become a model
    with pytest.raises(AssetRepoError):
        repo.restore(a, "9.9.9")


def test_search_finds_by_words_kind_and_category(repo, tmp_path):
    repo.add(glb(tmp_path / "rifle.glb"), "Pulse rifle", "Weapons", "Energy rifle with a blue glow", "weapon",
             license="original")
    repo.add(png(tmp_path / "floor.png"), "Deck floor plates", "Ship", "Worn metal floor", "floor", license="cc0")
    assert [a["name"] for a in repo.search("rifle")] == ["Pulse rifle"]
    assert [a["name"] for a in repo.search("metal")] == ["Deck floor plates"]
    assert [a["name"] for a in repo.search("", kind="3d")] == ["Pulse rifle"]
    assert [a["name"] for a in repo.search("", category="ship")] == ["Deck floor plates"]
    assert repo.search('"; DROP TABLE assets; --') == []
    assert repo.count()["assets"] == 2


def test_using_an_asset_copies_it_into_the_game_and_logs_it(repo, tmp_path, game):
    a = repo.add(glb(tmp_path / "door.glb"), "Blast door", "Ship", license="original")["asset_id"]
    used = repo.use(a, game, requester="slot 1")
    assert used["path"] == f"res://assets/library/{a}/door.glb" and Path(used["file"]).is_file()
    library = json.loads((game / "assets/library/library.json").read_text())
    assert library[a]["license"] == "original" and library[a]["requested_by"] == "slot 1"
    assert repo.usage(a)[0]["game"] == str(game.resolve()) and repo.info(a)["used_by"]
    with pytest.raises(AssetRepoError):
        repo.use(a, tmp_path / "not a game")


def test_checks_are_recorded_and_a_failed_check_blocks_release(repo, tmp_path, game):
    good = repo.add(glb(tmp_path / "ok.glb"), "Crate", "Props", license="original")["asset_id"]
    assert repo.validate(good, check_file)["state"] == "approved"
    bad_file = tmp_path / "bad.glb"
    bad_file.write_bytes(b"glTF not really")
    bad = repo.add(bad_file, "Broken", "Props", license="original")["asset_id"]
    result = repo.validate(bad, check_file)
    assert result["state"] == "failed" and "FAILED" in result["detail"]
    assert not repo.get(bad)["releasable"]
    with pytest.raises(AssetRepoError, match="failed its last check"):
        repo.use(bad, game, release=True)
    crash = repo.validate(good, lambda p: 1 / 0)
    assert crash["state"] == "failed" and "crashed" in crash["detail"]


def test_the_catalog_rebuilds_from_manifests_and_files(tmp_path):
    repo = AssetRepository(tmp_path / "home")
    a = repo.add(glb(tmp_path / "a.glb"), "Console", "Bridge", tags="bridge", license="original")["asset_id"]
    repo.add_version(a, glb(tmp_path / "b.glb", 3.0), "taller")
    repo.validate(a, check_file)
    repo.close()
    folder = tmp_path / "home/asset_repository"
    for name in ("catalog.db", "catalog.db-wal", "catalog.db-shm"):
        (folder / name).unlink(missing_ok=True)
    (folder / "manifests" / "ZG-3D-BROKEN-000001.json").write_text("{not json")
    again = AssetRepository(tmp_path / "home")
    assert again.count()["assets"] == 0
    out = again.rebuild()
    assert out["rebuilt"] == 1 and out["skipped"][0].startswith("ZG-3D-BROKEN-000001.json")
    rec = again.info(a)
    assert rec["validation"] == "approved" and rec["version"] == "1.1.0" and len(rec["versions"]) == 2
    assert again.search("console")[0]["id"] == a
    assert again.add(glb(tmp_path / "c.glb", 4.0), "Chair", "Bridge", license="original")["asset_id"] == \
        "ZG-3D-BRIDGE-000002"  # never reuses an id
    again.close()


def test_requests_queue_once_and_survive_a_crash(repo):
    first = repo.request("G", "rusty pipe", "3d")
    assert repo.request("G", "Rusty pipe", "3d") == {"queued": True, "request_id": first["request_id"],
                                                      "already": True}
    assert repo.take_request()["id"] == first["request_id"]
    with pytest.raises(AssetRepoError):
        repo.request("G", "", "3d")
    with pytest.raises(AssetRepoError):
        repo.request("G", "a song", "audio")
    home = repo.root.parent
    repo.close()
    again = AssetRepository(home)
    assert again.requests("queued")[0]["id"] == first["request_id"]  # half-done when it crashed: back in line
    again.close()


class Kit:
    def __init__(self, images=True, models=True, fail=None):
        self.images, self.models, self.fail, self.calls = images, models, fail, []

    def images_ready(self):
        return self.images

    def models_ready(self):
        return self.models

    def image(self, prompt, out, kind="picture", seed=-1):
        self.calls.append(("image", kind))
        if self.fail:
            raise RuntimeError(self.fail)
        png(Path(out), 8, 8, colour=(len(prompt) % 255, 10, 10))
        return {"ok": True, "picture": str(out), "prompt": f"{prompt}, game asset"}

    def model(self, image, out, height=2.0, resolution=160):
        self.calls.append(("model", Path(image).suffix))
        glb(Path(out), 1.5)
        return {"ok": True}


def factory(repo, game, kit):
    said = []
    return AssetFactory(repo, kit, lambda name: game if name else None, notify=said.append), said


def test_the_factory_makes_checks_stores_and_delivers_a_new_3d_asset(repo, game):
    kit = Kit()
    f, said = factory(repo, game, kit)
    repo.request(str(game), "a dented medical cabinet with a red cross", "3d", "Medical", requester="slot 2")
    assert f.waiting() == 1
    out = f.tick()
    assert out["check"]["state"] == "approved"
    assert out["used"]["path"].startswith("res://assets/library/ZG-3D-MEDICAL-000001/")
    model = repo.info(out["made"])
    assert model["license"] == "original" and model["generator"].startswith("TripoSR")
    assert model["prompt"].endswith("game asset") and repo.get(model["parent"])["kind"] == "image"
    assert kit.calls == [("image", "object"), ("model", ".png")]
    assert repo.requests()[0]["status"] == "done" and "made ZG-3D-MEDICAL-000001" in said[0]
    assert f.tick() is None and not (repo.root / "work" / "request-1").exists()


def test_the_factory_reuses_an_approved_asset_that_fits(repo, game, tmp_path):
    a = repo.add(glb(tmp_path / "c.glb"), "Medical cabinet", "Medical", "dented cabinet with a red cross",
                 license="original")["asset_id"]
    repo.validate(a, check_file)
    kit = Kit()
    f, _ = factory(repo, game, kit)
    repo.request(str(game), "dented medical cabinet, red cross", "3d")
    out = f.tick()
    assert out["reused"] == a and kit.calls == [] and out["used"]["asset_id"] == a


def test_the_factory_waits_for_the_makers_and_retries_failures_a_few_times(repo, game):
    f, _ = factory(repo, game, Kit(images=False))
    repo.request(str(game), "a wall texture of riveted steel", "texture")
    assert f.tick()["waiting"] and repo.requests()[0]["status"] == "queued"
    f, _ = factory(repo, game, Kit(fail="out of memory"))
    outs = [f.tick() for _ in range(3)]
    assert [o.get("retry") for o in outs] == [True, True, False] and outs[-1]["error"] == "out of memory"
    assert repo.requests()[0]["status"] == "failed" and f.tick() is None


def test_how_well_an_asset_fits_a_request():
    asset = {"name": "Medical cabinet", "description": "dented, red cross", "tags": ["medical"]}
    assert fits("a dented medical cabinet", asset) == 1.0
    assert fits("a pulse rifle", asset) == 0.0


def test_films_get_assets_too_in_their_own_project_folder(repo, tmp_path):
    film = tmp_path / "AceBot Films" / "Night Shift"
    film.mkdir(parents=True)
    frame = repo.add(png(tmp_path / "frame.png"), "Storyboard frame: hangar at night", "Storyboard",
                     license="original")["asset_id"]
    used = repo.use(frame, film, requester="AceBot Films")
    assert used["path"] == str(film / "assets/library" / frame / "frame.png") and Path(used["file"]).is_file()
    assert repo.usage(frame)[0]["game"] == str(film.resolve())
    listed = json.loads((film / "assets/library/library.json").read_text())
    assert listed[frame]["path"] == used["path"]
    clip = tmp_path / "shot.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    assert repo.add(clip, "Shot 1", "Shots", license="original")["asset"]["kind"] == "video"
    with pytest.raises(AssetRepoError):
        repo.use(frame, Path("relative/folder"))


def test_the_factory_delivers_a_film_request_into_the_film_folder(repo, tmp_path):
    film = tmp_path / "AceBot Films" / "Night Shift"
    film.mkdir(parents=True)
    f = AssetFactory(repo, Kit(), lambda name: Path(name) if Path(name).is_dir() else None)
    repo.request(str(film), "a rain-soaked city street background at night", "image", "Backgrounds",
                 requester="AceBot Films")
    out = f.tick()
    assert out["check"]["state"] == "approved" and Path(out["used"]["file"]).parent.parent == film / "assets/library"
