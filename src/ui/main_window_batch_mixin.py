"""Mixin dla MainWindow obsługujący akcje zbiorcze (batch), kopiowanie i automatyczne sortowanie."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QInputDialog, QMessageBox

from src.deduplicator import PerfumeMatchIndex, candidate_names_for_perfume
from src.models import Perfume
from src.text_utils import pl_plural
from src.ui.profile_dialogs import prompt_pin_if_needed
from src.ui.widgets import show_plain_message

if TYPE_CHECKING:
    from src.database import PerfumeDatabase
    from src.models import UserProfile
    from src.ui.collection_tab import CollectionTab
    from src.ui.ranking_arena_tab import RankingArenaTab
    from src.ui.shop_tab import ShopTab
    from src.ui.theme import ThemePalette
    from src.ui.undo_controller import UndoController
    from src.ui.wishlist_tab import WishlistAndDedupeTab

_LIST_GENITIVE_LABELS_BATCH: dict[str, str] = {
    "owned": "Mojej Kolekcji",
    "wishlist": "Listy Życzeń",
    "shop": "Oferty sklepu",
}


class MainWindowBatchMixin:
    """Metody akcji zbiorczych (update/move/copy/delete), potwierdzania duplikatów i auto-sortowania list."""

    if TYPE_CHECKING:
        db: PerfumeDatabase
        _palette: ThemePalette
        _current_profile: UserProfile
        _owned_cache: list[Perfume]
        _wishlist_cache: list[Perfume]
        _shop_cache: list[Perfume]
        _active_shop_id: int | None
        _collection_tab: CollectionTab
        _wishlist_tab: WishlistAndDedupeTab
        _shop_tab: ShopTab
        _ranking_tab: RankingArenaTab
        _pages: Any
        _undo: UndoController
        _pre_sort_owned_order: list[int]
        _last_deleted_snapshot: Any

        def show_toast(self, message: str, duration_ms: int = 3200, action_label: str = "", on_action: Any = None) -> None: ...
        def _flush_detail_for(self, list_type: str) -> None: ...
        def _selected_perfumes_for(self, list_type: str) -> list[Perfume]: ...
        def _reload_list(self, list_type: str, *, keep_selected_id: int | None = None, preferred_shop_id: int | None = None) -> None: ...
        def _clear_undo_sort_state(self, list_type: str | None = None) -> None: ...
        def _push_undo(self, entry: dict) -> None: ...
        def _undo_last_action(self) -> None: ...
        def _discard_pending_edits_for_ids(self, ids: set[int]) -> None: ...
        def _switch_page(self, index: int) -> None: ...
        def _on_open_shopping_cart(self, *, initial_selected_ids: set[int] | None = None) -> None: ...
        def _start_enrich(self, perfumes: list[Perfume], **kwargs: Any) -> None: ...
        def _on_apply_arena_ranking(self, ordered_ids: list[int]) -> None: ...
        @staticmethod
        def _sort_perfumes_by_key(items: list[Perfume], key: str) -> list[Perfume]: ...

    def _on_batch_update(
        self,
        list_type: str,
        *,
        tier: str | None = None,
        user_rating: float | None = None,
        item_kind: str | None = None,
        volume: str | None = None,
        price: str | None = None,
        add_tag: str | None = None,
        remove_tag: str | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
    ) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        all_add = [t.strip() for t in ([*(add_tags or ()), *([add_tag] if add_tag else [])]) if t and t.strip()]
        all_rem = [t.strip() for t in ([*(remove_tags or ()), *([remove_tag] if remove_tag else [])]) if t and t.strip()]
        prev_fields: dict[int, dict[str, object]] = {}
        for p in selected:
            if p.id is None:
                continue
            snap: dict[str, object] = {}
            if tier is not None:
                snap["tier"] = p.tier
            if user_rating is not None:
                snap["user_rating"] = p.user_rating
            if item_kind is not None:
                snap["item_kind"] = p.item_kind
            if volume is not None:
                snap["volume"] = p.volume
            if price is not None:
                snap["price"] = p.price
            if all_add or all_rem:
                snap["user_tags"] = list(p.user_tags)
            if snap:
                prev_fields[int(p.id)] = snap
        undo_entry: dict[str, object] | None = None
        if prev_fields:
            undo_entry = {"kind": "bulk_fields", "list_type": list_type, "prev_fields": prev_fields}
            self._push_undo(undo_entry)
        static_updated = 0
        if any(x is not None for x in (tier, user_rating, item_kind, volume, price)):
            static_updated = self.db.bulk_update_user_fields(
                ids,
                tier=tier,
                user_rating=user_rating,
                item_kind=item_kind,
                volume=volume,
                price=price,
            )
        updated = static_updated
        if all_add or all_rem:
            rem_cf = {t.casefold() for t in all_rem}
            for p in selected:
                if p.id is None:
                    continue
                tags = [t.strip() for t in (p.user_tags or ()) if t.strip()]
                if rem_cf:
                    tags = [t for t in tags if t.casefold() not in rem_cf]
                existing_cf = {t.casefold() for t in tags}
                for at in all_add:
                    if at.casefold() not in existing_cf:
                        tags.append(at)
                        existing_cf.add(at.casefold())
                self.db.update_user_fields(int(p.id), user_tags=tags)
            updated = max(updated, len(ids))
        self._reload_list(list_type, keep_selected_ids=set(ids))
        self.show_toast(
            f"✓ Zaktualizowano {pl_plural(updated, 'zaznaczoną pozycję', 'zaznaczone pozycje', 'zaznaczonych pozycji')}",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _on_batch_set_remaining_pct(self, list_type: str, pct: int | None) -> None:
        from src.ledger_analytics import clear_bottle_ml_accumulators  # noqa: PLC0415

        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        prev_fields = {
            int(p.id): {"remaining_pct": p.remaining_pct}
            for p in selected
            if p.id is not None
        }
        prev_accs = {pid: clear_bottle_ml_accumulators(self.db, pid) for pid in ids}
        undo_entry: dict[str, object] = {
            "kind": "bulk_fields",
            "list_type": list_type,
            "prev_fields": prev_fields,
            "prev_accs": prev_accs,
        }
        self._push_undo(undo_entry)
        self.db.bulk_update_user_fields(ids, remaining_pct=pct, update_remaining_pct=True)
        self._reload_list(list_type, keep_selected_ids=set(ids))
        lbl = f"{pct}%" if pct is not None else "wyczyszczony"
        self.show_toast(
            f"💧 Ustawiono poziom flakonu ({lbl}) dla {len(ids)} pozycji",
            duration_ms=5000,
            action_label="↩ Cofnij",
            on_action=lambda e=undo_entry: self._undo_specific_entry(e),
        )

    def _on_batch_send_to_arena(self, list_type: str) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None][:4]
        if len(ids) < 2:
            self.show_toast("Zaznacz od 2 do 4 zapachów, aby wrzucić je na Arenę")
            return
        self._switch_page(6)
        self._ranking_tab.load_custom_group(ids)

    def _on_batch_send_to_cart(self, list_type: str) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = {int(p.id) for p in selected if p.id is not None}
        self._on_open_shopping_cart(initial_selected_ids=ids)

    def _on_batch_add_to_capsule(self, list_type: str) -> None:
        from src.db_capsules_mixin import CapsuleItem  # noqa: PLC0415

        self._flush_detail_for(list_type)
        selected = [p for p in self._selected_perfumes_for(list_type) if p.id is not None]
        if not selected:
            return
        caps = self.db.list_capsules()
        if not caps:
            self.show_toast("Utwórz najpierw kapsułę w „🧳 Garderoba Kapsułowa”")
            return
        labels = [f"{c.name} ({len(c.items)} poz.)" for c in caps]
        picked, ok = QInputDialog.getItem(
            self,  # type: ignore[arg-type]
            "Dodaj zaznaczone do Kapsuły",
            f"Wybierz kapsułę dla {len(selected)} zaznaczonych pozycji:",
            labels,
            0,
            False,
        )
        if not ok or picked not in labels:
            return
        cap = caps[labels.index(picked)]
        if cap.id is None:
            return
        existing_ids = {int(it.perfume_id) for it in cap.items}
        added = 0
        new_items = list(cap.items)
        for p in selected:
            if p.id is not None and int(p.id) not in existing_ids:
                new_items.append(CapsuleItem(perfume_id=int(p.id), role_label="Ręczny wybór"))
                existing_ids.add(int(p.id))
                added += 1
        if added > 0:
            self.db.replace_capsule_items(int(cap.id), new_items)
        self.show_toast(f"🧳 Dodano {added} nowych pozycji do kapsuły „{cap.name}”")

    def _on_batch_create_price_alerts(self, list_type: str) -> None:
        self._flush_detail_for(list_type)
        selected = [p for p in self._selected_perfumes_for(list_type) if p.id is not None]
        if not selected:
            return
        pct, ok = QInputDialog.getDouble(
            self,  # type: ignore[arg-type]
            "Utwórz alerty cenowe zbiorczo",
            f"Powiadamiaj przy spadku ceny co najmniej o (%) dla {len(selected)} pozycji:",
            10.0,
            1.0,
            80.0,
            1,
        )
        if not ok:
            return
        existing_by_pid = {int(r.perfume_id): r for r in self.db.list_price_alerts()}
        created = 0
        updated = 0
        for p in selected:
            if p.id is None:
                continue
            pid = int(p.id)
            prev = existing_by_pid.get(pid)
            if prev is not None:
                self.db.upsert_price_alert(
                    pid,
                    target_per_100ml=prev.target_per_100ml,
                    min_drop_pct=float(pct),
                    enabled=bool(prev.enabled),
                )
                updated += 1
            else:
                self.db.upsert_price_alert(pid, min_drop_pct=float(pct), enabled=True)
                created += 1
        parts: list[str] = []
        if created:
            parts.append(f"nowych: {created}")
        if updated:
            parts.append(f"zaktualizowanych: {updated}")
        detail = f" ({', '.join(parts)})" if parts else ""
        self.show_toast(f"🔔 Alerty cenowe −{pct:g}% zapisane{detail}")

    def _on_batch_refresh(self, list_type: str, *, only_source: str | None = None) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return
        if only_source == "perfumehub":
            self._start_enrich(selected, perfumehub_only=True)
        elif only_source in ("fragrantica", "parfumo"):
            self._start_enrich(selected, only_source=only_source)
        else:
            self._start_enrich(selected)

    @staticmethod
    def _match_perfume_in_index(idx: PerfumeMatchIndex, perfume: Perfume) -> tuple[str, int] | None:
        for cand in (*candidate_names_for_perfume(perfume), perfume.display_title):
            if cand:
                hit = idx.find_match(cand, mode="smart")
                if hit is not None:
                    return hit
        return None

    def _on_batch_move(self, list_type: str, *, target_override: str | None = None) -> None:
        target = target_override or ("owned" if list_type == "wishlist" else "wishlist")
        # Ze sklepu do Kolekcji lub na Listę Życzeń ZAWSZE kopiujemy (oryginały pozostają w ofercie sklepu)
        if list_type == "shop" and target in ("owned", "wishlist"):
            self._on_batch_copy_to_target("shop", target, None)
            return
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        self._clear_undo_sort_state(list_type)
        self._clear_undo_sort_state(target)
        prev_positions = [
            (int(p.id), p.list_type, p.shop_id, int(p.rank_position), p.remaining_pct)
            for p in selected
            if p.id is not None
        ]
        moved = self.db.bulk_move_to_list(ids, target)
        undo_entry: dict[str, object] | None = None
        if moved > 0 and prev_positions:
            undo_entry = {"kind": "move", "prev_positions": prev_positions, "target_list": target}
            self._push_undo(undo_entry)
        self._reload_list(list_type)
        if target != list_type:
            self._reload_list(target)
        dest_label = _LIST_GENITIVE_LABELS_BATCH.get(target, "Oferty sklepu")
        self.show_toast(
            f"✓ Przeniesiono {moved} pozycji do {dest_label}",
            duration_ms=4500,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _resolve_copy_target_meta(
        self,
        target_list: str,
        target_shop_id: int | None,
    ) -> tuple[int | None, str, list[Perfume]]:
        if target_list == "owned":
            return None, "Mojej Kolekcji", self._owned_cache
        if target_list == "wishlist":
            return None, "Listy Życzeń", self._wishlist_cache
        shop_obj = (
            self.db.get_shop(target_shop_id)
            if target_shop_id is not None
            else self.db.ensure_default_shop()
        )
        if shop_obj is None or shop_obj.id is None:
            return None, "Sklepu", []
        sid = int(shop_obj.id)
        existing = [p for p in self._shop_cache if p.shop_id == sid]
        return sid, f"sklepu „{shop_obj.name}”", existing

    def _confirm_batch_duplicates(
        self,
        all_ids: list[int],
        non_dup_ids: list[int],
        *,
        title: str,
        location_text: str,
    ) -> list[int] | None:
        dup_count = len(all_ids) - len(non_dup_ids)
        if dup_count <= 0:
            return all_ids
        if not non_dup_ids:
            reply = show_plain_message(
                self,  # type: ignore[arg-type]
                title,
                f"Wszystkie {len(all_ids)} zaznaczonych zapachów już istnieją ({location_text}).\n\n"
                "Skopiować mimo to?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            return all_ids if reply == QMessageBox.StandardButton.Yes else None
        reply = show_plain_message(
            self,  # type: ignore[arg-type]
            title,
            f"{location_text} ma już {dup_count} z {len(all_ids)} zaznaczonych zapachów.\n\n"
            f"Pominąć duplikaty i skopiować tylko {len(non_dup_ids)} nowych?",
            icon=QMessageBox.Icon.Question,
            buttons=(
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel
            ),
        )
        if reply == QMessageBox.StandardButton.Cancel:
            return None
        return non_dup_ids if reply == QMessageBox.StandardButton.Yes else all_ids

    def _on_batch_copy_to_target(
        self,
        list_type: str,
        target_list: str,
        target_shop_id: int | None = None,
        *,
        check_duplicates: bool = True,
    ) -> list[Perfume]:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return []
        resolved_sid, dest_label, existing_bucket = self._resolve_copy_target_meta(target_list, target_shop_id)
        if target_list == "shop" and resolved_sid is None:
            return []

        eligible = [
            p
            for p in selected
            if p.id is not None
            and not (p.list_type == target_list and (target_list != "shop" or p.shop_id == resolved_sid))
        ]
        if not eligible:
            return []

        copy_ids = [int(p.id) for p in eligible if p.id is not None]
        if check_duplicates and existing_bucket:
            idx = PerfumeMatchIndex(existing_bucket)
            non_dup_ids = [
                int(p.id)
                for p in eligible
                if p.id is not None and self._match_perfume_in_index(idx, p) is None
            ]
            chosen = self._confirm_batch_duplicates(
                copy_ids,
                non_dup_ids,
                title="Możliwe duplikaty w miejscu docelowym",
                location_text=f"W {dest_label}",
            )
            if chosen is None:
                return []
            copy_ids = chosen

        if not copy_ids:
            self.show_toast(f"Pominięto — wszystkie zaznaczone zapachy już znajdują się w {dest_label}")
            return []

        if target_list in ("owned", "wishlist"):
            self._clear_undo_sort_state(target_list)
        copied = self.db.bulk_copy_to_list(
            copy_ids,
            target_list,
            target_shop_id=resolved_sid if target_list == "shop" else None,
        )
        created_ids = [int(cp.id) for cp in copied if cp.id is not None]
        undo_entry: dict[str, object] | None = None
        if created_ids:
            undo_entry = {
                "kind": "bulk_copy",
                "created_ids": created_ids,
                "target_list": target_list,
                "shop_id": resolved_sid if target_list == "shop" else None,
            }
            self._push_undo(undo_entry)
        if target_list == "shop":
            self._reload_list("shop", preferred_shop_id=self._active_shop_id)
        else:
            self._reload_list(target_list)
            if target_list == "owned" and self._pages.currentIndex() == 5:
                self._shop_tab.apply_filter(emit_if_same_id=False)
        self.show_toast(
            f"📋 Skopiowano {pl_plural(len(copied), 'pozycję', 'pozycje', 'pozycji')} do {dest_label}",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )
        return copied

    def _on_batch_move_to_shop(self, target_shop_id: int) -> None:
        self._flush_detail_for("shop")
        selected = self._selected_perfumes_for("shop")
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        target_shop = self.db.get_shop(target_shop_id)
        if target_shop is None:
            return
        prev_positions = [
            (int(p.id), p.list_type, p.shop_id, int(p.rank_position), p.remaining_pct)
            for p in selected
            if p.id is not None
        ]
        moved = self.db.bulk_move_to_list(ids, "shop", target_shop_id=target_shop_id)
        undo_entry: dict[str, object] | None = None
        if moved > 0 and prev_positions:
            undo_entry = {"kind": "move", "prev_positions": prev_positions, "target_list": "shop"}
            self._push_undo(undo_entry)
        self._reload_list("shop")
        self.show_toast(
            f"🏪 Przeniesiono {pl_plural(moved, 'pozycję', 'pozycje', 'pozycji')} do sklepu „{target_shop.name}”",
            duration_ms=5000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _on_batch_copy_to_profile(self, list_type: str, target_profile_id: int, target_list: str) -> None:
        self._flush_detail_for(list_type)
        selected = self._selected_perfumes_for(list_type)
        if not selected:
            return
        target_prof = self.db.get_profile(target_profile_id)
        if target_prof is None or target_prof.id is None:
            return
        if not prompt_pin_if_needed(
            self.db,
            target_prof,
            title="Weryfikacja profilu docelowego",
            heading=f"Wpisz PIN profilu „{target_prof.name}”, aby skopiować tam {len(selected)} zapachów",
            action_label="Kopiuj",
            palette=self._palette,
            parent=self,  # type: ignore[arg-type]
        ):
            return

        chosen_shop_id: int | None = None
        chosen_shop_name: str | None = None
        if target_list == "shop" and any(p.list_type != "shop" for p in selected):
            target_shops = self.db.list_shops(profile_id=target_prof.id)
            if len(target_shops) == 1 and target_shops[0].id is not None:
                chosen_shop_id = int(target_shops[0].id)
                chosen_shop_name = target_shops[0].name
            elif len(target_shops) > 1:
                labels = [f"{s.name} ({s.item_count})" for s in target_shops]
                picked_lbl, ok = QInputDialog.getItem(
                    self,  # type: ignore[arg-type]
                    "Wybierz sklep docelowy",
                    f"Sklep w profilu „{target_prof.name}” dla kopiowanych pozycji:",
                    labels,
                    0,
                    False,
                )
                if not ok:
                    return
                if picked_lbl in labels:
                    picked_shop = target_shops[labels.index(picked_lbl)]
                    chosen_shop_id = int(picked_shop.id) if picked_shop.id is not None else None
                    chosen_shop_name = picked_shop.name

        target_existing = self.db.list_perfumes(target_list, profile_id=target_prof.id)
        non_dup_ids: list[int] = []
        all_ids: list[int] = []
        if target_list == "shop":
            by_shop: dict[str, list[Perfume]] = {}
            for tp in target_existing:
                by_shop.setdefault(tp.shop_name.strip().casefold(), []).append(tp)
            shop_idx_map = {k: PerfumeMatchIndex(v) for k, v in by_shop.items()}
            fallback_idx = (
                shop_idx_map.get((chosen_shop_name or "").strip().casefold(), PerfumeMatchIndex())
                if chosen_shop_name
                else PerfumeMatchIndex(target_existing)
            )
            for p in selected:
                if p.id is None:
                    continue
                all_ids.append(int(p.id))
                skey = p.shop_name.strip().casefold() if p.list_type == "shop" else ""
                matcher = shop_idx_map.get(skey, PerfumeMatchIndex()) if skey else fallback_idx
                if self._match_perfume_in_index(matcher, p) is None:
                    non_dup_ids.append(int(p.id))
        else:
            existing_idx = PerfumeMatchIndex(target_existing)
            for p in selected:
                if p.id is None:
                    continue
                all_ids.append(int(p.id))
                if self._match_perfume_in_index(existing_idx, p) is None:
                    non_dup_ids.append(int(p.id))

        chosen = self._confirm_batch_duplicates(
            all_ids,
            non_dup_ids,
            title="Możliwe duplikaty w docelowym profilu",
            location_text=f"Profil „{target_prof.name}”",
        )
        if chosen is None:
            return
        if not chosen:
            self.show_toast(f"Pominięto — wszystkie zaznaczone zapachy już istnieją w profilu {target_prof.name}")
            return

        copied = self.db.bulk_copy_perfumes_to_profile(
            chosen,
            int(target_prof.id),
            target_list_type=target_list,
            target_shop_id=chosen_shop_id,
            target_shop_name=chosen_shop_name,
            source_profile_id=self._current_profile.id,
        )
        uniform_shop = ""
        if target_list == "shop":
            if chosen_shop_name:
                uniform_shop = chosen_shop_name
            else:
                snames = {p.shop_name for p in selected if p.list_type == "shop" and p.shop_name}
                if len(snames) == 1:
                    uniform_shop = next(iter(snames))
        dest_lbl = (
            "Kolekcji"
            if target_list == "owned"
            else (
                "Listy Życzeń"
                if target_list == "wishlist"
                else (f"sklepu „{uniform_shop}”" if uniform_shop else "Sklepu")
            )
        )
        self.show_toast(f"📤 Skopiowano {pl_plural(len(copied), 'pozycję', 'pozycje', 'pozycji')} do {dest_lbl} profilu {target_prof.name}")

    def _on_batch_delete(self, list_type: str, *, confirm: bool = True) -> None:
        selected = self._selected_perfumes_for(list_type)
        ids = [int(p.id) for p in selected if p.id is not None]
        if not ids:
            return
        if confirm:
            from src.ui.perfume_actions import _cascade_delete_summary  # noqa: PLC0415

            agg: dict[str, int] = {}
            for pid in ids:
                for line in _cascade_delete_summary(self.db, pid):
                    parts = line.split(" ", 1)
                    if len(parts) == 2 and parts[0].isdigit():
                        agg[parts[1]] = agg.get(parts[1], 0) + int(parts[0])
            cascade_txt = ""
            if agg:
                cascade_txt = "\n\nZostaną również usunięte lub odpięte powiązane dane:\n• " + "\n• ".join(
                    f"{cnt} {lbl}" for lbl, cnt in agg.items()
                )
            reply = show_plain_message(
                self,  # type: ignore[arg-type]
                "Usuń zaznaczone perfumy",
                f"Czy na pewno usunąć {len(ids)} zaznaczonych pozycji?{cascade_txt}\n(Po usunięciu możesz je przywrócić przez „↩ Cofnij” lub Ctrl+Z.)",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._discard_pending_edits_for_ids(set(ids))

        if list_type in ("owned", "wishlist"):
            self._clear_undo_sort_state(list_type)
        snapshots = self.db.snapshot_perfumes_for_undo(ids)
        deleted = self.db.bulk_delete_perfumes(ids)
        undo_entry: dict[str, object] | None = None
        if snapshots and deleted > 0:
            self._last_deleted_snapshot = snapshots
            undo_entry = {"kind": "delete", "snapshots": snapshots, "list_type": list_type}
            self._push_undo(undo_entry)
        self._reload_list(list_type)
        self.show_toast(
            f"🗑 Usunięto {deleted} zaznaczonych pozycji",
            duration_ms=7000,
            action_label="↩ Cofnij" if undo_entry is not None else "",
            on_action=(lambda e=undo_entry: self._undo_specific_entry(e)) if undo_entry is not None else None,
        )

    def _apply_auto_sort(self, list_type: str, key: str) -> None:
        self._flush_detail_for(list_type)
        items = self._owned_cache if list_type == "owned" else self._wishlist_cache
        if not items:
            return
        if key == "arena":
            arena_map = (
                self._compute_unified_arena_stats_map()
                if hasattr(self, "_compute_unified_arena_stats_map")
                else {}
            )
            if list_type == "owned":
                ordered = [
                    int(p.id)
                    for p in sorted(
                        (x for x in self._owned_cache if x.id is not None and int(x.id) in arena_map),
                        key=lambda x: (
                            arena_map[int(x.id)].rank_index if arena_map[int(x.id)].rank_index > 0 else 10**9,
                            -arena_map[int(x.id)].conservative_rating,
                            x.rank_position,
                        ),
                    )
                    if p.id is not None
                ]
                if not ordered:
                    self.show_toast("Brak wyników Areny do posortowania")
                    return
                reply = show_plain_message(
                    self,  # type: ignore[arg-type]
                    "Posortować ranking?",
                    "Ta akcja zmieni aktualną kolejność w Twojej Kolekcji zgodnie z wynikami Areny Testów "
                    "(będziesz mógł ją cofnąć przyciskiem „Cofnij sortowanie”). Kontynuować?",
                    icon=QMessageBox.Icon.Question,
                    buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                self._on_apply_arena_ranking(ordered)
                return
            if not any(p.id is not None and int(p.id) in arena_map for p in items):
                self.show_toast("Brak wyników Areny Testów dla pozycji na Liście Życzeń")
                return

        if list_type == "shop":
            if self._active_shop_id is None or self._active_shop_id <= 0:
                return
            shop_id: int | None = int(self._active_shop_id)
            items = [p for p in self._shop_cache if p.shop_id == shop_id]
        else:
            shop_id = None
            items = self._owned_cache if list_type == "owned" else self._wishlist_cache
        if len(items) < 2:
            return
        if key == "arena":
            arena_map = (
                self._compute_unified_arena_stats_map()
                if hasattr(self, "_compute_unified_arena_stats_map")
                else {}
            )
            if not any(p.id is not None and int(p.id) in arena_map for p in items):
                lbl_l = "Kolekcji" if list_type == "owned" else ("Listy Życzeń" if list_type == "wishlist" else "ofercie sklepu")
                self.show_toast(f"Brak wyników Areny Testów dla pozycji w {lbl_l}")
                return

        if list_type in ("owned", "wishlist", "shop"):
            if list_type == "owned":
                title = "Posortować ranking?"
                body = (
                    "Ta akcja zmieni aktualną kolejność klocków w Twoim rankingu "
                    "(będziesz mógł ją cofnąć przyciskiem „Cofnij sortowanie”). Kontynuować?"
                )
            elif list_type == "wishlist":
                title = "Posortować Listę Życzeń?"
                body = (
                    "Ta akcja zmieni aktualną kolejność priorytetów na Twojej Liście Życzeń "
                    "(będziesz mógł ją cofnąć przyciskiem „Cofnij sortowanie”). Kontynuować?"
                )
            else:
                shop_obj = self._active_shop_obj() if hasattr(self, "_active_shop_obj") else None
                shop_lbl = f"„{shop_obj.name}”" if shop_obj is not None else "wybranym sklepie"
                title = "Posortować ofertę sklepu?"
                body = (
                    f"Ta akcja zmieni zapisaną kolejność ofert w sklepie {shop_lbl} "
                    "(będziesz mógł ją cofnąć przyciskiem „Cofnij sortowanie”). Kontynuować?"
                )
            reply = show_plain_message(
                self,  # type: ignore[arg-type]
                title,
                body,
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        prev_order = [int(p.id) for p in items if p.id is not None]
        if list_type == "owned":
            self._pre_sort_owned_order = prev_order
        elif list_type == "wishlist":
            self._undo.pre_sort_wishlist_order = prev_order
        else:
            self._undo.pre_sort_shop_order = prev_order
            self._undo.pre_sort_shop_id = shop_id
        if key == "arena":
            from src.ui.filter_options import sort_perfumes_by_key  # noqa: PLC0415

            arena_map = (
                self._compute_unified_arena_stats_map()
                if hasattr(self, "_compute_unified_arena_stats_map")
                else {}
            )
            sorted_list = sort_perfumes_by_key(items, key, arena_stats_by_id=arena_map)
        elif key == "taste_match":
            import math  # noqa: PLC0415

            from src.profile_compare import (  # noqa: PLC0415
                build_collection_accord_vector,
                build_collection_note_vector,
                score_candidate_recommendation,
            )
            from src.ui.filter_options import sort_perfumes_by_key  # noqa: PLC0415

            owned = self._owned_cache
            my_acc, _ = build_collection_accord_vector(owned, weighted_by_preference=True)
            my_notes, _ = build_collection_note_vector(owned, weighted_by_preference=True)
            my_acc_norm = math.sqrt(sum(v * v for v in my_acc.values())) if my_acc else 0.0
            max_acc = max(my_acc.values()) if my_acc else 1.0
            max_note = max(my_notes.values()) if my_notes else 1.0
            scores_by_id = {
                int(p.id): float(
                    score_candidate_recommendation(
                        p,
                        my_acc,
                        my_notes,
                        my_acc_norm=my_acc_norm,
                        max_my_acc=max_acc,
                        max_my_note=max_note,
                    )[0]
                )
                for p in items
                if p.id is not None
            }
            sorted_list = sort_perfumes_by_key(items, "taste_match", taste_scores_by_id=scores_by_id)
        else:
            sorted_list = self._sort_perfumes_by_key(items, key)

        if list_type == "shop" and shop_id is not None:
            self.db.reorder_perfumes([int(p.id) for p in sorted_list if p.id is not None], list_type="shop", shop_id=shop_id)
        else:
            self.db.reorder_perfumes([int(p.id) for p in sorted_list if p.id is not None], list_type=list_type)
        self._push_undo(
            {
                "kind": "reorder",
                "list_type": list_type,
                "shop_id": shop_id,
                "prev_order": list(prev_order),
                "is_auto_sort": True,
            }
        )
        self._reload_list(list_type, preferred_shop_id=shop_id if list_type == "shop" else None)
        if list_type == "owned":
            self._collection_tab.set_undo_sort_visible(True)
            self.show_toast("✓ Zaktualizowano kolejność rankingu (kliknij „↩ Cofnij sortowanie”, aby wrócić)")
        elif list_type == "wishlist":
            self._wishlist_tab.set_undo_sort_visible(True)
            self.show_toast("✓ Zaktualizowano kolejność Listy Życzeń (kliknij „↩ Cofnij sortowanie”, aby wrócić)")
        else:
            self._shop_tab.set_undo_sort_visible(True)
            self.show_toast("✓ Zaktualizowano kolejność oferty sklepu (kliknij „↩ Cofnij sortowanie”, aby wrócić)")

    def _undo_list_auto_sort(self, list_type: str) -> None:
        if list_type == "owned":
            prev_order = self._pre_sort_owned_order
            shop_id: int | None = None
        elif list_type == "wishlist":
            prev_order = self._undo.pre_sort_wishlist_order
            shop_id = None
        else:
            prev_order = self._undo.pre_sort_shop_order
            shop_id = self._undo.pre_sort_shop_id
        if not prev_order:
            return
        self._clear_undo_sort_state(list_type)
        self._undo.pop_matching_auto_sort(list_type, shop_id=shop_id)
        if list_type == "shop" and shop_id is not None:
            items = [p for p in self._shop_cache if p.shop_id == shop_id]
            safe_order = self._undo.build_safe_order(prev_order, items)
            self.db.reorder_perfumes(safe_order, list_type="shop", shop_id=shop_id)
            self._reload_list("shop", preferred_shop_id=shop_id)
            self.show_toast("↩ Przywrócono poprzednią kolejność oferty sklepu")
            return
        items = self._owned_cache if list_type == "owned" else self._wishlist_cache
        safe_order = self._undo.build_safe_order(prev_order, items)
        self.db.reorder_perfumes(safe_order, list_type=list_type)
        self._reload_list(list_type)
        msg = (
            "↩ Przywrócono poprzednią kolejność rankingu"
            if list_type == "owned"
            else "↩ Przywrócono poprzednią kolejność Listy Życzeń"
        )
        self.show_toast(msg)

    def _on_auto_sort_key(self, key: str) -> None:
        self._apply_auto_sort("owned", key)

    def _undo_auto_sort(self) -> None:
        self._undo_list_auto_sort("owned")

    def _on_wishlist_auto_sort_key(self, key: str) -> None:
        self._apply_auto_sort("wishlist", key)

    def _undo_wishlist_auto_sort(self) -> None:
        self._undo_list_auto_sort("wishlist")

    def _on_shop_auto_sort_key(self, key: str) -> None:
        self._apply_auto_sort("shop", key)

    def _undo_shop_auto_sort(self) -> None:
        self._undo_list_auto_sort("shop")
