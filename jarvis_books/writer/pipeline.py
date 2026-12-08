"""The multi-agent writing pipeline.

architect (book plan + bible) -> outliner (chapter outline on a beat sheet) -> scene planner ->
writer (scene groups sized to the model's output budget) -> continuity checks + editor -> reviser
-> curator (canon/story-state update). Only accepted chapters update the story bible.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from jarvis_books.craft import get_structure, match_genre
from jarvis_books.craft.structures import STRUCTURES
from jarvis_books.craft.manuscript import SCENE_BREAK
from jarvis_books.llm.errors import LLMError
from jarvis_books.llm.models import LLMRequest, PromptSection
from jarvis_books.memory.context import ContextBuilder
from jarvis_books.memory.index import StoryIndex
from jarvis_books.storage.library import Library
from jarvis_books.storage.models import Book, Chapter
from jarvis_books.text import truncate_words, word_count
from jarvis_books.writer import prompts, schemas
from jarvis_books.writer.continuity import check_chapter

log = logging.getLogger(__name__)
Progress = Callable[[float, str], None]


MAX_CHAPTERS = 8000  # a book (or long serial) can be this long; writing runs continuously to the end
OUTLINE_BATCH = 25  # chapters outlined per call: a long book is outlined ahead of the writing, batch by batch
WAIT_KINDS = ("rate", "quota", "unavailable", "overload", "network")
ODD_TRIES = 3  # an unexplained error (e.g. a garbled answer) is retried a few times, not waited out for a day
WAITS_S = (60, 300, 900, 1800)  # when neither brain answers: wait, then retry the step (finished chapters stay saved)
MAX_WAITS = 60  # about a day of waiting (Gemini's daily limit resets) before a run gives up


class Cancelled(Exception):
    pass


class BookWriter:
    def __init__(self, library: Library, engine, index: StoryIndex, context: Optional[ContextBuilder] = None,
                 researcher: Optional[Any] = None):
        self.library = library
        self.engine = engine
        self.index = index
        self.context = context or ContextBuilder(library, index, researcher=researcher)
        if researcher is not None and getattr(self.context, "researcher", None) is None:
            self.context.researcher = researcher
        self.researcher = researcher or getattr(self.context, "researcher", None)
        self.guidance: Optional[Callable[[Optional[str]], str]] = None  # Jarvis's lessons about the author's taste

    def _get_research(self, query: str, limit: int = 5) -> str:
        if hasattr(self.context, "get_research_context"):
            text = self.context.get_research_context(query, limit=limit)
            if text:
                return text
        res = self.researcher or getattr(self.context, "researcher", None)
        if not res or not (query or "").strip():
            return ""
        try:
            hits = res.search_findings(query, limit=limit) if hasattr(res, "search_findings") else (
                res.findings(query=query, limit=limit) if hasattr(res, "findings") else []
            )
            if not hits:
                return ""
            lines = ["Relevant research findings:"]
            for f in hits:
                url_part = f" ({f['url']})" if f.get("url") else ""
                lines.append(f"- [{f.get('topic', 'General')}] {f.get('title', '')}: {f.get('summary', '')}{url_part}")
            return "\n".join(lines)
        except Exception:
            return ""

    def _system(self, base: str, book_id: Optional[str]) -> str:
        if self.guidance is None:
            return base
        try:
            extra = self.guidance(book_id)
        except Exception:
            log.exception("writing guidance unavailable")
            extra = ""
        return base + ("\n\n" + extra if extra else "")

    # ---- helpers ----------------------------------------------------------------
    @staticmethod
    def _check(cancel: Optional[threading.Event]) -> None:
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    def _config(self):
        return self.engine.get_runtime_configuration()

    @staticmethod
    def _wait(cancel: Optional[threading.Event], seconds: float) -> bool:
        """Sleep, waking early if the job is cancelled. True means cancelled."""
        if cancel is not None:
            return cancel.wait(seconds)
        threading.Event().wait(seconds)
        return False

    def _patiently(self, step: Callable[[], object], what: str, progress: Progress,
                   cancel: Optional[threading.Event]):
        """Run one step of a long run; when no brain can answer (limits, offline), wait and try it again."""
        for attempt in range(MAX_WAITS + 1):
            self._check(cancel)
            try:
                return step()
            except LLMError as exc:
                odd = exc.kind == "unknown" and attempt + 1 < ODD_TRIES
                if (exc.kind not in WAIT_KINDS and not odd) or attempt == MAX_WAITS:
                    raise
                delay = max(WAITS_S[min(attempt, len(WAITS_S) - 1)], float(exc.retry_after_s or 0))
                log.warning("%s failed (%s); retrying in %ss", what, exc, delay)
                progress(-1, f"Waiting to continue {what}: {str(exc)[:160]}. Trying again in "
                             f"{max(1, round(delay / 60))} min (finished chapters are saved).")
                if self._wait(cancel, delay):
                    raise Cancelled()
        raise AssertionError("unreachable")

    def planned_chapters(self, book_id: str) -> int:
        """How long the book will be: the outlined chapters, or more when the author asked for a longer book."""
        book = self.library.get_book(book_id)
        return max(self.library.chapter_count(book_id), int(book.settings.get("planned_chapters") or 0))

    def set_length(self, book_id: str, chapters: int) -> int:
        book = self.library.get_book(book_id)
        have = self.library.chapter_count(book_id)
        chapters = int(chapters)
        if not 1 <= chapters <= MAX_CHAPTERS:
            raise ValueError(f"a book can have 1 to {MAX_CHAPTERS:,} chapters")
        if chapters < have:
            raise ValueError(f"'{book.title}' already has {have:,} outlined chapters; it can only get longer here")
        per = (book.chapter_words_min + book.chapter_words_max) // 2 or 2500
        self.library.update_book(book_id, settings={"planned_chapters": chapters}, target_words=chapters * per,
                                 **({"status": "drafting"} if book.status == "complete" and chapters > have else {}))
        return chapters

    # ---- book planning ------------------------------------------------------------
    def create_book(self, idea: str, title: str = "", genre: str = "", chapters: int = 0,
                    progress: Optional[Progress] = None, cancel: Optional[threading.Event] = None) -> Book:
        progress = progress or (lambda p, m: None)
        profile = match_genre(f"{genre} {idea}")
        progress(0.05, "Designing the story, characters and world")
        research = self._get_research(f"{title} {idea} {genre}".strip())
        brief = []
        if research:
            brief.append(f"Research findings:\n{research}")
        brief.append(f"The author's idea: {idea.strip()}")
        if title:
            brief.append(f"Working title: {title}")
        brief.append(f"Genre guidance: {profile.guidance()}")
        brief.append("Structures to choose from: " + ", ".join(f"{k} ({s.name})" for k, s in STRUCTURES.items()))
        sections = []
        if research:
            sections.append(PromptSection("Research findings", research, 110, True))
        sections.append(PromptSection("Brief", "\n".join(brief), 100, True))
        instruction = ("Design this book. Return the full plan as JSON. Use 4-8 main characters, 3-6 key "
                       "locations, and 3-6 plot threads.")
        if research:
            instruction = f"Research findings:\n{research}\n\n{instruction}"
        plan = self.engine.generate(LLMRequest(
            role="planner", system=self._system(prompts.ARCHITECT, None), json_schema=schemas.BOOK_PLAN, purpose="book plan",
            instruction=instruction, sections=sections,
        )).data
        self._check(cancel)
        n = max(1, min(MAX_CHAPTERS, int(chapters or profile.suggested_chapters)))
        ch_words = profile.target_chapter_words
        book = self.library.create_book(
            title or plan["title"], plan.get("genre") or profile.name, idea.strip(), logline=plan["logline"],
            audience=plan.get("audience") or "adult", pov=plan.get("pov") or profile.default_pov,
            tense=plan.get("tense") or profile.default_tense, structure=plan.get("structure") or profile.structure,
            style_notes=plan.get("style_notes", ""), synopsis=plan.get("synopsis", ""),
            target_words=n * ch_words, chapter_words_min=profile.chapter_words[0],
            chapter_words_max=profile.chapter_words[1], status="planned",
            settings={"themes": plan.get("themes", []), "genre_key": profile.key})
        for c in plan.get("characters", []):
            self.library.upsert_bible(book.id, "character", c["name"], c.get("summary", ""),
                                      {k: c.get(k, "") for k in ("role", "want", "need", "flaw", "arc", "voice")})
        for loc in plan.get("locations", []):
            self.library.upsert_bible(book.id, "location", loc["name"], loc.get("summary", ""))
        for t in plan.get("threads", []):
            self.library.upsert_bible(book.id, "thread", t["name"], t.get("summary", ""), {"status": "open"})
        for theme in plan.get("themes", [])[:5]:
            self.library.upsert_bible(book.id, "theme", str(theme)[:80], str(theme))
        progress(0.5, f"Outlining {n} chapters")
        self.outline_book(book.id, n, cancel=cancel)
        progress(1.0, "Book planned")
        return self.library.get_book(book.id)

    plan_book = create_book

    def outline_book(self, book_id: str, chapters: int, cancel: Optional[threading.Event] = None) -> list[Chapter]:
        chapters = max(1, min(MAX_CHAPTERS, int(chapters)))
        self.library.update_book(book_id, settings={"planned_chapters": chapters})
        if chapters > OUTLINE_BATCH:  # outline the opening now; the rest is outlined as the writing gets there
            self.extend_outline(book_id, cancel=cancel)
            return self.library.list_chapters(book_id)
        book = self.library.get_book(book_id)
        structure = get_structure(book.structure)
        target = (book.chapter_words_min + book.chapter_words_max) // 2 or 2500
        research = self._get_research(f"{book.title} {book.premise} {book.genre}".strip())
        sections = []
        if research:
            sections.append(PromptSection("Research findings", research, 110, True))
        sections.extend([
            PromptSection("Book", self.context.book_brief(book_id), 100, True),
            PromptSection("Story bible", self.context.bible_text(book_id), 80),
            PromptSection("Structure", structure.outline_guide(chapters), 90, True)
        ])
        instruction = (f"Write a chapter-by-chapter outline with exactly {chapters} chapters, numbered 1-{chapters}. "
                       f"Each outline is 3-5 sentences naming who, what happens, what changes and the ending hook. "
                       f"target_words about {target} (shorter for fast chapters, longer for big set pieces).")
        if research:
            instruction = f"Research findings:\n{research}\n\n{instruction}"
        result = self.engine.generate(LLMRequest(
            role="planner", system=self._system(prompts.OUTLINER, book_id), json_schema=schemas.OUTLINE, purpose="outline",
            sections=sections,
            instruction=instruction,
        )).data
        self._check(cancel)
        items = sorted(result["chapters"], key=lambda c: c["number"])
        for i, item in enumerate(items, start=1):
            item["number"] = i
            lo, hi = book.chapter_words_min or 1000, book.chapter_words_max or 6000
            item["target_words"] = max(lo, min(hi, int(item.get("target_words") or target)))
            if item.get("beat"):
                item["outline"] = f"{item['outline']} [Beat: {item['beat']}]"
        return self.library.set_outline(book_id, items)

    def extend_outline(self, book_id: str, cancel: Optional[threading.Event] = None) -> list[dict]:
        """Outline the next batch of a long book, continuing from what is written and the direction set so far."""
        book = self.library.get_book(book_id)
        have, total = self.library.chapter_count(book_id), self.planned_chapters(book_id)
        if have >= total:
            return []
        start, end = have + 1, min(total, have + OUTLINE_BATCH)
        target = (book.chapter_words_min + book.chapter_words_max) // 2 or 2500
        structure = get_structure(book.structure)
        beats = [line for line in structure.outline_guide(total).splitlines()[1:]
                 if start <= int(line.split(":")[0].split()[-1]) <= end]
        beat_text = (f"{structure.name}, over {total:,} chapters. Beats due in chapters {start}-{end}:\n"
                     + "\n".join(beats) if beats else
                     f"{structure.name}, over {total:,} chapters. No major beat falls in chapters {start}-{end}: "
                     "develop the story with complications, subplots, reversals and character turns.")
        research = self._get_research(f"{book.title} {book.premise}".strip())
        sections = []
        if research:
            sections.append(PromptSection("Research findings", research, 110, True))
        sections.extend([
            PromptSection("Book", self.context.book_brief(book_id), 100, True),
            PromptSection("Story bible", self.context.bible_text(book_id), 80),
            PromptSection("Story so far", self.context.story_so_far(book_id, start), 85, trim_from="start"),
            PromptSection("Structure", beat_text, 90, True)
        ])
        if have:
            sections.append(PromptSection("Outline so far", self.context.outline_text(book_id, around=have), 75,
                                          trim_from="start"))
        notes = self.library.list_notes(book_id)[:15]
        if notes:
            sections.append(PromptSection("Author's direction and notes", "\n".join(f"- {n.text}" for n in notes), 95))
        ending = ("These are the last chapters: bring the main threads to their resolution and end the book."
                  if end == total else "The book does not end in these chapters; keep threads moving toward later ones.")
        instruction = (f"Write the chapter-by-chapter outline for chapters {start}-{end} (exactly {end - start + 1} "
                       f"chapters, numbered {start}-{end}) of this {total:,}-chapter book. "
                       + (f"Continue straight on from chapter {have}, following the direction the author set. "
                          if have else "") + ending +
                       f" Each outline is 3-5 sentences naming who, what happens, what changes and the ending hook. "
                       f"target_words about {target}.")
        if research:
            instruction = f"Research findings:\n{research}\n\n{instruction}"
        result = self.engine.generate(LLMRequest(
            role="planner", system=self._system(prompts.OUTLINER, book_id), json_schema=schemas.OUTLINE,
            purpose="outline", sections=sections,
            instruction=instruction,
        )).data
        self._check(cancel)
        items = sorted(result.get("chapters") or [], key=lambda c: int(c.get("number") or 0))[:end - start + 1]
        if not items:
            raise LLMError("the outline came back empty", kind="unknown")
        lo, hi = book.chapter_words_min or 1000, book.chapter_words_max or 6000
        for i, item in enumerate(items, start=start):
            item["number"] = i
            item["target_words"] = max(lo, min(hi, int(item.get("target_words") or target)))
            if item.get("beat"):
                item["outline"] = f"{item['outline']} [Beat: {item['beat']}]"
        self.library.set_outline(book_id, items)
        return items

    # ---- chapters -------------------------------------------------------------------
    def plan_chapter(self, book_id: str, number: int) -> Chapter:
        chapter = self.library.get_chapter(book_id, number)
        target = chapter.target_words or 2500
        query = chapter.outline or chapter.summary or chapter.title
        sections = (self.context.build_context(book_id, number, query=query)
                    if hasattr(self.context, "build_context")
                    else self.context.chapter_sections(book_id, number, query=query))
        data = self.engine.generate(LLMRequest(
            role="planner", system=self._system(prompts.SCENE_PLANNER, book_id), json_schema=schemas.CHAPTER_PLAN, purpose="scene plan",
            sections=sections,
            instruction=f"Plan the scenes for {chapter.heading}. Outline: {chapter.outline}\n"
                        f"Use 2-5 scenes whose target_words add up to about {target}. Give the closing hook.",
        )).data
        plan = data["scenes"]
        for scene in plan:
            scene["target_words"] = max(300, int(scene.get("target_words") or target // max(1, len(plan))))
        plan.append({"hook": data.get("hook", "")})
        return self.library.update_chapter(chapter.id, plan=plan, status="planned")

    plan_scenes = plan_chapter

    @staticmethod
    def group_scenes(scenes: list[dict], words_per_call: int) -> list[list[dict]]:
        """Group consecutive scenes so each writer call stays within the adaptive output budget."""
        groups: list[list[dict]] = []
        current: list[dict] = []
        total = 0
        for scene in scenes:
            words = int(scene.get("target_words") or 800)
            if current and total + words > words_per_call:
                groups.append(current)
                current, total = [], 0
            current.append(scene)
            total += words
        if current:
            groups.append(current)
        return groups

    def draft_chapter(self, book_id: str, number: int, instructions: str = "",
                      progress: Optional[Progress] = None, cancel: Optional[threading.Event] = None) -> Chapter:
        progress = progress or (lambda p, m: None)
        chapter = self.library.get_chapter(book_id, number)
        if not [s for s in chapter.plan if "goal" in s]:
            progress(0.05, f"Planning scenes for {chapter.heading}")
            chapter = self.plan_chapter(book_id, number)
        self._check(cancel)
        scenes = [s for s in chapter.plan if "goal" in s]
        hook = next((s["hook"] for s in chapter.plan if "hook" in s), "")
        config = self._config()
        groups = self.group_scenes(scenes, config.words_per_call)
        parts: list[str] = []
        beats_query = " ".join(s.get("beats", "") or s.get("goal", "") for s in scenes)
        chapter_query = f"{chapter.outline} {chapter.summary} {beats_query}".strip()
        base_sections = (self.context.build_context(book_id, number, query=chapter_query)
                         if hasattr(self.context, "build_context")
                         else self.context.chapter_sections(book_id, number, query=chapter_query))
        for gi, group in enumerate(groups):
            self._check(cancel)
            progress(0.1 + 0.8 * gi / len(groups), f"Writing {chapter.heading} (part {gi + 1} of {len(groups)})")
            target = sum(int(s.get("target_words") or 800) for s in group)
            scene_text = "\n".join(
                f"Scene {scenes.index(s) + 1}: POV {s['pov']}; setting {s['setting']}; goal {s['goal']}; conflict "
                f"{s['conflict']}; outcome {s['outcome']}; beats: {s['beats']} (~{s['target_words']} words)" for s in group)
            sections = list(base_sections) + [PromptSection("Scenes to write now", scene_text, 98, True)]
            if parts:
                sections.append(PromptSection("This chapter so far (continue directly after it)",
                                              truncate_words("\n\n".join(parts), 900, from_end=True), 97, True))
            last = gi == len(groups) - 1
            ask = (f"Write these scenes of {chapter.heading} as finished prose, about {target} words. "
                   + (f"End the chapter on this hook: {hook}. " if last and hook else "")
                   + ("" if last else "Stop at the end of the last listed scene. ")
                   + (f"Author's instructions: {instructions}" if instructions else ""))
            tokens = int(target * 1.35 * 1.6) + 512
            resp = self.engine.generate(LLMRequest(role="writer", system=self._system(prompts.WRITER, book_id), sections=sections,
                                                   instruction=ask, max_output_tokens=tokens, temperature=0.9,
                                                   purpose="draft"))
            parts.append(resp.text.strip())
        text = f"\n\n{SCENE_BREAK}\n\n".join(p for p in parts if p)
        progress(0.95, f"Saving {chapter.heading}")
        return self.library.save_chapter_text(chapter.id, text, source="ai-draft",
                                              note=f"drafted in {len(groups)} part(s)", status="drafted")

    write_scenes = draft_chapter

    def review_chapter(self, book_id: str, number: int, revise: bool = True,
                       cancel: Optional[threading.Event] = None) -> tuple[Chapter, list[dict]]:
        book = self.library.get_book(book_id)
        chapter = self.library.get_chapter(book_id, number)
        bible = self.library.list_bible(book_id)
        findings = [f.__dict__ for f in check_chapter(chapter.text, bible, chapter.target_words, book.tense)]
        review = self.engine.generate(LLMRequest(
            role="editor", system=self._system(prompts.EDITOR, book_id), json_schema=schemas.REVIEW, purpose="review",
            sections=[PromptSection("Book", self.context.book_brief(book_id), 100, True),
                      PromptSection("Story bible", self.context.bible_text(book_id, chapter.text[:2000]), 70),
                      PromptSection("Story so far", self.context.story_so_far(book_id, number), 60, trim_from="start"),
                      PromptSection("Chapter plan", str(chapter.plan), 80),
                      PromptSection("Automatic checks", "\n".join(f"- {f['severity']}: {f['description']}"
                                                                   for f in findings) or "none", 85),
                      PromptSection(f"{chapter.heading} text", chapter.text, 99, True)],
            instruction="Review this chapter. Return a verdict and the issues as JSON.",
        )).data
        issues = findings + [dict(i) for i in review.get("issues", [])]
        major = [i for i in issues if i.get("severity") == "major"]
        self._check(cancel)
        if revise and (review.get("verdict") == "revise" or major):
            notes = "\n".join(f"- [{i.get('severity')}] {i.get('description')} Fix: {i.get('fix', '')}" for i in issues)
            chapter = self.revise_chapter(book_id, number, notes, source="ai-revision")
        return chapter, issues

    def revise_chapter(self, book_id: str, number: int, instructions: str, source: str = "ai-revision") -> Chapter:
        chapter = self.library.get_chapter(book_id, number)
        if not chapter.text.strip():
            return self.draft_chapter(book_id, number, instructions)
        sections = self.context.chapter_sections(book_id, number) + [
            PromptSection(f"Current {chapter.heading}", chapter.text, 99, True)]
        tokens = int(max(word_count(chapter.text), chapter.target_words) * 1.35 * 1.5) + 512
        resp = self.engine.generate(LLMRequest(role="writer", system=self._system(prompts.REVISER, book_id), sections=sections,
                                               instruction=f"Revise the chapter. Notes:\n{instructions}",
                                               max_output_tokens=tokens, temperature=0.8, purpose="revision"))
        text = resp.text.strip()
        if word_count(text) < word_count(chapter.text) * 0.5:  # a truncated revision must not replace the draft
            log.warning("revision of %s was too short; keeping the previous text", chapter.heading)
            return chapter
        return self.library.save_chapter_text(chapter.id, text, source=source, note=instructions[:200])

    def accept_chapter(self, book_id: str, number: int) -> Chapter:
        """Promote a chapter to canon: summarize it and update the story bible from what actually happened."""
        chapter = self.library.get_chapter(book_id, number)
        data = self.engine.generate(LLMRequest(
            role="summarizer", system=prompts.CURATOR, json_schema=schemas.STATE_UPDATE, purpose="canon update",
            sections=[PromptSection("Story bible", self.context.bible_text(book_id, chapter.text[:2000]), 70),
                      PromptSection(f"{chapter.heading} text", chapter.text, 99, True)],
            instruction="Record what is now canon after this chapter. The summary is 80-150 words.",
        )).data
        for c in data.get("character_updates", []):
            existing = next((e for e in self.library.list_bible(book_id, "character")
                             if e.name.lower() == c["name"].lower()), None)
            summary = c.get("summary") or (existing.summary if existing else "")
            history = (existing.data.get("history", []) if existing else []) + [f"Ch {number}: {c.get('summary', '')}"]
            self.library.upsert_bible(book_id, "character", c["name"], existing.summary if existing else summary,
                                      {"status": c.get("status", ""), "history": history[-12:]})
        for e in data.get("new_entities", []):
            self.library.upsert_bible(book_id, e["kind"], e["name"], e.get("summary", ""), {"introduced": number})
        for t in data.get("open_threads", []):
            self.library.upsert_bible(book_id, "thread", t["name"], t.get("summary", ""), {"status": "open"})
        for name in data.get("resolved_threads", []):
            self.library.upsert_bible(book_id, "thread", name, "", {"status": "resolved", "resolved_in": number})
        chapter = self.library.update_chapter(chapter.id, summary=data["summary"], status="accepted")
        self.index.index_chapter(chapter.id)
        self.library.update_book(book_id, status="drafting")
        return chapter

    def write_chapter(self, book_id: str, number: int, instructions: str = "", progress: Optional[Progress] = None,
                      cancel: Optional[threading.Event] = None) -> Chapter:
        progress = progress or (lambda p, m: None)
        self.draft_chapter(book_id, number, instructions,
                           progress=lambda p, m: progress(p * 0.7, m), cancel=cancel)
        progress(0.75, "Editing and checking continuity")
        self.review_chapter(book_id, number, cancel=cancel)
        progress(0.9, "Updating the story bible")
        chapter = self.accept_chapter(book_id, number)
        progress(1.0, f"{chapter.heading} done ({chapter.word_count:,} words)")
        return chapter

    def next_unwritten(self, book_id: str) -> Optional[Chapter]:
        return self.library.first_unaccepted(book_id)

    def remaining(self, book_id: str) -> int:
        """Chapters still to write, counting the ones not outlined yet."""
        accepted = self.library.book_stats(book_id)["accepted"]
        return max(0, self.planned_chapters(book_id) - accepted)

    def write_next_chapters(self, book_id: str, count: int = 1, instructions: str = "",
                            progress: Optional[Progress] = None, cancel: Optional[threading.Event] = None,
                            on_chapter: Optional[Callable[[Chapter], None]] = None) -> list[Chapter]:
        """Write chapter after chapter (up to MAX_CHAPTERS in one run), outlining ahead and waiting out limits."""
        progress = progress or (lambda p, m: None)
        count = max(1, min(MAX_CHAPTERS, int(count)))
        done: list[Chapter] = []
        last = [0.0]

        def report(p: float, m: str) -> None:
            last[0] = last[0] if p < 0 else p  # p < 0: a status message that doesn't move the bar
            progress(last[0], m)

        for i in range(count):
            self._check(cancel)
            chapter = self.next_unwritten(book_id)
            if chapter is None and self.planned_chapters(book_id) > self.library.chapter_count(book_id):
                report(-1, f"Outlining the next chapters ({len(done)} of {count} written)")
                self._patiently(lambda: self.extend_outline(book_id, cancel), "the outline", report, cancel)
                chapter = self.next_unwritten(book_id)
            if chapter is None:
                break
            number = chapter.number
            written = self._patiently(
                lambda: self.write_chapter(book_id, number, instructions, cancel=cancel,
                                           progress=lambda p, m: report((i + p) / count, f"[{i + 1}/{count}] {m}")),
                f"chapter {number}", report, cancel)
            done.append(written)
            if on_chapter is not None:
                on_chapter(written)
        if self.next_unwritten(book_id) is None and self.remaining(book_id) == 0:
            self.library.update_book(book_id, status="complete")
        return done


WritingPipeline = BookWriter
