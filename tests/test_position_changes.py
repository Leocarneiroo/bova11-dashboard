import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bova11_position_changes as pc


def rec(side="call", expiry="2027-01-15", strike=100.0, oi=100.0, ticker=None,
        gamma=0.02, bid=None, ask=None, delta=0.5, oi_d1=None, oi_change=None):
    return {
        "ticker": ticker or f"{side}{expiry}{strike:g}",
        "side": side, "expiry_date": expiry, "strike": strike,
        "oi": oi, "gamma": gamma, "delta": delta,
        "bid": bid, "ask": ask,
        "oi_d1": oi_d1, "oi_change": oi_change,
    }


class RolloverTests(unittest.TestCase):
    def test_missing_prior_is_not_observed_zero(self):
        previous = [rec("call", "2026-12-18", 100, oi=100)]
        current = [rec("call", "2026-12-18", 100, oi=0),
                   rec("call", "2027-01-15", 100, oi=100)]
        self.assertEqual(pc.rollover_candidates(previous, current)["candidates"], [])

    def test_reduction_500k_and_increase_450k_caps_at_90_percent(self):
        prev = [rec("call", "2026-12-18", 100, oi=600_000)]
        curr = [
            rec("call", "2026-12-18", 100, oi=100_000),
            rec("call", "2027-01-15", 100, oi=450_000),
        ]
        prev.extend(dict(r, oi=0) for r in curr if r["expiry_date"] > "2026-12-18")
        result = pc.rollover_candidates(prev, curr, forward=100.0, session_date="2026-12-16")
        self.assertEqual(len(result["candidates"]), 1)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["quantity"], 450_000)
        self.assertAlmostEqual(candidate["reduction_fraction"], 0.90)
        self.assertEqual(candidate["strike_shift"], 0)
        self.assertLessEqual(candidate["quantity"], 500_000)
        self.assertIn("não identifica", result["hypothesis"])

    def test_priority_same_strike_then_forward_distance_then_nearest_expiry(self):
        prev = [rec("call", "2026-12-18", 100, oi=100)]
        curr = [
            rec("call", "2026-12-18", 100, oi=0),
            rec("call", "2027-01-15", 110, oi=40),
            rec("call", "2027-01-15", 100, oi=25),
            rec("call", "2027-02-19", 100, oi=35),
            rec("call", "2027-01-15", 105, oi=10),
        ]
        prev.extend(dict(r, oi=0) for r in curr if r["expiry_date"] > "2026-12-18")
        result = pc.rollover_candidates(prev, curr, forward=100.0, session_date="2026-12-16")
        ordered = [(c["destination_expiry"], c["destination_strike"], c["quantity"]) for c in result["candidates"]]
        # Mesmo strike primeiro; depois menor distância ao forward; empate decide prazo mais próximo.
        self.assertEqual(ordered[0], ("2027-01-15", 100.0, 25))
        self.assertEqual(ordered[1], ("2027-02-19", 100.0, 35))
        self.assertEqual(ordered[2], ("2027-01-15", 105.0, 10))
        self.assertEqual(ordered[3], ("2027-01-15", 110.0, 30))

    def test_two_origins_competing_for_one_destination_consume_balance_once(self):
        prev = [
            rec("call", "2026-12-18", 100, oi=100),
            rec("call", "2026-12-18", 105, oi=80),
        ]
        curr = [
            rec("call", "2026-12-18", 100, oi=40),   # redução 60
            rec("call", "2026-12-18", 105, oi=0),    # redução 80
            rec("call", "2027-01-15", 100, oi=50),   # aumento 50
        ]
        prev.extend(dict(r, oi=0) for r in curr if r["expiry_date"] > "2026-12-18")
        result = pc.rollover_candidates(prev, curr, forward=100.0, session_date="2026-12-16")
        allocated = sum(c["quantity"] for c in result["candidates"])
        self.assertEqual(allocated, 50)
        self.assertLessEqual(allocated, 50)
        for candidate in result["candidates"]:
            self.assertLessEqual(candidate["quantity"], candidate["destination_increase"])

    def test_expired_series_does_not_become_candidate(self):
        prev = [rec("put", "2026-12-16", 100, oi=100)]
        curr = [
            rec("put", "2026-12-16", 100, oi=20),
            rec("put", "2027-01-15", 100, oi=50),
        ]
        prev.extend(dict(r, oi=0) for r in curr if r["expiry_date"] > "2026-12-18")
        result = pc.rollover_candidates(prev, curr, forward=100.0, session_date="2026-12-16")
        self.assertEqual(result["candidates"], [])


