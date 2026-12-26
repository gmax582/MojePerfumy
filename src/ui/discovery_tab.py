"""Zakładka automatycznego odkrywania perfum (Fragrantica.pl + odlewki na PerfumeHub.pl)."""

from __future__ import annotations

import contextlib
import json
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import normalize_search_text, parse_search_query
from src.deduplicator import PerfumeMatchIndex
from src.discovery import (
    FRAGRANTICA_GROUPS,
    DiscoveryCriteria,
    DiscoveryProgress,
    DiscoveryResult,
    DiscoverySummary,
    SourceMode,
    run_discovery,
)
from src.discovery_cache import DiscoveryCache
from src.enrichment.fragrantica import GENDER_KEYS, GENDER_LABELS
from src.enrichment.http_client import HostCircuitBreaker, HttpClient, _HostRateLimiter, open_external_url
from src.logging_config import get_logger
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import FlowLayout, plain_tooltip, set_plain_text_format, show_plain_message

_log = get_logger("ui.discovery_tab")

_DETACHED_DISCOVERY_WORKERS: set[DiscoveryWorker] = set()


def _release_detached_discovery_worker(worker: DiscoveryWorker) -> None:
    _DETACHED_DISCOVERY_WORKERS.discard(worker)
    worker.deleteLater()


class _NumericTableItem(QTableWidgetItem):
    """Komórka tabeli sortowana po ukrytej wartości liczbowej (`Qt.ItemDataRole.UserRole`)."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        v1 = self.data(Qt.ItemDataRole.UserRole)
        v2 = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(v1, (int, float)) and isinstance(v2, (int, float)):
            return v1 < v2
        return super().__lt__(other)


class _DiscoveryNameItem(QTableWidgetItem):
    """Komórka nazwy sortowana po czystej nazwie bazowej (bez prefiksu „✓ ” lub „[Masz] ”)."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        k1 = self.data(Qt.ItemDataRole.UserRole + 1)
        k2 = other.data(Qt.ItemDataRole.UserRole + 1)
        if isinstance(k1, str) and isinstance(k2, str):
            return k1 < k2
        return super().__lt__(other)


