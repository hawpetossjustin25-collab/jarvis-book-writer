"""tutor.db: courses, their lessons, quiz questions, every answer given and the sources lessons are taught from."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Optional

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.storage.db import Database

MIGRATIONS = {1: """
    CREATE TABLE courses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL,
        title TEXT NOT NULL,
        level TEXT NOT NULL,
        goal TEXT NOT NULL DEFAULT '',
        research_note TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE TABLE lessons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        title TEXT NOT NULL,
        goal TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new',
        explanation TEXT NOT NULL DEFAULT '',
        examples TEXT NOT NULL DEFAULT '[]',
        sources TEXT NOT NULL DEFAULT '[]',
        taught_at REAL,
        UNIQUE (course_id, number)
    );
    CREATE TABLE questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE CASCADE,
        prompt TEXT NOT NULL,
        answer TEXT NOT NULL,
        explain TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
        given TEXT NOT NULL,
        correct INTEGER NOT NULL,
        feedback TEXT NOT NULL DEFAULT '',
        at REAL NOT NULL
    );
    CREATE TABLE sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
        title TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL,
        text TEXT NOT NULL DEFAULT '',
        origin TEXT NOT NULL,
        created_at REAL NOT NULL,
        UNIQUE (course_id, url)
    );
    CREATE INDEX lessons_course ON lessons(course_id, number);
    CREATE INDEX questions_lesson ON questions(lesson_id);
    CREATE INDEX attempts_question ON attempts(question_id, id);
    CREATE INDEX sources_course ON sources(course_id, id);
