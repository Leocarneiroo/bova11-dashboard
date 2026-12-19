import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_feature_build as features
import bova11_iv_surface as ivs
import bova11_shared as shared


def paired_row(strike, exp_date, call_ticker="BOVAL100", put_ticker="BOVAX100",
               call_iv=None, put_iv=None, call_bid=0.0, call_ask=0.0,
               put_bid=0.0, put_ask=0.0, **overrides):
    row = {
        "strike": float(strike),
        "exp_date": exp_date,
        "call_ticker": call_ticker,
        "put_ticker": put_ticker,
        "call_oi": 100.0,
        "put_oi": 100.0,
        "call_iv": call_iv,
        "put_iv": put_iv,
        "call_bid": call_bid,
        "call_ask": call_ask,
        "put_bid": put_bid,
        "put_ask": put_ask,
    }
    row.update(overrides)
    return row


class GreeksAndInversionTests(unittest.TestCase):
    def test_percent_iv_below_three_and_unverified_xlsx(self):
        row = paired_row(100, "2027-01-08", call_iv=1.5,
                         put_xlsx_quote={"side": "put", "iv": 20})
        result = ivs.build_iv_surface([row], session_date="2026-12-17", spot=100)
        by_side = {r["side"]: r["iv"] for r in result["records"]}
        self.assertEqual(by_side, {"call": 0.015, "put": None})

    def test_previous_requires_matching_expiry_and_earlier_date(self):
        for expiry, day in [("2027-01-09", "2026-12-16"), ("2027-01-08", "2026-12-18")]:
            prior = ivs.build_iv_surface([paired_row(100, expiry, call_iv=20)],
                                         session_date=day, spot=100)
            result = ivs.build_iv_surface([paired_row(100, "2027-01-08")],
                                          session_date="2026-12-17", spot=100,
                                          previous_records=prior, atm_change=0.01)
            self.assertTrue(all(r["iv"] is None for r in result["records"]))

    def test_synthetic_20pct_iv_recovery_liquid_atm(self):
        spot = strike = 100.0
        t = 30 / 365.0
        r = 0.05
        price = shared.bs_price(spot, strike, 0.20, t, "call", r, 0.0)
        iv = ivs.implied_volatility(price, spot, strike, t, "call", r=r, q=0.0)
        self.assertIsNotNone(iv)
        self.assertLess(abs(iv - 0.20), 0.0001)
        put_price = shared.bs_price(spot, strike, 0.20, t, "put", r, 0.0)
        put_iv = ivs.implied_volatility(put_price, spot, strike, t, "put", r=r, q=0.0)
        self.assertLess(abs(put_iv - 0.20), 0.0001)

        # Pela superfície: oferta líquida ATM (spread ~2%) vira IV por bissecção.
        bid, ask = price * 0.99, price * 1.01
        surface = ivs.build_iv_surface(
            [paired_row(100, "2027-01-16", call_bid=bid, call_ask=ask)],
            session_date="2026-12-17", spot=spot, rate=r, q=0.0,
            exercise_style="european",
        )
        call = next(c for c in surface["records"] if c["side"] == "call")
        self.assertIsNotNone(call["iv"])
        self.assertLess(abs(call["iv"] - 0.20), 0.0002)
        self.assertEqual(call["iv_method"], ivs.METHOD_INVERSION)
        self.assertEqual(call["iv_origin"], ivs.RECALCULATED)
        self.assertTrue(call["iv_reliable"])
        self.assertFalse(call["iv_observed"])

    def test_bsm_greeks_match_finite_differences_and_shared_helpers(self):
        spot, strike, sigma, t, r, q = 100.0, 100.0, 0.20, 30 / 365.0, 0.05, 0.01
        greeks = ivs.bs_greeks(spot, strike, sigma, t, "call", r, q)
        price = lambda s=spot, v=sigma, tt=t: shared.bs_price(s, strike, v, tt, "call", r, q)
        h = 1e-3
        fd_delta = (price(s=spot + h) - price(s=spot - h)) / (2 * h)
        fd_gamma = (price(s=spot + h) - 2 * price() + price(s=spot - h)) / (h * h)
        hv = 1e-5
        fd_vega = (price(v=sigma + hv) - price(v=sigma - hv)) / (2 * hv)
        fd_delta_up = (shared.bs_price(spot + h, strike, sigma + hv, t, "call", r, q)
                       - shared.bs_price(spot - h, strike, sigma + hv, t, "call", r, q)) / (2 * h)
        fd_delta_down = (shared.bs_price(spot + h, strike, sigma - hv, t, "call", r, q)
                         - shared.bs_price(spot - h, strike, sigma - hv, t, "call", r, q)) / (2 * h)
        fd_vanna = (fd_delta_up - fd_delta_down) / (2 * hv)
        ht = 1e-5
        fd_theta = -(price(tt=t + ht) - price(tt=t - ht)) / (2 * ht * 365.0)
        self.assertAlmostEqual(greeks["delta"], fd_delta, places=6)
        self.assertAlmostEqual(greeks["gamma"], fd_gamma, delta=2e-4)
        self.assertAlmostEqual(greeks["vega"], fd_vega, places=6)
        self.assertAlmostEqual(greeks["vanna"], fd_vanna, delta=1e-4)
        self.assertAlmostEqual(greeks["theta"], fd_theta, delta=1e-4)
        self.assertAlmostEqual(greeks["vega"], shared.bs_vega(spot, strike, sigma, t, r, q), places=10)
        self.assertAlmostEqual(greeks["vanna"], shared.bs_vanna(spot, strike, sigma, t, r, q), places=10)
        self.assertAlmostEqual(greeks["charm"], shared.bs_charm_delta(spot, strike, sigma, t, r, q, option_type="call"), places=10)
        self.assertEqual(greeks["theta"], shared.bs_theta_per_day(spot, strike, sigma, t, "call", r, q))
        self.assertAlmostEqual(greeks["charm_daily"], greeks["charm"] / 365.0)

    def test_crr_sensitivities_converge_for_call_without_distributions(self):
        args = (100, 100, 0.20, 0.25, "call", 0.05)
        crr = ivs.binomial_greeks(*args, steps=200)
        european = ivs.bs_greeks(*args)
        for field in ("gamma", "delta", "theta", "vega", "charm", "charm_daily", "vanna"):
            with self.subTest(field=field):
                self.assertAlmostEqual(crr[field], european[field], delta=abs(european[field]) * .02)

    def test_binomial_american_converges_with_early_exercise(self):
        spot, strike, sigma, t, r = 100.0, 100.0, 0.30, 1.0, 0.05
        prices = [
            ivs.binomial_price(spot, strike, sigma, t, "put", r, 0.0,
                               steps=steps, american=True)
            for steps in (50, 100, 200, 400)
        ]
        self.assertTrue(all(p is not None for p in prices))
        self.assertLess(abs(prices[-1] - prices[-2]), 0.02)
        self.assertGreater(prices[-1], prices[0])
        european_put = shared.bs_price(spot, strike, sigma, t, "put", r, 0.0)
        self.assertGreater(prices[-1], european_put)
        # Call americana sem dividendo converge para europeia (sem exercício antecipado).
        american_call = ivs.binomial_price(spot, strike, sigma, t, "call", r, 0.0,
                                           steps=300, american=True)
        european_call = shared.bs_price(spot, strike, sigma, t, "call", r, 0.0)
        self.assertAlmostEqual(american_call, european_call, delta=0.05)
        greeks = ivs.calculate_greeks(spot, strike, sigma, t, "put", r=r, q=0.0,
                                      exercise_style="american", steps=40)
        self.assertEqual(greeks["method"], "binomial_crr_american")
        self.assertIsNotNone(greeks["delta"])
        self.assertIsNotNone(greeks["vega"])

    def test_unknown_style_only_allows_explicit_approximate_scenario(self):
        self.assertIsNone(ivs.calculate_greeks(
            100, 100, 0.20, 0.1, "call", exercise_style="unknown"
        ))
        approximate = ivs.calculate_greeks(
            100, 100, 0.20, 0.1, "call", exercise_style="unknown",
            allow_approximate=True,
        )
        self.assertIsNotNone(approximate)
        self.assertTrue(approximate["approximate"])
        self.assertIn("approximate", approximate["method"])
        self.assertEqual(approximate["exercise_style"], "unknown")

    def test_zero_maturity_crossed_quotes_out_of_bounds_and_wide_spread(self):
        result = ivs.invert_iv(5.0, 100.0, 100.0, 0.0, "call")
        self.assertIsNone(result["iv"])
        self.assertEqual(result["reason"], "prazo_zero")
        bounds = ivs.arbitrage_bounds(100, 100, 30 / 365, "call", 0.05, 0.0)
        self.assertIsNone(ivs.implied_volatility(bounds[0] - 1, 100, 100, 30 / 365, "call", r=0.05))
        self.assertIsNone(ivs.implied_volatility(1000, 100, 100, 30 / 365, "call", r=0.05))
        crossed = ivs.quote_metrics(2.0, 1.0)
        self.assertTrue(crossed["crossed"])
        self.assertFalse(crossed["acceptable"])
        wide = ivs.quote_metrics(1.0, 3.0, max_rel_spread=0.5)
        self.assertFalse(wide["acceptable"])
        # Superfície com prazo zero não quebra e não inventa IV.
        surface = ivs.build_iv_surface(
            [paired_row(100, "2026-12-17", call_bid=1.0, call_ask=1.05,
                        call_iv=20.0, put_iv=20.0)],
            session_date="2026-12-17", spot=100.0, exercise_style="european",
        )
        self.assertTrue(all(c["iv"] is None for c in surface["records"]))
        self.assertTrue(all(c["iv_reason"] == "prazo_zero" for c in surface["records"]))


