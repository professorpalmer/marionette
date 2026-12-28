"""Close the provider request of a turn when the user presses Stop.

A stream read blocks, and a driver that looks at a flag between two lines still
lets the provider write (and bill) the whole reply. The send loop opens a
:func:`request_scope`. Each connection or process that a driver starts inside
that scope registers a close function. :meth:`RequestAbort.abort` calls them
from the thread of the Stop button, so the blocked read ends at once.

A scope that was aborted stays aborted: a retry in the same scope starts no
new request.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator, Optional

ABORTED_MESSAGE = "The request was stopped."


class RequestAborted(Exception):
    """The user stopped the turn that owns this request."""

    # True: the Stop came before the connection was open, so nothing went out.
    before_send = False


class RequestAbort:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closers: dict = {}
        self.aborted = False

    def abort(self) -> None:
        with self._lock:
            self.aborted = True
            closers, self._closers = list(self._closers.values()), {}
        for close in closers:
            try:
                close()
            except Exception:
                pass

    def attach(self, close: Callable[[], None]) -> Callable[[], None]:
        """Register ``close`` and return the function that takes it out again.

        Raises :class:`RequestAborted` after it called ``close`` when the scope
        was aborted before.
        """
        key = object()
        with self._lock:
            aborted = self.aborted
            if not aborted:
                self._closers[key] = close
        if aborted:
            try:
                close()
            except Exception:
                pass
            raise RequestAborted(ABORTED_MESSAGE)

        def detach() -> None:
            with self._lock:
                self._closers.pop(key, None)

        return detach


_scope: ContextVar[Optional[RequestAbort]] = ContextVar("pm_request_abort", default=None)


@contextmanager
def request_scope(scope: RequestAbort) -> Iterator[RequestAbort]:
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


def scope_open() -> bool:
    return _scope.get() is not None


def is_aborted() -> bool:
    scope = _scope.get()
    return scope is not None and scope.aborted


def check_aborted() -> None:
    if is_aborted():
        raise RequestAborted(ABORTED_MESSAGE)


def attach(close: Callable[[], None]) -> Callable[[], None]:
    """Register ``close`` in the open scope. No scope: nothing to do."""
    scope = _scope.get()
    return scope.attach(close) if scope is not None else (lambda: None)


def abort_request() -> None:
    """Abort the open scope from inside, for example for a looped reply."""
    scope = _scope.get()
    if scope is not None:
        scope.abort()
