import math
import os
import sys
import unittest
from statistics import NormalDist

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_implied_distribution as dist
from bova11_shared import norm_cdf


def chain_without_style(strikes, *, sigma=0.20, spot=100.0, t=1.0):
    records = []
    for strike in strikes:
        price = dist.bs_call_price(spot, strike, sigma, t)
        records.append({
            "strike": float(strike),
            "call_bid": price,
            "call_ask": price,
            "option_type": "call",
            "call_iv": sigma,
        })
    return records


def european_chain(strikes, *, sigma=0.20, spot=100.0, t=1.0):
    records = chain_without_style(strikes, sigma=sigma, spot=spot, t=t)
    for row in records:
        row["exercise_style"] = "european"
    return records


class LognormalModelTests(unittest.TestCase):
    def test_lognormal_model_uses_forward_and_atm_iv_with_explicit_model_origin(self):
        result = dist.risk_neutral_lognormal(
            forward=100.0,
            atm_iv=0.20,
            t_years=1.0,
            flip=100.0,
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["origin"], "model")
        self.assertTrue(result["model_based"])
        self.assertTrue(result["is_model"])
        self.assertEqual(result["data_kind"], "model_estimated")
        self.assertEqual(result["method"], "risk_neutral_lognormal")
        self.assertEqual(result["measure"], "risk_neutral")
        self.assertAlmostEqual(result["mean"], 100.0, places=12)
        normal = NormalDist()
        expected_p50 = 100.0 * math.exp(-0.5 * 0.2 * 0.2)
        self.assertAlmostEqual(result["percentiles"][50], expected_p50, places=10)
        for level in (5, 25, 95):
            z = normal.inv_cdf(level / 100.0)
            expected = 100.0 * math.exp(-0.5 * 0.04 + 0.2 * z)
            self.assertAlmostEqual(result["percentiles"][level], expected, places=10)
        self.assertAlmostEqual(
            result["stdev"],
            100.0 * math.sqrt(math.expm1(0.04)),
            places=10,
        )
        expected_exceed = norm_cdf((math.log(1.0) - 0.5 * 0.04) / 0.2)
        self.assertAlmostEqual(result["exceedance_flip"], expected_exceed, places=12)
        self.assertIn("não representa frequência/probabilidade real", result["note"])
        self.assertIn("não afirma estilo", " ".join(result["assumptions"]))
        self.assertNotIn("exercise_style", result)
        # Não é probabilidade real: a cauda é do modelo neutro ao risco.
        self.assertEqual(result["percentiles_identifiable"][50], True)

    def test_lognormal_model_unavailable_without_forward_or_atm_iv(self):
        no_iv = dist.risk_neutral_lognormal(100.0, None, 1.0)
        self.assertFalse(no_iv["available"])
        self.assertEqual(no_iv["reason"], "iv_atm_indisponivel")
        self.assertEqual(no_iv["origin"], "model")
        self.assertIsNone(no_iv["mean"])

        zero_iv = dist.risk_neutral_lognormal(100.0, 0.0, 1.0)
        self.assertFalse(zero_iv["available"])
        self.assertEqual(zero_iv["reason"], "iv_atm_indisponivel")

        no_forward = dist.risk_neutral_lognormal(None, 0.20, 1.0)
        self.assertFalse(no_forward["available"])
        self.assertEqual(no_forward["reason"], "forward_ausente")

        bad_t = dist.risk_neutral_lognormal(100.0, 0.20, 0.0)
        self.assertFalse(bad_t["available"])
        self.assertEqual(bad_t["reason"], "prazo_invalido")


