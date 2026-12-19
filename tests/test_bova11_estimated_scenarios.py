import contextlib
import io
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bova11_exposure_scenarios as scenarios
import bova11_iv_surface as ivs
import bova11_market_gamma as market
import bova11_tex_dex_vex as profiles
from bova11_ingest import discover_session_files, ingest_session


def synthetic_surface(records):
    return {"records": records, "session": "2026-12-17", "coverage": {}}


def write_close_csv(folder, tag="8out", gamma="-", iv="-", oi="10"):
    path = os.path.join(folder, f"venc 16 out Mensal fechamento ({tag}).csv")
    row = ["0"] * 23
    row[0], row[22] = "BOVAJ180", "BOVAV180"
    row[2], row[20], row[11] = oi, oi, "180"
    row[3], row[19] = "0,5", "-0,5"
    row[4], row[18] = gamma, gamma
    row[5], row[17] = "-0,1", "-0,1"
    row[7], row[15] = iv, iv
    row[9], row[10] = "0", "0"
    row[12], row[13] = "0", "0"
    with open(path, "w", encoding="latin-1") as handle:
        handle.write(";".join(["Header"] * 23) + "\n" + ";".join(row) + "\n")
    return path


class EstimatedMissingInputTests(unittest.TestCase):
    def test_missing_iv_and_gamma_are_not_zero_and_block_flip(self):
        records = [{
            "expiry": "18 dez Mensal", "exp_date": "2026-12-18",
            "strike": 100.0, "side": "call", "oi": 1000.0,
            "iv": None, "raw_greeks": {"gamma": None},
        }]
        result = scenarios.build_estimated_scenarios(
            synthetic_surface(records), 100.0, session_iso="2026-12-17", rate=0.10,
        )
        self.assertTrue(result["available"])
        for name in scenarios.ESTIMATED_MODEL_ORDER:
            model = result["models"][name]
            with self.subTest(model=name):
                self.assertEqual(model["label"], "Estimado")
                self.assertTrue(model["partial"])
                self.assertFalse(model["complete"])
                self.assertIsNone(model["net"])
                self.assertIsNone(model["gross"])
                self.assertIsNone(model["compensation"])
                self.assertIsNone(model["flip"])
                self.assertEqual(model["flips"], [])
                self.assertEqual(model["coverage"], 0.0)
                self.assertEqual(model["status"], "dados_insuficientes")
                removal = model["removal"]["isolated"][0]
                self.assertIsNone(removal["regime_inverted"])
                self.assertEqual(removal["regime_inversion_status"], "indeterminada")
                self.assertIn("Regime", removal["regime_inversion_reason"])

    def test_unknown_oi_stays_unknown_and_never_becomes_zero(self):
        records = [{
            "expiry": "18 dez Mensal", "exp_date": "2026-12-18",
            "strike": 100.0, "side": "call", "oi": None,
            "iv": 0.20, "informed_gamma": 0.02,
        }]
        result = scenarios.build_estimated_scenarios(
            synthetic_surface(records), 100.0, session_iso="2026-12-17", rate=0.10,
        )
        for model in result["models"].values():
            self.assertIsNone(model["net"])
            self.assertIsNone(model["gross"])
            self.assertIsNone(model["coverage"])
            self.assertEqual(model["unknown_oi_count"], 1)
            self.assertFalse(model["complete"])
            self.assertIsNone(model["coverage_by_count"])
            self.assertEqual(model["status"], "dados_insuficientes")

    def test_observed_zero_oi_is_valid_zero_not_missing(self):
        records = [{
            "expiry": "18 dez Mensal", "exp_date": "2026-12-18",
            "strike": 100.0, "side": "call", "oi": 0.0,
            "iv": None, "raw_greeks": {"gamma": None},
        }]
        result = scenarios.build_estimated_scenarios(
            synthetic_surface(records), 100.0, session_iso="2026-12-17", rate=0.10,
        )
        for model in result["models"].values():
            self.assertEqual(model["net"], 0.0)
            self.assertEqual(model["gross"], 0.0)
            self.assertIsNone(model["compensation"])
            self.assertEqual(model["regime"], "Neutro")
            self.assertEqual(model["coverage"], 1.0)
            self.assertTrue(model["complete"])
            self.assertEqual(model["status"], "completo")

    def test_partial_estimate_uses_only_covered_legs_and_reports_coverage(self):
        covered_value = 0.02 * 1000.0 * 100.0 ** 2 * 0.01
        records = [
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 100.0, "side": "call", "oi": 1000.0,
             "iv": None, "informed_gamma": 0.02},
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 110.0, "side": "put", "oi": 500000.0,
             "iv": None, "informed_gamma": None},
        ]
        result = scenarios.build_estimated_scenarios(
            synthetic_surface(records), 100.0, session_iso="2026-12-17", rate=0.10,
        )
        model = result["models"]["informed_bsm_gaps"]
        self.assertEqual(model["label"], "Estimado")
        self.assertTrue(model["partial"])
        self.assertAlmostEqual(model["net"], covered_value)
        self.assertAlmostEqual(model["gross"], covered_value)
        self.assertEqual(model["missing_legs"], 1)
        self.assertAlmostEqual(model["coverage"], 1000.0 / 501000.0)
        self.assertEqual(model["regime"], "Indisponível")
        self.assertIsNone(model["flip"])
        # A perna ausente nunca entra como zero nem contamina o valor parcial.
        self.assertIsNone(model["per_expiry"]["18 dez Mensal"]["walls"]["put"])

    def test_dte_buckets_gross_per_day_only_positive_and_walls(self):
        records = [
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 100.0, "side": "call", "oi": 1000.0,
             "iv": None, "informed_gamma": 0.02},
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 110.0, "side": "put", "oi": 500.0,
             "iv": None, "informed_gamma": 0.01},
        ]
        result = scenarios.build_estimated_scenarios(
            synthetic_surface(records), 100.0, session_iso="2026-12-17", rate=0.10,
        )
        model = result["models"]["informed_bsm_gaps"]
        self.assertEqual(model["walls"]["call"]["strike"], 100.0)
        self.assertEqual(model["walls"]["put"]["strike"], 110.0)
        self.assertTrue(model["gross_gex_per_day"] > 0)
        for bucket in model["dte_buckets"]:
            self.assertTrue(bucket["label"] == "Estimado")
            if bucket["bucket"] in ("D0", "N/D"):
                self.assertIsNone(bucket["gross_gex_per_day"])
            else:
                self.assertIsNotNone(bucket["gross_gex_per_day"])
        # Sem data de sessão, DTE é N/D e bruto/dia fica nulo.
        no_session = scenarios.build_estimated_scenarios(
            {"records": [records[0]], "session": None}, 100.0,
            session_iso=None, rate=0.10,
        )["models"]["informed_bsm_gaps"]
        self.assertIsNone(no_session["gross_gex_per_day"])
        self.assertTrue(all(bucket["bucket"] == "N/D" and bucket["gross_gex_per_day"] is None
                            for bucket in no_session["dte_buckets"]))


