import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bova11_diagnostico_4d as diagnostic


def make_record(side, strike, oi, iv=None, *, greeks=None, sources=None,
                expiry="18 dez Mensal", t=0.1, iv_reason=None):
    greeks = greeks or {}
    sources = sources or {}
    resolved = {key: greeks.get(key) for key in ("delta", "gamma", "vega", "theta")}
    resolved_sources = {key: sources.get(key) for key in ("delta", "gamma", "vega", "theta")}
    return {
        "date": "2026-12-17",
        "expiry": expiry,
        "strike": strike,
        "side": side,
        "ticker": f"BOVA{side[0].upper()}{strike}",
        "oi": oi,
        "iv": iv,
        "T": t,
        "iv_reason": iv_reason,
        "greeks": resolved,
        "greek_sources": resolved_sources,
    }


class EstimatedDiagnosticHelperTests(unittest.TestCase):
    def test_combined_prioritizes_informed_greek_even_when_zero_and_fills_gaps_with_bsm(self):
        informed_a = {"gamma": 0.0, "delta": 0.5, "vega": 0.0, "theta": 0.0}
        informed_c = {"gamma": 0.01, "delta": 0.5, "vega": 0.01, "theta": -0.01}
        records = [
            make_record("call", 100, 100, 0.20, greeks=informed_a,
                        sources={k: "input" for k in informed_a}),
            make_record("put", 100, 100, 0.20),  # lacuna preenchida por BSM
            make_record("call", 105, 100, None, greeks=informed_c,
                        sources={k: "input" for k in informed_c}),
            make_record("put", 105, 0, None),  # OI zero não exige grega
        ]
        result = diagnostic.estimated_legacy_diagnostic(
            records, 100.0, rate=0.0, scale_hypothesis=True
        )
        combined_gex = result["combined"]["metrics"]["gex"]
        bsm_gex = result["bsm"]["metrics"]["gex"]

        # A grega informada zero do call 100 foi preservada; o BSM uniforme
        # usaria o gamma BSM desse mesmo call.
        call_a_bsm = diagnostic.bs_greeks(100.0, 100, 0.20, 0.1, "call", 0.0)
        put_b_bsm = diagnostic.bs_greeks(100.0, 100, 0.20, 0.1, "put", 0.0)
        expected_combined_gex = (
            0.01 * 100 * 100.0 * 100.0 * 0.01  # call 105 informado
            - put_b_bsm["gamma"] * 100 * 100.0 * 100.0 * 0.01
        )
        expected_bsm_gex = (
            call_a_bsm["gamma"] * 100 * 100.0 * 100.0 * 0.01
            - put_b_bsm["gamma"] * 100 * 100.0 * 100.0 * 0.01
        )
        self.assertAlmostEqual(combined_gex["value"], expected_combined_gex, places=6)
        self.assertAlmostEqual(bsm_gex["value"], expected_bsm_gex, places=6)
        self.assertNotAlmostEqual(combined_gex["value"], bsm_gex["value"], places=6)

        self.assertAlmostEqual(combined_gex["coverage_oi"], 1.0)
        self.assertTrue(combined_gex["available"])
        self.assertEqual(combined_gex["zero_legs"], 1)
        self.assertAlmostEqual(combined_gex["origins"]["observed"]["share_oi"], 200 / 300)
        self.assertAlmostEqual(combined_gex["origins"]["estimated"]["share_oi"], 100 / 300)
        self.assertEqual(combined_gex["origins"]["observed"]["legs"], 2)
        self.assertEqual(combined_gex["origins"]["estimated"]["legs"], 1)

        # BSM uniforme não tem IV para o call 105: cobertura baixa e indisponível.
        self.assertAlmostEqual(bsm_gex["coverage_oi"], 200 / 300)
        self.assertTrue(bsm_gex["low_coverage"])
        self.assertFalse(bsm_gex["available"])
        self.assertIn("cobertura baixa", " ".join(bsm_gex["blocking_reasons"]))
        self.assertIsNone(result["bsm"]["scenario_num"])
        self.assertEqual(bsm_gex["origins"]["observed"]["legs"], 0)
        self.assertEqual(bsm_gex["origins"]["estimated"]["legs"], 2)

    def test_scale_hypothesis_blocks_mixed_vega_theta_classification(self):
        greeks = {"gamma": 0.01, "delta": 0.5, "vega": 0.1, "theta": -0.1}
        sources = {key: "input" for key in greeks}
        records = [
            make_record("call", 95, 100, 0.20, greeks=greeks, sources=sources),
            make_record("put", 100, 100, 0.20,
                        greeks={"gamma": 0.005, "delta": -0.8, "vega": 0.1, "theta": -0.1},
                        sources=sources),
        ]
        blocked = diagnostic.estimated_legacy_diagnostic(
            records, 100.0, rate=0.0, scale_hypothesis=False
        )
        for metric in ("vex", "tex"):
            combined_metric = blocked["combined"]["metrics"][metric]
            self.assertFalse(combined_metric["available"])
            self.assertIsNone(combined_metric["value"])
            self.assertEqual(combined_metric["signal"], "N/A")
            self.assertIn(
                "hipótese explícita de escala de Vega/Theta não assumida",
                " ".join(combined_metric["blocking_reasons"]),
            )
        self.assertIsNone(blocked["combined"]["scenario_num"])
        self.assertIsNone(blocked["bsm"]["scenario_num"])
        self.assertIn("escala", " ".join(blocked["combined"]["scenario_reasons"]))

        allowed = diagnostic.estimated_legacy_diagnostic(
            records, 100.0, rate=0.0, scale_hypothesis=True
        )
        for metric in ("vex", "tex"):
            self.assertTrue(allowed["combined"]["metrics"][metric]["available"])
            self.assertTrue(allowed["combined"]["metrics"][metric]["experimental_scale"])
        self.assertIsNotNone(allowed["combined"]["scenario_num"])
        self.assertIsNotNone(allowed["bsm"]["scenario_num"])

    def test_missing_expiry_blocks_classification_even_if_loaded_rows_are_complete(self):
        surface = {"records": [make_record("call", 100, 500, 0.2)]}
        html = diagnostic.estimated_diagnosis_detail(surface, SimpleNamespace(spot_d=100), incomplete=True)
        self.assertIn("vencimentos ausentes", html)
        self.assertNotIn("cenário #", html)

    def test_low_coverage_unknown_oi_and_zeros_do_not_create_false_classification(self):
        # Cobertura baixa: OI grande sem IV/grega e OI pequeno coberto.
        low_records = [
            make_record("call", 100, 900, None, iv_reason="cotacao_unilateral_ou_ausente"),
            make_record("put", 100, 900, None, iv_reason="cotacao_unilateral_ou_ausente"),
            make_record("call", 110, 50, 0.20,
                        greeks={"gamma": 0.01, "delta": 0.5, "vega": 0.1, "theta": -0.1},
                        sources={k: "input" for k in ("gamma", "delta", "vega", "theta")}),
        ]
        low = diagnostic.estimated_legacy_diagnostic(
            low_records, 100.0, rate=0.0, scale_hypothesis=True
        )
        combined = low["combined"]["metrics"]["gex"]
        self.assertAlmostEqual(combined["coverage_oi"], 50 / 1850)
        self.assertTrue(combined["low_coverage"])
        self.assertFalse(combined["available"])
        self.assertIn("cobertura baixa", " ".join(combined["reasons"]))
        self.assertIn("sem IV válida na superfície", " ".join(combined["reasons"]))
        self.assertIsNone(low["combined"]["scenario_num"])

        # OI ausente não vira zero nem cobertura 100%.
        unknown = diagnostic.estimated_legacy_diagnostic(
            [make_record("call", 100, None, 0.20)], 100.0, rate=0.0,
            scale_hypothesis=True,
        )
        metric = unknown["combined"]["metrics"]["gex"]
        self.assertIsNone(metric["value"])
        self.assertIsNone(metric["coverage_oi"])
        self.assertFalse(metric["available"])
        self.assertIn("OI ausente", " ".join(metric["reasons"]))
        self.assertIn("cobertura de OI desconhecida", " ".join(metric["reasons"]))

        # Zeros observados permanecem zeros, mas GEX/DEX zero bloqueiam a matriz.
        zeros = {"gamma": 0.0, "delta": 0.0, "vega": 0.0, "theta": 0.0}
        zero_records = [
            make_record("call", 100, 100, 0.20, greeks=zeros,
                        sources={k: "input" for k in zeros}),
            make_record("put", 100, 100, 0.20, greeks=zeros,
                        sources={k: "input" for k in zeros}),
        ]
        zero = diagnostic.estimated_legacy_diagnostic(
            zero_records, 100.0, rate=0.0, scale_hypothesis=True
        )
        for metric in ("gex", "dex", "vex", "tex"):
            data = zero["combined"]["metrics"][metric]
            self.assertEqual(data["value"], 0.0)
            self.assertIsNotNone(data["value_m"])
        self.assertEqual(zero["combined"]["metrics"]["gex"]["signal"], "N/A")
        self.assertEqual(zero["combined"]["metrics"]["dex"]["signal"], "N/A")
        self.assertEqual(zero["combined"]["metrics"]["vex"]["signal"], "BAIXO")
        self.assertEqual(zero["combined"]["metrics"]["tex"]["signal"], "BAIXO")
        self.assertIn("total zero", " ".join(zero["combined"]["scenario_reasons"]))
        self.assertIsNone(zero["combined"]["scenario_num"])

        # Sem registros: indisponível, não zero.
        empty = diagnostic.estimated_legacy_diagnostic(
            [], 100.0, rate=0.0, scale_hypothesis=True
        )
        empty_metric = empty["combined"]["metrics"]["gex"]
        self.assertIsNone(empty_metric["value"])
        self.assertIsNone(empty_metric["coverage_oi"])
        self.assertFalse(empty_metric["available"])
        self.assertIn("sem registros na superfície de IV", " ".join(empty_metric["reasons"]))

    def test_detail_html_shows_origins_reasons_and_indisponibilidade(self):
        args = SimpleNamespace(spot_d=100.0)
        surface = {
            "records": [
                make_record("call", 100, 900, None,
                            iv_reason="cotacao_unilateral_ou_ausente"),
                make_record("call", 110, 50, 0.20,
                            greeks={"gamma": 0.01, "delta": 0.5, "vega": 0.1, "theta": -0.1},
                            sources={k: "input" for k in ("gamma", "delta", "vega", "theta")}),
            ],
            "coverage": {"total": 2, "observed": 0, "recalculated": 0,
                         "imputed": 0, "missing": 2},
        }
        html = diagnostic.estimated_diagnosis_detail(
            surface, args, scale_hypothesis=False
        )
        for needle in (
            "Diagnóstico condicional estimado",
            "separado do observado",
            "sem previsão",
            "Observado",
            "Estimado",
            "Indisponível",
            "Motivos:",
            "cobertura baixa",
            "Hipótese explícita de escala não assumida",
            "sem IV válida na superfície",
            "OI zero",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, html)


