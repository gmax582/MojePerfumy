"""Profesjonalny silnik rankingu perfum (Globalny Bayesowski Bradley-Terry MAP z pełnym hesjanem Laplace'a) oraz sprawiedliwy generator czwórek i par."""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from src.models import Perfume, parse_note_timestamp
from src.scent_vectors import build_accord_vector, cosine_similarity, vector_norm

# Stałe modelu Globalnego Bayesowskiego Bradley-Terry (MAP + aproksymacja Laplace'a)
DEFAULT_MU = 25.0
DEFAULT_SIGMA = 25.0 / 3.0  # ~8.3333
DEFAULT_BETA = 6.5  # skala logistyczna pojedynków parowych
MIN_SIGMA = 1.2
DISPLAY_BASE = 1500.0
DISPLAY_SCALE = 40.0
_MAX_DENSE_COMPONENT = 150

VALID_SESSION_STATUSES = ("active", "completed")
VALID_GROUP_SIZES = (2, 3, 4)
VALID_STRATEGIES = ("optimal", "top_clash", "calibrate_new", "inconsistency", "manual")

SPOT_PRESETS: dict[str, tuple[str, ...]] = {
    "skin": ("Lewy nadgarstek", "Prawy nadgarstek", "Lewy łokieć", "Prawy łokieć"),
    "blotter": ("Blotter #1", "Blotter #2", "Blotter #3", "Blotter #4"),
}


@dataclass(frozen=True)
class SuggestionWeights:
    """Jawne, nazwane wagi heurystyk generatora czwórek / trójek / par (Active Learning)."""

    tau: float = 6.0
    active_penalty: float = 25.0
    cooldown_penalty: float = 14.0
    recency_decay: float = 3.0
    repeat_pair_penalty: float = 6.5
    avoid_penalty: float = 3.5
    bridge_bonus: float = 5.5
    vibe_bonus: float = 3.0
    optimal_sigma_weight: float = 0.8
    optimal_closeness_weight: float = 4.2


DEFAULT_SUGGESTION_WEIGHTS = SuggestionWeights()


@dataclass
class RankingSessionItem:
    """Pojedynczy perfum biorący udział w sesji testowej (czwórce, trójce lub parze)."""

    perfume_id: int
    slot_index: int = 0
    spot_label: str = ""
    rank_place: int | None = None  # 1..group_size (None dla testu w toku; dopuszczalne remisy)
    note: str = ""
    selection_reason: str = ""  # krótki powód dobrania przez generator (tylko w pamięci UI)


@dataclass
class RankingSession:
    """Jedna sesja porównawcza 2–4 zapachów (test w toku lub zakończony)."""

    id: int | None = None
    profile_id: int = 1
    status: str = "active"  # 'active' | 'completed'
    group_size: int = 4
    mode: str = "optimal"
    filter_label: str = ""
    notes: str = ""
    items: list[RankingSessionItem] = field(default_factory=list)
    created_at: str = ""
    completed_at: str = ""


@dataclass
class PerfumeRatingStats:
    """Wyliczone statystyki i pozycja rankingowa pojedynczego perfuma."""

    perfume_id: int
    mu: float = DEFAULT_MU
    sigma: float = DEFAULT_SIGMA
    conservative_rating: float = DEFAULT_MU - 2.0 * DEFAULT_SIGMA
    display_score: int = int(DISPLAY_BASE)
    confidence_pct: int = 0
    sessions_count: int = 0
    wins_1st: int = 0
    podiums_top2: int = 0
    pairwise_wins: float = 0.0
    pairwise_total: int = 0
    winrate_pct: float = 0.0
    sos_score: int = 0  # Strength of Schedule: średni rating przeciwników (0 = brak testów)
    last_delta: int = 0
    inconsistency_flag: bool = False
    suggested_tier: str = ""
    rank_index: int = 0  # 1-based w posortowanym rankingu


@dataclass
class RankingOverview:
    """Podsumowanie stanu kalibracji rankingu dla całej analizowanej puli."""

    total_perfumes: int = 0
    tested_perfumes: int = 0
    completed_sessions: int = 0
    total_pairwise_comparisons: int = 0
    avg_confidence_pct: int = 0
    estimated_remaining_quads: int = 0
    inconsistent_ids: set[int] = field(default_factory=set)
    min_sessions: int = 0
    max_sessions: int = 0
    connected_components: int = 0


def default_spot_labels(group_size: int, preset: str = "skin") -> list[str]:
    """Zwraca etykiety stref aplikacji dla wybranego rozmiaru grupy (2, 3 lub 4)."""
    labels = SPOT_PRESETS.get(preset, SPOT_PRESETS["skin"])
    n = max(2, min(4, int(group_size)))
    return list(labels[:n])


def _score_from_mu(mu: float) -> int:
    return round(DISPLAY_BASE + (mu - DEFAULT_MU) * DISPLAY_SCALE)


def _confidence_from_sigma(sigma: float, sessions_count: int) -> int:
    if sessions_count <= 0:
        return 0
    # Bayesowska redukcja wariancji: 1 - (sigma^2 - min^2) / (default^2 - min^2)
    min_var = MIN_SIGMA * MIN_SIGMA
    max_var = DEFAULT_SIGMA * DEFAULT_SIGMA
    span = max(1e-6, max_var - min_var)
    var_ratio = max(0.0, min(1.0, (sigma * sigma - min_var) / span))
    pct = round(100.0 * (1.0 - var_ratio))
    return max(5, min(100, int(pct)))


def _session_sort_key(sess: RankingSession) -> tuple[int, datetime | None, str, int]:
    """Chronologiczny klucz sortowania odporny na mieszane strefy czasowe ISO."""
    raw_ts = (sess.completed_at or sess.created_at or "").strip()
    dt = parse_note_timestamp(raw_ts)
    if dt is not None:
        return (0, dt, raw_ts, int(sess.id or 0))
    return (1, None, raw_ts, int(sess.id or 0))


def _extract_session_participants(sess: RankingSession, valid_set: set[int]) -> list[tuple[int, int]]:
    """Wyciąga unikalne pary (perfume_id, rank_place) z jednej zakończonej sesji (pierwsze wystąpienie ID)."""
    unique_parts: list[tuple[int, int]] = []
    seen: set[int] = set()
    for it in sess.items:
        pid = int(it.perfume_id)
        if pid in valid_set and pid not in seen and it.rank_place is not None and it.rank_place >= 1:
            seen.add(pid)
            unique_parts.append((pid, int(it.rank_place)))
    return unique_parts


def _cholesky_factor(matrix: list[list[float]]) -> list[list[float]] | None:
    """Rozkład Cholesky'ego H = L * L^T dla macierzy symetrycznej dodatnio określonej (SPD)."""
    n = len(matrix)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        row_i = matrix[i]
        l_i = lower[i]
        for j in range(i):
            l_j = lower[j]
            s = row_i[j]
            for k in range(j):
                s -= l_i[k] * l_j[k]
            l_i[j] = s / l_j[j]
        diag = row_i[i]
        for k in range(i):
            diag -= l_i[k] * l_i[k]
        if diag <= 1e-15:
            return None
        l_i[i] = math.sqrt(diag)
    return lower


