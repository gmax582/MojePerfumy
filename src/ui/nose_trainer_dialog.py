"""Dialog Trenera Nosa & Quizu Kolekcji (pytania wyboru oraz tryb „Zgadnij z blottera”)."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.models import Perfume
from src.nose_trainer import BlindGuessCard, QuizQuestion, build_blind_guess_card, generate_quiz_question
from src.ui.theme import DARK_PALETTE, ThemePalette
from src.ui.widgets import clear_layout_widgets, set_plain_text_format, show_plain_message


class NoseTrainerDialog(QDialog):
    """Quiz wiedzy o własnej kolekcji i ślepe zgadywanie ze stopniowymi podpowiedziami."""

    def __init__(
        self,
        owned_perfumes: Sequence[Perfume],
        *,
        get_setting_cb: Callable[[str, str], str] | None = None,
        set_setting_cb: Callable[[str, str], None] | None = None,
        profile_id: int | None = None,
        on_jump_perfume: Callable[[int], None] | None = None,
        palette: ThemePalette = DARK_PALETTE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🎓 Trener Nosa & Quiz Kolekcji")
        self.resize(620, 460)
        self._owned = list(owned_perfumes)
        self._get_setting = get_setting_cb
        self._set_setting = set_setting_cb
        self._on_jump_perfume = on_jump_perfume
        self._palette = palette
        self._stats_key = f"quiz_stats_p{int(profile_id)}" if profile_id is not None else "quiz_stats"
        self._hits, self._total, self._cat_stats = self._load_stats()
        self._streak = 0
        self._recent_titles: list[str] = []
        self._current_q: QuizQuestion | None = None
        self._last_quiz_perfume_id: int | None = None
        self._option_buttons: list[QPushButton] = []
        self._current_card: BlindGuessCard | None = None
        self._revealed_clues = 0
        self._answer_revealed = False
        self._blind_graded = False
        self._build_ui()
        self._next_question()
        self._next_blind_card()

    def _load_stats(self) -> tuple[int, int, dict[str, list[int]]]:
        if self._get_setting is None:
            return 0, 0, {}
        raw = (self._get_setting(self._stats_key, "") or "").strip()
        try:
            data = json.loads(raw) if raw else {}
            cats = data.get("cats") if isinstance(data.get("cats"), dict) else {}
            clean_cats = {
                str(k): [int(v[0]), int(v[1])]
                for k, v in cats.items()
                if isinstance(v, list) and len(v) == 2
            }
            return int(data.get("hits", 0)), int(data.get("total", 0)), clean_cats
        except (ValueError, TypeError):
            return 0, 0, {}

    def _score_summary_text(self) -> str:
        pct = f" ({round((self._hits / self._total) * 100)}%)" if self._total > 0 else ""
        streak_txt = f" · 🔥 {self._streak}" if self._streak >= 2 else ""
        return f"Wynik łączny: {self._hits} / {self._total}{pct}{streak_txt}"

    def _cat_stats_text(self) -> str:
        labels = (
            ("note", "Nuty"),
            ("accord", "Akordy"),
            ("perfumer", "Perfumiarze"),
            ("year", "Rok"),
            ("blind", "Blotter"),
        )
        parts = []
        for k, lbl in labels:
            bucket = self._cat_stats.get(k)
            if bucket and bucket[1] > 0:
                parts.append(f"{lbl}: {bucket[0]}/{bucket[1]}")
            else:
                parts.append(f"{lbl}: —")
        return "Skuteczność wg kategorii: " + " · ".join(parts)

    def _save_stats(self) -> None:
        if self._set_setting is not None:
            self._set_setting(
                self._stats_key,
                json.dumps({"hits": self._hits, "total": self._total, "cats": self._cat_stats}),
            )
        self._score_lbl.setText(self._score_summary_text())
        if hasattr(self, "_cat_stats_lbl"):
            self._cat_stats_lbl.setText(self._cat_stats_text())

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        hdr = QLabel("🎓 Trener Nosa & Quiz Kolekcji")
        hdr.setProperty("sectionTitle", True)
        self._score_lbl = QLabel(self._score_summary_text())
        self._score_lbl.setProperty("muted", True)
        btn_reset = QPushButton("↺ Resetuj wynik")
        btn_reset.setAutoDefault(False)
        btn_reset.clicked.connect(self._reset_stats)
        top.addWidget(hdr, 1)
        top.addWidget(self._score_lbl)
        top.addWidget(btn_reset)
        root.addLayout(top)

        self._cat_stats_lbl = set_plain_text_format(QLabel(self._cat_stats_text()))
        self._cat_stats_lbl.setProperty("muted", True)
        root.addWidget(self._cat_stats_lbl)

        self._tabs = QTabWidget()

        # Tab 1: Quiz
        t_quiz = QWidget()
        ql = QVBoxLayout(t_quiz)
        cat_row = QHBoxLayout()
        cat_row.addWidget(QLabel("Kategoria:"))
        self._cat_combo = QComboBox()
        self._cat_combo.addItem("Wszystkie", "")
        self._cat_combo.addItem("Nuty", "note")
        self._cat_combo.addItem("Akordy", "accord")
        self._cat_combo.addItem("Perfumiarze", "perfumer")
        self._cat_combo.addItem("Rok premiery", "year")
        self._cat_combo.currentIndexChanged.connect(self._next_question)
        cat_row.addWidget(self._cat_combo)
        cat_row.addStretch()
        ql.addLayout(cat_row)
        self._q_lbl = set_plain_text_format(QLabel(""))
        self._q_lbl.setWordWrap(True)
        self._q_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        ql.addWidget(self._q_lbl)
        self._opts_box = QVBoxLayout()
        ql.addLayout(self._opts_box)
        self._feedback_lbl = set_plain_text_format(QLabel(""))
        self._feedback_lbl.setWordWrap(True)
        ql.addWidget(self._feedback_lbl)
        ql.addStretch()
        q_btns = QHBoxLayout()
        self._btn_quiz_jump = QPushButton("👁 Pokaż zapach")
        self._btn_quiz_jump.setAutoDefault(False)
        self._btn_quiz_jump.clicked.connect(self._jump_quiz_perfume)
        self._btn_quiz_jump.hide()
        btn_next = QPushButton("➡ Następne pytanie (Enter)")
        btn_next.setProperty("variant", "primary")
        btn_next.setAutoDefault(False)
        btn_next.clicked.connect(self._next_question)
        q_btns.addWidget(self._btn_quiz_jump)
        q_btns.addWidget(btn_next, 1)
        ql.addLayout(q_btns)
        self._tabs.addTab(t_quiz, "❓ Quiz kolekcji")

        # Tab 2: Zgadnij z blottera
        t_blind = QWidget()
        bl = QVBoxLayout(t_blind)
        self._clues_lbl = set_plain_text_format(QLabel(""))
        self._clues_lbl.setWordWrap(True)
        bl.addWidget(self._clues_lbl, 1)
        brow = QHBoxLayout()
        self._btn_clue = QPushButton("💡 Kolejna podpowiedź (Spacja)")
        self._btn_clue.setAutoDefault(False)
        self._btn_clue.clicked.connect(self._reveal_next_clue)
        self._btn_rev = QPushButton("👁 Odsłoń zapach (Enter)")
        self._btn_rev.setProperty("variant", "primary")
        self._btn_rev.setAutoDefault(False)
        self._btn_rev.clicked.connect(self._reveal_answer)
        btn_new = QPushButton("🎲 Nowa zagadka")
        btn_new.setAutoDefault(False)
        btn_new.clicked.connect(self._next_blind_card)
        brow.addWidget(self._btn_clue)
        brow.addWidget(self._btn_rev)
        brow.addWidget(btn_new)
        bl.addLayout(brow)

        grade_row = QHBoxLayout()
        self._btn_blind_hit = QPushButton("✓ Zgadłem")
        self._btn_blind_hit.setAutoDefault(False)
        self._btn_blind_hit.clicked.connect(lambda: self._grade_blind(True))
        self._btn_blind_hit.hide()
        self._btn_blind_miss = QPushButton("✕ Nie tym razem")
        self._btn_blind_miss.setAutoDefault(False)
        self._btn_blind_miss.clicked.connect(lambda: self._grade_blind(False))
        self._btn_blind_miss.hide()
        self._btn_blind_jump = QPushButton("👁 Pokaż zapach")
        self._btn_blind_jump.setAutoDefault(False)
        self._btn_blind_jump.clicked.connect(self._jump_blind_perfume)
        self._btn_blind_jump.hide()
        grade_row.addWidget(self._btn_blind_hit)
        grade_row.addWidget(self._btn_blind_miss)
        grade_row.addStretch()
        grade_row.addWidget(self._btn_blind_jump)
        bl.addLayout(grade_row)
        self._tabs.addTab(t_blind, "🕵 Zgadnij z blottera")

        root.addWidget(self._tabs, 1)
        for num in range(1, 5):
            sc = QShortcut(QKeySequence(str(num)), self)
            sc.activated.connect(lambda i=num - 1: self._on_number_shortcut(i))
        sc_enter = QShortcut(QKeySequence("Return"), self)
        sc_enter.activated.connect(self._on_enter_shortcut)
        sc_num_enter = QShortcut(QKeySequence("Enter"), self)
        sc_num_enter.activated.connect(self._on_enter_shortcut)
        sc_space = QShortcut(QKeySequence("Space"), self)
        sc_space.activated.connect(self._on_space_shortcut)
        btns = QHBoxLayout()
        btns.addStretch()
        btn_close = QPushButton("Zamknij")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

    def _reset_stats(self) -> None:
        from PySide6.QtWidgets import QMessageBox  # noqa: PLC0415

        if self._total > 0:
            reply = show_plain_message(
                self,
                "Resetuj statystyki quizu",
                f"Czy na pewno wyzerować zapisany wynik ({self._hits} / {self._total})?",
                icon=QMessageBox.Icon.Question,
                buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                default_button=QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self._hits = 0
        self._total = 0
        self._streak = 0
        self._cat_stats.clear()
        self._save_stats()

    def _on_number_shortcut(self, idx: int) -> None:
        if self._tabs.currentIndex() == 0 and self._current_q is not None and 0 <= idx < len(self._current_q.options):
            self._answer(idx)
        elif self._tabs.currentIndex() == 1 and self._answer_revealed and not self._blind_graded:
            if idx == 0:
                self._grade_blind(True)
            elif idx == 1:
                self._grade_blind(False)

    def _on_space_shortcut(self) -> None:
        if self._tabs.currentIndex() == 1 and self._current_card is not None and not self._answer_revealed:
            self._reveal_next_clue()

    def _on_enter_shortcut(self) -> None:
        if self._tabs.currentIndex() == 0:
            if self._current_q is not None:
                self._feedback_lbl.setText("Wybierz odpowiedź (1–4), zanim przejdziesz dalej.")
                return
            self._next_question()
        elif not self._answer_revealed and self._current_card is not None:
            self._reveal_answer()
        else:
            self._next_blind_card()

    def _jump_quiz_perfume(self) -> None:
        if self._on_jump_perfume is not None and self._last_quiz_perfume_id is not None:
            self._on_jump_perfume(int(self._last_quiz_perfume_id))
            self.accept()

    def _next_question(self) -> None:
        clear_layout_widgets(self._opts_box)
        self._option_buttons = []
        self._last_quiz_perfume_id = None
        if hasattr(self, "_btn_quiz_jump"):
            self._btn_quiz_jump.hide()
        self._feedback_lbl.clear()
        self._feedback_lbl.setStyleSheet("")
        cat = str(self._cat_combo.currentData() or "") if hasattr(self, "_cat_combo") else ""
        self._current_q = generate_quiz_question(self._owned, category=cat)
        if self._current_q is None:
            msg = (
                "Brak wystarczających danych dla wybranej kategorii — wybierz „Wszystkie” lub uzupełnij metadane."
                if cat
                else "Dodaj co najmniej 2 perfumy z nutami/akordami, aby wygenerować quiz."
            )
            self._q_lbl.setText(msg)
            return
        self._q_lbl.setText(self._current_q.prompt)
        for idx, opt in enumerate(self._current_q.options):
            btn = QPushButton(f"{idx + 1}. {opt}")
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _=False, i=idx: self._answer(i))
            self._opts_box.addWidget(btn)
            self._option_buttons.append(btn)

    def _answer(self, idx: int) -> None:
        q = self._current_q
        if q is None:
            return
        self._total += 1
        cat_bucket = self._cat_stats.setdefault(q.category, [0, 0])
        cat_bucket[1] += 1
        correct = q.correct_index
        pal = self._palette
        for b_idx, btn in enumerate(self._option_buttons):
            btn.setEnabled(False)
            if b_idx == correct:
                btn.setStyleSheet(
                    f"background-color: {pal.surface_alt}; color: {pal.success}; border: 2px solid {pal.success}; font-weight: 700;"
                )
            elif b_idx == idx:
                btn.setStyleSheet(
                    f"background-color: {pal.surface_alt}; color: {pal.danger}; border: 2px solid {pal.danger};"
                )
        if idx == correct:
            self._hits += 1
            self._streak += 1
            cat_bucket[0] += 1
            self._feedback_lbl.setStyleSheet(f"color: {pal.success}; font-weight: 600;")
            self._feedback_lbl.setText(f"✓ Brawo! {q.explanation}")
        else:
            self._streak = 0
            self._feedback_lbl.setStyleSheet(f"color: {pal.danger}; font-weight: 600;")
            self._feedback_lbl.setText(f"✕ Nie tym razem. {q.explanation}")
        self._save_stats()
        self._last_quiz_perfume_id = q.perfume_id
        if hasattr(self, "_btn_quiz_jump") and self._on_jump_perfume is not None and self._last_quiz_perfume_id is not None:
            self._btn_quiz_jump.show()
        self._current_q = None

    def _grade_blind(self, hit: bool) -> None:
        if self._blind_graded or self._current_card is None:
            return
        self._blind_graded = True
        self._total += 1
        cat_bucket = self._cat_stats.setdefault("blind", [0, 0])
        cat_bucket[1] += 1
        if hit:
            self._hits += 1
            self._streak += 1
            cat_bucket[0] += 1
        else:
            self._streak = 0
        self._save_stats()
        self._btn_blind_hit.setEnabled(False)
        self._btn_blind_miss.setEnabled(False)

    def _jump_blind_perfume(self) -> None:
        if self._on_jump_perfume is not None and self._current_card is not None and self._current_card.perfume.id is not None:
            self._on_jump_perfume(int(self._current_card.perfume.id))
            self.accept()

    def _next_blind_card(self) -> None:
        card = build_blind_guess_card(self._owned)
        if card is not None and len(self._owned) > 1 and self._recent_titles:
            for _ in range(4):
                if card.perfume.display_title not in self._recent_titles[-3:]:
                    break
                alt = build_blind_guess_card(self._owned)
                if alt is not None:
                    card = alt
        self._current_card = card
        if card is not None:
            self._recent_titles.append(card.perfume.display_title)
            self._recent_titles = self._recent_titles[-5:]
        self._revealed_clues = 1
        self._answer_revealed = False
        self._blind_graded = False
        if hasattr(self, "_btn_clue"):
            self._btn_clue.setEnabled(self._current_card is not None and len(self._current_card.clues) > 1)
        if hasattr(self, "_btn_rev"):
            self._btn_rev.setEnabled(self._current_card is not None)
        for attr in ("_btn_blind_hit", "_btn_blind_miss", "_btn_blind_jump"):
            if hasattr(self, attr):
                getattr(self, attr).hide()
                getattr(self, attr).setEnabled(True)
        self._render_clues()

    def _reveal_next_clue(self) -> None:
        if self._current_card is not None and not self._answer_revealed:
            self._revealed_clues = min(len(self._current_card.clues), self._revealed_clues + 1)
            self._render_clues()
            if hasattr(self, "_btn_clue"):
                self._btn_clue.setEnabled(self._revealed_clues < len(self._current_card.clues))

    def _reveal_answer(self) -> None:
        if self._current_card is not None:
            self._answer_revealed = True
            if hasattr(self, "_btn_clue"):
                self._btn_clue.setEnabled(False)
            if hasattr(self, "_btn_rev"):
                self._btn_rev.setEnabled(False)
            for attr in ("_btn_blind_hit", "_btn_blind_miss"):
                if hasattr(self, attr):
                    getattr(self, attr).show()
            if hasattr(self, "_btn_blind_jump") and self._on_jump_perfume is not None and self._current_card.perfume.id is not None:
                self._btn_blind_jump.show()
            bullets = "\n".join(f"• {c}" for c in self._current_card.clues)
            self._clues_lbl.setText(f"{bullets}\n\n🎉 Odpowiedź: {self._current_card.perfume.display_title}")

    def _render_clues(self) -> None:
        if self._current_card is None:
            self._clues_lbl.setText("Brak perfum w kolekcji.")
            return
        total_c = len(self._current_card.clues)
        shown = self._current_card.clues[: self._revealed_clues]
        self._clues_lbl.setText(f"Podpowiedź {self._revealed_clues}/{total_c}:\n\n" + "\n".join(f"• {c}" for c in shown))
