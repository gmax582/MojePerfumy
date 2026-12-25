"""Silnik inteligentnego wykrywania i usuwania duplikatów perfum.

Kluczowe właściwości:
- Cache sygnatur (@lru_cache) + indeks dokładny O(1) dla błyskawicznego przetwarzania dużych list
- Ignoruje kolejność słów ("Lattafa Asad" == "Asad Lattafa")
- Rozpoznaje skróty i aliasy marek ("YSL" == "Yves Saint Laurent", "Christian Dior" == "Dior",
  "JPG" == "Jean Paul Gaultier", "PDM" == "Parfums de Marly", "Lattafa Perfumes" == "Lattafa")
- Wykrywa drobne literówki ("Latafa Asad" == "Lattafa Asad")
- CHRONI FLANKERY: "Lattafa Asad" != "Lattafa Asad Bourbon" / "Asad Zanzibar" / "Asad Elixir",
  "Lattafa Khamrah" != "Lattafa Khamrah Qahwa", "Dior Sauvage" != "Dior Sauvage Elixir"
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache

from src.models import CleanedPerfumeEntry, DuplicateMatch, Perfume
from src.name_cleaner import parse_perfume_list
from src.text_utils import CONCENTRATION_RE_EDC as _CONC_EDC_RE
from src.text_utils import CONCENTRATION_RE_EDP as _CONC_EDP_RE
from src.text_utils import CONCENTRATION_RE_EDT as _CONC_EDT_RE
from src.text_utils import CONCENTRATION_RE_ELIXIR as _CONC_ELIXIR_RE
from src.text_utils import CONCENTRATION_RE_EXTRAIT as _CONC_EXTRAIT_RE
from src.text_utils import CONCENTRATION_RE_LE_PARFUM as _CONC_LE_PARFUM_RE
from src.text_utils import CONCENTRATION_RE_PARFUM as _CONC_PARFUM_RE
from src.text_utils import strip_diacritics

# Popularne aliasy i skróty marek / kultowych nazw perfum
_PHRASE_ALIASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bchristian\s+dior\b"), "dior"),
    (re.compile(r"\bgiorgio\s+armani\b"), "armani"),
    (re.compile(r"\bemporio\s+armani\b"), "armani"),
    (re.compile(r"\bysl\b"), "yves saint laurent"),
    (re.compile(r"\bjpg\b"), "jean paul gaultier"),
    (re.compile(r"\bpdm\b"), "parfums de marly"),
    (re.compile(r"\bmfk\b"), "maison francis kurkdjian"),
    (re.compile(r"\btf\b"), "tom ford"),
    (re.compile(r"\bd\s*&\s*g\b|\bdolce\s*(?:&|and)\s*gabbana\b"), "dolce gabbana"),
    (re.compile(r"\bck\b"), "calvin klein"),
    (re.compile(r"\bcdnim\b"), "club de nuit intense man"),
    (re.compile(r"\bcdni\b"), "club de nuit intense"),
    (re.compile(r"\bbdc\b"), "bleu de chanel"),
    (re.compile(r"\badg\b"), "acqua di gio"),
    (re.compile(r"\bswy\b"), "stronger with you"),
    (re.compile(r"\bbr\s*540\b|\bbr540\b"), "baccarat rouge 540"),
    (re.compile(r"\bpaco\s+rabanne\b"), "rabanne"),
    (re.compile(r"\bmaison\s+alhambra\b"), "alhambra"),
    (re.compile(r"\blattafa\s+perfumes\b"), "lattafa"),
    (re.compile(r"\bafnan\s+perfumes\b"), "afnan"),
    (re.compile(r"\barmaf\s+perfumes\b"), "armaf"),
    (re.compile(r"\bjean\s+low\b"), "jean lowe"),
]

# Kultowe nazwy często wpisywane skrótem bez marki (CDNIM, BR540, ADG, SWY)
_ICONIC_BRAND_MAPPINGS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"club", "nuit", "intense", "man"}), frozenset({"armaf"})),
    (frozenset({"club", "nuit", "intense"}), frozenset({"armaf"})),
    (frozenset({"baccarat", "rouge", "540"}), frozenset({"maison", "francis", "kurkdjian"})),
    (frozenset({"acqua", "gio"}), frozenset({"armani"})),
    (frozenset({"stronger", "with", "you"}), frozenset({"armani"})),
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")
_WS_RE = re.compile(r"\s+")
_PURE_PARFUM_RE = re.compile(r"\bpure\s+parfum\b")
_CONC_AUX_RE = re.compile(
    r"\beau\s+de\s+parfum\b|\bwoda\s+perfumowana\b"
    r"|\beau\s+de\s+toilette\b|\bwoda\s+toaletowa\b"
    r"|\beau\s+de\s+cologne\b|\bwoda\s+kolonska\b"
    r"|\bedp\b|\bedt\b|\bedc\b"
)

# Słowa wypełniające (często dopisywane lub pomijane przez sklepy/Fragrantica).
# Celowo NIE umieszczamy tu nazw miast (paris, london, new, york), aby chronić zapachy takie jak
# "YSL Paris", "Nicolai New York Intense", "Paris Corner".
_FILLER_TOKENS = frozenset(
    {
        "perfumes",
        "perfume",
        "parfums",
        "fragrances",
        "fragrance",
        "by",
        "the",
        "of",
        "de",
        "la",
        "le",
        "les",
        "du",
        "des",
        "for",
        "pour",
        "and",
        "et",
        "collection",
        "pride",
    }
)

# Silne flankery / edycje specjalne — jeśli jedna nazwa ma któryś z tych tokenów a druga nie, to NIE jest duplikat!
_STRONG_FLANKER_TOKENS = frozenset(
    {
        "elixir",
        "electrique",
        "extrait",
        "intense",
        "intensely",
        "extreme",
        "absolu",
        "absolut",
        "absolute",
        "bourbon",
        "zanzibar",
        "polar",
        "qahwa",
        "dukhan",
        "noir",
        "black",
        "white",
        "blanc",
        "blanche",
        "gold",
        "golden",
        "silver",
        "blue",
        "bleu",
        "red",
        "rouge",
        "green",
        "vert",
        "pink",
        "rose",
        "oud",
        "sport",
        "fraiche",
        "fresh",
        "ice",
        "aqua",
        "acqua",
        "marine",
        "ocean",
        "summer",
        "winter",
        "night",
        "nuit",
        "midnight",
        "prive",
        "privee",
        "reserve",
        "private",
        "royal",
        "royale",
        "platinum",
        "limited",
        "velvet",
        "amber",
        "vanilla",
        "vanille",
        "tobacco",
        "leather",
        "cherry",
        "honey",
        "cacao",
        "coffee",
        "profumo",
        "profondo",
        "parfum",
        "ultra",
        "mega",
        "super",
        "plus",
        "prime",
        "legacy",
        "legend",
        "spirit",
        "hero",
        "king",
        "queen",
        "flanker",
        "sparkling",
        "crystal",
        "diamond",
        "emerald",
        "ruby",
        "sapphire",
        "untold",
        "iconic",
        "milestone",
        "sillage",
        "urban",
        "preciox",
        "precieux",
        "exclusif",
        "exclusive",
        "cologne",
        "absolue",
        "collector",
        "man",
        "men",
        "woman",
        "women",
        "homme",
        "femme",
        "her",
        "him",
        "x",
        "shot",
        "rebel",
        "ii",
        "iii",
        "iv",
        "2",
        "3",
    }
)


@dataclass
class DeduplicationReport:
    """Pełny wynik czyszczenia listy sklepowej / listy życzeń."""

    kept: list[CleanedPerfumeEntry] = field(default_factory=list)
    removed: list[DuplicateMatch] = field(default_factory=list)
    total_input: int = 0

    @property
    def removed_owned_count(self) -> int:
        return sum(1 for r in self.removed if r.match_source == "collection")

    @property
    def removed_wishlist_count(self) -> int:
        return sum(1 for r in self.removed if r.match_source == "wishlist")

    @property
    def removed_internal_count(self) -> int:
        return sum(1 for r in self.removed if r.match_source == "internal")


def _normalize_text(text: str) -> str:
    s = strip_diacritics(text).lower()
    s = s.replace("'", " ").replace("’", " ").replace("-", " ")
    for pat, repl in _PHRASE_ALIASES:
        s = pat.sub(repl, s)
    s = _NON_ALNUM_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


@lru_cache(maxsize=4096)
def _extract_signature_cached(text: str) -> tuple[tuple[str, ...], str, frozenset[str]]:
    """Zwraca (główne tokeny nazwy, wykryta koncentracja, silne tokeny flankerów) — wersja cache'owana."""
    norm = _normalize_text(text)

    conc = ""
    if _CONC_EXTRAIT_RE.search(norm):
        conc = "extrait"
        # Zachowaj token "extrait" (chroni BR540 vs BR540 Extrait), usuń pomocnicze EDP/EDT z ofert sklepów
        norm = _CONC_EXTRAIT_RE.sub(" extrait ", norm)
        norm = _CONC_AUX_RE.sub(" ", norm)
    elif _CONC_ELIXIR_RE.search(norm):
        conc = "elixir"
        norm = _CONC_AUX_RE.sub(" ", norm)
    elif _CONC_LE_PARFUM_RE.search(norm):
        conc = "parfum"
        # Normalizuj 'pure parfum' -> 'parfum', zachowując 'le parfum' (rozróżnia flankery typu Le Male Le Parfum)
        norm = _PURE_PARFUM_RE.sub("parfum", norm)
        norm = _CONC_AUX_RE.sub(" ", norm)
    elif _CONC_EDP_RE.search(norm):
        conc = "edp"
        norm = _CONC_EDP_RE.sub(" ", norm)
    elif _CONC_EDT_RE.search(norm):
        conc = "edt"
        norm = _CONC_EDT_RE.sub(" ", norm)
    elif _CONC_EDC_RE.search(norm):
        conc = "edc"
        norm = _CONC_EDC_RE.sub(" ", norm)
    elif _CONC_PARFUM_RE.search(norm):
        conc = "parfum"

    raw_tokens = norm.split()
    tokens: list[str] = []
    flankers: set[str] = set()
    for t in raw_tokens:
        if t in _FILLER_TOKENS:
            continue
        if t == "parfum":
            flankers.add("parfum")
            tokens.append(t)
            continue
        if t in _STRONG_FLANKER_TOKENS:
            flankers.add(t)
        tokens.append(t)

    dedup_tokens: list[str] = []
    seen: set[str] = set()
    for t in tokens:
        if t not in seen:
            seen.add(t)
            dedup_tokens.append(t)

    return tuple(dedup_tokens), conc, frozenset(flankers)


