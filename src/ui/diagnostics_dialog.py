"""Okno diagnostyki i podglądu końcówki logów aplikacji."""

from __future__ import annotations

import platform
import re
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import PySide6
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src import __version__
from src.db_backup_mixin import cleanup_orphan_images_from_file, vacuum_database_file
from src.logging_config import get_log_file_path
from src.models import UserProfile
from src.text_utils import pl_plural
from src.ui.async_tasks import run_in_thread_pool
from src.ui.widgets import set_plain_text_format, show_plain_message

if TYPE_CHECKING:
    from src.database import PerfumeDatabase

_LOG_HDR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+\[([A-Z]+)\]")


def _fmt_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def read_log_tail(
    log_path: Path,
    *,
    max_lines: int = 150,
    max_bytes: int = 524_288,
    min_level: str = "",
    query: str = "",
) -> str:
    """Czyta końcówkę logu, filtrując poziom/frazę PRZED przycięciem do ``max_lines``."""
    if not log_path.is_file():
        return "Brak wpisów w logu — aplikacja nie odnotowała jeszcze ostrzeżeń ani błędów."
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if size > max_bytes and lines:
            lines = lines[1:]
        want_levels: set[str] | None = None
        if min_level == "WARNING":
            want_levels = {"WARNING", "ERROR", "CRITICAL"}
        elif min_level == "ERROR":
            want_levels = {"ERROR", "CRITICAL"}
        if want_levels is not None:
            kept: list[str] = []
            keep_cur = False
            for ln in lines:
                m_hdr = _LOG_HDR_RE.match(ln)
                if m_hdr is not None:
                    keep_cur = m_hdr.group(1) in want_levels
                elif not kept and any(f"[{lv}]" in ln for lv in want_levels):
                    keep_cur = True
                if keep_cur:
                    kept.append(ln)
            lines = kept
        q_cf = (query or "").strip().casefold()
        if q_cf:
            lines = [ln for ln in lines if q_cf in ln.casefold()]
        if not lines:
            if want_levels is not None or q_cf:
                return "(brak dopasowanych wpisów w przejrzanej końcówce logu)"
            return "(plik logu jest pusty)"
        return "\n".join(lines[-max_lines:])
    except OSError as exc:
        return f"Nie udało się odczytać pliku logu: {exc}"


