"""The AI Tutor / Teacher. A course starts with research: Jarvis's web research reads real pages about the subject,
and the 24/7 researcher gets the subject as a topic so its notes keep growing. Lessons are taught from those
sources, numbered, and the links a lesson cites are checked against them (a made-up source is dropped). Each lesson
ends with a short quiz; answers are graded (an exact match without asking the model) and a lesson whose every
question was last answered right is mastered. With no sources found, lessons say they come from the model's own
knowledge instead of pretending to be researched."""
from __future__ import annotations

import logging
import re
from typing import Optional

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.llm.models import LLMRequest, PromptSection
from jarvis_books.tutor.store import TutorStore

log = logging.getLogger(__name__)

LEVELS = ("beginner", "intermediate", "advanced")
MIN_LESSONS, MAX_LESSONS = 3, 12
MAX_QUESTIONS = 5
PAGES = 4
SOURCE_CHARS = 2500
FINDINGS = 6
TEACH_SOURCES = 8

STR = {"type": "STRING"}
PLAN_SCHEMA = {"type": "OBJECT", "properties": {
    "title": STR,
    "lessons": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"title": STR, "goal": STR},
                                           "required": ["title", "goal"]}}},
    "required": ["title", "lessons"]}
LESSON_SCHEMA = {"type": "OBJECT", "properties": {
    "explanation": STR,
    "examples": {"type": "ARRAY", "items": STR},
    "questions": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "prompt": STR, "answer": STR, "explain": STR}, "required": ["prompt", "answer"]}},
    "sources": {"type": "ARRAY", "items": {"type": "INTEGER"}}},
    "required": ["explanation", "questions"]}
CHECK_SCHEMA = {"type": "OBJECT", "properties": {"correct": {"type": "BOOLEAN"}, "feedback": STR},
                "required": ["correct", "feedback"]}
ANSWER_SCHEMA = {"type": "OBJECT", "properties": {"answer": STR, "sources": {"type": "ARRAY", "items": {"type": "INTEGER"}}},
                 "required": ["answer"]}

TEACHER = ("You are Jarvis, a patient, encouraging tutor and teacher. Teach in plain words for the learner's level, "
           "one idea at a time, with concrete examples. Use only facts from the numbered sources when sources are "
           "given, and list the numbers you used; never invent a source. If the sources don't cover something, say "
           "it comes from general knowledge.")
PLAN = (TEACHER + " Plan a course as an ordered list of lessons that build on each other, from the basics up to "
        "the learner's goal. Give each lesson a short title and one sentence saying what the learner will be able "
        "to do after it. Return JSON.")
LESSON = (TEACHER + " Teach this one lesson: an explanation of a few short paragraphs, worked examples, and a "
          f"quiz of 2 to {MAX_QUESTIONS} short questions that check understanding (each with its correct answer and "
          "a one-sentence reason). Return JSON.")
CHECK = ("You are a fair teacher grading one short quiz answer. It is correct when it means the same as the correct "
         "answer, even in other words or with small spelling mistakes. Give kind feedback in one or two sentences "
         "that says why, and the right answer when it's wrong. Return JSON.")
ASK = (TEACHER + " Answer the learner's question about the course clearly and briefly. Return JSON.")


