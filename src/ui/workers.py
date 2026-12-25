"""Wątki robocze w tle do bezpiecznego (race-free) wzbogacania perfum i szukania kandydatów."""

from __future__ import annotations

import copy
import queue
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QThread, Signal

from src.enrichment import HostCircuitBreaker, PerfumeEnricher, classify_supported_url
from src.enrichment.http_client import _HostRateLimiter
from src.logging_config import get_logger
from src.models import Perfume

_log = get_logger("ui.workers")


def _snapshot_urls(perfume: Perfume) -> dict[str, str]:
    return {
        "fragrantica_url": perfume.fragrantica_url,
        "fragrantica_en_url": perfume.fragrantica_en_url,
        "parfumo_url": perfume.parfumo_url,
        "scento_url": perfume.scento_url,
        "perfumehub_url": perfume.perfumehub_url,
    }


@dataclass
class EnrichmentJob:
    perfume: Perfume
    profile_id: int = 1
    manual_url: str | None = None
    manual_parfumo_url: str | None = None
    manual_perfumehub_url: str | None = None
    force_search: bool = False
    perfumehub_only: bool = False
    only_source: str | None = None
    skip_existing_sources: bool = False
    generation: int = 0
    revision: int = 0
    initial_urls: dict[str, str] = field(default_factory=dict)
    cancel_event: threading.Event = field(default_factory=threading.Event)


