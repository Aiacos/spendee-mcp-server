#!/usr/bin/env python3
"""Capture Spendee credentials from a browser you are already logged in to.

Spendee's web app stores its Firebase session in the browser profile. If you are
signed in to https://app.spendee.com, this script reads that session straight off
disk — the Firebase **refresh token**, the current ID token, and the
``Device-Uuid`` — and writes them to ``.env``. No password is asked for, and none
is stored: the refresh token is what keeps the session alive afterwards, which is
the only way to run unattended for a Google/Apple/Facebook account.

Currently supports Firefox profiles (including the Snap and Flatpak layouts).
Chromium's IndexedDB uses LevelDB, which is not handled here.

Usage:
    python scripts/capture_token.py                 # auto-detect, write .env
    python scripts/capture_token.py --print         # print, do not write
    python scripts/capture_token.py --profile PATH  # a specific Firefox profile
    python scripts/capture_token.py --env-file PATH # write somewhere else

Close Firefox first if the databases are locked.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

SPENDEE_ORIGIN_DIR = "https+++app.spendee.com"
FIREBASE_IDB_HINT = "firebaseLocalStorage"  # deobfuscated store name

# Common Firefox profile roots across packaging formats.
_FIREFOX_ROOTS = [
    "~/.mozilla/firefox",
    "~/snap/firefox/common/.mozilla/firefox",
    "~/.var/app/org.mozilla.firefox/.mozilla/firefox",
    "~/Library/Application Support/Firefox/Profiles",  # macOS
    "%APPDATA%/Mozilla/Firefox/Profiles",  # Windows
]


class CaptureError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Firefox profile discovery
# --------------------------------------------------------------------------- #
def find_spendee_storage(profile: str | None) -> Path:
    """Return the Spendee storage dir of the profile that actually has one."""
    candidates: list[Path] = []
    if profile:
        candidates.append(Path(profile).expanduser())
    else:
        for root in _FIREFOX_ROOTS:
            root_path = Path(os.path.expandvars(os.path.expanduser(root)))
            if root_path.is_dir():
                candidates.extend(sorted(root_path.glob("*")))

    matches: list[Path] = []
    for candidate in candidates:
        storage = candidate / "storage" / "default" / SPENDEE_ORIGIN_DIR
        if storage.is_dir():
            matches.append(storage)

    if not matches:
        raise CaptureError(
            "No Firefox profile with an app.spendee.com session was found. Sign in at "
            "https://app.spendee.com first, or pass --profile."
        )
    # Most recently used profile wins when several are logged in.
    return max(matches, key=lambda p: p.stat().st_mtime)


def _read_sqlite_snapshot(path: Path):
    """Open a possibly-locked SQLite db by working on a temp copy."""
    if not path.is_file():
        return None
    tmp = Path(tempfile.mkdtemp()) / path.name
    tmp.write_bytes(path.read_bytes())
    return sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #
def read_device_uuid(storage: Path) -> str | None:
    conn = _read_sqlite_snapshot(storage / "ls" / "data.sqlite")
    if conn is None:
        return None
    try:
        for (value,) in conn.execute("select value from data where key='deviceUuid'"):
            return value.decode() if isinstance(value, bytes) else str(value)
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return None


def _decompress_idb_blob(raw: bytes) -> bytes:
    """Firefox stores IndexedDB values snappy-compressed."""
    try:
        import cramjam
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise CaptureError(
            "Reading the Firefox token store needs the 'cramjam' package: pip install cramjam"
        ) from exc
    for decompress in (cramjam.snappy.decompress_raw, cramjam.snappy.decompress):
        try:
            return bytes(decompress(raw))
        except Exception:  # noqa: BLE001 - try the next codec
            continue
    # Not compressed (older Firefox): use as-is.
    return raw


def read_firebase_tokens(storage: Path) -> dict[str, str]:
    """Pull the ID token, refresh token and email out of Firebase's IndexedDB."""
    idb_dir = storage / "idb"
    db_path = next(
        (p for p in idb_dir.glob("*.sqlite") if _looks_like_firebase(p)),
        None,
    )
    if db_path is None:
        # Fall back to any idb sqlite; the Firebase store name is obfuscated.
        db_path = next(iter(idb_dir.glob("*.sqlite")), None)
    if db_path is None:
        raise CaptureError(f"No IndexedDB found under {idb_dir}")

    conn = _read_sqlite_snapshot(db_path)
    if conn is None:
        raise CaptureError(f"Could not open {db_path}")
    try:
        blobs = [row[0] for row in conn.execute("select data from object_data") if row[0]]
    finally:
        conn.close()

    for raw in blobs:
        data = _decompress_idb_blob(raw)
        tokens = _extract_tokens(data)
        if tokens.get("id_token") and tokens.get("refresh_token"):
            return tokens
    raise CaptureError(
        "Found the Firebase store but no token inside it. Are you actually signed in? "
        "Try reloading app.spendee.com, then re-run."
    )


