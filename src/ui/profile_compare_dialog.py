"""Okno porównania kolekcji i list życzeń dwóch profili domowników (F7)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.enrichment import open_external_url
from src.models import Perfume, UserProfile
from src.profile_compare import (
    ProfileComparisonReport,
    compare_profiles,
    format_gift_wishlist_text,
)
from src.ui.profile_dialogs import prompt_pin_if_needed
from src.ui.profile_widgets import ProfileAvatarWidget
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import copy_text_with_button_feedback, escape_qt_mnemonic, plain_tooltip, set_plain_text_format


class _NumSortItem(QTableWidgetItem):
    """Element tabeli sortujący po wartości liczbowej (np. pozycji w rankingu)."""

    def __init__(self, text: str, sort_val: float) -> None:
        super().__init__(text)
        self._sort_val = float(sort_val)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumSortItem):
            return self._sort_val < other._sort_val
        return super().__lt__(other)


class ProfileCompareDialog(QDialog):
    """Porównuje aktywny profil z wybranym profilem domownika (wspólne, rekomendacje, prezenty)."""

    addToMyWishlistRequested = Signal(object)  # Perfume z kolekcji drugiego profilu

    def __init__(
        self,
        db: PerfumeDatabase,
        my_profile: UserProfile,
        other_profiles: list[UserProfile],
        *,
        initial_other_id: int | None = None,
        unlocked_profile_ids: set[int] | None = None,
        on_add_to_wishlist: Callable[[Perfume], bool] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._my_profile = my_profile
        self._other_profiles = [p for p in other_profiles if p.id is not None]
        self._on_add_wishlist_cb = on_add_to_wishlist
        self._palette = palette
        self._unlocked_ids: set[int] = set(unlocked_profile_ids or ())
        self._added_perfume_ids: set[int] = set()
        self._current_other_idx: int = -1
        self._report_cache: dict[int, ProfileComparisonReport] = {}
        self.current_report: ProfileComparisonReport | None = None

        self.setWindowTitle("Porównanie profili domowników")
        self.resize(980, 680)
        self.setMinimumSize(780, 520)
        self.setModal(True)

        self._build_ui()

        # Wybierz profil początkowy (preferuj przekazany, w przeciwnym razie pierwszy bez PIN-u)
        start_idx = 0
        if initial_other_id is not None:
            for idx, prof in enumerate(self._other_profiles):
                if prof.id == initial_other_id:
                    start_idx = idx
                    break
        else:
            for idx, prof in enumerate(self._other_profiles):
                if not prof.has_pin or (prof.id is not None and int(prof.id) in self._unlocked_ids):
                    start_idx = idx
                    break

        if self._other_profiles:
            self._combo_other.blockSignals(True)
            self._combo_other.setCurrentIndex(start_idx)
            self._combo_other.blockSignals(False)
            self._current_other_idx = start_idx
            self._load_for_other(self._other_profiles[start_idx], prompt_pin=False)

    # ------------------------------------------------------------------
    # Budowa interfejsu
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # Nagłówek z wyborem drugiego profilu
        hdr = QFrame()
        hdr.setProperty("card", "subtle")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(12)

        my_avatar = ProfileAvatarWidget(
            color=self._my_profile.avatar_color,
            icon=self._my_profile.avatar_icon,
            initials=self._my_profile.initials,
            diameter=36,
            border_color=self._palette.accent,
        )
        my_lbl = set_plain_text_format(QLabel(self._my_profile.name))
        my_lbl.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")

        arrow = QLabel("⇄")
        arrow.setStyleSheet(
            f"font-size: 18px; font-weight: 700; color: {self._palette.accent}; background: transparent;"
        )

        self._combo_other = QComboBox()
        self._combo_other.setMinimumWidth(240)
        self._populate_other_combo()
        self._combo_other.currentIndexChanged.connect(self._on_other_combo_changed)

        hl.addWidget(my_avatar)
        hl.addWidget(my_lbl)
        hl.addWidget(arrow)
        hl.addWidget(QLabel("Porównaj z:"))
        hl.addWidget(self._combo_other)
        hl.addStretch()

        self._shared_accords_lbl = set_plain_text_format(QLabel(""))
        self._shared_accords_lbl.setProperty("muted", True)
        self._shared_accords_lbl.setStyleSheet("font-size: 12px; background: transparent;")
        hl.addWidget(self._shared_accords_lbl)
        root.addWidget(hdr)

        # Stos: 0 = bramka PIN, 1 = pełny raport
        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

        self._stack.addWidget(self._build_locked_page())
        self._stack.addWidget(self._build_report_page())

        # Stopka
        footer = QHBoxLayout()
        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        self._status_lbl.setStyleSheet("font-size: 12px; background: transparent;")
        footer.addWidget(self._status_lbl, 1)

        self._btn_copy_summary = QPushButton("📋 Kopiuj podsumowanie")
        self._btn_copy_summary.setEnabled(False)
        self._btn_copy_summary.clicked.connect(self._on_copy_summary)
        footer.addWidget(self._btn_copy_summary)

        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        root.addLayout(footer)

    @staticmethod
    def _build_search_haystack(*perfumes: Perfume) -> str:
        parts: list[str] = []
        for p in perfumes:
            parts.append(p.display_title)
            parts.append(p.brand)
            parts.extend(a.name for a in p.accords)
            parts.extend(p.notes.all_notes())
            parts.extend(p.user_tags)
        return " ".join(x for x in parts if x).casefold()

    def _apply_table_filter(self, raw_q: str = "") -> None:
        from src.collection_filter import _compile_exclude_patterns, normalize_search_text, parse_search_query  # noqa: PLC0415

        inc_tokens, exc_tokens = parse_search_query(raw_q)
        exc_pats = _compile_exclude_patterns(exc_tokens)
        has_q = bool(inc_tokens or exc_tokens)
        hide_recs_wl = hasattr(self, "_chk_hide_recs_wishlisted") and self._chk_hide_recs_wishlisted.isChecked()
        hide_gifts_own = hasattr(self, "_chk_hide_gifts_owned") and self._chk_hide_gifts_owned.isChecked()

        tbl_meta = (
            (self.shared_table, self._shared_empty_lbl, "Brak wspólnych perfum w posiadanych kolekcjach.", 0, "🤝 Wspólne"),
            (self.wishlist_overlap_table, None, "", -1, ""),
            (self.recommendations_table, self._recs_empty_lbl, "Brak nowych propozycji do przetestowania z tej kolekcji.", 1, "🧪 Co przetestować"),
            (self.gifts_table, self._gifts_empty_lbl, "Lista Życzeń tego profilu jest pusta.", 2, ""),
        )
        other_name = self.current_report.other_profile.name if self.current_report is not None else ""
        for tbl, empty_lbl, default_empty, tab_idx, base_tab_lbl in tbl_meta:
            visible_rows = 0
            total_rows = tbl.rowCount()
            for r in range(total_rows):
                it0 = tbl.item(r, 0)
                hidden_hay = str(it0.data(Qt.ItemDataRole.UserRole + 2) or "") if it0 is not None else ""
                meta_flags = int(it0.data(Qt.ItemDataRole.UserRole + 3) or 0) if it0 is not None else 0
                match = True
                if (tbl is self.recommendations_table and hide_recs_wl and (meta_flags & 1)) or (
                    tbl is self.gifts_table and hide_gifts_own and (meta_flags & 2)
                ):
                    match = False
                if match and has_q:
                    row_txt = " ".join(
                        (tbl.item(r, c).text() if tbl.item(r, c) is not None else "") for c in range(tbl.columnCount())
                    )
                    hay = normalize_search_text(f"{row_txt} {hidden_hay}")
                    match = all(t in hay for t in inc_tokens) and all(pat.search(hay) is None for pat in exc_pats)
                tbl.setRowHidden(r, not match)
                if match:
                    visible_rows += 1
            if empty_lbl is not None:
                if total_rows == 0:
                    empty_lbl.setText(default_empty)
                    empty_lbl.show()
                    tbl.hide()
                elif visible_rows == 0:
                    empty_lbl.setText(
                        f"Brak pozycji pasujących do filtra „{raw_q.strip()}”."
                        if has_q
                        else "Wszystkie pozycje zostały ukryte przez aktywny filtr."
                    )
                    empty_lbl.show()
                    tbl.hide()
                else:
                    empty_lbl.hide()
                    tbl.show()
            if tab_idx >= 0 and hasattr(self, "tabs"):
                lbl = f"🎁 Lista Życzeń {escape_qt_mnemonic(other_name)}" if tab_idx == 2 else base_tab_lbl
                is_filtered_tab = has_q or (
                    (tab_idx == 1 and hide_recs_wl) or (tab_idx == 2 and hide_gifts_own)
                )
                cnt_txt = f"{visible_rows}/{total_rows}" if is_filtered_tab else f"{total_rows}"
                self.tabs.setTabText(tab_idx, f"{lbl} ({cnt_txt})")
            if tbl is self.wishlist_overlap_table and hasattr(self, "_wl_overlap_box"):
                self._wl_overlap_box.setVisible(total_rows > 0 and visible_rows > 0)
        if hasattr(self, "_btn_copy_gifts"):
            vis_gifts = sum(1 for r in range(self.gifts_table.rowCount()) if not self.gifts_table.isRowHidden(r))
            self._btn_copy_gifts.setEnabled(vis_gifts > 0)

    def _on_copy_summary(self) -> None:
        rep = self.current_report
        if rep is None:
            return
        ov_txt = f"{rep.taste_overlap_pct:.1f}%" if rep.taste_overlap_pct is not None else "brak danych"
        lines = [
            f"Porównanie profili: {rep.my_profile.name} ⇄ {rep.other_profile.name}",
            f"Zgodność gustu: {ov_txt}",
            f"Wspólne w kolekcji: {len(rep.shared_owned)} | Twoje życzenia u nich: {len(rep.my_wishlist_they_own)} | Pomysły na prezent: {len(rep.other_wishlist_gifts)}",
        ]
        if rep.shared_accords:
            lines.append("Wspólne akordy: " + ", ".join(rep.shared_accords))
        elif rep.shared_notes:
            lines.append("Wspólne nuty: " + ", ".join(rep.shared_notes))
        if rep.recommendations_to_try:
            lines.append("\nTop 5 rekomendacji do przetestowania:")
            for idx, rec in enumerate(rep.recommendations_to_try[:5], start=1):
                lines.append(f"  {idx}. {rec.perfume.display_title} ({rec.match_score}%)")
        copy_text_with_button_feedback(
            self._btn_copy_summary,
            "\n".join(lines),
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj podsumowanie",
        )

    def _build_locked_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setProperty("card", "subtle")
        card.setFixedWidth(440)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(24, 24, 24, 24)
        cl.setSpacing(12)
        cl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._lock_title = set_plain_text_format(QLabel("🔒 Profil zabezpieczony PIN-em"))
        self._lock_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lock_title.setStyleSheet("font-size: 15px; font-weight: 700; background: transparent;")

        self._lock_sub = QLabel(
            "Aby porównać kolekcje i zobaczyć listę życzeń tego domownika, wpisz jego PIN lub hasło."
        )
        self._lock_sub.setWordWrap(True)
        self._lock_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lock_sub.setProperty("muted", True)

        self._btn_unlock = QPushButton("🔓 Odblokuj profil")
        self._btn_unlock.setProperty("variant", "primary")
        self._btn_unlock.clicked.connect(self._on_unlock_clicked)

        cl.addWidget(self._lock_title)
        cl.addWidget(self._lock_sub)
        cl.addWidget(self._btn_unlock, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(card)
        return page

    def _build_report_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Pasek 4 kart KPI
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_overlap_val, self._kpi_overlap_sub = self._add_kpi_card(
            kpi_row, "Zgodność gustu", self._palette.accent
        )
        self._kpi_shared_val, self._kpi_shared_sub = self._add_kpi_card(
            kpi_row, "Wspólne w kolekcji", self._palette.blue
        )
        self._kpi_try_val, self._kpi_try_sub = self._add_kpi_card(
            kpi_row, "Twoje życzenia u nich", self._palette.success
        )
        self._kpi_gifts_val, self._kpi_gifts_sub = self._add_kpi_card(
            kpi_row, "Pomysły na prezent", self._palette.purple
        )
        layout.addLayout(kpi_row)

        self._table_filter_edit = QLineEdit()
        self._table_filter_edit.setClearButtonEnabled(True)
        self._table_filter_edit.setPlaceholderText("🔎 Filtruj wiersze w tabelach po nazwie, marce lub akordzie...")
        self._table_filter_edit.textChanged.connect(self._apply_table_filter)
        layout.addWidget(self._table_filter_edit)

        # 3 zakładki
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # Zakładka 1: Wspólne zapachy + "Masz na Życzeniach, a oni już mają"
        tab_shared = QWidget()
        tsl = QVBoxLayout(tab_shared)
        tsl.setContentsMargins(10, 10, 10, 10)
        tsl.setSpacing(10)

        self._wl_overlap_box = QFrame()
        self._wl_overlap_box.setProperty("card", "subtle")
        wbl = QVBoxLayout(self._wl_overlap_box)
        wbl.setContentsMargins(12, 10, 12, 10)
        wbl.setSpacing(6)
        self._wl_overlap_hdr = set_plain_text_format(
            QLabel("💡 Z Twojej Listy Życzeń — już w kolekcji drugiego profilu (możesz przetestować!)")
        )
        self._wl_overlap_hdr.setStyleSheet(
            f"font-size: 12px; font-weight: 700; color: {self._palette.success}; background: transparent;"
        )
        wbl.addWidget(self._wl_overlap_hdr)

        self.wishlist_overlap_table = self._make_table(
            ["Twoje #", "Zapach z Twojej Listy Życzeń", "U drugiego profilu", "Ocena / Tier"]
        )
        self.wishlist_overlap_table.setMaximumHeight(165)
        wbl.addWidget(self.wishlist_overlap_table)
        tsl.addWidget(self._wl_overlap_box)

        shared_lbl = QLabel("Wspólne perfumy w obu kolekcjach")
        shared_lbl.setProperty("cardHeader", True)
        tsl.addWidget(shared_lbl)

        self.shared_table = self._make_table(["Zapach", "Twój ranking / ocena", "Drugi profil", "Tier (Ty / B)"])
        tsl.addWidget(self.shared_table, 1)
        self._shared_empty_lbl = QLabel("Brak wspólnych perfum w posiadanych kolekcjach.")
        self._shared_empty_lbl.setProperty("muted", True)
        self._shared_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._shared_empty_lbl.hide()
        tsl.addWidget(self._shared_empty_lbl)
        self.tabs.addTab(tab_shared, "🤝 Wspólne")

        # Zakładka 2: Co przetestować
        tab_recs = QWidget()
        trl = QVBoxLayout(tab_recs)
        trl.setContentsMargins(10, 10, 10, 10)
        trl.setSpacing(8)

        self._recs_hint_lbl = set_plain_text_format(
            QLabel(
                "Zapachy z kolekcji drugiego profilu, których jeszcze nie masz — posortowane wg zgodności akordów i nut z Twoim gustem."
            )
        )
        self._recs_hint_lbl.setProperty("muted", True)
        self._recs_hint_lbl.setWordWrap(True)
        recs_top = QHBoxLayout()
        recs_top.addWidget(self._recs_hint_lbl, 1)
        self._chk_hide_recs_wishlisted = QCheckBox("Ukryj już na Życzeniach")
        self._chk_hide_recs_wishlisted.toggled.connect(
            lambda _c: self._apply_table_filter(self._table_filter_edit.text() if hasattr(self, "_table_filter_edit") else "")
        )
        recs_top.addWidget(self._chk_hide_recs_wishlisted)
        trl.addLayout(recs_top)

        self.recommendations_table = self._make_table(
            ["Dopasowanie", "Zapach", "Wspólne akordy i nuty", "Ocena / Forma", "Akcje"]
        )
        trl.addWidget(self.recommendations_table, 1)
        self._recs_empty_lbl = QLabel("Brak nowych propozycji do przetestowania z tej kolekcji.")
        self._recs_empty_lbl.setProperty("muted", True)
        self._recs_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._recs_empty_lbl.hide()
        trl.addWidget(self._recs_empty_lbl)
        self.tabs.addTab(tab_recs, "🧪 Co przetestować")

        # Zakładka 3: Pomysły na prezent (Lista Życzeń drugiego profilu)
        tab_gifts = QWidget()
        tgl = QVBoxLayout(tab_gifts)
        tgl.setContentsMargins(10, 10, 10, 10)
        tgl.setSpacing(8)

        gift_top = QHBoxLayout()
        self._gifts_hint_lbl = set_plain_text_format(
            QLabel("Lista Życzeń drugiego profilu ułożona wg jego priorytetu:")
        )
        self._gifts_hint_lbl.setProperty("muted", True)
        gift_top.addWidget(self._gifts_hint_lbl, 1)

        self._chk_hide_gifts_owned = QCheckBox("Ukryj posiadane")
        self._chk_hide_gifts_owned.toggled.connect(
            lambda _c: self._apply_table_filter(self._table_filter_edit.text() if hasattr(self, "_table_filter_edit") else "")
        )
        gift_top.addWidget(self._chk_hide_gifts_owned)

        self._btn_copy_gifts = QPushButton("📋 Kopiuj listę prezentową")
        self._btn_copy_gifts.clicked.connect(self._copy_gifts_to_clipboard)
        gift_top.addWidget(self._btn_copy_gifts)
        tgl.addLayout(gift_top)

        self.gifts_table = self._make_table(["#", "Zapach", "Forma / Poj.", "Tier", "Cena / Ocena", "Status", "Akcje"])
        tgl.addWidget(self.gifts_table, 1)
        self._gifts_empty_lbl = QLabel("Lista Życzeń tego profilu jest pusta.")
        self._gifts_empty_lbl.setProperty("muted", True)
        self._gifts_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._gifts_empty_lbl.hide()
        tgl.addWidget(self._gifts_empty_lbl)
        self.tabs.addTab(tab_gifts, "🎁 Pomysł na prezent")

        return page

    def _add_kpi_card(self, parent_layout: QHBoxLayout, title: str, color: str) -> tuple[QLabel, QLabel]:
        card = QFrame()
        card.setProperty("card", "subtle")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(2)

        t_lbl = QLabel(title)
        t_lbl.setProperty("muted", True)
        t_lbl.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")

        v_lbl = set_plain_text_format(QLabel("—"))
        v_lbl.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {color}; background: transparent;")

        s_lbl = set_plain_text_format(QLabel(""))
        s_lbl.setProperty("muted", True)
        s_lbl.setStyleSheet("font-size: 11px; background: transparent;")

        cl.addWidget(t_lbl)
        cl.addWidget(v_lbl)
        cl.addWidget(s_lbl)
        parent_layout.addWidget(card, 1)
        return v_lbl, s_lbl

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tbl.setAlternatingRowColors(False)
        tbl.verticalHeader().setVisible(False)
        tbl.horizontalHeader().setStretchLastSection(False)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        if len(headers) >= 2:
            tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        return tbl

    # ------------------------------------------------------------------
    # Logika wyboru i odblokowania profilu
    # ------------------------------------------------------------------
    def _populate_other_combo(self) -> None:
        self._combo_other.clear()
        for prof in self._other_profiles:
            icon = prof.avatar_icon or "👤"
            if prof.has_pin and prof.id is not None and int(prof.id) not in self._unlocked_ids:
                suffix = " 🔒"
            elif prof.has_pin:
                suffix = " 🔓"
            else:
                suffix = ""
            self._combo_other.addItem(f"{icon}  {prof.name}{suffix}", int(prof.id) if prof.id is not None else -1)

    def is_locked_view_active(self) -> bool:
        return self._stack.currentIndex() == 0

    def select_other_profile(self, profile_id: int) -> bool:
        for idx, prof in enumerate(self._other_profiles):
            if prof.id == profile_id:
                self._combo_other.setCurrentIndex(idx)
                return not self.is_locked_view_active() and self._current_other_idx == idx
        return False

    def _is_unlocked(self, prof: UserProfile) -> bool:
        return (not prof.has_pin) or (prof.id is not None and int(prof.id) in self._unlocked_ids)

    def _on_other_combo_changed(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._other_profiles):
            return
        prof = self._other_profiles[idx]
        if self._load_for_other(prof, prompt_pin=True):
            self._current_other_idx = idx
            return
        # Użytkownik anulował PIN — wróć do poprzednio odblokowanego profilu, jeśli istnieje
        if (
            0 <= self._current_other_idx < len(self._other_profiles)
            and self._current_other_idx != idx
            and self._is_unlocked(self._other_profiles[self._current_other_idx])
        ):
            self._combo_other.blockSignals(True)
            self._combo_other.setCurrentIndex(self._current_other_idx)
            self._combo_other.blockSignals(False)
        else:
            self._current_other_idx = idx
            self._show_locked_for(prof)

    def _on_unlock_clicked(self) -> None:
        idx = self._combo_other.currentIndex()
        if idx < 0 or idx >= len(self._other_profiles):
            return
        self._load_for_other(self._other_profiles[idx], prompt_pin=True)

    def _show_locked_for(self, prof: UserProfile) -> None:
        self.current_report = None
        self._shared_accords_lbl.setText("")
        self._lock_title.setText(f"🔒 Profil „{prof.name}” jest zabezpieczony PIN-em")
        self._btn_unlock.setText(f"🔓 Odblokuj profil „{escape_qt_mnemonic(prof.name)}”")
        self._stack.setCurrentIndex(0)
        if hasattr(self, "_btn_copy_summary"):
            self._btn_copy_summary.setEnabled(False)

    def _load_for_other(self, prof: UserProfile, *, prompt_pin: bool) -> bool:
        if prof.id is None:
            return False
        if not self._is_unlocked(prof):
            if not prompt_pin:
                self._show_locked_for(prof)
                return False
            if not prompt_pin_if_needed(
                self._db,
                prof,
                title="Porównanie profili — wymagany PIN",
                heading=f"Wpisz PIN profilu „{prof.name}”, aby porównać kolekcje",
                action_label="Odblokuj",
                palette=self._palette,
                parent=self,
            ):
                return False
            self._unlocked_ids.add(int(prof.id))
            cur_idx = self._combo_other.currentIndex()
            self._combo_other.blockSignals(True)
            self._populate_other_combo()
            self._combo_other.setCurrentIndex(cur_idx)
            self._combo_other.blockSignals(False)

        my_pid = self._my_profile.id
        other_pid = int(prof.id)
        report = self._report_cache.get(other_pid)
        if report is None:
            has_app = QApplication.instance() is not None
            if has_app:
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                report = compare_profiles(
                    self._my_profile,
                    self._db.list_perfumes("owned", profile_id=my_pid),
                    self._db.list_perfumes("wishlist", profile_id=my_pid),
                    prof,
                    self._db.list_perfumes("owned", profile_id=other_pid),
                    self._db.list_perfumes("wishlist", profile_id=other_pid),
                )
                self._report_cache[other_pid] = report
            finally:
                if has_app:
                    QApplication.restoreOverrideCursor()
        self.current_report = report
        self._render_report(report)
        self._stack.setCurrentIndex(1)
        if hasattr(self, "_btn_copy_summary"):
            self._btn_copy_summary.setEnabled(True)
        return True

    # ------------------------------------------------------------------
    # Renderowanie raportu
    # ------------------------------------------------------------------
    def _render_report(self, report: ProfileComparisonReport) -> None:
        other_name = report.other_profile.name

        if report.taste_overlap_pct is not None:
            self._kpi_overlap_val.setText(f"{report.taste_overlap_pct:.0f}%")
            basis = "na bazie akordów" if report.taste_overlap_basis == "accords" else "na bazie nut"
            self._kpi_overlap_sub.setText(basis)
        else:
            self._kpi_overlap_val.setText("—")
            self._kpi_overlap_sub.setText("brak pobranych akordów")

        if report.shared_accords:
            self._shared_accords_lbl.setText("Wspólne DNA: " + " · ".join(report.shared_accords[:4]))
        elif report.shared_notes:
            self._shared_accords_lbl.setText("Wspólne nuty: " + " · ".join(report.shared_notes[:4]))
        else:
            self._shared_accords_lbl.setText("")

        self._kpi_shared_val.setText(str(len(report.shared_owned)))
        self._kpi_shared_sub.setText(f"{report.my_owned_count} vs {report.other_owned_count} w kolekcji")

        self._kpi_try_val.setText(str(len(report.my_wishlist_they_own)))
        self._kpi_try_sub.setText(f"już u: {other_name}")

        self._kpi_gifts_val.setText(str(len(report.other_wishlist_gifts)))
        self._kpi_gifts_sub.setText(f"Lista Życzeń ({other_name})")

        self.tabs.setTabText(0, f"🤝 Wspólne ({len(report.shared_owned)})")
        self.tabs.setTabText(1, f"🧪 Co przetestować ({len(report.recommendations_to_try)})")
        self.tabs.setTabText(
            2,
            f"🎁 Lista Życzeń {escape_qt_mnemonic(other_name)} ({len(report.other_wishlist_gifts)})",
        )

        self._render_shared_tab(report)
        self._render_recommendations_tab(report)
        self._render_gifts_tab(report)
        if hasattr(self, "_table_filter_edit"):
            self._apply_table_filter(self._table_filter_edit.text())

    def _render_shared_tab(self, report: ProfileComparisonReport) -> None:
        other_name = report.other_profile.name

        # Podsekcja: moje życzenia, które drugi profil już ma
        overlaps = report.my_wishlist_they_own
        self._wl_overlap_box.setVisible(bool(overlaps))
        if overlaps:
            self._wl_overlap_hdr.setText(
                f"💡 Masz na swojej Liście Życzeń ({len(overlaps)}), a {other_name} już to ma — możesz przetestować!"
            )
            self.wishlist_overlap_table.setSortingEnabled(False)
            self.wishlist_overlap_table.setUpdatesEnabled(False)
            try:
                self.wishlist_overlap_table.clearContents()
                self.wishlist_overlap_table.setRowCount(0)
                self.wishlist_overlap_table.setRowCount(len(overlaps))
                for r, m in enumerate(overlaps):
                    it0 = _NumSortItem(f"#{m.mine.rank_position + 1}", float(m.mine.rank_position + 1))
                    it0.setData(Qt.ItemDataRole.UserRole + 2, self._build_search_haystack(m.mine, m.other))
                    self.wishlist_overlap_table.setItem(r, 0, it0)
                    self.wishlist_overlap_table.setItem(r, 1, QTableWidgetItem(m.mine.display_title))
                    other_meta = " · ".join(x for x in (m.other.item_kind, m.other.volume) if x) or "w kolekcji"
                    self.wishlist_overlap_table.setItem(
                        r, 2, _NumSortItem(f"#{m.other.rank_position + 1} ({other_meta})", float(m.other.rank_position + 1))
                    )
                    rating_str = self._fmt_rating_tier(m.other)
                    self.wishlist_overlap_table.setItem(r, 3, QTableWidgetItem(rating_str))
            finally:
                self.wishlist_overlap_table.setUpdatesEnabled(True)
                self.wishlist_overlap_table.setSortingEnabled(True)

        # Główna tabela wspólnych perfum
        self.shared_table.setHorizontalHeaderLabels(
            [
                "Zapach",
                f"Twój ranking ({report.my_profile.name})",
                f"Ranking ({other_name})",
                f"Tier ({report.my_profile.name} / {other_name})",
            ]
        )
        self.shared_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.shared_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

        shared = report.shared_owned
        self.shared_table.setVisible(bool(shared))
        self._shared_empty_lbl.setVisible(not shared)
        self.shared_table.setSortingEnabled(False)
        self.shared_table.setUpdatesEnabled(False)
        try:
            self.shared_table.clearContents()
            self.shared_table.setRowCount(0)
            self.shared_table.setRowCount(len(shared))
            for r, m in enumerate(shared):
                it0 = QTableWidgetItem(m.mine.display_title)
                it0.setData(Qt.ItemDataRole.UserRole + 2, self._build_search_haystack(m.mine, m.other))
                self.shared_table.setItem(r, 0, it0)
                self.shared_table.setItem(r, 1, _NumSortItem(self._fmt_rank_rating(m.mine), float(m.mine.rank_position + 1)))
                self.shared_table.setItem(r, 2, _NumSortItem(self._fmt_rank_rating(m.other), float(m.other.rank_position + 1)))
                tiers = f"{m.mine.tier or '—'} / {m.other.tier or '—'}"
                t_item = QTableWidgetItem(tiers)
                t_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.shared_table.setItem(r, 3, t_item)
        finally:
            self.shared_table.setUpdatesEnabled(True)
            self.shared_table.setSortingEnabled(True)

    def _render_recommendations_tab(self, report: ProfileComparisonReport) -> None:
        other_name = report.other_profile.name
        self._recs_hint_lbl.setText(
            f"Perfumy z kolekcji „{other_name}”, których jeszcze nie masz — ułożone wg dopasowania akordów i nut do Twojego gustu."
        )
        recs = report.recommendations_to_try
        self.recommendations_table.setVisible(bool(recs))
        self._recs_empty_lbl.setVisible(not recs)
        self.recommendations_table.setSortingEnabled(False)
        self.recommendations_table.setUpdatesEnabled(False)
        try:
            self.recommendations_table.clearContents()
            self.recommendations_table.setRowCount(0)
            self.recommendations_table.setRowCount(len(recs))
            self.recommendations_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.recommendations_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

            for r, rec in enumerate(recs):
                p = rec.perfume
                score_item = QTableWidgetItem(f"{rec.match_score}%" if rec.match_score > 0 else "—")
                score_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                score_item.setData(Qt.ItemDataRole.UserRole + 2, self._build_search_haystack(p))
                self.recommendations_table.setItem(r, 0, score_item)

                self.recommendations_table.setItem(r, 1, QTableWidgetItem(p.display_title))

                reasons: list[str] = []
                if rec.matched_accords:
                    reasons.append("Akordy: " + ", ".join(rec.matched_accords))
                if rec.matched_notes:
                    reasons.append("Nuty: " + ", ".join(rec.matched_notes))
                reason_txt = " · ".join(reasons) if reasons else (p.brand or "Inny profil zapachowy")
                self.recommendations_table.setItem(r, 2, QTableWidgetItem(reason_txt))

                meta = " · ".join(x for x in (self._fmt_rating_tier(p), p.item_kind, p.volume) if x)
                self.recommendations_table.setItem(r, 3, QTableWidgetItem(meta or f"#{p.rank_position + 1}"))

                # Komórka akcji
                act_holder = QWidget()
                act_holder.setObjectName("RecActHolder")
                act_holder.setStyleSheet("#RecActHolder { background: transparent; }")
                al = QHBoxLayout(act_holder)
                al.setContentsMargins(4, 2, 4, 2)
                al.setSpacing(4)

                already = rec.already_on_my_wishlist or (p.id is not None and int(p.id) in self._added_perfume_ids)
                score_item.setData(Qt.ItemDataRole.UserRole + 3, 1 if already else 0)
                btn_wish = QPushButton("✓ Na Życzeniach" if already else "⭐ Do Życzeń")
                btn_wish.setStyleSheet("padding: 2px 8px; font-size: 11.5px;")
                btn_wish.setEnabled(not already)
                btn_wish.setToolTip("Dodaj ten zapach do swojej Listy Życzeń")
                btn_wish.clicked.connect(lambda _=False, perf=p, btn=btn_wish: self._on_add_to_wishlist(perf, btn))
                al.addWidget(btn_wish)

                if p.primary_link:
                    btn_link = QPushButton("↗")
                    btn_link.setProperty("variant", "icon")
                    btn_link.setFixedSize(28, 26)
                    btn_link.setToolTip(plain_tooltip(f"Otwórz link: {p.primary_link}"))
                    btn_link.clicked.connect(lambda _=False, url=p.primary_link: open_external_url(url))
                    al.addWidget(btn_link)

                self.recommendations_table.setCellWidget(r, 4, act_holder)
                self.recommendations_table.setRowHeight(r, 36)
        finally:
            self.recommendations_table.setUpdatesEnabled(True)

    def _render_gifts_tab(self, report: ProfileComparisonReport) -> None:
        other_name = report.other_profile.name
        self._gifts_hint_lbl.setText(
            f"Lista Życzeń profilu „{other_name}” (wg priorytetu) — gotowa ściągawka na prezent:"
        )
        gifts = report.other_wishlist_gifts
        self.gifts_table.setVisible(bool(gifts))
        self._gifts_empty_lbl.setVisible(not gifts)
        self._btn_copy_gifts.setEnabled(bool(gifts))
        self.gifts_table.setSortingEnabled(False)
        self.gifts_table.setUpdatesEnabled(False)
        try:
            self.gifts_table.clearContents()
            self.gifts_table.setRowCount(0)
            self.gifts_table.setRowCount(len(gifts))
            self.gifts_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

            for r, idea in enumerate(gifts):
                p = idea.perfume
                rank_item = QTableWidgetItem(f"#{r + 1}")
                rank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                rank_item.setData(Qt.ItemDataRole.UserRole + 2, self._build_search_haystack(p))
                rank_item.setData(Qt.ItemDataRole.UserRole + 3, 2 if idea.i_own_it else 0)
                self.gifts_table.setItem(r, 0, rank_item)
                self.gifts_table.setItem(r, 1, QTableWidgetItem(p.display_title))

                form_vol = " · ".join(x for x in (p.item_kind, p.volume) if x) or "—"
                self.gifts_table.setItem(r, 2, QTableWidgetItem(form_vol))

                tier_item = QTableWidgetItem(f"Tier {p.tier}" if p.tier else "—")
                tier_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.gifts_table.setItem(r, 3, tier_item)

                from src.models import effective_perfumehub_price_per_100ml  # noqa: PLC0415

                ph_eff = effective_perfumehub_price_per_100ml(p.metrics)
                pr_txt = p.price or (f"~{ph_eff:.0f} zł/100" if ph_eff is not None else "")
                rt_txt = self._fmt_rating_tier(p).replace(f"Tier {p.tier}", "").strip(" ·")
                pr_rt = " · ".join(x for x in (pr_txt, rt_txt) if x) or "—"
                self.gifts_table.setItem(r, 4, QTableWidgetItem(pr_rt))

                status_txt = "✓ Masz w kolekcji" if idea.i_own_it else "Nie masz jeszcze"
                self.gifts_table.setItem(r, 5, QTableWidgetItem(status_txt))

                act_holder = QWidget()
                act_holder.setObjectName("GiftActHolder")
                act_holder.setStyleSheet("#GiftActHolder { background: transparent; }")
                gl = QHBoxLayout(act_holder)
                gl.setContentsMargins(4, 2, 4, 2)
                gl.setSpacing(4)
                already_added = (
                    idea.i_own_it
                    or getattr(idea, "already_on_my_wishlist", False)
                    or (p.id is not None and int(p.id) in self._added_perfume_ids)
                )
                btn_wl = QPushButton("✓" if already_added else "⭐")
                btn_wl.setProperty("variant", "icon")
                btn_wl.setProperty("compact", True)
                btn_wl.setFixedSize(28, 26)
                btn_wl.setEnabled(not already_added)
                btn_wl.setToolTip(
                    "Już w Twojej kolekcji lub na Liście Życzeń"
                    if already_added
                    else "Skopiuj ten pomysł na swoją Listę Życzeń"
                )
                btn_wl.clicked.connect(lambda _=False, perf=p, btn=btn_wl: self._on_add_to_wishlist(perf, btn))
                gl.addWidget(btn_wl)
                if p.primary_link:
                    btn_open = QPushButton("↗")
                    btn_open.setProperty("variant", "icon")
                    btn_open.setFixedSize(28, 26)
                    btn_open.setToolTip(plain_tooltip(p.primary_link))
                    btn_open.clicked.connect(lambda _=False, url=p.primary_link: open_external_url(url))
                    gl.addWidget(btn_open)
                self.gifts_table.setCellWidget(r, 6, act_holder)
                self.gifts_table.setRowHeight(r, 36)
        finally:
            self.gifts_table.setUpdatesEnabled(True)

    # ------------------------------------------------------------------
    # Akcje przycisków
    # ------------------------------------------------------------------
    def _on_add_to_wishlist(self, perfume: Perfume, button: QPushButton) -> None:
        if self._on_add_wishlist_cb is not None:
            added = bool(self._on_add_wishlist_cb(perfume))
            if not added:
                is_compact = bool(button.property("compact"))
                button.setText("ℹ" if is_compact else "ℹ Już na Życzeniach")
                button.setEnabled(False)
                self._status_lbl.setText(f"ℹ „{perfume.display_title}” znajduje się już na Twojej Liście Życzeń.")
                return
            if perfume.id is not None:
                self._added_perfume_ids.add(int(perfume.id))
            is_compact = bool(button.property("compact"))
            button.setText("✓" if is_compact else "✓ Na Życzeniach")
            button.setEnabled(False)
            if self.current_report is not None and self.current_report.other_profile.id is not None:
                other_pid = int(self.current_report.other_profile.id)
                self._report_cache.pop(other_pid, None)
                if any(rec.perfume.id == perfume.id for rec in self.current_report.recommendations_to_try):
                    cur_try = int(self._kpi_try_val.text()) if self._kpi_try_val.text().isdigit() else 0
                    self._kpi_try_val.setText(str(cur_try + 1))
            self._status_lbl.setText(f"✓ Dodano „{perfume.display_title}” na Twoją Listę Życzeń.")
            return
        if perfume.id is not None:
            self._added_perfume_ids.add(int(perfume.id))
        button.setText("✓ Dodano")
        button.setEnabled(False)
        self._status_lbl.setText(f"✓ Dodano „{perfume.display_title}” na Twoją Listę Życzeń.")
        self.addToMyWishlistRequested.emit(perfume)

    def _copy_gifts_to_clipboard(self) -> None:
        if self.current_report is None:
            return
        gifts = self.current_report.other_wishlist_gifts
        visible_gifts = [
            gifts[r]
            for r in range(min(len(gifts), self.gifts_table.rowCount()))
            if not self.gifts_table.isRowHidden(r)
        ]
        if not visible_gifts:
            self._status_lbl.setText("⚠ Brak widocznych pozycji prezentowych do skopiowania.")
            return
        text = format_gift_wishlist_text(
            self.current_report.other_profile.name,
            visible_gifts,
        )
        cb = QApplication.clipboard()
        if cb is None:
            self._status_lbl.setText("⚠ Schowek systemowy jest niedostępny.")
            return
        if copy_text_with_button_feedback(
            self._btn_copy_gifts,
            text,
            feedback_text="✓ Skopiowano listę",
            reset_text="📋 Kopiuj listę prezentową",
        ):
            self._status_lbl.setText(
                f"📋 Skopiowano listę prezentową ({len(visible_gifts)} pozycji) do schowka."
            )
        else:
            self._status_lbl.setText("⚠ Nie udało się skopiować listy do schowka.")

    @staticmethod
    def _fmt_rank_rating(p: Perfume) -> str:
        parts = [f"#{p.rank_position + 1}"]
        if p.user_rating > 0:
            parts.append(f"♥ {p.user_rating:.1f}/10")
        elif p.metrics.fragrantica_rating:
            parts.append(f"★ {p.metrics.fragrantica_rating:.2f}/5")
        return " · ".join(parts)

    @staticmethod
    def _fmt_rating_tier(p: Perfume) -> str:
        parts: list[str] = []
        if p.user_rating > 0:
            parts.append(f"♥ {p.user_rating:.1f}/10")
        elif p.metrics.fragrantica_rating:
            parts.append(f"★ {p.metrics.fragrantica_rating:.2f}/5")
        if p.tier:
            parts.append(f"Tier {p.tier}")
        return " · ".join(parts)
