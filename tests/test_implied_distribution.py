import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_implied_distribution as dist
from bova11_shared import norm_cdf


def synthetic_calls(
    spot=100.0,
    sigma=0.20,
    t=1.0,
    rate=0.0,
    dividend=0.0,
    strikes=None,
    include_quotes=True,
):
    records = []
    for strike in strikes or []:
        price = dist.bs_call_price(spot, strike, sigma, t, r=rate, q=dividend)
        if price is None:
            continue
        if include_quotes:
            records.append({
                "strike": float(strike),
                "call_bid": price,
                "call_ask": price,
                "option_type": "call",
                "exercise_style": "european",
            })
        else:
            records.append({
                "strike": float(strike),
                "price": price,
                "option_type": "call",
                "exercise_style": "european",
            })
    return records


def lognormal_quantile(prob, spot=100.0, sigma=0.20, t=1.0, rate=0.0):
    # Quantil da lognormal neutra ao risco com S0*e^{rT} e vol sigma.
    from statistics import NormalDist
    z = NormalDist().inv_cdf(prob)
    return spot * math.exp((rate - 0.5 * sigma * sigma) * t + sigma * math.sqrt(t) * z)


class ImpliedDistributionTests(unittest.TestCase):
    def test_synthetic_constant_vol_produces_nonnegative_masses_and_convergence(self):
        strikes_coarse = [40 + 4 * i for i in range(31)]     # 40..160
        strikes_fine = [40 + 1 * i for i in range(121)]      # 40..160
        coarse = dist.build_implied_distribution(
            synthetic_calls(strikes=strikes_coarse), spot=100.0, forward=100.0, t_years=1.0
        )
        fine = dist.build_implied_distribution(
            synthetic_calls(strikes=strikes_fine), spot=100.0, forward=100.0, t_years=1.0
        )
        for result, observed in ((coarse, strikes_coarse), (fine, strikes_fine)):
            self.assertTrue(result["available"], result.get("reason"))
            self.assertTrue(all(m >= -1e-12 for m in result["masses"]))
            self.assertGreater(result["covered_mass"], 0.98)
            self.assertLess(result["lower_tail"], 0.01)
            self.assertEqual(result["measure"], "risk_neutral")
            # Não cria strikes fora da cadeia observada.
            self.assertTrue(set(result["strikes"]).issubset(set(observed)))
            self.assertAlmostEqual(result["accounted_total"], 1.0, places=6)

        # Convergência dos percentis para a lognormal teórica.
        for prob_pct, prob in ((5, 0.05), (50, 0.50), (95, 0.95)):
            theoretical = lognormal_quantile(prob)
            err_fine = abs(fine["percentiles"][prob_pct] - theoretical)
            err_coarse = abs(coarse["percentiles"][prob_pct] - theoretical)
            self.assertLess(err_fine, err_coarse + 1e-9)
        self.assertLess(abs(fine["percentiles"][50] - lognormal_quantile(0.50)), 1.0)
        self.assertLess(abs(fine["percentiles"][5] - lognormal_quantile(0.05)), 1.5)
        self.assertLess(abs(fine["percentiles"][95] - lognormal_quantile(0.95)), 1.5)
        self.assertTrue(fine["moments_available"])
        self.assertGreater(fine["skewness"], 0.0)

    def test_truncated_chain_is_not_artificially_renormalized(self):
        strikes = [90, 95, 100, 105, 110, 115]
        result = dist.build_implied_distribution(
            synthetic_calls(strikes=strikes), spot=100.0, forward=100.0, t_years=1.0
        )
        self.assertTrue(result["available"])
        self.assertLess(result["covered_mass"], 0.95)
        self.assertGreater(result["upper_tail"], 0.05)
        self.assertGreater(result["lower_tail"], 0.05)
        # A soma reportada não é forçada para 1 em uma faixa truncada.
        self.assertNotAlmostEqual(result["covered_mass"], 1.0, places=3)
        self.assertAlmostEqual(result["accounted_total"], 1.0, places=5)
        # Percentis fora da massa coberta ficam indisponíveis (N/D).
        self.assertTrue(result["percentiles_identifiable"][50])
        self.assertIsNone(result["percentiles"][5])
        self.assertIsNone(result["percentiles"][95])
        self.assertFalse(result["moments_available"])
        self.assertIsNone(result["skewness"])

    def test_rejects_sparse_chain_and_missing_forward_coverage(self):
        sparse = dist.build_implied_distribution(
            synthetic_calls(strikes=[90, 100, 110]),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
        )
        self.assertFalse(sparse["available"])
        self.assertEqual(sparse["reason"], "strikes_confiaveis_insuficientes")

        one_side = dist.build_implied_distribution(
            synthetic_calls(strikes=[80, 90, 100, 110]),
            spot=100.0,
            forward=120.0,
            t_years=1.0,
        )
        self.assertFalse(one_side["available"])
        self.assertEqual(one_side["reason"], "cobertura_insuficiente_do_forward")

    def test_unknown_exercise_style_is_not_european(self):
        records = synthetic_calls(strikes=[80, 90, 100, 110, 120])
        for row in records:
            row.pop("exercise_style")
        result = dist.build_implied_distribution(records, spot=100, forward=100, t_years=1)
        self.assertFalse(result["available"])
        self.assertEqual(result["selection"]["rejected"]["estilo_nao_europeu"], 5)

    def test_rejects_crossed_quotes_and_incompatible_chain(self):
        crossed = []
        for strike in (90, 100, 110, 120, 130):
            price = dist.bs_call_price(100, strike, 0.2, 1.0)
            crossed.append({
                "strike": strike,
                "exercise_style": "european",
                "call_bid": price + 1.0,
                "call_ask": price,
            })
        result = dist.build_implied_distribution(
            crossed, spot=100.0, forward=100.0, t_years=1.0
        )
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "strikes_confiaveis_insuficientes")
        self.assertIn("cotacao_cruzada", result["selection"]["rejected"])

        incompatible_prices = [25.0, 18.0, 12.0, 14.0, 8.0, 3.0]
        incompatible = [
            {"strike": strike, "price": price, "option_type": "call", "exercise_style": "european"}
            for strike, price in zip((80, 90, 100, 110, 120, 130), incompatible_prices)
        ]
        bad = dist.build_implied_distribution(
            incompatible, spot=100.0, forward=100.0, t_years=1.0
        )
        self.assertFalse(bad["available"])
        self.assertTrue(bad["reason"])

        non_european = [
            {"strike": strike, "price": 10.0, "option_type": "call", "exercise_style": "american"}
            for strike in (80, 90, 100, 110)
        ]
        rejected = dist.build_implied_distribution(
            non_european, spot=100.0, forward=100.0, t_years=1.0
        )
        self.assertFalse(rejected["available"])
        self.assertIn("estilo_nao_europeu", rejected["selection"]["rejected"])

    def test_discount_consistency_exceedance_and_flip(self):
        rate = 0.05
        spot = 100.0
        t = 1.0
        forward = spot * math.exp(rate * t)
        strikes = [50 + 3.0 * i for i in range(41)]  # 50..170
        result = dist.build_implied_distribution(
            synthetic_calls(spot=spot, sigma=0.20, t=t, rate=rate, strikes=strikes),
            spot=spot,
            forward=forward,
            t_years=t,
            rate=rate,
            flip=forward,
        )
        self.assertTrue(result["available"], result.get("reason"))
        self.assertAlmostEqual(result["discount_factor"], math.exp(-rate * t))
        self.assertGreater(result["mean"], spot)
        self.assertLess(abs(result["mean"] - forward) / forward, 0.03)
        prob_above_forward = dist.exceedance_probability(result, forward)
        self.assertIsNotNone(prob_above_forward)
        self.assertAlmostEqual(prob_above_forward, result["exceedance_flip"], places=12)
        self.assertGreater(prob_above_forward, 0.35)
        self.assertLess(prob_above_forward, 0.65)
        high = dist.exceedance_probability(result, 120.0)
        low = dist.exceedance_probability(result, 80.0)
        self.assertGreater(low, high)
        self.assertIsNone(dist.exceedance_probability(result, 10.0))
        self.assertIsNone(dist.exceedance_probability(result, 500.0))

    def test_accepts_price_only_synthetic_records_without_filling_gaps(self):
        strikes = [90, 95, 100, 105, 110, 115]
        records = synthetic_calls(strikes=strikes, include_quotes=False)
        result = dist.build_implied_distribution(
            records, spot=100.0, forward=100.0, t_years=1.0
        )
        self.assertTrue(result["available"])
        self.assertEqual(len(result["strikes"]), len(strikes))
        # A distribuição vem dos strikes observados, sem interpolar strikes faltantes.
        self.assertEqual(set(result["mass_strikes"]), {95.0, 100.0, 105.0, 110.0})


if __name__ == "__main__":
    unittest.main()
