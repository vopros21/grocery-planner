"""venv/bin/python -m unittest test_family_sync — offline, touches no real data."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import family_sync as fs


def row(name, day="2026-12-18", store="Lidl", category=""):
    return {"date": day, "store": store, "name": name, "category": category}


class Export(unittest.TestCase):
    def test_same_rows_same_uids_and_repeats_stay_apart(self):
        rows = [row("ARROZ  Basmati"), row("arroz basmati"), row("arroz basmati", store="Continente")]
        a = fs.purchases(rows, {})
        self.assertEqual(a, fs.purchases(rows, {}))
        self.assertEqual(len(a), 3)
        self.assertEqual({i["name"] for i in a.values()}, {"arroz basmati"})

    def test_override_wins_and_broken_rows_are_left_out(self):
        rows = [row("Batata", category="X"), row("", day="2026-12-01"), row("a", day="soon"), {"name": "b"}]
        (i,) = fs.purchases(rows, {"batata": "Frutas e Legumes"}).values()
        self.assertEqual(i["category"], "Frutas e Legumes")

    def test_only_the_difference_goes_out(self):
        old = fs.purchases([row("a"), row("b")], {})
        confirmed = {u: fs.fingerprint(i) for u, i in old.items()}
        self.assertEqual(fs.changes(old, confirmed), ([], []))
        now = fs.purchases([row("a", category="Talho"), row("late", day="2026-01-01")], {})
        items, removed = fs.changes(now, confirmed)
        self.assertEqual({i["name"] for i in items}, {"a", "late"})  # recategorized, and an old date
        self.assertEqual(len(removed), 1)


    def test_amounts_go_along_and_a_corrected_weight_is_sent_again(self):
        r = {**row("a"), "qty": "2.0", "weight_kg": ""}
        (old,) = fs.purchases([r], {}).values()
        self.assertEqual((old["qty"], old["weight_kg"]), (2.0, None))
        now = fs.purchases([{**r, "weight_kg": "1.5"}], {})
        self.assertEqual(len(fs.changes(now, {old["uid"]: fs.fingerprint(old)})[0]), 1)


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        self.calls, self.stored = [], 0
        for p in (mock.patch.object(fs, "STATE", self.state), mock.patch.object(fs, "ATTEMPTS", (0, 0)),
                  mock.patch.object(fs, "load_items", lambda: [row("a"), row("b")]),
                  mock.patch.object(fs, "load_category_overrides", dict),
                  mock.patch.object(fs, "settings", lambda: ("http://x", "s")),
                  mock.patch.object(fs.sys, "argv", ["family_sync.py"]), mock.patch.object(fs, "post", self.post)):
            p.start()
            self.addCleanup(p.stop)
        self.fail_with = None

    def post(self, url, secret, path, payload):
        if self.fail_with:
            raise self.fail_with
        if path == "/ingest":
            self.calls.append(payload)
            self.stored = len(payload["items"]) if payload["reset"] else self.stored + len(payload["items"])
        return {"total": self.stored}

    def run_main(self):
        with redirect_stdout(io.StringIO()) as out:
            return fs.main(), out.getvalue()

    def test_first_everything_then_nothing_and_everything_after_a_restore(self):
        for expected in (2, 0):
            self.assertEqual(self.run_main()[0], 0)
            self.assertEqual(len(self.calls[-1]["items"]), expected)
        self.stored = 1  # the bot's database went back to an older copy
        self.run_main()
        self.assertEqual((self.calls[-1]["reset"], len(self.calls[-1]["items"])), (True, 2))

    def test_unreachable_is_quiet_and_keeps_the_state(self):
        self.fail_with = fs.Unreachable("timed out")
        code, out = self.run_main()
        self.assertEqual((code, out.count("\n"), self.state.exists()), (0, 1, False))
        self.fail_with = None
        self.run_main()
        self.assertEqual(len(self.calls[-1]["items"]), 2)

    def test_a_refusal_is_an_error(self):
        self.fail_with = fs.Refused("no")
        self.assertEqual(self.run_main()[0], 1)
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
