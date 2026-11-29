"""Jarvis's GitHub scout tools: find projects that would make him better, take just the parts he needs into the
parts catalog (the download is deleted), and build a stored part into himself as a self-upgrade. Mixed into the
ToolBox; the work is in jarvis_books.scout."""
from __future__ import annotations

import json
from typing import Optional

from jarvis_books.scout import GitHubScout
from jarvis_books.scout.scout import part_budget

S = {"type": "STRING"}
I = {"type": "INTEGER"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


SCOUT_DECLARATIONS = [
    _decl("scout_github", "Search GitHub now for projects that would make Jarvis better and rank them (stars, recent "
          "work, a licence that allows copying parts, fit). need is what to look for; leave it out to search the "
          "watched topics and what Jarvis couldn't do.", {"need": S}),
    _decl("scout_finds", "Show the best projects the GitHub scout has found, best first.", {"limit": I}),
    _decl("scout_watch", "Add a kind of project for the GitHub scout to keep looking for every day.", {"topic": S},
          ["topic"]),
    _decl("scout_skip", "Stop showing a project the scout found.", {"repo": S}, ["repo"]),
    _decl("take_part", "Take only the files Jarvis needs from a GitHub project into the parts catalog: downloads the "
          "latest commit, keeps those files with the licence and credit notice, then deletes the download. paths is "
          "a comma-separated list of files or folders in the project (read it with github_read first). Only for "
          "MIT, BSD, Apache and similar licences.",
          {"repo": S, "paths": S, "name": S, "summary": S, "tags": S}, ["repo", "paths", "name"]),
    _decl("find_parts", "Search the parts catalog: code Jarvis took from GitHub projects before, kept for reuse.",
          {"query": S}),
    _decl("read_part", "Read a part from the parts catalog (its source, licence and files).", {"part": S}, ["part"]),
    _decl("use_part", "Build a part from the catalog into Jarvis as a self-upgrade (tested until everything passes, "
          "then installed after a yes). goal says what it should let Jarvis do. files picks some of the part's "
          "files when it's too big to build at once.", {"part": S, "goal": S, "files": {"type": "ARRAY", "items": S}},
          ["part", "goal"]),
    _decl("forget_part", "Delete a part from the parts catalog.", {"part": S}, ["part"]),
]
SCOUT_WORDS = ("github", "scout", "project", "projects", "repo", "repos", "part", "parts", "catalog", "clone",
               "better", "improve", "open source", "library")


class ScoutTools:
    scout: Optional[GitHubScout] = None  # set by the Studio

    def _scout(self) -> GitHubScout:
        if self.scout is None:
            raise ValueError("the GitHub scout isn't running")
        return self.scout

    def _t_scout_github(self, need: str = "") -> dict:
        out = self._scout().scan(need)
        out.pop("results", None)  # "best" is what the author sees; the full list is for the daily alert
        return out

    def _t_scout_finds(self, limit: int = 5) -> dict:
        s = self._scout()
        return {"projects": s.best(max(1, min(int(limit or 5), 20))), "catalog": s.catalog.stats()}

    def _t_scout_watch(self, topic: str) -> dict:
        return self._scout().watch(topic)

    def _t_scout_skip(self, repo: str) -> dict:
        return self._scout().skip(repo)

    def _t_take_part(self, repo: str, paths: str, name: str, summary: str = "", tags: str = "") -> dict:
        s = self._scout()
        plist = [p for p in paths.replace("\n", ",").split(",") if p.strip()]
        tlist = [t.strip().lower() for t in tags.split(",") if t.strip()]
        run = lambda progress, cancel: json.dumps(s.take(repo, plist, name, summary, tlist, progress, cancel))
        jobs = getattr(self, "jobs", None)
        if jobs is None:
            return json.loads(run(lambda p, m: None, None))
        job = jobs.submit("scout", f"Take '{name}' from {repo}"[:100], run)
        return {"started": True, "job_id": job.id, "next": "check job_status for the result"}

    def _t_find_parts(self, query: str = "") -> dict:
        c = self._scout().catalog
        return {"parts": [{k: p[k] for k in ("id", "name", "repo", "license", "summary", "tags", "files", "used")}
                          for p in c.search(query)], "catalog": c.stats()}

    def _t_read_part(self, part: str) -> dict:
        return self._scout().catalog.read(part)

    def _t_use_part(self, part: str, goal: str, files: Optional[list[str]] = None) -> dict:
        s = self._scout()
        engine = getattr(self.upgrader, "engine", None) if self.upgrader is not None else None
        request = s.upgrade_request(part, goal, files, part_budget(engine))
        started = self._t_build_upgrade(request=request)
        s.catalog.mark_used(part)
        return {**started, "part": s.catalog.need(part)["name"]}

    def _t_forget_part(self, part: str) -> dict:
        return self._scout().catalog.remove(part)

    def describe_scout(self, name: str, args: dict) -> str:
        f = lambda k: str(args.get(k, ""))[:120]
        return {
            "take_part": f"download {f('repo')} for a moment, keep {f('paths')} (with its licence) as the part "
                         f"'{f('name')}' in the parts catalog, then delete the download",
            "use_part": f"build the part '{f('part')}' into Jarvis as a self-upgrade: {f('goal')}",
            "forget_part": f"delete the part '{f('part')}' from the parts catalog",
        }.get(name, "")
