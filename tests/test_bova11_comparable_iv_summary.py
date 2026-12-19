import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bova11_auto as auto
import bova11_insights_auto as insights


def option(strike=161, call_iv=None, put_iv=25.0, call_oi=100, put_oi=120,
           call_ticker="BOVAL161", put_ticker="BOVAX161"):
    return {
        "strike": strike,
        "c_ticker": call_ticker,
        "p_ticker": put_ticker,
        "c_oi": call_oi,
        "p_oi": put_oi,
        "c_iv": call_iv,
        "p_iv": put_iv,
        "c_last": 2.0,
        "p_last": 2.0,
        "c_gamma": 0.01,
        "p_gamma": 0.01,
        "c_delta": 0.5,
        "p_delta": -0.5,
        "c_theta": -0.1,
        "p_theta": -0.1,
        "c_vega": 0.2,
        "p_vega": 0.2,
    }


class ComparableContractSummaryTests(unittest.TestCase):
    def test_only_paired_series_drive_deltas_and_entries_exits_stay_separate(self):
        series_d = {
            ("d", "call", "A", 100.0): {"oi": 150, "volume": 10},
            ("d", "call", "B", 101.0): {"oi": 40, "volume": None},
            ("d", "put", "C", 100.0): {"oi": 0, "volume": 0},
        }
        series_d1 = {
            ("d", "call", "A", 100.0): {"oi": 100, "volume": 4},
            ("d", "call", "X", 99.0): {"oi": 70, "volume": 5},
            ("d", "put", "C", 100.0): {"oi": 0, "volume": 0},
        }
        for module in (auto, insights):
            with self.subTest(module=module.__name__):
                summary = module.build_comparable_summary(series_d, series_d1)
                self.assertEqual(summary["d_series"], 3)
                self.assertEqual(summary["d1_series"], 3)
                self.assertEqual(summary["comparable_series"], 2)
                self.assertEqual(summary["entered_series"], 1)
                self.assertEqual(summary["exited_series"], 1)
                self.assertEqual(summary["delta_oi"], 50.0)
                self.assertEqual(summary["delta_volume"], 6.0)
                self.assertEqual(summary["missing_volume_series"], 0)
                self.assertEqual(summary["missing_oi_series"], 0)
                # Ausência de volume na entrada não virá zero nem vira fluxo.
                self.assertIsNone(summary["entered_volume"])
                self.assertEqual(summary["entered_oi"], 40.0)
                self.assertEqual(summary["exited_oi"], 70.0)
                self.assertEqual(summary["exited_volume"], 5.0)
                self.assertTrue(summary["partial"])
                self.assertFalse(summary["missing_data"])
                self.assertNotIn("fluxo positivo", summary["note"].lower())
                self.assertIn("não são fluxo", summary["note"])

    def test_missing_oi_is_counted_and_not_imputed_as_zero(self):
        for module in (auto, insights):
            summary = module.build_comparable_summary(
                {("e", "call", "A", 100.0): {"oi": 50, "volume": 3},
                 ("e", "call", "B", 101.0): {"oi": None, "volume": 2}},
                {("e", "call", "A", 100.0): {"oi": 30, "volume": 1},
                 ("e", "call", "B", 101.0): {"oi": 20, "volume": 1}},
            )
            with self.subTest(module=module.__name__):
                self.assertEqual(summary["comparable_series"], 2)
                self.assertEqual(summary["comparable_with_oi"], 1)
                self.assertEqual(summary["missing_oi_series"], 1)
                self.assertEqual(summary["delta_oi"], 20.0)
                self.assertTrue(summary["partial"])
                self.assertTrue(summary["missing_data"])

    def test_build_exp_data_keeps_observed_totals_and_marks_estimated_iv(self):
        estimate = {
            "value": 17.57, "origin": "estimated", "method": "term_total_variance",
            "methods": {"term_total_variance": 4}, "origins": {"imputed": 4},
            "points": 4, "strikes": [161.0, 162.0, 163.0, 164.0], "radius": 2.0,
            "reason": None, "source": "bova11_iv_surface.build_iv_surface",
        }
        iv_estimates = {
            "current": {"23 dez W4": estimate},
            "previous": {"23 dez W4": dict(estimate, value=17.20)},
        }
        for module in (auto, insights):
            with self.subTest(module=module.__name__):
                current = [option(call_iv=None, call_oi=150, put_oi=120)]
                previous = [option(call_iv=None, call_oi=100, put_oi=100)]
                result = module.build_exp_data(
                    {"name": "23 dez W4", "color": "red"},
                    current, previous, {161: {"cv": 10, "pv": 4}}, {161: {"cv": 6, "pv": 2}},
                    162.69, iv_estimates=iv_estimates,
                )
                # Campo observado permanece ausente; estimativa fica separada.
                self.assertIsNone(result["iv_c_atm"])
                self.assertIsNone(result["iv_c_atm1"])
                self.assertEqual(result["iv_c_atm_estimated"], 17.57)
                self.assertEqual(result["iv_c_atm_estimated1"], 17.20)
                self.assertEqual(result["iv_c_atm_origin"], "estimated")
                self.assertEqual(result["iv_c_atm_label"], "Estimado")
                self.assertEqual(result["div_c_atm_estimated"], 0.37)
                self.assertIsNone(result["div_c_atm"])
                # OI observado e seus totais legados não são alterados/imputados.
                self.assertEqual(result["coi"], 150)
                self.assertEqual(result["coi1"], 100)
                self.assertEqual(result["dcoi"], 50)
                self.assertEqual(result["poi"], 120)
                self.assertEqual(result["poi1"], 100)
                self.assertEqual(result["dpoi"], 20)
                # Ambas as séries (call e put) são comparadas separadamente.
                self.assertEqual(result["comparable"]["delta_oi"], 70.0)
                self.assertEqual(result["comparable"]["delta_volume"], 6.0)