class WallAndSurpriseTests(unittest.TestCase):
    def test_walls_by_oi_and_exposure_are_separate_and_tie_is_deterministic(self):
        rows = [
            rec("call", "2026-12-18", 100, oi=1000, gamma=0.001),
            rec("call", "2026-12-18", 105, oi=1000, gamma=0.001),
            rec("call", "2026-12-18", 110, oi=500, gamma=0.10),
        ]
        walls = pc.aggregate_walls(rows, spot=101.0, session_date="2026-12-16")
        call = walls["by_side"]["call"]
        self.assertEqual(call["by_oi"]["strike"], 100.0)  # empate: mais próximo do spot
        self.assertEqual(call["by_oi"]["tied_strikes"], [100.0, 105.0])
        self.assertEqual(call["by_exposure"]["strike"], 110.0)
        self.assertNotEqual(call["by_oi"]["strike"], call["by_exposure"]["strike"])

    def test_wall_persistence_resets_on_session_gap_and_measures_speed(self):
        def session(day, strike_oi, gamma=0.02, spot=100.0):
            rows = [
                rec("call", "2027-01-15", 100, oi=strike_oi, gamma=gamma),
                rec("call", "2027-01-15", 105, oi=100, gamma=gamma),
            ]
            return {"date": day, "spot": spot, "records": rows}

        history = [
            session("2026-12-14", 1000),
            session("2026-12-15", 1200),
            session("2026-12-16", 1400),
        ]
        result = pc.wall_persistence(history, side="call", wall_type="oi")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["consecutive_sessions"], 3)
        self.assertAlmostEqual(result["speed_brl_per_session"], (1400 - 1000) * 0.02 * 100 ** 2 * 0.01 / 2)
        self.assertEqual(result["distance_abs"], 0.0)
        gapped = history[:1] + history[2:]
        result_gap = pc.wall_persistence(gapped, side="call", wall_type="oi")
        self.assertEqual(result_gap["consecutive_sessions"], 1)
        self.assertEqual(result_gap["reset_reason"], "lacuna")

    def test_oi_surprise_uses_median_mad_and_returns_nd_for_zero_mad_or_short_window(self):
        history = [10, 12, 11, 13, 12]  # mediana 12, MAD 1
        result = pc.oi_surprise(16, history)
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["median"], 12.0)
        self.assertAlmostEqual(result["mad"], 1.0)
        self.assertAlmostEqual(result["score"], 0.6745 * 4.0)
        self.assertEqual(pc.oi_surprise(16, [12, 12, 12, 12, 12])["status"], "N/D")
        self.assertEqual(pc.oi_surprise(16, [12, 12])["status"], "N/D")

    def test_comparable_surprise_separates_side_tenor_and_forward_distance(self):
        current = [{
            "ticker": "C100-27", "side": "call", "expiry_date": "2027-01-15",
            "strike": 100.0, "delta_oi": 500.0, "forward": 100.0,
        }]
        history = {
            "2026-12-10": [
                {"side": "call", "expiry_date": "2027-01-14", "strike": 100.0, "delta_oi": 10.0, "forward": 100.0},
                {"side": "put", "expiry_date": "2027-01-14", "strike": 100.0, "delta_oi": 999.0, "forward": 100.0},
                {"side": "call", "expiry_date": "2027-01-14", "strike": 150.0, "delta_oi": 999.0, "forward": 100.0},
            ],
            "2026-12-11": [
                {"side": "call", "expiry_date": "2027-01-15", "strike": 100.0, "delta_oi": 14.0, "forward": 100.0},
            ],
            "2026-12-12": [
                {"side": "call", "expiry_date": "2027-01-15", "strike": 100.0, "delta_oi": 12.0, "forward": 100.0},
            ],
            "2026-12-13": [
                {"side": "call", "expiry_date": "2027-01-15", "strike": 100.0, "delta_oi": 16.0, "forward": 100.0},
            ],
            "2026-12-14": [
                {"side": "call", "expiry_date": "2027-01-15", "strike": 100.0, "delta_oi": 13.0, "forward": 100.0},
            ],
            "2026-12-15": [
                {"side": "call", "expiry_date": "2027-01-15", "strike": 100.0, "delta_oi": 15.0, "forward": 100.0},
            ],
        }
        surprises = pc.build_oi_surprises(current, history, session_date="2026-12-16")
        self.assertEqual(len(surprises), 1)
        item = surprises[0]
        self.assertEqual(item["status"], "ok")
        self.assertEqual(item["window"], 5)  # apenas os 5 comparáveis; 999 não entram
        self.assertAlmostEqual(item["median"], 14.0)


