"""The AI Tutor / Teacher tab: start a course (Jarvis researches the subject on the web and plans lessons from what
he read), take its lessons with their sources, answer the quizzes, and ask the teacher questions, looked up on
the web first if you like, or press Talk to Jarvis and do all of it by voice. The slow parts (research, the brain)
run off the window thread."""
from __future__ import annotations

import html
import logging
from typing import Callable, Optional

from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                             QMessageBox, QPushButton, QSplitter, QTextBrowser, QVBoxLayout, QWidget)
from PyQt6.QtCore import Qt, pyqtSignal

from jarvis_books.errors import NotFound
from jarvis_books.tutor import LEVELS
from jarvis_books.ui.workers import run_async

log = logging.getLogger(__name__)
STATUS_MARK = {"new": "○", "taught": "◐", "mastered": "●"}
ROLE = Qt.ItemDataRole.UserRole
VOICE_GUIDE = ("The learner is on the AI Tutor page and talking to you, so be their teacher out loud with the tutor_* "
               "tools: tutor_start for a new subject (it researches the web first), tutor_lesson to teach (say it in "
               "your own words, a few sentences at a time, and name the sources it came from), then ask its quiz "
               "questions one at a time and check each spoken answer with tutor_answer. Answer their questions with "
               "tutor_ask (research true to look it up on the web first) and find more with tutor_research; the "
               "research_* tools run the background researcher. Never read a quiz answer out before they try.")


def _e(text) -> str:
    return html.escape(str(text or ""))


def sources_html(sources: list[dict]) -> str:
    if not sources:
        return "<p><i>No sources: this part comes from the teacher's general knowledge.</i></p>"
    items = "".join(f'<li><a href="{_e(s["url"])}">{_e(s.get("title") or s["url"])}</a></li>' for s in sources)
    return f"<p><b>Sources</b></p><ol>{items}</ol>"


def lesson_html(lesson: dict) -> str:
    if lesson["status"] == "new":
        return (f"<h2>{lesson['number']}. {_e(lesson['title'])}</h2><p>{_e(lesson['goal'])}</p>"
                "<p><i>Not taught yet: press <b>Teach this lesson</b>.</i></p>")
    paras = "".join(f"<p>{_e(p)}</p>" for p in lesson["explanation"].split("\n") if p.strip())
    examples = "".join(f"<li>{_e(x)}</li>" for x in lesson["examples"])
    return (f"<h2>{lesson['number']}. {_e(lesson['title'])}</h2><p><i>{_e(lesson['goal'])}</i></p>{paras}"
            + (f"<p><b>Examples</b></p><ul>{examples}</ul>" if examples else "") + sources_html(lesson["sources"]))


