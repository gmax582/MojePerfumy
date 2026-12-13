"""Wspólna konfiguracja pytest: czyszczenie osieroconych okien Qt między testami (brak narastania allWidgets)."""

from __future__ import annotations

import gc
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _cleanup_qt_top_level_widgets():
    yield
    try:
        from PySide6.QtCore import QEvent  # noqa: PLC0415
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415
    except ImportError:
        return
    app = QApplication.instance()
    if app is None:
        return
    for widget in list(app.topLevelWidgets()):
        if widget.isVisible():
            widget.close()
        widget.deleteLater()
    app.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    app.processEvents()
    gc.collect()
    app.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    app.processEvents()
