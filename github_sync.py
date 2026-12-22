"""
github_sync.py — pushes data/items.csv, data/stockable_overrides.json and
data/category_overrides.json to GitHub after every write, so the static planner (planner-static.html, hosted
on GitHub Pages) always has current data.

SETUP (one-time):
    cd ~/Desktop/grocer/grocer
    git init                      # if this folder isn't already a repo
    git remote add origin https://github.com/vopros21/grocery-planner.git
    git branch -M main
    git add data/items.csv data/stockable_overrides.json data/category_overrides.json
    git commit -m "initial data"
    git push -u origin main

After that, this module just needs `git push` to work non-interactively —
easiest is an SSH remote or a stored credential helper, since confirm_receipt()
and toggle_stockable() call this synchronously and can't prompt for a password.

Failures here are swallowed (logged, not raised) — a GitHub push failing
should never break a receipt confirmation or an override toggle. Each one also
sends a Telegram message through ~/bin/strix-alert, where that script exists.
"""

import os
import subprocess
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Paths (relative to BASE_DIR) to keep in sync with GitHub.
SYNCED_PATHS = [
    "data/items.csv",
    "data/stockable_overrides.json",
    "data/category_overrides.json",
]

ALERT = Path.home() / "bin" / "strix-alert"
NETWORK_TIMEOUT = 60  # seconds for a pull or push: a hanging one counts as failed


def _send_alert(text: str):
    try:
        subprocess.run([str(ALERT), text], check=True, capture_output=True, text=True, timeout=60)
    except Exception as e:
        print(f"[github_sync] alert not sent: {type(e).__name__}")


def _failed(what: str, detail: str) -> bool:
    """Log a failure and send it to Telegram, in the background so the web UI doesn't wait."""
    detail = (detail or "").strip()
    print(f"[github_sync] {what}: {detail}")
    if ALERT.exists():
        text = (f"❌ Grocer: {what}. The data is saved here, but the public planner is out of date. "
                f"The next successful push sends it too.\n{detail[-300:]}")
        threading.Thread(target=_send_alert, args=(text,)).start()
    return False


def push_to_github(commit_message: str = "update grocer data") -> bool:
    """Stage, commit, and push the synced data files. Returns True on success,
    False on any failure (network down, no changes, not a repo yet, etc.) —
    never raises, so callers don't need to wrap this in try/except."""
    try:
        existing = [p for p in SYNCED_PATHS if (BASE_DIR / p).exists()]
        if not existing:
            return False

        subprocess.run(
            ["git", "add", *existing],
            cwd=BASE_DIR, check=True, capture_output=True, text=True,
        )

        commit = subprocess.run(
            ["git", "commit", "-m", commit_message],
            cwd=BASE_DIR, capture_output=True, text=True,
            env={**os.environ, "LC_ALL": "C"},  # its answer is read below, so in English
        )
        # Non-zero exit here usually just means "nothing to commit" — not a real error.
        said = (commit.stdout + commit.stderr).lower()
        if commit.returncode != 0 and "nothing to commit" not in said and "no changes added to commit" not in said:
            return _failed("commit failed", commit.stderr or commit.stdout)

        # Reconcile with remote first — e.g. if index.html was edited via the
        # GitHub web UI since our last push, a plain `git push` would be
        # rejected as non-fast-forward. --autostash protects any uncommitted
        # local changes that aren't part of SYNCED_PATHS.
        pull = subprocess.run(
            ["git", "pull", "--no-rebase", "--no-edit", "--autostash"],
            cwd=BASE_DIR, capture_output=True, text=True, timeout=NETWORK_TIMEOUT,
        )
        if pull.returncode != 0:
            return _failed("pull failed (possible merge conflict, resolve manually)", pull.stderr or pull.stdout)

        push = subprocess.run(
            ["git", "push"],
            cwd=BASE_DIR, capture_output=True, text=True, timeout=NETWORK_TIMEOUT,
        )
        if push.returncode != 0:
            return _failed("push failed", push.stderr)

        return True

    except Exception as e:
        return _failed("sync error", getattr(e, "stderr", None) or str(e))