class EstimatedDiagnosticIntegrationTests(unittest.TestCase):
    def test_17dex_shows_combined_vs_bsm_divergence_preserving_observed_blocks(self):
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "4d.html"
            args = [
                "4d", "--data-dir", str(ROOT / "data"), "--output", str(page),
                "--ref-date", "2026-12-17", "--ref-tag", "17dez",
                "--spot-d", "162.69", "--spot-d1", "161.05",
            ]
            with patch("sys.argv", args), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(diagnostic, "build_html", wraps=diagnostic.build_html) as render:
                self.assertEqual(diagnostic.main(), 0)
            kwargs = render.call_args.kwargs
            html = page.read_text(encoding="utf-8")

        # Bloqueios observados preservados.
        self.assertIsNone(kwargs["total_gex"])
        self.assertIsNone(kwargs["gamma_flip"])
        self.assertEqual(kwargs["scenario_key"], ("N/A", "N/A", "N/A", "N/A"))
        self.assertIn("Diagnóstico indisponível", html)
        self.assertIn("GEX combinado parcial", html)
        self.assertIn("Variação parcial do GEX modelado", html)

        # Diagnóstico estimado separado, números e divergência pedidos.
        for needle in (
            "Diagnóstico condicional estimado",
            "Combinado (grega informada prioritária, lacunas BSM)",
            "BSM uniforme",
            "+57,90 mi (parcial)",
            "-38,28 mi (parcial)",
            "cenário #13",
            "cenário #5",
            "Divergem entre si (#13 vs #5)",
            "divergência de sinal em GEX",
            "concordância em DEX, VEX e TEX",
            "Observado",
            "Estimado",
            "Indisponível",
            "Cobertura OI",
            "99,7%",
            "97,7%",
            "Hipótese explícita de escala",
            "Vega",
            "Theta",
            "sem previsão",
            "OI zero",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
