"""Helpery menu kontekstowego PPM, ustawiania pozycji #N, usuwania i kopiowania perfuma między profilami."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QLabel, QMenu, QMessageBox, QWidget

from src.database import PerfumeDatabase
from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume
from src.enrichment import open_external_url
from src.models import REMAINING_PCT_PRESETS, VALID_TIERS, Perfume, Shop, UserProfile
from src.ui.profile_dialogs import prompt_pin_if_needed
from src.ui.theme import ThemePalette
from src.ui.widgets import (
    DraggablePerfumeList,
    escape_qt_mnemonic,
    populate_copy_to_menu,
    populate_other_profiles_menu,
    show_plain_message,
)


def _populate_shop_submenu(
    parent_menu: QMenu,
    title: str,
    shops: list[Shop],
    on_select: Callable[[int], None],
) -> None:
    """Buduje ujednolicone podmenu wyboru sklepu (używane w menu pojedynczym i grupowym)."""
    if not shops:
        return
    sub = parent_menu.addMenu(title)
    for target_shop in shops:
        if target_shop.id is None:
            continue
        sid = int(target_shop.id)
        act = sub.addAction(f"🏪  {escape_qt_mnemonic(target_shop.name)}  ({target_shop.item_count})")
        act.triggered.connect(lambda _=False, t_sid=sid: on_select(t_sid))


def _validate_volume_input(parent: QWidget, raw: str) -> str | None:
    """Waliduje tekst pojemności (dozwolone puste = wyczyszczenie lub wartość > 0 ml)."""
    from src.models import parse_volume_ml  # noqa: PLC0415

    clean = (raw or "").strip()
    if not clean:
        return ""
    if (ml := parse_volume_ml(clean)) is not None and ml > 0:
        return clean
    show_plain_message(
        parent,
        "Nieprawidłowa pojemność",
        f"Nie rozpoznano dodatniej pojemności w „{clean}”. Wpisz np. „100ml” lub „5 ml” (puste pole czyści wartość).",
        icon=QMessageBox.Icon.Warning,
    )
    return None


def _validate_price_input(parent: QWidget, raw: str) -> str | None:
    """Waliduje tekst ceny (dozwolone puste = wyczyszczenie lub kwota > 0)."""
    from src.models import parse_price_pln  # noqa: PLC0415

    clean = (raw or "").strip()
    if not clean:
        return ""
    if (val := parse_price_pln(clean)) is not None and val > 0:
        return clean
    show_plain_message(
        parent,
        "Nieprawidłowa cena",
        f"Nie rozpoznano dodatniej kwoty w „{clean}”. Wpisz np. „299 zł” lub „49,90” (puste pole czyści wartość).",
        icon=QMessageBox.Icon.Warning,
    )
    return None


def _cascade_delete_summary(db: PerfumeDatabase | None, perfume_id: int | None) -> list[str]:
    """Zwraca zwięzłą listę powiązanych rekordów, które zostaną usunięte kaskadowo razem z perfumem."""
    if db is None or perfume_id is None:
        return []
    pid = int(perfume_id)
    prof_id = getattr(db, "active_profile_id", None)
    conn = getattr(db, "_conn", None)
    if conn is None:
        return []
    parts: list[str] = []
    checks = (
        ("SELECT COUNT(*) FROM perfume_notes WHERE perfume_id = ? AND profile_id = ?", "wpisów w Dzienniku"),
        ("SELECT COUNT(DISTINCT session_id) FROM ranking_session_items rsi JOIN ranking_sessions rs ON rs.id = rsi.session_id WHERE rsi.perfume_id = ? AND rs.profile_id = ?", "sesji Areny"),
        ("SELECT COUNT(*) FROM decant_offers WHERE perfume_id = ? AND profile_id = ?", "ofert Straganu"),
        ("SELECT COUNT(*) FROM batch_records WHERE perfume_id = ? AND profile_id = ?", "partii / batchy"),
        ("SELECT COUNT(*) FROM capsule_items ci JOIN capsules c ON c.id = ci.capsule_id WHERE ci.perfume_id = ? AND c.profile_id = ?", "pozycji w Kapsułach"),
        ("SELECT COUNT(*) FROM price_alerts WHERE perfume_id = ? AND profile_id = ?", "alertów cenowych"),
    )
    for sql, lbl in checks:
        try:
            cnt = int(conn.execute(sql, (pid, int(prof_id or 1))).fetchone()[0])
            if cnt > 0:
                parts.append(f"{cnt} {lbl}")
        except Exception:  # noqa: BLE001
            continue
    return parts


def confirm_delete_perfume(
    parent: QWidget,
    perfume: Perfume,
    *,
    db: PerfumeDatabase | None = None,
) -> bool:
    """Wyświetla ujednolicone okno potwierdzenia usunięcia perfuma (z informacją o danych kaskadowych)."""
    details = _cascade_delete_summary(db, perfume.id)
    body = f"Czy na pewno usunąć „{perfume.display_title}”?"
    if details:
        body += "\n\nZostaną również usunięte powiązane dane:\n• " + "\n• ".join(details)
    reply = show_plain_message(
        parent,
        "Usuń perfum",
        body,
        icon=QMessageBox.Icon.Question,
        buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        default_button=QMessageBox.StandardButton.No,
    )
    return reply == QMessageBox.StandardButton.Yes


def prompt_set_rank_position(
    parent: QWidget,
    list_widget: DraggablePerfumeList,
    perfume: Perfume,
    *,
    show_toast: Callable[[str], None],
) -> None:
    """Pyta o docelowe miejsce #N w rankingu i przesuwa wskazany klocek."""
    total = list_widget.count()
    if total <= 0:
        return
    if perfume.id is not None:
        list_widget.select_by_id(perfume.id)
    dlg = QInputDialog(parent)
    dlg.setWindowTitle("Ustaw pozycję w rankingu")
    dlg.setInputMode(QInputDialog.InputMode.IntInput)
    dlg.setLabelText(f"Nowe miejsce dla „{perfume.display_title}” (1 – {total}):")
    dlg.setIntRange(1, total)
    dlg.setIntValue(max(1, min(total, perfume.rank_position + 1)))
    for lbl in dlg.findChildren(QLabel):
        lbl.setTextFormat(Qt.TextFormat.PlainText)
    if dlg.exec() == QInputDialog.DialogCode.Accepted:
        pos = dlg.intValue()
        if list_widget.move_selected_to(pos - 1):
            show_toast(f"✓ Przeniesiono „{perfume.display_title}” na #{pos}")


