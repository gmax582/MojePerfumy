"""Testy profesjonalnego silnika rankingu (Plackett-Luce), generatora czwórek, SQLite i GUI Areny Testów."""

from __future__ import annotations

import random

from src.database import PerfumeDatabase
from src.models import Accord, Perfume
from src.ranking_engine import (
    DEFAULT_SIGMA,
    RankingSession,
    RankingSessionItem,
    compute_rankings,
    format_ranking_report,
    suggest_session_plan,
    suggest_test_group,
)


def _spearman_corr(true_order: list[int], est_order: list[int]) -> float:
    n = len(true_order)
    pos_true = {pid: i for i, pid in enumerate(true_order)}
    pos_est = {pid: i for i, pid in enumerate(est_order)}
    d_sq = sum((pos_true[pid] - pos_est[pid]) ** 2 for pid in true_order)
    return 1.0 - (6.0 * d_sq) / (n * (n * n - 1))


def test_plackett_luce_convergence_on_synthetic_16_perfumes():
    """Symulacja 16 perfum ze znaną prawdziwą kolejnością: po 16 czwórkach korelacja Spearmana > 0.90."""
    perfumes = [Perfume(id=i + 1, name=f"Perfum #{i + 1:02d}") for i in range(16)]
    # Prawdziwa siła: ID 1 najlepszy, ID 16 najsłabszy
    true_order = [p.id for p in perfumes if p.id is not None]
    rng = random.Random(42)

    sessions: list[RankingSession] = []
    for round_no in range(1, 17):
        stats, _ = compute_rankings(perfumes, sessions)
        stats_by_id = {st.perfume_id: st for st in stats}
        items = suggest_test_group(
            perfumes,
            stats_by_id,
            sessions,
            group_size=4,
            strategy="optimal",
            rng=rng,
        )
        assert len(items) == 4
        assert len({it.perfume_id for it in items}) == 4

        # Sędzia ocenia wg prawdziwej kolejności (niższe ID = lepszy zapach)
        sorted_pids = sorted([it.perfume_id for it in items])
        place_by_pid = {pid: idx + 1 for idx, pid in enumerate(sorted_pids)}
        for it in items:
            it.rank_place = place_by_pid[it.perfume_id]

        sessions.append(
            RankingSession(
                id=round_no,
                status="completed",
                group_size=4,
                mode="optimal",
                items=items,
                completed_at=f"2026-12-01T10:{round_no:02d}:00",
            )
        )

    final_stats, overview = compute_rankings(perfumes, sessions)
    assert overview.tested_perfumes == 16
    assert overview.completed_sessions == 16
    assert overview.total_pairwise_comparisons == 16 * 6  # 6 par na każdą czwórkę
    assert overview.avg_confidence_pct >= 50

    est_order = [st.perfume_id for st in final_stats]
    rho = _spearman_corr(true_order, est_order)
    assert rho >= 0.90, f"Zbyt niska korelacja Spearmana: {rho:.3f}"
    # Top 3 prawdziwe powinno znaleźć się w TOP 4 rankingu, a wszystkie sigma spadły poniżej startowego
    assert set(true_order[:3]).issubset(set(est_order[:4]))
    assert all(st.sigma < DEFAULT_SIGMA for st in final_stats)
    assert any(st.suggested_tier == "S" for st in final_stats)


