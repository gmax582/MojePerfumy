"""Panel inspektora pojedynczego perfuma: pełna specyfikacja, linki, akordy, nuty i moje notatki."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from PySide6.QtCore import QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QCompleter,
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

from src.enrichment import classify_supported_url, open_external_url
from src.models import ITEM_KINDS, QUICK_TAGS, Perfume, Shop
from src.ui.detail_panel_parfumo_mixin import DetailPanelParfumoMixin
from src.ui.detail_panel_sections_mixin import DetailPanelSectionsMixin
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import (
    FlowLayout,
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


class PerfumeDetailPanel(DetailPanelParfumoMixin, DetailPanelSectionsMixin, QWidget):
    """Prawy panel ze wszystkimi właściwościami perfuma oraz edytorem notatek."""

    userFieldsChanged = Signal(object)  # Perfume
    refreshRequested = Signal(object, str)  # Perfume, manual_url ("" jeśli auto)
    refreshSourceRequested = Signal(object, str)  # Perfume, only_source
    copyRequested = Signal(object, str)  # Perfume, mode ('plain'|'details'|'links')
    moveToShopRequested = Signal(object, int)  # Perfume, target_shop_id
    copyToProfileRequested = Signal(object, int, str)  # Perfume, target_profile_id, target_list
    manageLinksRequested = Signal(object)  # Perfume
    deleteRequested = Signal(object)  # Perfume
    moveListRequested = Signal(object)  # Perfume (przenieś Kolekcja <-> Lista życzeń)
    moveToTargetListRequested = Signal(object, str)  # Perfume, target_list_type ('owned'|'wishlist'|'shop')
    copyToTargetRequested = Signal(object, str, object)  # Perfume, target_list_type, target_shop_id | None
    similarPerfumeClicked = Signal(str)  # nazwa podobnego perfuma
    comparePairRequested = Signal(object, object)  # candidate Perfume, owned Perfume
    customImageRequested = Signal(object, object)  # Perfume, QImage | str | None
    layeringRequested = Signal(object)  # Perfume -> otwiera Konstruktor Layeringu
    shopOfferClicked = Signal(int)  # perfume_id oferty sklepowej
    quickWearRequested = Signal(object)  # Perfume -> szybkie „🧴 Start aplikacji”
    sendToArenaRequested = Signal(object)  # Perfume -> szybkie wysłanie do Areny Testów
    addToCartRequested = Signal(object)  # Perfume -> dodaj do Koszyka Zakupowego
    priceAlertRequested = Signal(object)  # Perfume -> otwórz Centrum Okazji dla zapachu
    dupeFinderRequested = Signal(object)  # Perfume -> otwórz Zamienniki DNA
    decantStudioRequested = Signal(object)  # Perfume -> otwórz Stragan dla flakonu
    ledgerHistoryRequested = Signal(object)  # Perfume -> otwórz Księgę Transakcji dla zapachu
    addToCapsuleRequested = Signal(object)  # Perfume -> dodaj do Kapsuły
    batchTrackerRequested = Signal(object)  # Perfume -> otwórz Partie i macerację
    parfumoUndoSnapshot = Signal(object, object, str)  # Perfume, prev_state_dict, label
    userFieldUndoSnapshot = Signal(object, object, str)  # Perfume, prev_fields_dict, label
    termFilterClicked = Signal(str)  # akord lub nuta kliknięta w panelu
    termFilterWithMode = Signal(str, bool)  # (token, append) dla Ctrl+klik / Shift+klik
    upgradeToBottleRequested = Signal(object)  # Perfume -> awans odlewki/próbki na pełny flakon
    openNotesDialogRequested = Signal(object)  # Perfume -> pełne okno Dziennika
    rankBadgeClicked = Signal(object)  # Perfume -> ustaw #N

    def __init__(self, palette: ThemePalette = DARK_PALETTE, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = palette
        self._perfume: Perfume | None = None
        self._owned_provider: Callable[[], list[Perfume]] | None = None
        self._wishlist_provider: Callable[[], list[Perfume]] | None = None
        self._shop_provider: Callable[[], list[Perfume]] | None = None
        self._shop_offers_lookup: Callable[[Perfume], list[Perfume]] | None = None
        self._price_history_provider: Callable[[int, int], list[dict]] | None = None
        self._price_history_provider_is_custom: bool = False
        self._available_shops: list[Shop] = []
        self._other_profiles: list = []
        self._loading = False
        self._metrics_dirty = False
        self.last_save_included_metrics = False
        self.last_save_name_or_url_changed = False
        self.last_save_taste_changed = False
        self._saved_snapshot: tuple[str, str, str, float] | None = None
        self._pending_thumb: tuple[int | None, str] = (None, "")
        self._pf_expanded = False
        self._spec_expanded = False
        self._spec_dirty = False
        self.last_save_included_specs = False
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
        self._build_manual_specs_card()
        self._build_external_cards()
        self._accord_bars.termActionClicked.connect(self._on_term_action_clicked)
        self._pyramid_widget.termActionClicked.connect(self._on_term_action_clicked)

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
        self._act_clear_img = img_menu.addAction("✕ Usuń zdjęcie")
        self._act_clear_img.triggered.connect(self._on_clear_custom_image)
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
        self._rank_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rank_pill.setToolTip("Kliknij, aby ustawić dokładną pozycję w rankingu (#N)")
        self._rank_pill.mousePressEvent = lambda ev: (  # type: ignore[method-assign]
            self.rankBadgeClicked.emit(self._perfume)
            if (ev.button() == Qt.MouseButton.LeftButton and self._perfume is not None)
            else None
        )
        name_row.addWidget(self._rank_pill)
        info_col.addLayout(name_row)

        self._meta_label = set_plain_text_format(QLabel())
        self._meta_label.setWordWrap(True)
        self._meta_label.setProperty("muted", True)
        self._meta_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self._meta_label.setToolTip("Kliknij, aby przefiltrować listę po marce (Shift+klik = wyklucz)")
        self._meta_label.mousePressEvent = self._on_meta_brand_clicked  # type: ignore[method-assign]
        info_col.addWidget(self._meta_label)

        self._specs_extra_label = set_plain_text_format(QLabel())
        self._specs_extra_label.setWordWrap(True)
        self._specs_extra_label.setStyleSheet("font-size: 12px; background: transparent;")
        self._specs_extra_label.mousePressEvent = self._on_specs_perfumer_clicked  # type: ignore[method-assign]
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

        self._btn_refresh = QPushButton("🔄 Odśwież z sieci ▾")
        self._btn_refresh.setProperty("variant", "primary")
        self._btn_refresh.setToolTip("Odśwież wszystkie źródła lub wybierz pojedyncze (Fragrantica / Parfumo / PerfumeHub)")
        from src.ui.perfume_actions import add_refresh_source_menu  # noqa: PLC0415

        _ref_menu = QMenu(self._btn_refresh)
        _ref_sub = add_refresh_source_menu(
            _ref_menu,
            self._on_refresh_clicked,
            lambda src: self._on_refresh_source_clicked(src),
            label="Źródła",
        )
        self._btn_refresh.setMenu(_ref_sub)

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

        self._btn_quick_wear = QPushButton("🧴 Start")
        self._btn_quick_wear.setToolTip("Szybko zaloguj dzisiejszą aplikację tego zapachu w Dzienniku")
        self._btn_quick_wear.clicked.connect(self._on_quick_wear_clicked)

        self._btn_send_arena = QPushButton("⚔️ Arena")
        self._btn_send_arena.setToolTip("Przejdź do Areny Testów z tym zapachem")
        self._btn_send_arena.clicked.connect(self._on_send_arena_clicked)

        self._btn_add_cart = QPushButton("🛒 Do Koszyka")
        self._btn_add_cart.setToolTip("Otwórz Koszyk Zakupowy z zaznaczoną tą pozycją")
        self._btn_add_cart.clicked.connect(self._on_add_cart_clicked)
        self._btn_add_cart.hide()

        self._btn_tools_more = QPushButton("⋯ Narzędzia ▾")
        self._btn_tools_more.setToolTip("Szybkie przejścia dla tego zapachu (Zamienniki DNA, Stragan, Księga, Alert cenowy)")
        tools_menu = QMenu(self._btn_tools_more)
        act_dupe = tools_menu.addAction("🔍 Szukaj zamienników i klonów DNA...")
        act_dupe.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.dupeFinderRequested.emit(self._perfume))
        )
        self._act_tool_decant = tools_menu.addAction("🧪 Wystaw / edytuj w Straganie...")
        self._act_tool_decant.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.decantStudioRequested.emit(self._perfume))
        )
        self._act_tool_capsule = tools_menu.addAction("🧳 Dodaj do Kapsuły...")
        self._act_tool_capsule.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.addToCapsuleRequested.emit(self._perfume))
        )
        self._act_tool_batch = tools_menu.addAction("🧴 Partie i maceracja...")
        self._act_tool_batch.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.batchTrackerRequested.emit(self._perfume))
        )
        self._act_tool_upgrade = tools_menu.addAction("🧴 Kupiłem pełny flakon (awansuj)...")
        self._act_tool_upgrade.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.upgradeToBottleRequested.emit(self._perfume))
        )
        act_ledger = tools_menu.addAction("💰 Historia w Księdze Transakcji...")
        act_ledger.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.ledgerHistoryRequested.emit(self._perfume))
        )
        self._act_tool_alert = tools_menu.addAction("🔔 Alert cenowy...")
        self._act_tool_alert.triggered.connect(
            lambda: self._perfume is not None and (self.flush_pending_edits(), self.priceAlertRequested.emit(self._perfume))
        )
        tools_menu.addSeparator()
        _clip_sub = tools_menu.addMenu("📋 Kopiuj do schowka")
        _clip_sub.addAction("Czystą nazwę", lambda: self._perfume is not None and self.copyRequested.emit(self._perfume, "plain"))
        _clip_sub.addAction("Nazwę + poj. + cenę", lambda: self._perfume is not None and self.copyRequested.emit(self._perfume, "details"))
        _clip_sub.addAction("Z linkami", lambda: self._perfume is not None and self.copyRequested.emit(self._perfume, "links"))
        self._tool_move_shop_menu = tools_menu.addMenu("🏪 Przenieś do innego sklepu")
        self._tool_move_shop_menu.menuAction().setVisible(False)
        self._tool_copy_profile_menu = tools_menu.addMenu("📤 Kopiuj do profilu...")
        self._tool_copy_profile_menu.menuAction().setVisible(False)
        self._btn_tools_more.setMenu(tools_menu)

        self._btn_delete = QPushButton("🗑 Usuń")
        self._btn_delete.setProperty("variant", "danger")
        self._btn_delete.clicked.connect(self._on_delete_clicked)

        for btn in (
            self._btn_refresh,
            self._btn_manage_links,
            self._btn_quick_wear,
            self._btn_send_arena,
            self._btn_add_cart,
            self._btn_layering,
            self._btn_move_list,
            self._btn_move_to_owned,
            self._btn_copy_to,
            self._btn_tools_more,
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
        self._rating_spin.setSpecialValueText("—")
        self._rating_spin.setSuffix(" / 10")
        self._rating_spin.setFixedWidth(116)
        install_no_wheel_without_focus(self._rating_spin)
        self._rating_spin.valueChanged.connect(self._schedule_save)

        btn_clr_rating = QPushButton("✕")
        btn_clr_rating.setProperty("variant", "icon")
        btn_clr_rating.setFixedSize(26, 26)
        btn_clr_rating.setToolTip("Wyczyść ocenę (ustaw brak oceny)")
        btn_clr_rating.clicked.connect(self._on_clear_rating_clicked)

        controls_row.addWidget(r_lbl)
        controls_row.addWidget(self._rating_spin)
        controls_row.addWidget(btn_clr_rating)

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
            btn.clicked.connect(lambda _=False, tv=tier_val: self._on_tier_button_clicked(tv))
            self._tier_group.addButton(btn)
            self._tier_buttons[tier_val] = btn
            controls_row.addWidget(btn)
        controls_row.addStretch()
        nl.addLayout(controls_row)

        def _meta_cell(*widgets: QWidget) -> QWidget:
            cell = QWidget()
            cell.setObjectName("MetaCell")
            cell.setStyleSheet("#MetaCell { background: transparent; }")
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(5)
            for w in widgets:
                cl.addWidget(w)
            return cell

        meta_host = QWidget()
        meta_host.setObjectName("MetaInputsHost")
        meta_host.setStyleSheet("#MetaInputsHost { background: transparent; }")
        meta_inputs = FlowLayout(meta_host, margin=0, h_spacing=12, v_spacing=6)
        v_lbl = QLabel("Pojemność:")
        v_lbl.setProperty("muted", True)
        self._volume_edit = QLineEdit()
        self._volume_edit.setPlaceholderText("np. 1ml, 10ml, 100ml")
        self._volume_edit.setFixedWidth(108)
        self._volume_edit.textChanged.connect(self._schedule_save)

        k_lbl = QLabel("Forma:")
        k_lbl.setProperty("muted", True)
        self._kind_combo = QComboBox()
        self._kind_combo.setEditable(True)
        self._kind_combo.addItems(list(ITEM_KINDS))
        self._kind_combo.setFixedWidth(116)
        install_no_wheel_without_focus(self._kind_combo)
        self._kind_combo.currentTextChanged.connect(self._schedule_save)

        pr_lbl = QLabel("Cena:")
        pr_lbl.setProperty("muted", True)
        self._price_edit = QLineEdit()
        self._price_edit.setPlaceholderText("np. 120 zł")
        self._price_edit.setToolTip("Własna cena zakupu lub oferty sklepowej (używana do przelicznika zł/100ml, okazji i koszyka)")
        self._price_edit.setFixedWidth(96)
        self._price_edit.textChanged.connect(self._schedule_save)

        self._rem_lbl = QLabel("Pozostało:")
        self._rem_lbl.setProperty("muted", True)
        self._remaining_spin = QSpinBox()
        self._remaining_spin.setRange(-1, 100)
        self._remaining_spin.setSingleStep(5)
        self._remaining_spin.setSpecialValueText("—")
        self._remaining_spin.setSuffix("%")
        self._remaining_spin.setFixedWidth(78)
        self._remaining_spin.setToolTip("Szacowany poziom pozostałego płynu w flakonie/odlewce (0–100%, '—' = nieśledzony)")
        install_no_wheel_without_focus(self._remaining_spin)
        self._remaining_spin.valueChanged.connect(self._schedule_save)

        self._btn_rem_minus = QPushButton("−5%")
        self._btn_rem_minus.setProperty("variant", "ghost")
        self._btn_rem_minus.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_minus.setToolTip("Odejmij 5% z pozostałego poziomu płynu")
        self._btn_rem_minus.clicked.connect(self._on_decrement_remaining_pct)

        self._btn_rem_plus = QPushButton("+5%")
        self._btn_rem_plus.setProperty("variant", "ghost")
        self._btn_rem_plus.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_plus.setToolTip("Dodaj 5% do pozostałego poziomu płynu")
        self._btn_rem_plus.clicked.connect(self._on_increment_remaining_pct)

        self._btn_rem_full = QPushButton("100%")
        self._btn_rem_full.setProperty("variant", "ghost")
        self._btn_rem_full.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_full.setToolTip("Ustaw pełny flakon (100%)")
        self._btn_rem_full.clicked.connect(lambda: self._set_remaining_with_undo(100))

        self._btn_rem_50 = QPushButton("50%")
        self._btn_rem_50.setProperty("variant", "ghost")
        self._btn_rem_50.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_50.setToolTip("Ustaw 50%")
        self._btn_rem_50.clicked.connect(lambda: self._set_remaining_with_undo(50))

        self._btn_rem_25 = QPushButton("25%")
        self._btn_rem_25.setProperty("variant", "ghost")
        self._btn_rem_25.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_25.setToolTip("Ustaw 25%")
        self._btn_rem_25.clicked.connect(lambda: self._set_remaining_with_undo(25))

        self._btn_rem_0 = QPushButton("0%")
        self._btn_rem_0.setProperty("variant", "ghost")
        self._btn_rem_0.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_0.setToolTip("Oznacz pusty flakon (0%)")
        self._btn_rem_0.clicked.connect(lambda: self._set_remaining_with_undo(0))

        self._btn_rem_clr = QPushButton("—")
        self._btn_rem_clr.setProperty("variant", "ghost")
        self._btn_rem_clr.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        self._btn_rem_clr.setToolTip("Wyczyść śledzenie poziomu płynu")
        self._btn_rem_clr.clicked.connect(lambda: self._set_remaining_with_undo(-1))

        btn_vol_presets = QPushButton("Poj. ▾")
        btn_vol_presets.setProperty("variant", "ghost")
        btn_vol_presets.setStyleSheet("padding: 2px 6px; font-size: 10.5px;")
        btn_vol_presets.setToolTip("Szybkie presety pojemności")
        vol_menu = QMenu(btn_vol_presets)
        for vtxt in ("1ml", "2ml", "5ml", "10ml", "30ml", "50ml", "75ml", "100ml", "125ml", "200ml"):
            vol_menu.addAction(vtxt, lambda _=False, v=vtxt: self._apply_volume_preset(v))
        btn_vol_presets.setMenu(vol_menu)

        meta_inputs.addWidget(_meta_cell(v_lbl, self._volume_edit, btn_vol_presets))
        meta_inputs.addWidget(_meta_cell(k_lbl, self._kind_combo))
        meta_inputs.addWidget(_meta_cell(pr_lbl, self._price_edit))
        self._rem_cell = _meta_cell(
            self._rem_lbl,
            self._remaining_spin,
            self._btn_rem_minus,
            self._btn_rem_plus,
            self._btn_rem_full,
            self._btn_rem_50,
            self._btn_rem_25,
            self._btn_rem_0,
            self._btn_rem_clr,
        )
        meta_inputs.addWidget(self._rem_cell)
        nl.addWidget(meta_host)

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
        self._custom_tag_model = QStringListModel(list(QUICK_TAGS), self)
        tag_completer = QCompleter(self._custom_tag_model, self._custom_tag_edit)
        tag_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        tag_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._custom_tag_edit.setCompleter(tag_completer)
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
        t_hdr_row = QHBoxLayout()
        t_hdr = QLabel("🕒 Dziennik testów i notatek (oś czasu projekcji)")
        t_hdr.setProperty("cardHeader", True)
        btn_open_tl = QPushButton("↗ Otwórz w oknie")
        btn_open_tl.setProperty("variant", "ghost")
        btn_open_tl.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        btn_open_tl.setToolTip("Otwórz pełny dziennik testów w osobnym oknie")
        btn_open_tl.clicked.connect(
            lambda: self.openNotesDialogRequested.emit(self._perfume) if self._perfume is not None else None
        )
        t_hdr_row.addWidget(t_hdr)
        t_hdr_row.addStretch()
        t_hdr_row.addWidget(btn_open_tl)
        tl.addLayout(t_hdr_row)
        self.notes_timeline = PerfumeNotesTimelineWidget(palette=self._palette, parent=timeline_card)
        tl.addWidget(self.notes_timeline)
        self._content_layout.addWidget(timeline_card)

        self._build_price_card()

    def _build_manual_specs_card(self) -> None:
        spec_card = QFrame()
        spec_card.setProperty("card", "true")
        sl = QVBoxLayout(spec_card)
        sl.setContentsMargins(16, 11, 16, 11)
        sl.setSpacing(8)
        self._btn_spec_toggle = QPushButton("▸ SPECYFIKACJA (EDYTUJ RĘCZNIE)")
        self._btn_spec_toggle.setProperty("variant", "collapse")
        self._btn_spec_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_spec_toggle.clicked.connect(self._toggle_specs_card)
        sl.addWidget(self._btn_spec_toggle)

        self._spec_body = QWidget()
        self._spec_body.setObjectName("SpecBody")
        self._spec_body.setStyleSheet("#SpecBody { background: transparent; }")
        sbl = QVBoxLayout(self._spec_body)
        sbl.setContentsMargins(0, 4, 0, 2)
        sbl.setSpacing(6)

        holder = QWidget()
        holder.setObjectName("SpecHolder")
        holder.setStyleSheet("#SpecHolder { background: transparent; }")
        flow = FlowLayout(holder, margin=0, h_spacing=12, v_spacing=6)

        def _spec_input(lbl_txt: str, placeholder: str, width: int) -> QLineEdit:
            cell = QWidget()
            cell.setObjectName("SpecCell")
            cell.setStyleSheet("#SpecCell { background: transparent; }")
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(5)
            lb = QLabel(lbl_txt)
            lb.setProperty("muted", True)
            ed = QLineEdit()
            ed.setPlaceholderText(placeholder)
            ed.setFixedWidth(width)
            ed.textChanged.connect(self._schedule_specs_save)
            cl.addWidget(lb)
            cl.addWidget(ed)
            flow.addWidget(cell)
            return ed

        self._spec_brand = _spec_input("Marka:", "np. Guerlain", 150)
        self._spec_year = _spec_input("Rok:", "np. 2021", 80)

        def _spec_combo(lbl_txt: str, options: tuple[str, ...], width: int) -> QComboBox:
            cell = QWidget()
            cell.setObjectName("SpecCell")
            cell.setStyleSheet("#SpecCell { background: transparent; }")
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(5)
            lb = QLabel(lbl_txt)
            lb.setProperty("muted", True)
            cb = QComboBox()
            cb.setEditable(True)
            cb.addItem("")
            for opt in options:
                cb.addItem(opt)
            cb.setFixedWidth(width)
            install_no_wheel_without_focus(cb)
            cb.currentTextChanged.connect(self._schedule_specs_save)
            cl.addWidget(lb)
            cl.addWidget(cb)
            flow.addWidget(cell)
            return cb

        self._spec_gender = _spec_combo(
            "Płeć:",
            ("Unisex", "Dla mężczyzn", "Dla kobiet", "Męski", "Damski"),
            135,
        )
        self._spec_conc = _spec_combo(
            "Koncentracja:",
            ("Parfum", "Extrait", "EDP", "EDT", "EDC", "Eau Fraîche", "Olejek"),
            105,
        )
        self._spec_perfumer = _spec_input("Perfumiarz:", "np. Quentin Bisch", 160)
        self._spec_family = _spec_input("Rodzina:", "np. Drzewne", 130)
        self._spec_subfamily = _spec_input("Podrodzina:", "np. Przyprawowe", 130)
        sbl.addWidget(holder)

        d_lbl = QLabel("Opis (opcjonalnie):")
        d_lbl.setProperty("muted", True)
        d_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        self._spec_desc = QPlainTextEdit()
        self._spec_desc.setPlaceholderText("Krótki opis zapachu dla pozycji bez wpisu we Fragrantica...")
        self._spec_desc.setMinimumHeight(46)
        self._spec_desc.setMaximumHeight(92)
        self._spec_desc.textChanged.connect(self._schedule_specs_save)
        sbl.addWidget(d_lbl)
        sbl.addWidget(self._spec_desc)

        self._spec_accords = _spec_input("Akordy (po przecinku):", "np. waniliowy, drzewny, świeży", 260)
        self._spec_notes_top = _spec_input("Nuty głowy:", "np. bergamotka, cytryna", 260)
        self._spec_notes_mid = _spec_input("Nuty serca:", "np. lawenda, irys", 260)
        self._spec_notes_base = _spec_input("Nuty bazy:", "np. wanilia, ambra, cedr", 260)

        self._spec_body.setVisible(self._spec_expanded)
        sl.addWidget(self._spec_body)
        self._content_layout.addWidget(spec_card)

    def _toggle_specs_card(self) -> None:
        self._spec_expanded = not self._spec_expanded
        self._spec_body.setVisible(self._spec_expanded)
        arrow = "▾" if self._spec_expanded else "▸"
        self._btn_spec_toggle.setText(f"{arrow} SPECYFIKACJA (EDYTUJ RĘCZNIE)")

    def _schedule_specs_save(self) -> None:
        if self._loading or self._perfume is None:
            return
        self._spec_dirty = True
        self._saved_indicator.setText("Zapisywanie...")
        self._save_timer.start()

    def _sync_manual_specs_inputs(self, perfume: Perfume) -> None:
        self._spec_brand.setText(perfume.brand)
        self._spec_year.setText(perfume.release_year)
        self._spec_gender.setCurrentText(perfume.gender)
        self._spec_conc.setCurrentText(perfume.concentration)
        self._spec_perfumer.setText(perfume.perfumer)
        self._spec_family.setText(perfume.family)
        self._spec_subfamily.setText(perfume.subfamily)
        self._spec_desc.setPlainText(perfume.description)
        if hasattr(self, "_spec_accords"):
            self._spec_accords.setText(", ".join(a.name for a in perfume.accords if a.name))
            self._spec_notes_top.setText(", ".join(perfume.notes.top))
            self._spec_notes_mid.setText(", ".join(perfume.notes.middle))
            self._spec_notes_base.setText(", ".join(perfume.notes.base))
        self._spec_dirty = False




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
            prev_tags = list(self._perfume.user_tags) if self._perfume is not None else None
            self._tag_buttons.pop(tag, None)
            if btn in self._custom_tag_buttons:
                self._custom_tag_buttons.remove(btn)
            self._tags_flow.removeWidget(btn)
            btn.hide()
            btn.setParent(None)
            btn.deleteLater()
            self._save_timer.stop()
            self._flush_user_edits()
            if self._perfume is not None and prev_tags is not None:
                self.userFieldUndoSnapshot.emit(self._perfume, {"user_tags": prev_tags}, f"Usunięto tag „{tag}”")
            return
        self._schedule_save()

    def _on_add_custom_tag(self) -> None:
        raw = self._custom_tag_edit.text().strip()
        if not raw:
            return
        tokens = [t.strip() for t in raw.split(",") if t.strip()]
        if not tokens:
            return
        for tok in tokens:
            low = tok.lower()
            matched = False
            for existing_tag, btn in self._tag_buttons.items():
                if existing_tag.lower() == low:
                    btn.setChecked(True)
                    matched = True
                    break
            if matched:
                continue
            is_custom = low not in _QUICK_TAGS_LOWER
            created_btn = self._create_tag_button(tok, checked=True, is_custom=is_custom)
            if is_custom:
                self._custom_tag_buttons.append(created_btn)
        self._custom_tag_edit.clear()
        self._schedule_save()


    def set_notes_db(self, db: PerfumeDatabase | None) -> None:
        """Podpina bazę danych do widżetu osi czasu wielokrotnych notatek oraz domyślnego dostawcy historii cen."""
        self.notes_timeline.set_database(db)
        self._price_history_deleter = (lambda eid: db.delete_price_history_entry(eid)) if db is not None else None
        self._price_history_restorer = (
            (lambda pid, entry: db.restore_price_history_entry(pid, entry)) if db is not None else None
        )
        if not self._price_history_provider_is_custom:
            if db is None:
                self._price_history_provider = None
            else:
                self._price_history_provider = lambda pid, lim: db.list_price_history(pid, limit=lim)

    def set_owned_perfumes_provider(self, provider: Callable[[], list[Perfume]] | None) -> None:
        """Podpina źródło posiadanej Kolekcji dla detektora podobieństwa (Życzenia/Sklepy)."""
        self._owned_provider = provider

    def set_wishlist_perfumes_provider(self, provider: Callable[[], list[Perfume]] | None) -> None:
        """Podpina źródło Listy Życzeń dla autouzupełniania tagów i oznaczeń podobnych zapachów."""
        self._wishlist_provider = provider

    def set_shop_perfumes_provider(self, provider: Callable[[], list[Perfume]] | None) -> None:
        """Podpina źródło wszystkich zapisanych ofert sklepowych dla porównywarki cen 'Gdzie najtaniej?'."""
        self._shop_provider = provider

    def set_shop_offers_lookup(self, lookup: Callable[[Perfume], list[Perfume]] | None) -> None:
        """Podpina indeksowane O(1) wyszukiwanie ofert sklepowych dla porównywarki 'Gdzie najtaniej?'."""
        self._shop_offers_lookup = lookup

    def set_price_history_provider(self, provider: Callable[[int, int], list[dict]] | None) -> None:
        """Podpina źródło historii cen bez bezpośredniego sięgania do prywatnego `_db` osi czasu."""
        self._price_history_provider = provider
        self._price_history_provider_is_custom = provider is not None

    def flush_deferred_render(self) -> None:
        """Natychmiast kończy odroczone renderowanie sekcji zewnętrznych (np. przed otwarciem dialogu SOTD)."""
        if self._heavy_render_timer.isActive():
            self._heavy_render_timer.stop()
            self._flush_deferred_heavy_sections()

    def stop_timers(self) -> None:
        """Zatrzymuje wewnętrzne timery (wywoływane przy zamykaniu okna)."""
        self._save_timer.stop()
        self._overlap_timer.stop()
        self._heavy_render_timer.stop()

    def _on_term_action_clicked(self, tok: str, append: bool) -> None:
        self.termFilterWithMode.emit(tok, append)
        self.termFilterClicked.emit(tok)

    def _on_meta_brand_clicked(self, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton or self._perfume is None:
            return
        brand = (self._perfume.brand or "").strip()
        if not brand:
            return
        from src.collection_filter import format_filter_term  # noqa: PLC0415

        mods = ev.modifiers()
        neg = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        append = bool(mods & Qt.KeyboardModifier.ControlModifier)
        tok = format_filter_term(brand, exclude=neg, quote_multiword=append)
        self._on_term_action_clicked(tok, append)

    def _on_specs_perfumer_clicked(self, ev) -> None:
        if ev.button() != Qt.MouseButton.LeftButton or self._perfume is None:
            return
        raw_nose = (self._perfume.perfumer or "").strip()
        if not raw_nose:
            return
        first_nose = raw_nose.split(",")[0].strip()
        if not first_nose:
            return
        from src.collection_filter import format_filter_term  # noqa: PLC0415

        mods = ev.modifiers()
        neg = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        append = bool(mods & Qt.KeyboardModifier.ControlModifier)
        tok = format_filter_term(first_nose, exclude=neg, quote_multiword=append)
        self._on_term_action_clicked(tok, append)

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
        if self._perfume is None:
            return
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        from src.ui.widgets import show_plain_message  # noqa: PLC0415

        reply = show_plain_message(
            self,
            "Usuń zdjęcie okładki",
            f"Czy na pewno usunąć okładkę dla „{self._perfume.display_title}”?\n(Po usunięciu możesz ją przywrócić przez „↩ Cofnij” / Ctrl+Z.)",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.customImageRequested.emit(self._perfume, None)

    def set_palette_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._apply_palette_styles()
        self._accord_bars.set_palette_theme(palette)
        self._pyramid_widget.set_palette_theme(palette)
        self._metrics_widget.set_palette_theme(palette)
        self.notes_timeline.set_palette_theme(palette)
        if self._perfume is not None:
            self._render_price_section(self._perfume, skip_db_history=True)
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
        self._spec_dirty = False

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
        self._rebuild_tag_completer(perfume)
        self._saved_snapshot = (perfume.name, perfume.parfumo_url, perfume.tier, float(perfume.user_rating or 0.0))
        self._loading = True
        try:
            self._render_header_and_links(perfume, update_name=False)
            if sync_parfumo_inputs:
                for attr, (sp, mn) in self._pf_spins.items():
                    val = getattr(perfume.metrics, attr, None)
                    sp.setValue(float(val) if val is not None else mn)
            if hasattr(self, "_sync_parfumo_url_input"):
                self._sync_parfumo_url_input(perfume)
            if hasattr(self, "_update_parfumo_vote_tooltips"):
                self._update_parfumo_vote_tooltips()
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
            self.notes_timeline.set_context(p.id, perfume_title=p.display_title)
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
        if perfume is not None and perfume.id != prev_id:
            self._show_all_cross_shop_offers = False
        if perfume is None:
            self._saved_snapshot = None
            self._pending_thumb = (None, "")
            self.notes_timeline.set_context(None)
            self._empty_box.show()
            self._scroll.hide()
            return

        self._rebuild_tag_completer(perfume)
        self._saved_snapshot = (perfume.name, perfume.parfumo_url, perfume.tier, float(perfume.user_rating or 0.0))
        self._empty_box.hide()
        self._scroll.show()
        self._loading = True
        self._metrics_dirty = False

        try:
            self._render_header_and_links(perfume, update_name=True)
            self._sync_manual_specs_inputs(perfume)
            self._render_user_controls(perfume)
            if self.isVisible() and prev_id is not None and perfume.id != prev_id:
                # Natychmiast ukryj stare wpisy (zero okna 65 ms na usunięcie notatki złego perfuma) i odrocz SQL/render
                self._last_price_history = []
                self._btn_price_history.hide()
                if hasattr(self.notes_timeline, "set_pending_context"):
                    self.notes_timeline.set_pending_context(perfume.id, perfume_title=perfume.display_title)
                else:
                    self.notes_timeline._perfume_id = perfume.id
                    self.notes_timeline._perfume_title = perfume.display_title
                self._heavy_render_timer.start()
            else:
                self.notes_timeline.set_context(perfume.id, perfume_title=perfume.display_title)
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
        if hasattr(self, "_act_clear_img"):
            self._act_clear_img.setEnabled(bool(perfume.image_local_path or perfume.image_url))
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
        if perfume.perfumer:
            self._specs_extra_label.setCursor(Qt.CursorShape.PointingHandCursor)
            self._specs_extra_label.setToolTip("Kliknij, aby przefiltrować listę po perfumiarzu (Shift+klik = wyklucz)")
        else:
            self._specs_extra_label.unsetCursor()
            self._specs_extra_label.setToolTip("")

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
            btn.setToolTip(plain_tooltip(f"{url}\n(PPM: kopiuj link)"))
            btn.clicked.connect(lambda _=False, u=url: open_external_url(u))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, u=url: self._show_copy_link_menu(b, pos, u)
            )
            self._links_flow.addWidget(btn)
        if not perfume.fragrantica_url and not perfume.fragrantica_en_url:
            from urllib.parse import quote_plus  # noqa: PLC0415

            q_url = f"https://www.fragrantica.pl/szukaj/?query={quote_plus(perfume.display_title)}"
            btn_fs = QPushButton("↗ Szukaj Fragrantica")
            btn_fs.setProperty("variant", "ghost")
            btn_fs.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_fs.setToolTip(plain_tooltip(f"Wyszukaj na Fragrantica.pl: {perfume.display_title}"))
            btn_fs.clicked.connect(lambda _=False, u=q_url: open_external_url(u))
            self._links_flow.addWidget(btn_fs)
        if not any_link:
            no_l = QLabel("Brak znalezionych linków — użyj „Odśwież z sieci” lub „Linki / Szukaj”")
            no_l.setProperty("muted", True)
            no_l.setWordWrap(True)
            no_l.setStyleSheet("font-size: 11px; background: transparent;")
            self._links_flow.addWidget(no_l)

        is_owned = perfume.list_type == "owned"
        if hasattr(self, "_act_tool_decant"):
            self._act_tool_decant.setVisible(is_owned)
        if hasattr(self, "_act_tool_capsule"):
            self._act_tool_capsule.setVisible(is_owned)
        if hasattr(self, "_act_tool_batch"):
            self._act_tool_batch.setVisible(is_owned)
        if hasattr(self, "_act_tool_upgrade"):
            from src.ui.perfume_actions import is_upgradeable_sample  # noqa: PLC0415

            self._act_tool_upgrade.setVisible(is_owned and is_upgradeable_sample(perfume))
        if hasattr(self, "_act_tool_alert"):
            self._act_tool_alert.setVisible(perfume.list_type in ("owned", "wishlist"))
        if hasattr(self, "_rem_cell"):
            self._rem_cell.setVisible(is_owned)
        for w in (self._rem_lbl, self._remaining_spin, self._btn_rem_minus, self._btn_rem_plus, self._btn_rem_full):
            w.setVisible(is_owned)
        if perfume.list_type == "shop":
            self._btn_move_list.setText("📋 Kopiuj na Życzenia")
            self._btn_move_list.setToolTip("Kopiuje zapach na Listę Życzeń (oryginał pozostaje w ofercie sklepu)")
            self._btn_move_to_owned.show()
            self._btn_add_cart.show()
            self._btn_layering.hide()
            self._btn_quick_wear.hide()
            self._btn_send_arena.hide()
        elif perfume.list_type == "wishlist":
            self._btn_move_list.setText("✓ Mam! Do Kolekcji")
            self._btn_move_list.setToolTip("Przenosi zapach z Listy Życzeń do Mojej Kolekcji")
            self._btn_move_to_owned.hide()
            self._btn_add_cart.show()
            self._btn_layering.hide()
            self._btn_quick_wear.show()
            self._btn_send_arena.show()
        else:
            self._btn_move_list.setText("☆ Na Listę życzeń")
            self._btn_move_list.setToolTip("Przenosi zapach z Kolekcji na Listę Życzeń")
            self._btn_move_to_owned.hide()
            self._btn_add_cart.hide()
            self._btn_layering.show()
            self._btn_quick_wear.show()
            self._btn_send_arena.show()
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
        self._price_edit.setText(perfume.price)
        self._remaining_spin.setValue(int(perfume.remaining_pct) if perfume.remaining_pct is not None else -1)
        self._rebuild_tag_buttons(perfume.user_tags)
        self._notes_edit.setPlainText(perfume.user_notes)

        for attr, (sp, mn) in self._pf_spins.items():
            val = getattr(perfume.metrics, attr, None)
            sp.setValue(float(val) if val is not None else mn)
        if hasattr(self, "_sync_parfumo_url_input"):
            self._sync_parfumo_url_input(perfume)
        if hasattr(self, "_update_parfumo_vote_tooltips"):
            self._update_parfumo_vote_tooltips()
        self._pf_paste_status.hide()
        self._pf_paste_status.setText("")
        self._update_parfumo_toggle_label()
        self._saved_indicator.setText("✓ Zapisano")


    def current_perfume_id(self) -> int | None:
        return self._perfume.id if self._perfume else None

    def _set_saved_indicator(self, text: str, tone: str) -> None:
        self._saved_indicator.setText(text)
        if self._saved_indicator.property("tone") != tone:
            self._saved_indicator.setProperty("tone", tone)
            st = self._saved_indicator.style()
            if st is not None:
                st.unpolish(self._saved_indicator)
                st.polish(self._saved_indicator)

    def _show_copy_link_menu(self, btn: QPushButton, pos, url: str) -> None:
        menu = QMenu(btn)
        act_copy = menu.addAction("📋 Kopiuj link")
        if menu.exec(btn.mapToGlobal(pos)) == act_copy:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(url)
                self._set_saved_indicator("Skopiowano link", "success")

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
            self._set_saved_indicator("Nazwa nie może być pusta — przywrócono", "warning")

    def _schedule_save(self) -> None:
        if self._loading or self._perfume is None:
            return
        self._set_saved_indicator("Zapisywanie...", "muted")
        self._save_timer.start()

    def _schedule_metrics_save(self) -> None:
        if self._loading or self._perfume is None:
            return
        self._metrics_dirty = True
        self._set_saved_indicator("Zapisywanie...", "muted")
        self._save_timer.start()

    def _apply_volume_preset(self, vtxt: str) -> None:
        if self._perfume is None:
            self._volume_edit.setText(vtxt)
            return
        prev_vol = str(self._perfume.volume or "")
        if prev_vol == vtxt:
            return
        self._volume_edit.setText(vtxt)
        self._save_timer.stop()
        self._flush_user_edits()
        self.userFieldUndoSnapshot.emit(self._perfume, {"volume": prev_vol}, f"Zmieniono pojemność ({vtxt})")

    def _on_clear_rating_clicked(self) -> None:
        if self._perfume is None or float(self._rating_spin.value()) <= 0.0:
            return
        prev = float(self._perfume.user_rating or 0.0)
        self._rating_spin.setValue(0.0)
        self.flush_pending_edits()
        if prev > 0.0:
            self.userFieldUndoSnapshot.emit(self._perfume, {"user_rating": prev}, "Wyczyszczono ocenę")

    def _on_tier_button_clicked(self, new_tier: str) -> None:
        if self._loading or self._perfume is None:
            return
        prev = str(self._perfume.tier or "")
        if prev == new_tier:
            self._schedule_save()
            return
        self._save_timer.stop()
        self._flush_user_edits()
        self.userFieldUndoSnapshot.emit(
            self._perfume,
            {"tier": prev},
            f"Zmieniono Tier na {new_tier or 'brak'}",
        )

    def _set_remaining_with_undo(self, spin_val: int) -> None:
        if self._perfume is None:
            return
        new_pct = spin_val if spin_val >= 0 else None
        prev_pct = self._perfume.remaining_pct
        if prev_pct == new_pct:
            return
        self._remaining_spin.setValue(spin_val)
        self.flush_pending_edits()
        lbl = f"{new_pct}%" if new_pct is not None else "nieśledzony"
        self.userFieldUndoSnapshot.emit(
            self._perfume,
            {"remaining_pct": prev_pct},
            f"Zmieniono poziom płynu: {lbl}",
        )

    def _flush_user_edits(self) -> None:
        if self._perfume is None:
            return
        name_is_blank = not self._name_edit.text().strip()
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
        prev_vol = self._perfume.volume
        prev_price = self._perfume.price
        self._perfume.volume = self._volume_edit.text().strip()
        self._perfume.item_kind = self._kind_combo.currentText().strip()
        self._perfume.price = self._price_edit.text().strip()
        rem_val = int(self._remaining_spin.value())
        self._perfume.remaining_pct = rem_val if rem_val >= 0 else None
        self._perfume.user_tags = [tag for tag, btn in self._tag_buttons.items() if btn.isChecked()]
        self._perfume.user_notes = self._notes_edit.toPlainText()
        if self._perfume.volume != prev_vol or self._perfume.price != prev_price:
            self._render_price_section(self._perfume, preserve_url_input=True, skip_db_history=True)

        metrics_changed = self._metrics_dirty
        if metrics_changed:
            for attr, (sp, mn) in self._pf_spins.items():
                v = float(sp.value())
                setattr(self._perfume.metrics, attr, None if v <= mn + 1e-6 else v)
            if hasattr(self, "_apply_parfumo_url_input"):
                self._apply_parfumo_url_input(self._perfume)
            self._update_parfumo_toggle_label()
            self._metrics_widget.set_metrics(self._perfume.metrics)
            self._metrics_dirty = False

        specs_changed = self._spec_dirty
        if specs_changed:
            self._perfume.brand = self._spec_brand.text().strip()
            self._perfume.release_year = self._spec_year.text().strip()
            self._perfume.gender = self._spec_gender.currentText().strip()
            self._perfume.concentration = self._spec_conc.currentText().strip()
            self._perfume.perfumer = self._spec_perfumer.text().strip()
            self._perfume.family = self._spec_family.text().strip()
            self._perfume.subfamily = self._spec_subfamily.text().strip()
            self._perfume.description = self._spec_desc.toPlainText().strip()
            if hasattr(self, "_spec_accords"):
                from src.models import Accord  # noqa: PLC0415

                existing_acc = {a.name.strip().casefold(): a for a in self._perfume.accords if a.name.strip()}
                new_acc: list[Accord] = []
                for raw_a in self._spec_accords.text().split(","):
                    cname = raw_a.strip()
                    if not cname:
                        continue
                    prev_a = existing_acc.get(cname.casefold())
                    new_acc.append(prev_a if prev_a is not None else Accord(name=cname, percentage=60.0))
                self._perfume.accords = new_acc
                self._perfume.notes.top = [x.strip() for x in self._spec_notes_top.text().split(",") if x.strip()]
                self._perfume.notes.middle = [x.strip() for x in self._spec_notes_mid.text().split(",") if x.strip()]
                self._perfume.notes.base = [x.strip() for x in self._spec_notes_base.text().split(",") if x.strip()]
                self._accord_bars.set_accords(self._perfume.accords)
                self._pyramid_widget.set_notes(
                    self._perfume.notes,
                    character_words=self._perfume.character_words,
                    signature_materials=self._perfume.signature_materials,
                )
            self._spec_dirty = False
            self._render_header_and_links(self._perfume, update_name=False)

        prev_snap = self._saved_snapshot
        new_snap = (
            self._perfume.name,
            self._perfume.parfumo_url,
            self._perfume.tier,
            float(self._perfume.user_rating or 0.0),
        )
        self.last_save_included_metrics = metrics_changed
        self.last_save_included_specs = specs_changed
        self.last_save_name_or_url_changed = (
            specs_changed or prev_snap is None or prev_snap[0] != new_snap[0] or prev_snap[1] != new_snap[1]
        )
        self.last_save_taste_changed = (
            metrics_changed
            or specs_changed
            or prev_snap is None
            or prev_snap[2] != new_snap[2]
            or prev_snap[3] != new_snap[3]
        )
        self._saved_snapshot = new_snap
        if name_is_blank:
            self._set_saved_indicator("Nazwa nie może być pusta", "warning")
        else:
            self._set_saved_indicator("✓ Zapisano", "success")
        self.userFieldsChanged.emit(self._perfume)

    def _on_refresh_clicked(self) -> None:
        if self._perfume is None:
            return
        self.flush_pending_edits()
        self.refreshRequested.emit(self._perfume, "")

    def _on_refresh_source_clicked(self, source: str) -> None:
        if self._perfume is None:
            return
        self.flush_pending_edits()
        self.refreshSourceRequested.emit(self._perfume, source)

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
            self._ph_err_lbl.hide()
            self._open_perfumehub_search()
            return
        src, norm = classify_supported_url(raw)
        if src != "perfumehub":
            self._ph_err_lbl.setText("⚠ Podaj prawidłowy adres ze strony perfumehub.pl.")
            self._ph_err_lbl.show()
            return
        self._ph_err_lbl.hide()
        self.flush_pending_edits()
        self.refreshRequested.emit(self._perfume, norm)

    def _on_clear_perfumehub_clicked(self) -> None:
        if self._perfume is None:
            return
        prev_ph = {
            "kind": "perfumehub",
            "perfumehub_url": self._perfume.perfumehub_url,
            "enrichment_sources": list(self._perfume.enrichment_sources),
            "enrichment_status": self._perfume.enrichment_status,
            "enrichment_error": self._perfume.enrichment_error,
            "metrics": {
                attr: getattr(self._perfume.metrics, attr)
                for attr in (
                    "perfumehub_price_pln",
                    "perfumehub_volume_ml",
                    "perfumehub_price_per_100ml",
                    "perfumehub_best_per_100ml",
                    "perfumehub_offer_count",
                    "perfumehub_variant_label",
                )
                if hasattr(self._perfume.metrics, attr)
            },
        }
        if hasattr(self._perfume.metrics, "perfumehub_variants"):
            prev_ph["metrics"]["perfumehub_variants"] = list(self._perfume.metrics.perfumehub_variants)  # type: ignore[index]
        if hasattr(self, "parfumoUndoSnapshot"):
            self.parfumoUndoSnapshot.emit(self._perfume, prev_ph, "Wyczyszczono dane PerfumeHub")
        self._ph_url_edit.clear()
        self._ph_err_lbl.hide()
        self._perfume.clear_perfumehub_fields()
        self._perfume.enrichment_sources = [s for s in self._perfume.enrichment_sources if s.casefold() != "perfumehub"]
        self._metrics_dirty = True
        self._render_header_and_links(self._perfume, update_name=False)
        self._render_price_section(self._perfume, preserve_url_input=False)
        self._save_timer.stop()
        self._flush_user_edits()


    def set_available_shops(self, shops: list[Shop]) -> None:
        self._available_shops = [s for s in shops if s.id is not None]
        if self._perfume is not None:
            self._rebuild_copy_to_menu(self._perfume)

    def set_other_profiles(self, profiles: list) -> None:
        self._other_profiles = [p for p in profiles if getattr(p, "id", None) is not None]
        self._rebuild_tools_profile_menu()

    def _rebuild_tools_profile_menu(self) -> None:
        if not hasattr(self, "_tool_copy_profile_menu"):
            return
        from src.ui.widgets import populate_other_profiles_menu  # noqa: PLC0415

        populate_other_profiles_menu(
            self._tool_copy_profile_menu,
            profiles=self._other_profiles,
            on_copy_profile=lambda pid, tlist: (
                self._perfume is not None and (self.flush_pending_edits(), self.copyToProfileRequested.emit(self._perfume, pid, tlist))
            ),
        )
        self._tool_copy_profile_menu.menuAction().setVisible(bool(self._other_profiles))

    def _rebuild_copy_to_menu(self, perfume: Perfume) -> None:
        from src.ui.widgets import escape_qt_mnemonic  # noqa: PLC0415

        populate_copy_to_menu(
            self._copy_to_menu,
            list_type=perfume.list_type,
            available_shops=self._available_shops,
            current_shop_id=perfume.shop_id,
            on_copy_target=self._on_copy_to_target_clicked,
        )
        self._btn_copy_to.setEnabled(not self._copy_to_menu.isEmpty())
        if hasattr(self, "_tool_move_shop_menu"):
            self._tool_move_shop_menu.clear()
            targets = [
                s
                for s in self._available_shops
                if perfume.list_type == "shop" and s.id is not None and s.id != perfume.shop_id
            ]
            for s in targets:
                sid = int(s.id)
                self._tool_move_shop_menu.addAction(
                    f"🏪 {escape_qt_mnemonic(s.name)} ({s.item_count})",
                    lambda _=False, target_sid=sid: (
                        self._perfume is not None
                        and (self.flush_pending_edits(), self.moveToShopRequested.emit(self._perfume, target_sid))
                    ),
                )
            self._tool_move_shop_menu.menuAction().setVisible(bool(targets))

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

    def _on_decrement_remaining_pct(self) -> None:
        cur = int(self._remaining_spin.value())
        new_val = 95 if cur < 0 else max(0, cur - 5)
        self._set_remaining_with_undo(new_val)

    def _on_increment_remaining_pct(self) -> None:
        cur = int(self._remaining_spin.value())
        new_val = 5 if cur < 0 else min(100, cur + 5)
        self._set_remaining_with_undo(new_val)

    def _rebuild_tag_completer(self, perfume: Perfume | None = None) -> None:
        seen_low: dict[str, str] = {}
        for t in QUICK_TAGS:
            seen_low.setdefault(t.casefold(), t)
        for prov in (self._owned_provider, self._wishlist_provider, self._shop_provider):
            if prov is None:
                continue
            for p in prov():
                for t in p.user_tags or ():
                    ct = t.strip()
                    if ct:
                        seen_low.setdefault(ct.casefold(), ct)
        if perfume is not None:
            for t in perfume.user_tags or ():
                ct = t.strip()
                if ct:
                    seen_low.setdefault(ct.casefold(), ct)
        self._custom_tag_model.setStringList(sorted(seen_low.values(), key=str.casefold))

    def _on_quick_wear_clicked(self) -> None:
        if self._perfume is not None:
            self.flush_pending_edits()
            self.quickWearRequested.emit(self._perfume)

    def _on_send_arena_clicked(self) -> None:
        if self._perfume is not None:
            self.flush_pending_edits()
            self.sendToArenaRequested.emit(self._perfume)

    def _on_add_cart_clicked(self) -> None:
        if self._perfume is not None:
            self.flush_pending_edits()
            self.addToCartRequested.emit(self._perfume)

    def _on_price_alert_clicked(self) -> None:
        if self._perfume is not None:
            self.flush_pending_edits()
            self.priceAlertRequested.emit(self._perfume)

    def _on_layering_clicked(self) -> None:
        if self._perfume is not None:
            self.flush_pending_edits()
            self.layeringRequested.emit(self._perfume)

    def _on_delete_clicked(self) -> None:
        if self._perfume is None:
            return
        self.flush_pending_edits()
        self.deleteRequested.emit(self._perfume)
