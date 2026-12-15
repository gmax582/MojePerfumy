"""Mixin kontrolera funkcji dodatkowych dla MainWindow (SOTD, Porównywarka, Dziennik, Przypomnienia, Ctrl+K, Backup)."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any, Protocol

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from src.models import Perfume
from src.ui.widgets import show_plain_message

if TYPE_CHECKING:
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
    def show_toast(self, message: str, duration_ms: int = 2800) -> None: ...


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
        def show_toast(self, message: str, duration_ms: int = 2800) -> None: ...

    def _open_sotd_dialog(self) -> None:
        from src.ranking_engine import compute_rankings  # noqa: PLC0415
        from src.ui.sotd_dialog import SotdDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Dodaj najpierw perfumy do Kolekcji, aby skorzystać z Doradcy Dnia")
            return
        sessions = self.db.list_ranking_sessions(status="completed")
        stats, _ = compute_rankings(self._owned_cache, sessions, compute_last_delta=False)
        stats_by_id = {st.perfume_id: st for st in stats}
        dlg = SotdDialog(
            self.db,
            self._owned_cache,
            arena_stats_by_id=stats_by_id,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if dlg.layering_perfume is not None:
                self._on_open_layering(dlg.layering_perfume)
                return
            target_id = dlg.selected_worn_id or dlg.jump_to_perfume_id
            if target_id is not None:
                self._switch_page(0)
                if not self._collection_list.select_by_id(target_id):
                    self._collection_tab.clear_all_filters(emit_if_same_id=False)
                    self._collection_list.select_by_id(target_id)
                self._detail_panel.notes_timeline.reload()
                self._stats_tab.mark_dirty()
            if dlg.selected_worn_id is not None:
                p = self.db.get_perfume(dlg.selected_worn_id)
                name = p.display_title if p else f"ID {dlg.selected_worn_id}"
                self.show_toast(f"🧴 Zapisano start aplikacji dla: {name}", duration_ms=3400)

    def _on_batch_compare(self, list_type: str) -> None:
        selected = self._selected_perfumes_for(list_type)[:4]
        if len(selected) < 2:
            self.show_toast("Zaznacz od 2 do 4 perfum, aby je porównać")
            return
        self._open_compare_dialog(selected)

    def _on_compare_pair_requested(self, candidate: Perfume, owned: Perfume) -> None:
        self._open_compare_dialog([candidate, owned])

    def _open_compare_dialog(self, perfumes: list[Perfume]) -> None:
        from src.ranking_engine import compute_rankings  # noqa: PLC0415
        from src.ui.compare_perfumes_dialog import ComparePerfumesDialog  # noqa: PLC0415

        sessions = self.db.list_ranking_sessions(status="completed")
        if sessions:
            cached_all = [*self._owned_cache, *self._wishlist_cache, *self._shop_cache]
            stats, _ = compute_rankings(cached_all, sessions, compute_last_delta=False)
            stats_by_id = {st.perfume_id: st for st in stats}
        else:
            stats_by_id = {}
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
        self.db.add_perfume_note(int(perfume.id), "Aplikacja zapachu", entry_type="start")
        for panel in self._all_detail_panels():
            if panel.current_perfume_id() == perfume.id:
                panel.notes_timeline.reload()
        self._stats_tab.mark_dirty()
        self.show_toast(f"🧴 Zapisano start aplikacji dla: {perfume.display_title}")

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
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.send_to_arena_ids:
            self._switch_page(6)
            self._ranking_tab.load_custom_group(dlg.send_to_arena_ids)
        if dlg.changed:
            for panel in self._all_detail_panels():
                if panel.current_perfume_id() == perfume.id:
                    panel.notes_timeline.reload()
            self._stats_tab.mark_dirty()

    def _on_send_perfume_to_arena(self, perfume: Perfume) -> None:
        if perfume.id is None:
            return
        self._switch_page(6)
        self._ranking_tab.pin_perfume_and_generate(int(perfume.id))
        self.show_toast(f"⚔️ Przypięto „{perfume.display_title}” w Arenie Testów")

    def _jump_to_perfume_by_id(self, perfume_id: int) -> None:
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
        dlg = QuickJumpDialog(all_perfumes, parent=self)  # type: ignore[arg-type]
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.selected_action is None:
            return
        kind, payload = dlg.selected_action
        if kind == "cmd":
            if payload == "cmd:sotd":
                self._open_sotd_dialog()
            elif payload == "cmd:arena_new":
                self._switch_page(6)
                self._ranking_tab.generate_next_group()
            elif payload == "cmd:cart":
                self._on_open_shopping_cart()
            elif payload == "cmd:declutter":
                self._on_open_declutter()
            elif payload == "cmd:wear_log":
                self._stats_tab.show_wear_log_subtab()
                self._switch_page(4)
            elif payload == "cmd:shops":
                self._switch_page(5)
            elif payload == "cmd:stats":
                self._switch_page(4)
            elif payload == "cmd:export":
                self._switch_page(3)
            elif payload == "cmd:theme":
                self._toggle_theme()
        elif kind == "wear_today" and isinstance(payload, Perfume) and payload.id is not None:
            self._on_quick_log_application(payload)
        elif kind == "perfume" and isinstance(payload, Perfume) and payload.id is not None:
            self._jump_to_perfume_by_id(int(payload.id))

    def _schedule_reminder(self, minutes: int, message: str) -> None:
        if self._reminder_timer is None:
            self._reminder_timer = QTimer(self)  # type: ignore[arg-type]
            self._reminder_timer.setSingleShot(True)
            self._reminder_timer.timeout.connect(self._on_reminder_fired)
        if minutes <= 0:
            self._reminder_timer.stop()
            self._reminder_message = ""
            self.show_toast("✕ Anulowano aktywne przypomnienie")
            return
        self._reminder_message = message or "⏰ Czas sprawdzić projekcję i dopisać obserwację!"
        self._reminder_timer.start(int(minutes) * 60_000)
        lbl = f"{minutes // 60}h" if minutes >= 60 and minutes % 60 == 0 else f"{minutes} min"
        self.show_toast(f"⏰ Ustawiono przypomnienie za {lbl}", duration_ms=3200)

    def _on_reminder_fired(self) -> None:
        msg = self._reminder_message or "⏰ Czas sprawdzić projekcję zapachu!"
        self._reminder_message = ""
        QApplication.alert(self)  # type: ignore[arg-type]
        self.show_toast(msg, duration_ms=6500)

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
        self.show_toast(f"✓ Zapisano pełną kopię bazy do {saved.name}", duration_ms=3800)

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

        self._prepare_for_profile_change()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            safety_bak = self.db.restore_database(src_path)
        except (OSError, ValueError, sqlite3.Error) as exc:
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

    def _on_open_shopping_cart(self, *, initial_selected_ids: set[int] | None = None) -> None:
        import json  # noqa: PLC0415

        from src.ui.shopping_cart_dialog import ShoppingCartDialog  # noqa: PLC0415

        candidates = [*self._wishlist_cache, *self._shop_cache]
        if not candidates:
            self.show_toast("Dodaj najpierw pozycje do Listy Życzeń lub Sklepów")
            return

        saved_ids: set[int] = set()
        saved_budget = 250.0
        saved_prio = "value"
        raw_state = self.db.get_setting(self._cart_state_setting_key(), "")
        if raw_state:
            try:
                st = json.loads(raw_state)
                if isinstance(st, dict):
                    saved_ids = {int(x) for x in (st.get("selected_ids") or []) if isinstance(x, int)}
                    saved_budget = float(st.get("budget_pln", 250.0) or 250.0)
                    saved_prio = str(st.get("priority", "value") or "value")
            except (json.JSONDecodeError, TypeError, ValueError):
                pass
        merged_ids = saved_ids | set(initial_selected_ids or ())

        dlg = ShoppingCartDialog(
            candidates,
            initial_selected_ids=merged_ids,
            initial_budget_pln=saved_budget,
            initial_priority=saved_prio,
            owned_perfumes=self._owned_cache,
            all_shop_perfumes=self._shop_cache,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        if accepted and dlg.purchased_perfumes:
            bought_ids: set[int] = set()
            moved = 0
            for p in dlg.purchased_perfumes:
                if p.id is None:
                    continue
                bought_ids.add(int(p.id))
                if p.list_type == "wishlist":
                    self.db.move_to_list(p.id, "owned")
                    moved += 1
                else:
                    self.db.copy_perfume_to_list(p.id, "owned")
                    moved += 1
            remaining_ids = [pid for pid in dlg.selected_ids() if pid not in bought_ids]
            self.db.set_setting(
                self._cart_state_setting_key(),
                json.dumps(
                    {
                        "selected_ids": remaining_ids,
                        "budget_pln": dlg.current_budget(),
                        "priority": dlg.current_priority(),
                    }
                ),
            )
            if moved:
                self._reload_all()  # type: ignore[attr-defined]
                self.show_toast(f"✓ Przeniesiono {moved} kupionych pozycji do Kolekcji", duration_ms=4000)
        else:
            # Zapisz stan koszyka również przy zwykłym zamknięciu okna
            self.db.set_setting(
                self._cart_state_setting_key(),
                json.dumps(
                    {
                        "selected_ids": dlg.selected_ids(),
                        "budget_pln": dlg.current_budget(),
                        "priority": dlg.current_priority(),
                    }
                ),
            )

    def _on_open_layering(self, base_perfume: Perfume) -> None:
        from src.ui.layering_dialog import LayeringDialog  # noqa: PLC0415

        if len(self._owned_cache) < 2:
            self.show_toast("Dodaj co najmniej 2 zapachy do Kolekcji, aby dobrać parę do layeringu")
            return
        wear = self.db.get_wear_analytics()
        dlg = LayeringDialog(
            base_perfume,
            self._owned_cache,
            measured_longevity_hours=wear.avg_longevity_hours,
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.logged_pair is not None:
            p1, p2 = dlg.logged_pair
            if p1.id is not None:
                self.db.add_perfume_note(p1.id, f"Layering z: {p2.display_title}", entry_type="start")
            if p2.id is not None:
                self.db.add_perfume_note(p2.id, f"Layering z: {p1.display_title}", entry_type="start")
            self._on_arena_notes_changed()  # type: ignore[attr-defined]
            self.show_toast(f"🧴 Zalogowano layering: {p1.display_title} + {p2.display_title}", duration_ms=4200)

    def _on_open_declutter(self) -> None:
        from src.ranking_engine import compute_rankings  # noqa: PLC0415
        from src.ui.declutter_dialog import DeclutterDialog  # noqa: PLC0415

        if not self._owned_cache:
            self.show_toast("Twoja kolekcja jest pusta")
            return
        wear = self.db.get_wear_analytics()
        stats, _ov = compute_rankings(
            list(self._owned_cache),
            self.db.list_ranking_sessions(),
            compute_last_delta=False,
        )
        arena_by_id = {st.perfume_id: st for st in stats}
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

        dlg = DeclutterDialog(
            self._owned_cache,
            last_worn_at=wear.last_worn_at,
            arena_stats_by_id=arena_by_id,
            on_toggle_sell_tag=_toggle_sell_tag,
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

    def _load_saved_smart_views(self) -> None:
        import json  # noqa: PLC0415

        raw = self.db.get_setting(self._smart_views_setting_key(), "")
        views: list[dict[str, str]] = []
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    views = [v for v in parsed if isinstance(v, dict) and v.get("name")]
            except (json.JSONDecodeError, TypeError):
                views = []
        self._collection_tab.set_saved_views(views)

    def _on_smart_views_changed(self, views: list[dict[str, str]]) -> None:
        import json  # noqa: PLC0415

        self.db.set_setting(self._smart_views_setting_key(), json.dumps(views, ensure_ascii=False))
        self.show_toast("✓ Zapisano szybkie widoki kolekcji")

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
                if (now_dt.date() - dt.date()).days <= 30:
                    recent.add(int(pid))
        return recent
