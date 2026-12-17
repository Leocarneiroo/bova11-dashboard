import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from bova11_prune_site import prune_site
from bova11_shared import get_spot_record, upsert_spot_history


class AuditDatesTests(unittest.TestCase):
    def test_pruning_protects_current_index_across_years(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous = root / "bova11_rankings_pro_29dez_vs_30dez.html"
            current = root / "bova11_rankings_pro_30dez_vs_4jan.html"
            for page in (previous, current):
                page.touch()
            (root / "index.html").write_text(json.dumps({"file": current.name}))
            self.assertEqual(prune_site(root, keep_sessions=1), [previous.name])
            self.assertTrue(current.is_file())

    def test_wrong_year_is_not_a_price_source(self):
        hist = {"2026-01-02": {"tag": "2jan", "spot": 155}}
        self.assertIsNone(get_spot_record(hist, ref_date="2027-01-02", ref_tag="2jan"))

    def test_corrupt_history_cannot_be_overwritten(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp, "spots.json")
            p.write_text("{")
            with self.assertRaises(ValueError):
                upsert_spot_history(str(p), "2026-12-16", "16dez", 161.05)
            self.assertEqual(p.read_text(), "{")

    def test_previous_values_preserved_on_manual_revision(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp, "spots.json")
            for value in (161.00, 161.05, 161.05):
                upsert_spot_history(str(p), "2026-12-16", "16dez", value)
            row = json.loads(p.read_text())["2026-12-16"]
            self.assertEqual(row["spot"], 161.05)
            self.assertEqual([r["spot"] for r in row["revisions"]], [161.00])
