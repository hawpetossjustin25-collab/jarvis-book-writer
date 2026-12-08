"""The AI Tutor / Teacher: courses researched from real pages and the researcher's notes, lessons taught with
cited sources, quizzes graded, progress kept in tutor.db."""
import pytest

from jarvis_books.errors import NotFound, ValidationError
from jarvis_books.llm.models import LLMResponse
from jarvis_books.research import Researcher
from jarvis_books.tutor import LEVELS, Teacher, TutorStore


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        self.now += 1
        return self.now


def prompt(req) -> str:
    return "\n\n".join([req.instruction] + [s.render() for s in req.sections])


class Brain:
    """Answers what the test queued, by purpose, and keeps what it was asked."""

    def __init__(self):
        self.answers: dict[str, list] = {}
        self.asked = []
        self.trimmed = []  # what the reply says was left out of the prompt to fit

    def queue(self, purpose, *answers):
        self.answers.setdefault(purpose, []).extend(answers)

    def generate(self, req):
        self.asked.append(req)
        q = self.answers.get(req.purpose) or []
        if not q:
            raise AssertionError(f"nothing queued for {req.purpose}")
        got = q.pop(0)
        if isinstance(got, Exception):
            raise got
        return LLMResponse(text="", model="fake", data=got, trimmed=list(self.trimmed))


class Web:
    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.asked = []

    def research(self, question, pages=4, max_chars=0):
        self.asked.append(question)
        got = self.rounds.pop(0) if self.rounds else []
        if isinstance(got, Exception):
            raise got
        return {"question": question, **got} if isinstance(got, dict) else {"question": question, "sources": got}


def page(n, about="fractions"):
    return {"title": f"{about.title()} page {n}", "url": f"https://example.com/{about}/{n}",
            "text": f"{about} fact number {n} " * 20}


PLAN = {"title": "Fractions from scratch", "lessons": [
    {"title": "What a fraction is", "goal": "read 3/4 out loud"},
    {"title": "Equal fractions", "goal": "see that 1/2 = 2/4"},
    {"title": "Adding fractions", "goal": "add 1/4 + 2/4"}]}


def lesson(sources=(1,), questions=None):
    return {"explanation": "A fraction is a part of a whole.", "examples": ["3/4 of a pizza is 3 of 4 slices"],
            "sources": list(sources),
            "questions": questions or [{"prompt": "What is the bottom number called?", "answer": "denominator",
                                        "explain": "It says how many equal parts."},
                                       {"prompt": "Is 2/4 equal to 1/2?", "answer": "yes",
                                        "explain": "Both are half."}]}


@pytest.fixture
def store(tmp_path):
    s = TutorStore(tmp_path, clock=Clock())
    yield s
    s.close()


@pytest.fixture
def researcher(library, tmp_path):
    settings = {"researcher": "1", "research_pace": "10", "research_brain": "local"}
    return Researcher(library.db, library, Web(), lambda: settings, clock=Clock(), notes_dir=tmp_path / "notes")


# ---- store -------------------------------------------------------------------------------
def test_store_keeps_courses_lessons_quizzes_and_sources_across_restarts(tmp_path):
    s = TutorStore(tmp_path, clock=Clock())
    c = s.create_course("fractions", "Fractions", "beginner", "add fractions", PLAN["lessons"], "")
    first = s.lesson_by_number(c["id"], 1)
    s.save_lesson(first["id"], "text", ["ex"], [{"title": "A", "url": "https://a"}],
                  [{"prompt": "q?", "answer": "a", "explain": "why"}])
    assert s.add_sources(c["id"], [page(1), page(1), {"url": "ftp://bad"}, {"url": ""}], "web") == 1
    s.close()
    s = TutorStore(tmp_path)
    c = s.course(c["id"])
    assert (c["lessons"], c["taught"], c["mastered"]) == (3, 1, 0)
    got = s.lesson_by_number(c["id"], 1)
    assert got["status"] == "taught" and got["examples"] == ["ex"] and got["sources"][0]["url"] == "https://a"
    assert [q["prompt"] for q in s.questions(got["id"])] == ["q?"]
    assert [x["url"] for x in s.sources(c["id"])] == ["https://example.com/fractions/1"]
    assert s.find_course("fract")["id"] == c["id"] == s.find_course(str(c["id"]))["id"]
    s.close()