def _looks_like_firebase(path: Path) -> bool:
    # The store name is obfuscated in the filename but the origin dir only holds
    # Firebase state, so a cheap content probe is enough.
    try:
        head = path.read_bytes()[:200_000]
    except OSError:
        return False
    return FIREBASE_IDB_HINT.encode() in head or b"firebase:authUser" in head


def _extract_tokens(data: bytes) -> dict[str, str]:
    jwts = re.findall(rb"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+", data)
    refresh = re.findall(rb"AMf-[A-Za-z0-9_\-]{40,}", data)
    out: dict[str, str] = {}
    if jwts:
        out["id_token"] = jwts[0].decode()
        claims = _decode_jwt(out["id_token"])
        if claims:
            out["email"] = str(claims.get("email", ""))
            out["expires_at"] = str(claims.get("exp", ""))
            out["provider"] = str(claims.get("firebase", {}).get("sign_in_provider", ""))
    if refresh:
        out["refresh_token"] = refresh[0].decode()
    return out


def _decode_jwt(token: str) -> dict | None:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# .env writing
# --------------------------------------------------------------------------- #
def upsert_env(env_path: Path, values: dict[str, str]) -> None:
    """Set or replace each KEY=value in ``.env`` without touching other lines."""
    lines = env_path.read_text().splitlines() if env_path.exists() else []
    remaining = dict(values)

    for index, line in enumerate(lines):
        match = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=", line)
        if match and match.group(1) in remaining:
            key = match.group(1)
            lines[index] = f"{key}={remaining.pop(key)}"

    for key, value in remaining.items():
        lines.append(f"{key}={value}")

    env_path.write_text("\n".join(lines) + "\n")
    # The file now holds live credentials; make it owner-only.
    try:
        env_path.chmod(0o600)
    except OSError:
        pass


def _mask(value: str) -> str:
    return f"{value[:6]}…{value[-4:]} ({len(value)} chars)" if len(value) > 12 else "set"


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--profile", help="Path to a specific Firefox profile directory")
    parser.add_argument("--env-file", default=".env", help="Env file to update (default: .env)")
    parser.add_argument(
        "--print", dest="print_only", action="store_true", help="Print, don't write"
    )
    args = parser.parse_args(argv)

    try:
        storage = find_spendee_storage(args.profile)
        print(f"Using session: {storage}", file=sys.stderr)
        tokens = read_firebase_tokens(storage)
        device = read_device_uuid(storage)
    except CaptureError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    email = tokens.get("email") or "?"
    provider = tokens.get("provider") or "?"
    exp = tokens.get("expires_at")
    if exp and exp.isdigit():
        remaining = int(exp) - int(time.time())
        freshness = f"valid for {remaining // 60} min" if remaining > 0 else "EXPIRED"
    else:
        freshness = "unknown"
    print(f"Account: {email}  (provider: {provider})", file=sys.stderr)
    print(
        f"ID token: {freshness}; refresh token present: {bool(tokens.get('refresh_token'))}",
        file=sys.stderr,
    )

    env_values = {
        # The refresh token is the durable credential; the ID token is a warm start.
        "SPENDEE_REFRESH_TOKEN": tokens["refresh_token"],
        "SPENDEE_TOKEN": tokens["id_token"],
    }
    if device:
        env_values["SPENDEE_DEVICE_UUID"] = device
        env_values["SPENDEE_PLATFORM"] = "WEB"

    if args.print_only:
        for key, value in env_values.items():
            print(f"{key}={_mask(value) if 'TOKEN' in key else value}")
        return 0

    env_path = Path(args.env_file).expanduser()
    upsert_env(env_path, env_values)
    print(f"\nWrote to {env_path} (chmod 600):", file=sys.stderr)
    for key, value in env_values.items():
        shown = _mask(value) if "TOKEN" in key else value
        print(f"  {key} = {shown}", file=sys.stderr)
    print(
        "\nThe server will use SPENDEE_REFRESH_TOKEN to mint fresh tokens on its own. "
        "Run spendee_health_check to confirm.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
