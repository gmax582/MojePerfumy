"""Okna dialogowe profili użytkowników: ekran wyboru profilu, edytor profilu i weryfikacja PIN-u."""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.database import PerfumeDatabase
from src.models import UserProfile
from src.profiles import (
    DEFAULT_AVATAR_COLOR,
    MAX_PIN_HINT_LEN,
    MAX_PROFILE_NAME_LEN,
    PROFILE_AVATAR_COLORS,
    PROFILE_AVATAR_ICONS,
    validate_pin,
)
from src.ui.profile_widgets import AddProfileTileCard, ProfileAvatarWidget, ProfileTileCard
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import FlowLayout, clear_layout_widgets, set_plain_text_format, show_plain_message


class PinPromptDialog(QDialog):
    """Kompaktowe okno weryfikacji PIN-u lub hasła dla chronionego profilu."""

    def __init__(
        self,
        profile: UserProfile,
        verify_cb: Callable[[str], bool],
        *,
        title: str = "Zabezpieczony profil",
        heading: str | None = None,
        action_label: str = "Odblokuj",
        lockout_remaining_cb: Callable[[], float] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._profile = profile
        self._verify_cb = verify_cb
        self._lockout_remaining_cb = lockout_remaining_cb
        self.verified_pin = ""

        self.setWindowTitle(title)
        self.setFixedWidth(380)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)

        avatar = ProfileAvatarWidget(
            color=profile.avatar_color,
            icon=profile.avatar_icon,
            initials=profile.initials,
            diameter=54,
            border_color=palette.accent,
        )
        root.addWidget(avatar, 0, Qt.AlignmentFlag.AlignHCenter)

        hdr = set_plain_text_format(QLabel(heading or f"Zaloguj się jako {profile.name}"))
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.setStyleSheet("font-size: 16px; font-weight: 700; background: transparent;")
        root.addWidget(hdr)

        if profile.pin_hint:
            hint_lbl = set_plain_text_format(QLabel(f"💡 Podpowiedź: {profile.pin_hint}"))
            hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint_lbl.setProperty("muted", True)
            hint_lbl.setWordWrap(True)
            hint_lbl.setStyleSheet("font-size: 12px; background: transparent;")
            root.addWidget(hint_lbl)

        input_row = QHBoxLayout()
        input_row.setSpacing(6)
        self._pin_edit = QLineEdit()
        self._pin_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._pin_edit.setPlaceholderText("Wpisz PIN lub hasło...")
        self._pin_edit.textChanged.connect(lambda _: self._err_lbl.hide())

        self._btn_eye = QPushButton("👁")
        self._btn_eye.setProperty("variant", "icon")
        self._btn_eye.setCheckable(True)
        self._btn_eye.setAutoDefault(False)
        self._btn_eye.setFixedSize(36, 30)
        self._btn_eye.setToolTip("Pokaż / ukryj PIN")
        self._btn_eye.toggled.connect(self._toggle_visibility)

        input_row.addWidget(self._pin_edit, 1)
        input_row.addWidget(self._btn_eye)
        root.addLayout(input_row)

        self._err_lbl = set_plain_text_format(QLabel("Nieprawidłowy PIN lub hasło. Spróbuj ponownie."))
        self._err_lbl.setProperty("tone", "danger")
        self._err_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._err_lbl.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
        self._err_lbl.hide()
        root.addWidget(self._err_lbl)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self._btn_ok = QPushButton(action_label)
        self._btn_ok.setProperty("variant", "primary")
        self._btn_ok.setDefault(True)
        self._btn_ok.clicked.connect(self._on_submit)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_ok)
        root.addLayout(btns)

        self._lockout_timer = QTimer(self)
        self._lockout_timer.setInterval(250)
        self._lockout_timer.timeout.connect(self._sync_lockout_ui)
        self._sync_lockout_ui()

        self._pin_edit.setFocus()

    def _toggle_visibility(self, visible: bool) -> None:
        self._pin_edit.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)

    def _sync_lockout_ui(self) -> float:
        if self._lockout_remaining_cb is None:
            return 0.0
        rem = float(self._lockout_remaining_cb())
        if rem > 0.0:
            secs = max(1, math.ceil(rem))
            self._err_lbl.setText(f"Zbyt wiele nieudanych prób — odczekaj {secs} s.")
            self._err_lbl.show()
            self._btn_ok.setEnabled(False)
            if not self._lockout_timer.isActive():
                self._lockout_timer.start()
            return rem
        if self._lockout_timer.isActive():
            self._lockout_timer.stop()
            self._err_lbl.hide()
        self._btn_ok.setEnabled(True)
        return 0.0

    def done(self, result: int) -> None:
        self._lockout_timer.stop()
        super().done(result)

    def _on_submit(self) -> None:
        if self._sync_lockout_ui() > 0.0:
            return
        candidate = self._pin_edit.text()
        if not candidate:
            self._err_lbl.setText("Wpisz PIN lub hasło.")
            self._err_lbl.show()
            self._pin_edit.setFocus()
            return
        if self._verify_cb(candidate):
            self.verified_pin = candidate
            self.accept()
            return
        if self._sync_lockout_ui() > 0.0:
            self._pin_edit.selectAll()
            self._pin_edit.setFocus()
            return
        self._err_lbl.setText("Nieprawidłowy PIN lub hasło. Spróbuj ponownie.")
        self._err_lbl.show()
        self._pin_edit.selectAll()
        self._pin_edit.setFocus()


