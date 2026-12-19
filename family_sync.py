"""
family_sync.py — sends purchases (date, item, category, amount) to the family bot's
meal adviser on the Raspberry Pi. Run hourly by launchd, see
launchd/eu.singledev.grocer-family-sync.plist. Outbound only, no AI.

    venv/bin/python family_sync.py            # send what's new
    venv/bin/python family_sync.py --dry-run  # only say what would be sent

Settings come from the environment, or from ~/.config/grocer/family-bot.env
(mode 600, never in this repo):
    FAMILY_BOT_URL=http://<pi's LAN address>:8091
    FAMILY_BOT_SECRET=<INGEST_SECRET from the bot's secrets.env>

Only the difference since the last successful sync is sent. That is worked
out from data/family_sync_state.json (what the bot has confirmed), not from
dates, so a receipt confirmed weeks late or a corrected category also goes
out. The state is only written after the bot's answer, so a failed run
changes nothing and the next one sends the same again.

When the Pi can't be reached (away from home, VPN, Wi-Fi not up yet after
waking) that's one log line and exit code 0. Nothing is sent before the
machine at that address has proved that it knows the secret, and the secret
itself is never sent.
"""

import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from analysis import load_category_overrides, load_items, normalize_name

BASE = Path(__file__).resolve().parent
STATE = BASE / "data" / "family_sync_state.json"
ENV_FILE = Path.home() / ".config" / "grocer" / "family-bot.env"
ATTEMPTS = (0, 10, 20, 30)  # seconds before each try: Wi-Fi needs a moment after waking
TIMEOUT = 10

# Straight to the Pi: a company proxy can't reach it and shouldn't see this.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Unreachable(Exception):
    """No Pi there right now. Normal away from home."""


class Refused(Exception):
    """The bot answered, and something is wrong that won't fix itself."""


def log(text: str):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def settings(env=os.environ, env_file: Path = ENV_FILE) -> tuple[str, str]:
    values = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, eq, value = line.strip().partition("=")
            if eq and not key.startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    url = env.get("FAMILY_BOT_URL") or values.get("FAMILY_BOT_URL", "")
    secret = env.get("FAMILY_BOT_SECRET") or values.get("FAMILY_BOT_SECRET", "")
    if not url or not secret:
        raise Refused(f"FAMILY_BOT_URL or FAMILY_BOT_SECRET is missing ({env_file})")
    return url.rstrip("/"), secret


# ── What to send ─────────────────────────────────────────────────────

def number(raw) -> float | None:
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return None
    return n if 0 < n < 100000 else None


def fingerprint(item: dict) -> str:
    """Everything about a receipt line that can be corrected later."""
    return f"{item['category']}|{item['qty']}|{item['weight_kg']}"


def purchases(rows: list[dict], overrides: dict) -> dict[str, dict]:
    """{uid: {uid, date, name, category, qty, weight_kg}}. The uid is the receipt line:
    date, store, name, and a counter for the same item bought twice that day."""
    out, seen = {}, Counter()
    for r in rows:
        name = normalize_name(r.get("name") or "")
        try:
            day = date.fromisoformat((r.get("date") or "").strip()).isoformat()
        except ValueError:
            continue
        if not name:
            continue
        line = (day, (r.get("store") or "").strip().lower(), name)
        seen[line] += 1
        uid = hashlib.sha256("|".join([*line, str(seen[line])]).encode()).hexdigest()[:24]
        category = overrides.get(name) or (r.get("category") or "").strip()
        out[uid] = {"uid": uid, "date": day, "name": name[:200], "category": category[:100],
                    "qty": number(r.get("qty")), "weight_kg": number(r.get("weight_kg"))}
    return out


def changes(current: dict[str, dict], confirmed: dict[str, str]) -> tuple[list[dict], list[str]]:
    """(new or corrected items, uids that are gone), against {uid: fingerprint} the bot has confirmed."""
    return ([i for uid, i in current.items() if confirmed.get(uid) != fingerprint(i)],
            [uid for uid in confirmed if uid not in current])


def load_state() -> dict[str, str]:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))["confirmed"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save_state(current: dict[str, dict]):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"synced_at": datetime.now().isoformat(timespec="seconds"),
                               "confirmed": {uid: fingerprint(i) for uid, i in current.items()}}), encoding="utf-8")
    tmp.replace(STATE)


# ── Talking to the bot ───────────────────────────────────────────────

def sign(secret: str, *parts) -> str:
    msg = b"\n".join(p.encode() if isinstance(p, str) else p for p in parts)
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def post(url: str, secret: str, path: str, payload: dict) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode()
    at, nonce = str(int(time.time())), secrets.token_hex(16)
    req = urllib.request.Request(url + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Time": at, "X-Nonce": nonce,
        "X-Signature": sign(secret, "req", path, at, nonce, body)})
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            status, raw, signature = r.status, r.read(), r.headers.get("X-Signature", "")
    except urllib.error.HTTPError as e:
        status, raw, signature = e.code, e.read(), e.headers.get("X-Signature", "")
    except OSError as e:  # URLError, timeouts, connection resets
        raise Unreachable(getattr(e, "reason", None) or e) from e
    except Exception as e:  # not HTTP at all
        raise Unreachable(type(e).__name__) from e
    if not hmac.compare_digest(sign(secret, "rep", nonce, raw).encode(), signature.encode("utf-8", "replace")):
        raise Refused(f"HTTP {status} without the bot's signature: the secret differs, or that isn't the Pi")
    answer = json.loads(raw)
    if status != 200:
        raise Refused(f"the bot said {status}: {answer.get('error')}")
    return answer


def sync(url: str, secret: str) -> str:
    current = purchases(load_items(), load_category_overrides())
    if not current:
        return "no purchases in data/items.csv, nothing sent"
    confirmed = load_state()
    stored = post(url, secret, "/ingest/hello", {})["total"]
    # e.g. the bot's database was restored from a backup: start over
    reset = stored != len(confirmed)
    items, removed = changes(current, {} if reset else confirmed)
    total = post(url, secret, "/ingest", {"reset": reset, "items": items, "removed": removed})["total"]
    if total != len(current):
        raise Refused(f"the bot has {total} purchases instead of {len(current)}; the next run sends everything")
    save_state(current)
    return f"synced: {len(items)} sent, {len(removed)} removed, {total} in the bot{' (everything again)' if reset else ''}"


def main() -> int:
    try:
        if "--dry-run" in sys.argv:
            items, removed = changes(purchases(load_items(), load_category_overrides()), load_state())
            log(f"dry run: {len(items)} to send, {len(removed)} to remove")
            return 0
        url, secret = settings()
        for i, wait in enumerate(ATTEMPTS):
            time.sleep(wait)
            try:
                log(sync(url, secret))
                return 0
            except Unreachable as e:
                last = e
        log(f"Pi unreachable, next try in an hour ({last})")
        return 0
    except Refused as e:
        log(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
