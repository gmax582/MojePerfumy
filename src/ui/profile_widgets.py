"""Komponenty wizualne profili domowników: okrągły awatar, karta w sidebarze i kafelki logowania."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.models import UserProfile
from src.text_utils import pl_plural
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import ensure_contrast_text_color, plain_label, plain_tooltip


class ProfileAvatarWidget(QWidget):
    """Ręcznie rysowany (Antialiasing) okrągły awatar z ikoną emoji lub inicjałami."""

    def __init__(
        self,
        *,
        color: str = "#E5B55C",
        icon: str = "",
        initials: str = "?",
        diameter: int = 40,
        border_color: str = "#374563",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._color = color
        self._icon = icon
        self._initials = initials
        self._diameter = diameter
        self._border_color = border_color
        self.setFixedSize(diameter, diameter)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_avatar(
        self,
        *,
        color: str | None = None,
        icon: str | None = None,
        initials: str | None = None,
        border_color: str | None = None,
    ) -> None:
        if color is not None:
            self._color = color
        if icon is not None:
            self._icon = icon
        if initials is not None:
            self._initials = initials
        if border_color is not None:
            self._border_color = border_color
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        bg = QColor(self._color)
        if not bg.isValid():
            bg = QColor("#E5B55C")

        border = QColor(self._border_color)
        if not border.isValid():
            border = bg.darker(135)

        inset = 1.5
        rect = QRectF(inset, inset, self._diameter - 2 * inset, self._diameter - 2 * inset)
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.5))
        painter.drawEllipse(rect)

        if self._icon:
            font = QFont("Segoe UI Emoji")
            font.setPixelSize(max(12, int(self._diameter * 0.48)))
            painter.setFont(font)
            painter.setPen(ensure_contrast_text_color(bg))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._icon)
        else:
            font = QFont("Segoe UI")
            font.setBold(True)
            font.setPixelSize(max(11, int(self._diameter * 0.37)))
            painter.setFont(font)
            painter.setPen(ensure_contrast_text_color(bg))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, (self._initials or "?")[:2])

        painter.end()


class SidebarProfileCard(QFrame):
    """Kompaktowa, klikalna karta aktywnego profilu na górze lewego paska nawigacji."""

    clicked = Signal()

    def __init__(
        self,
        profile: UserProfile,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._profile = profile
        self._pressed = False
        self.setObjectName("SidebarProfileCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("Kliknij, aby przełączyć, edytować lub dodać profil domownika [Ctrl+Shift+P]")

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 9, 10, 9)
        row.setSpacing(10)

        self._avatar = ProfileAvatarWidget(
            color=profile.avatar_color,
            icon=profile.avatar_icon,
            initials=profile.initials,
            diameter=36,
            border_color=palette.border_strong,
        )
        row.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        self._name_lbl = plain_label()
        self._name_lbl.setStyleSheet("font-size: 13px; font-weight: 700; background: transparent;")

        self._sub_lbl = QLabel("Zmień profil ▾")
        self._sub_lbl.setProperty("muted", True)
        self._sub_lbl.setStyleSheet("font-size: 11px; background: transparent;")

        text_col.addWidget(self._name_lbl)
        text_col.addWidget(self._sub_lbl)
        row.addLayout(text_col, 1)

        self.set_profile(profile)

    def set_profile(self, profile: UserProfile) -> None:
        self._profile = profile
        lock = " 🔒" if profile.has_pin else ""
        shown_name = profile.name if len(profile.name) <= 16 else profile.name[:15] + "…"
        self._name_lbl.setText(f"{shown_name}{lock}")
        base_tip = "Kliknij, aby przełączyć, edytować lub dodać profil domownika [Ctrl+Shift+P]"
        self.setToolTip(plain_tooltip(f"{profile.name}\n{base_tip}") if len(profile.name) > 16 else base_tip)
        self._avatar.set_avatar(
            color=profile.avatar_color,
            icon=profile.avatar_icon,
            initials=profile.initials,
            border_color=self._palette.border_strong,
        )

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._avatar.set_avatar(border_color=palette.border_strong)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if was_pressed and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ProfileTileCard(QFrame):
    """Kafelek profilu domownika na ekranie wyboru profilu."""

    selected = Signal(int)  # profile_id
    editRequested = Signal(int)  # profile_id
    deleteRequested = Signal(int)  # profile_id

    def __init__(
        self,
        profile: UserProfile,
        *,
        is_current: bool = False,
        can_delete: bool = True,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profile = profile
        self._can_delete = can_delete
        self._pressed = False
        self.setProperty("profileTile", True)
        self.setProperty("currentProfile", is_current)
        self.setMinimumSize(206, 240)
        self.setMaximumWidth(220)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        vl = QVBoxLayout(self)
        vl.setContentsMargins(12, 10, 12, 12)
        vl.setSpacing(6)

        # Górny pasek statusu + menu ⋮
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(4)

        badges: list[str] = []
        if is_current:
            badges.append("● Aktywny")
        if profile.has_pin:
            badges.append("🔒 PIN")
        badge_lbl = QLabel("  ".join(badges))
        badge_lbl.setProperty("tone", "accent" if is_current else "")
        badge_lbl.setProperty("muted", not is_current)
        badge_lbl.setStyleSheet("font-size: 10px; font-weight: 700; background: transparent;")
        top_row.addWidget(badge_lbl)
        top_row.addStretch()

        self._menu_btn = QPushButton("⋮")
        self._menu_btn.setProperty("variant", "ghost")
        self._menu_btn.setAutoDefault(False)
        self._menu_btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._menu_btn.setFixedSize(26, 26)
        self._menu_btn.setStyleSheet("padding: 0px; font-size: 15px; font-weight: 700;")
        self._menu_btn.setToolTip("Edytuj lub usuń profil")
        self._menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu_btn.clicked.connect(self._open_tile_menu)
        top_row.addWidget(self._menu_btn)
        vl.addLayout(top_row)

        avatar = ProfileAvatarWidget(
            color=profile.avatar_color,
            icon=profile.avatar_icon,
            initials=profile.initials,
            diameter=62,
            border_color=palette.accent if is_current else palette.border_strong,
        )
        vl.addWidget(avatar, 0, Qt.AlignmentFlag.AlignHCenter)

        name_lbl = plain_label(profile.name)
        name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_lbl.setWordWrap(True)
        name_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        name_font = QFont("Segoe UI")
        name_font.setBold(True)
        name_font.setPixelSize(15)
        name_lbl.setFont(name_font)
        max_text_w = 176
        if " " not in profile.name and name_lbl.fontMetrics().horizontalAdvance(profile.name) > max_text_w:
            name_lbl.setText(name_lbl.fontMetrics().elidedText(profile.name, Qt.TextElideMode.ElideRight, max_text_w))
            name_lbl.setToolTip(plain_tooltip(profile.name))
        name_rect = name_lbl.fontMetrics().boundingRect(
            0, 0, max_text_w, 400, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, name_lbl.text()
        )
        name_lbl.setMinimumHeight(name_rect.height() + 4)
        name_lbl.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent;")
        vl.addWidget(name_lbl)

        if profile.owned_count == 0 and profile.wishlist_count == 0 and profile.shop_count == 0 and profile.shops_count == 0:
            stats_txt = "Nowa, pusta kolekcja"
        else:
            stats_txt = f"{profile.owned_count} w kolekcji · {profile.wishlist_count} życzeń"
            if profile.shops_count > 1:
                shop_word = pl_plural(profile.shops_count, "sklep", "sklepy", "sklepów")
                stats_txt += f" · {profile.shops_count} {shop_word} ({profile.shop_count})"
            elif profile.shop_count > 0:
                stats_txt += f" · {profile.shop_count} w sklepie"
            elif profile.shops_count == 1:
                stats_txt += " · 1 pusty sklep"
        stats_lbl = plain_label(stats_txt)
        stats_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        stats_lbl.setWordWrap(True)
        stats_lbl.setProperty("muted", True)
        stats_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        vl.addWidget(stats_lbl)

        theme_txt = "☀ Motyw jasny" if profile.theme == "light" else "🌙 Motyw ciemny"
        theme_lbl = QLabel(theme_txt)
        theme_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme_lbl.setProperty("muted", True)
        theme_lbl.setStyleSheet("font-size: 10px; background: transparent;")
        vl.addWidget(theme_lbl)
        vl.addStretch()

    def _open_tile_menu(self) -> None:
        if self._profile.id is None:
            return
        menu = QMenu(self)
        act_edit = menu.addAction("✎ Edytuj profil...")
        act_edit.triggered.connect(lambda: self.editRequested.emit(int(self._profile.id)))
        act_del = menu.addAction("🗑 Usuń profil...")
        act_del.setEnabled(self._can_delete)
        act_del.triggered.connect(lambda: self.deleteRequested.emit(int(self._profile.id)))
        menu.exec(self._menu_btn.mapToGlobal(self._menu_btn.rect().bottomLeft()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._menu_btn.geometry().contains(event.position().toPoint()):
            self._pressed = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if was_pressed and event.button() == Qt.MouseButton.LeftButton and self._profile.id is not None:
            pos = event.position().toPoint()
            if self.rect().contains(pos) and not self._menu_btn.geometry().contains(pos):
                self.selected.emit(int(self._profile.id))
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self._profile.id is not None:
            self.selected.emit(int(self._profile.id))
            event.accept()
            return
        super().keyPressEvent(event)


class AddProfileTileCard(QFrame):
    """Kafelek '＋ Dodaj nowy profil' w siatce wyboru profili."""

    clicked = Signal()

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pressed = False
        self.setProperty("profileTile", True)
        self.setProperty("addTile", True)
        self.setMinimumSize(206, 240)
        self.setMaximumWidth(220)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        vl = QVBoxLayout(self)
        vl.setContentsMargins(14, 16, 14, 16)
        vl.setSpacing(8)
        vl.addStretch()

        plus_lbl = QLabel("＋")
        plus_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        plus_lbl.setFixedSize(56, 56)
        plus_lbl.setStyleSheet(
            f"font-size: 28px; font-weight: 700; color: {palette.accent}; "
            f"background-color: {palette.surface}; border: 1px solid {palette.border_strong}; "
            "border-radius: 28px;"
        )
        vl.addWidget(plus_lbl, 0, Qt.AlignmentFlag.AlignHCenter)

        title = QLabel("Dodaj nowy profil")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")
        vl.addWidget(title)

        sub = QLabel("np. Mama, Tata, Gość")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setProperty("muted", True)
        sub.setStyleSheet("font-size: 11px; background: transparent;")
        vl.addWidget(sub)
        vl.addStretch()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if was_pressed and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)
