"""Testy masowego importera ofert z listingu PerfumeHub.pl (pełne flakony >= 50 ml)."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.database import PerfumeDatabase
from src.enrichment.perfumehub import PerfumeHubVariant
from src.models import Perfume, Shop
from src.perfumehub_importer import (
    PerfumeHubListingFilter,
    build_perfume_from_ph_offer,
    clean_perfumehub_product_title,
    extract_next_page_url,
    filter_full_bottle_variants,
    is_valid_perfumehub_listing_url,
    scan_perfumehub_listing,
)
from src.ui.main_window import MainWindow
from src.ui.main_window_sync_mixin import MainWindowSyncMixin
from src.ui.perfumehub_import_dialog import PerfumeHubImportDialog
from src.ui.shop_dialogs import NEW_SHOP_SENTINEL
from src.ui.shop_tab import ShopTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


@dataclass
class _FakeResp:
    ok: bool = True
    text: str = ""
    status_code: int = 200
    blocked_reason: str = ""
    cancelled: bool = False


class _FakeHttp:
    def __init__(self, pages: dict[str, _FakeResp]) -> None:
        self._pages = pages
        self.calls: list[str] = []

    def get(self, url: str, **_kwargs: object) -> _FakeResp:
        self.calls.append(url)
        return self._pages.get(url, _FakeResp(ok=False, status_code=404))

    def close(self) -> None:
        return


def _product_html(name: str, brand: str, tiles: list[tuple[str, str, str]]) -> str:
    tiles_html = "".join(
        f'<a class="variant-tile" href="{href}"><span class="variant-tile-title">{title}</span> od {price} zł</a>'
        for title, price, href in tiles
    )
    return (
        "<html><head>"
        '<script type="application/ld+json">'
        f'{{"@type":"Product","name":"{name}","brand":{{"@type":"Brand","name":"{brand}"}},'
        '"offers":{"@type":"AggregateOffer","priceCurrency":"PLN","lowPrice":"100","offerCount":2}}'
        "</script></head><body>"
        f"{tiles_html}"
        "</body></html>"
    )


def test_url_validation_and_pagination() -> None:
    url = "https://perfumehub.pl/marki/al-haramain?genders%5B%5D=male&genders%5B%5D=unisex"
    assert is_valid_perfumehub_listing_url(url) is True
    assert is_valid_perfumehub_listing_url("https://perfumehub.pl/") is False
    assert is_valid_perfumehub_listing_url("https://example.com/marki/al-haramain") is False

    html_rel = '<a rel="next" href="/marki/al-haramain?genders%5B%5D=male&amp;page=2">Dalej</a>'
    assert extract_next_page_url(html_rel, url) == "https://perfumehub.pl/marki/al-haramain?genders%5B%5D=male&page=2"

    html_pag = '<ul class="pagination"><li><a href="/marki/al-haramain?page=2">2</a></li></ul>'
    assert extract_next_page_url(html_pag, "https://perfumehub.pl/marki/al-haramain") == (
        "https://perfumehub.pl/marki/al-haramain?page=2"
    )


def test_clean_title_and_variant_filters() -> None:
    disp, conc, gender = clean_perfumehub_product_title(
        "Al Haramain Al Haramain Amber olejek perfumowany unisex 12 ml",
        brand="Al Haramain",
    )
    assert disp == "Al Haramain Amber"
    assert conc == "Olejek"
    assert gender == "Unisex"

    disp2, conc2, gender2 = clean_perfumehub_product_title(
        "Al Haramain Artisan De Haramain ekstrakt perfum dla mężczyzn 100 ml",
        brand="Al Haramain",
    )
    assert disp2 == "Al Haramain Artisan De Haramain"
    assert conc2 == "Extrait"
    assert gender2 == "Dla mężczyzn"

    variants = [
        PerfumeHubVariant(label="12 ml", volume_ml=12.0, price_pln=49.5, per_100ml=412.5, kind="flakon"),
        PerfumeHubVariant(label="5 ml odlewka", volume_ml=5.0, price_pln=25.0, per_100ml=500.0, kind="odlewka"),
        PerfumeHubVariant(label="60 ml uszk.", volume_ml=60.0, price_pln=180.0, per_100ml=300.0, kind="flakon"),
        PerfumeHubVariant(label="100 ml tester", volume_ml=100.0, price_pln=160.0, per_100ml=160.0, kind="tester"),
        PerfumeHubVariant(label="100 ml", volume_ml=100.0, price_pln=200.0, per_100ml=200.0, kind="flakon"),
        PerfumeHubVariant(label="50 ml", volume_ml=50.0, price_pln=120.0, per_100ml=240.0, kind="flakon"),
        PerfumeHubVariant(label="100 ml zestaw", volume_ml=100.0, price_pln=190.0, per_100ml=190.0, kind="zestaw"),
    ]
    strict = filter_full_bottle_variants(variants, PerfumeHubListingFilter(min_bottle_ml=50.0))
    assert [v.label for v in strict] == ["100 ml", "50 ml"]

    with_extras = filter_full_bottle_variants(
        variants,
        PerfumeHubListingFilter(min_bottle_ml=50.0, include_testers=True, include_damaged=True, include_sets=True),
    )
    assert len(with_extras) == 5
    assert all(v.kind != "odlewka" and v.volume_ml >= 50.0 for v in with_extras)


def test_scan_perfumehub_listing_pagination_and_model_mapping() -> None:
    u_start = "https://perfumehub.pl/marki/al-haramain?genders%5B%5D=male&genders%5B%5D=unisex"
    u_p2 = "https://perfumehub.pl/marki/al-haramain?genders%5B%5D=male&genders%5B%5D=unisex&page=2"
    u_ok = "https://perfumehub.pl/al-haramain-artisan-de-haramain-ekstrakt-perfum-unisex"
    u_oil = "https://perfumehub.pl/al-haramain-amber-olejek-perfumowany-unisex"
    u_dmg = "https://perfumehub.pl/al-haramain-amber-oud-exclusif-sport-ekstrakt-perfum-unisex"
    u_empty = "https://perfumehub.pl/al-haramain-brak-ofert-woda-perfumowana-unisex"

    listing_1 = (
        f'<div class="list-item"><a class="title" href="{u_ok}">artisan de haramain</a></div>'
        f'<div class="list-item"><a class="title" href="{u_oil}">amber</a></div>'
        f'<a rel="next" href="{u_p2}">Dalej</a>'
    )
    listing_2 = (
        f'<div class="list-item"><a class="title" href="{u_dmg}">amber oud exclusif sport</a></div>'
        f'<div class="list-item"><a class="title" href="{u_empty}">brak ofert</a></div>'
    )

    http = _FakeHttp(
        {
            u_start: _FakeResp(text=listing_1),
            u_p2: _FakeResp(text=listing_2),
            u_ok: _FakeResp(
                text=_product_html(
                    "Al Haramain Artisan De Haramain ekstrakt perfum unisex 100 ml",
                    "Al Haramain",
                    [("100 ml", "179,50", "/p1-100"), ("10 ml odlewka", "35,00", "/p1-10")],
                )
            ),
            u_oil: _FakeResp(
                text=_product_html(
                    "Al Haramain Amber olejek perfumowany unisex 12 ml",
                    "Al Haramain",
                    [("12 ml", "49,50", "/p2-12")],
                )
            ),
            u_dmg: _FakeResp(
                text=_product_html(
                    "Al Haramain Amber Oud Exclusif Sport ekstrakt perfum unisex 60 ml uszkodzony",
                    "Al Haramain",
                    [("60 ml uszk.", "187,45", "/p3-60")],
                )
            ),
            u_empty: _FakeResp(text="<html><body>Brak ofert</body></html>"),
        }
    )

    summary = scan_perfumehub_listing(u_start, PerfumeHubListingFilter(min_bottle_ml=50.0), http=http)  # type: ignore[arg-type]
    assert summary.listing_count == 4
    assert summary.scanned_total == 4
    assert summary.skipped_size_or_kind == 2
    assert summary.skipped_no_offers == 1
    assert len(summary.matched) == 1

    perfume = build_perfume_from_ph_offer(summary.matched[0], list_type="shop")
    assert perfume.name == "Al Haramain Artisan De Haramain"
    assert perfume.brand == "Al Haramain"
    assert perfume.concentration == "Extrait"
    assert perfume.gender == "Unisex"
    assert perfume.item_kind == "Flakon"
    assert perfume.volume == "100 ml"
    assert perfume.price == "179,50 zł"
    assert perfume.enrichment_status == "pending"
    assert perfume.enrichment_sources == ["PerfumeHub"]
    assert perfume.metrics.perfumehub_price_pln == pytest.approx(179.5)
    assert perfume.metrics.perfumehub_volume_ml == pytest.approx(100.0)


def test_scan_perfumehub_listing_handles_block_gracefully() -> None:
    u_start = "https://perfumehub.pl/marki/test"
    u_ok = "https://perfumehub.pl/test-ok-woda-perfumowana-unisex"
    u_blk = "https://perfumehub.pl/test-blk-woda-perfumowana-unisex"
    listing = (
        f'<div class="list-item"><a class="title" href="{u_ok}">ok</a></div>'
        f'<div class="list-item"><a class="title" href="{u_blk}">blk</a></div>'
    )
    http = _FakeHttp(
        {
            u_start: _FakeResp(text=listing),
            u_ok: _FakeResp(
                text=_product_html("Test Ok woda perfumowana unisex 100 ml", "Test", [("100 ml", "150", "/t1")])
            ),
            u_blk: _FakeResp(ok=False, status_code=429, blocked_reason="HTTP 429"),
        }
    )
    summary = scan_perfumehub_listing(u_start, http=http)  # type: ignore[arg-type]
    assert len(summary.matched) == 1
    assert "429" in summary.warning


def test_perfumehub_import_dialog_and_shop_tab_signal() -> None:
    _app()
    shop = Shop(id=1, name="PerfumeHub")
    existing = Perfume(id=10, name="Al Haramain Existing", list_type="shop", shop_id=1)

    u_existing = "https://perfumehub.pl/al-haramain-existing-woda-perfumowana-unisex"
    u_new = "https://perfumehub.pl/al-haramain-new-woda-perfumowana-unisex"
    http = _FakeHttp(
        {
            "https://perfumehub.pl/marki/al-haramain": _FakeResp(
                text=(
                    f'<div class="list-item"><a class="title" href="{u_existing}">existing</a></div>'
                    f'<div class="list-item"><a class="title" href="{u_new}">new</a></div>'
                )
            ),
            u_existing: _FakeResp(
                text=_product_html("Al Haramain Existing woda perfumowana unisex 100 ml", "Al Haramain", [("100 ml", "200", "/e")])
            ),
            u_new: _FakeResp(
                text=_product_html("Al Haramain New woda perfumowana unisex 100 ml", "Al Haramain", [("100 ml", "150", "/n")])
            ),
        }
    )
    summary = scan_perfumehub_listing("https://perfumehub.pl/marki/al-haramain", http=http)  # type: ignore[arg-type]
    assert len(summary.matched) == 2

    dlg = PerfumeHubImportDialog([shop], active_shop_id=1, all_shop_perfumes=[existing])
    try:
        for off in summary.matched:
            dlg._on_match_found(off)
        # Duplikat w sklepie jest domyślnie odznaczony, nowy zaznaczony
        assert dlg._table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert dlg._table.item(1, 0).checkState() == Qt.CheckState.Checked
        assert dlg._btn_save.isEnabled() is True

        # Wybór nowego sklepu
        idx_new = dlg._shop_combo.findData(NEW_SHOP_SENTINEL)
        dlg._shop_combo.setCurrentIndex(idx_new)
        dlg._new_shop_edit.setText("Al Haramain 50+")
        dlg._on_accept()
        assert dlg.result_data is not None
        assert dlg.result_data.new_shop_name == "Al Haramain 50+"
        assert len(dlg.result_data.offers) == 2  # nowy sklep nie ma jeszcze duplikatu
    finally:
        dlg.close()

    emitted: list[bool] = []
    tab = ShopTab(lambda: [], lambda: [])
    try:
        tab.importPerfumeHubRequested.connect(lambda: emitted.append(True))
        tab._btn_import_ph.click()
        assert emitted == [True]
    finally:
        tab.close()


def test_shop_fetch_menu_actions_enqueue_perfumehub_items() -> None:
    """Regresja: stuby typowania w MainWindowBatchMixin nie mogą przesłaniać MainWindowSyncMixin._start_enrich."""
    assert MainWindow._start_enrich is MainWindowSyncMixin._start_enrich

    # Żaden mixin MainWindow nie może mieć gołych stubów `def ...: ...` poza `if TYPE_CHECKING:`
    for p in Path("src/ui").glob("main_window*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            if any(isinstance(b, ast.Name) and b.id == "Protocol" for b in cls.bases):
                continue
            for node in cls.body:
                assert not (
                    isinstance(node, ast.FunctionDef)
                    and len(node.body) == 1
                    and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and node.body[0].value.value is Ellipsis
                ), f"Znaleziono stub przesłaniający metodę w {p}:{node.lineno} ({cls.name}.{node.name})"

    _app()
    db = PerfumeDatabase(":memory:")
    shop = db.create_shop("al haramain")
    item = db.add_perfume(
        Perfume(
            name="Al Haramain Amber Oud",
            brand="Al Haramain",
            list_type="shop",
            perfumehub_url="https://perfumehub.pl/al-haramain-amber-oud",
            enrichment_sources=["perfumehub"],
            enrichment_status="pending",
        ),
        shop_id=shop.id,
    )
    win = MainWindow(db)
    try:
        win._active_shop_id = shop.id
        win._reload_list("shop")
        calls: list[tuple[list[int], dict[str, object]]] = []

        def _fake_enqueue(perfumes: list[Perfume], **kw: object) -> list[int]:
            ids = [int(x.id) for x in perfumes if x.id is not None]
            calls.append((ids, kw))
            return ids

        win.worker.enqueue_many = _fake_enqueue  # type: ignore[method-assign]
        actions = win._shop_tab._btn_enrich.menu().actions()
        # 0: wszystkie brakujące, 2: tylko Fragrantica, 3: tylko Parfumo
        actions[0].trigger()
        actions[2].trigger()
        actions[3].trigger()
        assert len(calls) == 3
        assert calls[0] == ([int(item.id)], {"perfumehub_only": False, "only_source": None, "skip_existing_sources": True})
        assert calls[1] == ([int(item.id)], {"perfumehub_only": False, "only_source": "fragrantica", "skip_existing_sources": False})
        assert calls[2] == ([int(item.id)], {"perfumehub_only": False, "only_source": "parfumo", "skip_existing_sources": False})
        assert db.get_perfume(int(item.id)).enrichment_status == "fetching"
    finally:
        win.close()