class DiagnosticsDialog(QDialog):
    """Lekkie okno diagnostyczne: stan bazy, aktywne blokady Circuit Breakera i końcówka logu."""

    def __init__(
        self,
        *,
        db_path: Path,
        active_profile: UserProfile,
        profiles_count: int,
        owned_count: int,
        wishlist_count: int,
        circuit_blocks: dict[str, tuple[float, str]],
        shop_count: int = 0,
        shops_count: int = 0,
        db: PerfumeDatabase | None = None,
        reset_circuit_blocks_cb: Callable[[], int] | None = None,
        get_circuit_blocks_cb: Callable[[], dict[str, tuple[float, str]]] | None = None,
        protected_images_cb: Callable[[], set[str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._db_path = db_path
        self._protected_images_cb = protected_images_cb
        self._closed = False
        self._maintenance_busy = False
        self._maintenance_note = ""
        self._reset_circuit_cb = reset_circuit_blocks_cb
        self._get_circuit_blocks_cb = get_circuit_blocks_cb
        self._circuit_blocks = dict(circuit_blocks)
        self.setWindowTitle("Logi i diagnostyka — MojePerfumy")
        self.resize(780, 540)

        vl = QVBoxLayout(self)
        vl.setContentsMargins(16, 14, 16, 14)
        vl.setSpacing(10)

        if circuit_blocks:
            blocks_txt = "; ".join(f"{host}: {reason} (~{int(rem)}s)" for host, (rem, reason) in circuit_blocks.items())
        else:
            blocks_txt = "brak aktywnych blokad"

        fallback_dir = db_path.parent if str(db_path) != ":memory:" else None
        self._log_path = get_log_file_path(fallback_dir=fallback_dir)
        log_path = self._log_path

        if shops_count > 0:
            shop_part = f" | Sklepy: {shops_count} ({shop_count} poz.)"
        elif shop_count > 0:
            shop_part = f" | Sklepy: {shop_count}"
        else:
            shop_part = ""
        self._info_base = (
            f"Baza danych: {db_path}\n"
            f"Plik logu: {log_path}\n"
            f"Aktywny profil: {active_profile.name} (ID #{active_profile.id}) | Profili razem: {profiles_count}\n"
            f"Kolekcja: {owned_count} | Lista Życzeń: {wishlist_count}"
            + shop_part
        )
        self._info_lbl = set_plain_text_format(QLabel(f"{self._info_base} | Circuit Breaker: {blocks_txt}"))
        self._info_lbl.setProperty("muted", True)
        self._info_lbl.setWordWrap(True)
        vl.addWidget(self._info_lbl)

        self._storage_lbl = set_plain_text_format(QLabel(""))
        self._storage_lbl.setProperty("muted", True)
        self._storage_lbl.setWordWrap(True)
        vl.addWidget(self._storage_lbl)
        self._refresh_storage_label()

        log_bar = QHBoxLayout()
        self._chk_warn_only = QCheckBox("Tylko ostrzeżenia i błędy (WARNING / ERROR)")
        self._chk_warn_only.toggled.connect(self._on_warn_only_toggled)
        self._level_combo = QComboBox()
        self._level_combo.addItem("Poziom: wszystkie", "")
        self._level_combo.addItem("WARNING+", "WARNING")
        self._level_combo.addItem("ERROR+", "ERROR")
        self._level_combo.currentIndexChanged.connect(self._on_level_combo_changed)
        self._tail_combo = QComboBox()
        for n in (150, 500, 2000):
            self._tail_combo.addItem(f"Ostatnie {n}", n)
        self._tail_combo.currentIndexChanged.connect(self._reload_log_view)
        self._log_search = QLineEdit()
        self._log_search.setClearButtonEnabled(True)
        self._log_search.setMaximumWidth(200)
        self._log_search.setPlaceholderText("🔎 Filtruj log...")
        self._log_search.textChanged.connect(self._reload_log_view)
        btn_refresh_log = QPushButton("🔄 Odśwież log")
        btn_refresh_log.setAutoDefault(False)
        btn_refresh_log.clicked.connect(self._refresh_all)
        btn_save_log = QPushButton("💾 Zapisz log...")
        btn_save_log.setAutoDefault(False)
        btn_save_log.clicked.connect(self._on_save_log_file)
        self._btn_copy_diag = QPushButton("📋 Kopiuj raport")
        self._btn_copy_diag.setAutoDefault(False)
        self._btn_copy_diag.clicked.connect(self._copy_diagnostic_report)
        log_bar.addWidget(self._chk_warn_only)
        log_bar.addWidget(self._level_combo)
        log_bar.addWidget(self._tail_combo)
        log_bar.addWidget(self._log_search)
        log_bar.addStretch()
        log_bar.addWidget(btn_refresh_log)
        log_bar.addWidget(btn_save_log)
        log_bar.addWidget(self._btn_copy_diag)
        vl.addLayout(log_bar)

        if self._db is not None:
            self._chk_confirm_delete = QCheckBox("Potwierdzaj usuwanie pojedynczego perfuma (klawisz Delete / przycisk Usuń)")
            self._chk_confirm_delete.setChecked(self._db.get_setting("confirm_single_delete", "0") == "1")
            self._chk_confirm_delete.toggled.connect(
                lambda checked: self._db is not None and self._db.set_setting("confirm_single_delete", "1" if checked else "0")
            )
            vl.addWidget(self._chk_confirm_delete)

        self._viewer = QPlainTextEdit()
        self._viewer.setReadOnly(True)
        self._viewer.setStyleSheet('font-family: "Cascadia Code", "Consolas", monospace; font-size: 11px;')
        self._reload_log_view()
        vl.addWidget(self._viewer, 1)

        btns = QHBoxLayout()
        btn_folder = QPushButton("📂 Folder danych")
        btn_folder.setAutoDefault(False)
        btn_folder.clicked.connect(
            lambda: log_path.parent.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_path.parent)))
        )
        btns.addWidget(btn_folder)
        if self._db is not None and str(self._db.db_path) != ":memory:" and self._db.db_path.parent != log_path.parent:
            btn_db_folder = QPushButton("📂 Folder bazy")
            btn_db_folder.setAutoDefault(False)
            btn_db_folder.clicked.connect(
                lambda: self._db is not None
                and self._db.db_path.parent.is_dir()
                and QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._db.db_path.parent)))
            )
            btns.addWidget(btn_db_folder)

        if self._reset_circuit_cb is not None:
            self._btn_reset_cb = QPushButton("🔓 Resetuj blokady sieci")
            self._btn_reset_cb.setAutoDefault(False)
            self._btn_reset_cb.setEnabled(bool(circuit_blocks))
            self._btn_reset_cb.setToolTip("Czyści aktywne blokady Circuit Breakera dla Fragrantica/Parfumo/PerfumeHub")
            self._btn_reset_cb.clicked.connect(self._on_reset_circuit_blocks)
            btns.addWidget(self._btn_reset_cb)

        self._btn_integrity: QPushButton | None = None
        self._btn_clean_imgs: QPushButton | None = None
        self._btn_vacuum: QPushButton | None = None
        if self._db is not None:
            btn_integrity = QPushButton("🩺 Sprawdź integralność DB")
            btn_integrity.setAutoDefault(False)
            btn_integrity.setToolTip("Uruchamia PRAGMA integrity_check w trybie tylko do odczytu")
            btn_integrity.clicked.connect(self._on_check_integrity)
            self._btn_integrity = btn_integrity
            btns.addWidget(btn_integrity)
            btn_clean_imgs = QPushButton("🧹 Wyczyść nieużywane zdjęcia")
            btn_clean_imgs.setAutoDefault(False)
            btn_clean_imgs.setToolTip("Usuwa z data/images/ miniatury niepowiązane z żadnym perfumem")
            btn_clean_imgs.clicked.connect(self._on_cleanup_images)
            self._btn_clean_imgs = btn_clean_imgs
            btns.addWidget(btn_clean_imgs)

            btn_vacuum = QPushButton("⚡ Optymalizuj bazę (VACUUM)")
            btn_vacuum.setAutoDefault(False)
            btn_vacuum.setToolTip("Kompaktuje plik SQLite i odzyskuje wolne miejsce na dysku")
            btn_vacuum.clicked.connect(self._on_vacuum_db)
            self._btn_vacuum = btn_vacuum
            btns.addWidget(btn_vacuum)

        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.setProperty("variant", "primary")
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        vl.addLayout(btns)

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)

    def _format_circuit_blocks(self, blocks: dict[str, tuple[float, str]]) -> str:
        if not blocks:
            return "brak aktywnych blokad"
        return "; ".join(f"{host}: {reason} (~{int(rem)}s)" for host, (rem, reason) in blocks.items())

    def _refresh_circuit_label(self) -> None:
        if self._get_circuit_blocks_cb is not None:
            self._circuit_blocks = dict(self._get_circuit_blocks_cb())
        self._info_lbl.setText(f"{self._info_base} | Circuit Breaker: {self._format_circuit_blocks(self._circuit_blocks)}")
        if hasattr(self, "_btn_reset_cb"):
            self._btn_reset_cb.setEnabled(bool(self._circuit_blocks))

    def _refresh_all(self) -> None:
        self._reload_log_view()
        self._refresh_storage_label(self._maintenance_note if self._maintenance_busy else "")
        self._refresh_circuit_label()

    def _on_warn_only_toggled(self, checked: bool) -> None:
        if hasattr(self, "_level_combo"):
            cur_lvl = str(self._level_combo.currentData() or "")
            if not checked and cur_lvl in ("WARNING", "ERROR"):
                self._level_combo.blockSignals(True)
                self._level_combo.setCurrentIndex(0)
                self._level_combo.blockSignals(False)
            elif checked and not cur_lvl:
                idx = self._level_combo.findData("WARNING")
                if idx >= 0:
                    self._level_combo.blockSignals(True)
                    self._level_combo.setCurrentIndex(idx)
                    self._level_combo.blockSignals(False)
        self._reload_log_view()

    def _on_level_combo_changed(self) -> None:
        lvl = str(self._level_combo.currentData() or "")
        self._chk_warn_only.blockSignals(True)
        self._chk_warn_only.setChecked(lvl in ("WARNING", "ERROR"))
        self._chk_warn_only.blockSignals(False)
        self._reload_log_view()

    def _reload_log_view(self) -> None:
        lvl = str(self._level_combo.currentData() or "") if hasattr(self, "_level_combo") else ""
        if self._chk_warn_only.isChecked() and not lvl:
            lvl = "WARNING"
        max_lines = int(self._tail_combo.currentData() or 150) if hasattr(self, "_tail_combo") else 150
        query = self._log_search.text() if hasattr(self, "_log_search") else ""
        raw = read_log_tail(self._log_path, max_lines=max_lines, min_level=lvl, query=query)
        self._viewer.setPlainText(raw)
        sb = self._viewer.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _on_save_log_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz widok logu", "moje_perfumy_log.txt", "Pliki tekstowe (*.txt *.log)")
        if not path:
            return
        try:
            Path(path).write_text(self._viewer.toPlainText(), encoding="utf-8")
            self._refresh_storage_label(f"✓ zapisano log: {Path(path).name}")
        except OSError as exc:
            self._refresh_storage_label(f"⚠ Błąd zapisu logu: {exc}")

    def _copy_diagnostic_report(self) -> None:
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        env_bits = [
            f"MojePerfumy v{__version__}",
            f"Python {sys.version.split()[0]}",
            f"PySide6 {PySide6.__version__}",
            f"SQLite {sqlite3.sqlite_version}",
            f"OS {platform.platform()}",
        ]
        if self._db is not None:
            try:
                uv = int(self._db._conn.execute("PRAGMA user_version").fetchone()[0])
                env_bits.append(f"Schema v{uv}")
            except Exception:  # noqa: BLE001
                pass
        report = (
            "Środowisko: " + " · ".join(env_bits)
            + f"\n{self._info_lbl.text()}\n{self._storage_lbl.text()}\n\n--- LOG ---\n{self._viewer.toPlainText()}"
        )
        copy_text_with_button_feedback(
            self._btn_copy_diag,
            report,
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj raport",
        )

    def _on_check_integrity(self) -> None:
        if self._db is None or self._closed:
            return
        try:
            rows = self._db._conn.execute("PRAGMA integrity_check(5)").fetchall()
            res = ", ".join(str(r[0]) for r in rows if r)
            if res.lower() == "ok":
                self._refresh_storage_label("✓ PRAGMA integrity_check: OK")
            else:
                self._refresh_storage_label(f"⚠ PRAGMA integrity_check: {res}")
        except sqlite3.Error as exc:
            self._refresh_storage_label(f"⚠ Błąd integrity_check: {exc}")

    def _on_reset_circuit_blocks(self) -> None:
        if self._reset_circuit_cb is None:
            return
        cleared = self._reset_circuit_cb()
        self._circuit_blocks = {}
        self._info_lbl.setText(f"{self._info_base} | Circuit Breaker: zresetowano ({cleared})")
        if hasattr(self, "_btn_reset_cb"):
            self._btn_reset_cb.setEnabled(False)

    def _refresh_storage_label(self, note: str = "") -> None:
        if self._db is None:
            self._storage_lbl.hide()
            return
        try:
            db_b, img_cnt, img_b = self._db.storage_stats()
            txt = f"Dysk: baza {_fmt_size(db_b)} · miniatury flakonów: {img_cnt} szt. ({_fmt_size(img_b)})"
        except Exception as exc:  # noqa: BLE001 — bezpieczna granica slotu UI
            txt = f"Dysk: błąd odczytu statystyk ({exc})"
        if note:
            txt += f"  —  {note}"
        self._storage_lbl.setText(txt)
        self._storage_lbl.show()

    def _set_maintenance_busy(self, busy: bool, note: str = "") -> None:
        self._maintenance_busy = busy
        self._maintenance_note = note if busy else ""
        if self._btn_integrity is not None:
            self._btn_integrity.setEnabled(not busy)
        if self._btn_clean_imgs is not None:
            self._btn_clean_imgs.setEnabled(not busy)
        if self._btn_vacuum is not None:
            self._btn_vacuum.setEnabled(not busy)

    def _on_cleanup_images(self) -> None:
        if self._db is None or self._closed:
            return
        db_path = self._db.db_path
        images_dir = self._db.images_dir
        protected = set(self._protected_images_cb()) if self._protected_images_cb is not None else set()
        if str(db_path) != ":memory:" and images_dir.is_dir():
            from src.db_backup_mixin import _normalize_image_name, find_orphan_image_files  # noqa: PLC0415

            referenced = {
                _normalize_image_name(str(row[0]))
                for row in self._db._conn.execute("SELECT image_local_path FROM perfumes WHERE image_local_path != ''").fetchall()
                if row[0]
            } | {_normalize_image_name(n) for n in protected if n}
            orphan_files = find_orphan_image_files(images_dir, referenced, min_age_seconds=3600)
            cand_cnt = len(orphan_files)
            cand_bytes = 0
            for fp in orphan_files:
                try:
                    cand_bytes += fp.stat().st_size
                except OSError:
                    continue
            if cand_cnt == 0:
                self._refresh_storage_label("✓ brak osieroconych zdjęć do usunięcia")
                return
            word = pl_plural(cand_cnt, "osierocone zdjęcie", "osierocone zdjęcia", "osieroconych zdjęć")
            reply = show_plain_message(
                self,
                "Wyczyścić nieużywane zdjęcia?",
                f"Znaleziono {cand_cnt} {word} (łącznie {_fmt_size(cand_bytes)}).\n"
                "Pliki te nie są powiązane z żadnym perfumem i mają co najmniej 1 godzinę. Usunąć?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        busy_note = "⏳ trwa wyszukiwanie osieroconych zdjęć…"
        self._set_maintenance_busy(True, busy_note)
        self._refresh_storage_label(busy_note)
        if str(db_path) == ":memory:":
            try:
                removed = self._db.cleanup_orphan_images(protected_names=protected, min_age_seconds=3600)
                word = pl_plural(removed, "osierocone zdjęcie", "osierocone zdjęcia", "osieroconych zdjęć")
                self._refresh_storage_label(f"✓ usunięto {removed} {word}")
            except Exception as exc:  # noqa: BLE001 — bezpieczna granica slotu UI
                self._refresh_storage_label(f"⚠ Błąd czyszczenia zdjęć: {exc}")
            finally:
                self._set_maintenance_busy(False)
            return

        def _on_ok(removed: object) -> None:
            if self._closed:
                return
            cnt = int(removed)
            word = pl_plural(cnt, "osierocone zdjęcie", "osierocone zdjęcia", "osieroconych zdjęć")
            self._set_maintenance_busy(False)
            self._refresh_storage_label(f"✓ usunięto {cnt} {word}")

        def _on_err(msg: str) -> None:
            if self._closed:
                return
            self._set_maintenance_busy(False)
            self._refresh_storage_label(f"⚠ Błąd czyszczenia zdjęć: {msg}")

        run_in_thread_pool(
            lambda: cleanup_orphan_images_from_file(
                db_path,
                images_dir,
                protected_names=protected,
                min_age_seconds=3600,
            ),
            on_success=_on_ok,
            on_error=_on_err,
            parent=self,
        )

    def _on_vacuum_db(self) -> None:
        if self._db is None or self._closed:
            return
        db_path = self._db.db_path
        busy_note = "⏳ trwa optymalizacja bazy (VACUUM)…"
        self._set_maintenance_busy(True, busy_note)
        self._refresh_storage_label(busy_note)
        if str(db_path) == ":memory:":
            try:
                self._db.vacuum_database()
                self._refresh_storage_label("✓ zoptymalizowano bazę (VACUUM)")
            except Exception as exc:  # noqa: BLE001
                self._refresh_storage_label(f"⚠ błąd VACUUM: {exc}")
            finally:
                self._set_maintenance_busy(False)
            return

        def _on_ok(_res: object) -> None:
            if self._closed:
                return
            self._set_maintenance_busy(False)
            self._refresh_storage_label("✓ zoptymalizowano bazę (VACUUM)")

        def _on_err(msg: str) -> None:
            if self._closed:
                return
            self._set_maintenance_busy(False)
            self._refresh_storage_label(f"⚠ błąd VACUUM: {msg}")

        run_in_thread_pool(
            lambda: vacuum_database_file(db_path),
            on_success=_on_ok,
            on_error=_on_err,
            parent=self,
        )