class LiquidityAndPinRiskTests(unittest.TestCase):
    def test_unilateral_quote_is_not_zero_spread_and_crossed_is_flagged(self):
        rows = [
            rec("call", "2026-12-18", 100, oi=60, bid=1.0, ask=None),
            rec("call", "2026-12-18", 105, oi=40, bid=2.0, ask=1.5),
            rec("put", "2026-12-18", 100, oi=100, bid=1.0, ask=1.2),
        ]
        info = pc.liquidity_summary(rows, session_date="2026-12-16")
        by_ticker = {c["ticker"]: c for c in info["contracts"]}
        unilateral = by_ticker["CALL2026-12-18100"]
        self.assertEqual(unilateral["status"], "unilateral")
        self.assertIsNone(unilateral["spread_pct"])
        crossed = by_ticker["CALL2026-12-18105"]
        self.assertEqual(crossed["status"], "cruzada")
        self.assertTrue(crossed["crossed"])
        self.assertIsNone(crossed["spread_pct"])
        bilateral = by_ticker["PUT2026-12-18100"]
        self.assertEqual(bilateral["status"], "bilateral")
        self.assertAlmostEqual(bilateral["spread_pct"], 0.2 / 1.1 * 100)
        summary = info["summary"]
        self.assertAlmostEqual(summary["quoted_oi_fraction"], 100 / 200)
        self.assertEqual(summary["unilateral_count"], 1)
        self.assertEqual(summary["crossed_count"], 1)

    def test_liquidity_daily_change_and_quoted_fraction(self):
        prev = [
            rec("call", "2026-12-18", 100, oi=100, bid=1.0, ask=1.4),
            rec("put", "2026-12-18", 100, oi=100, bid=None, ask=1.0),
        ]
        curr = [
            rec("call", "2026-12-18", 100, oi=120, bid=1.0, ask=1.2),
            rec("put", "2026-12-18", 100, oi=80, bid=1.0, ask=1.1),
        ]
        info = pc.liquidity_summary(curr, prev, session_date="2026-12-16",
                                    previous_session_date="2026-12-15")
        self.assertIsNotNone(info["change_vs_previous"])
        change = info["change_vs_previous"]
        self.assertLess(change["spread_pct_median_change_pp"], 0.0)
        self.assertGreater(change["quoted_oi_fraction_change_pp"], 0.0)
        by_ticker = {c["ticker"]: c for c in info["contracts"]}
        self.assertEqual(by_ticker["CALL2026-12-18100"]["oi_change_daily"], 20)
        self.assertAlmostEqual(by_ticker["CALL2026-12-18100"]["spread_change_pp"],
                               (0.2 / 1.1 * 100) - (0.4 / 1.2 * 100))

    def test_pin_risk_oi_fraction_gross_gamma_band_and_validation(self):
        rows = [
            rec("call", "2026-12-18", 99, oi=100, gamma=0.02),
            rec("put", "2026-12-18", 101, oi=100, gamma=0.01),
            rec("call", "2026-12-18", 105, oi=800, gamma=0.05),
        ]
        result = pc.pin_risk(rows, spot=100.0, session_date="2026-12-16")
        # Intervalo local entre strikes ao redor do spot 100: |99-101| = 2.
        self.assertAlmostEqual(result["strike_interval"], 2.0)
        self.assertAlmostEqual(result["band_lower"], 98.0)
        self.assertAlmostEqual(result["band_upper"], 102.0)
        self.assertAlmostEqual(result["oi_fraction"], 200 / 1000)
        self.assertAlmostEqual(result["gross_gamma_oi_band"], 100 * 0.02 + 100 * 0.01)
        self.assertAlmostEqual(result["gross_gamma_share"], 3.0 / (3.0 + 800 * 0.05))
        self.assertEqual(result["dominant_strike"], 105.0)
        self.assertAlmostEqual(result["distance_to_dominant_strike"], 5.0)
        self.assertFalse(result["is_probability"])
        validation = pc.historical_band_frequency([True, False, True], min_obs=20)
        self.assertFalse(validation["validated"])
        self.assertIsNone(validation["frequency"])
        validated = pc.historical_band_frequency([True] * 15 + [False] * 5, min_obs=20)
        self.assertTrue(validated["validated"])
        self.assertAlmostEqual(validated["frequency"], 0.75)

    def test_pin_risk_by_expiry_keeps_expirations_separate(self):
        rows = [
            rec("call", "2026-12-18", 100, oi=100, gamma=0.02),
            rec("put", "2027-01-15", 100, oi=100, gamma=0.02),
        ]
        result = pc.pin_risk_by_expiry(rows, spot=100.0, session_date="2026-12-16")
        self.assertEqual(set(result), {"2026-12-18", "2027-01-15"})
        self.assertEqual(result["2026-12-18"]["status"], "N/D")  # 1 strike não define intervalo

    def test_pages_render_position_sections_without_nan(self):
        import tempfile
        import bova11_chain_oi_changes as chain
        import bova11_gravity as gravity
        import bova11_max_pain as max_pain
        import bova11_oi_stats_light as oi_stats

        current = [
            rec("call", "2026-12-18", 100, oi=100, gamma=0.02, bid=1.0, ask=1.2),
            rec("call", "2027-01-15", 100, oi=80, gamma=0.02, bid=1.0, ask=1.2),
            rec("put", "2026-12-18", 100, oi=60, gamma=0.02, bid=1.0, ask=1.0),
        ]
        prior = [
            rec("call", "2026-12-18", 100, oi=500, gamma=0.02, bid=1.0, ask=1.2),
            rec("call", "2027-01-15", 100, oi=0, gamma=0.02, bid=1.0, ask=1.2),
            rec("put", "2026-12-18", 100, oi=60, gamma=0.02, bid=1.0, ask=1.0),
        ]
        rows = [{
            "ticker": "CALL2026-12-18100", "side": "call", "expiry": "18 dez Mensal",
            "expiry_date": "2026-12-18", "strike": 100.0, "oi_d1": 500.0, "oi_d": 100.0,
            "oi_change": -400.0, "comparison_status": "comum",
            "quote_quality": "boa", "spread_pct": 18.18,
        }]
        analysis = chain.build_position_analysis(current, prior, "2026-12-16", "2026-12-15")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "chain.html"
            chain.render_html(rows, {"current": "2026-12-16", "previous": "2026-12-15"},
                              str(output), analysis=analysis)
            html = output.read_text(encoding="utf-8")
        for text in ("Rolagem possível", "sem atribuição de identidade",
                     "Liquidez e spread", "Cotação unilateral não é spread zero",
                     "Surpresa de ΔOI"):
            self.assertIn(text, html)
        self.assertNotIn("NaN", html)

        walls = pc.aggregate_walls(current, spot=100.0, session_date="2026-12-16")
        pin = pc.pin_risk(current, spot=100.0, session_date="2026-12-16")
        liq = pc.liquidity_summary(current, session_date="2026-12-16")["summary"]
        g_html = gravity._position_section_html(
            gravity.FullAnalysis(label="18 Dez — Mensal", spot=100.0, walls=walls,
                                 pin_risk=pin, liquidity=liq))
        m_html = max_pain._position_section_html(
            max_pain.ExpirationAnalysis(label="18 Dez — Mensal", exp_date="2026-12-18",
                                        exp_type="Mensal", dte=2, max_pain=100.0,
                                        spot=100.0, walls=walls, pin_risk=pin, liquidity=liq))
        o_html = oi_stats._position_cards_html(
            oi_stats.ExpResult(label="18 Dez — Mensal", exp_date="2026-12-18",
                               exp_type="Mensal", dte=2, walls=walls, pin_risk=pin,
                               liquidity=liq))
        for snippet in (g_html, m_html, o_html):
            self.assertIn("Paredes", snippet)
            self.assertIn("Pin risk", snippet)
            self.assertIn("não é probabilidade", snippet)
            self.assertIn("Spread mediano", snippet)
            self.assertNotIn("NaN", snippet)
            self.assertNotIn("N/D%", snippet)


if __name__ == "__main__":
    unittest.main()