def extract_signature(text: str) -> tuple[list[str], str, set[str]]:
    """Zwraca (główne tokeny nazwy, wykryta koncentracja, silne tokeny flankerów)."""
    tokens, conc, flankers = _extract_signature_cached(text)
    return list(tokens), conc, set(flankers)


_extract_signature = extract_signature


def _tokens_similar(t1: str, t2: str) -> float:
    if t1 == t2:
        return 1.0
    l1, l2 = len(t1), len(t2)
    if l1 <= 2 or l2 <= 2:
        return 0.0
    if t1.isdigit() or t2.isdigit():
        return 0.0
    # O(1) ograniczenie z góry: 2*min/(min+max) < 0.80 <=> 3*min < 2*max
    lo, hi = (l1, l2) if l1 <= l2 else (l2, l1)
    if 3 * lo < 2 * hi:
        return 0.0
    ratio = difflib.SequenceMatcher(None, t1, t2).ratio()
    return ratio if ratio >= 0.80 else 0.0


@lru_cache(maxsize=4096)
def _prepare_sig_extras(tokens: tuple[str, ...]) -> tuple[frozenset[str], str, frozenset[str]]:
    """Prekomputuje (token_set, joined, numeric_tokens) raz na unikalną krotkę tokenów."""
    return (
        frozenset(tokens),
        "".join(tokens),
        frozenset(t for t in tokens if any(ch.isdigit() for ch in t)),
    )