def _cholesky_solve(lower: list[list[float]], rhs: list[float]) -> list[float]:
    """Rozwiązuje (L * L^T) * x = rhs metodą podstawiania w przód i wstecz."""
    n = len(lower)
    y = [0.0] * n
    for i in range(n):
        l_i = lower[i]
        s = rhs[i]
        for k in range(i):
            s -= l_i[k] * y[k]
        y[i] = s / l_i[i]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = y[i]
        for k in range(i + 1, n):
            s -= lower[k][i] * x[k]
        x[i] = s / lower[i][i]
    return x


def _cholesky_inverse_diagonal(lower: list[list[float]]) -> list[float]:
    """Wylicza dokładną przekątną (H^-1)_kk = ||L^-1 e_k||_2^2 (wariancje brzegowe Laplace'a)."""
    n = len(lower)
    diag_inv = [0.0] * n
    for k in range(n):
        col = [0.0] * n
        col[k] = 1.0 / lower[k][k]
        acc = col[k] * col[k]
        for i in range(k + 1, n):
            l_i = lower[i]
            s = 0.0
            for j in range(k, i):
                s -= l_i[j] * col[j]
            val = s / l_i[i]
            col[i] = val
            acc += val * val
        diag_inv[k] = acc
    return diag_inv


def _group_active_components(
    active_ids: Sequence[int],
    adj_pairs: dict[int, list[tuple[int, float, float]]],
) -> list[list[int]]:
    """Dzieli aktywne węzły grafu pojedynków na składowe spójne do niezależnego rozwiązywania Newtona-Cholesky'ego."""
    visited: set[int] = set()
    components: list[list[int]] = []
    for start in active_ids:
        if start in visited:
            continue
        comp: list[int] = []
        stack = [start]
        visited.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for opp, _sw, _swy in adj_pairs[node]:
                if opp not in visited:
                    visited.add(opp)
                    stack.append(opp)
        comp.sort()
        components.append(comp)
    return components


def _solve_component_newton(
    comp_ids: list[int],
    adj_pairs: dict[int, list[tuple[int, float, float]]],
    mu_map: dict[int, float],
    sigma_map: dict[int, float],
    *,
    prior_prec: float,
    inv_beta: float,
    inv_beta_sq: float,
    max_iter: int,
    tol: float,
    compute_sigma: bool = True,
) -> None:
    """Pełny Newton-Raphson z rozkładem Cholesky'ego dla pojedynczej składowej spójnej (z dokładną wariancją brzegową)."""
    m = len(comp_ids)
    idx_of = {pid: idx for idx, pid in enumerate(comp_ids)}
    local_edges: list[list[tuple[int, float, float]]] = [
        [(idx_of[opp], sw, swy) for opp, sw, swy in adj_pairs[pid]] for pid in comp_ids
    ]
    mu_vec = [mu_map[pid] for pid in comp_ids]

    def _log_posterior(vec: list[float]) -> float:
        total = -0.5 * prior_prec * sum((v - DEFAULT_MU) ** 2 for v in vec)
        for i in range(m):
            vi = vec[i]
            for j, sw, swy in local_edges[i]:
                if j <= i:
                    continue
                z = max(-35.0, min(35.0, (vi - vec[j]) * inv_beta))
                # log(sigmoid(z)) = -log1p(exp(-z)) stabilne numerycznie
                log_p = -math.log1p(math.exp(-z)) if z >= 0.0 else z - math.log1p(math.exp(z))
                log_q = log_p - z
                total += swy * log_p + (sw - swy) * log_q
        return total

    def _build_grad_hess(vec: list[float]) -> tuple[list[float], list[list[float]]]:
        grad = [-(vec[i] - DEFAULT_MU) * prior_prec for i in range(m)]
        hess = [[0.0] * m for _ in range(m)]
        for i in range(m):
            hess[i][i] = prior_prec
            vi = vec[i]
            for j, sw, swy in local_edges[i]:
                z = max(-35.0, min(35.0, (vi - vec[j]) * inv_beta))
                p_ij = 1.0 / (1.0 + math.exp(-z))
                grad[i] += inv_beta * (swy - sw * p_ij)
                c_ij = inv_beta_sq * sw * p_ij * (1.0 - p_ij)
                hess[i][i] += c_ij
                hess[i][j] -= c_ij
        return grad, hess

    cur_lp = _log_posterior(mu_vec)
    newton_iters = max(20, min(max_iter, 30))
    for _ in range(newton_iters):
        grad, hess = _build_grad_hess(mu_vec)
        lower = _cholesky_factor(hess)
        if lower is None:
            break
        step = _cholesky_solve(lower, grad)
        max_step = max((abs(s) for s in step), default=0.0)
        if max_step < tol:
            break
        # Backtracking line search gwarantuje ścisły wzrost ściśle wklęsłego log-posteriora
        alpha = 1.0
        for _ls in range(10):
            cand = [mu_vec[i] + alpha * step[i] for i in range(m)]
            cand_lp = _log_posterior(cand)
            if cand_lp >= cur_lp - 1e-12:
                mu_vec = cand
                cur_lp = cand_lp
                break
            alpha *= 0.5
        else:
            break
        if alpha * max_step < tol:
            break

    if not compute_sigma:
        for i, pid in enumerate(comp_ids):
            mu_map[pid] = mu_vec[i]
        return

    # Końcowa faktoryzacja w punkcie MAP -> dokładne marginalne sigma_i = sqrt((H^-1)_ii)
    _grad_final, hess_final = _build_grad_hess(mu_vec)
    lower_final = _cholesky_factor(hess_final)
    if lower_final is not None:
        diag_vars = _cholesky_inverse_diagonal(lower_final)
        for i, pid in enumerate(comp_ids):
            mu_map[pid] = mu_vec[i]
            sigma_map[pid] = max(MIN_SIGMA, math.sqrt(max(1e-12, diag_vars[i])))
    else:
        for i, pid in enumerate(comp_ids):
            mu_map[pid] = mu_vec[i]
            sigma_map[pid] = max(MIN_SIGMA, 1.0 / math.sqrt(max(prior_prec, hess_final[i][i])))


