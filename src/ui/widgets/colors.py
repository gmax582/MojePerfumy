"""Helpery kolorów (#hex, rgb, nazwy CSS + kontrast YIQ), fontów, bezpiecznego PlainText, kółka myszy i menu Qt."""

from __future__ import annotations

import html as _html
from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QLabel, QLayout, QMenu, QMessageBox, QWidget

from src.ui.theme import ThemePalette
from src.url_utils import css_color_to_hex

if TYPE_CHECKING:
    from src.models import Shop, UserProfile


def parse_css_color(color_str: str | None, fallback: str) -> QColor:
    """Parsuje kolor CSS (#hex, rgb/rgba(...) lub nazwany kolor) do poprawnego QColor."""
    hex_col = css_color_to_hex(color_str, fallback)
    qc = QColor(hex_col)
    if qc.isValid():
        return qc
    return QColor(fallback)


def yiq_luminance(color: QColor) -> float:
    return 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()


def _wcag_relative_luminance(color: QColor) -> float:
    def _lin(ch: int) -> float:
        s = ch / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(color.red()) + 0.7152 * _lin(color.green()) + 0.0722 * _lin(color.blue())


def wcag_contrast_ratio(c1: QColor, c2: QColor) -> float:
    l1 = _wcag_relative_luminance(c1)
    l2 = _wcag_relative_luminance(c2)
    bright, dark = (l1, l2) if l1 >= l2 else (l2, l1)
    return (bright + 0.05) / (dark + 0.05)


def ensure_contrast_text_color(bg_color: QColor, preferred_fg: str | None = None) -> QColor:
    """Zwraca czytelny kolor tekstu na tle bg_color (WCAG contrast ratio)."""
    if preferred_fg:
        fg = parse_css_color(preferred_fg, "")
        if fg.isValid() and wcag_contrast_ratio(fg, bg_color) >= 4.5:
            return fg
    dark_fg = QColor("#11151F")
    light_fg = QColor("#FFFFFF")
    return dark_fg if wcag_contrast_ratio(dark_fg, bg_color) >= wcag_contrast_ratio(light_fg, bg_color) else light_fg


def readable_label_color(bar_color: QColor, palette: ThemePalette) -> str:
    """Zwraca kolor etykiety wartości czytelny na tle aktywnego motywu (WCAG >= 4.5 względem surface)."""
    surface = QColor(palette.surface)
    col = QColor(bar_color)
    if not col.isValid():
        return QColor(palette.text).name()
    if wcag_contrast_ratio(col, surface) >= 4.5:
        return col.name()
    if palette.name == "dark" and col.value() == 0:
        return "#94A3B8"
    for _ in range(8):
        col = col.darker(125) if palette.name == "light" else col.lighter(125)
        if wcag_contrast_ratio(col, surface) >= 4.5:
            return col.name()
    return QColor(palette.text).name()


def escape_qt_mnemonic(text: str) -> str:
    """Escapuje znak '&' na '&&', aby nazwy marek (np. Dolce & Gabbana) nie zamieniały się w skróty Qt."""
    return (text or "").replace("&", "&&")


def plain_tooltip(text: str) -> str:
    """Zabezpiecza dynamiczny tooltip Qt przed wstrzyknięciem / renderowaniem znaczników HTML (RichText)."""
    raw = str(text or "")
    if "<" in raw:
        escaped = _html.escape(raw).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")
        return f"<span style='white-space:pre-wrap'>{escaped}</span>"
    return raw


