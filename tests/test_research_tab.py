"""The Research tab stays cheap for the window: it skips work while hidden and only redraws what changed."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from jarvis_books.ui.research import ResearchTab  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class Researcher:
    problem = ""

    def __init__(self):
        self.notes = [{"title": f"Note {i}", "topic": "solar", "summary": "panels", "url": "https://a.org"}
                      for i in range(200)]
        self.reads = 0

    def topics(self):
        self.reads += 1
        return [{"id": 1, "name": "solar", "kind": "topic", "status": "active", "findings": len(self.notes)}]

    def findings(self, which=None, limit=20):
        return self.notes[:limit]

    def activity(self, n):
        return [{"created_at": 1_800_000_000, "detail": "read 3 pages"}]


class Studio:
    def __init__(self):
        self.researcher = Researcher()

    def settings(self):
        return {"researcher": "1", "research_pace": "10", "research_brain": "local"}


@pytest.fixture
def tab(qapp):
    t = ResearchTab(Studio())
    drawn = []
    real = t.notes.setHtml
    t.notes.setHtml = lambda content: (drawn.append(content), real(content))
    yield t, drawn
    t.shutdown()
    t.deleteLater()


def test_a_hidden_tab_does_no_work_until_it_is_shown(tab):
    t, drawn = tab
    t.refresh()  # what the 15 s timer does while another tab is open
    assert t.researcher.reads == 0 and drawn == []
    t.show()
    assert t.researcher.reads == 1 and len(drawn) == 1 and "Note 199" in drawn[0]


def test_unchanged_notes_are_not_redrawn(tab):
    t, drawn = tab
    t.show()
    t.refresh()
    t.refresh()
    assert t.researcher.reads == 3 and len(drawn) == 1
    assert t.topic_list.count() == 2 and t.topic_list.currentRow() == 0


def test_a_new_note_is_drawn_and_the_picked_topic_stays_picked(tab):
    t, drawn = tab
    t.show()
    t.topic_list.setCurrentRow(1)
    assert len(drawn) == 1  # this topic holds every note, so the page is already right
    t.researcher.notes.insert(0, {"title": "Fresh", "topic": "solar", "summary": "new", "url": "https://b.org"})
    t.refresh()
    assert len(drawn) == 2 and "Fresh" in drawn[-1]
    assert t.topic_list.currentItem().data(256) == 1 and "201 notes" in t.topic_list.currentItem().text()
