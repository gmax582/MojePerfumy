"""Testy parzystości, higieny bezpieczeństwa i składni dla userscriptów Tampermonkey (A-04)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
USERSCRIPTS = (
    SCRIPTS_DIR / "moje_perfumy_parfumo.user.js",
    SCRIPTS_DIR / "moje_perfumy_fragrantica.user.js",
)


def _load_sync_module():
    spec = importlib.util.spec_from_file_location("sync_userscripts", SCRIPTS_DIR / "sync_userscripts.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _check_balanced_delimiters(source: str) -> tuple[bool, str]:
    """Prosty skaner nawiasów (), {}, [] z pominięciem komentarzy i literałów napisowych JS."""
    pairs = {")": "(", "}": "{", "]": "["}
    stack: list[str] = []
    i = 0
    n = len(source)
    in_line_comment = False
    in_block_comment = False
    quote: str | None = None
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        if ch in ("(", "{", "["):
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack[-1] != pairs[ch]:
                return False, f"Niezbalansowany znak {ch!r} na pozycji {i}"
            stack.pop()
        i += 1
    if stack:
        return False, f"Niedomknięte znaki: {stack[-5:]}"
    return True, ""


def test_userscripts_shared_block_in_sync() -> None:
    mod = _load_sync_module()
    drifted = mod.check_or_sync(check_only=True)
    assert drifted == [], f"Rozjazd wspólnego bloku w: {[p.name for p in drifted]}"


def test_userscripts_security_invariants() -> None:
    for script_path in USERSCRIPTS:
        src = script_path.read_text(encoding="utf-8")
        assert "GM_getValue" in src
        assert "GM_setValue" in src
        assert "GM_deleteValue" in src
        assert "AbortController" in src
        assert "clearSyncHash(" in src
        assert "isAuthExpiredError(" in src
        assert "onabort" in src
        assert "sessionStorage" in src
        assert "mp_sync_tab:" in src
        assert "innerHTML" not in src
        assert "outerHTML =" not in src
        assert "eval(" not in src
        assert "document.write(" not in src


def test_fragrantica_decode_uri_component_guarded() -> None:
    src = (SCRIPTS_DIR / "moje_perfumy_fragrantica.user.js").read_text(encoding="utf-8")
    assert "try {" in src
    assert "decodeURIComponent" in src
    assert "looksLikeValidFragranticaPerfumePage" in src
    assert "_jsonByteSize" in src


def test_parfumo_uses_is_auth_expired_error() -> None:
    src = (SCRIPTS_DIR / "moje_perfumy_parfumo.user.js").read_text(encoding="utf-8")
    assert '.includes("403")' not in src
    assert "isAuthExpiredError(err)" in src


def test_userscripts_delimiters_balanced() -> None:
    # Uwaga: w plikach mogą występować literały regex (np. /[...]/), dlatego testujemy wydzielony blok wspólny
    shared_src = (SCRIPTS_DIR / "shared" / "bridge_common.js").read_text(encoding="utf-8")
    ok, msg = _check_balanced_delimiters(shared_src)
    assert ok, f"bridge_common.js: {msg}"