def _compare_signatures(
    sig_a: tuple[tuple[str, ...], str, frozenset[str]],
    sig_b: tuple[tuple[str, ...], str, frozenset[str]],
    *,
    mode: str = "smart",
) -> tuple[bool, float, str]:
    tokens_a, conc_a, flankers_a = sig_a
    tokens_b, conc_b, flankers_b = sig_b

    if not tokens_a or not tokens_b:
        return False, 0.0, ""

    if mode in ("strict", "smart") and conc_a and conc_b and conc_a != conc_b:
        return False, 0.0, ""

    set_a, joined_a, nums_a = _prepare_sig_extras(tokens_a)
    set_b, joined_b, nums_b = _prepare_sig_extras(tokens_b)

    if set_a == set_b:
        return True, 1.0, "Dokładne dopasowanie nazwy"

    if mode == "strict":
        return False, 0.0, ""

    if mode == "smart" and flankers_a != flankers_b:
        diff_f = flankers_a ^ flankers_b
        if diff_f != {"parfum"} or (conc_a and conc_b and conc_a != conc_b):
            return False, 0.0, ""

    # Obsługa skrótów kultowych zapachów bez nazwy marki (np. "CDNIM" == "Armaf Club de Nuit Intense Man")
    sym_diff = set_a ^ set_b
    if sym_diff:
        common = set_a & set_b
        for core_tokens, brand_tokens in _ICONIC_BRAND_MAPPINGS:
            if core_tokens <= common and sym_diff <= brand_tokens:
                return True, 0.96, "Dopasowanie znanego skrótu / aliasu marki"

    shorter, longer = (tokens_a, tokens_b) if len(tokens_a) <= len(tokens_b) else (tokens_b, tokens_a)
    used_short: set[int] = set()
    used_long: set[int] = set()
    matched_scores: list[float] = []

    # Przebieg 1: symetryczne dopasowanie dokładnych tokenów (eliminuje zależność od kolejności słów)
    long_pos: dict[str, int] = {tl: j for j, tl in enumerate(longer)}
    for i, ts in enumerate(shorter):
        j = long_pos.get(ts)
        if j is not None and j not in used_long:
            used_short.add(i)
            used_long.add(j)
            matched_scores.append(1.0)

    # Przebieg 2: globalnie najlepsze dopasowania fuzzy na pozostałych tokenach (symetryczne)
    rem_pairs: list[tuple[float, int, int]] = []
    for i, ts in enumerate(shorter):
        if i in used_short:
            continue
        for j, tl in enumerate(longer):
            if j in used_long:
                continue
            sc = _tokens_similar(ts, tl)
            if sc >= 0.80:
                rem_pairs.append((sc, i, j))
    rem_pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    for sc, i, j in rem_pairs:
        if i in used_short or j in used_long:
            continue
        used_short.add(i)
        used_long.add(j)
        matched_scores.append(sc)

    unmatched_short = len(shorter) - len(matched_scores)
    unmatched_long = len(longer) - len(matched_scores)

    if unmatched_short == 0 and unmatched_long == 0:
        avg_score = sum(matched_scores) / len(matched_scores)
        if avg_score >= 0.85:
            reason = "Dopasowanie mimo literówki / szyku słów" if avg_score < 1.0 else "Dokładne dopasowanie (inny szyk)"
            return True, round(avg_score, 3), reason

    if mode == "aggressive" and unmatched_short == 0 and len(shorter) >= 2:
        avg_score = sum(matched_scores) / len(longer)
        if avg_score >= 0.65:
            return True, round(avg_score, 3), "Dopasowanie agresywne (ta sama linia/rodzina)"

    if joined_a == joined_b:
        return True, 0.98, "Dopasowanie po złączeniu wyrazów"
    # Chroń różne flankery i różne zapachy tej samej długiej marki (np. "MFK Oud Satin Mood" vs "MFK Oud Silk Mood")
    # oraz zapachy różniące się numerem/rokiem (np. "Molecule 01" vs "Molecule 02", "1888" vs "1881", "No 18" vs "No 19").
    is_strict_token_subset = set_a < set_b or set_b < set_a
    if (
        nums_a == nums_b
        and (mode != "smart" or (flankers_a == flankers_b and not is_strict_token_subset))
        and len(joined_a) >= 6
        and len(joined_b) >= 6
        and abs(len(tokens_a) - len(tokens_b)) <= 1
    ):
        common_exact = set_a & set_b
        rem_joined_a = "".join(t for t in tokens_a if t not in common_exact)
        rem_joined_b = "".join(t for t in tokens_b if t not in common_exact)
        rem_ok = (
            bool(rem_joined_a and rem_joined_b)
            and len(rem_joined_a) >= 5
            and len(rem_joined_b) >= 5
            and difflib.SequenceMatcher(None, rem_joined_a, rem_joined_b).ratio() >= 0.88
        )
        if rem_ok:
            j_ratio = difflib.SequenceMatcher(None, joined_a, joined_b).ratio()
            if j_ratio >= 0.93:
                return True, round(j_ratio, 3), "Bardzo wysokie podobieństwo tekstowe"

    return False, 0.0, ""


