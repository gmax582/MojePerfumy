"""Mixin sekcji cenowych, zewnętrznych (akordy, piramida, metryki) i porównań w PerfumeDetailPanel."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.enrichment import open_external_url
from src.models import parse_price_pln, parse_volume_ml
from src.pricing import build_price_summary, format_cross_shop_offers
from src.similarity_checker import find_similar_in_collection
from src.ui.widgets import (
    AccordBarsWidget,
    FlowLayout,
    MetricBarsWidget,
    NotePyramidWidget,
    clear_layout_widgets,
    escape_qt_mnemonic,
    set_plain_text_format,
)

if TYPE_CHECKING:
    from src.models import Perfume
    from src.ui.theme import ThemePalette


class DetailPanelSectionsMixin:
    """Buduje i renderuje karty cen PerfumeHub, ofert sklepów, podobieństw, akordów, nut i opisu."""

    if TYPE_CHECKING:
        _perfume: Perfume | None
        _palette: ThemePalette
        _content_layout: QVBoxLayout
        _price_history_provider: Callable[[int, int], list[dict]] | None
        _owned_perfumes_provider: Callable[[], list[Perfume]] | None
        _shop_perfumes_provider: Callable[[], list[Perfume]] | None
        _shop_offers_lookup: Callable[[Perfume], list[Perfume]] | None
        _last_price_history: list[dict]
        _btn_price_history: QPushButton
        _btn_price_alert: QPushButton
        _overlap_timer: Any
        _overlap_card: QFrame
        _overlap_holder: QWidget
        _overlap_flow: FlowLayout
        similarPerfumeClicked: Any
        comparePairRequested: Any
        shopOfferClicked: Any
        priceAlertRequested: Any

        def _open_perfumehub_search(self) -> None: ...
        def _on_fetch_perfumehub_clicked(self) -> None: ...
        def _on_price_alert_clicked(self) -> None: ...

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

        self._btn_price_alert = QPushButton("🔔 Alert")
        self._btn_price_alert.setToolTip("Otwórz Centrum Okazji z tym zapachem, aby ustawić lub edytować alert cenowy")
        self._btn_price_alert.clicked.connect(self._on_price_alert_clicked)
        self._btn_price_alert.hide()
        top.addWidget(self._btn_price_alert)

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
        self._btn_ph_clear = QPushButton("✕")
        self._btn_ph_clear.setProperty("variant", "icon")
        self._btn_ph_clear.setFixedWidth(30)
        self._btn_ph_clear.setToolTip("Usuń zapisany link i dane cenowe PerfumeHub")
        self._btn_ph_clear.clicked.connect(self._on_clear_perfumehub_clicked)
        self._btn_ph_clear.hide()
        self._btn_price_history = QPushButton("📈 Historia")
        self._btn_price_history.setToolTip("Pokaż pełną chronologiczną historię zapisanych cen z PerfumeHub.pl")
        self._btn_price_history.clicked.connect(self._on_show_price_history)
        self._btn_price_history.hide()
        self._last_price_history: list[dict] = []
        ph_url_row.addWidget(self._ph_url_edit, 1)
        ph_url_row.addWidget(self._btn_ph_fetch)
        ph_url_row.addWidget(self._btn_ph_clear)
        ph_url_row.addWidget(self._btn_price_history)
        pl.addLayout(ph_url_row)

        self._ph_err_lbl = set_plain_text_format(QLabel(""))
        self._ph_err_lbl.setWordWrap(True)
        self._ph_err_lbl.setProperty("tone", "danger")
        self._ph_err_lbl.setStyleSheet("font-size: 11px; font-weight: 600; background: transparent;")
        self._ph_err_lbl.hide()
        pl.addWidget(self._ph_err_lbl)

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

        self._price_variants_holder = QWidget()
        self._price_variants_holder.setObjectName("VariantsHolder")
        self._price_variants_holder.setStyleSheet("#VariantsHolder { background: transparent; }")
        self._price_variants_flow = FlowLayout(self._price_variants_holder, margin=0, h_spacing=6, v_spacing=4)
        self._price_variants_holder.hide()
        pl.addWidget(self._price_variants_holder)

        self._shop_offers_lbl = set_plain_text_format(QLabel(""))
        self._shop_offers_lbl.setWordWrap(True)
        self._shop_offers_lbl.setStyleSheet("font-size: 11.5px; background: transparent;")
        self._shop_offers_lbl.hide()
        pl.addWidget(self._shop_offers_lbl)

        self._shop_offers_holder = QWidget()
        self._shop_offers_holder.setObjectName("ShopOffersHolder")
        self._shop_offers_holder.setStyleSheet("#ShopOffersHolder { background: transparent; }")
        self._shop_offers_flow = FlowLayout(self._shop_offers_holder, margin=0, h_spacing=6, v_spacing=4)
        self._shop_offers_holder.hide()
        pl.addWidget(self._shop_offers_holder)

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
            self._render_similar_chips(perfume.similar_perfumes, limit=8)
        else:
            self._similar_hdr.hide()
            self._similar_holder.hide()

    def _apply_ph_variant_to_user_fields(self, label: str, price_pln: float) -> None:
        if self._perfume is None:
            return
        prev_fields: dict[str, object] = {}
        if label and self._perfume.volume != label.strip():
            prev_fields["volume"] = self._perfume.volume
            self._volume_edit.setText(label.strip())
        if price_pln > 0:
            new_price = f"{price_pln:.2f}".rstrip("0").rstrip(".") + " zł"
            if self._perfume.price != new_price:
                prev_fields["price"] = self._perfume.price
                self._price_edit.setText(new_price)
        if prev_fields:
            self._save_timer.stop()
            self._flush_user_edits()
            if hasattr(self, "userFieldUndoSnapshot"):
                self.userFieldUndoSnapshot.emit(self._perfume, prev_fields, "Ustawiono pojemność i cenę z wariantu PerfumeHub")

    def _show_ph_variant_menu(self, btn: QPushButton, pos, label: str, price_pln: float, url: str) -> None:
        menu = QMenu(btn)
        act_apply = menu.addAction("↳ Ustaw jako moją pojemność i cenę")
        act_open = menu.addAction("↗ Otwórz w przeglądarce") if url.startswith(("http://", "https://")) else None
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_apply:
            self._apply_ph_variant_to_user_fields(label, price_pln)
        elif act_open is not None and chosen == act_open:
            open_external_url(url)

    def _expand_cross_shop_offers(self, perfume: Perfume) -> None:
        self._show_all_cross_shop_offers = True
        self._render_cross_shop_offers(perfume)

    def _render_similar_chips(self, names: list[str], *, limit: int | None = 8) -> None:
        from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415
        from src.models import effective_pln_price  # noqa: PLC0415

        clear_layout_widgets(self._similar_flow)
        owned_items = list(self._owned_provider()) if self._owned_provider is not None else []
        wl_prov = getattr(self, "_wishlist_provider", None)
        wl_items = list(wl_prov()) if wl_prov is not None else []
        shop_prov = getattr(self, "_shop_provider", None)
        shop_items = list(shop_prov()) if shop_prov is not None else []
        owned_idx = PerfumeMatchIndex(owned_items) if owned_items else None
        wl_idx = PerfumeMatchIndex(wl_items) if wl_items else None
        shop_idx = PerfumeMatchIndex(shop_items) if shop_items else None
        shop_by_id = {int(sp.id): sp for sp in shop_items if sp.id is not None}
        shown = names[:limit] if limit is not None else names
        for sim_name in shown:
            if owned_idx is not None and owned_idx.find_match(sim_name, mode="smart") is not None:
                disp = f"✓ {sim_name}"
                tip = "Już w Twojej Kolekcji — kliknij, aby wyszukać"
            elif wl_idx is not None and wl_idx.find_match(sim_name, mode="smart") is not None:
                disp = f"☆ {sim_name}"
                tip = "Już na Twojej Liście Życzeń — kliknij, aby wyszukać"
            elif shop_idx is not None and (shop_hit := shop_idx.find_match_with_id(sim_name, mode="smart")) is not None:
                disp = f"🏪 {sim_name}"
                sp_obj = shop_by_id.get(int(shop_hit[0])) if shop_hit[0] is not None else None
                if sp_obj is not None:
                    best_pr = effective_pln_price(sp_obj)
                    s_label = sp_obj.shop_name or "Sklep"
                    pr_txt = f" · {best_pr:.0f} zł" if best_pr is not None else ""
                    tip = f"Dostępne w sklepie: {s_label}{pr_txt} — kliknij, aby przejść do oferty lub dodać na Życzenia"
                else:
                    tip = "Dostępne w zapisanych Sklepach — kliknij, aby przejść do oferty lub dodać na Życzenia"
            else:
                disp = sim_name
                tip = "Kliknij, aby dodać na Listę Życzeń"
            sbtn = QPushButton(escape_qt_mnemonic(disp))
            sbtn.setProperty("variant", "chip")
            sbtn.setToolTip(tip)
            sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            sbtn.clicked.connect(lambda _=False, n=sim_name: self.similarPerfumeClicked.emit(n))
            self._similar_flow.addWidget(sbtn)
        if limit is not None and len(names) > limit:
            more_cnt = len(names) - limit
            btn_more = QPushButton(f"＋ Pokaż więcej ({more_cnt})")
            btn_more.setProperty("variant", "ghost")
            btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_more.setStyleSheet("padding: 2px 8px; font-size: 11px;")
            btn_more.clicked.connect(lambda _=False, ns=list(names): self._render_similar_chips(ns, limit=None))
            self._similar_flow.addWidget(btn_more)

    def _render_price_section(
        self,
        perfume: Perfume,
        *,
        preserve_url_input: bool = False,
        skip_db_history: bool = False,
    ) -> None:
        p_pal = self._palette
        cur_url_txt = self._ph_url_edit.text().strip()
        keep_dirty_url = preserve_url_input and (
            self._ph_url_edit.hasFocus() or (cur_url_txt and cur_url_txt != (perfume.perfumehub_url or "").strip())
        )
        if not keep_dirty_url:
            self._ph_err_lbl.hide()
            self._btn_ph_clear.setVisible(bool(perfume.perfumehub_url))
            self._ph_url_edit.setText(perfume.perfumehub_url)

        view = build_price_summary(perfume)
        main_txt = view.main_text
        raw_hist: list[dict] = list(self._last_price_history) if skip_db_history else []
        if not skip_db_history and self._price_history_provider is not None and perfume.id is not None:
            raw_hist = self._price_history_provider(perfume.id, 50)
        if hasattr(self, "_btn_price_alert"):
            self._btn_price_alert.setVisible(perfume.list_type in ("owned", "wishlist"))
        if raw_hist:
            from src.pricing import PriceHistoryPoint, compute_price_trend, format_price_trend_badge  # noqa: PLC0415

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

        clear_layout_widgets(self._price_variants_flow)
        if view.variants:
            self._price_variants_lbl.hide()
            for v in view.variants:
                lbl = str(v.get("label") or "")
                pr_val = float(v.get("price_pln") or 0.0)
                p100_val = float(v.get("per_100ml") or 0.0)
                v_url = str(v.get("url") or "").strip()
                chip_txt = f"{lbl}: {pr_val:.0f} zł ({p100_val:.0f}/100ml)" + (" ↗" if v_url else "")
                vbtn = QPushButton(escape_qt_mnemonic(chip_txt))
                vbtn.setProperty("variant", "chip")
                vbtn.setStyleSheet("padding: 2px 8px; font-size: 10.5px;")
                if v_url.startswith(("http://", "https://")):
                    vbtn.setCursor(Qt.CursorShape.PointingHandCursor)
                    vbtn.setToolTip(f"Otwórz ofertę w przeglądarce: {v_url}\n(Shift+klik lub PPM: ustaw jako moją poj./cenę)")
                    vbtn.clicked.connect(
                        lambda _=False, u=v_url, l_txt=lbl, pr_v=pr_val: (
                            self._apply_ph_variant_to_user_fields(l_txt, pr_v)
                            if (QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
                            else open_external_url(u)
                        )
                    )
                else:
                    vbtn.setCursor(Qt.CursorShape.PointingHandCursor)
                    vbtn.setToolTip("Kliknij, aby ustawić pojemność i cenę z tego wariantu")
                    vbtn.clicked.connect(lambda _=False, l_txt=lbl, pr_v=pr_val: self._apply_ph_variant_to_user_fields(l_txt, pr_v))
                vbtn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                vbtn.customContextMenuRequested.connect(
                    lambda pos, b=vbtn, l_txt=lbl, pr_v=pr_val, u=v_url: self._show_ph_variant_menu(b, pos, l_txt, pr_v, u)
                )
                self._price_variants_flow.addWidget(vbtn)
            self._price_variants_holder.show()
        elif view.variants_text:
            self._price_variants_holder.hide()
            self._price_variants_lbl.setText(view.variants_text)
            self._price_variants_lbl.show()
        else:
            self._price_variants_holder.hide()
            self._price_variants_lbl.hide()

        self._render_cross_shop_offers(perfume)

    def _on_show_price_history(self) -> None:
        if not self._perfume or not self._last_price_history:
            return
        from src.ui.price_history_dialog import PriceHistoryDialog  # noqa: PLC0415

        pid = int(self._perfume.id) if self._perfume.id is not None else None
        restorer_raw = getattr(self, "_price_history_restorer", None)
        restorer = (lambda row_dict: restorer_raw(pid, row_dict)) if (restorer_raw is not None and pid is not None) else None
        dlg = PriceHistoryDialog(
            self._perfume.display_title,
            self._last_price_history,
            on_delete_entry=getattr(self, "_price_history_deleter", None),
            on_restore_entry=restorer,
            palette=self._palette,
            parent=self,
        )
        dlg.exec()
        if dlg.deleted_any and self._perfume is not None:
            self._render_price_section(self._perfume, preserve_url_input=True)

    def _render_cross_shop_offers(self, perfume: Perfume) -> None:
        """Porównywarka 'Gdzie najtaniej?' między wszystkimi zapisanymi sklepami."""
        if self._shop_offers_lookup is not None:
            matched_perfumes = self._shop_offers_lookup(perfume)
        elif self._shop_provider is not None:
            all_shop = self._shop_provider()
            if not all_shop:
                self._shop_offers_lbl.hide()
                clear_layout_widgets(self._shop_offers_flow)
                self._shop_offers_holder.hide()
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
            clear_layout_widgets(self._shop_offers_flow)
            self._shop_offers_holder.hide()
            return

        offers_text = format_cross_shop_offers(perfume, matched_perfumes)
        clear_layout_widgets(self._shop_offers_flow)
        if not offers_text:
            self._shop_offers_lbl.hide()
            self._shop_offers_holder.hide()
            return
        self._shop_offers_lbl.setText(offers_text)
        self._shop_offers_lbl.setStyleSheet(
            f"font-size: 11.5px; font-weight: 600; color: {self._palette.blue}; background: transparent;"
        )
        self._shop_offers_lbl.show()
        sortable_offers: list[tuple[float, Perfume]] = []
        for sp in matched_perfumes:
            if sp.id is None or (perfume.id is not None and sp.id == perfume.id):
                continue
            pr = parse_price_pln(sp.price)
            vl = parse_volume_ml(sp.volume)
            rate = (pr / vl) * 100.0 if (pr is not None and vl is not None and vl > 0) else 1e9
            sortable_offers.append((rate, sp))
        sortable_offers.sort(key=lambda pair: pair[0])
        show_all_offers = bool(getattr(self, "_show_all_cross_shop_offers", False))
        shown_offers = sortable_offers if show_all_offers else sortable_offers[:5]
        for idx, (_rate, sp) in enumerate(shown_offers):
            btn = QPushButton(escape_qt_mnemonic(f"🏪 {sp.shop_name or 'Sklep'}"))
            btn.setProperty("variant", "ghost")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet("padding: 2px 7px; font-size: 10.5px;")
            btn.setToolTip(
                f"Przejdź do oferty „{sp.display_title}” w sklepie {sp.shop_name or 'Sklep'}"
                + (" (najtaniej)" if idx == 0 else "")
            )
            btn.clicked.connect(lambda _=False, sid=int(sp.id): self.shopOfferClicked.emit(sid))
            self._shop_offers_flow.addWidget(btn)
        if not show_all_offers and len(sortable_offers) > 5:
            btn_more = QPushButton(f"＋ Pokaż wszystkie ({len(sortable_offers)})")
            btn_more.setProperty("variant", "ghost")
            btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_more.setStyleSheet("font-size: 10.5px; padding: 2px 6px; background: transparent;")
            btn_more.clicked.connect(lambda _=False, pf=perfume: self._expand_cross_shop_offers(pf))
            self._shop_offers_flow.addWidget(btn_more)
        self._shop_offers_holder.setVisible(bool(sortable_offers))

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
