"""
watcher.py — watch inbox/ for new receipts (PDF or image) and queue them for review.

Usage:
    python3 watcher.py

Drop any Continente/Lidl PDF, or a photo/screenshot of a Lidl receipt
(PNG/JPG), into the inbox/ folder. The watcher parses it immediately,
moves it to processed/, and adds it to data/pending.json for review
in the web UI.
"""

import os
import shutil
import sys
import time
import uuid
import json
from pathlib import Path
from datetime import datetime

from aliases import apply_alias, load_aliases
from parse_receipt import read_receipt
from store import add_pending_receipt

BASE      = Path(__file__).parent
INBOX     = BASE / "inbox"
PROCESSED = BASE / "processed"

INBOX.mkdir(exist_ok=True)
PROCESSED.mkdir(exist_ok=True)

UI_PORT = os.environ.get("GROCER_UI_PORT", "5001")
UI_URL  = f"http://localhost:{UI_PORT}"

RECEIPT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}
POLL_SECONDS = 2


def link(url: str, text: str | None = None) -> str:
    """Wrap a URL in an OSC 8 hyperlink escape sequence so it renders as
    clickable in terminals that support it (Terminal.app, iTerm2, etc)."""
    text = text or url
    return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"


def process_receipt(path: Path):
    # The file may have been removed since the scan that found it.
    if not path.exists():
        return

    print(f"[{datetime.now():%H:%M:%S}] Processing: {path.name}")
    try:
        receipt = read_receipt(str(path))
    except Exception as e:
        print(f"  ✗ Parse failed: {e}")
        return

    items, problems = receipt["items"], receipt["check"]["problems"]
    if not items:
        print("  ✗ No items extracted — skipping.")
        return

    try:
        aliases = load_aliases()
        items = [apply_alias(i, aliases) for i in items]
    except Exception as e:
        # A typo in the hand-edited file must not hold up the receipt.
        print(f"  ✗ name_aliases.json ignored: {e}")

    receipt_id = f"{path.stem}_{uuid.uuid4().hex[:6]}"
    store = items[0]["store"]
    date  = items[0]["date"]
    total = sum(i["total_price"] for i in items)

    meta = {
        "receipt_id": receipt_id,
        "filename": path.name,
        "store": store,
        "date": date,
        "item_count": len(items),
        "total": total,
        "receipt_number": receipt["number"],
        "problems": problems,  # shown as a warning in the review UI
        "parsed_at": datetime.now().isoformat(),
    }

    add_pending_receipt(receipt_id, meta, items)

    # Move to processed/
    dest = PROCESSED / path.name
    if dest.exists():
        dest = PROCESSED / f"{path.stem}_{receipt_id[:6]}{path.suffix}"
    shutil.move(str(path), str(dest))

    needs_review = sum(1 for i in items if i.get("needs_weight"))
    print(f"  ✓ {len(items)} items | {needs_review} need weight | queued as {receipt_id}")
    for p in problems:
        print(f"  ⚠ {p}")
    print(f"  → Open {link(UI_URL)} to review")


class InboxPoller:
    """Find receipts by listing inbox/ rather than relying on filesystem
    events: the FSEvents listener thread can die silently while the process
    stays alive, so launchd never restarts it and receipts are missed."""

    def __init__(self):
        self.seen = {}       # path -> (size, mtime_ns) at the previous scan
        self.attempted = {}  # path -> signature already tried (don't retry)

    def scan(self):
        current = {}
        for path in INBOX.iterdir():
            if path.name.startswith(".") or path.suffix.lower() not in RECEIPT_EXTENSIONS:
                continue
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            current[path] = (st.st_size, st.st_mtime_ns)

        # Forget files that left inbox/, so dropping one again works.
        self.attempted = {p: s for p, s in self.attempted.items() if p in current}

        for path, sig in sorted(current.items()):
            # Unchanged across two scans = finished copying. A file that
            # failed is retried only if it changes (or on restart).
            if sig[0] == 0 or self.seen.get(path) != sig or self.attempted.get(path) == sig:
                continue
            self.attempted[path] = sig
            try:
                process_receipt(path)
            except Exception as e:
                print(f"  ✗ Processing {path.name} failed: {e}")
            if not path.exists():
                self.attempted.pop(path, None)

        self.seen = current


def main():
    poller = InboxPoller()
    print(f"Watching {INBOX} for new receipts (PDF/PNG/JPG)… (Ctrl+C to stop)")
    last_error = None
    try:
        while True:
            try:
                poller.scan()
                last_error = None
            except Exception as e:
                # Log once per distinct error and keep polling.
                if str(e) != last_error:
                    print(f"  ✗ Inbox scan failed: {e}")
                    last_error = str(e)
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