def _solve_bayesian_bradley_terry(
    valid_ids: Sequence[int],
    session_participants: Sequence[list[tuple[int, int]]],
    *,
    max_iter: int = 45,
    tol: float = 1e-6,
    initial_mu: dict[int, float] | None = None,
    compute_sigma: bool = True,
    target_ids: set[int] | None = None,
) -> tuple[dict[int, float], dict[int, float]]:
    """Wyznacza globalne maksimum a posteriori (MAP) oraz dokładną niepewność Laplace'a modelu Bradley-Terry.

    Dla składowych spójnych <= 150 węzłów stosuje pełny Newton-Raphson z rozkładem Cholesky'ego
    (zbieżność kwadratowa w ~6-8 iteracjach i dokładna wariancja brzegowa (H^-1)_ii zamiast zaniżonej diagonalnej).
    """
    mu_map: dict[int, float] = {pid: DEFAULT_MU for pid in valid_ids}
    sigma_map: dict[int, float] = {pid: DEFAULT_SIGMA for pid in valid_ids}
    if not session_participants:
        return mu_map, sigma_map

    pair_agg: dict[tuple[int, int], list[float]] = {}
    adj_pairs: dict[int, list[tuple[int, float, float]]] = {pid: [] for pid in valid_ids}
    active_ids: set[int] = set()

    for participants in session_participants:
        k = len(participants)
        if k < 2:
            continue
        w = 2.0 / float(k)
        for i in range(k):
            pid_a, r_a = participants[i]
            active_ids.add(pid_a)
            for j in range(i + 1, k):
                pid_b, r_b = participants[j]
                active_ids.add(pid_b)
                if pid_a < pid_b:
                    key = (pid_a, pid_b)
                    y = 1.0 if r_a < r_b else (0.0 if r_a > r_b else 0.5)
                else:
                    key = (pid_b, pid_a)
                    y = 1.0 if r_b < r_a else (0.0 if r_b > r_a else 0.5)
                slot = pair_agg.get(key)
                if slot is None:
                    pair_agg[key] = [w, w * y]
                else:
                    slot[0] += w
                    slot[1] += w * y

    if not pair_agg:
        return mu_map, sigma_map

    # Warm-start nakładamy wyłącznie dla węzłów aktywnych w tych sesjach (debiutanci zachowują DEFAULT_MU)
    if initial_mu is not None:
        for pid in active_ids:
            if pid in initial_mu:
                mu_map[pid] = initial_mu[pid]

    for (a, b), (sum_w, sum_wy) in pair_agg.items():
        adj_pairs[a].append((b, sum_w, sum_wy))
        adj_pairs[b].append((a, sum_w, sum_w - sum_wy))

    prior_prec = 1.0 / (DEFAULT_SIGMA * DEFAULT_SIGMA)
    inv_beta = 1.0 / DEFAULT_BETA
    inv_beta_sq = inv_beta * inv_beta

    components = _group_active_components(sorted(active_ids), adj_pairs)
    for comp_ids in components:
        if target_ids is not None and not any(pid in target_ids for pid in comp_ids):
            continue
        if len(comp_ids) <= _MAX_DENSE_COMPONENT:
            _solve_component_newton(
                comp_ids,
                adj_pairs,
                mu_map,
                sigma_map,
                prior_prec=prior_prec,
                inv_beta=inv_beta,
                inv_beta_sq=inv_beta_sq,
                max_iter=max_iter,
                tol=tol,
                compute_sigma=compute_sigma,
            )
        else:
            # Fallback Gauss-Seidel dla skrajnie dużych spójnych grafów (>150 perfum) z tłumieniem kroku
            for _ in range(max(max_iter, 200)):
                max_step = 0.0
                for pid in comp_ids:
                    mu_i = mu_map[pid]
                    grad = -(mu_i - DEFAULT_MU) * prior_prec
                    hess = prior_prec
                    for opp, sum_w, sum_wy in adj_pairs[pid]:
                        z = max(-35.0, min(35.0, (mu_i - mu_map[opp]) * inv_beta))
                        p_ij = 1.0 / (1.0 + math.exp(-z))
                        grad += inv_beta * (sum_wy - sum_w * p_ij)
                        hess += inv_beta_sq * sum_w * p_ij * (1.0 - p_ij)
                    raw_step = grad / max(prior_prec, hess)
                    step = max(-12.0, min(12.0, raw_step))
                    mu_map[pid] = mu_i + step
                    if abs(step) > max_step:
                        max_step = abs(step)
                if max_step < tol:
                    break
            if compute_sigma:
                for pid in comp_ids:
                    mu_i = mu_map[pid]
                    hess = prior_prec
                    for opp, sum_w, _ in adj_pairs[pid]:
                        z = max(-35.0, min(35.0, (mu_i - mu_map[opp]) * inv_beta))
                        p_ij = 1.0 / (1.0 + math.exp(-z))
                        hess += inv_beta_sq * sum_w * p_ij * (1.0 - p_ij)
                    sigma_map[pid] = max(MIN_SIGMA, 1.0 / math.sqrt(max(prior_prec, hess)))

    return mu_map, sigma_map


def _compute_connected_components(
    node_ids: Sequence[int],
    sessions: Sequence[RankingSession],
) -> dict[int, int]:
    """Wyznacza ID komponentów spójności (Union-Find) na podstawie wszystkich par w sesjach."""
    parent: dict[int, int] = {int(pid): int(pid) for pid in node_ids}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for sess in sessions:
        if sess.status not in VALID_SESSION_STATUSES:
            continue
        pids = [
            int(it.perfume_id)
            for it in sess.items
            if int(it.perfume_id) in parent
            and (sess.status != "completed" or (it.rank_place is not None and int(it.rank_place) >= 1))
        ]
        if len(pids) >= 2:
            first = pids[0]
            for other in pids[1:]:
                _union(first, other)

    return {pid: _find(pid) for pid in parent}


def _detect_inconsistent_cycles(pair_net: dict[tuple[int, int], float]) -> set[int]:
    """Wykrywa 3-elementowe cykle preferencji A > B > C > A przecięciem zbiorów sąsiedztwa (każdy cykl 1×)."""
    adj: dict[int, set[int]] = {}
    rev_adj: dict[int, set[int]] = {}
    for (a, b), net in pair_net.items():
        if net > 0.0:
            adj.setdefault(a, set()).add(b)
            rev_adj.setdefault(b, set()).add(a)
        elif net < 0.0:
            adj.setdefault(b, set()).add(a)
            rev_adj.setdefault(a, set()).add(b)

    inconsistent: set[int] = set()
    for a, out_a in adj.items():
        in_a = rev_adj.get(a)
        if not in_a:
            continue
        for b in out_a:
            if b <= a:
                continue
            out_b = adj.get(b)
            if not out_b:
                continue
            # Szukamy c > a takiego że a -> b -> c -> a (kanoniczne minimum = a)
            common = out_b & in_a
            for c in common:
                if c > a and c != b:
                    inconsistent.add(a)
                    inconsistent.add(b)
                    inconsistent.add(c)
    return inconsistent


def _tier_for_quantile(frac: float) -> str:
    if frac < 0.15:
        return "S"
    if frac < 0.40:
        return "A"
    if frac < 0.70:
        return "B"
    if frac < 0.90:
        return "C"
    return "D"


