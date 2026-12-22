"""Wspólne narzędzia walidacji URL (SSRF), kolorów CSS oraz nazw plików cache obrazów."""

from __future__ import annotations

import functools
import hashlib
import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import ParseResult, unquote, urlparse

_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_BAD_HOST_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\s@\\/]")

SUPPORTED_DOMAINS: dict[str, tuple[str, ...]] = {
    "fragrantica": ("fragrantica.pl", "fragrantica.com"),
    "parfumo": ("parfumo.com", "parfumo.net", "parfumo.de"),
    "scento": ("scento.com",),
    "perfumehub": ("perfumehub.pl",),
}

_PRIVATE_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".home.arpa")
_NUMERIC_IPV4_PART_RE = re.compile(r"^(?:0x[0-9a-f]+|\d+)$", re.IGNORECASE)
_NAT64_WELL_KNOWN_NET = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.IPv6Network("64:ff9b:1::/48")

_RGB_RE = re.compile(
    r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[\d.]+)?\s*\)",
    re.IGNORECASE,
)
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_CSS_NAMED_COLORS: dict[str, str] = {
    "black": "#000000",
    "white": "#ffffff",
    "gray": "#808080",
    "grey": "#808080",
    "darkgray": "#a9a9a9",
    "darkgrey": "#a9a9a9",
    "lightgray": "#d3d3d3",
    "lightgrey": "#d3d3d3",
    "silver": "#c0c0c0",
    "red": "#ff0000",
    "darkred": "#8b0000",
    "green": "#008000",
    "darkgreen": "#006400",
    "blue": "#0000ff",
    "navy": "#000080",
    "yellow": "#ffff00",
    "gold": "#ffd700",
    "orange": "#ffa500",
    "purple": "#800080",
    "pink": "#ffc0cb",
    "brown": "#a52a2a",
    "beige": "#f5f5dc",
    "ivory": "#fffff0",
    "teal": "#008080",
    "olive": "#808000",
    "maroon": "#800000",
    "cyan": "#00ffff",
    "magenta": "#ff00ff",
}