class EnrichmentWorker(QThread):
    """Dedykowany wątek przetwarzający kolejkę wzbogacania na głębokich kopiach z deduplikacją, generacjami i anulowaniem."""

    job_started = Signal(int, str, int, int, int)  # perfume_id, name, done_count, total_count, generation
    job_progress = Signal(int, str, int)  # perfume_id, status_msg, generation
    job_finished = Signal(object, bool, str, object)  # Perfume copy, success, summary, meta dict
    batch_cancelled = Signal(list)  # list[int] anulowanych ID
    queue_idle = Signal()

    def __init__(
        self,
        images_dir: str,
        parent: QObject | None = None,
        *,
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._images_dir = images_dir
        self._catalog_cache = catalog_cache
        self._queue: queue.Queue[EnrichmentJob | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._gen_event = threading.Event()
        self._total_batch = 0
        self._done_batch = 0
        self._generation = 0
        self._pending_counts: Counter[int] = Counter()
        self._item_revision: dict[int, int] = {}
        self._active_id: int | None = None
        self._active_generation: int | None = None
        self._active_cancel_event: threading.Event | None = None
        self._lock = threading.Lock()
        self._enricher_lock = threading.Lock()
        self._enricher: PerfumeEnricher | None = None

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def is_busy(self) -> bool:
        """Zwraca True, gdy w bieżącej generacji trwa lub oczekuje jakiekolwiek zadanie."""
        with self._lock:
            return (
                (self._active_id is not None and self._active_generation == self._generation)
                or bool(self._pending_counts)
                or not self._queue.empty()
            )

    def active_circuit_blocks(self) -> dict[str, tuple[float, str]]:
        """Zwraca aktywne blokady Circuit Breakera z wątku roboczego do diagnostyki UI."""
        with self._enricher_lock:
            enr = self._enricher
        return enr.http.breaker.active_blocks() if enr is not None else {}

    def clear_circuit_blocks(self) -> int:
        """Ręcznie resetuje blokady Circuit Breakera (np. po odzyskaniu sieci lub zmianie VPN)."""
        with self._enricher_lock:
            enr = self._enricher
        return enr.http.breaker.clear() if enr is not None else 0

    def shared_http_controls(self) -> tuple[HostCircuitBreaker | None, _HostRateLimiter | None]:
        """Udostępnia współdzielony CircuitBreaker i limiter wątkom pomocniczym (np. CandidateSearchThread)."""
        with self._enricher_lock:
            enr = self._enricher
        if enr is None:
            return None, None
        return enr.http.breaker, enr.http.limiter

    def enqueue(
        self,
        perfume: Perfume,
        manual_url: str | None = None,
        *,
        manual_parfumo_url: str | None = None,
        manual_perfumehub_url: str | None = None,
        force_search: bool = False,
    ) -> bool:
        """Dodaje pojedynczy perfum do kolejki (pomija duplikat automatycznego zadania dla tego samego ID)."""
        pid = int(perfume.id) if perfume.id is not None else None
        is_manual = bool(manual_url or manual_parfumo_url or manual_perfumehub_url or force_search)
        perfume_copy = copy.deepcopy(perfume)
        urls_snap = _snapshot_urls(perfume)
        with self._lock:
            active_same = (
                pid is not None and pid == self._active_id and self._active_generation == self._generation
            )
            if pid is not None and not is_manual and (self._pending_counts[pid] > 0 or active_same):
                return False
            gen = self._generation
            if active_same and is_manual and self._active_cancel_event is not None:
                # Natychmiast przerwij wypierany aktywny job HTTP dla tego samego perfuma
                self._active_cancel_event.set()
            rev = 0
            if pid is not None:
                self._pending_counts[pid] += 1
                rev = self._item_revision.get(pid, 0) + 1
                self._item_revision[pid] = rev
            self._total_batch += 1
            job = EnrichmentJob(
                perfume=perfume_copy,
                profile_id=int(perfume.profile_id),
                manual_url=manual_url,
                manual_parfumo_url=manual_parfumo_url,
                manual_perfumehub_url=manual_perfumehub_url,
                force_search=force_search,
                generation=gen,
                revision=rev,
                initial_urls=urls_snap,
                cancel_event=threading.Event(),
            )
            # queue.put wewnątrz self._lock eliminuje wyścig z self._queue.empty() i przedwczesnym queue_idle
            self._queue.put(job)
        return True

    def enqueue_many(
        self,
        perfumes: list[Perfume],
        *,
        force_search: bool = False,
        perfumehub_only: bool = False,
        only_source: str | None = None,
        skip_existing_sources: bool = False,
    ) -> list[int]:
        """Dodaje wiele perfum do kolejki, pomijając ID już oczekujące lub przetwarzane. Zwraca dodane ID."""
        if not perfumes:
            return []
        prepared = [(copy.deepcopy(p), _snapshot_urls(p)) for p in perfumes]
        added_ids: list[int] = []
        with self._lock:
            gen = self._generation
            added_jobs = 0
            for p_copy, urls_snap in prepared:
                pid = int(p_copy.id) if p_copy.id is not None else None
                active_same = (
                    pid is not None and pid == self._active_id and self._active_generation == self._generation
                )
                if pid is not None and (self._pending_counts[pid] > 0 or active_same):
                    continue
                rev = 0
                if pid is not None:
                    self._pending_counts[pid] += 1
                    rev = self._item_revision.get(pid, 0) + 1
                    self._item_revision[pid] = rev
                    added_ids.append(pid)
                # Osobny cancel_event na każde zadanie — ręczne odświeżenie jednego elementu nie zatruwa całej paczki!
                self._queue.put(
                    EnrichmentJob(
                        perfume=p_copy,
                        profile_id=int(p_copy.profile_id),
                        force_search=force_search,
                        perfumehub_only=perfumehub_only,
                        only_source=only_source,
                        skip_existing_sources=skip_existing_sources,
                        generation=gen,
                        revision=rev,
                        initial_urls=urls_snap,
                        cancel_event=threading.Event(),
                    )
                )
                added_jobs += 1
            self._total_batch += added_jobs
        return added_ids

    def cancel_pending(self, *, emit_signals: bool = True) -> list[int]:
        """Anuluje oczekujące i aktywne zadania w bieżącej generacji oraz zwraca listę ich ID."""
        cancelled_ids: list[int] = []
        seen_ids: set[int] = set()

        def _add_cancelled(pid: int) -> None:
            if pid > 0 and pid not in seen_ids:
                seen_ids.add(pid)
                cancelled_ids.append(pid)

        with self._lock:
            self._generation += 1
            self._gen_event.set()
            self._gen_event = threading.Event()
            if self._active_cancel_event is not None:
                self._active_cancel_event.set()
                self._active_cancel_event = None
            if self._active_id is not None:
                _add_cancelled(self._active_id)
                self._active_id = None
                self._active_generation = None
            # Uwzględnij także ID wyjęte już z kolejki przez `run()`, które jeszcze nie zdążyły ustawić `_active_id`
            for pending_pid in list(self._pending_counts.keys()):
                _add_cancelled(int(pending_pid))
            while True:
                try:
                    job = self._queue.get_nowait()
                    if job is not None and job.perfume.id is not None:
                        _add_cancelled(int(job.perfume.id))
                    self._queue.task_done()
                except queue.Empty:
                    break
            self._pending_counts.clear()
            self._total_batch = 0
            self._done_batch = 0
        if emit_signals:
            if cancelled_ids:
                self.batch_cancelled.emit(cancelled_ids)
            self.queue_idle.emit()
        return cancelled_ids

    def stop(self) -> None:
        """Bezpiecznie zatrzymuje wątek, przerywając aktywne gniazda/streaming HTTP bez wyścigów Session.close()."""
        self._stop_event.set()
        self.cancel_pending(emit_signals=False)
        with self._enricher_lock:
            if self._enricher is not None:
                self._enricher.close()
        self._queue.put(None)

    def _is_job_still_current(self, job: EnrichmentJob, pid: int) -> bool:
        if self._stop_event.is_set() or job.cancel_event.is_set() or job.generation != self._generation:
            return False
        return pid == 0 or self._item_revision.get(pid, 0) == job.revision

    @staticmethod
    def _watched_rate_limit_hosts(job: EnrichmentJob) -> tuple[str, ...]:
        effective_only = "perfumehub" if job.perfumehub_only else (job.only_source or "").strip().lower()
        if effective_only == "perfumehub":
            return ("perfumehub.pl",)
        if effective_only == "parfumo":
            return ("parfumo",)
        if effective_only == "fragrantica":
            return ("fragrantica.pl", "fragrantica.com")
        hosts = ["fragrantica.pl", "fragrantica.com", "parfumo", "perfumehub.pl"]
        if job.skip_existing_sources:
            srcs = {s.casefold() for s in job.perfume.enrichment_sources}
            if any(s.startswith("fragrantica") for s in srcs):
                hosts = [h for h in hosts if not h.startswith("fragrantica")]
            if "parfumo" in srcs:
                hosts = [h for h in hosts if h != "parfumo"]
            if "perfumehub" in srcs:
                hosts = [h for h in hosts if h != "perfumehub.pl"]
        return tuple(hosts) or ("fragrantica.pl",)

    def _wait_for_rate_limit_cooldown(
        self,
        enricher: PerfumeEnricher,
        job: EnrichmentJob,
        pid: int,
        emit_progress: Callable[[str], None],
    ) -> tuple[bool, bool]:
        """Przy blokadzie HTTP 429 wstrzymuje kolejkę z odliczaniem.

        Zwraca `(kontynuowac, faktycznie_odczekano)`.
        """
        watched = self._watched_rate_limit_hosts(job)
        single_source = bool(job.only_source or job.perfumehub_only)
        # W trybie wieloźródłowym czekaj tylko gdy WSZYSTKIE źródła zadania są zablokowane 429 (max 60 s per próba)
        if not single_source and not all(enricher.http.breaker.remaining_seconds(h)[0] > 0 for h in watched):
            return True, False
        max_wait_sec = 600.0 if single_source else 60.0
        waited = 0.0
        any_released = False
        for host in watched:
            while waited < max_wait_sec:
                rem, _reason, code = enricher.http.breaker.remaining_seconds(host)
                if rem <= 0 or code != 429:
                    break
                with self._lock:
                    valid = self._is_job_still_current(job, pid)
                if not valid:
                    return False, False
                emit_progress(f"⏳ Limit zapytań {host} (HTTP 429) — czekam {int(rem) + 1}s...")
                step = min(1.0, rem + 0.05)
                if job.cancel_event.wait(step) or self._stop_event.is_set():
                    return False, False
                waited += step
            if enricher.http.breaker.remaining_seconds(host)[0] <= 0:
                any_released = True
        return True, (waited > 0 and any_released)

    def run(self) -> None:
        enricher = PerfumeEnricher(
            images_dir=self._images_dir,
            stop_event=self._stop_event,
            catalog_cache=self._catalog_cache,
        )
        with self._enricher_lock:
            self._enricher = enricher
        try:
            while not self._stop_event.is_set():
                job = self._queue.get()

                if job is None or self._stop_event.is_set():
                    self._queue.task_done()
                    break

                perfume = job.perfume
                pid = int(perfume.id or 0)

                with self._lock:
                    if pid and self._pending_counts[pid] > 0:
                        self._pending_counts[pid] -= 1
                        if self._pending_counts[pid] <= 0:
                            self._pending_counts.pop(pid, None)
                    if not self._is_job_still_current(job, pid):
                        if job.generation == self._generation and self._total_batch > self._done_batch:
                            self._total_batch -= 1
                        idle_after_drop = (
                            job.generation == self._generation
                            and not self._stop_event.is_set()
                            and self._active_id is None
                            and self._queue.empty()
                            and not self._pending_counts
                        )
                        if idle_after_drop:
                            self._total_batch = 0
                            self._done_batch = 0
                        self._queue.task_done()
                        emit_idle = idle_after_drop
                        dropped = True
                    else:
                        emit_idle = False
                        dropped = False
                        self._active_id = pid
                        self._active_generation = job.generation
                        self._active_cancel_event = job.cancel_event
                        done = self._done_batch
                        total = max(self._total_batch, done + 1)
                if emit_idle:
                    self.queue_idle.emit()
                    continue
                if dropped:
                    continue

                # Podłącz zdarzenie anulowania tej generacji bezpiecznie wątkowo (bez wyścigu z `close()`)
                enricher.http.set_cancel_event(job.cancel_event)
                self.job_started.emit(pid, perfume.display_title, done, total, job.generation)

                manual_source: str | None = None
                if job.manual_url:
                    manual_source, _ = classify_supported_url(job.manual_url)
                elif job.manual_parfumo_url:
                    manual_source = "parfumo"
                elif job.manual_perfumehub_url:
                    manual_source = "perfumehub"

                def _emit_progress(msg: str, _pid: int = pid, _job: EnrichmentJob = job) -> None:
                    with self._lock:
                        valid = self._is_job_still_current(_job, _pid)
                    if valid:
                        self.job_progress.emit(_pid, msg, _job.generation)

                try:
                    keep_going, _waited_pre = self._wait_for_rate_limit_cooldown(enricher, job, pid, _emit_progress)
                    if not keep_going:
                        continue

                    outcome = enricher.enrich_perfume(
                        perfume,
                        manual_url=job.manual_url,
                        manual_parfumo_url=job.manual_parfumo_url,
                        manual_perfumehub_url=job.manual_perfumehub_url,
                        force_search=job.force_search,
                        perfumehub_only=job.perfumehub_only,
                        only_source=job.only_source,
                        skip_existing_sources=job.skip_existing_sources,
                        progress_cb=_emit_progress,
                    )
                    # Jeśli TO zadanie właśnie wywołało HTTP 429 i faktycznie odczekaliśmy cooldown, ponów je raz
                    hit_429 = not outcome.success and any(
                        enricher.http.breaker.remaining_seconds(h)[2] == 429
                        for h in self._watched_rate_limit_hosts(job)
                    )
                    if hit_429:
                        keep_going, did_wait = self._wait_for_rate_limit_cooldown(enricher, job, pid, _emit_progress)
                        if keep_going and did_wait:
                            _emit_progress("🔄 Ponawiam po przerwie limitu zapytań...")
                            outcome = enricher.enrich_perfume(
                                perfume,
                                manual_url=job.manual_url,
                                manual_parfumo_url=job.manual_parfumo_url,
                                manual_perfumehub_url=job.manual_perfumehub_url,
                                force_search=job.force_search,
                                perfumehub_only=job.perfumehub_only,
                                only_source=job.only_source,
                                skip_existing_sources=job.skip_existing_sources,
                                progress_cb=_emit_progress,
                            )
                    if outcome.success and outcome.sources_used:
                        summary = f"Pobrano dane ({', '.join(outcome.sources_used)})"
                    elif outcome.warnings:
                        summary = outcome.warnings[0]
                    else:
                        summary = perfume.enrichment_error or "Brak wyników"
                    meta = {
                        "profile_id": job.profile_id,
                        "generation": job.generation,
                        "fetched_sources": set(outcome.fetched_sources),
                        "cleared_sources": set(outcome.cleared_sources),
                        "manual_source": manual_source,
                        "initial_urls": dict(job.initial_urls),
                    }
                    with self._lock:
                        still_valid = self._is_job_still_current(job, pid)
                    if still_valid:
                        self.job_finished.emit(perfume, outcome.success, summary, meta)
                except Exception as exc:  # noqa: BLE001 — granica wątku roboczego
                    if not self._stop_event.is_set() and not job.cancel_event.is_set():
                        _log.exception("Nieoczekiwany błąd wzbogacania dla id=%s (%s)", pid, perfume.display_title)
                    perfume.enrichment_status = "error"
                    perfume.enrichment_error = f"Błąd pobierania: {exc}"
                    with self._lock:
                        still_valid = self._is_job_still_current(job, pid)
                    if still_valid:
                        self.job_finished.emit(
                            perfume,
                            False,
                            perfume.enrichment_error,
                            {
                                "profile_id": job.profile_id,
                                "generation": job.generation,
                                "fetched_sources": set(),
                                "initial_urls": dict(job.initial_urls),
                            },
                        )
                finally:
                    enricher.http.set_cancel_event(None)
                    self._queue.task_done()
                    with self._lock:
                        was_superseded = not self._is_job_still_current(job, pid)
                        if self._active_id == pid and self._active_generation == job.generation:
                            self._active_id = None
                            self._active_generation = None
                            self._active_cancel_event = None
                        if job.generation == self._generation and not self._stop_event.is_set():
                            if was_superseded:
                                self._total_batch = max(self._done_batch, self._total_batch - 1)
                            else:
                                self._done_batch += 1
                            finished_all = self._queue.empty() and not self._pending_counts
                            if finished_all:
                                self._total_batch = 0
                                self._done_batch = 0
                        else:
                            finished_all = False
                    if finished_all and not self._stop_event.is_set():
                        self.queue_idle.emit()
        finally:
            with self._enricher_lock:
                self._enricher = None
            enricher.close()


class CandidateSearchThread(QThread):
    """Krótki wątek wyszukujący TOP kandydatów Fragrantica / Parfumo / PerfumeHub z bezpiecznym anulowaniem."""

    candidatesReady = Signal(list)  # list[CandidateLink]
    searchFailed = Signal(str)

    def __init__(
        self,
        query: str,
        parent: QObject | None = None,
        *,
        source: str = "fragrantica",
        brand_hint: str = "",
        parfumo_url: str = "",
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
        breaker: HostCircuitBreaker | None = None,
        limiter: _HostRateLimiter | None = None,
    ) -> None:
        super().__init__(parent)
        self._query = query
        self._source = source if source in ("fragrantica", "parfumo", "perfumehub") else "fragrantica"
        self._brand_hint = brand_hint
        self._parfumo_url = parfumo_url
        self._catalog_cache = catalog_cache
        self._breaker = breaker
        self._limiter = limiter
        self._cancelled = threading.Event()
        self._enricher_lock = threading.Lock()
        self._enricher: PerfumeEnricher | None = None

    def cancel(self) -> None:
        """Kooperatywnie anuluje wyszukiwanie i bezpiecznie sygnalizuje zamknięcie klienta HTTP."""
        self._cancelled.set()
        with self._enricher_lock:
            if self._enricher is not None:
                self._enricher.close()

    def run(self) -> None:
        enricher = PerfumeEnricher(
            timeout=8.0,
            stop_event=self._cancelled,
            catalog_cache=self._catalog_cache,
            breaker=self._breaker,
            limiter=self._limiter,
        )
        with self._enricher_lock:
            self._enricher = enricher
        try:
            if self._cancelled.is_set():
                return
            if self._source == "parfumo":
                results = enricher.search_parfumo_candidates(self._query)
            elif self._source == "perfumehub":
                results = enricher.search_perfumehub_candidates(self._query)
            else:
                results = enricher.search_fragrantica_candidates(
                    self._query,
                    brand_hint=self._brand_hint,
                    parfumo_url=self._parfumo_url,
                )
            if not self._cancelled.is_set():
                self.candidatesReady.emit(results[:8])
        except Exception as exc:  # noqa: BLE001 — granica wątku roboczego
            if not self._cancelled.is_set():
                _log.exception("Błąd wyszukiwania kandydatów (%s) dla %r", self._source, self._query)
                self.searchFailed.emit(str(exc))
        finally:
            with self._enricher_lock:
                self._enricher = None
            enricher.close()