def test_mastery_needs_every_question_last_answered_right(store):
    c = store.create_course("x", "X", "beginner", "", [{"title": "One"}])
    lid = store.lessons(c["id"])[0]["id"]
    store.save_lesson(lid, "t", [], [], [{"prompt": "a?", "answer": "1"}, {"prompt": "b?", "answer": "2"}])
    q1, q2 = store.questions(lid)
    assert not store.add_attempt(q1["id"], "1", True, "")["lesson_mastered"]
    assert store.add_attempt(q2["id"], "2", True, "")["lesson_mastered"]
    assert store.lesson(lid)["status"] == "mastered"
    assert not store.add_attempt(q1["id"], "9", False, "no")["lesson_mastered"]
    assert store.lesson(lid)["status"] == "taught"
    assert store.questions(lid)[0]["last"] == {"given": "9", "correct": False, "feedback": "no"}


def test_reteaching_replaces_the_quiz_and_its_answers(store):
    c = store.create_course("x", "X", "beginner", "", [{"title": "One"}])
    lid = store.lessons(c["id"])[0]["id"]
    store.save_lesson(lid, "t", [], [], [{"prompt": "a?", "answer": "1"}])
    store.add_attempt(store.questions(lid)[0]["id"], "1", True, "")
    store.save_lesson(lid, "t2", [], [], [{"prompt": "new?", "answer": "2"}])
    assert [(q["prompt"], q["last"]) for q in store.questions(lid)] == [("new?", None)]
    assert store.lesson(lid)["status"] == "taught"


def test_deleting_a_course_removes_everything_in_it(store):
    c = store.create_course("x", "X", "beginner", "", [{"title": "One"}])
    lid = store.lessons(c["id"])[0]["id"]
    store.save_lesson(lid, "t", [], [], [{"prompt": "a?", "answer": "1"}])
    store.add_attempt(store.questions(lid)[0]["id"], "1", True, "")
    store.add_sources(c["id"], [page(1)], "web")
    store.delete_course(c["id"])
    for table in ("courses", "lessons", "questions", "attempts", "sources"):
        assert store.db.query_one(f"SELECT COUNT(*) FROM {table}")[0] == 0
    with pytest.raises(NotFound):
        store.course(c["id"])
    with pytest.raises(NotFound):
        store.find_course("nothing like it")


def test_a_course_named_exactly_wins_and_deleting_by_a_shared_name_is_refused(store):
    old = store.create_course("algebra", "Algebra", "beginner", "", [{"title": "One"}])
    new = store.create_course("linear algebra", "Linear algebra", "beginner", "", [{"title": "One"}])
    assert store.find_course("Algebra")["id"] == old["id"]  # exact name, though the newer one contains it
    assert store.find_course("alg")["id"] == new["id"]  # partial: the newest
    with pytest.raises(ValidationError, match="more than one"):
        store.find_course("alg", unique=True)
    twin = store.create_course("algebra", "Algebra", "advanced", "", [{"title": "One"}])
    with pytest.raises(ValidationError, match=f"{twin['id']}. Algebra, {old['id']}. Algebra"):
        store.find_course("algebra", unique=True)
    assert store.find_course(str(old["id"]), unique=True)["id"] == old["id"]