def _assign_suggested_tiers(ranked: list[PerfumeRatingStats]) -> None:
    """Przydziela sugerowane tiery S/A/B/C/D z obsługą remisów oraz pełnego zakresu S..D od n >= 5."""
    tested = [st for st in ranked if st.sessions_count > 0]
    n = len(tested)
    if n == 0:
        return

    # Grupuj dokładne remisy (conservative_rating, mu), aby identyczne wyniki dostawały identyczny Tier
    groups: list[list[PerfumeRatingStats]] = []
    for st in tested:
        key = (round(st.conservative_rating, 4), round(st.mu, 4))
        if groups and (round(groups[-1][0].conservative_rating, 4), round(groups[-1][0].mu, 4)) == key:
            groups[-1].append(st)
        else:
            groups.append([st])

    cursor = 0
    for grp in groups:
        if n < 5:
            tier = ("S", "A", "B", "C")[min(cursor, 3)]
        else:
            # Kwantyl środka grupy (midpoint): dla n = 5..9 ostatni element ma (n-0.5)/n >= 0.90 -> Tier D dostępny!
            mid_idx = cursor + (len(grp) - 1) * 0.5
            tier = _tier_for_quantile((mid_idx + 0.5) / n)
        for st in grp:
            st.suggested_tier = tier
        cursor += len(grp)


def compute_rankings(
    perfumes: Sequence[Perfume],
    sessions: Sequence[RankingSession],
    *,
    compute_last_delta: bool = True,
) -> tuple[list[PerfumeRatingStats], RankingOverview]:
    """Przelicza pełny Globalny Bayesowski Ranking Bradley-Terry (MAP) od zera na podstawie historii sesji."""
    valid_ids = list(dict.fromkeys(int(p.id) for p in perfumes if p.id is not None))
    valid_set = set(valid_ids)
    rank_pos_by_id: dict[int, int] = {}
    for p in perfumes:
        if p.id is not None and int(p.id) not in rank_pos_by_id:
            rank_pos_by_id[int(p.id)] = p.rank_position

    sessions_cnt: Counter[int] = Counter()
    wins_1st: Counter[int] = Counter()
    podiums_top2: Counter[int] = Counter()
    pw_wins: dict[int, float] = {pid: 0.0 for pid in valid_ids}
    pw_total: Counter[int] = Counter()
    opponents_by_id: dict[int, list[int]] = {pid: [] for pid in valid_ids}
    pair_net: dict[tuple[int, int], float] = {}

    completed = [s for s in sessions if s.status == "completed"]
    completed.sort(key=_session_sort_key)

    session_participants: list[list[tuple[int, int]]] = []
    valid_completed_sessions: list[RankingSession] = []
    total_pairwise = 0

    for sess in completed:
        participants = _extract_session_participants(sess, valid_set)
        if len(participants) < 2:
            continue
        session_participants.append(participants)
        valid_completed_sessions.append(sess)

        min_rank = min(r for _, r in participants)
        max_rank = max(r for _, r in participants)
        has_decisive_order = min_rank < max_rank

        for pid, r_i in participants:
            sessions_cnt[pid] += 1
            if has_decisive_order:
                if r_i == min_rank:
                    wins_1st[pid] += 1
                better_count = sum(1 for _, r_other in participants if r_other < r_i)
                if (len(participants) >= 3 and better_count < 2 and r_i < max_rank) or (
                    len(participants) == 2 and r_i == min_rank
                ):
                    podiums_top2[pid] += 1

        # Rozbij sesję na pary (dla Winrate %, SoS i wykrywania cykli)
        for idx_a in range(len(participants)):
            pid_a, r_a = participants[idx_a]
            for idx_b in range(idx_a + 1, len(participants)):
                pid_b, r_b = participants[idx_b]
                total_pairwise += 1
                pw_total[pid_a] += 1
                pw_total[pid_b] += 1
                opponents_by_id[pid_a].append(pid_b)
                opponents_by_id[pid_b].append(pid_a)
                key = (pid_a, pid_b) if pid_a < pid_b else (pid_b, pid_a)
                sign = 1.0 if pid_a < pid_b else -1.0
                if r_a < r_b:
                    pw_wins[pid_a] += 1.0
                    pair_net[key] = pair_net.get(key, 0.0) + sign
                elif r_b < r_a:
                    pw_wins[pid_b] += 1.0
                    pair_net[key] = pair_net.get(key, 0.0) - sign
                else:
                    pw_wins[pid_a] += 0.5
                    pw_wins[pid_b] += 0.5

    mu_map, sigma_map = _solve_bayesian_bradley_terry(valid_ids, session_participants)

    # Wyznacz last_delta z warm-startem z mu_map (bez zbędnego Cholesky'ego i bez nieruszonych składowych)
    last_delta: dict[int, int] = {pid: 0 for pid in valid_ids}
    if compute_last_delta and session_participants:
        last_pids = {pid for pid, _ in session_participants[-1]}
        prev_mu, _ = _solve_bayesian_bradley_terry(
            valid_ids,
            session_participants[:-1],
            initial_mu=mu_map,
            compute_sigma=False,
            target_ids=last_pids,
        )
        for pid in last_pids:
            last_delta[pid] = _score_from_mu(mu_map[pid]) - _score_from_mu(prev_mu[pid])

    inconsistent_ids = _detect_inconsistent_cycles(pair_net)

    stats_list: list[PerfumeRatingStats] = []
    for pid in valid_ids:
        mu = mu_map[pid]
        sigma = sigma_map[pid]
        sc = sessions_cnt[pid]
        tot_pw = pw_total[pid]
        wr = (pw_wins[pid] / tot_pw * 100.0) if tot_pw > 0 else 0.0
        opps = opponents_by_id[pid]
        sos = round(sum(_score_from_mu(mu_map[opp]) for opp in opps) / len(opps)) if opps else 0
        stats_list.append(
            PerfumeRatingStats(
                perfume_id=pid,
                mu=mu,
                sigma=sigma,
                conservative_rating=mu - 2.0 * sigma,
                display_score=_score_from_mu(mu),
                confidence_pct=_confidence_from_sigma(sigma, sc),
                sessions_count=sc,
                wins_1st=wins_1st[pid],
                podiums_top2=podiums_top2[pid],
                pairwise_wins=pw_wins[pid],
                pairwise_total=tot_pw,
                winrate_pct=round(wr, 1),
                sos_score=sos,
                last_delta=last_delta[pid],
                inconsistency_flag=(pid in inconsistent_ids),
            )
        )

    # Sortowanie: najpierw przetestowane wg konserwatywnego wyniku (mu - 2*sigma), potem mu, potem pozycja w Kolekcji
    stats_list.sort(
        key=lambda st: (
            st.sessions_count == 0,
            -round(st.conservative_rating, 4),
            -round(st.mu, 4),
            -st.winrate_pct,
            rank_pos_by_id.get(st.perfume_id, 10**9),
            st.perfume_id,
        )
    )
    for rank_i, st in enumerate(stats_list, start=1):
        st.rank_index = rank_i

    _assign_suggested_tiers(stats_list)

    tested_ids = [st.perfume_id for st in stats_list if st.sessions_count > 0]
    tested_count = len(tested_ids)
    avg_conf = round(sum(st.confidence_pct for st in stats_list) / len(stats_list)) if stats_list else 0
    rem_quads = estimate_remaining_quads(stats_list)
    min_sess = min((st.sessions_count for st in stats_list), default=0)
    max_sess = max((st.sessions_count for st in stats_list), default=0)
    if tested_ids:
        comps = _compute_connected_components(tested_ids, valid_completed_sessions)
        num_comps = len(set(comps.values()))
    else:
        num_comps = 0

    overview = RankingOverview(
        total_perfumes=len(stats_list),
        tested_perfumes=tested_count,
        completed_sessions=len(session_participants),
        total_pairwise_comparisons=total_pairwise,
        avg_confidence_pct=int(avg_conf),
        estimated_remaining_quads=rem_quads,
        inconsistent_ids=inconsistent_ids,
        min_sessions=min_sess,
        max_sessions=max_sess,
        connected_components=num_comps,
    )
    return stats_list, overview


