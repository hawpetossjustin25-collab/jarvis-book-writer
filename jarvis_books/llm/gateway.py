from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Callable, Optional

from jarvis_books.storage.db import Database

log = logging.getLogger(__name__)


class MessageGateway:
    """Routes and persists messages between the parent Jarvis and its sub-agents.

    Inspired by bytedance/deer-flow's message gateway, adapted for Jarvis's SQLite storage.
    """

    def __init__(self, db: Database):
        self.db = db
        self._listeners: dict[str, list[Callable[[dict], None]]] = {}
        self._lock = threading.Lock()

    def create_task(self, name: str, goal: str, parent_id: Optional[str] = None) -> str:
        task_id = str(uuid.uuid4())
        now = time.time()
        self.db.execute(
            "INSERT INTO subagent_tasks (id, parent_id, name, goal, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (task_id, parent_id, name, goal, "pending", now, now)
        )
        return task_id

    def update_task_status(self, task_id: str, status: str):
        self.db.execute(
            "UPDATE subagent_tasks SET status = ?, updated_at = ? WHERE id = ?",
            (status, time.time(), task_id)
        )

    def get_task(self, task_id: str) -> Optional[dict]:
        row = self.db.query_one("SELECT * FROM subagent_tasks WHERE id = ?", (task_id,))
        return dict(row) if row else None

    def send_message(self, task_id: str, role: str, content: str):
        now = time.time()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO subagent_messages (task_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (task_id, role, content, now)
            )
            msg_id = cur.lastrowid

        msg = {
            "id": msg_id,
            "task_id": task_id,
            "role": role,
            "content": content,
            "created_at": now
        }

        # Collect hierarchy of task IDs to notify parents
        hierarchy = []
        curr = task_id
        visited = set()
        while curr and curr not in visited:
            visited.add(curr)
            hierarchy.append(curr)
            task = self.get_task(curr)
            curr = task["parent_id"] if task else None

        # Collect unique listeners to avoid double notification
        to_notify = []
        seen = set()
        with self._lock:
            for tid in hierarchy:
                for listener in self._listeners.get(tid, []):
                    if listener not in seen:
                        to_notify.append(listener)
                        seen.add(listener)

        for listener in to_notify:
            try:
                listener(msg)
            except Exception as e:
                log.error("Sub-agent listener error: %s", e)

    def get_messages(self, task_id: str) -> list[dict]:
        rows = self.db.query("SELECT * FROM subagent_messages WHERE task_id = ? ORDER BY id", (task_id,))
        return [dict(r) for r in rows]

    def subscribe(self, task_id: str, callback: Callable[[dict], None]):
        with self._lock:
            if task_id not in self._listeners:
                self._listeners[task_id] = []
            if callback not in self._listeners[task_id]:
                self._listeners[task_id].append(callback)

    def unsubscribe(self, task_id: str, callback: Callable[[dict], None]):
        with self._lock:
            if task_id in self._listeners:
                if callback in self._listeners[task_id]:
                    self._listeners[task_id].remove(callback)
                if not self._listeners[task_id]:
                    del self._listeners[task_id]