# ---- teacher -----------------------------------------------------------------------------
def test_a_course_is_planned_from_web_pages_and_the_researchers_notes(store, researcher, library):
    t = library.db.query_one("SELECT id FROM research_topics")  # none yet
    assert t is None
    researcher.add_topic("fractions", source="you")
    tid = library.db.query_one("SELECT id FROM research_topics")[0]
    library.db.execute("INSERT INTO research_findings (topic_id, question, title, summary, url, created_at) "
                       "VALUES (?,?,?,?,?,?)", (tid, "q", "Fractions note", "fractions are parts", "https://notes/1", 1))
    brain, web = Brain(), Web([page(1), page(2)])
    brain.queue("tutor course plan", PLAN)
    course = Teacher(store, brain, web, researcher).start_course("fractions", "beginner", "add fractions")
    assert course["title"] == "Fractions from scratch" and course["lessons"] == 3 and course["research_note"] == ""
    assert [x["title"] for x in course["lesson_list"]] == [x["title"] for x in PLAN["lessons"]]
    asked = prompt(brain.asked[0])
    assert "fraction" in web.asked[0] and "https://example.com/fractions/1" in asked and "https://notes/1" in asked
    kept = store.sources(course["id"], limit=100)  # in the order lessons number them: the web pages first
    assert [s["url"] for s in kept] == ["https://example.com/fractions/1", "https://example.com/fractions/2",
                                        "https://notes/1"]
    assert [s["origin"] for s in kept] == ["web", "web", "researcher"]
    assert [x["name"] for x in researcher.topics()] == ["fractions"]  # the researcher keeps studying it


def test_a_subject_the_researcher_already_studies_is_left_as_it_was(store, researcher):
    project = researcher.add_topic("fractions", focus="for my book", kind="project", source="you")
    researcher.update(project["id"], status="paused")
    brain = Brain()
    brain.queue("tutor course plan", {"title": "x", "lessons": []})  # a failed plan changes nothing either
    with pytest.raises(ValidationError):
        Teacher(store, brain, Web([page(1)]), researcher).start_course("fractions", goal="add them")
    brain.queue("tutor course plan", PLAN)
    Teacher(store, brain, Web([page(1)]), researcher).start_course("fractions", goal="add them")
    t = researcher.topic(project["id"])
    assert (t["kind"], t["status"], t["focus"]) == ("project", "paused", "for my book")


def test_a_source_left_out_of_the_prompt_to_fit_is_never_cited(store):
    brain = Brain()
    brain.queue("tutor course plan", PLAN)
    teacher = Teacher(store, brain, Web([page(1), page(2), page(3)], [page(n, "decimals") for n in (1, 2, 3)]))
    course = teacher.start_course("fractions")
    brain.queue("tutor lesson", lesson(sources=[1, 2, 3]))
    brain.trimmed = ["Source [2] Fractions page 2", "dropped:Source [3] Fractions page 3"]
    taught = teacher.teach(course["id"])
    assert [s["title"] for s in taught["sources"]] == ["Fractions page 1", "Fractions page 2"]
    brain.trimmed = ["dropped:Source [3] Decimals page 3"]
    brain.queue("tutor course plan", {**PLAN, "sources": [{"n": 3}, [3], "3", 3]})  # whatever the model adds
    assert teacher.start_course("decimals")["title"]


def test_a_new_subject_becomes_a_researcher_topic(store, researcher):
    brain = Brain()
    brain.queue("tutor course plan", PLAN)
    Teacher(store, brain, Web([page(1)]), researcher).start_course("the solar system", "intermediate", "planets")
    t = [x for x in researcher.topics() if x["name"] == "the solar system"]
    assert t and t[0]["focus"] == "planets"


