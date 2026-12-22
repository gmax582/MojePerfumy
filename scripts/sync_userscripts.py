"""Synchronizuje i weryfikuje wspólny blok `bridge_common.js` w obu samodzielnych userscriptach."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SHARED_FILE = ROOT / "shared" / "bridge_common.js"
USERSCRIPTS = (
    ROOT / "moje_perfumy_parfumo.user.js",
    ROOT / "moje_perfumy_fragrantica.user.js",
)
BEGIN_MARKER = "    // === BEGIN SHARED: bridge_common ==="
END_MARKER = "    // === END SHARED: bridge_common ==="
_BLOCK_RE = re.compile(
    re.escape(BEGIN_MARKER) + r"\r?\n(?:.*?\r?\n)?" + re.escape(END_MARKER),
    re.DOTALL,
)


def expected_block() -> str:
    shared_body = SHARED_FILE.read_text(encoding="utf-8").rstrip("\r\n")
    return f"{BEGIN_MARKER}\n{shared_body}\n{END_MARKER}"


def check_or_sync(*, check_only: bool) -> list[Path]:
    replacement = expected_block()
    out_of_sync: list[Path] = []
    for script_path in USERSCRIPTS:
        content = script_path.read_text(encoding="utf-8")
        match = _BLOCK_RE.search(content)
        if match is None:
            raise ValueError(f"Brak znaczników SHARED w pliku {script_path.name}")
        if match.group(0) != replacement:
            out_of_sync.append(script_path)
            if not check_only:
                updated = content[: match.start()] + replacement + content[match.end() :]
                script_path.write_text(updated, encoding="utf-8", newline="\n")
    return out_of_sync


def main() -> int:
    parser = argparse.ArgumentParser(description="Synchronizuje wspólny blok bridge_common.js w userscriptach.")
    parser.add_argument("--check", action="store_true", help="Tylko sprawdza zgodność (kod wyjścia 1 przy rozjeździe).")
    args = parser.parse_args()
    drifted = check_or_sync(check_only=args.check)
    if args.check:
        if drifted:
            names = ", ".join(p.name for p in drifted)
            print(f"OUT OF SYNC: {names}", file=sys.stderr)
            return 1
        print("OK: userscripts are in sync with shared/bridge_common.js")
        return 0
    print(f"Synced {len(drifted)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
