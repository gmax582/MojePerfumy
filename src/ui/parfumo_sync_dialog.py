"""Dialog konfiguracji i uruchamiania wsadowego Auto-Sync ocen z Parfumo w przeglądarce."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.parfumo_bridge import DEFAULT_BRIDGE_PORT, DEFAULT_SYNC_DELAY_MS, ParfumoSyncItem
from src.ui.widgets import set_plain_text_format

_USERSCRIPT_PATH = Path(__file__).resolve().parent.parent.parent / "scripts" / "moje_perfumy_parfumo.user.js"
_VERSION_RE = re.compile(r"@version\s+([0-9][0-9A-Za-z._-]*)")


def _read_userscript_version() -> str:
    try:
        head = _USERSCRIPT_PATH.read_text(encoding="utf-8")[:1500]
        m = _VERSION_RE.search(head)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "2.2.0"


def _effective_parfumo_url(perfume: Perfume) -> str:
    if perfume.parfumo_url:
        return perfume.parfumo_url
    if perfume.raw_input:
        return extract_supported_urls_from_text(perfume.raw_input).get("parfumo_url", "")
    return ""


def _missing_any_parfumo_full(perfume: Perfume) -> bool:
    """True gdy brak podstawowych ocen Parfumo LUB procentów Masculine / Modern."""
    m = perfume.metrics
    return (
        m.parfumo_scent is None
        or m.parfumo_longevity is None
        or m.parfumo_masculine is None
        or m.parfumo_modern is None
    )


def _missing_all_parfumo(perfume: Perfume) -> bool:
    """True gdy perfum nie ma jeszcze żadnych ocen z Parfumo."""
    return not perfume.metrics.has_parfumo_metrics()


class ParfumoAutoSyncDialog(QDialog):
    """Pozwala skonfigurować i uruchomić płynny Auto-Sync ocen z Parfumo w jednej karcie przeglądarki."""

    def __init__(
        self,
        perfumes: list[Perfume],
        *,
        scope_label: str,
        bridge_running: bool,
        bridge_url: str,
        active_queue_count: int = 0,
        retry_bridge_cb: Callable[[], tuple[bool, str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._perfumes = [p for p in perfumes if p.id is not None]
        self._scope_label = scope_label
        self._bridge_running = bridge_running
        self._bridge_url = bridge_url
        self._active_queue_count = max(0, int(active_queue_count))
        self._retry_bridge_cb = retry_bridge_cb
        self._userscript_version = _read_userscript_version()

        self.selected_items: list[ParfumoSyncItem] = []
        self.selected_delay_ms: int = DEFAULT_SYNC_DELAY_MS

        self.setWindowTitle("Auto-Sync ocen z Parfumo")
        self.setMinimumWidth(540)
        self.setModal(True)
        self._build_ui()
        self._recompute_selection()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = set_plain_text_format(QLabel(f"⚡ Auto-Sync ocen z Parfumo — {self._scope_label}"))
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        desc = QLabel(
            f"Otwiera JEDNĄ kartę w Twojej przeglądarce. Skrypt Tampermonkey (v{self._userscript_version}) automatycznie "
            "doładowuje sekcję Audience & Style (Masculine / Modern %), zapisuje wszystkie 7 ocen "
            "bezpośrednio do MojePerfumy i sam przechodzi do kolejnego zapachu."
        )
        desc.setProperty("muted", True)
        desc.setWordWrap(True)
        root.addWidget(desc)

        if self._active_queue_count > 0:
            warn_lbl = set_plain_text_format(
                QLabel(
                    f"⚠ Uwaga: w tle trwa już kolejka Auto-Sync ({self._active_queue_count} poz.). "
                    "Rozpoczęcie nowej zastąpi poprzednią kolejkę."
                )
            )
            warn_lbl.setProperty("tone", "warning")
            warn_lbl.setWordWrap(True)
            warn_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600; background: transparent;")
            root.addWidget(warn_lbl)

        # Karta wyboru zakresu
        opt_card = QFrame()
        opt_card.setProperty("card", "subtle")
        ol = QVBoxLayout(opt_card)
        ol.setContentsMargins(12, 10, 12, 10)
        ol.setSpacing(8)

        self._rb_missing_full = QRadioButton(
            "Brakujące oceny Parfumo lub Masculine / Modern % (zalecane)"
        )
        self._rb_missing_full.setChecked(True)
        self._rb_missing_full.toggled.connect(self._recompute_selection)

        self._rb_missing_none = QRadioButton("Tylko pozycje bez żadnych ocen Parfumo")
        self._rb_missing_none.toggled.connect(self._recompute_selection)

        self._rb_all_refresh = QRadioButton("Wszystkie pozycje (pełne odświeżenie ocen Parfumo)")
        self._rb_all_refresh.toggled.connect(self._recompute_selection)

        self._chk_include_search = QCheckBox(
            "Uwzględnij też pozycje bez linku Parfumo (automatyczne wyszukiwanie na Parfumo)"
        )
        self._chk_include_search.setChecked(True)
        self._chk_include_search.toggled.connect(self._recompute_selection)

        delay_row = QHBoxLayout()
        delay_lbl = QLabel("Odstęp między stronami:")
        delay_lbl.setProperty("muted", True)
        self._delay_combo = QComboBox()
        self._delay_combo.addItem("2.2 s (Zalecany — płynny i bezpieczny)", 2200)
        self._delay_combo.addItem("3.5 s (Spokojny)", 3500)
        self._delay_combo.addItem("5.0 s (Bardzo spokojny)", 5000)
        delay_row.addWidget(delay_lbl)
        delay_row.addWidget(self._delay_combo, 1)

        limit_lbl = QLabel("Limit partii:")
        limit_lbl.setProperty("muted", True)
        self._limit_combo = QComboBox()
        self._limit_combo.addItem("Wszystkie", 0)
        self._limit_combo.addItem("Maks. 15 poz.", 15)
        self._limit_combo.addItem("Maks. 30 poz.", 30)
        self._limit_combo.addItem("Maks. 50 poz.", 50)
        self._limit_combo.currentIndexChanged.connect(self._recompute_selection)
        delay_row.addWidget(limit_lbl)
        delay_row.addWidget(self._limit_combo)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setStyleSheet("font-weight: 700; background: transparent;")
        self._summary_lbl.setWordWrap(True)

        ol.addWidget(self._rb_missing_full)
        ol.addWidget(self._rb_missing_none)
        ol.addWidget(self._rb_all_refresh)
        ol.addWidget(self._chk_include_search)
        ol.addLayout(delay_row)
        ol.addWidget(self._summary_lbl)
        root.addWidget(opt_card)

        # Karta statusu mostka i skryptu Tampermonkey
        bridge_card = QFrame()
        bridge_card.setProperty("card", "subtle")
        bl = QVBoxLayout(bridge_card)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(6)

        self._bridge_status_lbl = set_plain_text_format(QLabel(""))
        self._bridge_status_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600; background: transparent;")
        self._bridge_status_lbl.setWordWrap(True)
        bl.addWidget(self._bridge_status_lbl)

        self._btn_retry_bridge = QPushButton("🔄 Ponów uruchomienie mostka")
        self._btn_retry_bridge.clicked.connect(self._on_retry_bridge)
        self._btn_retry_bridge.setVisible(not self._bridge_running and self._retry_bridge_cb is not None)
        bl.addWidget(self._btn_retry_bridge)
        self._update_bridge_status_ui()

        tm_hint = QLabel(
            f"Wymagany zaktualizowany skrypt Tampermonkey v{self._userscript_version} "
            "(z uprawnieniem łączenia z 127.0.0.1). Możesz go skopiować jednym kliknięciem i wkleić w Tampermonkey:"
        )
        tm_hint.setProperty("muted", True)
        tm_hint.setStyleSheet("font-size: 11px; background: transparent;")
        tm_hint.setWordWrap(True)
        bl.addWidget(tm_hint)

        tm_row = QHBoxLayout()
        tm_row.setSpacing(8)
        self._btn_copy_script = QPushButton(f"📋 Kopiuj kod skryptu v{self._userscript_version}")
        self._btn_copy_script.setToolTip("Kopiuje pełną treść scripts/moje_perfumy_parfumo.user.js do schowka")
        self._btn_copy_script.clicked.connect(self._copy_userscript)
        btn_open_folder = QPushButton("📂 Otwórz folder skryptu")
        btn_open_folder.clicked.connect(self._open_userscript_folder)
        tm_row.addWidget(self._btn_copy_script)
        tm_row.addWidget(btn_open_folder)
        tm_row.addStretch()
        bl.addLayout(tm_row)
        root.addWidget(bridge_card)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.clicked.connect(self.reject)
        self._btn_start = QPushButton("⚡ Rozpocznij Auto-Sync")
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.clicked.connect(self._on_start)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_start)
        root.addLayout(btns)

    def _recompute_selection(self) -> None:
        only_empty = self._rb_missing_none.isChecked()
        all_refresh = self._rb_all_refresh.isChecked()
        include_search = self._chk_include_search.isChecked()
        batch_limit = int(self._limit_combo.currentData() or 0)

        items: list[ParfumoSyncItem] = []
        direct_cnt = 0
        search_cnt = 0
        for p in self._perfumes:
            if p.id is None:
                continue
            needs = True if all_refresh else (_missing_all_parfumo(p) if only_empty else _missing_any_parfumo_full(p))
            if not needs:
                continue
            url = _effective_parfumo_url(p)
            if not url and not include_search:
                continue
            if batch_limit > 0 and len(items) >= batch_limit:
                break
            if url:
                direct_cnt += 1
            else:
                search_cnt += 1
            if p.brand and p.official_name and p.brand.casefold() not in p.official_name.casefold():
                query = f"{p.brand} {p.official_name}".strip()
            elif p.official_name and (not p.brand or p.brand.casefold() in p.official_name.casefold()):
                query = p.official_name
            else:
                query = p.display_title
            items.append(
                ParfumoSyncItem(
                    perfume_id=int(p.id),
                    profile_id=int(p.profile_id),
                    name=p.display_title,
                    url=url,
                    query=query,
                )
            )

        self.selected_items = items
        if not items:
            if not self._perfumes:
                empty_msg = "Brak pozycji w tym zakresie do zsynchronizowania."
            elif not self._chk_include_search.isChecked():
                empty_msg = (
                    "Brak pozycji z zapisanym linkiem Parfumo w tym trybie — "
                    "zaznacz „Uwzględnij też pozycje bez linku Parfumo”, aby wyszukać brakujące."
                )
            else:
                empty_msg = "✓ Wszystkie pozycje w tym zakresie mają już uzupełnione oceny Parfumo."
            self._summary_lbl.setText(empty_msg)
            self._btn_start.setText("⚡ Rozpocznij Auto-Sync (0)")
            self._btn_start.setEnabled(False)
        else:
            parts = []
            if direct_cnt:
                parts.append(f"{direct_cnt} z gotowym linkiem")
            if search_cnt:
                parts.append(f"{search_cnt} przez wyszukiwarkę")
            detail = f" ({', '.join(parts)})" if parts else ""
            self._summary_lbl.setText(f"Do zsynchronizowania: {len(items)} pozycji{detail}.")
            self._btn_start.setText(f"⚡ Rozpocznij Auto-Sync ({len(items)})")
            self._btn_start.setEnabled(self._bridge_running)

    def _update_bridge_status_ui(self) -> None:
        status_txt = (
            f"✓ Lokalny mostek aktywny ({self._bridge_url} — tylko ten komputer)"
            if self._bridge_running
            else (
                f"⚠ Lokalny mostek nie mógł wystartować na porcie {DEFAULT_BRIDGE_PORT} "
                "(zamknij drugą instancję aplikacji)."
            )
        )
        self._bridge_status_lbl.setText(status_txt)
        self._bridge_status_lbl.setProperty("tone", "success" if self._bridge_running else "danger")
        self._bridge_status_lbl.style().unpolish(self._bridge_status_lbl)
        self._bridge_status_lbl.style().polish(self._bridge_status_lbl)
        self._btn_retry_bridge.setVisible(not self._bridge_running and self._retry_bridge_cb is not None)

    def _on_retry_bridge(self) -> None:
        if self._retry_bridge_cb is None:
            return
        ok, url = self._retry_bridge_cb()
        self._bridge_running = bool(ok)
        if url:
            self._bridge_url = url
        self._update_bridge_status_ui()
        self._recompute_selection()

    def _copy_userscript(self) -> None:
        if not _USERSCRIPT_PATH.exists():
            self._btn_copy_script.setText("⚠ Nie znaleziono pliku skryptu")
            return
        try:
            text = _USERSCRIPT_PATH.read_text(encoding="utf-8")
        except OSError:
            self._btn_copy_script.setText("⚠ Błąd odczytu pliku skryptu")
            return
        cb = QApplication.clipboard()
        if cb is None:
            self._btn_copy_script.setText("⚠ Schowek systemowy niedostępny")
            return
        cb.setText(text)
        self._btn_copy_script.setText(f"✓ Skopiowano kod v{self._userscript_version} do schowka!")

    def _open_userscript_folder(self) -> None:
        target = _USERSCRIPT_PATH.parent if _USERSCRIPT_PATH.exists() else Path.cwd()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _on_start(self) -> None:
        self.selected_delay_ms = int(self._delay_combo.currentData() or DEFAULT_SYNC_DELAY_MS)
        if self.selected_items and self._bridge_running:
            self.accept()