class ImpliedDistributionModelAlternativeTests(unittest.TestCase):
    def test_bl_requires_confirmed_european_style_and_marks_observed_origin(self):
        unknown_style = dist.build_implied_distribution(
            chain_without_style([80 + 2.5 * i for i in range(17)]),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
        )
        self.assertFalse(unknown_style["available"])
        self.assertEqual(unknown_style["origin"], "observed")
        self.assertFalse(unknown_style["model_based"])
        self.assertEqual(
            unknown_style["selection"]["rejected"]["estilo_nao_europeu"], 17
        )
        self.assertTrue(unknown_style["selection"]["filter_rules"])

        confirmed = dist.build_implied_distribution(
            european_chain([80 + 2.5 * i for i in range(17)]),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
        )
        self.assertTrue(confirmed["available"], confirmed.get("reason"))
        self.assertEqual(confirmed["origin"], "observed")
        self.assertFalse(confirmed["model_based"])
        self.assertEqual(confirmed["data_kind"], "observed_option_prices")
        self.assertEqual(confirmed["method"], "breeden_litzenberger_european_calls")
        self.assertTrue(confirmed["selection"]["filter_rules"])

    def test_surface_model_is_arbitrage_free_and_does_not_invent_style(self):
        records = chain_without_style([80 + 2.5 * i for i in range(17)])
        result = dist.build_surface_model_distribution(
            records,
            spot=100.0,
            forward=100.0,
            t_years=1.0,
            flip=100.0,
        )
        self.assertTrue(result["available"], result.get("reason"))
        self.assertEqual(result["origin"], "model")
        self.assertTrue(result["model_based"])
        self.assertEqual(result["method"], "iv_surface_arbitrage_free")
        self.assertEqual(result["data_kind"], "model_estimated")
        self.assertIn("style_not_inferred", result["inputs_origin"])
        self.assertIn("não infere estilo", " ".join(result["assumptions"]))
        self.assertIn("não representa frequência/probabilidade real", result["note"])
        self.assertNotIn("exercise_style", result)
        # Preços ajustados convexos/decrescentes e sem arbitragem de inclinação.
        self.assertTrue(all(result["arbitrage_free_checks"].values()))
        prices = result["fitted_prices"]
        self.assertTrue(all(prices[i + 1] <= prices[i] + 1e-9 for i in range(len(prices) - 1)))
        self.assertTrue(all(m >= -1e-12 for m in result["masses"]))
        self.assertAlmostEqual(result["accounted_total"], 1.0, places=5)
        self.assertGreater(result["covered_mass"], 0.4)
        # Modelo lognormal análogo tem P50 próximo; são objetos distintos.
        self.assertIsNotNone(result["percentiles"][50])
        self.assertTrue(result["fit"]["arbitrage_free"])
        self.assertEqual(result["fit"]["iv_degree"], 2)

    def test_surface_model_rejects_insufficient_or_invalid_iv_points_with_filters(self):
        sparse = dist.build_surface_model_distribution(
            chain_without_style([95, 100, 105]),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
        )
        self.assertFalse(sparse["available"])
        self.assertEqual(sparse["reason"], "pontos_iv_confiaveis_insuficientes")
        self.assertEqual(sparse["origin"], "model")
        self.assertEqual(sparse["selection"]["points"], 3)

        bad = chain_without_style([80, 90, 100, 110, 120])
        for row in bad[:2]:
            row["call_iv"] = 0.0
        for row in bad[2:4]:
            row["call_ask"] = row["call_bid"] * 4.0
            row["call_iv"] = 0.20
        filtered = dist.build_surface_model_distribution(
            bad, spot=100.0, forward=100.0, t_years=1.0
        )
        self.assertFalse(filtered["available"])
        self.assertEqual(filtered["reason"], "pontos_iv_confiaveis_insuficientes")
        self.assertIn("iv_nao_positiva", filtered["selection"]["rejected"])
        self.assertIn("spread_largo", filtered["selection"]["rejected"])
        self.assertEqual(filtered["selection"]["points"], 1)

        uncovered = dist.build_surface_model_distribution(
            chain_without_style([60, 70, 80, 90]),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
        )
        self.assertFalse(uncovered["available"])
        self.assertEqual(uncovered["reason"], "cobertura_insuficiente_do_forward")

    def test_alternatives_keep_model_lognormal_and_surface_separate_from_observed(self):
        records = chain_without_style([80 + 2.5 * i for i in range(17)])
        alternatives = dist.build_distribution_alternatives(
            records,
            spot=100.0,
            forward=100.0,
            t_years=1.0,
            flip=100.0,
        )
        self.assertEqual(alternatives["origin"], "model")
        self.assertTrue(alternatives["model_based"])
        self.assertIn("substituem Breeden–Litzenberger", alternatives["note"])
        lognormal = alternatives["lognormal"]
        surface = alternatives["iv_surface"]
        self.assertTrue(lognormal["available"], lognormal.get("reason"))
        self.assertTrue(surface["available"], surface.get("reason"))
        self.assertEqual(lognormal["origin"], "model")
        self.assertEqual(surface["origin"], "model")
        self.assertEqual(lognormal["data_kind"], "model_estimated")
        self.assertEqual(surface["data_kind"], "model_estimated")
        # IV ATM inferida da cadeia observada quando não informada.
        self.assertAlmostEqual(alternatives["atm_iv"], 0.20, places=6)
        self.assertEqual(alternatives["atm_iv_source"], "cadeia_observada_atm_iv")
        self.assertAlmostEqual(lognormal["atm_iv"], 0.20, places=6)

        explicit = dist.build_distribution_alternatives(
            records,
            spot=100.0,
            forward=100.0,
            t_years=1.0,
            atm_iv=0.25,
        )
        self.assertAlmostEqual(explicit["lognormal"]["atm_iv"], 0.25, places=12)
        self.assertEqual(explicit["atm_iv_source"], "informada")

    def test_render_distinguishes_observed_bl_from_model_alternatives(self):
        import bova11_quant_institucional as quant

        strikes = [60 + 2.0 * i for i in range(51)]  # 60..160
        bl = dist.build_implied_distribution(
            european_chain(strikes, sigma=0.20, spot=100.0, t=1.0),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
            flip=100.0,
        )
        bl["expiry_label"] = "15 jan Mensal"
        alternatives = dist.build_distribution_alternatives(
            chain_without_style(strikes),
            spot=100.0,
            forward=100.0,
            t_years=1.0,
            atm_iv=0.20,
            flip=100.0,
        )
        for key in ("lognormal", "iv_surface"):
            alternatives[key]["expiry_label"] = "15 jan Mensal"
        rendered = quant._render_option_analysis_section({
            "ref_date": "2026-12-16",
            "term": {
                "session_date": "2026-12-16",
                "expiries": [],
                "forward_vols": [],
                "historical": {},
                "warnings": [],
            },
            "distribution": bl,
            "distribution_attempts": [{
                "label": "15 jan Mensal",
                "available": True,
                "reason": None,
                "selection": bl["selection"],
                "model_alternatives": {
                    "lognormal": {"available": True, "reason": None},
                    "iv_surface": {"available": True, "reason": None},
                },
            }],
            "model_alternatives": [{
                "label": "15 jan Mensal",
                "forward": 100.0,
                "atm_iv": 0.20,
                "lognormal": alternatives["lognormal"],
                "iv_surface": alternatives["iv_surface"],
            }],
        })
        self.assertIn("Origem: Observado", rendered)
        self.assertIn("Filtros BL", rendered)
        self.assertIn("Tentativas por vencimento e filtros", rendered)
        self.assertIn("Alternativas modeladas (estimado, não observado)", rendered)
        self.assertIn("Modelo — lognormal neutro ao risco", rendered)
        self.assertIn("Modelo — superfície IV ajustada", rendered)
        self.assertIn("Origem: Modelo (estimado)", rendered)
        self.assertIn("não representa frequência/probabilidade real", rendered)


if __name__ == "__main__":
    unittest.main()
