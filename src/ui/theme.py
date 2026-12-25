"""Nowoczesne motywy wizualne (Dark Obsidian Gold & Light Ivory Atelier) dla PySide6."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg: str
    bg_sidebar: str
    surface: str
    surface_alt: str
    surface_hover: str
    border: str
    border_strong: str
    text: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_text: str
    blue: str
    success: str
    warning: str
    danger: str
    purple: str
    pink: str
    orange: str
    indigo: str
    progress_track: str
    card_bg: str
    card_selected: str
    card_hover: str
    toast_bg: str


DARK_PALETTE = ThemePalette(
    name="dark",
    bg="#0D1017",
    bg_sidebar="#11151F",
    surface="#161C28",
    surface_alt="#1C2333",
    surface_hover="#232C40",
    border="#263044",
    border_strong="#374563",
    text="#F1F5F9",
    text_muted="#94A3B8",
    accent="#E5B55C",
    accent_hover="#F3CC7E",
    accent_text="#11151F",
    blue="#60A5FA",
    success="#34D399",
    warning="#FBBF24",
    danger="#F87171",
    purple="#A78BFA",
    pink="#F472B6",
    orange="#F97316",
    indigo="#818CF8",
    progress_track="rgba(148, 163, 184, 0.16)",
    card_bg="#161C28",
    card_selected="#1F283B",
    card_hover="#1B2232",
    toast_bg="#1E293B",
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    bg="#F6F5F1",
    bg_sidebar="#EDEBE4",
    surface="#FFFFFF",
    surface_alt="#F3F1EA",
    surface_hover="#EAE6DC",
    border="#DDD8CC",
    border_strong="#C4BCA9",
    text="#1C1F26",
    text_muted="#556070",
    accent="#946519",
    accent_hover="#6B470F",
    accent_text="#FFFFFF",
    blue="#1D4ED8",
    success="#047857",
    warning="#92400E",
    danger="#B91C1C",
    purple="#6D28D9",
    pink="#BE185D",
    orange="#C2410C",
    indigo="#4338CA",
    progress_track="rgba(28, 31, 38, 0.10)",
    card_bg="#FFFFFF",
    card_selected="#FDF8EC",
    card_hover="#FAF8F2",
    toast_bg="#1C1F26",
)


def get_palette(mode: str = "dark") -> ThemePalette:
    return LIGHT_PALETTE if mode == "light" else DARK_PALETTE


def build_stylesheet(palette: ThemePalette) -> str:
    p = palette
    check_svg = (_ASSETS_DIR / ("check_light.svg" if p.name == "light" else "check_dark.svg")).as_posix()
    scroll_handle_idle = "#8F8778" if p.name == "light" else "#5A6B8C"
    return f"""
    QMainWindow, QDialog, QWidget {{
        background-color: {p.bg};
        color: {p.text};
        font-family: "Segoe UI Variable", "Segoe UI", "Inter", sans-serif;
        font-size: 13px;
    }}

    /* Sidebar */
    #Sidebar {{
        background-color: {p.bg_sidebar};
        border-right: 1px solid {p.border};
    }}
    #SidebarProfileCard {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 12px;
    }}
    #SidebarProfileCard:hover, #SidebarProfileCard:focus {{
        background-color: {p.surface_hover};
        border-color: {p.accent};
    }}
    QFrame[profileTile="true"] {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 14px;
    }}
    QFrame[profileTile="true"]:hover, QFrame[profileTile="true"]:focus {{
        background-color: {p.card_hover};
        border: 2px solid {p.accent};
    }}
    QFrame[profileTile="true"][currentProfile="true"] {{
        background-color: {p.card_selected};
        border: 2px solid {p.accent};
    }}
    QFrame[profileTile="true"][addTile="true"] {{
        background-color: {p.surface_alt};
        border: 2px dashed {p.border_strong};
        border-radius: 14px;
    }}
    QFrame[profileTile="true"][addTile="true"]:hover, QFrame[profileTile="true"][addTile="true"]:focus {{
        background-color: {p.surface_hover};
        border: 2px dashed {p.accent};
    }}
    #BrandTitle {{
        color: {p.accent};
        font-size: 20px;
        font-weight: 700;
        letter-spacing: 0.4px;
        background: transparent;
    }}
    #BrandSubtitle {{
        color: {p.text_muted};
        font-size: 11px;
        background: transparent;
    }}
    QPushButton[nav="true"] {{
        background-color: transparent;
        color: {p.text_muted};
        border: none;
        border-radius: 10px;
        padding: 11px 14px;
        text-align: left;
        font-size: 13px;
        font-weight: 600;
    }}
    QPushButton[nav="true"]:hover, QPushButton[nav="true"]:focus {{
        background-color: {p.surface_hover};
        color: {p.text};
    }}
    QPushButton[nav="true"]:focus {{
        border: 1px solid {p.accent};
    }}
    QPushButton[nav="true"][active="true"] {{
        background-color: {p.surface_alt};
        color: {p.accent_hover if p.name == "light" else p.accent};
        border-left: 3px solid {p.accent};
    }}

    /* Cards & Containers */
    QFrame[card="true"] {{
        background-color: {p.surface};
        border: 1px solid {p.border};
        border-radius: 12px;
    }}
    QFrame[card="subtle"] {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 10px;
    }}
    QLabel[sectionTitle="true"] {{
        color: {p.text};
        font-size: 18px;
        font-weight: 700;
        background: transparent;
    }}
    QLabel[cardHeader="true"] {{
        color: {p.accent};
        font-size: 12px;
        font-weight: 700;
        letter-spacing: 0.6px;
        text-transform: uppercase;
        background: transparent;
    }}
    QLabel[muted="true"] {{
        color: {p.text_muted};
        background: transparent;
    }}
    QLabel[transparent="true"] {{
        background: transparent;
    }}
    QLabel[tone="success"] {{
        color: {p.success};
        background: transparent;
    }}
    QLabel[tone="danger"] {{
        color: {p.danger};
        background: transparent;
    }}
    QLabel[tone="warning"] {{
        color: {p.warning};
        background: transparent;
    }}
    QLabel[tone="accent"] {{
        color: {p.accent};
        background: transparent;
    }}

    /* Toast Banner */
    QFrame#ToastBanner {{
        background-color: {p.toast_bg};
        border: 1px solid {p.accent};
        border-radius: 10px;
    }}
    QFrame#ToastBanner QLabel {{
        color: #F8FAFC;
        background: transparent;
        font-weight: 600;
        font-size: 12px;
    }}

    /* Context Menu */
    QMenu {{
        background-color: {p.surface};
        color: {p.text};
        border: 1px solid {p.border_strong};
        border-radius: 8px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 16px;
        border-radius: 5px;
    }}
    QMenu::item:selected {{
        background-color: {p.card_selected if p.name == "light" else p.surface_hover};
        color: {p.accent_hover if p.name == "light" else p.accent};
    }}
    QMenu::separator {{
        height: 1px;
        background: {p.border};
        margin: 4px 8px;
    }}

    /* Buttons */
    QPushButton {{
        background-color: {p.surface_alt};
        color: {p.text};
        border: 1px solid {p.border};
        border-radius: 8px;
        padding: 7px 14px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: {p.surface_hover};
        border-color: {p.border_strong};
    }}
    QPushButton:pressed {{
        background-color: {p.surface};
    }}
    QPushButton:focus {{
        border: 1px solid {p.accent};
    }}
    QPushButton:checked {{
        background-color: {p.accent};
        color: {p.accent_text};
        border-color: {p.accent};
        font-weight: 700;
    }}
    QPushButton:checked:hover {{
        background-color: {p.accent_hover};
        border-color: {p.accent_hover};
    }}
    QPushButton[variant="primary"] {{
        background-color: {p.accent};
        color: {p.accent_text};
        border: 2px solid transparent;
        font-weight: 700;
    }}
    QPushButton[variant="primary"]:hover {{
        background-color: {p.accent_hover};
    }}
    QPushButton[variant="primary"]:focus, QPushButton:checked:focus {{
        border: 2px solid {p.text};
    }}
    QPushButton[variant="danger"] {{
        background-color: transparent;
        color: {p.danger};
        border: 1px solid {p.danger};
    }}
    QPushButton[variant="danger"]:hover {{
        background-color: {p.danger};
        color: {"#11151F" if p.name == "dark" else "#FFFFFF"};
    }}
    QPushButton[variant="link"] {{
        background-color: {p.surface_alt};
        color: {p.blue};
        border: 1px solid {p.border};
        border-radius: 14px;
        padding: 4px 11px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton[variant="link"]:hover {{
        border-color: {p.blue};
        background-color: {p.surface_hover};
    }}
    QPushButton[variant="collapse"] {{
        background-color: transparent;
        color: {p.accent};
        border: none;
        text-align: left;
        padding: 2px 0px;
        font-size: 12px;
        font-weight: 700;
    }}
    QPushButton[variant="collapse"]:hover {{
        color: {p.accent_hover};
    }}
    QPushButton[variant="ghost"] {{
        background-color: transparent;
        color: {p.text_muted};
        border: 1px solid transparent;
        padding: 5px 10px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton[variant="ghost"]:hover {{
        background-color: {p.surface_hover};
        color: {p.text};
        border-color: {p.border};
    }}
    QPushButton[variant="icon"] {{
        padding: 2px 4px;
        border-radius: 7px;
        font-size: 13px;
    }}
    QPushButton[variant="icon"]:checked {{
        background-color: {p.accent};
        color: {p.accent_text};
        border-color: {p.accent};
    }}
    QPushButton[variant="chip"] {{
        background-color: {p.surface_alt};
        color: {p.text_muted};
        border: 1px solid {p.border};
        border-radius: 13px;
        padding: 4px 10px;
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton[variant="chip"]:hover {{
        border-color: {p.accent};
        color: {p.text};
    }}
    QPushButton[variant="chip"]:checked {{
        background-color: {p.accent};
        color: {p.accent_text};
        border-color: {p.accent};
        font-weight: 700;
    }}
    QPushButton[variant="tier"] {{
        background-color: {p.surface_alt};
        color: {p.text_muted};
        border: 1px solid {p.border};
        border-radius: 7px;
        padding: 4px 9px;
        min-width: 28px;
        font-weight: 700;
    }}
    QPushButton[variant="tier"]:checked {{
        background-color: {p.accent};
        color: {p.accent_text};
        border-color: {p.accent};
    }}
    QPushButton:disabled,
    QPushButton[variant="primary"]:disabled,
    QPushButton[variant="danger"]:disabled,
    QPushButton[variant="link"]:disabled,
    QPushButton[variant="chip"]:disabled {{
        background-color: {p.surface};
        color: {p.text_muted};
        border: 1px solid {p.border};
    }}

    /* Inputs */
    QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QDoubleSpinBox, QSpinBox, QDateTimeEdit {{
        background-color: {p.surface_alt};
        color: {p.text};
        border: 1px solid {p.border};
        border-radius: 8px;
        padding: 7px 10px;
        selection-background-color: {p.accent};
        selection-color: {p.accent_text};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus, QDateTimeEdit:focus {{
        border: 1px solid {p.accent};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {p.surface};
        color: {p.text};
        border: 1px solid {p.border_strong};
        selection-background-color: {p.surface_hover};
        selection-color: {p.text};
    }}

    /* Tables & Lists */
    QListWidget {{
        background-color: transparent;
        border: none;
        outline: none;
    }}
    QListWidget#CandidateList {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 8px;
        padding: 4px;
    }}
    QListWidget#CandidateList::item {{
        padding: 7px 10px;
        border-radius: 6px;
        margin: 2px 0px;
    }}
    QListWidget#CandidateList::item:hover {{
        background-color: {p.surface_hover};
    }}
    QListWidget#CandidateList::item:selected {{
        background-color: {p.card_selected};
        color: {p.accent};
        border: 1px solid {p.accent};
    }}
    QTableWidget {{
        background-color: {p.surface};
        alternate-background-color: {p.surface_alt};
        color: {p.text};
        border: 1px solid {p.border};
        border-radius: 10px;
        gridline-color: {p.border};
        selection-background-color: {p.accent};
        selection-color: {p.accent_text};
    }}
    QTableWidget::item:hover {{
        background-color: {p.surface_hover};
    }}
    QTableWidget::item:selected,
    QTableWidget::item:selected:!active {{
        background-color: {p.accent};
        color: {p.accent_text};
        font-weight: 700;
    }}
    QListWidget#CandidateList:focus,
    QTableWidget:focus {{
        border: 1px solid {p.accent};
    }}
    QHeaderView::section {{
        background-color: {p.surface_alt};
        color: {p.text_muted};
        border: none;
        border-bottom: 1px solid {p.border};
        padding: 7px 10px;
        font-weight: 700;
        font-size: 12px;
    }}

    /* Tabs */
    QTabWidget::pane {{
        border: 1px solid {p.border};
        border-radius: 10px;
        background-color: {p.surface};
        top: -1px;
    }}
    QTabBar::tab {{
        background-color: {p.surface_alt};
        color: {p.text_muted};
        border: 1px solid {p.border};
        border-bottom: none;
        border-top-left-radius: 8px;
        border-top-right-radius: 8px;
        padding: 8px 16px;
        margin-right: 4px;
        font-weight: 600;
    }}
    QTabBar::tab:hover:!selected {{
        background-color: {p.surface_hover};
        color: {p.text};
    }}
    QTabBar::tab:selected {{
        background-color: {p.surface};
        color: {p.accent};
        border-color: {p.border_strong};
    }}
    QTabBar::tab:focus {{
        border: 1px solid {p.accent};
    }}

    /* Scrollbars */
    QScrollArea {{
        background: transparent;
        border: none;
    }}
    QScrollBar:vertical {{
        background: {p.progress_track};
        width: 12px;
        margin: 0px;
        border-radius: 6px;
    }}
    QScrollBar::handle:vertical {{
        background: {scroll_handle_idle};
        min-height: 36px;
        border-radius: 5px;
        margin: 1px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {p.accent};
    }}
    QScrollBar::handle:vertical:pressed {{
        background: {p.accent_hover};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
        border: none;
        background: none;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
    }}
    QScrollBar:horizontal {{
        background: {p.progress_track};
        height: 12px;
        margin: 0px;
        border-radius: 6px;
    }}
    QScrollBar::handle:horizontal {{
        background: {scroll_handle_idle};
        min-width: 36px;
        border-radius: 5px;
        margin: 1px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {p.accent};
    }}
    QScrollBar::handle:horizontal:pressed {{
        background: {p.accent_hover};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        border: none;
        background: none;
    }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
    }}

    /* Tooltips */
    QToolTip {{
        background-color: {p.surface_alt};
        color: {p.text};
        border: 1px solid {p.border_strong};
        border-radius: 6px;
        padding: 5px 8px;
        font-size: 12px;
    }}

    /* Progress bar — czytelny kontrast WCAG >= 4.5:1 w obu motywach */
    QProgressBar {{
        background-color: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 6px;
        text-align: center;
        color: {p.text};
        font-size: 11px;
        font-weight: 700;
        height: 16px;
    }}
    QProgressBar::chunk {{
        background-color: {'#7D5210' if p.name == 'dark' else '#E5B55C'};
        border-radius: 5px;
    }}

    /* Checkboxes */
    QCheckBox {{
        spacing: 8px;
        background: transparent;
        border: none;
    }}
    QCheckBox::indicator {{
        width: 17px;
        height: 17px;
        border-radius: 4px;
        border: 1px solid {p.border_strong};
        background-color: {p.surface_alt};
    }}
    QCheckBox::indicator:checked {{
        background-color: {p.accent};
        border-color: {p.accent};
        image: url("{check_svg}");
    }}
    QCheckBox::indicator:focus {{
        border: 1px solid {p.accent};
    }}

    /* Radio buttons */
    QRadioButton {{
        spacing: 8px;
        background: transparent;
        border: none;
        color: {p.text};
    }}
    QRadioButton::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 9px;
        border: 1.5px solid {p.border_strong};
        background-color: {p.surface_alt};
    }}
    QRadioButton::indicator:hover, QRadioButton::indicator:focus {{
        border-color: {p.accent};
    }}
    QRadioButton::indicator:checked {{
        border: 1.5px solid {p.accent};
        background-color: qradialgradient(
            cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
            stop:0 {p.accent_text}, stop:0.42 {p.accent_text},
            stop:0.48 {p.accent}, stop:1 {p.accent}
        );
    }}

    /* Disabled states for inputs & choices */
    QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled,
    QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QDateTimeEdit:disabled {{
        color: {p.text_muted};
        background-color: {p.surface_alt};
        border-color: {p.border};
    }}
    QCheckBox:disabled, QRadioButton:disabled {{
        color: {p.text_muted};
    }}
    QCheckBox::indicator:checked:disabled {{
        background-color: {p.border_strong};
        border-color: {p.border_strong};
    }}
    QRadioButton::indicator:checked:disabled {{
        border-color: {p.border_strong};
        background-color: {p.border_strong};
    }}
    QMenu::item:disabled {{
        color: {p.text_muted};
    }}
    QPushButton[variant="ghost"]:disabled {{
        background: transparent;
        border: none;
        color: {p.text_muted};
    }}

    /* Splitter */
    QSplitter::handle {{
        background-color: {p.border};
        width: 1px;
        height: 1px;
    }}
    """