def estimate_remaining_quads(stats: Sequence[PerfumeRatingStats], target_sessions_per_item: int = 4) -> int:
    """Szacuje dolne ograniczenie liczby rund potrzebnych do kalibracji całej puli (uwzględniając max_deficit)."""
    if len(stats) < 2:
        return 0
    deficits = [max(0, target_sessions_per_item - st.sessions_count) for st in stats]
    needed_slots = sum(deficits)
    if needed_slots <= 0:
        return 0
    max_deficit = max(deficits)
    group_sz = min(4, len(stats))
    return max(math.ceil(needed_slots / group_sz), max_deficit)


# ------------------------------------------------------------------
# Inteligentny generator czwórek / trójek / par (Active Learning)
# ------------------------------------------------------------------
def _build_pair_history(sessions: Sequence[RankingSession]) -> Counter[tuple[int, int]]:
    """Zlicza ile razy dana para perfum spotkała się już w zakończonych lub aktywnych sesjach."""
    counts: Counter[tuple[int, int]] = Counter()
    for sess in sessions:
        if sess.status not in VALID_SESSION_STATUSES:
            continue
        if sess.status == "completed":
            pids = list(dict.fromkeys(int(it.perfume_id) for it in sess.items if it.rank_place is not None and int(it.rank_place) >= 1))
        else:
            pids = list(dict.fromkeys(int(it.perfume_id) for it in sess.items))
        for i in range(len(pids)):
            for j in range(i + 1, len(pids)):
                a, b = pids[i], pids[j]
                key = (a, b) if a < b else (b, a)
                counts[key] += 1
    return counts


def _build_exposure_and_recency(
    pool_ids: Sequence[int],
    sessions: Sequence[RankingSession],
) -> tuple[Counter[int], set[int], dict[int, int | None]]:
    """Wylicza łączną ekspozycję, zbiór aktywnych i dystans od ostatniego testu — również dla sesji między-pulowych."""
    pool_set = set(pool_ids)
    eff_counts: Counter[int] = Counter()
    active_pids: set[int] = set()
    completed_ordered: list[RankingSession] = []

    for sess in sessions:
        if sess.status not in VALID_SESSION_STATUSES:
            continue
        all_pids = {
            int(it.perfume_id)
            for it in sess.items
            if sess.status != "completed" or (it.rank_place is not None and int(it.rank_place) >= 1)
        }
        if len(all_pids) < 2:
            continue
        # Waliduj całkowity rozmiar sesji PRZED przecięciem z filtrowaną pulą — chroni perfumy w aktywnym teście!
        pool_pids = all_pids & pool_set
        if not pool_pids:
            continue
        for pid in pool_pids:
            eff_counts[pid] += 1
        if sess.status == "active":
            active_pids.update(pool_pids)
        elif sess.status == "completed":
            completed_ordered.append(sess)

    completed_ordered.sort(key=_session_sort_key)
    sessions_since_last: dict[int, int | None] = {pid: None for pid in pool_ids}
    for dist, sess in enumerate(reversed(completed_ordered), start=1):
        for it in sess.items:
            if it.rank_place is None or int(it.rank_place) < 1:
                continue
            pid = int(it.perfume_id)
            if pid in pool_set and sessions_since_last.get(pid) is None:
                sessions_since_last[pid] = dist
    for pid in active_pids:
        sessions_since_last[pid] = 0

    return eff_counts, active_pids, sessions_since_last


def _resolve_cooldown(pool_size: int, target_n: int, cooldown_sessions: int | None) -> int:
    """Wyznacza bezpieczne okno odpoczynku (cooldown) w sesjach, nie blokując mostkowania grup."""
    if cooldown_sessions is not None:
        return max(0, int(cooldown_sessions))
    if pool_size >= target_n * 4:
        return 2
    if pool_size >= target_n * 3:
        return 1
    return 0


def _recency_penalty(
    pid: int,
    active_pids: set[int],
    sessions_since_last: dict[int, int | None],
    eff_cooldown: int,
    weights: SuggestionWeights,
) -> float:
    if pid in active_pids:
        return weights.active_penalty
    dist = sessions_since_last.get(pid)
    if dist is None:
        return 0.0
    if dist <= eff_cooldown:
        return weights.cooldown_penalty / float(dist)
    return weights.recency_decay / float(dist)


def _pick_seed_candidate(
    seed_pool: list[int],
    *,
    strategy: str,
    target_n: int,
    stats_by_id: dict[int, PerfumeRatingStats],
    eff_counts: Counter[int],
    min_eff_global: int,
    max_eff_global: int,
    active_pids: set[int],
    sessions_since_last: dict[int, int | None],
    eff_cooldown: int,
    avoid_set: set[int],
    weights: SuggestionWeights,
    rng_obj: random.Random,
) -> tuple[int, str]:
    """Wybiera pierwsze ziarno nowej grupy testowej wraz z czytelnym powodem wyboru."""

    def _st(pid: int) -> PerfumeRatingStats:
        return stats_by_id.get(pid, PerfumeRatingStats(perfume_id=pid))

    def _rec(pid: int) -> float:
        return _recency_penalty(pid, active_pids, sessions_since_last, eff_cooldown, weights)

    if strategy == "top_clash":
        tested_pool = [pid for pid in seed_pool if _st(pid).sessions_count > 0]
        source = tested_pool if len(tested_pool) >= min(2, target_n) else seed_pool
        ranked_rem = sorted(source, key=lambda pid: (-_st(pid).mu, -_st(pid).sigma))
        top_slice = ranked_rem[: max(target_n * 2, min(10, len(ranked_rem)))]
        seed_pid = max(
            top_slice,
            key=lambda pid: (
                _st(pid).sigma
                - _rec(pid)
                - (3.0 if pid in avoid_set else 0.0)
                + rng_obj.uniform(0.0, 0.45)
            ),
        )
        reason = "🔥 Czołówka rankingu" if _st(seed_pid).sessions_count > 0 else "🆕 Nietestowany"
        return seed_pid, reason

    if strategy == "calibrate_new":
        seed_pid = max(
            seed_pool,
            key=lambda pid: (
                -eff_counts[pid],
                _st(pid).sigma - _rec(pid) - (2.5 if pid in avoid_set else 0.0),
                rng_obj.uniform(0.0, 0.35),
            ),
        )
        reason = "🆕 Nietestowany" if eff_counts[seed_pid] == 0 else f"📉 Mało testów ({eff_counts[seed_pid]})"
        return seed_pid, reason

    if strategy == "inconsistency":
        incons = [pid for pid in seed_pool if _st(pid).inconsistency_flag]
        if incons:
            seed_pid = max(
                incons,
                key=lambda pid: -_rec(pid) - (2.5 if pid in avoid_set else 0.0) + rng_obj.uniform(0.0, 0.5),
            )
            return seed_pid, "⚠️ Dogrywka cyklu"
        seed_pid = max(
            seed_pool,
            key=lambda pid: _st(pid).sigma - _rec(pid) - (2.5 if pid in avoid_set else 0.0) + rng_obj.uniform(0.0, 0.35),
        )
        return seed_pid, ("🆕 Nietestowany" if eff_counts[seed_pid] == 0 else "⚖️ Do kalibracji")

    # optimal: najniższa ekspozycja (już przefiltrowana), najwyższa niepewność i najdłuższy odpoczynek
    seed_pid = max(
        seed_pool,
        key=lambda pid: (
            _st(pid).sigma
            - _rec(pid)
            - (weights.avoid_penalty if pid in avoid_set else 0.0)
            + rng_obj.uniform(0.0, 0.55)
        ),
    )
    if eff_counts[seed_pid] == 0:
        return seed_pid, "🆕 Nietestowany"
    if eff_counts[seed_pid] == min_eff_global and min_eff_global < max_eff_global:
        return seed_pid, f"📉 Nadrabia testy ({eff_counts[seed_pid]})"
    return seed_pid, "🎯 Wysoka niepewność"