def test_ties_pairs_triplets_cycle_detection_and_deterministic_recalc():
    perfumes = [Perfume(id=i, name=f"P{i}") for i in (1, 2, 3, 4)]

    # Remis na 2. miejscu (1, 2, 2, 4) daje identyczny wynik obu zremisowanym
    s_tie = RankingSession(
        id=1,
        status="completed",
        group_size=4,
        items=[
            RankingSessionItem(perfume_id=1, rank_place=1),
            RankingSessionItem(perfume_id=2, rank_place=2),
            RankingSessionItem(perfume_id=3, rank_place=2),
            RankingSessionItem(perfume_id=4, rank_place=4),
        ],
    )
    stats, _ = compute_rankings(perfumes, [s_tie])
    by_id = {st.perfume_id: st for st in stats}
    assert by_id[1].display_score > by_id[2].display_score == by_id[3].display_score > by_id[4].display_score

    # Cykl niespójności A > B, B > C, C > A (pary)
    cycle_sessions = [
        RankingSession(
            id=10,
            status="completed",
            group_size=2,
            items=[RankingSessionItem(1, rank_place=1), RankingSessionItem(2, rank_place=2)],
        ),
        RankingSession(
            id=11,
            status="completed",
            group_size=2,
            items=[RankingSessionItem(2, rank_place=1), RankingSessionItem(3, rank_place=2)],
        ),
        RankingSession(
            id=12,
            status="completed",
            group_size=2,
            items=[RankingSessionItem(3, rank_place=1), RankingSessionItem(1, rank_place=2)],
        ),
    ]
    c_stats, c_ov = compute_rankings(perfumes, cycle_sessions)
    assert c_ov.inconsistent_ids == {1, 2, 3}
    assert sum(1 for st in c_stats if st.inconsistency_flag) == 3

    # Usunięcie sesji domykającej cykl natychmiast czyści flagę niespójności
    _, c_ov2 = compute_rankings(perfumes, cycle_sessions[:2])
    assert c_ov2.inconsistent_ids == set()

    # Raport Markdown zawiera wszystkie kluczowe kolumny
    report = format_ranking_report({p.id: p for p in perfumes if p.id is not None}, c_stats, c_ov, profile_name="Test")
    assert "# Profesjonalny Ranking Perfum — Test" in report
    assert "P1" in report


def test_generator_strategies_pinned_excluded_vibe_and_plan():
    perfumes = [
        Perfume(id=1, name="Vanilla A", accords=[Accord("waniliowy", 95.0), Accord("ambrowy", 80.0)]),
        Perfume(id=2, name="Vanilla B", accords=[Accord("waniliowy", 90.0), Accord("słodki", 75.0)]),
        Perfume(id=3, name="Fresh C", accords=[Accord("cytrusowy", 95.0), Accord("wodny", 85.0)]),
        Perfume(id=4, name="Vanilla D", accords=[Accord("waniliowy", 85.0), Accord("ambrowy", 70.0)]),
        Perfume(id=5, name="Woody E", accords=[Accord("drzewny", 90.0)]),
        Perfume(id=6, name="Excluded F", accords=[Accord("skórzany", 90.0)]),
    ]
    stats, _ = compute_rankings(perfumes, [])
    by_id = {st.perfume_id: st for st in stats}
    rng = random.Random(7)

    # Pinned + Excluded
    grp = suggest_test_group(
        perfumes,
        by_id,
        [],
        group_size=4,
        strategy="optimal",
        pinned_ids=[1, 2],
        excluded_ids=[6],
        match_vibe=True,
        spot_preset="blotter",
        rng=rng,
    )
    pids = [it.perfume_id for it in grp]
    assert len(pids) == 4
    assert 1 in pids and 2 in pids
    assert 6 not in pids
    assert [it.spot_label for it in grp] == ["Blotter #1", "Blotter #2", "Blotter #3", "Blotter #4"]

    # Stałe strefy skóry dla A–D: Lewy nadgarstek, Prawy nadgarstek, Lewy łokieć, Prawy łokieć
    skin_grp = suggest_test_group(perfumes, by_id, [], group_size=4, spot_preset="skin", rng=rng)
    assert [it.spot_label for it in skin_grp] == [
        "Lewy nadgarstek",
        "Prawy nadgarstek",
        "Lewy łokieć",
        "Prawy łokieć",
    ]

    # Plan 5 rund (pary lub czwórki)
    plan = suggest_session_plan(perfumes, by_id, [], num_sessions=5, group_size=4, excluded_ids=[6], rng=rng)
    assert len(plan) == 5
    assert all(len(r) == 4 and 6 not in {it.perfume_id for it in r} for r in plan)


