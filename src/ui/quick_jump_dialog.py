"""Globalna paleta poleceń i szybkiego skoku (Ctrl+K) po wszystkich listach i akcjach."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.collection_filter import _compile_exclude_patterns, normalize_search_text
from src.models import LIST_TYPE_LABELS, Perfume

if TYPE_CHECKING:
    from src.ranking_engine import PerfumeRatingStats

_MAX_PERFUME_RESULTS = 100
_DEFAULT_HINT = (
    "↑↓ Nawigacja · Enter = Otwórz · Shift+Enter = 🧴 Noszenie · Alt+Enter = ⚔/🛒 · Ctrl+O = Link · Ctrl+D = Zamienniki · Ctrl+C = Kopiuj · > = komendy · @mam/@wl/@sklep"
)
_FEATURED_CMD_KEYS = frozenset(
    {
        "cmd:sotd",
        "cmd:arena_new",
        "cmd:cart",
        "cmd:deals",
        "cmd:ledger",
        "cmd:collection",
        "cmd:wishlist",
        "cmd:shops",
    }
)

_QUICK_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("cmd:collection", "🧴 Przejdź do Mojej Kolekcji", "kolekcja owned flakony lista główna"),
    ("cmd:quick_add", "＋ Dodaj perfum (szybkie dodawanie Ctrl+N)", "dodaj perfum nowy flakon quick add ctrl+n"),
    ("cmd:log_wear", "🧴 Zaloguj aplikację teraz", "zaloguj aplikację noszenie psiknij dzisiaj start"),
    ("cmd:wishlist", "☆ Przejdź do Listy Życzeń", "życzenia wishlist zakupy lista"),
    ("cmd:shops", "🏪 Przejdź do zakładki Sklepy", "sklepy oferty cennik sprzedawca"),
    ("cmd:add_shop", "🏪 Dodaj nowy sklep", "dodaj nowy sklep sprzedawca utwórz"),
    ("cmd:ph_import", "🛒 Import z PerfumeHub", "import perfumehub ph katalog warianty"),
    ("cmd:sync_frag", "🔄 Auto-Sync Fragrantica", "sync fragrantica synchronizuj odśwież pobierz dane"),
    ("cmd:sync_parf", "🔄 Auto-Sync Parfumo", "sync parfumo synchronizuj odśwież pobierz dane"),
    ("cmd:profile_compare", "⇄ Porównanie profili domowników", "porównanie profili domownicy prezenty"),
    ("cmd:sotd", "✨ Co dziś nałożyć? (Doradca Dnia SOTD)", "doradca dnia sotd nałożyć losuj"),
    ("cmd:capsules", "🧳 Garderoba kapsułowa, Taca Miesiąca i wyjazd", "kapsuła taca wyjazd bagaż podróż"),
    ("cmd:arena_new", "⚔️ Arena Testów — wylosuj nową czwórkę", "arena test czwórka para ranking"),
    ("cmd:cart", "🛒 Koszyk i planer zakupów budżetowych", "koszyk zakupy budżet sklep zamówienie"),
    ("cmd:order_opt", "🧮 Optymalizator podziału zamówienia (Multi-Shop)", "optymalizator wysyłka podział sklep"),
    ("cmd:deals", "🔥 Centrum Okazji & Strażnik Cen (ATL / alerty)", "okazje alerty spadki ceny atl"),
    ("cmd:ledger", "💰 Księga Transakcji & Cost-Per-Wear", "księga transakcje koszt noszenie paczki batch"),
    ("cmd:taste_map", "🧬 DNA Gustu, Mapa Kolekcji 2D i predyktor", "dna gust mapa 2d pca predyktor"),
    ("cmd:decant_studio", "🧪 Kreator Straganu, Rozlewek i Rezerwacji", "stragan rozlewka dekant rezerwacje"),
    ("cmd:pocket", "📱 Kieszonkowy katalog HTML / Telefon (LAN)", "telefon html offline lan perfumeria"),
    ("cmd:tournament", "🏆 Turniej pucharowy 4/8/16/32", "turniej drabinka puchar mistrzostwa"),
    ("cmd:dupes", "🔍 Wyszukiwarka tańszych zamienników i klonów", "zamienniki klony dupe alternatywy taniej"),
    ("cmd:shelf", "🪞 Wirtualna półka / galeria flakonów", "półka galeria flakony plakat png"),
    ("cmd:wrapped", "✨ Rocznik kolekcjonera (Perfume Wrapped)", "rocznik wrapped podsumowanie roku kwartał"),
    ("cmd:atlas", "🧭 Atlas nut, materiałów i perfumiarzy", "atlas nuty materiały perfumiarze graf"),
    ("cmd:quiz", "🎓 Trener nosa i quiz kolekcji", "quiz trener nosa zgadnij blotter"),
    ("cmd:calendar_ics", "📅 Eksport kalendarza rotacji (.ics)", "kalendarz ics icalendar rotacja harmonogram"),
    ("cmd:batches", "🧴 Dziennik maceracji, batchy i wieku PAO", "batch maceracja partia reformulacja wiek"),
    ("cmd:layering_lab", "🧪 Laboratorium przepisów layeringu", "layering przepis receptura mieszanka"),
    ("cmd:gifts", "🎁 Asystent prezentowy (dla osoby spoza bazy)", "prezent upominek gift ankieta"),
    ("cmd:tabular_import", "📥 Import CSV / TSV / XLSX z mapowaniem kolumn", "import csv tsv xlsx excel arkusz"),
    ("cmd:auditor", "🏥 Audytor jakości i higieny danych", "audyt higiena zdrowie duplikaty naprawa"),
    ("cmd:labels", "🏷 Generator etykiet na odlewki (PDF / PNG)", "etykiety druk pdf a4 odlewki"),
    ("cmd:declutter", "🧹 Przegląd kolekcji — co sprzedać lub oddać?", "declutter sprzedać oddać zapomniane rotacja"),
    ("cmd:wear_log", "📅 Dziennik noszenia i kalendarz aplikacji", "dziennik noszenie kalendarz historia aplikacje"),
    ("cmd:stats", "📊 Przejdź do Statystyk kolekcji", "statystyki wykresy noszenie budżet"),
    ("cmd:bulk_import", "📥 Wklej i Dodaj (import listy tekstowej)", "wklej dodaj lista tekstowa import bulk"),
    ("cmd:discovery", "🧭 Odkrywca nowych zapachów", "odkrywca szukaj nowe zapachy discovery"),
    ("cmd:profiles", "👥 Zarządzaj profilami domowników", "profile konta pin domownicy przełącz"),
    ("cmd:diagnostics", "🛠 Logi, diagnostyka i czyszczenie bazy", "logi diagnostyka backup vacuum zdjęcia"),
    ("cmd:logout", "🚪 Wyloguj / przełącz profil", "wyloguj zmień profil ekran startowy"),
    ("cmd:export", "📤 Eksport i Kopia Zapasowa (JSON / .db / PNG)", "eksport backup kopia json db png"),
    ("cmd:theme", "🌗 Przełącz motyw jasny / ciemny", "motyw ciemny jasny theme"),
)


class QuickJumpDialog(QDialog):
    """Lekkie okno Ctrl+K do błyskawicznego skoku do dowolnego perfuma (w tym po nucie/akordzie) lub akcji."""

    def __init__(
        self,
        perfumes: Sequence[Perfume],
        *,
        recent_perfume_ids: Sequence[int] = (),
        recent_cmd_keys: Sequence[str] = (),
        arena_stats_by_id: Mapping[int, PerfumeRatingStats] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("🔎 Szybki skok i polecenia (Ctrl+K)")
        self.resize(620, 480)
        self._perfumes = list(perfumes)
        self._recent_rank = {int(pid): idx for idx, pid in enumerate(recent_perfume_ids)}
        self._recent_cmd_keys = [str(k) for k in recent_cmd_keys if k]
        self._arena_stats = arena_stats_by_id or {}
        self.selected_action: tuple[str, object] | None = None  # ("perfume", Perfume) | ("cmd", str) | ("wear_today"|"send_arena"|"add_cart", Perfume)

        self._cmd_entries: list[tuple[str, str, str]] = [
            (cmd_key, label, normalize_search_text(f"{label} {keywords}"))
            for cmd_key, label, keywords in _QUICK_COMMANDS
        ]
        self._perfume_entries: list[tuple[Perfume, str, str, str, str]] = []
        for p in self._perfumes:
            scope = (
                f"Sklep: {p.shop_name}"
                if (p.list_type == "shop" and p.shop_name)
                else LIST_TYPE_LABELS.get(p.list_type, p.list_type)
            )
            tier_txt = f" [Tier {p.tier}]" if p.tier else ""
            meta_bits = [b for b in (p.volume, p.item_kind) if b]
            if p.list_type in ("shop", "wishlist"):
                from src.models import effective_offer_price_per_100ml, effective_pln_price  # noqa: PLC0415

                pr_pln = effective_pln_price(p)
                p100 = effective_offer_price_per_100ml(p)
                if pr_pln is not None and pr_pln > 0:
                    pr_str = f"{pr_pln:.0f} zł"
                    if p100 is not None and p100 > 0:
                        pr_str += f" · {p100:.0f}/100ml"
                    meta_bits.append(pr_str)
                elif p100 is not None and p100 > 0:
                    meta_bits.append(f"PH ~{p100:.0f}/100ml")
            if p.user_rating > 0:
                meta_bits.append(f"★{p.user_rating:.1f}")
            st = self._arena_stats.get(int(p.id)) if p.id is not None else None
            if st is not None and st.sessions_count > 0:
                meta_bits.append(f"⚔{st.display_score}")
            if p.list_type == "owned" and p.remaining_pct is not None:
                pct = int(p.remaining_pct)
                meta_bits.append("🫙0%" if pct == 0 else f"💧{pct}%")
            meta_txt = f" ({' · '.join(meta_bits)})" if meta_bits else ""
            label = f"🧴 {p.display_title}{tier_txt}{meta_txt}  —  {scope}"
            title_norm = normalize_search_text(p.display_title)
            primary_hay = normalize_search_text(f"{p.display_title} {p.brand} {scope} {' '.join(p.user_tags)}")
            from src.collection_filter import build_search_haystack  # noqa: PLC0415

            full_hay = build_search_haystack(p)
            self._perfume_entries.append((p, label, title_norm, primary_hay, full_hay))

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setPlaceholderText("Szukaj nazwy, marki, nosa, nuty, -wyklucz, @mam/@wl/@sklep lub >komenda...")
        self.search_edit.textChanged.connect(self._populate)
        self.search_edit.returnPressed.connect(self._accept_current)
        root.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("CandidateList")
        self.list_widget.itemActivated.connect(self._on_item_activated)
        self.list_widget.currentRowChanged.connect(lambda _r: self._restore_hint())
        self.search_edit.installEventFilter(self)
        self.list_widget.installEventFilter(self)
        root.addWidget(self.list_widget, 1)

        self._hint_lbl = QLabel(_DEFAULT_HINT)
        self._hint_lbl.setProperty("muted", True)
        self._hint_lbl.setStyleSheet("font-size: 11px; background: transparent;")
        root.addWidget(self._hint_lbl)

        self._populate("")
        self.search_edit.setFocus()

    def _restore_hint(self) -> None:
        cur = self.list_widget.currentItem() if hasattr(self, "list_widget") else None
        data = cur.data(Qt.ItemDataRole.UserRole) if cur is not None else None
        if isinstance(data, tuple) and len(data) == 2:
            if data[0] == "cmd":
                self._hint_lbl.setText("↑↓ Nawigacja · Enter = Uruchom polecenie · > = tylko komendy · @mam / @wl / @sklep")
                return
            if data[0] == "perfume":
                lt = getattr(data[1], "list_type", "owned")
                if lt == "owned":
                    self._hint_lbl.setText(
                        "Enter = Otwórz · Shift+Enter = 🧴 Noszenie · Alt+Enter = ⚔ Arena · Ctrl+O = Link · Ctrl+D = 🔍 Zamienniki · Ctrl+C = Kopiuj"
                    )
                    return
                if lt == "wishlist":
                    self._hint_lbl.setText(
                        "Enter = Otwórz · Shift+Enter = 🧴 Noszenie · Alt+Enter = ⚔ Arena · Ctrl+O = Link · Ctrl+D = 🔍 Zamienniki · Ctrl+C = Kopiuj"
                    )
                    return
                if lt == "shop":
                    self._hint_lbl.setText(
                        "Enter = Otwórz · Alt+Enter = 🛒 Koszyk · Ctrl+O = Link · Ctrl+D = 🔍 Zamienniki · Ctrl+C = Kopiuj"
                    )
                    return
        self._hint_lbl.setText(_DEFAULT_HINT)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if (
            obj in (self.search_edit, self.list_widget)
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
        ):
            if (
                event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            ):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    data = cur.data(Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and len(data) == 2 and data[0] == "perfume":
                        target_p = data[1]
                        if getattr(target_p, "list_type", "owned") in ("owned", "wishlist"):
                            self.selected_action = ("wear_today", target_p)
                            self.accept()
                            return True
                        self._hint_lbl.setText("ℹ Szybkie logowanie noszenia działa dla Kolekcji i Listy Życzeń.")
                        return True
                    self._hint_lbl.setText("ℹ Wybierz perfum z Kolekcji lub Listy Życzeń, aby zalogować noszenie.")
                    return True
            if (
                event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
            ):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    data = cur.data(Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and len(data) == 2 and data[0] == "perfume":
                        target_p = data[1]
                        lt = getattr(target_p, "list_type", "owned")
                        if lt in ("owned", "wishlist"):
                            self.selected_action = ("send_arena", target_p)
                            self.accept()
                            return True
                        if lt == "shop":
                            self.selected_action = ("add_cart", target_p)
                            self.accept()
                            return True
                    self._hint_lbl.setText("ℹ Wybierz perfum, aby wysłać go do Areny lub Koszyka.")
                    return True
            if (
                event.key() == Qt.Key.Key_C
                and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                and not (obj is self.search_edit and self.search_edit.hasSelectedText())
            ):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    data = cur.data(Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and len(data) == 2 and data[0] == "perfume":
                        from PySide6.QtWidgets import QApplication  # noqa: PLC0415

                        target_p = data[1]
                        cb = QApplication.clipboard()
                        if cb is not None:
                            cb.setText(target_p.display_title)
                        self._hint_lbl.setText(f"📋 Skopiowano do schowka: {target_p.display_title}")
                        return True
            if (
                event.key() == Qt.Key.Key_O
                and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            ):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    data = cur.data(Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and len(data) == 2 and data[0] == "perfume":
                        target_p = data[1]
                        link = getattr(target_p, "primary_link", "") or ""
                        if link:
                            from src.enrichment import open_external_url  # noqa: PLC0415

                            open_external_url(link)
                            self._hint_lbl.setText(f"↗ Otwarto link dla: {target_p.display_title}")
                            return True
                        self._hint_lbl.setText("ℹ Ten zapach nie ma jeszcze przypisanego linku zewnętrznego.")
                        return True
            if (
                event.key() == Qt.Key.Key_D
                and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            ):
                cur = self.list_widget.currentItem()
                if cur is not None:
                    data = cur.data(Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and len(data) == 2 and data[0] == "perfume":
                        self.selected_action = ("dupe_finder", data[1])
                        self.accept()
                        return True
            if obj is self.search_edit and event.key() in (
                Qt.Key.Key_Up,
                Qt.Key.Key_Down,
                Qt.Key.Key_PageUp,
                Qt.Key.Key_PageDown,
            ):
                self.list_widget.keyPressEvent(event)
                return True
        return super().eventFilter(obj, event)

    def _populate(self, raw_query: str) -> None:
        self._restore_hint()
        raw_s = (raw_query or "").strip()
        cmd_only = raw_s.startswith(">")
        cleaned = raw_s[1:].strip() if cmd_only else raw_s
        scope_filters: set[str] = set()
        shop_filters: list[str] = []
        cleaned_tokens: list[str] = []
        for tok in cleaned.split():
            low_tok = tok.casefold()
            if not cmd_only and low_tok in ("@mam", "@kolekcja", "@owned"):
                scope_filters.add("owned")
            elif not cmd_only and low_tok in ("@wl", "@zyczenia", "@życzenia", "@wishlist"):
                scope_filters.add("wishlist")
            elif not cmd_only and low_tok in ("@sklep", "@sklepy", "@shop"):
                scope_filters.add("shop")
            elif not cmd_only and low_tok.startswith("@") and len(low_tok) > 1:
                scope_filters.add("shop")
                shop_filters.append(normalize_search_text(tok[1:]))
            else:
                cleaned_tokens.append(tok)
        from src.collection_filter import parse_search_query  # noqa: PLC0415

        inc_tokens, exc_tokens = parse_search_query(" ".join(cleaned_tokens))
        exc_patterns = _compile_exclude_patterns(exc_tokens)

        self.list_widget.clear()

        def _match_tokens(hay: str) -> bool:
            if inc_tokens and not all(tok in hay for tok in inc_tokens):
                return False
            return not (exc_patterns and any(pat.search(hay) is not None for pat in exc_patterns))

        matched_cmds = (
            [(ck, lbl) for ck, lbl, hay in self._cmd_entries if _match_tokens(hay)]
            if not scope_filters
            else []
        )

        ranked_perfumes: list[tuple[int, int, str, Perfume]] = []
        if not cmd_only:
            full_q = " ".join(inc_tokens)
            for p, label, title_norm, primary_hay, full_hay in self._perfume_entries:
                if scope_filters and p.list_type not in scope_filters:
                    continue
                if shop_filters and p.list_type == "shop":
                    sn = normalize_search_text(p.shop_name or "")
                    if not any(sf in sn for sf in shop_filters):
                        continue
                if not _match_tokens(full_hay):
                    continue
                rec_pos = self._recent_rank.get(int(p.id), 9999) if p.id is not None else 9999
                if not full_q:
                    rank = 0 if rec_pos < 9999 else 2
                elif title_norm == full_q or title_norm.startswith(full_q):
                    rank = 0
                elif all(tok in primary_hay for tok in inc_tokens):
                    rank = 1
                else:
                    rank = 3
                ranked_perfumes.append((rank, rec_pos, label, p))
            ranked_perfumes.sort(key=lambda t: (t[0], t[1], t[2].casefold()))

        def _add_cmds(items: Sequence[tuple[str, str]]) -> None:
            for cmd_key, label in items:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, ("cmd", cmd_key))
                self.list_widget.addItem(it)

        def _add_perfumes(max_count: int = _MAX_PERFUME_RESULTS) -> int:
            added = 0
            for _rk, _rc, label, p in ranked_perfumes[:max_count]:
                it = QListWidgetItem(label)
                it.setData(Qt.ItemDataRole.UserRole, ("perfume", p))
                self.list_widget.addItem(it)
                added += 1
            return max(0, len(ranked_perfumes) - added)

        if cmd_only:
            if scope_filters:
                # Gdy użytkownik połączy '>' z '@scope', pokaż perfumy w tym zakresie lub podpowiedz komendy zamiast pustego ekranu
                overflow = _add_perfumes()
                if not ranked_perfumes:
                    _add_cmds([(ck, lbl) for ck, lbl, hay in self._cmd_entries if _match_tokens(hay)])
                    overflow = 0
            else:
                _add_cmds(matched_cmds)
                overflow = 0
        elif scope_filters:
            overflow = _add_perfumes()
        elif not inc_tokens and not exc_tokens:
            shown_recent_cmd_keys: set[str] = set()
            if self._recent_cmd_keys:
                cmd_map = dict(matched_cmds)
                for rck in self._recent_cmd_keys[:5]:
                    if rck in cmd_map:
                        it = QListWidgetItem(f"⏱ {cmd_map[rck]}")
                        it.setData(Qt.ItemDataRole.UserRole, ("cmd", rck))
                        self.list_widget.addItem(it)
                        shown_recent_cmd_keys.add(rck)
            recent_only = [t for t in ranked_perfumes if t[0] == 0]
            shown_recent = recent_only[:8]
            shown_recent_ids = {t[3].id for t in shown_recent if t[3].id is not None}
            if shown_recent:
                for _rk, _rc, label, p in shown_recent:
                    it = QListWidgetItem(label)
                    it.setData(Qt.ItemDataRole.UserRole, ("perfume", p))
                    self.list_widget.addItem(it)
            featured = [(ck, lbl) for ck, lbl in matched_cmds if ck in _FEATURED_CMD_KEYS and ck not in shown_recent_cmd_keys]
            rest_cmds = [(ck, lbl) for ck, lbl in matched_cmds if ck not in _FEATURED_CMD_KEYS and ck not in shown_recent_cmd_keys]
            _add_cmds(featured)
            _add_cmds(rest_cmds)
            if shown_recent:
                remaining = [t for t in ranked_perfumes if (t[3].id not in shown_recent_ids if t[3].id is not None else t not in shown_recent)]
                extra_slice = remaining[:20]
                for _rk, _rc, label, p in extra_slice:
                    it = QListWidgetItem(label)
                    it.setData(Qt.ItemDataRole.UserRole, ("perfume", p))
                    self.list_widget.addItem(it)
                overflow = max(0, len(remaining) - len(extra_slice))
            else:
                overflow = _add_perfumes(30)
        else:
            # Przy wpisywaniu frazy trafniejsze perfumy idą na górę przed ogólnymi komendami
            overflow = _add_perfumes()
            _add_cmds(matched_cmds)

        if overflow > 0:
            more = QListWidgetItem(f"… i jeszcze {overflow} wyników — doprecyzuj frazę wyszukiwania")
            more.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(more)

        if not cmd_only and not scope_filters and len(raw_s) >= 3 and not ranked_perfumes:
            it_own = QListWidgetItem(f"＋ Dodaj „{raw_s}” do Mojej Kolekcji i pobierz dane")
            it_own.setData(Qt.ItemDataRole.UserRole, ("quick_add_owned", raw_s))
            self.list_widget.addItem(it_own)
            it_wl = QListWidgetItem(f"☆ Dodaj „{raw_s}” na Listę Życzeń i pobierz dane")
            it_wl.setData(Qt.ItemDataRole.UserRole, ("quick_add_wishlist", raw_s))
            self.list_widget.addItem(it_wl)

        if self.list_widget.count() == 0:
            empty = QListWidgetItem("Brak pasujących perfum ani poleceń.")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(empty)
        else:
            self.list_widget.setCurrentRow(0)

    def _accept_current(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is not None:
            self._on_item_activated(cur)

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self.selected_action = data
            self.accept()
