<div align="center">

# ✦ MojePerfumy

**Nowoczesna, wieloprofilowa aplikacja desktopowa (*offline-first*) do zarządzania kolekcją perfum, matematycznego rankingu, planowania zakupów, dziennika noszenia i analizy Twojego DNA gustu.**

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6%20(Qt%206)-41CD52?logo=qt&logoColor=white)
![SQLite](https://img.shields.io/badge/Baza-SQLite%20(offline--first)-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Testy-380%2B%20pytest-F59E0B)
![Platform](https://img.shields.io/badge/Platforma-Windows%20%7C%20Linux%20%7C%20macOS-6366F1)

<br>

<img src="docs/screenshots/01_collection_dark.png" alt="MojePerfumy — Kolekcja i Ranking w motywie Dark Obsidian Gold" width="100%">

<sub><i>Wszystkie zrzuty ekranu w tym dokumencie zostały wygenerowane na w 100% sztucznych danych demonstracyjnych.</i></sub>

</div>

---

## Spis treści

1. [Dlaczego MojePerfumy?](#dlaczego-mojeperfumy)
2. [Wycieczka wizualna (galeria ekranów)](#wycieczka-wizualna-galeria-ekranów)
3. [Pełna mapa funkcji](#pełna-mapa-funkcji)
4. [Szybki start i instalacja](#szybki-start-i-instalacja)
5. [Poradnik używania krok po kroku](#poradnik-używania-krok-po-kroku)
   - [Dodawanie perfum, czyszczenie nazw i importy](#1-dodawanie-perfum-czyszczenie-nazw-i-importy)
   - [Wzbogacanie online i Auto-Sync w przeglądarce (Tampermonkey)](#2-wzbogacanie-online-i-auto-sync-w-przeglądarce-tampermonkey)
   - [Kolekcja, ranking, filtry, Smart Chips i zużycie](#3-kolekcja-ranking-filtry-smart-chips-i-zużycie)
   - [Arena Testów, ślepy test i Turniej pucharowy](#4-arena-testów-ślepy-test-i-turniej-pucharowy)
   - [Doradca Dnia (SOTD), pogoda i Dziennik noszenia](#5-doradca-dnia-sotd-pogoda-i-dziennik-noszenia)
   - [Sklepy, Koszyk, Optymalizator wysyłek i Centrum Okazji](#6-sklepy-koszyk-optymalizator-wysyłek-i-centrum-okazji)
   - [Stragan (rozlewki), etykiety PDF/PNG, Księga i CPW](#7-stragan-rozlewki-etykiety-pdfpng-księga-i-cpw)
   - [Analityka, Layering Lab, Prezenty, Trener Nosa i Audyt](#8-analityka-layering-lab-prezenty-trener-nosa-i-audyt)
   - [Eksporty, telefon w sieci LAN, kopie `.db` i diagnostyka](#9-eksporty-telefon-w-sieci-lan-kopie-db-i-diagnostyka)
6. [Skróty klawiszowe i składnia wyszukiwania](#skróty-klawiszowe-i-składnia-wyszukiwania)
7. [Pomysły i scenariusze wykorzystania](#pomysły-i-scenariusze-wykorzystania)
8. [FAQ i rozwiązywanie problemów](#faq-i-rozwiązywanie-problemów)
9. [Architektura projektu i rozwój](#architektura-projektu-i-rozwój)
10. [Prywatność i bezpieczeństwo](#prywatność-i-bezpieczeństwo)

---

## Dlaczego MojePerfumy?

- **Wszystko w jednym miejscu — bez arkuszy w Excelu i dziesięciu zakładek w przeglądarce.** Łączy katalog kolekcji, listę życzeń, oferty sklepów/rozlewek, historię cen, dziennik noszenia, budżet i laboratorium testów zapachowych.
- **Matematyka zamiast zgadywania.** **Arena Testów** dobiera sprawiedliwe czwórki lub pary zapachów (*Active Learning*) i liczy Bayesowski ranking **Bradley-Terry (MAP)** — z pewnością oceny, bilansem **H2H**, wykrywaniem niespójności i sugerowanymi Tierami `S–D`.
- **Prawdziwie lokalna aplikacja (*offline-first*).** Cała kolekcja żyje w lokalnym pliku SQLite (`data/`), bez chmury, bez konta i bez abonamentu. Automatyczne dzienne kopie `.db` z walidacją integralności chronią Twoje dane.
- **Dopracowane motywy i obsługa klawiaturą.** Wybierz *Dark Obsidian Gold* albo *Light Ivory Atelier* (osobno dla każdego domownika) i skacz po całej aplikacji przez paletę poleceń **`Ctrl+K`**.
- **Wieloprofilowość.** Osobne kolekcje, motywy, sklepy i rankingi dla każdego domownika — z porównywarką gustów i pomysłami na prezent.
- **Bezpieczna integracja z przeglądarką.** Jeśli Fragrantica lub Parfumo blokują automatyczne pobieranie z Pythona, lokalny mostek `127.0.0.1:47621` i dołączone skrypty Tampermonkey synchronizują dane jednym kliknięciem bezpośrednio z otwartej karty przeglądarki.

---

## Wycieczka wizualna (galeria ekranów)

### 1. Kolekcja i dwa motywy: *Dark Obsidian Gold* vs *Light Ivory Atelier*

| Ciemny motyw (*Dark Obsidian Gold*) | Jasny motyw (*Light Ivory Atelier*) |
| :---: | :---: |
| ![Kolekcja ciemny motyw](docs/screenshots/01_collection_dark.png) | ![Kolekcja jasny motyw](docs/screenshots/02_collection_light.png) |
| *Przeciągane karty z Tierem, oceną, Parfumo, `zł/100ml`, poziomem płynu i pełnym panelem szczegółów.* | *Każdy profil domownika może korzystać z własnego motywu jasnego lub ciemnego.* |

### 2. Arena Testów (stół 4 kart) i Profesjonalny Ranking (Bradley-Terry)

| Nowy test (Czwórka / Para) | Tabela Profesjonalnego Rankingu |
| :---: | :---: |
| ![Arena Testów](docs/screenshots/03_arena_test.png) | ![Ranking Bradley-Terry](docs/screenshots/04_arena_ranking.png) |
| *Stałe strefy aplikacji (nadgarstki i łokcie), tryb ślepy, testy w toku i notatki z pojedynczego slotu.* | *Punkty BT, pewność %, liczba testów, Winrate, zmiana pozycji, sugerowany Tier oraz bilans H2H.* |

### 3. Statystyki kolekcji i Dziennik noszenia z 6-miesięczną heatmapą

| Dashboard statystyk | Dziennik noszenia + pogoda + passa |
| :---: | :---: |
| ![Statystyki kolekcji](docs/screenshots/05_stats_dashboard.png) | ![Dziennik noszenia i heatmapa](docs/screenshots/06_wear_log_heatmap.png) |
| *Dominujące akordy, pokrycie pór roku, marki i klikalne paski filtrujące kolekcję.* | *Kalendarz aplikacji z 6 miesięcy, zapis temperatury/wilgotności, oś czasu bazy i eksport Markdown.* |

### 4. Sklepy (multi-shop) i Centrum Okazji (ATL / alerty cenowe)

| Oferty sklepów i porównywarka | Centrum Okazji i Strażnik Cen |
| :---: | :---: |
| ![Zakładka Sklepy](docs/screenshots/07_shops_compare.png) | ![Centrum Okazji](docs/screenshots/15_deals_center.png) |
| *Osobne sklepy z kosztem wysyłki, progiem darmowej dostawy, filtrami i przelicznikiem `zł / 100 ml`.* | *Automatyczne wykrywanie spadków vs średnia, historycznych minimów (ATL) oraz celów cenowych.* |

### 5. Doradca Dnia (SOTD) i Turniej Pucharowy

| Co dziś nałożyć? (SOTD + pogoda) | Drabinka eliminacji 4/8/16/32 |
| :---: | :---: |
| ![Doradca Dnia SOTD](docs/screenshots/08_sotd_dialog.png) | ![Turniej pucharowy](docs/screenshots/09_tournament.png) |
| *Top 3 na dziś wg pory roku, dnia, pogody Open-Meteo, rankingu Areny i świeżości rotacji.* | *Rozstawienie wg Areny BT, zapis turnieju w bazie, cofanie meczu i eksport karty PNG.* |

### 6. DNA Gustu & Mapa Kolekcji 2D (PCA) oraz Wirtualna Półka

| Mapa Kolekcji 2D (PCA) | Wirtualna Półka / Galeria Flakonów |
| :---: | :---: |
| ![Mapa Kolekcji 2D PCA](docs/screenshots/10_taste_map.png) | ![Wirtualna Półka](docs/screenshots/13_shelf_gallery.png) |
| *Zobacz klastry zapachowe, ulubione kierunki i jak lista życzeń wpasowuje się w kolekcję.* | *Grupowanie wg Tierów, pasek pozostałego płynu i eksport plakatu PNG całej półki.* |

### 7. Studio Odlewek (Stragan) i Księga Transakcji & Cost-Per-Wear

| Kreator Straganu, Rozlewek i Rezerwacji | Księga Transakcji, paczki i CPW |
| :---: | :---: |
| ![Studio Odlewek](docs/screenshots/11_decant_studio.png) | ![Księga Transakcji](docs/screenshots/12_ledger_cpw.png) |
| *Stawki `zł/ml`, rezerwa własna, rezerwacje kupujących i generator ogłoszenia PNG.* | *Historia zakupów/sprzedaży/wysyłek, paczki w drodze, bilans netto oraz średni koszt za noszenie.* |

---

## Pełna mapa funkcji

### 8 głównych zakładek paska bocznego

| Zakładka | Do czego służy |
| :--- | :--- |
| **🏆 Kolekcja i Ranking** | Posiadane flakony, odlewki i próbki. Układanie rankingu *drag & drop*, edycja ocen (`0–10`), Tierów (`S–D`), poziomu płynu (`0–100%`), tagów, notatek, własnych okładek, ręcznych parametrów i danych z sieci. |
| **⚔️ Arena Testów** | Porównania 2–4 zapachów (nadgarstki/łokcie lub blottery), tryb ślepego testu, zapisywanie testów w toku z przypomnieniami, niezależny ranking Bradley-Terry, bilans pojedynków **H2H**, karta PNG rankingu i historia sesji. |
| **📋 Wklej i Dodaj** | Masowe wklejanie list tekstowych (np. ze schowka, forum, Excela) z automatycznym czyszczeniem numeracji, cen i szumu sklepowego — z zachowaniem koncentracji (`EDP`/`EDT`/`Extrait`) i flankerów. |
| **✨ Chcę mieć & Filtr** | Lista Życzeń z alertami cenowymi oraz filtr ofert sklepów usuwający duplikaty względem już posiadanych zapachów i wykrywający podobieństwa. |
| **🛒 Sklepy** | Wiele zapisanych sklepów/sprzedawców (koszty wysyłki, progi darmowej dostawy), porównywarka **„Gdzie najtaniej?”**, filtr `zł / 100 ml`, radar gustu i szybkie przenoszenie pozycji do Kolekcji lub na Listę Życzeń. |
| **🧭 Odkrywca** | Wyszukiwanie nowych perfum na Fragrantica.pl wraz z podglądem odlewek/cen na PerfumeHub.pl i cache'owaniem wyników. |
| **📤 Eksport / Backup** | Eksport `.json`, `.txt`, `.csv`, `.md`, `.xlsx` (z wyborem pól), idempotentny import JSON (*Pomiń / Nadpisz / Kopie*) oraz ręczny zapis i bezpieczne przywracanie bazy `.db` / `.bak`. |
| **📊 Statystyki** | Dashboard kolekcji (akordy, pory roku, marki, trwałość, budżet), klikalne paski filtrujące oraz globalny **Dziennik noszenia** z 6-miesięczną heatmapą i pogodą. |

### Narzędzia specjalistyczne (z górnego paska „Więcej” lub przez `Ctrl+K`)

| Kategoria | Narzędzia |
| :--- | :--- |
| **Wybór dnia i rotacja** | **Doradca Dnia (SOTD)** z pogodą Open-Meteo · **Garderoba kapsułowa / Taca Miesiąca / Wyjazd** · **Eksport kalendarza rotacji (`.ics`)** · **Przypomnienia projekcji** (`+2h`, `+4h`, ...) |
| **Analityka i zabawa** | **DNA Gustu, Mapa 2D (PCA) i predyktor „Czy mi się spodoba?”** · **Atlas nut, materiałów i perfumiarzy** · **Rocznik kolekcjonera (*Perfume Wrapped*)** · **Turniej pucharowy 4/8/16/32** · **Trener nosa i quiz kolekcji** · **Wirtualna półka (plakat PNG)** · **Porównywarka 2–3 zapachów obok siebie** |
| **Zakupy i oszczędzanie** | **Koszyk i planer budżetu** · **Optymalizator podziału zamówienia (Multi-Shop)** · **Centrum Okazji, ATL i alerty cenowe** · **Historia cen PerfumeHub (wykres + usuwanie outlierów)** · **Wyszukiwarka tańszych zamienników (klonów)** |
| **Sprzedaż, finanse i kolekcja** | **Kreator Straganu, Rozlewek i Rezerwacji** · **Generator etykiet na odlewki (PDF / PNG, A4)** · **Księga Transakcji, paczki w drodze & Cost-Per-Wear** · **Dziennik maceracji, batchy i wieku PAO** · **Przegląd kolekcji (*Declutter* — co sprzedać/oddać)** · **Laboratorium przepisów layeringu** |
| **Import, higiena i mobilność** | **Import CSV / TSV / XLSX z mapowaniem kolumn** · **Import z linku PerfumeHub** · **Audytor jakości i higieny danych** · **Asystent prezentowy (dla osoby spoza bazy)** · **Porównanie profili domowników** · **Kieszonkowy katalog HTML & serwer na telefon (LAN)** · **Logi i diagnostyka** |

---

## Szybki start i instalacja

### Wymagania

- **Python 3.12+** (przetestowane na Windows z Python 3.14)
- Połączenie z internetem (opcjonalne — wymagane wyłącznie do wzbogacania danych online, sprawdzania cen na PerfumeHub i pogody Open-Meteo; cała aplikacja działa w pełni offline)

### Instalacja i uruchomienie (Windows PowerShell)

```powershell
# 1. Sklonuj repozytorium i wejdź do katalogu
cd MojePerfumy

# 2. (Zalecane) Utwórz i aktywuj wirtualne środowisko
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Zainstaluj zależności
pip install -r requirements.txt

# 4. Uruchom aplikację
python main.py
```

Na Windows możesz też po prostu kliknąć dwukrotnie **`run.bat`**.

### Instalacja na Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Pierwsze uruchomienie

1. Aplikacja automatycznie utworzy lokalną bazę SQLite w katalogu `data/` oraz domyślny profil.
2. Możesz kliknąć kartę profilu w lewym górnym rogu (lub nacisnąć `Ctrl+Shift+P`), aby dodać profile domowników, ustawić własne avatary, kolory, motyw jasny/ciemny i opcjonalny kod PIN.
3. Następnie dodaj pierwsze zapachy w polu szybkiego dodawania u góry Kolekcji albo wklej całą listę w zakładce **Wklej i Dodaj**.

---

## Poradnik używania krok po kroku

### 1. Dodawanie perfum, czyszczenie nazw i importy

- **Szybkie dodawanie (`Ctrl+N`):** wpisz np. `Lattafa Asad (1ml)` albo `1. Dior Sauvage EDP 100ml 399 zł` — parser wyczyści numerację, cenę i szum sklepowy, ale zachowa koncentrację i flanker.
- **Wklej i Dodaj (zakładka boczna):** idealne, gdy masz listę 20–200 zapachów z notatnika lub forum. Podgląd od razu pokaże oczyszczone nazwy i pozwoli wysłać je do Kolekcji, na Listę Życzeń lub do wybranego Sklepu.
- **Import CSV / TSV / XLSX** (`Ctrl+K` → `>Import CSV`): kreator z ręcznym mapowaniem kolumn (nazwa, marka, pojemność, forma, cena, tier, ocena, poziom %, notatki, tagi).
- **Wklej ofertę / Z linku PH (w Sklepach):** wklej całą listę odlewek ze strony sprzedawcy albo bezpośredni link do PerfumeHub.
- **Import JSON (w Eksport / Backup):** tryb idempotentny — wybierz, czy duplikaty *pominąć*, *nadpisać* czy dodać jako *kopie*.

### 2. Wzbogacanie online i Auto-Sync w przeglądarce (Tampermonkey)

Aplikacja pobiera dane z **4 źródeł**: **Fragrantica.pl / .com**, **Parfumo**, **PerfumeHub.pl** (ceny i `zł / 100 ml`) oraz **Scento API**.

Możesz pobierać je pojedynczo („Odśwież z sieci” na karcie perfuma) lub zbiorczo (menu **„Pobierz dane”** w górnym pasku). Ponieważ część serwisów (np. Fragrantica lub Parfumo) potrafi blokować bezpośrednie zapytania HTTP z aplikacji desktopowych, projekt zawiera **dwa oficjalne skrypty Tampermonkey**:

| Skrypt | Co robi |
| :--- | :--- |
| [`scripts/moje_perfumy_parfumo.user.js`](scripts/moje_perfumy_parfumo.user.js) | Jednym kliknięciem (lub **`Alt+M`**) wysyła oceny, głosy, wskaźniki *Masculine/Modern %* i link z otwartej karty Parfumo do aplikacji oraz obsługuje kolejkę **Auto-Sync**. |
| [`scripts/moje_perfumy_fragrantica.user.js`](scripts/moje_perfumy_fragrantica.user.js) | Wysyła wyrenderowaną stronę zapachu z Fragrantica.pl / .com do lokalnego mostka i obsługuje bezpieczny **Auto-Sync** w przeglądarce. |

**Jak uruchomić Auto-Sync:**
1. Zainstaluj rozszerzenie **Tampermonkey** w przeglądarce.
2. Zaimportuj oba pliki `.user.js` z folderu `scripts/`.
3. W **MojePerfumy** otwórz menu **„Pobierz dane”** → **Auto-Sync w przeglądarce**. Aplikacja uruchomi lokalny mostek wyłącznie na **`127.0.0.1:47621`** z jednorazowym losowym tokenem sesji.
4. Otworzy się karta w przeglądarce, a skrypt bezpiecznie prześle dane z powrotem do Twojej bazy (możesz w każdej chwili zatrzymać kolejkę przyciskiem **„Zatrzymaj Auto-Sync”** w pasku bocznym).
5. Ręcznie możesz też wkleić dane Parfumo ze schowka skrótem **`Ctrl+Shift+V`**.

> [!TIP]
> Dla zapachów niszowych, których nie ma w bazach online, w panelu szczegółów możesz ręcznie wpisać własne akordy, nuty, trwałość, projekcję oraz ustawić lokalną okładkę z dysku lub schowka (menu **„Okładka”**).

### 3. Kolekcja, ranking, filtry, Smart Chips i zużycie

- **Przeciągaj karty jak klocki** lub używaj przycisków **`↑` / `↓` / `#1`** (albo `Alt+↑` / `Alt+↓`). Każdą zmianę kolejności i usunięcie cofniesz przez **`Ctrl+Z`** lub przycisk **„↩ Cofnij”** na powiadomieniu *Toast*.
- **Edycja zbiorcza:** zaznacz wiele pozycji (`Ctrl+klik` / `Shift+klik`), aby hurtowo nadać Tier, tag, przenieść do innego sklepu/profilu lub odświeżyć dane z sieci.
- **Filtry i Smart Chips:** filtruj po Tierze, porze roku (w Kolekcji próg dominacji sezonu to **≥ 60%**), porze dnia, płci, formie, statusie i tagach. Jednym kliknięciem włączysz gotowe widoki: *Kończące się (≤20%)*, *Odlewki/próbki*, *Bez oceny*, *Nieprzetestowane*, *Nienoszone >30d* oraz zapiszesz własne presety (**„Zapisz widok”**).
- **Własna kolejność:** menu sortowania pozwala sortować po rankingu, ocenie, cenie `zł/100ml`, poziomie płynu, dacie ostatniego noszenia, trwałości i wielu innych kryteriach — bez utraty ręcznego rankingu dopóki go nie zastosujesz.

### 4. Arena Testów, ślepy test i Turniej pucharowy

- **Dobór optymalnej grupy:** wybierz liczbę zapachów (**2 / 3 / 4**) i tryb *Optymalny (Active Learning)* — algorytm sam zestawi perfumy, których porównanie da najwięcej informacji matematycznych, z kontrolą odpoczynku nosa.
- **Strefy aplikacji:** `[A]` Lewy nadgarstek, `[B]` Prawy nadgarstek, `[C]` Lewy łokieć, `[D]` Prawy łokieć (lub blottery).
- **Ślepy test:** ukrywa nazwy i okładki na kartach, aby nie sugerować się marką czy ceną — nazwy odsłaniają się dopiero po zatwierdzeniu wyniku.
- **Testy w toku:** zapisz rozłożony test, ustaw przypomnienie projekcji (np. za 2h lub 4h), a po zakończeniu wpisz miejsca (z obsługą remisów lub trybem *„Tylko 1. miejsce”*).
- **Jak czytać tabelę rankingu:**
  - **Rating (pkt)** — siła zapachu w modelu Bradley-Terry (MAP).
  - **Pewność %** — stabilność pozycji (im więcej różnorodnych przeciwników, tym wyższa).
  - **Winrate** i **Bilans H2H** — bezpośrednie starcia między parami i wykrywanie cyklicznych niespójności (np. `A > B > C > A`).
  - **Sug. Tier** — propozycja Tieru `S–D` na podstawie rozkładu punktów (możesz zastosować jednym kliknięciem do Kolekcji).
- **Turniej pucharowy (`Ctrl+K` → `>Turniej`):** drabinka eliminacji 4/8/16/32 z rozstawieniem wg Areny BT, zapisem stanu, cofaniem meczu i opcją przekazywania wyników meczów bezpośrednio do Areny.

### 5. Doradca Dnia (SOTD), pogoda i Dziennik noszenia

- Kliknij **„Co dziś nałożyć?”** (lub `Ctrl+K` → `>SOTD`). Algorytm podpowie **Top 3** zapachy dopasowane do pory roku, pory dnia, okazji (tagi), rankingu Areny i świeżości rotacji (pomija ostatnio noszone z ostatnich `N` dni).
- Wpisz miasto i kliknij **„Pobierz pogodę”** (Open-Meteo) — temperatura, wilgotność i zachmurzenie automatycznie wpłyną na punktację oraz zapiszą się przy wpisie po kliknięciu **„Zakładam dziś!”**.
- W zakładce **Statystyki → Dziennik noszenia** zobaczysz 6-miesięczną heatmapę aktywności, aktualną passę dni, wpisy z fazą (*Start aplikacji*, *Serce*, *Baza / Drydown*, notatki czasowe `+2h 15m`) oraz eksport do Markdown.

### 6. Sklepy, Koszyk, Optymalizator wysyłek i Centrum Okazji

- W zakładce **Sklepy** dodaj osobno każdą perfumerię, grupę odlewkową lub sprzedawcę — z kosztem przesyłki i progiem darmowej dostawy.
- **Koszyk** pozwala planować zakupy w ramach limitu budżetu, a **Optymalizator podziału zamówienia (Multi-Shop)** matematycznie rozdzieli listę zapachów między sklepy tak, aby łączny koszt (perfumy + wysyłki − darmowe progi) był najniższy.
- **Historia cen i Centrum Okazji:** przy każdym odświeżeniu ceny z PerfumeHub zapisywany jest punkt historii (z deduplikacją 24h i możliwością usunięcia błędnego odczytu / outliera). **Centrum Okazji** wykrywa historyczne minima (**ATL**), spadki względem średniej oraz osiągnięcie Twojej ceny docelowej `zł / 100 ml`.

### 7. Stragan (rozlewki), etykiety PDF/PNG, Księga i CPW

- **Kreator Straganu, Rozlewek i Rezerwacji:** wybierz flakony na sprzedaż, ustaw stawkę `zł/ml` i rezerwę „zostaw dla siebie”, dodawaj rezerwacje kupujących (z kosztem szkła i statusami — cofnięcie wysłanej rezerwacji jest zabezpieczone potwierdzeniem) i wygeneruj estetyczne ogłoszenie **PNG**.
- **Generator etykiet na odlewki:** przygotuj gotowe do druku arkusze A4 **PDF / PNG** z nazwą, marką, koncentracją, pojemnością i kodem/notatką.
- **Księga Transakcji & Cost-Per-Wear:** rejestruj zakupy, sprzedaże, wysyłki i statusy *„W drodze”*. Aplikacja obliczy bilans netto, roczne wydatki (YTD) oraz rzeczywisty **koszt za jedno noszenie (CPW)** na podstawie Dziennika noszenia.
- **Dziennik batchy, maceracji i PAO:** śledź kody partii (*batch codes*), datę otwarcia/maceracji oraz wiek flakonów.

### 8. Analityka, Layering Lab, Prezenty, Trener Nosa i Audyt

- **DNA Gustu, Mapa Kolekcji 2D (PCA) i Predyktor:** oblicza wagi akordów i nut, które naprawdę lubisz (vs unikasz) na podstawie Areny, ocen i Tierów, rysuje mapę 2D podobieństw (wraz z Listą Życzeń i Sklepami) oraz szacuje, czy dany zapach z sieci Ci się spodoba.
- **Atlas nut, materiałów i perfumiarzy:** sprawdzaj, które nosy i nuty dominują w Twojej kolekcji.
- **Rocznik kolekcjonera (*Perfume Wrapped*):** efektowne podsumowanie roku lub kwartału.
- **Laboratorium przepisów layeringu:** zapisuj sprawdzone połączenia dwóch zapachów (proporcje psiknięć, okazja, ocena).
- **Wyszukiwarka zamienników (klonów):** porównuje akordy i nuty drogiego zapachu z tańszymi opcjami w bazie lub sklepach.
- **Asystent prezentowy:** krótka ankieta dla osoby spoza bazy (profil zapachowy, budżet, okazja).
- **Trener nosa i quiz kolekcji:** zgaduj zapach po samych nutach, akordach lub opisie.
- **Przegląd kolekcji (*Declutter*):** wskazuje zapachy nienoszone, nisko oceniane lub powielające DNA innych flakonów.
- **Audytor jakości i higieny danych:** wykrywa duplikaty, brakujące linki/zdjęcia/pojemności oraz niespójności w bazie.

### 9. Eksporty, telefon w sieci LAN, kopie `.db` i diagnostyka

- **Eksport danych (zakładka Eksport / Backup):** `.json` (z wyborem pól), `.txt`, `.csv`, `.md`, `.xlsx` (z ochroną przed *Formula Injection*) oraz **`.ics` (kalendarz rotacji)**.
- **Kieszonkowy katalog HTML:** eksportuje całą kolekcję do jednego, lekkiego pliku HTML działającego bez internetu na telefonie.
- **Telefon w sieci LAN (`lan_companion.py`):** ręcznie uruchamiany lekki serwer lokalny z losowym tokenem (`secrets.token_urlsafe(16)`), pozwalający przeglądać kolekcję, logować noszenie i dodawać pozycje na Listę Życzeń z telefonu w domowym Wi-Fi (domyślnie nasłuchuje wyłącznie na `127.0.0.1`, tryb LAN wymaga świadomego włączenia).
- **Automatyczne kopie `.db`:** raz dziennie tworzona jest spójna kopia SQLite w `data/backups/` z rotacją **7 ostatnich kopii**. Przed każdym ręcznym przywróceniem bazy aplikacja waliduje plik przez `PRAGMA quick_check` i zapisuje kopię bezpieczeństwa (rotacja do **5 kopii przed przywróceniem**).
- **Logi i diagnostyka:** podgląd rozmiaru bazy i miniatur, czyszczenie osieroconych zdjęć, optymalizacja `VACUUM` oraz podgląd logów aplikacji.

---

## Skróty klawiszowe i składnia wyszukiwania

### Skróty klawiszowe

| Skrót | Akcja |
| :--- | :--- |
| **`Ctrl+K`** | Szybki skok i paleta poleceń (perfumy, nuty, akcje, komendy) |
| **`Ctrl+F`** | Przenieś fokus do wyszukiwarki w aktywnej zakładce |
| **`Ctrl+N`** | Przenieś fokus do pola szybkiego dodawania |
| **`Alt+↑` / `Alt+↓`** | Przesuń zaznaczony zapach o 1 pozycję w górę / dół w rankingu |
| **`Delete`** | Usuń zaznaczony zapach *(aktywne tylko gdy fokus jest na liście perfum — bezpieczne w tabelach i polach edycji)* |
| **`Ctrl+Z`** | Cofnij ostatnią zmianę kolejności lub akcji *(oddaje obsługę polom tekstowym podczas edycji)* |
| **`F5`** | Odśwież dane z sieci dla zaznaczonego perfuma |
| **`Ctrl+Shift+P`** | Otwórz menedżer profili domowników |
| **`Ctrl+Shift+V`** | Wklej dane Parfumo bezpośrednio ze schowka |
| **`Alt+M`** *(w przeglądarce)* | Wyślij otwartą stronę Parfumo do aplikacji (skrypt Tampermonkey) |

### Składnia wyszukiwania (listy + `Ctrl+K`)

| Przykład | Efekt |
| :--- | :--- |
| `wanilia zima` | Pokazuje zapachy zawierające **oba** słowa (szuka m.in. w nazwie, marce, nutach, akordach, nosie, tagach i notatkach). |
| `wanilia -oud` | Pokazuje zapachy z wanilią, **wykluczając** wszystko z oudem. |
| `@mam` *(lub `@kolekcja`, `@owned`)* | W `Ctrl+K`: zawęża wyniki wyłącznie do **Mojej Kolekcji**. |
| `@wl` *(lub `@zyczenia`, `@wishlist`)* | W `Ctrl+K`: zawęża wyniki wyłącznie do **Listy Życzeń**. |
| `@sklep` *(lub `@sklepy`, `@shop`)* | W `Ctrl+K`: zawęża wyniki wyłącznie do **ofert Sklepów**. |
| `>turniej` / `>ksiega` / `>stragan` | W `Ctrl+K`: prefiks **`>`** filtruje wyłącznie **polecenia i narzędzia**. |
| `Shift+Enter` na wyniku w `Ctrl+K` | Błyskawicznie loguje dzisiejsze noszenie (*„Zakładam dziś!”*) dla wybranego zapachu z Kolekcji. |

---

## Pomysły i scenariusze wykorzystania

1. **Wielkie odszumianie kolekcji w weekend:** Wklej całą półkę w *Wklej i Dodaj* → odpal *Auto-Sync* przez Tampermonkey → włącz *Audytor jakości*, aby uzupełnić luki (pojemność, rok, poziom płynu) → wyeksportuj plakat **Wirtualnej Półki (PNG)**.
2. **Ślepy pojedynek zimowych wieczorowców:** W *Arenie Testów* zawęź pulę do `Zima`, zaznacz **Ślepy test** i wylosuj optymalną czwórkę. Po 6–8 rundach sprawdź, czy Twoje ulubione marki faktycznie wygrywają na skórze bez uprzedzeń!
3. **Polowanie na okazje bez kupowania dubli:** Wrzuć wymarzone zapachy na Listę Życzeń i ustaw docelowe ceny `zł/100ml`. Wklejaj listy odlewek z grup do zakładki *Sklepy* — filtr automatycznie ukryje to, co już masz, a *Centrum Okazji* i *Optymalizator* wskażą najtańszy koszyk z uwzględnieniem wysyłek.
4. **Domowa rozlewka ze znajomymi:** W *Kreatorze Straganu* ustal stawki `zł/ml` i rezerwę własną, wygeneruj ogłoszenie PNG, zapisuj rezerwacje, a na końcu wydrukuj etykiety z *Generatora etykiet PDF A4*.
5. **Planowanie wyjazdu / Taca Miesiąca:** Użyj *Garderoby kapsułowej*, aby dobrać 4–5 wszechstronnych dekantów na 7-dniowy wyjazd (dzień, biuro, wieczór, sport), a potem wygeneruj harmonogram do Google/Apple Calendar (`.ics`).
6. **Wieczór quizowy z przyjaciółmi:** Odpal *Trenera nosa* (`Ctrl+K` → `>quiz`) i zgadujcie zapachy z własnej półki po samych piramidach nut i głównych akordach.
7. **Świadomy budżet (Cost-Per-Wear):** Loguj każde noszenie przez `Ctrl+K` + `Shift+Enter` lub *SOTD* i po miesiącu sprawdź w *Księdze Transakcji*, które flakony faktycznie na siebie „zapracowały”, a które nadają się do *Przeglądu kolekcji (Declutter)*.
8. **Prezent dla drugiej połówki lub znajomego:** Jeśli domownik ma swój profil — użyj **Porównania profili**; jeśli szukasz prezentu dla osoby spoza bazy — otwórz **Asystenta prezentowego**.

---

## FAQ i rozwiązywanie problemów

**Auto-Sync nie wysyła danych z przeglądarki do aplikacji.**
- Upewnij się, że w MojePerfumy okno Auto-Sync jest uruchomione (mostek słucha na `http://127.0.0.1:47621` wyłącznie podczas aktywnej sesji).
- Sprawdź, czy w Tampermonkey skrypt jest włączony i ma uprawnienia `@connect 127.0.0.1`.
- Jeśli zmieniasz profil w trakcie synchronizacji, zatrzymaj i uruchom kolejkę ponownie.

**Fragrantica lub Parfumo zwracają błąd 403 / blokadę antybotową przy pobieraniu z aplikacji.**
- To standardowe ograniczenie po stronie tych serwisów. Użyj **Auto-Sync w przeglądarce** (skrypty Tampermonkey czytają już wyrenderowaną stronę w Twojej zwykłej karcie) albo wklej dane Parfumo ręcznie przez `Ctrl+Shift+V`.

**Gdzie przechowywane są moje dane i jak przenieść kolekcję na drugi komputer?**
- Wszystkie dane są w lokalnym katalogu `data/` (baza SQLite + miniatury + `data/backups/`). Katalog `data/` jest w `.gitignore`, więc nigdy nie trafia do repozytorium.
- Aby przenieść kolekcję: użyj *Eksport / Backup → Zapisz kopię bazy (.db)* lub skopiuj cały folder `data/`.

**Co zrobić po błędnej edycji lub usunięciu?**
- Pojedyncze usunięcia i zmiany kolejności cofniesz natychmiast przez `Ctrl+Z` lub przycisk *Cofnij* na Toaście.
- Przy większej pomyłce otwórz *Eksport / Backup → Przywróć kopię (.db / .bak)* i wskaż jedną z automatycznych kopii z `data/backups/`.

**Czy kod PIN szyfruje plik `.db`?**
- **Nie.** PIN (PBKDF2-HMAC-SHA256 z limitem prób) chroni dostęp do profilu w **interfejsie aplikacji** (np. na wspólnym komputerze domowym), ale sam lokalny plik SQLite nie jest szyfrowany.

**Czy mogę mieć inne progi dla filtrów pór roku?**
- Filtr pór roku w Kolekcji używa progu dopasowania **≥ 60%**, natomiast narzędzia takie jak *Doradca Dnia (SOTD)* czy *Porównywarka* mają własne, bardziej elastyczne wagi/progi punktacji (widoczne w podpowiedziach UI).

**Jak oczyścić stare pliki obrazków i zmniejszyć rozmiar bazy?**
- Otwórz *Logi i diagnostyka* w dolnej części paska bocznego → uruchom czyszczenie osieroconych zdjęć i optymalizację `VACUUM`.

---

## Architektura projektu i rozwój

```text
MojePerfumy/
├── main.py                      # Punkt startowy aplikacji PySide6
├── run.bat                      # Skrót uruchamiający dla Windows
├── requirements.txt             # Zależności produkcyjne
├── pyproject.toml               # Konfiguracja projektu, ruff i pytest
├── scripts/
│   ├── moje_perfumy_parfumo.user.js
│   ├── moje_perfumy_fragrantica.user.js
│   ├── shared/bridge_common.js  # Wspólny blok synchronizowany do obu userscriptów
│   └── sync_userscripts.py      # Synchronizacja i weryfikacja (--check)
├── src/
│   ├── models.py, database.py, db_*_mixin.py   # Model danych i warstwa SQLite (mixiny)
│   ├── enrichment/              # Fragrantica, Parfumo, PerfumeHub, Scento API, scoring
│   ├── ranking_engine.py, tournament_engine.py # Bradley-Terry MAP i drabinki turniejowe
│   ├── sotd_recommender.py, weather_service.py # Doradca dnia i Open-Meteo
│   ├── taste_profile.py, scent_vectors.py      # DNA gustu, PCA 2D, podobieństwa
│   ├── pricing.py, order_optimizer.py, shopping_cart.py
│   ├── decant_studio.py, ledger_analytics.py, batch_tracker.py
│   ├── exporter.py, pocket_html_exporter.py, ical_exporter.py, lan_companion.py
│   ├── parfumo_bridge.py        # Lokalny mostek HTTP 127.0.0.1:47621
│   └── ui/                      # Widoki PySide6, dialogi, widgety i motywy (Dark/Light)
├── tests/                       # 46 plików testowych (380+ testów pytest)
└── docs/screenshots/            # Zrzuty ekranu demo użyte w README
```

### Komendy deweloperskie

```powershell
# Testy automatyczne (pytest)
python -m pytest -q

# Linter i reguły jakości kodu (ruff)
python -m ruff check src tests

# Weryfikacja zgodności skryptów Tampermonkey ze wspólnym blokiem JS
python scripts/sync_userscripts.py --check
```

---

## Prywatność i bezpieczeństwo

- **Zero telemetrii i zero chmury:** aplikacja nie wysyła Twojej kolekcji na żadne serwery zewnętrzne. Połączenia sieciowe następują wyłącznie na Twoje żądanie (wzbogacanie z Fragrantica/Parfumo/PerfumeHub/Scento lub pobranie pogody z Open-Meteo).
- **Bezpieczne lokalne mostki:** mostek Auto-Sync nasłuchuje wyłącznie na `127.0.0.1` i wymaga jednorazowego losowego tokena sesji. Serwer telefonu (*LAN Companion*) domyślnie działa lokalnie (`127.0.0.1`) i zawsze wymaga losowego tokena w adresie URL.
- **Profile i PIN:** hashe PIN-ów używają `PBKDF2-HMAC-SHA256` z ograniczeniem liczby prób. PIN chroni wyłącznie dostęp w UI (nie szyfruje `.db`).
- **Bezpieczne eksporty i backupy:** eksport `.csv` / `.xlsx` zabezpiecza komórki przed *Formula Injection*, a przywracanie bazy `.db` weryfikuje plik przez `PRAGMA quick_check` i tworzy kopię bezpieczeństwa przed podmianą.
- **Higiena repozytorium:** katalog `data/` (baza, zdjęcia i backupy) jest wykluczony przez `.gitignore`.
