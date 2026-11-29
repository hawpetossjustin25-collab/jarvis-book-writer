"""Runs an app's command line so that stopping its job stops the app too."""
from __future__ import annotations

import subprocess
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
    with subprocess.Popen(cmd, **kw) as p:
        while True:
            try:
                out, err = p.communicate(timeout=POLL_S)
                break
            except subprocess.TimeoutExpired:
                if cancel.is_set() or (deadline is not None and time.monotonic() > deadline):
                    p.kill()
                    p.communicate()
                    if cancel.is_set():
                        raise Cancelled(f"stopped {cmd[0]}") from None
                    raise subprocess.TimeoutExpired(cmd, timeout) from None
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)