def test_a_lesson_is_taught_from_numbered_sources_and_cites_only_real_ones(store):
    brain = Brain()
    brain.queue("tutor course plan", PLAN)
    teacher = Teacher(store, brain, Web([page(1), page(2)]))
    course = teacher.start_course("fractions")
    brain.queue("tutor lesson", lesson(sources=[2, 2, 9, 0, True, "1"]))
    taught = teacher.teach(course["id"])
    asked = prompt(brain.asked[-1])
    assert "[1] Fractions page 1" in asked and "[2] Fractions page 2" in asked and "1. What a fraction is" in asked
    from jarvis_books.llm.prompt import fit_sections
    req = brain.asked[-1]
    assert not any(s.required for s in req.sections)  # the engine may trim sources to fit a small model...
    whole = fit_sections(req.instruction, req.sections, budget_tokens=10_000).tokens
    fit = fit_sections(req.instruction, req.sections, budget_tokens=whole - 30)
    assert "## Task" in fit.text and req.sections[0].text.strip() in fit.text  # ...the last first
    assert [*fit.trimmed, *fit.dropped] == [req.sections[1].name]
    assert taught["number"] == 1 and taught["status"] == "taught"
    assert taught["sources"] == [{"title": "Fractions page 2", "url": "https://example.com/fractions/2"}]
    assert [q["answer"] for q in taught["questions"]] == ["denominator", "yes"]
    assert brain.asked[-1].json_schema and brain.asked[-1].system.startswith("You are Jarvis")


def test_quiz_answers_are_graded_and_the_next_lesson_follows_mastery(store):
    brain = Brain()
    brain.queue("tutor course plan", PLAN)
    teacher = Teacher(store, brain, Web([page(1)]))
    course = teacher.start_course("fractions")
    brain.queue("tutor lesson", lesson())
    q1, q2 = teacher.teach(course["id"])["questions"]
    calls = len(brain.asked)
    got = teacher.check(q1["id"], "  Denominator! ")
    assert got["correct"] and len(brain.asked) == calls  # an exact answer needs no model
    brain.queue("tutor grading", {"correct": False, "feedback": "Not quite: 2/4 is one half, so yes."})
    got = teacher.check(q2["id"], "no")
    assert not got["correct"] and "one half" in got["feedback"] and brain.asked[-1].temperature == 0.0
    assert teacher.progress(course["id"])["next"] == "1. What a fraction is"
    brain.queue("tutor grading", {"correct": True, "feedback": "Yes, they're the same amount."})
    assert teacher.check(q2["id"], "they are the same")["lesson_mastered"]
    p = teacher.progress(course["id"])
    assert (p["mastered"], p["next"]) == (1, "2. Equal fractions")
    brain.queue("tutor lesson", lesson())
    assert teacher.teach(course["id"])["number"] == 2
    with pytest.raises(ValidationError):
        teacher.check(q1["id"], "   ")


def test_a_sign_or_symbol_left_off_is_not_an_exact_match():
    from jarvis_books.tutor.teacher import _same
    assert _same("  Denominator! ", "denominator") and _same("3/4.", "3/4")
    assert not _same("1", "-1") and not _same("3/4", "34") and not _same("x+1", "x-1") and not _same("!", "")


def test_with_no_sources_the_course_says_it_wasnt_researched(store):
    brain = Brain()
    brain.queue("tutor course plan", PLAN)
    course = Teacher(store, brain, Web(RuntimeError("offline"))).start_course("fractions")
    assert "offline" in course["research_note"] and store.sources(course["id"]) == []
    assert "no sources: teach from general knowledge" in brain.asked[0].instruction
    course = Teacher(store, Brain(), None).research(course["id"])
    assert course["added"] == 0 and course["note"] == "web research isn't available"


def test_bad_plans_and_lessons_leave_nothing_half_made(store):
    brain = Brain()
    brain.queue("tutor course plan", {"title": "x", "lessons": [{"title": "only one"}]}, "not json")
    teacher = Teacher(store, brain, Web([page(1)], [page(2)]))
    with pytest.raises(ValidationError):
        teacher.start_course("fractions")
    with pytest.raises(ValidationError):
        teacher.start_course("fractions")
    assert store.courses() == []
    with pytest.raises(ValidationError):
        teacher.start_course("   ")
    brain.queue("tutor course plan", PLAN)
    course = teacher.start_course("fractions", level="wizard")
    assert course["level"] == "beginner" and "beginner" in LEVELS
    brain.queue("tutor lesson", {"explanation": "", "questions": []})
    with pytest.raises(ValidationError):
        teacher.teach(course["id"])
    assert store.lesson_by_number(course["id"], 1)["status"] == "new"


