"""Testy regresyjne dla wdrożonych poprawek audytu v4 (Etapy A, B, C, D)."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from src.backup_merge import merge_worker_result, plan_extras_import
from src.database import PerfumeDatabase
from src.db_schema import PERFUME_COLUMN_GETTERS, PERFUME_INSERT_COLUMNS, PERFUME_UPDATE_COLUMNS
from src.enrichment.http_client import HttpClient
from src.enrichment.parfumo import parse_parfumo_json_dict
from src.models import Perfume
from src.name_cleaner import extract_supported_urls_from_text
from src.parfumo_bridge import match_perfume_for_bridge
from src.ranking_engine import RankingSession, RankingSessionItem
from src.ui.main_window import MainWindow


def test_undo_delete_restores_exact_rank_notes_session_id_and_arena_items():
    with PerfumeDatabase(":memory:") as db:
        p1 = db.add_perfume(Perfume(name="Alpha"))
        p2 = db.add_perfume(Perfume(name="Beta"))
        p3 = db.add_perfume(Perfume(name="Gamma"))
        assert p1.id and p2.id and p3.id

        sess = db.create_ranking_session(
            RankingSession(
                status="completed",
                group_size=2,
                items=[
                    RankingSessionItem(perfume_id=p1.id, slot_index=0, spot_label="A", rank_place=2),
                    RankingSessionItem(perfume_id=p2.id, slot_index=1, spot_label="B", rank_place=1),
                ],
            )
        )
        assert sess.id is not None
        db.add_perfume_note(p2.id, "Świetna projekcja", entry_type="note", session_id=sess.id)

        snaps = db.snapshot_perfumes_for_undo([p2.id])
        db.delete_perfume(p2.id)
        assert [p.name for p in db.list_perfumes("owned")] == ["Alpha", "Gamma"]
        assert len(db.list_ranking_sessions()[0].items) == 1

        restored = db.restore_deleted_snapshots(snaps)
        assert len(restored) == 1
        new_p2 = restored[0]
        assert new_p2.id is not None

        # Pozycja w rankingu dokładnie przywrócona (#2 między Alpha i Gamma)
        owned = db.list_perfumes("owned")
        assert [p.name for p in owned] == ["Alpha", "Beta", "Gamma"]
        assert [p.rank_position for p in owned] == [0, 1, 2]

        # Notatka z zachowanym session_id oraz wpis w sesji Areny
        notes = db.list_perfume_notes(new_p2.id)
        assert len(notes) == 1
        assert notes[0].content == "Świetna projekcja"
        assert notes[0].session_id == sess.id

        restored_sess = db.list_ranking_sessions()[0]
        assert len(restored_sess.items) == 2
        assert any(it.perfume_id == new_p2.id and it.rank_place == 1 for it in restored_sess.items)


def test_batch_delete_undo_and_unified_undo_stack(tmp_path):
    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "undo_stack.db")
    p1 = db.add_perfume(Perfume(name="One", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Two", list_type="owned"))
    p3 = db.add_perfume(Perfume(name="Three", list_type="owned"))
    win = MainWindow(db=db)
    try:
        # 1. Zbiorowe usunięcie bez dialogu (confirm=False) i pełne cofnięcie
        assert p1.id and p2.id and p3.id
        win._collection_list.selectAll()
        win._on_batch_delete("owned", confirm=False)
        app.processEvents()
        assert db.list_perfumes("owned") == []

        win._undo_last_action()
        app.processEvents()
        assert [p.name for p in db.list_perfumes("owned")] == ["One", "Two", "Three"]

        # 2. Przeniesienie i cofnięcie przez wspólny stos
        first = db.list_perfumes("owned")[0]
        win._on_move_to_target_list(first, "wishlist")
        app.processEvents()
        assert len(db.list_perfumes("wishlist")) == 1
        assert len(db.list_perfumes("owned")) == 2

        win._undo_last_action()
        app.processEvents()
        assert len(db.list_perfumes("wishlist")) == 0
        assert len(db.list_perfumes("owned")) == 3

        # 3. Pojedyncze usunięcie przez _confirm_and_delete bez dialogu (domyślne ustawienie confirm_single_delete=0)
        target = db.list_perfumes("owned")[1]
        win._confirm_and_delete(target)
        app.processEvents()
        assert [p.name for p in db.list_perfumes("owned")] == ["One", "Three"]

        win._undo_last_action()
        app.processEvents()
        assert [p.name for p in db.list_perfumes("owned")] == ["One", "Two", "Three"]
    finally:
        win.close()
        app.processEvents()


def test_restore_database_migrates_legacy_schema_without_remaining_pct(tmp_path):
    legacy_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_path))
    conn.executescript(
        """
        CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE perfumes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            raw_input TEXT NOT NULL DEFAULT '',
            brand TEXT NOT NULL DEFAULT '',
            official_name TEXT NOT NULL DEFAULT '',
            list_type TEXT NOT NULL DEFAULT 'owned',
            rank_position INTEGER NOT NULL DEFAULT 0,
            tier TEXT NOT NULL DEFAULT '',
            user_notes TEXT NOT NULL DEFAULT '',
            user_rating REAL NOT NULL DEFAULT 0.0,
            volume TEXT NOT NULL DEFAULT '',
            item_kind TEXT NOT NULL DEFAULT '',
            user_tags_json TEXT NOT NULL DEFAULT '[]',
            fragrantica_url TEXT NOT NULL DEFAULT '',
            fragrantica_en_url TEXT NOT NULL DEFAULT '',
            parfumo_url TEXT NOT NULL DEFAULT '',
            scento_url TEXT NOT NULL DEFAULT '',
            image_url TEXT NOT NULL DEFAULT '',
            image_local_path TEXT NOT NULL DEFAULT '',
            release_year TEXT NOT NULL DEFAULT '',
            gender TEXT NOT NULL DEFAULT '',
            concentration TEXT NOT NULL DEFAULT '',
            perfumer TEXT NOT NULL DEFAULT '',
            family TEXT NOT NULL DEFAULT '',
            subfamily TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            character_words_json TEXT NOT NULL DEFAULT '[]',
            signature_materials_json TEXT NOT NULL DEFAULT '[]',
            similar_perfumes_json TEXT NOT NULL DEFAULT '[]',
            accords_json TEXT NOT NULL DEFAULT '[]',
            notes_json TEXT NOT NULL DEFAULT '{}',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            enrichment_status TEXT NOT NULL DEFAULT 'pending',
            enrichment_sources_json TEXT NOT NULL DEFAULT '[]',
            enrichment_error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO perfumes (name, list_type) VALUES ('Legacy Aventus', 'owned');
        """
    )
    conn.commit()
    conn.close()

    with PerfumeDatabase(tmp_path / "current.db") as live_db:
        live_db.restore_database(legacy_path)
        items = live_db.list_perfumes("owned")
        assert len(items) == 1
        assert items[0].name == "Legacy Aventus"
        assert items[0].remaining_pct is None


def test_plan_and_import_extras_disambiguates_lists_and_concentration():
    with PerfumeDatabase(":memory:") as db:
        p_owned_edp = db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned", concentration="EDP"))
        p_wish_edt = db.add_perfume(Perfume(name="Dior Sauvage", list_type="wishlist", concentration="EDT"))
        p_other = db.add_perfume(Perfume(name="Bleu de Chanel", list_type="owned"))
        assert p_owned_edp.id and p_wish_edt.id and p_other.id

        raw_sessions = [
            "not-a-dict",
            {
                "status": "completed",
                "group_size": 2,
                "created_at": "2026-05-01T10:00:00",
                "completed_at": "2026-05-01T12:00:00",
                "items": [
                    {"perfume_name": "Dior Sauvage", "list_type": "owned", "rank_place": 1},
                    {"perfume_name": "Bleu de Chanel", "list_type": "owned", "rank_place": 2},
                ],
            },
        ]
        raw_notes = [
            "bad-entry",
            {
                "perfume_name": "Dior Sauvage",
                "list_type": "wishlist",
                "concentration": "EDT",
                "entry_type": "note",
                "content": "Testowany na blotterze",
                "created_at": "2026-05-02T14:00:00",
            },
        ]

        plan = plan_extras_import(
            raw_sessions,
            raw_notes,
            perfumes=db.list_perfumes(None),
            existing_sessions=db.list_ranking_sessions(),
            existing_notes=db.list_all_perfume_notes(),
        )
        assert len(plan.sessions_to_add) == 1
        assert len(plan.notes_to_add) == 1
        assert plan.notes_to_add[0].perfume_id == p_wish_edt.id

        imp_s, imp_n = db.import_backup_extras(plan.sessions_to_add, plan.notes_to_add)
        assert (imp_s, imp_n) == (1, 1)
        assert len(db.list_perfume_notes(p_wish_edt.id)) == 1
        assert len(db.list_perfume_notes(p_owned_edp.id)) == 0


def test_http_client_allows_proxy_peer_ip_and_blocks_direct_private_ip(monkeypatch):
    class _FakeSock:
        def __init__(self, ip: str) -> None:
            self._ip = ip

        def getpeername(self):
            return (self._ip, 443)

    class _FakeResp:
        def __init__(self, peer_ip: str) -> None:
            self.status_code = 200
            self.headers = {"Content-Type": "text/html; charset=utf-8"}
            self.url = "https://example.com/page"
            self.raw = SimpleNamespace(_connection=SimpleNamespace(sock=_FakeSock(peer_ip)))
            self.closed = False

        def iter_content(self, chunk_size: int = 16384):
            _ = chunk_size
            yield b"<html>ok</html>"

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("src.enrichment.http_client.resolve_and_verify_public_host", lambda _h, _p=None: True)

    # 1. Bez proxy prywatne IP gniazda jest nadal blokowane (ochrona DNS rebinding)
    client_direct = HttpClient(min_interval_sec=0.0, verify_dns=True)
    client_direct.session.trust_env = False
    monkeypatch.setattr(client_direct.session, "get", lambda *_a, **_kw: _FakeResp("10.0.0.5"))
    res_direct = client_direct.get("https://example.com/page")
    assert res_direct.ok is False
    client_direct.close()

    # 2. Z aktywnym proxy prywatne IP samego proxy jest akceptowane
    client_proxy = HttpClient(min_interval_sec=0.0, verify_dns=True)
    client_proxy.session.proxies = {"https": "http://10.0.0.5:8080"}
    monkeypatch.setattr(client_proxy.session, "get", lambda *_a, **_kw: _FakeResp("10.0.0.5"))
    res_proxy = client_proxy.get("https://example.com/page")
    assert res_proxy.ok is True
    assert "ok" in res_proxy.text
    client_proxy.close()


def test_verify_profile_pin_backoff_and_reset():
    with PerfumeDatabase(":memory:") as db:
        prof = db.create_profile("Chroniony", pin="1234")
        assert prof.id is not None
        assert db.verify_profile_pin(prof.id, "0000") is False
        assert db.pin_lockout_remaining(prof.id) == 0.0
        assert db.verify_profile_pin(prof.id, "0000") is False
        assert db.pin_lockout_remaining(prof.id) == 0.0
        # 3. błędna próba aktywuje blokadę (1 s)
        assert db.verify_profile_pin(prof.id, "0000") is False
        assert db.pin_lockout_remaining(prof.id) > 0.0
        # W trakcie blokady nawet poprawny PIN zostaje odrzucony
        assert db.verify_profile_pin(prof.id, "1234") is False
        # Po wygaśnięciu blokady poprawny PIN resetuje licznik
        db._pin_failures[prof.id] = (3, 0.0)
        assert db.verify_profile_pin(prof.id, "1234") is True
        assert db.pin_lockout_remaining(prof.id) == 0.0


def test_clear_parfumo_url_remaining_pct_merge_and_profile_clone(tmp_path):
    # 1. merge_worker_result zachowuje remaining_pct użytkownika
    worker_copy = Perfume(id=1, name="Aventus", remaining_pct=80)
    fresh_db = Perfume(id=1, name="Aventus", remaining_pct=25)
    merged = merge_worker_result(worker_copy, fresh_db)
    assert merged.remaining_pct == 25

    # 2. copy_perfume_to_profile zeruje remaining_pct
    with PerfumeDatabase(":memory:") as db:
        src = db.add_perfume(Perfume(name="Aventus", remaining_pct=15))
        p2 = db.create_profile("Drugi")
        assert src.id and p2.id
        cloned = db.copy_perfume_to_profile(src.id, p2.id)
        assert cloned.remaining_pct is None

    # 3. MainWindow._on_user_fields_changed pozwala wyczyścić parfumo_url do ""
    app = QApplication.instance() or QApplication([])
    db2 = PerfumeDatabase(tmp_path / "clear_url.db")
    p = db2.add_perfume(Perfume(name="Sauvage", parfumo_url="https://www.parfumo.com/Perfumes/Dior/Sauvage"))
    win = MainWindow(db=db2)
    try:
        assert p.id is not None
        p.parfumo_url = ""
        win._on_user_fields_changed(p)
        reloaded = db2.get_perfume(p.id)
        assert reloaded is not None and reloaded.parfumo_url == ""
    finally:
        win.close()
        app.processEvents()


def test_schema_getters_complete_and_bridge_matcher_and_parfumo_dict():
    assert set(PERFUME_INSERT_COLUMNS) == set(PERFUME_COLUMN_GETTERS.keys())
    assert set(PERFUME_UPDATE_COLUMNS).issubset(set(PERFUME_COLUMN_GETTERS.keys()))

    p1 = Perfume(id=10, name="Aventus", parfumo_url="https://www.parfumo.com/Perfumes/Creed/Aventus")
    p2 = Perfume(id=20, name="Sauvage", parfumo_url="")
    matched = match_perfume_for_bridge(
        "https://www.parfumo.de/Parfums/Creed/Aventus",
        selected=p2,
        search_buckets=[[p1, p2]],
        extract_urls_cb=extract_supported_urls_from_text,
    )
    assert matched == 10

    parsed = parse_parfumo_json_dict(
        {"moje_perfumy_parfumo": True, "parfumo_scent": 8.4, "parfumo_scent_votes": 1200}
    )
    assert parsed["parfumo_scent"] == 8.4
    assert parsed["parfumo_scent_votes"] == 1200
