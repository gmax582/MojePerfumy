"""Mixin kontrolera funkcji dodatkowych dla MainWindow (SOTD, Porównywarka, Dziennik, Przypomnienia, Ctrl+K, Backup)."""

from __future__ import annotations

import contextlib
import os
import sqlite3
from typing import TYPE_CHECKING, Any, Protocol

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from src.models import Perfume
from src.ui.widgets import show_plain_message

if TYPE_CHECKING:
    from PySide6.QtWidgets import QPushButton

    from src.database import PerfumeDatabase
    from src.ui.collection_tab import CollectionTab
    from src.ui.detail_panel import PerfumeDetailPanel
    from src.ui.ranking_arena_tab import RankingArenaTab
    from src.ui.shop_tab import ShopTab
    from src.ui.stats_tab import StatsTab
    from src.ui.theme import ThemePalette
    from src.ui.widgets import DraggablePerfumeList
    from src.ui.wishlist_tab import WishlistAndDedupeTab


class MainWindowHostProtocol(Protocol):
    """Formalny kontrakt interfejsu `MainWindow` wymagany przez `MainWindowFeaturesMixin`."""

    db: PerfumeDatabase
    _palette: ThemePalette
    _owned_cache: list[Perfume]
    _wishlist_cache: list[Perfume]
    _shop_cache: list[Perfume]
    _collection_tab: CollectionTab
    _collection_list: DraggablePerfumeList
    _detail_panel: PerfumeDetailPanel
    _wishlist_tab: WishlistAndDedupeTab
    _shop_tab: ShopTab
    _stats_tab: StatsTab
    _ranking_tab: RankingArenaTab
    _reminder_timer: QTimer | None
    _reminder_timers: dict[int, tuple[QTimer, str]]
    _next_reminder_id: int
    _recent_perfume_ids: list[int]
    _btn_reminders: QPushButton
    _reminder_message: str

    def _switch_page(self, index: int) -> None: ...
    def _all_detail_panels(self) -> tuple[PerfumeDetailPanel, ...]: ...
    def _flush_all_detail_panels(self) -> None: ...
    def _selected_perfumes_for(self, list_type: str) -> list[Perfume]: ...
    def _on_shop_selected(self, shop_id: int | None) -> None: ...
    def _toggle_theme(self) -> None: ...
    def _prepare_for_profile_change(self) -> None: ...
    def _activate_loaded_profile(self, profile_id: int) -> None: ...
    def _logout_to_profile_picker(self) -> None: ...
    def _reload_all(self, *args: Any, **kwargs: Any) -> None: ...
    def show_toast(self, message: str, duration_ms: int = 2800, *, action_label: str = "", on_action: Any = None) -> None: ...