def compare_perfume_names(
    name_a: str,
    name_b: str,
    *,
    mode: str = "smart",
) -> tuple[bool, float, str]:
    """Porównuje dwie nazwy perfum i zwraca (czy_duplikat, podobieństwo 0..1, opis powodu)."""
    return _compare_signatures(_extract_signature_cached(name_a), _extract_signature_cached(name_b), mode=mode)


def _brand_present_in_title(brand: str, title: str) -> bool:
    """Sprawdza z uwzględnieniem diakrytyków i granic tokenów, czy marka występuje już w nazwie."""
    b_tokens = set(_extract_signature_cached(brand)[0])
    if not b_tokens:
        return False
    t_tokens = set(_extract_signature_cached(title)[0])
    return b_tokens <= t_tokens


def _qualify_with_concentration(title: str, concentration: str) -> str:
    """Dopisuje wyodrębnioną koncentrację do tytułu, jeśli tytuł nie zawiera jeszcze jawnego tokenu koncentracji."""
    clean_t = title.strip()
    clean_c = (concentration or "").strip()
    if not clean_t or not clean_c:
        return clean_t
    if _extract_signature_cached(clean_t)[1]:
        return clean_t
    return f"{clean_t} {clean_c}"


def candidate_names_for_perfume(perfume: Perfume) -> list[str]:
    """Zbiera bezpieczne (kwalifikowane marką i koncentracją) warianty nazwy perfuma."""
    brand = (perfume.brand or "").strip()
    name = (perfume.name or "").strip()
    official = (perfume.official_name or "").strip()
    conc = (perfume.concentration or "").strip()

    names: list[str] = []
    if name:
        q_name = _qualify_with_concentration(name, conc)
        if brand and not _brand_present_in_title(brand, q_name):
            names.append(f"{brand} {q_name}".strip())
        else:
            names.append(q_name)
    if official:
        q_off = _qualify_with_concentration(official, conc)
        if brand and not _brand_present_in_title(brand, q_off):
            names.append(f"{brand} {q_off}".strip())
        else:
            names.append(q_off)

    seen: set[str] = set()
    out: list[str] = []
    for n in names:
        k = strip_diacritics(n).casefold()
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out


