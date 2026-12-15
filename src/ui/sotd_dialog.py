"""Dialog „✨ Co dziś nałożyć?” (SOTD — Scent of the Day)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.models import Perfume
from src.ranking_engine import PerfumeRatingStats
from src.sotd_recommender import detect_current_season, recommend_sotd
from src.ui.filter_options import (
    SEASON_FILTER_OPTIONS,
    TIME_OF_DAY_FILTER_OPTIONS,
    populate_combo_options,
)
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import PixmapCache, clear_layout_widgets, set_plain_text_format


class SotdDialog(QDialog):
    """Proponuje Top 3 zapachy z kolekcji na dziś z opcją 1-klikowego zapisu aplikacji w Dzienniku."""

    def __init__(
        self,
        db: PerfumeDatabase,
        owned_perfumes: Sequence[Perfume],
        *,
        arena_stats_by_id: dict[int, PerfumeRatingStats] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("✨ Co dziś nałożyć? — Doradca Dnia (SOTD)")
        self.resize(680, 520)
        self._db = db
        self._perfumes = list(owned_perfumes)
        self._arena_stats = arena_stats_by_id or {}
        self._palette = palette
        self._wear_summary = db.get_wear_analytics()
        self.selected_worn_id: int | None = None
        self.jump_to_perfume_id: int | None = None
        self.layering_perfume: Perfume | None = None
        self._dismissed_ids: set[int] = set()

        self._tag_debounce = QTimer(self)
        self._tag_debounce.setSingleShot(True)
        self._tag_debounce.setInterval(220)
        self._tag_debounce.timeout.connect(self._refresh_recommendations)

        self._build_ui()
        self._refresh_recommendations()

    def done(self, result: int) -> None:
        self._tag_debounce.stop()
        super().done(result)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QLabel("✨ Co dziś nałożyć?")
        hdr.setProperty("sectionTitle", True)
        sub = QLabel(
            "Dobiera Top 3 zapachy z Twojej kolekcji na podstawie pory roku, pory dnia, rankingu Areny "
            "oraz historii aplikacji z Dziennika."
        )
        sub.setProperty("muted", True)
        sub.setWordWrap(True)
        root.addWidget(hdr)
        root.addWidget(sub)

        # Panel filtrów SOTD
        flt_card = QFrame()
        flt_card.setProperty("card", "subtle")
        fl = QHBoxLayout(flt_card)
        fl.setContentsMargins(12, 10, 12, 10)
        fl.setSpacing(8)

        self._season_combo = QComboBox()
        populate_combo_options(self._season_combo, SEASON_FILTER_OPTIONS, all_label="Pora roku: dowolna")
        cur_s = detect_current_season()
        idx_s = self._season_combo.findData(cur_s)
        if idx_s >= 0:
            self._season_combo.setCurrentIndex(idx_s)
        self._season_combo.currentIndexChanged.connect(self._refresh_recommendations)

        self._time_combo = QComboBox()
        populate_combo_options(self._time_combo, TIME_OF_DAY_FILTER_OPTIONS, all_label="Pora dnia: dowolna")
        cur_hour = datetime.now(tz=UTC).astimezone().hour
        auto_tod = "day" if 6 <= cur_hour < 17 else "night"
        idx_t = self._time_combo.findData(auto_tod)
        if idx_t >= 0:
            self._time_combo.setCurrentIndex(idx_t)
        self._time_combo.currentIndexChanged.connect(self._refresh_recommendations)

        self._tag_edit = QLineEdit()
        self._tag_edit.setClearButtonEnabled(True)
        self._tag_edit.setPlaceholderText("Okazja / tag / akord (np. Biuro, Randka)...")
        self._tag_edit.textChanged.connect(self._tag_debounce.start)
        self._tag_edit.returnPressed.connect(self._refresh_recommendations)

        skip_lbl = QLabel("Pomiń z ost.")
        skip_lbl.setProperty("muted", True)
        self._skip_spin = QSpinBox()
        self._skip_spin.setRange(0, 60)
        saved_skip = self._db.get_setting("sotd_skip_days", "5")
        self._skip_spin.setValue(int(saved_skip) if saved_skip.isdigit() else 5)
        self._skip_spin.setSuffix(" dni")
        self._skip_spin.valueChanged.connect(self._on_skip_changed)

        btn_reroll = QPushButton("🎲 Losuj")
        btn_reroll.clicked.connect(self._refresh_recommendations)

        fl.addWidget(self._season_combo)
        fl.addWidget(self._time_combo)
        fl.addWidget(self._tag_edit, 1)
        fl.addWidget(skip_lbl)
        fl.addWidget(self._skip_spin)
        fl.addWidget(btn_reroll)
        root.addWidget(flt_card)

        # Klikalne chipy najpopularniejszych tagów z kolekcji użytkownika
        tag_counts: Counter[str] = Counter()
        for p in self._perfumes:
            for t in p.user_tags:
                if t.strip():
                    tag_counts[t.strip()] += 1
        if tag_counts:
            chip_row = QHBoxLayout()
            chip_row.setSpacing(6)
            for tag_name, _cnt in tag_counts.most_common(6):
                chip = QPushButton(f"#{tag_name}")
                chip.setProperty("variant", "chip")
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setStyleSheet("padding: 2px 8px; font-size: 11px;")
                chip.clicked.connect(lambda _=False, tn=tag_name: self._tag_edit.setText(tn))
                chip_row.addWidget(chip)
            chip_row.addStretch()
            root.addLayout(chip_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._results_holder = QWidget()
        self._results_holder.setObjectName("SotdResultsHolder")
        self._results_holder.setStyleSheet("#SotdResultsHolder { background: transparent; }")
        self._results_layout = QVBoxLayout(self._results_holder)
        self._results_layout.setContentsMargins(0, 0, 4, 0)
        self._results_layout.setSpacing(10)
        scroll.setWidget(self._results_holder)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.reject)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _refresh_recommendations(self) -> None:
        clear_layout_widgets(self._results_layout)
        recs = recommend_sotd(
            self._perfumes,
            season=str(self._season_combo.currentData() or ""),
            time_of_day=str(self._time_combo.currentData() or ""),
            tag=self._tag_edit.text().strip(),
            skip_recent_days=self._skip_spin.value(),
            last_worn_at=self._wear_summary.last_worn_at,
            arena_stats_by_id=self._arena_stats,
            top_k=3,
            excluded_ids=self._dismissed_ids,
        )
        if not recs:
            if not self._perfumes:
                msg = "Dodaj co najmniej jeden perfum do Kolekcji, aby otrzymać propozycje."
            elif self._dismissed_ids:
                msg = (
                    f"Pominięto wszystkie pasujące propozycje ({len(self._dismissed_ids)}). "
                    "Zresetuj pominięte lub zmień filtry powyżej."
                )
            else:
                msg = "Brak zapachów spełniających bieżące kryteria — zmień tag, porę roku lub próg dni."
            empty = QLabel(msg)
            empty.setProperty("muted", True)
            empty.setWordWrap(True)
            self._results_layout.addWidget(empty)
            if self._dismissed_ids:
                btn_reset_d = QPushButton(f"↺ Resetuj pominięte ({len(self._dismissed_ids)})")
                btn_reset_d.setProperty("variant", "chip")
                btn_reset_d.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_reset_d.clicked.connect(self._on_reset_dismissed)
                self._results_layout.addWidget(btn_reset_d, 0, Qt.AlignmentFlag.AlignLeft)
            return

        medals = ("🥇", "🥈", "🥉")
        for idx, rec in enumerate(recs):
            p = rec.perfume
            card = QFrame()
            card.setProperty("card", "true")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.setSpacing(12)

            thumb = set_plain_text_format(QLabel())
            thumb.setFixedSize(48, 62)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = PixmapCache.get(p.image_local_path, 44, 58, dpr=self.devicePixelRatioF())
            if pix is not None:
                thumb.setStyleSheet(
                    f"background-color: #FFFFFF; border-radius: 8px; border: 1px solid {self._palette.border_strong};"
                )
                thumb.setPixmap(pix)
            else:
                thumb.setStyleSheet(
                    f"background-color: {self._palette.surface_alt}; border-radius: 8px; "
                    f"border: 1px solid {self._palette.border_strong}; "
                    f"color: {self._palette.accent}; font-size: 18px; font-weight: 700;"
                )
                thumb.setText(medals[idx])
            cl.addWidget(thumb)

            info = QVBoxLayout()
            info.setSpacing(3)
            title = set_plain_text_format(QLabel(f"{medals[idx]} {p.display_title}"))
            title.setWordWrap(True)
            title.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")
            reasons_txt = " · ".join(rec.reasons) if rec.reasons else "Dobre dopasowanie do kolekcji"
            reason_lbl = set_plain_text_format(QLabel(reasons_txt))
            reason_lbl.setWordWrap(True)
            reason_lbl.setStyleSheet(
                f"font-size: 11.5px; font-weight: 600; color: {self._palette.accent}; background: transparent;"
            )
            accords_txt = ", ".join(a.name for a in p.accords[:4])
            meta_lbl = set_plain_text_format(QLabel(accords_txt or p.brand or ""))
            meta_lbl.setWordWrap(True)
            meta_lbl.setProperty("muted", True)
            meta_lbl.setStyleSheet("font-size: 11px; background: transparent;")

            info.addWidget(title)
            info.addWidget(reason_lbl)
            info.addWidget(meta_lbl)
            cl.addLayout(info, 1)

            btn_col = QVBoxLayout()
            btn_col.setSpacing(6)
            btn_wear = QPushButton("🧴 Zakładam dziś!")
            btn_wear.setProperty("variant", "primary")
            btn_wear.setEnabled(p.id is not None)
            if p.id is not None:
                btn_wear.clicked.connect(lambda _=False, pid=int(p.id): self._on_wear_today(pid))
            btn_show = QPushButton("👁 Pokaż")
            btn_show.setEnabled(p.id is not None)
            if p.id is not None:
                btn_show.clicked.connect(lambda _=False, pid=int(p.id): self._on_jump_to(pid))
            sub_btns = QHBoxLayout()
            sub_btns.setSpacing(4)
            btn_layer = QPushButton("🧪")
            btn_layer.setToolTip("Dobierz partnera do layeringu dla tego zapachu")
            btn_layer.clicked.connect(lambda _=False, perf=p: self._on_layering_for(perf))
            btn_dismiss = QPushButton("✕ Nie dziś")
            btn_dismiss.setToolTip("Pomiń ten zapach dziś i zaproponuj kolejny")
            btn_dismiss.setEnabled(p.id is not None)
            if p.id is not None:
                btn_dismiss.clicked.connect(lambda _=False, pid=int(p.id): self._on_dismiss(pid))
            sub_btns.addWidget(btn_show)
            sub_btns.addWidget(btn_layer)
            sub_btns.addWidget(btn_dismiss)
            btn_col.addWidget(btn_wear)
            btn_col.addLayout(sub_btns)
            cl.addLayout(btn_col)
            self._results_layout.addWidget(card)

        self._results_layout.addStretch()

    def _on_skip_changed(self, value: int) -> None:
        self._db.set_setting("sotd_skip_days", str(int(value)))
        self._refresh_recommendations()

    def _on_dismiss(self, perfume_id: int) -> None:
        self._dismissed_ids.add(perfume_id)
        self._refresh_recommendations()

    def _on_reset_dismissed(self) -> None:
        self._dismissed_ids.clear()
        self._refresh_recommendations()

    def _on_layering_for(self, perfume: Perfume) -> None:
        self.layering_perfume = perfume
        self.accept()

    def _on_wear_today(self, perfume_id: int) -> None:
        self._db.add_perfume_note(perfume_id, "Aplikacja — wybór dnia (SOTD)", entry_type="start")
        self.selected_worn_id = perfume_id
        self.accept()

    def _on_jump_to(self, perfume_id: int) -> None:
        self.jump_to_perfume_id = perfume_id
        self.accept()