class MainWindowFeaturesMixin:
    """Obsługuje dialogi SOTD, Porównywarki, Dziennika, Przypomnień, Ctrl+K oraz pełnego Backupu."""

    if TYPE_CHECKING:
        db: PerfumeDatabase
        _palette: ThemePalette
        _owned_cache: list[Perfume]
        _wishlist_cache: list[Perfume]
        _shop_cache: list[Perfume]
        _collection_tab: CollectionTab
        _collection_list: DraggablePerfumeList
        _detail_panel: PerfumeDetailPanel
        _wishlist_tab: WishlistAndDedupeTab
        _shop_tab: ShopTab
        _stats_tab: StatsTab
        _ranking_tab: RankingArenaTab
        _reminder_timer: QTimer | None
        _reminder_timers: dict[int, tuple[QTimer, str]]
        _next_reminder_id: int
        _recent_perfume_ids: list[int]
        _btn_reminders: QPushButton
        _reminder_message: str

        def _switch_page(self, index: int) -> None: ...
        def _all_detail_panels(self) -> tuple[PerfumeDetailPanel, ...]: ...
        def _flush_all_detail_panels(self) -> None: ...
        def _selected_perfumes_for(self, list_type: str) -> list[Perfume]: ...
        def _on_shop_selected(self, shop_id: int | None) -> None: ...
        def _toggle_theme(self) -> None: ...
        def _prepare_for_profile_change(self) -> None: ...
        def _activate_loaded_profile(self, profile_id: int) -> None: ...
        def _logout_to_profile_picker(self) -> None: ...
        def _reload_all(self, *args: Any, **kwargs: Any) -> None: ...
        def show_toast(self, message: str, duration_ms: int = 2800, *, action_label: str = "", on_action: Any = None) -> None: ...

    def _open_sotd_dialog(self) -> None:
        from src.ui.sotd_dialog import SotdDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Dodaj najpierw perfumy do Kolekcji, aby skorzystać z Doradcy Dnia")
            return
        stats_by_id = self._compute_unified_arena_stats_map()  # type: ignore[attr-defined]
        dlg = SotdDialog(
            self.db,
            self._owned_cache,
            arena_stats_by_id=stats_by_id,
            on_jump_perfume=self._jump_to_perfume_by_id,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if dlg.layering_perfume is not None:
                self._on_open_layering(dlg.layering_perfume)
                return
            rec_name = str(getattr(dlg, "applied_recipe_name", "") or "")
            rec_undo = getattr(dlg, "applied_recipe_undo", None)
            if rec_name and isinstance(rec_undo, dict):
                if getattr(dlg, "deducted_pct_changed", False):
                    self._reload_list("owned")  # type: ignore[attr-defined]
                self._on_arena_notes_changed()  # type: ignore[attr-defined]

                snap_rec_undo = dict(rec_undo)

                def _undo_sotd_recipe(u=snap_rec_undo) -> None:
                    from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                    for nid in u.get("note_ids") or ():
                        with contextlib.suppress(Exception):
                            self.db.delete_perfume_note(int(nid))
                    for p_id, p_rem, p_acc in u.get("deduct_snaps") or ():
                        self.db.update_user_fields(int(p_id), remaining_pct=p_rem, update_remaining_pct=True)
                        restore_bottle_ml_accumulators(self.db, int(p_id), p_acc)
                    self._reload_list("owned")  # type: ignore[attr-defined]
                    self._on_arena_notes_changed()  # type: ignore[attr-defined]
                    self.show_toast("↩ Cofnięto aplikację przepisu layeringu")

                self.show_toast(
                    f"🧪 Zalogowano przepis layeringu: {rec_name}",
                    duration_ms=6000,
                    action_label="↩ Cofnij",
                    on_action=_undo_sotd_recipe,
                )
                return
            target_id = dlg.selected_worn_id or dlg.jump_to_perfume_id
            if target_id is not None:
                self._switch_page(0)
                if not self._collection_list.select_by_id(target_id):
                    self._collection_tab.clear_all_filters(emit_if_same_id=False)
                    self._collection_list.select_by_id(target_id)
                self._detail_panel.flush_deferred_render()
                self._detail_panel.notes_timeline.reload()
                self._stats_tab.mark_dirty()
            if dlg.selected_worn_id is not None:
                p = self.db.get_perfume(dlg.selected_worn_id)
                name = p.display_title if p else f"ID {dlg.selected_worn_id}"
                mins = int(getattr(dlg, "selected_reminder_minutes", 0) or 0)
                scheduled_rem_id: int | None = None
                if mins > 0:
                    hrs = mins // 60 if mins % 60 == 0 else None
                    dur_lbl = f"{hrs}h" if hrs else f"{mins} min"
                    scheduled_rem_id = self._schedule_reminder(
                        mins,
                        f"⏰ Minęło {dur_lbl} — sprawdź projekcję i drydown: {name}",
                        perfume_id=int(dlg.selected_worn_id),
                    )
                ded_info = str(getattr(dlg, "deducted_ml_info", "") or "")
                ded_pct_changed = bool(getattr(dlg, "deducted_pct_changed", False))
                ded_part = f" · {ded_info}" if ded_info else ""
                if ded_pct_changed:
                    self._reload_all()
                self._export_tab.mark_dirty()
                created_nid = getattr(dlg, "created_note_id", None)
                prev_rem = getattr(dlg, "prev_remaining_pct", None)
                prev_acc = getattr(dlg, "prev_worn_ml_acc", None)
                worn_pid = int(dlg.selected_worn_id)

                def _undo_sotd_wear(
                    nid=created_nid,
                    pid=worn_pid,
                    p_rem=prev_rem,
                    p_acc=prev_acc,
                    d_pct=ded_pct_changed,
                    rem_id=scheduled_rem_id,
                ) -> None:
                    if rem_id is not None:
                        self._cancel_reminder_by_id(rem_id)
                    if nid is not None:
                        self.db.delete_perfume_note(int(nid))
                    if p_acc is not None:
                        import json  # noqa: PLC0415

                        prof_id = self.db.active_profile_id
                        acc_k = f"worn_ml_acc_p{int(prof_id)}" if prof_id is not None else "worn_ml_acc"
                        raw_map = self.db.get_setting(acc_k, "")
                        acc_map: dict[str, float] = {}
                        if raw_map.strip():
                            with contextlib.suppress(ValueError, TypeError):
                                parsed = json.loads(raw_map)
                                if isinstance(parsed, dict):
                                    acc_map = {str(k): float(v) for k, v in parsed.items() if isinstance(v, (int, float))}
                        if float(p_acc) > 0:
                            acc_map[str(pid)] = round(float(p_acc), 3)
                        else:
                            acc_map.pop(str(pid), None)
                        self.db.set_setting(acc_k, json.dumps(acc_map) if acc_map else "")
                    if d_pct:
                        self.db.update_user_fields(pid, remaining_pct=p_rem, update_remaining_pct=True)
                        self._reload_all()
                    for pnl in self._all_detail_panels():
                        if pnl.current_perfume_id() == pid:
                            pnl.notes_timeline.reload()
                    self._stats_tab.mark_dirty()
                    self._export_tab.mark_dirty()
                    self.show_toast("↩ Cofnięto zapis aplikacji SOTD")

                self.show_toast(
                    f"🧴 Zapisano start aplikacji dla: {name}{ded_part}",
                    duration_ms=6000,
                    action_label="↩ Cofnij" if created_nid is not None else "",
                    on_action=_undo_sotd_wear if created_nid is not None else None,
                )

    def _on_batch_compare(self, list_type: str) -> None:
        selected = self._selected_perfumes_for(list_type)[:4]
        if len(selected) < 2:
            self.show_toast("Zaznacz od 2 do 4 perfum, aby je porównać")
            return
        self._open_compare_dialog(selected)

    def _on_compare_pair_requested(self, candidate: Perfume, owned: Perfume) -> None:
        self._open_compare_dialog([candidate, owned])

    def _on_compare_items_requested(self, perfumes: list[Perfume]) -> None:
        if len(perfumes) < 2:
            self.show_toast("Zaznacz od 2 do 4 perfum, aby je porównać")
            return
        self._open_compare_dialog(list(perfumes)[:4])

    def _open_compare_dialog(self, perfumes: list[Perfume]) -> None:
        from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

        stats_by_id = self._compute_unified_arena_stats_map()  # type: ignore[attr-defined]
        wear = self.db.get_wear_analytics()
        dlg = ComparePerfumesDialog(
            perfumes,
            arena_stats_by_id=stats_by_id,
            avg_longevity_hours=wear.avg_longevity_hours,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.send_to_arena_ids:
            self._switch_page(6)
            self._ranking_tab.load_custom_group(dlg.send_to_arena_ids)

    def _on_quick_log_application(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        from src.ledger_analytics import (  # noqa: PLC0415
            apply_spray_deduction,
            resolve_sprays_per_wear,
            restore_bottle_ml_accumulators,
            snapshot_bottle_ml_accumulators,
        )

        pid = int(perfume.id)
        prev_rem = perfume.remaining_pct
        prev_acc_snap = snapshot_bottle_ml_accumulators(self.db, pid)
        created_note = self.db.add_perfume_note(pid, "Aplikacja zapachu", entry_type="start")
        created_nid = int(created_note.id) if (created_note is not None and created_note.id is not None) else None
        ded_part = ""
        pct_changed = False
        pid_prof = self.db.active_profile_id
        ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
        if perfume.list_type == "owned" and self.db.get_setting(ded_key, "0").strip() == "1":
            sprays = resolve_sprays_per_wear(self.db, pid_prof)
            pct_changed, info_txt = apply_spray_deduction(self.db, pid, sprays)
            if info_txt:
                ded_part = f" · {info_txt}"
            if pct_changed:
                self._reload_list(
                    perfume.list_type,
                    keep_selected_id=pid,
                    preferred_shop_id=perfume.shop_id if perfume.list_type == "shop" else None,
                )
        for panel in self._all_detail_panels():
            if panel.current_perfume_id() == pid:
                panel.notes_timeline.reload()
        self._stats_tab.mark_dirty()
        self._export_tab.mark_dirty()

        def _undo_quick_wear(
            nid=created_nid,
            p_id=pid,
            p_rem=prev_rem,
            p_acc=prev_acc_snap,
            d_pct=pct_changed,
            lt=perfume.list_type,
            sid=perfume.shop_id,
        ) -> None:
            if nid is not None:
                self.db.delete_perfume_note(int(nid))
            restore_bottle_ml_accumulators(self.db, p_id, p_acc)
            if d_pct:
                self.db.update_user_fields(p_id, remaining_pct=p_rem, update_remaining_pct=True)
                self._reload_list(lt, keep_selected_id=p_id, preferred_shop_id=sid if lt == "shop" else None)
            for pnl in self._all_detail_panels():
                if pnl.current_perfume_id() == p_id:
                    pnl.notes_timeline.reload()
            self._stats_tab.mark_dirty()
            self._export_tab.mark_dirty()
            self.show_toast("↩ Cofnięto zapis aplikacji")

        self.show_toast(
            f"🧴 Zapisano start aplikacji dla: {perfume.display_title}{ded_part}",
            duration_ms=6000,
            action_label="↩ Cofnij" if created_nid is not None else "",
            on_action=_undo_quick_wear if created_nid is not None else None,
        )

    def _on_open_perfume_notes_dialog(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        from src.ui.widgets import PerfumeNotesDialog  # noqa: PLC0415

        dlg = PerfumeNotesDialog(
            self.db,
            int(perfume.id),
            perfume.display_title,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.timeline.reminderRequested.connect(self._schedule_reminder)
        dlg.exec()
        if dlg.changed:
            if getattr(dlg, "perfume_updated", False) and hasattr(self, "_on_external_perfume_updated"):
                self._on_external_perfume_updated(int(perfume.id))
            for panel in self._all_detail_panels():
                if panel.current_perfume_id() == perfume.id:
                    panel.notes_timeline.reload()
            self._stats_tab.mark_dirty()
            self._export_tab.mark_dirty()

    def _on_send_perfume_to_arena(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        self._switch_page(6)
        self._ranking_tab.pin_perfume_and_generate(int(perfume.id))
        self.show_toast(f"⚔️ Przypięto „{perfume.display_title}” w Arenie Testów")

    def _jump_to_perfume_by_id(self, perfume_id: int) -> None:
        pid = int(perfume_id)
        if hasattr(self, "_recent_perfume_ids"):
            self._recent_perfume_ids = [pid, *[x for x in self._recent_perfume_ids if x != pid]][:12]
        self._jump_to_perfume_by_id_impl(pid)

    def _jump_to_perfume_by_id_impl(self, perfume_id: int) -> None:
        p = self.db.get_perfume(int(perfume_id))
        if p is None or p.id is None:
            return
        pid = int(p.id)
        if p.list_type == "owned":
            self._switch_page(0)
            if not self._collection_list.select_by_id(pid):
                self._collection_tab.clear_all_filters(emit_if_same_id=False)
                self._collection_list.select_by_id(pid)
                self.show_toast("Wyczyszczono filtry Kolekcji, aby pokazać wybrany zapach")
        elif p.list_type == "wishlist":
            self._switch_page(2)
            self._wishlist_tab.select_wishlist_perfume(pid)
        elif p.list_type == "shop":
            self._switch_page(5)
            if p.shop_id is not None:
                self._on_shop_selected(int(p.shop_id))
            if not self._shop_tab.shop_list.select_by_id(pid):
                self._shop_tab.clear_all_filters(emit_if_same_id=False)
                self._shop_tab.shop_list.select_by_id(pid)
                self.show_toast("Wyczyszczono filtry Sklepu, aby pokazać wybrany zapach")

    def _open_quick_jump(self) -> None:
        from src.ui.quick_jump_dialog import QuickJumpDialog  # noqa: PLC0415

        all_perfumes = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
        arena_stats_by_id = self._compute_unified_arena_stats_map()  # type: ignore[attr-defined]
        pid_prof = self.db.active_profile_id
        rc_key = f"quick_jump_recent_cmds_p{int(pid_prof)}" if pid_prof is not None else "quick_jump_recent_cmds"
        raw_rc = self.db.get_setting(rc_key, "").strip()
        recent_cmds = [x for x in raw_rc.split(",") if x.startswith("cmd:")][:5] if raw_rc else []
        dlg = QuickJumpDialog(
            all_perfumes,
            recent_perfume_ids=getattr(self, "_recent_perfume_ids", ()),
            recent_cmd_keys=recent_cmds,
            arena_stats_by_id=arena_stats_by_id,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected_action is None:
            return
        kind, payload = dlg.selected_action
        if kind == "dupe_finder" and isinstance(payload, Perfume) and payload.id is not None:
            self._on_open_dupe_finder(initial_target_id=int(payload.id))
            return
        if kind in ("quick_add_owned", "quick_add_wishlist"):
            from src.name_cleaner import clean_perfume_line  # noqa: PLC0415

            raw_name = str(payload or "").strip()
            target_lt = "owned" if kind == "quick_add_owned" else "wishlist"
            cleaned = clean_perfume_line(raw_name)
            if cleaned is None:
                return
            created = self.db.add_perfume(self._build_perfume_from_cleaned(cleaned, target_lt))  # type: ignore[attr-defined]
            undo_entry: dict[str, object] | None = (
                {"kind": "bulk_add", "ids": [int(created.id)]} if created.id is not None else None
            )
            if undo_entry is not None:
                self._push_undo(undo_entry)  # type: ignore[attr-defined]
            self._reload_list(target_lt, keep_selected_id=created.id)  # type: ignore[attr-defined]
            self._switch_page(0 if target_lt == "owned" else 2)
            if target_lt == "wishlist":
                self._wishlist_tab.show_wishlist_subtab()
            self._start_enrich([created])  # type: ignore[attr-defined]
            dest_lbl = "Kolekcji" if target_lt == "owned" else "Listy Życzeń"
            self.show_toast(
                f"✓ Dodano „{created.display_title}” do {dest_lbl} — pobieram dane…",
                duration_ms=5500,
                action_label="↩ Cofnij" if undo_entry is not None else "",
                on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,  # type: ignore[attr-defined]
            )
            return
        if kind == "cmd":
            cmd_str = str(payload)
            updated_rc = [cmd_str, *(c for c in recent_cmds if c != cmd_str)][:5]
            self.db.set_setting(rc_key, ",".join(updated_rc))
            if payload == "cmd:collection":
                self._switch_page(0)
            elif payload == "cmd:wishlist":
                self._switch_page(2)
            elif payload == "cmd:profile_compare":
                self._open_profile_compare()  # type: ignore[attr-defined]
            elif payload == "cmd:sotd":
                self._open_sotd_dialog()
            elif payload == "cmd:capsules":
                self._on_open_capsule_planner()
            elif payload == "cmd:arena_new":
                self._switch_page(6)
                self._ranking_tab.generate_next_group()
            elif payload == "cmd:cart":
                self._on_open_shopping_cart()
            elif payload == "cmd:order_opt":
                self._on_open_order_optimizer()
            elif payload == "cmd:deals":
                self._on_open_deals_center()
            elif payload == "cmd:ledger":
                self._on_open_ledger()
            elif payload == "cmd:taste_map":
                self._on_open_taste_map()
            elif payload == "cmd:decant_studio":
                self._on_open_decant_studio()
            elif payload == "cmd:pocket":
                self._on_open_pocket_companion()
            elif payload == "cmd:tournament":
                self._switch_page(6)
                self._ranking_tab._open_tournament_dialog()
            elif payload == "cmd:dupes":
                self._on_open_dupe_finder()
            elif payload == "cmd:shelf":
                self._on_open_shelf_gallery()
            elif payload == "cmd:wrapped":
                self._on_open_year_review()
            elif payload == "cmd:atlas":
                self._on_open_scent_atlas()
            elif payload == "cmd:quiz":
                self._on_open_nose_trainer()
            elif payload == "cmd:calendar_ics":
                self._on_open_calendar_export()
            elif payload == "cmd:batches":
                self._on_open_batch_tracker()
            elif payload == "cmd:layering_lab":
                self._on_open_layering_lab()
            elif payload == "cmd:gifts":
                self._on_open_gift_concierge()
            elif payload == "cmd:tabular_import":
                self._on_open_tabular_import()
            elif payload == "cmd:auditor":
                self._on_open_health_auditor()
            elif payload == "cmd:labels":
                self._on_open_decant_labels()
            elif payload == "cmd:declutter":
                self._on_open_declutter()
            elif payload == "cmd:wear_log":
                self._stats_tab.show_wear_log_subtab()
                self._switch_page(4)
            elif payload == "cmd:quick_add":
                self._focus_quick_add()  # type: ignore[attr-defined]
            elif payload == "cmd:log_wear":
                self._stats_tab.show_wear_log_subtab()
                self._switch_page(4)
                self._stats_tab.wear_log_tab._on_quick_log_wear()
            elif payload == "cmd:ph_import":
                self._on_open_perfumehub_import()  # type: ignore[attr-defined]
            elif payload == "cmd:sync_frag":
                self._start_fragrantica_auto_sync("owned")  # type: ignore[attr-defined]
            elif payload == "cmd:sync_parf":
                self._start_parfumo_auto_sync("owned")  # type: ignore[attr-defined]
            elif payload == "cmd:add_shop":
                self._switch_page(5)
                self._shop_tab._open_create_shop_dialog()
            elif payload == "cmd:shops":
                self._switch_page(5)
            elif payload == "cmd:stats":
                self._switch_page(4)
            elif payload == "cmd:bulk_import":
                self._switch_page(1)
            elif payload == "cmd:discovery":
                self._switch_page(7)
            elif payload == "cmd:profiles":
                self._open_profile_manager()  # type: ignore[attr-defined]
            elif payload == "cmd:diagnostics":
                self._show_diagnostics_dialog()  # type: ignore[attr-defined]
            elif payload == "cmd:logout":
                self._logout_to_profile_picker()  # type: ignore[attr-defined]
            elif payload == "cmd:export":
                self._switch_page(3)
            elif payload == "cmd:theme":
                self._toggle_theme()
        elif kind == "wear_today" and isinstance(payload, Perfume) and payload.id is not None:
            self._on_quick_log_application(payload)
        elif kind == "send_arena" and isinstance(payload, Perfume) and payload.id is not None:
            self._on_send_perfume_to_arena(payload)
        elif kind == "add_cart" and isinstance(payload, Perfume) and payload.id is not None:
            self._on_open_shopping_cart(initial_selected_ids={int(payload.id)})
        elif kind == "perfume" and isinstance(payload, Perfume) and payload.id is not None:
            self._jump_to_perfume_by_id(int(payload.id))

    def _update_reminders_indicator(self) -> None:
        btn = getattr(self, "_btn_reminders", None)
        if btn is None:
            return
        timers = getattr(self, "_reminder_timers", {})
        cnt = len(timers)
        if cnt > 0:
            btn.setText(f"⏰ Przypomnienia ({cnt})")
            btn.show()
        else:
            btn.hide()

    def _cancel_reminder_by_id(self, rem_id: int) -> None:
        timers = getattr(self, "_reminder_timers", {})
        pair = timers.pop(rem_id, None)
        if pair is not None:
            t, _msg = pair
            t.stop()
            t.deleteLater()
        if hasattr(self, "_reminder_meta"):
            self._reminder_meta.pop(rem_id, None)
            self._persist_reminders()
        self._update_reminders_indicator()

    def _show_active_reminders_menu(self) -> None:
        from PySide6.QtWidgets import QMenu  # noqa: PLC0415

        timers = getattr(self, "_reminder_timers", {})
        if not timers:
            return
        menu = QMenu(self._btn_reminders)
        for rid, (t, msg) in list(timers.items()):
            rem_min = max(1, (t.remainingTime() + 59_999) // 60_000) if t.isActive() else 0
            short_msg = (msg[:38] + "…") if len(msg) > 39 else msg
            act = menu.addAction(f"✕ {short_msg} (~{rem_min} min)")
            act.triggered.connect(lambda _=False, r=rid: self._cancel_reminder_by_id(r))
            act_snz = menu.addAction(f"⏰ +30 min: {short_msg[:26]}")
            act_snz.triggered.connect(lambda _=False, m=msg: self._schedule_reminder(30, m))
        if len(timers) >= 2:
            menu.addSeparator()
            act_all = menu.addAction("✕ Anuluj wszystkie")
            act_all.triggered.connect(lambda: self._schedule_reminder(0, ""))
        menu.exec(self._btn_reminders.mapToGlobal(self._btn_reminders.rect().topLeft()))

    def _reminders_setting_key(self) -> str:
        pid = getattr(self.db, "active_profile_id", None)
        return f"pending_reminders_p{int(pid)}" if pid is not None else "pending_reminders"

    def _persist_reminders(self) -> None:
        import json as _json  # noqa: PLC0415

        meta = getattr(self, "_reminder_meta", {})
        payload = [dict(v) for v in meta.values() if isinstance(v, dict)]
        with contextlib.suppress(sqlite3.Error, ValueError, RuntimeError, OSError):
            self.db.set_setting(self._reminders_setting_key(), _json.dumps(payload, ensure_ascii=False) if payload else "")

    def _restore_persisted_reminders(self) -> None:
        import json as _json  # noqa: PLC0415
        from datetime import UTC, datetime  # noqa: PLC0415

        if not hasattr(self, "_reminder_timers"):
            self._reminder_timers = {}
            self._next_reminder_id = 1
        if not hasattr(self, "_reminder_meta"):
            self._reminder_meta: dict[int, dict[str, object]] = {}
        raw = (self.db.get_setting(self._reminders_setting_key(), "") or "").strip()
        if not raw:
            return
        try:
            items = _json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(items, list):
            return
        now = datetime.now(tz=UTC)
        overdue: list[tuple[str, int | None]] = []
        changed = False
        for rec in items:
            if not isinstance(rec, dict):
                continue
            due_s = str(rec.get("due_at_iso") or "")
            msg = str(rec.get("message") or "⏰ Czas sprawdzić projekcję i dopisać obserwację!")
            pid_raw = rec.get("perfume_id")
            perf_id = int(pid_raw) if isinstance(pid_raw, int) else None
            try:
                due_dt = datetime.fromisoformat(due_s.replace("Z", "+00:00"))
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=UTC)
            except ValueError:
                changed = True
                continue
            rem_ms = int((due_dt - now).total_seconds() * 1000)
            if rem_ms <= 0:
                overdue.append((msg, perf_id))
                changed = True
                continue
            rid = self._next_reminder_id
            self._next_reminder_id += 1
            timer = QTimer(self)  # type: ignore[arg-type]
            timer.setSingleShot(True)
            timer.timeout.connect(lambda r=rid: self._on_reminder_fired(r))
            self._reminder_timers[rid] = (timer, msg)
            self._reminder_meta[rid] = {"due_at_iso": due_s, "message": msg, "perfume_id": perf_id}
            self._reminder_timer = timer
            self._reminder_message = msg
            timer.start(rem_ms)
        if changed:
            self._persist_reminders()
        self._update_reminders_indicator()
        for msg, perf_id in overdue[:3]:
            self._present_reminder_alert(msg, perf_id)

    def _present_reminder_alert(self, msg: str, perfume_id: int | None = None) -> None:
        QApplication.alert(self)  # type: ignore[arg-type]
        if (self.isMinimized() or not self.isActiveWindow()) and not os.environ.get("PYTEST_CURRENT_TEST"):  # type: ignore[attr-defined]
            with contextlib.suppress(Exception):
                from PySide6.QtWidgets import QSystemTrayIcon  # noqa: PLC0415

                if QSystemTrayIcon.isSystemTrayAvailable():
                    tray = getattr(self, "_reminder_tray", None)
                    if tray is None:
                        tray = QSystemTrayIcon(self.windowIcon(), self)  # type: ignore[arg-type]
                        self._reminder_tray = tray
                    tray.show()
                    tray.showMessage("MojePerfumy — Przypomnienie", msg, QSystemTrayIcon.MessageIcon.Information, 8000)
                    QTimer.singleShot(9000, tray.hide)
        if perfume_id is not None:
            self.show_toast(
                msg,
                duration_ms=15000,
                action_label="📝 Otwórz dziennik",
                on_action=lambda pid=int(perfume_id): (
                    (p := self.db.get_perfume(pid)) is not None and self._on_open_perfume_notes_dialog(p)
                ),
            )
        else:
            self.show_toast(
                msg,
                duration_ms=15000,
                action_label="⏰ +30 min",
                on_action=lambda m=msg: self._schedule_reminder(30, m),
            )

    def _schedule_reminder(self, minutes: int, message: str, *, perfume_id: int | None = None) -> int | None:
        from datetime import UTC, datetime, timedelta  # noqa: PLC0415

        if not hasattr(self, "_reminder_timers"):
            self._reminder_timers = {}
            self._next_reminder_id = 1
        if not hasattr(self, "_reminder_meta"):
            self._reminder_meta = {}
        if minutes <= 0:
            for rid in list(self._reminder_timers):
                self._cancel_reminder_by_id(rid)
            self._reminder_meta.clear()
            if self._reminder_timer is not None:
                self._reminder_timer.stop()
            self._reminder_message = ""
            self._persist_reminders()
            self.show_toast("✕ Anulowano aktywne przypomnienia")
            return None
        rem_msg = message or "⏰ Czas sprawdzić projekcję i dopisać obserwację!"
        rid = self._next_reminder_id
        self._next_reminder_id += 1
        due_iso = (datetime.now(tz=UTC) + timedelta(minutes=int(minutes))).isoformat()
        timer = QTimer(self)  # type: ignore[arg-type]
        timer.setSingleShot(True)
        timer.timeout.connect(lambda r=rid: self._on_reminder_fired(r))
        self._reminder_timers[rid] = (timer, rem_msg)
        self._reminder_meta[rid] = {"due_at_iso": due_iso, "message": rem_msg, "perfume_id": perfume_id}
        self._reminder_timer = timer
        self._reminder_message = rem_msg
        timer.start(int(minutes) * 60_000)
        self._persist_reminders()
        self._update_reminders_indicator()
        lbl = f"{minutes // 60}h" if minutes >= 60 and minutes % 60 == 0 else f"{minutes} min"
        self.show_toast(f"⏰ Ustawiono przypomnienie za {lbl} (aktywne: {len(self._reminder_timers)})", duration_ms=3200)
        return rid

    def _on_reminder_fired(self, rem_id: int | None = None) -> None:
        msg = ""
        perf_id: int | None = None
        if rem_id is not None and hasattr(self, "_reminder_timers"):
            pair = self._reminder_timers.pop(rem_id, None)
            if pair is not None:
                pair[0].deleteLater()
                msg = pair[1]
            meta = getattr(self, "_reminder_meta", {}).pop(rem_id, None)
            if isinstance(meta, dict) and isinstance(meta.get("perfume_id"), int):
                perf_id = int(meta["perfume_id"])
            self._persist_reminders()
        if not msg:
            msg = self._reminder_message or "⏰ Czas sprawdzić projekcję zapachu!"
        self._reminder_message = ""
        self._update_reminders_indicator()
        self._present_reminder_alert(msg, perf_id)

    def _on_backup_database(self, dest_path: str) -> None:
        self._flush_all_detail_panels()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            saved = self.db.backup_database(dest_path)
        except (OSError, sqlite3.Error) as exc:
            QApplication.restoreOverrideCursor()
            show_plain_message(
                self,  # type: ignore[arg-type]
                "Błąd kopii bazy",
                f"Nie udało się zapisać kopii bazy SQLite:\n{exc}",
                icon=QMessageBox.Icon.Critical,
            )
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        from PySide6.QtCore import QUrl  # noqa: PLC0415
        from PySide6.QtGui import QDesktopServices  # noqa: PLC0415

        target_dir = str(saved.parent)
        self.show_toast(
            f"✓ Zapisano pełną kopię bazy do {saved.name}",
            duration_ms=6500,
            action_label="📂 Otwórz folder",
            on_action=lambda d=target_dir: QDesktopServices.openUrl(QUrl.fromLocalFile(d)),
        )

    def _on_restore_database(self, src_path: str) -> None:
        from pathlib import Path  # noqa: PLC0415

        from src.ui.widgets import PixmapCache  # noqa: PLC0415

        src_name = Path(src_path).name
        reply = show_plain_message(
            self,  # type: ignore[arg-type]
            "Przywróć bazę danych (.db)",
            f"Czy na pewno przywrócić bazę z pliku „{src_name}”?\n\n"
            "Zastąpi to wszystkie obecne profile, kolekcje, sklepy, sesje Areny i notatki.\n"
            "Przed podmianą program automatycznie zapisze kopię bezpieczeństwa obecnej bazy (.bak).",
            icon=QMessageBox.Icon.Warning,
            buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button=QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.db.set_setting("export_last_dir", str(Path(src_path).parent))

        self._prepare_for_profile_change()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            safety_bak = self.db.restore_database(src_path)
        except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
            QApplication.restoreOverrideCursor()
            self._reload_all()  # type: ignore[attr-defined]
            show_plain_message(
                self,  # type: ignore[arg-type]
                "Błąd przywracania bazy",
                f"Nie udało się przywrócić bazy z pliku „{src_name}”:\n{exc}",
                icon=QMessageBox.Icon.Critical,
            )
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()

        PixmapCache.clear()
        active = self.db.get_active_profile()
        bak_note = f" (kopia obecnej: {safety_bak.name})" if safety_bak is not None else ""
        if active.id is not None and active.has_pin:
            from src.ui.profile_dialogs import prompt_pin_if_needed  # noqa: PLC0415

            unlocked = prompt_pin_if_needed(
                self.db,
                active,
                title="Przywrócono bazę — wymagany PIN",
                heading=f"Profil „{active.name}” w przywróconej bazie jest chroniony kodem PIN",
                action_label="Odblokuj",
                palette=self._palette,
                parent=self,  # type: ignore[arg-type]
            )
            if not unlocked:
                self._logout_to_profile_picker()
                return
            self._activate_loaded_profile(int(active.id))
        elif active.id is not None:
            self._activate_loaded_profile(int(active.id))
        else:
            self._reload_all()
        self.show_toast(f"✓ Przywrócono bazę z „{src_name}”{bak_note}", duration_ms=5000)

    def _cart_state_setting_key(self) -> str:
        prof_id = getattr(self, "_current_profile", None)
        pid = int(prof_id.id) if (prof_id is not None and prof_id.id is not None) else 1
        return f"cart_state_p{pid}"

    def _on_open_shopping_cart(
        self,
        *,
        initial_selected_ids: set[int] | None = None,
        replace_selected: bool = False,
        extra_cost_override: float | None = None,
    ) -> None:
        import json  # noqa: PLC0415

        from src.db_transactions_mixin import LedgerTransaction  # noqa: PLC0415
        from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415
        from src.shopping_cart import _resolve_offer_pricing  # noqa: PLC0415
        from src.ui.shopping_cart_dialog import ShoppingCartDialog  # noqa: PLC0415

        candidates = [*self._wishlist_cache, *self._shop_cache]
        if not candidates:
            self.show_toast("Dodaj najpierw pozycje do Listy Życzeń lub Sklepów")
            return

        saved_ids: set[int] = set()
        saved_budget = 250.0
        saved_prio = "value"
        saved_extra = 0.0
        saved_book_ledger = False
        saved_ledger_status = "completed"
        saved_allow_ph = True
        saved_qty_map: dict[int, int] = {}
        saved_price_overrides: dict[int, float] = {}
        raw_state = self.db.get_setting(self._cart_state_setting_key(), "")
        if raw_state:
            try:
                st = json.loads(raw_state)
                if isinstance(st, dict):
                    saved_ids = {int(x) for x in (st.get("selected_ids") or []) if isinstance(x, int)}
                    saved_budget = float(st.get("budget_pln", 250.0) or 250.0)
                    saved_prio = str(st.get("priority", "value") or "value")
                    saved_extra = max(0.0, float(st.get("extra_cost_pln", 0.0) or 0.0))
                    saved_book_ledger = bool(st.get("book_ledger", False))
                    raw_ls = str(st.get("ledger_status", "completed") or "completed")
                    saved_ledger_status = raw_ls if raw_ls in ("completed", "ordered") else "completed"
                    if isinstance(st.get("allow_ph_fallback"), bool):
                        saved_allow_ph = st["allow_ph_fallback"]
                    raw_qty = st.get("qty_map")
                    if isinstance(raw_qty, dict):
                        for qk, qv in raw_qty.items():
                            if str(qk).lstrip("-").isdigit() and isinstance(qv, (int, float)):
                                saved_qty_map[int(qk)] = max(1, min(20, int(qv)))
                    raw_ovr = st.get("price_overrides")
                    if isinstance(raw_ovr, dict):
                        for ok, ov in raw_ovr.items():
                            if str(ok).lstrip("-").isdigit() and isinstance(ov, (int, float)) and float(ov) > 0:
                                saved_price_overrides[int(ok)] = round(float(ov), 2)
            except (json.JSONDecodeError, TypeError, ValueError):
                pass
        if replace_selected and initial_selected_ids is not None:
            merged_ids = set(initial_selected_ids)
        else:
            merged_ids = saved_ids | set(initial_selected_ids or ())
        if extra_cost_override is not None:
            saved_extra = max(0.0, float(extra_cost_override))

        wear = self.db.get_wear_analytics()
        def _send_cart_compare_to_arena(ids: list[int]) -> None:
            self._switch_page(6)
            self._ranking_tab.load_custom_group(ids)

        dlg = ShoppingCartDialog(
            candidates,
            initial_selected_ids=merged_ids,
            initial_budget_pln=saved_budget,
            initial_priority=saved_prio,
            initial_extra_cost_pln=saved_extra,
            initial_book_ledger=saved_book_ledger,
            initial_ledger_status=saved_ledger_status,
            initial_allow_ph_fallback=saved_allow_ph,
            initial_qty_map=saved_qty_map,
            initial_price_overrides=saved_price_overrides,
            avg_longevity_hours=wear.avg_longevity_hours,
            owned_perfumes=self._owned_cache,
            all_shop_perfumes=self._shop_cache,
            shops=self.db.list_shops(),
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_send_to_arena=_send_cart_compare_to_arena,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )

        def _persist_cart_state(ids: list[int], extra_val: float, *, exclude_ids: set[int] | None = None) -> None:
            drop = exclude_ids or set()
            clean_qty = {k: v for k, v in dlg.current_qty_map().items() if int(k) not in drop}
            clean_ovr = {k: v for k, v in dlg.current_price_overrides().items() if int(k) not in drop}
            self.db.set_setting(
                self._cart_state_setting_key(),
                json.dumps(
                    {
                        "selected_ids": ids,
                        "budget_pln": dlg.current_budget(),
                        "priority": dlg.current_priority(),
                        "extra_cost_pln": round(max(0.0, float(extra_val)), 2),
                        "book_ledger": dlg.should_book_ledger(),
                        "ledger_status": dlg.ledger_status(),
                        "allow_ph_fallback": dlg.current_allow_ph_fallback(),
                        "qty_map": clean_qty,
                        "price_overrides": clean_ovr,
                    }
                ),
            )

        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        if accepted and dlg.purchased_perfumes:
            self._flush_all_detail_panels()  # type: ignore[attr-defined]
            owned_idx = PerfumeMatchIndex(self._owned_cache) if self._owned_cache else None
            shop_dup_ids: set[int] = set()
            if owned_idx is not None:
                for p in dlg.purchased_perfumes:
                    if (
                        p.id is not None
                        and p.list_type == "shop"
                        and owned_idx.find_match(p.display_title, mode="smart") is not None
                    ):
                        shop_dup_ids.add(int(p.id))
            skip_shop_dups = False
            if shop_dup_ids:
                dup_names = ", ".join(
                    p.display_title for p in dlg.purchased_perfumes if p.id is not None and int(p.id) in shop_dup_ids
                )
                reply = show_plain_message(
                    self,  # type: ignore[arg-type]
                    "Wykryto duplikaty w Kolekcji",
                    f"Następujące pozycje ze Sklepu wyglądają na już obecne w Twojej Kolekcji:\n{dup_names}\n\n"
                    "• Tak — pomiń te duplikaty i kup pozostałe\n"
                    "• Nie — skopiuj je do Kolekcji mimo to\n"
                    "• Anuluj — wróć bez zmian",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    default_button=QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Cancel:
                    _persist_cart_state(dlg.selected_ids(), dlg.current_extra_cost())
                    return
                skip_shop_dups = reply == QMessageBox.StandardButton.Yes

            defer_to_collection = bool(getattr(dlg, "should_defer_to_collection", lambda: False)())
            bought_ids: set[int] = set()
            prev_positions: list[tuple[int, str, int | None, int]] = []
            copied_ids: list[int] = []
            created_tx_ids: list[int] = []
            purchased_records: list[tuple[Perfume, int | None, int]] = []
            moved = 0
            deferred_count = 0
            for p in dlg.purchased_perfumes:
                if p.id is None:
                    continue
                if skip_shop_dups and int(p.id) in shop_dup_ids:
                    continue
                qty = dlg.qty_for(int(p.id))
                bought_ids.add(int(p.id))
                if defer_to_collection:
                    # Status „🚚 W drodze”: pozostaw na Liście Życzeń (lub nie kopiuj ze Sklepu) aż do „📬 Odbierz paczkę”
                    purchased_records.append((p, int(p.id) if p.list_type == "wishlist" else None, qty))
                    deferred_count += qty
                    continue
                if p.list_type == "wishlist":
                    prev_positions.append((int(p.id), p.list_type, p.shop_id, int(p.rank_position)))
                    self.db.move_to_list(p.id, "owned")
                    purchased_records.append((p, int(p.id), qty))
                    moved += 1
                    for _extra_i in range(max(0, qty - 1)):
                        extra_copy = self.db.copy_perfume_to_list(p.id, "owned")
                        if extra_copy is not None and extra_copy.id is not None:
                            copied_ids.append(int(extra_copy.id))
                            moved += 1
                else:
                    first_owned_id: int | None = None
                    for _copy_i in range(qty):
                        copied = self.db.copy_perfume_to_list(p.id, "owned")
                        if copied is not None and copied.id is not None:
                            copied_ids.append(int(copied.id))
                            if first_owned_id is None:
                                first_owned_id = int(copied.id)
                            moved += 1
                    if first_owned_id is not None:
                        purchased_records.append((p, first_owned_id, qty))

            extra_cost = dlg.current_extra_cost()
            allow_ph = dlg.current_allow_ph_fallback()
            total_acted = moved + deferred_count
            if total_acted and dlg.should_book_ledger():
                tx_status = dlg.ledger_status()
                for orig_p, owned_pid, qty in purchased_records:
                    price_pln, vol_ml, _per100 = dlg.effective_pricing_for(orig_p)
                    if price_pln is None and not allow_ph:
                        price_pln, vol_ml, _per100 = _resolve_offer_pricing(orig_p, allow_ph_fallback=False)
                    if price_pln is not None and price_pln > 0:
                        qty_suffix = f" (x{qty})" if qty > 1 else ""
                        total_vol = (vol_ml * qty) if (vol_ml is not None and vol_ml > 0) else vol_ml
                        tx = self.db.add_transaction(
                            LedgerTransaction(
                                perfume_id=owned_pid,
                                shop_id=orig_p.shop_id,
                                perfume_name_snapshot=orig_p.display_title,
                                tx_type="buy",
                                status=tx_status,
                                amount_pln=round(float(price_pln) * qty, 2),
                                volume_ml=total_vol,
                                tracking_note=f"Zakup z Koszyka zakupowego{qty_suffix}",
                            )
                        )
                        if tx.id is not None:
                            created_tx_ids.append(int(tx.id))
                if extra_cost > 0:
                    shop_ids_in_cart = {orig_p.shop_id for orig_p, _pid, _q in purchased_records if orig_p.shop_id is not None}
                    ship_shop_id = next(iter(shop_ids_in_cart)) if len(shop_ids_in_cart) == 1 else None
                    ship_tx = self.db.add_transaction(
                        LedgerTransaction(
                            shop_id=ship_shop_id,
                            tx_type="shipping",
                            status=tx_status,
                            amount_pln=round(extra_cost, 2),
                            tracking_note=f"Wysyłka / szkło z Koszyka ({total_acted} poz.)",
                        )
                    )
                    if ship_tx.id is not None:
                        created_tx_ids.append(int(ship_tx.id))

            remaining_ids = [pid for pid in dlg.selected_ids() if pid not in bought_ids]
            _persist_cart_state(remaining_ids, extra_cost if remaining_ids else 0.0, exclude_ids=bought_ids)
            if total_acted:
                undo_entry: dict[str, object] | None = None
                if prev_positions or copied_ids or created_tx_ids:
                    undo_entry = {
                        "kind": "cart_purchase",
                        "prev_positions": prev_positions,
                        "copied_ids": copied_ids,
                        "created_tx_ids": created_tx_ids,
                    }
                    self._push_undo(undo_entry)  # type: ignore[attr-defined]
                if moved:
                    self._clear_undo_sort_state("owned")  # type: ignore[attr-defined]
                if prev_positions:
                    self._clear_undo_sort_state("wishlist")  # type: ignore[attr-defined]
                self._reload_all()  # type: ignore[attr-defined]
                tx_part = f" · zaksięgowano {len(created_tx_ids)} wpisów w Księdze" if created_tx_ids else ""
                skipped_part = f" (pominięto {len(shop_dup_ids)} dupl.)" if (skip_shop_dups and shop_dup_ids) else ""
                if defer_to_collection and deferred_count:
                    msg_cart = f"🚚 Zapisano {deferred_count} szt. jako paczki w drodze{skipped_part}{tx_part}"
                else:
                    msg_cart = f"✓ Przeniesiono {moved} kupionych pozycji do Kolekcji{skipped_part}{tx_part}"
                self.show_toast(
                    msg_cart,
                    duration_ms=6000,
                    action_label="↩ Cofnij zakup" if undo_entry is not None else "",
                    on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,  # type: ignore[attr-defined]
                )
        else:
            # Zapisz stan koszyka również przy zwykłym zamknięciu okna
            _persist_cart_state(dlg.selected_ids(), dlg.current_extra_cost())

    def _on_open_layering(self, base_perfume: Perfume) -> None:
        from src.ui.layering_dialog import LayeringDialog  # noqa: PLC0415

        if len(self._owned_cache) < 2:
            self.show_toast("Dodaj co najmniej 2 zapachy do Kolekcji, aby dobrać parę do layeringu")
            return
        wear = self.db.get_wear_analytics()

        def _open_lab_for_pair(p1: Perfume, p2: Perfume) -> bool:
            if p1.id is None or p2.id is None:
                return False
            pair_key = frozenset({int(p1.id), int(p2.id)})
            self._on_open_layering_lab(initial_pair=(int(p1.id), int(p2.id)))
            return any(
                frozenset(int(it.perfume_id) for it in rec.items[:2]) == pair_key
                for rec in self.db.list_layering_recipes()
            )

        prof_id = self.db.active_profile_id
        layer_key = f"layering_dialog_prefs_p{int(prof_id)}" if prof_id is not None else "layering_dialog_prefs"
        existing_pairs = {
            frozenset(int(it.perfume_id) for it in rec.items[:2])
            for rec in self.db.list_layering_recipes()
            if len(rec.items) >= 2
        }
        dlg = LayeringDialog(
            base_perfume,
            self._owned_cache,
            measured_longevity_hours=wear.avg_longevity_hours,
            on_save_to_lab=_open_lab_for_pair,
            on_jump_perfume=self._jump_to_perfume_by_id,
            existing_lab_pairs=existing_pairs,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            settings_key=layer_key,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.logged_pair is not None:
            from src.ledger_analytics import (  # noqa: PLC0415
                apply_spray_deduction,
                resolve_sprays_per_wear,
                restore_bottle_ml_accumulators,
                snapshot_bottle_ml_accumulators,
            )

            p1, p2 = dlg.logged_pair
            extra_parts = []
            if dlg.logged_sprays:
                extra_parts.append(f"{dlg.logged_sprays} psik.")
            if dlg.logged_note:
                extra_parts.append(dlg.logged_note)
            extra = f" ({', '.join(extra_parts)})" if extra_parts else ""
            pid_prof = self.db.active_profile_id
            ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
            do_deduct = self.db.get_setting(ded_key, "0").strip() == "1"
            created_nids: list[int] = []
            prev_states: list[tuple[int, int | None, dict[str, object]]] = []
            ded_parts: list[str] = []
            pct_any = False
            for src_p, partner_p in ((p1, p2), (p2, p1)):
                if src_p.id is None:
                    continue
                n_obj = self.db.add_perfume_note(
                    src_p.id,
                    f"Layering z: {partner_p.display_title}{extra}",
                    entry_type="start",
                )
                if n_obj is not None and n_obj.id is not None:
                    created_nids.append(int(n_obj.id))
                if do_deduct and src_p.list_type == "owned":
                    fresh_s = self.db.get_perfume(int(src_p.id))
                    prev_rem = fresh_s.remaining_pct if fresh_s is not None else src_p.remaining_pct
                    prev_acc = snapshot_bottle_ml_accumulators(self.db, int(src_p.id))
                    sprays_n = max(1, int(dlg.logged_sprays or resolve_sprays_per_wear(self.db, pid_prof)))
                    ch, info_txt = apply_spray_deduction(self.db, int(src_p.id), sprays_n)
                    prev_states.append((int(src_p.id), prev_rem, prev_acc))
                    if ch:
                        pct_any = True
                    if info_txt:
                        ded_parts.append(f"{src_p.display_title}: {info_txt}")
            if pct_any:
                self._reload_list("owned")  # type: ignore[attr-defined]
            self._on_arena_notes_changed()  # type: ignore[attr-defined]

            def _undo_layering(nids=created_nids, states=prev_states, changed_pct=pct_any) -> None:
                for nid in nids:
                    with contextlib.suppress(Exception):
                        self.db.delete_perfume_note(nid)
                for p_id, p_rem, p_acc in states:
                    self.db.update_user_fields(p_id, remaining_pct=p_rem, update_remaining_pct=True)
                    restore_bottle_ml_accumulators(self.db, p_id, p_acc)
                if changed_pct:
                    self._reload_list("owned")  # type: ignore[attr-defined]
                self._on_arena_notes_changed()  # type: ignore[attr-defined]
                self.show_toast("↩ Cofnięto wpis layeringu")

            ded_sfx = f" · {' | '.join(ded_parts)}" if ded_parts else ""
            self.show_toast(
                f"🧴 Zalogowano layering: {p1.display_title} + {p2.display_title}{ded_sfx}",
                duration_ms=5500,
                action_label="↩ Cofnij",
                on_action=_undo_layering,
            )

    def _on_open_declutter(self) -> None:
        from src.ui.declutter_dialog import DeclutterDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Twoja kolekcja jest pusta")
            return
        wear = self.db.get_wear_analytics()
        arena_by_id = self._compute_unified_arena_stats_map()  # type: ignore[attr-defined]
        tags_changed = False

        def _toggle_sell_tag(pid: int) -> bool:
            nonlocal tags_changed
            fresh = self.db.get_perfume(pid)
            if fresh is None:
                return False
            tags = list(fresh.user_tags)
            if "Do sprzedaży" in tags:
                tags = [t for t in tags if t != "Do sprzedaży"]
                now_tagged = False
            else:
                tags.append("Do sprzedaży")
                now_tagged = True
            self.db.update_user_fields(pid, user_tags=tags)
            tags_changed = True
            return now_tagged

        def _bulk_create_decant_drafts(pids: list[int]) -> None:
            from src.declutter_analyzer import estimate_perfume_value_pln  # noqa: PLC0415
            from src.models import parse_volume_ml  # noqa: PLC0415

            existing_pids = {int(o.perfume_id) for o in self.db.list_decant_offers()}
            created_cnt = 0
            for pid_val in pids:
                if pid_val in existing_pids:
                    continue
                p_obj = self.db.get_perfume(int(pid_val))
                if p_obj is None or p_obj.list_type != "owned":
                    continue
                vol_ml = parse_volume_ml(p_obj.volume) or 100.0
                est = estimate_perfume_value_pln(p_obj, include_remaining_pct=False)
                rate = max(1.0, round((est / vol_ml), 2)) if (est and vol_ml > 0) else 5.0
                self.db.upsert_decant_offer(
                    int(pid_val),
                    price_per_ml=rate,
                    keep_ml=0.0,
                    active=False,
                    note="Szkic ze zgłoszenia Do sprzedaży",
                )
                created_cnt += 1
            if created_cnt:
                self.show_toast(f"🧪 Utworzono {created_cnt} szkiców ofert w Straganie")
            self._on_open_decant_studio()

        prof_id = self.db.active_profile_id
        decl_key = f"declutter_prefs_p{int(prof_id)}" if prof_id is not None else "declutter_prefs"
        dlg = DeclutterDialog(
            self._owned_cache,
            last_worn_at=wear.last_worn_at,
            arena_stats_by_id=arena_by_id,
            on_toggle_sell_tag=_toggle_sell_tag,
            on_open_decant_studio=self._on_open_decant_studio,
            on_dispose_bottle=self._on_dispose_bottle,
            on_bulk_create_decant_drafts=_bulk_create_decant_drafts,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            settings_key=decl_key,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        res = dlg.exec()
        need_owned_reload = tags_changed
        if res == QDialog.DialogCode.Accepted and dlg.action_result is not None:
            action, pid = dlg.action_result
            if action == "tag_sell":
                fresh = self.db.get_perfume(pid)
                if fresh is not None:
                    tags = list(fresh.user_tags)
                    if "Do sprzedaży" not in tags:
                        tags.append("Do sprzedaży")
                        self.db.update_user_fields(pid, user_tags=tags)
                        need_owned_reload = True
                    self.show_toast(f"🏷️ Oznaczono „{fresh.display_title}” tagiem Do sprzedaży")
            elif action == "decant":
                self._on_open_decant_studio(initial_perfume_id=pid)
            elif action == "jump":
                if need_owned_reload:
                    self._reload_list("owned")  # type: ignore[attr-defined]
                    need_owned_reload = False
                self._switch_page(0)
                self._collection_tab.clear_all_filters()
                self._collection_tab.collection_list.select_by_id(pid)
            elif action == "arena":
                if need_owned_reload:
                    self._reload_list("owned")  # type: ignore[attr-defined]
                    need_owned_reload = False
                self._switch_page(6)
                self._ranking_tab.pin_perfume_and_generate(pid)
        if need_owned_reload:
            self._reload_list("owned")  # type: ignore[attr-defined]

    def _smart_views_setting_key(self) -> str:
        prof_id = getattr(self, "_current_profile", None)
        pid = int(prof_id.id) if (prof_id is not None and prof_id.id is not None) else 1
        return f"smart_views_p{pid}"

    def _wishlist_smart_views_setting_key(self) -> str:
        prof_id = getattr(self, "_current_profile", None)
        pid = int(prof_id.id) if (prof_id is not None and prof_id.id is not None) else 1
        return f"smart_views_wl_p{pid}"

    def _shop_smart_views_setting_key(self) -> str:
        prof_id = getattr(self, "_current_profile", None)
        pid = int(prof_id.id) if (prof_id is not None and prof_id.id is not None) else 1
        return f"smart_views_shop_p{pid}"

    def _load_saved_smart_views(self) -> None:
        import json  # noqa: PLC0415

        def _parse_views(raw_json: str) -> list[dict[str, str]]:
            if not raw_json:
                return []
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, list):
                    return [v for v in parsed if isinstance(v, dict) and v.get("name")]
            except (json.JSONDecodeError, TypeError):
                return []
            return []

        self._collection_tab.set_saved_views(_parse_views(self.db.get_setting(self._smart_views_setting_key(), "")))
        if hasattr(self, "_wishlist_tab"):
            self._wishlist_tab.set_saved_views(
                _parse_views(self.db.get_setting(self._wishlist_smart_views_setting_key(), ""))
            )
        if hasattr(self, "_shop_tab"):
            self._shop_tab.set_saved_views(
                _parse_views(self.db.get_setting(self._shop_smart_views_setting_key(), ""))
            )

    def _on_smart_views_changed(self, views: list[dict[str, str]]) -> None:
        import json  # noqa: PLC0415

        self.db.set_setting(self._smart_views_setting_key(), json.dumps(views, ensure_ascii=False))
        self.show_toast("✓ Zapisano szybkie widoki kolekcji")

    def _on_wishlist_smart_views_changed(self, views: list[dict[str, str]]) -> None:
        import json  # noqa: PLC0415

        self.db.set_setting(self._wishlist_smart_views_setting_key(), json.dumps(views, ensure_ascii=False))
        self.show_toast("✓ Zapisano szybkie widoki Listy Życzeń")

    def _on_shop_smart_views_changed(self, views: list[dict[str, str]]) -> None:
        import json  # noqa: PLC0415

        self.db.set_setting(self._shop_smart_views_setting_key(), json.dumps(views, ensure_ascii=False))
        self.show_toast("✓ Zapisano szybkie widoki Sklepów")

    def _get_arena_tested_ids(self) -> set[int]:
        tested: set[int] = set()
        for sess in self.db.list_ranking_sessions():
            if sess.status == "completed":
                for it in sess.items:
                    tested.add(int(it.perfume_id))
        return tested

    def _get_recent_worn_ids(self) -> set[int]:
        from datetime import UTC, datetime  # noqa: PLC0415

        from src.models import parse_note_timestamp  # noqa: PLC0415

        now_dt = datetime.now(tz=UTC).astimezone().replace(tzinfo=None)
        wear = self.db.get_wear_analytics()
        recent: set[int] = set()
        for pid, ts in wear.last_worn_at.items():
            dt = parse_note_timestamp(ts)
            if dt is not None:
                if dt.tzinfo is not None:
                    dt = dt.astimezone().replace(tzinfo=None)
                if 0 <= (now_dt.date() - dt.date()).days <= 30:
                    recent.add(int(pid))
        return recent

    def _on_open_ledger(self, *, initial_perfume_id: int | None = None) -> None:
        from src.ui.ledger_dialog import LedgerDialog  # noqa: PLC0415

        dlg = LedgerDialog(
            self.db,
            self._owned_cache,
            shops=self.db.list_shops(),
            wishlist_perfumes=self._wishlist_cache,
            initial_perfume_id=initial_perfume_id,
            on_jump_perfume=self._jump_to_perfume_by_id,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()
        if getattr(dlg, "collection_changed", False):
            self._reload_all()

    def _copy_to_wishlist_guarded(self, p: Perfume) -> None:
        from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415

        if p.list_type == "wishlist":
            self.show_toast(f"„{p.display_title}” już jest na Liście Życzeń")
            return
        if p.id is None:
            return
        if PerfumeMatchIndex(self._wishlist_cache).find_match(p.display_title, mode="smart") is not None:
            self.show_toast(f"„{p.display_title}” jest już na Liście Życzeń")
            return
        if (
            p.list_type != "owned"
            and PerfumeMatchIndex(self._owned_cache).find_match(p.display_title, mode="smart") is not None
        ):
            reply = show_plain_message(
                self,  # type: ignore[arg-type]
                "Masz już ten zapach",
                f"„{p.display_title}” wygląda na już obecny w Twojej Kolekcji.\nCzy na pewno skopiować go na Listę Życzeń?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        copied = self.db.copy_perfume_to_list(int(p.id), "wishlist")
        undo_entry: dict[str, object] | None = None
        if copied is not None and copied.id is not None:
            undo_entry = {"kind": "bulk_add", "ids": [int(copied.id)]}
            self._push_undo(undo_entry)  # type: ignore[attr-defined]
        self._reload_all()
        self.show_toast(
            f"☆ Skopiowano „{p.display_title}” na Listę Życzeń",
            duration_ms=5000 if undo_entry is not None else 3200,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,  # type: ignore[attr-defined]
        )

    def _on_open_taste_map(self) -> None:
        from src.ui.taste_map_dialog import TasteMapDialog  # noqa: PLC0415

        arena_stats_by_id = self._compute_unified_arena_stats_map()  # type: ignore[attr-defined]
        prof_id = self.db.active_profile_id
        tm_key = f"taste_map_prefs_p{int(prof_id)}" if prof_id is not None else "taste_map_prefs"
        dlg = TasteMapDialog(
            self._owned_cache,
            wishlist_perfumes=self._wishlist_cache,
            shop_perfumes=self._shop_cache,
            arena_stats_by_id=arena_stats_by_id,
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_add_wishlist=self._copy_to_wishlist_guarded,
            on_send_to_cart=lambda ids: self._on_open_shopping_cart(initial_selected_ids=ids),
            on_compare_pair=self._on_compare_pair_requested,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            settings_key=tm_key,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _current_active_perfume_id(self) -> int | None:
        fn_lt = getattr(self, "_active_visible_list_type", None)
        fn_lw = getattr(self, "_list_widget_for", None)
        if not callable(fn_lt) or not callable(fn_lw):
            return None
        lt = fn_lt()
        if not lt:
            return None
        cur = fn_lw(lt).current_perfume()
        return int(cur.id) if (cur is not None and cur.id is not None) else None

    def _on_open_deals_center(self, *, initial_perfume_id: int | None = None) -> None:
        from src.ui.deals_center_dialog import DealsCenterDialog  # noqa: PLC0415

        watched = [*self._wishlist_cache, *self._owned_cache]
        watched_ids = {int(p.id) for p in watched if p.id is not None}
        init_pid = initial_perfume_id if initial_perfume_id is not None else self._current_active_perfume_id()
        if init_pid is not None and int(init_pid) not in watched_ids:
            init_pid = None
        dlg = DealsCenterDialog(
            self.db,
            watched,
            shop_perfumes=self._shop_cache,
            initial_perfume_id=init_pid,
            on_scan_requested=lambda items: self._start_enrich(items, perfumehub_only=True),  # type: ignore[attr-defined]
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_send_to_cart=lambda ids: self._on_open_shopping_cart(initial_selected_ids=ids),
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_order_optimizer(self) -> None:
        from src.ui.order_optimizer_dialog import OrderOptimizerDialog  # noqa: PLC0415

        targets = list(self._wishlist_cache) or [p for p in self._shop_cache if "Do dokupienia" in (p.user_tags or [])]
        if not targets:
            self.show_toast("Dodaj pozycje do Listy Życzeń, aby zoptymalizować zamówienie")
            return
        dlg = OrderOptimizerDialog(
            targets,
            self.db.list_shops(),
            self._shop_cache,
            on_send_to_cart=lambda ids: self._on_open_shopping_cart(
                initial_selected_ids=ids,
                replace_selected=dlg.replace_cart,
                extra_cost_override=dlg.selected_plan_shipping_pln,
            ),
            on_jump_perfume=self._jump_to_perfume_by_id,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_decant_studio(self, *, initial_perfume_id: int | None = None) -> None:
        from src.ui.decant_studio_dialog import DecantStudioDialog  # noqa: PLC0415

        dirty_reload = {"changed": False}

        def _update_remaining(pid: int, new_pct: int) -> None:
            p = self.db.get_perfume(pid)
            if p is not None:
                p.remaining_pct = max(0, min(100, int(new_pct)))
                self.db.update_perfume(p)
                dirty_reload["changed"] = True

        owned_ids = {int(p.id) for p in self._owned_cache if p.id is not None}
        init_pid = initial_perfume_id if initial_perfume_id is not None else self._current_active_perfume_id()
        if init_pid is not None and int(init_pid) not in owned_ids:
            init_pid = None
        dlg = DecantStudioDialog(
            self.db,
            self._owned_cache,
            initial_perfume_id=init_pid,
            on_perfume_remaining_changed=_update_remaining,
            on_open_labels=self._on_open_decant_labels,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()
        if dirty_reload["changed"]:
            self._reload_all()

    def _on_open_capsule_planner(self) -> None:
        from src.ui.capsule_planner_dialog import CapsulePlannerDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Dodaj najpierw perfumy do Kolekcji, aby zaplanować kapsułę")
            return
        def _send_group_to_arena(ids: list[int]) -> None:
            self._switch_page(6)
            self._ranking_tab.load_custom_group(ids)

        dlg = CapsulePlannerDialog(
            self.db,
            self._owned_cache,
            arena_stats_by_id=self._compute_unified_arena_stats_map(),  # type: ignore[attr-defined]
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_send_to_arena=_send_group_to_arena,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()
        if getattr(dlg, "collection_changed", False):
            self._reload_list("owned")  # type: ignore[attr-defined]
        if getattr(dlg, "notes_changed", False):
            self._on_arena_notes_changed()  # type: ignore[attr-defined]

    def _on_open_pocket_companion(self) -> None:
        from src.ui.pocket_companion_dialog import PocketCompanionDialog  # noqa: PLC0415

        all_items = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
        prof = getattr(self, "_current_profile", None)
        prof_name = prof.name if prof is not None else ""
        dlg = PocketCompanionDialog(
            all_items,
            self.lan_companion,  # type: ignore[attr-defined]
            profile_name=prof_name,
            refresh_items_cb=lambda: [*self._owned_cache, *self._wishlist_cache, *self._shop_cache],
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_lan_wear_logged(self, perfume_id: int, entry_type: str, content: str) -> None:
        from src.ledger_analytics import (  # noqa: PLC0415
            apply_spray_deduction,
            resolve_sprays_per_wear,
            restore_bottle_ml_accumulators,
            snapshot_bottle_ml_accumulators,
        )

        p = self.db.get_perfume(int(perfume_id))
        if p is None or p.id is None:
            return
        pid = int(p.id)
        prev_rem = p.remaining_pct
        prev_acc = snapshot_bottle_ml_accumulators(self.db, pid)
        created_note = self.db.add_perfume_note(pid, content, entry_type=entry_type)
        created_nid = int(created_note.id) if (created_note is not None and created_note.id is not None) else None
        pct_changed = False
        ded_part = ""
        if entry_type == "start" and p.list_type == "owned":
            pid_prof = self.db.active_profile_id
            ded_key = f"auto_deduct_sprays_p{int(pid_prof)}" if pid_prof is not None else "auto_deduct_sprays"
            if self.db.get_setting(ded_key, "0").strip() == "1":
                sprays = resolve_sprays_per_wear(self.db, pid_prof)
                pct_changed, info_txt = apply_spray_deduction(self.db, pid, sprays)
                if info_txt:
                    ded_part = f" · {info_txt}"
                if pct_changed:
                    self._reload_list("owned", keep_selected_id=pid)  # type: ignore[attr-defined]
                    if hasattr(self, "lan_companion") and self.lan_companion.is_running:
                        self.lan_companion.set_items_snapshot(
                            [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
                        )
        if hasattr(self, "_on_arena_notes_changed"):
            self._on_arena_notes_changed()  # type: ignore[attr-defined]
        else:
            self._stats_tab.mark_dirty()

        def _undo_lan(nid=created_nid, p_id=pid, p_rem=prev_rem, p_acc=prev_acc, ch=pct_changed) -> None:
            if nid is not None:
                with contextlib.suppress(Exception):
                    self.db.delete_perfume_note(nid)
            if ch:
                self.db.update_user_fields(p_id, remaining_pct=p_rem, update_remaining_pct=True)
                restore_bottle_ml_accumulators(self.db, p_id, p_acc)
                self._reload_list("owned", keep_selected_id=p_id)  # type: ignore[attr-defined]
                if hasattr(self, "lan_companion") and self.lan_companion.is_running:
                    self.lan_companion.set_items_snapshot(
                        [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
                    )
            if hasattr(self, "_on_arena_notes_changed"):
                self._on_arena_notes_changed()  # type: ignore[attr-defined]
            self.show_toast("↩ Cofnięto wpis z telefonu")

        self.show_toast(
            f"📡 Zalogowano z telefonu ({entry_type}): {p.display_title}{ded_part}",
            duration_ms=5500,
            action_label="↩ Cofnij",
            on_action=_undo_lan,
        )

    def _on_lan_wishlist_add(self, name: str) -> None:
        from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415

        clean = (name or "").strip()
        if not clean:
            return
        hit_wl = PerfumeMatchIndex(self._wishlist_cache).find_match(clean, mode="smart")
        if hit_wl is not None:
            self.show_toast(f"📡 „{clean}” jest już na Liście Życzeń ({hit_wl[0]})")
            return
        hit_own = PerfumeMatchIndex(self._owned_cache).find_match(clean, mode="smart")
        own_note = f" (masz już podobny w Kolekcji: {hit_own[0]})" if hit_own is not None else ""
        created = self.db.add_perfume(Perfume(name=clean, list_type="wishlist"))
        undo_entry: dict[str, object] | None = None
        if created.id is not None:
            undo_entry = {"kind": "bulk_add", "ids": [int(created.id)]}
            if hasattr(self, "_push_undo"):
                self._push_undo(undo_entry)  # type: ignore[attr-defined]
        self._reload_all()
        if hasattr(self, "lan_companion") and self.lan_companion.is_running:  # type: ignore[attr-defined]
            self.lan_companion.set_items_snapshot([*self._owned_cache, *self._wishlist_cache, *self._shop_cache])  # type: ignore[attr-defined]
        self.show_toast(
            f"📡 Dodano z telefonu na Listę Życzeń: {clean}{own_note}",
            duration_ms=5500 if undo_entry is not None else 3500,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,  # type: ignore[attr-defined]
        )

    def _maybe_show_deals_digest(self) -> None:
        pid = getattr(self.db, "active_profile_id", None)
        d_key = f"deals_digest_on_start_p{int(pid)}" if pid is not None else "deals_digest_on_start"
        if self.db.get_setting(d_key, self.db.get_setting("deals_digest_on_start", "0")) != "1":
            return
        from src.db_schema import utc_now_iso  # noqa: PLC0415
        from src.price_watchlist import evaluate_watchlist_deals  # noqa: PLC0415

        alerts = self.db.list_price_alerts(enabled_only=False)
        enabled_alerts = [a for a in alerts if a.enabled]
        muted_pids = {int(a.perfume_id) for a in alerts if not a.enabled}
        min_drop_query = min([5.0, *(abs(float(a.min_drop_pct)) for a in enabled_alerts)])
        hits = evaluate_watchlist_deals(
            [*self._wishlist_cache, *self._owned_cache],
            alerts=enabled_alerts,
            drops_vs_avg=self.db.list_price_drops(min_drop_pct=min_drop_query),
            list_history_cb=lambda pid: self.db.list_price_history(pid, limit=30),
            shop_perfumes=self._shop_cache,
            muted_pids=muted_pids,
        )
        if hits:
            enabled_pids = {int(a.perfume_id) for a in enabled_alerts}
            now_iso = utc_now_iso()
            for h in hits:
                if h.perfume.id is not None and int(h.perfume.id) in enabled_pids:
                    self.db.mark_price_alert_triggered(int(h.perfume.id), now_iso)
            self.show_toast(
                f"🔥 Centrum Okazji: wykryto {len(hits)} okazji cenowych!",
                duration_ms=6000,
                action_label="Otwórz",
                on_action=self._on_open_deals_center,
            )

    def _on_open_dupe_finder(self, *, initial_target_id: int | None = None) -> None:
        from src.ui.dupe_finder_dialog import DupeFinderDialog  # noqa: PLC0415

        all_items = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
        if len(all_items) < 2:
            self.show_toast("Dodaj co najmniej 2 perfumy, aby wyszukać zamienniki")
            return
        init_id = initial_target_id if initial_target_id is not None else self._current_active_perfume_id()
        target_id = init_id if init_id is not None else (cur.id if (cur := self._collection_list.current_perfume()) is not None else None)
        dlg = DupeFinderDialog(
            all_items,
            initial_target_id=target_id,
            on_compare_pair=self._on_compare_pair_requested,
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_add_wishlist=self._copy_to_wishlist_guarded,
            on_add_to_cart=lambda pid: self._on_open_shopping_cart(initial_selected_ids={int(pid)}),
            on_send_to_arena=lambda ids: (self._switch_page(6), self._ranking_tab.load_custom_group(list(ids))),
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_shelf_gallery(self) -> None:
        from src.ui.shelf_gallery_dialog import ShelfGalleryDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Kolekcja jest pusta — nie ma jeszcze czego ustawić na półce")
            return
        arena_stats_by_id = self._compute_unified_arena_stats_map()  # type: ignore[attr-defined]
        dlg = ShelfGalleryDialog(
            self._owned_cache,
            arena_stats_by_id=arena_stats_by_id,
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_wear_today=self._on_quick_log_application,
            on_set_remaining_pct=lambda p, pct: self._on_set_single_remaining_pct(p, pct),  # type: ignore[attr-defined]
            on_set_tier=lambda p, t: self._on_single_field_update(p, tier=t),  # type: ignore[attr-defined]
            on_send_to_arena=self._on_send_perfume_to_arena,
            on_open_decant_studio=lambda p: self._on_open_decant_studio(initial_perfume_id=int(p.id)) if p.id is not None else None,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            profile_id=self.db.active_profile_id,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_year_review(self) -> None:
        from src.ui.year_review_dialog import YearReviewDialog  # noqa: PLC0415

        all_items = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
        dlg = YearReviewDialog(
            self._owned_cache,
            self.db.list_all_perfume_notes(),
            self.db.list_ranking_sessions(),
            self.db.list_transactions(),
            on_jump_perfume=self._jump_to_perfume_by_id,
            all_perfumes=all_items,
            profile_name=self._current_profile.name if self._current_profile else "",
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_scent_atlas(self) -> None:
        from src.ui.scent_atlas_dialog import ScentAtlasDialog  # noqa: PLC0415

        all_items = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
        dlg = ScentAtlasDialog(
            all_items,
            arena_stats_by_id=self._compute_unified_arena_stats_map(),  # type: ignore[attr-defined]
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_filter_collection=lambda term: (
                self._switch_page(0),
                self._collection_tab.clear_all_filters(emit_if_same_id=False),
                self._collection_tab.search_edit.setText(term),
                self._collection_tab.apply_filter(emit_if_same_id=False),
            ),
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_nose_trainer(self) -> None:
        from src.ui.nose_trainer_dialog import NoseTrainerDialog  # noqa: PLC0415

        if len(self._owned_cache) < 2:
            self.show_toast("Dodaj co najmniej 2 perfumy do Kolekcji, aby uruchomić quiz")
            return
        prof = getattr(self, "_current_profile", None)
        dlg = NoseTrainerDialog(
            self._owned_cache,
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            profile_id=prof.id if prof is not None else None,
            on_jump_perfume=self._jump_to_perfume_by_id,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_calendar_export(self) -> None:
        from src.ui.calendar_export_dialog import CalendarExportDialog  # noqa: PLC0415

        prof_id = self.db.active_profile_id
        cal_key = f"calendar_export_prefs_p{int(prof_id)}" if prof_id is not None else "calendar_export_prefs"
        dlg = CalendarExportDialog(
            self._owned_cache,
            all_perfumes=[*self._owned_cache, *self._wishlist_cache, *self._shop_cache],
            capsules=self.db.list_capsules(),
            notes=self.db.list_all_perfume_notes(),
            weather_map=self.db.get_wear_weather_map(),
            get_setting_cb=self.db.get_setting,
            set_setting_cb=self.db.set_setting,
            settings_key=cal_key,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_batch_tracker(self, *, initial_perfume_id: int | None = None) -> None:
        from src.ui.batch_tracker_dialog import BatchTrackerDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Dodaj najpierw perfumy do Kolekcji, aby śledzić partie i macerację")
            return
        owned_ids = {int(p.id) for p in self._owned_cache if p.id is not None}
        init_pid = initial_perfume_id if initial_perfume_id is not None else self._current_active_perfume_id()
        if init_pid is not None and int(init_pid) not in owned_ids:
            init_pid = None
        dlg = BatchTrackerDialog(
            self.db,
            self._owned_cache,
            initial_perfume_id=init_pid,
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_open_labels=self._on_open_decant_labels,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_layering_lab(self, *, initial_pair: tuple[int, int] | None = None) -> None:
        from src.ui.layering_lab_dialog import LayeringLabDialog  # noqa: PLC0415

        if len(self._owned_cache) < 2:
            self.show_toast("Dodaj co najmniej 2 perfumy do Kolekcji, aby tworzyć przepisy layeringu")
            return
        dlg_holder: list[LayeringLabDialog] = []

        def _on_applied(name: str) -> None:
            self._reload_list("owned")  # type: ignore[attr-defined]
            self._on_arena_notes_changed()  # type: ignore[attr-defined]
            u = getattr(dlg_holder[0], "last_apply_undo", None) if dlg_holder else None
            if isinstance(u, dict):
                snap_u = dict(u)

                def _undo_lab(data=snap_u) -> None:
                    from src.ledger_analytics import restore_bottle_ml_accumulators  # noqa: PLC0415

                    for nid in data.get("note_ids") or ():
                        with contextlib.suppress(Exception):
                            self.db.delete_perfume_note(int(nid))
                    for p_id, p_rem, p_acc in data.get("deduct_snaps") or ():
                        self.db.update_user_fields(int(p_id), remaining_pct=p_rem, update_remaining_pct=True)
                        restore_bottle_ml_accumulators(self.db, int(p_id), p_acc)
                    self._reload_list("owned")  # type: ignore[attr-defined]
                    self._on_arena_notes_changed()  # type: ignore[attr-defined]
                    self.show_toast("↩ Cofnięto aplikację przepisu z Labu")

                self.show_toast(
                    f"🧴 Zalogowano przepis layeringu: {name}",
                    duration_ms=6000,
                    action_label="↩ Cofnij",
                    on_action=_undo_lab,
                )
            else:
                self.show_toast(f"🧴 Zalogowano przepis layeringu: {name}")

        dlg = LayeringLabDialog(
            self.db,
            self._owned_cache,
            initial_pair=initial_pair,
            on_recipe_applied=_on_applied,
            on_jump_perfume=self._jump_to_perfume_by_id,
            parent=self,  # type: ignore[arg-type]
        )
        dlg_holder.append(dlg)
        dlg.exec()

    def _on_open_gift_concierge(self) -> None:
        from src.ui.gift_concierge_dialog import GiftConciergeDialog  # noqa: PLC0415

        cands = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
        dlg = GiftConciergeDialog(
            self.db,
            cands,
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_add_wishlist=self._copy_to_wishlist_guarded,
            on_add_to_cart=lambda pid: self._on_open_shopping_cart(initial_selected_ids={int(pid)}),
            on_compare_items=self._open_compare_dialog,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()

    def _on_open_tabular_import(self) -> None:
        from src.ui.tabular_import_dialog import TabularImportDialog  # noqa: PLC0415

        dlg = TabularImportDialog(self.db, parent=self)  # type: ignore[arg-type]
        if dlg.exec() and dlg.imported_count > 0:
            new_items = [p for p in getattr(dlg, "imported_perfumes", []) if getattr(p, "id", None) is not None]
            undo_entry: dict[str, object] | None = None
            if new_items:
                undo_entry = {"kind": "bulk_add", "ids": [int(p.id) for p in new_items]}
                self._push_undo(undo_entry)  # type: ignore[attr-defined]
            self._reload_all()
            self.show_toast(
                f"✓ Zaimportowano {dlg.imported_count} pozycji z arkusza",
                duration_ms=5500 if undo_entry is not None else 3200,
                action_label="↩ Cofnij" if undo_entry is not None else "",
                on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,  # type: ignore[attr-defined]
            )
            if getattr(dlg, "should_auto_enrich", False) and new_items:
                self._start_enrich(new_items)  # type: ignore[attr-defined]

    def _on_open_health_auditor(self) -> None:
        from src.ui.health_auditor_dialog import HealthAuditorDialog  # noqa: PLC0415

        dlg = HealthAuditorDialog(
            self.db,
            on_jump_perfume=self._jump_to_perfume_by_id,
            on_enrich_perfumes=lambda items: self._start_enrich(items),  # type: ignore[attr-defined]
            on_compare_perfumes=self._open_compare_dialog,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()
        if dlg.fixed_any:
            self._reload_all()

    def _on_upgrade_sample_to_bottle(self, perfume: Perfume) -> None:
        import copy  # noqa: PLC0415
        from datetime import UTC, datetime  # noqa: PLC0415

        from src.db_transactions_mixin import LedgerTransaction  # noqa: PLC0415
        from src.deduplicator import PerfumeMatchIndex  # noqa: PLC0415
        from src.ledger_analytics import clear_bottle_ml_accumulators  # noqa: PLC0415
        from src.models import parse_price_pln, parse_volume_ml  # noqa: PLC0415
        from src.ui.perfume_actions import UpgradeBottleDialog  # noqa: PLC0415

        if perfume.id is None or perfume.list_type != "owned":
            return
        fresh = self.db.get_perfume(int(perfume.id))
        if fresh is None:
            return
        wl_match = None
        if self._wishlist_cache:
            wl_hit = PerfumeMatchIndex(self._wishlist_cache).find_match_with_id(fresh.display_title, mode="smart")
            if wl_hit is not None and wl_hit[0] is not None:
                wl_match = self.db.get_perfume(int(wl_hit[0]))
        def_vol = (wl_match.volume if (wl_match is not None and wl_match.volume) else "") or "100ml"
        def_price = (wl_match.price if (wl_match is not None and wl_match.price) else "") or ""
        dlg = UpgradeBottleDialog(
            fresh,
            default_volume=def_vol,
            default_price=def_price,
            wishlist_match=wl_match,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        snap_before = copy.deepcopy(fresh)
        prev_acc = clear_bottle_ml_accumulators(self.db, int(fresh.id))
        new_vol = str(vals["volume"] or "100ml")
        new_kind = str(vals["item_kind"] or "Flakon")
        new_price = str(vals["price"] or "")
        new_pct = int(vals["remaining_pct"])  # type: ignore[arg-type]
        batch_code = str(vals["batch_code"] or "").strip()

        self.db.update_user_fields(
            int(fresh.id),
            volume=new_vol,
            item_kind=new_kind,
            price=new_price,
            remaining_pct=new_pct,
            update_remaining_pct=True,
        )
        created_tx_id: int | None = None
        if vals.get("add_ledger"):
            amt = parse_price_pln(new_price) or 0.0
            vol_ml = parse_volume_ml(new_vol)
            tx = self.db.add_transaction(
                LedgerTransaction(
                    perfume_id=int(fresh.id),
                    perfume_name_snapshot=fresh.display_title,
                    tx_type="buy" if amt > 0 else "gift_in",
                    status="completed",
                    amount_pln=float(amt),
                    volume_ml=vol_ml,
                    tx_date=datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d"),
                    batch_code=batch_code,
                    tracking_note=f"Awans z {fresh.item_kind or 'odlewki'} {fresh.volume or ''}".strip(),
                )
            )
            if tx.id is not None:
                created_tx_id = int(tx.id)
        created_batch_id: int | None = None
        if batch_code and hasattr(self.db, "add_batch_record"):
            from src.db_batches_mixin import BatchRecord  # noqa: PLC0415

            existing_codes = {
                (b.batch_code or "").strip().casefold()
                for b in self.db.list_batch_records()
                if int(b.perfume_id) == int(fresh.id)
            }
            if batch_code.casefold() not in existing_codes:
                br = self.db.add_batch_record(
                    BatchRecord(
                        perfume_id=int(fresh.id),
                        batch_code=batch_code,
                        status="resting",
                        notes="Zakup pełnego flakonu po odlewce",
                    )
                )
                if br is not None and br.id is not None:
                    created_batch_id = int(br.id)
        created_note_id: int | None = None
        if vals.get("add_note"):
            n_obj = self.db.add_perfume_note(
                int(fresh.id),
                f"🧴 Awans z {fresh.item_kind or 'próbki'} ({fresh.volume or '?'}) na {new_kind} {new_vol}",
                entry_type="general",
            )
            if n_obj is not None and n_obj.id is not None:
                created_note_id = int(n_obj.id)
        deleted_wl_snaps = []
        if vals.get("remove_wishlist") and wl_match is not None and wl_match.id is not None:
            wl_snap = self.db.delete_perfume_with_snapshot(int(wl_match.id))
            if wl_snap is not None:
                deleted_wl_snaps.append(wl_snap)

        undo_entry: dict[str, object] = {
            "kind": "upgrade_bottle",
            "snapshot": snap_before,
            "prev_acc": prev_acc,
            "created_tx_id": created_tx_id,
            "created_batch_id": created_batch_id,
            "created_note_id": created_note_id,
            "deleted_wishlist_snapshots": deleted_wl_snaps,
        }
        self._push_undo(undo_entry)  # type: ignore[attr-defined]
        self._reload_all()
        wl_sfx = " · usunięto z Listy Życzeń" if deleted_wl_snaps else ""
        self.show_toast(
            f"🧴 Awansowano „{fresh.display_title}” na {new_kind} {new_vol}{wl_sfx}",
            duration_ms=6000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),  # type: ignore[attr-defined]
        )

    def _on_dispose_bottle(self, perfume: Perfume) -> bool:
        import copy  # noqa: PLC0415
        from datetime import UTC, datetime  # noqa: PLC0415

        from src.db_transactions_mixin import LedgerTransaction  # noqa: PLC0415
        from src.ledger_analytics import snapshot_bottle_ml_accumulators  # noqa: PLC0415
        from src.ui.perfume_actions import DisposeBottleDialog  # noqa: PLC0415

        if perfume.id is None or perfume.list_type != "owned":
            return False
        fresh = self.db.get_perfume(int(perfume.id))
        if fresh is None:
            return False
        dlg = DisposeBottleDialog(fresh, parent=self)  # type: ignore[arg-type]
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        vals = dlg.values()
        tx_type = str(vals["tx_type"] or "sell")
        amt = float(vals["amount_pln"] or 0.0)  # type: ignore[arg-type]
        vol_ml = vals["volume_ml"] if isinstance(vals["volume_ml"], float) else None
        note = str(vals["note"] or "")
        mode = str(vals["mode"] or "delete")
        tx = self.db.add_transaction(
            LedgerTransaction(
                perfume_id=int(fresh.id),
                perfume_name_snapshot=fresh.display_title,
                tx_type=tx_type,
                status="completed",
                amount_pln=amt,
                volume_ml=vol_ml,
                tx_date=datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d"),
                tracking_note=note or ("Sprzedaż flakonu" if tx_type == "sell" else "Oddany flakon"),
            )
        )
        created_tx_id = int(tx.id) if tx.id is not None else None
        if mode == "delete":
            snap = self.db.delete_perfume_with_snapshot(int(fresh.id))
            undo_entry: dict[str, object] = {
                "kind": "dispose_bottle",
                "mode": "delete",
                "snapshots": [snap] if snap is not None else [],
                "created_tx_id": created_tx_id,
            }
        else:
            snap_before = copy.deepcopy(fresh)
            prev_acc = snapshot_bottle_ml_accumulators(self.db, int(fresh.id))
            tags = [t for t in (fresh.user_tags or []) if t != "Do sprzedaży"]
            status_tag = "Sprzedany" if tx_type == "sell" else "Oddany"
            if status_tag not in tags:
                tags.append(status_tag)
            self.db.update_user_fields(
                int(fresh.id),
                remaining_pct=0,
                update_remaining_pct=True,
                user_tags=tags,
            )
            undo_entry = {
                "kind": "dispose_bottle",
                "mode": "zero",
                "snapshot": snap_before,
                "prev_acc": prev_acc,
                "created_tx_id": created_tx_id,
            }
        self._push_undo(undo_entry)  # type: ignore[attr-defined]
        self._reload_all()
        op_lbl = f"sprzedaż ({amt:.2f} zł)" if tx_type == "sell" else "oddanie"
        self.show_toast(
            f"💸 Zaksięgowano {op_lbl}: {fresh.display_title}",
            duration_ms=6000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),  # type: ignore[attr-defined]
        )
        return True

    def _on_open_decant_labels(
        self,
        *,
        initial_selected_ids: set[int] | None = None,
        start_from_reservations: bool = False,
        selected_reservation_ids: set[int] | None = None,
    ) -> None:
        from src.ui.decant_labels_dialog import DecantLabelsDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Kolekcja jest pusta — brak pozycji do etykiet")
            return
        dlg = DecantLabelsDialog(
            self._owned_cache,
            db=self.db,
            initial_selected_ids=initial_selected_ids,
            start_from_reservations=start_from_reservations,
            initial_reservation_ids=selected_reservation_ids,
            parent=self,  # type: ignore[arg-type]
        )
        dlg.exec()
