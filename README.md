# ✦ MojePerfumy

Nowoczesna, wieloprofilowa aplikacja desktopowa w Pythonie (**PySide6** + **SQLite**) do zarządzania kolekcją perfum, układania rankingu metodą *drag & drop*, matematycznego rankingu w **Arenie Testów (Bradley-Terry / Plackett-Luce)**, śledzenia cen w sklepach i na **PerfumeHub.pl**, dziennika noszenia oraz wzbogacania danych z **Fragrantica**, **Parfumo** i **Scento API**.

## Najważniejsze funkcje

1. **Wieloprofilowość (`src/profiles.py`, `src/ui/profile_dialogs.py`)**
   - Osobne profile domowników z własnym motywem (*Dark Obsidian Gold* / *Light Ivory Atelier*), opcjonalnym PIN-em (PBKDF2-HMAC-SHA256 z ograniczeniem prób) oraz logiczną izolacją kolekcji, sklepów, sesji Areny i notatek (uwaga: PIN chroni dostęp w interfejsie aplikacji, ale nie szyfruje lokalnego pliku `.db`).
   - Porównywarka profili (wspólne zapachy, rekomendacje, pomysły na prezent) oraz kopiowanie perfum między profilami.

2. **Inteligentne czyszczenie nazw i wzbogacanie online (`src/name_cleaner.py`, `src/enrichment/`)**
   - Czyści wklejone listy ofert z numeracji, cen, pojemności i szumu sklepowego przy zachowaniu koncentracji (`EDP`/`EDT`/`Extrait`) i flankerów.
   - Pobiera równolegle dane z **Fragrantica.pl / .com**, **Parfumo** (w tym przez lokalny mostek HTTP + skrypt Tampermonkey `scripts/moje_perfumy_parfumo.user.js`), **PerfumeHub.pl** (ceny i przelicznik `zł / 100 ml`) oraz **Scento API**.
   - Obsługa własnych okładek flakonów (wklejanie ze schowka lub wybór pliku z dysku).

3. **Ranking jak klocki, filtry, zużycie i skróty klawiszowe**
   - Przeciąganie kart, przyciski `↑` / `↓` / `#1`, cofanie sortowania (`Ctrl+Z`), cofanie usunięcia (`↩ Cofnij` w powiadomieniu Toast) i szybki skok (`Ctrl+K`).
   - Śledzenie poziomu pozostałego płynu (`0–100%`) z filtrami *Kończy się (≤20%)* i *Puste flakony (0%)*.
   - Wielowyrazowe wyszukiwanie z wykluczaniem (`wanilia -oud`) + filtry Tieru (`S–D`), pory roku, pory dnia, płci, formy i statusu.

4. **Arena Testów i Profesjonalny Ranking (`src/ranking_engine.py`, `src/ui/ranking_arena_tab.py`)**
   - Dobór optymalnych czwórek/trójek/par ze stałymi strefami aplikacji (**A** Lewy nadgarstek, **B** Prawy nadgarstek, **C** Lewy łokieć, **D** Prawy łokieć lub blottery).
   - Tryb ślepego testu, testy w toku z przypomnieniami, bilans pojedynków **H2H**, wykrywanie niespójności, sugerowane Tiery `S–D` oraz aplikowanie rankingu do Kolekcji.

5. **Sklepy, Lista Życzeń, Doradca SOTD i Dziennik noszenia**
   - Zarządzanie wieloma sklepami/sprzedawcami, porównywarka **„Gdzie najtaniej?”** między sklepami, filtr duplikatów list sklepowych oraz detektor podobieństwa do posiadanych flakonów.
   - **Doradca Dnia (SOTD)** dobierający zapach na dziś wg pory roku, pory dnia, okazji, rankingu i świeżości rotacji.
   - Chronologiczny **Dziennik noszenia** z osią czasu projekcji (`+2h 15m`), edycją/usuwaniem wpisów i eksportem Markdown.

6. **Eksport, automatyczne kopie `.db` i Diagnostyka (`src/exporter.py`, `src/database.py`)**
   - Eksport `.json`, `.txt`, `.csv`, `.md`, `.xlsx` (z ochroną przed Formula Injection) oraz idempotentny import JSON (*Pomiń / Nadpisz / Kopie*).
   - Ręczny zapis i bezpieczne przywracanie bazy **`.db` / `.bak`** (z walidacją `PRAGMA quick_check` i automatyczną kopią przed podmianą) oraz codzienny automatyczny backup w `data/backups/` (rotacja 7 ostatnich kopii).
   - Okno **„Logi i diagnostyka”** z podglądem rozmiaru bazy/miniatur, czyszczeniem osieroconych zdjęć i optymalizacją `VACUUM`.

## Uruchomienie

```bash
python main.py
```

Możesz też uruchomić aplikację przez `run.bat`.

## Testy

```bash
python -m pytest -q
```
