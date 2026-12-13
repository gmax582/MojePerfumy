"""Okna dialogowe pomocnicze dla Areny Testów (wybór perfuma do slotu oraz podgląd planu serii)."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.ranking_engine import HeadToHeadRecord, PerfumeRatingStats, RankingSessionItem
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import set_plain_text_format


class _PickPerfumeDialog(QDialog):
    """Kompaktowy dialog ręcznego wyboru perfuma do pojedynczego slotu czwórki."""

    def __init__(
        self,
        candidates: list[Perfume],
        stats_by_id: dict[int, PerfumeRatingStats],
        *,
        exclude_ids: set[int] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._candidates = [p for p in candidates if p.id is not None and int(p.id) not in (exclude_ids or set())]
        self._stats_by_id = stats_by_id
        self.selected_perfume_id: int | None = None

        self.setWindowTitle("Wybierz zapach do slotu")
        self.resize(460, 480)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        self._search = QLineEdit()
        self._search.setPlaceholderText("🔎 Filtruj po nazwie lub marce...")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._refill)
        root.addWidget(self._search)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(8)
        self._chk_untested = QCheckBox("Tylko nieprzetestowane (0 testów)")
        self._chk_untested.toggled.connect(self._refill)
        flt_row.addWidget(self._chk_untested)
        flt_row.addStretch()
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Sortuj: Domyślne", "default")
        self._sort_combo.addItem("Sortuj: Najmniej testów", "fewest_tests")
        self._sort_combo.addItem("Sortuj: Najwyższy wynik", "highest_score")
        self._sort_combo.currentIndexChanged.connect(self._refill)
        flt_row.addWidget(self._sort_combo)
        root.addLayout(flt_row)

        self._list = QListWidget()
        self._list.itemDoubleClicked.connect(self._on_accept)
        root.addWidget(self._list, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Wybierz")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._on_accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        root.addLayout(btns)

        self._refill()
        self._search.setFocus()

    def _refill(self) -> None:
        q = self._search.text().strip().casefold()
        only_untested = self._chk_untested.isChecked()
        sort_mode = str(self._sort_combo.currentData() or "default")

        filtered: list[Perfume] = []
        for p in self._candidates:
            if p.id is None:
                continue
            if q and q not in p.display_title.casefold() and q not in (p.brand or "").casefold():
                continue
            st = self._stats_by_id.get(int(p.id))
            tests_cnt = st.sessions_count if st else 0
            if only_untested and tests_cnt > 0:
                continue
            filtered.append(p)

        if sort_mode == "fewest_tests":
            filtered.sort(
                key=lambda p: (
                    (self._stats_by_id.get(int(p.id)).sessions_count if (p.id is not None and self._stats_by_id.get(int(p.id))) else 0),
                    p.display_title.casefold(),
                )
            )
        elif sort_mode == "highest_score":
            filtered.sort(
                key=lambda p: (
                    -(
                        self._stats_by_id.get(int(p.id)).display_score
                        if (p.id is not None and self._stats_by_id.get(int(p.id)) and self._stats_by_id.get(int(p.id)).sessions_count > 0)
                        else -1.0
                    ),
                    p.display_title.casefold(),
                )
            )

        self._list.clear()
        for p in filtered:
            if p.id is None:
                continue
            st = self._stats_by_id.get(int(p.id))
            meta = f"{st.display_score} pkt · {st.sessions_count} test." if (st and st.sessions_count > 0) else "nowy"
            item = QListWidgetItem(f"{p.display_title}  ({meta})")
            item.setData(Qt.ItemDataRole.UserRole, int(p.id))
            self._list.addItem(item)
        if self._list.count() > 0:
            self._list.setCurrentRow(0)

    def _on_accept(self) -> None:
        cur = self._list.currentItem()
        if cur is None:
            return
        data = cur.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, int):
            self.selected_perfume_id = data
            self.accept()


class _SessionPlanDialog(QDialog):
    """Podgląd wygenerowanej serii kolejnych czwórek/par do zaplanowania jako testy w toku."""

    def __init__(
        self,
        plan: list[list[RankingSessionItem]],
        perfumes_by_id: dict[int, Perfume],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._plan = plan
        self._perfumes_by_id = perfumes_by_id
        self.save_as_active = False

        self.setWindowTitle(f"Plan serii testów ({len(plan)} rund)")
        self.resize(680, 440)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        hdr = QLabel(f"📅 Wygenerowany plan {len(plan)} optymalnych rund (bez powtarzania par)")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        tbl = QTableWidget(len(plan), 2)
        tbl.setHorizontalHeaderLabels(["Runda", "Skład i strefy aplikacji"])
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for row, items in enumerate(plan):
            r_it = QTableWidgetItem(f"Runda #{row + 1}")
            r_it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            parts = []
            for it in items:
                p = perfumes_by_id.get(it.perfume_id)
                title = p.display_title if p else f"ID {it.perfume_id}"
                parts.append(f"{it.spot_label}: {title}")
            tbl.setItem(row, 0, r_it)
            tbl.setItem(row, 1, QTableWidgetItem("  |  ".join(parts)))
            tbl.setRowHeight(row, 34)
        root.addWidget(tbl, 1)

        btns = QHBoxLayout()
        self._btn_copy = QPushButton("📋 Kopiuj plan")
        self._btn_copy.setAutoDefault(False)
        self._btn_copy.clicked.connect(self._copy_plan)
        btns.addWidget(self._btn_copy)
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setAutoDefault(False)
        btn_close.clicked.connect(self.reject)
        btn_save = QPushButton("⏳ Zapisz wszystkie jako testy w toku")
        btn_save.setProperty("variant", "primary")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_save_all)
        btns.addWidget(btn_close)
        btns.addWidget(btn_save)
        root.addLayout(btns)

        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(2000)
        self._copy_reset_timer.timeout.connect(lambda: self._btn_copy.setText("📋 Kopiuj plan"))

    def _copy_plan(self) -> None:
        lines = []
        for idx, items in enumerate(self._plan, start=1):
            parts = []
            for it in items:
                p = self._perfumes_by_id.get(it.perfume_id)
                parts.append(f"{it.spot_label}: {p.display_title if p else it.perfume_id}")
            lines.append(f"Runda #{idx}: " + " | ".join(parts))
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
            self._btn_copy.setText("✓ Skopiowano")
            self._copy_reset_timer.start()

    def _on_save_all(self) -> None:
        self.save_as_active = True
        self.accept()


class HeadToHeadDialog(QDialog):
    """Okno bilansu bezpośrednich pojedynków (W / P / R) dla wybranego zapachu w Arenie."""

    def __init__(
        self,
        title: str,
        records: list[HeadToHeadRecord],
        perfumes_by_id: dict[int, Perfume],
        *,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.rematch_opponent_id: int | None = None
        self._records = list(records)
        self._tbl: QTableWidget | None = None
        self.setWindowTitle(f"🔍 Bilans pojedynków (H2H) — {title}")
        self.resize(560, 420)
        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 14, 16, 14)
        vl.setSpacing(10)

        hdr = set_plain_text_format(QLabel(f"🔍 Bezpośrednie pojedynki: {title}"))
        hdr.setProperty("sectionTitle", True)
        vl.addWidget(hdr)

        if not records:
            empty = QLabel("Ten zapach nie ma jeszcze żadnych zakończonych pojedynków w Arenie Testów.")
            empty.setProperty("muted", True)
            vl.addWidget(empty, 1)
        else:
            tbl = QTableWidget(len(records), 5)
            self._tbl = tbl
            tbl.setHorizontalHeaderLabels(["Rywal", "Wygrane", "Porażki", "Remisy", "Bilans"])
            tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            tbl.verticalHeader().setVisible(False)
            th = tbl.horizontalHeader()
            th.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for c in (1, 2, 3, 4):
                th.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
            for row, r in enumerate(records):
                opp = perfumes_by_id.get(r.opponent_id)
                opp_name = opp.display_title if opp else f"ID {r.opponent_id}"
                name_it = QTableWidgetItem(opp_name)
                name_it.setData(Qt.ItemDataRole.UserRole, int(r.opponent_id))
                tbl.setItem(row, 0, name_it)
                for col_i, val in ((1, str(r.wins)), (2, str(r.losses)), (3, str(r.ties)), (4, f"{r.net:+d}")):
                    it = QTableWidgetItem(val)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if col_i == 4:
                        if r.net > 0:
                            it.setForeground(QColor(palette.success))
                        elif r.net < 0:
                            it.setForeground(QColor(palette.danger))
                    tbl.setItem(row, col_i, it)
            tbl.itemDoubleClicked.connect(lambda _it: self._on_rematch())
            tbl.itemSelectionChanged.connect(self._sync_rematch_btn)
            vl.addWidget(tbl, 1)

        row_b = QHBoxLayout()
        self._btn_rematch = QPushButton("⚔️ Rewanż w Arenie")
        self._btn_rematch.setAutoDefault(False)
        self._btn_rematch.setToolTip("Ustawia bezpośredni pojedynek 1-na-1 z zaznaczonym rywalem w Arenie Testów")
        self._btn_rematch.setEnabled(False)
        self._btn_rematch.clicked.connect(self._on_rematch)
        if not records:
            self._btn_rematch.hide()
        row_b.addWidget(self._btn_rematch)
        row_b.addStretch()
        btn_ok = QPushButton("Zamknij")
        btn_ok.setProperty("variant", "primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        row_b.addWidget(btn_ok)
        vl.addLayout(row_b)

        if self._tbl is not None and self._tbl.rowCount() > 0:
            self._tbl.selectRow(0)
            self._sync_rematch_btn()

    def _selected_opponent_id(self) -> int | None:
        if self._tbl is None:
            return None
        row = self._tbl.currentRow()
        if row < 0:
            return None
        it = self._tbl.item(row, 0)
        if it is None:
            return None
        val = it.data(Qt.ItemDataRole.UserRole)
        return int(val) if isinstance(val, int) else None

    def _sync_rematch_btn(self) -> None:
        self._btn_rematch.setEnabled(self._selected_opponent_id() is not None)

    def _on_rematch(self) -> None:
        opp_id = self._selected_opponent_id()
        if opp_id is not None:
            self.rematch_opponent_id = opp_id
            self.accept()
