"""Jarvis's tools for the AI Tutor / Teacher (mixed into the ToolBox; the work is in jarvis_books.tutor)."""
from __future__ import annotations

from typing import Optional

from jarvis_books.errors import NotFound
from jarvis_books.tutor import LEVELS

S = {"type": "STRING"}
I = {"type": "INTEGER"}
B = {"type": "BOOLEAN"}
COURSE = {"type": "STRING", "description": "the course's subject or title (partial is fine) or its number"}


def _decl(name: str, description: str, props: Optional[dict] = None, required: Optional[list[str]] = None) -> dict:
    params: dict = {"type": "OBJECT", "properties": props or {}}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


TUTOR_DECLARATIONS = [
    _decl("tutor_courses", "The AI Tutor's courses: subject, level, lessons, how many are mastered and the next "
          "lesson for each."),
    _decl("tutor_start", "Start a course in the AI Tutor: Jarvis researches the subject on the web (and gives it to "
          "the background researcher), then plans lessons from what he read. level: beginner, intermediate or "
          "advanced. goal: what the learner wants to be able to do. research false skips the web.",
          {"subject": S, "level": {"type": "STRING", "enum": list(LEVELS)}, "goal": S, "research": B},
          ["subject"]),
    _decl("tutor_lesson", "Teach a lesson of a course from its researched sources: the explanation, examples, the "
          "sources it used, and its quiz questions (with their ids, not the answers). number leaves out = the next "
          "lesson not yet mastered. A lesson already taught is shown again as it was.",
          {"course": COURSE, "number": I}, ["course"]),
    _decl("tutor_reteach", "Teach a lesson again from scratch: a new explanation and a new quiz. The old quiz and "
          "the answers given to it are deleted, and the lesson is no longer mastered.",
          {"course": COURSE, "number": I}, ["course", "number"]),
    _decl("tutor_answer", "Check the learner's answer to a quiz question (question id from tutor_lesson): right or "
          "wrong, with feedback, and whether the lesson is now mastered.", {"question": I, "answer": S},
          ["question", "answer"]),
    _decl("tutor_ask", "Ask the course's teacher a question. research true looks it up on the web first and adds "
          "what it read to the course's sources. The answer lists the sources it used.",
          {"course": COURSE, "question": S, "research": B}, ["course", "question"]),
    _decl("tutor_research", "Research more for a course on the web (query: what to look up; leave out for the "
          "subject) and add the pages, and the researcher's notes, to its sources.", {"course": COURSE, "query": S},
          ["course"]),
    _decl("tutor_sources", "The sources a course is taught from, with their links.", {"course": COURSE, "limit": I},
          ["course"]),
    _decl("tutor_delete", "Delete a course with its lessons, quizzes, answers and sources.", {"course": COURSE},
          ["course"]),
]
TUTOR_TOOLS = tuple(d["name"] for d in TUTOR_DECLARATIONS)
TUTOR_WORDS = ("tutor", "teach", "teacher", "lesson", "course", "quiz", "learn", "study", "class", "homework",
               "explain", "answer is", "my answer")


def lesson_view(lesson: dict, questions: list[dict]) -> dict:
    return {"number": lesson["number"], "title": lesson["title"], "goal": lesson["goal"], "status": lesson["status"],
            "explanation": lesson["explanation"], "examples": lesson["examples"], "sources": lesson["sources"],
            "quiz": [{"question_id": q["id"], "question": q["prompt"],
                      "last_answer": None if q["last"] is None else {"answer": q["last"]["given"],
                                                                     "correct": q["last"]["correct"]}}
                     for q in questions]}


class TutorTools:
    """Mixed into ToolBox; `self.tutor` (a Teacher) is set by the Studio."""

    tutor = None

    def _tutor(self):
        if self.tutor is None:
            raise NotFound("the AI Tutor is not available here")
        return self.tutor

    def _course(self, course: str, unique: bool = False) -> dict:
        return self._tutor().store.find_course(course, unique=unique)

    def _t_tutor_courses(self) -> dict:
        t = self._tutor()
        return {"courses": [{"number": c["id"], "subject": c["subject"], "title": c["title"], "level": c["level"],
                             "lessons": c["lessons"], "mastered": c["mastered"],
                             "next": t.progress(c["id"])["next"]} for c in t.store.courses()]}

    def _t_tutor_start(self, subject: str, level: str = "beginner", goal: str = "", research: bool = True) -> dict:
        c = self._tutor().start_course(subject, level, goal, research=research)
        return {"course": c["id"], "title": c["title"], "level": c["level"], "sources": c["sources"],
                "research_note": c["research_note"],
                "lessons": [f"{x['number']}. {x['title']}" for x in c["lesson_list"]]}

    def _t_tutor_lesson(self, course: str, number: int = 0) -> dict:
        t = self._tutor()
        c = self._course(course)
        lesson = t.store.lesson_by_number(c["id"], number) if number else t.next_lesson(c["id"])
        if lesson is None:
            return {"course": c["title"], "done": True, "note": "every lesson is mastered"}
        if lesson["status"] == "new":
            lesson = t.teach(c["id"], lesson["number"])
        t.last_shown = lesson["id"]
        return {"course": c["title"], **lesson_view(lesson, t.store.questions(lesson["id"]))}

    def _t_tutor_reteach(self, course: str, number: int) -> dict:
        t = self._tutor()
        c = self._course(course, unique=True)
        lesson = t.teach(c["id"], t.store.lesson_by_number(c["id"], number)["number"])
        t.last_shown = lesson["id"]
        return {"course": c["title"], **lesson_view(lesson, t.store.questions(lesson["id"]))}

    def _t_tutor_answer(self, question: int, answer: str) -> dict:
        return self._tutor().check(question, answer)

    def _t_tutor_ask(self, course: str, question: str, research: bool = False) -> dict:
        return self._tutor().ask(self._course(course)["id"], question, research=research)

    def _t_tutor_research(self, course: str, query: str = "") -> dict:
        return self._tutor().research(self._course(course)["id"], query)

    def _t_tutor_sources(self, course: str, limit: int = 12) -> dict:
        c = self._course(course)
        return {"course": c["title"], "sources": [{"title": s["title"], "url": s["url"], "from": s["origin"]}
                                                  for s in self._tutor().store.sources(c["id"], max(1, limit))]}

    def _t_tutor_delete(self, course: str) -> dict:
        c = self._course(course, unique=True)  # the yes was for one course: never a different one
        self._tutor().store.delete_course(c["id"])
        return {"deleted": c["title"]}