class EstimatedScenarioBehaviorTests(unittest.TestCase):
    def test_regime_inversion_is_indeterminate_only_when_regime_missing(self):
        self.assertIsNone(scenarios._regime_inverted("Long Gamma", "Indisponível"))
        self.assertIsNone(scenarios._regime_inverted("Indisponível", "Short Gamma"))
        self.assertTrue(scenarios._regime_inverted("Long Gamma", "Short Gamma"))
        self.assertFalse(scenarios._regime_inverted("Long Gamma", "Long Gamma"))
        self.assertFalse(scenarios._regime_inverted("Long Gamma", "Neutro"))

    def test_iv_dispersion_time_oi_inventory_and_stability_are_separate(self):
        records = [
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 100.0, "side": "call", "oi": 1000.0,
             "iv": 0.22, "informed_gamma": 0.02, "T": 1 / 365.0},
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 110.0, "side": "put", "oi": 800.0,
             "iv": 0.24, "informed_gamma": None, "T": 1 / 365.0},
        ]
        result = scenarios.build_estimated_scenarios(
            synthetic_surface(records), 100.0, session_iso="2026-12-17", rate=0.10,
        )
        for model in result["models"].values():
            scenarios_map = model["sensitivity"]["scenarios"]
            for key in ("base", "iv_-2pp", "iv_+2pp", "time_before_1d",
                        "time_after_1d", "oi_top_minus_20pct", "oi_top_plus_20pct"):
                self.assertIn(key, scenarios_map)
                self.assertEqual(scenarios_map[key]["label"], "Estimado")
            self.assertEqual(model["sensitivity"]["iv_shifts_pp"], [-2.0, 2.0])
            self.assertEqual(model["sensitivity"]["time_shifts_days"], [-1, 1])
            hypotheses = model["inventory_hypotheses"]["hypotheses"]
            self.assertEqual(set(hypotheses), {
                "reference", "inverted", "both_sold",
                "call_reduced_20", "put_reduced_20", "both_reduced_20",
            })
            for hypothesis in hypotheses.values():
                self.assertTrue(hypothesis["is_hypothesis"])
                self.assertIn("não representa posição real", hypothesis["origin"])
            reference = hypotheses["reference"]
            inverted = hypotheses["inverted"]
            self.assertEqual(reference["regime"], "Long Gamma")
            self.assertEqual(inverted["regime"], "Short Gamma")
            self.assertAlmostEqual(inverted["net"], -reference["net"])
            reduced = hypotheses["both_reduced_20"]
            self.assertAlmostEqual(reduced["net"], 0.8 * reference["net"])
            self.assertAlmostEqual(reduced["gross"], 0.8 * reference["gross"])
            self.assertIn("flips", model["stability"])
            self.assertIn("no_root_scenarios", model["stability"])
            self.assertIn("multiple_root_scenarios", model["stability"])
            self.assertIn("flip_range_brl", model["stability"])
            # OI concentrado é documentado separadamente e não é inventário real.
            self.assertIn("top_strikes", result["oi_concentration"])
            self.assertGreater(result["oi_concentration"]["top_1_strike_share"], 0.0)

    def test_missing_d_minus_one_surface_still_produces_labeled_partial(self):
        records = [
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 100.0, "side": "call", "oi": 1000.0,
             "iv": 0.22, "raw_greeks": {"gamma": None}},
            {"expiry": "18 dez Mensal", "exp_date": "2026-12-18",
             "strike": 100.0, "side": "put", "oi": 1000.0,
             "iv": 0.24, "raw_greeks": {"gamma": None}},
        ]
        surface = ivs.build_iv_surface(
            records, session_date="2026-12-17", spot=100.0, rate=0.10,
            allow_approximate=True,
        )
        result = scenarios.build_estimated_scenarios(
            surface, 100.0, session_iso="2026-12-17", rate=0.10,
        )
        self.assertTrue(result["available"])
        for model in result["models"].values():
            self.assertEqual(model["label"], "Estimado")
            self.assertIn(model["status"], ("parcial", "completo"))
            self.assertIsNotNone(model["net"])
            self.assertIsNotNone(model["coverage"])
            self.assertGreaterEqual(model["coverage"], 0.0)
            self.assertLessEqual(model["coverage"], 1.0)
            self.assertIsNotNone(model["flip"])
            self.assertTrue(model["flips"])


