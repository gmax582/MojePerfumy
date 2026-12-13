"""Testy jednostkowe, bazodanowe i GUI dla Dziennika notatek z datą, godziną i osią czasu projekcji."""

from __future__ import annotations

import os
from pathlib import Path

from src.database import PerfumeDatabase
from src.models import (
    Perfume,
    PerfumeNoteEntry,
    compute_note_timelines,
    format_elapsed_duration,
)
from src.ranking_engine import RankingSession, RankingSessionItem


def test_timeline_elapsed_calculation():
    """Sprawdza poprawne wyliczanie +Xh Ym od startu, reset po nowym starcie oraz obsługę wielu dni."""
    assert format_elapsed_duration("2026-12-13T10:00:00", "2026-12-13T10:00:00") == "+0h 00m"
    assert format_elapsed_duration("2026-12-13T10:00:00", "2026-12-13T12:35:00") == "+2h 35m"
    assert format_elapsed_duration("2026-12-13T10:00:00", "2026-12-15T10:00:00") == ""  # > 24h

    # Lista wejściowa w kolejności DESC (jak z bazy danych)
    entries = [
        PerfumeNoteEntry(id=4, perfume_id=1, entry_type="fade", content="Zanik", created_at="2026-12-14T16:15:00"),
        PerfumeNoteEntry(id=3, perfume_id=1, entry_type="start", content="Nowy test", created_at="2026-12-14T10:00:00"),
        PerfumeNoteEntry(id=2, perfume_id=1, entry_type="projection", content="Mocna projekcja", created_at="2026-12-13T11:30:00"),
        PerfumeNoteEntry(id=1, perfume_id=1, entry_type="start", content="Start", created_at="2026-12-13T10:00:00"),
    ]
    timeline = compute_note_timelines(entries)
    by_id = {e.id: elapsed for e, elapsed in timeline}
    assert by_id[1] == "+0h 00m"
    assert by_id[2] == "+1h 30m"
    assert by_id[3] == "+0h 00m"
    assert by_id[4] == "+6h 15m"


def test_database_perfume_notes_crud_cascade_and_profile_isolation(tmp_path: Path):
    """CRUD perfume_notes, ON DELETE SET NULL dla sesji, ON DELETE CASCADE dla perfuma i izolacja profili."""
    db = PerfumeDatabase(tmp_path / "notes.db")
    p1 = db.add_perfume(Perfume(name="Dior Sauvage", list_type="owned"))
    p2 = db.add_perfume(Perfume(name="Bleu de Chanel", list_type="owned"))
    assert p1.id is not None and p2.id is not None

    sess = db.create_ranking_session(
        RankingSession(
            status="active",
            group_size=2,
            items=[
                RankingSessionItem(perfume_id=p1.id, slot_index=0, spot_label="Lewy"),
                RankingSessionItem(perfume_id=p2.id, slot_index=1, spot_label="Prawy"),
            ],
        )
    )
    assert sess.id is not None

    n1 = db.add_perfume_note(
        p1.id,
        "Aplikacja na lewy nadgarstek",
        entry_type="start",
        created_at="2026-12-13T09:00:00",
        session_id=sess.id,
    )
    n2 = db.add_perfume_note(
        p1.id,
        "Mocno czuć ambroksan",
        entry_type="projection",
        created_at="2026-12-13T11:15:00",
        session_id=sess.id,
    )
    assert n1.id is not None and n2.id is not None

    listed = db.list_perfume_notes(p1.id)
    assert len(listed) == 2
    assert listed[0].id == n2.id  # najnowsza na górze
    assert listed[1].id == n1.id

    counts = db.count_perfume_notes_by_ids([p1.id, p2.id], since_iso="2026-12-13")
    assert counts == {p1.id: 2}

    # Edycja
    assert db.update_perfume_note(n2.id, "Złagodniał, blisko skóry", entry_type="drydown", created_at="2026-12-13T13:00:00")
    updated = db.list_perfume_notes(p1.id)[0]
    assert updated.content == "Złagodniał, blisko skóry"
    assert updated.entry_type == "drydown"
    assert updated.created_at == "2026-12-13T13:00:00"

    # Usunięcie sesji Areny zachowuje notatki (ON DELETE SET NULL)
    assert db.delete_ranking_session(sess.id)
    after_sess_del = db.list_perfume_notes(p1.id)
    assert len(after_sess_del) == 2
    assert all(e.session_id is None for e in after_sess_del)

    # Izolacja profili
    prof2 = db.create_profile("Drugi")
    db.set_active_profile(prof2.id)
    assert db.list_perfume_notes(p1.id) == []

    # Powrót i usunięcie notatki oraz kaskadowe usunięcie perfuma
    db.set_active_profile(1)
    assert db.delete_perfume_note(n2.id)
    assert len(db.list_perfume_notes(p1.id)) == 1
    db.delete_perfume(p1.id)
    assert db.list_perfume_notes(p1.id) == []


def test_gui_notes_timeline_in_detail_panel_and_arena(tmp_path: Path):
    """Test GUI: dodawanie wpisów osi czasu w panelu szczegółów oraz automatyczny zapis startu w Arenie."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from src.ui.main_window import MainWindow  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    db = PerfumeDatabase(tmp_path / "notes_gui.db")
    p1 = db.add_perfume(Perfume(name="PDM Layton", list_type="owned"))
    db.add_perfume(Perfume(name="Dior Homme", list_type="owned"))
    db.add_perfume(Perfume(name="Xerjoff Naxos", list_type="owned"))
    db.add_perfume(Perfume(name="YSL Tuxedo", list_type="owned"))
    assert p1.id is not None

    win = MainWindow(db=db)
    try:
        # 1. Panel szczegółów: dodaj Start aplikacji i obserwację projekcji
        panel = win._detail_panel
        panel.set_perfume(p1)
        app.processEvents()
        panel.notes_timeline._on_log_start_clicked()
        panel.notes_timeline._input_edit.setText("Świetna projekcja w biurze")
        panel.notes_timeline._on_add_note_clicked()
        app.processEvents()

        saved_notes = db.list_perfume_notes(p1.id)
        assert len(saved_notes) == 2
        assert saved_notes[1].entry_type == "start"
        assert "projekcja" in saved_notes[0].content

        # 2. Arena Testów: zapisanie testu w toku po włączeniu opcji dopisuje wpisy startowe ze strefą
        win._switch_page(6)
        app.processEvents()
        arena = win._ranking_tab
        arena._chk_log_start.setChecked(True)
        arena._save_as_active_session()
        app.processEvents()

        # Każdy z 4 perfumów z czwórki powinien mieć wpis startowy powiązany z sesją
        for it in arena._current_items:
            notes = db.list_perfume_notes(it.perfume_id)
            assert any(e.entry_type == "start" and "Start testu w Arenie" in e.content for e in notes)
        assert "🕒" in arena._slot_cards[0]._btn_timeline.text()
    finally:
        win.close()
        app.processEvents()
