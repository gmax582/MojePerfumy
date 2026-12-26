"""Mixin dla MainWindow obsługujący wzbogacanie w tle, mostek HTTP oraz Auto-Sync (Parfumo / Fragrantica)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QDialog, QMessageBox

from src.backup_merge import merge_worker_result
from src.enrichment import open_external_url
from src.models import PARFUMO_METRIC_ATTRS, Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.parfumo_bridge import (
    DEFAULT_BRIDGE_PORT,
    match_perfume_for_bridge,
    normalize_parfumo_match_key,
)
from src.ui.parfumo_sync_dialog import FragranticaAutoSyncDialog, ParfumoAutoSyncDialog
from src.ui.widgets import PixmapCache, show_plain_message

if TYPE_CHECKING:
    from src.database import PerfumeDatabase
    from src.models import Shop, UserProfile
    from src.parfumo_bridge import ParfumoBridgeServer
    from src.ui.collection_tab import CollectionTab
    from src.ui.shop_tab import ShopTab
    from src.ui.wishlist_tab import WishlistAndDedupeTab
    from src.ui.workers import EnrichmentWorker


class MainWindowSyncMixin:
    """Metody wzbogacania danych w tle, synchronizacji z przeglądarką i obsługi sygnałów mostka/workera."""

    if TYPE_CHECKING:
        db: PerfumeDatabase
        worker: EnrichmentWorker
        parfumo_bridge: ParfumoBridgeServer
        _current_profile: UserProfile
        _owned_cache: list[Perfume]
        _wishlist_cache: list[Perfume]
        _shop_cache: list[Perfume]
        _collection_tab: CollectionTab
        _wishlist_tab: WishlistAndDedupeTab
        _shop_tab: ShopTab
        _logged_out: bool
        _batch_ok: int
        _batch_fail: int
        _worker_busy: bool
        _current_job_header: str
        _pages: Any
        _progress_card: Any
        _progress_title: Any
        _progress_bar: Any
        _sync_progress_card: Any
        _sync_progress_title: Any
        _sync_progress_bar: Any
        _secondary_dirty_timer: Any

        def show_toast(self, message: str, duration_ms: int = 3200, action_label: str = "", on_action: Any = None) -> None: ...
        def _items_for_list(self, list_type: str) -> list[Perfume]: ...
        def _active_shop_obj(self) -> Shop | None: ...
        def _active_shop_perfumes(self) -> list[Perfume]: ...
        def _active_visible_list_type(self) -> str | None: ...
        def _list_widget_for(self, list_type: str) -> Any: ...
        def _flush_detail_for_id(self, perfume_id: int | None) -> None: ...
        def _replace_in_cache(self, perfume: Perfume, *, invalidate_match_index: bool = True) -> None: ...
        def _invalidate_caches(self, perfume_id: int | None = None, *, list_type: str | None = None) -> None: ...
        def _mark_secondary_tabs_dirty(self) -> None: ...
        def _flush_active_secondary_tab(self) -> None: ...

    def _extract_raw_links_for(self, list_type: str, *, silent_if_none: bool = False) -> int:
        """Odzyskuje wbudowane linki (Parfumo, Fragrantica, PerfumeHub, Scento) z raw_input w jednej paczce O(N)."""
        items = list(self._items_for_list(list_type))
        to_update: list[Perfume] = []
        for p in items:
            if p.id is None or not p.raw_input:
                continue
            embedded = extract_supported_urls_from_text(p.raw_input)
            if not embedded:
                continue
            has_new = any(
                embedded.get(field_name, "") and not getattr(p, field_name)
                for field_name in ("fragrantica_url", "fragrantica_en_url", "parfumo_url", "perfumehub_url", "scento_url")
            )
            if not has_new:
                continue
            self._flush_detail_for_id(p.id)
            fresh = self.db.get_perfume(p.id, profile_id=self._current_profile.id)
            if fresh is None:
                continue
            changed = False
            for field_name in ("fragrantica_url", "fragrantica_en_url", "parfumo_url", "perfumehub_url", "scento_url"):
                val = embedded.get(field_name, "")
                if val and not getattr(fresh, field_name):
                    setattr(fresh, field_name, val)
                    changed = True
            if changed:
                to_update.append(fresh)
        if to_update:
            self.db.update_perfumes_bulk(to_update, profile_id=self._current_profile.id)
            for fresh in to_update:
                self._replace_in_cache(fresh, invalidate_match_index=False)
            self._invalidate_caches(list_type=list_type)
            self._sync_many_perfumes_in_ui(to_update, external_only=True)
            self._mark_secondary_tabs_dirty()
        updated_count = len(to_update)
        if updated_count > 0 and not silent_if_none:
            self.show_toast(f"🔗 Odzyskano wbudowane linki dla {updated_count} perfum")
        elif updated_count == 0 and not silent_if_none:
            self.show_toast("✓ Wszystkie wbudowane linki z tekstu są już zapisane")
        return updated_count

    @staticmethod
    def _needs_auto_enrichment(perfume: Perfume) -> bool:
        if perfume.enrichment_status != "done" or not perfume.primary_link:
            return True
        if not (perfume.fragrantica_url or perfume.fragrantica_en_url):
            return True
        if not perfume.perfumehub_url:
            return True
        if perfume.image_url and not perfume.image_local_path:
            return True
        return bool(
            perfume.parfumo_url
            and perfume.metrics.parfumo_scent is None
            and perfume.metrics.parfumo_longevity is None
        )

    def _enrich_missing(self, list_type: str) -> None:
        recovered = self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        pending = [p for p in items if self._needs_auto_enrichment(p)]
        if not pending:
            msg = (
                f"🔗 Odzyskano linki ({recovered}) — wszystkie pozycje mają już pobrane dane"
                if recovered
                else "✓ Wszystkie perfumy na tej liście mają już pobrane dane i linki"
            )
            self.show_toast(msg)
            return
        self._start_enrich(pending, skip_existing_sources=True)

    def _enrich_missing_fragrantica(self, list_type: str) -> None:
        self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        pending = [
            p
            for p in items
            if not (p.fragrantica_url or p.fragrantica_en_url)
            or not any(s.casefold().startswith("fragrantica") for s in p.enrichment_sources)
        ]
        if not pending:
            self.show_toast("✓ Wszystkie perfumy na tej liście mają już pobrane dane Fragrantica")
            return
        self._start_enrich(pending, only_source="fragrantica")

    def _enrich_missing_parfumo(self, list_type: str) -> None:
        self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        pending = [
            p
            for p in items
            if not p.parfumo_url
            or (p.metrics.parfumo_scent is None and p.metrics.parfumo_longevity is None)
        ]
        if not pending:
            self.show_toast("✓ Wszystkie perfumy na tej liście mają już pobrane dane Parfumo")
            return
        self._start_enrich(pending, only_source="parfumo")

    def _enrich_missing_perfumehub(self, list_type: str) -> None:
        self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        pending = [p for p in items if p.metrics.perfumehub_price_per_100ml is None]
        if not pending:
            self.show_toast("✓ Wszystkie perfumy na tej liście mają już pobrane ceny PerfumeHub")
            return
        self._start_enrich(pending, perfumehub_only=True)

    def _start_enrich(
        self,
        perfumes: list[Perfume],
        *,
        perfumehub_only: bool = False,
        only_source: str | None = None,
        skip_existing_sources: bool = False,
    ) -> None:
        added_ids = set(
            self.worker.enqueue_many(
                perfumes,
                perfumehub_only=perfumehub_only,
                only_source=only_source,
                skip_existing_sources=skip_existing_sources,
            )
        )
        if not added_ids:
            self.show_toast("⏳ Wybrane perfumy są już w kolejce pobierania")
            return
        self._worker_busy = True
        self.db.set_enrichment_status_bulk(added_ids, "fetching")
        touched: list[Perfume] = []
        for p in perfumes:
            if p.id in added_ids:
                p.enrichment_status = "fetching"
                self._replace_in_cache(p, invalidate_match_index=False)
                touched.append(p)
        if touched:
            self._sync_many_perfumes_in_ui(touched, external_only=True)
        self._progress_card.show()

    def _start_browser_auto_sync(self, list_type: str, *, mode: str) -> None:
        self._extract_raw_links_for(list_type, silent_if_none=True)
        items = self._items_for_list(list_type)
        if list_type == "owned":
            scope_label = "Moja Kolekcja"
        elif list_type == "wishlist":
            scope_label = "Lista Życzeń"
        else:
            cur_shop = self._active_shop_obj()
            scope_label = cur_shop.name if cur_shop is not None else "Wszystkie sklepy"

        if (
            not self.parfumo_bridge.is_running
            and str(self.db.db_path) != ":memory:"
            and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            self.parfumo_bridge.start(DEFAULT_BRIDGE_PORT)

        def _retry_bridge() -> tuple[bool, str]:
            if not self.parfumo_bridge.is_running:
                self.parfumo_bridge.start(DEFAULT_BRIDGE_PORT)
            return self.parfumo_bridge.is_running, self.parfumo_bridge.base_url

        dlg_cls = FragranticaAutoSyncDialog if mode == "fragrantica" else ParfumoAutoSyncDialog
        dlg = dlg_cls(
            items,
            scope_label=scope_label,
            bridge_running=self.parfumo_bridge.is_running,
            bridge_url=self.parfumo_bridge.base_url,
            active_queue_count=getattr(self.parfumo_bridge, "pending_count", 0),
            retry_bridge_cb=_retry_bridge,
            stop_queue_cb=lambda: self.parfumo_bridge.stop_queue(emit_finished=True),
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            profile_id=self._current_profile.id,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_items:
            return
        if mode == "fragrantica":
            first_url = self.parfumo_bridge.start_queue(
                dlg.selected_items,
                delay_ms=dlg.selected_delay_ms,
                mode="fragrantica",
            )
            toast_msg = f"🌸 Otwarto przeglądarkę — Auto-Sync Fragrantica dla {len(dlg.selected_items)} pozycji"
        else:
            first_url = self.parfumo_bridge.start_queue(dlg.selected_items, delay_ms=dlg.selected_delay_ms)
            toast_msg = f"⚡ Uruchomiono Auto-Sync Parfumo ({len(dlg.selected_items)} pozycji) w przeglądarce"
        if first_url:
            open_external_url(first_url)
            self.show_toast(toast_msg, duration_ms=4200)

    def _start_fragrantica_auto_sync(self, list_type: str) -> None:
        self._start_browser_auto_sync(list_type, mode="fragrantica")

    def _start_parfumo_auto_sync(self, list_type: str) -> None:
        self._start_browser_auto_sync(list_type, mode="parfumo")

    def _active_selected_perfume(self) -> Perfume | None:
        lt = self._active_visible_list_type()
        return self._list_widget_for(lt).current_perfume() if lt is not None else None

    def _bridge_search_buckets(self) -> tuple[list[Perfume], ...]:
        idx = self._pages.currentIndex()
        if idx == 5:
            return (
                self._active_shop_perfumes(),
                self._shop_cache,
                self._owned_cache,
                self._wishlist_cache,
            )
        if idx == 2:
            return (self._wishlist_cache, self._owned_cache, self._shop_cache)
        return (self._owned_cache, self._shop_cache, self._wishlist_cache)

    def _find_perfume_for_bridge(
        self,
        perfume_id: int,
        profile_id: int,
        parsed: dict,
    ) -> tuple[Perfume | None, int]:
        if perfume_id > 0:
            target_profile = profile_id or self._current_profile.id
            if target_profile is None:
                return None, 0
            return self.db.get_perfume(perfume_id, profile_id=target_profile), int(target_profile)

        active_profile = self._current_profile.id
        if active_profile is None:
            return None, 0
        search_order = self._bridge_search_buckets()

        matched_id = match_perfume_for_bridge(
            str(parsed.get("parfumo_url") or ""),
            selected=self._active_selected_perfume(),
            search_buckets=search_order,
            extract_urls_cb=extract_supported_urls_from_text,
        )
        if matched_id is not None:
            return self.db.get_perfume(matched_id, profile_id=active_profile), int(active_profile)
        return None, int(active_profile)

    def _on_bridge_parfumo_data(self, perfume_id: int, profile_id: int, parsed: dict) -> None:
        if self._logged_out and perfume_id <= 0:
            return
        if profile_id > 0 and not self.db.profile_exists(profile_id):
            return
        fresh, target_profile = self._find_perfume_for_bridge(perfume_id, profile_id, parsed)
        if fresh is None or fresh.id is None:
            if perfume_id == 0:
                self.show_toast(
                    "ℹ Odebrano dane Parfumo, ale nie dopasowano pozycji — zaznacz perfum i użyj Ctrl+Shift+V",
                    duration_ms=4200,
                )
            return

        is_active_profile = target_profile == self._current_profile.id
        if is_active_profile:
            self._flush_detail_for_id(fresh.id)
            reloaded = self.db.get_perfume(fresh.id, profile_id=target_profile)
            if reloaded is None:
                return
            fresh = reloaded

        prev_parfumo_state: dict[str, object] | None = None
        is_different_parf = False
        new_url = str(parsed.get("parfumo_url") or "").strip()
        if perfume_id == 0 and is_active_profile:
            old_pkey = normalize_parfumo_match_key(fresh.parfumo_url) if fresh.parfumo_url else ""
            new_pkey = normalize_parfumo_match_key(new_url) if new_url else ""
            urls_differ = (
                bool(old_pkey and new_pkey and old_pkey != new_pkey)
                if (old_pkey and new_pkey)
                else (
                    bool(fresh.parfumo_url and new_url)
                    and fresh.parfumo_url.rstrip("/").casefold() != new_url.rstrip("/").casefold()
                )
            )
            if urls_differ:
                is_different_parf = True
                reply = show_plain_message(
                    self,  # type: ignore[arg-type]
                    "Inny adres Parfumo",
                    f"Odebrana strona ({new_url}) ma inny link niż zaznaczony zapach „{fresh.display_title}”.\nCzy na pewno nadpisać jego dane Parfumo?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    default_button=QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            prev_parfumo_state = {
                "parfumo_url": fresh.parfumo_url,
                "enrichment_sources": list(fresh.enrichment_sources),
                "enrichment_status": fresh.enrichment_status,
                "enrichment_error": fresh.enrichment_error,
                "metrics": {attr: getattr(fresh.metrics, attr) for attr in PARFUMO_METRIC_ATTRS},
            }

        saved_metrics = 0
        for attr in PARFUMO_METRIC_ATTRS:
            val = parsed.get(attr)
            if val is not None:
                setattr(fresh.metrics, attr, val)
                saved_metrics += 1
        if new_url:
            fresh.parfumo_url = new_url
        if (saved_metrics > 0 or new_url) and "Parfumo" not in fresh.enrichment_sources:
            fresh.enrichment_sources.append("Parfumo")
        if saved_metrics > 0 and fresh.enrichment_status in ("", "pending", "not_found", "partial", "error"):
            fresh.enrichment_status = "done"
            fresh.enrichment_error = ""

        self.db.update_perfume(fresh, profile_id=target_profile)
        if is_active_profile:
            self._replace_in_cache(fresh)
            self._sync_single_perfume_in_ui(fresh, external_only=True, sync_parfumo=True)
            self._mark_secondary_tabs_dirty()
            if perfume_id == 0:
                if prev_parfumo_state is not None and hasattr(self, "_push_undo"):
                    undo_entry: dict[str, object] = {
                        "kind": "parfumo_snapshot",
                        "perfume_id": int(fresh.id),
                        "list_type": fresh.list_type,
                        "prev_state": prev_parfumo_state,
                    }
                    self._push_undo(undo_entry)  # type: ignore[attr-defined]
                    prefix = "✓ Nadpisano dane Parfumo" if is_different_parf else "✓ Zapisano oceny Parfumo"
                    self.show_toast(
                        f"{prefix}: {fresh.display_title}",
                        duration_ms=6000,
                        action_label="↩ Cofnij",
                        on_action=lambda e=undo_entry: self._undo_specific_entry(e),  # type: ignore[attr-defined]
                    )
                else:
                    self.show_toast(f"✓ Zapisano oceny Parfumo: {fresh.display_title}")

    def _on_bridge_fragrantica_data(self, perfume_id: int, profile_id: int, parsed: dict) -> None:
        if self._logged_out and perfume_id <= 0:
            return
        if profile_id > 0 and not self.db.profile_exists(profile_id):
            return

        target_profile = profile_id if profile_id > 0 else int(self._current_profile.id or 1)
        fresh: Perfume | None = None
        is_different_frag = False
        if perfume_id > 0:
            fresh = self.db.get_perfume(perfume_id, profile_id=target_profile)
        else:
            incoming_url = str(parsed.get("fragrantica_url") or parsed.get("fragrantica_en_url") or "").strip()
            from src.enrichment.fragrantica import to_fragrantica_pl_url  # noqa: PLC0415

            incoming_keys: set[str] = set()
            if incoming_url:
                incoming_keys.add(incoming_url.lower().rstrip("/"))
                inc_pl = (to_fragrantica_pl_url(incoming_url) or "").lower().rstrip("/")
                if inc_pl:
                    incoming_keys.add(inc_pl)

            def _cand_frag_keys(p: Perfume) -> set[str]:
                keys: set[str] = set()
                for u in (p.fragrantica_url, p.fragrantica_en_url):
                    if u and u.strip():
                        keys.add(u.strip().lower().rstrip("/"))
                        u_pl = (to_fragrantica_pl_url(u.strip()) or "").lower().rstrip("/")
                        if u_pl:
                            keys.add(u_pl)
                if not keys and p.raw_input:
                    extracted = extract_supported_urls_from_text(p.raw_input)
                    for field in ("fragrantica_url", "fragrantica_en_url"):
                        u = extracted.get(field, "").strip()
                        if u:
                            keys.add(u.lower().rstrip("/"))
                            u_pl = (to_fragrantica_pl_url(u) or "").lower().rstrip("/")
                            if u_pl:
                                keys.add(u_pl)
                return keys

            sel = self._active_selected_perfume()
            matched_id: int | None = None
            if incoming_keys:
                if sel is not None and sel.id is not None and (incoming_keys & _cand_frag_keys(sel)):
                    matched_id = int(sel.id)
                else:
                    seen_ids: set[int] = set()
                    for bucket in self._bridge_search_buckets():
                        for cand in bucket:
                            if cand.id is None or cand.id in seen_ids:
                                continue
                            seen_ids.add(cand.id)
                            if incoming_keys & _cand_frag_keys(cand):
                                matched_id = int(cand.id)
                                break
                        if matched_id is not None:
                            break

            if matched_id is not None:
                fresh = self.db.get_perfume(matched_id, profile_id=target_profile)
            elif sel is not None and sel.id is not None:
                existing_urls = _cand_frag_keys(sel)
                is_different_frag = bool(existing_urls and incoming_keys and not (incoming_keys & existing_urls))
                if is_different_frag:
                    reply = show_plain_message(
                        self,  # type: ignore[arg-type]
                        "Inny adres Fragrantica",
                        f"Odebrana strona ({parsed.get('official_name') or incoming_url}) ma inny link "
                        f"niż zaznaczony zapach „{sel.display_title}”.\nCzy na pewno nadpisać jego dane?",
                        icon=QMessageBox.Icon.Question,
                        buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        default_button=QMessageBox.StandardButton.No,
                    )
                    if reply != QMessageBox.StandardButton.Yes:
                        return
                fresh = self.db.get_perfume(sel.id, profile_id=target_profile)
        if fresh is None or fresh.id is None:
            if perfume_id == 0:
                self.show_toast("ℹ Odebrano stronę Fragrantica — zaznacz perfum w aplikacji, aby go zaktualizować")
            return

        is_active_profile = target_profile == self._current_profile.id
        if is_active_profile:
            self._flush_detail_for_id(fresh.id)
            reloaded = self.db.get_perfume(fresh.id, profile_id=target_profile)
            if reloaded is None:
                return
            fresh = reloaded

        frag_undo_entry: dict[str, object] | None = None
        if is_different_frag:
            import copy  # noqa: PLC0415

            from src.backup_merge import is_custom_cover_path  # noqa: PLC0415

            if hasattr(self, "_push_undo"):
                frag_undo_entry = {
                    "kind": "full_perfume_snapshot",
                    "perfume_id": int(fresh.id),
                    "list_type": fresh.list_type,
                    "snapshot": copy.deepcopy(fresh),
                }
                self._push_undo(frag_undo_entry)  # type: ignore[attr-defined]
            custom_cover = fresh.image_local_path if is_custom_cover_path(fresh.image_local_path) else ""
            fresh.clear_fragrantica_fields()
            if custom_cover:
                fresh.image_local_path = custom_cover
            fresh.clear_parfumo_fields()
            fresh.clear_perfumehub_fields()
            fresh.concentration = ""
            fresh.enrichment_sources = []

        from src.enrichment.service import PerfumeEnricher  # noqa: PLC0415

        PerfumeEnricher._apply_fragrantica_data(fresh, parsed)
        src_lbl = "Fragrantica.pl" if parsed.get("fragrantica_url") else "Fragrantica.com"
        if src_lbl == "Fragrantica.pl":
            fresh.enrichment_sources = [s for s in fresh.enrichment_sources if s != "Fragrantica.com"]
        if src_lbl not in fresh.enrichment_sources:
            fresh.enrichment_sources.append(src_lbl)
        fresh.enrichment_status = "done"
        fresh.enrichment_error = ""

        self.db.update_perfume(fresh, profile_id=target_profile)
        if is_active_profile:
            self._replace_in_cache(fresh)
            self._sync_single_perfume_in_ui(fresh, external_only=True)
            if fresh.list_type == "owned" and hasattr(self, "_shop_tab"):
                self._shop_tab.invalidate_taste_cache()
            self._mark_secondary_tabs_dirty()
            if frag_undo_entry is not None:
                self.show_toast(
                    f"✓ Nadpisano dane Fragrantica: {fresh.display_title}",
                    duration_ms=6000,
                    action_label="↩ Cofnij",
                    on_action=lambda e=frag_undo_entry: self._undo_specific_entry(e),  # type: ignore[attr-defined]
                )
            elif perfume_id == 0:
                self.show_toast(f"✓ Zapisano dane Fragrantica: {fresh.display_title}")

    def _on_parfumo_sync_progress(self, done: int, total: int, label: str) -> None:
        if self._logged_out or not self.parfumo_bridge.is_sync_active:
            return
        self._sync_progress_card.show()
        prefix = "🌸 Fragrantica" if self.parfumo_bridge.sync_mode == "fragrantica" else "⚡ Parfumo"
        self._sync_progress_title.setText(f"{prefix} ({done}/{total}) {label}")
        self._sync_progress_bar.setMaximum(max(1, total))
        self._sync_progress_bar.setValue(min(done, max(1, total)))

    def _on_parfumo_sync_finished(self, saved: int, total: int, was_stopped: bool) -> None:
        if self._logged_out or self.parfumo_bridge.is_sync_active:
            return
        self._sync_progress_card.hide()
        if total <= 0:
            return
        mode_lbl = "Auto-Sync Fragrantica" if self.parfumo_bridge.sync_mode == "fragrantica" else "Auto-Sync Parfumo"
        extra_parts: list[str] = []
        skipped_cnt, no_metrics_cnt = (
            self.parfumo_bridge.last_finished_stats()
            if hasattr(self.parfumo_bridge, "last_finished_stats")
            else (
                int(getattr(self.parfumo_bridge, "_skipped", 0) or 0),
                int(getattr(self.parfumo_bridge, "_no_metrics", 0) or 0),
            )
        )
        if skipped_cnt > 0:
            extra_parts.append(f"pominięto {skipped_cnt}")
        if no_metrics_cnt > 0:
            extra_parts.append(f"brak ocen {no_metrics_cnt}")
        suffix = f" ({', '.join(extra_parts)})" if extra_parts else ""
        if was_stopped:
            self.show_toast(f"⏹ Zatrzymano {mode_lbl} (zapisano {saved}/{total}{suffix})", duration_ms=3800)
        else:
            self.show_toast(f"✓ Zakończono {mode_lbl}: zapisano {saved}/{total}{suffix}", duration_ms=4200)

    def _on_cancel_worker_clicked(self) -> None:
        self._batch_ok = 0
        self._batch_fail = 0
        self._worker_busy = False
        self.worker.cancel_pending()
        self._progress_card.hide()
        self.show_toast("Zatrzymano oczekujące wyszukiwanie")

    def _on_cancel_auto_sync_clicked(self) -> None:
        stopped_bridge = self.parfumo_bridge.stop_queue(emit_finished=True)
        self._sync_progress_card.hide()
        if not stopped_bridge:
            self.show_toast("Auto-Sync nie ma aktywnej kolejki")

    def _on_worker_cancelled(self, cancelled_ids: list[int]) -> None:
        if not cancelled_ids:
            return
        self.db.reset_stuck_fetching(cancelled_ids, profile_id=self._current_profile.id)
        refreshed: list[Perfume] = []
        for pid in cancelled_ids:
            fresh = self.db.get_perfume(pid, profile_id=self._current_profile.id)
            if fresh is not None:
                self._replace_in_cache(fresh, invalidate_match_index=False)
                refreshed.append(fresh)
        if refreshed:
            self._sync_many_perfumes_in_ui(refreshed, external_only=True)

    def _sync_many_perfumes_in_ui(
        self,
        perfumes: list[Perfume],
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
    ) -> None:
        """Wsadowo odświeża wiele kart w odpowiednich zakładkach w O(N+K)."""
        by_list: dict[str, list[Perfume]] = {}
        for p in perfumes:
            by_list.setdefault(p.list_type, []).append(p)
        if owned := by_list.get("owned"):
            self._collection_tab.update_perfumes_in_view(
                owned,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        if wishlist := by_list.get("wishlist"):
            self._wishlist_tab.update_wishlist_items(
                wishlist,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        if shop := by_list.get("shop"):
            self._shop_tab.update_perfumes_in_view(
                shop,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )

    def _sync_single_perfume_in_ui(
        self,
        perfume: Perfume,
        *,
        external_only: bool = False,
        sync_parfumo: bool = False,
    ) -> None:
        if perfume.list_type == "owned":
            self._collection_tab.update_perfume_in_view(
                perfume,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        elif perfume.list_type == "wishlist":
            self._wishlist_tab.update_wishlist_item(
                perfume,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )
        else:
            self._shop_tab.update_perfume_in_view(
                perfume,
                external_only=external_only,
                sync_parfumo=sync_parfumo,
                update_detail=True,
            )

    def _on_worker_started(
        self, _pid: int, name: str, done: int, total: int, generation: int | None = None
    ) -> None:
        if self._logged_out:
            return
        if generation is not None and generation != self.worker.generation:
            return
        self._worker_busy = True
        self._progress_card.show()
        self._current_job_header = f"({done + 1}/{total}) {name}" if total > 1 else name
        self._progress_title.setText(self._current_job_header)
        if total <= 1:
            self._progress_bar.setRange(0, 0)
        else:
            self._progress_bar.setRange(0, total)
            self._progress_bar.setValue(done)

    def _on_worker_progress(self, _pid: int, msg: str, generation: int | None = None) -> None:
        if self._logged_out:
            return
        if generation is not None and generation != self.worker.generation:
            return
        if self._current_job_header:
            self._progress_title.setText(f"{self._current_job_header}\n{msg}")
        else:
            self._progress_title.setText(msg)

    def _on_worker_finished(
        self,
        perfume: Perfume,
        success: bool,
        summary: str,
        meta: dict | None = None,
    ) -> None:
        if perfume.id is None:
            return
        meta_dict = meta or {}
        job_gen = meta_dict.get("generation")
        if job_gen is not None and int(job_gen) != self.worker.generation:
            return

        job_profile_id = int(meta_dict.get("profile_id") or perfume.profile_id)
        if not self.db.profile_exists(job_profile_id):
            return

        is_active_profile = (not self._logged_out) and (job_profile_id == self._current_profile.id)
        if is_active_profile:
            if success:
                self._batch_ok += 1
            else:
                self._batch_fail += 1
                self._last_worker_fail_summary = (summary or "").strip()
                failed_ids = list(getattr(self, "_batch_failed_ids", []))
                if int(perfume.id) not in failed_ids:
                    failed_ids.append(int(perfume.id))
                self._batch_failed_ids = failed_ids
            self._flush_detail_for_id(perfume.id)

        fresh = self.db.get_perfume(perfume.id, profile_id=job_profile_id)
        if fresh is None:
            return

        fetched_sources: set[str] = set(meta_dict.get("fetched_sources") or ())
        cleared_sources: set[str] = set(meta_dict.get("cleared_sources") or ())
        manual_source: str | None = meta_dict.get("manual_source")
        initial_urls: dict[str, str] | None = meta_dict.get("initial_urls")
        merged = merge_worker_result(
            perfume,
            fresh,
            fetched_sources=fetched_sources,
            cleared_sources=cleared_sources,
            manual_source=manual_source,
            initial_urls=initial_urls,
        )

        img_changed = merged.image_local_path != fresh.image_local_path or any(
            s.startswith(("Fragrantica", "Scento")) for s in fetched_sources
        )
        if merged.image_local_path and img_changed:
            PixmapCache.invalidate(merged.image_local_path)

        self.db.update_perfume(merged, profile_id=job_profile_id)
        if (
            "PerfumeHub" in fetched_sources
            and merged.id is not None
            and merged.metrics.perfumehub_price_pln is not None
            and merged.metrics.perfumehub_price_per_100ml is not None
        ):
            self.db.record_price_snapshot(
                merged.id,
                merged.metrics.perfumehub_price_pln,
                merged.metrics.perfumehub_volume_ml or 0.0,
                merged.metrics.perfumehub_price_per_100ml,
                profile_id=job_profile_id,
            )
        if is_active_profile:
            self._replace_in_cache(merged)
            if merged.list_type == "owned":
                self._shop_tab.invalidate_taste_cache()
            self._sync_single_perfume_in_ui(
                merged,
                external_only=True,
                sync_parfumo=("Parfumo" in fetched_sources),
            )
            self._mark_secondary_tabs_dirty()

    def _on_worker_idle(self) -> None:
        if self.worker.is_busy():
            return
        self._worker_busy = False
        self._current_job_header = ""
        if self._secondary_dirty_timer.isActive():
            self._secondary_dirty_timer.stop()
            self._flush_active_secondary_tab()
        self._progress_card.hide()
        total = self._batch_ok + self._batch_fail
        ok_cnt = self._batch_ok
        fail_cnt = self._batch_fail
        last_err = str(getattr(self, "_last_worker_fail_summary", "") or "").strip()
        failed_ids = list(getattr(self, "_batch_failed_ids", []))
        self._batch_ok = 0
        self._batch_fail = 0
        self._last_worker_fail_summary = ""
        self._batch_failed_ids = []
        if total > 0:
            if fail_cnt == 0:
                self.show_toast(f"✓ Pobrano dane dla {ok_cnt}/{total} perfum")
            else:
                def _retry_failed(ids: list[int] = failed_ids) -> None:
                    items = [p for pid in ids if (p := self.db.get_perfume(pid)) is not None]
                    if items:
                        self._start_enrich(items)

                if ok_cnt == 0:
                    detail = f": {last_err}" if last_err and last_err != "Brak wyników" else " — użyj „Linki / Szukaj”"
                    msg = f"⚠ Nie udało się pobrać danych ({fail_cnt}/{total}){detail}"
                else:
                    extra = f" (ostatni błąd: {last_err})" if last_err and last_err != "Brak wyników" else ""
                    msg = f"✓ Zakończono pobieranie: pobrano {ok_cnt}/{total}, błędy/brak {fail_cnt}{extra}"
                self.show_toast(
                    msg,
                    duration_ms=7000 if failed_ids else 4800,
                    action_label=f"🔄 Ponów ({len(failed_ids)})" if failed_ids else "",
                    on_action=_retry_failed if failed_ids else None,
                )