class December17EstimatedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rate = profiles.DEFAULT_RATE
        previous = "2026-12-16"
        current = "2026-12-17"
        previous_session = ingest_session(
            previous, discover_session_files(previous, str(ROOT / "data")), str(ROOT / "data"),
        )
        prior = ivs.build_iv_surface(
            previous_session, session_date=previous, spot=161.05,
            rate=cls.rate, allow_approximate=True,
        )
        session = ingest_session(
            current, discover_session_files(current, str(ROOT / "data")), str(ROOT / "data"),
        )
        cls.surface = ivs.build_iv_surface(
            session, session_date=current, spot=162.69, rate=cls.rate,
            allow_approximate=True, previous_records=prior,
            previous_session_date=previous, previous_spot=161.05,
        )
        cls.estimate = scenarios.build_estimated_scenarios(
            cls.surface, 162.69, session_iso=current, rate=cls.rate,
        )
        cls.informed = cls.estimate["models"]["informed_bsm_gaps"]
        cls.uniform = cls.estimate["models"]["bsm_uniform"]

    def test_informed_priority_with_bsm_gaps_matches_17_dez_numbers(self):
        model = self.informed
        self.assertEqual(model["label"], "Estimado")
        self.assertTrue(model["partial"])
        self.assertFalse(model["complete"])
        self.assertAlmostEqual(model["net"] / 1e6, 57.90, delta=0.05)
        self.assertAlmostEqual(model["gross"] / 1e6, 1704.89, delta=0.05)
        self.assertAlmostEqual(model["compensation"] * 100.0, 96.60, delta=0.03)
        self.assertAlmostEqual(model["coverage"], (214333946.0 - 609002.0) / 214333946.0,
                               places=9)
        self.assertAlmostEqual(model["coverage"] * 100.0, 99.72, delta=0.01)
        self.assertEqual(model["regime"], "Long Gamma")
        self.assertEqual(model["informed_legs"], 164)
        self.assertEqual(model["bsm_legs"], 154)

    def test_uniform_bsm_q0_gives_short_regime_coverage_and_flip(self):
        model = self.uniform
        self.assertEqual(model["label"], "Estimado")
        self.assertTrue(model["partial"])
        self.assertAlmostEqual(model["net"] / 1e6, -38.28, delta=0.05)
        self.assertAlmostEqual(model["gross"] / 1e6, 1889.03, delta=0.05)
        self.assertAlmostEqual(model["compensation"] * 100.0, 97.97, delta=0.03)
        self.assertAlmostEqual(model["coverage"] * 100.0, 97.75, delta=0.01)
        self.assertEqual(model["regime"], "Short Gamma")
        self.assertAlmostEqual(model["flip"], 163.40, delta=0.10)
        self.assertGreaterEqual(len(model["flips"]), 2)
        expected_nearest = min(model["flips"],
                               key=lambda value: (abs(value - 162.69), value))
        self.assertAlmostEqual(model["flip"], expected_nearest)
        self.assertEqual(model["q"], 0.0)
        self.assertAlmostEqual(model["rate"], self.rate)

    def test_multiple_roots_regime_divergence_and_agreement(self):
        agreement = self.estimate["agreement"]
        self.assertTrue(agreement["regime_divergent"])
        self.assertTrue(agreement["divergent"])
        self.assertFalse(agreement["agreement"])
        self.assertFalse(agreement["regime_agreement"])
        self.assertFalse(agreement["flip_agreement"])
        self.assertIn("Divergência de regime", agreement["highlight"])
        for model in (self.informed, self.uniform):
            self.assertGreaterEqual(len(model["flips"]), 2)
            self.assertAlmostEqual(
                model["flip"],
                min(model["flips"], key=lambda value: (abs(value - 162.69), value)),
            )
            self.assertTrue(any(item["is_nearest"] for item in model["flip_stability"]["roots_detail"]))
        self.assertFalse(self.estimate["observed_comparison"]["available"])

    def test_removal_dte_walls_and_indeterminate_inversion_on_17_dez(self):
        for model in (self.informed, self.uniform):
            self.assertEqual(len(model["removal"]["isolated"]), 5)
            self.assertEqual(len(model["removal"]["sequential"]), 5)
            self.assertIs(model["removal"]["isolated"], model["removal"]["individual"])
            self.assertTrue(model["walls"]["call"])
            self.assertTrue(model["walls"]["put"])
            self.assertIsNotNone(model["gross_gex_per_day"])
            for bucket in model["dte_buckets"]:
                self.assertEqual(bucket["label"], "Estimado")
                if bucket["bucket"] in ("D0", "N/D"):
                    self.assertIsNone(bucket["gross_gex_per_day"])
                else:
                    self.assertIsNotNone(bucket["gross_gex_per_day"])
            last = model["removal"]["sequential"][-1]
            self.assertEqual(last["remaining"], [])
            self.assertEqual(last["regime"], "Neutro")
            self.assertFalse(last["regime_inverted"])
            self.assertEqual(last["net"], 0)
            self.assertEqual(last["gross"], 0)
            for item in model["removal"]["isolated"]:
                self.assertEqual(item["label"], "Estimado")
                self.assertTrue(item["partial"])
                self.assertIsNotNone(item["coverage"])
        # Retirar 18/dez no BSM uniforme inverte Short→Long.
        without_18 = [item for item in self.uniform["removal"]["isolated"]
                      if item["removed"] == "18 dez Mensal"][0]
        self.assertTrue(without_18["regime_inverted"])
        self.assertEqual(without_18["regime"], "Long Gamma")

    def test_sensitivity_inventory_and_stability_on_17_dez(self):
        for model in (self.informed, self.uniform):
            scenarios_map = model["sensitivity"]["scenarios"]
            for key in ("base", "iv_-2pp", "iv_+2pp", "time_before_1d",
                        "time_after_1d", "oi_top_minus_20pct", "oi_top_plus_20pct"):
                self.assertIn(key, scenarios_map)
                self.assertEqual(scenarios_map[key]["label"], "Estimado")
                self.assertTrue(scenarios_map[key]["partial"])
            # D+1 remove o vencimento 18/dez esgotado e reduz a cobertura ativa.
            self.assertIn("18 dez Mensal",
                          scenarios_map["time_after_1d"]["expired_expiries"])
            self.assertLess(scenarios_map["time_after_1d"]["coverage"],
                            model["coverage"])
            for key in ("iv_-2pp", "iv_+2pp"):
                self.assertIsNotNone(scenarios_map[key]["flip"])
            hypotheses = model["inventory_hypotheses"]["hypotheses"]
            self.assertEqual(len(hypotheses), 6)
            for item in hypotheses.values():
                self.assertEqual(item["scenario_label"], "Estimado")
                self.assertTrue(item["is_hypothesis"])
                self.assertIn("não representa posição real", item["origin"])
            self.assertEqual(hypotheses["reference"]["flip"], model["flip"])
            self.assertEqual(hypotheses["inverted"]["regime"],
                             "Short Gamma" if model["regime"] == "Long Gamma" else "Long Gamma")
            self.assertAlmostEqual(hypotheses["inverted"]["flip"], model["flip"])
            self.assertIn("stability", model)
            self.assertGreater(model["stability"]["n_finite_flips"], 0)
            self.assertGreater(model["stability"]["n_scenarios"], 7)
            self.assertTrue(model["stability"]["multiple_root_scenarios"])
        # Concentração de OI é calculada e independe de inventário real.
        concentration = self.estimate["oi_concentration"]
        self.assertEqual(concentration["unknown_oi_count"], 0)
        self.assertAlmostEqual(concentration["total_known_oi"], 214333946.0)
        self.assertGreater(concentration["top_3_strike_share"], 0.0)

    def test_market_gamma_page_in_temp_exposes_estimated_and_keeps_observed(self):
        with tempfile.TemporaryDirectory() as folder:
            output = os.path.join(folder, "market_gamma.html")
            argv = [
                "bova11_market_gamma.py", "--data-dir", str(ROOT / "data"),
                "--output", output, "--ref-date", "2026-12-17",
                "--ref-tag", "17dez", "--spot", "162.69",
                "--spot-history-file", str(ROOT / "history" / "bova11_spot_history.json"),
            ]
            with patch("sys.argv", argv), contextlib.redirect_stdout(io.StringIO()):
                market.main()
            html = Path(output).read_text(encoding="utf-8")
        payload = json.loads(html.split("const DATA = ", 1)[1].split(";\n", 1)[0])
        aggregate = payload["curves"]["AGREGADO"]
        self.assertIsNone(aggregate["gamma_atual"])
        self.assertIsNone(aggregate["modeled"]["flip"])
        self.assertTrue(payload["expiry_scenarios"]["static"]["partial"])
        estimated = payload["estimated_scenarios"]
        self.assertTrue(estimated["available"])
        self.assertAlmostEqual(estimated["models"]["informed_bsm_gaps"]["net"] / 1e6,
                               57.90, delta=0.05)
        self.assertAlmostEqual(estimated["models"]["bsm_uniform"]["flip"],
                               163.40, delta=0.10)
        self.assertTrue(estimated["agreement"]["regime_divergent"])
        for text in ("Cenários estimados", "Estimado parcial com cobertura explícita",
                     "Concordância entre modelos", "Divergência de regime",
                     "Hipótese de inventário", "não é posição real",
                     "sem zero imputado", "Retirada isolada", "GEX bruto/dia",
                     "múltiplas raízes"):
            self.assertIn(text, html)