def suggest_test_group(
    candidates: Sequence[Perfume],
    stats_by_id: dict[int, PerfumeRatingStats],
    sessions: Sequence[RankingSession],
    *,
    group_size: int = 4,
    strategy: str = "optimal",
    pinned_ids: Iterable[int] = (),
    excluded_ids: Iterable[int] = (),
    avoid_ids: Iterable[int] = (),
    cooldown_sessions: int | None = None,
    match_vibe: bool = False,
    spot_preset: str = "skin",
    rng: random.Random | None = None,
    weights: SuggestionWeights = DEFAULT_SUGGESTION_WEIGHTS,
    _precomputed_accords: tuple[dict[int, dict[str, float]], dict[int, float]] | None = None,
) -> list[RankingSessionItem]:
    """Dobiera sprawiedliwy i maksymalnie informacyjny zestaw 2–4 zapachów do kolejnego testu."""
    rng_obj = rng or random.Random()
    excluded_set = {int(x) for x in excluded_ids}
    avoid_set = {int(x) for x in avoid_ids}
    by_id = {int(p.id): p for p in candidates if p.id is not None and int(p.id) not in excluded_set}
    target_n = min(max(2, min(4, int(group_size))), len(by_id))
    if target_n < 2:
        return []

    pool_ids = list(by_id.keys())
    pair_hist = _build_pair_history(sessions)
    eff_counts, active_pids, sessions_since_last = _build_exposure_and_recency(pool_ids, sessions)
    # Licz składowe spójne na pełnym grafie sesji (żeby mostki spoza filtra nie wyglądały jak rozłączne grafy)
    graph_nodes = set(pool_ids)
    for sess in sessions:
        if sess.status in VALID_SESSION_STATUSES:
            for it in sess.items:
                graph_nodes.add(int(it.perfume_id))
    full_comp_map = _compute_connected_components(sorted(graph_nodes), sessions)
    comp_map = {pid: full_comp_map[pid] for pid in pool_ids}
    tested_comps = {comp_map[pid] for pid in pool_ids if eff_counts[pid] > 0}
    has_multiple_components = len(tested_comps) > 1

    if match_vibe:
        if _precomputed_accords is not None:
            accord_vecs, accord_norms = _precomputed_accords
        else:
            accord_vecs = {pid: build_accord_vector(p, max_accords=8, default_pct=50.0) for pid, p in by_id.items()}
            accord_norms = {pid: vector_norm(vec) for pid, vec in accord_vecs.items()}
    else:
        accord_vecs, accord_norms = {}, {}

    eff_cooldown = _resolve_cooldown(len(pool_ids), target_n, cooldown_sessions)
    last_session_pids = {pid for pid, dist in sessions_since_last.items() if dist == 1}
    min_eff_global = min(eff_counts[pid] for pid in pool_ids)
    max_eff_global = max(eff_counts[pid] for pid in pool_ids)

    def _st(pid: int) -> PerfumeRatingStats:
        return stats_by_id.get(pid, PerfumeRatingStats(perfume_id=pid))

    def _is_cooled(pid: int) -> bool:
        if pid in active_pids:
            return False
        dist = sessions_since_last.get(pid)
        return dist is None or dist > eff_cooldown

    def _filter_eligible(rem: list[int], slots_needed: int, *, enforce_fair_tier: bool) -> list[int]:
        non_active = [pid for pid in rem if pid not in active_pids]
        base_pool = non_active if len(non_active) >= slots_needed else rem
        if enforce_fair_tier:
            cooled_base = [pid for pid in base_pool if _is_cooled(pid)]
            tier_source = cooled_base if len(cooled_base) >= slots_needed else base_pool
            min_tier = min(eff_counts[pid] for pid in tier_source)
            lowest_tier = [pid for pid in tier_source if eff_counts[pid] == min_tier]
            return lowest_tier if lowest_tier else tier_source
        cooled = [pid for pid in base_pool if _is_cooled(pid)]
        return cooled if len(cooled) >= slots_needed else base_pool

    chosen: list[int] = []
    reasons: dict[int, str] = {}
    for pid in pinned_ids:
        ipid = int(pid)
        if ipid in by_id and ipid not in chosen and len(chosen) < target_n:
            chosen.append(ipid)
            reasons[ipid] = "📌 Przypięty"

    remaining = [pid for pid in pool_ids if pid not in chosen]

    # 1. Wybierz ziarno (pierwszy element), jeśli żaden nie był przypięty
    if not chosen and remaining:
        seed_pool = _filter_eligible(remaining, target_n, enforce_fair_tier=(strategy == "optimal"))
        seed_pid, seed_reason = _pick_seed_candidate(
            seed_pool,
            strategy=strategy,
            target_n=target_n,
            stats_by_id=stats_by_id,
            eff_counts=eff_counts,
            min_eff_global=min_eff_global,
            max_eff_global=max_eff_global,
            active_pids=active_pids,
            sessions_since_last=sessions_since_last,
            eff_cooldown=eff_cooldown,
            avoid_set=avoid_set,
            weights=weights,
            rng_obj=rng_obj,
        )
        chosen.append(seed_pid)
        reasons[seed_pid] = seed_reason
        remaining.remove(seed_pid)

    # 2. Dobieraj kolejne sloty zachłannie: sprawiedliwa ekspozycja + cooldown + mostkowanie wysp + Swiss
    while len(chosen) < target_n and remaining:
        slots_left = target_n - len(chosen)
        mean_mu = sum(_st(pid).mu for pid in chosen) / len(chosen)
        chosen_has_tested = any(eff_counts[c] > 0 for c in chosen)
        chosen_comps = {comp_map[c] for c in chosen if eff_counts[c] > 0}
        want_anchor = (
            len(chosen) == target_n - 1
            and any(_st(pid).sessions_count >= 2 and pid not in active_pids for pid in remaining)
            and (
                strategy == "calibrate_new"
                or (strategy == "optimal" and target_n >= 3 and all(eff_counts[c] == 0 for c in chosen))
            )
        )

        slot_pool = _filter_eligible(
            remaining,
            slots_left,
            enforce_fair_tier=(strategy == "optimal" and not want_anchor),
        )

        # W małych pulach (eff_cooldown == 0) ogranicz nakładanie się z ostatnią sesją do max 1 zapachu,
        # dopóki w puli istnieją inne kandydatury (chroni przed "3 te same z poprzedniego testu + 1 nowy").
        if (
            eff_cooldown == 0
            and last_session_pids
            and not want_anchor
            and sum(1 for c in chosen if c in last_session_pids) >= 1
        ):
            fresh_from_last = [pid for pid in slot_pool if pid not in last_session_pids]
            if fresh_from_last:
                slot_pool = fresh_from_last
            else:
                fresh_any = [pid for pid in remaining if pid not in last_session_pids and pid not in active_pids]
                if fresh_any:
                    slot_pool = fresh_any

        # Jeśli istnieją rozłączne wyspy, a twarda kolejka zamknęła pulę w jednej wyspie (`len(chosen_comps) == 1`),
        # dopuść przetestowanych kandydatów z innych wysp, zachowując cooldown (najpierw schłodzeni, potem dist > 1).
        if (
            strategy == "optimal"
            and has_multiple_components
            and len(chosen_comps) == 1
            and not want_anchor
            and len(chosen) >= target_n - 2
            and not any(eff_counts[pid] > 0 and comp_map[pid] not in chosen_comps for pid in slot_pool)
        ):
            bridge_cands = [
                pid
                for pid in remaining
                if eff_counts[pid] > 0 and comp_map[pid] not in chosen_comps and _is_cooled(pid)
            ]
            if not bridge_cands:
                bridge_cands = [
                    pid
                    for pid in remaining
                    if eff_counts[pid] > 0
                    and comp_map[pid] not in chosen_comps
                    and pid not in active_pids
                    and (sessions_since_last.get(pid) is None or (sessions_since_last.get(pid) or 0) > 1)
                ]
            if not bridge_cands:
                bridge_cands = [
                    pid
                    for pid in remaining
                    if eff_counts[pid] > 0 and comp_map[pid] not in chosen_comps and pid not in active_pids
                ]
            if bridge_cands:
                # Zachowaj sprawiedliwy priorytet najniższej ekspozycji wśród kandydatów z obcych wysp
                min_b_eff = min(eff_counts[pid] for pid in bridge_cands)
                slot_pool = [pid for pid in bridge_cands if eff_counts[pid] == min_b_eff]

        if want_anchor:
            anchors = [pid for pid in remaining if _st(pid).sessions_count >= 2 and _is_cooled(pid)]
            if not anchors:
                anchors = [pid for pid in remaining if _st(pid).sessions_count >= 2 and pid not in active_pids]
            if anchors:
                slot_pool = anchors
        elif strategy == "top_clash":
            tested_slot = [pid for pid in slot_pool if _st(pid).sessions_count > 0]
            if tested_slot:
                slot_pool = tested_slot

        def _candidate_score(
            pid: int,
            *,
            _mean_mu: float = mean_mu,
            _want_anchor: bool = want_anchor,
            _chosen_has_tested: bool = chosen_has_tested,
            _chosen_comps: set[int] = chosen_comps,
        ) -> float:
            st = _st(pid)
            rep_penalty = sum(pair_hist.get((min(pid, c), max(pid, c)), 0) for c in chosen)
            closeness = math.exp(-((st.mu - _mean_mu) ** 2) / (2.0 * weights.tau * weights.tau))
            rec_pen = _recency_penalty(pid, active_pids, sessions_since_last, eff_cooldown, weights)
            avoid_pen = weights.avoid_penalty if pid in avoid_set else 0.0
            can_bridge = (
                has_multiple_components
                and _chosen_has_tested
                and eff_counts[pid] > 0
                and comp_map[pid] not in _chosen_comps
            )
            bridge_bonus = weights.bridge_bonus if can_bridge else 0.0

            vibe_bonus = 0.0
            if match_vibe:
                p_vec = accord_vecs.get(pid, {})
                p_norm = accord_norms.get(pid, 0.0)
                sims = [
                    cosine_similarity(p_vec, accord_vecs.get(c, {}), norm_a=p_norm, norm_b=accord_norms.get(c, 0.0))
                    for c in chosen
                ]
                vibe_bonus = (sum(sims) / len(sims)) * weights.vibe_bonus if sims else 0.0

            if _want_anchor:
                base = (DEFAULT_SIGMA - st.sigma) * 1.0 + closeness * 4.0 + bridge_bonus * 0.5
            elif strategy == "top_clash":
                base = (st.mu / 10.0) * 1.4 + closeness * 5.0 + st.sigma * 0.35 + bridge_bonus * 0.6
            elif strategy == "calibrate_new":
                exp_bonus = max(0, max_eff_global - eff_counts[pid]) * 3.0
                base = st.sigma * 1.1 + exp_bonus + closeness * 1.5
            elif strategy == "inconsistency":
                base = (5.0 if st.inconsistency_flag else 0.0) + closeness * 3.5 + st.sigma * 0.5 + bridge_bonus * 0.5
            else:
                base = st.sigma * weights.optimal_sigma_weight + closeness * weights.optimal_closeness_weight + bridge_bonus

            return base + vibe_bonus - rep_penalty * weights.repeat_pair_penalty - rec_pen - avoid_pen + rng_obj.uniform(0.0, 0.35)

        best_pid = max(slot_pool, key=_candidate_score)
        if want_anchor:
            reasons[best_pid] = "🔗 Kotwica kalibracyjna"
        elif strategy == "inconsistency" and _st(best_pid).inconsistency_flag:
            reasons[best_pid] = "⚠️ Dogrywka cyklu"
        elif eff_counts[best_pid] == 0:
            reasons[best_pid] = "🆕 Nietestowany"
        elif has_multiple_components and chosen_has_tested and comp_map[best_pid] not in chosen_comps:
            reasons[best_pid] = "🌉 Łączy grupy"
        elif eff_counts[best_pid] == min_eff_global and min_eff_global < max_eff_global:
            reasons[best_pid] = f"📉 Nadrabia testy ({eff_counts[best_pid]})"
        elif strategy == "top_clash":
            reasons[best_pid] = "🔥 Czołówka rankingu" if _st(best_pid).sessions_count > 0 else "🆕 Nietestowany"
        else:
            reasons[best_pid] = "⚖️ Bliski rywal"

        chosen.append(best_pid)
        remaining.remove(best_pid)

    # Tasuj kolejność nieprzypiętych zapachów (minimalizuje efekt kolejności przy zachowaniu stałych stref A–D)
    pinned_cnt = sum(1 for pid in chosen if reasons.get(pid) == "📌 Przypięty")
    if len(chosen) - pinned_cnt >= 2:
        tail = chosen[pinned_cnt:]
        rng_obj.shuffle(tail)
        chosen[pinned_cnt:] = tail

    spots = default_spot_labels(len(chosen), preset=spot_preset)
    return [
        RankingSessionItem(
            perfume_id=pid,
            slot_index=idx,
            spot_label=spots[idx],
            selection_reason=reasons.get(pid, ""),
        )
        for idx, pid in enumerate(chosen)
    ]