def _signature_index_keys(tokens: tuple[str, ...]) -> set[str]:
    """Buduje lekkie klucze prefiksowe/sufiksowe/3-gramowe gwarantujące 100% czułości pre-filtra fuzzy."""
    keys: set[str] = set()
    for tok in tokens:
        if len(tok) <= 2:
            keys.add(f"t:{tok}")
        else:
            keys.add(f"p:{tok[:2]}")
            keys.add(f"s:{tok[-2:]}")
            if len(tok) >= 3:
                for i in range(len(tok) - 2):
                    keys.add(f"g:{tok[i : i + 3]}")
    joined = "".join(tokens)
    if len(joined) >= 6:
        keys.add(f"jp:{joined[:3]}")
        keys.add(f"js:{joined[-3:]}")
    elif len(joined) >= 2:
        keys.add(f"j:{joined}")
    return keys


class PerfumeMatchIndex:
    """Wstępnie zindeksowana kolekcja do szybkiego wyszukiwania duplikatów (O(1) dokładne + pre-filtr fuzzy)."""

    _PREFILTER_THRESHOLD = 25

    def __init__(self, perfumes: Iterable[Perfume] = ()) -> None:
        self._exact_map: dict[
            frozenset[str], list[tuple[int | None, str, tuple[tuple[str, ...], str, frozenset[str]]]]
        ] = {}
        self._items: list[tuple[int | None, str, list[tuple[tuple[str, ...], str, frozenset[str]]]]] = []
        self._bucket_map: dict[str, list[int]] = {}
        for p in perfumes:
            self.add(p.display_title, candidate_names_for_perfume(p), perfume_id=p.id)

    def add(
        self,
        display: str,
        variants: Iterable[str] | None = None,
        *,
        perfume_id: int | None = None,
    ) -> None:
        """Przyrostowo dodaje element do indeksu (wykorzystywane m.in. przy deduplikacji wewnętrznej i imporcie)."""
        var_list = list(variants) if variants is not None else [display]
        sigs: list[tuple[tuple[str, ...], str, frozenset[str]]] = []
        seen_sigs: set[tuple[tuple[str, ...], str, frozenset[str]]] = set()
        bucket_keys: set[str] = set()
        for variant in var_list:
            sig = _extract_signature_cached(variant)
            if not sig[0] or sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            sigs.append(sig)
            self._exact_map.setdefault(frozenset(sig[0]), []).append((perfume_id, display, sig))
            bucket_keys.update(_signature_index_keys(sig[0]))
        if sigs:
            item_idx = len(self._items)
            self._items.append((perfume_id, display, sigs))
            for key in bucket_keys:
                self._bucket_map.setdefault(key, []).append(item_idx)

    def find_match_with_id(self, name: str, *, mode: str = "smart") -> tuple[int | None, str, float, str] | None:
        query_sig = _extract_signature_cached(name)
        if not query_sig[0]:
            return None

        # Szybka ścieżka O(1) dla dokładnych dopasowań tokenów
        exact_hits = self._exact_map.get(frozenset(query_sig[0]))
        if exact_hits:
            for pid, display, ref_sig in exact_hits:
                is_dup, sim, reason = _compare_signatures(query_sig, ref_sig, mode=mode)
                if is_dup:
                    return pid, display, sim, reason

        if mode == "strict":
            return None

        # Ścieżka fuzzy: dla większych indeksów ograniczamy kandydatów przez odwrócony indeks prefiksów/3-gramów
        if len(self._items) > self._PREFILTER_THRESHOLD:
            cand_indices: set[int] = set()
            for key in _signature_index_keys(query_sig[0]):
                if bucket := self._bucket_map.get(key):
                    cand_indices.update(bucket)
            iter_items = (self._items[i] for i in sorted(cand_indices))
        else:
            iter_items = iter(self._items)

        best_hit: tuple[int | None, str, float, str] | None = None
        for pid, display, sigs in iter_items:
            for ref_sig in sigs:
                is_dup, sim, reason = _compare_signatures(query_sig, ref_sig, mode=mode)
                if is_dup and (best_hit is None or sim > best_hit[2]):
                    best_hit = (pid, display, sim, reason)
                    if sim >= 1.0:
                        return best_hit
        return best_hit

    def find_all_matching_ids(self, name: str, *, mode: str = "smart") -> set[int]:
        """Zwraca zbiór wszystkich dopasowanych `perfume_id` w indeksie (używane m.in. w CollectionSimilarityIndex)."""
        query_sig = _extract_signature_cached(name)
        if not query_sig[0]:
            return set()
        found: set[int] = set()
        exact_hits = self._exact_map.get(frozenset(query_sig[0]))
        if exact_hits:
            for pid, _display, ref_sig in exact_hits:
                if pid is not None and pid not in found:
                    is_dup, _sim, _reason = _compare_signatures(query_sig, ref_sig, mode=mode)
                    if is_dup:
                        found.add(pid)
        if mode == "strict":
            return found

        if len(self._items) > self._PREFILTER_THRESHOLD:
            cand_indices: set[int] = set()
            for key in _signature_index_keys(query_sig[0]):
                if bucket := self._bucket_map.get(key):
                    cand_indices.update(bucket)
            iter_items = (self._items[i] for i in sorted(cand_indices))
        else:
            iter_items = iter(self._items)

        for pid, _display, sigs in iter_items:
            if pid is None or pid in found:
                continue
            for ref_sig in sigs:
                is_dup, _sim, _reason = _compare_signatures(query_sig, ref_sig, mode=mode)
                if is_dup:
                    found.add(pid)
                    break
        return found

    def find_match(self, name: str, *, mode: str = "smart") -> tuple[str, float, str] | None:
        hit = self.find_match_with_id(name, mode=mode)
        if hit is None:
            return None
        _pid, display, sim, reason = hit
        return display, sim, reason


