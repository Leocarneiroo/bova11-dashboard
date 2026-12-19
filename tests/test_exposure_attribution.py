import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bova11_attribution as attr


def contract(ticker="C100", side="call", expiry="2026-12-18", strike=100.0,
             oi=100.0, iv=0.20, spot=100.0, session="2026-12-15", **extra):
    gamma = extra.pop("gamma", None)
    t = max((attr.date.fromisoformat(expiry) - attr.date.fromisoformat(session)).days, 0) / 365.0
    if gamma is None and iv is not None:
        gamma = attr.bs_gamma(spot, strike, iv, t)
    record = {
        "ticker": ticker, "side": side, "expiry_date": expiry, "strike": strike,
        "oi": oi, "iv": iv, "gamma": gamma,
        "delta": attr.bs_delta(spot, strike, iv, t, side) if iv is not None else None,
        "theta": -0.01, "vega": 0.1,
    }
    record.update(extra)
    return record


class AttributionReconciliationTests(unittest.TestCase):
    def test_oi_only_change_attributes_to_oi_and_reconciles(self):
        prev = [contract(oi=100)]
        curr = [contract(oi=150)]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-15",
            metric="gex_brl_per_1pct",
        )
        self.assertTrue(result["complete"])
        contrib = result["common"]["contributions"]
        self.assertAlmostEqual(contrib["spot"], 0.0, places=9)
        self.assertAlmostEqual(contrib["iv"], 0.0, places=9)
        self.assertAlmostEqual(contrib["time"], 0.0, places=9)
        self.assertGreater(contrib["oi"], 0.0)
        rec = result["reconciliation"]
        self.assertLess(abs(rec["difference"]), 0.01)
        self.assertTrue(rec["reconciled"])
        self.assertEqual(result["entries"]["count"], 0)
        self.assertEqual(result["exits"]["count"], 0)
        self.assertLess(abs(result["residuals"]["model"]), 1e-6)

    def test_shapley_averages_24_orders_and_sums_for_interaction(self):
        # f(spot, iv) = 100 * spot * iv, sem efeito dos demais fatores.
        def value(subset):
            spot = 110.0 if "spot" in subset else 100.0
            iv = 0.25 if "iv" in subset else 0.20
            return 100.0 * spot * iv

        result = attr.shapley_contributions(("spot", "oi", "iv", "time"), value)
        self.assertEqual(result["orders"], 24)
        contrib = result["contributions"]
        # Média das marginais nas 24 ordens: spot 200/250 -> 225; IV 500/550 -> 525.
        self.assertAlmostEqual(contrib["spot"], 225.0)
        self.assertAlmostEqual(contrib["iv"], 525.0)
        self.assertAlmostEqual(contrib["oi"], 0.0)
        self.assertAlmostEqual(contrib["time"], 0.0)
        # Interação spot/IV = (110*0.25 - 100*0.20) - marginais isoladas.
        total = result["full"] - result["base"]
        self.assertAlmostEqual(total, contrib["spot"] + contrib["iv"])

    def test_spot_iv_time_repricing_reconciles_with_bs(self):
        prev = [contract(oi=100, iv=0.20, spot=100.0)]
        curr = [contract(oi=120, iv=0.25, spot=103.0, session="2026-12-16")]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=103.0,
            session_d1="2026-12-15", session_d="2026-12-16",
            metric="gex_brl_per_1pct",
        )
        self.assertTrue(result["complete"])
        rec = result["reconciliation"]
        self.assertLess(abs(rec["difference"]), 0.01)
        contrib = result["common"]["contributions"]
        self.assertEqual(set(contrib), {"spot", "oi", "iv", "time"})
        self.assertTrue(all(v is not None for v in contrib.values()))
        self.assertEqual(result["common"]["orders"], 24)
        self.assertEqual(len(result["common"]["states"]), 16)
        self.assertLess(abs(result["residuals"]["model"]), 0.01)

    def test_missing_expiry_counts_as_exit_and_entries_separately(self):
        prev = [
            contract("C100", "call", "2026-12-18", 100.0, oi=100, spot=100.0),
            contract("C110", "call", "2026-12-18", 110.0, oi=80, spot=100.0),
            contract("P100", "put", "2026-12-18", 100.0, oi=60, spot=100.0),
        ]
        curr = [
            contract("C100", "call", "2026-12-18", 100.0, oi=100, spot=100.0),
            contract("C120", "call", "2027-01-15", 120.0, oi=50, spot=100.0),
        ]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-15",
        )
        self.assertTrue(result["complete"])
        self.assertEqual(result["exits"]["count"], 2)
        self.assertEqual(result["entries"]["count"], 1)
        rec = result["reconciliation"]
        self.assertLess(abs(rec["difference"]), 0.01)
        self.assertNotEqual(rec["universe_change"], 0.0)
        # A expiração ausente não contamina a carteira comum.
        self.assertEqual(result["common"]["count"], 1)

    def test_collection_failure_invalidates_complete_attribution(self):
        prev = [contract(oi=100)]
        curr = [contract(oi=120)]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-16",
            previous_complete=False,
        )
        self.assertFalse(result["complete"])
        self.assertFalse(result["reconciliation"]["reconciled"])
        self.assertIn("Falha de coleta", result["reason"])
        result_failed = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-16",
            failed_expiries=["18 dez Mensal"],
        )
        self.assertFalse(result_failed["complete"])
        self.assertIn("18 dez Mensal", result_failed["reason"])

    def test_weight_and_loading_change_goes_to_separate_bridge(self):
        prev = [contract(oi=100, gamma=0.02)]
        curr = [contract(oi=100, gamma=0.02)]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-15",
            weights_d1={"call": 1.0, "put": -1.0},
            weights_d={"call": 2.0, "put": -1.0},
            loading_d1=1.0, loading_d=1.0,
        )
        self.assertTrue(result["complete"])
        self.assertNotEqual(result["bridge"]["weights"], 0.0)
        self.assertLess(abs(result["reconciliation"]["difference"]), 0.01)
        # Mudança de peso não contamina os fatores Shapley (convenção fixa D-1).
        self.assertAlmostEqual(result["common"]["contributions"]["oi"], 0.0, places=9)

    def test_missing_iv_in_common_book_keeps_attribution_unavailable(self):
        prev = [contract(oi=100)]
        curr = [contract(oi=120, iv=None)]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-15",
        )
        self.assertFalse(result["complete"])
        self.assertIn("IV", result["reason"])

    def test_normalization_converts_percent_iv_and_rejects_invalid(self):
        record = attr.normalize_record({
            "ticker": "C100", "side": "call", "expiry": "18 dez Mensal",
            "strike": 100, "oi": 10, "iv_pct": 25.0,
        }, session_date="2026-12-15")
        self.assertEqual(record["side"], "call")
        self.assertAlmostEqual(record["iv"], 0.25)
        self.assertIsNone(attr.normalize_record({"side": "call", "strike": "-", "expiry_date": "2026-12-18"}))

    def test_insights_page_renders_complete_and_unavailable_attribution(self):
        import bova11_insights_auto as insights
        prev = [contract(oi=100, spot=100.0)]
        curr = [contract(oi=150, spot=100.0)]
        result = attr.attribute_daily(
            prev, curr, spot_d1=100.0, spot_d=100.0,
            session_d1="2026-12-15", session_d="2026-12-15",
        )
        html = insights.render_attribution_html(result)
        for text in ("Atribuição diária", "Spot", "OI", "IV", "Tempo",
                     "Entradas confirmadas", "Saídas confirmadas",
                     "Resíduo de modelo", "Resíduo de fonte", "Reconciliado"):
            self.assertIn(text, html)
        self.assertNotIn("NaN", html)
        unavailable = insights.render_attribution_html({
            "complete": False, "reason": "Falha de coleta: teste",
            "reconciliation": {"reconciled": False},
        })
        self.assertIn("Atribuição completa indisponível", unavailable)
        self.assertIn("Falha de coleta", unavailable)
        self.assertEqual(insights.render_attribution_html(None), "")


if __name__ == "__main__":
    unittest.main()