def test_database_ranking_sessions_crud_and_profile_isolation(tmp_path):
    with PerfumeDatabase(tmp_path / "arena_db.db") as db:
        p1 = db.add_perfume(Perfume(name="Alpha", list_type="owned"))
        p2 = db.add_perfume(Perfume(name="Beta", list_type="owned"))
        p3 = db.add_perfume(Perfume(name="Gamma", list_type="owned"))
        p4 = db.add_perfume(Perfume(name="Delta", list_type="owned"))
        assert p1.id and p2.id and p3.id and p4.id

        # Utwórz sesję w toku
        active = db.create_ranking_session(
            RankingSession(
                status="active",
                group_size=4,
                mode="optimal",
                notes="Nałożone rano",
                items=[
                    RankingSessionItem(p1.id, 0, "Lewy nadgarstek"),
                    RankingSessionItem(p2.id, 1, "Prawy nadgarstek"),
                    RankingSessionItem(p3.id, 2, "Lewy łokieć"),
                    RankingSessionItem(p4.id, 3, "Prawy łokieć"),
                ],
            )
        )
        assert active.id is not None
        assert len(db.list_ranking_sessions(status="active")) == 1
        assert len(db.list_ranking_sessions(status="completed")) == 0

        # Zakończ sesję wpisując miejsca 1–4
        for idx, it in enumerate(active.items, start=1):
            it.rank_place = idx
        active.status = "completed"
        active.notes = "Ocena po 4h"
        done = db.update_ranking_session(active)
        assert done.status == "completed"
        assert done.completed_at != ""
        assert len(db.list_ranking_sessions(status="completed")) == 1

        # Izolacja profili + wykluczone ID + kaskadowe czyszczenie przy usunięciu profilu
        prof2 = db.create_profile("Drugi")
        assert db.list_ranking_sessions(profile_id=prof2.id) == []
        db.set_ranking_excluded_ids([p4.id], profile_id=1)
        assert db.get_ranking_excluded_ids(profile_id=1) == {p4.id}
        assert db.get_ranking_excluded_ids(profile_id=prof2.id) == set()

        # Zbiorcze ustawienie tierów
        updated = db.bulk_set_tiers({p1.id: "S", p2.id: "A"})
        assert updated == 2
        assert db.get_perfume(p1.id).tier == "S"
        assert db.get_perfume(p2.id).tier == "A"

        # Usuwanie sesji
        assert db.delete_ranking_session(active.id) is True
        assert db.list_ranking_sessions() == []


def test_gui_ranking_arena_full_workflow_and_undo_collection(tmp_path):
    from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "arena_gui.db")
    p_names = ["Lattafa Asad", "Dior Sauvage", "PDM Layton", "Afnan 9PM", "Chanel Bleu"]
    for nm in p_names:
        db.add_perfume(Perfume(name=nm, list_type="owned"))

    win = MainWindow(db=db)
    try:
        # 1. Przełącz na Arenę Testów (indeks 6) — automatycznie dobiera czwórkę
        win._switch_page(6)
        app.processEvents()
        arena = win._ranking_tab
        assert len(arena._current_items) == 4
        assert sum(1 for c in arena._slot_cards if not c.isHidden()) == 4

        # 2. Tryb ślepego testu ukrywa nazwy na kartach
        arena._chk_blind.setChecked(True)
        app.processEvents()
        assert "Ślepy test" in arena._slot_cards[0]._title_lbl.text()
        arena._chk_blind.setChecked(False)

        # 3. Zapisz jako test w toku -> pojawia się baner aktywnych sesji i licznik na przycisku nawigacji
        arena._save_as_active_session()
        app.processEvents()
        assert not arena._active_banner.isHidden()
        assert "(1)" in win._nav_buttons_by_page[6].text()

        # 4. Wznów test w toku, przyznaj miejsca 1..4 i zatwierdź
        arena._load_selected_active_session()
        for slot_i in range(4):
            arena._on_card_place_picked(slot_i, slot_i + 1)
        winner_id = arena._current_items[0].perfume_id
        arena._submit_completed_session()
        app.processEvents()

        assert arena._overview.completed_sessions == 1
        assert arena.ranking_table.rowCount() == 5
        assert arena._stats[0].perfume_id == winner_id
        assert arena.history_table.rowCount() == 1

        # 5. Zastosuj kolejność z Areny do Kolekcji + cofnij przez Undo sortowania
        orig_order = [p.id for p in db.list_perfumes("owned")]
        orig_q = QMessageBox.question
        QMessageBox.question = staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes)  # type: ignore[method-assign]
        try:
            arena._on_apply_ranking_to_collection()
            app.processEvents()
        finally:
            QMessageBox.question = orig_q  # type: ignore[method-assign]

        new_order = [p.id for p in db.list_perfumes("owned")]
        assert new_order[0] == winner_id
        assert win._collection_tab.btn_undo_sort.isHidden() is False

        win._undo_auto_sort()
        assert [p.id for p in db.list_perfumes("owned")] == orig_order

        # 6. Przełączanie motywu bez błędów
        win._toggle_theme()
        win._toggle_theme()
    finally:
        win.close()
        app.processEvents()