"""}

STATUSES = ("new", "taught", "mastered")


class TutorStore:
    def __init__(self, home: Path | str, clock: Callable[[], float] = time.time):
        self.db = Database(Path(home) / "tutor.db", migrations=MIGRATIONS)
        self.clock = clock

    def close(self) -> None:
        self.db.close()

    # ---- courses -----------------------------------------------------------------------
    def create_course(self, subject: str, title: str, level: str, goal: str, lessons: list[dict],
                      research_note: str = "") -> dict:
        now = self.clock()
        with self.db.transaction() as conn:
            cid = conn.execute("INSERT INTO courses (subject, title, level, goal, research_note, created_at, "
                               "updated_at) VALUES (?,?,?,?,?,?,?)",
                               (subject, title, level, goal, research_note, now, now)).lastrowid
            for n, lesson in enumerate(lessons, 1):
                conn.execute("INSERT INTO lessons (course_id, number, title, goal) VALUES (?,?,?,?)",
                             (cid, n, lesson["title"], lesson.get("goal", "")))
        return self.course(cid)

    def courses(self) -> list[dict]:
        return [self._with_progress(dict(r)) for r in self.db.query("SELECT * FROM courses ORDER BY updated_at DESC")]

    def course(self, course_id: int) -> dict:
        row = self.db.query_one("SELECT * FROM courses WHERE id=?", (int(course_id),))
        if row is None:
            raise NotFound(f"there's no course {course_id}")
        return self._with_progress(dict(row))

    def find_course(self, name: str, unique: bool = False) -> dict:
        """A course by number, else the newest whose subject or title is the words, else the newest that contains
        them. With unique, more than one such course is refused (say its number instead)."""
        name = str(name or "").strip()
        if name.isdigit():
            return self.course(int(name))
        key = name.lower()
        courses = self.courses()
        for match in (lambda c: key in (c["subject"].lower(), c["title"].lower()),
                      lambda c: key in c["subject"].lower() or key in c["title"].lower()):
            hits = [c for c in courses if key and match(c)]
            if len(hits) > 1 and unique:
                raise ValidationError(f"more than one course matches '{name}': " + ", ".join(
                    f"{c['id']}. {c['title']}" for c in hits) + "; say its number")
            if hits:
                return hits[0]
        raise NotFound(f"there's no course about '{name}'")

    def delete_course(self, course_id: int) -> None:
        self.course(course_id)
        with self.db.transaction() as conn:
            lesson_ids = [r[0] for r in conn.execute("SELECT id FROM lessons WHERE course_id=?", (course_id,))]
            for lid in lesson_ids:
                conn.execute("DELETE FROM attempts WHERE question_id IN (SELECT id FROM questions WHERE lesson_id=?)",
                             (lid,))
                conn.execute("DELETE FROM questions WHERE lesson_id=?", (lid,))
            conn.execute("DELETE FROM lessons WHERE course_id=?", (course_id,))
            conn.execute("DELETE FROM sources WHERE course_id=?", (course_id,))
            conn.execute("DELETE FROM courses WHERE id=?", (course_id,))

    def touch(self, course_id: int) -> None:
        self.db.execute("UPDATE courses SET updated_at=? WHERE id=?", (self.clock(), course_id))

    def _with_progress(self, c: dict) -> dict:
        counts = {s: 0 for s in STATUSES}
        for r in self.db.query("SELECT status, COUNT(*) FROM lessons WHERE course_id=? GROUP BY status", (c["id"],)):
            counts[r[0]] = r[1]
        c["lessons"], c["mastered"], c["taught"] = sum(counts.values()), counts["mastered"], counts["taught"]
        return c

    # ---- lessons -----------------------------------------------------------------------
    def lessons(self, course_id: int) -> list[dict]:
        return [self._lesson(r) for r in self.db.query("SELECT * FROM lessons WHERE course_id=? ORDER BY number",
                                                       (int(course_id),))]

    def lesson(self, lesson_id: int) -> dict:
        row = self.db.query_one("SELECT * FROM lessons WHERE id=?", (int(lesson_id),))
        if row is None:
            raise NotFound(f"there's no lesson {lesson_id}")
        return self._lesson(row)

    def lesson_by_number(self, course_id: int, number: int) -> dict:
        row = self.db.query_one("SELECT * FROM lessons WHERE course_id=? AND number=?", (int(course_id), int(number)))
        if row is None:
            raise NotFound(f"this course has no lesson {number}")
        return self._lesson(row)

    def last_taught(self, within_s: float) -> Optional[dict]:
        """The lesson taught most recently, if that was in the last within_s seconds."""
        row = self.db.query_one("SELECT * FROM lessons WHERE taught_at >= ? ORDER BY taught_at DESC, id DESC LIMIT 1",
                                (self.clock() - within_s,))
        return self._lesson(row) if row is not None else None

    @staticmethod
    def _lesson(row) -> dict:
        out = dict(row)
        out["examples"], out["sources"] = json.loads(out["examples"]), json.loads(out["sources"])
        return out

    def save_lesson(self, lesson_id: int, explanation: str, examples: list[str], sources: list[dict],
                    questions: list[dict]) -> dict:
        """A taught lesson replaces any earlier teaching of it, with its quiz and the answers given to that."""
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM attempts WHERE question_id IN (SELECT id FROM questions WHERE lesson_id=?)",
                         (lesson_id,))
            conn.execute("DELETE FROM questions WHERE lesson_id=?", (lesson_id,))
            conn.execute("UPDATE lessons SET explanation=?, examples=?, sources=?, status='taught', taught_at=? "
                         "WHERE id=?", (explanation, json.dumps(examples), json.dumps(sources), self.clock(),
                                        lesson_id))
            for q in questions:
                conn.execute("INSERT INTO questions (lesson_id, prompt, answer, explain) VALUES (?,?,?,?)",
                             (lesson_id, q["prompt"], q["answer"], q.get("explain", "")))
        return self.lesson(lesson_id)

    # ---- quiz --------------------------------------------------------------------------
    def questions(self, lesson_id: int) -> list[dict]:
        out = []
        for r in self.db.query("SELECT * FROM questions WHERE lesson_id=? ORDER BY id", (int(lesson_id),)):
            q = dict(r)
            last = self.db.query_one("SELECT given, correct, feedback FROM attempts WHERE question_id=? "
                                     "ORDER BY id DESC LIMIT 1", (q["id"],))
            q["last"] = None if last is None else {"given": last[0], "correct": bool(last[1]), "feedback": last[2]}
            out.append(q)
        return out

    def question(self, question_id: int) -> dict:
        row = self.db.query_one("SELECT * FROM questions WHERE id=?", (int(question_id),))
        if row is None:
            raise NotFound(f"there's no question {question_id}")
        return dict(row)

    def add_attempt(self, question_id: int, given: str, correct: bool, feedback: str) -> dict:
        """Records the answer; a lesson whose every question was last answered right becomes mastered. Both happen
        in one transaction, so answers graded at the same time can't leave a stale status."""
        q = self.question(question_id)
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO attempts (question_id, given, correct, feedback, at) VALUES (?,?,?,?,?)",
                         (question_id, given, int(bool(correct)), feedback, self.clock()))
            latest = [r[0] for r in conn.execute(
                "SELECT (SELECT correct FROM attempts a WHERE a.question_id=q.id ORDER BY a.id DESC LIMIT 1) "
                "FROM questions q WHERE q.lesson_id=?", (q["lesson_id"],))]
            mastered = bool(latest) and all(latest)
            conn.execute("UPDATE lessons SET status=? WHERE id=?", ("mastered" if mastered else "taught",
                                                                   q["lesson_id"]))
        return {"correct": bool(correct), "feedback": feedback, "lesson_mastered": mastered}

    # ---- sources -----------------------------------------------------------------------
    def add_sources(self, course_id: int, sources: list[dict], origin: str) -> int:
        added = 0
        for s in sources:
            url = str(s.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            cur = self.db.execute("INSERT OR IGNORE INTO sources (course_id, title, url, text, origin, created_at) "
                                  "VALUES (?,?,?,?,?,?)", (course_id, str(s.get("title") or "")[:200], url,
                                                           str(s.get("text") or "")[:4000], origin, self.clock()))
            added += cur.rowcount
        return added

    def sources(self, course_id: int, limit: int = 12) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM sources WHERE course_id=? ORDER BY id DESC LIMIT ?",
                                               (int(course_id), int(limit)))]

    def set_research_note(self, course_id: int, note: str) -> None:
        self.db.execute("UPDATE courses SET research_note=? WHERE id=?", (note, course_id))


def latest(items: list[dict], key: str = "id") -> Optional[dict]:
    return max(items, key=lambda x: x[key]) if items else None
