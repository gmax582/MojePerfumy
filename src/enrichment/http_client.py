"""Klient HTTP z walidacją SSRF (przekierowania + DNS), limitem rozmiaru, limiterem per-host i Circuit Breakerem."""

from __future__ import annotations

import contextlib
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError

from src import __version__
from src.logging_config import get_logger
from src.url_utils import (
    bottle_image_path,
    classify_supported_url,
    host_matches_domain,
    is_public_hostname,
    is_public_ip,
    is_safe_http_url,
    normalize_http_url,
    resolve_and_verify_public_host,
    safe_urlparse,
)

_log = get_logger("enrichment.http")
_CHARSET_RE = re.compile(r"charset\s*=\s*([^\s;,]+)", re.IGNORECASE)

DEFAULT_HEADERS = {
    "User-Agent": f"MojePerfumyApp/{__version__} (+https://localhost)",
    "Accept-Language": "pl-PL,pl;q=0.9,en-US;q=0.8,en;q=0.7",
}

SEARCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
}

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB limit dla miniaturek flakonów
MAX_RESPONSE_BYTES = 8 * 1024 * 1024  # 8 MB limit dla dokumentów HTML/JSON
MAX_REDIRECTS = 5
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_TRANSIENT_FAILURE_THRESHOLD = 2
_TRANSIENT_FAILURE_COOLDOWN_SEC = 45.0


def _safe_create_public_connection(
    address: tuple[str, int],
    timeout: float | None = None,
    source_address: tuple[str, int] | None = None,
    socket_options: list[tuple[int, int, int]] | None = None,
) -> socket.socket:
    """Rozwiązuje DNS raz, weryfikuje WSZYSTKIE adresy jako publiczne i łączy się bezpośrednio ze zweryfikowanym IP.

    Eliminuje okno TOCTOU DNS rebindingu między walidacją DNS a wywołaniem `socket.connect()`.
    """
    host, port = address
    clean_host = host.strip("[]") if isinstance(host, str) else str(host)
    if not is_public_hostname(clean_host):
        raise OSError(f"Zablokowano połączenie do niepublicznego hosta: {clean_host}")

    infos = socket.getaddrinfo(clean_host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"Brak rekordów DNS dla hosta: {clean_host}")

    # Weryfikacja WSZYSTKICH rekordów przed otwarciem jakiegokolwiek gniazda (ochrona przed dual-record rebinding)
    for _af, _socktype, _proto, _canon, sa in infos:
        if not sa:
            raise OSError(f"Nieprawidłowy rekord DNS dla hosta: {clean_host}")
        ip_str = str(sa[0]).split("%", 1)[0]
        if not is_public_ip(ip_str):
            raise OSError(f"Zablokowano połączenie do niepublicznego adresu IP ({ip_str}) dla {clean_host}")

    last_err: OSError | None = None
    for af, socktype, proto, _canon, sa in infos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(af, socktype, proto)
            if socket_options:
                for opt in socket_options:
                    sock.setsockopt(*opt)
            if timeout is not None:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.close()
    if last_err is not None:
        raise last_err
    raise OSError(f"Nie udało się nawiązać połączenia z {clean_host}:{port}")


class _SafeConnectMixin:
    """Mixin dla urllib3 HTTPConnection/HTTPSConnection wymuszający połączenie wyłącznie do zweryfikowanego IP."""

    def _new_conn(self) -> socket.socket:
        try:
            sock = _safe_create_public_connection(
                (self._dns_host, self.port),  # type: ignore[attr-defined]
                timeout=self.timeout,  # type: ignore[attr-defined]
                source_address=self.source_address,  # type: ignore[attr-defined]
                socket_options=self.socket_options,  # type: ignore[attr-defined]
            )
        except socket.gaierror as exc:
            raise NameResolutionError(self.host, self, exc) from exc  # type: ignore[attr-defined, arg-type]
        except TimeoutError as exc:
            raise ConnectTimeoutError(
                self,  # type: ignore[arg-type]
                f"Connection to {self.host} timed out. (connect timeout={self.timeout})",  # type: ignore[attr-defined]
            ) from exc
        except OSError as exc:
            raise NewConnectionError(self, f"Failed to establish a new connection: {exc}") from exc  # type: ignore[arg-type]
        sys.audit("http.client.connect", self, self.host, self.port)  # type: ignore[attr-defined]
        return sock


class _SafeHTTPConnection(_SafeConnectMixin, HTTPConnection):
    pass


class _SafeHTTPSConnection(_SafeConnectMixin, HTTPSConnection):
    pass


class _SafeHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _SafeHTTPConnection


class _SafeHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _SafeHTTPSConnection