def prompt_pin_if_needed(
    db: PerfumeDatabase,
    profile: UserProfile,
    *,
    title: str = "Zabezpieczony profil",
    heading: str | None = None,
    action_label: str = "Odblokuj",
    palette: ThemePalette = DARK_PALETTE,
    parent: QWidget | None = None,
) -> bool:
    """Wspólny helper weryfikacji PIN-u dla profilu (zwraca True jeśli brak PIN-u lub podano poprawny)."""
    if not profile.has_pin or profile.id is None:
        return True
    pid = int(profile.id)
    dlg = PinPromptDialog(
        profile,
        lambda cand: db.verify_profile_pin(pid, cand),
        title=title,
        heading=heading,
        action_label=action_label,
        lockout_remaining_cb=lambda: db.pin_lockout_remaining(pid),
        palette=palette,
        parent=parent,
    )
    return dlg.exec() == QDialog.DialogCode.Accepted


class ProfileEditorDialog(QDialog):
    """Okno tworzenia nowego profilu domownika lub edycji istniejącego profilu."""

    def __init__(
        self,
        db: PerfumeDatabase,
        *,
        profile: UserProfile | None = None,
        palette: ThemePalette = DARK_PALETTE,
        preverified_pin: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._profile = profile
        self._palette = palette
        self._is_edit = profile is not None
        self._preverified_pin = bool(preverified_pin)
        self._saved_pin_hint: str = (profile.pin_hint or "") if profile else ""
        self._change_pin_hint_draft: str = ""
        self.saved_profile: UserProfile | None = None

        self._selected_color = profile.avatar_color if profile else DEFAULT_AVATAR_COLOR
        self._selected_icon = profile.avatar_icon if profile else ""
        self._has_existing_pin = bool(self._profile and self._profile.has_pin)
        self._current_pin_edit: QLineEdit | None = None

        self.setWindowTitle(f"Edytuj profil — {profile.name}" if profile else "Dodaj nowy profil domownika")
        self.setMinimumSize(470, 440)
        self.resize(520, 620)
        self.setModal(True)
        self._build_ui()
        self._refresh_preview()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(236)
        form_host = QWidget()
        form_host.setObjectName("ProfileFormHost")
        form_host.setStyleSheet("#ProfileFormHost { background: transparent; }")
        form_layout = QVBoxLayout(form_host)
        form_layout.setContentsMargins(4, 4, 4, 4)
        form_layout.setSpacing(14)

        self._build_preview_section(form_layout)
        self._build_avatar_pickers(form_layout)
        self._build_theme_picker(form_layout)
        self._build_pin_section(form_layout)
        form_layout.addStretch()
        scroll.setWidget(form_host)
        root.addWidget(scroll, 1)

        self._update_pin_fields_visibility()

        self._err_lbl = set_plain_text_format(QLabel(""))
        self._err_lbl.setProperty("tone", "danger")
        self._err_lbl.setWordWrap(True)
        self._err_lbl.setStyleSheet("font-size: 12px; font-weight: 600; background: transparent;")
        self._err_lbl.hide()
        root.addWidget(self._err_lbl)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btn_cancel = QPushButton("Anuluj")
        btn_cancel.setAutoDefault(False)
        btn_cancel.clicked.connect(self.reject)
        self._btn_save = QPushButton("Zapisz zmiany" if self._is_edit else "Utwórz profil")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.setDefault(True)
        self._btn_save.clicked.connect(self._on_save)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(self._btn_save)
        root.addLayout(btns)

        self._name_edit.setFocus()
        self._name_edit.selectAll()

    def _build_preview_section(self, root: QVBoxLayout) -> None:
        preview_card = QFrame()
        preview_card.setProperty("card", "subtle")
        pl = QHBoxLayout(preview_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(14)

        self._avatar_preview = ProfileAvatarWidget(
            color=self._selected_color,
            icon=self._selected_icon,
            initials=(self._profile.initials if self._profile else "?"),
            diameter=64,
            border_color=self._palette.accent,
        )
        pl.addWidget(self._avatar_preview)

        name_box = QVBoxLayout()
        name_box.setSpacing(4)
        n_lbl = QLabel("Nazwa profilu")
        n_lbl.setProperty("cardHeader", True)
        self._name_edit = QLineEdit(self._profile.name if self._profile else "")
        self._name_edit.setMaxLength(MAX_PROFILE_NAME_LEN)
        self._name_edit.setPlaceholderText("np. Mama, Kuba, Kasia, Tata...")
        self._name_edit.textChanged.connect(self._refresh_preview)
        self._name_edit.textChanged.connect(self._clear_error)
        name_box.addWidget(n_lbl)
        name_box.addWidget(self._name_edit)
        pl.addLayout(name_box, 1)
        root.addWidget(preview_card)

    def _build_avatar_pickers(self, root: QVBoxLayout) -> None:
        col_lbl = QLabel("Kolor awatara")
        col_lbl.setProperty("cardHeader", True)
        root.addWidget(col_lbl)

        swatch_row = QHBoxLayout()
        swatch_row.setSpacing(8)
        self._color_group = QButtonGroup(self)
        self._color_group.setExclusive(True)
        self._swatch_buttons: dict[str, QPushButton] = {}
        for hex_col in PROFILE_AVATAR_COLORS:
            btn = QPushButton()
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setFixedSize(30, 30)
            btn.setToolTip(f"Kolor awatara: {hex_col}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(hex_col.upper() == self._selected_color.upper())
            btn.clicked.connect(lambda _=False, c=hex_col: self._pick_color(c))
            self._color_group.addButton(btn)
            self._swatch_buttons[hex_col] = btn
            swatch_row.addWidget(btn)
        swatch_row.addStretch()
        root.addLayout(swatch_row)
        self._update_swatch_styles()

        icon_lbl = QLabel("Ikona lub inicjały")
        icon_lbl.setProperty("cardHeader", True)
        root.addWidget(icon_lbl)

        icon_holder = QWidget()
        icon_holder.setStyleSheet("background: transparent;")
        icon_flow = FlowLayout(icon_holder, margin=0, h_spacing=6, v_spacing=6)
        self._icon_group = QButtonGroup(self)
        self._icon_group.setExclusive(True)
        self._icon_buttons: dict[str, QPushButton] = {}
        for icon in PROFILE_AVATAR_ICONS:
            label = "AB (Inicjały)" if icon == "" else icon
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setProperty("variant", "chip")
            btn.setToolTip("Użyj inicjałów" if icon == "" else f"Ikona awatara: {icon}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(icon == self._selected_icon)
            btn.clicked.connect(lambda _=False, ic=icon: self._pick_icon(ic))
            self._icon_group.addButton(btn)
            self._icon_buttons[icon] = btn
            icon_flow.addWidget(btn)
        root.addWidget(icon_holder)

    def _build_theme_picker(self, root: QVBoxLayout) -> None:
        theme_row = QHBoxLayout()
        theme_row.setSpacing(10)
        th_lbl = QLabel("Domyślny motyw profilu:")
        th_lbl.setProperty("muted", True)
        self._theme_combo = QComboBox()
        self._theme_combo.addItem("🌙 Ciemny (Dark Obsidian Gold)", "dark")
        self._theme_combo.addItem("☀ Jasny (Light Ivory Atelier)", "light")
        init_theme = self._profile.theme if self._profile else self._palette.name
        self._theme_combo.setCurrentIndex(1 if init_theme == "light" else 0)
        theme_row.addWidget(th_lbl)
        theme_row.addWidget(self._theme_combo, 1)
        root.addLayout(theme_row)

    @staticmethod
    def _make_pin_edit(placeholder: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setMinimumHeight(34)
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText(placeholder)
        return edit

    def _build_pin_section(self, root: QVBoxLayout) -> None:
        sec_card = QFrame()
        sec_card.setProperty("card", "subtle")
        sl = QVBoxLayout(sec_card)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(8)

        if self._has_existing_pin:
            sec_hdr = QLabel("🔒 Profil jest zabezpieczony PIN-em / hasłem")
            sec_hdr.setStyleSheet("font-size: 12px; font-weight: 700; background: transparent;")
            sl.addWidget(sec_hdr)

            self._pin_action_combo = QComboBox()
            self._pin_action_combo.addItem("Zachowaj obecny PIN / hasło", "keep")
            self._pin_action_combo.addItem("Zmień PIN / hasło", "change")
            self._pin_action_combo.addItem("Usuń zabezpieczenie PIN-em", "remove")
            self._pin_action_combo.currentIndexChanged.connect(self._update_pin_fields_visibility)
            sl.addWidget(self._pin_action_combo)

            self._current_pin_edit = self._make_pin_edit("Wpisz obecny PIN / hasło...")
            self._new_pin_edit = self._make_pin_edit("Nowy PIN lub hasło...")
            self._confirm_pin_edit = self._make_pin_edit("Powtórz nowy PIN lub hasło...")
            sl.addWidget(self._current_pin_edit)
            sl.addWidget(self._new_pin_edit)
            sl.addWidget(self._confirm_pin_edit)

            self._hint_edit = QLineEdit(self._profile.pin_hint if self._profile else "")
            self._hint_edit.setPlaceholderText("Podpowiedź do PIN-u (opcjonalnie)...")
        else:
            self._chk_pin = QCheckBox("🔒 Zabezpiecz ten profil PIN-em lub hasłem (opcjonalnie)")
            self._chk_pin.toggled.connect(self._update_pin_fields_visibility)
            sl.addWidget(self._chk_pin)

            self._new_pin_edit = self._make_pin_edit("Wpisz PIN (np. 4 cyfry) lub hasło...")
            self._confirm_pin_edit = self._make_pin_edit("Powtórz PIN lub hasło...")
            sl.addWidget(self._new_pin_edit)
            sl.addWidget(self._confirm_pin_edit)

            self._hint_edit = QLineEdit()
            self._hint_edit.setPlaceholderText("Podpowiedź do PIN-u (opcjonalnie, np. rok urodzenia psa)...")

        self._hint_edit.setMinimumHeight(34)
        self._hint_edit.setMaxLength(MAX_PIN_HINT_LEN)
        sl.addWidget(self._hint_edit)

        for edit in (self._current_pin_edit, self._new_pin_edit, self._confirm_pin_edit, self._hint_edit):
            if edit is not None:
                edit.textChanged.connect(self._clear_error)

        self._chk_show_pin = QCheckBox("👁 Pokaż wpisywany PIN / hasło")
        self._chk_show_pin.toggled.connect(self._toggle_pin_visibility)
        sl.addWidget(self._chk_show_pin)

        root.addWidget(sec_card)

    def _toggle_pin_visibility(self, visible: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        for edit in (self._current_pin_edit, self._new_pin_edit, self._confirm_pin_edit):
            if edit is not None:
                edit.setEchoMode(mode)

    def _update_swatch_styles(self) -> None:
        ring = self._palette.text
        for hex_col, btn in self._swatch_buttons.items():
            selected = hex_col.upper() == self._selected_color.upper()
            border = f"3px solid {ring}" if selected else f"1px solid {self._palette.border_strong}"
            btn.setStyleSheet(
                f"background-color: {hex_col}; border: {border}; border-radius: 15px; padding: 0px;"
            )

    def _pick_color(self, hex_col: str) -> None:
        self._selected_color = hex_col
        if hex_col in self._swatch_buttons:
            self._swatch_buttons[hex_col].setChecked(True)
        self._update_swatch_styles()
        self._refresh_preview()

    def _pick_icon(self, icon: str) -> None:
        self._selected_icon = icon
        if icon in self._icon_buttons:
            self._icon_buttons[icon].setChecked(True)
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        tmp = UserProfile(
            name=self._name_edit.text().strip() or "?",
            avatar_color=self._selected_color,
            avatar_icon=self._selected_icon,
        )
        self._avatar_preview.set_avatar(
            color=tmp.avatar_color,
            icon=tmp.avatar_icon,
            initials=tmp.initials,
        )

    def _update_pin_fields_visibility(self) -> None:
        if self._has_existing_pin:
            mode = self._pin_action_combo.currentData()
            show_any_pin = mode in ("change", "remove") and not self._preverified_pin
            if self._current_pin_edit is not None:
                self._current_pin_edit.setVisible(show_any_pin)
            self._new_pin_edit.setVisible(mode == "change")
            self._confirm_pin_edit.setVisible(mode == "change")
            self._hint_edit.setVisible(mode in ("keep", "change"))
            if mode == "change":
                if not self._hint_edit.placeholderText().startswith("Nowa "):
                    self._saved_pin_hint = self._hint_edit.text()
                self._hint_edit.setPlaceholderText("Nowa podpowiedź do nowego PIN-u (zostaw puste, by usunąć starą)...")
                self._hint_edit.setText(self._change_pin_hint_draft)
            elif mode == "keep":
                if self._hint_edit.placeholderText().startswith("Nowa "):
                    self._change_pin_hint_draft = self._hint_edit.text()
                self._hint_edit.setPlaceholderText("Podpowiedź do PIN-u (opcjonalnie)...")
                self._hint_edit.setText(self._saved_pin_hint)
            self._chk_show_pin.setVisible(show_any_pin or mode == "change")
        else:
            enabled = self._chk_pin.isChecked()
            self._new_pin_edit.setVisible(enabled)
            self._confirm_pin_edit.setVisible(enabled)
            self._hint_edit.setVisible(enabled)
            self._chk_show_pin.setVisible(enabled)

    def _clear_error(self) -> None:
        if hasattr(self, "_err_lbl"):
            self._err_lbl.hide()

    def _show_error(self, msg: str) -> None:
        self._err_lbl.setText(msg)
        self._err_lbl.show()

    def _start_lockout_countdown(self, pid: int, rem: float) -> None:
        from PySide6.QtCore import QTimer  # noqa: PLC0415

        self._lockout_pid = pid
        if not hasattr(self, "_lockout_timer"):
            self._lockout_timer = QTimer(self)
            self._lockout_timer.setInterval(500)
            self._lockout_timer.timeout.connect(self._tick_lockout_countdown)
        self._show_error(f"Zbyt wiele nieudanych prób PIN — odczekaj {max(1, math.ceil(rem))} s.")
        if hasattr(self, "_btn_save"):
            self._btn_save.setEnabled(False)
        self._lockout_timer.start()

    def _tick_lockout_countdown(self) -> None:
        pid = getattr(self, "_lockout_pid", None)
        if pid is None:
            self._lockout_timer.stop()
            if hasattr(self, "_btn_save"):
                self._btn_save.setEnabled(True)
            return
        rem = self._db.pin_lockout_remaining(pid)
        if rem <= 0.0:
            self._lockout_timer.stop()
            self._clear_error()
            if hasattr(self, "_btn_save"):
                self._btn_save.setEnabled(True)
            return
        self._show_error(f"Zbyt wiele nieudanych prób PIN — odczekaj {max(1, math.ceil(rem))} s.")

    def done(self, result: int) -> None:
        if hasattr(self, "_lockout_timer") and self._lockout_timer.isActive():
            self._lockout_timer.stop()
        super().done(result)

    def _validate_new_pin_pair(self, empty_msg: str, mismatch_msg: str) -> str | None:
        cand = self._new_pin_edit.text()
        if not cand:
            self._show_error(empty_msg)
            return None
        try:
            validate_pin(cand)
        except ValueError as exc:
            self._show_error(str(exc))
            return None
        if cand != self._confirm_pin_edit.text():
            self._show_error(mismatch_msg)
            return None
        return cand

    def _resolve_edit_pin_fields(self, pid: int) -> tuple[bool, str | None, bool, str | None]:
        """Waliduje zmiany PIN-u przy edycji profilu. Zwraca (ok, new_pin, clear_pin, pin_hint)."""
        if self._has_existing_pin:
            if self._current_pin_edit is None:
                self._show_error("Brak pola obecnego PIN-u.")
                return False, None, False, None
            mode = self._pin_action_combo.currentData()
            if mode == "keep":
                return True, None, False, self._hint_edit.text()
            if not self._preverified_pin:
                rem = self._db.pin_lockout_remaining(pid)
                if rem > 0.0:
                    self._start_lockout_countdown(pid, rem)
                    return False, None, False, None
                if not self._db.verify_profile_pin(pid, self._current_pin_edit.text()):
                    rem_after = self._db.pin_lockout_remaining(pid)
                    if rem_after > 0.0:
                        self._start_lockout_countdown(pid, rem_after)
                    else:
                        self._show_error("Obecny PIN / hasło jest nieprawidłowe.")
                    return False, None, False, None
            if mode == "remove":
                return True, None, True, None
            cand = self._validate_new_pin_pair("Wpisz nowy PIN lub hasło.", "Nowe PIN-y / hasła nie są identyczne.")
            if cand is None:
                return False, None, False, None
            return True, cand, False, self._hint_edit.text()

        if self._chk_pin.isChecked():
            cand = self._validate_new_pin_pair(
                "Wpisz PIN/hasło albo odznacz opcję zabezpieczenia.",
                "Podane PIN-y / hasła nie są identyczne.",
            )
            if cand is None:
                return False, None, False, None
            return True, cand, False, self._hint_edit.text()

        return True, None, False, None

    def _on_save(self) -> None:
        self._err_lbl.hide()
        name = self._name_edit.text()
        theme = str(self._theme_combo.currentData() or "dark")

        try:
            if not self._is_edit:
                pin = ""
                hint = ""
                if self._chk_pin.isChecked():
                    cand = self._validate_new_pin_pair(
                        "Wpisz PIN/hasło albo odznacz opcję zabezpieczenia.",
                        "Podane PIN-y / hasła nie są identyczne.",
                    )
                    if cand is None:
                        return
                    pin = cand
                    hint = self._hint_edit.text()
                self.saved_profile = self._db.create_profile(
                    name,
                    avatar_icon=self._selected_icon,
                    avatar_color=self._selected_color,
                    theme=theme,
                    pin=pin,
                    pin_hint=hint,
                )
            else:
                if self._profile is None or self._profile.id is None:
                    self._show_error("Nieprawidłowy profil do edycji.")
                    return
                pid = int(self._profile.id)
                ok, new_pin, clear_pin, pin_hint = self._resolve_edit_pin_fields(pid)
                if not ok:
                    return
                self.saved_profile = self._db.update_profile(
                    pid,
                    name=name,
                    avatar_icon=self._selected_icon,
                    avatar_color=self._selected_color,
                    theme=theme,
                    new_pin=new_pin,
                    clear_pin=clear_pin,
                    pin_hint=pin_hint,
                )
        except ValueError as exc:
            self._show_error(str(exc))
            return

        self.accept()


def confirm_and_delete_profile(
    db: PerfumeDatabase,
    profile: UserProfile,
    *,
    palette: ThemePalette = DARK_PALETTE,
    parent: QWidget | None = None,
) -> bool:
    """Bezpieczny przepływ usuwania profilu (weryfikacja PIN-u + potwierdzenie nazwy gdy ma perfumy)."""
    if profile.id is None:
        return False
    profiles = db.list_profiles()
    if len(profiles) <= 1:
        show_plain_message(
            parent,
            "Nie można usunąć profilu",
            "W aplikacji musi istnieć co najmniej jeden profil.",
            icon=QMessageBox.Icon.Warning,
        )
        return False

    if not prompt_pin_if_needed(
        db,
        profile,
        title="Potwierdź usunięcie profilu",
        heading=f"Wpisz PIN profilu „{profile.name}”, aby go usunąć",
        action_label="Potwierdź",
        palette=palette,
        parent=parent,
    ):
        return False

    total_items = profile.owned_count + profile.wishlist_count + profile.shop_count
    if total_items > 0:
        shop_part = f", {profile.shop_count} w Ofercie sklepu" if profile.shop_count > 0 else ""
        dlg = QInputDialog(parent)
        dlg.setWindowTitle("Potwierdź trwałe usunięcie profilu")
        dlg.setInputMode(QInputDialog.InputMode.TextInput)
        dlg.setLabelText(
            f"Profil „{profile.name}” zawiera {profile.owned_count} perfum w kolekcji, "
            f"{profile.wishlist_count} na Liście Życzeń{shop_part}.\n"
            "Wszystkie jego perfumy, ranking i notatki zostaną trwale usunięte.\n\n"
            f"Wpisz dokładną nazwę profilu („{profile.name}”), aby potwierdzić:"
        )
        for lbl in dlg.findChildren(QLabel):
            lbl.setTextFormat(Qt.TextFormat.PlainText)
        if dlg.exec() != QInputDialog.DialogCode.Accepted:
            return False
        typed = dlg.textValue()
        if typed.strip().casefold() != profile.name.strip().casefold():
            show_plain_message(
                parent,
                "Anulowano usunięcie",
                "Wpisana nazwa nie zgadza się z nazwą profilu — nic nie zostało usunięte.",
                icon=QMessageBox.Icon.Warning,
            )
            return False
    else:
        reply = show_plain_message(
            parent,
            "Usuń profil",
            f"Czy na pewno usunąć pusty profil „{profile.name}”?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False

    db.delete_profile(int(profile.id))
    return True


class ProfilePickerDialog(QDialog):
    """Ekran wyboru profilu domownika (tryby: 'startup', 'logout', 'switch')."""

    def __init__(
        self,
        db: PerfumeDatabase,
        *,
        mode: str = "startup",
        current_profile_id: int | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._mode = mode
        self._current_profile_id = current_profile_id
        self._palette = palette

        self.selected_profile: UserProfile | None = None
        self.active_profile_deleted = False
        self._last_cols = 3

        titles = {
            "startup": "MojePerfumy — Wybierz profil",
            "logout": "MojePerfumy — Wybierz profil",
            "switch": "MojePerfumy — Profile domowników",
        }
        self.setWindowTitle(titles.get(mode, "MojePerfumy — Profile"))
        self.setMinimumSize(540, 485)
        self.setModal(True)

        self._build_ui()
        self._reload_tiles()
        total_tiles = len(self._db.list_profiles()) + 1
        rows = max(1, (total_tiles + 2) // 3)
        self.resize(740, 495 if rows == 1 else 660)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(14)

        brand = QLabel("✦ MojePerfumy")
        brand.setObjectName("BrandTitle")
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(brand)

        heading = QLabel(
            "Kto dziś przegląda kolekcję?" if self._mode != "switch" else "Zarządzaj i przełączaj profile domowników"
        )
        heading.setProperty("sectionTitle", True)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(heading)

        subtitle = QLabel(
            "Każdy domownik ma osobną kolekcję, ranking, listę życzeń, notatki oraz wybrany motyw. "
            "(Możesz też wybrać profil klawiaturą: Tab + Enter)"
        )
        subtitle.setProperty("muted", True)
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumHeight(236)

        grid_host = QWidget()
        grid_host.setStyleSheet("background: transparent;")
        self._grid_layout = QGridLayout(grid_host)
        self._grid_layout.setContentsMargins(4, 8, 4, 8)
        self._grid_layout.setSpacing(14)
        self._grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        scroll.setWidget(grid_host)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)

        self._chk_auto_login = QCheckBox("Loguj automatycznie do ostatniego profilu (tylko bez PIN-u)")
        self._chk_auto_login.setChecked(self._db.get_setting("auto_login", "0") == "1")
        self._chk_auto_login.toggled.connect(self._on_auto_login_toggled)
        footer.addWidget(self._chk_auto_login)
        footer.addStretch()

        close_lbl = "Zamknij" if self._mode == "switch" else "Wyjdź"
        btn_close = QPushButton(close_lbl)
        btn_close.clicked.connect(self.reject)
        footer.addWidget(btn_close)
        root.addLayout(footer)

    def _on_auto_login_toggled(self, checked: bool) -> None:
        self._db.set_setting("auto_login", "1" if checked else "0")

    def _calc_cols(self) -> int:
        return max(1, min(4, (max(480, self.width()) - 64) // 220))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        cols = self._calc_cols()
        if cols != self._last_cols and hasattr(self, "_grid_layout"):
            self._relayout_tiles(cols)

    def _relayout_tiles(self, cols: int) -> None:
        tiles = getattr(self, "_tile_widgets", None)
        if not tiles:
            return
        self._last_cols = cols
        while self._grid_layout.count():
            self._grid_layout.takeAt(0)
        for idx, widget in enumerate(tiles):
            self._grid_layout.addWidget(widget, idx // cols, idx % cols)

    def _reload_tiles(self) -> None:
        clear_layout_widgets(self._grid_layout)
        profiles = self._db.list_profiles()
        can_delete = len(profiles) > 1
        cols = self._calc_cols()
        self._last_cols = cols

        self._tile_widgets: list[QWidget] = []
        idx = 0
        first_tile: ProfileTileCard | None = None
        for prof in profiles:
            tile = ProfileTileCard(
                prof,
                is_current=(self._mode == "switch" and prof.id == self._current_profile_id),
                can_delete=can_delete,
                palette=self._palette,
            )
            tile.selected.connect(self._on_profile_selected)
            tile.editRequested.connect(self._on_edit_profile)
            tile.deleteRequested.connect(self._on_delete_profile)
            self._grid_layout.addWidget(tile, idx // cols, idx % cols)
            self._tile_widgets.append(tile)
            if first_tile is None:
                first_tile = tile
            idx += 1

        add_tile = AddProfileTileCard(palette=self._palette)
        add_tile.clicked.connect(self._on_add_profile)
        self._grid_layout.addWidget(add_tile, idx // cols, idx % cols)
        self._tile_widgets.append(add_tile)
        if first_tile is not None:
            first_tile.setFocus()

    def _on_profile_selected(self, profile_id: int) -> None:
        prof = self._db.get_profile(profile_id)
        if prof is None:
            self._reload_tiles()
            return
        if self._mode == "switch" and prof.id == self._current_profile_id:
            self.selected_profile = prof
            self.accept()
            return
        if not prompt_pin_if_needed(self._db, prof, palette=self._palette, parent=self):
            return
        self.selected_profile = prof
        self.accept()

    def _on_add_profile(self) -> None:
        dlg = ProfileEditorDialog(self._db, profile=None, palette=self._palette, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.saved_profile is None:
            return
        created = dlg.saved_profile
        if self._mode in ("startup", "logout"):
            self.selected_profile = created
            self.accept()
            return

        self._reload_tiles()
        reply = show_plain_message(
            self,
            "Profil utworzony",
            f"Utworzono profil „{created.name}”.\nCzy chcesz przełączyć się na niego teraz?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.selected_profile = created
            self.accept()

    def _on_edit_profile(self, profile_id: int) -> None:
        prof = self._db.get_profile(profile_id)
        if prof is None:
            return
        needs_pin = prof.has_pin and (self._mode != "switch" or prof.id != self._current_profile_id)
        if needs_pin and not prompt_pin_if_needed(
            self._db,
            prof,
            title="Weryfikacja przed edycją",
            heading=f"Wpisz PIN profilu „{prof.name}”, aby go edytować",
            action_label="Dalej",
            palette=self._palette,
            parent=self,
        ):
            return

        dlg = ProfileEditorDialog(
            self._db,
            profile=prof,
            palette=self._palette,
            preverified_pin=needs_pin,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._reload_tiles()

    def _on_delete_profile(self, profile_id: int) -> None:
        prof = self._db.get_profile(profile_id)
        if prof is None:
            return
        if confirm_and_delete_profile(self._db, prof, palette=self._palette, parent=self):
            if self._current_profile_id == profile_id:
                self.active_profile_deleted = True
                self._current_profile_id = None
            self._reload_tiles()
