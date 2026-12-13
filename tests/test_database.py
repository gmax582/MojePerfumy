"""Testy bazy danych SQLite, rankingu drag-and-drop, WAL, resetu fetching i sprzątania obrazów."""

from src.database import PerfumeDatabase
from src.models import Accord, PerformanceMetrics, Perfume, PerfumeNotes


def test_crud_ranking_and_notes(tmp_path):
    db = PerfumeDatabase(tmp_path / "test.db")
    try:
        # Weryfikacja WAL mode
        mode = db._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"

        p1 = db.add_perfume(Perfume(name="Lattafa Asad", raw_input="Lattafa Asad (1ml)", volume="1ml"))
        p2 = db.add_perfume(Perfume(name="Dior Sauvage", raw_input="1. Dior Sauvage"))
        p3 = db.add_perfume(Perfume(name="Afnan 9pm"))

        listed = db.list_perfumes("owned")
        assert [p.name for p in listed] == ["Lattafa Asad", "Dior Sauvage", "Afnan 9pm"]
        assert [p.rank_position for p in listed] == [0, 1, 2]

        db.reorder_perfumes([p3.id, p1.id, p2.id], list_type="owned")
        reordered = db.list_perfumes("owned")
        assert [p.name for p in reordered] == ["Afnan 9pm", "Lattafa Asad", "Dior Sauvage"]
        assert [p.rank_position for p in reordered] == [0, 1, 2]

        # Atomowy zapis pól użytkownika + ręcznych metryk (w tym Masculine=0.0!)
        db.update_user_fields(
            p1.id,
            user_notes="Świetny na jesień i zimę!",
            user_rating=9.0,
            tier="S",
            user_tags=["Wieczór", "Zima"],
            metrics=PerformanceMetrics(parfumo_longevity=7.9, parfumo_masculine=0.0, parfumo_modern=70.0),
        )
        p1_loaded = db.get_perfume(p1.id)
        assert p1_loaded is not None
        assert p1_loaded.user_notes == "Świetny na jesień i zimę!"
        assert p1_loaded.user_rating == 9.0
        assert p1_loaded.tier == "S"
        assert p1_loaded.user_tags == ["Wieczór", "Zima"]
        assert p1_loaded.metrics.parfumo_masculine == 0.0
        assert p1_loaded.metrics.parfumo_modern == 70.0

        p1_loaded.accords = [Accord("ambrowy", 100.0, "#bc4d10", "#ffffff")]
        p1_loaded.notes = PerfumeNotes(top=["Czarny pieprz"], middle=["Kawa"], base=["Wanilia"])
        p1_loaded.metrics.fragrantica_rating = 4.01
        db.update_perfume(p1_loaded)

        p1_again = db.get_perfume(p1.id)
        assert p1_again is not None
        assert p1_again.accords[0].name == "ambrowy"
        assert p1_again.notes.base == ["Wanilia"]
        assert p1_again.metrics.parfumo_longevity == 7.9

        w1 = db.add_perfume(Perfume(name="PDM Layton", list_type="wishlist"))
        assert len(db.list_perfumes("wishlist")) == 1
        db.move_to_list(w1.id, "owned")
        assert len(db.list_perfumes("wishlist")) == 0
        assert len(db.list_perfumes("owned")) == 4

        db.delete_perfume(p3.id)
        after_del = db.list_perfumes("owned")
        assert [p.rank_position for p in after_del] == [0, 1, 2]

        db.set_setting("theme", "light")
        assert db.get_setting("theme") == "light"
    finally:
        db.close()


def test_reset_stuck_fetching_and_cleanup_orphan_images(tmp_path):
    db = PerfumeDatabase(tmp_path / "test_cleanup.db")
    try:
        used_img = db.images_dir / "bottle_used123456.jpg"
        orphan_img = db.images_dir / "bottle_orphan999.jpg"
        used_img.write_bytes(b"x" * 1000)
        orphan_img.write_bytes(b"y" * 1000)

        p_done = db.add_perfume(
            Perfume(
                name="Done One",
                enrichment_status="fetching",
                enrichment_sources=["Fragrantica.pl"],
                image_local_path=str(used_img),
            )
        )
        p_pend = db.add_perfume(Perfume(name="Pending One", enrichment_status="fetching"))

        reset_cnt = db.reset_stuck_fetching()
        assert reset_cnt == 2
        assert db.get_perfume(p_done.id).enrichment_status == "done"
        assert db.get_perfume(p_pend.id).enrichment_status == "pending"

        removed = db.cleanup_orphan_images()
        assert removed == 1
        assert used_img.exists()
        assert not orphan_img.exists()
    finally:
        db.close()


def test_memory_db_uses_isolated_images_dir_and_bulk_ops():
    from pathlib import Path  # noqa: PLC0415

    prod_images = Path(__file__).resolve().parent.parent / "data" / "images"
    with PerfumeDatabase(":memory:") as db:
        assert db.images_dir.resolve() != prod_images.resolve()
        mem_dir = db.images_dir
        fake_orphan = mem_dir / "bottle_mem_test.jpg"
        fake_orphan.write_bytes(b"z" * 1000)
        assert db.cleanup_orphan_images() == 1
        assert not fake_orphan.exists()

        created = db.add_perfumes_bulk([Perfume(name="Bulk 1"), Perfume(name="Bulk 2"), Perfume(name="Bulk 3")])
        assert [p.rank_position for p in created] == [0, 1, 2]
        db.set_enrichment_status_bulk([p.id for p in created if p.id is not None], "fetching")
        assert all(p.enrichment_status == "fetching" for p in db.list_perfumes("owned"))

        created[0].brand = "Brand A"
        created[1].brand = "Brand B"
        db.update_perfumes_bulk(created[:2])
        assert db.get_perfume(created[0].id).brand == "Brand A"
        assert db.get_perfume(created[1].id).brand == "Brand B"
    # Po wyjściu z kontekstu katalog tymczasowy :memory: jest posprzątany
    assert not mem_dir.exists()
