"""Konfiguracja lekkiego logowania diagnostycznego do pliku dla MojePerfumy."""

from __future__ import annotations

import contextlib
import logging
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOCK = threading.Lock()
_CONFIGURED = False
_ACTIVE_LOG_FILE: Path | None = None


def default_log_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "data"


def get_log_file_path(fallback_dir: Path | None = None) -> Path:
    """Zwraca ścieżkę aktywnego pliku logu (lub domyślną ścieżkę w katalogu danych)."""
    with _LOCK:
        if _ACTIVE_LOG_FILE is not None:
            return _ACTIVE_LOG_FILE
    target_dir = fallback_dir or default_log_dir()
    return target_dir / "moje_perfumy.log"


class _SafeRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler odporny na chwilowe blokady pliku na Windows (PermissionError przy rotacji)."""

    _last_rollover_fail: float = 0.0

    def doRollover(self) -> None:
        import time as _time  # noqa: PLC0415

        now = _time.monotonic()
        if self._last_rollover_fail > 0.0 and (now - self._last_rollover_fail) < 60.0:
            return
        try:
            super().doRollover()
            self._last_rollover_fail = 0.0
        except OSError:
            # Na Windows antywirus/indeksator potrafi chwilowo zablokować plik — nie przerywaj aplikacji ani nie powtarzaj w pętli
            self._last_rollover_fail = now
            with contextlib.suppress(OSError):
                if self.stream is not None:
                    self.stream.close()
                    self.stream = None


def setup_logging(log_dir: Path | None = None, *, force: bool = False) -> logging.Logger:
    """Inicjalizuje logger aplikacji z rotacją pliku (max 1 MB, 2 kopie).

    Wywoływane jawnie na starcie aplikacji (`main.py`), dzięki czemu import modułów
    w testach jednostkowych nie zanieczyszcza produkcyjnego pliku `data/moje_perfumy.log`.
    """
    global _CONFIGURED, _ACTIVE_LOG_FILE
    logger = logging.getLogger("moje_perfumy")
    with _LOCK:
        if _CONFIGURED and not force:
            return logger

        if force:
            for h in list(logger.handlers):
                logger.removeHandler(h)
                with contextlib.suppress(OSError):
                    h.close()
        else:
            for h in list(logger.handlers):
                if isinstance(h, logging.NullHandler):
                    logger.removeHandler(h)

        logger.setLevel(logging.INFO)
        logger.propagate = False
        target_dir = log_dir or default_log_dir()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            log_file = target_dir / "moje_perfumy.log"
            handler = _SafeRotatingFileHandler(
                log_file,
                maxBytes=1_048_576,
                backupCount=2,
                encoding="utf-8",
                delay=True,
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
            )
            logger.addHandler(handler)
            _ACTIVE_LOG_FILE = log_file
            _CONFIGURED = True
        except OSError:
            if not logger.handlers:
                logger.addHandler(logging.NullHandler())
            _ACTIVE_LOG_FILE = None
            _CONFIGURED = False

        return logger


def get_logger(name: str) -> logging.Logger:
    """Zwraca logger potomny bez efektu ubocznego tworzenia pliku na dysku w trakcie importu."""
    root_logger = logging.getLogger("moje_perfumy")
    with _LOCK:
        if not root_logger.handlers:
            root_logger.addHandler(logging.NullHandler())
    return logging.getLogger(f"moje_perfumy.{name}")