def test_zero_back_to_back_repeats_and_full_coverage_sweep():
    """Na 16 perfumach i czwórkach: 100% pokrycia po 4 rundach, 0 powtórek pod rząd i pełne mostkowanie po 8 rundach."""
    perfumes = [Perfume(id=i + 1, name=f"Perfum #{i + 1:02d}") for i in range(16)]
    rng = random.Random(123)
    sessions: list[RankingSession] = []
    prev_ids: set[int] = set()

    for round_no in range(1, 17):
        stats, _ = compute_rankings(perfumes, sessions)
        stats_by_id = {st.perfume_id: st for st in stats}
        items = suggest_test_group(
            perfumes,
            stats_by_id,
            sessions,
            group_size=4,
            strategy="optimal",
            rng=rng,
        )
        cur_ids = {it.perfume_id for it in items}
        assert len(cur_ids) == 4
        # Zero powtórek z bezpośrednio poprzedniej sesji!
        assert cur_ids.isdisjoint(prev_ids), f"Runda {round_no}: powtórzone zapachy pod rząd: {cur_ids & prev_ids}"
        assert all(it.selection_reason for it in items)
        prev_ids = cur_ids

        # Sędzia ocenia wg ID (niższe ID = lepszy zapach)
        for place, pid in enumerate(sorted(cur_ids), start=1):
            for it in items:
                if it.perfume_id == pid:
                    it.rank_place = place

        sessions.append(
            RankingSession(
                id=round_no,
                status="completed",
                group_size=4,
                mode="optimal",
                items=items,
                completed_at=f"2026-12-01T10:{round_no:02d}:00",
            )
        )

        if round_no == 4:
            _, ov4 = compute_rankings(perfumes, sessions)
            assert ov4.tested_perfumes == 16
            assert ov4.min_sessions == 1
            assert ov4.max_sessions == 1
            assert ov4.connected_components == 4
        elif round_no == 8:
            _, ov8 = compute_rankings(perfumes, sessions)
            assert ov8.min_sessions == 2
            assert ov8.max_sessions == 2
            assert ov8.connected_components == 1

    _, ov16 = compute_rankings(perfumes, sessions)
    assert ov16.max_sessions - ov16.min_sessions <= 1
    assert ov16.connected_components == 1


def test_active_session_perfumes_are_not_reused_immediately():
    """Perfumy z zapisanej sesji w toku (active) nie są dobierane ponownie do kolejnej czwórki."""
    perfumes = [Perfume(id=i + 1, name=f"Zapach {i + 1}") for i in range(10)]
    active_ids = {1, 2, 3, 4}
    active_session = RankingSession(
        id=1,
        status="active",
        group_size=4,
        items=[RankingSessionItem(perfume_id=pid, slot_index=idx) for idx, pid in enumerate(sorted(active_ids))],
    )
    stats, _ = compute_rankings(perfumes, [active_session])
    stats_by_id = {st.perfume_id: st for st in stats}

    next_items = suggest_test_group(
        perfumes,
        stats_by_id,
        [active_session],
        group_size=4,
        strategy="optimal",
        rng=random.Random(7),
    )
    next_ids = {it.perfume_id for it in next_items}
    assert len(next_ids) == 4
    assert next_ids.isdisjoint(active_ids)