class MarketGammaEstimatedMissingTests(unittest.TestCase):
    def test_market_estimated_surface_missing_gamma_and_iv_does_not_crash(self):
        with tempfile.TemporaryDirectory() as folder:
            write_close_csv(folder, gamma="-", iv="-", oi="10")
            result = market._build_estimated_scenarios(
                folder, "2026-10-08", 180.0,
            )
        self.assertTrue(result["available"])
        for model in result["models"].values():
            self.assertEqual(model["label"], "Estimado")
            self.assertIsNone(model["net"])
            self.assertIsNone(model["flip"])
            self.assertTrue(model["partial"])
            self.assertEqual(model["coverage"], 0.0)

    def test_observed_16_dez_compensation_remains_unchanged(self):
        import bova11_auto as auto

        expiries = auto.discover_expirations("16dez", "15dez")
        chains = {entry["label"]: auto.parse_fech_csv(ROOT / "data" / entry["fech_d"])
                  for entry in expiries}
        static = scenarios.static_gex_scenario(chains, 161.05, session_iso="2026-12-16")
        self.assertAlmostEqual(static["net"] / 1e6, -31.06, delta=0.02)
        self.assertAlmostEqual(static["gross"] / 1e6, 1239.63, delta=0.02)
        self.assertAlmostEqual(static["compensation"] * 100.0, 97.49, delta=0.02)
        self.assertEqual(static["regime"], "Short Gamma")


if __name__ == "__main__":
    unittest.main()
