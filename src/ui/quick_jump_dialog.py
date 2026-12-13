"""Globalna paleta poleceń i szybkiego skoku (Ctrl+K) po wszystkich listach i akcjach."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text
from src.models import LIST_TYPE_LABELS, Perfume

_MAX_PERFUME_RESULTS = 60

_QUICK_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("cmd:sotd", "✨ Co dziś nałożyć? (Doradca Dnia SOTD)", "doradca dnia sotd nałożyć losuj"),
    ("cmd:arena_new", "⚔️ Arena Testów — wylosuj nową czwórkę", "arena test czwórka para ranking"),
    ("cmd:cart", "🛒 Koszyk i planer zakupów budżetowych", "koszyk zakupy budżet sklep zamówienie"),
    ("cmd:declutter", "🧹 Przegląd kolekcji — co sprzedać lub oddać?", "declutter sprzedać oddać zapomniane rotacja"),
    ("cmd:wear_log", "📅 Dziennik noszenia i kalendarz aplikacji", "dziennik noszenie kalendarz historia aplikacje"),
    ("cmd:shops", "🏪 Przejdź do zakładki Sklepy", "sklepy oferty cennik sprzedawca"),
    ("cmd:stats", "📊 Przejdź do Statystyk kolekcji", "statystyki wykresy noszenie budżet"),
    ("cmd:export", "📤 Eksport i Kopia Zapasowa (JSON / .db / PNG)", "eksport backup kopia json db png"),
    ("cmd:theme", "🌗 Przełącz motyw jasny / ciemny", "motyw ciemny jasny theme"),
)


class QuickJumpDialog(QDialog):
    """Lekkie okno Ctrl+K do błyskawicznego skoku do dowolnego perfuma lub akcji."""

    def __init__(self, perfumes: Sequence[Perfume], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("🔎 Szybki skok i polecenia (Ctrl+K)")
        self.resize(560, 440)
        self._perfumes = list(perfumes)
        self.selected_action: tuple[str, object] | None = None  # ("perfume", Perfume) | ("cmd", str)

        self._cmd_entries: list[tuple[str, str, str]] = [
            (cmd_key, label, normalize_search_text(f"{label} {keywords}"))
            for cmd_key, label, keywords in _QUICK_COMMANDS
        ]
        self._perfume_entries: list[tuple[Perfume, str, str]] = []
        for p in self._perfumes:
            scope = (
                f"Sklep: {p.shop_name}"
                if (p.list_type == "shop" and p.shop_name)
                else LIST_TYPE_LABELS.get(p.list_type, p.list_type)
            )
            tier_txt = f" [Tier {p.tier}]" if p.tier else ""
            label = f"🧴 {p.display_title}{tier_txt}  —  {scope}"
            hay = normalize_search_text(f"{p.display_title} {p.brand} {scope} {' '.join(p.user_tags)}")
            self._perfume_entries.append((p, label, hay))

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setPlaceholderText("Wpisz nazwę perfuma, markę, sklep lub polecenie (Enter = przejdź)...")
        self.search_edit.textChanged.connect(self._populate)
        self.search_edit.returnPressed.connect(self._accept_current)
        root.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("CandidateList")
        self.list_widget.itemActivated.connect(self._on_item_activated)
        self.search_edit.installEventFilter(self)
        self.list_widget.installEventFilter(self)
        root.addWidget(self.list_widget, 1)

        hint = QLabel("↑↓ Nawigacja · Enter = Otwórz · Shift+Enter = 🧴 Zaloguj noszenie · Esc = Zamknij")
        hint.setProperty("muted", True)
        hint.setStyleSheet("font-size: 11px; background: transparent;")
        root.addWidget(hint)

        self._populate("")
        self.search_edit.setFocus()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            obj in (self.search_edit, self.list_widget)
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
        ):
            if (
                event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            ):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    data = cur.data(Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and len(data) == 2 and data[0] == "perfume":
                        self.selected_action = ("wear_today", data[1])
                        self.accept()
                        return True
            if obj is self.search_edit and event.key() in (
                Qt.Key.Key_Up,
                Qt.Key.Key_Down,
                Qt.Key.Key_PageUp,
                Qt.Key.Key_PageDown,
            ):
                self.list_widget.keyPressEvent(event)
                return True
        return super().eventFilter(obj, event)

    def _populate(self, raw_query: str) -> None:
        tokens = [t for t in normalize_search_text(raw_query).split() if t]
        self.list_widget.clear()

        # 1. Pasujące szybkie komendy
        for cmd_key, label, hay in self._cmd_entries:
            if not tokens or all(tok in hay for tok in tokens):
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, ("cmd", cmd_key))
                self.list_widget.addItem(it)

        # 2. Pasujące perfumy ze wszystkich list
        added = 0
        overflow = 0
        for p, label, hay in self._perfume_entries:
            if tokens and not all(tok in hay for tok in tokens):
                continue
            if added < _MAX_PERFUME_RESULTS:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, ("perfume", p))
                self.list_widget.addItem(it)
                added += 1
            else:
                overflow += 1

        if overflow > 0:
            more = QListWidgetItem(f"… i jeszcze {overflow} wyników — doprecyzuj frazę wyszukiwania")
            more.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(more)

        if self.list_widget.count() == 0:
            empty = QListWidgetItem("Brak pasujących perfum ani poleceń.")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(empty)
        else:
            self.list_widget.setCurrentRow(0)

    def _accept_current(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is not None:
            self._on_item_activated(cur)

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self.selected_action = data
            self.accept()
