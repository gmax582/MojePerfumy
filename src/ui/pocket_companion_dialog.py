"""Dialog Kieszonkowego Katalogu Offline HTML oraz opcjonalnego serwera LAN Companion na telefon."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.lan_companion import LanCompanionServer
from src.models import Perfume
from src.pocket_html_exporter import save_pocket_html
from src.ui.widgets import copy_text_with_button_feedback, set_plain_text_format

_ALLOW_LAN_SETTING_KEY = "lan_companion_allow_lan"
_EXPORT_SCOPE_SETTING_KEY = "pocket_html_scope"
_INCLUDE_PRIVATE_SETTING_KEY = "pocket_include_private"
_REMEMBER_LAN_SETTING_KEY = "lan_companion_remember_endpoint"
_SAVED_PORT_SETTING_KEY = "lan_companion_saved_port"
_SAVED_TOKEN_SETTING_KEY = "lan_companion_saved_token"


class PocketCompanionDialog(QDialog):
    """Eksport offline .html na telefon oraz sterowanie opcjonalnym serwerem LAN Companion."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        companion: LanCompanionServer,
        *,
        profile_name: str = "",
        refresh_items_cb: Callable[[], Sequence[Perfume]] | None = None,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("📱 Kieszonkowy Katalog Offline HTML & Serwer LAN")
        self.resize(580, 420)
        self._perfumes = list(perfumes)
        self._companion = companion
        self._profile_name = profile_name
        self._refresh_items_cb = refresh_items_cb
        self._get_setting_cb = get_setting_cb
        self._set_setting_cb = set_setting_cb
        self._export_btn_label = "💾 Zapisz kieszonkowy katalog (.html)..."
        self._last_saved_html: Path | None = None
        self._export_reset_timer = QTimer(self)
        self._export_reset_timer.setSingleShot(True)
        self._export_reset_timer.timeout.connect(lambda: self._btn_export.setText(self._export_btn_label))
        self._build_ui()
        self._sync_status()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        hdr = QLabel("📱 Dostęp z telefonu (perfumeria i logowanie noszenia)")
        hdr.setProperty("sectionTitle", True)
        root.addWidget(hdr)

        # Sekcja 1: Offline HTML
        c1 = QFrame()
        c1.setProperty("card", "subtle")
        l1 = QVBoxLayout(c1)
        l1.addWidget(QLabel("1. Samowystarczalny plik HTML (100% offline, bez otwierania portów)"))
        desc1 = QLabel(
            "Wrzuć plik na telefon / dysk i otwórz w przeglądarce w Sephorze lub Douglasie: "
            "wyszukiwarka, Tier, nuty, tagi, ceny PH i kalkulator zł/100ml."
        )
        desc1.setProperty("muted", True)
        desc1.setWordWrap(True)
        l1.addWidget(desc1)

        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("Zakres eksportu:"))
        self._scope_combo = QComboBox()
        self._scope_combo.addItem("Wszystkie listy", "all")
        self._scope_combo.addItem("Tylko Kolekcja", "owned")
        self._scope_combo.addItem("Tylko Lista życzeń", "wishlist")
        self._scope_combo.addItem("Tylko Sklepy", "shop")
        if self._get_setting_cb is not None:
            saved_scope = (self._get_setting_cb(_EXPORT_SCOPE_SETTING_KEY, "all") or "all").strip()
            s_idx = self._scope_combo.findData(saved_scope)
            if s_idx >= 0:
                self._scope_combo.setCurrentIndex(s_idx)
        self._scope_count_lbl = set_plain_text_format(QLabel(""))
        self._scope_count_lbl.setProperty("muted", True)
        self._scope_combo.currentIndexChanged.connect(self._on_scope_changed)
        scope_row.addWidget(self._scope_combo, 1)
        scope_row.addWidget(self._scope_count_lbl)
        l1.addLayout(scope_row)

        self._chk_include_private = QCheckBox("Dołącz prywatne notatki, oceny, Tier, cenę i % płynu (odznacz do udostępnienia)")
        saved_priv = True
        if self._get_setting_cb is not None:
            saved_priv = self._get_setting_cb(_INCLUDE_PRIVATE_SETTING_KEY, "1") != "0"
        self._chk_include_private.setChecked(saved_priv)
        self._chk_include_private.toggled.connect(self._on_include_private_toggled)
        l1.addWidget(self._chk_include_private)

        export_row = QHBoxLayout()
        self._btn_export = QPushButton(self._export_btn_label)
        self._btn_export.setProperty("variant", "primary")
        self._btn_export.clicked.connect(self._on_export_html)
        self._btn_open_saved = QPushButton("📂 Otwórz HTML")
        self._btn_open_saved.hide()
        self._btn_open_saved.clicked.connect(self._on_open_saved_html)
        export_row.addWidget(self._btn_export, 1)
        export_row.addWidget(self._btn_open_saved)
        l1.addLayout(export_row)
        self._update_scope_count()

        self._export_status_lbl = set_plain_text_format(QLabel(""))
        self._export_status_lbl.setProperty("muted", True)
        self._export_status_lbl.setWordWrap(True)
        l1.addWidget(self._export_status_lbl)
        root.addWidget(c1)

        # Sekcja 2: Opcjonalny LAN Companion
        c2 = QFrame()
        c2.setProperty("card", "subtle")
        l2 = QVBoxLayout(c2)
        l2.addWidget(QLabel("2. Opcjonalny serwer LAN Companion (domyślnie wyłączony)"))
        self._chk_allow_lan = QCheckBox("Udostępnij w lokalnej sieci Wi-Fi (0.0.0.0, chronione losowym tokenem)")
        saved_lan = False
        if self._get_setting_cb is not None:
            saved_lan = self._get_setting_cb(_ALLOW_LAN_SETTING_KEY, "0") == "1"
        self._chk_allow_lan.setChecked(saved_lan)
        self._chk_allow_lan.toggled.connect(self._on_allow_lan_toggled)
        l2.addWidget(self._chk_allow_lan)

        self._chk_remember_endpoint = QCheckBox("Zapamiętaj port i token na tym komputerze (stała zakładka w telefonie)")
        saved_rem = False
        if self._get_setting_cb is not None:
            saved_rem = self._get_setting_cb(_REMEMBER_LAN_SETTING_KEY, "0") == "1"
        self._chk_remember_endpoint.setChecked(saved_rem)
        self._chk_remember_endpoint.toggled.connect(self._on_remember_endpoint_toggled)
        l2.addWidget(self._chk_remember_endpoint)

        url_row = QHBoxLayout()
        self._url_edit = QLineEdit()
        self._url_edit.setReadOnly(True)
        self._btn_copy_url = QPushButton("📋 Kopiuj adres")
        self._btn_copy_url.clicked.connect(self._on_copy_url)
        url_row.addWidget(self._url_edit, 1)
        url_row.addWidget(self._btn_copy_url)
        l2.addLayout(url_row)

        self._status_lbl = set_plain_text_format(QLabel(""))
        self._status_lbl.setProperty("muted", True)
        self._status_lbl.setWordWrap(True)
        l2.addWidget(self._status_lbl)

        srv_row = QHBoxLayout()
        self._btn_toggle_srv = QPushButton("▶ Uruchom serwer")
        self._btn_toggle_srv.clicked.connect(self._on_toggle_server)
        self._btn_refresh_snap = QPushButton("↻ Odśwież dane w serwerze")
        self._btn_refresh_snap.clicked.connect(self._on_refresh_snapshot)
        srv_row.addWidget(self._btn_toggle_srv, 1)
        srv_row.addWidget(self._btn_refresh_snap)
        l2.addLayout(srv_row)
        root.addWidget(c2)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1500)
        self._stats_timer.timeout.connect(self._sync_status)
        if self._companion.is_running:
            self._stats_timer.start()

    def _on_include_private_toggled(self, checked: bool) -> None:
        if self._set_setting_cb is not None:
            self._set_setting_cb(_INCLUDE_PRIVATE_SETTING_KEY, "1" if checked else "0")
        if self._companion.is_running:
            if self._refresh_items_cb is not None:
                self._perfumes = list(self._refresh_items_cb())
            self._companion.set_items_snapshot(self._perfumes, include_private=checked)
            self._sync_status()
            self._status_lbl.setText(self._status_lbl.text() + " · zaktualizowano widoczność danych")

    def _on_remember_endpoint_toggled(self, checked: bool) -> None:
        if self._set_setting_cb is not None:
            self._set_setting_cb(_REMEMBER_LAN_SETTING_KEY, "1" if checked else "0")
            if checked and self._companion.is_running:
                self._set_setting_cb(_SAVED_PORT_SETTING_KEY, str(self._companion.port))
                self._set_setting_cb(_SAVED_TOKEN_SETTING_KEY, self._companion.token)
            elif not checked:
                self._set_setting_cb(_SAVED_PORT_SETTING_KEY, "")
                self._set_setting_cb(_SAVED_TOKEN_SETTING_KEY, "")

    def _on_allow_lan_toggled(self, checked: bool) -> None:
        if self._set_setting_cb is not None:
            self._set_setting_cb(_ALLOW_LAN_SETTING_KEY, "1" if checked else "0")

    def _on_scope_changed(self) -> None:
        if self._set_setting_cb is not None:
            self._set_setting_cb(_EXPORT_SCOPE_SETTING_KEY, str(self._scope_combo.currentData() or "all"))
        self._update_scope_count()

    def _update_scope_count(self) -> None:
        scope = str(self._scope_combo.currentData() or "all")
        cnt = len(self._perfumes) if scope == "all" else sum(1 for p in self._perfumes if p.list_type == scope)
        if hasattr(self, "_scope_count_lbl"):
            self._scope_count_lbl.setText(f"({cnt} poz.)")
        if hasattr(self, "_btn_export"):
            self._btn_export.setEnabled(cnt > 0)

    def _on_open_saved_html(self) -> None:
        if self._last_saved_html is not None and self._last_saved_html.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_saved_html)))

    def _filtered_export_items(self) -> list[Perfume]:
        if self._refresh_items_cb is not None:
            self._perfumes = list(self._refresh_items_cb())
        scope = str(self._scope_combo.currentData() or "all")
        if scope == "all":
            return list(self._perfumes)
        return [p for p in self._perfumes if p.list_type == scope]

    def _on_export_html(self) -> None:
        items = self._filtered_export_items()
        if not items:
            self._export_status_lbl.setText("⚠ Brak pozycji w wybranym zakresie do eksportu.")
            return
        scope = str(self._scope_combo.currentData() or "all")
        fname = "moje_perfumy_kieszonkowy.html" if scope == "all" else f"moje_perfumy_{scope}.html"
        last_dir = str(self._get_setting_cb("export_last_dir", "") or "") if self._get_setting_cb is not None else ""
        default_name = str(Path(last_dir) / fname) if last_dir and Path(last_dir).is_dir() else fname
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz kieszonkowy katalog HTML", default_name, "HTML (*.html)")
        if not path:
            return
        if not path.lower().endswith((".html", ".htm")):
            path = f"{path}.html"
        if self._set_setting_cb is not None:
            self._set_setting_cb("export_last_dir", str(Path(path).parent))
        title = f"MojePerfumy — {self._profile_name}" if self._profile_name else "MojePerfumy — Kieszonkowy Katalog"
        incl_priv = self._chk_include_private.isChecked() if hasattr(self, "_chk_include_private") else True
        try:
            saved = save_pocket_html(items, path, title=title, include_private_notes=incl_priv)
        except OSError as exc:
            self._export_status_lbl.setText(f"⚠ Nie udało się zapisać pliku HTML: {exc}")
            return
        self._last_saved_html = Path(saved)
        if hasattr(self, "_btn_open_saved"):
            self._btn_open_saved.show()
        self._export_status_lbl.setText(f"✓ Zapisano {len(items)} pozycji do: {saved.name}")
        self._btn_export.setText("✓ Zapisano katalog HTML!")
        self._export_reset_timer.start(2500)

    def done(self, result: int) -> None:
        if hasattr(self, "_export_reset_timer") and self._export_reset_timer.isActive():
            self._export_reset_timer.stop()
        if hasattr(self, "_stats_timer") and self._stats_timer.isActive():
            self._stats_timer.stop()
        super().done(result)

    def _on_refresh_snapshot(self) -> None:
        if self._refresh_items_cb is not None:
            self._perfumes = list(self._refresh_items_cb())
        self._companion.set_items_snapshot(self._perfumes, include_private=self._chk_include_private.isChecked())
        self._sync_status()
        self._status_lbl.setText(self._status_lbl.text() + " · odświeżono dane")

    def _on_toggle_server(self) -> None:
        if self._companion.is_running:
            self._companion.stop()
            if hasattr(self, "_stats_timer") and self._stats_timer.isActive():
                self._stats_timer.stop()
            self._sync_status()
            return
        if self._refresh_items_cb is not None:
            self._perfumes = list(self._refresh_items_cb())
        self._companion.set_items_snapshot(self._perfumes, include_private=self._chk_include_private.isChecked())
        remember = hasattr(self, "_chk_remember_endpoint") and self._chk_remember_endpoint.isChecked()
        saved_port = 0
        saved_token = ""
        if remember and self._get_setting_cb is not None:
            try:
                raw_p = int(self._get_setting_cb(_SAVED_PORT_SETTING_KEY, "0") or "0")
                saved_port = raw_p if 1024 <= raw_p <= 65535 else 0
            except ValueError:
                saved_port = 0
            saved_token = str(self._get_setting_cb(_SAVED_TOKEN_SETTING_KEY, "") or "").strip()
        fell_back = False
        ok = self._companion.start(port=saved_port, allow_lan=self._chk_allow_lan.isChecked(), fixed_token=saved_token)
        if not ok and saved_port > 0:
            fell_back = True
            ok = self._companion.start(port=0, allow_lan=self._chk_allow_lan.isChecked(), fixed_token=saved_token)
        if ok and remember and self._set_setting_cb is not None:
            self._set_setting_cb(_SAVED_PORT_SETTING_KEY, str(self._companion.port))
            self._set_setting_cb(_SAVED_TOKEN_SETTING_KEY, self._companion.token)
        if ok and hasattr(self, "_stats_timer"):
            self._stats_timer.start()
        self._sync_status()
        if ok and fell_back:
            self._status_lbl.setText(
                self._status_lbl.text() + f" · ⚠ port {saved_port} był zajęty (nowy: {self._companion.port}, zaktualizuj zakładkę)"
            )
        elif not ok:
            self._status_lbl.setText("Status: błąd uruchomienia serwera (port zajęty lub brak uprawnień sieciowych)")

    def _on_copy_url(self) -> None:
        txt = self._url_edit.text().strip()
        if txt:
            copy_text_with_button_feedback(self._btn_copy_url, txt, feedback_text="✓ Skopiowano!", reset_text="📋 Kopiuj adres")

    def _sync_status(self) -> None:
        running = self._companion.is_running
        self._url_edit.setText(self._companion.access_url if running else "")
        self._btn_copy_url.setEnabled(running)
        self._btn_refresh_snap.setEnabled(running)
        self._chk_allow_lan.setEnabled(not running)
        self._btn_toggle_srv.setText("⏹ Zatrzymaj serwer" if running else "▶ Uruchom serwer")
        if running:
            count = len(self._companion.snapshot_items())
            req_cnt = int(getattr(self._companion, "request_count", 0) or 0)
            last_ev = str(getattr(self._companion, "last_event_text", "") or "")
            stats_part = f" · żądań: {req_cnt}" if req_cnt > 0 else ""
            if last_ev:
                stats_part += f" (ost.: {last_ev})"
            self._status_lbl.setText(f"Status: aktywny ({count} pozycji{stats_part}) — otwórz adres powyżej w przeglądarce")
        else:
            self._status_lbl.setText("Status: wyłączony")
