"""Okno diagnostyki i podglądu końcówki logów aplikacji."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.logging_config import get_log_file_path
from src.models import UserProfile
from src.ui.widgets import set_plain_text_format

if TYPE_CHECKING:
    from src.database import PerfumeDatabase


def _fmt_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def read_log_tail(log_path: Path, *, max_lines: int = 150, max_bytes: int = 65_536) -> str:
    """Czyta wyłącznie końcówkę pliku logu (bez ładowania całego pliku do pamięci RAM)."""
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
            lines = lines[1:]  # odrzuć potencjalnie uciętą pierwszą linię po seek
        return "\n".join(lines[-max_lines:]) or "(plik logu jest pusty)"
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._reset_circuit_cb = reset_circuit_blocks_cb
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
        self._chk_warn_only.toggled.connect(self._reload_log_view)
        btn_refresh_log = QPushButton("🔄 Odśwież log")
        btn_refresh_log.setAutoDefault(False)
        btn_refresh_log.clicked.connect(self._reload_log_view)
        self._btn_copy_diag = QPushButton("📋 Kopiuj raport")
        self._btn_copy_diag.setAutoDefault(False)
        self._btn_copy_diag.clicked.connect(self._copy_diagnostic_report)
        log_bar.addWidget(self._chk_warn_only)
        log_bar.addStretch()
        log_bar.addWidget(btn_refresh_log)
        log_bar.addWidget(self._btn_copy_diag)
        vl.addLayout(log_bar)

        self._viewer = QPlainTextEdit()
        self._viewer.setReadOnly(True)
        self._viewer.setStyleSheet('font-family: "Cascadia Code", "Consolas", monospace; font-size: 11px;')
        self._reload_log_view()
        vl.addWidget(self._viewer, 1)

        btns = QHBoxLayout()
        btn_folder = QPushButton("📂 Folder danych")
        btn_folder.setAutoDefault(False)
        btn_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_path.parent))))
        btns.addWidget(btn_folder)

        if self._reset_circuit_cb is not None:
            self._btn_reset_cb = QPushButton("🔓 Resetuj blokady sieci")
            self._btn_reset_cb.setAutoDefault(False)
            self._btn_reset_cb.setEnabled(bool(circuit_blocks))
            self._btn_reset_cb.setToolTip("Czyści aktywne blokady Circuit Breakera dla Fragrantica/Parfumo/PerfumeHub")
            self._btn_reset_cb.clicked.connect(self._on_reset_circuit_blocks)
            btns.addWidget(self._btn_reset_cb)

        self._btn_clean_imgs: QPushButton | None = None
        self._btn_vacuum: QPushButton | None = None
        if self._db is not None:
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

    def _reload_log_view(self) -> None:
        import re  # noqa: PLC0415

        raw = read_log_tail(self._log_path)
        if self._chk_warn_only.isChecked():
            rec_hdr_re = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+\[")
            kept: list[str] = []
            keep_current = False
            for ln in raw.splitlines():
                if rec_hdr_re.match(ln):
                    keep_current = any(lvl in ln for lvl in ("[WARNING]", "[ERROR]", "[CRITICAL]"))
                elif not kept and any(lvl in ln for lvl in ("WARNING", "ERROR", "CRITICAL")):
                    keep_current = True
                if keep_current:
                    kept.append(ln)
            self._viewer.setPlainText("\n".join(kept) or "(brak ostrzeżeń i błędów w końcówce logu)")
        else:
            self._viewer.setPlainText(raw)
        sb = self._viewer.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def _copy_diagnostic_report(self) -> None:
        from src.ui.widgets import copy_text_with_button_feedback  # noqa: PLC0415

        report = f"{self._info_lbl.text()}\n{self._storage_lbl.text()}\n\n--- LOG ---\n{self._viewer.toPlainText()}"
        copy_text_with_button_feedback(
            self._btn_copy_diag,
            report,
            feedback_text="✓ Skopiowano",
            reset_text="📋 Kopiuj raport",
        )

    def _on_reset_circuit_blocks(self) -> None:
        if self._reset_circuit_cb is None:
            return
        cleared = self._reset_circuit_cb()
        self._info_lbl.setText(f"{self._info_base} | Circuit Breaker: zresetowano ({cleared})")
        if hasattr(self, "_btn_reset_cb"):
            self._btn_reset_cb.setEnabled(False)

    def _refresh_storage_label(self, note: str = "") -> None:
        if self._db is None:
            self._storage_lbl.hide()
            return
        db_b, img_cnt, img_b = self._db.storage_stats()
        txt = f"Dysk: baza {_fmt_size(db_b)} · miniatury flakonów: {img_cnt} szt. ({_fmt_size(img_b)})"
        if note:
            txt += f"  —  {note}"
        self._storage_lbl.setText(txt)
        self._storage_lbl.show()

    def _set_maintenance_busy(self, busy: bool) -> None:
        if self._btn_clean_imgs is not None:
            self._btn_clean_imgs.setEnabled(not busy)
        if self._btn_vacuum is not None:
            self._btn_vacuum.setEnabled(not busy)

    def _on_cleanup_images(self) -> None:
        if self._db is None:
            return
        self._set_maintenance_busy(True)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            removed = self._db.cleanup_orphan_images(min_age_seconds=60)
            self._refresh_storage_label(f"✓ usunięto {removed} osieroconych zdjęć")
        except Exception as exc:  # noqa: BLE001 — bezpieczna granica slotu UI
            self._refresh_storage_label(f"⚠ Błąd czyszczenia zdjęć: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
            self._set_maintenance_busy(False)

    def _on_vacuum_db(self) -> None:
        if self._db is None:
            return
        self._set_maintenance_busy(True)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._db.vacuum_database()
            self._refresh_storage_label("✓ zoptymalizowano bazę (VACUUM)")
        except Exception as exc:  # noqa: BLE001
            self._refresh_storage_label(f"⚠ błąd VACUUM: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
            self._set_maintenance_busy(False)
