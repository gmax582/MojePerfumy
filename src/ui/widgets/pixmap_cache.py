"""Współdzielony LRU cache miniaturek flakonów z asynchronicznym dekodowaniem QImage i obsługą HiDPI (DPR)."""

from __future__ import annotations

import contextlib
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QCoreApplication, QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap
from shiboken6 import isValid as _qt_is_valid


class _PixmapBridge(QObject):
    """Mostek dostarczający zdekodowane QImage z wątków QThreadPool z powrotem do wątku UI."""

    imageDecoded = Signal(str, object, float, int)  # cache_key, QImage | None, dpr, generation


class _DecodeImageTask(QRunnable):
    """Dekoduje i skaluje miniaturę w tle jako wątkobezpieczne QImage (bez blokowania pętli paint())."""

    def __init__(
        self,
        key: str,
        path: str,
        target_w: int,
        target_h: int,
        dpr: float,
        generation: int,
        bridge: _PixmapBridge,
    ) -> None:
        super().__init__()
        self._key = key
        self._path = path
        self._target_w = target_w
        self._target_h = target_h
        self._dpr = dpr
        self._generation = generation
        self._bridge = bridge

    def run(self) -> None:
        if PixmapCache._current_generation_for_path(self._path) != self._generation:
            return
        img_out: QImage | None = None
        try:
            p = Path(self._path)
            if p.exists():
                reader = QImageReader(str(p))
                reader.setAutoTransform(True)
                reader.setAllocationLimit(64)
                orig_size = reader.size()
                if orig_size.isValid() and (orig_size.width() > self._target_w or orig_size.height() > self._target_h):
                    scaled = orig_size.scaled(self._target_w, self._target_h, Qt.AspectRatioMode.KeepAspectRatio)
                    if scaled.isValid() and scaled.width() > 0 and scaled.height() > 0:
                        reader.setScaledSize(scaled)
                img = reader.read()
                if not img.isNull():
                    if img.width() > self._target_w or img.height() > self._target_h:
                        img_out = img.scaled(
                            self._target_w,
                            self._target_h,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    else:
                        img_out = img
        except OSError:
            img_out = None
        if PixmapCache._current_generation_for_path(self._path) != self._generation:
            return
        with contextlib.suppress(RuntimeError):
            self._bridge.imageDecoded.emit(self._key, img_out, self._dpr, self._generation)


class PixmapCache:
    """LRU cache miniaturek HiDPI z negatywnym cache'owaniem i asynchronicznym ładowaniem poza paint()."""

    MAX_ENTRIES: ClassVar[int] = 300
    _MAX_PATH_GENERATIONS: ClassVar[int] = 1000
    _gen_lock: ClassVar[threading.Lock] = threading.Lock()
    _cache: ClassVar[OrderedDict[str, QPixmap | None]] = OrderedDict()
    _in_flight: ClassVar[dict[str, tuple[int, list[Callable[[], None]]]]] = {}
    _global_generation: ClassVar[int] = 0
    _path_generations: ClassVar[dict[str, int]] = {}
    _bridge: ClassVar[_PixmapBridge | None] = None

    @classmethod
    def _current_generation_for_path(cls, path: str) -> int:
        with cls._gen_lock:
            return max(cls._global_generation, cls._path_generations.get(path, 0))

    @classmethod
    def _path_from_key(cls, key: str) -> str:
        return key.split("|", 1)[0]

    @classmethod
    def _ensure_bridge(cls) -> _PixmapBridge:
        if cls._bridge is None or not _qt_is_valid(cls._bridge):
            app = QCoreApplication.instance()
            bridge = _PixmapBridge(app)
            bridge.imageDecoded.connect(cls._on_image_decoded)
            cls._bridge = bridge
        return cls._bridge

    @classmethod
    def _make_key(cls, path: str, width: int, height: int, dpr: float) -> str:
        safe_dpr = max(1.0, round(float(dpr or 1.0), 2))
        if safe_dpr == 1.0:
            return f"{path}|{width}x{height}"
        return f"{path}|{width}x{height}@{safe_dpr:.2f}"

    @classmethod
    def _on_image_decoded(cls, key: str, img: object, dpr: float, generation: int) -> None:
        path = cls._path_from_key(key)
        expected_gen = cls._current_generation_for_path(path)
        entry = cls._in_flight.get(key)
        if generation < expected_gen:
            # Wynik przestarzały po invalidate()/clear() — odrzuć bez nadpisywania cache'u
            if entry is not None and entry[0] == generation:
                cls._in_flight.pop(key, None)
            return

        callbacks: list[Callable[[], None]] = []
        if entry is not None and entry[0] == generation:
            cls._in_flight.pop(key, None)
            callbacks = entry[1]

        if isinstance(img, QImage) and not img.isNull():
            pix = QPixmap.fromImage(img)
            if not pix.isNull():
                pix.setDevicePixelRatio(max(1.0, float(dpr or 1.0)))
                cls._store(key, pix)
            else:
                cls._store(key, None)
        else:
            cls._store(key, None)

        for cb in callbacks:
            try:
                cb()
            except RuntimeError:
                pass
            except Exception:  # noqa: BLE001
                pass

    @classmethod
    def get(cls, path: str, width: int, height: int, *, dpr: float = 1.0) -> QPixmap | None:
        """Synchroniczny odczyt z cache / dysku (dla testów, podglądu i operacji jednorazowych)."""
        if not path:
            return None
        safe_dpr = max(1.0, round(float(dpr or 1.0), 2))
        key = cls._make_key(path, width, height, safe_dpr)
        if key in cls._cache:
            cls._cache.move_to_end(key)
            return cls._cache[key]

        p = Path(path)
        if not p.is_file():
            cls._store(key, None)
            return None

        target_w = max(1, round(width * safe_dpr))
        target_h = max(1, round(height * safe_dpr))
        try:
            reader = QImageReader(str(p))
            reader.setAutoTransform(True)
            reader.setAllocationLimit(64)
            src_size = reader.size()
            if src_size.isValid() and (src_size.width() > target_w or src_size.height() > target_h):
                reader.setScaledSize(src_size.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio))
            img = reader.read()
        except OSError:
            cls._store(key, None)
            return None
        if img.isNull():
            cls._store(key, None)
            return None
        if img.width() > target_w or img.height() > target_h:
            img = img.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        scaled = QPixmap.fromImage(img)
        if scaled.isNull():
            cls._store(key, None)
            return None
        scaled.setDevicePixelRatio(safe_dpr)
        cls._store(key, scaled)
        return scaled

    @classmethod
    def get_async(
        cls,
        path: str,
        width: int,
        height: int,
        *,
        dpr: float = 1.0,
        on_ready: Callable[[], None] | None = None,
    ) -> QPixmap | None:
        """Nieblokujący odczyt do użycia w paint(): zwraca QPixmap z RAM albo zleca dekodowanie w tle."""
        if not path:
            return None
        safe_dpr = max(1.0, round(float(dpr or 1.0), 2))
        key = cls._make_key(path, width, height, safe_dpr)
        if key in cls._cache:
            cls._cache.move_to_end(key)
            return cls._cache[key]

        # W testach/środowiskach bez działającego QCoreApplication wykonaj bezpieczny fallback synchroniczny
        if QCoreApplication.instance() is None:
            return cls.get(path, width, height, dpr=safe_dpr)

        gen = cls._current_generation_for_path(path)
        existing = cls._in_flight.get(key)
        if existing is not None and existing[0] == gen:
            if on_ready is not None and on_ready not in existing[1]:
                existing[1].append(on_ready)
            return None

        cls._in_flight[key] = (gen, [on_ready] if on_ready is not None else [])
        bridge = cls._ensure_bridge()
        task = _DecodeImageTask(
            key,
            path,
            max(1, round(width * safe_dpr)),
            max(1, round(height * safe_dpr)),
            safe_dpr,
            gen,
            bridge,
        )
        QThreadPool.globalInstance().start(task)
        return None

    @classmethod
    def _store(cls, key: str, value: QPixmap | None) -> None:
        cls._cache[key] = value
        cls._cache.move_to_end(key)
        if len(cls._cache) > cls.MAX_ENTRIES:
            cls._cache.popitem(last=False)

    @classmethod
    def invalidate(cls, path: str) -> None:
        """Usuwa wpisy dla wskazanej ścieżki (np. po pobraniu nowej miniatury na dysk)."""
        if not path:
            return
        with cls._gen_lock:
            if len(cls._path_generations) >= cls._MAX_PATH_GENERATIONS:
                cls._global_generation = max(
                    cls._global_generation,
                    max(cls._path_generations.values(), default=0),
                ) + 1
                cls._path_generations.clear()
            else:
                cur_gen = max(cls._global_generation, cls._path_generations.get(path, 0))
                cls._path_generations[path] = cur_gen + 1
        prefix = f"{path}|"
        for k in [key for key in cls._cache if key.startswith(prefix)]:
            cls._cache.pop(k, None)
        for k in [key for key in cls._in_flight if key.startswith(prefix)]:
            cls._in_flight.pop(k, None)

    @classmethod
    def clear(cls) -> None:
        with cls._gen_lock:
            cls._global_generation += 1
            cls._path_generations.clear()
        cls._cache.clear()
        cls._in_flight.clear()
