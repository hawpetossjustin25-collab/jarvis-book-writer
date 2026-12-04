"""Suggestions for Jarvis himself: each one becomes a GitHub issue labelled `rsi` in Jarvis Book Writer's repository,
which the self-improver on GitHub builds, tests and ships as an update. Kept on this computer first, so one made
while offline or signed out goes out on the next send. Mixed into the ToolBox; the work is in
jarvis_books.suggestions."""
from __future__ import annotations

import json
from typing import Optional

from jarvis_books.paths import data_dir
from jarvis_books.suggestions import STATE_WORDS, SuggestionBox

S = {"type": "STRING"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


SUGGESTION_DECLARATIONS = [
    _decl("rsi_suggest", "Send a suggestion for improving Jarvis Book Writer itself to its self-improver (RSI) on "
          "GitHub, in the author's own words. It is filed as an issue, then built, tested and shipped as an "
          "automatic update. If GitHub can't be reached it is kept and sent later.", {"text": S}, ["text"]),
    _decl("rsi_suggestions", "The suggestions sent to Jarvis's self-improver and what happened to each one "
          "(waiting to send, sent, built and shipped, or closed)."),
    _decl("rsi_sign_in", "Open the GitHub sign-in so suggestions can be sent (once; Git Credential Manager keeps it)."),
]
SUGGESTION_WORDS = ("suggest", "suggestion", "self-improver", "self improver", "rsi", "improve yourself",
                    "improve jarvis", "idea for you", "feature request")


class SuggestionTools:
    suggestions: Optional[SuggestionBox] = None  # set by the Studio or tests; made on first use otherwise

    def _box(self) -> SuggestionBox:
        if self.suggestions is None:
            self.suggestions = SuggestionBox(data_dir())
        return self.suggestions

    def describe_suggestion(self, name: str, args: dict) -> str:
        if name == "rsi_suggest":
            return f"send this suggestion to Jarvis's self-improver on GitHub: {str(args.get('text', ''))[:200]}"
        if name == "rsi_sign_in":
            return "open the GitHub sign-in window so suggestions can be sent"
        return ""

    @staticmethod
    def _shown(item: dict) -> dict:
        return {**item, "status": STATE_WORDS.get(item.get("state", ""), item.get("state", ""))}

    def _t_rsi_suggest(self, text: str) -> dict:
        box = self._box()
        item = box.add(text)
        synced = box.sync()
        mine = next((i for i in synced.get("items", []) if i["id"] == item["id"]), item)
        return {"ok": True, "suggestion": self._shown(mine), "sent": mine["state"] != "unsent",
                "why": "" if synced.get("ok") else synced.get("why", "")}

    def _t_rsi_suggestions(self) -> dict:
        box = self._box()
        synced = box.sync()
        items = synced.get("items") or box.items()
        return {"ok": True, "suggestions": [self._shown(i) for i in items],
                "why": "" if synced.get("ok") else synced.get("why", "")}

    def _t_rsi_sign_in(self) -> dict:
        box = self._box()

        def run(progress=None, cancel=None) -> str:  # waits for the browser sign-in: never on the window's thread
            synced = box.sync(interactive=True, cancel=cancel)
            return json.dumps({"ok": bool(synced.get("ok")), "why": synced.get("why", ""),
                               "suggestions": [self._shown(i) for i in synced.get("items", [])]})
        jobs = getattr(self, "jobs", None)
        if jobs is None:
            return json.loads(run())
        job = jobs.submit("suggestions", "Sign in to GitHub for suggestions", run)
        return {"started": True, "job_id": job.id, "next": "finish the GitHub sign-in in the browser; check job_status"}