def deduplicate_store_list(
    raw_store_text: str,
    owned_perfumes: Iterable[Perfume],
    *,
    wishlist_perfumes: Iterable[Perfume] = (),
    target_shop_perfumes: Iterable[Perfume] = (),
    remove_wishlist_duplicates: bool = True,
    remove_internal_duplicates: bool = True,
    mode: str = "smart",
    owned_index: PerfumeMatchIndex | None = None,
    wishlist_index: PerfumeMatchIndex | None = None,
    target_shop_index: PerfumeMatchIndex | None = None,
) -> DeduplicationReport:
    """Oczyszcza wklejoną listę ze sklepu / listę życzeń i usuwa duplikaty z posiadaną kolekcją."""
    entries = parse_perfume_list(raw_store_text)
    report = DeduplicationReport(total_input=len(entries))

    owned_idx = owned_index if owned_index is not None else PerfumeMatchIndex(owned_perfumes)
    wishlist_idx = (
        (wishlist_index if wishlist_index is not None else PerfumeMatchIndex(wishlist_perfumes))
        if remove_wishlist_duplicates
        else None
    )
    shop_idx: PerfumeMatchIndex | None = target_shop_index
    if shop_idx is None:
        shop_items = list(target_shop_perfumes)
        if shop_items:
            shop_idx = PerfumeMatchIndex(shop_items)
    internal_index = PerfumeMatchIndex()

    kept_entries: list[CleanedPerfumeEntry] = []

    for entry in entries:
        matched: DuplicateMatch | None = None
        lookup_name = _qualify_with_concentration(entry.clean_name, entry.extracted_concentration)

        # 1. Sprawdź przeciwko MOJEJ KOLEKCJI
        hit = owned_idx.find_match(lookup_name, mode=mode)
        if hit is not None:
            display_name, sim, reason = hit
            matched = DuplicateMatch(
                entry=entry,
                matched_against=display_name,
                match_source="collection",
                similarity=sim,
                reason=f"Już w kolekcji ({reason})",
            )

        # 2. Sprawdź przeciwko istniejącej LIŚCIE ŻYCZEŃ
        if matched is None and wishlist_idx is not None:
            hit_w = wishlist_idx.find_match(lookup_name, mode=mode)
            if hit_w is not None:
                display_name, sim, reason = hit_w
                matched = DuplicateMatch(
                    entry=entry,
                    matched_against=display_name,
                    match_source="wishlist",
                    similarity=sim,
                    reason=f"Już na liście życzeń ({reason})",
                )

        # 3. Sprawdź przeciwko już istniejącym pozycjom w docelowym SKLEPIE (tryb dopisywania)
        if matched is None and shop_idx is not None:
            hit_s = shop_idx.find_match(lookup_name, mode=mode)
            if hit_s is not None:
                display_name, sim, reason = hit_s
                matched = DuplicateMatch(
                    entry=entry,
                    matched_against=display_name,
                    match_source="internal",
                    similarity=sim,
                    reason=f"Już w wybranym sklepie ({reason})",
                )

        # 4. Sprawdź duplikaty WEWNĄTRZ wklejonej listy (przyrostowy indeks O(1) exact + fuzzy z numerem linii)
        if matched is None and remove_internal_duplicates:
            hit_int = internal_index.find_match_with_id(lookup_name, mode=mode)
            if hit_int is not None:
                prev_line_no, prev_name, sim, reason = hit_int
                matched = DuplicateMatch(
                    entry=entry,
                    matched_against=prev_name,
                    match_source="internal",
                    similarity=sim,
                    reason=f"Powtórzenie na wklejonej liście ({reason})",
                    matched_line_no=int(prev_line_no or 0),
                )

        if matched is not None:
            report.removed.append(matched)
        else:
            kept_entries.append(entry)
            if remove_internal_duplicates:
                internal_index.add(entry.clean_name, [lookup_name], perfume_id=entry.source_line_no or None)

    report.kept = kept_entries
    return report
