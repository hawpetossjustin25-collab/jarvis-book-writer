"""Runs an app's command line so that stopping its job stops the app too."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional

_local = threading.local()
POLL_S = 0.25


@contextmanager
def cancelling(cancel: Optional[threading.Event]) -> Iterator[None]:
    """Commands run by this thread inside the block are killed when `cancel` is set."""
    old = getattr(_local, "cancel", None)
    _local.cancel = cancel
    try:
        yield
    finally:
        _local.cancel = old


def cancel_requested() -> bool:
    """True when this thread runs inside `cancelling` and its job has been stopped (for work that isn't a command)."""
    cancel = getattr(_local, "cancel", None)
    return cancel is not None and cancel.is_set()


def run(cmd: list, *, timeout: Optional[float] = None, capture_output: bool = False,
        **kw) -> subprocess.CompletedProcess:
    """subprocess.run, but killed when this thread's job is cancelled (raises writer.pipeline.Cancelled)."""
    cancel = getattr(_local, "cancel", None)
    if cancel is None:
        return subprocess.run(cmd, timeout=timeout, capture_output=capture_output, **kw)
    from jarvis_books.writer.pipeline import Cancelled
    if cancel.is_set():
        raise Cancelled("stopped before it started")
    if capture_output:
        kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = None if timeout is None else time.monotonic() + timeout
    if sys.platform.startswith("win"):
        kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True  # its own process group, so helpers it starts are stopped with it
    with subprocess.Popen(cmd, **kw) as p:
        while True:
            try:
                out, err = p.communicate(timeout=POLL_S)
                break
            except subprocess.TimeoutExpired:
                if cancel.is_set() or (deadline is not None and time.monotonic() > deadline):
                    _kill_tree(p)
                    try:
                        p.communicate(timeout=10)
                    except subprocess.TimeoutExpired:  # something outside the tree still holds the pipes
                        for f in (p.stdout, p.stderr):
                            if f is not None:
                                f.close()
                    if cancel.is_set():
                        raise Cancelled(f"stopped {cmd[0]}") from None
                    raise subprocess.TimeoutExpired(cmd, timeout) from None
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _kill_tree(p: subprocess.Popen) -> None:
    """Stops the app and every process it started (an art sync's exporters, say)."""
    try:
        if sys.platform.startswith("win"):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass
