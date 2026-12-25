"""Lokalny mostek HTTP (127.0.0.1) do automatycznej synchronizacji ocen z Parfumo przez skrypt Tampermonkey.

Bezpieczeństwo i zgodność:
- Nasłuchuje wyłącznie na interfejsie loopback (127.0.0.1) — niedostępny z sieci lokalnej ani internetu.
- Każda sesja wsadowego auto-syncu generuje jednorazowy losowy token (secrets.token_urlsafe).
- Skrypt Tampermonkey działa wyłącznie w prawdziwej przeglądarce użytkownika na w pełni wyrenderowanej stronie
  Parfumo; nigdy nie omija zabezpieczeń ani wyzwań anty-botowych.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from PySide6.QtCore import QObject, Signal

from src.enrichment.fragrantica import (
    FRAGRANTICA_PERFUME_URL_RE,
    is_valid_fragrantica_page,
    parse_fragrantica_html,
    to_fragrantica_pl_url,
)
from src.enrichment.parfumo import build_parfumo_search_queries, parse_parfumo_json_dict
from src.logging_config import get_logger
from src.models import PARFUMO_MANUAL_METRIC_ATTRS
from src.url_utils import classify_supported_url, parse_parfumo_path_parts, safe_urlparse

if TYPE_CHECKING:
    from src.models import Perfume

_log = get_logger("parfumo_bridge")

DEFAULT_BRIDGE_HOST = "127.0.0.1"
DEFAULT_BRIDGE_PORT = 47621
DEFAULT_SYNC_DELAY_MS = 2200
MAX_BODY_BYTES = 128 * 1024
MAX_FRAGRANTICA_BODY_BYTES = 2 * 1024 * 1024

_ALLOWED_PARFUMO_ORIGINS = frozenset(
    {"parfumo.com", "www.parfumo.com", "parfumo.net", "www.parfumo.net", "parfumo.de", "www.parfumo.de"}
)
_ALLOWED_FRAGRANTICA_ORIGINS = frozenset(
    {"fragrantica.pl", "www.fragrantica.pl", "fragrantica.com", "www.fragrantica.com"}
)
_ALLOWED_ORIGIN_HOSTS = _ALLOWED_PARFUMO_ORIGINS | _ALLOWED_FRAGRANTICA_ORIGINS


@dataclass(frozen=True)
class ParfumoSyncItem:
    """Pojedyncza pozycja w kolejce synchronizacji ocen Parfumo."""

    perfume_id: int
    profile_id: int
    name: str
    url: str = ""
    query: str = ""


def normalize_parfumo_match_key(url: str) -> str:
    """Sprowadza URL strony zapachu Parfumo (.com/.net/.de, /Perfumes/ vs /Parfums/, /pl/) do klucza 'marka/slug'."""
    src, norm = classify_supported_url(url)
    if src != "parfumo" or not norm:
        return ""
    brand, slug = parse_parfumo_path_parts(norm)
    if brand and slug:
        return f"{brand.casefold()}/{slug.casefold()}"
    return ""


def match_perfume_for_bridge(
    incoming_url: str,
    *,
    selected: Perfume | None,
    search_buckets: Sequence[Sequence[Perfume]],
    extract_urls_cb: Callable[[str], dict[str, str]],
) -> int | None:
    """Dopasowuje ID perfuma dla ręcznego POST /api/parfumo (bez mp_id) wg klucza URL lub zaznaczenia."""
    incoming_key = normalize_parfumo_match_key(incoming_url)
    if selected is not None and selected.id is not None and incoming_key:
        sel_key = normalize_parfumo_match_key(selected.parfumo_url)
        if sel_key and sel_key == incoming_key:
            return int(selected.id)

    if incoming_key:
        seen_ids: set[int] = set()
        for bucket in search_buckets:
            for cand in bucket:
                if cand.id is None or cand.id in seen_ids:
                    continue
                seen_ids.add(cand.id)
                cand_url = cand.parfumo_url
                if not cand_url and cand.raw_input:
                    cand_url = extract_urls_cb(cand.raw_input).get("parfumo_url", "")
                if cand_url and normalize_parfumo_match_key(cand_url) == incoming_key:
                    return int(cand.id)

    if selected is not None and selected.id is not None and not selected.parfumo_url:
        return int(selected.id)
    return None


def build_parfumo_sync_url(item: ParfumoSyncItem, token: str) -> str:
    """Buduje URL Parfumo z bezpiecznym fragmentem #mp_sync=1 dla skryptu Tampermonkey."""
    frag = f"mp_sync=1&mp_id={int(item.perfume_id)}&mp_token={quote(token, safe='')}"
    src, norm = classify_supported_url(item.url)
    if src == "parfumo" and norm:
        base = norm.split("#", 1)[0]
        return f"{base}#{frag}"
    search_q = (item.query or item.name).strip()
    queries = build_parfumo_search_queries(search_q)
    primary_q = queries[0] if queries else search_q
    fallbacks = queries[1:]
    qs = urlencode({"in": "1", "filter": primary_q})
    fb_part = f"&mp_fb={quote('||'.join(fallbacks), safe='')}" if fallbacks else ""
    return f"https://www.parfumo.com/s_perfumes_x.php?{qs}#{frag}&mp_q={quote(search_q, safe='')}{fb_part}"


def build_fragrantica_sync_url(item: ParfumoSyncItem, token: str) -> str:
    """Buduje URL Fragrantica z bezpiecznym fragmentem #mp_sync=1 dla skryptu Tampermonkey."""
    frag = f"mp_sync=1&mp_id={int(item.perfume_id)}&mp_token={quote(token, safe='')}"
    src, norm = classify_supported_url(item.url)
    if src == "fragrantica" and norm:
        pl_url = to_fragrantica_pl_url(norm) or norm
        base = pl_url.split("#", 1)[0]
        return f"{base}#{frag}"
    search_q = (item.query or item.name).strip()
    qs = urlencode({"query": search_q})
    return f"https://www.fragrantica.pl/szukaj/?{qs}#{frag}&mp_q={quote(search_q, safe='')}"


def _canonical_allowed_origin(origin: str, path: str = "") -> str:
    """Zwraca kanoniczny nagłówek Origin (https://host) dla dokładnie dozwolonego hosta lub pusty napis."""
    if not origin or any(ord(ch) < 32 or ord(ch) == 127 for ch in origin):
        return ""
    parsed = safe_urlparse(origin)
    if parsed.scheme != "https" or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port not in (None, 443):
        return ""
    host = (parsed.hostname or "").lower().rstrip(".")
    if path.startswith("/api/parfumo"):
        allowed = _ALLOWED_PARFUMO_ORIGINS
    elif path.startswith("/api/fragrantica"):
        allowed = _ALLOWED_FRAGRANTICA_ORIGINS
    else:
        allowed = _ALLOWED_ORIGIN_HOSTS
    if not host or host not in allowed:
        return ""
    return f"https://{host}"


def _is_allowed_origin(origin: str, path: str = "") -> bool:
    return bool(_canonical_allowed_origin(origin, path))


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # Na Windows SO_REUSEADDR pozwala drugiemu procesowi przejąć zajęty port — używaj SO_EXCLUSIVEADDRUSE!
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        bridge: ParfumoBridgeServer,
    ) -> None:
        self.bridge = bridge
        self._req_semaphore = threading.BoundedSemaphore(8)
        super().__init__(server_address, handler_cls)

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        # Przejmuj semafor PRZED utworzeniem wątku OS — twardy limit 8 równoległych połączeń (ochrona przed DoS)
        if not self._req_semaphore.acquire(blocking=False):
            with contextlib.suppress(OSError):
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._req_semaphore.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._req_semaphore.release()


class _ParfumoBridgeHandler(BaseHTTPRequestHandler):
    server: _QuietThreadingHTTPServer
    timeout = 5.0

    def log_message(self, format: str, *args: object) -> None:
        _log.debug("HTTP %s: " + format, self.address_string(), *args)

    def _validate_request_security(self, *, require_json_ct: bool = False, path: str = "") -> tuple[int, str] | None:
        """Waliduje nagłówki Host (DNS Rebinding), Origin (CSRF) oraz Content-Type (blokada simple-request CSRF)."""
        expected_host = f"{DEFAULT_BRIDGE_HOST}:{int(self.server.server_address[1])}"
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if host_hdr != expected_host:
            return HTTPStatus.FORBIDDEN, "Niedozwolony nagłówek Host"

        origin = (self.headers.get("Origin") or "").strip()
        if origin and not _is_allowed_origin(origin, path):
            return HTTPStatus.FORBIDDEN, "Niedozwolony nagłówek Origin"

        if require_json_ct:
            ct = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ct != "application/json":
                return HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Wymagany nagłówek Content-Type: application/json"
        return None

    def _send_cors_headers(self) -> None:
        req_path = safe_urlparse(self.path).path
        canonical_origin = _canonical_allowed_origin(self.headers.get("Origin", "").strip(), req_path)
        if canonical_origin:
            self.send_header("Access-Control-Allow-Origin", canonical_origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            if (self.headers.get("Access-Control-Request-Private-Network") or "").strip().lower() == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            _log.debug("Klient HTTP zamknął połączenie przed odbiorem odpowiedzi.")

    def _read_json_body(self, *, max_bytes: int = MAX_BODY_BYTES) -> tuple[str, dict[str, Any] | None, str | None, int]:
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if "chunked" in te:
            return "", None, "Transfer-Encoding: chunked nie jest obsługiwane", HTTPStatus.LENGTH_REQUIRED
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len)
        except ValueError:
            return "", None, "Nieprawidłowy nagłówek Content-Length", HTTPStatus.BAD_REQUEST
        if length < 0:
            return "", None, "Ujemny nagłówek Content-Length", HTTPStatus.BAD_REQUEST
        if length == 0:
            return "", {}, None, HTTPStatus.OK
        if length > max_bytes:
            return "", None, "Przekroczono maksymalny rozmiar ładunku", HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        try:
            raw_bytes = self.rfile.read(length)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            return "", None, "Przerwano odczyt żądania", HTTPStatus.BAD_REQUEST
        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return "", None, "Nieprawidłowe kodowanie UTF-8", HTTPStatus.BAD_REQUEST
        try:
            obj = json.loads(raw_text)
        except ValueError:
            return raw_text, None, "Nieprawidłowy format JSON", HTTPStatus.BAD_REQUEST
        if not isinstance(obj, dict):
            return raw_text, None, "Ładunek JSON musi być obiektem", HTTPStatus.BAD_REQUEST
        return raw_text, obj, None, HTTPStatus.OK

    @staticmethod
    def _parse_mp_id(obj: dict[str, Any], *, require_positive_with_token: bool, mp_token: str) -> tuple[int, str | None]:
        raw_id = obj.get("mp_id")
        if raw_id is None or raw_id == "":
            if require_positive_with_token and mp_token:
                return 0, "Wymagany dodatni identyfikator mp_id w trybie Auto-Sync"
            return 0, None
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id < 0:
            return 0, "Nieprawidłowy identyfikator mp_id"
        if require_positive_with_token and mp_token and raw_id == 0:
            return 0, "Wymagany dodatni identyfikator mp_id w trybie Auto-Sync"
        return int(raw_id), None

    def do_OPTIONS(self) -> None:
        path = safe_urlparse(self.path).path
        sec_err = self._validate_request_security(require_json_ct=False, path=path)
        if sec_err is not None:
            self._send_json(sec_err[0], {"ok": False, "error": sec_err[1]})
            return
        try:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def do_GET(self) -> None:
        path = safe_urlparse(self.path).path
        sec_err = self._validate_request_security(require_json_ct=False, path=path)
        if sec_err is not None:
            self._send_json(sec_err[0], {"ok": False, "error": sec_err[1]})
            return
        if path == "/api/ping":
            self._send_json(HTTPStatus.OK, self.server.bridge.status())
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Nieznany endpoint"})

    @staticmethod
    def _extract_mp_token(obj: dict[str, Any]) -> tuple[str, str | None]:
        raw_tok = obj.get("mp_token")
        if raw_tok is not None and not isinstance(raw_tok, str):
            return "", "Pole mp_token musi być tekstem"
        return (raw_tok or "").strip(), None

    def do_POST(self) -> None:
        path = safe_urlparse(self.path).path
        sec_err = self._validate_request_security(require_json_ct=True, path=path)
        if sec_err is not None:
            self._send_json(sec_err[0], {"ok": False, "error": sec_err[1]})
            return
        limit = MAX_FRAGRANTICA_BODY_BYTES if path == "/api/fragrantica" else MAX_BODY_BYTES
        _raw_text, obj, err, err_status = self._read_json_body(max_bytes=limit)
        if err is not None or obj is None:
            self._send_json(err_status, {"ok": False, "error": err or "Błąd JSON"})
            return

        if path == "/api/fragrantica":
            if not obj.get("moje_perfumy_fragrantica"):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Brak znacznika moje_perfumy_fragrantica"},
                )
                return
            mp_token, tok_err = self._extract_mp_token(obj)
            if tok_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": tok_err})
                return
            mp_id, id_err = self._parse_mp_id(obj, require_positive_with_token=True, mp_token=mp_token)
            if id_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": id_err})
                return
            # Waliduj token/sesję i istnienie mp_id PRZED kosztownym parsowaniem do 2 MB HTML!
            auth_err = self.server.bridge._precheck_auth(mp_token=mp_token, mp_id=mp_id, expected_mode="fragrantica")
            if auth_err is not None:
                self._send_json(auth_err[0], {"ok": False, "error": auth_err[1]})
                return
            raw_url = str(obj.get("fragrantica_url") or "").strip()
            src, norm_url = classify_supported_url(raw_url)
            if src != "fragrantica" or not norm_url or not FRAGRANTICA_PERFUME_URL_RE.match(norm_url):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Nieprawidłowy adres URL strony zapachu Fragrantica"},
                )
                return
            html_str = obj.get("html")
            if not isinstance(html_str, str) or len(html_str) < 200:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Brak poprawnej treści HTML strony Fragrantica"},
                )
                return
            parsed_frag = parse_fragrantica_html(html_str, norm_url)
            if not is_valid_fragrantica_page(parsed_frag, html_str):
                self._send_json(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    {"ok": False, "error": "Strona nie zawiera rozpoznanych danych zapachu Fragrantica"},
                )
                return
            status_code, resp = self.server.bridge._handle_fragrantica_payload(
                dict(parsed_frag),
                mp_id=mp_id,
                mp_token=mp_token,
            )
            self._send_json(status_code, resp)
            return

        if path == "/api/parfumo":
            if not obj.get("moje_perfumy_parfumo"):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Brak znacznika moje_perfumy_parfumo"},
                )
                return
            mp_token, tok_err = self._extract_mp_token(obj)
            if tok_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": tok_err})
                return
            mp_id, id_err = self._parse_mp_id(obj, require_positive_with_token=True, mp_token=mp_token)
            if id_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": id_err})
                return
            auth_err = self.server.bridge._precheck_auth(mp_token=mp_token, mp_id=mp_id, expected_mode="parfumo")
            if auth_err is not None:
                self._send_json(auth_err[0], {"ok": False, "error": auth_err[1]})
                return
            parsed = dict(parse_parfumo_json_dict(obj))
            metric_count = sum(1 for attr in PARFUMO_MANUAL_METRIC_ATTRS if parsed.get(attr) is not None)
            if metric_count == 0 and not parsed.get("parfumo_url") and not mp_token:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Brak rozpoznanych ocen ani linku Parfumo"},
                )
                return
            status_code, resp = self.server.bridge._handle_parfumo_payload(
                parsed,
                metric_count=metric_count,
                mp_id=mp_id,
                mp_token=mp_token,
            )
            self._send_json(status_code, resp)
            return

        if path in ("/api/parfumo/skip", "/api/fragrantica/skip"):
            expected_mode = "fragrantica" if path.startswith("/api/fragrantica") else "parfumo"
            mp_token, tok_err = self._extract_mp_token(obj)
            if tok_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": tok_err})
                return
            mp_id, id_err = self._parse_mp_id(obj, require_positive_with_token=True, mp_token=mp_token)
            if id_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": id_err})
                return
            status_code, resp = self.server.bridge._handle_skip(
                mp_id=mp_id, mp_token=mp_token, expected_mode=expected_mode
            )
            self._send_json(status_code, resp)
            return

        if path in ("/api/parfumo/stop", "/api/fragrantica/stop"):
            expected_mode = "fragrantica" if path.startswith("/api/fragrantica") else "parfumo"
            mp_token, tok_err = self._extract_mp_token(obj)
            if tok_err is not None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": tok_err})
                return
            status_code, resp = self.server.bridge._handle_stop(mp_token=mp_token, expected_mode=expected_mode)
            self._send_json(status_code, resp)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Nieznany endpoint"})


class ParfumoBridgeServer(QObject):
    """Lekki serwer HTTP w tle na 127.0.0.1 odbierający dane z Tampermonkey i sterujący kolejką auto-sync."""

    parfumoDataReceived = Signal(int, int, object)  # perfume_id (0=dopasuj po URL), profile_id, parsed_dict
    fragranticaDataReceived = Signal(int, int, object)  # perfume_id, profile_id, parsed_fragrantica_dict
    syncProgressChanged = Signal(int, int, str)  # processed_count, total_count, current_label
    syncFinished = Signal(int, int, bool)  # saved_count, total_count, was_stopped

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._server: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0

        self._active: bool = False
        self._sync_mode: str = "parfumo"
        self._token: str = ""
        self._queue: list[ParfumoSyncItem] = []
        self._processed_ids: set[int] = set()
        self._cursor: int = 0
        self._saved: int = 0
        self._skipped: int = 0
        self._no_metrics: int = 0
        self._last_finished_stats: tuple[int, int] = (0, 0)
        self._delay_ms: int = DEFAULT_SYNC_DELAY_MS
        self._session_id: int = 0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._server is not None

    @property
    def sync_mode(self) -> str:
        with self._lock:
            return self._sync_mode

    @property
    def port(self) -> int:
        with self._lock:
            return self._port

    @property
    def base_url(self) -> str:
        p = self.port
        return f"http://{DEFAULT_BRIDGE_HOST}:{p}" if p else ""

    @property
    def is_sync_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def sync_token(self) -> str:
        with self._lock:
            return self._token

    def last_finished_stats(self) -> tuple[int, int]:
        """Zwraca bezpieczną wątkowo migawkę `(skipped, no_metrics)` z ostatniej zakończonej/zatrzymanej sesji."""
        with self._lock:
            return self._last_finished_stats

    def start(self, port: int = DEFAULT_BRIDGE_PORT) -> bool:
        """Uruchamia serwer HTTP na 127.0.0.1:<port> (port=0 przydziela losowy wolny port)."""
        with self._lock:
            if self._server is not None:
                return True
            try:
                srv = _QuietThreadingHTTPServer((DEFAULT_BRIDGE_HOST, port), _ParfumoBridgeHandler, self)
            except OSError as exc:
                _log.warning("Nie udało się uruchomić mostka Parfumo na 127.0.0.1:%s: %s", port, exc)
                return False
            actual_port = int(srv.server_address[1])
            thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.2},
                name="ParfumoBridgeHTTP",
                daemon=True,
            )
            self._server = srv
            self._thread = thread
            self._port = actual_port
            thread.start()
        _log.info("Mostek Parfumo nasłuchuje na http://%s:%d", DEFAULT_BRIDGE_HOST, actual_port)
        return True

    def stop(self) -> None:
        """Zatrzymuje aktywną kolejkę i bezpiecznie zamyka serwer HTTP."""
        with self._lock:
            self._active = False
            self._token = ""
            self._queue.clear()
            self._processed_ids.clear()
            srv = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._port = 0
        if srv is not None:
            with contextlib.suppress(OSError):
                srv.shutdown()
            with contextlib.suppress(OSError):
                srv.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)

    @property
    def pending_count(self) -> int:
        with self._lock:
            if not self._active:
                return 0
            return max(0, len(self._queue) - len(self._processed_ids))

    def status(self) -> dict[str, Any]:
        with self._lock:
            total = len(self._queue)
            done = len(self._processed_ids)
            remaining = max(0, total - done) if self._active else 0
            return {
                "app": "MojePerfumy",
                "ok": True,
                "port": self._port,
                "sync_active": self._active,
                "done": done,
                "saved": self._saved,
                "skipped": self._skipped,
                "no_metrics": self._no_metrics,
                "total": total,
                "remaining": remaining,
            }

    def _build_item_url_unlocked(self, item: ParfumoSyncItem, token: str) -> str:
        if self._sync_mode == "fragrantica":
            return build_fragrantica_sync_url(item, token)
        return build_parfumo_sync_url(item, token)

    def start_queue(
        self,
        items: list[ParfumoSyncItem],
        *,
        delay_ms: int = DEFAULT_SYNC_DELAY_MS,
        mode: str = "parfumo",
    ) -> str:
        """Rozpoczyna nową kolejkę auto-sync ('parfumo' lub 'fragrantica') i zwraca pierwszy URL do otwarcia."""
        if not items:
            return ""
        safe_delay = max(1200, min(20000, int(delay_ms)))
        token = secrets.token_urlsafe(16)
        with self._lock:
            self._session_id += 1
            self._sync_mode = "fragrantica" if mode == "fragrantica" else "parfumo"
            self._queue = list(items)
            self._processed_ids = set()
            self._cursor = 0
            self._saved = 0
            self._last_finished_stats = (self._skipped, self._no_metrics)
            self._skipped = 0
            self._no_metrics = 0
            self._delay_ms = safe_delay
            self._token = token
            self._active = True
            first = self._queue[0]
            total = len(self._queue)
            first_url = self._build_item_url_unlocked(first, token)
        with contextlib.suppress(RuntimeError):
            self.syncProgressChanged.emit(0, total, first.name)
        return first_url

    def stop_queue(self, *, emit_finished: bool = True) -> bool:
        """Zatrzymuje bieżącą kolejkę auto-sync (np. przycisk Zatrzymaj w aplikacji) i zeruje jej stan."""
        with self._lock:
            if not self._active:
                return False
            self._session_id += 1
            self._active = False
            self._token = ""
            saved = self._saved
            total = len(self._queue)
            self._queue.clear()
            self._processed_ids.clear()
            self._cursor = 0
            self._saved = 0
            self._last_finished_stats = (self._skipped, self._no_metrics)
            self._skipped = 0
            self._no_metrics = 0
        if emit_finished:
            with contextlib.suppress(RuntimeError):
                self.syncFinished.emit(saved, total, True)
        return True

    def _token_matches_unlocked(self, mp_token: str, expected_mode: str | None = None) -> bool:
        if expected_mode and self._sync_mode != expected_mode:
            return False
        if not (self._active and self._token and mp_token):
            return False
        return secrets.compare_digest(mp_token.encode("utf-8"), self._token.encode("utf-8"))

    def _precheck_auth(self, *, mp_token: str, mp_id: int, expected_mode: str) -> tuple[int, str] | None:
        with self._lock:
            if mp_token:
                if not self._token_matches_unlocked(mp_token, expected_mode):
                    return HTTPStatus.FORBIDDEN, "Nieaktywna sesja lub nieprawidłowy token Auto-Sync"
                if mp_id > 0 and not any(it.perfume_id == mp_id for it in self._queue):
                    return HTTPStatus.NOT_FOUND, f"Pozycja mp_id={mp_id} nie należy do bieżącej kolejki Auto-Sync"
            elif self._active:
                return HTTPStatus.FORBIDDEN, "Trwa sesja Auto-Sync — ręczny zapis jest zablokowany do jej zakończenia"
        return None

    def _emit_step_signals(
        self,
        req_session_id: int,
        emit_progress: tuple[int, int, str] | None,
        emit_finished: tuple[int, int, bool] | None,
    ) -> None:
        if emit_progress is not None:
            with self._lock:
                still_same = self._active and (self._session_id == req_session_id)
            if still_same:
                with contextlib.suppress(RuntimeError):
                    self.syncProgressChanged.emit(*emit_progress)
        if emit_finished is not None:
            with self._lock:
                no_newer_session = self._session_id == req_session_id
            if no_newer_session:
                with contextlib.suppress(RuntimeError):
                    self.syncFinished.emit(*emit_finished)

    def _advance_queue_unlocked(
        self,
        *,
        mp_id: int,
        mp_token: str,
        expected_mode: str,
        count_as_saved: bool,
        count_as_skipped: bool = False,
    ) -> tuple[int, dict[str, Any], ParfumoSyncItem | None, tuple[int, int, str] | None, tuple[int, int, bool] | None]:
        if not self._token_matches_unlocked(mp_token, expected_mode):
            return (
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "Nieaktywna sesja lub nieprawidłowy token Auto-Sync"},
                None,
                None,
                None,
            )
        matched_item: ParfumoSyncItem | None = None
        if mp_id > 0:
            for it in self._queue:
                if it.perfume_id == mp_id:
                    matched_item = it
                    break
            if matched_item is None:
                return (
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": f"Pozycja mp_id={mp_id} nie należy do bieżącej kolejki Auto-Sync"},
                    None,
                    None,
                    None,
                )
        else:
            matched_item = self._next_unprocessed_unlocked()

        if matched_item is not None and matched_item.perfume_id not in self._processed_ids:
            self._processed_ids.add(matched_item.perfume_id)
            if count_as_saved:
                self._saved += 1
            elif count_as_skipped:
                self._skipped += 1

        resp, emit_progress, emit_finished = self._build_queue_step_unlocked()
        return HTTPStatus.OK, resp, matched_item, emit_progress, emit_finished

    def _next_unprocessed_unlocked(self) -> ParfumoSyncItem | None:
        while self._cursor < len(self._queue):
            cand = self._queue[self._cursor]
            if cand.perfume_id not in self._processed_ids:
                return cand
            self._cursor += 1
        return None

    def _build_queue_step_unlocked(
        self,
    ) -> tuple[dict[str, Any], tuple[int, int, str] | None, tuple[int, int, bool] | None]:
        """Buduje pola odpowiedzi po przetworzeniu/pominięciu pozycji i kończy sesję, gdy kolejka jest pusta."""
        next_item = self._next_unprocessed_unlocked()
        total = len(self._queue)
        done = len(self._processed_ids)
        remaining = max(0, total - done)
        emit_progress: tuple[int, int, str] | None = None
        emit_finished: tuple[int, int, bool] | None = None
        if next_item is not None:
            next_url = self._build_item_url_unlocked(next_item, self._token)
            next_name = next_item.name
            sync_active = True
            emit_progress = (done, total, next_name)
        else:
            next_url = ""
            next_name = ""
            sync_active = False
            self._active = False
            self._token = ""
            self._last_finished_stats = (self._skipped, self._no_metrics)
            emit_finished = (self._saved, total, False)
        step_resp: dict[str, Any] = {
            "ok": True,
            "sync_active": sync_active,
            "done": done,
            "total": total,
            "remaining": remaining,
            "delay_ms": self._delay_ms,
            "next_url": next_url,
            "next_name": next_name,
        }
        return step_resp, emit_progress, emit_finished

    def _handle_parfumo_payload(
        self,
        parsed: dict[str, Any],
        *,
        metric_count: int,
        mp_id: int,
        mp_token: str,
    ) -> tuple[int, dict[str, Any]]:
        emit_pid = 0
        emit_profile_id = 0
        emit_data = False
        emit_progress: tuple[int, int, str] | None = None
        emit_finished: tuple[int, int, bool] | None = None

        with self._lock:
            req_session_id = self._session_id
            if mp_token:
                status, resp, matched_item, emit_progress, emit_finished = self._advance_queue_unlocked(
                    mp_id=mp_id,
                    mp_token=mp_token,
                    expected_mode="parfumo",
                    count_as_saved=(metric_count > 0),
                )
                if status != HTTPStatus.OK:
                    return status, resp
                if matched_item is not None:
                    emit_pid = matched_item.perfume_id
                    emit_profile_id = matched_item.profile_id
                    emit_data = bool(metric_count > 0 or parsed.get("parfumo_url"))
                if metric_count <= 0:
                    self._no_metrics += 1
                resp["saved_fields"] = metric_count
                resp["has_metrics"] = metric_count > 0
            else:
                if self._active:
                    return HTTPStatus.FORBIDDEN, {
                        "ok": False,
                        "error": "Trwa sesja Auto-Sync — ręczny zapis jest zablokowany do jej zakończenia",
                    }
                emit_data = bool(metric_count > 0 or parsed.get("parfumo_url"))
                resp = {
                    "ok": True,
                    "saved_fields": metric_count,
                    "has_metrics": metric_count > 0,
                    "sync_active": False,
                    "done": 0,
                    "total": 0,
                    "remaining": 0,
                    "delay_ms": self._delay_ms,
                    "next_url": "",
                    "next_name": "",
                }

        # Emituj sygnały Qt poza blokadą, żeby uniknąć zakleszczeń z głównym wątkiem (z ochroną sesji)
        if emit_data:
            with contextlib.suppress(RuntimeError):
                self.parfumoDataReceived.emit(emit_pid, emit_profile_id, parsed)
        self._emit_step_signals(req_session_id, emit_progress, emit_finished)
        return HTTPStatus.OK, resp

    def _handle_fragrantica_payload(
        self,
        parsed: dict[str, Any],
        *,
        mp_id: int,
        mp_token: str,
    ) -> tuple[int, dict[str, Any]]:
        emit_pid = 0
        emit_profile_id = 0
        emit_data = False
        emit_progress: tuple[int, int, str] | None = None
        emit_finished: tuple[int, int, bool] | None = None

        with self._lock:
            req_session_id = self._session_id
            if mp_token:
                status, resp, matched_item, emit_progress, emit_finished = self._advance_queue_unlocked(
                    mp_id=mp_id,
                    mp_token=mp_token,
                    expected_mode="fragrantica",
                    count_as_saved=True,
                )
                if status != HTTPStatus.OK:
                    return status, resp
                if matched_item is not None:
                    emit_pid = matched_item.perfume_id
                    emit_profile_id = matched_item.profile_id
                    emit_data = True
                resp["has_metrics"] = True
            else:
                if self._active:
                    return HTTPStatus.FORBIDDEN, {
                        "ok": False,
                        "error": "Trwa sesja Auto-Sync — ręczny zapis jest zablokowany do jej zakończenia",
                    }
                emit_data = True
                resp = {
                    "ok": True,
                    "has_metrics": True,
                    "sync_active": False,
                    "done": 0,
                    "total": 0,
                    "remaining": 0,
                    "delay_ms": self._delay_ms,
                    "next_url": "",
                    "next_name": "",
                }

        if emit_data:
            with contextlib.suppress(RuntimeError):
                self.fragranticaDataReceived.emit(emit_pid, emit_profile_id, parsed)
        self._emit_step_signals(req_session_id, emit_progress, emit_finished)
        return HTTPStatus.OK, resp

    def _handle_skip(
        self, *, mp_id: int, mp_token: str, expected_mode: str = ""
    ) -> tuple[int, dict[str, Any]]:
        with self._lock:
            req_session_id = self._session_id
            status, resp, _matched, emit_progress, emit_finished = self._advance_queue_unlocked(
                mp_id=mp_id,
                mp_token=mp_token,
                expected_mode=expected_mode or self._sync_mode,
                count_as_saved=False,
                count_as_skipped=True,
            )
            if status != HTTPStatus.OK:
                return status, resp
            resp["skipped"] = True
            resp["has_metrics"] = False
        self._emit_step_signals(req_session_id, emit_progress, emit_finished)
        return HTTPStatus.OK, resp

    def _handle_stop(self, *, mp_token: str, expected_mode: str = "") -> tuple[int, dict[str, Any]]:
        with self._lock:
            if not self._token_matches_unlocked(mp_token, expected_mode or self._sync_mode):
                return HTTPStatus.FORBIDDEN, {"ok": False, "error": "Nieaktywna sesja lub nieprawidłowy token"}
            self._session_id += 1
            self._active = False
            self._token = ""
            saved = self._saved
            total = len(self._queue)
            self._queue.clear()
            self._processed_ids.clear()
            self._cursor = 0
            self._saved = 0
            self._last_finished_stats = (self._skipped, self._no_metrics)
            self._skipped = 0
            self._no_metrics = 0
        with contextlib.suppress(RuntimeError):
            self.syncFinished.emit(saved, total, True)
        return HTTPStatus.OK, {"ok": True, "sync_active": False, "saved": saved, "total": total}
