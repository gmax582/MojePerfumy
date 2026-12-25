"""Mixin SQLite obsługujący zapisane przepisy layeringu (layering_recipes / layering_recipe_items)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.db_schema import utc_now_iso


@dataclass
class LayeringRecipeItem:
    perfume_id: int
    layer_order: int = 0
    sprays: int = 2
    zone_label: str = ""


@dataclass
class LayeringRecipe:
    id: int | None = None
    profile_id: int = 1
    name: str = ""
    rating: float = 0.0
    measured_hours: float | None = None
    occasion_tag: str = ""
    notes: str = ""
    created_at: str = ""
    items: list[LayeringRecipeItem] = field(default_factory=list)


class LayeringDatabaseMixin:
    """Operacje CRUD dla tabel layering_recipes i layering_recipe_items."""

    if TYPE_CHECKING:
        _conn: sqlite3.Connection

        def _resolve_profile_id(self, profile_id: int | None = None) -> int: ...

    def create_layering_recipe(self, recipe: LayeringRecipe, *, profile_id: int | None = None) -> LayeringRecipe:
        import math  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        now = utc_now_iso()
        mh_raw = float(recipe.measured_hours) if recipe.measured_hours is not None else None
        mh = round(max(0.0, mh_raw), 1) if (mh_raw is not None and math.isfinite(mh_raw) and mh_raw > 0) else None
        r_raw = float(recipe.rating or 0.0)
        safe_rating = max(0.0, min(10.0, round(r_raw, 1))) if math.isfinite(r_raw) else 0.0
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO layering_recipes (profile_id, name, rating, measured_hours, occasion_tag, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    (recipe.name or "Nowy przepis").strip()[:80],
                    safe_rating,
                    mh,
                    (recipe.occasion_tag or "").strip()[:48],
                    (recipe.notes or "").strip()[:300],
                    now,
                ),
            )
            rid = int(cur.lastrowid)
            self._conn.executemany(
                "INSERT INTO layering_recipe_items (recipe_id, perfume_id, layer_order, sprays, zone_label) VALUES (?, ?, ?, ?, ?)",
                [(rid, int(it.perfume_id), int(it.layer_order), max(1, int(it.sprays)), (it.zone_label or "").strip()[:40]) for it in recipe.items],
            )
        return self.get_layering_recipe(rid, profile_id=pid)  # type: ignore[return-value]

    def _hydrate_recipe(self, row: sqlite3.Row) -> LayeringRecipe:
        rid = int(row["id"])
        items = [
            LayeringRecipeItem(
                perfume_id=int(ir["perfume_id"]),
                layer_order=int(ir["layer_order"]),
                sprays=int(ir["sprays"]),
                zone_label=str(ir["zone_label"] or ""),
            )
            for ir in self._conn.execute(
                "SELECT perfume_id, layer_order, sprays, zone_label FROM layering_recipe_items WHERE recipe_id = ? ORDER BY layer_order ASC, id ASC",
                (rid,),
            ).fetchall()
        ]
        return LayeringRecipe(
            id=rid,
            profile_id=int(row["profile_id"]),
            name=str(row["name"] or ""),
            rating=float(row["rating"] or 0.0),
            measured_hours=float(row["measured_hours"]) if row["measured_hours"] is not None else None,
            occasion_tag=str(row["occasion_tag"] or ""),
            notes=str(row["notes"] or ""),
            created_at=str(row["created_at"] or ""),
            items=items,
        )

    def get_layering_recipe(self, recipe_id: int, *, profile_id: int | None = None) -> LayeringRecipe | None:
        pid = self._resolve_profile_id(profile_id)
        row = self._conn.execute("SELECT * FROM layering_recipes WHERE id = ? AND profile_id = ?", (int(recipe_id), pid)).fetchone()
        return self._hydrate_recipe(row) if row is not None else None

    def list_layering_recipes(self, *, profile_id: int | None = None) -> list[LayeringRecipe]:
        pid = self._resolve_profile_id(profile_id)
        rows = self._conn.execute("SELECT * FROM layering_recipes WHERE profile_id = ? ORDER BY rating DESC, id DESC", (pid,)).fetchall()
        return [self._hydrate_recipe(r) for r in rows]

    def update_layering_recipe(
        self,
        recipe_id: int,
        recipe: LayeringRecipe,
        *,
        profile_id: int | None = None,
    ) -> LayeringRecipe | None:
        import math  # noqa: PLC0415

        pid = self._resolve_profile_id(profile_id)
        mh_raw = float(recipe.measured_hours) if recipe.measured_hours is not None else None
        mh = round(max(0.0, mh_raw), 1) if (mh_raw is not None and math.isfinite(mh_raw) and mh_raw > 0) else None
        r_raw = float(recipe.rating or 0.0)
        safe_rating = max(0.0, min(10.0, round(r_raw, 1))) if math.isfinite(r_raw) else 0.0
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE layering_recipes
                SET name = ?, rating = ?, measured_hours = ?, occasion_tag = ?, notes = ?
                WHERE id = ? AND profile_id = ?
                """,
                (
                    (recipe.name or "Przepis").strip()[:80],
                    safe_rating,
                    mh,
                    (recipe.occasion_tag or "").strip()[:48],
                    (recipe.notes or "").strip()[:300],
                    int(recipe_id),
                    pid,
                ),
            )
            if cur.rowcount <= 0:
                return None
            self._conn.execute("DELETE FROM layering_recipe_items WHERE recipe_id = ?", (int(recipe_id),))
            self._conn.executemany(
                "INSERT INTO layering_recipe_items (recipe_id, perfume_id, layer_order, sprays, zone_label) VALUES (?, ?, ?, ?, ?)",
                [
                    (int(recipe_id), int(it.perfume_id), int(it.layer_order), max(1, int(it.sprays)), (it.zone_label or "").strip()[:40])
                    for it in recipe.items
                ],
            )
        return self.get_layering_recipe(recipe_id, profile_id=pid)

    def delete_layering_recipe(self, recipe_id: int, *, profile_id: int | None = None) -> bool:
        pid = self._resolve_profile_id(profile_id)
        with self._conn:
            cur = self._conn.execute("DELETE FROM layering_recipes WHERE id = ? AND profile_id = ?", (int(recipe_id), pid))
            return cur.rowcount > 0