def copy_perfume_to_other_profile(
    parent: QWidget,
    db: PerfumeDatabase,
    *,
    current_profile_id: int | None,
    perfume: Perfume,
    target_profile: UserProfile,
    target_list: str,
    palette: ThemePalette,
    show_toast: Callable[[str], None],
) -> None:
    """Kopiuje specyfikację perfuma (bez prywatnych notatek/ocen) do innego profilu po weryfikacji PIN-u i duplikatów."""
    if perfume.id is None or target_profile.id is None:
        return
    fresh_target = db.get_profile(int(target_profile.id))
    if fresh_target is None:
        show_toast("Wybrany profil docelowy już nie istnieje.")
        return
    target_profile = fresh_target
    if not prompt_pin_if_needed(
        db,
        target_profile,
        title="Weryfikacja profilu docelowego",
        heading=f"Wpisz PIN profilu „{target_profile.name}”, aby skopiować tam zapach",
        action_label="Kopiuj",
        palette=palette,
        parent=parent,
    ):
        return

    target_shop_name: str | None = (
        perfume.shop_name if (target_list == "shop" and perfume.list_type == "shop" and perfume.shop_name) else None
    )
    if target_list == "shop" and not target_shop_name:
        target_shops = db.list_shops(profile_id=target_profile.id)
        if len(target_shops) == 1:
            target_shop_name = target_shops[0].name
        elif len(target_shops) > 1:
            from PySide6.QtWidgets import QInputDialog  # noqa: PLC0415

            labels = [f"{s.name} ({s.item_count})" for s in target_shops]
            picked_lbl, ok = QInputDialog.getItem(
                parent,
                "Wybierz sklep docelowy",
                f"Sklep w profilu „{target_profile.name}” dla kopiowanego zapachu:",
                labels,
                0,
                False,
            )
            if not ok:
                return
            if picked_lbl in labels:
                target_shop_name = target_shops[labels.index(picked_lbl)].name
    if target_list == "shop" and target_shop_name:
        existing_shop = db.get_shop_by_name(target_shop_name, profile_id=target_profile.id)
        existing_target = (
            db.list_perfumes("shop", shop_id=existing_shop.id, profile_id=target_profile.id)
            if existing_shop is not None
            else []
        )
    else:
        existing_target = db.list_perfumes(target_list, profile_id=target_profile.id)
    idx_target = PerfumeMatchIndex(existing_target)
    hit = None
    for cand in (*candidate_names_for_perfume(perfume), perfume.display_title):
        if cand:
            hit = idx_target.find_match(cand, mode="smart")
            if hit is not None:
                break
    if hit is not None:
        reply = show_plain_message(
            parent,
            "Możliwy duplikat w docelowym profilu",
            f"Profil „{target_profile.name}” ma już podobny zapach („{hit[0]}”).\n\nSkopiować mimo to?",
            icon=QMessageBox.Icon.Question,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

    copied = db.copy_perfume_to_profile(
        perfume.id,
        int(target_profile.id),
        target_list_type=target_list,
        target_shop_name=target_shop_name,
        source_profile_id=current_profile_id,
    )
    dest_lbl = (
        "Kolekcji"
        if target_list == "owned"
        else (
            "Listy Życzeń"
            if target_list == "wishlist"
            else (f"sklepu „{copied.shop_name}”" if copied.shop_name else "Oferty sklepu")
        )
    )
    show_toast(f"📤 Skopiowano „{perfume.display_title}” do {dest_lbl} profilu {target_profile.name}")


def _copy_to_clipboard(text: str, label: str, show_toast: Callable[[str], None]) -> None:
    if not text:
        return
    cb = QApplication.clipboard()
    if cb is not None:
        cb.setText(text)
        show_toast(f"📋 Skopiowano {label} do schowka")


def build_perfume_context_menu(
    parent: QWidget,
    *,
    db: PerfumeDatabase,
    current_profile_id: int | None,
    perfume: Perfume,
    list_type: str,
    target_list: DraggablePerfumeList,
    palette: ThemePalette,
    on_manage_links: Callable[[Perfume], None],
    on_refresh: Callable[[Perfume], None],
    on_move_list: Callable[[Perfume], None],
    on_delete: Callable[[Perfume], None],
    show_toast: Callable[[str], None],
    on_move_to_target: Callable[[Perfume, str], None] | None = None,  # noqa: ARG001
    on_copy_to_target: Callable[[Perfume, str, int | None], None] | None = None,
    available_shops: list[Shop] | None = None,
    on_move_to_shop: Callable[[Perfume, int], None] | None = None,
    on_log_application: Callable[[Perfume], None] | None = None,
    on_open_notes_timeline: Callable[[Perfume], None] | None = None,
    on_send_to_arena: Callable[[Perfume], None] | None = None,
    on_open_layering: Callable[[Perfume], None] | None = None,
    on_add_to_cart: Callable[[Perfume], None] | None = None,
    on_open_price_alert: Callable[[Perfume], None] | None = None,
    on_open_batch_tracker: Callable[[Perfume], None] | None = None,
    on_set_remaining_pct: Callable[[Perfume, int | None], None] | None = None,
    on_set_tier: Callable[[Perfume, str], None] | None = None,
    on_set_kind: Callable[[Perfume, str], None] | None = None,
    on_set_volume: Callable[[Perfume, str], None] | None = None,
    on_set_price: Callable[[Perfume, str], None] | None = None,
    on_add_tag: Callable[[Perfume, str], None] | None = None,
    on_remove_tag: Callable[[Perfume, str], None] | None = None,
    quick_tags: list[str] | None = None,
    item_kinds: list[str] | None = None,
    on_filter_brand: Callable[[str], None] | None = None,
    on_open_dupe_finder: Callable[[Perfume], None] | None = None,
    on_open_decant_studio: Callable[[Perfume], None] | None = None,
    on_open_ledger_history: Callable[[Perfume], None] | None = None,
    other_profiles: list[UserProfile] | None = None,
) -> QMenu:
    """Buduje menu kontekstowe PPM dla karty perfuma (Kolekcja, Lista Życzeń, Oferta sklepu)."""
    menu = QMenu(parent)

    frag_url = perfume.fragrantica_url or perfume.fragrantica_en_url
    if frag_url:
        act_frag = menu.addAction("↗ Otwórz Fragrantica")
        act_frag.triggered.connect(lambda: open_external_url(frag_url))
    if perfume.parfumo_url:
        act_parf = menu.addAction("↗ Otwórz Parfumo")
        act_parf.triggered.connect(lambda: open_external_url(perfume.parfumo_url))
    if perfume.perfumehub_url:
        act_ph = menu.addAction("↗ Otwórz PerfumeHub")
        act_ph.triggered.connect(lambda: open_external_url(perfume.perfumehub_url))
    if perfume.scento_url:
        act_sc = menu.addAction("↗ Otwórz Scento")
        act_sc.triggered.connect(lambda: open_external_url(perfume.scento_url))

    if not menu.isEmpty():
        menu.addSeparator()

    act_links = menu.addAction("🔗 Zarządzaj linkami / PerfumeHub...")
    act_links.triggered.connect(lambda: on_manage_links(perfume))

    act_ref = menu.addAction("🔄 Odśwież dane z sieci")
    act_ref.triggered.connect(lambda: on_refresh(perfume))

    # Podmenu kopiowania nazwy / linków do schowka
    copy_clip_menu = menu.addMenu("📋 Kopiuj do schowka")
    act_cp_name = copy_clip_menu.addAction("Nazwę zapachu")
    act_cp_name.triggered.connect(lambda: _copy_to_clipboard(perfume.display_title, "nazwę zapachu", show_toast))
    if frag_url:
        act_cp_frag = copy_clip_menu.addAction("Link Fragrantica")
        act_cp_frag.triggered.connect(lambda: _copy_to_clipboard(frag_url, "link Fragrantica", show_toast))
    if perfume.parfumo_url:
        act_cp_parf = copy_clip_menu.addAction("Link Parfumo")
        act_cp_parf.triggered.connect(lambda: _copy_to_clipboard(perfume.parfumo_url, "link Parfumo", show_toast))
    if perfume.perfumehub_url:
        act_cp_ph = copy_clip_menu.addAction("Link PerfumeHub")
        act_cp_ph.triggered.connect(lambda: _copy_to_clipboard(perfume.perfumehub_url, "link PerfumeHub", show_toast))
    if perfume.scento_url:
        act_cp_sc = copy_clip_menu.addAction("Link Scento")
        act_cp_sc.triggered.connect(lambda: _copy_to_clipboard(perfume.scento_url, "link Scento", show_toast))

    if (
        on_log_application is not None
        or on_open_notes_timeline is not None
        or on_send_to_arena is not None
        or (on_filter_brand is not None and bool((perfume.brand or "").strip()))
        or on_open_dupe_finder is not None
        or (on_open_decant_studio is not None and list_type == "owned")
        or on_open_ledger_history is not None
        or (on_open_layering is not None and list_type == "owned")
        or (on_open_batch_tracker is not None and list_type == "owned")
        or (on_open_price_alert is not None and list_type in ("owned", "wishlist"))
        or (on_add_to_cart is not None and list_type in ("wishlist", "shop"))
        or (on_set_remaining_pct is not None and list_type == "owned")
    ):
        menu.addSeparator()
        if on_filter_brand is not None and (perfume.brand or "").strip():
            b_name = perfume.brand.strip()
            act_fb = menu.addAction(f"🔎 Filtruj listę po marce „{escape_qt_mnemonic(b_name)}”")
            act_fb.triggered.connect(lambda: on_filter_brand(b_name))
        if on_log_application is not None:
            act_wear = menu.addAction("🧴 Zapisz aplikację teraz (Start)")
            act_wear.triggered.connect(lambda: on_log_application(perfume))
        if on_open_notes_timeline is not None:
            act_tl = menu.addAction("🕒 Otwórz dziennik notatek...")
            act_tl.triggered.connect(lambda: on_open_notes_timeline(perfume))
        if on_send_to_arena is not None:
            act_ar = menu.addAction("⚔️ Wyślij do Areny Testów")
            act_ar.triggered.connect(lambda: on_send_to_arena(perfume))
        if on_open_dupe_finder is not None:
            act_df = menu.addAction("🔍 Szukaj zamienników i klonów DNA...")
            act_df.triggered.connect(lambda: on_open_dupe_finder(perfume))
        if on_open_decant_studio is not None and list_type == "owned":
            act_ds = menu.addAction("🧪 Wystaw / edytuj w Straganie...")
            act_ds.triggered.connect(lambda: on_open_decant_studio(perfume))
        if on_open_ledger_history is not None:
            act_lh = menu.addAction("💰 Historia w Księdze Transakcji...")
            act_lh.triggered.connect(lambda: on_open_ledger_history(perfume))
        if on_open_layering is not None and list_type == "owned":
            act_lay = menu.addAction("🧪 Dobierz do layeringu...")
            act_lay.triggered.connect(lambda: on_open_layering(perfume))
        if on_open_price_alert is not None and list_type in ("owned", "wishlist"):
            act_alert = menu.addAction("🔔 Ustaw alert cenowy...")
            act_alert.triggered.connect(lambda: on_open_price_alert(perfume))
        if on_open_batch_tracker is not None and list_type == "owned":
            act_batch = menu.addAction("🧴 Partie i maceracja...")
            act_batch.triggered.connect(lambda: on_open_batch_tracker(perfume))
        if on_add_to_cart is not None and list_type in ("wishlist", "shop"):
            act_cart = menu.addAction("🛒 Dodaj do koszyka zakupowego")
            act_cart.triggered.connect(lambda: on_add_to_cart(perfume))
        if on_set_remaining_pct is not None and list_type == "owned":
            rem_menu = menu.addMenu("💧 Poziom flakonu")
            for pct_val, pct_lbl in REMAINING_PCT_PRESETS:
                prefix = "✓ " if perfume.remaining_pct == pct_val else ""
                act_p = rem_menu.addAction(f"{prefix}{pct_lbl}")
                act_p.triggered.connect(lambda _=False, v=pct_val: on_set_remaining_pct(perfume, v))
            rem_menu.addSeparator()
            prefix_none = "✓ " if perfume.remaining_pct is None else ""
            act_clr_rem = rem_menu.addAction(f"{prefix_none}✕ Nieśledzony")
            act_clr_rem.triggered.connect(lambda: on_set_remaining_pct(perfume, None))
            rem_menu.addSeparator()

            def _prompt_single_pct() -> None:
                cur_val = int(perfume.remaining_pct) if perfume.remaining_pct is not None else 50
                val, ok = QInputDialog.getInt(parent, "Własny poziom flakonu", "Pozostało (%):", cur_val, 0, 100, 1)
                if ok:
                    on_set_remaining_pct(perfume, val)

            act_custom_rem = rem_menu.addAction("Własny %...")
            act_custom_rem.triggered.connect(_prompt_single_pct)

    if any((on_set_tier, on_set_kind, on_set_volume, on_set_price, on_add_tag, on_remove_tag)):
        menu.addSeparator()
        if on_set_tier is not None:
            tier_m = menu.addMenu("🏅 Ustaw Tier")
            for t_val in VALID_TIERS:
                pref = "✓ " if perfume.tier == t_val else ""
                tier_m.addAction(f"{pref}Tier {t_val}", lambda _=False, t=t_val: on_set_tier(perfume, t))
            tier_m.addSeparator()
            tier_m.addAction("✕ Wyczyść tier", lambda: on_set_tier(perfume, ""))
        if any((on_set_kind, on_set_volume, on_set_price)):
            meta_m = menu.addMenu("🧴 Forma / Pojemność / Cena")
            if on_set_kind is not None:
                for kind in (item_kinds or ()):
                    if not kind:
                        continue
                    pref = "✓ " if perfume.item_kind == kind else ""
                    meta_m.addAction(f"{pref}{escape_qt_mnemonic(kind)}", lambda _=False, k=kind: on_set_kind(perfume, k))
                meta_m.addAction("✕ Wyczyść formę", lambda: on_set_kind(perfume, ""))
            if on_set_volume is not None:
                meta_m.addSeparator()

                def _prompt_single_vol() -> None:
                    txt, ok = QInputDialog.getText(
                        parent,
                        "Ustaw pojemność",
                        f"Pojemność dla „{perfume.display_title}” (puste = wyczyść):",
                        text=perfume.volume,
                    )
                    if ok and (val := _validate_volume_input(parent, txt)) is not None:
                        on_set_volume(perfume, val)

                meta_m.addAction("📏 Ustaw pojemność...", _prompt_single_vol)
            if on_set_price is not None:
                meta_m.addSeparator()

                def _prompt_single_price() -> None:
                    txt, ok = QInputDialog.getText(
                        parent,
                        "Ustaw cenę",
                        f"Cena (zł) dla „{perfume.display_title}” (puste = wyczyść):",
                        text=perfume.price,
                    )
                    if ok and (val := _validate_price_input(parent, txt)) is not None:
                        on_set_price(perfume, val)

                meta_m.addAction("💰 Ustaw cenę (zł)...", _prompt_single_price)
        if on_add_tag is not None or on_remove_tag is not None:
            tag_m = menu.addMenu("🏷 Tagi")
            existing_cf = {t.casefold() for t in (perfume.user_tags or ())}
            if on_add_tag is not None:
                add_s = tag_m.addMenu("＋ Dodaj tag")
                for tg in (quick_tags or ()):
                    if tg.casefold() not in existing_cf:
                        add_s.addAction(escape_qt_mnemonic(tg), lambda _=False, x=tg: on_add_tag(perfume, x))
                add_s.addSeparator()

                def _prompt_single_add_tag() -> None:
                    txt, ok = QInputDialog.getText(parent, "Dodaj tag", "Nazwa tagu:")
                    if ok and txt.strip():
                        on_add_tag(perfume, txt.strip())

                add_s.addAction("Własny tag...", _prompt_single_add_tag)
            if on_remove_tag is not None and perfume.user_tags:
                rem_s = tag_m.addMenu("− Usuń tag")
                for tg in perfume.user_tags:
                    rem_s.addAction(escape_qt_mnemonic(tg), lambda _=False, x=tg: on_remove_tag(perfume, x))

    if target_list.dragEnabled() and target_list.count() > 1:
        menu.addSeparator()
        act_pos = menu.addAction("↕ Ustaw pozycję w rankingu (#N)...")
        act_pos.triggered.connect(
            lambda: prompt_set_rank_position(parent, target_list, perfume, show_toast=show_toast)
        )
        act_top = menu.addAction("⬆ Przenieś na #1")
        act_top.triggered.connect(lambda: target_list.move_selected_to(0))

    menu.addSeparator()
    copy_cb = on_copy_to_target
    if list_type == "shop":
        act_wl = menu.addAction("📋 Kopiuj na Listę Życzeń")
        act_own = menu.addAction("📋 Kupiłem! Kopiuj do Kolekcji")
        if copy_cb is not None:
            act_wl.triggered.connect(lambda: copy_cb(perfume, "wishlist", None))
            act_own.triggered.connect(lambda: copy_cb(perfume, "owned", None))
        else:
            act_wl.setEnabled(False)
            act_own.setEnabled(False)
        if available_shops:
            other_shops = [s for s in available_shops if s.id is not None and s.id != perfume.shop_id]
            if other_shops and copy_cb is not None:
                _populate_shop_submenu(
                    menu,
                    "📋 Kopiuj do innego sklepu...",
                    other_shops,
                    lambda t_sid, p=perfume: copy_cb(p, "shop", t_sid),
                )
            if other_shops and on_move_to_shop is not None:
                _populate_shop_submenu(
                    menu,
                    "🏪 Przenieś do innego sklepu...",
                    other_shops,
                    lambda t_sid, p=perfume: on_move_to_shop(p, t_sid),
                )
    else:
        move_lbl = "✓ Mam! Przenieś do Kolekcji" if list_type == "wishlist" else "☆ Przenieś na Listę życzeń"
        act_move = menu.addAction(move_lbl)
        act_move.triggered.connect(lambda: on_move_list(perfume))
        if copy_cb is not None:
            copy_in_menu = menu.addMenu("📋 Kopiuj do...")
            populate_copy_to_menu(
                copy_in_menu,
                list_type=list_type,
                available_shops=available_shops or [],
                current_shop_id=perfume.shop_id,
                on_copy_target=lambda tgt, sid, p=perfume: copy_cb(p, tgt, sid),
            )

    resolved_others = (
        [pr for pr in other_profiles if pr.id != current_profile_id]
        if other_profiles is not None
        else [pr for pr in db.list_profiles() if pr.id != current_profile_id]
    )
    if resolved_others:
        profiles_by_id = {int(pr.id): pr for pr in resolved_others if pr.id is not None}
        copy_menu = menu.addMenu("📤 Kopiuj do profilu...")
        populate_other_profiles_menu(
            copy_menu,
            profiles=resolved_others,
            shop_label="🛒 Do Oferty sklepu",
            on_copy_profile=lambda tid, tl, p=perfume: (
                copy_perfume_to_other_profile(
                    parent,
                    db,
                    current_profile_id=current_profile_id,
                    perfume=p,
                    target_profile=profiles_by_id[tid],
                    target_list=tl,
                    palette=palette,
                    show_toast=show_toast,
                )
                if tid in profiles_by_id
                else None
            ),
        )

    menu.addSeparator()
    act_del = menu.addAction("🗑 Usuń")
    act_del.triggered.connect(lambda: on_delete(perfume))

    return menu


def exec_perfume_context_menu(
    parent: QWidget,
    *,
    db: PerfumeDatabase,
    current_profile_id: int | None,
    perfume: Perfume,
    global_pos: QPoint,
    list_type: str,
    target_list: DraggablePerfumeList,
    palette: ThemePalette,
    on_manage_links: Callable[[Perfume], None],
    on_refresh: Callable[[Perfume], None],
    on_move_list: Callable[[Perfume], None],
    on_delete: Callable[[Perfume], None],
    show_toast: Callable[[str], None],
    on_move_to_target: Callable[[Perfume, str], None] | None = None,
    on_copy_to_target: Callable[[Perfume, str, int | None], None] | None = None,
    available_shops: list[Shop] | None = None,
    on_move_to_shop: Callable[[Perfume, int], None] | None = None,
    on_log_application: Callable[[Perfume], None] | None = None,
    on_open_notes_timeline: Callable[[Perfume], None] | None = None,
    on_send_to_arena: Callable[[Perfume], None] | None = None,
    on_open_layering: Callable[[Perfume], None] | None = None,
    on_add_to_cart: Callable[[Perfume], None] | None = None,
    on_open_price_alert: Callable[[Perfume], None] | None = None,
    on_open_batch_tracker: Callable[[Perfume], None] | None = None,
    on_set_remaining_pct: Callable[[Perfume, int | None], None] | None = None,
    on_set_tier: Callable[[Perfume, str], None] | None = None,
    on_set_kind: Callable[[Perfume, str], None] | None = None,
    on_set_volume: Callable[[Perfume, str], None] | None = None,
    on_set_price: Callable[[Perfume, str], None] | None = None,
    on_add_tag: Callable[[Perfume, str], None] | None = None,
    on_remove_tag: Callable[[Perfume, str], None] | None = None,
    quick_tags: list[str] | None = None,
    item_kinds: list[str] | None = None,
    on_filter_brand: Callable[[str], None] | None = None,
    on_open_dupe_finder: Callable[[Perfume], None] | None = None,
    on_open_decant_studio: Callable[[Perfume], None] | None = None,
    on_open_ledger_history: Callable[[Perfume], None] | None = None,
    other_profiles: list[UserProfile] | None = None,
) -> None:
    """Buduje i wyświetla menu kontekstowe PPM dla karty perfuma (Kolekcja, Lista Życzeń, Oferta sklepu)."""
    menu = build_perfume_context_menu(
        parent,
        db=db,
        current_profile_id=current_profile_id,
        perfume=perfume,
        list_type=list_type,
        target_list=target_list,
        palette=palette,
        on_manage_links=on_manage_links,
        on_refresh=on_refresh,
        on_move_list=on_move_list,
        on_delete=on_delete,
        show_toast=show_toast,
        on_move_to_target=on_move_to_target,
        on_copy_to_target=on_copy_to_target,
        available_shops=available_shops,
        on_move_to_shop=on_move_to_shop,
        on_log_application=on_log_application,
        on_open_notes_timeline=on_open_notes_timeline,
        on_send_to_arena=on_send_to_arena,
        on_open_layering=on_open_layering,
        on_add_to_cart=on_add_to_cart,
        on_open_price_alert=on_open_price_alert,
        on_open_batch_tracker=on_open_batch_tracker,
        on_set_remaining_pct=on_set_remaining_pct,
        on_set_tier=on_set_tier,
        on_set_kind=on_set_kind,
        on_set_volume=on_set_volume,
        on_set_price=on_set_price,
        on_add_tag=on_add_tag,
        on_remove_tag=on_remove_tag,
        quick_tags=quick_tags,
        item_kinds=item_kinds,
        on_filter_brand=on_filter_brand,
        on_open_dupe_finder=on_open_dupe_finder,
        on_open_decant_studio=on_open_decant_studio,
        on_open_ledger_history=on_open_ledger_history,
        other_profiles=other_profiles,
    )
    menu.exec(global_pos)


def exec_batch_context_menu(
    parent: QWidget,
    *,
    db: PerfumeDatabase,
    current_profile_id: int | None,
    count: int,
    global_pos: QPoint,
    list_type: str,
    on_set_tier: Callable[[str], None],
    on_set_kind: Callable[[str], None],
    on_add_tag: Callable[[str], None],
    on_refresh: Callable[[], None],
    on_move_list: Callable[[], None],
    on_copy_to_profile: Callable[[int, str], None],
    on_delete: Callable[[], None],
    quick_tags: list[str],
    item_kinds: list[str],
    on_set_volume: Callable[[str], None] | None = None,
    on_set_price: Callable[[str], None] | None = None,
    on_set_remaining_pct: Callable[[int | None], None] | None = None,
    on_remove_tag: Callable[[str], None] | None = None,
    on_compare: Callable[[], None] | None = None,
    on_send_to_arena: Callable[[], None] | None = None,
    on_send_to_cart: Callable[[], None] | None = None,
    on_add_to_capsule: Callable[[], None] | None = None,
    on_create_price_alerts: Callable[[], None] | None = None,
    on_move_to_target: Callable[[str], None] | None = None,  # noqa: ARG001
    on_copy_to_target: Callable[[str, int | None], None] | None = None,
    available_shops: list[Shop] | None = None,
    current_shop_id: int | None = None,
    on_move_to_shop: Callable[[int], None] | None = None,
    other_profiles: list[UserProfile] | None = None,
    on_copy_names: Callable[[], None] | None = None,
    on_copy_by_mode: Callable[[str], None] | None = None,
) -> None:
    """Menu kontekstowe PPM dla wielokrotnego zaznaczenia (≥ 2 pozycji)."""
    menu = QMenu(parent)
    hdr = menu.addAction(f"✓ Zaznaczono {count} pozycji")
    hdr.setEnabled(False)
    menu.addSeparator()

    tier_menu = menu.addMenu("🏅 Ustaw Tier")
    for tier in VALID_TIERS:
        act = tier_menu.addAction(f"Tier {tier}")
        act.triggered.connect(lambda _=False, t=tier: on_set_tier(t))
    tier_menu.addSeparator()
    act_clr_tier = tier_menu.addAction("✕ Wyczyść tier")
    act_clr_tier.triggered.connect(lambda: on_set_tier(""))

    kind_menu = menu.addMenu("🧴 Forma / Pojemność")
    for kind in item_kinds:
        if not kind:
            continue
        act = kind_menu.addAction(escape_qt_mnemonic(kind))
        act.triggered.connect(lambda _=False, k=kind: on_set_kind(k))
    kind_menu.addSeparator()
    act_clr_kind = kind_menu.addAction("✕ Wyczyść formę")
    act_clr_kind.triggered.connect(lambda: on_set_kind(""))
    if on_set_volume is not None:
        kind_menu.addSeparator()

        def _prompt_vol() -> None:
            txt, ok = QInputDialog.getText(
                parent,
                "Ustaw pojemność zbiorczo",
                f"Podaj pojemność dla {count} zaznaczonych pozycji (np. 100ml, 5ml; puste = wyczyść):",
            )
            if ok and (val := _validate_volume_input(parent, txt)) is not None:
                on_set_volume(val)

        act_vol = kind_menu.addAction("📏 Ustaw pojemność...")
        act_vol.triggered.connect(_prompt_vol)
        vol_pre_sub = kind_menu.addMenu("📏 Szybka pojemność")
        for vtxt in ("1ml", "2ml", "5ml", "10ml", "30ml", "50ml", "75ml", "100ml", "125ml", "200ml"):
            vol_pre_sub.addAction(vtxt, lambda _=False, v=vtxt: on_set_volume(v))
        act_clr_vol = kind_menu.addAction("✕ Wyczyść pojemność")
        act_clr_vol.triggered.connect(lambda: on_set_volume(""))
    if on_set_price is not None:
        kind_menu.addSeparator()

        def _prompt_price() -> None:
            txt, ok = QInputDialog.getText(
                parent,
                "Ustaw cenę zbiorczo",
                f"Podaj cenę (zł) dla {count} zaznaczonych pozycji (np. 299 zł; puste = wyczyść):",
            )
            if ok and (val := _validate_price_input(parent, txt)) is not None:
                on_set_price(val)

        kind_menu.addAction("💰 Ustaw cenę (zł)...", _prompt_price)
        kind_menu.addAction("✕ Wyczyść cenę", lambda: on_set_price(""))
    if on_set_remaining_pct is not None and list_type == "owned":
        kind_menu.addSeparator()
        lvl_menu = kind_menu.addMenu("💧 Poziom flakonu")
        for pct_val, pct_lbl in REMAINING_PCT_PRESETS:
            act_p = lvl_menu.addAction(pct_lbl)
            act_p.triggered.connect(lambda _=False, v=pct_val: on_set_remaining_pct(v))
        lvl_menu.addSeparator()

        def _prompt_batch_pct() -> None:
            val, ok = QInputDialog.getInt(parent, "Własny poziom flakonu", f"Pozostało (%) dla {count} pozycji:", 50, 0, 100, 1)
            if ok:
                on_set_remaining_pct(val)

        lvl_menu.addAction("Własny %...", _prompt_batch_pct)
        act_clr_lvl = lvl_menu.addAction("✕ Wyczyść poziom")
        act_clr_lvl.triggered.connect(lambda: on_set_remaining_pct(None))

    tag_menu = menu.addMenu("🏷 Tagi")
    add_sub = tag_menu.addMenu("＋ Dodaj tag")
    for tag in quick_tags:
        act = add_sub.addAction(escape_qt_mnemonic(tag))
        act.triggered.connect(lambda _=False, tg=tag: on_add_tag(tg))
    add_sub.addSeparator()

    def _prompt_custom_add_tag() -> None:
        txt, ok = QInputDialog.getText(
            parent,
            "Dodaj własny tag",
            f"Nazwa tagu do dodania dla {count} zaznaczonych pozycji:",
        )
        if ok and txt.strip():
            on_add_tag(txt.strip())

    act_custom_add = add_sub.addAction("Własny tag...")
    act_custom_add.triggered.connect(_prompt_custom_add_tag)
    if on_remove_tag is not None:
        rem_sub = tag_menu.addMenu("− Usuń tag")
        for tag in quick_tags:
            act = rem_sub.addAction(escape_qt_mnemonic(tag))
            act.triggered.connect(lambda _=False, tg=tag: on_remove_tag(tg))
        rem_sub.addSeparator()

        def _prompt_custom_rem_tag() -> None:
            txt, ok = QInputDialog.getText(
                parent,
                "Usuń tag zbiorczo",
                f"Nazwa tagu do usunięcia z {count} zaznaczonych pozycji:",
            )
            if ok and txt.strip():
                on_remove_tag(txt.strip())

        act_custom_rem = rem_sub.addAction("Wpisz tag do usunięcia...")
        act_custom_rem.triggered.connect(_prompt_custom_rem_tag)

    menu.addSeparator()
    if on_copy_by_mode is not None:
        cp_menu = menu.addMenu(f"📋 Kopiuj zaznaczone ({count})")
        cp_menu.addAction("Czyste nazwy", lambda: on_copy_by_mode("plain"))
        cp_menu.addAction("Nazwa + pojemność + cena", lambda: on_copy_by_mode("details"))
        cp_menu.addAction("Nazwa + linki", lambda: on_copy_by_mode("links"))
    elif on_copy_names is not None:
        act_cp_sel = menu.addAction(f"📋 Kopiuj nazwy zaznaczonych ({count})")
        act_cp_sel.triggered.connect(on_copy_names)
    if on_add_to_capsule is not None and list_type == "owned":
        act_cap = menu.addAction(f"🧳 Dodaj zaznaczone do Kapsuły... ({count})")
        act_cap.triggered.connect(on_add_to_capsule)
    if on_create_price_alerts is not None and list_type in ("owned", "wishlist"):
        act_alr = menu.addAction(f"🔔 Utwórz alerty cenowe... ({count})")
        act_alr.triggered.connect(on_create_price_alerts)
    act_ref = menu.addAction(f"🔄 Odśwież zaznaczone z sieci ({count})")
    act_ref.triggered.connect(on_refresh)

    in_pair_range = 2 <= count <= 4
    if on_compare is not None:
        cmp_lbl = "⚖️ Porównaj obok siebie" if in_pair_range else f"⚖️ Porównaj (wybierz 2–4, masz {count})"
        act_cmp = menu.addAction(cmp_lbl)
        act_cmp.setEnabled(in_pair_range)
        act_cmp.triggered.connect(on_compare)
    if on_send_to_arena is not None and list_type in ("owned", "wishlist"):
        ar_lbl = "⚔️ Wyślij na Arenę" if in_pair_range else f"⚔️ Wyślij na Arenę (wybierz 2–4, masz {count})"
        act_ar = menu.addAction(ar_lbl)
        act_ar.setEnabled(in_pair_range)
        act_ar.triggered.connect(on_send_to_arena)
    if on_send_to_cart is not None and list_type in ("shop", "wishlist"):
        act_cart = menu.addAction(f"🛒 Do Koszyka zakupowego ({count})")
        act_cart.triggered.connect(on_send_to_cart)

    batch_copy_cb = on_copy_to_target
    if list_type == "shop":
        act_wl = menu.addAction(f"📋 Kopiuj zaznaczone na Listę Życzeń ({count})")
        act_own = menu.addAction(f"📋 Kupiłem! Kopiuj zaznaczone do Kolekcji ({count})")
        if batch_copy_cb is not None:
            act_wl.triggered.connect(lambda: batch_copy_cb("wishlist", None))
            act_own.triggered.connect(lambda: batch_copy_cb("owned", None))
        else:
            act_wl.setEnabled(False)
            act_own.setEnabled(False)
        if available_shops:
            target_shops = [s for s in available_shops if s.id is not None and s.id != current_shop_id]
            if target_shops and batch_copy_cb is not None:
                _populate_shop_submenu(
                    menu,
                    f"📋 Kopiuj zaznaczone ({count}) do sklepu...",
                    target_shops,
                    lambda t_sid: batch_copy_cb("shop", t_sid),
                )
            if target_shops and on_move_to_shop is not None:
                _populate_shop_submenu(
                    menu,
                    f"🏪 Przenieś zaznaczone ({count}) do sklepu...",
                    target_shops,
                    on_move_to_shop,
                )
    else:
        move_lbl = (
            f"✓ Mam! Przenieś zaznaczone do Kolekcji ({count})"
            if list_type == "wishlist"
            else f"☆ Przenieś zaznaczone na Listę Życzeń ({count})"
        )
        act_move = menu.addAction(move_lbl)
        act_move.triggered.connect(on_move_list)
        if batch_copy_cb is not None:
            copy_in_menu = menu.addMenu(f"📋 Kopiuj zaznaczone ({count}) do...")
            populate_copy_to_menu(
                copy_in_menu,
                list_type=list_type,
                available_shops=available_shops or [],
                current_shop_id=current_shop_id,
                on_copy_target=batch_copy_cb,
            )

    resolved_others = (
        [pr for pr in other_profiles if pr.id != current_profile_id]
        if other_profiles is not None
        else [pr for pr in db.list_profiles() if pr.id != current_profile_id]
    )
    if resolved_others:
        copy_menu = menu.addMenu(f"📤 Kopiuj zaznaczone ({count}) do profilu...")
        populate_other_profiles_menu(
            copy_menu,
            profiles=resolved_others,
            shop_label="🛒 Do Oferty sklepu",
            on_copy_profile=on_copy_to_profile,
        )

    menu.addSeparator()
    act_del = menu.addAction(f"🗑 Usuń zaznaczone ({count})")
    act_del.triggered.connect(on_delete)

    menu.exec(global_pos)