class SurfaceHierarchyTests(unittest.TestCase):
    def test_preserves_valid_zero_greeks_and_recalculates_missing(self):
        rows = [paired_row(
            100, "2026-12-18",
            call_iv=20.0, put_iv=20.0,
            call_delta=0.0, call_gamma=0.0, call_theta=0.0, call_vega=0.0,
            put_delta=None, put_gamma=None, put_theta=None, put_vega=None,
        )]
        surface = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=100.0, rate=0.0,
            exercise_style="european",
        )
        call = next(c for c in surface["records"] if c["side"] == "call")
        put = next(c for c in surface["records"] if c["side"] == "put")
        # Zeros válidos do CSV são preservados, não sobrescritos pelo BSM.
        self.assertEqual((call["delta"], call["gamma"], call["theta"], call["vega"]),
                         (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(call["greek_sources"]["gamma"], "input")
        # Faltantes com IV confiável são recalculados para europeias.
        self.assertIsNotNone(put["delta"])
        self.assertGreater(put["gamma"], 0)
        self.assertEqual(put["greek_sources"]["delta"], "BSM")
        self.assertEqual(put["fields_origin"]["delta"], "recalculated")

        # Estilo desconhecido não recalcula faltantes sem cenário autorizado.
        unknown = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=100.0,
            exercise_style="unknown", allow_approximate=False,
        )
        put_unknown = next(c for c in unknown["records"] if c["side"] == "put")
        self.assertIsNone(put_unknown["delta"])
        self.assertIn("estilo_exercicio_desconhecido_sem_recalculo",
                      put_unknown["iv_caveats"])
        approx = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=100.0,
            exercise_style="unknown", allow_approximate=True,
        )
        put_approx = next(c for c in approx["records"] if c["side"] == "put")
        self.assertEqual(put_approx["scenario"], "approximate_style")
        self.assertEqual(put_approx["greek_sources"]["delta"], "BSM_APPROXIMATE")

    def test_iv_hierarchy_csv_xlsx_stale_and_inversion(self):
        rows = [
            paired_row(
                100, "2026-12-18", call_ticker="BOVAL100", put_ticker="BOVAX100",
                call_iv=25.0, put_iv=None,
                call_bid=1.0, call_ask=1.1,
                put_bid=2.0, put_ask=2.1,
                put_xlsx_quote={"side": "put", "trade_date": "2026-12-17", "iv": 30.0},
            ),
            paired_row(
                102, "2026-12-18", call_ticker="BOVAL102", put_ticker="BOVAX102",
                call_iv=None, put_iv=None,
                call_bid=0.0, call_ask=0.0,
                put_bid=0.0, put_ask=0.0,
                put_xlsx_quote={"side": "put", "trade_date": "2026-12-16", "iv": 35.0},
            ),
        ]
        surface = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=100.0,
            exercise_style="european",
        )
        by_key = {(c["strike"], c["side"]): c for c in surface["records"]}
        self.assertEqual(by_key[(100.0, "call")]["iv"], 0.25)
        self.assertEqual(by_key[(100.0, "call")]["iv_method"], ivs.METHOD_CSV)
        self.assertEqual(by_key[(100.0, "put")]["iv"], 0.30)
        self.assertEqual(by_key[(100.0, "put")]["iv_method"], ivs.METHOD_XLSX)
        self.assertEqual(by_key[(100.0, "put")]["iv_age_days"], 0)
        # XLSX de sessão anterior é rejeitado e não vira IV.
        stale = by_key[(102.0, "put")]
        self.assertIsNone(stale["iv"])
        self.assertIn("cotacao_xlsx_antiga", stale["iv_caveats"])

        crossed_surface = ivs.build_iv_surface(
            [paired_row(100, "2026-12-18", call_iv=20.0, call_bid=2.0, call_ask=1.0)],
            session_date="2026-12-17", spot=100.0, exercise_style="european",
        )
        call = next(c for c in crossed_surface["records"] if c["side"] == "call")
        self.assertIsNone(call["iv"])
        self.assertEqual(call["iv_reason"], "oferta_cruzada")

    def test_local_interpolation_five_reais_limit_and_wing_without_neighbors(self):
        rows = [
            paired_row(100, "2026-12-18", call_iv=20.0, put_iv=20.0),
            paired_row(102, "2026-12-18"),
            paired_row(104, "2026-12-18", call_iv=24.0, put_iv=24.0),
        ]
        surface = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=101.0,
            exercise_style="european",
        )
        mid = next(c for c in surface["records"]
                   if c["strike"] == 102.0 and c["side"] == "call")
        self.assertAlmostEqual(mid["iv"], 0.22)
        self.assertEqual(mid["iv_method"], ivs.METHOD_LOCAL)
        self.assertEqual(mid["iv_origin"], ivs.IMPUTED)
        self.assertFalse(mid["iv_reliable"])

        far = [
            paired_row(100, "2026-12-18", call_iv=20.0, put_iv=20.0),
            paired_row(105, "2026-12-18"),
            paired_row(110, "2026-12-18", call_iv=30.0, put_iv=30.0),
        ]
        far_surface = ivs.build_iv_surface(
            far, session_date="2026-12-17", spot=105.0,
            exercise_style="european",
        )
        missing = next(c for c in far_surface["records"]
                       if c["strike"] == 105.0 and c["side"] == "call")
        self.assertIsNone(missing["iv"])
        self.assertIn("vizinhos_acima_de_5_reais", missing["iv_caveats"])

        # Asa sem vizinho superior não extrapola.
        wing = [
            paired_row(100, "2026-12-18", call_iv=20.0, put_iv=20.0),
            paired_row(102, "2026-12-18"),
        ]
        wing_surface = ivs.build_iv_surface(
            wing, session_date="2026-12-17", spot=101.0,
            exercise_style="european",
        )
        wing_call = next(c for c in wing_surface["records"]
                         if c["strike"] == 102.0 and c["side"] == "call")
        self.assertIsNone(wing_call["iv"])
        self.assertIsNone(wing_call["iv_method"])

    def test_total_variance_flat_20pct_and_decreasing_variance_rejected(self):
        def expiry_row(exp_date, iv):
            return paired_row(100, exp_date, call_iv=iv, put_iv=iv)
        flat_rows = [
            expiry_row("2026-12-24", 20.0),
            paired_row(100, "2027-01-08"),
            expiry_row("2027-01-22", 20.0),
        ]
        surface = ivs.build_iv_surface(
            flat_rows, session_date="2026-12-17", spot=100.0,
            exercise_style="european",
        )
        middle = next(c for c in surface["records"]
                      if c["exp_date"] == "2027-01-08" and c["side"] == "call")
        self.assertIsNotNone(middle["iv"])
        self.assertAlmostEqual(middle["iv"], 0.20, places=6)
        self.assertEqual(middle["iv_method"], ivs.METHOD_VARIANCE)
        self.assertEqual(middle["iv_origin"], ivs.IMPUTED)
        self.assertEqual(middle["iv_age_days"], 0)

        decreasing = [
            expiry_row("2026-12-24", 50.0),
            paired_row(100, "2027-01-08"),
            expiry_row("2027-01-22", 10.0),
        ]
        dec_surface = ivs.build_iv_surface(
            decreasing, session_date="2026-12-17", spot=100.0,
            exercise_style="european",
        )
        dec_mid = next(c for c in dec_surface["records"]
                       if c["exp_date"] == "2027-01-08" and c["side"] == "call")
        self.assertIsNone(dec_mid["iv"])
        self.assertEqual(dec_mid["iv_reason"], "variancia_temporal_decrescente")

    def test_previous_surface_adjusted_and_absent_d_minus_one(self):
        prev_rows = [
            paired_row(100, "2026-12-24", call_iv=15.0, put_iv=15.0),
            paired_row(100, "2027-01-08", call_iv=20.0, put_iv=20.0),
        ]
        curr_rows = [
            paired_row(100, "2026-12-24", call_iv=16.0, put_iv=15.0),
            paired_row(100, "2027-01-08"),
        ]
        prev_surface = ivs.build_iv_surface(
            prev_rows, session_date="2026-12-16", spot=100.0,
            exercise_style="european",
        )
        current = ivs.build_iv_surface(
            curr_rows, session_date="2026-12-17", spot=100.0,
            exercise_style="european", previous_records=prev_surface,
        )
        restored = next(c for c in current["records"]
                        if c["exp_date"] == "2027-01-08" and c["side"] == "call")
        self.assertIsNotNone(restored["iv"])
        self.assertAlmostEqual(restored["iv"], 0.21, places=6)
        self.assertEqual(restored["iv_method"], ivs.METHOD_PREVIOUS)
        self.assertEqual(restored["iv_origin"], ivs.IMPUTED)
        self.assertEqual(restored["iv_age_days"], 1)
        self.assertAlmostEqual(restored["iv_previous"]["previous_iv"], 0.20)

        # Sem D-1, vencimento inteiro mascarado permanece ausente.
        no_prev = ivs.build_iv_surface(
            curr_rows, session_date="2026-12-17", spot=100.0,
            exercise_style="european",
        )
        missing = next(c for c in no_prev["records"]
                       if c["exp_date"] == "2027-01-08" and c["side"] == "call")
        self.assertIsNone(missing["iv"])
        self.assertIsNone(missing["iv_method"])

    def test_stress_only_imputed_fields_and_distinguishes_relative_from_pp(self):
        price = shared.bs_price(100, 106, 0.24, 30 / 365, "call", 0.0, 0.0)
        rows = [
            paired_row(100, "2027-01-16", call_iv=20.0, put_iv=20.0),
            paired_row(102, "2027-01-16"),
            paired_row(104, "2027-01-16", call_iv=22.0, put_iv=22.0),
            paired_row(106, "2027-01-16", call_bid=price * 0.99, call_ask=price * 1.01),
        ]
        surface = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=100.0, rate=0.0,
            exercise_style="european",
        )
        by = {(c["strike"], c["side"]): c for c in surface["records"]}
        self.assertEqual(by[(102.0, "call")]["iv_origin"], ivs.IMPUTED)
        self.assertEqual(by[(106.0, "call")]["iv_origin"], ivs.RECALCULATED)
        observed_before = by[(100.0, "call")]["iv"]
        recalculated_before = by[(106.0, "call")]["iv"]

        high_rel = ivs.apply_iv_stress(surface, relative=0.20)
        self.assertEqual(high_rel["stress"]["type"], "relative_iv")
        high_by = {(c["strike"], c["side"]): c for c in high_rel["records"]}
        self.assertAlmostEqual(high_by[(102.0, "call")]["iv"], 0.252)
        stressed = high_by[(102.0, "call")]
        self.assertAlmostEqual(stressed["gamma"], shared.bs_gamma(100, 102, 0.252, 30 / 365))
        self.assertNotEqual(stressed["gamma"], by[(102.0, "call")]["gamma"])
        self.assertIn(stressed, high_rel["by_expiry"][stressed["expiry"]])
        with self.assertRaises(ValueError):
            ivs.apply_iv_stress(surface, relative=-1)
        self.assertEqual(high_by[(100.0, "call")]["iv"], observed_before)
        self.assertEqual(high_by[(106.0, "call")]["iv"], recalculated_before)
        self.assertEqual(high_by[(102.0, "call")]["stress_shock"]["type"], "relative_iv")

        high_pp = ivs.apply_iv_stress(surface, pp=2.0)
        self.assertEqual(high_pp["stress"]["type"], "percentage_points")
        pp_by = {(c["strike"], c["side"]): c for c in high_pp["records"]}
        self.assertAlmostEqual(pp_by[(102.0, "call")]["iv"], 0.23)
        self.assertEqual(pp_by[(100.0, "call")]["iv"], observed_before)
        imputed_rel = next(c for c in high_rel["records"]
                           if c["strike"] == 102 and c["side"] == "call")["iv"]
        imputed_pp = next(c for c in high_pp["records"]
                          if c["strike"] == 102 and c["side"] == "call")["iv"]
        self.assertNotAlmostEqual(imputed_rel, imputed_pp)

        both = ivs.stress_estimated_iv(surface, relative=0.20)
        self.assertEqual(both["shock"]["type"], "relative_iv")
        self.assertAlmostEqual(
            next(c for c in both["low"]["records"]
                 if c["strike"] == 102 and c["side"] == "call")["iv"],
            0.21 * 0.8,
        )
        self.assertAlmostEqual(
            next(c for c in both["high"]["records"]
                 if c["strike"] == 102 and c["side"] == "call")["iv"],
            0.21 * 1.2,
        )

    def test_imputed_iv_never_enters_observed_rank_or_feature_reliable_iv(self):
        rows = [
            paired_row(100, "2026-12-18", call_iv=20.0, put_iv=20.0),
            paired_row(102, "2026-12-18"),
            paired_row(104, "2026-12-18", call_iv=24.0, put_iv=24.0),
        ]
        surface = ivs.build_iv_surface(
            rows, session_date="2026-12-17", spot=102.0,
            exercise_style="european",
        )
        observed = ivs.observed_iv_records(surface)
        self.assertTrue(observed)
        self.assertTrue(all(c["iv_origin"] == ivs.OBSERVED for c in observed))
        self.assertFalse(any(c["strike"] == 102.0 for c in observed))
        imputed = [c for c in surface["records"] if c["iv_origin"] == ivs.IMPUTED]
        self.assertTrue(imputed)
        # O consumidor de features também bloqueia IV imputada.
        record = {"call_iv": 22.0, "call_iv_imputed": True}
        self.assertIsNone(features.reliable_iv_value(record, "call"))
        self.assertEqual(features.reliable_iv_value({"call_iv": 22.0}, "call"), 22.0)
        self.assertIsNone(features.reliable_iv_value(
            {"call_iv": 22.0, "call_iv_source": "IMPUTED"}, "call"
        ))


if __name__ == "__main__":
    unittest.main()
