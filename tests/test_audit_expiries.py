import contextlib
import io
import os
import re
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bova11_gravity as gravity
import bova11_max_pain as max_pain
import bova11_oi_stats_light as oi_stats


EXPECTED_16DEC = [
    # exp_date, dte, max_pain, total_oi, net_gex_em_milhoes
    ("2026-12-18", 2, 170.0, 86_073_000.0, -44.42),
    ("2026-12-23", 7, 165.0, 5_591_425.0, -5.47),
    ("2026-12-30", 14, 165.0, 2_439_362.0, 1.97),
    ("2027-01-08", 23, 165.0, 54_488_474.0, 1.24),
    ("2027-01-15", 30, 169.0, 56_742_000.0, 15.61),
]


def _write_synthetic_close(folder: Path, label: str, tag: str, *, week_suffix: str,
                           month_code: str, put_month_code: str) -> Path:
    path = folder / f"venc {label} fechamento ({tag}).csv"
    lines = [";".join([f"col{i}" for i in range(23)])]
    rows = [
        (180, 10, 20, 0.7, -0.3),
        (190, 50, 40, 0.5, -0.5),
        (200, 20, 10, 0.3, -0.7),
    ]
    for strike, call_oi, put_oi, call_delta, put_delta in rows:
        row = ["0"] * 23
        row[0] = f"BOVA{month_code}{strike}{week_suffix}"
        row[22] = f"BOVA{put_month_code}{strike}{week_suffix}"
        row[1], row[21] = "1,00", "1,00"
        row[2], row[20] = str(call_oi), str(put_oi)
        row[3], row[19] = f"{call_delta:g}".replace(".", ","), f"{put_delta:g}".replace(".", ",")
        row[4], row[18] = "0,02", "0,02"
        row[5], row[17] = "-0,10", "-0,10"
        row[6], row[16] = "0,10", "0,10"
        row[7], row[15] = "25,0", "25,0"
        row[8], row[14] = "10", "10"
        row[9], row[13] = "0,50", "0,50"
        row[10], row[12] = "0,60", "0,60"
        row[11] = str(strike)
        lines.append(";".join(row))
    path.write_text("\n".join(lines) + "\n", encoding="latin-1")
    return path