def test_questions_can_research_first_and_answers_cite_sources(store):
    brain = Brain()
    brain.queue("tutor course plan", PLAN)
    teacher = Teacher(store, brain, Web([page(1)], [page(7, "pizza")]))
    course = teacher.start_course("fractions")
    brain.queue("tutor question", {"answer": "Cut it into 8 equal slices.", "sources": [1]})
    got = teacher.ask(course["id"], "how do I split a pizza into eighths?", research=True)
    assert got["research"]["added"] == 1 and "pizza" in got["research"]["query"]
    assert got["sources"] == [{"title": "Pizza page 7", "url": "https://example.com/pizza/7"}]  # newest first
    brain.queue("tutor question", {"answer": ""})
    with pytest.raises(ValidationError):
        teacher.ask(course["id"], "and then?")


def test_every_lesson_mastered_means_nothing_left_to_teach(store):
    c = store.create_course("x", "X", "beginner", "", [{"title": "One"}])
    lid = store.lessons(c["id"])[0]["id"]
    store.save_lesson(lid, "t", [], [], [{"prompt": "a?", "answer": "1"}])
    store.add_attempt(store.questions(lid)[0]["id"], "1", True, "")
    with pytest.raises(NotFound):
        Teacher(store, Brain()).teach(c["id"])
    assert Teacher(store, Brain()).progress(c["id"])["next"] is None


# ---- Jarvis's tools ----------------------------------------------------------------------
def test_jarvis_tools_start_teach_quiz_and_ask(store):
    from jarvis_books.assistant.tutor_tools import TutorTools

    class Box(TutorTools):
        pass

    box, brain = Box(), Brain()
    with pytest.raises(NotFound):
        box._t_tutor_courses()
    box.tutor = Teacher(store, brain, Web([page(1)], [page(2, "pies")]))
    brain.queue("tutor course plan", PLAN)
    started = box._t_tutor_start("fractions", goal="add them")
    assert started["lessons"][0] == "1. What a fraction is" and started["sources"] == 1
    brain.queue("tutor lesson", lesson())
    taught = box._t_tutor_lesson("fract")
    assert taught["number"] == 1 and taught["sources"][0]["url"] == "https://example.com/fractions/1"
    assert all("answer" not in q for q in taught["quiz"])  # Jarvis can't read the answers out by mistake
    again = box._t_tutor_lesson("fractions", number=1)  # already taught: shown, not taught again
    assert again["quiz"] == taught["quiz"] and len(brain.asked) == 2
    first = taught["quiz"][0]["question_id"]
    assert box._t_tutor_answer(first, "denominator")["correct"]
    assert box._t_tutor_lesson("fractions", number=1)["quiz"][0]["last_answer"] == {"answer": "denominator",
                                                                                  "correct": True}
    assert box._t_tutor_courses()["courses"][0]["next"] == "1. What a fraction is"
    brain.queue("tutor lesson", lesson())
    redone = box._t_tutor_reteach("fractions", 1)  # a CHANGE tool: it erases the answers given so far
    assert redone["quiz"][0]["last_answer"] is None and redone["status"] == "taught" and len(brain.asked) == 3
    assert box._t_tutor_research("fractions", "pies")["added"] == 1
    assert [s["from"] for s in box._t_tutor_sources("fractions")["sources"]] == ["web", "web"]
    brain.queue("tutor question", {"answer": "Halves.", "sources": [1]})
    assert box._t_tutor_ask("fractions", "what is 2/4?")["answer"] == "Halves."
    assert box._t_tutor_delete(str(started["course"])) == {"deleted": "Fractions from scratch"}
    assert box._t_tutor_courses() == {"courses": []}