def make_font(point_size: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont("Segoe UI")
    font.setPointSizeF(point_size)
    font.setWeight(weight)
    return font


def clear_layout_widgets(layout: QLayout) -> None:
    """Natychmiast odpina i usuwa stare widgety (również z zagnieżdżonych layoutów) bez „duchów” przed deleteLater."""
    while layout.count():
        child = layout.takeAt(0)
        if child is None:
            continue
        w = child.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif (sub_layout := child.layout()) is not None:
            clear_layout_widgets(sub_layout)
            sub_layout.deleteLater()


def plain_label(text: str = "", parent: QWidget | None = None) -> QLabel:
    """Tworzy QLabel w trybie PlainText (ochrona przed przypadkowym renderowaniem HTML / Rich Text)."""
    lbl = QLabel(text, parent)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    return lbl


def set_plain_text_format(label: QLabel) -> QLabel:
    """Wymusza Qt.TextFormat.PlainText na istniejącym QLabel."""
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


_ORIG_QMESSAGEBOX_QUESTION = QMessageBox.question
_ORIG_QMESSAGEBOX_WARNING = QMessageBox.warning
_ORIG_QMESSAGEBOX_INFORMATION = QMessageBox.information


def show_plain_message(
    parent: QWidget | None,
    title: str,
    text: str,
    *,
    icon: QMessageBox.Icon = QMessageBox.Icon.Information,
    buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.Ok,
    default_button: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton,
) -> QMessageBox.StandardButton:
    """Wyświetla QMessageBox z wymuszonym Qt.TextFormat.PlainText (ochrona przed wstrzyknięciem HTML)."""
    if icon == QMessageBox.Icon.Question and QMessageBox.question is not _ORIG_QMESSAGEBOX_QUESTION:
        return QMessageBox.StandardButton(QMessageBox.question(parent, title, text, buttons, default_button))
    if icon == QMessageBox.Icon.Warning and QMessageBox.warning is not _ORIG_QMESSAGEBOX_WARNING:
        return QMessageBox.StandardButton(QMessageBox.warning(parent, title, text, buttons, default_button))
    if icon == QMessageBox.Icon.Information and QMessageBox.information is not _ORIG_QMESSAGEBOX_INFORMATION:
        return QMessageBox.StandardButton(QMessageBox.information(parent, title, text, buttons, default_button))

    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setStandardButtons(buttons)
    if default_button != QMessageBox.StandardButton.NoButton:
        box.setDefaultButton(default_button)
    return QMessageBox.StandardButton(box.exec())


class _NoWheelWithoutFocusFilter(QObject):
    """Ignoruje zdarzenia kółka myszy na QSpinBox/QComboBox bez fokusu, przekazując przewijanie do QScrollArea."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(watched, QWidget) and not watched.hasFocus():
            event.ignore()
            return True
        return False


def install_no_wheel_without_focus(widget: QWidget) -> QWidget:
    """Chroni QDoubleSpinBox / QSpinBox / QComboBox przed przypadkową zmianą wartości podczas scrollowania panelu."""
    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    flt = _NoWheelWithoutFocusFilter(widget)
    widget.installEventFilter(flt)
    return widget


def build_reminder_menu(
    parent: QWidget,
    on_remind: Callable[[int, str], None],
    *,
    message_template: str = "⏰ Minęło {duration} — sprawdź projekcję i dopisz obserwację w Dzienniku!",
    intervals: tuple[tuple[int, str], ...] = (
        (30, "Za 30 minut"),
        (60, "Za 1 godzinę"),
        (120, "Za 2 godziny"),
        (240, "Za 4 godziny"),
    ),
) -> QMenu:
    """Wspólne menu przypomnień czasowych używane przez Dziennik notatek i Arenę Testów."""
    menu = QMenu(parent)
    for mins, lbl in intervals:
        duration = lbl.removeprefix("Za ").strip()
        act = menu.addAction(f"⏰ {lbl}")
        act.triggered.connect(lambda _=False, m=mins, d=duration: on_remind(m, message_template.format(duration=d)))
    menu.addSeparator()
    act_cancel = menu.addAction("✕ Anuluj aktywne przypomnienie")
    act_cancel.triggered.connect(lambda: on_remind(0, ""))
    return menu


def build_fetch_menu(
    parent: QWidget,
    *,
    on_missing: Callable[[], None],
    on_perfumehub: Callable[[], None],
    on_parfumo_autosync: Callable[[], None],
    on_extract_raw_links: Callable[[], None],
    on_fragrantica: Callable[[], None] | None = None,
    on_parfumo: Callable[[], None] | None = None,
    on_fragrantica_autosync: Callable[[], None] | None = None,
    extract_label: str = "🔗 Odzyskaj linki z tekstu (offline)",
) -> QMenu:
    """Wspólne menu „Pobierz dane” używane w Kolekcji, Liście Życzeń i Ofercie sklepu."""
    menu = QMenu(parent)
    menu.addAction(
        "🔍 Pobierz wszystkie brakujące (Fragrantica + Parfumo + PerfumeHub)",
        on_missing,
    )
    menu.addSeparator()
    if on_fragrantica is not None:
        menu.addAction("🌸 Tylko brakujące Fragrantica (link + dane)", on_fragrantica)
    if on_parfumo is not None:
        menu.addAction("🟣 Tylko brakujące Parfumo (link + oceny)", on_parfumo)
    menu.addAction(
        "💰 Tylko brakujące PerfumeHub (link + ceny)",
        on_perfumehub,
    )
    menu.addSeparator()
    if on_fragrantica_autosync is not None:
        menu.addAction(
            "⚡ Auto-sync Fragrantica (przeglądarka)...",
            on_fragrantica_autosync,
        )
    menu.addAction(
        "⚡ Auto-sync ocen z Parfumo (przeglądarka)...",
        on_parfumo_autosync,
    )
    menu.addSeparator()
    menu.addAction(extract_label, on_extract_raw_links)
    return menu


def populate_copy_to_menu(
    menu: QMenu,
    *,
    list_type: str,
    available_shops: list[Shop],
    current_shop_id: int | None,
    on_copy_target: Callable[[str, int | None], None],
) -> None:
    """Wypełnia podmenu „Kopiuj do...” (Kolekcja, Lista Życzeń, inne sklepy w profilu)."""
    menu.clear()
    added_list = False
    if list_type != "owned":
        act_owned = menu.addAction("🏆 Do Mojej Kolekcji")
        act_owned.triggered.connect(lambda _=False: on_copy_target("owned", None))
        added_list = True
    if list_type != "wishlist":
        act_wl = menu.addAction("✨ Na Listę Życzeń")
        act_wl.triggered.connect(lambda _=False: on_copy_target("wishlist", None))
        added_list = True

    target_shops = [
        s
        for s in available_shops
        if s.id is not None and not (list_type == "shop" and s.id == current_shop_id)
    ]
    if target_shops:
        if added_list:
            menu.addSeparator()
        for shop in target_shops:
            if shop.id is None:
                continue
            sid = int(shop.id)
            act = menu.addAction(f"🏪  {escape_qt_mnemonic(shop.name)}  ({shop.item_count})")
            act.triggered.connect(lambda _=False, target_sid=sid: on_copy_target("shop", target_sid))


def populate_other_profiles_menu(
    menu: QMenu,
    *,
    profiles: list[UserProfile],
    on_copy_profile: Callable[[int, str], None],
    shop_label: str = "🛒 Do Sklepu",
) -> None:
    """Wypełnia podmenu „Kopiuj do innego profilu...” (Kolekcja, Lista Życzeń, Sklep)."""
    menu.clear()
    for prof in profiles:
        if prof.id is None:
            continue
        pid = int(prof.id)
        icon = prof.avatar_icon or "👤"
        lock = " 🔒" if prof.has_pin else ""
        sub = menu.addMenu(f"{icon}  {escape_qt_mnemonic(prof.name)}{lock}")
        act_owned = sub.addAction("🏆 Do Kolekcji")
        act_owned.triggered.connect(lambda _=False, t_id=pid: on_copy_profile(t_id, "owned"))
        act_wl = sub.addAction("✨ Na Listę Życzeń")
        act_wl.triggered.connect(lambda _=False, t_id=pid: on_copy_profile(t_id, "wishlist"))
        act_shop = sub.addAction(shop_label)
        act_shop.triggered.connect(lambda _=False, t_id=pid: on_copy_profile(t_id, "shop"))


def copy_text_with_button_feedback(
    button: QWidget,
    text: str,
    *,
    feedback_text: str = "✓ Skopiowano",
    reset_text: str | None = None,
    duration_ms: int = 2000,
) -> bool:
    """Kopiuje tekst do schowka i tymczasowo podmienia napis na przycisku, wracając po `duration_ms`."""
    if not text:
        return False
    from PySide6.QtCore import QTimer  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    cb = QApplication.clipboard()
    if cb is None:
        return False
    cb.setText(text)

    orig_text = reset_text if reset_text is not None else getattr(button, "_copy_orig_text", None)
    if orig_text is None:
        orig_text = button.text() if hasattr(button, "text") else ""
    button._copy_orig_text = orig_text  # type: ignore[attr-defined]
    if hasattr(button, "setText"):
        button.setText(feedback_text)

    timer = getattr(button, "_copy_reset_timer", None)
    if timer is None:
        timer = QTimer(button)
        timer.setSingleShot(True)
        timer.timeout.connect(
            lambda b=button: b.setText(getattr(b, "_copy_orig_text", "")) if hasattr(b, "setText") else None
        )
        button._copy_reset_timer = timer  # type: ignore[attr-defined]
    timer.start(max(300, int(duration_ms)))
    return True


def apply_filtered_empty_state(
    data_widget: QWidget,
    empty_label: QWidget,
    *,
    has_total_rows: bool,
    has_visible_rows: bool,
    empty_text: str,
    filtered_text: str,
    hide_data_widget: bool = True,
) -> None:
    """Przełącza pusty stan tabeli/listy z rozróżnieniem braku danych vs aktywnych filtrów."""
    if has_visible_rows:
        data_widget.setVisible(True)
        empty_label.setVisible(False)
        return
    if hasattr(empty_label, "setText"):
        empty_label.setText(filtered_text if has_total_rows else empty_text)  # type: ignore[attr-defined]
    if hide_data_widget:
        data_widget.setVisible(False)
    empty_label.setVisible(True)


def bind_table_delete_shortcut(
    target_widget: QWidget,
    callback: Callable[[], None],
) -> object:
    """Rejestruje skrót Delete na tabeli/liście, ignorując sytuacje gdy fokus jest w polu edycji tekstu."""
    from PySide6.QtCore import Qt  # noqa: PLC0415
    from PySide6.QtGui import QKeySequence, QShortcut  # noqa: PLC0415
    from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QTextEdit  # noqa: PLC0415

    sc = QShortcut(QKeySequence("Delete"), target_widget)
    sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def _run() -> None:
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        callback()

    sc.activated.connect(_run)
    return sc
