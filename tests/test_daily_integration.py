"""Contratos entre a geração diária, o histórico de preços e o placar."""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bova11_runner as runner
import bova11_daily_forecast as daily


class DailyIntegrationTests(unittest.TestCase):
    def test_partial_run_cannot_open_old_or_failed_report(self):
        with TemporaryDirectory() as tmp, patch.object(runner, "OUTPUT_DIR", tmp):
            modules = runner.build_dashboard_modules("15dez", "16dez", "15/Dez", "16/Dez")
            self.assertEqual(len(modules), 13)
            old = "bova11_skew_history.html"
            (Path(tmp) / old).write_text("antigo")
            removed = "bova11_max_pain.html"
            (Path(tmp) / removed).write_text("antigo")
            before = runner.report_versions(modules)
            (Path(tmp) / removed).unlink()
            for m in modules:
                if m["file"] not in (old, removed):
                    (Path(tmp) / m["file"]).write_text("novo")
            stale = runner.stale_reports(modules, before, ["bova11_auto.py", "bova11_daily_forecast.py"])
            self.assertCountEqual(stale, [
                old, removed,
                "bova11_rankings_pro_15dez_vs_16dez.html", "bova11_gex_pro_15dez_vs_16dez.html",
            ])

    def test_windows_do_not_cross_missing_sessions(self):
        prices = {f"2026-12-{d:02}": 100 + d for d in (1, 2, 3, 4, 7, 8, 10, 11, 14, 15, 16, 17)}
        self.assertEqual([d for d, _, _ in daily.price_windows(prices)], ["2026-12-08", "2026-12-17"])

    def test_prices_bounded_at_reference_and_no_duplicate_date(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp, "source.csv")
            p.write_text("date,close\n2026-12-16,161.05\n2026-12-17,175\n")
            self.assertEqual(daily.load_closes(p, "2026-12-16"), {"2026-12-16": 161.05})
            p.write_text(p.read_text() + "2026-12-16,180\n")
            with self.assertRaises(ValueError):
                daily.load_closes(p, "2026-12-16")

    def test_today_is_recorded_once_and_settled_on_next_run(self):
        def fake_model(rows):
            return [dict(date=r["date"], target_date=r["target_date"], spot=r["spot"],
                         model="Referência", version="1", signal="queda", p_up=.45,
                         lower=158, upper=163, reason="teste", origin="replay",
                         actual_return=None, actual_close=None, hit=None, in_range=None)
                    for r in rows]

        with TemporaryDirectory() as tmp, patch.object(daily, "walk_forward", fake_model):
            p = Path(tmp, "prices.csv")
            p.write_text("date,close\n2026-12-15,160.30\n2026-12-16,161.05\n")
            for day, target, spot in [("15", "16", 160.3), ("15", "16", 160.3), ("16", "17", 161.05)]:
                ref = "2026-12-" + day
                row = {"date": ref, "target_date": "2026-12-" + target, "spot": spot, "gex": -100}
                with patch.object(daily, "prepare_rows", return_value=([row], row, "hash")):
                    result = daily.generate_daily(tmp, tmp, tmp, ref, day+"dez", spot, 160, p,
                                                  now=ref+"T20:00:00-03:00")
                self.assertEqual(result["origin"], "live")
                self.assertEqual(result["signal"], "abstenção")
            logs = [json.loads(line) for line in Path(tmp, "bova11_forecasts.jsonl").read_text().splitlines()]
            entries = [r for r in logs if r["model"] == "Referência" and r["date"] == "2026-12-15"]
            self.assertEqual(len(entries), 2)
            self.assertIsNone(entries[0]["hit"])
            self.assertIs(entries[1]["hit"], False)
            self.assertEqual(entries[1]["actual_close"], 161.05)
            for name in ["bova11_scoreboard.html", "bova11_next.html"]:
                self.assertTrue(Path(tmp, name).stat().st_size)

    def test_scoreboard_respects_reference_and_original_issuance(self):
        row = dict(date="2026-12-15", target_date="2026-12-16", model="M", version="1",
                   lower=150, upper=170, actual_close=161, hit=True, origin="replay")
        original = dict(row, origin="live")
        today = dict(original, date="2026-12-16", target_date="2026-12-17")
        later = dict(original, date="2026-12-17", target_date="2026-12-18")
        warmup = dict(row, date="2026-12-14", target_date="2026-12-15", lower=None)
        shown = daily.scoreboard_rows([warmup, row], [original, today, later], today["date"])
        self.assertEqual(len(shown), 2)
        self.assertEqual(shown[0], original)
        self.assertIsNone(shown[1]["actual_close"])
        self.assertIsNone(shown[1]["hit"])
        self.assertTrue(today["hit"])

    def test_live_supersedes_pre_close_with_same_inputs(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp, "prices.csv")
            ref = "2026-12-16"
            p.write_text("date,close\n2026-12-16,161.05\n")
            row = dict(date=ref, target_date="2026-12-17", spot=161.05, model="Referência",
                       signal="queda", version="1", p_up=.45, lower=158, upper=163, reason="teste")
            with patch.object(daily, "prepare_rows", return_value=([row], row, "hash")), \
                    patch.object(daily, "walk_forward", return_value=[row]):
                for hour, origin in [(14, "pre_close"), (20, "live")]:
                    result = daily.generate_daily(tmp, tmp, None, ref, "16dez", 161.05, 160.3, p,
                                                  now=f"{ref}T{hour}:00:00-03:00")
                    self.assertFalse(list(Path(tmp).glob("*.html")))
                    self.assertEqual(result["origin"], origin)
                    self.assertIn(f"T{hour}:", result["issued_at"])

    def test_discrepancy_blocks_projection(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp, "prices.csv")
            p.write_text("date,close\n2026-12-16,155.00\n")
            result = daily.generate_daily(tmp, tmp, tmp, "2026-12-16", "16dez", 161.05, 160.3, p,
                                          now="2026-12-16T20:00:00-03:00")
            self.assertIsNone(result["lower"])
            self.assertNotEqual(result["origin"], "live")
            self.assertIn("Divergência", " ".join(result["warnings"]))
