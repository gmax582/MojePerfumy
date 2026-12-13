"""Nieinwazyjne powiadomienie Toast (zawija tekst i zamyka się kliknięciem)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget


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

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def _on_action_clicked(self) -> None:
        cb = self._action_cb
        self._action_cb = None
        self._timer.stop()
        self.hide()
        if cb is not None:
            cb()

    def show_message(
        self,
        message: str,
        duration_ms: int = 3000,
        *,
        action_label: str = "",
        on_action: Callable[[], None] | None = None,
    ) -> None:
        self._label.setText(message)
        if action_label and on_action is not None:
            self._action_cb = on_action
            self._action_btn.setText(action_label)
            self._action_btn.show()
        else:
            self._action_cb = None
            self._action_btn.hide()
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start(duration_ms)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        max_w = max(240, min(560, parent.width() - 44))
        btn_reserve = 110 if self._action_btn.isVisible() else 0
        self._label.setMaximumWidth(max(140, max_w - 28 - btn_reserve))
        self.adjustSize()
        w = min(max_w, max(240, self.sizeHint().width()))
        h = max(36, self.sizeHint().height())
        self.setGeometry(parent.width() - w - 22, parent.height() - h - 22, w, h)

    _reposition = reposition

    def mousePressEvent(self, event) -> None:
        self._timer.stop()
        self.hide()
        super().mousePressEvent(event)