def _clean(text, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _same(a: str, b: str) -> bool:
    """The same answer apart from case, spacing and closing punctuation; signs and symbols still count."""
    norm = lambda s: re.sub(r"\s+", " ", s.lower()).strip().rstrip(".!?;,").strip("\"' ")  # noqa: E731
    return bool(norm(a)) and norm(a) == norm(b)


class Teacher:
    def __init__(self, store: TutorStore, brain, web=None, researcher=None):
        self.store, self.brain, self.web, self.researcher = store, brain, web, researcher
        self.last_shown: Optional[int] = None  # the lesson Jarvis last taught or showed with the tutor tools

    def _think(self, system: str, ask: str, schema: dict, purpose: str, temperature: float = 0.4,
               role: str = "writer", sources: Optional[list[dict]] = None) -> dict:
        """Sources go in as numbered prompt sections, so the engine trims the last ones first to fit the model;
        a citation of a source left out to fit is dropped, since the model never read it."""
        sections = self._sections(sources) if sources is not None else []
        if sources is not None:
            ask += ("\n\nSources: the numbered 'Source [n]' sections above; cite them by number." if sections else
                    "\n\nSources: (no sources: teach from general knowledge and say so)")
        reply = self.brain.generate(LLMRequest(role=role, system=system, instruction=ask, sections=sections,
                                               json_schema=schema, temperature=temperature, purpose=purpose))
        data = reply.data
        if not isinstance(data, dict):
            raise ValidationError("the teacher's answer couldn't be read; try again")
        left_out = {t[len("dropped:"):] for t in reply.trimmed or [] if t.startswith("dropped:")}
        unseen = {i + 1 for i, s in enumerate(sections) if s.name in left_out}
        if unseen and isinstance(data.get("sources"), list):
            data["sources"] = [n for n in data["sources"] if not (isinstance(n, int) and n in unseen)]
        return data

    # ---- research ----------------------------------------------------------------------
    def _gather(self, subject: str, query: str) -> tuple[list[dict], list[dict], str]:
        """Pages read on the web and the researcher's notes about the subject; why there are none, if so."""
        pages, notes, note = [], [], ""
        if self.web is not None:
            try:
                found = self.web.research(query, PAGES, SOURCE_CHARS)
                pages = found.get("sources") or []
                if not pages:
                    note = found.get("note") or "the web search found nothing"
            except Exception as exc:
                log.info("tutor research failed: %s", exc)
                note = f"the web search failed ({exc})"[:200]
        else:
            note = "web research isn't available"
        if self.researcher is not None:
            try:
                notes = [{"title": f["title"], "url": f["url"], "text": f["summary"]}
                         for f in self.researcher.findings(query=f"{subject} {query}", limit=FINDINGS)]
            except Exception as exc:
                log.info("tutor couldn't read the researcher's notes: %s", exc)
        return pages, notes, note

    def research(self, course_id: int, query: str = "") -> dict:
        """Reads real pages about the course (or a question in it) and adds them and the researcher's notes to the
        course's sources. Says what happened; a failed search leaves the course as it was."""
        c = self.store.course(course_id)
        query = _clean(query, 200) or f"{c['subject']} explained for {c['level']}s"
        pages, notes, note = self._gather(c["subject"], query)
        added = self.store.add_sources(c["id"], pages, "web") + self.store.add_sources(c["id"], notes, "researcher")
        total = len(self.store.sources(c["id"], limit=1000))
        self.store.set_research_note(c["id"], "" if total else note)
        self.store.touch(c["id"])
        return {"query": query, "added": added, "sources": total, "note": "" if added else note}

    def _study(self, subject: str, goal: str) -> None:
        """A new subject becomes a researcher topic; one it already studies is left exactly as it is."""
        if self.researcher is None:
            return
        try:
            self.researcher.topic(subject)
            return
        except NotFound:
            pass
        except Exception as exc:
            log.info("couldn't read the researcher's topics: %s", exc)
            return
        try:
            self.researcher.add_topic(subject, focus=goal, why="a course in the AI Tutor", source="AI Tutor")
        except Exception as exc:
            log.info("couldn't give the researcher the course: %s", exc)

    @staticmethod
    def _sections(sources: list[dict]) -> list[PromptSection]:
        return [PromptSection(f"Source [{i + 1}] {s['title']}", f"url: {s['url']}\n{s['text'][:SOURCE_CHARS]}",
                              priority=60 - i) for i, s in enumerate(sources)]

    @staticmethod
    def _cited(numbers, sources: list[dict]) -> list[dict]:
        out, seen = [], set()
        for n in numbers or []:
            if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(sources) and n not in seen:
                seen.add(n)
                out.append({"title": sources[n - 1]["title"], "url": sources[n - 1]["url"]})
        return out

    # ---- courses -----------------------------------------------------------------------
    def start_course(self, subject: str, level: str = "beginner", goal: str = "", research: bool = True) -> dict:
        subject = _clean(subject, 120)
        if not subject:
            raise ValidationError("what do you want to learn?")
        level = level if level in LEVELS else "beginner"
        goal = _clean(goal, 300)
        pages, notes, note = self._gather(subject, f"{subject} explained for {level}s") if research else \
            ([], [], "not researched")
        sources = (pages + notes)[:TEACH_SOURCES]
        plan = self._think(PLAN, f"Subject: {subject}\nLevel: {level}\nGoal: {goal or 'a solid understanding'}\n"
                           f"Lessons: {MIN_LESSONS} to {MAX_LESSONS}", PLAN_SCHEMA, "tutor course plan", role="planner",
                           sources=sources)
        lessons = [{"title": _clean(x.get("title"), 120), "goal": _clean(x.get("goal"), 300)}
                   for x in plan.get("lessons") or [] if isinstance(x, dict) and _clean(x.get("title"), 120)]
        if len(lessons) < MIN_LESSONS:
            raise ValidationError("the teacher's course plan was too short; try again")
        course = self.store.create_course(subject, _clean(plan.get("title"), 120) or subject, level, goal,
                                          lessons[:MAX_LESSONS], research_note="" if pages or notes else note)
        if research:
            self._study(subject, goal)
        # oldest first, so the numbered list the lessons are taught from starts with the web pages
        self.store.add_sources(course["id"], list(reversed(notes)), "researcher")
        self.store.add_sources(course["id"], list(reversed(pages)), "web")
        return {**self.store.course(course["id"]), "lesson_list": self.store.lessons(course["id"]),
                "sources": len(sources)}

    def next_lesson(self, course_id: int) -> Optional[dict]:
        lessons = self.store.lessons(course_id)
        return next((x for x in lessons if x["status"] != "mastered"), None)

    def teach(self, course_id: int, number: Optional[int] = None) -> dict:
        """Teaches the lesson (by number, else the first not yet mastered) from the course's sources."""
        c = self.store.course(course_id)
        lesson = self.store.lesson_by_number(c["id"], number) if number else self.next_lesson(c["id"])
        if lesson is None:
            raise NotFound("every lesson in this course is mastered")
        sources = self.store.sources(c["id"], limit=TEACH_SOURCES)
        before = "; ".join(f"{x['number']}. {x['title']}" for x in self.store.lessons(c["id"])
                           if x["number"] < lesson["number"]) or "none, this is the first"
        data = self._think(LESSON, f"Course: {c['title']} ({c['level']})\nGoal: {c['goal'] or 'not said'}\n"
                           f"Lessons before this one: {before}\nThis lesson: {lesson['number']}. {lesson['title']} - "
                           f"{lesson['goal']}", LESSON_SCHEMA, "tutor lesson", sources=sources)
        questions = [{"prompt": _clean(q.get("prompt"), 400), "answer": _clean(q.get("answer"), 400),
                      "explain": _clean(q.get("explain"), 400)} for q in data.get("questions") or []
                     if isinstance(q, dict) and _clean(q.get("prompt"), 400) and _clean(q.get("answer"), 400)]
        explanation = str(data.get("explanation") or "").strip()[:8000]
        if not explanation or not questions:
            raise ValidationError("the teacher's lesson came back without a lesson or a quiz; try again")
        examples = [str(e).strip()[:1500] for e in data.get("examples") or [] if str(e).strip()][:6]
        saved = self.store.save_lesson(lesson["id"], explanation, examples, self._cited(data.get("sources"), sources),
                                       questions[:MAX_QUESTIONS])
        self.store.touch(c["id"])
        return {**saved, "questions": self.store.questions(lesson["id"])}

    def check(self, question_id: int, given: str) -> dict:
        q = self.store.question(question_id)
        given = _clean(given, 600)
        if not given:
            raise ValidationError("type or say your answer first")
        if _same(given, q["answer"]):
            correct, feedback = True, f"Right! {q['explain']}".strip()
        else:
            data = self._think(CHECK, f"Question: {q['prompt']}\nCorrect answer: {q['answer']}\nWhy: {q['explain']}\n"
                               f"Learner's answer: {given}", CHECK_SCHEMA, "tutor grading", temperature=0.0,
                               role="summarizer")
            correct, feedback = bool(data.get("correct")), _clean(data.get("feedback"), 600)
        return {**self.store.add_attempt(q["id"], given, correct, feedback), "question_id": q["id"]}

    def ask(self, course_id: int, question: str, research: bool = False) -> dict:
        """Answers a question about the course; with research, reads new pages about it first."""
        c = self.store.course(course_id)
        question = _clean(question, 600)
        if not question:
            raise ValidationError("what's your question?")
        found = self.research(c["id"], question) if research else None
        sources = self.store.sources(c["id"], limit=TEACH_SOURCES)
        data = self._think(ASK, f"Course: {c['title']} ({c['level']})\nQuestion: {question}", ANSWER_SCHEMA,
                           "tutor question", role="chat", sources=sources)
        answer = str(data.get("answer") or "").strip()[:4000]
        if not answer:
            raise ValidationError("the teacher didn't answer; try again")
        return {"answer": answer, "sources": self._cited(data.get("sources"), sources), "research": found}

    def progress(self, course_id: int) -> dict:
        c = self.store.course(course_id)
        nxt = self.next_lesson(c["id"])
        return {"course": c["title"], "level": c["level"], "lessons": c["lessons"], "mastered": c["mastered"],
                "next": None if nxt is None else f"{nxt['number']}. {nxt['title']}"}
