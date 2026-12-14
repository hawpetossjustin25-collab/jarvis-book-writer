import pytest
from jarvis_books.storage.db import Database
from jarvis_books.llm.gateway import MessageGateway
from jarvis_books.llm.schema import SUBAGENT_MESSAGE_SCHEMA, SUBAGENT_TASK_SCHEMA, validate


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "test.db")


@pytest.fixture
def gateway(db):
    return MessageGateway(db)


def test_gateway_routing(gateway):
    task_id = gateway.create_task("Researcher", "Find info about deer-flow")
    received = []

    def on_message(msg):
        received.append(msg)

    gateway.subscribe(task_id, on_message)
    gateway.send_message(task_id, "assistant", "I am starting the research.")

    assert len(received) == 1
    assert received[0]["content"] == "I am starting the research."
    assert received[0]["role"] == "assistant"
    assert received[0]["task_id"] == task_id
    assert isinstance(received[0]["id"], int)


def test_message_persistence(gateway):
    task_id = gateway.create_task("Coder", "Fix the bug")
    gateway.send_message(task_id, "user", "Please fix it.")
    gateway.send_message(task_id, "assistant", "Working on it.")

    messages = gateway.get_messages(task_id)
    assert len(messages) == 2
    assert messages[0]["content"] == "Please fix it."
    assert messages[1]["content"] == "Working on it."

    # Check schema validation
    task = gateway.get_task(task_id)
    errors = validate(task, SUBAGENT_TASK_SCHEMA)
    assert not errors, f"Task validation errors: {errors}"

    errors = validate(messages[0], SUBAGENT_MESSAGE_SCHEMA)
    assert not errors, f"Message validation errors: {errors}"


def test_hierarchical_routing(gateway):
    parent_id = gateway.create_task("Parent", "Main goal")
    child_id = gateway.create_task("Child", "Sub goal", parent_id=parent_id)

    parent_received = []
    child_received = []

    gateway.subscribe(parent_id, lambda m: parent_received.append(m))
    gateway.subscribe(child_id, lambda m: child_received.append(m))

    gateway.send_message(child_id, "assistant", "Child progress")

    assert len(child_received) == 1
    assert len(parent_received) == 1
    assert child_received[0]["content"] == "Child progress"
    assert parent_received[0]["content"] == "Child progress"


def test_deep_hierarchical_routing(gateway):
    grandparent_id = gateway.create_task("GP", "GP goal")
    parent_id = gateway.create_task("P", "P goal", parent_id=grandparent_id)
    child_id = gateway.create_task("C", "C goal", parent_id=parent_id)

    received = []
    gateway.subscribe(grandparent_id, lambda m: received.append(m))

    gateway.send_message(child_id, "assistant", "Deep progress")
    assert len(received) == 1
    assert received[0]["content"] == "Deep progress"


def test_deduplicated_listeners(gateway):
    parent_id = gateway.create_task("Parent", "Goal")
    child_id = gateway.create_task("Child", "Subgoal", parent_id=parent_id)

    received = []
    def listener(m):
        received.append(m)

    gateway.subscribe(parent_id, listener)
    gateway.subscribe(child_id, listener)

    gateway.send_message(child_id, "assistant", "Hello")
    assert len(received) == 1


def test_task_status_update(gateway):
    task_id = gateway.create_task("Task", "Goal")
    assert gateway.get_task(task_id)["status"] == "pending"

    gateway.update_task_status(task_id, "running")
    assert gateway.get_task(task_id)["status"] == "running"

    gateway.update_task_status(task_id, "completed")
    assert gateway.get_task(task_id)["status"] == "completed"