class TutorTab(QWidget):
    talk_requested = pyqtSignal()  # the Talk to Jarvis button: the window starts or ends the voice chat

    def __init__(self, studio, parent=None, run: Callable = run_async, confirm: Optional[Callable[[str], bool]] = None):
        super().__init__(parent)
        self._confirm = confirm or (lambda text: QMessageBox.question(self, "AI Tutor", text)
                                    == QMessageBox.StandardButton.Yes)
        self.teacher = studio.tutor
        self.store = self.teacher.store
        self._run = run
        self._busy = False
        lay = QVBoxLayout(self)

        start = QHBoxLayout()
        self.subject = QLineEdit()
        self.subject.setPlaceholderText("What do you want to learn? e.g. 'fractions', 'how engines work', 'Spanish'")
        self.subject.returnPressed.connect(self._start)
        self.level = QComboBox()
        for lv in LEVELS:
            self.level.addItem(lv.title(), lv)
        self.goal = QLineEdit()
        self.goal.setPlaceholderText("Goal (optional), e.g. 'pass my test'")
        self.research_box = QCheckBox("Research it on the web")
        self.research_box.setChecked(True)
        self.start_btn = QPushButton("Start course")
        self.start_btn.clicked.connect(self._start)
        for w, stretch in ((self.subject, 3), (self.level, 0), (self.goal, 2), (self.research_box, 0),
                           (self.start_btn, 0)):
            start.addWidget(w, stretch)
        lay.addLayout(start)

        talk = QHBoxLayout()
        self.talk_btn = QPushButton("Talk to Jarvis")
        self.talk_btn.setMinimumHeight(40)
        self.talk_btn.setToolTip("Learn by voice: Jarvis teaches the lesson out loud, asks the quiz and checks your "
                                 "answers, and researches anything you ask about.")
        self.talk_btn.clicked.connect(self.talk_requested.emit)
        self.voice_state = QLabel("Press Talk to Jarvis and say \"teach me fractions\", \"teach me the next "
                                  "lesson\", \"quiz me\" or \"look up ... and explain it\".")
        self.voice_state.setWordWrap(True)
        talk.addWidget(self.talk_btn, 1)
        talk.addWidget(self.voice_state, 3)
        lay.addLayout(talk)

        split = QSplitter()
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel("Courses"))
        self.course_list = QListWidget()
        self.course_list.currentItemChanged.connect(lambda *_: self._show_course())
        ll.addWidget(self.course_list, 1)
        ll.addWidget(QLabel("Lessons (○ new  ◐ taught  ● mastered)"))
        self.lesson_list = QListWidget()
        self.lesson_list.currentItemChanged.connect(lambda *_: self._show_lesson())
        ll.addWidget(self.lesson_list, 2)
        row = QHBoxLayout()
        self.more_btn = QPushButton("Research more")
        self.more_btn.clicked.connect(self._research_more)
        self.delete_btn = QPushButton("Delete course")
        self.delete_btn.clicked.connect(self._delete)
        row.addWidget(self.more_btn)
        row.addWidget(self.delete_btn)
        ll.addLayout(row)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.lesson_view = QTextBrowser()
        self.lesson_view.setOpenExternalLinks(True)
        rl.addWidget(self.lesson_view, 3)
        teach = QHBoxLayout()
        self.teach_btn = QPushButton("Teach this lesson")
        self.teach_btn.clicked.connect(lambda: self._teach(fresh=False))
        self.reteach_btn = QPushButton("Teach it again")
        self.reteach_btn.clicked.connect(lambda: self._teach(fresh=True))
        teach.addWidget(self.teach_btn)
        teach.addWidget(self.reteach_btn)
        teach.addStretch(1)
        rl.addLayout(teach)
        rl.addWidget(QLabel("Quiz"))
        self.quiz = QListWidget()
        self.quiz.currentItemChanged.connect(lambda *_: self._show_question())
        rl.addWidget(self.quiz, 1)
        answer = QHBoxLayout()
        self.answer = QLineEdit()
        self.answer.setPlaceholderText("Your answer")
        self.answer.returnPressed.connect(self._check)
        self.check_btn = QPushButton("Check answer")
        self.check_btn.clicked.connect(self._check)
        answer.addWidget(self.answer, 1)
        answer.addWidget(self.check_btn)
        rl.addLayout(answer)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        rl.addWidget(self.feedback)
        ask = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setPlaceholderText("Ask the teacher a question about this course")
        self.question.returnPressed.connect(self._ask)
        self.look_up = QCheckBox("Look it up on the web first")
        self.ask_btn = QPushButton("Ask")
        self.ask_btn.clicked.connect(self._ask)
        ask.addWidget(self.question, 1)
        ask.addWidget(self.look_up)
        ask.addWidget(self.ask_btn)
        rl.addLayout(ask)
        self.reply = QTextBrowser()
        self.reply.setOpenExternalLinks(True)
        self.reply.setMaximumHeight(180)
        rl.addWidget(self.reply)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 5)
        lay.addWidget(split, 1)
        self.status = QLabel("Start a course: Jarvis researches the subject, plans the lessons and teaches them "
                             "from what he read, with the sources listed.")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.refresh()

    # ---- what's selected ---------------------------------------------------------------
    def _course_id(self) -> Optional[int]:
        item = self.course_list.currentItem()
        return item.data(ROLE) if item is not None else None

    def _lesson_id(self) -> Optional[int]:
        item = self.lesson_list.currentItem()
        return item.data(ROLE) if item is not None else None

    def _question_id(self) -> Optional[int]:
        item = self.quiz.currentItem()
        return item.data(ROLE) if item is not None else None

    @staticmethod
    def _select(widget: QListWidget, value) -> None:
        for i in range(widget.count()):
            if widget.item(i).data(ROLE) == value:
                widget.setCurrentRow(i)
                return
        if widget.count():
            widget.setCurrentRow(0)

    # ---- voice ---------------------------------------------------------------------------
    def voice_focus(self) -> str:
        """What a voice chat started on this page knows: how to teach by voice and what's on the screen."""
        lines = [VOICE_GUIDE]
        self.refresh()  # drop a course or lesson Jarvis deleted since the page last showed it
        cid, lid = self._course_id(), self._lesson_id()
        if cid is None:
            lines.append("No course is open. Ask what they want to learn" +
                         (" (their courses: " + ", ".join(f"'{c['title']}'" for c in self.store.courses()[:10]) + ")"
                          if self.store.courses() else "") + ".")
            return "\n".join(lines)
        course = self.store.course(cid)
        lines.append(f"On screen: the course '{course['title']}' (course {cid}, {course['level']}), "
                     f"{course['mastered']} of {course['lessons']} lessons mastered.")
        if lid is not None:
            lesson = self.store.lesson(lid)
            lines.append(f"Lesson {lesson['number']} '{lesson['title']}' is open ({lesson['status']}).")
            for q in self.store.questions(lid):
                done = "" if q["last"] is None else (" (last answered right)" if q["last"]["correct"]
                                                     else " (last answered wrong)")
                lines.append(f"Quiz question {q['id']}: {q['prompt']}{done}")
        return "\n".join(lines)

    def show_voice(self, active: bool, state: str = "") -> None:
        self.talk_btn.setText("Stop talking" if active else "Talk to Jarvis")
        if state:
            self.voice_state.setText(f"Jarvis: {state}")

    def tool_done(self, name: str, _result: str = "") -> None:
        """Jarvis used a tutor tool by voice or chat: show the course, lesson and quiz it changed."""
        if not name.startswith("tutor_") or self._busy:
            return
        if name == "tutor_start":
            courses = self.store.courses()  # the new course is the newest one
            self.refresh(courses[0]["id"] if courses else None)
            return
        shown = None
        if name in ("tutor_lesson", "tutor_reteach") and self.teacher.last_shown is not None:
            try:
                shown = self.store.lesson(self.teacher.last_shown)
            except NotFound:
                pass
        if shown is not None:
            self.refresh(shown["course_id"], shown["id"])
        else:
            self.refresh()

    # ---- display -----------------------------------------------------------------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self, course_id: Optional[int] = None, lesson_id: Optional[int] = None) -> None:
        course_id = course_id if course_id is not None else self._course_id()
        lesson_id = lesson_id if lesson_id is not None else self._lesson_id()
        self.course_list.blockSignals(True)
        self.course_list.clear()
        for c in self.store.courses():
            item = QListWidgetItem(f"{c['title']} ({c['level']}) - {c['mastered']}/{c['lessons']} mastered")
            item.setData(ROLE, c["id"])
            self.course_list.addItem(item)
        self._select(self.course_list, course_id)  # quietly: the course's default lesson mustn't flash up first
        self.course_list.blockSignals(False)
        self._show_course(lesson_id)

    def _show_course(self, lesson_id: Optional[int] = None) -> None:
        cid = self._course_id()
        self.lesson_list.blockSignals(True)
        self.lesson_list.clear()
        if cid is not None:
            for x in self.store.lessons(cid):
                item = QListWidgetItem(f"{STATUS_MARK[x['status']]} {x['number']}. {x['title']}")
                item.setData(ROLE, x["id"])
                self.lesson_list.addItem(item)
        self.lesson_list.blockSignals(False)
        if lesson_id is None and cid is not None:
            nxt = self.teacher.next_lesson(cid)
            lesson_id = nxt["id"] if nxt else None
        self._select(self.lesson_list, lesson_id)
        self._show_lesson()
        self._enable()

    def _show_lesson(self) -> None:
        lid = self._lesson_id()
        before = (self.quiz.property("lesson"), self._question_id())
        self.quiz.setProperty("lesson", lid)
        self.quiz.blockSignals(True)
        self.quiz.clear()
        if lid is None:
            self.lesson_view.setHtml("<p>No course yet.</p>" if self._course_id() is None else "")
        else:
            lesson = self.store.lesson(lid)
            self.lesson_view.setHtml(lesson_html(lesson))
            for q in self.store.questions(lid):
                mark = "" if q["last"] is None else ("✓ " if q["last"]["correct"] else "✗ ")
                item = QListWidgetItem(f"{mark}{q['prompt']}")
                item.setData(ROLE, q["id"])
                self.quiz.addItem(item)
        self.quiz.blockSignals(False)
        if self.quiz.count():
            kept = before[0] == lid and before[1] is not None
            self._select(self.quiz, before[1] if kept else None)
        if self._question_id() != before[1]:
            self.answer.clear()  # a draft answer belongs to the question it was typed for
        self._show_question()
        self._enable()

    def _show_question(self) -> None:
        qid = self._question_id()
        last = None
        if qid is not None:
            last = next((q["last"] for q in self.store.questions(self._lesson_id()) if q["id"] == qid), None)
        self.feedback.setText("" if last is None else f"Your last answer: {last['given']} - {last['feedback']}")
        self._enable()

    def _enable(self) -> None:
        free, cid, lid = not self._busy, self._course_id(), self._lesson_id()
        taught = lid is not None and self.store.lesson(lid)["status"] != "new"
        self.start_btn.setEnabled(free)
        for w in (self.more_btn, self.delete_btn, self.ask_btn):
            w.setEnabled(free and cid is not None)
        self.teach_btn.setEnabled(free and lid is not None and not taught)
        self.reteach_btn.setEnabled(free and taught)
        self.check_btn.setEnabled(free and self._question_id() is not None)

    # ---- background work ---------------------------------------------------------------
    def _work(self, note: str, fn: Callable, done: Callable) -> None:
        self._busy = True
        self.status.setText(note)
        self._enable()

        def ok(result):
            self._busy = False
            try:
                done(result)
            except Exception as exc:  # a course deleted meanwhile, say
                log.exception("tutor display failed")
                self.status.setText(f"Couldn't show it: {exc}")
            self._enable()

        def failed(message: str):
            self._busy = False
            self.status.setText(f"That didn't work: {message}")
            self._enable()

        self._run(fn, ok, failed)

    def _start(self) -> None:
        subject = self.subject.text().strip()
        if not subject or self._busy:
            self.status.setText("Type what you want to learn first.") if not subject else None
            return
        level, goal, research = self.level.currentData(), self.goal.text().strip(), self.research_box.isChecked()

        def done(course):
            self.subject.clear()
            self.goal.clear()
            note = (f"Planned from {course['sources']} source(s)." if course["sources"] else
                    f"No sources ({course['research_note'] or 'not researched'}): taught from general knowledge.")
            self.status.setText(f"Course '{course['title']}' is ready with {course['lessons']} lessons. {note}")
            self.refresh(course["id"])

        self._work(f"Researching '{subject}' and planning the lessons..." if research else
                   f"Planning lessons for '{subject}'...",
                   lambda: self.teacher.start_course(subject, level, goal, research=research), done)

    def _teach(self, fresh: bool) -> None:
        cid, lid = self._course_id(), self._lesson_id()
        if cid is None or lid is None or self._busy:
            return
        number = self.store.lesson(lid)["number"]

        def done(lesson):
            self.status.setText(f"Lesson {lesson['number']} is ready: read it, then try the quiz.")
            self.refresh(cid, lesson["id"])

        self._work(f"Teaching lesson {number}...", lambda: self.teacher.teach(cid, number), done)

    def _check(self) -> None:
        qid, given = self._question_id(), self.answer.text().strip()
        if qid is None or self._busy:
            return
        cid, lid = self._course_id(), self._lesson_id()

        def done(result):
            self.answer.clear()
            self.refresh(cid, lid)
            self._select(self.quiz, qid)
            verdict = "Right!" if result["correct"] else "Not quite."
            self.feedback.setText(f"{verdict} {result['feedback']}".strip())
            self.status.setText("Lesson mastered! The next one is ready to be taught." if result["lesson_mastered"]
                                else "Answer every question right to master the lesson.")

        self._work("Checking your answer...", lambda: self.teacher.check(qid, given), done)

    def _ask(self) -> None:
        cid, question = self._course_id(), self.question.text().strip()
        if cid is None or not question or self._busy:
            return
        research = self.look_up.isChecked()

        def done(result):
            self.question.clear()
            found = result.get("research")
            looked = "" if not found else (f"<p><i>Looked up '{_e(found['query'])}': {found['added']} new "
                                           f"source(s){'; ' + _e(found['note']) if found['note'] else ''}.</i></p>")
            self.reply.setHtml(f"<p><b>You:</b> {_e(question)}</p>{looked}<p>{_e(result['answer'])}</p>"
                               + sources_html(result["sources"]))
            self.status.setText("The teacher answered.")

        self._work("Looking it up and asking the teacher..." if research else "Asking the teacher...",
                   lambda: self.teacher.ask(cid, question, research=research), done)

    def _research_more(self) -> None:
        cid = self._course_id()
        if cid is None or self._busy:
            return

        def done(result):
            self.status.setText(f"Researched '{result['query']}': {result['added']} new source(s), "
                                f"{result['sources']} in all." + (f" {result['note']}" if result["note"] else ""))
            self.refresh(cid)

        self._work("Researching more for this course...", lambda: self.teacher.research(cid), done)

    def _delete(self) -> None:
        cid = self._course_id()
        if cid is None or self._busy:
            return
        title = self.store.course(cid)["title"]
        if not self._confirm(f"Delete the course '{title}' with its lessons, quizzes and sources?"):
            return
        self.store.delete_course(cid)
        self.status.setText(f"Deleted the course '{title}'.")
        self.refresh()
