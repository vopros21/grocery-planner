"""venv/bin/python -m unittest test_github_sync — offline: throwaway repositories, no message is sent."""

import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import github_sync as gs


def git(where, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=where, check=True, capture_output=True, text=True).stdout.strip()


class Push(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.remote, self.repo, self.alerts = root / "remote.git", root / "repo", []
        git(root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        git(root, "clone", "-q", str(self.remote), str(self.repo))
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "checkout", "-q", "-b", "main")
        (self.repo / "data").mkdir()
        self.items = self.repo / "data" / "items.csv"
        self.items.write_text("a\n")
        (self.repo / "other.py").write_text("1\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "first")
        git(self.repo, "push", "-q", "-u", "origin", "main")
        alert = root / "alert"
        alert.touch()
        for p in (mock.patch.object(gs, "BASE_DIR", self.repo), mock.patch.object(gs, "ALERT", alert),
                  mock.patch.object(gs, "_send_alert", self.alerts.append)):
            p.start()
            self.addCleanup(p.stop)

    def push(self):
        with redirect_stdout(StringIO()):
            ok = gs.push_to_github("add receipt x")
        for t in gs.threading.enumerate():
            if t is not gs.threading.current_thread():
                t.join(5)
        return ok

    def test_a_receipt_arrives_and_nobody_is_told(self):
        self.items.write_text("a\nb\n")
        self.assertTrue(self.push())
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", "main"), "add receipt x")
        self.assertEqual(self.alerts, [])

    def test_nothing_new_is_no_failure_even_with_another_file_changed(self):
        self.assertTrue(self.push())
        (self.repo / "other.py").write_text("2\n")
        self.assertTrue(self.push())
        self.assertEqual(self.alerts, [])

    def test_a_refused_push_alerts_and_the_next_one_catches_up(self):
        hook = self.remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.items.write_text("a\nb\n")
        self.assertFalse(self.push())
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("push failed", self.alerts[0])
        hook.unlink()
        self.assertTrue(self.push())
        self.assertEqual(git(self.remote, "show", "main:data/items.csv"), "a\nb")

    def test_an_unreachable_remote_alerts(self):
        git(self.repo, "remote", "set-url", "origin", str(self.remote) + "-gone")
        self.items.write_text("a\nb\n")
        self.assertFalse(self.push())
        self.assertIn("pull failed", self.alerts[0])

    def test_a_hanging_push_and_a_failed_commit_alert(self):
        run = subprocess.run

        def hang(cmd, **kw):
            if cmd[1] == "push":
                raise subprocess.TimeoutExpired(cmd, 60)
            return run(cmd, **kw)
        self.items.write_text("a\nb\n")
        with mock.patch.object(gs.subprocess, "run", hang):
            self.assertFalse(self.push())
        (self.repo / ".git" / "index.lock").touch()
        self.items.write_text("a\nc\n")
        self.assertFalse(self.push())
        self.assertEqual(len(self.alerts), 2)


if __name__ == "__main__":
    unittest.main()