def test_bayesian_bt_symmetry_and_order_invariance():
    """1. i 4. miejsce mają identyczną redukcję sigma, a ranking jest w 100% niezależny od kolejności sesji."""
    perfumes = [Perfume(id=i + 1, name=f"P{i + 1}") for i in range(8)]
    s1 = RankingSession(
        id=1,
        status="completed",
        group_size=4,
        completed_at="2026-12-01T10:00:00",
        items=[
            RankingSessionItem(perfume_id=1, rank_place=1),
            RankingSessionItem(perfume_id=2, rank_place=2),
            RankingSessionItem(perfume_id=3, rank_place=3),
            RankingSessionItem(perfume_id=4, rank_place=4),
        ],
    )
    stats_single, _ = compute_rankings(perfumes, [s1])
    by_id = {st.perfume_id: st for st in stats_single}
    # Idealna symetria: 1. i 4. miejsce mają identyczne sigma oraz przeciwne odchylenia od 25.0
    assert abs(by_id[1].sigma - by_id[4].sigma) < 1e-6
    assert abs((by_id[1].mu - 25.0) + (by_id[4].mu - 25.0)) < 1e-6
    assert by_id[1].sos_score > 0

    # Niezależność od kolejności dla wielu sesji
    s2 = RankingSession(
        id=2,
        status="completed",
        group_size=4,
        completed_at="2026-12-02T10:00:00",
        items=[
            RankingSessionItem(perfume_id=5, rank_place=1),
            RankingSessionItem(perfume_id=1, rank_place=2),
            RankingSessionItem(perfume_id=6, rank_place=3),
            RankingSessionItem(perfume_id=7, rank_place=4),
        ],
    )
    s3 = RankingSession(
        id=3,
        status="completed",
        group_size=4,
        completed_at="2026-12-03T10:00:00",
        items=[
            RankingSessionItem(perfume_id=2, rank_place=1),
            RankingSessionItem(perfume_id=6, rank_place=2),
            RankingSessionItem(perfume_id=8, rank_place=3),
            RankingSessionItem(perfume_id=4, rank_place=4),
        ],
    )
    forward, _ = compute_rankings(perfumes, [s1, s2, s3])
    # Odwrócone daty i kolejność wejścia -> ten sam wynik globalnego MAP
    s1_rev = RankingSession(id=10, status="completed", group_size=4, completed_at="2026-12-09T10:00:00", items=s1.items)
    s2_rev = RankingSession(id=11, status="completed", group_size=4, completed_at="2026-12-08T10:00:00", items=s2.items)
    s3_rev = RankingSession(id=12, status="completed", group_size=4, completed_at="2026-12-07T10:00:00", items=s3.items)
    reversed_res, _ = compute_rankings(perfumes, [s3_rev, s2_rev, s1_rev])

    assert [st.perfume_id for st in forward] == [st.perfume_id for st in reversed_res]
    assert [st.display_score for st in forward] == [st.display_score for st in reversed_res]


def test_reroll_avoid_ids_rotates_suggestions():
    """Przekazanie avoid_ids przy ponownym losowaniu (reroll) zwraca świeżą czwórkę bez powtarzania poprzedniej."""
    perfumes = [Perfume(id=i + 1, name=f"Zapach {i + 1}") for i in range(12)]
    stats, _ = compute_rankings(perfumes, [])
    stats_by_id = {st.perfume_id: st for st in stats}

    first = suggest_test_group(perfumes, stats_by_id, [], group_size=4, strategy="optimal", rng=random.Random(1))
    first_ids = {it.perfume_id for it in first}
    second = suggest_test_group(
        perfumes,
        stats_by_id,
        [],
        group_size=4,
        strategy="optimal",
        avoid_ids=first_ids,
        rng=random.Random(1),
    )
    second_ids = {it.perfume_id for it in second}
    assert len(second_ids) == 4
    assert second_ids.isdisjoint(first_ids)
