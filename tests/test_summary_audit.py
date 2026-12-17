import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bova11_auto as auto
import bova11_insights_auto as insights


def option(strike=161, iv=25.0, gamma=0.01, oi=100):
    row = {"strike": strike}
    for side in ("c", "p"):
        row.update({
            f"{side}_oi": oi,
            f"{side}_iv": iv,
            f"{side}_last": 2.0,
            f"{side}_gamma": gamma,
            f"{side}_delta": 0.5 if side == "c" else -0.5,
            f"{side}_theta": -0.1,
            f"{side}_vega": 0.2,
        })
    return row


def write_session_files(folder, tag, when):
    for expiry in ("18 dez Mensal", "15 jan Mensal"):
        path = os.path.join(folder, f"venc {expiry} fechamento ({tag}).csv")
        Path(path).write_text("Header\n", encoding="latin-1")
        timestamp = when.timestamp()
        os.utime(path, (timestamp, timestamp))


class SummaryAuditTests(unittest.TestCase):
    def test_gross_concentration_and_signed_net_contribution_are_separate(self):
        values = {
            "18dez": -44419855.804397516,
            "23dez": -5467445.3434691625,
            "30dez": 1972025.7854601855,
            "08jan": 1242686.2126676203,
            "15jan": 15612449.793337502,
        }
        for module in (auto, insights):
            with self.subTest(module=module.__name__):
                result = module.compute_concentration(values)
                items = result["items"]
                gross = [items[key]["gross_share_pct"] for key in values]
                self.assertAlmostEqual(sum(gross), 100.0, places=4)
                self.assertAlmostEqual(items["18dez"]["gross_share_pct"], 64.644114, places=4)
                self.assertGreater(items["18dez"]["net_contribution_pct"], 0)
                self.assertLess(items["30dez"]["net_contribution_pct"], 0)
                self.assertNotEqual(items["18dez"]["gross_share_pct"],
                                    abs(items["18dez"]["net_contribution_pct"]))

    def test_no_exposure_keeps_concentration_unavailable(self):
        for module in (auto, insights):
            result = module.compute_concentration({"a": None, "b": None})
            self.assertIsNone(result["items"]["a"]["gross_share_pct"])
            self.assertIsNone(result["items"]["a"]["net_contribution_pct"])

    def test_chronological_expiry_order_and_year_reference(self):
        labels = ["8 jan W1", "15 jan Mensal", "18 dez Mensal", "23 dez W4", "30 dez W5"]
        expected = ["18 dez Mensal", "23 dez W4", "30 dez W5", "8 jan W1", "15 jan Mensal"]
        for module in (auto, insights):
            with self.subTest(module=module.__name__):
                ordered = sorted(labels, key=lambda label: module.expiry_sort_key(label, "2026-12-16"))
                self.assertEqual(ordered, expected)
                self.assertEqual(module.expiry_iso("8 jan W1", "2026-12-16"), "2027-01-08")
                self.assertEqual(module.expiry_dte("8 jan W1", "2026-12-16"), 23)
                self.assertEqual(module.expiry_dte("15 jan Mensal", "2026-12-16"), 30)
        self.assertEqual(insights.get_dte("8 jan W1", "16/Dez", reference_date="2026-12-16"), 23)
        self.assertEqual(insights.get_dte("8 jan W1", "16/Dez", year=2026), 23)

    def test_date_discovery_orders_year_boundary_and_pre_post_market(self):
        for module in (auto, insights):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as folder:
                write_session_files(folder, "31dez", datetime(2026, 12, 31, 18, 0))
                write_session_files(folder, "2jan", datetime(2027, 1, 2, 18, 0))
                with patch.object(module, "CSV_DIR", folder):
                    self.assertEqual(module.discover_dates(), ("2jan", "31dez"))
            with self.subTest(module=module.__name__, case="pre-post"), tempfile.TemporaryDirectory() as folder:
                write_session_files(folder, "5out", datetime(2026, 10, 5, 18, 0))
                write_session_files(folder, "5posout", datetime(2026, 10, 5, 22, 0))
                with patch.object(module, "CSV_DIR", folder), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(module.discover_dates(), ("5posout", None))

    def test_insights_html_shows_gross_concentration_net_contribution_and_coverage(self):
        rankings = {}
        gex_data = {}
        cases = [
            ("x", "18 dez Mensal", -44.42, "red"),
            ("y", "15 jan Mensal", 15.61, "grn"),
        ]
        for key, name, net, color in cases:
            rankings[key] = insights.build_exp_data({"name": name, "color": color}, [option()], [], {}, {}, 161.05)
            gex_data[key] = {
                "net": net, "static_regime": insights.gamma_regime(net),
                "model_regime": "Indisponível", "flip": None, "flips": [],
                "profile": [], "iv_coverage": 1.0, "gamma_coverage": 1.0,
                "oi_total": 200, "dom_s": 161, "dom_n": net,
            }
        result = insights.generate_insights(
            rankings, gex_data, 161.05, "16/Dez",
            reference_date="2026-12-16", agg_gex_total=-28.81,
        )
        with tempfile.TemporaryDirectory() as folder, patch.object(insights, "OUTPUT_DIR", folder):
            insights.generate_html(
                result, 161.05, -28.81, None, "Short Gamma", None, 0, "15/Dez", "16/Dez",
                missing_expiries=["30 dez W5"], aggregate_model_regime="Indisponível",
                reference_date="2026-12-16", aggregate_iv_coverage=0.8,
                aggregate_gamma_coverage=1.0, data_year="2026",
            )
            html = next(Path(folder).glob("bova11_insights_15Dez_vs_16Dez.html")).read_text(encoding="utf-8")

        self.assertIn("Concentração bruta", html)
        self.assertIn("Contribuição líquida", html)
        self.assertIn('data-share="74.00"', html)
        self.assertIn("74,00%", html)
        self.assertIn("2027", html)  # vencimento de janeiro pertence ao ano seguinte
        self.assertIn("Cobertura IV / Gamma", html)
        self.assertIn("30 dez W5", html)
        self.assertNotIn("concentrando", html)
        self.assertNotIn("sugerindo rolagem", html)
        self.assertIn("overflow-x:hidden", html)
        self.assertIn("min-height:44px", html)
        self.assertIn("focus-visible", html)
        self.assertIn('aria-label="Alternar tema claro e escuro"', html)

    def test_auto_outputs_preserve_contracts_and_add_concentration_fields(self):
        exp_list = [
            {
                "key": "V1", "name": "18 dez Mensal", "color": "red", "gex": -44419856,
                "exp_date": "2026-12-18", "dte": 2, "gross_share_pct": 64.644114,
                "net_contribution_pct": 143.012419, "iv_c_atm": 25.0, "div_c_atm": 0.5,
                "iv_p_atm": 26.0, "div_p_atm": 0.4, "mp": 161, "pcr_oi": 1.0,
                "dpcr_oi": 0.0, "pcr_vol": 1.0, "dpcr_vol": 0.0, "coi": 100,
                "poi": 100, "dcoi": 0, "dpoi": 0, "cvol": 10, "pvol": 10,
                "d_cvol": 0, "d_pvol": 0, "d_tvol": 0,
            },
            {
                "key": "V2", "name": "15 jan Mensal", "color": "grn", "gex": 15612450,
                "exp_date": "2027-01-15", "dte": 30, "gross_share_pct": 22.720763,
                "net_contribution_pct": -50.265229, "iv_c_atm": 24.0, "div_c_atm": -0.2,
                "iv_p_atm": 25.0, "div_p_atm": -0.1, "mp": 165, "pcr_oi": 1.1,
                "dpcr_oi": 0.0, "pcr_vol": 1.0, "dpcr_vol": 0.0, "coi": 100,
                "poi": 100, "dcoi": 0, "dpoi": 0, "cvol": 10, "pvol": 10,
                "d_cvol": 0, "d_pvol": 0, "d_tvol": 0,
            },
        ]
        gex_per_exp = {
            "V1": {"strikes": [], "net": -44419856, "exp_date": "2026-12-18",
                   "gross_share_pct": 64.644114, "net_contribution_pct": 143.012419,
                   "flip": None, "dom_s": 161, "dom_n": -100, "regime": "Short Gamma",
                   "iv_coverage": 1.0, "gamma_coverage": 1.0, "oi_total": 100},
            "V2": {"strikes": [], "net": 15612450, "exp_date": "2027-01-15",
                   "gross_share_pct": 22.720763, "net_contribution_pct": -50.265229,
                   "flip": None, "dom_s": 165, "dom_n": 100, "regime": "Long Gamma",
                   "iv_coverage": 1.0, "gamma_coverage": 1.0, "oi_total": 100},
            "AGG": {"iv_coverage": 1.0, "gamma_coverage": 1.0, "regime": "Indisponível",
                    "missing_expiries": [], "flips": []},
        }
        with tempfile.TemporaryDirectory() as folder, patch.object(auto, "OUTPUT_DIR", folder):
            auto.generate_html2(
                json.dumps(exp_list), json.dumps([]), json.dumps(gex_per_exp),
                json.dumps(["V1", "V2"]), json.dumps(["18 dez Mensal", "15 jan Mensal"]),
                {"V1": -44419856, "V2": 15612450}, -28807406, None,
                {"s": 161, "n": -100}, 161.05, "15dez", "16dez", "15/Dez", "16/Dez",
                reference_year="2026",
                coverage_json=json.dumps({"missing_expiries": [], "iv_coverage": 1.0,
                                          "gamma_coverage": 1.0}),
            )
            output = Path(folder, "bova11_gex_pro_15dez_vs_16dez.html").read_text(encoding="utf-8")
            auto.generate_html1(
                json.dumps({}), json.dumps([]), json.dumps([]), json.dumps([]),
                161.05, "15dez", "16dez", "15/Dez", "16/Dez", reference_year="2026",
            )
            self.assertTrue(Path(folder, "bova11_rankings_pro_15dez_vs_16dez.html").exists())

        self.assertIn("Concentração bruta", output)
        self.assertIn("Contribuição líquida", output)
        self.assertIn('data-share="64.64"', output)
        self.assertIn("2027-01-15", output)
        self.assertIn("overflow-x:hidden", output)
        self.assertIn("min-height:44px", output)
        self.assertIn("focus-visible", output)

    def test_narratives_are_cautious_and_missing_data_stays_unavailable(self):
        row = option(iv=None, gamma=None)
        r = insights.build_exp_data({"name": "18 dez Mensal", "color": "red"}, [row], [], {}, {}, 161.05)
        g = insights.build_gex_data([row], "18 dez Mensal", "16dez", 161.05)
        result = insights.generate_insights(
            {"x": r}, {"x": g}, 161.05, "16/Dez", reference_date="2026-12-16",
        )
        narrative = result[0]["narrative"]
        self.assertIn("indisponível", narrative)
        for banned in ("explodiu", "massiva", "massivo", "precifica", "sugerindo rolagem",
                       "mostrando que calls ganharam", "acima do flip", "crash iminente"):
            self.assertNotIn(banned, narrative.lower())
        self.assertIsNone(r["iv_c_atm"])
        self.assertIsNone(r["div_c_atm"])
        self.assertIsNone(g["net"])
        self.assertEqual(g["gamma_coverage"], 0.0)

    def test_empty_chain_does_not_fabricate_zero_totals(self):
        for module in (auto, insights):
            with self.subTest(module=module.__name__):
                result = module.build_exp_data({"name": "18 dez Mensal", "color": "red"},
                                               [], [], {}, {}, 161.05)
                for field in ("coi", "poi", "dcoi", "dpoi", "cvol", "pvol", "d_tvol", "mp"):
                    self.assertIsNone(result[field], field)


if __name__ == "__main__":
    unittest.main()
