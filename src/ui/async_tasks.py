"""Lekkie zadania asynchroniczne w QThreadPool dla operacji dyskowych i konserwacji bazy."""

from __future__ import annotations

import contextlib
import threading
import weakref
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_RUNNABLES: set[FunctionRunnable] = set()


class _TaskSignals(QObject):
    """Sygnały wyniku dla zadania wykonywanego poza wątkiem GUI."""

    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()


class FunctionRunnable(QRunnable):
    """Uruchamia funkcję callable w QThreadPool i bezpiecznie emituje sygnał wyniku."""

    def __init__(self, fn: Callable[[], Any]) -> None:
        super().__init__()
        self._fn: Callable[[], Any] | None = fn
        self.signals = _TaskSignals()
        self.setAutoDelete(False)

    def run(self) -> None:
        fn = self._fn
        self._fn = None
        if fn is None:
            self.signals.finished.emit()
            return
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 — granica wątku roboczego
            self.signals.failed.emit(str(exc) or type(exc).__name__)
        else:
            self.signals.succeeded.emit(result)
        finally:
            self.signals.finished.emit()


def run_in_thread_pool(
    fn: Callable[[], Any],
    *,
    on_success: Callable[[Any], None] | None = None,
    on_error: Callable[[str], None] | None = None,
    on_finished: Callable[[], None] | None = None,
    pool: QThreadPool | None = None,
    parent: QObject | None = None,
) -> FunctionRunnable:
    """Uruchamia zadanie w QThreadPool, utrzymując referencję aż do dostarczenia sygnałów na wątku docelowym."""
    runnable = FunctionRunnable(fn)
    alive = True
    parent_ref = weakref.ref(parent) if parent is not None else None

    def _mark_dead(*_args: object) -> None:
        nonlocal alive
        alive = False

    def _release() -> None:
        if parent_ref is not None:
            p_obj = parent_ref()
            if p_obj is not None:
                _safe_disconnect(p_obj, _mark_dead)
        with _ACTIVE_LOCK:
            _ACTIVE_RUNNABLES.discard(runnable)

    if parent is not None:
        parent.destroyed.connect(_mark_dead)

    if on_success is not None:
        runnable.signals.succeeded.connect(lambda val: on_success(val) if alive else None)
    if on_error is not None:
        runnable.signals.failed.connect(lambda msg: on_error(msg) if alive else None)
    if on_finished is not None:
        runnable.signals.finished.connect(lambda: on_finished() if alive else None)
    # Usuń z _ACTIVE_RUNNABLES dopiero po obsłużeniu kolejkowanego sygnału na wątku GUI (brak wyścigu z GC)
    runnable.signals.finished.connect(_release)

    with _ACTIVE_LOCK:
        _ACTIVE_RUNNABLES.add(runnable)
    target_pool = pool if pool is not None else QThreadPool.globalInstance()
    try:
        target_pool.start(runnable)
    except Exception:
        _release()
        raise
    return runnable


def _safe_disconnect(obj: QObject, slot: Callable[..., Any]) -> None:
    with contextlib.suppress(RuntimeError, TypeError):
        obj.destroyed.disconnect(slot)
