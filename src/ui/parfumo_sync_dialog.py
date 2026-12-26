"""Dialogi konfiguracji i uruchamiania wsadowego Auto-Sync z Parfumo oraz Fragrantica w przeglądarce."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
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
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.parfumo_bridge import DEFAULT_BRIDGE_PORT, DEFAULT_SYNC_DELAY_MS, ParfumoSyncItem
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format, show_plain_message

_USERSCRIPT_PATH = Path(__file__).resolve().parent.parent.parent / "scripts" / "moje_perfumy_parfumo.user.js"
_FRAGRANTICA_USERSCRIPT_PATH = Path(__file__).resolve().parent.parent.parent / "scripts" / "moje_perfumy_fragrantica.user.js"
_VERSION_RE = re.compile(r"@version\s+([0-9][0-9A-Za-z._-]*)")


def _read_userscript_version(path: Path = _USERSCRIPT_PATH, default: str = "2.2.0") -> str:
    try:
        head = path.read_text(encoding="utf-8")[:1500]
        m = _VERSION_RE.search(head)
        if m:
            return m.group(1)
    except OSError:
        pass
    return default


def _effective_parfumo_url(perfume: Perfume) -> str:
    if perfume.parfumo_url:
        return perfume.parfumo_url
    if perfume.raw_input:
        return extract_supported_urls_from_text(perfume.raw_input).get("parfumo_url", "")
    return ""


def _missing_any_parfumo_full(perfume: Perfume, *, skip_missing_votes: bool = False) -> bool:
    """True gdy brak podstawowych ocen Parfumo, liczby ocen zapachu LUB procentów Masculine / Modern."""
    m = perfume.metrics
    if skip_missing_votes:
        return m.parfumo_scent is None or m.parfumo_longevity is None
    return (
        m.parfumo_scent is None
        or m.parfumo_scent_votes <= 0
        or m.parfumo_longevity is None
        or m.parfumo_masculine is None
        or m.parfumo_modern is None
    )


def _missing_any_parfumo_all7(perfume: Perfume) -> bool:
    """True gdy brak którejkolwiek z 7 ocen Parfumo (w tym projekcja/flakon/cena-jakość) lub głosów."""
    m = perfume.metrics
    return (
        _missing_any_parfumo_full(perfume)
        or m.parfumo_sillage is None
        or m.parfumo_bottle is None
        or m.parfumo_value is None
    )


def _missing_all_parfumo(perfume: Perfume) -> bool:
    """True gdy perfum nie ma jeszcze żadnych ocen z Parfumo."""
    return not perfume.metrics.has_parfumo_metrics()


def _effective_fragrantica_url(perfume: Perfume) -> str:
    if perfume.fragrantica_url:
        return perfume.fragrantica_url
    if perfume.fragrantica_en_url:
        return perfume.fragrantica_en_url
    if perfume.raw_input:
        urls = extract_supported_urls_from_text(perfume.raw_input)
        return urls.get("fragrantica_url") or urls.get("fragrantica_en_url") or ""
    return ""


def _missing_fragrantica_data(perfume: Perfume) -> bool:
    has_url = bool(perfume.fragrantica_url or perfume.fragrantica_en_url)
    has_src = any(s.casefold().startswith("fragrantica") for s in perfume.enrichment_sources)
    return not has_url or not has_src


def _missing_fragrantica_details(perfume: Perfume) -> bool:
    """True gdy brak URL/źródła LUB brak kluczowych pól Fragrantica (ocena, akordy, nuty, sezony, zdjęcie)."""
    if _missing_fragrantica_data(perfume):
        return True
    m = perfume.metrics
    return bool(
        not m.fragrantica_rating
        or not perfume.accords
        or not perfume.notes.all_notes()
        or not m.seasons
        or not (perfume.image_local_path or perfume.image_url)
    )


class _BaseBrowserAutoSyncDialog(QDialog):
    """Wspólny szkielet UI i obsługi mostka HTTP / userscriptu dla dialogów Auto-Sync."""

    _sync_mode_key: str = ""
    _window_title: str = ""
    _header_prefix: str = ""
    _default_delay_ms: int = DEFAULT_SYNC_DELAY_MS
    _script_path: Path = _USERSCRIPT_PATH
    _default_script_version: str = "2.2.0"
    _search_checkbox_label: str = ""
    _delay_options: tuple[tuple[str, int], ...] = ()
    _limit_label: str = "Limit partii:"
    _limit_options: tuple[tuple[str, int], ...] = ()
    _retry_btn_label: str = "🔄 Ponów uruchomienie mostka"
    _start_btn_prefix: str = "⚡ Rozpocznij Auto-Sync"
    _all_synced_msg: str = ""
    _no_direct_links_msg: str = ""
    _rb_all_refresh: QRadioButton

    def __init__(
        self,
        perfumes: list[Perfume],
        *,
        scope_label: str,
        bridge_running: bool,
        bridge_url: str,
        active_queue_count: int = 0,
        retry_bridge_cb: Callable[[], tuple[bool, str]] | None = None,
        stop_queue_cb: Callable[[], bool | int] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        profile_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._perfumes = [p for p in perfumes if p.id is not None]
        self._scope_label = scope_label
        self._bridge_running = bridge_running
        self._bridge_url = bridge_url
        self._active_queue_count = max(0, int(active_queue_count))
        self._retry_bridge_cb = retry_bridge_cb
        self._stop_queue_cb = stop_queue_cb
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._profile_id = profile_id
        self._userscript_version = _read_userscript_version(self._script_path, self._default_script_version)
        self._excluded_pids: set[int] = set()
        self._rebuilding_queue = False
        self._queue_sig: tuple[int, ...] = ()

        self.selected_items: list[ParfumoSyncItem] = []
        self.selected_delay_ms: int = self._default_delay_ms

        self.setWindowTitle(self._window_title)
        self.setMinimumWidth(560)
        self.setModal(True)
        self._build_ui()
        self._load_saved_prefs()
        self._recompute_selection()

    def _prefs_setting_key(self) -> str:
        if not self._sync_mode_key or self._profile_id is None:
            return ""
        return f"autosync_{self._sync_mode_key}_prefs_p{int(self._profile_id)}"

    def _collect_prefs(self) -> dict[str, object]:
        scope = "missing_full"
        if self._rb_all_refresh.isChecked():
            scope = "all_refresh"
        elif self._rb_missing_none.isChecked():
            scope = "missing_none"
        return {
            "delay_ms": int(self._delay_combo.currentData() or self._default_delay_ms),
            "batch_limit": int(self._limit_combo.currentData() or 0),
            "include_search": bool(self._chk_include_search.isChecked()),
            "all_refresh": scope == "all_refresh",
            "scope": scope,
        }

    def _apply_prefs(self, prefs: dict[str, object]) -> None:
        if "delay_ms" in prefs:
            idx = self._delay_combo.findData(int(prefs["delay_ms"]))  # type: ignore[arg-type]
            if idx >= 0:
                self._delay_combo.setCurrentIndex(idx)
        if "batch_limit" in prefs:
            idx = self._limit_combo.findData(int(prefs["batch_limit"]))  # type: ignore[arg-type]
            if idx >= 0:
                self._limit_combo.setCurrentIndex(idx)
        if "include_search" in prefs:
            self._chk_include_search.setChecked(bool(prefs["include_search"]))
        scope = str(prefs.get("scope") or "")
        if scope == "missing_none":
            self._rb_missing_none.setChecked(True)
        elif scope == "all_refresh" or (not scope and prefs.get("all_refresh") is True):
            self._rb_all_refresh.setChecked(True)
        elif scope == "missing_full":
            self._rb_missing_full.setChecked(True)

    def reject(self) -> None:
        self._save_prefs()
        super().reject()

    def _load_saved_prefs(self) -> None:
        key = self._prefs_setting_key()
        if not key or self._get_setting_cb is None:
            return
        raw = (self._get_setting_cb(key, "") or "").strip()
        if not raw:
            return
        try:
            data = json.loads(raw)
        except ValueError:
            return
        if isinstance(data, dict):
            self._apply_prefs(data)

    def _save_prefs(self) -> None:
        key = self._prefs_setting_key()
        if not key or self._set_setting_cb is None:
            return
        self._set_setting_cb(key, json.dumps(self._collect_prefs()))

    def _description_text(self) -> str:
        raise NotImplementedError

    def _script_hint_text(self) -> str:
        raise NotImplementedError

    def _script_copy_tooltip(self) -> str:
        return f"Kopiuje pełną treść {self._script_path.name} do schowka"

    def _build_scope_radios(self, layout: QVBoxLayout) -> None:
        raise NotImplementedError

    def _needs_sync(self, perfume: Perfume, *, all_refresh: bool) -> bool:
        raise NotImplementedError

    def _effective_url(self, perfume: Perfume) -> str:
        raise NotImplementedError

    def _build_query(self, perfume: Perfume) -> str:
        raise NotImplementedError

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = set_plain_text_format(QLabel(f"{self._header_prefix} — {self._scope_label}"))
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        desc = QLabel(self._description_text())
        desc.setProperty("muted", True)
        desc.setWordWrap(True)
        root.addWidget(desc)

        self._active_warn_row = QWidget()
        warn_row = QHBoxLayout(self._active_warn_row)
        warn_row.setContentsMargins(0, 0, 0, 0)
        warn_row.setSpacing(8)
        self._active_warn_lbl = set_plain_text_format(
            QLabel(
                f"⚠ Uwaga: w tle trwa już kolejka Auto-Sync ({self._active_queue_count} poz.). "
                "Rozpoczęcie nowej zastąpi poprzednią kolejkę."
            )
        )
        self._active_warn_lbl.setProperty("tone", "warning")
        self._active_warn_lbl.setWordWrap(True)
        self._active_warn_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600; background: transparent;")
        warn_row.addWidget(self._active_warn_lbl, 1)
        self._btn_stop_active_queue = QPushButton("⏹ Zatrzymaj aktywną kolejkę")
        self._btn_stop_active_queue.clicked.connect(self._on_stop_active_queue)
        self._btn_stop_active_queue.setVisible(self._stop_queue_cb is not None)
        warn_row.addWidget(self._btn_stop_active_queue)
        self._active_warn_row.setVisible(self._active_queue_count > 0)
        root.addWidget(self._active_warn_row)

        opt_card = QFrame()
        opt_card.setProperty("card", "subtle")
        ol = QVBoxLayout(opt_card)
        ol.setContentsMargins(12, 10, 12, 10)
        ol.setSpacing(8)

        self._build_scope_radios(ol)

        self._chk_include_search = QCheckBox(self._search_checkbox_label)
        self._chk_include_search.setChecked(True)
        self._chk_include_search.toggled.connect(self._recompute_selection)

        delay_row = QHBoxLayout()
        delay_lbl = QLabel("Odstęp między stronami:")
        delay_lbl.setProperty("muted", True)
        self._delay_combo = QComboBox()
        for label, ms in self._delay_options:
            self._delay_combo.addItem(label, ms)
        self._delay_combo.currentIndexChanged.connect(self._recompute_selection)

        limit_lbl = QLabel(self._limit_label)
        limit_lbl.setProperty("muted", True)
        self._limit_combo = QComboBox()
        for label, lim in self._limit_options:
            self._limit_combo.addItem(label, lim)
        self._limit_combo.currentIndexChanged.connect(self._recompute_selection)

        delay_row.addWidget(delay_lbl)
        delay_row.addWidget(self._delay_combo, 1)
        delay_row.addWidget(limit_lbl)
        delay_row.addWidget(self._limit_combo)

        self._summary_lbl = set_plain_text_format(QLabel(""))
        self._summary_lbl.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
        self._summary_lbl.setWordWrap(True)

        ol.addWidget(self._chk_include_search)
        ol.addLayout(delay_row)
        ol.addWidget(self._summary_lbl)

        queue_hdr = QHBoxLayout()
        queue_lbl = QLabel("Podgląd kolejki (odhacz pozycje do pominięcia):")
        queue_lbl.setProperty("muted", True)
        queue_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._btn_queue_all = QPushButton("Zaznacz wszystkie")
        self._btn_queue_all.setProperty("variant", "ghost")
        self._btn_queue_all.setStyleSheet("font-size: 11px; padding: 2px 6px;")
        self._btn_queue_all.clicked.connect(self._select_all_queue_items)
        self._btn_queue_none = QPushButton("Odznacz wszystkie")
        self._btn_queue_none.setProperty("variant", "ghost")
        self._btn_queue_none.setStyleSheet("font-size: 11px; padding: 2px 6px;")
        self._btn_queue_none.clicked.connect(self._deselect_all_queue_items)
        queue_hdr.addWidget(queue_lbl, 1)
        queue_hdr.addWidget(self._btn_queue_all)
        queue_hdr.addWidget(self._btn_queue_none)
        ol.addLayout(queue_hdr)

        self._queue_search = QLineEdit()
        self._queue_search.setClearButtonEnabled(True)
        self._queue_search.setPlaceholderText("🔎 Szukaj w kolejce...")
        self._queue_search.textChanged.connect(self._filter_queue_list)
        ol.addWidget(self._queue_search)

        self._queue_list = QListWidget()
        self._queue_list.setMaximumHeight(150)
        self._queue_list.setMinimumHeight(64)
        self._queue_list.itemChanged.connect(self._on_queue_item_changed)
        ol.addWidget(self._queue_list)

        root.addWidget(opt_card)

        bridge_card = QFrame()
        bridge_card.setProperty("card", "subtle")
        bl = QVBoxLayout(bridge_card)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(6)

        status_row = QHBoxLayout()
        self._bridge_status_lbl = set_plain_text_format(QLabel(""))
        self._bridge_status_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600; background: transparent;")
        self._bridge_status_lbl.setWordWrap(True)
        self._btn_retry_bridge = QPushButton(self._retry_btn_label)
        self._btn_retry_bridge.clicked.connect(self._on_retry_bridge)
        status_row.addWidget(self._bridge_status_lbl, 1)
        status_row.addWidget(self._btn_retry_bridge)
        bl.addLayout(status_row)
        self._update_bridge_status_ui()

        tm_hint = QLabel(self._script_hint_text())
        tm_hint.setProperty("muted", True)
        tm_hint.setStyleSheet("font-size: 11px; background: transparent;")
        tm_hint.setWordWrap(True)
        bl.addWidget(tm_hint)

        tm_row = QHBoxLayout()
        tm_row.setSpacing(8)
        self._btn_copy_script = QPushButton(f"📋 Kopiuj kod skryptu v{self._userscript_version}")
        self._btn_copy_script.setToolTip(self._script_copy_tooltip())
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
        self._btn_start = QPushButton(self._start_btn_prefix)
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.clicked.connect(self._on_start)
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_start)
        root.addLayout(btns)

    def _on_stop_active_queue(self) -> None:
        if self._stop_queue_cb is None:
            return
        self._stop_queue_cb()
        self._active_queue_count = 0
        self._active_warn_row.hide()
        self._recompute_selection()

    def _on_queue_item_changed(self, item: QListWidgetItem) -> None:
        if self._rebuilding_queue:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if pid is None:
            return
        pid_int = int(pid)
        if item.checkState() == Qt.CheckState.Checked:
            self._excluded_pids.discard(pid_int)
        else:
            self._excluded_pids.add(pid_int)
        self._recompute_selection()

    @staticmethod
    def _qualification_reason(p: Perfume) -> str:
        missing: list[str] = []
        if not p.parfumo_url:
            missing.append("brak URL")
        if p.metrics.parfumo_scent is None and p.metrics.parfumo_longevity is None:
            missing.append("brak ocen")
        elif p.metrics.parfumo_masculine is None or p.metrics.parfumo_modern is None:
            missing.append("brak % stylu")
        if not p.image_local_path:
            missing.append("brak zdjęcia")
        return ", ".join(missing)

    def _filter_queue_list(self) -> None:
        q = self._queue_search.text().strip().casefold() if hasattr(self, "_queue_search") else ""
        for i in range(self._queue_list.count()):
            it = self._queue_list.item(i)
            it.setHidden(bool(q and q not in it.text().casefold()))

    def _select_all_queue_items(self) -> None:
        has_filter = bool(hasattr(self, "_queue_search") and self._queue_search.text().strip())
        if not has_filter:
            self._excluded_pids.clear()
        else:
            for i in range(self._queue_list.count()):
                it = self._queue_list.item(i)
                if it.isHidden():
                    continue
                pid = it.data(Qt.ItemDataRole.UserRole)
                if pid is not None:
                    self._excluded_pids.discard(int(pid))
        self._recompute_selection()

    def _deselect_all_queue_items(self) -> None:
        for i in range(self._queue_list.count()):
            it = self._queue_list.item(i)
            if it.isHidden():
                continue
            pid = it.data(Qt.ItemDataRole.UserRole)
            if pid is not None:
                self._excluded_pids.add(int(pid))
        self._recompute_selection()

    def _recompute_selection(self) -> None:
        all_refresh = self._rb_all_refresh.isChecked()
        include_search = self._chk_include_search.isChecked()
        batch_limit = int(self._limit_combo.currentData() or 0)

        candidates: list[tuple[Perfume, str]] = []
        for p in self._perfumes:
            if p.id is None:
                continue
            if not self._needs_sync(p, all_refresh=all_refresh):
                continue
            url = self._effective_url(p)
            if not url and not include_search:
                continue
            candidates.append((p, url))

        items: list[ParfumoSyncItem] = []
        direct_cnt = 0
        search_cnt = 0
        included_pids: set[int] = set()
        over_limit_pids: set[int] = set()
        for p, url in candidates:
            pid = int(p.id)  # type: ignore[arg-type]
            if pid in self._excluded_pids:
                continue
            if batch_limit > 0 and len(items) >= batch_limit:
                over_limit_pids.add(pid)
                continue
            included_pids.add(pid)
            if url:
                direct_cnt += 1
            else:
                search_cnt += 1
            items.append(
                ParfumoSyncItem(
                    perfume_id=pid,
                    profile_id=int(p.profile_id),
                    name=p.display_title,
                    url=url,
                    query=self._build_query(p),
                )
            )

        new_sig = tuple(int(p.id) for p, _u in candidates if p.id is not None)
        self._rebuilding_queue = True
        try:
            if new_sig != self._queue_sig:
                self._queue_list.clear()
                for p, url in candidates:
                    pid = int(p.id)  # type: ignore[arg-type]
                    mode_tag = "🔗" if url else "🔍"
                    suffix = " (poza limitem)" if pid in over_limit_pids else ""
                    reason_lbl = self._qualification_reason(p)
                    reason_sfx = f" · {reason_lbl}" if reason_lbl else ""
                    li = QListWidgetItem(f"{mode_tag} {p.display_title}{reason_sfx}{suffix}")
                    li.setData(Qt.ItemDataRole.UserRole, pid)
                    li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    li.setCheckState(Qt.CheckState.Unchecked if pid in self._excluded_pids else Qt.CheckState.Checked)
                    tip_parts = [f"Docelowo: {url}" if url else "Wyszukiwanie po nazwie"]
                    if reason_lbl:
                        tip_parts.append(f"Powód: {reason_lbl}")
                    if pid in over_limit_pids:
                        tip_parts.append("Poza aktualnym limitem partii — zwiększ limit lub odhacz wcześniejszą pozycję.")
                    li.setToolTip("\n".join(tip_parts))
                    self._queue_list.addItem(li)
                self._queue_sig = new_sig
            else:
                for i in range(self._queue_list.count()):
                    li = self._queue_list.item(i)
                    pid_val = li.data(Qt.ItemDataRole.UserRole)
                    if not isinstance(pid_val, int):
                        continue
                    p, url = candidates[i]
                    mode_tag = "🔗" if url else "🔍"
                    suffix = " (poza limitem)" if pid_val in over_limit_pids else ""
                    reason_lbl = self._qualification_reason(p)
                    reason_sfx = f" · {reason_lbl}" if reason_lbl else ""
                    li.setText(f"{mode_tag} {p.display_title}{reason_sfx}{suffix}")
                    li.setCheckState(Qt.CheckState.Unchecked if pid_val in self._excluded_pids else Qt.CheckState.Checked)
                    tip_parts = [f"Docelowo: {url}" if url else "Wyszukiwanie po nazwie"]
                    if reason_lbl:
                        tip_parts.append(f"Powód: {reason_lbl}")
                    if pid_val in over_limit_pids:
                        tip_parts.append("Poza aktualnym limitem partii — zwiększ limit lub odhacz wcześniejszą pozycję.")
                    li.setToolTip("\n".join(tip_parts))
        finally:
            self._rebuilding_queue = False
        self._filter_queue_list()

        self.selected_items = items
        has_candidates = bool(candidates)
        cand_pids = {int(p.id) for p, _u in candidates if p.id is not None}
        self._btn_queue_all.setEnabled(has_candidates and bool(self._excluded_pids & cand_pids))
        self._btn_queue_none.setEnabled(has_candidates and bool(included_pids or over_limit_pids))

        if not items:
            if not self._perfumes:
                empty_msg = "Brak pozycji w tym zakresie do zsynchronizowania."
            elif candidates and len(self._excluded_pids) >= len(candidates):
                empty_msg = "Wszystkie pasujące pozycje zostały odhaczone w podglądzie kolejki."
            elif not include_search and self._no_direct_links_msg:
                empty_msg = self._no_direct_links_msg
            else:
                empty_msg = self._all_synced_msg
            self._summary_lbl.setText(empty_msg)
            self._btn_start.setText(f"{self._start_btn_prefix} (0)")
            self._btn_start.setEnabled(False)
            return

        parts: list[str] = []
        if direct_cnt:
            parts.append(f"{direct_cnt} z gotowym linkiem")
        if search_cnt:
            parts.append(f"{search_cnt} przez wyszukiwarkę")
        detail = f" ({', '.join(parts)})" if parts else ""
        limit_note = f" (poza limitem: {len(over_limit_pids)})" if over_limit_pids else ""
        excl_cnt = sum(1 for p, _u in candidates if p.id is not None and int(p.id) in self._excluded_pids)
        excl_note = f" · wykluczone: {excl_cnt}" if excl_cnt else ""
        delay_ms = int(self._delay_combo.currentData() or self._default_delay_ms)
        eta_sec = max(1, round((len(items) * delay_ms) / 1000.0))
        eta_txt = f"~{eta_sec // 60}m {eta_sec % 60:02d}s" if eta_sec >= 60 else f"~{eta_sec}s"
        self._summary_lbl.setText(
            f"Do zsynchronizowania: {len(items)} pozycji{detail}{limit_note}{excl_note} · szac. czas: {eta_txt}."
        )
        self._btn_start.setText(f"{self._start_btn_prefix} ({len(items)})")
        self._btn_start.setEnabled(self._bridge_running)

    def _update_bridge_status_ui(self) -> None:
        parsed_port = urlparse(self._bridge_url).port or DEFAULT_BRIDGE_PORT
        status_txt = (
            f"✓ Lokalny mostek aktywny ({self._bridge_url} — tylko ten komputer)"
            if self._bridge_running
            else (
                f"⚠ Lokalny mostek nie mógł wystartować na porcie {parsed_port} "
                "(zamknij drugą instancję aplikacji)."
            )
        )
        self._bridge_status_lbl.setText(status_txt)
        tone = "success" if self._bridge_running else "danger"
        if self._bridge_status_lbl.property("tone") != tone:
            self._bridge_status_lbl.setProperty("tone", tone)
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
        base_lbl = f"📋 Kopiuj kod skryptu v{self._userscript_version}"
        if not self._script_path.exists():
            self._btn_copy_script.setText("⚠ Nie znaleziono pliku skryptu")
            return
        try:
            text = self._script_path.read_text(encoding="utf-8")
        except OSError:
            self._btn_copy_script.setText("⚠ Błąd odczytu pliku skryptu")
            return
        copy_text_with_button_feedback(
            self._btn_copy_script,
            text,
            feedback_text=f"✓ Skopiowano kod v{self._userscript_version}!",
            reset_text=base_lbl,
        )

    def _open_userscript_folder(self) -> None:
        target = self._script_path.parent if self._script_path.exists() else Path.cwd()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _on_start(self) -> None:
        if not self.selected_items or not self._bridge_running:
            return
        if self._active_queue_count > 0:
            reply = show_plain_message(
                self,
                "Aktywna kolejka Auto-Sync",
                f"W tle działa już kolejka Auto-Sync ({self._active_queue_count} poz.).\n"
                "Czy na pewno zastąpić ją nową kolejką?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.selected_delay_ms = int(self._delay_combo.currentData() or self._default_delay_ms)
        self._save_prefs()
        self.accept()


class ParfumoAutoSyncDialog(_BaseBrowserAutoSyncDialog):
    """Pozwala skonfigurować i uruchomić płynny Auto-Sync ocen z Parfumo w jednej karcie przeglądarki."""

    _sync_mode_key = "parfumo"

    _window_title = "Auto-Sync ocen z Parfumo"
    _header_prefix = "⚡ Auto-Sync ocen z Parfumo"
    _default_delay_ms = DEFAULT_SYNC_DELAY_MS
    _script_path = _USERSCRIPT_PATH
    _default_script_version = "2.2.0"
    _search_checkbox_label = "Uwzględnij też pozycje bez linku Parfumo (automatyczne wyszukiwanie na Parfumo)"
    _delay_options = (
        ("2.2 s (Zalecany — płynny i bezpieczny)", 2200),
        ("3.5 s (Spokojny)", 3500),
        ("5.0 s (Bardzo spokojny)", 5000),
    )
    _limit_label = "Limit partii:"
    _limit_options = (
        ("Wszystkie", 0),
        ("Maks. 15 poz.", 15),
        ("Maks. 30 poz.", 30),
        ("Maks. 50 poz.", 50),
    )
    _start_btn_prefix = "⚡ Rozpocznij Auto-Sync"
    _all_synced_msg = "✓ Wszystkie pozycje w tym zakresie mają już uzupełnione oceny Parfumo."
    _no_direct_links_msg = (
        "Brak pozycji z zapisanym linkiem Parfumo w tym trybie — "
        "zaznacz „Uwzględnij też pozycje bez linku Parfumo”, aby wyszukać brakujące."
    )

    def _description_text(self) -> str:
        return (
            f"Otwiera JEDNĄ kartę w Twojej przeglądarce. Skrypt Tampermonkey (v{self._userscript_version}) automatycznie "
            "doładowuje sekcję Audience & Style (Masculine / Modern %), zapisuje wszystkie 7 ocen "
            "bezpośrednio do MojePerfumy i sam przechodzi do kolejnego zapachu."
        )

    def _script_hint_text(self) -> str:
        return (
            f"Wymagany zaktualizowany skrypt Tampermonkey v{self._userscript_version} "
            "(z uprawnieniem łączenia z 127.0.0.1). Możesz go skopiować jednym kliknięciem i wkleić w Tampermonkey:"
        )

    def _build_scope_radios(self, layout: QVBoxLayout) -> None:
        self._rb_missing_full = QRadioButton("Brakujące oceny Parfumo lub Masculine / Modern % (zalecane)")
        self._rb_missing_full.setChecked(True)
        self._rb_missing_full.toggled.connect(self._recompute_selection)
        self._rb_missing_full.toggled.connect(self._sync_skip_votes_enabled)

        self._rb_missing_all7 = QRadioButton("Brakujące którekolwiek z 7 pól (w tym Sillage, Bottle, Value)")
        self._rb_missing_all7.toggled.connect(self._recompute_selection)
        self._rb_missing_all7.toggled.connect(self._sync_skip_votes_enabled)

        self._rb_missing_none = QRadioButton("Tylko pozycje bez żadnych ocen Parfumo")
        self._rb_missing_none.toggled.connect(self._recompute_selection)
        self._rb_missing_none.toggled.connect(self._sync_skip_votes_enabled)

        self._rb_all_refresh = QRadioButton("Wszystkie pozycje (pełne odświeżenie ocen Parfumo)")
        self._rb_all_refresh.toggled.connect(self._recompute_selection)
        self._rb_all_refresh.toggled.connect(self._sync_skip_votes_enabled)

        self._chk_skip_missing_votes = QCheckBox(
            "Pomiń wymóg liczby głosów i Audience/Style (dla niszowych zapachów bez ocen)"
        )
        self._chk_skip_missing_votes.toggled.connect(self._recompute_selection)

        layout.addWidget(self._rb_missing_full)
        layout.addWidget(self._rb_missing_all7)
        layout.addWidget(self._rb_missing_none)
        layout.addWidget(self._rb_all_refresh)
        layout.addWidget(self._chk_skip_missing_votes)
        self._sync_skip_votes_enabled()

    def _sync_skip_votes_enabled(self) -> None:
        if hasattr(self, "_chk_skip_missing_votes") and hasattr(self, "_rb_missing_full"):
            self._chk_skip_missing_votes.setEnabled(self._rb_missing_full.isChecked())

    def _collect_prefs(self) -> dict[str, object]:
        prefs = super()._collect_prefs()
        prefs["skip_missing_votes"] = bool(self._chk_skip_missing_votes.isChecked())
        if hasattr(self, "_rb_missing_all7") and self._rb_missing_all7.isChecked():
            prefs["scope"] = "missing_all7"
        return prefs

    def _apply_prefs(self, prefs: dict[str, object]) -> None:
        super()._apply_prefs(prefs)
        if prefs.get("scope") == "missing_all7" and hasattr(self, "_rb_missing_all7"):
            self._rb_missing_all7.setChecked(True)
        if "skip_missing_votes" in prefs:
            self._chk_skip_missing_votes.setChecked(bool(prefs["skip_missing_votes"]))

    def _needs_sync(self, perfume: Perfume, *, all_refresh: bool) -> bool:
        if all_refresh:
            return True
        if self._rb_missing_none.isChecked():
            return _missing_all_parfumo(perfume)
        if hasattr(self, "_rb_missing_all7") and self._rb_missing_all7.isChecked():
            return _missing_any_parfumo_all7(perfume)
        return _missing_any_parfumo_full(perfume, skip_missing_votes=self._chk_skip_missing_votes.isChecked())

    def _effective_url(self, perfume: Perfume) -> str:
        return _effective_parfumo_url(perfume)

    def _build_query(self, perfume: Perfume) -> str:
        if perfume.brand and perfume.official_name and perfume.brand.casefold() not in perfume.official_name.casefold():
            return f"{perfume.brand} {perfume.official_name}".strip()
        if perfume.official_name and (not perfume.brand or perfume.brand.casefold() in perfume.official_name.casefold()):
            return perfume.official_name
        return perfume.display_title


class FragranticaAutoSyncDialog(_BaseBrowserAutoSyncDialog):
    """Pozwala skonfigurować i uruchomić bezpieczny Auto-Sync Fragrantica w jednej karcie przeglądarki."""

    _sync_mode_key = "fragrantica"

    _window_title = "Auto-Sync danych z Fragrantica"
    _header_prefix = "🌸 Auto-Sync Fragrantica"
    _default_delay_ms = 5000
    _script_path = _FRAGRANTICA_USERSCRIPT_PATH
    _default_script_version = "1.0.1"
    _search_checkbox_label = (
        "Uwzględnij też pozycje bez linku Fragrantica (automatyczne wyszukiwanie na fragrantica.pl/szukaj/)"
    )
    _delay_options = (
        ("5.0 s (Zalecany — bezpieczny dla Fragrantica)", 5000),
        ("7.0 s (Ostrożny — przy dużych listach)", 7000),
        ("10.0 s (Bardzo ostrożny)", 10000),
        ("3.5 s (Szybszy)", 3500),
    )
    _limit_label = "Limit:"
    _limit_options = (
        ("Wszystkie pasujące", 0),
        ("Pierwsze 25", 25),
        ("Pierwsze 50", 50),
        ("Pierwsze 100", 100),
    )
    _retry_btn_label = "🔄 Uruchom mostek ponownie"
    _start_btn_prefix = "🌸 Rozpocznij Auto-Sync Fragrantica"
    _all_synced_msg = "✓ Wszystkie pozycje w tym zakresie mają już uzupełnione dane Fragrantica."
    _no_direct_links_msg = (
        "Brak pozycji z zapisanym linkiem Fragrantica w tym trybie — "
        "zaznacz „Uwzględnij też pozycje bez linku Fragrantica”, aby wyszukać brakujące."
    )

    def _description_text(self) -> str:
        return (
            f"Otwiera JEDNĄ kartę w Twojej przeglądarce. Skrypt Tampermonkey (v{self._userscript_version}) "
            "odczytuje pełną stronę zapachu z Fragrantica.pl (oceny, nuty, akordy, pory roku, płeć), "
            "wysyła ją lokalnie do MojePerfumy i sam przechodzi do kolejnego zapachu."
        )

    def _script_hint_text(self) -> str:
        return (
            f"Pierwszy raz? Kliknij „Kopiuj kod skryptu v{self._userscript_version}”, "
            "w Tampermonkey wybierz „Utwórz nowy skrypt”, wklej kod i zapisz (Ctrl+S)."
        )

    def _build_scope_radios(self, layout: QVBoxLayout) -> None:
        self._rb_missing = QRadioButton("Tylko pozycje bez podstawowych danych Fragrantica (zalecane)")
        self._rb_missing.setChecked(True)
        self._rb_missing.toggled.connect(self._recompute_selection)

        self._rb_missing_details = QRadioButton("Pozycje z niepełnymi szczegółami (brak oceny / akordów / nut / sezonów / zdjęcia)")
        self._rb_missing_details.toggled.connect(self._recompute_selection)

        self._rb_all_refresh = QRadioButton("Wszystkie pozycje (pełne odświeżenie na Fragrantica)")
        self._rb_all_refresh.toggled.connect(self._recompute_selection)

        layout.addWidget(self._rb_missing)
        layout.addWidget(self._rb_missing_details)
        layout.addWidget(self._rb_all_refresh)

    def _collect_prefs(self) -> dict[str, object]:
        if self._rb_all_refresh.isChecked():
            scope = "all_refresh"
        elif self._rb_missing_details.isChecked():
            scope = "missing_details"
        else:
            scope = "missing_full"
        return {
            "delay_ms": int(self._delay_combo.currentData() or self._default_delay_ms),
            "batch_limit": int(self._limit_combo.currentData() or 0),
            "include_search": bool(self._chk_include_search.isChecked()),
            "all_refresh": scope == "all_refresh",
            "scope": scope,
        }

    def _apply_prefs(self, prefs: dict[str, object]) -> None:
        if "delay_ms" in prefs:
            idx = self._delay_combo.findData(int(prefs["delay_ms"]))  # type: ignore[arg-type]
            if idx >= 0:
                self._delay_combo.setCurrentIndex(idx)
        if "batch_limit" in prefs:
            idx = self._limit_combo.findData(int(prefs["batch_limit"]))  # type: ignore[arg-type]
            if idx >= 0:
                self._limit_combo.setCurrentIndex(idx)
        if "include_search" in prefs:
            self._chk_include_search.setChecked(bool(prefs["include_search"]))
        scope = str(prefs.get("scope") or "")
        if scope == "all_refresh" or (not scope and prefs.get("all_refresh") is True):
            self._rb_all_refresh.setChecked(True)
        elif scope == "missing_details":
            self._rb_missing_details.setChecked(True)
        else:
            self._rb_missing.setChecked(True)

    def _needs_sync(self, perfume: Perfume, *, all_refresh: bool) -> bool:
        if all_refresh:
            return True
        if hasattr(self, "_rb_missing_details") and self._rb_missing_details.isChecked():
            return _missing_fragrantica_details(perfume)
        return _missing_fragrantica_data(perfume)

    def _effective_url(self, perfume: Perfume) -> str:
        return _effective_fragrantica_url(perfume)

    def _build_query(self, perfume: Perfume) -> str:
        if perfume.brand and perfume.official_name and perfume.brand.casefold() not in perfume.official_name.casefold():
            return f"{perfume.brand} {perfume.official_name}".strip()
        if perfume.official_name and (not perfume.brand or perfume.brand.casefold() in perfume.official_name.casefold()):
            return perfume.official_name
        return perfume.display_title