def suggest_session_plan(
    candidates: Sequence[Perfume],
    stats_by_id: dict[int, PerfumeRatingStats],
    sessions: Sequence[RankingSession],
    *,
    num_sessions: int = 5,
    group_size: int = 4,
    strategy: str = "optimal",
    excluded_ids: Iterable[int] = (),
    cooldown_sessions: int | None = None,
    match_vibe: bool = False,
    spot_preset: str = "skin",
    rng: random.Random | None = None,
) -> list[list[RankingSessionItem]]:
    """Generuje serię kolejnych czwórek/par (np. plan na 5 dni testów) unikając powtarzania par i serii pod rząd."""
    rng_obj = rng or random.Random()
    simulated_sessions = list(sessions)
    simulated_stats = {
        pid: PerfumeRatingStats(
            perfume_id=st.perfume_id,
            mu=st.mu,
            sigma=st.sigma,
            sessions_count=st.sessions_count,
            inconsistency_flag=st.inconsistency_flag,
        )
        for pid, st in stats_by_id.items()
    }
    precomputed_accords: tuple[dict[int, dict[str, float]], dict[int, float]] | None = None
    if match_vibe:
        acc_vecs = {
            int(p.id): build_accord_vector(p, max_accords=8, default_pct=50.0)
            for p in candidates
            if p.id is not None
        }
        acc_norms = {pid: vector_norm(vec) for pid, vec in acc_vecs.items()}
        precomputed_accords = (acc_vecs, acc_norms)

    next_sim_id = max((s.id or 0 for s in simulated_sessions), default=0) + 1
    plan: list[list[RankingSessionItem]] = []
    for step_idx in range(max(1, min(20, int(num_sessions)))):
        items = suggest_test_group(
            candidates,
            simulated_stats,
            simulated_sessions,
            group_size=group_size,
            strategy=strategy,
            excluded_ids=excluded_ids,
            cooldown_sessions=cooldown_sessions,
            match_vibe=match_vibe,
            spot_preset=spot_preset,
            rng=rng_obj,
            _precomputed_accords=precomputed_accords,
        )
        if len(items) < 2:
            break
        plan.append(items)
        sim_items = [
            RankingSessionItem(
                perfume_id=it.perfume_id,
                slot_index=it.slot_index,
                spot_label=it.spot_label,
                rank_place=1,
            )
            for it in items
        ]
        simulated_sessions.append(
            RankingSession(
                id=next_sim_id + step_idx,
                status="completed",
                group_size=len(sim_items),
                items=sim_items,
                completed_at=f"9999-12-31T23:{step_idx:02d}:00",
            )
        )
        for it in items:
            cur = simulated_stats.get(it.perfume_id, PerfumeRatingStats(perfume_id=it.perfume_id))
            cur.sessions_count += 1
            cur.sigma = max(MIN_SIGMA, cur.sigma * 0.85)
            simulated_stats[it.perfume_id] = cur
    return plan


