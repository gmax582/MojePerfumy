"""Logika profili domowników: walidacja nazw, awatary, bezpieczne hashowanie PIN-ów i slugi eksportu."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata

DEFAULT_PROFILE_NAME = "Mój profil"
DEFAULT_AVATAR_COLOR = "#E5B55C"
MAX_PROFILE_NAME_LEN = 32
MAX_PIN_HINT_LEN = 80
MAX_PIN_LEN = 128
PBKDF2_ITERATIONS = 200_000
MIN_PBKDF2_ITERATIONS = 100_000
MAX_PBKDF2_ITERATIONS = 1_000_000

PROFILE_AVATAR_COLORS: tuple[str, ...] = (
    "#E5B55C",  # Złoty (Obsidian Gold)
    "#F472B6",  # Różowy
    "#60A5FA",  # Szafirowy
    "#34D399",  # Szmaragdowy
    "#A78BFA",  # Ametystowy
    "#F97316",  # Bursztynowy
    "#818CF8",  # Indygo
    "#F87171",  # Koralowy
)

PROFILE_AVATAR_ICONS: tuple[str, ...] = (
    "",    # Inicjały
    "🧴",
    "🌸",
    "👑",
    "✨",
    "💎",
    "🌿",
    "🌙",
    "🦋",
    "🔥",
    "🎩",
    "🌹",
)

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_PL_TRANS = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


_FORBIDDEN_INVISIBLE_CHARS = frozenset(
    {
        "\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
        "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
        "\u2066", "\u2067", "\u2068", "\u2069", "\ufeff",
    }
)


def _is_forbidden_control_char(ch: str, *, allow_space_tab: bool = False) -> bool:
    code = ord(ch)
    if allow_space_tab and ch in (" ", "\t"):
        return False
    return code < 32 or code == 127 or (0x80 <= code <= 0x9F) or ch in _FORBIDDEN_INVISIBLE_CHARS


def validate_profile_name(name: str) -> str:
    """Waliduje i normalizuje nazwę profilu użytkownika (1–32 znaki, bez znaków kontrolnych/niewidocznych)."""
    if not isinstance(name, str):
        raise ValueError("Nazwa profilu musi być tekstem.")
    if any(_is_forbidden_control_char(ch, allow_space_tab=True) for ch in name):
        raise ValueError("Nazwa profilu zawiera niedozwolone znaki kontrolne.")
    cleaned = " ".join(name.strip().split())
    if not cleaned:
        raise ValueError("Nazwa profilu nie może być pusta.")
    if len(cleaned) > MAX_PROFILE_NAME_LEN:
        raise ValueError(f"Nazwa profilu może mieć maksymalnie {MAX_PROFILE_NAME_LEN} znaków.")
    return cleaned


def validate_avatar_color(color: str | None) -> str:
    """Zwraca poprawny kolor #RRGGBB lub domyślny kolor złoty."""
    if isinstance(color, str):
        cleaned = color.strip()
        if _HEX_COLOR_RE.match(cleaned):
            return cleaned.upper()
    return DEFAULT_AVATAR_COLOR


def validate_avatar_icon(icon: str | None) -> str:
    """Zwraca bezpieczną ikonę awatara (lub pusty ciąg oznaczający inicjały), bez przecinania wielokodowych emoji."""
    if not isinstance(icon, str):
        return ""
    cleaned = icon.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 or ch in ("<", ">") for ch in cleaned):
        return ""
    # Dopuść pełną sekwencję emoji (np. z modyfikatorem ZWJ / wariantu), maksymalnie 8 punktów kodowych
    truncated = cleaned[:8].rstrip("\u200d")
    return truncated


def validate_theme(theme: str | None) -> str:
    """Normalizuje nazwę motywu do 'dark' lub 'light'."""
    if isinstance(theme, str) and theme.strip().lower() == "light":
        return "light"
    return "dark"


def validate_pin_hint(hint: str | None) -> str:
    """Czyści i przycina opcjonalną podpowiedź do PIN-u/hasła."""
    if not isinstance(hint, str):
        return ""
    stripped = "".join(ch for ch in hint if not _is_forbidden_control_char(ch, allow_space_tab=True))
    cleaned = " ".join(stripped.strip().split())
    return cleaned[:MAX_PIN_HINT_LEN]


def validate_pin(pin: str) -> str:
    """Waliduje opcjonalny PIN/hasło (odrzuca ciągi z samych spacji oraz zbyt długie wejścia DoS)."""
    if not isinstance(pin, str):
        raise ValueError("PIN lub hasło musi być tekstem.")
    if not pin:
        return ""
    if not pin.strip():
        raise ValueError("PIN / hasło nie może składać się z samych spacji.")
    if len(pin) > MAX_PIN_LEN:
        raise ValueError(f"PIN / hasło może mieć maksymalnie {MAX_PIN_LEN} znaków.")
    return pin


def hash_pin(pin: str) -> str:
    """Tworzy bezpieczny hash PBKDF2-HMAC-SHA256 z losową solą. Pusty ciąg = brak PIN-u."""
    validated = validate_pin(pin)
    if not validated:
        return ""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", validated.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Weryfikuje PIN/hasło w czasie stałym względem zapisanego hasha."""
    if not stored_hash:
        return True
    if not isinstance(pin, str) or not pin or len(pin) > MAX_PIN_LEN:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4:
        return False
    algo, iter_str, salt_hex, digest_hex = parts
    if algo != "pbkdf2_sha256":
        return False
    try:
        iterations = int(iter_str)
        if not (MIN_PBKDF2_ITERATIONS <= iterations <= MAX_PBKDF2_ITERATIONS):
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    if len(salt) < 16 or len(expected) != 32:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def sanitize_profile_slug(name: str) -> str:
    """Zamienia nazwę profilu na bezpieczny sufiks nazwy pliku (ASCII, małe litery, podkreślenia)."""
    translated = (name or "").translate(_PL_TRANS)
    normalized = unicodedata.normalize("NFKD", translated)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = _SLUG_NON_ALNUM_RE.sub("_", ascii_only).strip("_")
    return slug[:32] or "profil"
