<div align="center">

# ✦ MojePerfumy

**Kompleksowa, wieloprofilowa aplikacja desktopowa (*offline-first*) do katalogowania kolekcji perfum, matematycznego rankingu w Arenie Testów, planowania zakupów, śledzenia cen i okazji, dziennika noszenia, prowadzenia rozlewek oraz analizy Twojego DNA gustu.**

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6%20(Qt%206)-41CD52?logo=qt&logoColor=white)
![SQLite](https://img.shields.io/badge/Baza-SQLite%20(offline--first)-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Testy-561%20pytest-F59E0B)
![Userscripts](https://img.shields.io/badge/Tampermonkey-Parfumo%20%2B%20Fragrantica-10B981)
![Platform](https://img.shields.io/badge/Platforma-Windows%20%7C%20Linux%20%7C%20macOS-6366F1)

<br>

<img src="docs/screenshots/01_collection_dark.png" alt="MojePerfumy — Kolekcja i Ranking w motywie Dark Obsidian Gold z punktami Areny BT na kafelkach" width="100%">

<sub><i>Wszystkie 22 zrzuty ekranu w tym podręczniku zostały wygenerowane na w 100% sztucznych danych demonstracyjnych — bez użycia prywatnej bazy użytkownika.</i></sub>

</div>

---

## Spis treści

1. [Czym jest MojePerfumy? (filary projektu)](#1-czym-jest-mojeperfumy-filary-projektu)
2. [Szybki przegląd wizualny (22 zrzuty ekranu) i mapa „Co chcesz zrobić?”](#2-szybki-przegląd-wizualny-22-zrzuty-ekranu)
3. [Instalacja i pierwsze uruchomienie](#3-instalacja-i-pierwsze-uruchomienie)
4. [Wieloprofilowość, motywy i PIN](#4-wieloprofilowość-motywy-i-pin)
5. [Pełny podręcznik użytkownika — główne zakładki](#5-pełny-podręcznik-użytkownika--główne-zakładki)
   - [5.1 Kolekcja i Ranking (kafelki, pigułka Areny BT, filtry, Smart Chips, sortowanie, Drag & Drop)](#51-kolekcja-i-ranking)
   - [5.2 Panel szczegółów (okładki, oceny, dziennik, PerfumeHub, ręczne dane Parfumo i specyfikacja)](#52-panel-szczegółów-perfuma)
   - [5.3 Pasek akcji zbiorczych (Batch Action Bar)](#53-pasek-akcji-zbiorczych-batch-action-bar)
   - [5.4 Arena Testów i Profesjonalny Ranking (Bradley-Terry MAP)](#54-arena-testów-i-profesjonalny-ranking-bradley-terry-map)
   - [5.5 Wklej i Dodaj (czyszczenie nazw i ochrona flankerów)](#55-wklej-i-dodaj-czyszczenie-nazw-i-ochrona-flankerów)
   - [5.6 Chcę mieć & Filtr duplikatów ze sklepu](#56-chcę-mieć--filtr-duplikatów-ze-sklepu)
   - [5.7 Sklepy (multi-shop, porównywarka i import z PerfumeHub)](#57-sklepy-multi-shop-porównywarka-i-import-z-perfumehub)
   - [5.8 Odkrywca perfum (5 źródeł i lokalny cache SQLite)](#58-odkrywca-perfum-5-źródeł-i-lokalny-cache-sqlite)
   - [5.9 Statystyki kolekcji i Radar luk](#59-statystyki-kolekcji-i-radar-luk)
   - [5.10 Dziennik noszenia (6-mies. heatmapa, passa, pogoda i oś czasu)](#510-dziennik-noszenia)
   - [5.11 Eksport / Backup i Import JSON / CSV / TSV / XLSX](#511-eksport--backup-i-import-json--csv--tsv--xlsx)
6. [Wzbogacanie online i Auto-Sync w przeglądarce (Tampermonkey)](#6-wzbogacanie-online-i-auto-sync-w-przeglądarce-tampermonkey)
   - [6.1 Cztery źródła danych i scoring dopasowania](#61-cztery-źródła-danych-i-scoring-dopasowania)
   - [6.2 Polityka rate-limit, Circuit Breaker i retry](#62-polityka-rate-limit-circuit-breaker-i-retry)
   - [6.3 Mostek HTTP `127.0.0.1:47621` i skrypty Tampermonkey](#63-mostek-http-12700147621-i-skrypty-tampermonkey)
7. [Kompletny przewodnik po narzędziach specjalistycznych](#7-kompletny-przewodnik-po-narzędziach-specjalistycznych)
   - [7.1 Doradca Dnia (SOTD) z pogodą Open-Meteo](#71-doradca-dnia-sotd-z-pogodą-open-meteo)
   - [7.2 Turniej pucharowy 4/8/16/32](#72-turniej-pucharowy-481632)
   - [7.3 Porównywarka 2–4 zapachów](#73-porównywarka-24-zapachów)
   - [7.4 Garderoba kapsułowa, Taca Miesiąca i wyjazd](#74-garderoba-kapsułowa-taca-miesiąca-i-wyjazd)
   - [7.5 Eksport kalendarza rotacji (`.ics`, RFC 5545)](#75-eksport-kalendarza-rotacji-ics-rfc-5545)
   - [7.6 Koszyk budżetowy](#76-koszyk-budżetowy)
   - [7.7 Optymalizator podziału zamówienia (Multi-Shop)](#77-optymalizator-podziału-zamówienia-multi-shop)
   - [7.8 Centrum Okazji, alerty cenowe, ATL i historia cen PerfumeHub](#78-centrum-okazji-alerty-cenowe-atl-i-historia-cen-perfumehub)
   - [7.9 Kreator Straganu, Rozlewek i Rezerwacji](#79-kreator-straganu-rozlewek-i-rezerwacji)
   - [7.10 Generator etykiet na odlewki (A4 PDF / PNG)](#710-generator-etykiet-na-odlewki-a4-pdf--png)
   - [7.11 Księga Transakcji, paczki w drodze i Cost-Per-Wear (CPW)](#711-księga-transakcji-paczki-w-drodze-i-cost-per-wear-cpw)
   - [7.12 Dziennik maceracji, kodów partii (batch) i PAO](#712-dziennik-maceracji-kodów-partii-batch-i-pao)
   - [7.13 Asystent przeglądu kolekcji (Declutter)](#713-asystent-przeglądu-kolekcji-declutter)
   - [7.14 DNA Gustu, Mapa Kolekcji 2D (PCA) i Predyktor](#714-dna-gustu-mapa-kolekcji-2d-pca-i-predyktor)
   - [7.15 Atlas nut, materiałów i perfumiarzy (graf gwiazdowy)](#715-atlas-nut-materiałów-i-perfumiarzy)
   - [7.16 Rocznik kolekcjonera (*Perfume Wrapped*)](#716-rocznik-kolekcjonera-perfume-wrapped)
   - [7.17 Wirtualna Półka / Galeria flakonów (plakat PNG)](#717-wirtualna-półka--galeria-flakonów)
   - [7.18 Wyszukiwarka tańszych zamienników i klonów (Dupe Finder)](#718-wyszukiwarka-tańszych-zamienników-i-klonów)
   - [7.19 Konstruktor Layeringu i Laboratorium przepisów](#719-konstruktor-layeringu-i-laboratorium-przepisów)
   - [7.20 Asystent prezentowy (dla osoby spoza bazy)](#720-asystent-prezentowy-dla-osoby-spoza-bazy)
   - [7.21 Trener Nosa i Quiz kolekcji](#721-trener-nosa-i-quiz-kolekcji)
   - [7.22 Audytor jakości i higieny danych](#722-audytor-jakości-i-higieny-danych)
   - [7.23 Kieszonkowy katalog HTML i serwer na telefon (LAN Companion)](#723-kieszonkowy-katalog-html-i-serwer-na-telefon-lan-companion)
   - [7.24 Logi, diagnostyka, `VACUUM` i czyszczenie osieroconych zdjęć](#724-logi-diagnostyka-vacuum-i-czyszczenie-osieroconych-zdjęć)
   - [7.25 Kreator Karty PNG (udostępnianie Top N)](#725-kreator-karty-png-udostępnianie-top-n)
8. [Skróty klawiszowe, wyszukiwanie i wszystkie 43 komendy `Ctrl+K`](#8-skróty-klawiszowe-wyszukiwanie-i-wszystkie-43-komendy-ctrlk)
9. [Pomysły i gotowe scenariusze użycia (14 workflowów)](#9-pomysły-i-gotowe-scenariusze-użycia-14-workflowów)
10. [Zestawienie progów, wzorów i znanych ograniczeń](#10-zestawienie-progów-wzorów-i-znanych-ograniczeń)
11. [FAQ i rozwiązywanie problemów](#11-faq-i-rozwiązywanie-problemów)
12. [Architektura projektu, schemat 22 tabel SQLite i ustawienia per profil](#12-architektura-projektu-dane-sqlite-i-rozwój)
13. [Prywatność i bezpieczeństwo](#13-prywatność-i-bezpieczeństwo)
14. [Historia ostatnich ulepszeń UX i QoL (v21–v30)](#14-historia-ostatnich-ulepszeń-ux-i-qol-v21audyt-ux)

---

## 1. Czym jest MojePerfumy? (filary projektu)

**MojePerfumy** to rozbudowany kombajn desktopowy napisany w Pythonie (**PySide6 / Qt 6** + **SQLite**), który zastępuje arkusze kalkulacyjne, notatniki, ręczne porównywanie ofert na forach i dziesiątki otwartych kart przeglądarki.

- **Prawdziwie *offline-first*:** cała kolekcja, historia testów, notatki, zdjęcia i transakcje mieszkają w lokalnym katalogu `data/`. Zero chmury, zero kont zewnętrznych, zero telemetrii i zero abonamentu. Połączenia z siecią zachodzą wyłącznie wtedy, gdy sam poprosisz o pobranie danych online lub pogody.
- **Dwa niezależne sposoby układania rankingu:** klasyczny ręczny ranking *drag & drop* (przeciąganie kart jak klocków) **oraz** niezależny matematyczny ranking **Bradley-Terry (MAP)** w **Arenie Testów**, którego punkty pojawiają się jako kompaktowa pigułka `⚔ 1869` na kafelkach przetestowanych perfum w Kolekcji.
- **Sprytne zakupy bez dubli i przepłacania:** czyszczenie wklejanych ofert sklepowych, filtr usuwający to, co już masz (z ochroną flankerów typu *Elixir / Intense / Qahwa*), detektor podobieństw do posiadanych flakonów, porównywarka *„Gdzie najtaniej?”*, koszyk budżetowy, optymalizator podziału paczek oraz Strażnik Cen z historią i wykrywaniem historycznych minimów (**ATL**).
- **Pełny cykl życia flakonu:** od pomysłu na Liście Życzeń i odlewki testowej, przez zakup w Księdze Transakcji, śledzenie maceracji/PAO, codzienne logowanie z pogodą Open-Meteo i obliczanie **Cost-Per-Wear**, po sprzedaż dekantów w **Kreatorze Straganu** i wydruk etykiet **A4 PDF**.
- **W pełni wieloprofilowa:** osobne kolekcje, motywy (*Dark Obsidian Gold* / *Light Ivory Atelier*), sklepy, sesje Areny i ustawienia per profil (w tym separator CSV, domyślna wysyłka Straganu i progi PAO), opcjonalnie chronione PIN-em (PBKDF2-HMAC-SHA256 z blokadą czasową prób).
- **Ominięcie barier antybotowych legalną drogą:** gdy Fragrantica lub Parfumo blokują bezpośrednie żądania HTTP z aplikacji desktopowej, dołączone dwa skrypty **Tampermonkey** i lokalny mostek `127.0.0.1:47621` z jednorazowym tokenem przesyłają dane prosto z Twojej zwykłej karty w przeglądarce.

---

## 2. Szybki przegląd wizualny (22 zrzuty ekranu)

> Więcej zrzutów znajduje się bezpośrednio w rozdziałach opisujących konkretne funkcje.

| Motyw ciemny (*Dark Obsidian Gold*) | Motyw jasny (*Light Ivory Atelier*) |
| :---: | :---: |
| ![Kolekcja ciemny](docs/screenshots/01_collection_dark.png) | ![Kolekcja jasny](docs/screenshots/02_collection_light.png) |
| *Kafelki z rangą `#N`, miniaturą, `Tier`, pojemnością, pigułką **`⚔` Areny BT**, ocenami, `zł/100ml` i `%` płynu.* | *Niezależny motyw jasny dla każdego profilu domownika.* |

| Arena Testów — stół 4 kart | Profesjonalny Ranking (Bradley-Terry) |
| :---: | :---: |
| ![Arena Testów](docs/screenshots/03_arena_test.png) | ![Arena Ranking](docs/screenshots/04_arena_ranking.png) |

| Statystyki kolekcji i pokrycie pór roku | Dziennik noszenia (6-mies. heatmapa + pogoda) |
| :---: | :---: |
| ![Statystyki](docs/screenshots/05_stats_dashboard.png) | ![Dziennik noszenia](docs/screenshots/06_wear_log_heatmap.png) |

| Wklej i Dodaj (czyszczenie surowych ofert) | Szybki skok i paleta 43 komend (`Ctrl+K`) |
| :---: | :---: |
| ![Wklej i Dodaj](docs/screenshots/17_bulk_import.png) | ![Quick Jump](docs/screenshots/16_quick_jump.png) |

| Sklepy (multi-shop) | Koszyk budżetowy z alertami podobieństwa |
| :---: | :---: |
| ![Sklepy](docs/screenshots/07_shops_compare.png) | ![Koszyk](docs/screenshots/21_shopping_cart.png) |

| Centrum Okazji (ATL & alerty cenowe) | Eksport / Backup (18 pól JSON + `.db`) |
| :---: | :---: |
| ![Centrum Okazji](docs/screenshots/15_deals_center.png) | ![Eksport](docs/screenshots/18_export_backup.png) |

### Mapa nawigacji: „Co chcesz zrobić? → Gdzie kliknąć”

| Cel użytkownika | Najszybsza droga w aplikacji |
| :--- | :--- |
| Dodać 1 zapach / nową listę 50 pozycji | `Ctrl+N` (lub `Ctrl+K` i wpisz nieistniejącą nazwę ≥ 3 zn.) / zakładka **`Wklej i Dodaj`** |
| Wyrzucić duplikaty z oferty sklepu | **`Chcę mieć → Filtr listy ze sklepu`** (`smart` chroni flankery!) |
| Pobrać dane z Fragrantica / Parfumo bez CAPTCHA | **`Pobierz dane → Auto-sync (przeglądarka)`** + Tampermonkey **`Alt+M`** |
| Zamienić przetestowaną odlewkę na pełny flakon | **`⋯ Narzędzia ▾` / PPM → `🧴 Kupiłem pełny flakon (awansuj)...`** *(zachowuje Arenę i Dziennik!)* |
| Zdecydować co dziś założyć (lub co zdenkować) | **`✨ Co dziś nałożyć?` (`SOTD`)** → tryb *Denkowanie (≤20%)* / *Odlewki* / pogoda |
| Obiektywnie ułożyć ranking zapachów | **`Arena Testów`** (Czwórki / Ślepy test / Bradley-Terry) lub **`Turniej 4/8/16/32`** |
| Kupić najtaniej z wysyłką między kilkoma sklepami | **`Sklepy → 🛒 Koszyk`** → **`🔄 Podmień na tańsze sklepy`** / **`🧮 Optymalizuj`** |
| Sprzedać lub oddać flakon i mieć bilans w finansach | PPM lub **`Declutter`** → **`💸 Zaksięguj sprzedaż / oddanie...`** *(1 krok + `Ctrl+Z`)* |
| Prowadzić rozlewkę i wydrukować etykiety A4 | **`🧪 Stragan`** → zaznacz rezerwacje → **`🏷 Etykiety...`** (zakres *Tylko zaznaczone*) |
| Wyeksportować tylko wyfiltrowaną listę (np. Lato + Tier S) | **`📋 Kopiuj widoczne ▾ → 📤 Otwórz widoczne w Eksporcie...`** lub **`🖼️ Karta PNG...`** |
| Sprawdzić braki w danych i szybko je uzupełnić | **`Więcej ▾ → 🏥 Audytor higieny danych`** → edycja *inline* **`💾 Zapisz i następny`** |
| Zabrać kolekcję offline na telefon do perfumerii | **`Eksport / Backup`** → **`📱 Kieszonkowy katalog HTML / LAN`** |

---

## 3. Instalacja i pierwsze uruchomienie

### Wymagania

- **Python 3.12+** (przetestowane również na Windows z Python 3.14)
- **Zależności produkcyjne (`requirements.txt`):** `PySide6>=6.7.0`, `requests>=2.31.0`, `beautifulsoup4>=4.12.0`, `lxml>=5.0.0`, `openpyxl>=3.1.0`
- **Zależności deweloperskie (`pyproject.toml`):** `pytest>=8.0.0`, `ruff>=0.8.0`
- Internet jest **opcjonalny** (wyłącznie do wzbogacania danych, PerfumeHub, Odkrywcy i pogody Open-Meteo).

### Windows (PowerShell)

```powershell
# 1. Wejdź do folderu projektu
cd MojePerfumy

# 2. (Zalecane) Utwórz i aktywuj wirtualne środowisko
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Zainstaluj zależności
pip install -r requirements.txt

# 4. Uruchom aplikację
python main.py
```

Na Windows możesz też uruchomić aplikację dwuklikiem w **`run.bat`** (przechodzi do katalogu skryptu, odpala `python main.py` i zatrzymuje okno przy błędzie).

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Pierwsze kroki po starcie

1. Aplikacja automatycznie utworzy katalog `data/` z bazą SQLite, katalogiem miniatur `data/images/`, katalogiem kopii `data/backups/` oraz plikiem logów `data/moje_perfumy.log`.
2. Kliknij kartę profilu w lewym górnym rogu (lub **`Ctrl+Shift+P`**), aby nazwać swój profil, ustawić avatar, kolor, motyw jasny/ciemny oraz opcjonalny PIN.
3. Dodaj pierwsze zapachy pojedynczo w górnym polu **`Ctrl+N`** albo wklej całą posiadaną kolekcję przez zakładkę **`📋 Wklej i Dodaj`**.
4. Jeśli chcesz pobierać dane z Fragrantica lub Parfumo bez ryzyka blokad antybotowych, zainstaluj dwa dołączone skrypty Tampermonkey (szczegóły w [sekcji 6.3](#63-mostek-http-12700147621-i-skrypty-tampermonkey)).

---

## 4. Wieloprofilowość, motywy i PIN

System profili (`src/profiles.py`, `src/db_profiles_mixin.py`, `src/ui/profile_dialogs.py`) zapewnia pełną izolację danych dla wielu domowników w jednej bazie SQLite.

### Co można skonfigurować

- **Nazwa profilu:** `1–32` znaki (unikalna bez względu na wielkość liter, bez znaków kontrolnych ASCII).
- **Awatar:** `12` opcji ikon (inicjały lub emoji) oraz `8` predefiniowanych kolorów `#RRGGBB` (domyślnie złoty `#E5B55C`).
- **Motyw:** niezależny wybór **`dark` (*Dark Obsidian Gold*)** albo **`light` (*Light Ivory Atelier*)** dla każdego profilu.
- **Auto-logowanie:** opcja *„Loguj automatycznie do ostatniego profilu (tylko bez PIN-u)”* nigdy nie omija profilu chronionego PIN-em.
- **PIN / hasło (opcjonalne):** maks. `128` znaków (nie może składać się z samych spacji) + opcjonalna podpowiedź (maks. `80` znaków).

### Jak zabezpieczony jest PIN

- Haszowanie **PBKDF2-HMAC-SHA256**, losowa 16-bajtowa sól, **`200 000` iteracji** (przy weryfikacji akceptowany zakres `100 000–1 000 000`), porównanie w czasie stałym (`hmac.compare_digest`).
- **Blokada czasowa prób:** pierwsze 2 błędne próby bez opóźnienia; od 3. nieudanej próby uruchamia się wykładnicza blokada: **`1 s → 2 s → 5 s → 15 s → 30 s`** (stan zapisywany w `app_settings` pod kluczem `pin_lockout_{pid}` — przetrwa nawet restart aplikacji).

> [!WARNING]
> **PIN chroni wyłącznie dostęp w interfejsie aplikacji** (np. na wspólnym komputerze domowym). **Nie szyfruje** lokalnego pliku SQLite `.db` na dysku.

### Pełna izolacja, usuwanie, porównywanie i kopiowanie

- Wszystkie tabele domenowe (`shops`, `perfumes`, `ranking_sessions`, `perfume_notes`, `price_history`, `transactions`, `price_alerts`, `decant_offers`, `decant_reservations`, `capsules`, `tournaments`, `wear_weather`, `batch_records`, `maceration_logs`, `layering_recipes`, `gift_recipients`) mają kolumnę `profile_id` z `ON DELETE CASCADE`.
- Usunięcie profilu wymaga istnienia co najmniej 2 profili, podania PIN-u (jeśli ustawiony) oraz ręcznego przepisania nazwy profilu, jeśli zawiera on jakiekolwiek pozycje.
- **Porównywarka profili (`⇄` w menu profilu lub `Ctrl+K` → `>porównanie`):** wymaga PIN-u przy porównywaniu z zablokowanym profilem; pokazuje 4 karty KPI (*Zgodność gustu*, *Wspólne w kolekcji*, *Twoje życzenia u nich*, *Pomysły na prezent*) oraz 3 zakładki: **`🤝 Wspólne`**, **`🧪 Co przetestować`** (z wynikiem rekomendacji `12–99%`), **`🎁 Lista Życzeń <Nazwa>`** z kopiowaniem listy prezentowej i dodawaniem do własnych życzeń.
- **Kopiowanie między profilami:**
  - *Pojedynczego/grupowego perfuma:* przenosi wyłącznie specyfikację (nuty, akordy, metryki, linki) — **zeruje wszystkie pola prywatne** (`tier`, `user_notes`, `user_rating`, `volume`, `item_kind`, `price`, `remaining_pct`, `user_tags`, `rank_position` oraz nie kopiuje własnych okładek `bottle_custom_*`).
  - *Całego sklepu (`copy_shop_to_profile`):* weryfikuje PIN profilu docelowego i obsługuje 3 tryby: `merge_skip_dups` (pomiń duplikaty), `merge_all` (dodaj wszystko), `replace` (atomowe zastąpienie pozycji sklepu docelowego).

---

## 5. Pełny podręcznik użytkownika — główne zakładki

Pasek boczny aplikacji zawiera **8 głównych zakładek** oraz przyciski narzędziowe na dole (*Przypomnienia*, *Szybki skok `Ctrl+K`*, *Logi i diagnostyka*, *Motyw jasny / ciemny*).

### 5.1 Kolekcja i Ranking

Główny widok pracy z posiadanymi flakonami, odlewkami i próbkami.

- **Górny pasek narzędzi:**
  - Pole szybkiego dodawania (**`Ctrl+N`**) + **`＋ Dodaj i szukaj`** (czyści nazwę przez `clean_perfume_line`, wykrywa duplikaty w trybie `smart`, dodaje do Kolekcji i startuje pobieranie danych online).
  - Skróty: **`✨ Co dziś nałożyć?`** (SOTD), **`🧳 Kapsuły`**, **`🧪 Stragan`**, menu **`🧰 Więcej ▾`** (*Wirtualna Półka*, *Zamienniki i klony DNA*, *Trener Nosa*, *Maceracja i Batche*, *Laboratorium Layeringu*, *Asystent prezentowy*, *Audytor higieny danych*) oraz menu **`🔍 Pobierz dane`** (*wszystkie brakujące*, *tylko Fragrantica*, *tylko Parfumo*, *tylko PerfumeHub*, *Auto-sync Fragrantica*, *Auto-sync Parfumo*, *Odzyskaj linki z tekstu offline*).
- **Co pokazuje pojedynczy kafelek perfuma:**
  - Uchwyt *drag & drop*, medal/numer pozycji **`#N`**, miniaturę flakonu (lub inicjały), tytuł, pigułkę **`Tier S–D`**, pojemność (np. **`100ml`**).
  - **Pigułka punktów Areny BT (`⚔ 1869`):** pojawia się w górnym wierszu **wyłącznie dla zapachów przetestowanych w Arenie** (`sessions_count > 0`). Po najechaniu myszą na kartę tooltip pokazuje pełną linię: `⚔ Arena BT: #1 · 1869 pkt · pewność 57% · winrate 92% · 4 test.` (oraz `· ⚠ niespójność` dla cykli). Liczby przeliczają się automatycznie dla pełnej domyślnej puli Areny po każdej zmianie sesji w Arenie — zmiana filtrów wewnątrz samej Areny nie rozjeżdża punktów w Kolekcji.
  - Podtytuł: `Marka · Rok · Płeć · Koncentracja · Forma`.
  - Prawa kolumna: `♥` ocena własna `/10` (lub `★` Fragrantica `/5`), pod nią `★ Fragr.` (lub trwałość), niżej rząd do 4 plakietek: `Parfumo`, `zł/100ml`, `💧 %` płynu (`🫙 0%` czerwony, `≤20%` ostrzegawczy), `Notatka`, tag / `Link ✓` / `Błąd` / `Brak linku`.
  - Dolny rząd po lewej: kolorowe pigułki głównych akordów (automatycznie rezerwują miejsce przed plakietkami po prawej, żeby nigdy na siebie nie nachodziły).
- **Wyszukiwarka (`Ctrl+F`):** debounce `120 ms`, ignoruje polskie znaki i wielkość liter, wspiera AND dla wielu słów, **cudzysłowy dla fraz wielowyrazowych** oraz wykluczanie przez **`-słowo`** / **`-"fraza z spacją"`** (dopasowane od początku słowa, np. `wanilia -"biała herbata" -oud`). Przeszukuje tytuł, markę, oficjalną nazwę, tekst źródłowy, notatki, perfumiarza, rodzinę, podrodzinę, płeć, koncentrację, rok, pojemność, formę, cenę, sklep, `tier <X>`, wariant PerfumeHub, opis, tagi, akordy, wszystkie nuty, kluczowe składniki, słowa charakteru i podobne perfumy.
- **Filtry zaawansowane** (+ limity cenowe **`≤ ... zł`**, **`≤ ... zł/100ml`**, elastyczny **`Próg sez.`** i przycisk **`✕ Wyczyść (N)`**):
  1. **Tier:** `S`, `A`, `B`, `C`, `D`, `Bez Tieru`.
  2. **Pora roku:** `Zima`, `Wiosna`, `Lato`, `Jesień`.
  3. **Pora dnia:** `☀ Dzień`, `🌙 Noc / Wieczór`.
  4. **Próg sezonowości (`Próg sez.: ≥60% / ≥50% / ≥40%`):** wspólne ustawienie per profil (`season_threshold_pct_p<id>`, domyślnie `60%`) zsynchronizowane między Kolekcją, Listą Życzeń, Sklepami i Statystykami (Radar luk). Niższy próg (`50%` / `40%`) pozwala uwzględniać zapachy uniwersalne i całoroczne.
  5. **Płeć:** `Męski`, `Unisex w stronę męską`, `Unisex`, `Unisex w stronę damską`, `Damski`.
  6. **Forma:** `Flakon`, `Odlewka`, `Próbka`, `Tester`, `Miniatura`, `Zestaw` + własne formy wykryte w kolekcji.
  7. **Status (15 opcji w Kolekcji):** *Brak linku / niepobrane*, *Brak danych Parfumo*, *Brak danych Fragrantica*, *Z moimi notatkami*, *Kończy się (≤20%)*, *Puste flakony (0%)*, *Bez oceny*, *Ocenione*, *Z ceną za 100 ml*, *Bez ceny*, *Brak zdjęcia*, *Tylko odlewki i próbki*, *Przetestowane w Arenie*, *Nieprzetestowane w Arenie*, *Nienoszone > 30 dni*. *(Na Liście Życzeń `13` opcji w tym `🔥 Okazje tańsze niż PerfumeHub`, w Sklepach `14` opcji w tym `Nie mam w kolekcji` i `🔥 Okazje tańsze niż PerfumeHub`.)*
  8. **Tag:** dynamiczna lista wszystkich unikalnych tagów użytkownika (`🏷 ...`).
  9. **Limity cenowe:** `≤ ... zł` (cena całkowita) oraz `≤ ... zł/100ml`.
- **Menu `📋 Kopiuj widoczne ▾`:** kopiuje do schowka czyste nazwy, szczegóły lub linki — **a także** pozwala wysłać aktualnie widoczny (przefiltrowany) wycinek wprost do zakładki Eksportu (**`📤 Otwórz widoczne w Eksporcie (CSV / XLSX / MD)...`**) lub wygenerować **`🖼️ Generuj Kartę PNG z widocznych...`**.
- **Smart Chips i własne zapisane widoki:**
  - 5 wbudowanych chipów 1-klik: **`📉 Kończące się ≤20%`**, **`🧪 Odlewki/próbki`**, **`⭐ Bez oceny`**, **`⚔️ Nieprzetestowane`**, **`🕰️ Nienoszone >30d`** (ponowne kliknięcie czyści filtry).
  - **`💾 Zapisz widok`** zapamiętuje aktywny zestaw filtrów (w tym opcjonalny **`season_thr`**!) i sortowanie widoku (nazwa do `28` znaków, maks. **`16` zapisanych widoków** na profil). PPM na chipie **`🔖 <nazwa>`** pozwala zmienić nazwę, nadpisać, **przesunąć w lewo/prawo** lub usunąć widok.
- **20 opcji sortowania (`Sortuj ranking...`):**
  *Inteligentnie (Fragr. + Parfumo + trwałość)*, *Wg mojej oceny (malejąco / rosnąco)*, *Wg Tieru (S→D)*, *Wg oceny Fragrantica*, *Wg liczby głosów Fragrantica*, *Wg oceny Parfumo*, *Wg relacji jakość/cena (Parfumo)*, *Wg trwałości (Parfumo / Fragr.)*, *Wg projekcji (sillage)*, *Wg ceny całkowitej (rosnąco / malejąco)*, *Wg ceny za 100 ml (rosnąco / malejąco)*, *Wg poziomu płynu (najmniej / najwięcej)*, *Wg roku premiery (najnowsze)*, *Wg daty dodania (najnowsze)*, *Wg rankingu Areny Testów*, *Alfabetycznie A→Z* *(na Liście Życzeń i w Sklepach dodatkowo `Wg dopasowania do gustu (Kolekcja)` zamiast poziomu płynu)*.
- **Zachowanie *Drag & Drop* i Undo:**
  - **Bez aktywnych filtrów:** przeciągasz pojedynczą kartę (przy ≥ 2 zaznaczonych przeciąganie jest zablokowane), działają **`↑` (`Alt+↑`)**, **`↓` (`Alt+↓`)**, **`#1`** (przesuwają cały zaznaczony blok z zachowaniem kolejności i zaznaczenia), a sortowanie trwale zapisuje kolejność w bazie po potwierdzeniu (z przyciskiem **`↩ Cofnij sortowanie`**).
  - **Z aktywnymi filtrami:** *drag & drop* oraz `↑`/`↓`/`#1` są wyłączone, opcja *Wg rankingu Areny Testów* jest nieaktywna, numery na kartach pokazują oryginalną pozycję w rankingu (`rank_position + 1`), a sortowanie działa wyłącznie tymczasowo w bieżącym widoku.
  - **`Ctrl+Z`** cofa do **`15` ostatnich operacji** (`MAX_UNDO_STACK = 15`), ale podczas pisania w polu tekstowym lub spinboxie grzecznie oddaje obsługę edytorowi tekstu.

---

### 5.2 Panel szczegółów perfuma

Prawa część zakładki Kolekcji, Listy Życzeń i Sklepów z **autozapisem po `350 ms`** (wskaźnik `Zapisywanie...` / `✓ Zapisano`).

- **Nagłówek i akcje:** okładka `98×130 px` z menu **`🖼 Okładka ▾`** (*Wklej ze schowka*, *Wybierz plik `.png/.jpg/.jpeg/.webp/.bmp`*, *Usuń zdjęcie*), edytowalny tytuł, klikalny badge **`#N`** (ustawienie dokładnej pozycji), przyciski linków (**`Fragrantica.pl ↗`**, **`Fragrantica.com ↗`**, **`Parfumo ↗`**, **`Scento ↗`**, **`PerfumeHub ↗`**) oraz akcje: **`🔄 Odśwież z sieci` (`F5`)**, **`🔗 Linki / Szukaj`**, **`🧴 Start`**, **`⚔️ Arena`**, **`🧪 Layering`**, przenoszenie/kopiowanie między listami, menu **`⋯ Narzędzia ▾`** (*Zamienniki DNA*, *Stragan*, *Kapsuła*, *Partie i maceracja*, **`🧴 Kupiłem pełny flakon (awansuj)...`**, *Księga Transakcji*, *Alert cenowy*, *Kopiuj do schowka / innego sklepu / profilu*) i **`🗑 Usuń`**.
- **Awans odlewki/próbki na pełny flakon (`🧴 Kupiłem pełny flakon (awansuj)...`):** dostępny w `⋯ Narzędzia ▾` oraz menu PPM dla posiadanych odlewek, próbek, miniatur i małych pojemności **`≤ 10 ml`**. Aktualizuje rekord **w miejscu (zachowując to samo `perfume.id`, a więc 100% historii Areny Testów, ocen i Dziennika!)**, resetuje akumulatory ml, i opcjonalnie: księguje zakup (`buy` / `gift_in`) w Księdze Transakcji, rejestruje `BatchRecord`, dopisuje notatkę pamiątkową i usuwa pasujący duplikat z Listy Życzeń. Całość jest odwracalna **jednym `Ctrl+Z`** (`upgrade_bottle`, w tym usunięcie utworzonego batcha, transakcji, notatki i przywrócenie wpisu na Liście Życzeń).
- **1-krokowe rozliczenie sprzedaży / oddania (`💸 Zaksięguj sprzedaż / oddanie...`):** w menu PPM flakonu w Kolekcji oraz na kartach `DeclutterDialog` pozwala jednocześnie zaksięgować `sell` / `gift_out` w Księdze Transakcji (z wyliczoną kwotą i ml) i albo **usunąć flakon z Kolekcji** (domyślnie, historia zostaje w Księdze), albo **pozostawić go ze stanem `0%` i tagiem** `Sprzedany`/`Oddany` — spięte w jeden wpis `Ctrl+Z` (`dispose_bottle`).
- **Nawigacja `Skocz do:`** — szybkie przewinięcie do sekcji: *Ocena i notatki*, *Dziennik*, *Ceny*, *Akordy i nuty*, *Parametry*.
- **Moje notatki i ocena:** `Ocena` (`0.0–10.0`, krok `0.5`), `Tier` (`—`, `S–D`), `Pojemność` (+ presety `1ml`–`200ml`), `Forma`, `Cena`, `Pozostało` (tylko Kolekcja: `0–100%`, krok `5%`, przyciski **`−5%`**, **`+5%`**, **`100%`**), **9 szybkich tagów** (*Na co dzień*, *Wieczór*, *Randka*, *Biuro*, *Zima*, *Lato*, *Signature*, *Komplementy*, *Do dokupienia*), pole własnych tagów (wiele po przecinku, autouzupełnianie) oraz wieloliniowy opis stały / werdykt.
- **Panel szczegółów z `Ctrl+Z`:** wyczyszczenie oceny, zmiana Tieru, przyciski poziomu płynu (`0%` / `100%` / `—`), nadpisanie wariantem PerfumeHub oraz czyszczenie danych Parfumo (razem z URL-em i statusem źródeł) tworzą pełny snapshot cofania; przełączenie zakładki zawsze wymusza wcześniejszy zapis zmian (`flush`), a szybkie przeskakiwanie strzałkami nie pokazuje wpisów poprzedniego perfuma na osi czasu.
- **Dziennik testów i oś czasu projekcji (`↗ Otwórz w oknie`):**
  - **`🧴 Start aplikacji`** + 6 szybkich presetów miejsc/psików (*Nadgarstek 1/2 psik.*, *Szyja 2 psik.*, *Szyja + nadgarstki 4 psik.*, *Łokieć 1 psik.*, *Blotter 1 psik.*).
  - Fazy: *Otwarcie*, *Serce*, *Baza / Drydown*, *Projekcja*, *Zanik / Koniec* (puste pole automatycznie zapisuje *„Zapach wygasł / niewyczuwalny”*), *Notatka*.
  - Własna data/godzina (`Teraz`), przepinanie wpisu na inny perfum z zachowaniem rekordu pogody, skróty **`Delete`**, **`F2`**, **`Ctrl+E`**, **`Ctrl+Z`**, **przypomnienia projekcji (`⏰ ▾`)**: `30 min`, `1h`, `2h`, `4h`, anulowanie.
  - 3 przyciski 1-klik: **`🌬️ Mocna projekcja`**, **`🫧 Bliskoskórny`**, **`⏳ Wygasł`**; zapis przez `Ctrl+Enter`; filtry (faza, `⚔️ Tylko z Areny`, szukanie z `-wyklucz`), cofanie usuniętego wpisu wraz z pogodą oraz **`📋 Kopiuj dziennik`**. Widok pokazuje ostatnie `40` wpisów (`20` w kompaktowym oknie) + *Pokaż wszystkie wpisy*.
- **Ceny PerfumeHub (`zł / 100 ml`) i podobieństwa:** pole URL, **`🔄 Pobierz cenę`**, **`📈 Historia (N)`**, do `6` klikalnych wariantów pojemnościowych, porównywarka **„Gdzie najtaniej w Twoich sklepach?”** (do `5` przycisków sklepów) oraz karta **`🔍 Podobne zapachy już w Twojej Kolekcji`** (dla Listy Życzeń i Sklepów, próg **≥ 58%**, maks. 3 trafienia → klik porównuje 1-na-1).
- **Sekcja rozwijana `▸ DANE Z PARFUMO (WPISZ RĘCZNIE)`:** przyciski `↗ Parfumo` i **`📋 Wklej z Parfumo` (`Ctrl+Shift+V`)** oraz 7 edytowalnych pól (*Zapach*, *Trwałość*, *Projekcja*, *Flakon*, *Cena/Jakość* `/10`, *Masculine %*, *Modern %* — gdzie `0%` jest poprawnie rozróżniane od braku danych).
- **Sekcja rozwijana `▸ SPECYFIKACJA (EDYTUJ RĘCZNIE)`:** ręczna edycja *Marki*, *Roku*, *Płci*, *Koncentracji*, *Perfumiarza*, *Rodziny*, *Podrodziny* i *Opisu*.
- **Dane zewnętrzne:** klikalne paski **akordów** (10 + *Pokaż więcej*), klikalne chipy **piramidy nut** (*Głowy / Serca / Bazy / Ogólne / Kluczowe składniki / Charakter*), słupki **parametrów, płci, pór roku, Dnia/Nocy** oraz chipy **podobnych zapachów** (8 + *Pokaż więcej*, z oznaczeniami **`✓`** = w Kolekcji, **`☆`** = na Liście Życzeń, **`🏪`** = dostępne w zapisanych Sklepach z nazwą sklepu i najniższą ceną w tooltipie!).
  - **Wielokryterialne klikanie:** na akordach, nutach, marce i perfumiarzu **`Klik`** ustawia filtr, **`Ctrl+klik`** **dopisuje** token do aktualnego wyszukiwania (z cudzysłowem dla fraz wielowyrazowych i bez duplikatów), a **`Shift+klik`** **wyklucza** termin (`-oud`, `-"biała herbata"`). Możesz też łączyć `Ctrl+Shift+klik`, żeby dopisać wykluczenie!
  - **Kliknięcie podobnego zapachu spoza Kolekcji/Życzeń:** jeśli zapach istnieje w zapisanych Sklepach, aplikacja proponuje wybór: **`🏪 Pokaż najtańszą ofertę w Sklepie`** albo **`☆ Dodaj na Listę Życzeń`** (dodanie na Listę Życzeń rejestruje się na stosie `Undo` z przyciskiem `↩ Cofnij` na toaście).

---

### 5.3 Pasek akcji zbiorczych (`Batch Action Bar`)

Pojawia się automatycznie po zaznaczeniu **co najmniej 2 pozycji** (`Ctrl+klik` lub `Shift+klik`) na liście Kolekcji, Listy Życzeń lub Sklepów:

- **`Tier ▾`** (nadaj `S–D` lub wyczyść),
- **`Ocena ▾`** (hurtowa zmiana/wyczyszczenie oceny własnej z pełnym `Ctrl+Z`),
- **`Forma / Poj. ▾`** (forma, szybka pojemność `1ml–200ml`, własna pojemność/cena z walidacją; **w Kolekcji także `💧 Poziom flakonu`**: `100% / 75% / 50% / 25% / 10% / 0% / Własny % / Wyczyść`),
- **`Tagi ▾`** (hurtowe dodawanie lub usuwanie wielu tagów po przecinku jako **1 wpis Undo**),
- **`📋 Kopiuj ▾`** (*Czyste nazwy*, *Nazwy z pojemnością i ceną*, *Lista z linkami Fragrantica*, **`📤 Otwórz zaznaczone w Eksporcie...`**, **`🖼️ Generuj Kartę PNG z zaznaczonych...`**),
- **`🧳 Do Kapsuły`** (Kolekcja) oraz **`🔔 Alerty cen.`** (Lista Życzeń / Kolekcja),
- **`🔄 Odśwież ▾`** (wszystkie źródła lub pojedyncze: *Fragrantica*, *Parfumo*, *PerfumeHub*),
- **`⚖️ Porównaj`** (aktywne dla `2–4` pozycji),
- **`⚔️ Na Arenę`** (w Kolekcji i na Liście Życzeń, dla `2–4` pozycji),
- **`🛒 Do Koszyka`** (w Sklepie i na Liście Życzeń),
- **Przenoszenie i kopiowanie** między Kolekcją, Listą Życzeń i Sklepami (oraz **`🏪 Przenieś ▾`** między sklepami),
- **`📤 Inny profil ▾`** (przy ≥ 2 profilach: wysłanie specyfikacji do Kolekcji, Życzeń lub Sklepu innego domownika),
- **`🗑 Usuń`** (`Delete`, działa również przy fokusie wewnątrz paska) oraz **`✕`** (zwiń zaznaczenie).

---

### 5.4 Arena Testów i Profesjonalny Ranking (Bradley-Terry MAP)

| Nowy test (Czwórka / Para) | Tabela Profesjonalnego Rankingu |
| :---: | :---: |
| ![Arena Testów](docs/screenshots/03_arena_test.png) | ![Arena Ranking](docs/screenshots/04_arena_ranking.png) |

Niezależne laboratorium porównań, w którym budujesz obiektywny ranking bez uprzedzeń związanych z marką czy kolejnością na liście. Ma **3 podzakładki**: **`⚔️ Nowy test (Czwórka / Para)`**, **`🏆 Profesjonalny Ranking`**, **`📜 Historia testów (N)`**.

#### Dobór rundy i przebieg testu

- **Rozmiar grupy:** `4` (Czwórka), `3` (Trójka) lub `2` (Para); w locie możesz dodać slot (**`➕ Dodaj perfum`**, maks. 4) lub usunąć (**`✕`**, min. 2).
- **4 tryby doboru:**
  1. **`🎯 Optymalny (Active Learning)`** — szuka najmniej testowanych zapachów o najwyższej niepewności $\sigma$, łączy rozłączne „wyspy” i dodaje kotwice dla debiutantów.
  2. **`🔥 Walka o czołówkę (TOP)`** — zestawia najmocniejszych kandydatów.
  3. **`🧪 Kalibracja nowości`** — szybkie włączanie świeżych nabytków.
  4. **`⚖️ Dogrywka (niespójności)`** — rozstrzyga wykryte cykle `A > B > C > A`.
- **Strefy aplikacji (`SPOT_PRESETS`):** *Nadgarstki i łokcie* (`Lewy/Prawy nadgarstek`, `Lewy/Prawy łokieć`) albo *Blottery #1–#4*. Kliknięcie etykiety pozwala wpisać własną nazwę strefy (do `40` znaków).
- **Kontrola puli i odpoczynku:** pula (*Moja Kolekcja* / *Kolekcja + Życzenia* / *Wszystkie listy*), *Pora roku* (≥ 60%), *Forma*, **odpoczynek nosa (*cooldown*)** (`Auto` / `1–3` sesje / `Brak`; w `Auto`: `2` sesje dla puli `≥ 4×rozmiar`, `1` dla `≥ 3×rozmiar`, inaczej `0`) oraz opcja **`Zbliżony klimat (akordy)`** (dobiera zapachy o podobnym wektorze akordów).
- **`🙈 Ślepy test`:** chowa nazwy, zdjęcia, metadane, powody doboru i historyczne notatki kart — zostają wyłącznie etykiety `[A]–[D]` i strefy. Wskazówka: przed testem kliknij **`🔀 Losuj A–D`**, aby losowo wymieszać przypisanie do nadgarstków. Po zatwierdzeniu wyniku wyskakuje okno ujawnienia ze zmianą punktów.
- **Testy w toku (`⏳ Testy w toku (N)`):** kliknij **`⏳ Zapisz test w toku`** (opcjonalnie z **`🧴 Zapisz godzinę aplikacji`**) i ustaw **`⏰ Przypomnij ▾`** (`30m / 1h / 2h / 4h`). Licznik aktywnych sesji świeci w menu bocznym (`⚔️ Arena Testów (N)`).
- **Remisy i szybkie ocenianie:** `Zezwalaj na remisy (np. dwa 2. miejsca)` (gdy wyłączone, wybranie zajętego miejsca automatycznie zamienia sloty) oraz **`⚡ Tylko 1. miejsce (reszta remis 2.)`**. Checkbox **`📝 Dopisz notatki z kart do Dziennika`** automatycznie kopiuje obserwacje slotów do Dziennika każdego zapachu.
- **Narzędzia rundy i szybka korekta:** **`⇄` oraz Drag & Drop kart** (bezpośrednia zamiana dowolnych dwóch slotów A–D z przeniesieniem perfum, notatek, miejsc i przypięć — także w Ślepym Teście, przy zachowaniu fizycznych etykiet stref), **cofanie na toascie (`↩ Cofnij`)** dla zamiany slotów, rerollu, ręcznej podmiany, usunięcia slotu, przelosowania i wyczyszczenia miejsc, toast **`"↩ Popraw wynik"`** po zatwierdzeniu rundy, **`📅 Plan serii rund`** (generuje `1–20` rund bez powtarzania par, domyślnie `5`, może zapisać zaznaczone jako testy w toku), **`⚖️ Porównaj`**, na każdym slocie **`🕒 Notatki`**, **`📌` (przypnij)**, **`🎲` (przelosuj slot)**, **`🔍` (wybierz ręcznie)**, **`👁` (skocz)**, **`🚫` (wyklucz z losowań Areny)**.

#### Jak działa matematyka (Bradley-Terry MAP)

- **Model:** Globalny Bayesowski **Bradley-Terry (MAP)** z aproksymacją Laplace'a (pełny Newton-Raphson z rozkładem Cholesky'ego dla składowych ≤ `150` węzłów, powyżej `150` — Gauss-Seidel).
- **Skala punktowa:** $\mu_0 = 25.0$, $\sigma_0 = 25/3 \approx 8.33$, $\beta = 6.5$, $\sigma_{\min} = 1.2$. Wyświetlany wynik:
  `Rating (pkt) = round(1500 + (μ − 25.0) × 40.0)`
- **Sortowanie rankingu:** konserwatywna ocena dolna $\mu - 2\sigma$ (dlatego nowy zapach po 1 wygranej nie wyprzedza bezpodstawnie weterana po 6 rundach), dalej $\mu$, Winrate i pozycja w Kolekcji.
- **Pewność (`confidence_pct`):** `0%` dla nietestowanych; `5%–100%` wg redukcji wariancji względem $\sigma_0^2$. Do pełnej kalibracji algorytm celuje w **`4` testy na zapach**.
- **Wykrywanie niespójności:** szuka 3-elementowych cykli netto `A > B > C > A` (ikona `⚠` i filtr `⚠ Tylko niespójne`).
- **Sugerowane Tiery `S–D`:** dla `< 5` przetestowanych nadaje kolejno `S, A, B, C`; od **`5` wzwyż** według kwantyli pozycji (remisy dostają ten sam Tier): `< 15%` → **S**, `< 40%` → **A**, `< 70%` → **B**, `< 90%` → **C**, `≥ 90%` → **D**.

#### Profesjonalny Ranking i Historia

- **4 KPI:** *Przetestowane*, *Sesje / pojedynki*, *Średnia pewność*, *Do pełnej kalibracji*.
- **10 sortowalnych kolumn:** `#`, `Zapach`, `Rating (pkt)` *(tooltip: `μ`, `σ`, `μ−2σ`, siła rywali SoS)*, `Pewność`, `Testy`, `🥇 / Top 2`, `Winrate`, `Zmiana` (`Δ` po ostatniej rundzie), `Sug. Tier`, `Kolekcja #`.
- **Akcje:** **`📥 Zastosuj kolejność do Kolekcji`** *(zawsze pokazuje okno konfiguracji z opcją **`Tylko przetestowane — min. N testów`**, domyślnie `1`, aby nie mieszać ręcznej kolejności nietestowanych flakonów na końcu, oraz krótkim podglądem 3 największych zmian `▲/▼`)*, **`🏷 Zastosuj sugerowane Tiery S–D`** *(z filtrami **`Min. testów`**, **`Min. pewność %`** oraz **`Tylko pozycje bez Tieru (nie nadpisuj ręcznych)`**)*, **`⚔️ Dogrywka z zaznaczonych (2–4)`**, **`🔍 Bilans H2H`** (tabela *Wygrane / Porażki / Remisy / Bilans* + **`⚔️ Rewanż w Arenie`**), **`⚖️ Porównaj`**, **`🚫 Wyklucz / przywróć`**, **`🖼️ Karta PNG`** (`Top 3/5/10`, motyw ciemny/jasny, własny nagłówek), **`📋 Kopiuj raport`** (Markdown).
- **Historia testów:** wznowienie/edycja wyniku, klonowanie sesji jako nowego testu, usuwanie z `Ctrl+Z`, eksport Markdown oraz wyczyszczenie całej historii.

---

### 5.5 Wklej i Dodaj (czyszczenie nazw i ochrona flankerów)

![Wklej i Dodaj](docs/screenshots/17_bulk_import.png)

Idealne do szybkiego wrzucenia listy 10–200 zapachów z notatnika, Excela, forum albo straganu (`src/ui/bulk_import_tab.py`, `src/name_cleaner.py`, `src/deduplicator.py`).

- **Wejście:** wieloliniowy tekst (1 pozycja w linii), lista rozdzielona średnikami `;` (z ochroną encji HTML i URL-i), pliki `.txt`, `.csv`, `.md` do **`2 MB`**, linki Markdown `[Nazwa](URL)` oraz formatowanie `**`/`__`/`~~`/`` ` ``.
- **Co automatycznie odrzuca (całe linie):** puste linie, nagłówki Markdown (`# ...`), bloki `!!!`/`???`, separatory tabel, nagłówki sekcji (*Moja kolekcja*, *Ranking*, *Nisza*, *Odlewki*, *Top N*, *Stragan*...), informacje organizacyjne (*Wysyłka*, *InPost*, *BLIK*, *Szkło*, *Atomizer*, *Regulamin*, *Minimum zamówienia*, *Odbiór osobisty*...) oraz linie krótsze niż `2` znaki po czyszczeniu.
- **Co wyciąga jako metadane przed czyszczeniem:** linki wszystkich 5 portali (*Fragrantica PL/COM, Parfumo, PerfumeHub, Scento*), **pojemność** (`ml`, `fl. oz.`, `50/100ml`, `ok.`), **formę** (*Odlewka*, *Próbka*, *Tester*, *Miniatura*, *Zestaw*, *Flakon*), **koncentrację** (*Extrait*, *Elixir*, *Parfum*, *EDP*, *EDT*, *EDC*) oraz **cenę** (`zł`, `PLN`, `EUR`, `USD`, `GBP` — stawki za 1 ml typu `1.70 zł/ml` są ignorowane jako szum).
- **Co usuwa, a co chroni:** usuwa emoji, numerację (`1.`, `01 -`, `#12`, `•`), nawiasy pomocnicze (poza stężeniem np. `(EDP)`), frazy sklepowe (*woda perfumowana*, *bez korka*, *BNIB*, *no box*, *w folii*, *ubytek*, *SKU:...*, *batch:...*), **ale chroni** liczby w nazwach (*Baccarat Rouge 540*, *Santal 33*, *212*, *Molecule 02*, *No. 5*, *4711*, *007*) i słowa typu *Original* (*Creed Original Vetiver*). Wiersze pisane CAPS LOCKIEM poprawia inteligentnie (*Title Case* z zachowaniem `YSL`, `JPG`, `MFK`, `PDM`, `EDP`, `D&G`, liczb rzymskich oraz `de`/`la`/`pour`).
- **Ochrona przed błędnymi duplikatami (`smart`):** normalizuje diakrytyki i ligatury (`ł→l`, `œ→oe`, `ß→ss`), rozwija aliasy (`BR540`, `CDNIM`, `ADG`, `SWY`, `Christian Dior→Dior`, `Paco Rabanne→Rabanne`), toleruje literówki (`SequenceMatcher ≥ 0.80`), **ale blokuje fałszywe duplikaty** przy różnych koncentracjach, liczbach/rocznikach i tokenach flankerów (*Elixir*, *Bourbon*, *Zanzibar*, *Qahwa*, *Intense*, *Noir*, *Sport*, *Homme/Femme*…).
- **Podgląd i edycja:** 7-kolumnowa tabela (*Oczyszczona nazwa*, *Pojemność*, *Forma*, *Status*, *Surowy wpis*, *Cena*, *zł/100ml* — kolumna `zł/100ml` tylko do odczytu i sortowalna numerycznie) z obsługą klawisza **`Delete`** oraz ostrzeżeniem, że ręczne edycje chronią tabelę przed nadpisaniem; akcje zbiorcze i import działają wyłącznie na widocznych wierszach filtra (z jawnymi licznikami na przyciskach); opcje domyślne (*Forma/Poj./Cena/Tagi/Tier* → *Zastosuj do zazn.*), przycisk **`↩ Przywróć ostatnią listę`**, wybór celu (*Kolekcja* / *Lista Życzeń* / *Sklep* — istniejący lub nowy do `48` znaków; w Sklepie działa również tryb `merge_empty` z Undo) oraz automatyczne pobieranie danych w tle.

---

### 5.6 Chcę mieć & Filtr duplikatów ze sklepu

Dwie podzakładki (`src/ui/wishlist_tab.py`):

| Tryb | Jak porównuje | Kiedy używać |
| :--- | :--- | :--- |
| **`strict`** | Tylko dokładne nazwy po oczyszczeniu | Gdy zależy Ci na 0% fałszywych trafień |
| **`smart`** *(Zalecany)* | Normalizuje diakrytyki/ligatury, rozwija aliasy (`YSL`, `BR540`), toleruje literówki (`≥ 0.80`), **chroni flankery i koncentracje** | Codzienne importy, porównywarki sklepów i Koszyk |
| **`aggressive`** | Dopasowuje również zbliżone warianty/koncentracje (`≥ 0.65`) | Szybkie odsiewanie znanych linii w wielkich listach straganowych |

1. **`🧹 Filtr listy ze sklepu (Usuń co już mam)`** — wklejasz całą listę ofert sklepowych i wybierasz tryb dopasowania (`strict` / `smart` / `aggressive`).
   - Opcjonalnie usuwa też pozycje z Listy Życzeń i duplikaty wewnątrz samej listy (np. `2ml` i `100ml`). Obsługuje wczytanie plików `cp1250` (do `2 MB`), dropdown `ITEM_KINDS` w kolumnie *Forma*, dopasowanie *„W sklepach”* przez `PerfumeMatchIndex`, akcje wyłącznie na widocznych wierszach filtra (z licznikami na przyciskach), stos Undo (`Ctrl+Z`) i potwierdzenie przed nadpisaniem ręcznych edycji, oznaczanie wysłanych wierszy ikoną `✓` (blokada duplikatów) oraz eksport `.txt/.csv` i pełny `.json` (`full`). Usunięte duplikaty pokazują przyczynę i `%` pewności oraz pozwalają na **`↩ Przywróć zaznaczone`**.
2. **`⭐ Moja Lista Życzeń (N)`** — pełny odpowiednik Kolekcji (szybkie dodawanie z kontrolą duplikatów, Drag & Drop priorytetów, `BatchActionBar`, `PerfumeDetailPanel`, filtry, Smart Chips: `💰 Z ceną / 100 ml`, `🧪 Odlewki/próbki`, `⭐ Bez oceny`, `🔍 Brak linku`, do `16` zapisanych widoków) plus skrót do **`🛒 Koszyk`**.

---

### 5.7 Sklepy (multi-shop, porównywarka i import z PerfumeHub)

![Sklepy](docs/screenshots/07_shops_compare.png)

Dedykowany hub ofertowy (`src/ui/shop_tab.py`, `src/ui/shop_dialogs.py`, `src/ui/perfumehub_import_dialog.py`):

- **Wiele sklepów / sprzedawców per profil:** widok pojedynczego sklepu lub zbiorczy **`Wszystkie sklepy razem (N)`**. Każdy sklep ma nazwę (`1–48` znaków), notatkę (do `240` znaków), opcjonalny **adres WWW sklepu / ogłoszenia (`↗ Otwórz sklep`)**, **koszt wysyłki (`0–500 zł`)** oraz **próg darmowej dostawy (`0–5000 zł`)**. Możesz skopiować cały sklep do innego profilu (**`📤 Kopiuj do profilu`**).
- **`📋 Wklej ofertę` (`PasteShopOfferDialog`):** wklejasz listę odlewek/flakonów z opcją zastąpienia oferty sklepu, pomijania duplikatów z Kolekcji / Listy Życzeń / wewnątrz listy oraz osobnym podglądem *Pozycje do zapisania* vs *Wykryte duplikaty* z indywidualnymi checkboxami.
- **Filtry, chipy i sortowanie:** wyszukiwanie z `-wyklucz`, limit **`≤ ... zł/100ml`**, sortowanie m.in. po **`Cena za 1 ml / 100 ml`** oraz **`Dopasowanie do mojej kolekcji`** (na bazie wektorów gustu posiadanej kolekcji!), chipy: **`🔥 Okazje < PH`** (własna oferta tańsza od PerfumeHub o **≥ 5%**), **`🆕 Nie mam w kolekcji`**, **`💰 Z ceną / 100 ml`**, **`🔍 Brak linku`** + do `16` zapisanych widoków.
- **Porównywarka „Gdzie najtaniej?”:** w panelu detali zestawia ten sam zapach ze wszystkich zapisanych sklepów, oznacza najtańszą ofertę pucharem `🏆` i daje do `5` klikalnych przycisków przeskoku.
- **Import z linku PerfumeHub (`🌐 Z linku PH`):** akceptuje dowolny URL `perfumehub.pl` (np. `/marki/...`, `/search?...`; automatycznie wykrywa link w schowku!). Skanuje do **`10` stron paginacji**, odwiedza karty produktów, filtruje warianty wg min. pojemności (`1–500 ml`, domyślnie `50 ml`), widełek `zł/100ml`, limitu sprawdzanych pozycji, checkboxów (*testery*, *uszkodzone*, *refille*, *zestawy*), deduplikacji względem sklepu/Kolekcji oraz pozwala zmienić wybrany wariant w rozwijanym `QComboBox` w samej tabeli wyników.

---

### 5.8 Odkrywca perfum (5 źródeł i lokalny cache SQLite)

Narzędzie do odkrywania nowych zapachów (`src/ui/discovery_tab.py`, `src/discovery.py`, `src/discovery_cache.py`):

- **5 trybów źródła:**
  1. **`★ Fragrantica.pl /szukaj/`** — odpytuje indeks Algolii `fragrantica_perfumes` (strony po `60` wyników); powyżej okna `1000` wyników automatycznie dzieli zapytania po przedziałach liczby głosów (od `10 000` w dół z bisekcją), więc potrafi przeskanować całą bazę! Pełny HTML pobiera tylko gdy trzeba zweryfikować akordy lub podtyp *unisex*.
  2. **`Fragrantica.pl — grupy zapachowe`** — skanuje wszystkie `32` grupy `/grupy/*.html` (lub jedną wybraną).
  3. **`PerfumeHub.pl — popularne marki z odlewkami (A–Z)`** — `36` popularnych marek (lub wpisane ręcznie) → weryfikacja na Fragrantica.
  4. **`Fragrantica.pl — wybrane marki`** — katalogi `/marki/<Slug>.html` wpisanych marek.
  5. **`⚡ Lokalny cache`** — natychmiastowe filtrowanie offline bez żadnych zapytań HTTP.
- **Kryteria (zapisywane per profil):** 5 checkboxów płci + presety (*Damskie+*, *Męskie+*, *Wszystkie*), min. ocena (`4.00`), min. głosów (`50`), odlewka min. (`1.0 ml`) i maks. cena, flakon min. (`50 ml`), zakres `zł/100ml` (`60–500 zł`), słowa kluczowe akordów/nut (OR), pomijanie już posiadanych/życzeń, cel i limit sprawdzeń.
- **Cache SQLite (`data/discovery_cache.db`):** TTL **14 dni** dla Fragrantica (stuby z Algolii nigdy nie nadpisują pełnego HTML), **24 h** dla znalezionych ofert PerfumeHub i **12 h** dla braków na PerfumeHub. Menu **`Cache ▾`** czyści wygasłe wpisy lub cały cache.
- **Akcje na wynikach:** dodanie zaznaczonych bezpośrednio do *Listy Życzeń*, *Kolekcji* albo *Sklepu*, **`⚖️ Porównaj (2–4)`** (porównuje odkryte perfumy obok siebie przed dodaniem do bazy przez `build_perfume_from_discovery`!), otwarcie w przeglądarce oraz kopiowanie wyników i eksport CSV.

---

### 5.9 Statystyki kolekcji i Radar luk

![Statystyki](docs/screenshots/05_stats_dashboard.png)

Zakładka `📊 Statystyki` (`src/ui/stats_tab.py`) z dwiema podzakładkami: **`📊 Analityka kolekcji`** i **`📅 Dziennik noszenia`**.

- **Filtry górne (per profil):** **`Ukryj puste (0%)`**, **`Tylko pełne flakony`** (wyklucza odlewki/próbki/fiolki/miniatury i pojemności `≤ 10 ml`) oraz **`Próg sez.: ≥60% / ≥50% / ≥40%`** (zsynchronizowany z Kolekcją, Listą Życzeń i Sklepami!).
- **6 kart KPI:** *W kolekcji*, *Na liście życzeń*, *Średnia moja ocena*, *Średnia Fragrantica*, *Średnia trwałość (/10)*, *Z moimi notatkami*.
- **Interaktywne wykresy (kliknięcie paska lub kafelka filtruje Kolekcję lub skacze do perfuma!):**
  - *Dominujące akordy (Top 10)*, *Pokrycie pór roku*, *Najczęstsze marki (Top 8)*, *Rozkład Tierów S–D*, *Profil płci (Top 6)*, *Formy (Top 6)*, *Najczęstsze nuty (Top 10)*, *Najczęstsi perfumiarze (Top 8)*, *Twoje noszenie i trwałość (Top 5)*, *Postęp Areny Testów (TOP 4)* oraz *Wartość i budżet (szacunek dla Kolekcji i Listy Życzeń)*.
- **Radar luk w kolekcji (macierz 4×2):** `Zima / Wiosna / Lato / Jesień` × `Dzień / Noc` (liczy perfumy spełniające wybrany próg **`≥ 40% / 50% / 60%`** jednocześnie dla obu osi!). Wyróżnia **`0 szt. ⚠ Luka`**, **`⚠ Słabe pokrycie`** (dla kolekcji `≥ 8` szt. i min. `≤ 2`) oraz **`★ Najmocniejsze`**.
- **Skróty narzędziowe i eksport:** **`📋 Kopiuj podsumowanie`**, **`💰 Księga`**, **`🧬 DNA i Mapa 2D`**, **`✨ Rocznik`**, **`🧭 Atlas`**, **`🧹 Przegląd kolekcji (Do sprzedaży)`**.

---

### 5.10 Dziennik noszenia

![Dziennik noszenia](docs/screenshots/06_wear_log_heatmap.png)

Globalny rejestr wszystkich aplikacji i obserwacji (`src/ui/wear_log_tab.py`, `src/ui/widgets/wear_calendar.py`):

- **Heatmapa 6-miesięczna:** siatka **`26 tygodni × 7 dni`** z nawigacją **`◀ Starsze (6 mies.)`**, **`Dziś`**, **`Nowsze ▶`**, legendą `0 / 1 / 2 / 3+` wpisów oraz pełną historią niezależną od filtra zakresu. Kliknięcie dowolnego dnia ustawia precyzyjny filtr tego dnia.
- **Passa dni:** zliczana od dzisiaj (lub wczoraj, jeśli dziś jeszcze nic nie zalogowano) i wyświetlana przy `≥ 2` dniach z rzędu (`🔥 Passa: N dzień/dni`), obok *Top 3* najczęściej noszonych zapachów.
- **Filtry:** zakres (*Ostatnie 7 / 30 / 90 dni*, *Ten miesiąc*, *Ten rok*, *Własny od–do*, *Wszystkie*), typ/faza (*Projekcja i zanik*, *Tylko z Areny Testów*, *Z zapisaną pogodą*, oraz każda z 7 faz osobno), wyszukiwarka z `-wyklucz`.
- **Pogoda przy wpisach:** automatycznie dopisuje znacznik `[🌧/🌡 <temp>°C <wilg>% <warunki> <miasto>]` na początku obserwacji, jeśli wpis zalogowano przez SOTD z pobraną pogodą Open-Meteo.
- **Szybkie logowanie, edycja i undo:** **`＋ Zaloguj aplikację`** (z przyciskiem `↺ Ostatnio noszony`, `Teraz`, presetami miejsca aplikacji, kontrolą duplikatu dla `"start"`, opcjonalnym włączeniem Listy Życzeń/Sklepów i **pojedynczym, spójnym toastem** z fazą, zużyciem i przypomnieniem `(Ctrl+Z aby cofnąć)`), **`✎ Edytuj` (`F2` / `Ctrl+E`)** z możliwością przepięcia wpisu na inny perfum z zachowaniem pogody, **`🗑 Usuń` (`Delete`, wielokrotny wybór)** oraz **`↩ Cofnij` (`Ctrl+Z`)** — przywraca usunięte wpisy **wraz z rekordami pogody**.
- **Eksport:** **`📋 Kopiuj (Markdown)`** oraz **`💾 Eksportuj...`** do **`.md`** albo **`.csv`** (`utf-8-sig`, separator `;`). *(Brak eksportu do `.json` bezpośrednio z tej podzakładki).*

---

### 5.11 Eksport / Backup i Import JSON / CSV / TSV / XLSX

![Eksport / Backup](docs/screenshots/18_export_backup.png)

Centrum danych (`src/ui/export_tab.py`, `src/exporter.py`, `src/tabular_importer.py`, `src/db_backup_mixin.py`):

- **Zakresy list:** *Moja Kolekcja*, *Lista Życzeń*, *Sklepy* (wszystkie lub jeden wybrany) — **lub tymczasowy zakres `🔎 Przekazany wybór / filtr (N poz.)`** wysłany z menu `📋 Kopiuj widoczne ▾` albo `BatchActionBar` (z banerem i przyciskiem **`✕ Wróć do pełnych list`**).
- **5 formatów eksportu:**
  1. **JSON (`.json`):** 3 szablony (*Konfigurowalny / Pełna baza*, *Tylko lista nazw*, *Nazwy + linki + oceny + notatki*), **`18` sekcji pól do wyboru** (domyślnie w UI `8`: `brand_official`, `specs`, `description`, `similar`, `accords`, `notes`, `fragrantica_metrics`, `parfumo_metrics`), 4 presety (*Wszystkie*, *Kompaktowy*, *Bez prywatnych*, *Odznacz*), **`Pomiń puste pola`** oraz **`⚔️ Dołącz Arenę i Dziennik`**.
  2. **Tekst (`.txt`):** 4 szablony (*Numerowany ranking*, *Tylko czyste nazwy*, *Lista z linkami Fragrantica*, *Pełny raport*).
  3. **CSV dla Excel (`.csv`):** `36` kolumn, separator `;`, `utf-8-sig`, opcja *Przecinek dziesiętny (Excel PL)*.
  4. **Excel (`.xlsx`):** `36` kolumn, arkusz `Moje Perfumy`, zamrożony nagłówek `A2`, bezpieczne hiperłącza HTTP/HTTPS.
  5. **Markdown (`.md`):** tabela Markdown z dynamicznymi kolumnami.
  - Podgląd na żywo (do `150 000` znaków) z wyszukiwarką + skróty do *Karty PNG*, *Katalogu HTML / LAN*, *Kalendarza `.ics`*, *Etykiet PDF/PNG*, *Importu CSV/XLSX*, *Kopii `.db`*, *Przywracania `.db`* i *Importu JSON*.
- **Import JSON (`import_from_json_archive`):** przy wykryciu duplikatów pyta o strategię: **`Pomiń duplikaty (zalecane)`**, **`Nadpisz istniejące`** *(zachowuje ID, profil, sklep, rangę, datę utworzenia i własną okładkę)* lub **`Dodaj jako nowe kopie`**. Bezduplikatowo scala także sklepy, sesje Areny i notatki Dziennika. Limity bezpieczeństwa: maks. **`25 MB`**, `25 000` perfum/sesji, `50 000` wpisów Dziennika, `2 000` sklepów.
- **Import CSV / TSV / XLSX z mapowaniem kolumn (`📥 Import CSV/XLSX...`):**
  - Kodowania CSV/TSV: `utf-8-sig → utf-8 → cp1250 → latin-1`; automatyczna detekcja separatora (`\t`, `;`, `|`, `,`); wybór arkusza dla `.xlsx`; podgląd pierwszych `15` wierszy.
  - **`12` pól mapowania** (z auto-zgadywaniem po nagłówkach PL/EN): *Nazwa (wymagane)*, *Marka*, *Pojemność*, *Forma*, *Cena*, *Ocena (0–10)*, *Tier (S–D)*, *Pozostało %*, *Notatki*, *Tagi*, *Link Fragrantica*, *Data zakupu* (gdy podano cenę > 0 PLN i datę, automatycznie dopisuje transakcję `buy` do Księgi!).
  - **3 tryby duplikatów:** *Pomiń istniejące*, *Uzupełnij puste pola* (opcjonalnie też z dodaniem transakcji), *Dodaj kopię*.
- **Kopie zapasowe SQLite (`.db` / `.bak`):**
  - **Dzienne kopie automatyczne:** `data/backups/moje_perfumy_YYYY-MM-DD.db`, rotacja **`7` ostatnich kopii**.
  - **Kopia ręczna:** atomowe `sqlite3.Connection.backup()`.
  - **Bezpieczne przywracanie:** limit `256 MB`, odczyt w trybie `mode=ro` + `PRAGMA trusted_schema = OFF`, odrzucenie triggerów/widoków/virtual tables, **`PRAGMA quick_check`**, próbna migracja w `:memory:`, `PRAGMA foreign_key_check` + `9` sprawdzeń spójności międzyprofilowej, automatyczny backup **`.pre_restore_*.bak` (rotacja do `5` kopii)** oraz automatyczny rollback przy błędzie.

---

## 6. Wzbogacanie online i Auto-Sync w przeglądarce (Tampermonkey)

### 6.1 Cztery źródła danych i scoring dopasowania

`PerfumeEnricher` (`src/enrichment/service.py`) działa dwufazowo:
- **Faza 1 (równoległa, do 3 wątków):** równolegle odpytuje **Fragrantica**, **Parfumo** i **PerfumeHub**.
- **Faza 2 (sekwencyjna):** **Scento API** (korzysta już z oczyszczonej marki i oficjalnej nazwy z Fazy 1). Jeśli Fragrantica nie znalazła wyniku, a PerfumeHub ustalił markę, uruchamia się jeszcze szybki lookup w katalogu marki na Fragrantica.

| Źródło | Próg dopasowania | Co dokładnie pobiera |
| :--- | :---: | :--- |
| **Fragrantica (`.pl` / `.com`)** | `≥ 0.42` *(Odkrywca: `0.40`)* | Link `.pl`/`.com`, marka, oficjalna nazwa, rok, płeć, perfumiarz, opis, okładka (`data/images/bottle_<sha1>.*`, maks. `5 MB`, nigdy nie nadpisuje `bottle_custom_*`), akordy z kolorami, piramida nut, do `8` podobnych, ocena `/5` + głosy, pory roku, dzień/noc, głosy płci, trwałość i projekcja `/5`. |
| **Parfumo (`.com`/`.net`/`.de`)** | `≥ 0.45` | Link, oceny `/10` i liczby głosów (*Zapach*, *Trwałość*, *Projekcja*, *Flakon*, *Cena/Jakość*), *Masculine %*, *Modern %* (+ fallback: koncentracja, perfumiarz, okładka, nuty). |
| **PerfumeHub (`.pl`)** | `≥ 0.50` *(Odkrywca: `0.35`)* | Link, najniższa cena, pojemność, `zł / 100 ml`, `best_per_100ml` (dla `≥ 15 ml`), liczba ofert, etykieta wariantu oraz do `12` wariantów pojemnościowych. |
| **Scento API** | `≥ 0.52` | Link, rodzina, podrodzina, `character_words`, `signature_materials` (+ fallback: marka, nazwa, rok, perfumiarz, koncentracja, opis, nuty, pory roku i dnia). |

Wzór dopasowania: `score = recall * 0.65 + precision * 0.35` (`+0.15` zgodna koncentracja, `-0.20` sprzeczna, `-0.25` nadmiarowy flanker, `-0.30` brakujący flanker, `+0.25` identyczny zbiór tokenów, `+0.03` bonus dla `fragrantica.pl`; wymaga co najmniej 1 trafienia spoza samej marki).

### 6.2 Polityka rate-limit, Circuit Breaker i retry

- **Bezpieczeństwo HTTP:** ochrona SSRF (tylko publiczne IP na poziomie gniazda), maks. `5` przekierowań, limit `8 MB` HTML/JSON, `5 MB` obrazu, timeout `12 s` (`connect ≤ 5 s`).
- **Rate limiter per host:** domyślnie `0.8 s`, **Fragrantica `9.0 s`**, **Parfumo `10.0 s`** (wspólny dla `.com/.net/.de`); przy HTTP `429` rośnie adaptacyjnie (`×1.5`, do `20.0 s`). *(Odkrywca ma osobny rytm: PerfumeHub `0.45 s`, Fragrantica `3.20 s`).*
- **Circuit Breaker:** HTTP `403`/Cloudflare → cooldown **`15 min`** (`900 s`); soft-block HTTP `200` (CAPTCHA / *Just a moment...*) → **`5 min`** (`300 s`); HTTP `429` → **`3 min`** (lub `Retry-After`, maks. `15 min`); DDG `202` → **`2 min`**; błędy przejściowe/`5xx` → `45 s` po `2` kolejnych błędach. Cooldowny możesz wyzerować w **`Logi i diagnostyka → 🔓 Resetuj blokady sieci`**.
- **Automatyczne retry:** przy HTTP `429` kolejka odlicza cooldown (w trybie 1 źródła do `600 s`, wieloźródłowym do `60 s`) i ponawia zadanie dokładnie **1 raz**.

### 6.3 Mostek HTTP `127.0.0.1:47621` i skrypty Tampermonkey

Jeśli serwisy blokują bezpośrednie zapytania z Pythona, dwa dołączone skrypty odczytują już wyrenderowaną stronę z Twojej normalnej karty przeglądarki i wysyłają ją na lokalny mostek **`http://127.0.0.1:47621`** (`src/parfumo_bridge.py`).

| Skrypt | Wersja | Obsługiwane domeny | Skrót w przeglądarce | TTL sesji |
| :--- | :---: | :--- | :---: | :---: |
| [`scripts/moje_perfumy_parfumo.user.js`](scripts/moje_perfumy_parfumo.user.js) | `2.2.0` | `parfumo.com`, `.net`, `.de` (`/Perfumes/*`, `/Parfums/*`, `/s_perfumes_x.php*`) | **`Alt+M`** | `10 min` *(redirect: `25 s`)* |
| [`scripts/moje_perfumy_fragrantica.user.js`](scripts/moje_perfumy_fragrantica.user.js) | `1.0.1` | `fragrantica.pl` (`/perfumy/*`, `/szukaj/*`), `fragrantica.com` (`/perfume/*`) | **`Alt+M`** | `15 min` *(redirect: `25 s`)* |

**Instalacja krok po kroku:**
1. Zainstaluj rozszerzenie **Tampermonkey** w Chrome / Edge / Firefox / Brave.
2. W aplikacji otwórz **`Pobierz dane → Auto-sync ocen z Parfumo (przeglądarka)...`** (albo Fragrantica) — na dole okna są przyciski **`📋 Kopiuj kod skryptu`** i **`📂 Otwórz folder skryptu`**.
3. Zaimportuj oba pliki `.user.js` do Tampermonkey i zezwól na `@connect 127.0.0.1`.

**Dwa tryby pracy:**
- **Tryb ręczny:** na otwartej karcie zapachu klikasz **`✦ Wyślij do MojePerfumy`** (Parfumo, lub **`Alt+M`** — automatycznie przewija stronę, by doładować *Audience & Style* `Masculine/Modern %`!) albo **`🌸 Wyślij do MojePerfumy`** (Fragrantica). Jeśli aplikacja jest wyłączona, skrypt Parfumo kopiuje JSON do schowka jako fallback pod **`Ctrl+Shift+V`** w aplikacji.
- **Tryb wsadowy Auto-Sync:** uruchamiasz kolejkę w aplikacji (możesz wybrać zakres brakujących/wszystkich, odstępy np. `2.2 / 3.5 / 5.0 s` dla Parfumo i `3.5 / 5.0 / 7.0 / 10.0 s` dla Fragrantica, limity partii oraz opcję automatycznego wyszukiwania dla pozycji bez linku!). Aplikacja otwiera **1 kartę** z jednorazowym losowym tokenem w fragmencie `#mp_sync=...` (nie trafia do serwera docelowego i od razu znika z paska adresu). Pływający baner pozwala pominąć (`⏭ Pomiń`) lub zatrzymać kolejkę (`⏹ Zatrzymaj`).

**Endpointy i limity mostka:** `GET /api/ping`, `POST /api/parfumo` (maks. `128 KB`), `POST /api/fragrantica` (maks. `2 MB`, skrypt kompresuje DOM usuwając `script/style/svg`), `POST /api/*/skip`, `POST /api/*/stop`. Wymaga dokładnego `Host: 127.0.0.1:47621`, sprawdza `Origin`, wymaga `Content-Type: application/json`, porównuje token przez `secrets.compare_digest` i ogranicza liczbę równoległych połączeń do `8`.

---

## 7. Kompletny przewodnik po narzędziach specjalistycznych

Wszystkie poniższe narzędzia uruchomisz z górnego paska (`Co dziś nałożyć?`, `Kapsuły`, `Stragan`, `Więcej ▾`), z odpowiednich zakładek albo błyskawicznie przez **`Ctrl+K`**.

### 7.1 Doradca Dnia (SOTD) z pogodą Open-Meteo

![Doradca Dnia SOTD](docs/screenshots/08_sotd_dialog.png)

Dobieracz **Top 3 / Top 5 / Top 10** zapachów na dziś (`src/ui/sotd_dialog.py`, `src/sotd_recommender.py`, `src/weather_service.py`):

- **Filtry:** pora roku (domyślnie auto wg miesiąca), pora dnia (`Dzień` dla `6:00–16:59`, inaczej `Noc / Wieczór`), pole okazji/tagu/akordu/nuty (+ klikalne chipy **Top 6** tagów), **wybór trybu puli** (*Wszystkie formy* / **`🧴 Tylko pełne flakony`** / **`🧪 Tylko odlewki i próbki`** / **`📉 Denkowanie (≤20% lub próbki)`**), **`Pomiń z ost. X dni`** (`0–60`, domyślnie `5`), przycisk **`🎲 Losuj`** (omija już pokazane, aż przejrzy całą pulę).
- **Karta propozycji:** pokazuje także **licznik dotychczasowych noszeń** (`Noszony: N×`), **1-liniowy skrót Twojej stałej notatki (`📝 user_notes`)**, a jeśli dla danego zapachu istnieje zapisany przepis w Laboratorium Layeringu — **pigułkę `🧪 Przepis: <Nazwa>`**, która jednym kliknięciem loguje cały przepis z odliczeniem psików i pełnym `↩ Cofnij` na toaście!
- **Pogoda Open-Meteo (bez klucza API, `30-min` cache; auto-pobranie respektuje cache):** wpisz miasto (zapamiętywane per profil) i kliknij **`🌦 Pobierz pogodę`** (albo **`✕ Wyczyść pogodę`**). Pobiera `temperature_2m`, `relative_humidity_2m`, `precipitation`, `wind_speed_10m` i `weather_code`. Przelicza temperaturę odczuwalną (`temp − 2°C` przy wietrze `≥ 25 km/h`) i automatycznie ustawia sezon (`≤ 7°C` Zima, `7–15°C` Jesień, `15–22°C` Wiosna, `≥ 22°C` Lato — bez nadpisywania ręcznie wybranej pory roku), wyświetla wskazówki (np. *deszcz / wysoka wilgotność / silny wiatr*), a przy deszczu **`≥ 0.2 mm`** (lub `condition` `deszcz`/`burza`) albo wilgotności **`≥ 75%`** premiuje projekcję `≤ 6.5` (`+4 pkt`) i lekko karze mocarzy `≥ 8.5` (`−3.5 pkt`).
- **Punktacja (`recommend_sotd`):** baza `50` + sezon (`+0..32`, `≥ 55%` wyświetla powód) + pora dnia (`+0..20`) + trafienie w tag (`+28`) / akord (`+18`) / nutę (`+14`, a gdy pole niepuste — filtruje wyłącznie dopasowane) + jakość (priorytet Arena BT `−15..+28`, potem ocena własna, potem Fragrantica) + bonus za Tier (`S:+18, A:+12, B:+6, C:+1, D:−4`) + rotacja (kara za ostatnie `X` dni, bonus `+do 14` dla nienoszonych `≥ 14` dni) + mały losowy szum `0..4.5`.
- **Akcje i ergonomia:** przypinanie kart **`📌`** (nie znikają przy losowaniu), **`← Poprzednie`** (historia losowań), skróty **`R`** (losuj), **`1–3`** (wybór karty) i **`Ctrl+Z`**, **`🧴 Zakładam dziś!`** (pyta przy duplikacie z dzisiaj, zapisuje wpis `start` z opcjonalną notatką i snapshotem pogody, a po zamknięciu okna daje toast **`"↩ Cofnij"`** przywracający notatkę i ewentualnie odjęty `%` / akumulator `worn_ml_acc`), **`👁 Pokaż`**, **`🧪` (Layering)**, **`✕ Nie dziś`** (dzienna lista odrzuceń per profil z **`↩ Cofnij odrzucenie`** i **`↺ Resetuj pominięte`**).

### 7.2 Turniej pucharowy 4/8/16/32

![Turniej pucharowy](docs/screenshots/09_tournament.png)

Drabinka eliminacji (`src/ui/tournament_dialog.py`, `src/tournament_engine.py`):

- **Rozmiary:** `4`, `8`, `16` lub `32` zapachy (niepełna pula automatycznie dostaje wolne losy *bye* z awansem do 2. rundy; pary 1. rundy klasycznie `1 vs N`, `2 vs N−1`...).
- **Rozstawienie:** *Arena BT*, *Tier S–D* albo *Losowe*.
- **Filtry przed startem:** *Tier*, *Sezon* (`≥ 60%`), *Płeć*, marka/nazwa, *Tylko pełne flakony* (`> 10 ml`).
- **Opcja `Zapisuj mecze też do Areny` (`feed_arena`):** każdy rozstrzygnięty mecz zapisuje 2-osobową sesję w Arenie (cofanie/reset/usuwanie turnieju automatycznie usuwa powiązane sesje bez duplikatów).
- **W trakcie turnieju:** zapisywanie w SQLite, *Wczytaj*, *Zmień nazwę*, **`↩ Cofnij mecz`**, **`↺ Resetuj drabinkę`**, **`⚖️ Porównaj parę`** na każdym meczu, a po finale eksport **karty mistrza PNG (`760×280 px`)** i kopiowanie do schowka.

### 7.3 Porównywarka 2–4 zapachów

Okno **`⚖️ Porównaj`** (`src/ui/compare_perfumes_dialog.py`) uruchamiane z paska akcji zbiorczych, Areny, Turnieju, Dupe Findera lub podobieństw:

- Porównuje **`2` do `4` zapachów** obok siebie (gdy > 4, przycina z ostrzeżeniem; przycisk **`✕ Usuń z porównania`** redukuje do min. 2).
- U góry podsumowuje **`✦ Wspólne akordy`** i **`✦ Wspólne nuty`** (do 12).
- **Wiersze i zwycięzcy:** rozdzielono wiersze **`👤 Moja ocena / Tier`** oraz **`🌐 Ocena społeczności`** (dzięki czemu ocena z portalu nie wygrywa z Twoją własną oceną), ceny mają adnotację źródła (`własna` / `szac. PH`) i zwycięstwo cenowe jest przyznawane tylko dla porównywalnego źródła. Pory roku pokazuje od **`≥ 45%`**, porę dnia od **`≥ 55%`**; zwycięzcy podświetlani są na zielono z ikoną `🏆` (obsługa remisów).
- Checkbox **`Tylko różnice`** ukrywa identyczne wiersze (działa także w **`📋 Kopiuj tabelę (Markdown)`**), a przycisk **`⚔️ Przetestuj tę grupę w Arenie`** wysyła zapachy z Kolekcji/Życzeń prosto na stół Areny.

### 7.4 Garderoba kapsułowa, Taca Miesiąca i wyjazd

`CapsulePlannerDialog` (`src/ui/capsule_planner_dialog.py`, `src/capsule_planner.py`):

- **2 tryby:** **`📅 Taca Miesiąca`** oraz **`✈️ Wyjazd (bagaż)`** (uwzględnia zapotrzebowanie **`0.5 ml/dzień`**, liczbę dni `1–60`, łączny limit `0–500 ml` oraz opcję *Ukryj bez pojemności*).
- **Parametry:** pora roku (lub *auto*), liczba pozycji (`2–16`, domyślnie `6`), *Preferuj odlewki/próbki*.
- **Algorytm różnorodności (*set-cover*):** przydziela kolejno do `6` ról (*Dzień / Casual*, *Biuro / Czysty*, *Wieczór / Wyjście*, *Specjalna okazja*, *Świeży kontrast*, *Komfortowy / Baza*), odejmując karę `−max_sim × 38` za podobieństwo cosinusowe akordów do już wybranych pozycji — dzięki czemu nie dostaniesz pięciu klonów tego samego DNA!
- **Zarządzanie:** ręczne dodawanie (z ostrzeżeniem o limicie ml i potwierdzeniem dla pustych flakonów `0%`), zamiana z zachowaniem roli slotu i limitu `max_total_ml`, usuwanie z cofaniem **`Ctrl+Z`**, ostrzeżenie o niezapisanych zmianach również przy przycisku **`Zamknij`**, blokada duplikatów nazw kapsuł, śledzenie postępu użycia w okresie (`X/Y zapachów · ✓ noszony / ○ czeka`) oraz **`📋 Kopiuj listę pakowania`**.

### 7.5 Eksport kalendarza rotacji (`.ics`, RFC 5545)

`CalendarExportDialog` (`src/ui/calendar_export_dialog.py`, `src/ical_exporter.py`):

- **Źródła:** *cała kolekcja*, dowolna *zapisana Kapsuła* albo *Historia Dziennika noszenia* (`start` jako 20-min wydarzenia z pogodą).
- **Opcje:** data startu, `1–90` dni (domyślnie `14`), godzina poranna (`08:00`), czas trwania (`5–240 min`, domyślnie `30`), **`Alarmy +3h / +8h`** (`VALARM`), *Pomiń puste flakony*, *Losowa kolejność* z przyciskiem *Przelosuj*, czas lokalny lub **UTC (`Z`)**.
- **Zgodność RFC 5545:** CRLF, zawijanie wierszy do `≤ 75` oktetów UTF-8, `X-WR-CALNAME`, deterministyczne `UID` — działa od razu w **Google Calendar, Apple Calendar i Outlook**. Podgląd surowego `.ics`, zapis pliku, kopiowanie oraz otwarcie w domyślnym kalendarzu.

### 7.6 Koszyk budżetowy

![Koszyk](docs/screenshots/21_shopping_cart.png)

`ShoppingCartDialog` (`src/ui/shopping_cart_dialog.py`, `src/shopping_cart.py`):

- Łączy **Listę Życzeń i wszystkie Sklepy** (zaznaczenia, ilości sztuk **`qty`**, lokalne korekty cen **`price_overrides`** i przełącznik szacunków PH zapisują się per profil w `cart_state_p<id>`).
- **Priorytety:** *najlepsza cena/100ml*, *najwyższy Tier / ocena*, *kolejność na liście*. Możesz wpisać lokalną cenę w dowolnym wierszu (natychmiast przelicza `zł/100ml`, alerty i sumy), ustawić ilość `qty` (uwzględnianą w sortowaniu, schowku, auto-doborze, Kolekcji i Księdze) oraz cofnąć auto-dobór lub czyszczenie (**`↩ Cofnij` / `Ctrl+Z`**).
- **`🚚 Wylicz wysyłkę`** sumuje koszty przesyłek dla zaznaczonych pozycji ze sklepów z uwzględnieniem progów darmowej dostawy.
- **`✨ Dobierz pod budżet`** zachłannie kompletuje najkorzystniejszy zestaw mieszczący się w budżecie (`0–50 000 zł`) bez dublowania pary `(nazwa, forma)`.
- **Kolumna `Alerty` i 1-klikowa podmiana:** od razu ostrzega, jeśli ten sam zapach jest **taniej w innym sklepie** (dopasowanie **`PerfumeMatchIndex(mode="smart")` + `fragrantica_url`**, więc rozpoznaje aliasy marek typu `YSL` ↔ `Yves Saint Laurent`!) albo jest **podobny do posiadanego flakonu** (próg **≥ 72%**). **Dwuklik na komórce `Alerty`** podmienia pozycję na tańszą ofertę (albo otwiera Porównywarkę z podobnym flakonem), a przycisk **`🔄 Podmień na tańsze sklepy (N)`** na dolnym pasku hurtowo zamienia wszystkie zaznaczone pozycje na tańsze odpowiedniki — z **sumowaniem ilości `Szt.`** przy złączeniu duplikatów, czyszczeniem osieroconych `price_overrides` i pełnym `↩ Cofnij`!
- **Finalizacja i Optymalizator:** **`📋 Kopiuj zamówienie`**, **`🧮 Optymalizuj koszyk...`** (przenosi ustawione **`qty`** i **`price_overrides`** w obie strony!), opcjonalne **`Zaksięguj zakupy w Księdze Transakcji`** (*Zakończona* / *W drodze*) oraz **`✓ Przenieś kupione do Kolekcji`**.

### 7.7 Optymalizator podziału zamówienia (Multi-Shop)

`OrderOptimizerDialog` (`src/ui/order_optimizer_dialog.py`, `src/order_optimizer.py`):

- Dla wybranych pozycji (domyślnie Lista Życzeń lub tag *Do dokupienia*) dopasowuje oferty we wszystkich sklepach (dopasowanie **`smart` + `fragrantica_url`**, filtr *Tylko ten sam rodzaj*, opcjonalnie fallback cen PH; przy wejściu z Koszyka zachowuje ilości `qty` i `price_overrides` i przepisuje je na nowo wybrane ID ofert przy powrocie!) i wyznacza do **3 unikalnych planów**:
  1. **`💸 Najtańszy plan (z wysyłką)`** — dokładny algorytm *branch-and-bound* dla **`≤ 12` pozycji** (powyżej `12` — heurystyka zachłanna z progami darmowej dostawy).
  2. **`📬 Najmniej paczek`** — *greedy set-cover* minimalizujący liczbę sprzedawców/przesyłek.
  3. **`📦 Jedna paczka: <sklep>`** — najlepszy pojedynczy sklep pod kątem pokrycia i ceny.
- Akcje: **`📋 Kopiuj wybrany plan`**, **`📨 Kopiuj 1 sprzedawcę`** (gotowa wiadomość) oraz **`🛒 Otwórz plan w Koszyku`** (z opcją zastąpienia koszyka i przepisania wyliczonej wysyłki).

### 7.8 Centrum Okazji, alerty cenowe, ATL i historia cen PerfumeHub

![Centrum Okazji](docs/screenshots/15_deals_center.png)

`DealsCenterDialog` (`src/ui/deals_center_dialog.py`, `src/price_watchlist.py`) i `PriceHistoryDialog` (`src/ui/price_history_dialog.py`):

- **Reguły alertów:** ustaw dla dowolnego perfuma z Kolekcji lub Życzeń docelową cenę `zł/100ml` oraz minimalny spadek (`1–90%`, domyślnie `10%`); ostrzega przed nadpisaniem istniejącej / ponownym włączeniem wyłączonej reguły, wspiera cofanie usuwania (**`Ctrl+Z`**) oraz hurtowe **`🔔 Alert dla całej Listy Życzeń`**.
- **4 typy wykrywanych okazji:**
  - *Osiągnięto cel* (`cur_p100 ≤ target_per_100ml + 0.01`),
  - *Spadek vs średnia* (bez własnej reguły próg domyślny **`−5.0%`**, wymaga `≥ 2` odczytów spójnej pojemności),
  - ***ATL* (historyczne minimum)** (`≥ 2` odczyty, `cur_p100 ≤ min + 0.5` oraz spadek `≤ −2.0%`),
  - *Taniej w sklepie* (oferta sklepu `< 95%` ceny PH z rozróżnieniem flakon/odlewka).
- **Skanowanie:** przycisk **`🔍 Skanuj obserwowane ceny`** odświeża ceny `perfumehub_only=True` w tle; opcja **`Sprawdzaj lokalne okazje przy starcie`** (domyślnie wyłączona) pokazuje przy uruchomieniu toast z liczbą wykrytych okazji (bez zapytań sieciowych!).
- **Historia cen PerfumeHub (`📈 Historia (N)` w panelu detali):** automatyczny zapis przy odświeżaniu z **24-godzinną deduplikacją**, podsumowanie *Min / Max / zmiana*, filtr pojemności, eksport Markdown i CSV oraz **ręczne usuwanie outlierów** (`🗑 Usuń zaznaczone` + `↩ Cofnij`).

### 7.9 Kreator Straganu, Rozlewek i Rezerwacji

![Studio Odlewek](docs/screenshots/11_decant_studio.png)

`DecantStudioDialog` (`src/ui/decant_studio_dialog.py`, `src/decant_studio.py`) — 3 zakładki:

1. **`🧴 Oferty rozlewki`:** stawka `0.1–200 zł/ml`, rezerwa własna (`keep_ml`, `0–500 ml`), status *Aktywna / Wstrzymana*, notatka; wzór dostępności: `available_ml = max(0, current_ml − keep_ml − reserved_ml)` (zliczając rezerwacje `reserved` i `paid`).
2. **`📋 Rezerwacje kupujących`:** nick, objętość (`0.5–200 ml`), koszt szkła auto-uzupełniany wg rozmiaru (`2ml→2 zł, 3ml→2.5 zł, 5ml→3 zł, 10ml→3.5 zł, 15ml→4.5 zł, 20ml→5.5 zł`), filtry statusów (*Zarezerwowane*, *Opłacone*, *Wysłane*, *Anulowane*), **ochrona przed overbookingiem** (ostrzeżenie przy przekroczeniu `available_ml`).
   - Status **`📦 Wysłane`** automatycznie **odejmuje `volume_ml` z `remaining_pct` flakonu** i (jeśli zaznaczono) **księguje sprzedaż w Księdze Transakcji** z tagiem `[rez#<id>]`.
   - Cofnięcie wysyłki, zmiana statusu z `shipped` lub usunięcie rezerwacji/oferty **dolewa z powrotem płyn do flakonu** i aktualizuje/usuwa powiązany wpis w Księdze!
3. **`📤 Ogłoszenie i Cennik PNG`:** generuje gotowe ogłoszenie dla wybranych rozmiarów (np. `5, 10 ml`) w **4 formatach**: *Markdown*, *Zwykły tekst*, *BBCode (forum)* i *CSV (`;`)* oraz zapisuje **kartę cennika PNG (`840 px`, maks. 24 aktywne oferty)**.

### 7.10 Generator etykiet na odlewki (A4 PDF / PNG)

`DecantLabelsDialog` (`src/ui/decant_labels_dialog.py`, `src/label_sheet_renderer.py`):

- **3 rozmiary na arkuszu A4 (`210×297 mm`):**
  - `38 × 21 mm` (małe fiolki / próbki — **`60` szt./str.**),
  - `45 × 25 mm` (odlewki 5–10 ml — domyślny, **`40` szt./str.**),
  - `63 × 38 mm` (duże flakony / atomizery — **`21` szt./str.**).
- **Opcje:** styl *Obsidian Gold* albo *jasny*, *Pokaż nuty* (pierwsze 4) lub tryb **`Akordy`**, **`Zawijaj tytuł (2 linie)`**, **`Nick kupującego`**, *Dołącz batch* (wybór konkretnego kodu partii z Batch Trackera), nadpisanie pojemności, *Kopii: `1–20`*, **`Pomiń pola`** (dla napoczętych arkuszy naklejek!) oraz **nadpisania pojemności i liczby kopii dla pojedynczej zaznaczonej pozycji**.
- **Kalibracja arkusza (`▸ Kalibracja arkusza (mm / marginesy / DPI)`):** opcja **własnego rozmiaru etykiety** (szer. `15–190 mm`, wys. `10–260 mm`), marginesów `Mx`/`My` (`0–40 mm`), odstępów `Ox`/`Oy` (`0–20 mm`), ramki (*ciągła*, *przerywana*, *brak*) oraz rozdzielczości **`150 DPI` / `300 DPI`**.
- **Kontekstowy tryb rezerwacji:** przycisk **`🏷 Etykiety...`** w Straganie przekazuje **zaznaczone wiersze rezerwacji** (`selected_reservation_ids`) — w generatorze możesz przełączać zakres (**`Tylko zaznaczone (N)`** / **`Wszystkie rezerwacje`**) oraz filtrować statusy (**`Opłacone + Zarezerwowane`**, **`Tylko opłacone`**, **`Wszystkie (z wysłanymi)`**).
- **Eksport:** wielostronicowy podgląd, **`📄 Zapisz PDF (A4)...`** (`150 DPI`) oraz **`🖼️ Zapisz PNG (wszystkie strony)...`** (`1240×1754 px`, sufiksy `_s1`, `_s2`…).

### 7.11 Księga Transakcji, paczki w drodze i Cost-Per-Wear (CPW)

![Księga Transakcji](docs/screenshots/12_ledger_cpw.png)

`LedgerDialog` (`src/ui/ledger_dialog.py`, `src/ledger_analytics.py`):

- **Górne KPI:** *Zrealizowane zakupy* (+ *YTD*), *Wysyłki*, *Odzysk*, *Bilans netto* (`zakupy + wysyłki − sprzedaż`), *Zamówione w drodze* (`szt.` i `zł`) oraz *Śr. koszt/noszenie* (plus osobny wiersz KPI dla przefiltrowanego widoku).
- **Zakładka `📒 Transakcje i paczki`:** 5 typów (*Zakup*, *Sprzedaż*, *Wysyłka / szkło*, *Prezent otrzym.*, *Prezent oddany*), 3 statusy (*W drodze* `ordered`, *Dostarczona*, *Zakończona*), walidacja kwoty `> 0 zł` dla `buy`/`sell`/`shipping` (`0 zł` dozwolone dla prezentów), zachowanie własnej nazwy w edytowalnym polu *Perfum*, przycisk **`↳ Cena/poj.`**, **dwukierunkowa synchronizacja zakupu (`buy`)**: checkboxy **`Uzupełnij cenę/poj. flakonu (jeśli puste)`** (ustawia `collection_changed = True`, aby Kolekcja odświeżyła się po zamknięciu Księgi) oraz **`Zarejestruj batch`** (tworzy `BatchRecord`, jeśli podano nowy kod partii). Dalej: **`📬 Odbierz paczkę`** z potwierdzeniem i cofaniem **`Ctrl+Z`**, masowa zmiana statusu, batch code, nr paczki, dokładny filtr `initial_perfume_id`, szukanie bez polskich znaków z `-wyklucz`, cofanie usunięć z zachowaniem `created_at` i eksport **CSV (`;`, `utf-8-sig`, klucz profilowy `export_csv_decimal_comma_p<id>`)**.
- **Zakładka `📊 Cost-Per-Wear i zużycie`:** koszt bazowy netto z Księgi (`buy − sell`, fallback na wycenę perfuma), **`CPW = basis / wear_count`**, prognoza miesięcy pozostałych do denka (`est_months_left`, wymaga `wear_count ≥ 2` i `≥ 7` dni rozpiętości; stała `10 psików = 1 ml`, domyślnie **`4.0 psiki/użycie`**, regulowane `1–20`), chipy filtrujące (w tym *Najwyższy CPW* sortowane malejąco) i eksport CSV.
- **Zakładka `📈 Podsumowanie`:** sortowalne tabele miesięczne i per sklep (kolumny *Sprzedaż* i *Bilans netto*), filtr roku wraz z opcją ***Wszystkie lata*** oraz eksport **`📋 Kopiuj raport (MD)`** zawsze dla aktualnie otwartej zakładki.

### 7.12 Dziennik maceracji, kodów partii (batch) i PAO

`BatchTrackerDialog` (`src/ui/batch_tracker_dialog.py`, `src/batch_tracker.py`):

- Zapisuje kod partii (do `48` znaków) oraz status (*⏳ Odpoczywa*, *✓ Gotowy*, *🕰 Dojrzały*); przy otwarciu z menu konkretnego zapachu pokazuje **chip `Filtr: <Nazwa zapachu> ✕`** (taki sam jak w Księdze Transakcji); zawiera **wbudowany offline dekoder kodów partii (`decode_batch_code_hint`)** dla popularnych schematów (z ostrzeżeniem przy datach późniejszych niż data otwarcia lub z przyszłości), osierocone partie oznacza jako `[archiwum]`, pilnuje spójności (`opened ≥ produced`) i duplikatów kodu.
- **Checkpointy maceracji:** dolna tabela historii testów (`Data`, `Trwałość 0–24 h`, `Obserwacja`) z automatycznym wyliczaniem przyrostu **`Δ trwałości`** między pierwszym i ostatnim wpisem (np. `+2.5 h`) oraz potwierdzeniem i **`Ctrl+Z`** przy usuwaniu.
- **Progi i alerty PAO (per profil, `batch_pao_thresholds_p<id>`):** **`36 mies.`** dla zapachów, których pierwsze 3 akordy zawierają świeże grupy (*citrus/cytrusowy, aquatic/wodny, green/zielony, ozonic/ozonowy*), **`60 mies.`** dla pozostałych. Alert zgłasza przekroczenie sugerowanego PAO albo informuje, że partia *Odpoczywa już ≥ 2 mies. — gotowa do ponownego testu!*.
- Akcje: filtr *⚠ Tylko z alertem PAO/test*, cofanie zmian/usunięć, skrót do Etykiet oraz **`📋 Kopiuj raport (MD)`**.

### 7.13 Asystent przeglądu kolekcji (Declutter)

`DeclutterDialog` (`src/ui/declutter_dialog.py`, `src/declutter_analyzer.py`) — pomaga świadomie odchudzić półkę (pomija puste `0%`):

- **3 zakładki kandydatów:**
  1. **`🧬 Zdublowane DNA`** — zapachy o podobieństwie **≥ 78%** do innego flakonu w kolekcji o jakości wyższej o `> 20 pkt`.
  2. **`🕰️ Zapomniane`** — nienoszone od co najmniej `forgotten_days` (domyślnie `60 dni`, regulowane `14–365 dni`; dla nigdy nielogowanych liczy od daty dodania).
  3. **`📉 Nisko w Arenie / Tier D`** — Arena `< 1420 pkt` po `≥ 2` testach albo `Tier D` / ocena własna `≤ 4.5` (chyba że Arena dała `≥ 1500 pkt` po `≥ 2` testach).
- **Wycena odzysku i szybkie akcje:** regulowany mnożnik **`30–100%`** (domyślnie `70%`, min. `10 zł`), filtr `-wyklucz`, sortowanie po odzysku/A–Z, *Ukryj już „Do sprzedaży”*, masowe oznaczanie tagiem **`Do sprzedaży`** (z `↩ Cofnij`), **`📋 Kopiuj listę „Do sprzedaży”`** (oraz CSV `;`), na każdej karcie **`💸 Sprzedano / Oddano`** (1-krokowe księgowanie + usunięcie lub `0%` z `Ctrl+Z`) oraz przycisk **`🧪 Utwórz oferty w Straganie (N)`** hurtowo zakładający szkice ofert dla oznaczonych flakonów!

### 7.14 DNA Gustu, Mapa Kolekcji 2D (PCA) i Predyktor

| Wagi DNA (Lubisz vs Unikasz) | Mapa Kolekcji 2D (PCA) |
| :---: | :---: |
| ![Wagi DNA](docs/screenshots/19_taste_dna_weights.png) | ![Mapa 2D PCA](docs/screenshots/10_taste_map.png) |

`TasteMapDialog` (`src/ui/taste_map_dialog.py`, `src/taste_profile.py`, `src/scent_vectors.py`) — 3 zakładki (wymaga **min. `2` ocenionych pozycji**):

- **Źródło oceny preferencji:** jeśli w Arenie (`sessions_count > 0`) — wynik BT przeskalowany do `[1.0, 9.8]` (lub `0.65 × BT + 0.35 × ocena własna`), inaczej `user_rating`, inaczej mapa Tierów (`S:9.5, A:8.0, B:6.5, C:4.8, D:2.8`).
1. **`🧬 Wagi DNA (Lubisz vs Unikasz)`:** bayesowsko regularyzowana delta `((raw_avg − baseline) × n) / (n + 1.5)` dla akordów, nut, perfumiarzy i marek (`Min. próbek: 1–10`, domyślnie `2`); dwuklik przenosi cechę na Mapę 2D.
2. **`🗺️ Mapa Kolekcji 2D (PCA)`:** 2 główne składowe PCA (metoda potęgowa, `35` iteracji) na wektorze do `36` cech z akordów (waga `×1.4`) i nut (`0.55`). Kolory: wypełnione koło = Kolekcja (zielony `≥ 7.8`, czerwony `≤ 4.5`, złoty pozostałe), żółty okrąg = Lista Życzeń, niebieski okrąg = Sklepy. Eksport **`📷 Eksportuj PNG...`** (`mapa_gustu_pca.png`).
3. **`🔮 Predyktor „Czy mi się spodoba?”`:** prognozuje ocenę `0.5–10.0` i `%` pokrycia cech dla Listy Życzeń (i opcjonalnie Sklepów) z wypisaniem głównych plusów/minusów oraz eksportem **CSV (`predyktor_gustu.csv`)**.

### 7.15 Atlas nut, materiałów i perfumiarzy

![Atlas Nut](docs/screenshots/23_scent_atlas.png)

`ScentAtlasDialog` (`src/ui/scent_atlas_dialog.py`, `src/scent_atlas.py`): przekrojowy słownik *Nut*, *Materiałów* (`signature_materials`), *Słów charakteru* i *Perfumiarzy* (domyślnie Top `80` + przycisk *Pokaż wszystkie*). Prawy panel rysuje interaktywny **graf gwiazdowy QPainter** pokazujący do `8` najczęstszych towarzyszy (kliknięcie dowolnego węzła przenosi wyszukiwanie do tego pojęcia!) oraz listę pasujących zapachów ze średnią oceną.

### 7.16 Rocznik kolekcjonera (*Perfume Wrapped*)

![Perfume Wrapped](docs/screenshots/22_year_review.png)

`YearReviewDialog` (`src/ui/year_review_dialog.py`, `src/year_review.py`): podsumowanie za *Cały rok* (`2015–2035`), *Cały czas*, kwartał (*Q1–Q4*) albo pojedynczy miesiąc. Liczy aplikacje, unikalne dni, najdłuższą serię, sesje Areny, nowe pozycje, **Odkrycie okresu**, *Top 5 noszonych*, *Top 5 akordów* i bilans finansowy. Eksportuje **Markdown** oraz estetyczną **kartę PNG (`720×520 px`, motyw ciemny lub jasny)** do pliku albo schowka.

### 7.17 Wirtualna Półka / Galeria flakonów

![Wirtualna Półka](docs/screenshots/13_shelf_gallery.png)

`ShelfGalleryDialog` (`src/ui/shelf_gallery_dialog.py`): responsywna galeria miniaturek z paskiem poziomu płynu (`0%` czerwony, `≤ 20%` żółty, wyżej złoty), **interaktywnymi kafelkami** (dwuklik = *Pokaż*, menu PPM: *Zaloguj noszenie dziś*, *Ustaw poziom płynu %*, *Ustaw Tier*, *Wyślij do Areny*, *Wystaw w Straganie*), grupowaniem (*Tier S–D*, *Pora roku*, *Marka*, *Rodzina*, *Koncentracja*, *Perfumiarz*, *Forma*, **`Własne tagi`**, **`Stan zużycia`**), suwakiem rozmiaru (`110–190 px`), wyszukiwarką z `-wyklucz`, sortowaniem oraz eksportem/kopiowaniem **plakatu PNG całej półki z własnym tytułem** (zapamiętywanym per profil, siatka 6 kolumn).

### 7.18 Wyszukiwarka tańszych zamienników i klonów

`DupeFinderDialog` (`src/ui/dupe_finder_dialog.py`, `src/dupe_finder.py`): łączy cosinus akordów (`0.65`) z Jaccardem nut (`0.35`); jawne trafienie z `similar_perfumes` Fragrantica podbija wynik (`max(base, 0.72) + 0.12`). Filtry: źródło, `Min. podob.` (domyślnie `25%`), `Limit` (`5–100`), sortowanie (*Podobieństwo*, *Oszczędność %*, *Najniższe zł/100ml*), **`Tylko tańsze (zł/100ml)`**. Akcje: **`⚖️ Porównaj 1:1`**, **`🎯 Ustaw jako cel`**, **`☆ Na Listę Życzeń`**, **`🛒 Do Koszyka`** (dla pozycji ze Sklepów/Życzeń), **`⚔️ Pojedynek 1:1`** (wysyła parę z Kolekcji/Życzeń prosto do Areny Testów!) oraz kopiowanie wyników.

### 7.19 Konstruktor Layeringu i Laboratorium przepisów

- **Konstruktor Layeringu (`LayeringDialog`):** pomija puste flakony (`0%`), działa w **3 trybach**: **`🎵 Harmonia`** (karze identyczne klony `> 0.92`!), **`⚡ Kontrast`** (świeże vs ciepłe + nuty mostkujące jak bergamotka, ambroksan, cedr, piżmo, wanilia, wetyweria, tonka, Iso E Super) oraz **`⏱️ Wzmocnienie trwałości`**. Podpowiada kolejność nakładania (*Baza → Na wierzch*), loguje parę w Dzienniku (**z opcjonalnym odliczeniem psików `auto_deduct_sprays_p<id>` i `↩ Cofnij` na toaście**) albo wysyła do Labu.
- **Laboratorium przepisów (`LayeringLabDialog`):** pełna księga receptur w SQLite (*Nazwa*, *Baza*, *Wierzch*, liczba psików `1–10`, ocena `/10`, zmierzona trwałość `h`, okazja, notatki), **`🧴 Zastosuj przepis dziś!`** (loguje aplikację obu składników w Dzienniku, **respektuje `auto_deduct_sprays_p<id>` per składnik, odświeża `%` na liście Kolekcji i daje `↩ Cofnij` na toaście!**), cofanie usunięć i **`📋 Kopiuj księgę (MD)`**.

### 7.20 Asystent prezentowy (dla osoby spoza bazy)

`GiftConciergeDialog` (`src/ui/gift_concierge_dialog.py`, `src/gift_concierge.py`): zapisywane profile osób obdarowywanych (`gift_recipients`), ankieta (*Lubiane nuty/akordy*, **twarde wykluczenia**, płeć, budżet `0–5000 zł`, opcja *Pokaż też bez ceny*, źródło list, limit `3–100`). Punktacja `0–100`: baza `40` + zgodna płeć `+15` (`−20` przeciwna) + lubiane `+14` (do `+40`) + bonus Fragrantica `≥ 4.0`. Obsługuje zaznaczanie wielokrotne: **`⚖️ Porównaj (2–4)`**, **`🛒 Do Koszyka`** (dla pozycji ze Sklepów/Życzeń), kopiuje krótką listę lub wrzuca wybrane pozycje na Listę Życzeń.

### 7.21 Trener Nosa i Quiz kolekcji

![Trener Nosa](docs/screenshots/20_nose_trainer.png)

`NoseTrainerDialog` (`src/ui/nose_trainer_dialog.py`, `src/nose_trainer.py`) — 2 tryby z trwałymi statystykami i serią `🔥 N` per profil (`quiz_stats_p{id}`):

1. **`❓ Quiz kolekcji`:** pytania 4-wyborowe (*Wszystkie*, *Nuty*, *Akordy*, *Perfumiarze*, *Rok premiery*), skróty **`1–4`** oraz **`Enter`**.
2. **`🕵 Zgadnij z blottera`:** stopniowo odsłania wskazówki (*Rodzina → Akordy → Nuty głowy/serca → Baza → Marka → Rok → Forma/poj.*) — **`Spacja`** następna podpowiedź, **`Enter`** odsłoń zapach, samoocena `✓ Zgadłem` / `✕ Nie tym razem`.

### 7.22 Audytor jakości i higieny danych

`HealthAuditorDialog` (`src/ui/health_auditor_dialog.py`, `src/collection_auditor.py`) — oblicza **Health Score (`0–100%`)** na podstawie kar: *Wysoka* = `6`, *Średnia* = `3`, *Niska* = `1`. Sprawdza **6 kategorii reguł**:

| Kategoria | Waga | Co wykrywa | Automatyczna naprawa |
| :--- | :---: | :--- | :--- |
| **`duplicate`** | Wysoka / Średnia | Duplikaty tytułów w obrębie Kolekcji/Życzeń lub pozycja Życzeń już posiadana | Ręcznie |
| **`empty_offer`** | Wysoka | Aktywna oferta rozlewki (Stragan) dla pustego flakonu `0%` | **Auto:** dezaktywacja oferty (`deactivate_empty_offer`) |
| **`image`** | Średnia | Wpisane `image_local_path`, ale brak pliku na dysku | **Auto:** czyszczenie ścieżki (`clear_broken_image`) |
| **`links`** | Średnia | Brak linku głównego, ale wykryty URL w `raw_input` | **Auto:** odzyskanie URL-i (`extract_raw_links`) |
| **`missing_meta`** | Niska | Brak `volume`, `item_kind` lub `tier` w Kolekcji | Ręcznie |
| **`seasons`** | Niska | Brak danych sezonowych w Kolekcji | Ręcznie |

Obsługuje podgląd przed naprawą, **edycję *inline* braków metadanych (`missing_meta`: `Pojemność` z walidacją, `Forma`, `Tier`, przycisk `💾 Zapisz i następny`)**, **`⚖️ Porównaj duplikaty`** (otwiera `ComparePerfumesDialog` bez zamykania Audytora!), **`👁 Pokaż w tle`** (przełącza zapach w głównym oknie bez zamykania Audytora) obok `👁 Przejdź i zamknij`, **`🔧 Napraw zaznaczone`**, **`Napraw wszystkie bezpieczne`** oraz pełne **`↩ Cofnij naprawy`** (w tym cofanie edycji metadanych *inline*).

### 7.23 Kieszonkowy katalog HTML i serwer na telefon (LAN Companion)

`PocketCompanionDialog` (`src/ui/pocket_companion_dialog.py`, `src/pocket_html_exporter.py`, `src/lan_companion.py`):

- **Kieszonkowy katalog HTML:** jeden samowystarczalny plik `.html` (zero zewnętrznych CDN, działa całkowicie offline na smartfonie!). Zakres (*Wszystkie listy / Kolekcja / Życzenia / Sklepy*), wbudowany **kalkulator półki sklepowej (`zł / poj. → zł/100ml`)**, wyszukiwarka bez polskich znaków, filtry listy/sklepu/Tieru, paginacja po **`250` kart**, notatka (do `300` zn.), do `5` akordów, `10` nut, `8` tagów i ceny PH.
- **LAN Companion (serwer na telefon):** domyślnie **wyłączony**; uruchamiany ręcznie na losowym porcie (`127.0.0.1` lub `0.0.0.0` po świadomym zaznaczeniu *Udostępnij w lokalnej sieci Wi-Fi*). Przy każdym starcie generuje losowy token `secrets.token_urlsafe(16)` weryfikowany w czasie stałym (`?token=...`), nagłówki `CSP` i `X-Content-Type-Options: nosniff`, limit body `16 KB`. Mobilna strona WWW oferuje przegląd Kolekcji (paginacja `120`), szybkie logowanie `POST /api/wear` (`start`, `projection`, `fade`, `note` — **respektuje `auto_deduct_sprays_p<id>`, odświeża snapshot serwera LAN i daje `↩ Cofnij` na toaście!**) i dodawanie na Listę Życzeń `POST /api/wishlist`.

### 7.24 Logi, diagnostyka, `VACUUM` i czyszczenie osieroconych zdjęć

`DiagnosticsDialog` (`src/ui/diagnostics_dialog.py`, `src/logging_config.py`):

- Pokazuje ścieżki bazy i logu, aktywny profil, liczniki pozycji, **stan Circuit Breakera** (z przyciskiem **`🔓 Resetuj blokady sieci`**) oraz zużycie dysku (baza + WAL/SHM, liczba i rozmiar miniatur `bottle_*`).
- Checkbox **`Tylko ostrzeżenia i błędy (WARNING / ERROR)`** (log `data/moje_perfumy.log`, rotacja przy **`1 MB`**, maks. `2` pliki archiwalne; w oknie wczytywana końcówka do `150` linii / `64 KB`).
- Checkbox **`Potwierdzaj usuwanie pojedynczego perfuma`**, przycisk **`🧹 Wyczyść nieużywane zdjęcia`** (pomija symlinki oraz pliki młodsze niż **`1 godzina`**, `3600 s`), **`⚡ Optymalizuj bazę (VACUUM)`** (`VACUUM` + `wal_checkpoint(TRUNCATE)`), kopiowanie raportu i otwarcie folderu danych.

### 7.25 Kreator Karty PNG (udostępnianie Top N)

`ShareCardConfigDialog` (`src/ui/share_card_renderer.py`) — uruchamiany z zakładki **Eksport**, **Areny Testów**, **Turnieju**, a także bezpośrednio z **`📋 Kopiuj widoczne ▾`** i **`BatchActionBar`** dla dowolnego przefiltrowanego lub zaznaczonego zbioru:

- Konfigurowalny **tytuł karty**, motyw (`dark` / `light`), liczba pozycji (`1–10`, np. Top 3 / Top 5 / Top 10).
- Przełączniki zawartości: **`Medale #1–#3`**, **`Moja ocena`**, **`Ocena Fragrantica`**, **`Rok i koncentracja`**, **`Nuty głowy`**.
- Eksport bezpośrednio do pliku **`.png`** lub **kopiowanie obrazu do schowka systemowego**.

---

## 8. Skróty klawiszowe, wyszukiwanie i wszystkie 43 komendy `Ctrl+K`

### Skróty klawiszowe

| Skrót | Gdzie działa | Akcja |
| :--- | :--- | :--- |
| **`Ctrl+K`** | Cała aplikacja | Otwiera Szybki skok i paletę 43 komend *(+ ceny `zł · zł/100ml` i szybkie dodawanie z pustego wyniku)* |
| **`Ctrl+F`** | Aktywna zakładka (w tym Dziennik i wszystkie 3 podzakładki Areny) | Fokus na wyszukiwarkę |
| **`Ctrl+N`** | Kolekcja / listy | Fokus na szybkie dodawanie |
| **`Alt+↑` / `Alt+↓`** | Listy (bez filtrów) | Przesuń zaznaczony zapach o 1 pozycję w górę / dół |
| **`Delete`** | Listy perfum / tabele | Usuń zaznaczenie *(na listach nie koliduje z polami edycji)* |
| **`Ctrl+Z`** | Cała aplikacja | Cofnij ostatnią operację (stos `15` akcji; w polach tekstu cofa pisanie) |
| **`F5`** | Zaznaczony perfum | Odśwież dane z sieci |
| **`Ctrl+Shift+P`** | Cała aplikacja | Otwórz menedżer profili domowników |
| **`Ctrl+Shift+V`** | Cała aplikacja | Wklej dane Parfumo ze schowka |
| **`Ctrl+Enter`** | Notatki w panelu / Arena Testów | Zapisz wpis do Dziennika / zatwierdź rundę Areny |
| **`F2` / `Ctrl+E`** | Dziennik noszenia / Oś czasu | Edytuj zaznaczony wpis |
| **`R` / `1–3` / `Ctrl+Z`** | Doradca Dnia (`SOTD`) | Przelosuj / wybierz kartę / cofnij odrzucenie lub losowanie |
| **`1–4` / `Spacja` / `Enter`** | Trener Nosa | Odpowiedź w quizie / następna podpowiedź / odsłoń lub dalej |
| **`Shift+Enter`** | Wynik w `Ctrl+K` | Natychmiast zaloguj dzisiejsze noszenie (dla Kolekcji i Listy Życzeń) |
| **`Ctrl+O`** | Wynik w `Ctrl+K` | Otwórz główny link perfuma w przeglądarce |
| **`Alt+Enter`** | Wynik w `Ctrl+K` | Przypnij w Arenie Testów (Kolekcja / Życzenia) lub dodaj do Koszyka (Sklep) |
| **`Ctrl+klik`** | Akordy, nuty, marka, perfumiarz w panelu detali | Dopisuje token do aktywnego wyszukiwania (bez duplikatów) |
| **`Shift+klik`** | Akordy, nuty, marka, perfumiarz w panelu detali | Wyklucza termin (`-oud`, `-"biała herbata"`); z `Ctrl` dopisuje wykluczenie |
| **`Alt+M`** | Przeglądarka (Parfumo / Fragrantica) | Wyślij otwartą stronę zapachu do MojePerfumy |

### Składnia wyszukiwania (`Ctrl+F` i `Ctrl+K`)

| Przykład | Efekt |
| :--- | :--- |
| `wanilia zima` | Logiczne **AND** — oba słowa muszą wystąpić (bez polskich znaków i wielkości liter) |
| `wanilia -"biała herbata" -oud` | Zawiera `wanilia`, **wyklucza** frazę `"biała herbata"` oraz wszystko zaczynające się od `oud` |
| `@mam` / `@kolekcja` / `@owned` | W `Ctrl+K`: ogranicza wyniki do **Mojej Kolekcji** |
| `@wl` / `@zyczenia` / `@wishlist` | W `Ctrl+K`: ogranicza wyniki do **Listy Życzeń** |
| `@sklep` / `@sklepy` / `@shop` / `@notino` | W `Ctrl+K`: ogranicza wyniki do **Sklepów** (lub konkretnego sklepu po nazwie, np. `@mam @notino`) |
| `>turniej` / `>stragan` / `>ksiega` | W `Ctrl+K`: prefiks **`>`** pokazuje wyłącznie komendy |
| `Nazwa nowego zapachu` (≥ 3 zn.) | Gdy brak trafień perfum w `Ctrl+K`: pokazuje akcje **`＋ Dodaj do Mojej Kolekcji`** i **`☆ Dodaj na Listę Życzeń`** |

### Wszystkie 43 komendy w palecie `Ctrl+K`

| Nawigacja i profile | Codzienna rotacja i testy | Zakupy i finanse |
| :--- | :--- | :--- |
| `Przejdź do Mojej Kolekcji` | `Co dziś nałożyć? (SOTD)` | `Koszyk i planer zakupów budżetowych` |
| `＋ Dodaj perfum (Ctrl+N)` | `Zaloguj aplikację teraz` | `Optymalizator podziału zamówienia (Multi-Shop)` |
| `Przejdź do Listy Życzeń` | `Garderoba kapsułowa, Taca Miesiąca i wyjazd` | `Centrum Okazji & Strażnik Cen (ATL / alerty)` |
| `Przejdź do zakładki Sklepy` | `Arena Testów — wylosuj nową czwórkę` | `Księga Transakcji & Cost-Per-Wear` |
| `＋ Dodaj nowy sklep` | `Turniej pucharowy 4/8/16/32` | `Kreator Straganu, Rozlewek i Rezerwacji` |
| `Przejdź do Statystyk kolekcji` | `Dziennik maceracji, batchy i wieku PAO` | `Generator etykiet na odlewki (PDF / PNG)` |
| `Dziennik noszenia i kalendarz` | `Laboratorium przepisów layeringu` | `Wyszukiwarka tańszych zamienników i klonów` |
| `Wklej i Dodaj (lista tekstowa)` | `Eksport kalendarza rotacji (.ics)` | `Import z PerfumeHub` |
| `Odkrywca nowych zapachów` | | |
| `Porównanie profili domowników` | | |
| `Zarządzaj profilami domowników` | | |
| `Wyloguj / przełącz profil` | | |

| Analityka i zabawa | Import, synchronizacja i system |
| :--- | :--- |
| `DNA Gustu, Mapa Kolekcji 2D i predyktor` | `Import CSV / TSV / XLSX z mapowaniem kolumn` |
| `Wirtualna półka / galeria flakonów` | `Auto-Sync Fragrantica` |
| `Rocznik kolekcjonera (Perfume Wrapped)` | `Auto-Sync Parfumo` |
| `Atlas nut, materiałów i perfumiarzy` | `Audytor jakości i higieny danych` |
| `Trener nosa i quiz kolekcji` | `Kieszonkowy katalog HTML / Telefon (LAN)` |
| `Asystent prezentowy (spoza bazy)` | `Eksport i Kopia Zapasowa (JSON / .db / PNG)` |
| `Przegląd kolekcji — co sprzedać/oddać?` | `Logi, diagnostyka i czyszczenie bazy` |
| | `Przełącz motyw jasny / ciemny` |

---

## 9. Pomysły i gotowe scenariusze użycia (14 workflowów)

1. **Weekendowe zdigitalizowanie całej półki:** wrzuć listę w *Wklej i Dodaj* (albo stary arkusz przez *Import CSV/XLSX*), uruchom *Auto-Sync* w Tampermonkey dla Fragrantica i Parfumo, odpal *Audytor jakości*, uzupełnij pojemności/% płynu i wygeneruj plakat **Wirtualnej Półki (PNG)**.
2. **Ślepy pojedynek zimowych wieczorowców:** w *Arenie Testów* ustaw filtr `Zima`, włącz **Ślepy test**, kliknij **`🔀 Losuj A–D`** i po 6–8 rundach porównaj wynik Bradley-Terry z tym, co do tej pory uważałeś za swój #1.
3. **Zakupowy snajper bez dubli:** trzymaj wymarzone zapachy na Liście Życzeń z alertami cenowymi, a listy z grup odlewkowych wklejaj w *Filtr listy ze sklepu* → resztę wrzuć do *Sklepów* → w *Centrum Okazji* poluj na **ATL** i odpal **Optymalizator podziału zamówienia** z uwzględnieniem darmowych dostaw.
4. **Domowa rozlewka od ogłoszenia do paczki:** ustal stawki `zł/ml` i rezerwę w *Kreatorze Straganu*, skopiuj gotowe ogłoszenie (Markdown/BBCode) lub kartę PNG, rezerwuj kupujących (ochrona przed overbookingiem!), a na końcu wydrukuj naklejki w **Generatorze etykiet A4 PDF**.
5. **Tygodniowy wyjazd z małym bagażem:** w *Garderobie kapsułowej* przełącz na tryb `Wyjazd`, wpisz np. `7 dni`, `limit 30 ml`, *Preferuj odlewki* → wyeksportuj listę pakowania i harmonogram do Google Calendar (`.ics`).
6. **Codzienny rytuał 5-sekundowy:** rano kliknij `Co dziś nałożyć?` → `Pobierz pogodę` → `Zakładam dziś!` (albo w `Ctrl+K` wpisz część nazwy i wciśnij **`Shift+Enter`**). Po miesiącu sprawdź *Heatmape*, *Passę dni* i **Cost-Per-Wear**!
7. **Porządki i odzyskanie budżetu:** raz na kwartał otwórz *Przegląd kolekcji (Declutter)* → sprawdź zakładki *Zdublowane DNA* (`≥ 78%`), *Zapomniane* (`> 60 dni`) i *Nisko w Arenie* → oznacz tagiem `Do sprzedaży` i przerzuć do *Straganu*.
8. **Zanim kupisz w ciemno (blind buy):** dodaj kandydata na Listę Życzeń → sprawdź w *Predyktorze „Czy mi się spodoba?”* i na *Mapie 2D (PCA)*, gdzie ląduje względem Twoich ulubionych zielonych punktów, oraz czy panel detali nie zgłasza podobieństwa `≥ 58%` do posiadanego flakonu.
9. **Oszczędzanie na drogich niszowcach:** w *Wyszukiwarce zamienników* wybierz drogi flakon i zaznacz `Tylko tańsze (zł/100ml)` → porównaj zwycięzcę 1:1 w Porównywarce i dodaj odlewkę do przetestowania w Arenie.
10. **Eksperymenty z layeringiem:** wybierz w *SOTD* zapach i kliknij `🧪` → sprawdź propozycje *Kontrast* lub *Wzmocnienie trwałości* → najlepsze pary zapisz jako receptury w *Laboratorium Layeringu*.
11. **Imprezowy quiz perfumowy:** odpal *Trenera Nosa → Zgadnij z blottera* i zgadujcie zapachy z Twojej półki po kolejnych odsłanianych wskazówkach (`Spacja`).
12. **Wspólne zakupy w perfumerii stacjonarnej:** przed wyjściem wygeneruj **Kieszonkowy katalog HTML** na telefon i używaj wbudowanego kalkulatora `zł/100ml` oraz filtra, żeby przy półce sprawdzić w 2 sekundy, czy nie masz już bliźniaczego zapachu w domu!
13. **Od odlewki 5 ml do pełnego flakonu 100 ml bez utraty danych:** przetestuj odlewkę w Arenie i Dzienniku → po zakupie flakonu kliknij **`⋯ Narzędzia ▾ → 🧴 Kupiłem pełny flakon (awansuj)...`**. Zachowasz wszystkie punkty BT i oś czasu, od razu zaksięgujesz zakup, dopiszesz batch i usuniesz pozycję z Listy Życzeń.
14. **Szybkie „denkowanie” końcówek i tworzenie własnych zestawów:** kliknij w Panelu szczegółów `Ctrl+klik` na kilku nutach/akordach i `Shift+klik` na niechcianym składniku → wyeksportuj dokładnie ten wycinek do `.xlsx` albo `Karty PNG` → a rano w `SOTD` włącz tryb **`📉 Denkowanie (≤20% lub próbki)`**, żeby świadomie wykańczać końcówki i próbki.

---

## 10. Zestawienie progów, wzorów i znanych ograniczeń

| Obszar | Rzeczywisty próg / wartość w kodzie |
| :--- | :--- |
| Pory roku (Kolekcja / Życzenia / Sklepy / Radar) | Domyślnie **≥ 60%**, przełączane per profil: **`40%` / `50%` / `60%`** (Arena / Turniej: **≥ 60%**) |
| Pory roku / dnia (SOTD) | Powód wyświetlany od **≥ 55%** |
| Pory roku / dnia (Porównywarka) | Pory roku od **≥ 45%**, pora dnia od **≥ 55%** |
| Podobieństwo do Kolekcji | Panel detali: **≥ 58%** (top 3); Koszyk: **≥ 72%** (top 1); Declutter: **≥ 78%** |
| Okazje cenowe (Sklepy / Centrum Okazji) | Sklep tańszy od PH o **≥ 5%**; domyślny spadek vs średnia: **−5.0%**; ATL: `≤ min + 0.5` i spadek `≤ −2.0%` |
| Progi PAO w Batch Trackerze | **36 mies.** (świeże akordy w top 3) / **60 mies.** (pozostałe) |
| Zużycie do prognozy CPW | Stała `10.0` psików = `1 ml`, domyślnie `4.0` psiki/użycie |
| Sugerowane Tiery Areny (dla `n ≥ 5`) | `S < 15%`, `A < 40%`, `B < 70%`, `C < 90%`, `D ≥ 90%` |
| Kopie zapasowe / logi | `7` dziennych (`data/backups/`), `5` pre-restore `.bak`, log `1 MB × 2` |

**Uczciwa lista obecnych ograniczeń:**
- **PIN nie szyfruje** pliku `.db` na dysku (chroni wyłącznie UI).
- **Dekoder kodów partii (Batch Tracker)** działa w 100% offline na popularnych schematach (L'Oréal, LVMH, Puig/Coty/Interparfums, Estée Lauder oraz jawne daty ISO/ROK) — przy rzadkich niszowych markach lub cyklach 10-letnich warto ręcznie potwierdzić dekadę.
- **Detektor anomalii w Historii Cen** wymaga co najmniej `4` odczytów w spójnej grupie pojemności i jedynie zaznacza outliery (IQR/MAD + odchylenie `≥ 35%` od mediany) do świadomego usunięcia (`🗑 Usuń zaznaczone` + `↩ Cofnij`).
- **Auto-pogoda w SOTD** jest domyślnie wyłączona (zasada *offline-first*); po zaznaczeniu `Auto` i wpisaniu miasta pobiera Open-Meteo w tle przy otwarciu okna.

---

## 11. FAQ i rozwiązywanie problemów

**Auto-Sync nie przekazuje danych z przeglądarki.**
- Sprawdź, czy w aplikacji aktywna jest kolejka Auto-Sync (mostek `127.0.0.1:47621` przyjmuje sesyjne wpisy tylko w trakcie uruchomionej kolejki).
- Upewnij się, że w Tampermonkey skrypt jest włączony i ma uprawnienie `@connect 127.0.0.1`.
- W trybie ręcznym upewnij się, że nie trwa jednocześnie sesja wsadowa Auto-Sync (wówczas ręczny zapis zwraca `HTTP 403`).

**Fragrantica lub Parfumo zwracają `403`, `429` lub stronę CAPTCHA.**
- Uruchom **Auto-Sync w przeglądarce** (skrypt Tampermonkey czyta stronę już po jej wyrenderowaniu w normalnej karcie) albo na Parfumo i Fragrantica użyj `Alt+M` (lub `Ctrl+Shift+V` dla Parfumo).
- Jeśli po zmianie sieci/VPN nadal widać przerwę cooldownu, otwórz **`Logi i diagnostyka → 🔓 Resetuj blokady sieci`**.

**Gdzie są moje dane i jak przenieść aplikację na drugi komputer?**
- Całość leży w katalogu `data/` (baza SQLite, `data/images/`, `data/backups/`, `data/discovery_cache.db`, `data/moje_perfumy.log`). Katalog `data/` jest w `.gitignore`. Przenosisz kolekcję kopiując cały folder `data/` albo zapisując i przywracając kopię `.db` w zakładce *Eksport / Backup*.

**Dlaczego w niektórych miejscach pigułki lub tytuły na kafelku się skracają?**
- W Kolekcji pigułka punktów Areny BT (`⚔ 1869`) wyświetla się w jednym wierszu razem z tytułem, `Tier` i pojemnością (z celową ochroną przed nachodzeniem tekstu). Poszerzenie lewej części splittera natychmiast daje tytułom więcej przestrzeni.

**Czy mogę cofnąć awans odlewki na flakon albo sprzedaż flakonu?**
- Tak — obie akcje (`upgrade_bottle` i `dispose_bottle`) odkładają się jako pojedynczy wpis na stosie **`Ctrl+Z`** (i dają przycisk **`↩ Cofnij`** na toaście). Cofnięcie awansu przywraca starą odlewkę, akumulatory ml, ewentualny usunięty wpis z Listy Życzeń oraz usuwa utworzoną transakcję, notatkę i batch.

**Jak wyeksportować do Excela lub Karty PNG tylko wyfiltrowany wycinek (np. „Lato + Tier S”)?**
- Ustaw filtry albo zaznacz wybrane pozycje → kliknij **`📋 Kopiuj widoczne ▾`** (lub `📋 Kopiuj ▾` na pasku zbiorczym) → **`📤 Otwórz widoczne w Eksporcie...`** albo **`🖼️ Generuj Kartę PNG z widocznych...`**.

**Jak wydrukować etykiety tylko dla jednego kupującego ze Straganu?**
- W zakładce *Rezerwacje* w Straganie zaznacz wiersze konkretnego kupującego (lub użyj `Ctrl+klik` dla kilku) → kliknij **`🏷 Etykiety...`** → generator automatycznie ustawi zakres **`Tylko zaznaczone (N)`** i pozwoli odfiltrować np. *Tylko opłacone*.

**Co zrobić po przypadkowym usunięciu lub złym sortowaniu?**
- Pojedyncze usunięcia, zmiany kolejności i naprawy w wielu dialogach cofniesz natychmiast przez **`Ctrl+Z`** albo przycisk *Cofnij* w oknie/toaście. Przy większej awarii otwórz *Eksport / Backup → Przywróć bazę (.db)* i wskaż jedną z automatycznych kopii w `data/backups/`.

---

## 12. Architektura projektu, dane SQLite i rozwój

```text
MojePerfumy/
├── main.py                      # Punkt wejściowy aplikacji PySide6
├── run.bat                      # Skrót startowy dla Windows
├── requirements.txt             # Zależności produkcyjne
├── pyproject.toml               # Metadane, konfiguracja ruff i pytest
├── scripts/
│   ├── moje_perfumy_parfumo.user.js      # Userscript Parfumo (v2.2.0, Alt+M)
│   ├── moje_perfumy_fragrantica.user.js  # Userscript Fragrantica (v1.0.1, Alt+M)
│   ├── shared/bridge_common.js           # Wspólny blok JS synchronizowany do obu skryptów
│   └── sync_userscripts.py               # Synchronizacja i kontrola (--check)
├── src/
│   ├── database.py, db_schema.py, db_*_mixin.py  # Warstwa SQLite (17 mixinów domenowych)
│   ├── models.py, profiles.py, profile_compare.py
│   ├── name_cleaner.py, deduplicator.py, tabular_importer.py, perfumehub_importer.py
│   ├── enrichment/              # fragrantica, parfumo, perfumehub, scento, scoring, http_client, service
│   ├── parfumo_bridge.py        # Lokalny mostek HTTP 127.0.0.1:47621
│   ├── ranking_engine.py, tournament_engine.py
│   ├── sotd_recommender.py, weather_service.py, capsule_planner.py, ical_exporter.py
│   ├── pricing.py, price_watchlist.py, shopping_cart.py, order_optimizer.py
│   ├── decant_studio.py, label_sheet_renderer.py, ledger_analytics.py, batch_tracker.py
│   ├── taste_profile.py, scent_vectors.py, scent_atlas.py, year_review.py
│   ├── dupe_finder.py, layering_recommender.py, gift_concierge.py, nose_trainer.py
│   ├── similarity_checker.py, declutter_analyzer.py, collection_auditor.py
│   ├── discovery.py, discovery_cache.py, collection_filter.py
│   ├── exporter.py, backup_merge.py, pocket_html_exporter.py, lan_companion.py
│   ├── logging_config.py, text_utils.py, url_utils.py
│   └── ui/                      # Zakładki, dialogi, delegaty kart, widgety, motywy Dark/Light
├── tests/                       # 62 pliki testowe (561 testów pytest)
└── docs/screenshots/            # 22 zrzuty ekranu demo użyte w tym README
```

### Schemat lokalnej bazy SQLite (22 tabele w `src/db_schema.py`)

| Grupa | Tabele |
| :--- | :--- |
| Rdzeń i profile | `app_settings`, `profiles`, `shops`, `perfumes` |
| Arena i Turnieje | `ranking_sessions`, `ranking_session_items`, `tournaments`, `tournament_matches` |
| Dziennik i pogoda | `perfume_notes`, `wear_weather` |
| Finanse, ceny i alerty | `price_history`, `price_alerts`, `transactions` |
| Stragan i rozlewki | `decant_offers`, `decant_reservations` |
| Kapsuły i planowanie | `capsules`, `capsule_items` |
| Maceracja i partie | `batch_records`, `maceration_logs` |
| Layering i prezenty | `layering_recipes`, `layering_recipe_items`, `gift_recipients` |

### Kluczowe ustawienia przechowywane per profil (`app_settings`, sufiks `_p<id>`)

| Klucz bazowy | Zastosowanie |
| :--- | :--- |
| `smart_views`, `smart_views_wl`, `smart_views_shop` | Do `16` zapisanych widoków filtrów na każdej z list |
| `season_threshold_pct` | Elastyczny próg pór roku i dnia (`40`, `50` lub `60`) |
| `auto_deduct_sprays`, `ledger_sprays_per_wear`, `sotd_sprays` | Automatyczne odliczanie zużycia płynu (`psiki → %`) |
| `worn_ml_acc`, `decant_ml_acc_<perf_id>` | Akumulatory ułamkowych ml (noszenie i rozlewki) |
| `cart_state`, `deals_center_prefs`, `deals_digest_on_start` | Stan Koszyka, filtry Okazji i lokalny przegląd przy starcie |
| `export_prefs`, `export_csv_decimal_comma` | Preferencje Eksportu i separator dziesiętny CSV (Excel PL) |
| `batch_pao_thresholds`, `decant_default_shipping_pln` | Progi PAO (36/60/odpoczynek) i domyślna wysyłka Straganu |
| `shelf_gallery_prefs`, `labels_prefs`, `declutter_prefs` | Ustawienia Półki (w tym tytuł PNG), etykiet i Decluttera |
| `discovery_criteria`, `quick_jump_recent_cmds`, `quiz_stats` | Kryteria Odkrywcy, ostatnie komendy `Ctrl+K` i statystyki Quizu |

### Komendy deweloperskie

```powershell
# Pełny zestaw testów automatycznych
python -m pytest -q

# Linter i kontrola jakości kodu
python -m ruff check src tests

# Sprawdzenie zgodności obu userscriptów ze wspólnym blokiem bridge_common.js
python scripts/sync_userscripts.py --check
```

*(Jeśli edytujesz `scripts/shared/bridge_common.js`, uruchom `python scripts/sync_userscripts.py`, aby zsynchronizować oba samodzielne pliki `.user.js`.)*

---

## 13. Prywatność i bezpieczeństwo

- **Zero telemetrii, zero chmury:** kolekcja pozostaje na Twoim dysku w `data/` (wykluczone przez `.gitignore`).
- **Ochrona sieciowa (SSRF & limity):** klient HTTP wymusza publiczne adresy IP przy tworzeniu gniazda, ogranicza przekierowania do `5`, HTML/JSON do `8 MB`, obrazy do `5 MB`, a pobierane grafiki waliduje po `Content-Type` i *magic bytes*.
- **Mostki lokalne na token:** Auto-Sync słucha wyłącznie na `127.0.0.1:47621` z dokładną walidacją `Host`/`Origin`, jednorazowym losowym tokenem (`secrets.compare_digest`) i limitem `8` połączeń; serwer LAN Companion domyślnie słucha na `127.0.0.1`, wymaga tokena w URL, ustawia `CSP`/`nosniff` i ogranicza `POST` do `16 KB`.
- **Bezpieczne eksporty i importy:** CSV/XLSX chronią przed **Formula Injection** (prefiksowanie apostrofem w CSV oraz `data_type="s"` + `quotePrefix=True` w XLSX, plus sanitacja znaków XML i limit `32 767` zn.); import JSON ma limit `25 MB` / `25 000` rekordów; eksport HTML ucieka osadzony JSON bez zewnętrznych CDN.
- **Integralność bazy:** atomowy zapis plików (`tmp + os.replace`), dzienne kopie SQLite (`7` ostatnich), rygorystyczna walidacja przed przywracaniem (`mode=ro`, blokada triggerów/widoków/virtual tables, `PRAGMA quick_check`, staging `:memory:`, `foreign_key_check`, `9` reguł międzyprofilowych) oraz kopie `.pre_restore_*.bak` (`5` ostatnich) z rollbackiem przy błędzie.
- **PIN:** `PBKDF2-HMAC-SHA256` (`200 000` iteracji, 16-bajtowa sól, wykładniczy backoff do `30 s`). PIN zabezpiecza UI, ale **nie szyfruje** pliku `.db`.

---

## 14. Historia ostatnich ulepszeń UX i QoL (v21–audyt UX)

- **Pakiet QoL v21:** `Top 5` / `Top 10` i wybór puli z Kapsuły w `SOTD`; opcjonalne odliczanie zużycia płynu (`psiki → %`); symetria filtrów/sortowania Areny na Liście Życzeń i w Sklepach; klikalna marka i perfumiarz; `BatchActionBar` (`Cena`, `Kopiuj ▾`, `Do Kapsuły`, `Alerty cen.`); kolumna `DNA %` w Odkrywcy; `zł/100ml` w Dedupe; `📬 Odbierz paczkę` w Księdze; podsumowanie PM i pamięć wysyłki w Straganie; domyślne tagi/tier w *Wklej i Dodaj*; sortowanie i `-wyklucz` w katalogu HTML / LAN; ostatnie komendy, `Ctrl+C`, `Ctrl+D`, `Ctrl+O` w `Ctrl+K`.
- **Audyt UX (16 punktów, 50/50 ergonomia + spójność/logika):**
  - *Wspólna podstawa:* `resolve_sprays_per_wear`, przepinanie wpisów w `update_perfume_note` z zachowaniem pogody, `list_transactions(perfume_id=...)`, `preserve_created_at`, zapis ręcznych akordów/nut w `update_user_fields`, sortowanie `taste_match` i sentinel w `read_profile_pref` + polskie etykiety tooltipów zapisanych widoków.
  - *Awarie i utrata danych:* naprawa `rank_place` w H2H, `list_transactions(perfume_id=...)` w Straganie, `apply_spray_deduction` w Dzienniku/Kapsułach/SOTD, `top_k=1` w Koszyku, `merge_empty` w Sklepie z Undo, rozdzielona walidacja `.pl` vs `.com` i potwierdzenia czyszczenia linków oraz podsumowanie kaskady usuwania perfuma.
  - *Ergonomia i szybka korekta:* zamiana slotów `⇄` / D&D i toast `"↩ Popraw wynik"` w Arenie; `Ctrl+Z` dla dyskretnych akcji i ochrona przed wyścigiem 65 ms w Panelu szczegółów; skróty `Delete`/`F2`/`Ctrl+E`/`Ctrl+Z` i `Teraz` w Osi czasu; 1× Undo zbiorczych tagów, przywracanie `user_rating` i `Delete` na `BatchActionBar`; akcje tylko na widocznych wierszach w *Wklej i Dodaj* i Dedupe (z Undo); `qty`, `price_overrides`, indeks `_line_by_id` i Undo w Koszyku; przypinanie `📌`, cofanie losowań i założenia zapachu w SOTD; strażnik `Zamknij` i limit ml w Kapsułach.
  - *Spójność, profile i stany brzegowe:* pełne opcje sortowania i `parse_search_query` we wszystkich wyszukiwarkach; post-filtry w locie i `_DiscoveryNameItem` w Odkrywcy; izolacja profili (`export_csv_decimal_comma`, `decant_default_shipping_pln`, `batch_pao_thresholds`); przekazywanie `hide_empty`/`full_bottles_only` ze Statystyk, `@mam @notino` i `Shift+Enter` dla `wishlist` w `Ctrl+K`, rozdzielona `Moja ocena` vs `Ocena społeczności` w Porównywarce; akumulator ułamkowych ml w Straganie, zakładka `Podsumowanie` i MD w Księdze, sortowanie `None` zawsze na dole w Okazjach i BatchTrackerze, `cp1250` w Dedupe, puste stany i dezaktywacja nieaktywnych przycisków oraz poprawa zawijania nazw w `ProfileTileCard`.
- **Pakiet QoL v30 (16 usprawnień użytkownika końcowego + 7 poprawek z audytu, `561/561` testów):**
  1. `Ctrl+klik` (dopisz) i `Shift+klik` (wyklucz `-` / `-"fraza"`) na akordach, nutach, marce i perfumiarzu.
  2. Elastyczny `Próg sez.: ≥60% / ≥50% / ≥40%` zsynchronizowany per profil na listach, w Radarze luk i w zapisanych widokach.
  3. Chipy „Podobne zapachy” świadome ofert w Sklepach (`🏪`) + przeskok do najtańszej oferty i `Undo` przy dodawaniu na Życzenia.
  4. Akcja **`🧴 Kupiłem pełny flakon (awansuj)...`** zachowująca `perfume.id` (Arenę BT i Dziennik) z opcjonalnym księgowaniem, `BatchRecord`, notatką, usunięciem z Życzeń i atomowym `Ctrl+Z` (`upgrade_bottle`).
  5. Spójne odliczanie zużycia (`psiki → %`) i `↩ Cofnij` w Labie Layeringu, Konstruktorze Layeringu, przepisie SOTD i serwerze LAN (+ naprawa podwójnego toasta w `WearLogTab`).
  6. Tryby puli w `SOTD` (*Wszystkie / Pełne flakony / Odlewki i próbki / Denkowanie ≤20%*), skrót `user_notes`, `wear_counts` i 1-klikowy przycisk **`🧪 Przepis: <Nazwa>`**.
  7. Ceny `zł · zł/100ml` w wynikach `Ctrl+K` i 1-klikowe dodawanie nowego zapachu z pustego wyszukiwania (`≥ 3` znaki).
  8. Ochrona ręcznych Tierów (*„Tylko bez Tieru”*, *„Min. pewność %”*) i ręcznej kolejności (*„Min. N testów”* + podgląd `▲/▼`) w Arenie Testów.
  9. Interaktywne kafelki Wirtualnej Półki (dwuklik + menu PPM), grupowania *Własne tagi* i *Stan zużycia*, własny tytuł plakatu PNG.
  10. Eksport przefiltrowanego lub zaznaczonego widoku (`CSV/XLSX/MD/JSON` i `Karta PNG`) z banerem i powrotem do pełnych list.
  11. Dopasowanie `smart` + `fragrantica_url`, zachowanie `qty` / `price_overrides`, przycisk **`🔄 Podmień na tańsze sklepy (N)`** (z sumowaniem sztuk i czyszczeniem osieroconych cen) oraz dwuklik w kolumnie `Alerty` Koszyka.
  12. Mostki decyzyjne: `⚖️ Porównaj (2–4)` w Odkrywcy i Prezentach, `🛒 Do Koszyka` w Dupe Finderze i Prezentach oraz `⚔️ Pojedynek 1:1` w Dupe Finderze.
  13. Kontekstowy druk etykiet ze Straganu (`selected_reservation_ids`, przełącznik zakresu i filtr statusów: *Opłacone + Zarezerwowane / Tylko opłacone / Wszystkie z wysłanymi*).
  14. 1-krokowe **`💸 Zaksięguj sprzedaż / oddanie...`** (`dispose_bottle` z `Ctrl+Z`) oraz hurtowe szkice ofert w Straganie dla tagu `Do sprzedaży` z `DeclutterDialog`.
  15. Synchronizacja zakupu (`buy`) w Księdze z pustą ceną/pojemnością flakonu (`collection_changed = True`) i automatycznym `BatchRecord` + chip `Filtr: <Zapach> ✕` w Batch Trackerze.
  16. Szybka edycja *inline* braków metadanych (`Pojemność` z walidacją / `Forma` / `Tier` / `💾 Zapisz i następny` + `Undo`), **`⚖️ Porównaj duplikaty`** oraz **`👁 Pokaż w tle`** w `HealthAuditorDialog`.

