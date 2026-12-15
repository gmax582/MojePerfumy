"""Panel inspektora pojedynczego perfuma: pełna specyfikacja, linki, akordy, nuty i moje notatki."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.enrichment import classify_supported_url, open_external_url, parse_parfumo_text
from src.models import ITEM_KINDS, QUICK_TAGS, Perfume, Shop
from src.pricing import build_price_summary, format_cross_shop_offers
from src.similarity_checker import find_similar_in_collection
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    AccordBarsWidget,
    FlowLayout,
    MetricBarsWidget,
    NotePyramidWidget,
    PerfumeNotesTimelineWidget,
    PixmapCache,
    clear_layout_widgets,
    escape_qt_mnemonic,
    install_no_wheel_without_focus,
    plain_tooltip,
    populate_copy_to_menu,
    set_plain_text_format,
)

if TYPE_CHECKING:
    from src.database import PerfumeDatabase

_QUICK_TAGS_LOWER = {t.lower() for t in QUICK_TAGS}

# Wartości minimalne oznaczające "brak danych" (dzięki czemu 0% dla Masculine/Modern jest w pełni obsługiwane!)
_NONE_RATING = -0.1
_NONE_PCT = -1.0


class PerfumeDetailPanel(QWidget):
    """Prawy panel ze wszystkimi właściwościami perfuma oraz edytorem notatek."""

    userFieldsChanged = Signal(object)  # Perfume
    refreshRequested = Signal(object, str)  # Perfume, manual_url ("" jeśli auto)
    manageLinksRequested = Signal(object)  # Perfume
    deleteRequested = Signal(object)  # Perfume
    moveListRequested = Signal(object)  # Perfume (przenieś Kolekcja <-> Lista życzeń)
    moveToTargetListRequested = Signal(object, str)  # Perfume, target_list_type ('owned'|'wishlist'|'shop')
    copyToTargetRequested = Signal(object, str, object)  # Perfume, target_list_type, target_shop_id | None
    similarPerfumeClicked = Signal(str)  # nazwa podobnego perfuma
    comparePairRequested = Signal(object, object)  # candidate Perfume, owned Perfume
    customImageRequested = Signal(object, object)  # Perfume, QImage | str | None
    layeringRequested = Signal(object)  # Perfume -> otwiera Konstruktor Layeringu

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._perfume: Perfume | None = None
        self._owned_provider: Callable[[], list[Perfume]] | None = None
        self._shop_provider: Callable[[], list[Perfume]] | None = None
        self._shop_offers_lookup: Callable[[Perfume], list[Perfume]] | None = None
        self._available_shops: list[Shop] = []
        self._loading = False
        self._metrics_dirty = False
        self.last_save_included_metrics = False
        self.last_save_name_or_url_changed = False
        self.last_save_taste_changed = False
        self._saved_snapshot: tuple[str, str, str, float] | None = None
        self._pending_thumb: tuple[int | None, str] = (None, "")
        self._pf_expanded = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(self._flush_user_edits)
        self._overlap_timer = QTimer(self)
        self._overlap_timer.setSingleShot(True)
        self._overlap_timer.setInterval(65)
        self._overlap_timer.timeout.connect(self._flush_deferred_overlap)
        self._heavy_render_timer = QTimer(self)
        self._heavy_render_timer.setSingleShot(True)
        self._heavy_render_timer.setInterval(65)
        self._heavy_render_timer.timeout.connect(self._flush_deferred_heavy_sections)
        self._static_tag_buttons: dict[str, QPushButton] = {}
        self._custom_tag_buttons: list[QPushButton] = []

        self._build_ui()
        self._apply_palette_styles()
        self.set_perfume(None)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._empty_box = QFrame()
        self._empty_box.setProperty("card", "true")
        el = QVBoxLayout(self._empty_box)
        el.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_title = QLabel("Wybierz perfum z listy")
        e_title.setProperty("sectionTitle", True)
        e_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_sub = QLabel(
            "Tutaj zobaczysz linki do Fragrantica i Parfumo, pełną piramidę nut,\n"
            "akordy, trwałość, projekcję, pory roku oraz Twoje prywatne notatki."
        )
        e_sub.setProperty("muted", True)
        e_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(e_title)
        el.addWidget(e_sub)
        root.addWidget(self._empty_box)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setContentsMargins(4, 0, 8, 16)
        self._content_layout.setSpacing(12)

        self._build_header_card()
        self._build_section_jump_bar()
        self._build_notes_card()
        self._build_parfumo_card()
        self._build_external_cards()

        self._content_layout.addStretch()
        self._scroll.setWidget(content)
        root.addWidget(self._scroll)

    def _build_header_card(self) -> None:
        header_card = QFrame()
        header_card.setProperty("card", "true")
        hl = QVBoxLayout(header_card)
        hl.setContentsMargins(16, 16, 16, 16)
        hl.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(14)

        img_col = QVBoxLayout()
        img_col.setSpacing(4)
        self._img_label = set_plain_text_format(QLabel())
        self._img_label.setFixedSize(98, 130)
        self._img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_col.addWidget(self._img_label, 0, Qt.AlignmentFlag.AlignHCenter)

        btn_img_menu = QPushButton("🖼 Okładka ▾")
        btn_img_menu.setProperty("variant", "ghost")
        btn_img_menu.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        btn_img_menu.setToolTip("Ustaw własne zdjęcie flakonu (ze schowka lub z pliku)")
        img_menu = QMenu(btn_img_menu)
        act_paste_img = img_menu.addAction("📋 Wklej ze schowka")
        act_paste_img.triggered.connect(self._on_paste_custom_image)
        act_file_img = img_menu.addAction("📂 Wybierz plik z dysku...")
        act_file_img.triggered.connect(self._on_pick_custom_image_file)
        img_menu.addSeparator()
        act_clear_img = img_menu.addAction("✕ Usuń zdjęcie")
        act_clear_img.triggered.connect(self._on_clear_custom_image)
        btn_img_menu.setMenu(img_menu)
        img_col.addWidget(btn_img_menu, 0, Qt.AlignmentFlag.AlignHCenter)
        top_row.addLayout(img_col, 0)

        info_col = QVBoxLayout()
        info_col.setSpacing(6)

        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("Nazwa perfum")
        self._name_edit.setStyleSheet("font-size: 16px; font-weight: 700; padding: 5px 9px;")
        self._name_edit.textChanged.connect(self._schedule_save)
        self._name_edit.editingFinished.connect(self._on_name_editing_finished)
        name_row.addWidget(self._name_edit, 1)

        self._rank_pill = set_plain_text_format(QLabel("#1"))
        name_row.addWidget(self._rank_pill)
        info_col.addLayout(name_row)

        self._meta_label = set_plain_text_format(QLabel())
        self._meta_label.setWordWrap(True)
        self._meta_label.setProperty("muted", True)
        info_col.addWidget(self._meta_label)

        self._specs_extra_label = set_plain_text_format(QLabel())
        self._specs_extra_label.setWordWrap(True)
        self._specs_extra_label.setStyleSheet("font-size: 12px; background: transparent;")
        info_col.addWidget(self._specs_extra_label)

        self._links_holder = QWidget()
        self._links_holder.setObjectName("LinksHolder")
        self._links_holder.setStyleSheet("#LinksHolder { background: transparent; }")
        self._links_flow = FlowLayout(self._links_holder, margin=0, h_spacing=6, v_spacing=6)
        info_col.addWidget(self._links_holder)
        info_col.addStretch()

        top_row.addLayout(info_col, 1)
        hl.addLayout(top_row)

        actions_holder = QWidget()
        actions_holder.setObjectName("ActionsHolder")
        actions_holder.setStyleSheet("#ActionsHolder { background: transparent; }")
        action_flow = FlowLayout(actions_holder, margin=0, h_spacing=8, v_spacing=6)

        self._btn_refresh = QPushButton("🔄 Odśwież z sieci")
        self._btn_refresh.setProperty("variant", "primary")
        self._btn_refresh.clicked.connect(self._on_refresh_clicked)

        self._btn_manage_links = QPushButton("🔗 Linki / Szukaj")
        self._btn_manage_links.setToolTip(
            "Edytuj linki Fragrantica, Parfumo i PerfumeHub albo wybierz właściwy zapach z listy"
        )
        self._btn_manage_links.clicked.connect(self._on_manage_links_clicked)

        self._btn_move_list = QPushButton("☆ Lista życzeń")
        self._btn_move_list.clicked.connect(self._on_move_list_clicked)

        self._btn_move_to_owned = QPushButton("📋 Kupiłem! Do Kolekcji")
        self._btn_move_to_owned.setToolTip("Kopiuje zapach do Mojej Kolekcji (oryginał pozostaje w sklepie)")
        self._btn_move_to_owned.clicked.connect(lambda: self._on_copy_to_target_clicked("owned", None))
        self._btn_move_to_owned.hide()

        self._btn_copy_to = QPushButton("📋 Kopiuj do... ▾")
        self._btn_copy_to.setToolTip("Skopiuj ten zapach do dowolnego sklepu, na Listę Życzeń lub do Kolekcji")
        self._copy_to_menu = QMenu(self._btn_copy_to)
        self._btn_copy_to.setMenu(self._copy_to_menu)

        self._btn_layering = QPushButton("🧪 Layering")
        self._btn_layering.setToolTip("Dobierz partnera z Kolekcji do łączenia na skórze (Harmonia / Kontrast / Trwałość)")
        self._btn_layering.clicked.connect(self._on_layering_clicked)

        self._btn_delete = QPushButton("🗑 Usuń")
        self._btn_delete.setProperty("variant", "danger")
        self._btn_delete.clicked.connect(self._on_delete_clicked)

        for btn in (
            self._btn_refresh,
            self._btn_manage_links,
            self._btn_layering,
            self._btn_move_list,
            self._btn_move_to_owned,
            self._btn_copy_to,
            self._btn_delete,
        ):
            action_flow.addWidget(btn)
        hl.addWidget(actions_holder)

        self._status_lbl = set_plain_text_format(QLabel())
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setProperty("muted", True)
        self._status_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        hl.addWidget(self._status_lbl)

        self._content_layout.addWidget(header_card)

    def _build_section_jump_bar(self) -> None:
        bar_host = QWidget()
        bar_host.setObjectName("JumpBarHost")
        bar_host.setStyleSheet("#JumpBarHost { background: transparent; }")
        bar = FlowLayout(bar_host, margin=2, h_spacing=6, v_spacing=4)
        lbl = QLabel("Skocz do:")
        lbl.setProperty("muted", True)
        lbl.setStyleSheet("font-size: 11px; background: transparent; padding-top: 3px;")
        bar.addWidget(lbl)
        for txt, getter in (
            ("📝 Ocena i notatki", lambda: self._notes_edit),
            ("🕒 Dziennik", lambda: self.notes_timeline),
            ("💰 Ceny", lambda: self._price_main_lbl),
            ("🎨 Akordy i nuty", lambda: self._accord_bars),
            ("📊 Parametry", lambda: self._metrics_widget),
        ):
            btn = QPushButton(txt)
            btn.setProperty("variant", "ghost")
            btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, g=getter: self._scroll.ensureWidgetVisible(g(), 0, 24))
            bar.addWidget(btn)
        self._content_layout.addWidget(bar_host)

    def _build_notes_card(self) -> None:
        notes_card = QFrame()
        notes_card.setProperty("card", "true")
        nl = QVBoxLayout(notes_card)
        nl.setContentsMargins(16, 14, 16, 16)
        nl.setSpacing(10)

        n_hdr_row = QHBoxLayout()
        n_hdr = QLabel("Moje notatki i ocena")
        n_hdr.setProperty("cardHeader", True)
        self._saved_indicator = set_plain_text_format(QLabel("✓ Zapisano"))
        self._saved_indicator.setProperty("tone", "success")
        self._saved_indicator.setStyleSheet("font-size: 11px; font-weight: 600;")
        n_hdr_row.addWidget(n_hdr)
        n_hdr_row.addStretch()
        n_hdr_row.addWidget(self._saved_indicator)
        nl.addLayout(n_hdr_row)

        controls_row = QHBoxLayout()
        controls_row.setSpacing(10)

        r_lbl = QLabel("Ocena:")
        r_lbl.setProperty("muted", True)
        self._rating_spin = QDoubleSpinBox()
        self._rating_spin.setRange(0.0, 10.0)
        self._rating_spin.setSingleStep(0.5)
        self._rating_spin.setDecimals(1)
        self._rating_spin.setSuffix(" / 10")
        self._rating_spin.setFixedWidth(116)
        install_no_wheel_without_focus(self._rating_spin)
        self._rating_spin.valueChanged.connect(self._schedule_save)

        controls_row.addWidget(r_lbl)
        controls_row.addWidget(self._rating_spin)

        t_lbl = QLabel("Tier:")
        t_lbl.setProperty("muted", True)
        controls_row.addWidget(t_lbl)
        self._tier_group = QButtonGroup(self)
        self._tier_group.setExclusive(True)
        self._tier_buttons: dict[str, QPushButton] = {}
        for tier_val in ("", "S", "A", "B", "C", "D"):
            btn = QPushButton(tier_val if tier_val else "—")
            btn.setCheckable(True)
            btn.setProperty("variant", "tier")
            btn.clicked.connect(self._schedule_save)
            self._tier_group.addButton(btn)
            self._tier_buttons[tier_val] = btn
            controls_row.addWidget(btn)
        controls_row.addStretch()
        nl.addLayout(controls_row)

        meta_inputs = QHBoxLayout()
        meta_inputs.setSpacing(10)
        v_lbl = QLabel("Pojemność:")
        v_lbl.setProperty("muted", True)
        self._volume_edit = QLineEdit()
        self._volume_edit.setPlaceholderText("np. 1ml, 10ml, 100ml")
        self._volume_edit.setFixedWidth(130)
        self._volume_edit.textChanged.connect(self._schedule_save)

        k_lbl = QLabel("Forma:")
        k_lbl.setProperty("muted", True)
        self._kind_combo = QComboBox()
        self._kind_combo.setEditable(True)
        self._kind_combo.addItems(list(ITEM_KINDS))
        self._kind_combo.setFixedWidth(130)
        install_no_wheel_without_focus(self._kind_combo)
        self._kind_combo.currentTextChanged.connect(self._schedule_save)

        rem_lbl = QLabel("Pozostało:")
        rem_lbl.setProperty("muted", True)
        self._remaining_spin = QSpinBox()
        self._remaining_spin.setRange(-1, 100)
        self._remaining_spin.setSingleStep(5)
        self._remaining_spin.setSpecialValueText("—")
        self._remaining_spin.setSuffix("%")
        self._remaining_spin.setFixedWidth(84)
        self._remaining_spin.setToolTip("Szacowany poziom pozostałego płynu w flakonie/odlewce (0–100%, '—' = nieśledzony)")
        install_no_wheel_without_focus(self._remaining_spin)
        self._remaining_spin.valueChanged.connect(self._schedule_save)

        meta_inputs.addWidget(v_lbl)
        meta_inputs.addWidget(self._volume_edit)
        meta_inputs.addWidget(k_lbl)
        meta_inputs.addWidget(self._kind_combo)
        meta_inputs.addWidget(rem_lbl)
        meta_inputs.addWidget(self._remaining_spin)
        meta_inputs.addStretch()
        nl.addLayout(meta_inputs)

        self._tags_holder = QWidget()
        self._tags_holder.setObjectName("TagsHolder")
        self._tags_holder.setStyleSheet("#TagsHolder { background: transparent; }")
        self._tags_flow = FlowLayout(self._tags_holder, margin=0, h_spacing=6, v_spacing=6)
        self._tag_buttons: dict[str, QPushButton] = {}
        nl.addWidget(self._tags_holder)

        custom_tag_row = QHBoxLayout()
        custom_tag_row.setSpacing(6)
        self._custom_tag_edit = QLineEdit()
        self._custom_tag_edit.setPlaceholderText("＋ Własny tag (np. Jesień, Ślub, Prezent) i Enter...")
        self._custom_tag_edit.setFixedHeight(30)
        self._custom_tag_edit.returnPressed.connect(self._on_add_custom_tag)
        btn_add_tag = QPushButton("＋ Tag")
        btn_add_tag.setFixedHeight(30)
        btn_add_tag.clicked.connect(self._on_add_custom_tag)
        custom_tag_row.addWidget(self._custom_tag_edit, 1)
        custom_tag_row.addWidget(btn_add_tag)
        nl.addLayout(custom_tag_row)

        verdict_lbl = QLabel("Krótka recenzja / werdykt (opis stały):")
        verdict_lbl.setProperty("muted", True)
        verdict_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        nl.addWidget(verdict_lbl)

        self._notes_edit = QPlainTextEdit()
        self._notes_edit.setPlaceholderText(
            "Krótkie podsumowanie zapachu (np. okazje, czy warto odkupić) — chronologiczne testy wpisuj w Dzienniku poniżej..."
        )
        self._notes_edit.setMinimumHeight(64)
        self._notes_edit.setMaximumHeight(120)
        self._notes_edit.textChanged.connect(self._schedule_save)
        nl.addWidget(self._notes_edit)

        self._content_layout.addWidget(notes_card)

        timeline_card = QFrame()
        timeline_card.setProperty("card", "true")
        tl = QVBoxLayout(timeline_card)
        tl.setContentsMargins(16, 12, 16, 14)
        tl.setSpacing(8)
        t_hdr = QLabel("🕒 Dziennik testów i notatek (oś czasu projekcji)")
        t_hdr.setProperty("cardHeader", True)
        tl.addWidget(t_hdr)
        self.notes_timeline = PerfumeNotesTimelineWidget(palette=self._palette, parent=timeline_card)
        tl.addWidget(self.notes_timeline)
        self._content_layout.addWidget(timeline_card)

        self._build_price_card()

    def _build_price_card(self) -> None:
        price_card = QFrame()
        price_card.setProperty("card", "true")
        pl = QVBoxLayout(price_card)
        pl.setContentsMargins(16, 12, 16, 12)
        pl.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        p_hdr = QLabel("💰 Cena za 100 ml (PerfumeHub.pl)")
        p_hdr.setProperty("cardHeader", True)
        top.addWidget(p_hdr)
        top.addStretch()

        self._btn_ph_search = QPushButton("↗ Szukaj PerfumeHub")
        self._btn_ph_search.setToolTip("Otwiera wyszukiwarkę PerfumeHub.pl w przeglądarce")
        self._btn_ph_search.clicked.connect(self._open_perfumehub_search)
        top.addWidget(self._btn_ph_search)
        pl.addLayout(top)

        ph_url_row = QHBoxLayout()
        ph_url_row.setSpacing(6)
        self._ph_url_edit = QLineEdit()
        self._ph_url_edit.setPlaceholderText("Wklej link https://perfumehub.pl/... i kliknij Pobierz cenę")
        self._ph_url_edit.returnPressed.connect(self._on_fetch_perfumehub_clicked)
        self._btn_ph_fetch = QPushButton("🔄 Pobierz cenę")
        self._btn_ph_fetch.setToolTip("Pobiera aktualne ceny z PerfumeHub.pl i przelicza stawkę za 100 ml")
        self._btn_ph_fetch.clicked.connect(self._on_fetch_perfumehub_clicked)
        self._btn_price_history = QPushButton("📈 Historia")
        self._btn_price_history.setToolTip("Pokaż pełną chronologiczną historię zapisanych cen z PerfumeHub.pl")
        self._btn_price_history.clicked.connect(self._on_show_price_history)
        self._btn_price_history.hide()
        self._last_price_history: list[dict] = []
        ph_url_row.addWidget(self._ph_url_edit, 1)
        ph_url_row.addWidget(self._btn_ph_fetch)
        ph_url_row.addWidget(self._btn_price_history)
        pl.addLayout(ph_url_row)

        self._price_main_lbl = set_plain_text_format(QLabel(""))
        self._price_main_lbl.setWordWrap(True)
        self._price_main_lbl.setStyleSheet("font-size: 13px; font-weight: 600; background: transparent;")
        pl.addWidget(self._price_main_lbl)

        self._price_variants_lbl = set_plain_text_format(QLabel(""))
        self._price_variants_lbl.setWordWrap(True)
        self._price_variants_lbl.setProperty("muted", True)
        self._price_variants_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._price_variants_lbl.hide()
        pl.addWidget(self._price_variants_lbl)

        self._shop_offers_lbl = set_plain_text_format(QLabel(""))
        self._shop_offers_lbl.setWordWrap(True)
        self._shop_offers_lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
        self._shop_offers_lbl.hide()
        pl.addWidget(self._shop_offers_lbl)

        self._content_layout.addWidget(price_card)

        # Karta detektora podobieństwa do posiadanej Kolekcji (widoczna dla Życzeń i Sklepów)
        self._overlap_card = QFrame()
        self._overlap_card.setProperty("card", "subtle")
        ovl = QVBoxLayout(self._overlap_card)
        ovl.setContentsMargins(16, 10, 16, 10)
        ovl.setSpacing(6)
        self._overlap_hdr = QLabel("🔍 Podobne zapachy już w Twojej Kolekcji (kliknij, aby porównać 1-na-1):")
        self._overlap_hdr.setProperty("cardHeader", True)
        ovl.addWidget(self._overlap_hdr)
        self._overlap_holder = QWidget()
        self._overlap_holder.setObjectName("OverlapHolder")
        self._overlap_holder.setStyleSheet("#OverlapHolder { background: transparent; }")
        self._overlap_flow = FlowLayout(self._overlap_holder, margin=0, h_spacing=6, v_spacing=6)
        ovl.addWidget(self._overlap_holder)
        self._overlap_card.hide()
        self._content_layout.addWidget(self._overlap_card)

    def _build_parfumo_card(self) -> None:
        pf_card = QFrame()
        pf_card.setProperty("card", "true")
        pfl = QVBoxLayout(pf_card)
        pfl.setContentsMargins(16, 11, 16, 11)
        pfl.setSpacing(8)

        pf_hdr_row = QHBoxLayout()
        pf_hdr_row.setSpacing(6)

        self._btn_pf_toggle = QPushButton("▸ DANE Z PARFUMO (WPISZ RĘCZNIE)")
        self._btn_pf_toggle.setProperty("variant", "collapse")
        self._btn_pf_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pf_toggle.clicked.connect(self._toggle_parfumo_card)
        pf_hdr_row.addWidget(self._btn_pf_toggle, 1)

        self._btn_pf_open = QPushButton("↗ Parfumo")
        self._btn_pf_open.setToolTip(
            "Otwiera zapisany link Parfumo lub wyszukiwarkę Parfumo w Twojej przeglądarce"
        )
        self._btn_pf_open.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        self._btn_pf_open.clicked.connect(self._open_parfumo_in_browser)
        pf_hdr_row.addWidget(self._btn_pf_open)

        self._btn_pf_paste = QPushButton("📋 Wklej z Parfumo")
        self._btn_pf_paste.setToolTip(
            "Odczytuje oceny i parametry ze schowka (Ctrl+A → Ctrl+C na stronie Parfumo). Skrót: Ctrl+Shift+V"
        )
        self._btn_pf_paste.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        self._btn_pf_paste.clicked.connect(self._on_paste_parfumo_clicked)
        pf_hdr_row.addWidget(self._btn_pf_paste)

        pfl.addLayout(pf_hdr_row)

        self._pf_paste_status = set_plain_text_format(QLabel(""))
        self._pf_paste_status.setWordWrap(True)
        self._pf_paste_status.setStyleSheet("font-size: 11px; background: transparent;")
        self._pf_paste_status.hide()
        pfl.addWidget(self._pf_paste_status)

        self._pf_body = QWidget()
        self._pf_body.setObjectName("PfBody")
        self._pf_body.setStyleSheet("#PfBody { background: transparent; }")
        pf_body_layout = QVBoxLayout(self._pf_body)
        pf_body_layout.setContentsMargins(0, 4, 0, 2)
        pf_body_layout.setSpacing(8)

        pf_flow_holder = QWidget()
        pf_flow_holder.setObjectName("PfHolder")
        pf_flow_holder.setStyleSheet("#PfHolder { background: transparent; }")
        pf_flow = FlowLayout(pf_flow_holder, margin=0, h_spacing=14, v_spacing=8)
        self._pf_spins: dict[str, tuple[QDoubleSpinBox, float]] = {}
        for attr, label, mn, mx, dec, suf in (
            ("parfumo_scent", "Zapach", _NONE_RATING, 10.0, 1, " /10"),
            ("parfumo_longevity", "Trwałość", _NONE_RATING, 10.0, 1, " /10"),
            ("parfumo_sillage", "Projekcja", _NONE_RATING, 10.0, 1, " /10"),
            ("parfumo_bottle", "Flakon", _NONE_RATING, 10.0, 1, " /10"),
            ("parfumo_value", "Cena/Jakość", _NONE_RATING, 10.0, 1, " /10"),
            ("parfumo_masculine", "Masculine", _NONE_PCT, 100.0, 0, " %"),
            ("parfumo_modern", "Modern", _NONE_PCT, 100.0, 0, " %"),
        ):
            cell = QWidget()
            cell.setObjectName("PfCell")
            cell.setStyleSheet("#PfCell { background: transparent; }")
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(6)
            lb = QLabel(label + ":")
            lb.setProperty("muted", True)
            sp = QDoubleSpinBox()
            sp.setRange(mn, mx)
            sp.setDecimals(dec)
            sp.setSingleStep(0.1 if dec else 1.0)
            sp.setSuffix(suf)
            sp.setSpecialValueText("—")
            sp.setValue(mn)
            sp.setFixedWidth(96)
            install_no_wheel_without_focus(sp)
            sp.valueChanged.connect(self._schedule_metrics_save)
            self._pf_spins[attr] = (sp, mn)
            cl.addWidget(lb)
            cl.addWidget(sp)
            pf_flow.addWidget(cell)

        pf_body_layout.addWidget(pf_flow_holder)

        pf_tip_row = QHBoxLayout()
        pf_tip = QLabel("„—” oznacza brak wartości; dla Masculine/Modern możesz wpisać także 0% (100% Feminine/Classic).")
        pf_tip.setProperty("muted", True)
        pf_tip.setStyleSheet("font-size: 11px; background: transparent;")
        btn_clear_pf = QPushButton("Wyczyść")
        btn_clear_pf.setStyleSheet("padding: 3px 9px; font-size: 11px;")
        btn_clear_pf.clicked.connect(self._clear_parfumo_inputs)
        pf_tip_row.addWidget(pf_tip, 1)
        pf_tip_row.addWidget(btn_clear_pf)
        pf_body_layout.addLayout(pf_tip_row)

        self._pf_body.setVisible(self._pf_expanded)
        pfl.addWidget(self._pf_body)
        self._content_layout.addWidget(pf_card)

    def _build_external_cards(self) -> None:
        acc_card = QFrame()
        acc_card.setProperty("card", "true")
        al = QVBoxLayout(acc_card)
        al.setContentsMargins(16, 14, 16, 16)
        al.setSpacing(10)
        a_hdr = QLabel("Główne akordy")
        a_hdr.setProperty("cardHeader", True)
        self._accord_bars = AccordBarsWidget(palette=self._palette)
        al.addWidget(a_hdr)
        al.addWidget(self._accord_bars)
        self._content_layout.addWidget(acc_card)

        pyr_card = QFrame()
        pyr_card.setProperty("card", "true")
        pl = QVBoxLayout(pyr_card)
        pl.setContentsMargins(16, 14, 16, 16)
        pl.setSpacing(10)
        p_hdr = QLabel("Piramida nut i składniki")
        p_hdr.setProperty("cardHeader", True)
        self._pyramid_widget = NotePyramidWidget(palette=self._palette)
        pl.addWidget(p_hdr)
        pl.addWidget(self._pyramid_widget)
        self._content_layout.addWidget(pyr_card)

        met_card = QFrame()
        met_card.setProperty("card", "true")
        ml = QVBoxLayout(met_card)
        ml.setContentsMargins(16, 14, 16, 16)
        ml.setSpacing(10)
        m_hdr = QLabel("Parametry, trwałość, projekcja i pory roku")
        m_hdr.setProperty("cardHeader", True)
        self._metrics_widget = MetricBarsWidget(palette=self._palette)
        ml.addWidget(m_hdr)
        ml.addWidget(self._metrics_widget)
        self._content_layout.addWidget(met_card)

        desc_card = QFrame()
        desc_card.setProperty("card", "true")
        dl = QVBoxLayout(desc_card)
        dl.setContentsMargins(16, 14, 16, 16)
        dl.setSpacing(8)
        d_hdr = QLabel("Opis i podobne zapachy")
        d_hdr.setProperty("cardHeader", True)
        self._desc_label = set_plain_text_format(QLabel())
        self._desc_label.setWordWrap(True)
        self._desc_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._desc_label.setStyleSheet("line-height: 1.45; background: transparent;")

        self._similar_hdr = QLabel("Podobne / lubiane przez fanów (kliknij, aby wyszukać lub dodać do Listy Życzeń):")
        self._similar_hdr.setProperty("muted", True)
        self._similar_hdr.setStyleSheet("font-size: 11px; margin-top: 4px; background: transparent;")

        self._similar_holder = QWidget()
        self._similar_holder.setObjectName("SimilarHolder")
        self._similar_holder.setStyleSheet("#SimilarHolder { background: transparent; }")
        self._similar_flow = FlowLayout(self._similar_holder, margin=0, h_spacing=6, v_spacing=6)

        dl.addWidget(d_hdr)
        dl.addWidget(self._desc_label)
        dl.addWidget(self._similar_hdr)
        dl.addWidget(self._similar_holder)
        self._content_layout.addWidget(desc_card)

    def _rebuild_tag_buttons(self, active_tags: list[str]) -> None:
        """Aktualizuje 9 stałych przycisków QUICK_TAGS bez ich niszczenia oraz odtwarza tylko własne tagi."""
        active_lower = {t.strip().lower() for t in active_tags if t.strip()}

        # Stałe 9 przycisków tworzymy tylko raz (eliminuje koszt niszczenia/tworzenia QPushButton przy przewijaniu)
        if not self._static_tag_buttons:
            for tag in QUICK_TAGS:
                btn = self._create_tag_button(tag, checked=tag.lower() in active_lower, is_custom=False)
                self._static_tag_buttons[tag] = btn
        else:
            for tag, btn in self._static_tag_buttons.items():
                btn.setChecked(tag.lower() in active_lower)

        # Usuń wyłącznie poprzednie własne tagi
        for btn in self._custom_tag_buttons:
            self._tags_flow.removeWidget(btn)
            btn.setParent(None)
            btn.deleteLater()
        self._custom_tag_buttons.clear()

        self._tag_buttons = dict(self._static_tag_buttons)

        seen_lower = set(_QUICK_TAGS_LOWER)
        for tag in active_tags:
            clean = tag.strip()
            if not clean or clean.lower() in seen_lower:
                continue
            seen_lower.add(clean.lower())
            custom_btn = self._create_tag_button(clean, checked=True, is_custom=True)
            self._custom_tag_buttons.append(custom_btn)

    def _create_tag_button(self, tag: str, *, checked: bool, is_custom: bool) -> QPushButton:
        raw_label = f"{tag} ✕" if is_custom else tag
        tb = QPushButton(escape_qt_mnemonic(raw_label))
        tb.setCheckable(True)
        tb.setChecked(checked)
        tb.setProperty("variant", "chip")
        if is_custom:
            tb.setToolTip("Własny tag — kliknij, aby usunąć z tego perfuma")
            tb.clicked.connect(lambda _=False, t=tag: self._on_custom_tag_toggled(t))
        else:
            tb.clicked.connect(self._schedule_save)
        self._tag_buttons[tag] = tb
        self._tags_flow.addWidget(tb)
        return tb

    def _on_custom_tag_toggled(self, tag: str) -> None:
        btn = self._tag_buttons.get(tag)
        if btn is not None and not btn.isChecked():
            self._tag_buttons.pop(tag, None)
            if btn in self._custom_tag_buttons:
                self._custom_tag_buttons.remove(btn)
            self._tags_flow.removeWidget(btn)
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
        self._schedule_save()

    def _on_add_custom_tag(self) -> None:
        raw = self._custom_tag_edit.text().strip()
        if not raw:
            return
        low = raw.lower()
        for existing_tag, btn in self._tag_buttons.items():
            if existing_tag.lower() == low:
                btn.setChecked(True)
                self._custom_tag_edit.clear()
                self._schedule_save()
                return
        is_custom = low not in _QUICK_TAGS_LOWER
        created_btn = self._create_tag_button(raw, checked=True, is_custom=is_custom)
        if is_custom:
            self._custom_tag_buttons.append(created_btn)
        self._custom_tag_edit.clear()
        self._schedule_save()

    def _toggle_parfumo_card(self) -> None:
        self._pf_expanded = not self._pf_expanded
        self._pf_body.setVisible(self._pf_expanded)
        self._update_parfumo_toggle_label()

    def _clear_parfumo_inputs(self) -> None:
        for sp, mn in self._pf_spins.values():
            sp.setValue(mn)
        if self._perfume is not None:
            self._perfume.metrics.parfumo_scent_votes = 0
            self._perfume.metrics.parfumo_longevity_votes = 0
            self._perfume.metrics.parfumo_sillage_votes = 0
        self._pf_paste_status.hide()
        self._schedule_metrics_save()

    def _open_parfumo_in_browser(self) -> None:
        if self._perfume is None:
            return
        if self._perfume.parfumo_url:
            open_external_url(self._perfume.parfumo_url)
            return
        qs = urlencode({"in": 1, "filter": self._perfume.display_title})
        open_external_url(f"https://www.parfumo.com/s_perfumes_x.php?{qs}")

    def _on_paste_parfumo_clicked(self) -> None:
        self.paste_parfumo_from_clipboard()

    def paste_parfumo_from_clipboard(self, text: str | None = None) -> tuple[bool, str]:
        """Wkleja dane z Parfumo ze schowka (Ctrl+A → Ctrl+C na stronie Parfumo)."""
        if self._perfume is None:
            return False, "Wybierz najpierw perfum z listy."

        raw = text
        if raw is None:
            cb = QApplication.clipboard()
            raw = cb.text() if cb is not None else ""

        parsed = parse_parfumo_text(raw)
        metric_keys = tuple(self._pf_spins.keys())
        found_keys = [k for k in metric_keys if parsed.get(k) is not None]
        pasted_url = parsed.get("parfumo_url") or ""
        if not found_keys and not pasted_url:
            msg = (
                "⚠ Nie rozpoznano danych Parfumo w schowku — kliknij przycisk skryptu Tampermonkey "
                "na Parfumo albo naciśnij Ctrl+A → Ctrl+C."
            )
            self._pf_paste_status.setText(msg)
            self._pf_paste_status.setProperty("tone", "danger")
            self._pf_paste_status.setStyleSheet("font-size: 11px; background: transparent;")
            self._pf_paste_status.style().unpolish(self._pf_paste_status)
            self._pf_paste_status.style().polish(self._pf_paste_status)
            self._pf_paste_status.show()
            return False, msg

        self._loading = True
        try:
            for attr in found_keys:
                sp, _mn = self._pf_spins[attr]
                sp.setValue(float(parsed[attr]))  # type: ignore[literal-required]
            for vote_attr in ("parfumo_scent_votes", "parfumo_longevity_votes", "parfumo_sillage_votes"):
                if parsed.get(vote_attr) is not None:
                    setattr(self._perfume.metrics, vote_attr, int(parsed[vote_attr]))  # type: ignore[literal-required]
            if pasted_url:
                self._perfume.parfumo_url = pasted_url
                self._render_header_and_links(self._perfume, update_name=False)
        finally:
            self._loading = False

        self._metrics_dirty = True
        self._save_timer.stop()
        self._flush_user_edits()

        labels_map = {
            "parfumo_scent": ("Zapach", False),
            "parfumo_longevity": ("Trwałość", False),
            "parfumo_sillage": ("Projekcja", False),
            "parfumo_bottle": ("Flakon", False),
            "parfumo_value": ("Cena/Jakość", False),
            "parfumo_masculine": ("Masc", True),
            "parfumo_modern": ("Mod", True),
        }
        parts: list[str] = []
        for k in found_keys:
            lbl, is_pct = labels_map[k]
            val = float(parsed[k])  # type: ignore[literal-required]
            parts.append(f"{lbl} {round(val)}%" if is_pct else f"{lbl} {val:.1f}")
        if pasted_url:
            parts.append("Link URL")
        msg = f"✓ Wklejono z Parfumo ({len(parts)}): " + " · ".join(parts)
        self._pf_paste_status.setText(msg)
        self._pf_paste_status.setProperty("tone", "success")
        self._pf_paste_status.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
        self._pf_paste_status.style().unpolish(self._pf_paste_status)
        self._pf_paste_status.style().polish(self._pf_paste_status)
        self._pf_paste_status.show()
        return True, msg

    def _update_parfumo_toggle_label(self) -> None:
        arrow = "▾" if self._pf_expanded else "▸"
        summary_parts: list[str] = []
        if self._perfume is not None:
            m = self._perfume.metrics
            if m.parfumo_longevity is not None:
                summary_parts.append(f"Trwałość {m.parfumo_longevity:.1f}")
            if m.parfumo_sillage is not None:
                summary_parts.append(f"Projekcja {m.parfumo_sillage:.1f}")
            if m.parfumo_masculine is not None:
                summary_parts.append(f"Masc {round(m.parfumo_masculine)}%")
            if m.parfumo_modern is not None:
                summary_parts.append(f"Mod {round(m.parfumo_modern)}%")
        suffix = f"  —  {' · '.join(summary_parts)}" if summary_parts else ""
        self._btn_pf_toggle.setText(f"{arrow} DANE Z PARFUMO (WPISZ RĘCZNIE){suffix}")

    def set_notes_db(self, db: PerfumeDatabase | None) -> None:
        """Podpina bazę danych do widżetu osi czasu wielokrotnych notatek."""
        self.notes_timeline.set_database(db)

    def set_owned_perfumes_provider(self, provider: Callable[[], list[Perfume]] | None) -> None:
        """Podpina źródło posiadanej Kolekcji dla detektora podobieństwa (Życzenia/Sklepy)."""
        self._owned_provider = provider

    def set_shop_perfumes_provider(self, provider: Callable[[], list[Perfume]] | None) -> None:
        """Podpina źródło wszystkich zapisanych ofert sklepowych dla porównywarki cen 'Gdzie najtaniej?'."""
        self._shop_provider = provider

    def set_shop_offers_lookup(self, lookup: Callable[[Perfume], list[Perfume]] | None) -> None:
        """Podpina indeksowane O(1) wyszukiwanie ofert sklepowych dla porównywarki 'Gdzie najtaniej?'."""
        self._shop_offers_lookup = lookup

    def stop_timers(self) -> None:
        """Zatrzymuje wewnętrzne timery (wywoływane przy zamykaniu okna)."""
        self._save_timer.stop()
        self._overlap_timer.stop()
        self._heavy_render_timer.stop()

    def _on_paste_custom_image(self) -> None:
        if self._perfume is None:
            return
        cb = QApplication.clipboard()
        img = cb.image() if cb is not None else QImage()
        self.customImageRequested.emit(self._perfume, img)

    def _on_pick_custom_image_file(self) -> None:
        if self._perfume is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Wybierz zdjęcie flakonu",
            "",
            "Obrazy (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self.customImageRequested.emit(self._perfume, path)

    def _on_clear_custom_image(self) -> None:
        if self._perfume is not None:
            self.customImageRequested.emit(self._perfume, None)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._apply_palette_styles()
        self._accord_bars.set_palette_theme(palette)
        self._pyramid_widget.set_palette_theme(palette)
        self._metrics_widget.set_palette_theme(palette)
        self.notes_timeline.set_palette_theme(palette)
        if self._perfume is not None:
            self._render_price_section(self._perfume)
        if self._scroll.widget() is not None:
            self._scroll.widget().updateGeometry()
            self._scroll.widget().adjustSize()

    def _apply_img_label_style(self, has_image: bool) -> None:
        self._has_cover_image = has_image
        p = self._palette
        if has_image:
            self._img_label.setStyleSheet(
                f"background-color: #FFFFFF; border-radius: 10px; border: 1px solid {p.border_strong}; "
                f"color: {p.text_muted}; font-weight: 700;"
            )
        else:
            self._img_label.setStyleSheet(
                f"background-color: {p.surface_alt}; border-radius: 10px; border: 1px solid {p.border_strong}; "
                f"color: {p.accent}; font-size: 20px; font-weight: 800;"
            )

    def _apply_palette_styles(self) -> None:
        p = self._palette
        self._apply_img_label_style(getattr(self, "_has_cover_image", False))
        self._rank_pill.setStyleSheet(
            f"background-color: {p.accent}; color: {p.accent_text}; border-radius: 8px; "
            f"padding: 4px 10px; font-weight: 800; font-size: 13px;"
        )

    def flush_pending_edits(self) -> None:
        """Natychmiast zapisuje niezapisane jeszcze zmiany (wywoływane przy zmianie selekcji i zamykaniu okna)."""
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_user_edits()

    def discard_pending_edits(self) -> None:
        """Anuluje oczekujący zapis (np. tuż przed usunięciem perfuma)."""
        self._save_timer.stop()
        self._metrics_dirty = False

    def update_rank_badge(self, rank_position: int) -> None:
        """Lekka aktualizacja samej etykiety #rank bez przebudowywania panelu (2.1)."""
        if self._perfume is not None:
            self._perfume.rank_position = rank_position
        self._rank_pill.setText(f"#{rank_position + 1}")

    def refresh_external_fields(self, perfume: Perfume, *, sync_parfumo_inputs: bool = False) -> None:
        """Odświeża dane pobrane z sieci BEZ dotykania aktywnie edytowanego pola notatek i kursora (4.2)."""
        if self._perfume is None or self._perfume.id != perfume.id:
            self.set_perfume(perfume)
            return
        self._heavy_render_timer.stop()
        self._perfume = perfume
        self._saved_snapshot = (perfume.name, perfume.parfumo_url, perfume.tier, float(perfume.user_rating or 0.0))
        self._loading = True
        try:
            self._render_header_and_links(perfume, update_name=False)
            if sync_parfumo_inputs:
                for attr, (sp, mn) in self._pf_spins.items():
                    val = getattr(perfume.metrics, attr, None)
                    sp.setValue(float(val) if val is not None else mn)
            self._update_parfumo_toggle_label()
            self._render_external_sections(perfume, preserve_url_input=True)
        finally:
            self._loading = False

    def _flush_deferred_overlap(self) -> None:
        if self._perfume is not None:
            self._render_collection_overlap(self._perfume)

    def _flush_deferred_heavy_sections(self) -> None:
        if self._perfume is None:
            return
        p = self._perfume
        self._loading = True
        try:
            self.notes_timeline.set_context(p.id)
            self._render_external_sections(p)
        finally:
            self._loading = False

    def _on_async_thumb_ready_bound(self) -> None:
        expected_id, path = self._pending_thumb
        if not path or self._perfume is None or self._perfume.id != expected_id:
            return
        if self._perfume.image_local_path != path:
            return
        pix = PixmapCache.get_async(path, 90, 122, dpr=self.devicePixelRatioF())
        if pix is not None:
            self._apply_img_label_style(True)
            self._img_label.setText("")
            self._img_label.setPixmap(pix)

    def set_perfume(self, perfume: Perfume | None) -> None:
        prev_id = self._perfume.id if self._perfume else None
        self._overlap_timer.stop()
        self._heavy_render_timer.stop()
        self.flush_pending_edits()

        self._perfume = perfume
        if perfume is None:
            self._saved_snapshot = None
            self._pending_thumb = (None, "")
            self.notes_timeline.set_context(None)
            self._empty_box.show()
            self._scroll.hide()
            return

        self._saved_snapshot = (perfume.name, perfume.parfumo_url, perfume.tier, float(perfume.user_rating or 0.0))
        self._empty_box.hide()
        self._scroll.show()
        self._loading = True
        self._metrics_dirty = False

        try:
            self._render_header_and_links(perfume, update_name=True)
            self._render_user_controls(perfume)
            if self.isVisible() and prev_id is not None and perfume.id != prev_id:
                # Podczas szybkiego przewijania strzałkami odrocz ciężkie sekcje i SQL Dziennika o 65 ms
                self._heavy_render_timer.start()
            else:
                self.notes_timeline.set_context(perfume.id)
                self._render_external_sections(perfume)
            if perfume.id != prev_id:
                self._scroll.verticalScrollBar().setValue(0)
        finally:
            self._loading = False

    def _render_header_and_links(self, perfume: Perfume, *, update_name: bool) -> None:
        if update_name:
            self._name_edit.setText(perfume.display_title)
        self._rank_pill.setText(f"#{perfume.rank_position + 1}")

        img_path = perfume.image_local_path
        self._pending_thumb = (perfume.id, img_path)
        pix = PixmapCache.get_async(
            img_path,
            90,
            122,
            dpr=self.devicePixelRatioF(),
            on_ready=self._on_async_thumb_ready_bound if img_path else None,
        )
        if pix is not None:
            self._apply_img_label_style(True)
            self._img_label.setText("")
            self._img_label.setPixmap(pix)
        else:
            self._apply_img_label_style(False)
            self._img_label.setPixmap(QPixmap())
            initials = "".join(w[0].upper() for w in perfume.display_title.split()[:2]) or "P"
            self._img_label.setText(initials)

        meta_parts = [x for x in (perfume.brand, perfume.release_year, perfume.gender, perfume.concentration) if x]
        self._meta_label.setText(" · ".join(meta_parts) if meta_parts else "Brak podstawowej specyfikacji")

        extra_lines: list[str] = []
        if perfume.list_type == "shop" and perfume.shop_name:
            extra_lines.append(f"🏪 Sklep / sprzedawca: {perfume.shop_name}")
        if perfume.perfumer:
            extra_lines.append(f"Perfumiarz (Nos): {perfume.perfumer}")
        if perfume.family:
            fam = f"{perfume.family} / {perfume.subfamily}" if perfume.subfamily else perfume.family
            extra_lines.append(f"Rodzina: {fam}")
        if perfume.raw_input and perfume.raw_input != perfume.display_title:
            extra_lines.append(f"Wklejono jako: „{perfume.raw_input}”")
        self._specs_extra_label.setText("\n".join(extra_lines))
        self._specs_extra_label.setVisible(bool(extra_lines))

        clear_layout_widgets(self._links_flow)
        link_specs = (
            ("Fragrantica.pl ↗", perfume.fragrantica_url),
            ("Fragrantica.com ↗", perfume.fragrantica_en_url),
            ("Parfumo ↗", perfume.parfumo_url),
            ("Scento ↗", perfume.scento_url),
            ("PerfumeHub ↗", perfume.perfumehub_url),
        )
        any_link = False
        for label, url in link_specs:
            if not url:
                continue
            any_link = True
            btn = QPushButton(label)
            btn.setProperty("variant", "link")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(plain_tooltip(url))
            btn.clicked.connect(lambda _=False, u=url: open_external_url(u))
            self._links_flow.addWidget(btn)
        if not any_link:
            no_l = QLabel("Brak znalezionych linków — użyj „Odśwież z sieci” lub „Linki / Szukaj”")
            no_l.setProperty("muted", True)
            no_l.setStyleSheet("font-size: 11px; background: transparent;")
            self._links_flow.addWidget(no_l)

        if perfume.list_type == "shop":
            self._btn_move_list.setText("📋 Kopiuj na Życzenia")
            self._btn_move_list.setToolTip("Kopiuje zapach na Listę Życzeń (oryginał pozostaje w ofercie sklepu)")
            self._btn_move_to_owned.show()
        elif perfume.list_type == "wishlist":
            self._btn_move_list.setText("✓ Mam! Do Kolekcji")
            self._btn_move_list.setToolTip("Przenosi zapach z Listy Życzeń do Mojej Kolekcji")
            self._btn_move_to_owned.hide()
        else:
            self._btn_move_list.setText("☆ Na Listę życzeń")
            self._btn_move_list.setToolTip("Przenosi zapach z Kolekcji na Listę Życzeń")
            self._btn_move_to_owned.hide()
        self._rebuild_copy_to_menu(perfume)

        if perfume.enrichment_status == "fetching":
            self._status_lbl.setText("⏳ Trwa pobieranie danych ze źródeł online...")
        elif perfume.enrichment_sources:
            txt = f"Źródła danych: {', '.join(perfume.enrichment_sources)}"
            if perfume.enrichment_error:
                txt += f"\n⚠ {perfume.enrichment_error}"
            self._status_lbl.setText(txt)
        elif perfume.enrichment_error:
            self._status_lbl.setText(f"Uwaga: {perfume.enrichment_error}")
        else:
            self._status_lbl.setText("Dane jeszcze nie pobrane z sieci.")

    def _render_user_controls(self, perfume: Perfume) -> None:
        self._rating_spin.setValue(float(perfume.user_rating or 0.0))
        tier_btn = self._tier_buttons.get(perfume.tier, self._tier_buttons[""])
        tier_btn.setChecked(True)
        self._volume_edit.setText(perfume.volume)
        self._kind_combo.setCurrentText(perfume.item_kind)
        self._remaining_spin.setValue(int(perfume.remaining_pct) if perfume.remaining_pct is not None else -1)
        self._rebuild_tag_buttons(perfume.user_tags)
        self._notes_edit.setPlainText(perfume.user_notes)

        for attr, (sp, mn) in self._pf_spins.items():
            val = getattr(perfume.metrics, attr, None)
            sp.setValue(float(val) if val is not None else mn)
        self._pf_paste_status.hide()
        self._pf_paste_status.setText("")
        self._update_parfumo_toggle_label()
        self._saved_indicator.setText("✓ Zapisano")

    def _render_external_sections(self, perfume: Perfume, *, preserve_url_input: bool = False) -> None:
        self._render_price_section(perfume, preserve_url_input=preserve_url_input)
        if self.isVisible() and perfume.list_type in ("wishlist", "shop"):
            self._overlap_timer.start()
        else:
            self._render_collection_overlap(perfume)
        self._accord_bars.set_accords(perfume.accords)
        self._pyramid_widget.set_notes(
            perfume.notes,
            character_words=perfume.character_words,
            signature_materials=perfume.signature_materials,
        )
        self._metrics_widget.set_metrics(perfume.metrics)
        self._desc_label.setText(perfume.description or "Brak opisu zapachu.")

        clear_layout_widgets(self._similar_flow)
        if perfume.similar_perfumes:
            self._similar_hdr.show()
            self._similar_holder.show()
            for sim_name in perfume.similar_perfumes[:8]:
                sbtn = QPushButton(escape_qt_mnemonic(sim_name))
                sbtn.setProperty("variant", "chip")
                sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
                sbtn.clicked.connect(lambda _=False, n=sim_name: self.similarPerfumeClicked.emit(n))
                self._similar_flow.addWidget(sbtn)
        else:
            self._similar_hdr.hide()
            self._similar_holder.hide()

    def current_perfume_id(self) -> int | None:
        return self._perfume.id if self._perfume else None

    def _on_name_editing_finished(self) -> None:
        """Przywraca poprzednią nazwę, jeśli użytkownik zostawił puste pole tytułu."""
        if self._loading or self._perfume is None:
            return
        if not self._name_edit.text().strip():
            self._loading = True
            try:
                self._name_edit.setText(self._perfume.display_title)
            finally:
                self._loading = False
            self._saved_indicator.setText("Nazwa nie może być pusta — przywrócono")

    def _schedule_save(self) -> None:
        if self._loading or self._perfume is None:
            return
        self._saved_indicator.setText("Zapisywanie...")
        self._save_timer.start()

    def _schedule_metrics_save(self) -> None:
        if self._loading or self._perfume is None:
            return
        self._metrics_dirty = True
        self._saved_indicator.setText("Zapisywanie...")
        self._save_timer.start()

    def _flush_user_edits(self) -> None:
        if self._perfume is None:
            return
        new_name = self._name_edit.text().strip()
        if new_name:
            self._perfume.name = new_name
        self._perfume.user_rating = float(self._rating_spin.value())
        selected_tier = ""
        for tval, btn in self._tier_buttons.items():
            if btn.isChecked():
                selected_tier = tval
                break
        self._perfume.tier = selected_tier
        self._perfume.volume = self._volume_edit.text().strip()
        self._perfume.item_kind = self._kind_combo.currentText().strip()
        rem_val = int(self._remaining_spin.value())
        self._perfume.remaining_pct = rem_val if rem_val >= 0 else None
        self._perfume.user_tags = [tag for tag, btn in self._tag_buttons.items() if btn.isChecked()]
        self._perfume.user_notes = self._notes_edit.toPlainText()

        metrics_changed = self._metrics_dirty
        if metrics_changed:
            for attr, (sp, mn) in self._pf_spins.items():
                v = float(sp.value())
                setattr(self._perfume.metrics, attr, None if v <= mn + 1e-6 else v)
            self._update_parfumo_toggle_label()
            self._metrics_widget.set_metrics(self._perfume.metrics)
            self._metrics_dirty = False

        prev_snap = self._saved_snapshot
        new_snap = (
            self._perfume.name,
            self._perfume.parfumo_url,
            self._perfume.tier,
            float(self._perfume.user_rating or 0.0),
        )
        self.last_save_included_metrics = metrics_changed
        self.last_save_name_or_url_changed = (
            prev_snap is None or prev_snap[0] != new_snap[0] or prev_snap[1] != new_snap[1]
        )
        self.last_save_taste_changed = (
            metrics_changed or prev_snap is None or prev_snap[2] != new_snap[2] or prev_snap[3] != new_snap[3]
        )
        self._saved_snapshot = new_snap
        self._saved_indicator.setText("✓ Zapisano")
        self.userFieldsChanged.emit(self._perfume)

    def _on_refresh_clicked(self) -> None:
        if self._perfume is None:
            return
        self.flush_pending_edits()
        self.refreshRequested.emit(self._perfume, "")

    def _on_manage_links_clicked(self) -> None:
        if self._perfume is None:
            return
        self.flush_pending_edits()
        self.manageLinksRequested.emit(self._perfume)

    def _open_perfumehub_search(self) -> None:
        if self._perfume is None:
            return
        qs = urlencode({"q": self._perfume.display_title})
        open_external_url(f"https://perfumehub.pl/search?{qs}")

    def _on_fetch_perfumehub_clicked(self) -> None:
        if self._perfume is None:
            return
        raw = self._ph_url_edit.text().strip()
        if not raw:
            self._open_perfumehub_search()
            return
        src, norm = classify_supported_url(raw)
        if src != "perfumehub":
            self._price_main_lbl.setText("⚠ Podaj prawidłowy adres ze strony perfumehub.pl.")
            self._price_main_lbl.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {self._palette.danger}; background: transparent;"
            )
            return
        self.flush_pending_edits()
        self.refreshRequested.emit(self._perfume, norm)

    def _render_price_section(self, perfume: Perfume, *, preserve_url_input: bool = False) -> None:
        p_pal = self._palette
        if not (preserve_url_input and self._ph_url_edit.hasFocus()):
            self._ph_url_edit.setText(perfume.perfumehub_url)

        view = build_price_summary(perfume)
        main_txt = view.main_text
        db_ref = getattr(self.notes_timeline, "_db", None)
        raw_hist: list[dict] = []
        if db_ref is not None and perfume.id is not None:
            from src.pricing import PriceHistoryPoint, compute_price_trend, format_price_trend_badge  # noqa: PLC0415

            raw_hist = db_ref.list_price_history(perfume.id, limit=50)
            pts = [
                PriceHistoryPoint(
                    price_pln=float(h["price_pln"]),
                    volume_ml=float(h["volume_ml"]),
                    per_100ml=float(h["per_100ml"]),
                    recorded_at=str(h["recorded_at"]),
                )
                for h in raw_hist
            ]
            trend_badge = format_price_trend_badge(compute_price_trend(pts))
            if trend_badge:
                main_txt = f"{main_txt}\n{trend_badge}" if main_txt else trend_badge
        self._last_price_history = list(raw_hist)
        if raw_hist:
            self._btn_price_history.setText(f"📈 Historia ({len(raw_hist)})")
            self._btn_price_history.show()
        else:
            self._btn_price_history.hide()
        self._price_main_lbl.setText(main_txt)
        if view.tone == "accent":
            self._price_main_lbl.setStyleSheet(
                f"font-size: 13px; font-weight: 600; color: {p_pal.accent}; background: transparent;"
            )
        elif view.tone == "success":
            self._price_main_lbl.setStyleSheet(
                f"font-size: 13px; font-weight: 600; color: {p_pal.success}; background: transparent;"
            )
        else:
            self._price_main_lbl.setStyleSheet(
                f"font-size: 12px; color: {p_pal.text_muted}; background: transparent;"
            )

        if view.variants_text:
            self._price_variants_lbl.setText(view.variants_text)
            self._price_variants_lbl.show()
        else:
            self._price_variants_lbl.hide()

        self._render_cross_shop_offers(perfume)

    def _on_show_price_history(self) -> None:
        if not self._perfume or not self._last_price_history:
            return
        from src.ui.price_history_dialog import PriceHistoryDialog  # noqa: PLC0415

        dlg = PriceHistoryDialog(
            self._perfume.display_title,
            self._last_price_history,
            palette=self._palette,
            parent=self,
        )
        dlg.exec()

    def _render_cross_shop_offers(self, perfume: Perfume) -> None:
        """Porównywarka 'Gdzie najtaniej?' między wszystkimi zapisanymi sklepami."""
        if self._shop_offers_lookup is not None:
            matched_perfumes = self._shop_offers_lookup(perfume)
        elif self._shop_provider is not None:
            all_shop = self._shop_provider()
            if not all_shop:
                self._shop_offers_lbl.hide()
                return
            target_names = {
                " ".join(raw.strip().casefold().split())
                for raw in (perfume.name, perfume.official_name, perfume.display_title)
                if raw and len(raw.strip()) >= 3
            }
            target_frag = (perfume.fragrantica_url or perfume.fragrantica_en_url or "").strip().casefold()
            matched_perfumes = []
            for sp in all_shop:
                sp_frag = (sp.fragrantica_url or sp.fragrantica_en_url or "").strip().casefold()
                if target_frag and sp_frag and target_frag == sp_frag:
                    matched_perfumes.append(sp)
                    continue
                sp_names = {
                    " ".join(raw.strip().casefold().split())
                    for raw in (sp.name, sp.official_name, sp.display_title)
                    if raw and len(raw.strip()) >= 3
                }
                if target_names & sp_names:
                    matched_perfumes.append(sp)
        else:
            self._shop_offers_lbl.hide()
            return

        offers_text = format_cross_shop_offers(perfume, matched_perfumes)
        if not offers_text:
            self._shop_offers_lbl.hide()
            return
        self._shop_offers_lbl.setText(offers_text)
        self._shop_offers_lbl.setStyleSheet(
            f"font-size: 11.5px; font-weight: 600; color: {self._palette.blue}; background: transparent;"
        )
        self._shop_offers_lbl.show()

    def _render_collection_overlap(self, perfume: Perfume) -> None:
        clear_layout_widgets(self._overlap_flow)
        if self._owned_provider is None or perfume.list_type not in ("wishlist", "shop"):
            self._overlap_card.hide()
            return
        owned = self._owned_provider()
        sig = tuple((p.id, p.updated_at, p.rank_position, p.name) for p in owned)
        if getattr(self, "_sim_index_sig", None) != sig:
            from src.similarity_checker import CollectionSimilarityIndex  # noqa: PLC0415

            self._sim_index = CollectionSimilarityIndex(owned)
            self._sim_index_sig = sig
        hits = find_similar_in_collection(
            perfume, owned, min_score_pct=58, top_k=3, similarity_index=self._sim_index
        )
        if not hits:
            self._overlap_card.hide()
            return
        for hit in hits:
            lbl = f"⚖️ {hit.owned_perfume.display_title} ({hit.score_pct}% · {hit.reason})"
            btn = QPushButton(escape_qt_mnemonic(lbl))
            btn.setProperty("variant", "chip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip("Kliknij, aby porównać ten zapach z Twoim flakonem obok siebie")
            btn.clicked.connect(
                lambda _=False, cand=perfume, own=hit.owned_perfume: self.comparePairRequested.emit(cand, own)
            )
            self._overlap_flow.addWidget(btn)
        self._overlap_card.show()

    def set_available_shops(self, shops: list[Shop]) -> None:
        self._available_shops = [s for s in shops if s.id is not None]
        if self._perfume is not None:
            self._rebuild_copy_to_menu(self._perfume)

    def _rebuild_copy_to_menu(self, perfume: Perfume) -> None:
        populate_copy_to_menu(
            self._copy_to_menu,
            list_type=perfume.list_type,
            available_shops=self._available_shops,
            current_shop_id=perfume.shop_id,
            on_copy_target=self._on_copy_to_target_clicked,
        )
        self._btn_copy_to.setEnabled(not self._copy_to_menu.isEmpty())

    def _on_move_list_clicked(self) -> None:
        if self._perfume is None:
            return
        self.flush_pending_edits()
        if self._perfume.list_type == "shop":
            self.copyToTargetRequested.emit(self._perfume, "wishlist", None)
        else:
            self.moveListRequested.emit(self._perfume)

    def _on_copy_to_target_clicked(self, target_list: str, target_shop_id: int | None) -> None:
        if self._perfume is not None:
            self.flush_pending_edits()
            self.copyToTargetRequested.emit(self._perfume, target_list, target_shop_id)

    def _on_layering_clicked(self) -> None:
        if self._perfume is not None:
            self.layeringRequested.emit(self._perfume)

    def _on_delete_clicked(self) -> None:
        if self._perfume is None:
            return
        self.deleteRequested.emit(self._perfume)