class AuditExpiryParity16DecTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = date(2026, 12, 16)
        cls.spot = 161.05
        cls.data_dir = ROOT / "data"

        cls.max_configs = max_pain._discover_expirations(cls.data_dir, "16dez", cls.ref)
        cls.max_results = [
            max_pain.analyze_expiration(cls.data_dir, cfg, cls.ref, cls.spot)
            for cfg in cls.max_configs
            if cfg["exp_date"] and cfg["exp_date"] > cls.ref.isoformat()
        ]

        with contextlib.redirect_stdout(io.StringIO()):
            cls.gravity_results = gravity.analyze_all(cls.data_dir, cls.ref, "16dez", cls.spot)

        cls.oi_configs = oi_stats._discover_expirations(cls.data_dir, "16dez", cls.ref)
        cls.oi_results = [
            oi_stats.analyze_one(cls.data_dir, cfg, cls.ref, cls.spot)
            for cfg in cls.oi_configs
            if cfg["exp_date"] and cfg["exp_date"] > cls.ref.isoformat()
        ]

        cls.max_html = max_pain.generate_dashboard(cls.max_results, cls.spot, cls.ref, "16dez")
        cls.gravity_html = gravity.generate_html(cls.gravity_results, cls.ref)
        cls.oi_html = oi_stats.generate_dashboard(cls.oi_results, cls.ref, "16dez")

    def test_common_inventory_orders_five_expiries_and_resolves_january_2027(self):
        expected_dates = [row[0] for row in EXPECTED_16DEC]
        for name, configs in (
            ("max_pain", self.max_configs),
            ("gravity", gravity.discover_expirations(self.data_dir, "16dez", self.ref)),
            ("oi_stats", self.oi_configs),
        ):
            with self.subTest(module=name):
                self.assertEqual([cfg["exp_date"] for cfg in configs], expected_dates)
                self.assertEqual(len(configs), 5)
                self.assertEqual(configs[-2]["exp_date"], "2027-01-08")
                self.assertEqual(configs[-1]["exp_date"], "2027-01-15")

    def test_max_pain_parity_scores_dte_and_gex_for_16dec(self):
        self.assertEqual(len(self.max_results), 5)
        expected_scores = [39, 40, 51, 45, 41]
        for result, expected, score in zip(self.max_results, EXPECTED_16DEC, expected_scores):
            exp_date, dte, mp, total_oi, gex_m = expected
            self.assertEqual(result.exp_date, exp_date)
            self.assertEqual(result.dte, dte)
            self.assertEqual(result.max_pain, mp)
            self.assertAlmostEqual(result.total_call_oi + result.total_put_oi, total_oi)
            self.assertAlmostEqual(round(result.net_gex / 1_000_000, 2), gex_m)
            self.assertEqual(result.total_score, score)
            self.assertEqual(result.max_possible, 70)
            self.assertNotIn("%", result.verdict)
        self.assertEqual([r.dte for r in self.max_results], [2, 7, 14, 23, 30])
        self.assertAlmostEqual(round(self.max_results[0].distance_pct, 2), 5.56)
        self.assertAlmostEqual(round(self.max_results[4].distance_pct, 2), 4.94)

    def test_gravity_parity_dte_centers_and_convergence_for_16dec(self):
        self.assertEqual(len(self.gravity_results), 5)
        expected_conv = [0.0, 55.7, 88.4, 32.5, 61.8]
        for result, expected, conv in zip(self.gravity_results, EXPECTED_16DEC, expected_conv):
            exp_date, dte, mp, total_oi, gex_m = expected
            self.assertEqual(result.exp_date, exp_date)
            self.assertEqual(result.dte, dte)
            self.assertEqual(result.max_pain, mp)
            self.assertAlmostEqual(result.total_oi, total_oi)
            self.assertAlmostEqual(round(result.net_gex / 1_000_000, 2), gex_m)
            self.assertAlmostEqual(round(result.convergence_score, 1), conv, delta=0.15)
            for value in (result.mu_oi, result.mu_gex, result.mu_dex):
                self.assertIsNotNone(value)
            self.assertFalse(result.warnings)
        self.assertEqual([r.dte for r in self.gravity_results], [2, 7, 14, 23, 30])

    def test_oi_stats_parity_and_three_strike_concentration_for_16dec(self):
        self.assertEqual(len(self.oi_results), 5)
        expected_top3 = [25.6, 21.0, 23.1, 99.1, 30.0]
        for result, expected, top3 in zip(self.oi_results, EXPECTED_16DEC, expected_top3):
            exp_date, dte, mp, total_oi, _ = expected
            dist = result.dist
            self.assertEqual(result.exp_date, exp_date)
            self.assertEqual(result.dte, dte)
            self.assertEqual(dist.max_pain, mp)
            self.assertAlmostEqual(dist.total_oi_sum, total_oi)
            self.assertEqual(dist.oi_coverage, 1.0)
            self.assertEqual(len(dist.top_strikes), 3)
            self.assertAlmostEqual(round(dist.top3_share, 1), top3, delta=0.2)
            self.assertAlmostEqual(sum(row["share"] for row in dist.top_strikes), dist.top3_share)
            self.assertLessEqual(dist.top3_share, 100.0)
            totals = [row["total_oi"] for row in dist.top_strikes]
            self.assertEqual(totals, sorted(totals, reverse=True))
            for row in dist.top_strikes:
                self.assertEqual(row["strike"], round(row["strike"]))
                self.assertGreaterEqual(row["share"], 0)
        self.assertEqual(self.oi_results[3].dist.concentration_grade, "Alta concentração")

    def test_max_pain_ui_is_points_focused_and_mobile_safe(self):
        html = self.max_html
        self.assertIn("39/70 pontos", html)
        self.assertIn("não é probabilidade", html)
        self.assertNotIn("stroke-dasharray", html)
        self.assertIn("Preço de menor desembolso", html)
        self.assertIn("vence em", html)
        self.assertIn("18/12/2026", html)
        self.assertIn("08/01/2027", html)
        self.assertIn("15/01/2027", html)
        self.assertEqual(html.count('data-exp-tab="'), 5)
        self.assertEqual(html.count('data-exp-panel="'), 5)
        self.assertEqual(html.count('role="tab"'), 5)
        self.assertIn('aria-controls="exp0"', html)
        self.assertIn('class="exp-card exp-panel is-active"', html)
        self.assertNotIn('<details class="guide-box" open>', html)
        self.assertIn("min-height:44px", html)
        self.assertIn("focus-visible", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn("no-chart", html)
        self.assertIn('class="chart-fallback"', html)
        self.assertIn("Mínimo de perda total", html)
        self.assertNotIn("NaN", html)

    def test_gravity_ui_focuses_expiry_and_explains_center_weighting(self):
        html = self.gravity_html
        self.assertEqual(html.count('data-exp-tab="'), 5)
        self.assertEqual(html.count('data-exp-panel="'), 5)
        self.assertIn("18/12/2026", html)
        self.assertIn("08/01/2027", html)
        self.assertIn("15/01/2027", html)
        self.assertIn("/100 pontos", html)
        self.assertIn("não é probabilidade", html)
        self.assertIn("Mapa gravitacional — centros sobrepostos na mesma escala de strikes", html)
        self.assertIn("data-center-detail=", html)
        self.assertIn("ponderada pelo módulo do GEX líquido", html)
        self.assertIn("ponderada pelo módulo do DEX líquido", html)
        self.assertIn("aria-live=\"polite\"", html)
        self.assertIn('<details class="guide-box">', html)
        self.assertNotIn('<details class="guide-box" open>', html)
        self.assertIn("min-height:44px", html)
        self.assertIn("focus-visible", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn("no-chart", html)
        self.assertIn('class="chart-fallback"', html)
        self.assertIn("GEX líquido", html)
        self.assertNotIn("NaN", html)

    def test_oi_stats_ui_has_single_expiry_focus_comparator_and_top3(self):
        html = self.oi_html
        self.assertEqual(html.count('data-exp-tab="'), 5)
        self.assertEqual(html.count('data-exp-panel="'), 5)
        self.assertIn("Comparador opcional", html)
        self.assertIn('id="compare-select"', html)
        self.assertIn('id="compareBox" hidden', html)
        self.assertIn("Concentração em três strikes", html)
        self.assertIn("Os três maiores strikes somam", html)
        self.assertIn("99.1%", html)
        self.assertIn("Top 3 strikes", html)
        self.assertIn("18/12/2026", html)
        self.assertIn("08/01/2027", html)
        self.assertIn("15/01/2027", html)
        self.assertIn("updateCompare", html)
        self.assertIn("cmpTable", html)
        self.assertIn("min-height:44px", html)
        self.assertIn("focus-visible", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn("no-chart", html)
        self.assertIn('class="chart-fallback"', html)
        self.assertIn("descri", html.lower())
        self.assertIn('<details class="guide-box">', html)
        self.assertIn('<details class="glossary">', html)
        self.assertNotIn('<details class="guide-box" open>', html)
        self.assertNotIn("Rejeita H₀", html)
        self.assertNotIn("p-valor", html)
        self.assertNotIn("NaN", html)
        self.assertIsNone(re.search(r"\bnan\b", html.lower()))


class AuditExpirySyntheticTests(unittest.TestCase):
    def _make_pair(self):
        tmp = tempfile.TemporaryDirectory()
        folder = Path(tmp.name)
        _write_synthetic_close(
            folder, "8 jan W1", "16dez", week_suffix="W1",
            month_code="A", put_month_code="M",
        )
        _write_synthetic_close(
            folder, "15 jan Mensal", "16dez", week_suffix="",
            month_code="A", put_month_code="M",
        )
        return tmp, folder

    def test_cross_year_synthetic_discovery_and_analysis_parity(self):
        tmp, folder = self._make_pair()
        try:
            ref = date(2026, 12, 16)
            with contextlib.redirect_stdout(io.StringIO()):
                gravity_results = gravity.analyze_all(folder, ref, "16dez", 190.0)
            max_configs = max_pain._discover_expirations(folder, "16dez", ref)
            max_results = [max_pain.analyze_expiration(folder, cfg, ref, 190.0) for cfg in max_configs]
            oi_configs = oi_stats._discover_expirations(folder, "16dez", ref)
            oi_results = [oi_stats.analyze_one(folder, cfg, ref, 190.0) for cfg in oi_configs]

            expected_dates = ["2027-01-08", "2027-01-15"]
            self.assertEqual([r.exp_date for r in max_results], expected_dates)
            self.assertEqual([r.exp_date for r in gravity_results], expected_dates)
            self.assertEqual([r.exp_date for r in oi_results], expected_dates)
            self.assertEqual([r.dte for r in max_results], [23, 30])
            self.assertEqual([r.dte for r in gravity_results], [23, 30])
            self.assertEqual([r.dte for r in oi_results], [23, 30])
            for result in max_results + gravity_results:
                self.assertEqual(result.max_pain, 190.0)
                self.assertAlmostEqual(result.total_call_oi + result.total_put_oi if hasattr(result, "total_call_oi") else result.total_oi, 150.0)
                self.assertAlmostEqual(result.net_gex, 72.2, places=6)
            for result in oi_results:
                self.assertEqual(result.dist.max_pain, 190.0)
                self.assertAlmostEqual(result.dist.total_oi_sum, 150.0)
                self.assertAlmostEqual(result.dist.top3_share, 100.0)
        finally:
            tmp.cleanup()

    def test_common_inventory_keeps_previous_active_expiry_without_close(self):
        tmp = tempfile.TemporaryDirectory()
        folder = Path(tmp.name)
        try:
            _write_synthetic_close(
                folder, "8 jan W1", "16dez", week_suffix="W1",
                month_code="A", put_month_code="M",
            )
            (folder / "venc 23 dez W4 fechamento (15dez Volume).csv").write_text(
                "header\n", encoding="latin-1")
            ref = date(2026, 12, 16)
            listings = {
                "max_pain": max_pain._discover_expirations(folder, "16dez", ref),
                "gravity": gravity.discover_expirations(folder, "16dez", ref),
                "oi_stats": oi_stats._discover_expirations(folder, "16dez", ref),
            }
            for name, configs in listings.items():
                with self.subTest(module=name):
                    self.assertEqual([cfg["exp_date"] for cfg in configs], ["2026-12-23", "2027-01-08"])
                    missing = configs[0]
                    self.assertFalse(missing.get("file"))
                    self.assertTrue(configs[1].get("file"))
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