class ComparableIntegrationTests(unittest.TestCase):
    def _run_module(self, module):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patches = [
            patch.object(module, "OUTPUT_DIR", temp.name),
            patch.object(module, "discover_dates", return_value=("17dez", "16dez")),
            patch.object(module, "ask_spot", return_value=162.69),
        ]
        if module is insights:
            import bova11_technical
            patches.append(patch.object(bova11_technical, "daily_chart", return_value=""))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            module.main()
        stdout = captured.getvalue()
        outputs = list(Path(temp.name).glob("*.html"))
        return stdout, outputs

    def test_actual_16_17_december_comparable_summary_and_estimated_call_iv(self):
        for module in (auto, insights):
            with self.subTest(module=module.__name__):
                stdout, outputs = self._run_module(module)
                html = "\n".join(path.read_text(encoding="utf-8") for path in outputs)
                self.assertTrue(outputs)
                self.assertIn("368 de 386", stdout)
                self.assertIn("5822412.0", stdout)
                self.assertIn("132510505.3", stdout)
                self.assertIn("23 dez W4: 17.57% (Estimado", stdout)
                self.assertIn("30 dez W5: 17.82% (Estimado", stdout)
                self.assertIn("8 jan W1: 17.78% (Estimado", stdout)
                self.assertIn("368 de 386", html)
                self.assertIn("<th>ΔOI comparável</th>", html)
                self.assertIn("<th>ΔVolume comparável</th>", html)
                self.assertIn("5822412", html)
                self.assertIn("132510505.3", html)
                self.assertIn("17.57", html)
                self.assertIn("17.82", html)
                self.assertIn("17.78", html)
                self.assertIn("Estimado", html)
                self.assertIn("Observado", html)
                self.assertIn("Indisponível", html)
                self.assertIn("não são fluxo", html)
                if module is auto:
                    self.assertIn("signedDelta(exp.comparable?.delta_oi)", html)
                    self.assertIn("signedDelta(exp.comparable?.delta_volume)", html)
                    self.assertIn('"iv_c_atm": null', html)
                    self.assertIn('"iv_c_atm_origin": "estimated"', html)
                    self.assertIn('"iv_c_atm_estimated": 17.57', html)
                else:
                    self.assertIn("<td>+747k</td><td>+2.4M</td><td>17.57% · Estimado</td>", html)
                    self.assertIn('data-iv-call-origin="estimated"', html)
                    self.assertIn('data-iv-call-value="17.57"', html)
                    self.assertIn('data-comparable-delta_oi="5822412.0"', html)
                    self.assertIn('data-comparable-delta_volume="132510505.3"', html)


if __name__ == "__main__":
    unittest.main()
