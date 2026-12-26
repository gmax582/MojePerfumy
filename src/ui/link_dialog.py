"""Dialog zarządzania linkami Fragrantica i Parfumo z bezpieczną wyszukiwarką kandydatów."""

from __future__ import annotations

import contextlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlencode

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.enrichment import CandidateLink, classify_supported_url, open_external_url
from src.models import Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message
from src.ui.workers import CandidateSearchThread

# Trzyma referencje do odpiętych wątków wyszukiwania aż do ich naturalnego zakończenia (zero crashy QThread!)
_DETACHED_SEARCH_THREADS: set[CandidateSearchThread] = set()


def _release_detached_thread(thread: CandidateSearchThread) -> None:
    """Zwalnia odpięty wątek wyszukiwania po jego zakończeniu bez przetrzymywania referencji do QDialog."""
    _DETACHED_SEARCH_THREADS.discard(thread)
    thread.deleteLater()


def cleanup_detached_search_threads(timeout_ms: int = 1500) -> None:
    """Anuluje i domyka wszystkie odpięte wątki wyszukiwania kandydatów ze wspólnym budżetem czasu."""
    threads = list(_DETACHED_SEARCH_THREADS)
    for thread in threads:
        thread.cancel()
    deadline = time.monotonic() + max(0.05, timeout_ms / 1000.0)
    for thread in threads:
        if thread.isRunning():
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            if remaining_ms > 0:
                thread.wait(remaining_ms)
        if not thread.isRunning():
            _DETACHED_SEARCH_THREADS.discard(thread)
            thread.deleteLater()


@dataclass
class LinksDialogResult:
    fragrantica_url: str
    parfumo_url: str
    fragrantica_changed: bool
    parfumo_changed: bool
    fragrantica_cleared: bool
    parfumo_cleared: bool
    force_refresh: bool = False
    perfumehub_url: str = ""
    perfumehub_changed: bool = False
    perfumehub_cleared: bool = False
    fragrantica_en_url: str = ""
    fragrantica_en_changed: bool = False
    fragrantica_en_cleared: bool = False
    scento_url: str = ""
    scento_changed: bool = False
    scento_cleared: bool = False
    skip_fetch: bool = False


