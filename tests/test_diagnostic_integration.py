import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bova11_diagnostico_4d as diagnostic


class DiagnosticIntegrationTests(unittest.TestCase):
    def generate(self, day, spot, previous, data_dir=ROOT / "data"):
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "4d.html"
            args = ["4d", "--data-dir", str(data_dir), "--output", str(page),
                    "--ref-date", f"2026-12-{day}", "--ref-tag", f"{day}dez",
                    "--spot-d", str(spot), "--spot-d1", str(previous)]
            with patch("sys.argv", args), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(diagnostic, "build_html", wraps=diagnostic.build_html) as render:
                self.assertEqual(diagnostic.main(), 0)
            return render.call_args.kwargs, page.read_text(encoding="utf-8")

    def test_weekly_volume_is_in_denominator_but_not_in_observed_signal(self):
        values, html = self.generate(17, 162.69, 161.05)
        self.assertIsNone(values["total_gex"])
        self.assertIsNone(values["gamma_flip"])
        self.assertAlmostEqual(values["per_strike"]["coverage"]["gamma"],
                               149739000 / 214333946)
        self.assertIn("69,9%", html)
        self.assertIn("GEX combinado parcial", html)
        self.assertIn("Variação parcial do GEX modelado", html)
        self.assertIn("Exclui entradas, saídas e séries incompletas", html)
        self.assertIn("IV por série", html)
        self.assertIn("Vanna · cotas/p.p.", html)
        self.assertIn("Vega · R$/p.p.", html)
        self.assertIn("Simulação de inventário indisponível", html)
        self.assertIn("Diagnóstico indisponível", html)

    def test_observed_aggregate_with_all_five_expiries(self):
        values, html = self.generate(16, 161.05, 160)
        self.assertAlmostEqual(values["total_gex"], -31.060139, places=5)
        self.assertIn("97,49%", html)
        self.assertIn("13,36", html)

    def test_missing_interest_and_iv_do_not_create_a_zero_or_flip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "venc 18 dez Mensal fechamento (16dez).csv"
            source = ROOT / "data" / path.name
            header, line = source.read_text(encoding="latin-1").splitlines()[:2]
            fields = line.split(";")
            fields[7] = fields[14] = "-"
            path.write_text(header + "\n" + ";".join(fields) + "\n", encoding="latin-1")
            values, html = self.generate(16, 161.05, 160.30, folder)
        for key in ("total_gex", "total_dex", "total_vex", "total_tex", "gamma_flip"):
            self.assertIsNone(values[key])
        self.assertIsNone(values["per_strike"]["coverage"]["gamma"])
        self.assertIn("cobertura desconhecida", html)