class _SafePublicHTTPAdapter(HTTPAdapter):
    """Adapter requests wymuszający atomową walidację publicznego IP na połączeniach bezpośrednich (bez blokowania proxy)."""

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        if self.poolmanager is not None:
            self.poolmanager.pool_classes_by_scheme = {
                "http": _SafeHTTPConnectionPool,
                "https": _SafeHTTPSConnectionPool,
            }


def open_external_url(url: str) -> bool:
    """Bezpiecznie otwiera wyłącznie zweryfikowane publiczne linki http/https w przeglądarce."""
    if not is_safe_http_url(url):
        _log.warning("Zablokowano próbę otwarcia niebezpiecznego URL: %r", url)
        return False
    return bool(webbrowser.open(url.strip()))


def _is_valid_image_bytes(raw: bytes) -> bool:
    """Weryfikuje magic bytes najpopularniejszych formatów obrazów (JPEG, PNG, GIF, WebP)."""
    if len(raw) < 12:
        return False
    if raw.startswith(b"\xff\xd8\xff"):
        return True
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return True
    return raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"


@dataclass
class HttpResult:
    ok: bool
    status_code: int = 0
    text: str = ""
    content: bytes = b""
    content_type: str = ""
    blocked_reason: str = ""
    error: str = ""
    cancelled: bool = False


class _HostRateLimiter:
    """Ograniczanie częstotliwości zapytań z osobną blokadą per host i przerywalnym oczekiwaniem."""

    def __init__(self, min_interval_sec: float = 0.8, host_intervals: dict[str, float] | None = None) -> None:
        self._min_interval = min_interval_sec
        self._host_intervals = dict(host_intervals or {})
        self._fixed_hosts = frozenset(self._host_intervals)
        self._last_request: dict[str, float] = {}
        self._map_lock = threading.Lock()

    def wait(self, url: str, stop_event: threading.Event | None = None) -> bool:
        """Czeka na dostępność slotu dla znormalizowanej domeny (wspólny limit np. dla parfumo.com/.de/.net)."""
        if stop_event is not None and stop_event.is_set():
            return False
        raw_host = (safe_urlparse(url).hostname or "").lower()
        domain_key = HostCircuitBreaker._to_host(raw_host)
        with self._map_lock:
            now = time.monotonic()
            last = self._last_request.get(domain_key)
            interval = self._host_intervals.get(domain_key, self._min_interval)
            slot = max(now, last + interval) if last is not None else now
            self._last_request[domain_key] = slot
            if len(self._last_request) > 256:
                stale_hosts = sorted(
                    (h for h in self._last_request if h not in self._host_intervals and h != domain_key),
                    key=lambda h: self._last_request.get(h, 0.0),
                )
                for h in stale_hosts[:64]:
                    self._last_request.pop(h, None)

        delay = slot - now
        if delay > 0:
            if stop_event is not None:
                if stop_event.wait(delay):
                    with self._map_lock:
                        if self._last_request.get(domain_key) == slot:
                            if last is not None:
                                self._last_request[domain_key] = last
                            else:
                                self._last_request.pop(domain_key, None)
                    return False
            else:
                time.sleep(delay)
        return True

    def bump_interval(self, url_or_host: str, *, factor: float = 1.5, cap_sec: float = 20.0) -> float:
        """Adaptacyjnie wydłuża odstęp dla hosta po otrzymaniu HTTP 429."""
        raw_host = (safe_urlparse(url_or_host).hostname or url_or_host) if "://" in url_or_host else url_or_host
        domain_key = HostCircuitBreaker._to_host(raw_host)
        with self._map_lock:
            cur = self._host_intervals.get(domain_key, self._min_interval)
            if cur <= 0:
                return cur
            nxt = min(cap_sec, max(cur + 1.0, cur * factor))
            self._host_intervals[domain_key] = nxt
            if len(self._host_intervals) > 128:
                removable = [h for h in self._host_intervals if h not in self._fixed_hosts and h != domain_key]
                for h in removable[:32]:
                    self._host_intervals.pop(h, None)
            return nxt


class HostCircuitBreaker:
    """Czasowo wstrzymuje automatyczne zapytania do domen blokujących ruchem Cloudflare / HTTP 429."""

    def __init__(self, cooldown_sec: float = 900.0) -> None:
        self._cooldown = cooldown_sec
        self._tripped_until: dict[str, tuple[float, str, int]] = {}
        self._transient_failures: dict[str, int] = {}
        self._lock = threading.Lock()

    def is_open(self, url_or_host: str) -> tuple[bool, str]:
        is_open, reason, _code = self.status(url_or_host)
        return is_open, reason

    def status(self, url_or_host: str) -> tuple[bool, str, int]:
        rem, reason, status_code = self.remaining_seconds(url_or_host)
        return rem > 0, reason, status_code

    def remaining_seconds(self, url_or_host: str) -> tuple[float, str, int]:
        """Zwraca (pozostałe_sekundy, powód, status_code) lub (0.0, '', 0) gdy blokada wygasła."""
        host = self._to_host(url_or_host)
        with self._lock:
            info = self._tripped_until.get(host)
            if not info:
                return 0.0, "", 0
            until, reason, status_code = info
            rem = until - time.monotonic()
            if rem > 0:
                return rem, reason, status_code
            del self._tripped_until[host]
            return 0.0, "", 0

    def trip(
        self,
        url_or_host: str,
        reason: str,
        cooldown_sec: float | None = None,
        status_code: int = 403,
    ) -> None:
        host = self._to_host(url_or_host)
        duration = cooldown_sec if cooldown_sec is not None else self._cooldown
        with self._lock:
            self._tripped_until[host] = (time.monotonic() + duration, reason, status_code)
        _log.warning("CircuitBreaker otwarty dla hosta %s na %.0fs: %s", host, duration, reason)

    def record_success(self, url_or_host: str) -> None:
        """Resetuje otwarty CircuitBreaker i licznik błędów przejściowych dla domeny po HTTP 200."""
        host = self._to_host(url_or_host)
        with self._lock:
            self._tripped_until.pop(host, None)
            self._transient_failures.pop(host, None)

    def record_transient_failure(
        self,
        url_or_host: str,
        reason: str,
        *,
        status_code: int = 503,
        cooldown_sec: float = _TRANSIENT_FAILURE_COOLDOWN_SEC,
    ) -> bool:
        """Zlicza kolejne timeouty / błędy 5xx; po osiągnięciu progu otwiera krótki cooldown."""
        host = self._to_host(url_or_host)
        tripped = False
        with self._lock:
            count = self._transient_failures.get(host, 0) + 1
            if count >= _TRANSIENT_FAILURE_THRESHOLD:
                self._transient_failures[host] = 0
                self._tripped_until[host] = (time.monotonic() + cooldown_sec, reason, status_code)
                tripped = True
            else:
                self._transient_failures[host] = count
        if tripped:
            _log.warning(
                "CircuitBreaker (błędy przejściowe) otwarty dla %s na %.0fs: %s",
                host,
                cooldown_sec,
                reason,
            )
        return tripped

    def clear(self) -> int:
        """Ręcznie usuwa wszystkie aktywne blokady Circuit Breakera (zwraca liczbę usuniętych)."""
        with self._lock:
            cnt = len(self._tripped_until)
            self._tripped_until.clear()
            self._transient_failures.clear()
            return cnt

    def active_blocks(self) -> dict[str, tuple[float, str]]:
        """Zwraca aktywne blokady jako {domena: (pozostałe_sekundy, powód)} do diagnostyki."""
        now = time.monotonic()
        with self._lock:
            return {
                host: (max(0.0, until - now), reason)
                for host, (until, reason, _code) in self._tripped_until.items()
                if until > now
            }

    @staticmethod
    def _to_host(url_or_host: str) -> str:
        raw = (safe_urlparse(url_or_host).hostname or url_or_host) if "://" in url_or_host else url_or_host
        host = raw.strip().lower().rstrip(".")
        if host.startswith("www."):
            host = host[4:]
        if host in ("parfumo.com", "parfumo.net", "parfumo.de") or host.endswith(
            (".parfumo.com", ".parfumo.net", ".parfumo.de")
        ):
            return "parfumo"
        return host


def _detect_block_reason(status_code: int, url: str, headers: dict[str, str], snippet_text: str) -> str:
    if status_code == 429:
        return "HTTP 429 (limit zapytań)"
    host = (safe_urlparse(url or "").hostname or "").lower()
    if status_code == 202 and host_matches_domain(host, "duckduckgo.com"):
        return "DuckDuckGo HTTP 202 (limit zapytań)"
    if status_code == 403:
        server = (headers.get("server") or "").lower()
        snippet = snippet_text[:600].lower()
        if "cloudflare" in server or "just a moment" in snippet or "cf-mitigated" in headers:
            return "Cloudflare HTTP 403"
        return "HTTP 403 (dostęp zablokowany)"
    return ""


def _read_bounded_bytes(
    resp: requests.Response,
    max_bytes: int,
    *,
    stop_event: threading.Event | None = None,
) -> tuple[bytes, bool, bool]:
    """Odczytuje strumień odpowiedzi do limitu max_bytes z możliwością przerwania po każdym chunku.

    Zwraca (dane, czy_przekroczono_limit, czy_anulowano).
    """
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=16384):
        if stop_event is not None and stop_event.is_set():
            return b"", False, True
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            return b"", True, False
        chunks.append(chunk)
    return b"".join(chunks), False, False


def _content_length_exceeds(resp: requests.Response, max_bytes: int) -> bool:
    """Wstępnie odrzuca odpowiedzi z nagłówkiem Content-Length przekraczającym limit (przed pobraniem ciała)."""
    raw_len = (resp.headers.get("Content-Length") or "").strip()
    if not raw_len:
        return False
    try:
        return int(raw_len) > max_bytes
    except ValueError:
        return False


def _has_active_proxy(session: requests.Session, url: str) -> bool:
    """Sprawdza, czy żądanie dla danego URL przechodzi przez skonfigurowane proxy (sesji lub zmiennych środowiska)."""
    scheme = (safe_urlparse(url).scheme or "http").lower()
    sess_proxies = getattr(session, "proxies", None) or {}
    if sess_proxies.get(scheme) or sess_proxies.get("all"):
        return True
    if getattr(session, "trust_env", True):
        env_proxies = requests.utils.get_environ_proxies(url)
        if env_proxies.get(scheme) or env_proxies.get("all"):
            return True
    return False


def _extract_peer_ip(resp: requests.Response) -> str:
    """Próbuje odczytać rzeczywisty adres IP zdalnego gniazda (dodatkowa obrona przed DNS rebindingiem)."""
    raw = getattr(resp, "raw", None)
    conn = getattr(raw, "_connection", None)
    sock = getattr(conn, "sock", None)
    if sock is None or not hasattr(sock, "getpeername"):
        return ""
    try:
        peer = sock.getpeername()
        if isinstance(peer, tuple) and peer:
            return str(peer[0]).split("%", 1)[0]
    except OSError:
        return ""
    return ""


class HttpClient:
    """Współdzielony klient HTTP z ochroną SSRF na przekierowaniach/DNS, bezpiecznym zamykaniem i limitem rozmiaru."""

    def __init__(
        self,
        timeout: float = 12.0,
        min_interval_sec: float = 0.8,
        *,
        stop_event: threading.Event | None = None,
        verify_dns: bool = True,
        catalog_cache: OrderedDict[str, list[tuple[str, str]]] | None = None,
        breaker: HostCircuitBreaker | None = None,
        limiter: _HostRateLimiter | None = None,
    ) -> None:
        self._thread_local = threading.local()
        self._sessions: list[requests.Session] = []
        self._custom_session: requests.Session | None = None
        self.timeout = timeout
        # Limity per-host chroniące przed HTTP 429: Fragrantica maks. 1 zapytanie / 9.0 s (~6.5/min), Parfumo 1 / 10 s
        default_host_intervals = (
            {
                "fragrantica.pl": 9.0,
                "fragrantica.com": 9.0,
                "parfumo": 10.0,
            }
            if min_interval_sec > 0
            else {}
        )
        self.limiter = limiter or _HostRateLimiter(
            min_interval_sec=min_interval_sec,
            host_intervals=default_host_intervals,
        )
        self.breaker = breaker or HostCircuitBreaker(cooldown_sec=900.0)
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._cancel_event: threading.Event | None = None
        self._verify_dns = verify_dns
        self.catalog_cache = catalog_cache
        self._close_lock = threading.Lock()
        self._closed = False
        self._active_requests = 0
        self._session_closed = False
        # Utwórz sesję głównego wątku od razu (kompatybilność z monkeypatch client.session)
        _ = self.session

    def set_cancel_event(self, event: threading.Event | None) -> None:
        """Bezpiecznie wątkowo ustawia zdarzenie anulowania bieżącego zadania (bez podmiany `_stop_event`)."""
        with self._close_lock:
            self._cancel_event = event
            if self._closed and event is not None:
                event.set()

    def _active_stop_event(self) -> threading.Event:
        with self._close_lock:
            cancel_ev = self._cancel_event
            stop_ev = self._stop_event
        if cancel_ev is not None and not stop_ev.is_set():
            return cancel_ev
        return stop_ev

    @property
    def is_cancelled(self) -> bool:
        return self._is_cancelled()

    def _is_cancelled(self) -> bool:
        with self._close_lock:
            if self._closed or self._stop_event.is_set():
                return True
            return self._cancel_event is not None and self._cancel_event.is_set()

    @property
    def session(self) -> requests.Session:
        """Zwraca wątkowo-lokalną sesję `requests.Session` (bezpieczną przy równoległym enrichmencie)."""
        if self._custom_session is not None:
            return self._custom_session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(DEFAULT_HEADERS)
            if self._verify_dns:
                adapter = _SafePublicHTTPAdapter()
                sess.mount("http://", adapter)
                sess.mount("https://", adapter)
            self._thread_local.session = sess
            close_immediately = False
            with self._close_lock:
                if self._closed and self._session_closed:
                    close_immediately = True
                else:
                    self._sessions.append(sess)
            if close_immediately:
                with contextlib.suppress(Exception):
                    sess.close()
        return sess

    @session.setter
    def session(self, value: requests.Session) -> None:
        self._custom_session = value

    def _close_all_sessions(self) -> None:
        with self._close_lock:
            to_close = list(self._sessions)
            self._sessions.clear()
            if self._custom_session is not None:
                to_close.append(self._custom_session)
        for sess in to_close:
            with contextlib.suppress(Exception):
                sess.close()

    def close(self) -> None:
        """Bezpiecznie zamyka klienta z dowolnego wątku (nie wywołuje Session.close() w trakcie aktywnego żądania)."""
        should_close_now = False
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            if self._cancel_event is not None:
                self._cancel_event.set()
            if self._active_requests == 0 and not self._session_closed:
                self._session_closed = True
                should_close_now = True
        if should_close_now:
            self._close_all_sessions()

    def _begin_request(self) -> bool:
        with self._close_lock:
            if self._closed or self._stop_event.is_set():
                return False
            if self._cancel_event is not None and self._cancel_event.is_set():
                return False
            self._active_requests += 1
            return True

    def _end_request(self) -> None:
        should_close = False
        with self._close_lock:
            self._active_requests = max(0, self._active_requests - 1)
            if self._closed and self._active_requests == 0 and not self._session_closed:
                self._session_closed = True
                should_close = True
        if should_close:
            self._close_all_sessions()

    def _validate_target_url(self, url: str, *, has_proxy: bool = False) -> str:
        """Zwraca pusty napis jeśli URL jest bezpieczny, w przeciwnym razie komunikat błędu."""
        if not is_safe_http_url(url):
            return "Nieprawidłowy lub prywatny adres URL"
        if self._verify_dns and not has_proxy:
            parsed = safe_urlparse(url)
            try:
                port = parsed.port
            except ValueError:
                return "Nieprawidłowy adres URL lub numer portu"
            if not parsed.hostname or not resolve_and_verify_public_host(parsed.hostname, port):
                _log.warning("Zablokowano host niepubliczny / błąd DNS dla %s", url)
                return "Host rozwiązuje się na adres prywatny lub jest nieosiągalny"
        return ""

    def _get_following_safe_redirects(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        respect_breaker: bool = True,
    ) -> tuple[requests.Response | None, str, str, int]:
        """Wykonuje GET z allow_redirects=False, walidując składnię przed wait i DNS bezpośrednio przed połączeniem.

        Zwraca (response, error_msg, blocked_reason, blocked_status).
        """
        current_url = url.strip()
        hop_params = params
        req_timeout = (min(5.0, float(self.timeout)), float(self.timeout))
        deadline = time.monotonic() + max(float(self.timeout) * 2.5, 25.0)

        prev_domain = ""
        for _hop in range(MAX_REDIRECTS + 1):
            if self._is_cancelled():
                return None, "Anulowano żądanie", "", 0
            if _hop > 0 and time.monotonic() > deadline:
                return None, "Przekroczono limit czasu przekierowań HTTP", "", 0

            if not is_safe_http_url(current_url):
                return None, "Nieprawidłowy lub prywatny adres URL", "", 0

            if respect_breaker:
                is_open, b_reason, b_code = self.breaker.status(current_url)
                if is_open:
                    return None, "", b_reason, b_code or 403

            cur_domain = (safe_urlparse(current_url).hostname or "").lower().removeprefix("www.")
            if not (_hop > 0 and cur_domain and cur_domain == prev_domain) and (
                not self.limiter.wait(current_url, self._active_stop_event()) or self._is_cancelled()
            ):
                return None, "Anulowano żądanie", "", 0
            prev_domain = cur_domain

            sess = self.session
            has_proxy = _has_active_proxy(sess, current_url)
            # Dla domyślnej sesji bez proxy walidację DNS wykonuje atomowo _SafePublicHTTPAdapter (bez podwójnego DNS lookup)
            if self._custom_session is not None or has_proxy:
                err = self._validate_target_url(current_url, has_proxy=has_proxy)
                if err:
                    return None, err, "", 0

            try:
                resp = sess.get(
                    current_url,
                    params=hop_params,
                    headers=headers or DEFAULT_HEADERS,
                    timeout=req_timeout,
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException as exc:
                if not self._closed:
                    _log.warning("Błąd HTTP GET %s: %s", current_url, exc)
                    if respect_breaker:
                        self.breaker.record_transient_failure(
                            current_url,
                            f"Błąd sieci / timeout ({type(exc).__name__})",
                        )
                if isinstance(exc, requests.Timeout):
                    friendly_err = "Przekroczono czas odpowiedzi serwera (timeout)"
                elif isinstance(exc, requests.exceptions.SSLError):
                    friendly_err = "Błąd certyfikatu SSL/TLS połączenia"
                elif isinstance(exc, requests.ConnectionError):
                    friendly_err = "Brak połączenia z serwerem lub błąd DNS"
                else:
                    friendly_err = f"Błąd połączenia sieciowego ({type(exc).__name__})"
                return None, friendly_err, "", 0

            if self._verify_dns and not has_proxy:
                peer_ip = _extract_peer_ip(resp)
                if peer_ip and not is_public_ip(peer_ip):
                    resp.close()
                    _log.warning(
                        "Zablokowano połączenie do niepublicznego IP (%s) dla %s",
                        peer_ip,
                        current_url,
                    )
                    return None, "Host rozwiązał się na adres prywatny lub niezweryfikowany", "", 0

            if resp.status_code in _REDIRECT_CODES and resp.headers.get("Location"):
                location = resp.headers["Location"].strip()
                resp.close()
                next_url = urljoin(current_url, location)
                if not is_safe_http_url(next_url):
                    _log.warning("Zablokowano niebezpieczne przekierowanie %s -> %s", current_url, next_url)
                    return None, "Zablokowane przekierowanie URL", "", 0
                current_url = next_url
                hop_params = None
                continue

            return resp, "", "", 0

        return None, "Zbyt wiele przekierowań HTTP", "", 0

    def get(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        respect_breaker: bool = True,
        max_bytes: int | None = None,
        include_content: bool = False,
    ) -> HttpResult:
        if not is_safe_http_url(url):
            return HttpResult(ok=False, error="Nieprawidłowy lub prywatny adres URL")

        if respect_breaker:
            is_open, reason, tripped_code = self.breaker.status(url)
            if is_open:
                return HttpResult(ok=False, status_code=tripped_code or 403, blocked_reason=reason)

        if not self._begin_request():
            return HttpResult(ok=False, error="Anulowano żądanie", cancelled=True)

        resp: requests.Response | None = None
        try:
            resp, err, blocked_reason, blocked_code = self._get_following_safe_redirects(
                url,
                params=params,
                headers=headers,
                respect_breaker=respect_breaker,
            )
            if resp is None:
                if blocked_reason:
                    return HttpResult(ok=False, status_code=blocked_code, blocked_reason=blocked_reason)
                return HttpResult(ok=False, error=err, cancelled=(err == "Anulowano żądanie"))

            limit = max_bytes if (max_bytes is not None and max_bytes > 0) else MAX_RESPONSE_BYTES
            if _content_length_exceeds(resp, limit):
                _log.warning("Odrzucono odpowiedź %s na podstawie Content-Length (> %d B)", url, limit)
                return HttpResult(ok=False, status_code=resp.status_code, error="Odpowiedź przekracza limit rozmiaru")
            try:
                raw, exceeded, aborted = _read_bounded_bytes(resp, limit, stop_event=self._active_stop_event())
            except requests.RequestException as exc:
                if not self._closed:
                    _log.warning("Błąd strumienia HTTP %s: %s", url, exc)
                    if respect_breaker:
                        self.breaker.record_transient_failure(url, f"Błąd strumienia HTTP ({type(exc).__name__})")
                return HttpResult(
                    ok=False,
                    status_code=resp.status_code,
                    error=f"Błąd połączenia sieciowego ({type(exc).__name__})",
                )

            if aborted or self._is_cancelled():
                return HttpResult(ok=False, error="Anulowano żądanie", cancelled=True)
            if exceeded:
                _log.warning("Odrzucono odpowiedź %s — przekroczono limit %d B", url, limit)
                return HttpResult(ok=False, status_code=resp.status_code, error="Odpowiedź przekracza limit rozmiaru")

            # Ufaj resp.encoding tylko przy jawnym charset= w Content-Type; w przeciwnym razie UTF-8 (bez mojibake ISO-8859-1)
            ctype = resp.headers.get("Content-Type", "")
            m_charset = _CHARSET_RE.search(ctype)
            encoding = m_charset.group(1).strip("\"' ") if m_charset else "utf-8"
            try:
                text = raw.decode(encoding, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")

            if resp.status_code == 200:
                ctype_low = ctype.lower()
                if not ctype_low or "html" in ctype_low or "text/plain" in ctype_low:
                    from src.enrichment._common import is_soft_blocked  # noqa: PLC0415

                    if is_soft_blocked(text):
                        soft_reason = "Cloudflare / ochrona anty-bot (HTTP 200)"
                        if respect_breaker:
                            self.breaker.trip(resp.url or url, soft_reason, cooldown_sec=300.0, status_code=200)
                        return HttpResult(
                            ok=False,
                            status_code=200,
                            text=text,
                            content_type=ctype,
                            blocked_reason=soft_reason,
                        )
                if respect_breaker:
                    self.breaker.record_success(resp.url or url)
                return HttpResult(
                    ok=True,
                    status_code=200,
                    text=text,
                    content=raw if include_content else b"",
                    content_type=ctype,
                )

            blocked = self._record_non_200_response(
                resp,
                url,
                text,
                respect_breaker=respect_breaker,
                error_label="błąd serwera",
            )
            return HttpResult(ok=False, status_code=resp.status_code, blocked_reason=blocked)
        finally:
            if resp is not None:
                resp.close()
            self._end_request()

    def post_json(
        self,
        url: str,
        payload: dict[str, object],
        *,
        headers: dict[str, str] | None = None,
        respect_breaker: bool = True,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> HttpResult:
        """Wysyła bezpieczne żądanie POST JSON (SSRF, DNS, limiter, CircuitBreaker, limit rozmiaru)."""
        if not self._begin_request():
            return HttpResult(ok=False, error="Anulowano żądanie", cancelled=True)
        resp: requests.Response | None = None
        try:
            current_url = url.strip()
            if self._is_cancelled():
                return HttpResult(ok=False, error="Anulowano żądanie", cancelled=True)
            if not is_safe_http_url(current_url):
                return HttpResult(ok=False, error="Nieprawidłowy lub prywatny adres URL")
            if respect_breaker:
                is_open, b_reason, b_code = self.breaker.status(current_url)
                if is_open:
                    return HttpResult(ok=False, status_code=b_code or 403, blocked_reason=b_reason)
            if not self.limiter.wait(current_url, self._active_stop_event()) or self._is_cancelled():
                return HttpResult(ok=False, error="Anulowano żądanie", cancelled=True)

            sess = self.session
            has_proxy = _has_active_proxy(sess, current_url)
            if self._custom_session is not None or has_proxy:
                err = self._validate_target_url(current_url, has_proxy=has_proxy)
                if err:
                    return HttpResult(ok=False, error=err)

            req_timeout = (min(5.0, float(self.timeout)), float(self.timeout))
            try:
                resp = sess.post(
                    current_url,
                    json=payload,
                    headers=headers or DEFAULT_HEADERS,
                    timeout=req_timeout,
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException as exc:
                if not self._closed:
                    _log.warning("Błąd HTTP POST %s: %s", current_url, exc)
                    if respect_breaker:
                        self.breaker.record_transient_failure(
                            current_url,
                            f"Błąd sieci / timeout ({type(exc).__name__})",
                        )
                return HttpResult(ok=False, error=f"Błąd połączenia sieciowego ({type(exc).__name__})")

            if self._verify_dns and not has_proxy:
                peer_ip = _extract_peer_ip(resp)
                if peer_ip and not is_public_ip(peer_ip):
                    return HttpResult(ok=False, error="Host rozwiązał się na adres prywatny lub niezweryfikowany")

            limit = max_bytes if (max_bytes is not None and max_bytes > 0) else MAX_RESPONSE_BYTES
            if _content_length_exceeds(resp, limit):
                return HttpResult(ok=False, status_code=resp.status_code, error="Odpowiedź przekracza limit rozmiaru")
            try:
                raw, exceeded, aborted = _read_bounded_bytes(resp, limit, stop_event=self._active_stop_event())
            except requests.RequestException as exc:
                if not self._closed:
                    _log.warning("Błąd strumienia HTTP POST %s: %s", current_url, exc)
                    if respect_breaker:
                        self.breaker.record_transient_failure(
                            current_url,
                            f"Błąd strumienia HTTP ({type(exc).__name__})",
                        )
                return HttpResult(
                    ok=False,
                    status_code=resp.status_code,
                    error=f"Błąd połączenia sieciowego ({type(exc).__name__})",
                )
            if aborted or self._is_cancelled():
                return HttpResult(ok=False, error="Anulowano żądanie", cancelled=True)
            if exceeded:
                return HttpResult(ok=False, status_code=resp.status_code, error="Odpowiedź przekracza limit rozmiaru")
            text = raw.decode("utf-8", errors="replace")
            if resp.status_code == 200:
                if respect_breaker:
                    self.breaker.record_success(current_url)
                return HttpResult(
                    ok=True,
                    status_code=200,
                    text=text,
                    content=raw,
                    content_type=resp.headers.get("Content-Type", ""),
                )
            blocked = self._record_non_200_response(
                resp,
                current_url,
                text,
                respect_breaker=respect_breaker,
                error_label="błąd serwera",
            )
            return HttpResult(ok=False, status_code=resp.status_code, blocked_reason=blocked)
        finally:
            if resp is not None:
                resp.close()
            self._end_request()

    def _record_non_200_response(
        self,
        resp: requests.Response,
        fallback_url: str,
        snippet_text: str = "",
        *,
        respect_breaker: bool = True,
        error_label: str = "błąd serwera",
    ) -> str:
        """Wspólna obsługa odpowiedzi != 200: detekcja blokad, cooldown Circuit Breakera i logowanie."""
        target = resp.url or fallback_url
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        blocked = _detect_block_reason(resp.status_code, target, hdrs, snippet_text)
        if blocked:
            cooldown = 900.0 if resp.status_code == 403 else (120.0 if resp.status_code == 202 else 180.0)
            if resp.status_code == 429:
                retry_hdr = (hdrs.get("retry-after") or "").strip()
                if retry_hdr.isascii() and retry_hdr.isdigit():
                    cooldown = max(cooldown, min(float(retry_hdr), 900.0))
                if respect_breaker:
                    new_iv = self.limiter.bump_interval(target, factor=1.5, cap_sec=20.0)
                    if new_iv > 0:
                        _log.info("Zwiększono odstęp zapytań dla %s do %.1fs po HTTP 429", target, new_iv)
            if respect_breaker:
                self.breaker.trip(target, blocked, cooldown_sec=cooldown, status_code=resp.status_code)
                if fallback_url and fallback_url != target:
                    fb_host = (safe_urlparse(fallback_url).hostname or "").lower()
                    tg_host = (safe_urlparse(target).hostname or "").lower()
                    if fb_host and fb_host != tg_host:
                        self.breaker.trip(fallback_url, blocked, cooldown_sec=cooldown, status_code=resp.status_code)
        elif 500 <= resp.status_code < 600:
            if respect_breaker:
                self.breaker.record_transient_failure(
                    target,
                    f"HTTP {resp.status_code} ({error_label})",
                    status_code=resp.status_code,
                )
            _log.info("HTTP %d dla %s", resp.status_code, fallback_url)
        else:
            _log.info("HTTP %d dla %s", resp.status_code, fallback_url)
        return blocked

    def download_bottle_image(self, image_url: str, images_dir: Path) -> str:
        """Pobiera miniaturę flakonu do lokalnego cache z walidacją URL, magic bytes, limitu 5 MB i atomowym zapisem."""
        if not is_safe_http_url(image_url):
            return ""
        try:
            images_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _log.warning("Nie udało się utworzyć katalogu obrazów %s: %s", images_dir, exc)
            return ""
        dest = bottle_image_path(image_url, images_dir)
        if dest is None:
            return ""
        try:
            if dest.exists() and dest.stat().st_size > 500:
                return str(dest)
        except OSError:
            pass

        raw = self._fetch_validated_image_bytes(image_url)
        if not raw:
            return ""
        tmp = dest.with_suffix(f"{dest.suffix}.{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, dest)
            return str(dest)
        except OSError as exc:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                if dest.exists() and dest.stat().st_size > 500:
                    return str(dest)
            _log.warning("Błąd zapisu obrazu %s: %s", dest, exc)
            return ""

    def _fetch_validated_image_bytes(self, image_url: str) -> bytes:
        if not self._begin_request():
            return b""
        resp: requests.Response | None = None
        try:
            resp, _err, _b_reason, _b_code = self._get_following_safe_redirects(
                image_url,
                headers=DEFAULT_HEADERS,
                respect_breaker=False,
            )
            if resp is None:
                return b""
            if resp.status_code != 200:
                # Pojedynczy błąd HTTP 403/404 na obrazku (np. hotlink/usunięty plik) nie może blokować całej domeny na 15 min!
                self._record_non_200_response(resp, image_url, "", respect_breaker=False, error_label="obraz")
                return b""
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype and not ctype.startswith("image/"):
                _log.warning("Odrzucono obraz %s — nieprawidłowy Content-Type: %s", image_url, ctype)
                return b""
            if _content_length_exceeds(resp, MAX_IMAGE_BYTES):
                _log.warning("Odrzucono obraz %s — Content-Length przekracza limit 5 MB", image_url)
                return b""
            raw, exceeded, aborted = _read_bounded_bytes(
                resp,
                MAX_IMAGE_BYTES,
                stop_event=self._active_stop_event(),
            )
            if aborted or self._is_cancelled():
                return b""
            if exceeded:
                _log.warning("Odrzucono obraz %s — przekroczono limit 5 MB", image_url)
                return b""
            if len(raw) < 500 or not _is_valid_image_bytes(raw):
                _log.warning("Odrzucono obraz %s — niepoprawne nagłówki magic bytes lub za mały plik", image_url)
                return b""
            return raw
        except requests.RequestException as exc:
            _log.warning("Błąd pobierania obrazu %s: %s", image_url, exc)
            return b""
        finally:
            if resp is not None:
                resp.close()
            self._end_request()


__all__ = [
    "DEFAULT_HEADERS",
    "MAX_IMAGE_BYTES",
    "MAX_REDIRECTS",
    "MAX_RESPONSE_BYTES",
    "SEARCH_HEADERS",
    "HostCircuitBreaker",
    "HttpClient",
    "HttpResult",
    "_is_valid_image_bytes",
    "classify_supported_url",
    "is_public_hostname",
    "is_safe_http_url",
    "normalize_http_url",
    "open_external_url",
]