def is_public_ip_object(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Sprawdza, czy adres IP (w tym IPv4-mapped/6to4/Teredo/NAT64 IPv6) jest publicznie routowalny."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_ip_object(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return is_public_ip_object(ip.sixtofour)
        if ip.teredo is not None:
            server_ip, client_ip = ip.teredo
            return is_public_ip_object(server_ip) and is_public_ip_object(client_ip)
        if ip in _NAT64_LOCAL_NET:
            return False
        if ip in _NAT64_WELL_KNOWN_NET:
            embedded_v4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return is_public_ip_object(embedded_v4)
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def is_public_ip(ip_str: str) -> bool:
    """Sprawdza, czy łańcuch znaków reprezentuje publiczny adres IP."""
    try:
        ip = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    return is_public_ip_object(ip)


def _looks_like_numeric_ipv4(host: str) -> bool:
    """Wykrywa niekanoniczne zapisy IPv4 (skrócone 127.1, ósemkowe 0177.0.0.1, hex 0x7f000001, dziesiętne)."""
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return False
    return all(bool(_NUMERIC_IPV4_PART_RE.match(part)) for part in parts)


@functools.lru_cache(maxsize=512)
def _is_public_hostname_cached(raw: str) -> bool:
    if not raw or _BAD_HOST_CHAR_RE.search(raw):
        return False

    # Najpierw obsłuż jawne literały IPv6 (np. "::1", "2606:4700::1111") bez IDNA
    bare = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    if ":" in bare:
        try:
            ip_v6 = ipaddress.ip_address(bare.split("%", 1)[0])
        except ValueError:
            return False
        return is_public_ip_object(ip_v6)

    # Normalizacja IDNA zamienia pełnoszerokościowe kropki (np. "\uff0e") i znaki Unicode na kanoniczne ASCII
    try:
        ascii_host = bare.encode("idna").decode("ascii")
    except UnicodeError:
        return False

    h = ascii_host.strip().lower().rstrip(".")
    if not h or h == "localhost" or any(h.endswith(suf) for suf in _PRIVATE_HOST_SUFFIXES):
        return False

    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        # Odrzuć wszystkie niekanoniczne / skrócone / ósemkowe / hex zapisy IPv4 (np. 127.1, 127.000.000.1, 0x7f000001)
        if _looks_like_numeric_ipv4(h):
            return False
        # Domena DNS — wymagaj co najmniej jednej kropki i niepustych etykiet (odrzuca gołe nazwy intranetowe)
        labels = h.split(".")
        return len(labels) >= 2 and all(labels)
    return is_public_ip_object(ip)


def is_public_hostname(hostname: str) -> bool:
    """Sprawdza, czy nazwa hosta nie jest adresem lokalnym / prywatnym / loopback / niekanonicznym IP (ochrona SSRF)."""
    if not isinstance(hostname, str):
        return False
    if _BAD_HOST_CHAR_RE.search(hostname) or "%" in hostname:
        return False
    return _is_public_hostname_cached(hostname.strip())


def resolve_and_verify_public_host(hostname: str, port: int | None = None) -> bool:
    """Rozwiązuje DNS hosta i upewnia się, że WSZYSTKIE zwrócone adresy IP są publiczne (ochrona DNS rebinding/SSRF)."""
    if not is_public_hostname(hostname):
        return False
    try:
        infos = socket.getaddrinfo(hostname, port or 80, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        if not sockaddr:
            return False
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        if not is_public_ip(ip_str):
            return False
    return True


def is_safe_http_url(url: str, *, allow_private: bool = False) -> bool:
    """Sprawdza, czy URL używa bezpiecznego schematu http/https, poprawnego portu i publicznej domeny."""
    if not url or not isinstance(url, str):
        return False
    cleaned = url.strip()
    if not cleaned or _CTRL_CHAR_RE.search(cleaned):
        return False
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    return allow_private or is_public_hostname(parsed.hostname)


def normalize_http_url(url: str) -> str:
    """Normalizuje wpisany przez użytkownika URL (dodaje https:// jeśli brak schematu), odrzuca niebezpieczne."""
    if not url or not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned or _CTRL_CHAR_RE.search(cleaned):
        return ""
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return ""
    if not parsed.scheme:
        if cleaned.startswith(("\\\\", "/", ".")):
            return ""
        cleaned = "https://" + cleaned
    if not is_safe_http_url(cleaned):
        return ""
    return cleaned


def safe_urlparse(url: str) -> ParseResult:
    """Bezpiecznie parsuje URL bez rzucania ValueError przy uszkodzonym IPv6 / porcie (np. http://[bad)."""
    if not url or not isinstance(url, str):
        return ParseResult("", "", "", "", "", "")
    try:
        return urlparse(url.strip())
    except ValueError:
        return ParseResult("", "", "", "", "", "")


def parse_parfumo_path_parts(url: str, *, exact_depth: bool = False) -> tuple[str, str]:
    """Wydobywa (marka, nazwa) ze ścieżki Parfumo (/Perfumes/..., /Parfums/..., /pl/Perfumes/...).

    Dla adresów z parametrami `?` / `#` analizuje wyłącznie ścieżkę.
    Gdy `exact_depth=True`, odrzuca podstrony głębsze niż `/Marka/Zapach` (np. `/reviews`).
    """
    parsed = safe_urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    for idx, seg in enumerate(parts):
        if seg.lower() in ("perfumes", "parfums"):
            rest = parts[idx + 1 :]
            if exact_depth and len(rest) != 2:
                return "", ""
            if len(rest) >= 2:
                brand = unquote(rest[0]).strip()
                name = unquote(rest[1]).strip()
                if brand and name:
                    return brand, name
            return "", ""
    return "", ""


def host_matches_domain(hostname: str, domain: str) -> bool:
    h = hostname.lower().rstrip(".")
    d = domain.lower().rstrip(".")
    return h == d or h.endswith("." + d)


def classify_supported_url(url: str) -> tuple[str | None, str]:
    """Klasyfikuje URL jako ('fragrantica'|'parfumo'|'scento'|'perfumehub'|None, znormalizowany_url)."""
    normalized = normalize_http_url(url)
    if not normalized:
        return None, ""
    hostname = (urlparse(normalized).hostname or "").lower()
    for source_name, domains in SUPPORTED_DOMAINS.items():
        if any(host_matches_domain(hostname, dom) for dom in domains):
            return source_name, normalized
    return None, normalized


def css_color_to_hex(color: str | None, default: str = "#c89b3c") -> str:
    """Konwertuje kolor CSS (#hex, rgb/rgba(...) lub nazwany kolor) na bezpieczny zapis #RRGGBB."""
    if not color or not isinstance(color, str):
        return default
    cleaned = color.strip()
    if not cleaned:
        return default
    if _HEX_RE.match(cleaned):
        if len(cleaned) == 9:
            # CSS używa #RRGGBBAA, natomiast Qt QColor interpretuje 8-cyfrowy hex jako #AARRGGBB — sprowadź do #RRGGBB
            return cleaned[:7].lower()
        return cleaned.lower()
    named = _CSS_NAMED_COLORS.get(cleaned.lower())
    if named is not None:
        return named
    m_rgb = _RGB_RE.fullmatch(cleaned)
    if m_rgb:
        r, g, b = (max(0, min(255, int(m_rgb.group(i)))) for i in (1, 2, 3))
        return f"#{r:02x}{g:02x}{b:02x}"
    return default


def bottle_image_path(image_url: str, images_dir: Path) -> Path | None:
    """Jedno źródło prawdy dla ścieżki pliku miniatury flakonu w lokalnym cache."""
    if not image_url or not isinstance(image_url, str):
        return None
    h = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:16]
    try:
        ext = Path(urlparse(image_url).path).suffix.lower()
    except ValueError:
        ext = ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    return images_dir / f"bottle_{h}{ext}"