def format_ranking_report(
    perfumes_by_id: dict[int, Perfume],
    stats: Sequence[PerfumeRatingStats],
    overview: RankingOverview,
    *,
    profile_name: str = "",
) -> str:
    """Generuje czytelny raport Markdown z profesjonalnego rankingu do skopiowania lub zapisu."""
    header = f"# Profesjonalny Ranking Perfum — {profile_name}" if profile_name else "# Profesjonalny Ranking Perfum"
    lines = [
        header,
        "",
        f"- **Przetestowane zapachy:** {overview.tested_perfumes} / {overview.total_perfumes}",
        f"- **Rozegrane sesje (czwórki/pary):** {overview.completed_sessions} ({overview.total_pairwise_comparisons} pojedynków parami)",
        f"- **Średnia pewność rankingu:** {overview.avg_confidence_pct}%",
        "",
        "| # | Perfum | Rating (pkt) | Pewność | Testy | 🥇 1. m. | Winrate | Sugerowany Tier |",
        "|---:|---|---:|---:|---:|---:|---:|:---:|",
    ]
    for st in stats:
        p = perfumes_by_id.get(st.perfume_id)
        if p is None:
            continue
        title = " ".join(p.display_title.replace("\r", " ").replace("\n", " ").split()).replace("|", "\\|")
        score_txt = f"{st.display_score}" if st.sessions_count > 0 else "—"
        wr_txt = f"{st.winrate_pct:.0f}%" if st.pairwise_total > 0 else "—"
        tier_txt = st.suggested_tier or "—"
        lines.append(
            f"| {st.rank_index} | {title} | {score_txt} | {st.confidence_pct}% | "
            f"{st.sessions_count} | {st.wins_1st} | {wr_txt} | {tier_txt} |"
        )
    return "\n".join(lines) + "\n"


@dataclass
class HeadToHeadRecord:
    """Bilans bezpośrednich pojedynków wybranego perfuma z jednym rywalem."""

    opponent_id: int
    wins: int = 0
    losses: int = 0
    ties: int = 0

    @property
    def total(self) -> int:
        return self.wins + self.losses + self.ties

    @property
    def net(self) -> int:
        return self.wins - self.losses


def compute_head_to_head(
    perfume_id: int,
    sessions: Sequence[RankingSession],
) -> list[HeadToHeadRecord]:
    """Wylicza bilans bezpośrednich pojedynków (W / P / R) wskazanego perfuma ze wszystkimi rywalami."""
    target_id = int(perfume_id)
    records: dict[int, HeadToHeadRecord] = {}
    for sess in sessions:
        if sess.status != "completed":
            continue
        # Zachowaj spójność z _extract_session_participants: pierwsze wystąpienie danego perfume_id
        by_pid: dict[int, int] = {}
        for it in sess.items:
            if it.rank_place is not None and it.rank_place >= 1:
                by_pid.setdefault(int(it.perfume_id), int(it.rank_place))
        if target_id not in by_pid:
            continue
        my_place = by_pid[target_id]
        for opp_id, opp_place in by_pid.items():
            if opp_id == target_id:
                continue
            rec = records.setdefault(opp_id, HeadToHeadRecord(opponent_id=opp_id))
            if my_place < opp_place:
                rec.wins += 1
            elif my_place > opp_place:
                rec.losses += 1
            else:
                rec.ties += 1
    out = list(records.values())
    out.sort(key=lambda r: (-r.total, -r.net, r.opponent_id))
    return out
