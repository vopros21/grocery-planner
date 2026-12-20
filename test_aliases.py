"""venv/bin/python -m unittest test_aliases — touches no real data."""

import unittest

from aliases import apply_alias

ALIASES = {"manteiga s/ sal cnt 250g": {"name": "MANTEIGA SEM SAL", "unit_kg": 0.25},
           "ovos m dona gema 2dz": {"name": "OVOS"}}


class Alias(unittest.TestCase):
    def test_renames_and_fills_blank_weight(self):
        r = apply_alias({"name": "Manteiga  S/ SAL CNT 250G", "qty": 3.0, "weight_kg": ""}, ALIASES)
        self.assertEqual((r["name"], r["weight_kg"]), ("MANTEIGA SEM SAL", "0.75"))

    def test_existing_weight_is_kept(self):
        r = apply_alias({"name": "MANTEIGA S/ SAL CNT 250G", "qty": 1.0, "weight_kg": 0.5}, ALIASES)
        self.assertEqual(r["weight_kg"], 0.5)

    def test_no_unit_size_leaves_weight_blank(self):
        r = apply_alias({"name": "OVOS M DONA GEMA 2DZ", "qty": 1.0, "weight_kg": ""}, ALIASES)
        self.assertEqual((r["name"], r["weight_kg"]), ("OVOS", ""))

    def test_only_whole_names_match(self):
        r = {"name": "MASSA C/ OVOS M DONA GEMA 2DZ", "qty": 1.0, "weight_kg": ""}
        self.assertEqual(apply_alias(r, ALIASES), r)


if __name__ == "__main__":
    unittest.main()
