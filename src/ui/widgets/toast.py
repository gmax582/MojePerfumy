"""Nieinwazyjne powiadomienie Toast (zawija tekst, pauzuje na hover i chroni akcję Cofnij)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from src.ui.widgets.colors import escape_qt_mnemonic


class ToastNotification(QFrame):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("ToastBanner")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Kliknij, aby zamknąć")
        hl = QHBoxLayout(self)
        hl.setContentsMargins(14, 9, 14, 9)
        hl.setSpacing(10)
        self._label = QLabel()
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setWordWrap(True)
        hl.addWidget(self._label, 1)

        self._action_cb: Callable[[], None] | None = None
        self._action_btn = QPushButton("")
        self._action_btn.setProperty("variant", "primary")
        self._action_btn.setStyleSheet("padding: 3px 10px; font-size: 11.5px; border-radius: 6px;")
        self._action_btn.clicked.connect(self._on_action_clicked)
        self._action_btn.hide()
        hl.addWidget(self._action_btn, 0)

        self._pending_queue: deque[tuple[str, int, str, Callable[[], None] | None]] = deque(maxlen=5)
        self._hovered = False
        self._paused_remaining_ms = 0

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self.hide()

    def _on_timeout(self) -> None:
        self._action_cb = None
        self._action_btn.hide()
        self._paused_remaining_ms = 0
        if self._pending_queue:
            msg, dur, albl, acb = self._pending_queue.popleft()
            self._display_now(msg, dur, action_label=albl, on_action=acb)
            return
        self.hide()

    def _on_action_clicked(self) -> None:
        cb = self._action_cb
        self._action_cb = None
        self._action_btn.hide()
        self._pending_queue.clear()
        self._timer.stop()
        self._paused_remaining_ms = 0
        self.hide()
        if cb is not None:
            cb()

    def _display_now(
        self,
        message: str,
        duration_ms: int,
        *,
        action_label: str = "",
        on_action: Callable[[], None] | None = None,
    ) -> None:
        self._label.setText(message)
        if action_label and on_action is not None:
            self._action_cb = on_action
            self._action_btn.setText(escape_qt_mnemonic(action_label))
            self._action_btn.show()
        else:
            self._action_cb = None
            self._action_btn.hide()
        self.reposition()
        self.show()
        self.raise_()
        if self._hovered:
            self._paused_remaining_ms = max(1200, int(duration_ms))
            self._timer.stop()
        else:
            self._paused_remaining_ms = 0
            self._timer.start(duration_ms)

    def show_message(
        self,
        message: str,
        duration_ms: int = 3000,
        *,
        action_label: str = "",
        on_action: Callable[[], None] | None = None,
    ) -> None:
        is_action = bool(action_label and on_action is not None)
        has_active_action = self.isVisible() and self._action_cb is not None
        if has_active_action and not is_action:
            # Nie pozwól zwykłej informacji nadpisać aktywnego przycisku np. „↩ Cofnij”
            self._pending_queue.append((message, duration_ms, action_label, on_action))
            return
        self._pending_queue.clear()
        self._display_now(message, duration_ms, action_label=action_label, on_action=on_action)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        if self._timer.isActive():
            rem = self._timer.remainingTime()
            if rem > 0:
                self._paused_remaining_ms = rem
            self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        if self.isVisible() and not self._timer.isActive() and self._paused_remaining_ms > 0:
            self._timer.start(max(1200, self._paused_remaining_ms))
            self._paused_remaining_ms = 0
        super().leaveEvent(event)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        max_w = max(240, min(560, parent.width() - 44))
        btn_reserve = (self._action_btn.sizeHint().width() + 14) if self._action_btn.isVisible() else 0
        self._label.setMaximumWidth(max(140, max_w - 28 - btn_reserve))
        self.adjustSize()
        w = min(max_w, max(240, self.sizeHint().width()))
        h = max(36, self.sizeHint().height())
        self.setGeometry(parent.width() - w - 22, parent.height() - h - 22, w, h)

    _reposition = reposition

    def mousePressEvent(self, event) -> None:
        self._timer.stop()
        self._paused_remaining_ms = 0
        self._action_cb = None
        if self._pending_queue:
            msg, dur, albl, acb = self._pending_queue.popleft()
            self._display_now(msg, dur, action_label=albl, on_action=acb)
        else:
            self.hide()
        super().mousePressEvent(event)
