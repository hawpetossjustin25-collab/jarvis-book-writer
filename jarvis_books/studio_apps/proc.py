"""Runs an app's command line so that stopping its job stops the app too."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

_local = threading.local()
POLL_S = 0.25
STOP_GRACE_S = 5.0  # after `stop` fires, time for the app to finish printing (a crash's backtrace) before it's killed


class Halted(subprocess.SubprocessError):
    """The command was stopped early because of what it printed (`stop`) or because it went quiet (`quiet_s`)."""

    def __init__(self, cmd: list, reason: str, stdout: str, stderr: str):
        super().__init__(reason)
        self.cmd, self.reason, self.stdout, self.stderr = cmd, reason, stdout, stderr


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
        stop: Optional[Callable[[str], Optional[str]]] = None, quiet_s: Optional[float] = None,
        **kw) -> subprocess.CompletedProcess:
    """subprocess.run, but killed when this thread's job is cancelled (raises writer.pipeline.Cancelled).
    With `stop` or `quiet_s` (text output captured), the output is read as it comes: when stop(output so far) returns
    a reason, or nothing is printed for quiet_s seconds, the app is killed and Halted is raised. A crashed app that
    hangs instead of exiting (Godot on Windows) is then caught in seconds rather than at the timeout."""
    if stop is not None or quiet_s is not None:
        return _run_watched(cmd, timeout, stop, quiet_s, kw)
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


def _run_watched(cmd: list, timeout: Optional[float], stop: Optional[Callable[[str], Optional[str]]],
                 quiet_s: Optional[float], kw: dict) -> subprocess.CompletedProcess:
    cancel = getattr(_local, "cancel", None)
    if cancel is not None and cancel.is_set():
        from jarvis_books.writer.pipeline import Cancelled
        raise Cancelled("stopped before it started")
    kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    kw.setdefault("encoding", "utf-8")
    kw.setdefault("errors", "replace")
    if sys.platform.startswith("win"):
        kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    out: list[str] = []
    err: list[str] = []
    lock = threading.Lock()
    heard = [time.monotonic()]

    def read(stream, into: list[str]) -> None:
        for line in iter(stream.readline, ""):
            with lock:
                into.append(line)
                heard[0] = time.monotonic()

    start = time.monotonic()
    p = subprocess.Popen(cmd, **kw)
    readers = [threading.Thread(target=read, args=(p.stdout, out), daemon=True),
               threading.Thread(target=read, args=(p.stderr, err), daemon=True)]
    for t in readers:
        t.start()
    reason, fired = None, None
    try:
        while p.poll() is None:
            time.sleep(POLL_S)
            now = time.monotonic()
            with lock:
                text, last = "".join(out) + "".join(err), heard[0]
            if cancel is not None and cancel.is_set():
                _kill_tree(p)
                from jarvis_books.writer.pipeline import Cancelled
                raise Cancelled(f"stopped {cmd[0]}")
            if timeout is not None and now - start > timeout:
                _kill_tree(p)
                raise subprocess.TimeoutExpired(cmd, timeout)
            if reason is None and stop is not None:
                reason = stop(text)
                fired = now if reason else None
            if reason is None and quiet_s is not None and now - last > quiet_s:
                reason, fired = f"{cmd[0]} printed nothing for {int(quiet_s)} seconds", now - STOP_GRACE_S
            if reason and now - fired >= STOP_GRACE_S:
                _kill_tree(p)
                break
    finally:
        if p.poll() is None:
            _kill_tree(p)
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        for t, f in zip(readers, (p.stdout, p.stderr)):
            t.join(timeout=5)
            if not t.is_alive():  # a helper outside the tree still holding the pipe: closing would wait on the reader
                try:
                    f.close()
                except OSError:
                    pass
    stdout, stderr = "".join(out), "".join(err)
    if reason is None and stop is not None:
        reason = stop(stdout + stderr)  # it printed the reason and exited by itself before the next check
    if reason:
        raise Halted(cmd, reason, stdout, stderr)
    return subprocess.CompletedProcess(cmd, p.returncode, stdout, stderr)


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
