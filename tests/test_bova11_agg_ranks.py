import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bova11_auto as auto


def _diff(value, base):
    return None if value is None or base is None else value - base


def _strike(s, *, co2=0, po2=0, co1=0, po1=0, cv=0, pv=0, cv1=0, pv1=0):
    tv = None if cv is None or pv is None else cv + pv
    tv1 = None if cv1 is None or pv1 is None else cv1 + pv1
    return {
        "s": s,
        "cv": cv, "pv": pv, "cv1": cv1, "pv1": pv1,
        "co2": co2, "po2": po2, "co1": co1, "po1": po1,
        "dcv": _diff(cv, cv1),
        "dpv": _diff(pv, pv1),
        "dtv": _diff(tv, tv1),
        "dco": _diff(co2, co1),
        "dpo": _diff(po2, po1),
        "tv1": tv1,
        "c_iv2": None, "c_iv1": None, "p_iv2": None, "p_iv1": None,
        "dc_gamma": None, "dp_gamma": None,
        "dc_delta": None, "dp_delta": None,
        "dc_vega": None, "dp_vega": None,
        "dc_theta": None, "dp_theta": None,
    }


def _exp(name, strikes):
    return {"name": name, "strikes": strikes}


class AggRanksPartialTests(unittest.TestCase):
    def test_new_expiry_without_d1_keeps_partial_d1_and_delta_labeled(self):
        all_data = {
            "V1": _exp("15 jan Mensal", [_strike(
                100, co2=15, po2=12, co1=10, po1=8, cv=5, pv=4, cv1=3, pv1=2,
            )]),
            "V2": _exp("19 fev Mensal", [_strike(
                100, co2=20, po2=30, co1=None, po1=None, cv=7, pv=8, cv1=None, pv1=None,
            )]),
        }
        vencimentos = [
            {"key": "V1", "name": "15 jan Mensal"},
            {"key": "V2", "name": "19 fev Mensal"},
        ]

        rows = auto.build_agg_ranks(all_data, vencimentos)

        self.assertEqual(len(rows), 1)
        row = rows[0]
        # D totals remain complete across every expiration that lists the strike.
        self.assertEqual(row["co2"], 35)
        self.assertEqual(row["po2"], 42)
        self.assertEqual(row["cv"], 12)
        self.assertEqual(row["pv"], 12)
        # D-1 and deltas are partial sums over the expirations with base D-1.
        self.assertEqual(row["co1"], 10)
        self.assertEqual(row["po1"], 8)
        self.assertEqual(row["cv1"], 3)
        self.assertEqual(row["pv1"], 2)
        self.assertEqual(row["dco"], 5)
        self.assertEqual(row["dpo"], 4)
        self.assertEqual(row["dcv"], 2)
        self.assertEqual(row["dpv"], 2)
        self.assertEqual(row["dtv"], 4)
        self.assertEqual(row["tv1"], 5)
        self.assertTrue(row["d1_partial"])
        self.assertTrue(row["delta_partial"])
        self.assertTrue(row["partial"])
        self.assertEqual(row["d1_missing"], ["19 fev Mensal"])
        self.assertEqual(row["delta_missing"], ["19 fev Mensal"])
        self.assertEqual(row["n_venc"], 2)

    def test_complete_base_is_not_flagged_partial(self):
        all_data = {
            "V1": _exp("15 jan Mensal", [_strike(
                100, co2=15, po2=12, co1=10, po1=8, cv=5, pv=4, cv1=3, pv1=2,
            )]),
            "V2": _exp("22 jan W3", [_strike(
                100, co2=20, po2=30, co1=12, po1=20, cv=7, pv=8, cv1=6, pv1=7,
            )]),
        }
        vencimentos = [
            {"key": "V1", "name": "15 jan Mensal"},
            {"key": "V2", "name": "22 jan W3"},
        ]

        row = auto.build_agg_ranks(all_data, vencimentos)[0]

        self.assertEqual(row["co1"], 22)
        self.assertEqual(row["dco"], 13)
        self.assertEqual(row["dtv"], 6)
        self.assertFalse(row["d1_partial"])
        self.assertFalse(row["delta_partial"])
        self.assertFalse(row["partial"])
        self.assertEqual(row["d1_missing"], [])
        self.assertEqual(row["delta_missing"], [])

    def test_no_d1_base_keeps_fields_null_and_not_zero(self):
        all_data = {
            "V1": _exp("19 fev Mensal", [_strike(
                100, co2=20, po2=30, co1=None, po1=None, cv=7, pv=8, cv1=None, pv1=None,
            )]),
        }
        vencimentos = [{"key": "V1", "name": "19 fev Mensal"}]

        row = auto.build_agg_ranks(all_data, vencimentos)[0]

        self.assertEqual(row["co2"], 20)
        self.assertEqual(row["cv"], 7)
        for field in ("co1", "po1", "cv1", "pv1", "dco", "dpo", "dcv", "dpv", "dtv", "tv1"):
            self.assertIsNone(row[field], field)
        self.assertTrue(row["d1_partial"])
        self.assertTrue(row["delta_partial"])
        self.assertEqual(row["d1_missing"], ["19 fev Mensal"])


if __name__ == "__main__":
    unittest.main()