class DiscoveryWorker(QThread):
    """Wątek w tle wykonujący automatyczne odkrywanie perfum na Fragrantica.pl i PerfumeHub.pl."""

    progressUpdated = Signal(object)  # DiscoveryProgress
    matchFound = Signal(object)  # DiscoveryResult
    discoveryFinished = Signal(object)  # DiscoverySummary

    def __init__(
        self,
        criteria: DiscoveryCriteria,
        *,
        existing_checker: Callable[[str, str], bool] | None = None,
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
        breaker: HostCircuitBreaker | None = None,
        limiter: _HostRateLimiter | None = None,
        cache: DiscoveryCache | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._criteria = criteria
        self._existing_checker = existing_checker
        self._catalog_cache = catalog_cache
        self._breaker = breaker
        self._limiter = limiter
        self._cache = cache
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        # Optymalne interwały per-host: PerfumeHub 0.45s, Algolia 0.35s, Fragrantica HTML 3.2s (chroni przed HTTP 429)
        discovery_limiter = self._limiter or _HostRateLimiter(
            min_interval_sec=0.45,
            host_intervals={
                "perfumehub.pl": 0.45,
                "fragrantica.pl": 3.20,
                "fragrantica.com": 3.20,
                "parfumo": 10.0,
            },
        )
        http = HttpClient(
            timeout=14.0,
            min_interval_sec=1.0,
            stop_event=self._cancel_event,
            catalog_cache=self._catalog_cache,
            breaker=self._breaker,
            limiter=discovery_limiter,
        )
        try:
            summary = run_discovery(
                http,
                self._criteria,
                existing_checker=self._existing_checker,
                on_progress=self.progressUpdated.emit,
                on_match=self.matchFound.emit,
                cancel_event=self._cancel_event,
                cache=self._cache,
            )
            self.discoveryFinished.emit(summary)
        except Exception as exc:  # noqa: BLE001
            _log.exception("Nieoczekiwany błąd w wątku DiscoveryWorker: %s", exc)
            self.discoveryFinished.emit(
                DiscoverySummary(
                    results=[],
                    progress=DiscoveryProgress(status_text=f"Błąd odkrywania: {exc}"),
                    cancelled=self._cancel_event.is_set(),
                    warning=f"Wystąpił błąd podczas odkrywania: {exc}",
                )
            )
        finally:
            http.close()


class DiscoveryTab(QWidget):
    """Zakładka automatycznego wyszukiwania perfum spełniających kryteria Fragrantica + odlewki PerfumeHub."""

    addResultsRequested = Signal(list, str)  # list[DiscoveryResult], target_list_type ("wishlist" | "owned")
    compareItemsRequested = Signal(list)  # list[Perfume] (2–4 pozycje)
    toastRequested = Signal(str)

    def __init__(
        self,
        *,
        get_match_index_cb: Callable[[str], PerfumeMatchIndex] | None = None,
        get_shared_http_controls_cb: Callable[[], tuple[HostCircuitBreaker | None, _HostRateLimiter | None]] | None = None,
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
        cache_path: str | Path = ":memory:",
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        get_profile_id_cb: Callable[[], int | None] | None = None,
        get_owned_cb: Callable[[], list] | None = None,
        get_wishlist_cb: Callable[[], list] | None = None,
        get_all_shop_cb: Callable[[], list] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_match_index = get_match_index_cb
        self._get_shared_http_controls = get_shared_http_controls_cb
        self._catalog_cache = catalog_cache
        self._cache = DiscoveryCache(cache_path)
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._get_profile_id = get_profile_id_cb
        self._get_owned = get_owned_cb
        self._get_wishlist = get_wishlist_cb
        self._get_all_shop = get_all_shop_cb
        self._palette = palette
        self._worker: DiscoveryWorker | None = None
        self._results: list[DiscoveryResult] = []
        self._seen_result_keys: set[str] = set()
        self._added_result_keys: set[str] = set()
        self._added_keys_by_list: dict[str, set[str]] = {}
        self._allow_multi_shop_readd = False
        self._last_progress_summary: str = ""
        self._loading_criteria = False
        self._save_criteria_timer = QTimer(self)
        self._save_criteria_timer.setSingleShot(True)
        self._save_criteria_timer.setInterval(250)
        self._save_criteria_timer.timeout.connect(self.save_criteria)

        self._build_ui()
        self._connect_criteria_persistence()
        self.load_saved_criteria()

    def close_cache(self) -> None:
        with contextlib.suppress(Exception):
            self._cache.close()

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._refresh_row_colors()

    def reset_for_profile_switch(self) -> None:
        self.stop_worker()
        if hasattr(self, "_session_shop_added_keys"):
            self._session_shop_added_keys.clear()
        self.clear_results()
        self._reset_criteria_to_defaults()
        self.load_saved_criteria()

    def _reset_criteria_to_defaults(self) -> None:
        self._loading_criteria = True
        try:
            self._source_combo.setCurrentIndex(0)
            self._group_combo.setCurrentIndex(0)
            self._brands_edit.clear()
            for key, cb in self._gender_checks.items():
                cb.setChecked(key in {"female", "female_unisex"})
            self._min_rating_spin.setValue(4.00)
            self._min_votes_spin.setValue(50)
            self._require_decant_cb.setChecked(True)
            self._min_decant_spin.setValue(1.0)
            self._require_bottle_cb.setChecked(True)
            self._min_bottle_spin.setValue(50.0)
            self._min_price_100ml_spin.setValue(60.0)
            self._max_price_100ml_spin.setValue(500.0)
            self._max_price_spin.setValue(0.0)
            self._accords_edit.clear()
            self._exclude_accords_edit.clear()
            self._exclude_existing_cb.setChecked(True)
            self._exclude_shop_cb.setChecked(False)
            self._exclude_shop_cb.setEnabled(True)
            self._auto_download_covers_cb.setChecked(False)
            self._max_results_spin.setValue(5000)
            self._max_checked_spin.setValue(50000)
            self._on_source_changed()
        finally:
            self._loading_criteria = False

    def stop_worker(self, wait_ms: int = 2000) -> None:
        """Bezpiecznie zatrzymuje aktywny wątek odkrywania (np. przy zamykaniu okna)."""
        w = self._worker
        if w is None:
            return
        self._worker = None
        for sig, slot in (
            (w.progressUpdated, self._on_progress),
            (w.matchFound, self._on_match_found),
            (w.discoveryFinished, self._on_discovery_finished),
        ):
            with contextlib.suppress(RuntimeError, TypeError):
                sig.disconnect(slot)
        w.cancel()
        if w.isRunning():
            w.wait(wait_ms)
        if w.isRunning():
            w.setParent(None)
            _DETACHED_DISCOVERY_WORKERS.add(w)
            w.finished.connect(lambda worker=w: _release_detached_discovery_worker(worker))
            if not w.isRunning():
                _release_detached_discovery_worker(w)
        else:
            w.deleteLater()
        self._set_running_ui(False)

    # ------------------------------------------------------------------
    # Budowa UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        header = QVBoxLayout()
        header.setSpacing(3)
        title = QLabel("Odkrywca Perfum — Fragrantica.pl + Odlewki PerfumeHub.pl")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Korzysta z wyszukiwarki Fragrantica.pl (/szukaj/) do natychmiastowego odfiltrowania tysięcy perfum wg oceny i liczby głosów, "
            "a następnie sprawdza na PerfumeHub.pl dostępność odlewek, pełnych flakonów i ceny za 100 ml (z lokalnym cache SQLite)."
        )
        subtitle.setProperty("muted", True)
        subtitle.setWordWrap(True)
        header.addWidget(title)
        header.addWidget(subtitle)
        root.addLayout(header)

        # Karta filtrów
        filter_card = QFrame()
        filter_card.setProperty("card", True)
        fc = QVBoxLayout(filter_card)
        fc.setContentsMargins(14, 12, 14, 12)
        fc.setSpacing(10)

        # Wiersz 1: Źródło + grupa / marki
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        row1.addWidget(QLabel("Źródło:"))
        self._source_combo = QComboBox()
        self._source_combo.addItem("★ Fragrantica.pl /szukaj/ (cała baza — tysiące perfum → PerfumeHub)", "fragrantica_search")
        self._source_combo.addItem("Fragrantica.pl — grupy zapachowe → PerfumeHub → ocena", "fragrantica_groups")
        self._source_combo.addItem("PerfumeHub.pl — popularne marki z odlewkami (A–Z) → Fragrantica", "perfumehub_decants")
        self._source_combo.addItem("Fragrantica.pl — wybrane marki → PerfumeHub → ocena", "fragrantica_brands")
        self._source_combo.addItem("⚡ Lokalny cache (natychmiastowe filtrowanie bez sieci)", "local_cache")
        self._source_combo.currentIndexChanged.connect(self._on_source_changed)
        row1.addWidget(self._source_combo, 2)

        self._lbl_group = QLabel("Grupa:")
        self._group_combo = QComboBox()
        self._group_combo.addItem("★ Wszystkie 32 grupy (~2000 perfum)", "")
        for slug, label in FRAGRANTICA_GROUPS:
            self._group_combo.addItem(label, slug)
        row1.addWidget(self._lbl_group)
        row1.addWidget(self._group_combo, 2)

        self._lbl_brands = QLabel("Marki:")
        self._brands_edit = QLineEdit()
        self._brands_edit.setPlaceholderText("np. Xerjoff, Nishane, Parfums de Marly, Lattafa")
        self._brands_edit.returnPressed.connect(self.start_discovery)
        row1.addWidget(self._lbl_brands)
        row1.addWidget(self._brands_edit, 2)
        fc.addLayout(row1)

        # Wiersz 2: Płeć wg Fragrantica
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addWidget(QLabel("Płeć (Fragrantica):"))
        self._gender_checks: dict[str, QCheckBox] = {}
        default_genders = {"female", "female_unisex"}
        for key in ("female", "female_unisex", "unisex", "male_unisex", "male"):
            cb = QCheckBox(GENDER_LABELS[key])
            cb.setChecked(key in default_genders)
            self._gender_checks[key] = cb
            row2.addWidget(cb)

        btn_preset_f = QPushButton("Damskie+")
        btn_preset_f.setProperty("variant", "ghost")
        btn_preset_f.setToolTip("Zaznacz Damski oraz Unisex w stronę damską")
        btn_preset_f.clicked.connect(lambda: self._apply_gender_preset({"female", "female_unisex"}))
        btn_preset_m = QPushButton("Męskie+")
        btn_preset_m.setProperty("variant", "ghost")
        btn_preset_m.setToolTip("Zaznacz Męski oraz Unisex w stronę męską")
        btn_preset_m.clicked.connect(lambda: self._apply_gender_preset({"male", "male_unisex"}))
        btn_preset_all = QPushButton("Wszystkie")
        btn_preset_all.setProperty("variant", "ghost")
        btn_preset_all.clicked.connect(lambda: self._apply_gender_preset(set(GENDER_KEYS)))
        row2.addStretch()
        row2.addWidget(btn_preset_f)
        row2.addWidget(btn_preset_m)
        row2.addWidget(btn_preset_all)
        fc.addLayout(row2)

        # Wiersz 3: Ocena Fragrantica + Odlewki PerfumeHub
        row3_host = QWidget()
        row3_host.setObjectName("DiscRow3Host")
        row3_host.setStyleSheet("#DiscRow3Host { background: transparent; }")
        row3 = FlowLayout(row3_host, margin=0, h_spacing=8, v_spacing=6)

        row3.addWidget(QLabel("Min. ocena:"))
        self._min_rating_spin = QDoubleSpinBox()
        self._min_rating_spin.setRange(0.0, 5.0)
        self._min_rating_spin.setSingleStep(0.05)
        self._min_rating_spin.setDecimals(2)
        self._min_rating_spin.setValue(4.00)
        row3.addWidget(self._min_rating_spin)

        row3.addWidget(QLabel("Min. głosów:"))
        self._min_votes_spin = QSpinBox()
        self._min_votes_spin.setRange(0, 100000)
        self._min_votes_spin.setSingleStep(25)
        self._min_votes_spin.setValue(50)
        self._min_votes_spin.setToolTip("Minimalna liczba głosów na Fragrantica.pl (np. 50)")
        row3.addWidget(self._min_votes_spin)

        self._require_decant_cb = QCheckBox("Odlewka min.:")
        self._require_decant_cb.setChecked(True)
        self._require_decant_cb.toggled.connect(self._on_require_decant_toggled)
        row3.addWidget(self._require_decant_cb)

        self._min_decant_spin = QDoubleSpinBox()
        self._min_decant_spin.setRange(0.5, 50.0)
        self._min_decant_spin.setSingleStep(0.5)
        self._min_decant_spin.setDecimals(1)
        self._min_decant_spin.setSuffix(" ml")
        self._min_decant_spin.setValue(1.0)
        row3.addWidget(self._min_decant_spin)

        self._require_bottle_cb = QCheckBox("Flakon min.:")
        self._require_bottle_cb.setChecked(True)
        self._require_bottle_cb.toggled.connect(self._on_require_bottle_toggled)
        row3.addWidget(self._require_bottle_cb)

        self._min_bottle_spin = QDoubleSpinBox()
        self._min_bottle_spin.setRange(15.0, 250.0)
        self._min_bottle_spin.setSingleStep(10.0)
        self._min_bottle_spin.setDecimals(0)
        self._min_bottle_spin.setSuffix(" ml")
        self._min_bottle_spin.setValue(50.0)
        self._min_bottle_spin.setToolTip("Minimalna pojemność pełnego flakonu/testera dostępnego na PerfumeHub.pl")
        row3.addWidget(self._min_bottle_spin)

        row3.addWidget(QLabel("Cena / 100ml:"))
        self._min_price_100ml_spin = QDoubleSpinBox()
        self._min_price_100ml_spin.setRange(0.0, 5000.0)
        self._min_price_100ml_spin.setSingleStep(50.0)
        self._min_price_100ml_spin.setDecimals(0)
        self._min_price_100ml_spin.setPrefix("od ")
        self._min_price_100ml_spin.setSuffix(" zł")
        self._min_price_100ml_spin.setSpecialValueText("od: brak")
        self._min_price_100ml_spin.setValue(60.0)
        self._min_price_100ml_spin.setToolTip("Minimalna cena flakonu w przeliczeniu za 100 ml")
        row3.addWidget(self._min_price_100ml_spin)

        self._max_price_100ml_spin = QDoubleSpinBox()
        self._max_price_100ml_spin.setRange(0.0, 5000.0)
        self._max_price_100ml_spin.setSingleStep(50.0)
        self._max_price_100ml_spin.setDecimals(0)
        self._max_price_100ml_spin.setPrefix("do ")
        self._max_price_100ml_spin.setSuffix(" zł")
        self._max_price_100ml_spin.setSpecialValueText("do: brak")
        self._max_price_100ml_spin.setValue(500.0)
        self._max_price_100ml_spin.setToolTip("Maksymalna cena flakonu w przeliczeniu za 100 ml")
        row3.addWidget(self._max_price_100ml_spin)

        row3.addWidget(QLabel("Odlewka maks.:"))
        self._max_price_spin = QDoubleSpinBox()
        self._max_price_spin.setRange(0.0, 2000.0)
        self._max_price_spin.setSingleStep(10.0)
        self._max_price_spin.setDecimals(0)
        self._max_price_spin.setSuffix(" zł")
        self._max_price_spin.setSpecialValueText("bez limitu")
        self._max_price_spin.setValue(0.0)
        row3.addWidget(self._max_price_spin)
        fc.addWidget(row3_host)

        # Wiersz 4: Akordy, duplikaty, limity i przyciski sterujące
        row4_host = QWidget()
        row4_host.setObjectName("DiscRow4Host")
        row4_host.setStyleSheet("#DiscRow4Host { background: transparent; }")
        row4 = FlowLayout(row4_host, margin=0, h_spacing=8, v_spacing=6)

        row4.addWidget(QLabel("Akordy / nuty:"))
        self._accords_edit = QLineEdit()
        self._accords_edit.setPlaceholderText("opcjonalnie, np. wanilia, róża, wiśnia")
        self._accords_edit.setMinimumWidth(180)
        self._accords_edit.returnPressed.connect(self.start_discovery)
        row4.addWidget(self._accords_edit)

        row4.addWidget(QLabel("Wyklucz:"))
        self._exclude_accords_edit = QLineEdit()
        self._exclude_accords_edit.setPlaceholderText("np. oud, kadzidło")
        self._exclude_accords_edit.setMaximumWidth(150)
        self._exclude_accords_edit.returnPressed.connect(self.start_discovery)
        row4.addWidget(self._exclude_accords_edit)

        self._exclude_existing_cb = QCheckBox("Pomiń już posiadane / z Listy Życzeń")
        self._exclude_existing_cb.setChecked(True)
        row4.addWidget(self._exclude_existing_cb)

        self._exclude_shop_cb = QCheckBox("Pomiń też ze Sklepów")
        self._exclude_shop_cb.setChecked(False)
        self._exclude_shop_cb.setToolTip("Pomija również zapachy obecne już na listach zapisanych sklepów")
        self._exclude_existing_cb.toggled.connect(self._exclude_shop_cb.setEnabled)
        row4.addWidget(self._exclude_shop_cb)

        self._auto_download_covers_cb = QCheckBox("Pobierz okładki po dodaniu")
        self._auto_download_covers_cb.setChecked(False)
        self._auto_download_covers_cb.setToolTip(
            "Po dodaniu wyników z Odkrywcy automatycznie uruchamia uzupełnienie lokalnych okładek i brakujących źródeł (bez ponownego pobierania Fragrantica)"
        )
        row4.addWidget(self._auto_download_covers_cb)

        row4.addWidget(QLabel("Cel:"))
        self._max_results_spin = QSpinBox()
        self._max_results_spin.setRange(1, 5000)
        self._max_results_spin.setSingleStep(50)
        self._max_results_spin.setValue(5000)
        self._max_results_spin.setToolTip("Zatrzymaj automatycznie po znalezieniu tylu pasujących perfum")
        row4.addWidget(self._max_results_spin)

        row4.addWidget(QLabel("Limit sprawdzeń:"))
        self._max_checked_spin = QSpinBox()
        self._max_checked_spin.setRange(5, 50000)
        self._max_checked_spin.setSingleStep(100)
        self._max_checked_spin.setValue(50000)
        row4.addWidget(self._max_checked_spin)

        self._btn_start = QPushButton("▶ Rozpocznij odkrywanie")
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_start.clicked.connect(self.start_discovery)
        row4.addWidget(self._btn_start)

        self._btn_stop = QPushButton("⏹ Zatrzymaj")
        self._btn_stop.setEnabled(False)
        self._btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_stop.clicked.connect(self._on_stop_clicked)
        row4.addWidget(self._btn_stop)

        self._btn_clear = QPushButton("🧹 Wyczyść")
        self._btn_clear.setProperty("variant", "ghost")
        self._btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear.clicked.connect(self.clear_results)
        row4.addWidget(self._btn_clear)

        fc.addWidget(row4_host)
        root.addWidget(filter_card)

        # Pasek postępu i statystyk + zawijany wiersz filtrów końcowych
        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setFixedWidth(180)
        self._status_label = set_plain_text_format(QLabel("Gotowy do odkrywania. Ustaw kryteria i kliknij „Rozpocznij odkrywanie”."))
        self._status_label.setProperty("muted", True)
        self._stats_label = set_plain_text_format(QLabel(""))
        self._stats_label.setProperty("muted", True)
        status_row.addWidget(self._progress_bar)
        status_row.addWidget(self._status_label, 1)
        status_row.addWidget(self._stats_label)
        root.addLayout(status_row)

        post_flt_host = QWidget()
        post_flt_host.setStyleSheet("background: transparent;")
        post_flt_row = FlowLayout(post_flt_host, margin=0, h_spacing=8, v_spacing=6)
        self._results_search_edit = QLineEdit()
        self._results_search_edit.setClearButtonEnabled(True)
        self._results_search_edit.setMinimumWidth(180)
        self._results_search_edit.setMaximumWidth(240)
        self._results_search_edit.setPlaceholderText("🔎 Filtruj wyniki (nazwa, akordy)...")
        self._results_search_edit.textChanged.connect(self._apply_results_filter)
        self._post_min_dna_spin = QSpinBox()
        self._post_min_dna_spin.setRange(0, 100)
        self._post_min_dna_spin.setPrefix("DNA ≥ ")
        self._post_min_dna_spin.setSuffix("%")
        self._post_min_dna_spin.setSpecialValueText("DNA: wszystkie")
        self._post_min_dna_spin.valueChanged.connect(self._apply_results_filter)
        self._post_min_rating_spin = QDoubleSpinBox()
        self._post_min_rating_spin.setRange(0.0, 5.0)
        self._post_min_rating_spin.setSingleStep(0.1)
        self._post_min_rating_spin.setDecimals(2)
        self._post_min_rating_spin.setPrefix("★ ≥ ")
        self._post_min_rating_spin.setSpecialValueText("★: wszystkie")
        self._post_min_rating_spin.valueChanged.connect(self._apply_results_filter)
        self._post_max_p100_spin = QDoubleSpinBox()
        self._post_max_p100_spin.setRange(0.0, 10000.0)
        self._post_max_p100_spin.setSingleStep(50.0)
        self._post_max_p100_spin.setDecimals(0)
        self._post_max_p100_spin.setPrefix("≤ ")
        self._post_max_p100_spin.setSuffix(" zł/100ml")
        self._post_max_p100_spin.setSpecialValueText("zł/100ml: ∞")
        self._post_max_p100_spin.valueChanged.connect(self._apply_results_filter)
        self._post_hide_added_cb = QCheckBox("Ukryj dodane")
        self._post_hide_added_cb.setToolTip("Ukrywa wyniki już dodane do kolekcji / listy życzeń / sklepu w tej sesji")
        self._post_hide_added_cb.toggled.connect(self._apply_results_filter)
        post_flt_row.addWidget(self._results_search_edit)
        post_flt_row.addWidget(self._post_min_dna_spin)
        post_flt_row.addWidget(self._post_min_rating_spin)
        post_flt_row.addWidget(self._post_max_p100_spin)
        post_flt_row.addWidget(self._post_hide_added_cb)
        self._btn_clear_post_filters = QPushButton("✕ Wyczyść filtry")
        self._btn_clear_post_filters.setProperty("variant", "ghost")
        self._btn_clear_post_filters.clicked.connect(self._clear_post_filters)
        self._btn_clear_post_filters.hide()
        post_flt_row.addWidget(self._btn_clear_post_filters)
        self._btn_select_visible = QPushButton("☑ Zaznacz widoczne")
        self._btn_select_visible.setProperty("variant", "ghost")
        self._btn_select_visible.clicked.connect(self._select_all_visible)
        self._btn_select_visible.setEnabled(False)
        post_flt_row.addWidget(self._btn_select_visible)
        self._btn_deselect_all = QPushButton("☐ Odznacz")
        self._btn_deselect_all.setProperty("variant", "ghost")
        post_flt_row.addWidget(self._btn_deselect_all)
        self._btn_retry_rejected = QPushButton("🔄 Ponów odrzucone")
        self._btn_retry_rejected.setProperty("variant", "ghost")
        self._btn_retry_rejected.setToolTip("Ponawia pełne skanowanie (już zapisane wyniki wczytają się z cache, a błędy pobierania spróbuje ponownie)")
        self._btn_retry_rejected.clicked.connect(self.start_discovery)
        self._btn_retry_rejected.hide()
        post_flt_row.addWidget(self._btn_retry_rejected)
        root.addWidget(post_flt_host)

        # Tabela wyników
        self._table = QTableWidget(0, 8)
        self._btn_deselect_all.clicked.connect(self._table.clearSelection)
        self._table.setHorizontalHeaderLabels([
            "Perfumy",
            "Ocena Fragrantica",
            "DNA %",
            "Płeć (Fragrantica)",
            "Odlewki (PerfumeHub)",
            "Najtańsza odlewka",
            "Flakon (PerfumeHub)",
            "Główne akordy",
        ])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setSortingEnabled(True)
        self._table.verticalHeader().setVisible(False)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_table_context_menu)
        self._table.doubleClicked.connect(self._on_row_double_clicked)
        self._table.itemSelectionChanged.connect(self._update_action_buttons)

        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self._table.setColumnWidth(1, 105)
        self._table.setColumnWidth(3, 95)
        self._table.setColumnWidth(5, 120)
        self._table.setColumnWidth(6, 110)
        root.addWidget(self._table, 1)
        self._empty_lbl = set_plain_text_format(
            QLabel("Ustaw kryteria powyżej i kliknij „🔎 Szukaj perfum”, aby rozpocząć odkrywanie (lub użyj trybu „⚡ Lokalny cache”).")
        )
        self._empty_lbl.setProperty("muted", True)
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.setStyleSheet("padding: 18px;")
        root.addWidget(self._empty_lbl)

        # Pasek akcji na dole
        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)
        self._btn_add_wishlist = QPushButton("✨ Dodaj zaznaczone do Listy Życzeń")
        self._btn_add_wishlist.setProperty("variant", "primary")
        self._btn_add_wishlist.setEnabled(False)
        self._btn_add_wishlist.clicked.connect(lambda: self._emit_add_selected("wishlist"))

        self._btn_add_owned = QPushButton("🏆 Dodaj zaznaczone do Kolekcji")
        self._btn_add_owned.setEnabled(False)
        self._btn_add_owned.clicked.connect(lambda: self._emit_add_selected("owned"))

        self._btn_add_shop = QPushButton("🏪 Dodaj do Sklepu")
        self._btn_add_shop.setEnabled(False)
        self._btn_add_shop.clicked.connect(lambda: self._emit_add_selected("shop"))

        self._btn_compare = QPushButton("⚖️ Porównaj (2–4)")
        self._btn_compare.setToolTip("Porównaj 2–4 zaznaczone odkryte perfumy obok siebie przed dodaniem do bazy")
        self._btn_compare.setEnabled(False)
        self._btn_compare.clicked.connect(self._on_compare_selected)

        self._btn_copy_results = QPushButton("📋 Kopiuj wyniki")
        self._btn_copy_results.setProperty("variant", "ghost")
        self._btn_copy_results.setEnabled(False)
        self._btn_copy_results.clicked.connect(self._copy_visible_results)

        self._btn_export_csv = QPushButton("💾 Eksportuj CSV")
        self._btn_export_csv.setProperty("variant", "ghost")
        self._btn_export_csv.setEnabled(False)
        self._btn_export_csv.clicked.connect(self._export_results_csv)

        self._btn_open_frag = QPushButton("🌐 Otwórz Fragrantica.pl")
        self._btn_open_frag.setProperty("variant", "ghost")
        self._btn_open_frag.setEnabled(False)
        self._btn_open_frag.clicked.connect(self._open_selected_fragrantica)

        self._btn_open_ph = QPushButton("🛒 Otwórz odlewkę na PerfumeHub.pl")
        self._btn_open_ph.setProperty("variant", "ghost")
        self._btn_open_ph.setEnabled(False)
        self._btn_open_ph.clicked.connect(self._open_selected_perfumehub)

        actions_row.addWidget(self._btn_add_wishlist)
        actions_row.addWidget(self._btn_add_owned)
        actions_row.addWidget(self._btn_add_shop)
        actions_row.addWidget(self._btn_compare)
        actions_row.addWidget(self._btn_copy_results)
        actions_row.addWidget(self._btn_export_csv)
        actions_row.addStretch()
        self._cache_info_label = set_plain_text_format(QLabel(""))
        self._cache_info_label.setProperty("muted", True)
        self._cache_info_label.setToolTip(
            "Lokalna baza cache SQLite (data/discovery_cache.db) zachowywana po restarcie programu:\n"
            "Fragrantica 14 dni · PerfumeHub 24 h"
        )
        self._btn_cache_menu = QPushButton("Cache ▾")
        self._btn_cache_menu.setProperty("variant", "ghost")
        cache_menu = QMenu(self._btn_cache_menu)
        cache_menu.addAction("🧹 Usuń wygasłe wpisy", self._on_prune_cache)
        cache_menu.addAction("🗑 Wyczyść cały cache...", self._on_clear_cache)
        self._btn_cache_menu.setMenu(cache_menu)
        actions_row.addWidget(self._cache_info_label)
        actions_row.addWidget(self._btn_cache_menu)
        actions_row.addWidget(self._btn_open_frag)
        actions_row.addWidget(self._btn_open_ph)
        root.addLayout(actions_row)

        self._on_source_changed()
        self._refresh_cache_info_label()

    def _refresh_cache_info_label(self) -> None:
        with contextlib.suppress(Exception):
            f_cnt, p_cnt = self._cache.stats()
            self._cache_info_label.setText(f"💾 Cache: {f_cnt} Fragrantica · {p_cnt} PerfumeHub")

    def _on_prune_cache(self) -> None:
        with contextlib.suppress(Exception):
            removed = self._cache.prune_expired()
            self._refresh_cache_info_label()
            self.toastRequested.emit(f"🧹 Usunięto wygasłych wpisów z cache: {removed}")

    def _on_clear_cache(self) -> None:
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        reply = show_plain_message(
            self,
            "Wyczyść cache Odkrywcy",
            "Czy na pewno usunąć wszystkie zapisane wpisy Fragrantica i PerfumeHub z lokalnego cache SQLite?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        with contextlib.suppress(Exception):
            self._cache.clear()
            self._refresh_cache_info_label()
            self.toastRequested.emit("🗑 Wyczyszczono cache Odkrywcy")

    def _schedule_save_criteria(self) -> None:
        if not self._loading_criteria:
            self._save_criteria_timer.start()

    # ------------------------------------------------------------------
    # Obsługa filtrów i uruchamiania
    # ------------------------------------------------------------------
    def _criteria_setting_key(self) -> str | None:
        if self._get_profile_id is None:
            return None
        pid = self._get_profile_id()
        if pid is None:
            return None
        return f"discovery_criteria_p{int(pid)}"

    def _connect_criteria_persistence(self) -> None:
        for cb in self._gender_checks.values():
            cb.toggled.connect(self._schedule_save_criteria)
        self._source_combo.currentIndexChanged.connect(self._schedule_save_criteria)
        self._group_combo.currentIndexChanged.connect(self._schedule_save_criteria)
        self._brands_edit.editingFinished.connect(self._schedule_save_criteria)
        self._brands_edit.textChanged.connect(self._schedule_save_criteria)
        self._accords_edit.editingFinished.connect(self._schedule_save_criteria)
        self._accords_edit.textChanged.connect(self._schedule_save_criteria)
        self._exclude_accords_edit.editingFinished.connect(self._schedule_save_criteria)
        self._exclude_accords_edit.textChanged.connect(self._schedule_save_criteria)
        self._min_rating_spin.valueChanged.connect(self._schedule_save_criteria)
        self._min_votes_spin.valueChanged.connect(self._schedule_save_criteria)
        self._require_decant_cb.toggled.connect(self._schedule_save_criteria)
        self._min_decant_spin.valueChanged.connect(self._schedule_save_criteria)
        self._require_bottle_cb.toggled.connect(self._schedule_save_criteria)
        self._min_bottle_spin.valueChanged.connect(self._schedule_save_criteria)
        self._min_price_100ml_spin.valueChanged.connect(self._schedule_save_criteria)
        self._max_price_100ml_spin.valueChanged.connect(self._schedule_save_criteria)
        self._max_price_spin.valueChanged.connect(self._schedule_save_criteria)
        self._exclude_existing_cb.toggled.connect(self._schedule_save_criteria)
        self._exclude_shop_cb.toggled.connect(self._schedule_save_criteria)
        self._auto_download_covers_cb.toggled.connect(self._schedule_save_criteria)
        self._max_results_spin.valueChanged.connect(self._schedule_save_criteria)
        self._max_checked_spin.valueChanged.connect(self._schedule_save_criteria)

    def save_criteria(self) -> None:
        if self._loading_criteria or self._set_setting is None:
            return
        key = self._criteria_setting_key()
        if not key:
            return
        payload = {
            "source_mode": str(self._source_combo.currentData() or "fragrantica_search"),
            "group_slug": str(self._group_combo.currentData() or ""),
            "brands": self._brands_edit.text().strip(),
            "genders": sorted(k for k, cb in self._gender_checks.items() if cb.isChecked()),
            "min_rating": round(float(self._min_rating_spin.value()), 2),
            "min_votes": int(self._min_votes_spin.value()),
            "require_decant": bool(self._require_decant_cb.isChecked()),
            "min_decant_ml": round(float(self._min_decant_spin.value()), 2),
            "require_bottle": bool(self._require_bottle_cb.isChecked()),
            "min_bottle_ml": round(float(self._min_bottle_spin.value()), 2),
            "min_price_100ml": float(self._min_price_100ml_spin.value()),
            "max_price_100ml": float(self._max_price_100ml_spin.value()),
            "max_decant_price": float(self._max_price_spin.value()),
            "accords": self._accords_edit.text().strip(),
            "exclude_accords": self._exclude_accords_edit.text().strip(),
            "exclude_existing": bool(self._exclude_existing_cb.isChecked()),
            "exclude_shop": bool(self._exclude_shop_cb.isChecked()),
            "auto_download_covers": bool(self._auto_download_covers_cb.isChecked()),
            "max_results": int(self._max_results_spin.value()),
            "max_checked": int(self._max_checked_spin.value()),
        }
        with contextlib.suppress(Exception):
            self._set_setting(key, json.dumps(payload, ensure_ascii=False))

    def load_saved_criteria(self) -> None:
        if self._get_setting is None:
            return
        key = self._criteria_setting_key()
        if not key:
            return
        raw = ""
        with contextlib.suppress(Exception):
            raw = self._get_setting(key, "")
        if not raw:
            self._reset_criteria_to_defaults()
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        self._loading_criteria = True
        try:
            if isinstance(data.get("source_mode"), str):
                idx = self._source_combo.findData(data["source_mode"])
                if idx >= 0:
                    self._source_combo.setCurrentIndex(idx)
            if isinstance(data.get("group_slug"), str):
                gidx = self._group_combo.findData(data["group_slug"])
                if gidx >= 0:
                    self._group_combo.setCurrentIndex(gidx)
            if isinstance(data.get("brands"), str):
                self._brands_edit.setText(data["brands"])
            if isinstance(data.get("genders"), list):
                gset = {str(g) for g in data["genders"]}
                for k, cb in self._gender_checks.items():
                    cb.setChecked(k in gset)
            if isinstance(data.get("min_rating"), (int, float)):
                self._min_rating_spin.setValue(float(data["min_rating"]))
            if isinstance(data.get("min_votes"), (int, float)):
                self._min_votes_spin.setValue(int(data["min_votes"]))
            if isinstance(data.get("require_decant"), bool):
                self._require_decant_cb.setChecked(data["require_decant"])
            if isinstance(data.get("min_decant_ml"), (int, float)):
                self._min_decant_spin.setValue(float(data["min_decant_ml"]))
            if isinstance(data.get("require_bottle"), bool):
                self._require_bottle_cb.setChecked(data["require_bottle"])
            if isinstance(data.get("min_bottle_ml"), (int, float)):
                self._min_bottle_spin.setValue(float(data["min_bottle_ml"]))
            if isinstance(data.get("min_price_100ml"), (int, float)):
                self._min_price_100ml_spin.setValue(float(data["min_price_100ml"]))
            if isinstance(data.get("max_price_100ml"), (int, float)):
                self._max_price_100ml_spin.setValue(float(data["max_price_100ml"]))
            if isinstance(data.get("max_decant_price"), (int, float)):
                self._max_price_spin.setValue(float(data["max_decant_price"]))
            if isinstance(data.get("accords"), str):
                self._accords_edit.setText(data["accords"])
            if isinstance(data.get("exclude_accords"), str):
                self._exclude_accords_edit.setText(data["exclude_accords"])
            if isinstance(data.get("exclude_existing"), bool):
                self._exclude_existing_cb.setChecked(data["exclude_existing"])
            if isinstance(data.get("exclude_shop"), bool):
                self._exclude_shop_cb.setChecked(data["exclude_shop"])
            self._exclude_shop_cb.setEnabled(self._exclude_existing_cb.isChecked())
            if isinstance(data.get("auto_download_covers"), bool):
                self._auto_download_covers_cb.setChecked(data["auto_download_covers"])
            if isinstance(data.get("max_results"), (int, float)):
                self._max_results_spin.setValue(int(data["max_results"]))
            if isinstance(data.get("max_checked"), (int, float)):
                self._max_checked_spin.setValue(int(data["max_checked"]))
            self._on_source_changed()
        finally:
            self._loading_criteria = False

    def should_auto_download_covers(self) -> bool:
        return bool(self._auto_download_covers_cb.isChecked())

    def _existing_status(self, name: str, frag_url: str = "") -> str:
        clean_u = (frag_url or "").split("#")[0].split("?")[0].rstrip("/").casefold()
        if clean_u:
            for lt_name, getter in (
                ("owned", getattr(self, "_get_owned", None)),
                ("wishlist", getattr(self, "_get_wishlist", None)),
                ("shop", getattr(self, "_get_all_shop", None)),
            ):
                if getter is None:
                    continue
                for p in getter():
                    for pu in (p.fragrantica_url, p.fragrantica_en_url):
                        pu_c = (pu or "").split("#")[0].split("?")[0].rstrip("/").casefold()
                        if pu_c and pu_c == clean_u:
                            return lt_name
        if self._get_match_index is None or not name or not name.strip():
            return ""
        if self._get_match_index("owned").find_match(name) is not None:
            return "owned"
        if self._get_match_index("wishlist").find_match(name) is not None:
            return "wishlist"
        if self._get_match_index("shop").find_match(name) is not None:
            return "shop"
        return ""

    def _compute_dna_match_pct(self, accords: list[str]) -> int | None:
        if not accords or self._get_owned is None:
            return None
        from src.models import Accord, Perfume  # noqa: PLC0415
        from src.profile_compare import (  # noqa: PLC0415
            build_collection_accord_vector,
            score_candidate_recommendation,
        )

        if getattr(self, "_dna_cache_active", False):
            my_acc = self._cached_dna_acc_vec
        else:
            owned = self._get_owned()
            if not owned:
                return None
            my_acc, _ = build_collection_accord_vector(owned, weighted_by_preference=True)
        if not my_acc:
            return None
        cand = Perfume(
            name="cand",
            accords=[Accord(name=a, percentage=max(20.0, 100.0 - i * 12.0)) for i, a in enumerate(accords[:8])],
        )
        score, _ma, _mn = score_candidate_recommendation(cand, my_acc, {})
        return int(score)

    def unmark_added(self, results: list[DiscoveryResult], list_type: str = "") -> None:
        """Cofa oznaczenie ✓ dodano dla podanych wyników (np. po anulowaniu dialogu lub duplikatach)."""
        keys = {self._result_dedupe_key(r) for r in results}
        if list_type:
            self._added_keys_by_list.get(list_type, set()).difference_update(keys)
        else:
            for s in self._added_keys_by_list.values():
                s.difference_update(keys)
        self._added_result_keys = set().union(*self._added_keys_by_list.values()) if self._added_keys_by_list else set()
        self._sync_added_checkmarks()

    def _sync_added_checkmarks(self) -> None:
        for row in range(self._table.rowCount()):
            it = self._table.item(row, 0)
            res_idx = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if it is not None and isinstance(res_idx, int) and 0 <= res_idx < len(self._results):
                key = self._result_dedupe_key(self._results[res_idx])
                is_added = key in self._added_result_keys
                was_added = bool(it.data(Qt.ItemDataRole.UserRole + 2))
                it.setData(Qt.ItemDataRole.UserRole + 2, is_added)
                txt = it.text()
                if is_added and not was_added and not txt.startswith("✓ "):
                    it.setText(f"✓ {txt}")
                elif not is_added and was_added and txt.startswith("✓ "):
                    it.setText(txt[2:])

    def _apply_gender_preset(self, keys: set[str]) -> None:
        self._loading_criteria = True
        try:
            for k, cb in self._gender_checks.items():
                cb.setChecked(k in keys)
        finally:
            self._loading_criteria = False
        self.save_criteria()

    def _on_source_changed(self) -> None:
        mode = str(self._source_combo.currentData() or "fragrantica_search")
        is_groups = mode == "fragrantica_groups"
        is_cache = mode == "local_cache"
        self._lbl_group.setVisible(is_groups)
        self._group_combo.setVisible(is_groups)
        self._lbl_brands.setVisible(not is_groups)
        self._brands_edit.setVisible(not is_groups)
        if is_cache:
            self._lbl_brands.setText("Marki (opcjonalnie):")
            self._brands_edit.setPlaceholderText("zostaw puste dla całego cache lub filtruj marki")
        elif mode == "fragrantica_brands":
            self._lbl_brands.setText("Marki (wymagane):")
            self._brands_edit.setPlaceholderText("np. Xerjoff, Nishane, Parfums de Marly, Lattafa")
        elif mode == "fragrantica_search":
            self._lbl_brands.setText("Marki (opcjonalnie):")
            self._brands_edit.setPlaceholderText("zostaw puste dla całej bazy Fragrantica lub wpisz marki")
        elif mode == "perfumehub_decants":
            self._lbl_brands.setText("Marki (opcjonalnie):")
            self._brands_edit.setPlaceholderText("zostaw puste dla popularnych marek A–Z lub wpisz własne")

    def _on_require_decant_toggled(self, checked: bool) -> None:
        self._min_decant_spin.setEnabled(checked)
        self._max_price_spin.setEnabled(checked)

    def _on_require_bottle_toggled(self, checked: bool) -> None:
        self._min_bottle_spin.setEnabled(checked)
        self._min_price_100ml_spin.setEnabled(checked)
        self._max_price_100ml_spin.setEnabled(checked)

    def build_criteria(self) -> DiscoveryCriteria:
        mode: SourceMode = self._source_combo.currentData() or "fragrantica_groups"
        group_slug = str(self._group_combo.currentData() or "").strip()
        brands = [b.strip() for b in self._brands_edit.text().split(",") if b.strip()]
        accords = [a.strip() for a in self._accords_edit.text().split(",") if a.strip()]
        allowed_genders = {k for k, cb in self._gender_checks.items() if cb.isChecked()}
        req_decant = bool(self._require_decant_cb.isChecked())
        req_bottle = bool(self._require_bottle_cb.isChecked())
        max_price = float(self._max_price_spin.value()) if req_decant else 0.0
        min_p100 = float(self._min_price_100ml_spin.value()) if req_bottle else 0.0
        max_p100 = float(self._max_price_100ml_spin.value()) if req_bottle else 0.0
        return DiscoveryCriteria(
            source_mode=mode,
            group_slugs=[group_slug] if group_slug else [],
            brands=brands,
            allowed_genders=allowed_genders,
            min_rating=round(float(self._min_rating_spin.value()), 2),
            min_votes=int(self._min_votes_spin.value()),
            require_decant=req_decant,
            min_decant_ml=round(float(self._min_decant_spin.value()), 2),
            max_decant_price_pln=max_price if max_price > 0 else None,
            require_bottle=req_bottle,
            min_bottle_ml=round(float(self._min_bottle_spin.value()), 2),
            min_price_per_100ml_pln=min_p100 if min_p100 > 0 else None,
            max_price_per_100ml_pln=max_p100 if max_p100 > 0 else None,
            accord_keywords=accords,
            exclude_accords=self._exclude_accords_edit.text().strip() if hasattr(self, "_exclude_accords_edit") else "",
            exclude_existing=bool(self._exclude_existing_cb.isChecked()),
            max_results=int(self._max_results_spin.value()),
            max_checked=int(self._max_checked_spin.value()),
            shuffle_candidates=True,
        )

    def _make_existing_checker(self) -> Callable[[str, str], bool] | None:
        if self._get_match_index is None:
            return None
        owned_idx = self._get_match_index("owned")
        wish_idx = self._get_match_index("wishlist")
        incl_shop = hasattr(self, "_exclude_shop_cb") and self._exclude_shop_cb.isChecked()
        shop_idx = self._get_match_index("shop") if incl_shop else None
        known_frag_urls: set[str] = set()
        if self._get_owned is not None:
            for op in self._get_owned():
                for raw_u in (op.fragrantica_url, op.fragrantica_en_url):
                    clean_u = (raw_u or "").split("#")[0].split("?")[0].rstrip("/").casefold()
                    if clean_u:
                        known_frag_urls.add(clean_u)
        if hasattr(self, "_get_wishlist") and self._get_wishlist is not None:
            for wp in self._get_wishlist():
                for raw_u in (wp.fragrantica_url, wp.fragrantica_en_url):
                    clean_u = (raw_u or "").split("#")[0].split("?")[0].rstrip("/").casefold()
                    if clean_u:
                        known_frag_urls.add(clean_u)
        if incl_shop and hasattr(self, "_get_all_shop") and self._get_all_shop is not None:
            for sp in self._get_all_shop():
                for raw_u in (sp.fragrantica_url, sp.fragrantica_en_url):
                    clean_u = (raw_u or "").split("#")[0].split("?")[0].rstrip("/").casefold()
                    if clean_u:
                        known_frag_urls.add(clean_u)

        def _checker(name: str, frag_url: str) -> bool:
            clean_u = (frag_url or "").split("#")[0].split("?")[0].rstrip("/").casefold()
            if clean_u and clean_u in known_frag_urls:
                return True
            if not name or not name.strip():
                return False
            if owned_idx.find_match(name) is not None:
                return True
            if wish_idx.find_match(name) is not None:
                return True
            return bool(shop_idx is not None and shop_idx.find_match(name) is not None)

        return _checker

    def start_discovery(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        criteria = self.build_criteria()
        if criteria.source_mode == "fragrantica_brands" and not criteria.brands:
            self.toastRequested.emit("Wpisz przynajmniej jedną markę (np. Xerjoff, Lattafa) dla trybu marek.")
            self._brands_edit.setFocus()
            return
        if not criteria.allowed_genders:
            self.toastRequested.emit("Zaznacz przynajmniej jedną kategorię płci.")
            return
        if (
            criteria.min_price_per_100ml_pln is not None
            and criteria.max_price_per_100ml_pln is not None
            and criteria.min_price_per_100ml_pln > criteria.max_price_per_100ml_pln
        ):
            self.toastRequested.emit("Minimalna cena za 100 ml nie może być większa od maksymalnej.")
            self._min_price_100ml_spin.setFocus()
            return

        breaker: HostCircuitBreaker | None = None
        limiter: _HostRateLimiter | None = None
        if self._get_shared_http_controls is not None:
            breaker, limiter = self._get_shared_http_controls()

        existing_checker = self._make_existing_checker() if criteria.exclude_existing else None
        self._dna_cache_active = False
        self._cached_dna_acc_vec: dict[str, float] = {}
        if self._get_owned is not None:
            owned_now = self._get_owned()
            if owned_now:
                from src.profile_compare import build_collection_accord_vector  # noqa: PLC0415

                self._cached_dna_acc_vec, _ = build_collection_accord_vector(
                    owned_now, weighted_by_preference=True
                )
            self._dna_cache_active = True
        self._progress_bar.setRange(0, max(1, criteria.max_checked))
        self._progress_bar.setValue(0)
        self._status_label.setText("Uruchamiam odkrywanie...")
        self._stats_label.setText("")
        if hasattr(self, "_empty_lbl"):
            self._empty_lbl.hide()
        self._set_running_ui(True)

        worker = DiscoveryWorker(
            criteria,
            existing_checker=existing_checker,
            catalog_cache=self._catalog_cache,
            breaker=breaker,
            limiter=limiter,
            cache=self._cache,
            parent=self,
        )
        worker.progressUpdated.connect(self._on_progress)
        worker.matchFound.connect(self._on_match_found)
        worker.discoveryFinished.connect(self._on_discovery_finished)
        worker.finished.connect(worker.deleteLater)
        self._table.setSortingEnabled(False)
        self._worker = worker
        worker.start()

    def _on_stop_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._btn_stop.setEnabled(False)
            self._status_label.setText("Zatrzymywanie...")

    def _clear_post_filters(self) -> None:
        for w in (
            self._results_search_edit,
            self._post_min_dna_spin,
            self._post_min_rating_spin,
            self._post_max_p100_spin,
            self._post_hide_added_cb,
        ):
            w.blockSignals(True)
        try:
            self._results_search_edit.clear()
            self._post_min_dna_spin.setValue(0)
            self._post_min_rating_spin.setValue(0.0)
            self._post_max_p100_spin.setValue(0.0)
            self._post_hide_added_cb.setChecked(False)
        finally:
            for w in (
                self._results_search_edit,
                self._post_min_dna_spin,
                self._post_min_rating_spin,
                self._post_max_p100_spin,
                self._post_hide_added_cb,
            ):
                w.blockSignals(False)
        self._apply_results_filter()

    def _select_all_visible(self) -> None:
        self._table.clearSelection()
        from PySide6.QtCore import QItemSelectionModel  # noqa: PLC0415

        sm = self._table.selectionModel()
        model = self._table.model()
        if sm is None or model is None:
            return
        for row in range(self._table.rowCount()):
            if not self._table.isRowHidden(row):
                sm.select(
                    model.index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )

    def clear_results(self) -> None:
        self._results.clear()
        self._seen_result_keys.clear()
        self._added_result_keys.clear()
        self._added_keys_by_list.clear()
        self._dna_cache_active = False
        self._cached_dna_acc_vec = {}
        self._last_progress_summary = ""
        self._table.setRowCount(0)
        self._stats_label.setText("")
        self._status_label.setText("Gotowy do odkrywania. Ustaw kryteria i kliknij „Rozpocznij odkrywanie”.")
        self._progress_bar.setValue(0)
        if hasattr(self, "_empty_lbl"):
            self._empty_lbl.hide()
        if hasattr(self, "_btn_retry_rejected"):
            self._btn_retry_rejected.hide()
        if hasattr(self, "_results_search_edit"):
            self._clear_post_filters()
        else:
            self._update_action_buttons()

    def _set_running_ui(self, running: bool) -> None:
        self._btn_start.setEnabled(not running)
        self._btn_stop.setEnabled(running)
        self._btn_clear.setEnabled(not running)
        self._source_combo.setEnabled(not running)
        self._group_combo.setEnabled(not running)
        self._brands_edit.setEnabled(not running)
        self._min_rating_spin.setEnabled(not running)
        self._min_votes_spin.setEnabled(not running)
        self._require_decant_cb.setEnabled(not running)
        self._min_decant_spin.setEnabled((not running) and self._require_decant_cb.isChecked())
        self._max_price_spin.setEnabled((not running) and self._require_decant_cb.isChecked())
        self._require_bottle_cb.setEnabled(not running)
        self._min_bottle_spin.setEnabled((not running) and self._require_bottle_cb.isChecked())
        self._min_price_100ml_spin.setEnabled((not running) and self._require_bottle_cb.isChecked())
        self._max_price_100ml_spin.setEnabled((not running) and self._require_bottle_cb.isChecked())
        self._accords_edit.setEnabled(not running)
        self._exclude_accords_edit.setEnabled(not running)
        self._exclude_existing_cb.setEnabled(not running)
        self._exclude_shop_cb.setEnabled((not running) and self._exclude_existing_cb.isChecked())
        self._auto_download_covers_cb.setEnabled(not running)
        self._max_results_spin.setEnabled(not running)
        self._max_checked_spin.setEnabled(not running)
        for cb in self._gender_checks.values():
            cb.setEnabled(not running)

    # ------------------------------------------------------------------
    # Sygnały z wątku odkrywania
    # ------------------------------------------------------------------
    def _on_progress(self, prog: DiscoveryProgress) -> None:
        total = max(1, prog.total_candidates)
        self._progress_bar.setRange(0, total)
        self._progress_bar.setValue(min(prog.checked, total))
        self._status_label.setText(prog.status_text or "Wyszukiwanie...")
        parts = [f"Sprawdzono: {prog.checked}/{prog.total_candidates}", f"Pasuje: {prog.matched}"]
        if prog.cache_hits:
            parts.append(f"z cache: {prog.cache_hits}")
        rej = []
        if prog.rejected_not_on_ph:
            rej.append(f"brak na PH {prog.rejected_not_on_ph}")
        if prog.rejected_decant:
            rej.append(f"brak odlewki {prog.rejected_decant}")
        if prog.rejected_bottle:
            rej.append(f"brak flakonu {prog.rejected_bottle}")
        if prog.rejected_price_100ml:
            rej.append(f"cena/100ml {prog.rejected_price_100ml}")
        if prog.rejected_rating:
            rej.append(f"ocena {prog.rejected_rating}")
        if prog.rejected_votes:
            rej.append(f"głosy {prog.rejected_votes}")
        if prog.rejected_gender:
            rej.append(f"płeć {prog.rejected_gender}")
        if prog.rejected_accords:
            rej.append(f"akordy {prog.rejected_accords}")
        if prog.rejected_fetch:
            rej.append(f"błąd pobierania {prog.rejected_fetch}")
        if prog.skipped_existing:
            rej.append(f"już masz {prog.skipped_existing}")
        if rej:
            parts.append("Odrzucone: " + ", ".join(rej))
        summary_txt = " · ".join(parts)
        self._last_progress_summary = summary_txt
        self._stats_label.setText(summary_txt)

    def _on_match_found(self, result: DiscoveryResult) -> None:
        self.append_result(result)

    def _on_discovery_finished(self, summary: DiscoverySummary) -> None:
        self._worker = None
        self._dna_cache_active = False
        self._cached_dna_acc_vec = {}
        self._table.setSortingEnabled(True)
        self._set_running_ui(False)
        self._update_action_buttons()
        self._on_progress(summary.progress)
        self._refresh_cache_info_label()
        if hasattr(self, "_btn_retry_rejected"):
            self._btn_retry_rejected.setVisible(summary.progress.rejected_fetch > 0)
        if hasattr(self, "_empty_lbl") and not summary.results and not summary.cancelled:
            if summary.warning:
                self._empty_lbl.setText(f"⚠ {summary.warning}")
            else:
                self._empty_lbl.setText("Brak perfum spełniających wszystkie kryteria — spróbuj poluzować filtry.")
            self._empty_lbl.show()
        if summary.warning:
            self.toastRequested.emit(f"⚠ {summary.warning}")
        elif summary.results:
            self.toastRequested.emit(f"🧭 Odkrywca znalazł {len(summary.results)} pasujących perfum!")
        elif not summary.cancelled:
            self.toastRequested.emit("Odkrywca nie znalazł perfum spełniających wszystkie kryteria — spróbuj poluzować filtry.")

    # ------------------------------------------------------------------
    # Tabela wyników i akcje
    # ------------------------------------------------------------------
    def append_result(self, result: DiscoveryResult) -> None:
        """Dodaje pojedynczy wynik do tabeli (deduplikując spójnym kluczem URL/nazwy)."""
        key = self._result_dedupe_key(result)
        if key in self._seen_result_keys:
            return
        self._seen_result_keys.add(key)
        idx = len(self._results)
        self._results.append(result)

        streaming = self._worker is not None and self._worker.isRunning()
        was_sorting = self._table.isSortingEnabled()
        if was_sorting:
            self._table.setSortingEnabled(False)
        row = self._table.rowCount()
        self._table.insertRow(row)

        base_name = result.display_name
        name_txt = base_name
        if result.release_year:
            name_txt = f"{name_txt} ({result.release_year})"
        existing_stat = self._existing_status(result.display_name, result.fragrantica_url)
        if existing_stat == "owned":
            name_txt = f"[Masz] {name_txt}"
        elif existing_stat == "wishlist":
            name_txt = f"[Życzenia] {name_txt}"
        elif existing_stat == "shop":
            name_txt = f"[Sklep] {name_txt}"
        it_name = _DiscoveryNameItem(name_txt)
        it_name.setData(Qt.ItemDataRole.UserRole, idx)
        it_name.setData(Qt.ItemDataRole.UserRole + 1, normalize_search_text(base_name))
        it_name.setData(Qt.ItemDataRole.UserRole + 2, False)
        it_name.setData(Qt.ItemDataRole.UserRole + 3, existing_stat)
        tip_parts: list[str] = []
        if existing_stat == "owned":
            tip_parts.append("Już w Twojej Kolekcji")
            it_name.setForeground(QColor(self._palette.text_muted))
        elif existing_stat == "wishlist":
            tip_parts.append("Już na Twojej Liście Życzeń")
            it_name.setForeground(QColor(self._palette.warning))
        elif existing_stat == "shop":
            tip_parts.append("Już na jednej z list Sklepów")
            it_name.setForeground(QColor(self._palette.accent))
        if result.description:
            tip_parts.append(result.description[:280])
        if tip_parts:
            it_name.setToolTip(plain_tooltip("\n".join(tip_parts)))

        rating_val = float(result.fragrantica_rating or 0.0)
        rating_txt = f"{rating_val:.2f} ★ ({result.fragrantica_votes:,})".replace(",", " ")
        it_rating = _NumericTableItem(rating_txt)
        it_rating.setData(Qt.ItemDataRole.UserRole, rating_val)
        it_rating.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        dna_pct = self._compute_dna_match_pct(result.accords)
        it_dna = _NumericTableItem(f"{dna_pct}%" if dna_pct is not None else "—")
        it_dna.setData(Qt.ItemDataRole.UserRole, dna_pct if dna_pct is not None else -1)
        it_dna.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if dna_pct is not None and dna_pct >= 70:
            it_dna.setForeground(QColor(self._palette.success))

        it_gender = QTableWidgetItem(result.gender_label or "—")
        it_gender.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        if result.matching_decants:
            shown = result.matching_decants[:3]
            decant_parts = [f"{v.volume_ml:g} ml: {v.price_pln:.2f} zł" for v in shown]
            if len(result.matching_decants) > 3:
                decant_parts.append(f"(+{len(result.matching_decants) - 3})")
            decants_txt = " · ".join(decant_parts)
            cheapest = min(result.matching_decants, key=lambda v: v.price_pln)
            cheapest_val = cheapest.price_pln
            cheapest_txt = f"{cheapest.price_pln:.2f} zł ({cheapest.volume_ml:g} ml)"
        else:
            decants_txt = "—"
            cheapest_val = float("inf")
            cheapest_txt = "—"

        it_decants = QTableWidgetItem(decants_txt)
        it_cheapest = _NumericTableItem(cheapest_txt)
        it_cheapest.setData(Qt.ItemDataRole.UserRole, cheapest_val)
        it_cheapest.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        if result.best_bottle is not None:
            b = result.best_bottle
            bottle_txt = f"{b.volume_ml:g} ml: {b.price_pln:.0f} zł ({b.per_100ml:.0f} zł/100ml)"
            bottle_val = b.per_100ml
        else:
            bottle_txt = "—"
            bottle_val = float("inf")
        it_bottle = _NumericTableItem(bottle_txt)
        it_bottle.setData(Qt.ItemDataRole.UserRole, bottle_val)
        it_bottle.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        accords_txt = ", ".join(result.accords[:4]) if result.accords else "—"
        it_accords = QTableWidgetItem(accords_txt)

        for col, item in enumerate((it_name, it_rating, it_dna, it_gender, it_decants, it_cheapest, it_bottle, it_accords)):
            self._table.setItem(row, col, item)

        self._style_row(row, rating_val)
        self._apply_results_filter_to_row(row)
        if was_sorting and not streaming:
            self._table.setSortingEnabled(True)
        if not streaming:
            self._update_action_buttons()

    def _style_row(self, row: int, rating_val: float) -> None:
        it_rating = self._table.item(row, 1)
        if it_rating is not None and rating_val >= 4.25:
            it_rating.setForeground(QColor(self._palette.success))

    def _refresh_row_colors(self) -> None:
        for row in range(self._table.rowCount()):
            it_name = self._table.item(row, 0)
            if it_name is not None:
                ex_stat = str(it_name.data(Qt.ItemDataRole.UserRole + 3) or "")
                if ex_stat == "owned":
                    it_name.setForeground(QColor(self._palette.text_muted))
                elif ex_stat == "wishlist":
                    it_name.setForeground(QColor(self._palette.warning))
                elif ex_stat == "shop":
                    it_name.setForeground(QColor(self._palette.accent))
                else:
                    it_name.setForeground(QColor(self._palette.text))
            it_rating = self._table.item(row, 1)
            if it_rating is not None:
                val = it_rating.data(Qt.ItemDataRole.UserRole)
                if isinstance(val, (int, float)) and val >= 4.25:
                    it_rating.setForeground(QColor(self._palette.success))
                else:
                    it_rating.setForeground(QColor(self._palette.text))
            it_dna = self._table.item(row, 2)
            if it_dna is not None:
                dval = it_dna.data(Qt.ItemDataRole.UserRole)
                if isinstance(dval, (int, float)) and dval >= 70:
                    it_dna.setForeground(QColor(self._palette.success))
                else:
                    it_dna.setForeground(QColor(self._palette.text))

    def _selected_results(self) -> list[DiscoveryResult]:
        rows = sorted({idx.row() for idx in self._table.selectionModel().selectedRows()})
        out: list[DiscoveryResult] = []
        for r in rows:
            if self._table.isRowHidden(r):
                continue
            it = self._table.item(r, 0)
            if it is None:
                continue
            res_idx = it.data(Qt.ItemDataRole.UserRole)
            if isinstance(res_idx, int) and 0 <= res_idx < len(self._results):
                out.append(self._results[res_idx])
        return out

    @staticmethod
    def _result_dedupe_key(r: DiscoveryResult) -> str:
        return (r.fragrantica_url or r.perfumehub_url or r.display_name).strip().casefold()

    def _visible_row_count(self) -> int:
        return sum(1 for r in range(self._table.rowCount()) if not self._table.isRowHidden(r))

    def _has_active_post_filters(self) -> bool:
        return bool(
            (hasattr(self, "_results_search_edit") and self._results_search_edit.text().strip())
            or (hasattr(self, "_post_min_dna_spin") and self._post_min_dna_spin.value() > 0)
            or (hasattr(self, "_post_min_rating_spin") and self._post_min_rating_spin.value() > 0)
            or (hasattr(self, "_post_max_p100_spin") and self._post_max_p100_spin.value() > 0)
            or (hasattr(self, "_post_hide_added_cb") and self._post_hide_added_cb.isChecked())
        )

    def _apply_results_filter_to_row(self, row: int) -> None:
        raw_q = self._results_search_edit.text().strip() if hasattr(self, "_results_search_edit") else ""
        inc, exc = parse_search_query(raw_q)
        min_dna = int(self._post_min_dna_spin.value()) if hasattr(self, "_post_min_dna_spin") else 0
        min_rat = float(self._post_min_rating_spin.value()) if hasattr(self, "_post_min_rating_spin") else 0.0
        max_p100 = float(self._post_max_p100_spin.value()) if hasattr(self, "_post_max_p100_spin") else 0.0
        hide_added = bool(self._post_hide_added_cb.isChecked()) if hasattr(self, "_post_hide_added_cb") else False
        it0 = self._table.item(row, 0)
        res_idx = it0.data(Qt.ItemDataRole.UserRole) if it0 is not None else None
        r = self._results[res_idx] if isinstance(res_idx, int) and 0 <= res_idx < len(self._results) else None
        hide = False
        if inc or exc:
            name_txt = it0.text() if it0 else ""
            gender_txt = self._table.item(row, 3).text() if self._table.item(row, 3) else ""
            acc_txt = self._table.item(row, 7).text() if self._table.item(row, 7) else ""
            hay = normalize_search_text(f"{name_txt} {gender_txt} {acc_txt}")
            if any(tok not in hay for tok in inc) or any(tok in hay for tok in exc):
                hide = True
        if not hide and r is not None:
            if min_dna > 0:
                dna_it = self._table.item(row, 2)
                dna_val = dna_it.data(Qt.ItemDataRole.UserRole) if dna_it is not None else None
                if not isinstance(dna_val, (int, float)) or float(dna_val) < min_dna:
                    hide = True
            if not hide and min_rat > 0 and (r.fragrantica_rating or 0.0) < min_rat:
                hide = True
            if not hide and max_p100 > 0:
                p100 = r.best_bottle.per_100ml if r.best_bottle is not None else None
                if p100 is None or p100 > max_p100 + 1e-6:
                    hide = True
            if not hide and hide_added and self._result_dedupe_key(r) in self._added_result_keys:
                hide = True
        self._table.setRowHidden(row, hide)

    def _apply_results_filter(self) -> None:
        for row in range(self._table.rowCount()):
            self._apply_results_filter_to_row(row)
        self._update_action_buttons()

    def _results_for_export(self) -> list[DiscoveryResult]:
        sel = self._selected_results()
        if sel:
            return sel
        out: list[DiscoveryResult] = []
        for row in range(self._table.rowCount()):
            if self._table.isRowHidden(row):
                continue
            it = self._table.item(row, 0)
            res_idx = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
            if isinstance(res_idx, int) and 0 <= res_idx < len(self._results):
                out.append(self._results[res_idx])
        return out

    def _copy_visible_results(self) -> None:
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        lines: list[str] = []
        for r in self._results_for_export():
            parts = [f"{len(lines) + 1}. {r.display_name}"]
            if r.fragrantica_rating:
                parts.append(f"★ {r.fragrantica_rating:.2f} ({r.fragrantica_votes})")
            if r.matching_decants:
                ch = min(r.matching_decants, key=lambda v: v.price_pln)
                parts.append(f"odlewka od {ch.price_pln:.2f} zł/{ch.volume_ml:g}ml")
            if r.best_bottle is not None:
                parts.append(f"flakon {r.best_bottle.per_100ml:.0f} zł/100ml")
            if r.accords:
                parts.append(", ".join(r.accords[:3]))
            url = r.perfumehub_url or r.fragrantica_url
            if url:
                parts.append(url)
            lines.append(" · ".join(parts))
        if lines:
            copy_text_with_button_feedback(
                self._btn_copy_results,
                "\n".join(lines),
                feedback_text=f"✓ Skopiowano ({len(lines)})",
                reset_text="📋 Kopiuj wyniki",
            )

    def _export_results_csv(self) -> None:
        import csv  # noqa: PLC0415

        from PySide6.QtWidgets import QFileDialog  # noqa: PLC0415

        from src.exporter import _sanitize_csv_cell  # noqa: PLC0415

        rows_data = self._results_for_export()
        if not rows_data:
            return
        path, _flt = QFileDialog.getSaveFileName(self, "Eksportuj wyniki Odkrywcy", "odkrywca_wyniki.csv", "CSV (*.csv)")
        if not path:
            return
        if Path(path).suffix.lower() != ".csv":
            path = f"{path}.csv"
        try:
            with Path(path).open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh, delimiter=";")
                writer.writerow(
                    ["Nazwa", "Ocena Fragrantica", "Głosy", "DNA %", "Płeć", "Odlewki", "Najtańsza odlewka (zł)", "Flakon zł/100ml", "Akordy", "Fragrantica", "PerfumeHub"]
                )
                for r in rows_data:
                    ch = min(r.matching_decants, key=lambda v: v.price_pln) if r.matching_decants else None
                    dna_p = self._compute_dna_match_pct(r.accords)
                    dec_list = " · ".join(f"{v.volume_ml:g}ml: {v.price_pln:.2f} zł" for v in r.matching_decants)
                    writer.writerow([
                        _sanitize_csv_cell(r.display_name),
                        f"{r.fragrantica_rating:.2f}" if r.fragrantica_rating else "",
                        str(r.fragrantica_votes or ""),
                        f"{dna_p}%" if dna_p is not None else "",
                        _sanitize_csv_cell(r.gender_label or ""),
                        _sanitize_csv_cell(dec_list),
                        f"{ch.price_pln:.2f}" if ch is not None else "",
                        f"{r.best_bottle.per_100ml:.2f}" if r.best_bottle is not None else "",
                        _sanitize_csv_cell(", ".join(r.accords)),
                        _sanitize_csv_cell(r.fragrantica_url or ""),
                        _sanitize_csv_cell(r.perfumehub_url or ""),
                    ])
            self.toastRequested.emit(f"✓ Wyeksportowano {len(rows_data)} wyników do {Path(path).name}")
        except OSError as exc:
            self.toastRequested.emit(f"⚠ Błąd zapisu CSV: {exc}")

    def _on_compare_selected(self) -> None:
        from src.discovery import build_perfume_from_discovery  # noqa: PLC0415

        selected = self._selected_results()
        if not (2 <= len(selected) <= 4):
            return
        perfumes = [build_perfume_from_discovery(r, "wishlist") for r in selected]
        self.compareItemsRequested.emit(perfumes)

    def _update_action_buttons(self) -> None:
        selected = self._selected_results()
        has_sel = bool(selected)
        n_sel = len(selected)
        n_vis = self._visible_row_count()
        n_tot = self._table.rowCount()
        self._btn_add_wishlist.setEnabled(has_sel)
        self._btn_add_owned.setEnabled(has_sel)
        self._btn_add_shop.setEnabled(has_sel)
        self._btn_add_wishlist.setText(
            f"✨ Dodaj zaznaczone do Listy Życzeń ({n_sel})" if n_sel else "✨ Dodaj zaznaczone do Listy Życzeń"
        )
        self._btn_add_owned.setText(
            f"🏆 Dodaj zaznaczone do Kolekcji ({n_sel})" if n_sel else "🏆 Dodaj zaznaczone do Kolekcji"
        )
        self._btn_add_shop.setText(f"🏪 Dodaj do Sklepu ({n_sel})" if n_sel else "🏪 Dodaj do Sklepu")
        if hasattr(self, "_btn_compare"):
            self._btn_compare.setEnabled(2 <= n_sel <= 4)
        self._btn_copy_results.setEnabled(n_vis > 0)
        if hasattr(self, "_btn_export_csv"):
            exp_cnt = n_sel if n_sel else n_vis
            self._btn_export_csv.setText(f"💾 Eksportuj CSV ({exp_cnt})" if exp_cnt else "💾 Eksportuj CSV")
            self._btn_export_csv.setEnabled(exp_cnt > 0)
        if hasattr(self, "_btn_clear_post_filters"):
            self._btn_clear_post_filters.setVisible(self._has_active_post_filters())
        if hasattr(self, "_btn_select_visible"):
            self._btn_select_visible.setEnabled(n_vis > 0)
        if hasattr(self, "_empty_lbl"):
            if n_tot > 0 and n_vis == 0:
                self._empty_lbl.setText("Brak wyników pasujących do aktywnych filtrów końcowych.")
                self._empty_lbl.show()
            elif n_tot > 0:
                self._empty_lbl.hide()
        if n_tot > 0:
            self._status_label.setToolTip(f"Widoczne: {n_vis} / {n_tot}")
            if n_vis != n_tot:
                self._stats_label.setText(f"Widoczne: {n_vis} / {n_tot}")
            elif getattr(self, "_last_progress_summary", ""):
                self._stats_label.setText(self._last_progress_summary)
        self._btn_open_frag.setEnabled(any(bool(r.fragrantica_url) for r in selected))
        self._btn_open_ph.setEnabled(any(bool(r.perfumehub_url) for r in selected))

    def refresh_existing_badges(self) -> None:
        """Odświeża oznaczenia [Masz]/[Życzenia]/[Sklep], kolory, tooltipy oraz blokady ponownego dodania."""
        from PySide6.QtGui import QBrush  # noqa: PLC0415

        was_sorting = self._table.isSortingEnabled()
        if was_sorting:
            self._table.setSortingEnabled(False)
        try:
            for row in range(self._table.rowCount()):
                it = self._table.item(row, 0)
                res_idx = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
                if it is None or not isinstance(res_idx, int) or not (0 <= res_idx < len(self._results)):
                    continue
                result = self._results[res_idx]
                key = self._result_dedupe_key(result)
                existing_stat = self._existing_status(result.display_name, result.fragrantica_url)

                # Odblokuj ponowne dodanie, jeśli pozycja została usunięta lub przeniesiona poza daną listę
                for lt_check in ("owned", "wishlist"):
                    bucket = self._added_keys_by_list.get(lt_check)
                    if bucket and key in bucket and existing_stat != lt_check:
                        bucket.discard(key)
                if not getattr(self, "_allow_multi_shop_readd", False):
                    shop_bucket = self._added_keys_by_list.get("shop")
                    if shop_bucket and key in shop_bucket and existing_stat != "shop":
                        shop_bucket.discard(key)

                name_txt = result.display_name
                if result.release_year:
                    name_txt = f"{name_txt} ({result.release_year})"
                if existing_stat == "owned":
                    name_txt = f"[Masz] {name_txt}"
                elif existing_stat == "wishlist":
                    name_txt = f"[Życzenia] {name_txt}"
                elif existing_stat == "shop":
                    name_txt = f"[Sklep] {name_txt}"

                tip_parts: list[str] = []
                if existing_stat == "owned":
                    tip_parts.append("Już w Twojej Kolekcji")
                    it.setForeground(QColor(self._palette.text_muted))
                elif existing_stat == "wishlist":
                    tip_parts.append("Już na Twojej Liście Życzeń")
                    it.setForeground(QColor(self._palette.warning))
                elif existing_stat == "shop":
                    tip_parts.append("Już na jednej z list Sklepów")
                    it.setForeground(QColor(self._palette.accent))
                else:
                    it.setForeground(QBrush())
                if result.description:
                    tip_parts.append(result.description[:280])
                it.setToolTip(plain_tooltip("\n".join(tip_parts)))
                it.setData(Qt.ItemDataRole.UserRole + 3, existing_stat)
                it.setData(Qt.ItemDataRole.UserRole + 2, False)
                it.setText(name_txt)
        finally:
            if was_sorting:
                self._table.setSortingEnabled(True)
        session_shop = getattr(self, "_session_shop_added_keys", set())
        self._added_result_keys = (
            set().union(*self._added_keys_by_list.values(), session_shop)
            if (self._added_keys_by_list or session_shop)
            else set()
        )
        self._sync_added_checkmarks()
        if hasattr(self, "_apply_results_filter"):
            self._apply_results_filter()

    def _emit_add_selected(self, list_type: str) -> None:
        selected = self._selected_results()
        if list_type == "shop" and getattr(self, "_allow_multi_shop_readd", False):
            # W MainWindow z SaveToShopTargetDialog ten sam wynik można dodać do różnych sklepów.
            fresh = list(selected)
            if not hasattr(self, "_session_shop_added_keys"):
                self._session_shop_added_keys: set[str] = set()
            for r in fresh:
                k = self._result_dedupe_key(r)
                self._session_shop_added_keys.add(k)
                self._added_result_keys.add(k)
        else:
            bucket = self._added_keys_by_list.setdefault(list_type, set())
            fresh = [r for r in selected if self._result_dedupe_key(r) not in bucket]
            if not fresh:
                if selected:
                    self.toastRequested.emit("Zaznaczone pozycje zostały już dodane do tej listy w tej sesji Odkrywcy.")
                return
            for r in fresh:
                key = self._result_dedupe_key(r)
                bucket.add(key)
                self._added_result_keys.add(key)
        self.addResultsRequested.emit(fresh, list_type)
        self._sync_added_checkmarks()

    def _open_selected_fragrantica(self) -> None:
        for r in self._selected_results()[:5]:
            if r.fragrantica_url:
                open_external_url(r.fragrantica_url)

    def _open_selected_perfumehub(self) -> None:
        for r in self._selected_results()[:5]:
            if r.perfumehub_url:
                open_external_url(r.perfumehub_url)

    def _on_row_double_clicked(self) -> None:
        selected = self._selected_results()
        if not selected:
            return
        r = selected[0]
        if r.perfumehub_url:
            open_external_url(r.perfumehub_url)
        elif r.fragrantica_url:
            open_external_url(r.fragrantica_url)

    def _show_table_context_menu(self, pos: QPoint) -> None:
        selected = self._selected_results()
        if not selected:
            return
        menu = QMenu(self)
        act_wish = menu.addAction(f"✨ Dodaj do Listy Życzeń ({len(selected)})")
        act_own = menu.addAction(f"🏆 Dodaj do Kolekcji ({len(selected)})")
        act_shop = menu.addAction(f"🏪 Dodaj do Sklepu ({len(selected)})")
        menu.addSeparator()
        act_frag = menu.addAction("🌐 Otwórz na Fragrantica.pl")
        act_frag.setEnabled(any(bool(r.fragrantica_url) for r in selected))
        act_ph = menu.addAction("🛒 Otwórz odlewkę na PerfumeHub.pl")
        act_ph.setEnabled(any(bool(r.perfumehub_url) for r in selected))
        act_cmp_closest = menu.addAction("⚖️ Porównaj z najbliższym w Mojej Kolekcji")
        act_cmp_closest.setEnabled(
            self._get_owned is not None and bool(self._get_owned()) and bool(selected[0].accords)
        )
        act_info = menu.addAction("🔎 Szczegóły pozycji...")

        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == act_wish:
            self._emit_add_selected("wishlist")
        elif chosen == act_own:
            self._emit_add_selected("owned")
        elif chosen == act_shop:
            self._emit_add_selected("shop")
        elif chosen == act_frag:
            self._open_selected_fragrantica()
        elif chosen == act_ph:
            self._open_selected_perfumehub()
        elif chosen == act_cmp_closest:
            self._compare_with_closest_owned(selected[0])
        elif chosen == act_info:
            r = selected[0]
            rating_info = f"{r.fragrantica_rating:.2f} ★" if r.fragrantica_rating is not None else "—"
            lines = [
                f"Nazwa: {r.display_name}",
                f"Rok: {r.release_year or '—'} · Płeć: {r.gender_label or '—'}",
                f"Ocena: {rating_info} ({r.fragrantica_votes} głosów)",
            ]
            if r.accords:
                lines.append("Akordy: " + ", ".join(r.accords[:8]))
            if r.matching_decants:
                lines.append(
                    "Odlewki: " + " · ".join(f"{v.volume_ml:g}ml {v.price_pln:.2f} zł" for v in r.matching_decants[:6])
                )
            if r.best_bottle is not None:
                lines.append(
                    f"Najlepszy flakon: {r.best_bottle.volume_ml:g}ml za {r.best_bottle.price_pln:.0f} zł "
                    f"({r.best_bottle.per_100ml:.0f} zł/100ml)"
                )
            if r.description:
                lines.append("\n" + r.description[:600])
            show_plain_message(self, r.display_name, "\n".join(lines))

    def _compare_with_closest_owned(self, result: DiscoveryResult) -> None:
        if self._get_owned is None:
            return
        owned = self._get_owned()
        if not owned:
            return
        from src.models import Accord, Perfume, PerfumeNotes  # noqa: PLC0415
        from src.profile_compare import compute_pairwise_similarity  # noqa: PLC0415
        from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

        rf = result.raw_fragrantica or {}
        notes_raw = rf.get("notes")
        notes_obj = PerfumeNotes.from_dict(notes_raw) if isinstance(notes_raw, dict) else PerfumeNotes()
        cand = Perfume(
            name=result.display_name,
            brand=result.brand,
            list_type="shop" if result.perfumehub_url else "wishlist",
            release_year=result.release_year,
            perfumer=str(rf.get("perfumer") or ""),
            family=str(rf.get("family") or ""),
            subfamily=str(rf.get("subfamily") or ""),
            fragrantica_url=result.fragrantica_url,
            perfumehub_url=result.perfumehub_url,
            accords=[Accord(name=a, percentage=max(20.0, 100.0 - i * 12.0)) for i, a in enumerate(result.accords[:8])],
            notes=notes_obj,
        )
        best = max(owned, key=lambda op: compute_pairwise_similarity(cand, op)[0])
        dlg = ComparePerfumesDialog([cand, best], palette=self._palette, parent=self)
        dlg.exec()
