"""Pakiet niestandardowych widgetów PySide6 dla MojePerfumy (kompatybilny re-eksport)."""

from src.ui.widgets.colors import (
    apply_filtered_empty_state,
    bind_table_delete_shortcut,
    build_fetch_menu,
    build_reminder_menu,
    clear_layout_widgets,
    copy_text_with_button_feedback,
    ensure_contrast_text_color,
    escape_qt_mnemonic,
    install_no_wheel_without_focus,
    parse_css_color,
    plain_label,
    plain_tooltip,
    populate_copy_to_menu,
    populate_other_profiles_menu,
    readable_label_color,
    set_plain_text_format,
    show_plain_message,
)
from src.ui.widgets.flow_layout import FlowLayout
from src.ui.widgets.metric_widgets import (
    AccordBarsWidget,
    LabeledProgressBar,
    MetricBarsWidget,
    NotePyramidWidget,
)
from src.ui.widgets.notes_timeline import (
    EditNoteEntryDialog,
    PerfumeNotesDialog,
    PerfumeNotesTimelineWidget,
)
from src.ui.widgets.perfume_list import (
    PERFUME_DATA_ROLE,
    RANK_INDEX_ROLE,
    DraggablePerfumeList,
    PerfumeCardDelegate,
)
from src.ui.widgets.pixmap_cache import PixmapCache
from src.ui.widgets.toast import ToastNotification
from src.ui.widgets.wear_calendar import WearCalendarHeatmap

__all__ = [
    "PERFUME_DATA_ROLE",
    "RANK_INDEX_ROLE",
    "AccordBarsWidget",
    "DraggablePerfumeList",
    "EditNoteEntryDialog",
    "FlowLayout",
    "LabeledProgressBar",
    "MetricBarsWidget",
    "NotePyramidWidget",
    "PerfumeCardDelegate",
    "PerfumeNotesDialog",
    "PerfumeNotesTimelineWidget",
    "PixmapCache",
    "ToastNotification",
    "WearCalendarHeatmap",
    "apply_filtered_empty_state",
    "bind_table_delete_shortcut",
    "build_fetch_menu",
    "build_reminder_menu",
    "clear_layout_widgets",
    "copy_text_with_button_feedback",
    "ensure_contrast_text_color",
    "escape_qt_mnemonic",
    "install_no_wheel_without_focus",
    "parse_css_color",
    "plain_label",
    "plain_tooltip",
    "populate_copy_to_menu",
    "populate_other_profiles_menu",
    "readable_label_color",
    "set_plain_text_format",
    "show_plain_message",
]