class ManageLinksDialog(QDialog):
    """Pozwala edytować/czyścić linki Fragrantica, Parfumo i PerfumeHub oraz wybrać kandydata z wyszukiwarki."""

    def __init__(
        self,
        perfume: Perfume,
        parent: QWidget | None = None,
        *,
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
        breaker=None,
        limiter=None,
    ) -> None:
        super().__init__(parent)
        self._perfume = perfume
        self._catalog_cache = catalog_cache
        self._breaker = breaker
        self._limiter = limiter
        self._orig_frag = self._normalize_orig(perfume.fragrantica_url, "fragrantica")
        self._orig_frag_en = self._normalize_orig(perfume.fragrantica_en_url, "fragrantica")
        self._orig_parfumo = self._normalize_orig(perfume.parfumo_url, "parfumo")
        self._orig_perfumehub = self._normalize_orig(perfume.perfumehub_url, "perfumehub")
        self._orig_scento = self._normalize_orig(perfume.scento_url, "scento")
        self._search_thread: CandidateSearchThread | None = None
        self._active_search_source: str = "fragrantica"
        self._url_row_ctrls: list[tuple[QLineEdit, QPushButton, QPushButton]] = []
        self._url_undo_stack: list[list[tuple[QLineEdit, str]]] = []
        self.result_data: LinksDialogResult | None = None

        self.setWindowTitle(f"Zarządzaj linkami — {perfume.display_title}")
        self.resize(740, 650)
        self._build_ui()
        from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415

        undo_sc = QShortcut(QKeySequence.StandardKey.Undo, self)
        undo_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        undo_sc.activated.connect(self._on_undo_url_shortcut)

    def _on_undo_url_shortcut(self) -> None:
        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit) and not fw.isReadOnly() and fw.isUndoAvailable():
            return
        self._on_revert_picked_url()

    def _make_url_row(
        self,
        parent_layout: QVBoxLayout,
        *,
        label: str,
        initial_value: str,
        placeholder: str,
        source_key: str,
        open_tooltip: str,
        search_label: str,
        search_tooltip: str,
        on_search: object,
        clear_tooltip: str,
    ) -> tuple[QLineEdit, QPushButton]:
        lbl = QLabel(label)
        lbl.setProperty("muted", True)
        row = QHBoxLayout()
        edit = QLineEdit(initial_value)
        edit.setPlaceholderText(placeholder)
        edit.returnPressed.connect(self._on_accept)
        edit.textChanged.connect(self._validate_inputs_live)
        btn_copy = QPushButton("📋")
        btn_copy.setProperty("variant", "icon")
        btn_copy.setAutoDefault(False)
        btn_copy.setFixedWidth(32)
        btn_copy.setToolTip("Kopiuj link do schowka")
        btn_copy.clicked.connect(
            lambda _=False, e=edit, b=btn_copy: e.text().strip()
            and copy_text_with_button_feedback(b, e.text().strip(), feedback_text="✓", reset_text="📋")
        )
        btn_open = QPushButton("↗")
        btn_open.setProperty("variant", "icon")
        btn_open.setAutoDefault(False)
        btn_open.setFixedWidth(34)
        btn_open.setToolTip(open_tooltip)
        btn_open.clicked.connect(lambda: self._open_current_url(edit, source_key))
        btn_find = QPushButton(search_label)
        btn_find.setAutoDefault(False)
        btn_find.setFixedWidth(158)
        btn_find.setToolTip(search_tooltip)
        btn_find.clicked.connect(on_search)
        btn_clr = QPushButton("✕")
        btn_clr.setProperty("variant", "icon")
        btn_clr.setAutoDefault(False)
        btn_clr.setToolTip(clear_tooltip)
        btn_clr.setFixedWidth(34)
        def _clear_with_undo(_checked: bool = False, ed: QLineEdit = edit) -> None:
            prev = ed.text()
            if prev:
                self._url_undo_stack.append([(ed, prev)])
                self._update_revert_url_button()
                ed.clear()

        btn_clr.clicked.connect(_clear_with_undo)
        row.addWidget(edit, 1)
        row.addWidget(btn_copy)
        row.addWidget(btn_open)
        row.addWidget(btn_find)
        row.addWidget(btn_clr)
        self._url_row_ctrls.append((edit, btn_copy, btn_clr))
        parent_layout.addWidget(lbl)
        parent_layout.addLayout(row)
        return edit, btn_open

    @staticmethod
    def _normalize_orig(raw: str, expected_src: str) -> str:
        raw = (raw or "").strip()
        if not raw:
            return ""
        src, norm = classify_supported_url(raw)
        return norm if src == expected_src else raw

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = set_plain_text_format(QLabel(f"Linki dla: {self._perfume.display_title}"))
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        # === SEKCJA 1: RĘCZNE POLA LINKÓW ===
        links_card = QFrame()
        links_card.setProperty("card", "true")
        lc = QVBoxLayout(links_card)
        lc.setContentsMargins(14, 12, 14, 12)
        lc.setSpacing(10)

        top_links_row = QHBoxLayout()
        top_links_hdr = QLabel("Bezpośrednie linki portali")
        top_links_hdr.setProperty("cardHeader", True)
        self._btn_smart_paste = QPushButton("📋 Wklej ze schowka")
        self._btn_smart_paste.setAutoDefault(False)
        self._btn_smart_paste.setToolTip(
            "Automatycznie rozpoznaje link Fragrantica, Parfumo lub PerfumeHub ze schowka i wstawia go we właściwe pole"
        )
        self._btn_smart_paste.clicked.connect(self._on_smart_paste)
        top_links_row.addWidget(top_links_hdr)
        top_links_row.addStretch()
        top_links_row.addWidget(self._btn_smart_paste)
        lc.addLayout(top_links_row)

        self._frag_edit, self._btn_open_frag = self._make_url_row(
            lc,
            label="Link Fragrantica.pl (główny):",
            initial_value=self._orig_frag,
            placeholder="https://www.fragrantica.pl/perfumy/...",
            source_key="fragrantica",
            open_tooltip="Otwórz wpisany link Fragrantica w przeglądarce",
            search_label="🔍 Szukaj Fragrantica",
            search_tooltip="Otwiera wyszukiwarkę Fragrantica.pl w przeglądarce, aby łatwo skopiować link",
            on_search=self._open_fragrantica_browser_search,
            clear_tooltip="Wyczyść link Fragrantica.pl",
        )
        self._frag_en_edit, self._btn_open_frag_en = self._make_url_row(
            lc,
            label="Link Fragrantica.com (EN, opcjonalny):",
            initial_value=self._orig_frag_en,
            placeholder="https://www.fragrantica.com/perfume/...",
            source_key="fragrantica",
            open_tooltip="Otwórz wpisany link Fragrantica.com w przeglądarce",
            search_label="🌐 Szukaj .com",
            search_tooltip="Otwiera wyszukiwarkę Fragrantica.com w przeglądarce",
            on_search=self._open_fragrantica_en_browser_search,
            clear_tooltip="Wyczyść link Fragrantica.com",
        )
        self._parfumo_edit, self._btn_open_parf = self._make_url_row(
            lc,
            label="Link Parfumo (.com, .net lub .de):",
            initial_value=self._orig_parfumo,
            placeholder="https://www.parfumo.com/Perfumes/...",
            source_key="parfumo",
            open_tooltip="Otwórz wpisany link Parfumo w przeglądarce",
            search_label="🔍 Szukaj Parfumo",
            search_tooltip="Otwiera wyszukiwarkę Parfumo w przeglądarce, aby łatwo skopiować link",
            on_search=self._open_parfumo_browser_search,
            clear_tooltip="Wyczyść link Parfumo",
        )
        self._perfumehub_edit, self._btn_open_ph = self._make_url_row(
            lc,
            label="Link PerfumeHub.pl (ceny i przelicznik za 100 ml):",
            initial_value=self._orig_perfumehub,
            placeholder="https://perfumehub.pl/...",
            source_key="perfumehub",
            open_tooltip="Otwórz wpisany link PerfumeHub w przeglądarce",
            search_label="🔍 Szukaj PerfumeHub",
            search_tooltip="Otwiera wyszukiwarkę PerfumeHub.pl w przeglądarce, aby łatwo skopiować link",
            on_search=self._open_perfumehub_browser_search,
            clear_tooltip="Wyczyść link PerfumeHub",
        )
        self._scento_edit, self._btn_open_scento = self._make_url_row(
            lc,
            label="Link Scento (opcjonalny):",
            initial_value=self._orig_scento,
            placeholder="https://scento.pl/... lub https://api.scento...",
            source_key="scento",
            open_tooltip="Otwórz wpisany link Scento w przeglądarce",
            search_label="↗ Otwórz Scento",
            search_tooltip="Otwiera wpisany link Scento w przeglądarce",
            on_search=lambda: self._open_current_url(self._scento_edit, "scento"),
            clear_tooltip="Wyczyść link Scento",
        )

        val_row = QHBoxLayout()
        val_row.setContentsMargins(0, 0, 0, 0)
        val_row.setSpacing(8)
        self._validation_lbl = set_plain_text_format(QLabel(""))
        self._validation_lbl.setWordWrap(True)
        self._validation_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._validation_lbl.hide()
        self._btn_swap_pl_com = QPushButton("⇄ Zamień .pl / .com")
        self._btn_swap_pl_com.setAutoDefault(False)
        self._btn_swap_pl_com.setToolTip("Zamienia miejscami adresy w polach Fragrantica.pl i Fragrantica.com")
        self._btn_swap_pl_com.clicked.connect(self._on_swap_pl_com)
        self._btn_swap_pl_com.hide()
        val_row.addWidget(self._validation_lbl, 1)
        val_row.addWidget(self._btn_swap_pl_com)
        lc.addLayout(val_row)

        root.addWidget(links_card)

        # === SEKCJA 2: WYSZUKIWARKA KANDYDATÓW FRAGRANTICA ===
        search_card = QFrame()
        search_card.setProperty("card", "true")
        sc = QVBoxLayout(search_card)
        sc.setContentsMargins(14, 12, 14, 12)
        sc.setSpacing(8)

        s_hdr = QLabel("Wyszukaj i wybierz kandydata w aplikacji")
        s_hdr.setProperty("cardHeader", True)
        sc.addWidget(s_hdr)

        s_row = QHBoxLayout()
        self._search_source_combo = QComboBox()
        self._search_source_combo.addItem("Fragrantica", "fragrantica")
        self._search_source_combo.addItem("Parfumo", "parfumo")
        self._search_source_combo.addItem("PerfumeHub", "perfumehub")
        self._search_source_combo.setFixedWidth(120)
        default_src = "fragrantica"
        if self._orig_frag:
            if not self._orig_parfumo:
                default_src = "parfumo"
            elif not self._orig_perfumehub:
                default_src = "perfumehub"
        def_idx = self._search_source_combo.findData(default_src)
        if def_idx > 0:
            self._search_source_combo.setCurrentIndex(def_idx)
            self._active_search_source = default_src
        self._search_source_combo.currentIndexChanged.connect(self._on_search_source_changed)
        self._query_edit = QLineEdit(self._perfume.display_title)
        self._query_edit.setPlaceholderText("Wpisz markę i nazwę zapachu...")
        self._query_edit.returnPressed.connect(self._start_candidate_search)
        self._btn_search = QPushButton("🔍 Szukaj")
        self._btn_search.setAutoDefault(False)
        self._btn_search.clicked.connect(self._start_candidate_search)
        self._btn_cancel_search = QPushButton("⏹ Anuluj")
        self._btn_cancel_search.setAutoDefault(False)
        self._btn_cancel_search.hide()
        self._btn_cancel_search.clicked.connect(self._cancel_candidate_search)
        s_row.addWidget(self._search_source_combo)
        s_row.addWidget(self._query_edit, 1)
        s_row.addWidget(self._btn_search)
        s_row.addWidget(self._btn_cancel_search)
        sc.addLayout(s_row)

        self._search_status = set_plain_text_format(
            QLabel("Wybierz portal i kliknij „Szukaj”, aby zobaczyć listę pasujących stron do wyboru.")
        )
        self._search_status.setProperty("muted", True)
        self._search_status.setStyleSheet("font-size: 11px; background: transparent;")
        sc.addWidget(self._search_status)

        self._cand_list = QListWidget()
        self._cand_list.setObjectName("CandidateList")
        self._cand_list.setMinimumHeight(140)
        self._cand_list.itemClicked.connect(self._on_candidate_picked)
        self._cand_list.itemActivated.connect(self._on_candidate_double_clicked)
        self._cand_list.currentItemChanged.connect(self._on_candidate_selection_changed)
        sc.addWidget(self._cand_list, 1)

        cand_actions = QHBoxLayout()
        self._btn_preview_cand = QPushButton("↗ Podgląd zaznaczonego w przeglądarce")
        self._btn_preview_cand.setAutoDefault(False)
        self._btn_preview_cand.setEnabled(False)
        self._btn_preview_cand.clicked.connect(self._on_preview_candidate)
        self._btn_revert_url = QPushButton("↩ Przywróć poprzedni link")
        self._btn_revert_url.setAutoDefault(False)
        self._btn_revert_url.setToolTip("Cofnij ostatnie nadpisanie pola linku wybranym kandydatem")
        self._btn_revert_url.hide()
        self._btn_revert_url.clicked.connect(self._on_revert_picked_url)
        cand_actions.addWidget(self._btn_preview_cand)
        cand_actions.addWidget(self._btn_revert_url)
        cand_actions.addStretch()
        sc.addLayout(cand_actions)

        root.addWidget(search_card, 1)

        # === PRZYCISKI OK / ANULUJ ===
        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self._btn_save_only = QPushButton("💾 Zapisz bez pobierania")
        self._btn_save_only.setAutoDefault(False)
        self._btn_save_only.setToolTip("Zapisuje zmienione linki lokalnie bez kolejkowania pobierania z sieci (np. offline / HTTP 429)")
        self._btn_save_only.clicked.connect(lambda: self._on_accept(skip_fetch=True))
        self._btn_save = QPushButton("💾 Zapisz i pobierz dane")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.setAutoDefault(False)
        self._btn_save.setDefault(False)
        self._btn_save.clicked.connect(lambda: self._on_accept(skip_fetch=False))
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_save_only)
        btns.addWidget(self._btn_save)
        root.addLayout(btns)
        self._validate_inputs_live()

    def _on_smart_paste(self) -> None:
        cb = QApplication.clipboard()
        raw = (cb.text() if cb is not None else "").strip()
        if not raw:
            self._show_validation_hint("Schowek jest pusty — skopiuj link Fragrantica, Parfumo lub PerfumeHub.", is_error=True)
            return
        found = extract_supported_urls_from_text(raw)
        if not found:
            src, norm = classify_supported_url(raw)
            if src == "fragrantica" and norm:
                found["fragrantica_en_url" if "fragrantica.com" in norm.lower() else "fragrantica_url"] = norm
            elif src == "parfumo" and norm:
                found["parfumo_url"] = norm
            elif src == "perfumehub" and norm:
                found["perfumehub_url"] = norm
            elif src == "scento" and norm:
                found["scento_url"] = norm
        pasted: list[str] = []
        undo_batch: list[tuple[QLineEdit, str]] = []
        mapping = (
            ("fragrantica_url", self._frag_edit, "Fragrantica.pl"),
            ("fragrantica_en_url", self._frag_en_edit, "Fragrantica.com"),
            ("parfumo_url", self._parfumo_edit, "Parfumo"),
            ("perfumehub_url", self._perfumehub_edit, "PerfumeHub"),
            ("scento_url", self._scento_edit, "Scento"),
        )
        for key, edit, label in mapping:
            if url := found.get(key):
                if edit.text() != url:
                    undo_batch.append((edit, edit.text()))
                    edit.setText(url)
                pasted.append(label)
        if undo_batch:
            self._url_undo_stack.append(undo_batch)
            self._update_revert_url_button()
        if pasted:
            if not (self._validation_lbl.isVisible() and self._validation_lbl.property("tone") == "danger"):
                self._show_validation_hint(f"✓ Wklejono rozpoznane linki: {', '.join(pasted)}.", is_error=False)
        else:
            self._show_validation_hint(
                "⚠️ Nie rozpoznano w schowku adresu z Fragrantica, Parfumo ani PerfumeHub.",
                is_error=True,
            )

    def _show_validation_hint(self, text: str, *, is_error: bool, tone: str | None = None) -> None:
        self._validation_lbl.setText(text)
        eff_tone = tone or ("danger" if is_error else "success")
        if self._validation_lbl.property("tone") != eff_tone:
            self._validation_lbl.setProperty("tone", eff_tone)
            self._validation_lbl.style().unpolish(self._validation_lbl)
            self._validation_lbl.style().polish(self._validation_lbl)
        self._validation_lbl.setVisible(bool(text))

    def _validate_inputs_live(self) -> None:
        for edit, btn_copy, btn_clr in self._url_row_ctrls:
            has_txt = bool(edit.text().strip())
            btn_copy.setEnabled(has_txt)
            btn_clr.setEnabled(has_txt)
        errors: list[str] = []
        warnings: list[str] = []
        checks = (
            (self._frag_edit, self._btn_open_frag, "fragrantica", "Fragrantica.pl"),
            (self._frag_en_edit, self._btn_open_frag_en, "fragrantica", "Fragrantica.com"),
            (self._parfumo_edit, self._btn_open_parf, "parfumo", "Parfumo (.com/.net/.de)"),
            (self._perfumehub_edit, self._btn_open_ph, "perfumehub", "PerfumeHub.pl"),
            (self._scento_edit, self._btn_open_scento, "scento", "Scento"),
        )
        for edit, btn_open, expected_src, label in checks:
            raw = edit.text().strip()
            if not raw:
                btn_open.setEnabled(False)
                continue
            src, _norm = classify_supported_url(raw)
            valid = src == expected_src
            if valid and (
                (edit is self._frag_edit and "fragrantica.com" in raw.lower())
                or (edit is self._frag_en_edit and "fragrantica.pl" in raw.lower())
            ):
                valid = False
            btn_open.setEnabled(valid)
            if not valid:
                errors.append(label)
        frag_pl_raw = self._frag_edit.text().strip().lower()
        frag_en_raw = self._frag_en_edit.text().strip().lower()
        if "fragrantica.com" in frag_pl_raw:
            warnings.append("w polu Fragrantica.pl znajduje się adres .com (użyj ⇄ Zamień .pl / .com)")
        if "fragrantica.pl" in frag_en_raw:
            warnings.append("w polu Fragrantica.com znajduje się adres .pl (użyj ⇄ Zamień .pl / .com)")
        if hasattr(self, "_btn_save_only"):
            self._btn_save_only.setEnabled(not errors)
        if hasattr(self, "_btn_save"):
            self._btn_save.setEnabled(not errors)
        if hasattr(self, "_btn_swap_pl_com"):
            self._btn_swap_pl_com.setVisible(bool(warnings))
        if errors:
            extra_warn = f"\nUwaga: {'; '.join(warnings)}." if warnings else ""
            self._show_validation_hint(
                f"⚠️ Niepoprawny adres w polu: {', '.join(errors)}.{extra_warn}",
                is_error=True,
            )
        elif warnings:
            self._show_validation_hint(
                "⚠️ Uwaga: " + "; ".join(warnings) + ".",
                is_error=False,
                tone="warning",
            )
        else:
            self._validation_lbl.hide()

    def _on_swap_pl_com(self) -> None:
        pl_txt = self._frag_edit.text()
        en_txt = self._frag_en_edit.text()
        if pl_txt == en_txt:
            return
        self._url_undo_stack.append([(self._frag_edit, pl_txt), (self._frag_en_edit, en_txt)])
        self._frag_edit.setText(en_txt)
        self._frag_en_edit.setText(pl_txt)
        self._update_revert_url_button()
        self._validate_inputs_live()

    def _update_revert_url_button(self) -> None:
        if not hasattr(self, "_btn_revert_url"):
            return
        depth = len(self._url_undo_stack)
        if depth > 0:
            self._btn_revert_url.setText(
                f"↩ Przywróć poprzedni link ({depth})" if depth > 1 else "↩ Przywróć poprzedni link"
            )
            self._btn_revert_url.show()
        else:
            self._btn_revert_url.hide()

    def _on_search_source_changed(self) -> None:
        if self._search_thread is not None:
            self._detach_active_search()
        self._btn_search.setEnabled(True)
        self._btn_cancel_search.hide()
        self._cand_list.clear()
        self._btn_preview_cand.setEnabled(False)
        source_lbl = self._search_source_combo.currentText()
        self._search_status.setText(f"Zmieniono portal na {source_lbl} — kliknij „Szukaj”, aby pobrać wyniki.")

    def _on_revert_picked_url(self) -> None:
        if not self._url_undo_stack:
            return
        batch = self._url_undo_stack.pop()
        for edit, prev_text in reversed(batch):
            edit.setText(prev_text)
        self._update_revert_url_button()

    @staticmethod
    def _open_current_url(edit: QLineEdit, expected_src: str) -> None:
        raw = edit.text().strip()
        if not raw:
            return
        src, norm = classify_supported_url(raw)
        if src == expected_src and norm:
            open_external_url(norm)

    def _open_fragrantica_browser_search(self) -> None:
        query = self._query_edit.text().strip() or self._perfume.display_title
        qs = urlencode({"query": query})
        open_external_url(f"https://www.fragrantica.pl/szukaj/?{qs}")

    def _open_fragrantica_en_browser_search(self) -> None:
        query = self._query_edit.text().strip() or self._perfume.display_title
        qs = urlencode({"query": query})
        open_external_url(f"https://www.fragrantica.com/search/?{qs}")

    def _open_parfumo_browser_search(self) -> None:
        query = self._query_edit.text().strip() or self._perfume.display_title
        qs = urlencode({"in": "1", "filter": query})
        open_external_url(f"https://www.parfumo.com/s_perfumes_x.php?{qs}")

    def _open_perfumehub_browser_search(self) -> None:
        query = self._query_edit.text().strip() or self._perfume.display_title
        qs = urlencode({"q": query})
        open_external_url(f"https://perfumehub.pl/search?{qs}")

    def _start_candidate_search(self) -> None:
        query = self._query_edit.text().strip()
        if not query:
            return
        if self._search_thread is not None and self._search_thread.isRunning():
            return
        source = str(self._search_source_combo.currentData() or "fragrantica")
        self._active_search_source = source
        source_lbl = self._search_source_combo.currentText()
        self._btn_search.setEnabled(False)
        self._btn_cancel_search.show()
        self._btn_preview_cand.setEnabled(False)
        self._cand_list.clear()
        self._search_status.setText(f"⏳ Szukam „{query}” w {source_lbl}...")
        parfumo_hint = self._parfumo_edit.text().strip()
        thread = CandidateSearchThread(
            query,
            parent=None,
            source=source,
            brand_hint=self._perfume.brand,
            parfumo_url=parfumo_hint,
            catalog_cache=self._catalog_cache,
            breaker=self._breaker,
            limiter=self._limiter,
        )
        thread.candidatesReady.connect(self._on_candidates_ready)
        thread.searchFailed.connect(self._on_search_failed)
        thread.finished.connect(self._on_active_thread_finished)
        thread.finished.connect(lambda t=thread: _release_detached_thread(t))
        self._search_thread = thread
        _DETACHED_SEARCH_THREADS.add(thread)
        thread.start()

    def _cancel_candidate_search(self) -> None:
        self._detach_active_search()
        self._btn_search.setEnabled(True)
        self._btn_cancel_search.hide()
        self._search_status.setText("Anulowano wyszukiwanie kandydatów.")

    def _on_active_thread_finished(self) -> None:
        sender = self.sender()
        if sender is self._search_thread:
            self._search_thread = None
            self._btn_search.setEnabled(True)
            self._btn_cancel_search.hide()

    def _on_candidates_ready(self, candidates: list[CandidateLink]) -> None:
        self._btn_search.setEnabled(True)
        self._btn_cancel_search.hide()
        self._cand_list.clear()
        if not candidates:
            host_map = {
                "fragrantica": ("fragrantica.pl", "fragrantica.com"),
                "parfumo": ("parfumo.com",),
                "perfumehub": ("perfumehub.pl",),
            }
            if self._breaker is not None:
                for host in host_map.get(self._active_search_source, ()):
                    rem, _reason, code = self._breaker.remaining_seconds(host)
                    if rem > 0:
                        code_txt = f" (HTTP {code})" if code else ""
                        self._search_status.setText(
                            f"⏳ {host} jest czasowo zablokowane{code_txt} jeszcze ~{int(rem) + 1} s — użyj „Szukaj w przeglądarce” lub wklej link ręcznie."
                        )
                        return
            self._search_status.setText("Nie znaleziono pasujących stron — spróbuj zmienić zapytanie albo wklej link ręcznie.")
            return
        self._search_status.setText(
            f"Znaleziono {len(candidates)} propozycji — kliknij wybraną pozycję, aby wstawić link (2× klik = zapisz):"
        )
        for cand in candidates:
            pct = min(100, int(cand.score * 75))
            item = QListWidgetItem(f"[{pct}%] {cand.title}\n    {cand.url}")
            item.setData(Qt.ItemDataRole.UserRole, cand.url)
            self._cand_list.addItem(item)

    def _on_search_failed(self, err: str) -> None:
        self._btn_search.setEnabled(True)
        self._btn_cancel_search.hide()
        self._search_status.setText(f"Błąd wyszukiwania: {err}")

    def _on_candidate_selection_changed(self, current: QListWidgetItem | None, _previous) -> None:
        self._btn_preview_cand.setEnabled(current is not None and bool(current.data(Qt.ItemDataRole.UserRole)))

    def _on_preview_candidate(self) -> None:
        item = self._cand_list.currentItem()
        if item is not None:
            url = item.data(Qt.ItemDataRole.UserRole)
            if url:
                open_external_url(str(url))

    def _on_candidate_picked(self, item: QListWidgetItem) -> None:
        url = item.data(Qt.ItemDataRole.UserRole)
        if not url:
            return
        url_str = str(url)
        src, norm = classify_supported_url(url_str)
        if src == "parfumo":
            target_edit = self._parfumo_edit
        elif src == "perfumehub":
            target_edit = self._perfumehub_edit
        elif "fragrantica.com" in url_str.lower():
            target_edit = self._frag_en_edit
        else:
            target_edit = self._frag_edit
        new_val = norm or url_str
        prev_val = target_edit.text()
        if prev_val != new_val:
            self._last_pick_undo = (target_edit, prev_val)
            self._url_undo_stack.append([(target_edit, prev_val)])
            self._update_revert_url_button()
            target_edit.setText(new_val)
        self._btn_preview_cand.setEnabled(True)

    def _on_candidate_double_clicked(self, item: QListWidgetItem) -> None:
        url = item.data(Qt.ItemDataRole.UserRole)
        if url:
            url_str = str(url)
            src, _norm = classify_supported_url(url_str)
            if src == "parfumo":
                existing = self._orig_parfumo
                label = "Parfumo"
            elif src == "perfumehub":
                existing = self._orig_perfumehub
                label = "PerfumeHub"
            elif "fragrantica.com" in url_str.lower():
                existing = self._orig_frag_en
                label = "Fragrantica.com"
            else:
                existing = self._orig_frag
                label = "Fragrantica.pl"
            if existing and existing.rstrip("/") != (_norm or url_str).rstrip("/"):
                reply = show_plain_message(
                    self,
                    "Nadpisać istniejący link?",
                    f"Pole {label} ma już zapisany inny adres:\n{existing}\n\n"
                    f"Zastąpić go wybranym kandydatem i pobrać dane?\n{_norm or url_str}",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    last_pick = getattr(self, "_last_pick_undo", None)
                    if isinstance(last_pick, tuple) and len(last_pick) == 2:
                        ed_prev, val_prev = last_pick
                        if ed_prev.text().rstrip("/") == (_norm or url_str).rstrip("/"):
                            ed_prev.setText(val_prev)
                            if self._url_undo_stack and self._url_undo_stack[-1] == [(ed_prev, val_prev)]:
                                self._url_undo_stack.pop()
                                self._update_revert_url_button()
                        self._last_pick_undo = None
                    return
        self._last_pick_undo = None
        self._on_candidate_picked(item)
        self._on_accept()

    def _on_accept(self, *, skip_fetch: bool = False) -> None:
        raw_frag = self._frag_edit.text().strip()
        raw_frag_en = self._frag_en_edit.text().strip()
        raw_parf = self._parfumo_edit.text().strip()
        raw_ph = self._perfumehub_edit.text().strip()
        raw_scento = self._scento_edit.text().strip() if hasattr(self, "_scento_edit") else ""

        norm_frag = ""
        if raw_frag:
            src, norm_frag = classify_supported_url(raw_frag)
            if src != "fragrantica" or "fragrantica.com" in norm_frag.lower():
                show_plain_message(
                    self,
                    "Nieprawidłowy link Fragrantica.pl",
                    "W polu Fragrantica.pl podaj adres z domeny fragrantica.pl (dla .com użyj drugiego pola lub „⇄ Zamień .pl / .com”).",
                    icon=QMessageBox.Icon.Warning,
                )
                self._frag_edit.setFocus()
                self._frag_edit.selectAll()
                return

        norm_frag_en = ""
        if raw_frag_en:
            src, norm_frag_en = classify_supported_url(raw_frag_en)
            if src != "fragrantica" or "fragrantica.pl" in norm_frag_en.lower():
                show_plain_message(
                    self,
                    "Nieprawidłowy link Fragrantica.com",
                    "W polu Fragrantica.com podaj adres z domeny fragrantica.com (dla .pl użyj pierwszego pola lub „⇄ Zamień .pl / .com”).",
                    icon=QMessageBox.Icon.Warning,
                )
                self._frag_en_edit.setFocus()
                self._frag_en_edit.selectAll()
                return

        norm_parf = ""
        if raw_parf:
            src, norm_parf = classify_supported_url(raw_parf)
            if src != "parfumo":
                show_plain_message(
                    self,
                    "Nieprawidłowy link Parfumo",
                    "Podaj poprawny adres ze strony parfumo.com, parfumo.net lub parfumo.de (albo pozostaw pole puste).",
                    icon=QMessageBox.Icon.Warning,
                )
                self._parfumo_edit.setFocus()
                self._parfumo_edit.selectAll()
                return

        norm_ph = ""
        if raw_ph:
            src, norm_ph = classify_supported_url(raw_ph)
            if src != "perfumehub":
                show_plain_message(
                    self,
                    "Nieprawidłowy link PerfumeHub",
                    "Podaj poprawny adres ze strony perfumehub.pl (albo pozostaw pole puste).",
                    icon=QMessageBox.Icon.Warning,
                )
                self._perfumehub_edit.setFocus()
                self._perfumehub_edit.selectAll()
                return

        norm_scento = ""
        if raw_scento:
            src, norm_scento = classify_supported_url(raw_scento)
            if src != "scento":
                show_plain_message(
                    self,
                    "Nieprawidłowy link Scento",
                    "Podaj poprawny adres Scento (albo pozostaw pole puste).",
                    icon=QMessageBox.Icon.Warning,
                )
                self._scento_edit.setFocus()
                self._scento_edit.selectAll()
                return

        frag_changed = norm_frag != self._orig_frag
        frag_en_changed = norm_frag_en != self._orig_frag_en
        parf_changed = norm_parf != self._orig_parfumo
        ph_changed = norm_ph != self._orig_perfumehub
        scento_changed = norm_scento != self._orig_scento
        frag_cleared = not norm_frag and bool(self._orig_frag)
        frag_en_cleared = not norm_frag_en and bool(self._orig_frag_en)
        parf_cleared = not norm_parf and bool(self._orig_parfumo)
        ph_cleared = not norm_ph and bool(self._orig_perfumehub)
        scento_cleared = not norm_scento and bool(self._orig_scento)

        cleared_warnings: list[str] = []
        if (frag_cleared or frag_en_cleared) and not norm_frag and not norm_frag_en:
            cleared_warnings.append("Fragrantica (akordy, nuty, parametry, okładka i dane Scento)")
        if parf_cleared:
            cleared_warnings.append("Parfumo (oceny i głosowania społeczności)")
        if ph_cleared:
            cleared_warnings.append("PerfumeHub (ceny i warianty pojemności)")
        if cleared_warnings:
            reply = show_plain_message(
                self,
                "Potwierdź wyczyszczenie danych portalu",
                "Wyczyszczenie linków usunie również zapisane dane ze źródeł:\n• "
                + "\n• ".join(cleared_warnings)
                + "\n\nCzy na pewno kontynuować?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        unchanged_with_links = (
            not skip_fetch
            and not (
                frag_changed
                or frag_en_changed
                or parf_changed
                or ph_changed
                or scento_changed
                or frag_cleared
                or frag_en_cleared
                or parf_cleared
                or ph_cleared
                or scento_cleared
            )
            and bool(norm_frag or norm_frag_en or norm_parf or norm_ph or norm_scento)
        )

        self.result_data = LinksDialogResult(
            fragrantica_url=norm_frag,
            parfumo_url=norm_parf,
            fragrantica_changed=frag_changed,
            parfumo_changed=parf_changed,
            fragrantica_cleared=frag_cleared,
            parfumo_cleared=parf_cleared,
            force_refresh=unchanged_with_links,
            perfumehub_url=norm_ph,
            perfumehub_changed=ph_changed,
            perfumehub_cleared=ph_cleared,
            fragrantica_en_url=norm_frag_en,
            fragrantica_en_changed=frag_en_changed,
            fragrantica_en_cleared=frag_en_cleared,
            scento_url=norm_scento,
            scento_changed=scento_changed,
            scento_cleared=scento_cleared,
            skip_fetch=skip_fetch,
        )
        self.accept()

    def _detach_active_search(self) -> None:
        thread = self._search_thread
        if thread is None:
            return
        self._search_thread = None
        for sig, slot in (
            (thread.candidatesReady, self._on_candidates_ready),
            (thread.searchFailed, self._on_search_failed),
            (thread.finished, self._on_active_thread_finished),
        ):
            with contextlib.suppress(RuntimeError, TypeError):
                sig.disconnect(slot)
        thread.cancel()

    def done(self, result: int) -> None:
        self._detach_active_search()
        super().done(result)
