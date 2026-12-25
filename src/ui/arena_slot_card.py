"""Karta pojedynczego slotu zapachu w Arenie Testów (wydzielona z ranking_arena_tab.py)."""

from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDrag, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.ranking_engine import PerfumeRatingStats
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import PixmapCache, set_plain_text_format

PLACE_LABELS: dict[int, str] = {1: "🥇 1.", 2: "🥈 2.", 3: "🥉 3.", 4: "4."}
SLOT_CODES: tuple[str, ...] = ("A", "B", "C", "D")
_SLOT_MIME_TYPE = "application/x-mojeperfumy-arena-slot"


class ArenaSlotCard(QFrame):
    """Karta pojedynczego zapachu w aktualnie testowanej czwórce / trójce / parze."""

    placePicked = Signal(int, int)  # slot_index, place (1..4)
    rerollRequested = Signal(int)  # slot_index
    manualPickRequested = Signal(int)  # slot_index
    timelineNotesRequested = Signal(int)  # slot_index
    removeSlotRequested = Signal(int)  # slot_index
    spotLabelChanged = Signal(int, str)  # slot_index, new_label
    excludeRequested = Signal(int)  # slot_index
    jumpRequested = Signal(int)  # perfume_id
    swapRequested = Signal(int, int)  # source_slot_index, target_slot_index

    def __init__(self, slot_index: int, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.slot_index = slot_index
        self._palette = palette
        self._perfume: Perfume | None = None
        self._stats: PerfumeRatingStats | None = None
        self._spot_label = ""
        self._selection_reason = ""
        self._place: int | None = None
        self._group_size = 4
        self._blind_mode = False
        self._has_image = False
        self._drag_start_pos = None
        self._peer_slot_labels: list[tuple[int, str]] = []

        self.setProperty("card", "true")
        self.setAcceptDrops(True)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)

        self._spot_lbl = set_plain_text_format(QLabel(""))
        self._spot_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; background: transparent;")
        self._spot_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._spot_lbl.setToolTip("Kliknij, aby zmienić opis strefy aplikacji (lub przeciągnij na inną kartę, aby zamienić miejscami)")
        self._spot_lbl.mousePressEvent = self._on_spot_label_pressed  # type: ignore[method-assign]
        self._spot_lbl.mouseMoveEvent = self._on_spot_label_moved  # type: ignore[method-assign]
        self._spot_lbl.mouseReleaseEvent = self._on_spot_label_released  # type: ignore[method-assign]
        top.addWidget(self._spot_lbl, 1)

        self._reason_lbl = set_plain_text_format(QLabel(""))
        self._reason_lbl.setProperty("muted", True)
        self._reason_lbl.setStyleSheet("font-size: 10.5px; font-weight: 600; background: transparent;")
        top.addWidget(self._reason_lbl)

        self._btn_swap = QPushButton("⇄")
        self._btn_swap.setProperty("variant", "icon")
        self._btn_swap.setFixedSize(30, 28)
        self._btn_swap.setToolTip("Zamień ten zapach (z notatką i miejscem) z inną kartą A–D")
        self._btn_swap.clicked.connect(self._show_swap_menu)

        self._btn_pin = QPushButton("📌")
        self._btn_pin.setProperty("variant", "icon")
        self._btn_pin.setCheckable(True)
        self._btn_pin.setFixedSize(30, 28)
        self._btn_pin.setToolTip("Zablokuj ten zapach przy kolejnym losowaniu grupy")

        self._btn_reroll = QPushButton("🎲")
        self._btn_reroll.setProperty("variant", "icon")
        self._btn_reroll.setFixedSize(30, 28)
        self._btn_reroll.setToolTip("Wymień tylko ten zapach innym optymalnym kandydatem")
        self._btn_reroll.clicked.connect(lambda: self.rerollRequested.emit(self.slot_index))

        self._btn_pick = QPushButton("🔍")
        self._btn_pick.setProperty("variant", "icon")
        self._btn_pick.setFixedSize(30, 28)
        self._btn_pick.setToolTip("Wybierz ręcznie inny zapach do tego slotu")
        self._btn_pick.clicked.connect(lambda: self.manualPickRequested.emit(self.slot_index))

        self._btn_timeline = QPushButton("🕒 Notatki")
        self._btn_timeline.setStyleSheet("padding: 3px 8px; font-size: 11px; min-height: 24px;")
        self._btn_timeline.setToolTip(
            "Otwórz pełny dziennik pojedynczych notatek z datą, godziną, fazą i edycją daty/godziny"
        )
        self._btn_timeline.clicked.connect(lambda: self.timelineNotesRequested.emit(self.slot_index))

        self._btn_jump = QPushButton("👁")
        self._btn_jump.setProperty("variant", "icon")
        self._btn_jump.setFixedSize(28, 28)
        self._btn_jump.setToolTip("Pokaż ten zapach w Kolekcji")
        self._btn_jump.clicked.connect(self._on_jump_clicked)

        self._btn_excl = QPushButton("🚫")
        self._btn_excl.setProperty("variant", "icon")
        self._btn_excl.setFixedSize(28, 28)
        self._btn_excl.setToolTip("Wyklucz ten zapach z losowania w Arenie i wymień slot")
        self._btn_excl.clicked.connect(lambda: self.excludeRequested.emit(self.slot_index))

        self._btn_remove = QPushButton("✕")
        self._btn_remove.setProperty("variant", "icon")
        self._btn_remove.setFixedSize(28, 28)
        self._btn_remove.setToolTip("Usuń ten slot z bieżącej grupy (min. 2 zapachy)")
        self._btn_remove.clicked.connect(lambda: self.removeSlotRequested.emit(self.slot_index))
        self._btn_remove.hide()

        top.addWidget(self._btn_timeline)
        top.addWidget(self._btn_swap)
        top.addWidget(self._btn_pin)
        top.addWidget(self._btn_reroll)
        top.addWidget(self._btn_pick)
        top.addWidget(self._btn_jump)
        top.addWidget(self._btn_excl)
        top.addWidget(self._btn_remove)
        root.addLayout(top)

        mid = QHBoxLayout()
        mid.setSpacing(10)

        self._thumb = set_plain_text_format(QLabel())
        self._thumb.setFixedSize(56, 72)
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mid.addWidget(self._thumb, 0, Qt.AlignmentFlag.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(3)
        self._title_lbl = set_plain_text_format(QLabel("—"))
        self._title_lbl.setWordWrap(True)
        self._title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700; background: transparent;")

        self._meta_lbl = set_plain_text_format(QLabel(""))
        self._meta_lbl.setProperty("muted", True)
        self._meta_lbl.setWordWrap(True)
        self._meta_lbl.setStyleSheet("font-size: 11px; background: transparent;")

        self._rating_lbl = set_plain_text_format(QLabel(""))
        self._rating_lbl.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")

        info.addWidget(self._title_lbl)
        info.addWidget(self._meta_lbl)
        info.addWidget(self._rating_lbl)
        info.addStretch()
        mid.addLayout(info, 1)
        root.addLayout(mid)

        places_row = QHBoxLayout()
        places_row.setSpacing(6)
        self._place_btns: dict[int, QPushButton] = {}
        for place in (1, 2, 3, 4):
            btn = QPushButton(PLACE_LABELS[place])
            btn.setCheckable(True)
            btn.setMinimumHeight(30)
            btn.clicked.connect(lambda _=False, pl=place: self.placePicked.emit(self.slot_index, pl))
            self._place_btns[place] = btn
            places_row.addWidget(btn, 1)
        root.addLayout(places_row)

        self._note_edit = QPlainTextEdit()
        self._note_edit.setPlaceholderText("Notatka z testu (Enter = nowa linia; np. projekcja, baza po 4h)...")
        self._note_edit.setMinimumHeight(46)
        self._note_edit.setMaximumHeight(76)
        root.addWidget(self._note_edit)

        self._apply_palette_styles()

    def _apply_thumb_style(self, *, has_image: bool) -> None:
        self._has_image = has_image
        p = self._palette
        if has_image:
            self._thumb.setStyleSheet(
                f"background-color: #FFFFFF; border-radius: 8px; border: 1px solid {p.border_strong}; "
                "color: #111827; font-weight: 700;"
            )
        else:
            self._thumb.setStyleSheet(
                f"background-color: {p.surface_alt}; border-radius: 8px; border: 1px solid {p.border_strong}; "
                f"color: {p.accent}; font-weight: 700;"
            )

    def _apply_palette_styles(self) -> None:
        p = self._palette
        self._apply_thumb_style(has_image=self._has_image)
        self._spot_lbl.setStyleSheet(f"font-size: 11.5px; font-weight: 700; color: {p.accent}; background: transparent;")
        self._rating_lbl.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {p.blue}; background: transparent;")

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._apply_palette_styles()
        self._refresh_visuals()

    def is_pinned(self) -> bool:
        return self._btn_pin.isChecked()

    def set_pinned(self, pinned: bool) -> None:
        self._btn_pin.setChecked(pinned)

    def perfume_id(self) -> int | None:
        return int(self._perfume.id) if (self._perfume and self._perfume.id is not None) else None

    def spot_label(self) -> str:
        return self._spot_label

    def place(self) -> int | None:
        return self._place

    def note_text(self) -> str:
        return self._note_edit.toPlainText().strip()

    def set_note_text(self, text: str) -> None:
        self._set_note_preserving_cursor(text)

    def _set_note_preserving_cursor(self, text: str) -> None:
        """Ustawia tekst notatki bez przeskakiwania kursora na początek (np. podczas odświeżenia karty w trakcie pisania)."""
        edit = self._note_edit
        current = edit.toPlainText()
        if current == text or current.strip() == text.strip():
            return
        cur = edit.textCursor()
        pos = cur.position()
        edit.setPlainText(text)
        cur = edit.textCursor()
        cur.setPosition(min(pos, len(text)))
        edit.setTextCursor(cur)

    def set_slot_data(
        self,
        perfume: Perfume | None,
        stats: PerfumeRatingStats | None,
        *,
        spot_label: str,
        group_size: int,
        place: int | None = None,
        note: str = "",
        selection_reason: str = "",
        blind_mode: bool = False,
    ) -> None:
        self._perfume = perfume
        self._stats = stats
        self._spot_label = spot_label
        self._selection_reason = selection_reason
        self._group_size = max(2, min(4, int(group_size)))
        self._place = place
        self._blind_mode = blind_mode
        self._set_note_preserving_cursor(note)
        for pl, btn in self._place_btns.items():
            btn.setVisible(pl <= self._group_size)
            btn.setChecked(self._place == pl)
        self._btn_remove.setVisible(self._group_size > 2)
        self._apply_podium_border(self._place)
        self._refresh_visuals()

    def set_peer_slot_labels(self, peers: list[tuple[int, str]]) -> None:
        self._peer_slot_labels = list(peers)

    def _show_swap_menu(self) -> None:
        if self._group_size < 2:
            return
        menu = QMenu(self._btn_swap)
        for idx in range(self._group_size):
            if idx == self.slot_index:
                continue
            code = SLOT_CODES[idx] if idx < len(SLOT_CODES) else str(idx + 1)
            extra = ""
            for p_idx, p_lbl in self._peer_slot_labels:
                if p_idx == idx and p_lbl:
                    extra = f" — {p_lbl}"
                    break
            menu.addAction(f"⇄ Zamień z [{code}]{extra}", lambda _=False, t=idx: self.swapRequested.emit(self.slot_index, t))
        if not menu.isEmpty():
            menu.exec(self._btn_swap.mapToGlobal(self._btn_swap.rect().bottomLeft()))

    def _on_spot_label_pressed(self, event) -> None:
        if event is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.position().toPoint()

    def _on_spot_label_moved(self, event) -> None:
        if self._drag_start_pos is None or event is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        if (event.position().toPoint() - self._drag_start_pos).manhattanLength() < 12:
            return
        self._drag_start_pos = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_SLOT_MIME_TYPE, str(self.slot_index).encode("ascii"))
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)

    def _on_spot_label_released(self, event) -> None:
        was_click = self._drag_start_pos is not None
        self._drag_start_pos = None
        if was_click:
            self._on_spot_label_clicked(event)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(_SLOT_MIME_TYPE):
            raw = bytes(event.mimeData().data(_SLOT_MIME_TYPE)).decode("ascii", errors="ignore")
            if raw.isdigit() and int(raw) != self.slot_index:
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        if event.mimeData().hasFormat(_SLOT_MIME_TYPE):
            raw = bytes(event.mimeData().data(_SLOT_MIME_TYPE)).decode("ascii", errors="ignore")
            if raw.isdigit() and int(raw) != self.slot_index:
                self.swapRequested.emit(int(raw), self.slot_index)
                event.acceptProposedAction()
                return
        event.ignore()

    def _on_spot_label_clicked(self, event) -> None:
        if event is not None and event.button() != Qt.MouseButton.LeftButton:
            return
        text, ok = QInputDialog.getText(
            self,
            "Strefa aplikacji",
            "Opis miejsca testu (np. Lewy nadgarstek, Blotter #1):",
            text=self._spot_label,
        )
        if ok:
            clean = text.strip()[:40]
            self.set_spot_label(clean)
            self.spotLabelChanged.emit(self.slot_index, clean)

    def _on_jump_clicked(self) -> None:
        pid = self.perfume_id()
        if pid is not None and not self._blind_mode:
            self.jumpRequested.emit(pid)

    def set_spot_label(self, spot_label: str) -> None:
        self._spot_label = spot_label
        self._refresh_visuals()

    def set_today_notes_count(self, count: int) -> None:
        self._today_notes_count = int(count)
        if getattr(self, "_blind_mode", False):
            self._btn_timeline.setText("🕒 Notatki")
        else:
            self._btn_timeline.setText(f"🕒 Notatki ({count})" if count > 0 else "🕒 Notatki")

    def _apply_podium_border(self, place: int | None) -> None:
        podium_colors = {1: "#E5B55C", 2: "#94A3B8", 3: "#C27D46"}
        border = podium_colors.get(place or 0)
        if border:
            self.setStyleSheet(
                f'QFrame[card="true"] {{ border: 2px solid {border}; border-radius: 12px; }}'
            )
        else:
            self.setStyleSheet("")

    def set_place(self, place: int | None) -> None:
        self._place = place
        for pl, btn in self._place_btns.items():
            btn.setChecked(place == pl)
        self._apply_podium_border(place)

    def set_blind_mode(self, blind: bool) -> None:
        self._blind_mode = blind
        self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        code = SLOT_CODES[self.slot_index] if self.slot_index < len(SLOT_CODES) else str(self.slot_index + 1)
        if self._spot_label:
            icon = "📄" if "blotter" in self._spot_label.casefold() else "✋"
            spot_txt = f"{icon} {self._spot_label}"
        else:
            spot_txt = f"Slot {code}"
        self._spot_lbl.setText(f"[{code}] {spot_txt}")

        if self._perfume is None:
            self._apply_thumb_style(has_image=False)
            self._thumb.setPixmap(QPixmap())
            self._thumb.setText("?")
            self._title_lbl.setText("Brak wybranego zapachu")
            self._meta_lbl.setText("")
            self._rating_lbl.setText("")
            self._reason_lbl.setText("")
            return

        if self._blind_mode:
            self._apply_thumb_style(has_image=False)
            self._thumb.setPixmap(QPixmap())
            self._thumb.setText(f"🙈\n{code}")
            self._title_lbl.setText(f"Zapach {code} (Ślepy test)")
            self._meta_lbl.setText("Nazwa ukryta do czasu zatwierdzenia wyniku.")
            self._rating_lbl.setText("")
            self._reason_lbl.setText("🙈 Ukryty powód" if self._selection_reason else "")
            self._btn_timeline.setText("🕒 Notatki")
            self._btn_jump.setEnabled(False)
            self._btn_excl.setEnabled(False)
            self._btn_pick.setEnabled(False)
            self._btn_reroll.setEnabled(False)
            return
        self._btn_jump.setEnabled(True)
        self._btn_excl.setEnabled(True)
        self._btn_pick.setEnabled(True)
        self._btn_reroll.setEnabled(True)
        cnt = getattr(self, "_today_notes_count", 0)
        self._btn_timeline.setText(f"🕒 Notatki ({cnt})" if cnt > 0 else "🕒 Notatki")

        self._reason_lbl.setText(self._selection_reason)

        img_path = self._perfume.image_local_path
        pix = PixmapCache.get_async(
            img_path,
            50,
            66,
            dpr=self.devicePixelRatioF(),
            on_ready=self._refresh_visuals if img_path else None,
        )
        if pix is not None:
            self._apply_thumb_style(has_image=True)
            self._thumb.setText("")
            self._thumb.setPixmap(pix)
        else:
            self._apply_thumb_style(has_image=False)
            self._thumb.setPixmap(QPixmap())
            initials = "".join(w[0].upper() for w in self._perfume.display_title.split()[:2]) or "P"
            self._thumb.setText(initials)

        self._title_lbl.setText(self._perfume.display_title)
        accords_txt = ", ".join(a.name for a in self._perfume.accords[:3])
        meta_parts = [x for x in (self._perfume.brand, self._perfume.item_kind, self._perfume.volume) if x]
        if accords_txt:
            meta_parts.append(accords_txt)
        self._meta_lbl.setText(" · ".join(meta_parts))

        if self._stats is not None and self._stats.sessions_count > 0:
            self._rating_lbl.setText(
                f"#{self._stats.rank_index} · {self._stats.display_score} pkt · "
                f"pewność {self._stats.confidence_pct}% ({self._stats.sessions_count} test.)"
            )
        else:
            self._rating_lbl.setText("Nowy w rankingu (0 testów)")


_ArenaSlotCard = ArenaSlotCard
