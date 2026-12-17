import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
for path in (ROOT, SCRIPTS):
    if path not in sys.path:
        sys.path.insert(0, path)

import bova11_skew_history as skew_history


HEADER_23 = (
    "Ativo;Último;C. Abertos;Delta;Gamma;Theta;Vega;Vol Impl;Negócios;Bid;Ask;"
    "Strike;Bid;Ask;Negócios;Vol Impl;Vega;Theta;Gamma;Delta;C. Abertos;Último;Ativo"
)


def _quote_row(strike, call_ticker="BOVAC160W2", put_ticker="BOVAO160W2",
               call_iv="20,00", put_iv="25,00",
               call_bid="1,00", call_ask="1,20", put_bid="2,00", put_ask="2,40"):
    return ";".join([
        call_ticker, "1,00", "100", "0,50", "0,02", "-0,10", "0,10", call_iv,
        "10", call_bid, call_ask, str(strike), put_bid, put_ask, "10", put_iv,
        "0,10", "-0,10", "0,02", "-0,50", "200", "2,00", put_ticker,
    ])


def _write_close_csv(folder, label, tag, rows, timestamp=None):
    path = os.path.join(folder, f"venc {label} fechamento ({tag}).csv")
    with open(path, "w", encoding="latin-1") as fh:
        fh.write(HEADER_23 + "\n")
        for row in rows:
            fh.write(row + "\n")
    if timestamp is not None:
        os.utime(path, (timestamp, timestamp))
    return path


class SkewQualityTests(unittest.TestCase):
    def test_paired_iv_excludes_wide_spread_stale_and_reports_coverage(self):
        def row(strike, **changes):
            base = {
                "strike": strike,
                "call_iv": 20.0, "put_iv": 25.0,
                "call_bid": 1.0, "call_ask": 1.2,
                "put_bid": 2.0, "put_ask": 2.4,
                "call_iv_age_days": 0, "put_iv_age_days": 0,
            }
            base.update(changes)
            return base

        records = [
            row(160.0),
            # Réplica do caso auditado (BOVAL74, strike 161): spread de 192%.
            row(161.0, call_iv=94.56, call_bid=0.21, call_ask=10.83,
                put_iv=15.96, put_bid=0.55, put_ask=2.0),
            row(162.0, put_iv_age_days=1),
            row(163.0, put_iv=None),
        ]
        stats = skew_history.calc_iv_stats(records, 140, 180)
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["paired_count"], 1)
        self.assertAlmostEqual(stats["coverage"], 0.25)
        self.assertEqual(stats["call_iv_mean"], 20.0)
        self.assertEqual(stats["put_iv_mean"], 25.0)
        self.assertEqual(stats["skew"], 5.0)
        self.assertTrue(stats["available"])
        self.assertEqual(stats["rejected"]["call_wide_spread"], 1)
        self.assertEqual(stats["rejected"]["put_stale_quote"], 1)
        self.assertEqual(stats["rejected"]["put_iv_missing"], 1)

    def test_unavailable_when_no_reliable_pair(self):
        records = [{
            "strike": 161.0,
            "call_iv": 94.56, "put_iv": 15.96,
            "call_bid": 0.21, "call_ask": 10.83,
            "put_bid": 0.55, "put_ask": 2.0,
            "call_iv_age_days": 0, "put_iv_age_days": 0,
        }]
        stats = skew_history.calc_iv_stats(records, 140, 180)
        self.assertFalse(stats["available"])
        self.assertIsNone(stats["call_iv_mean"])
        self.assertIsNone(stats["put_iv_mean"])
        self.assertIsNone(stats["skew"])
        self.assertEqual(stats["paired_count"], 0)
        self.assertEqual(stats["coverage"], 0.0)

    def test_zero_quote_never_becomes_reliable_signal(self):
        records = [{
            "strike": 160.0,
            "call_iv": 20.0, "put_iv": 25.0,
            "call_bid": 0.0, "call_ask": 0.0,
            "put_bid": 0.0, "put_ask": 0.0,
            "call_iv_age_days": 0, "put_iv_age_days": 0,
        }]
        stats = skew_history.calc_iv_stats(records, 140, 180)
        self.assertFalse(stats["available"])
        self.assertIsNone(stats["skew"])
        self.assertIn("call_quote_invalid", stats["rejected"])


class SkewHistoryTests(unittest.TestCase):
    def test_legacy_copy_migrates_iso_without_mutating_source(self):
        legacy = {
            "03/mar": {
                "20 mar Mensal": {
                    "call_iv_mean": 27.5,
                    "put_iv_mean": 27.68,
                    "skew": 0.18,
                    "count": 10,
                    "timestamp": "2026-03-03T18:00:00",
                }
            }
        }
        original = json.loads(json.dumps(legacy))
        store = skew_history._empty_versioned_store()
        migrated = skew_history.migrate_legacy_copy(
            legacy, store, reference_date=date(2026, 3, 4)
        )
        self.assertEqual(migrated, 1)
        self.assertEqual(legacy, original)
        session = (
            store["series"][skew_history.LEGACY_METHOD]
            [skew_history.LEGACY_RANGE_KEY]["sessions"]["2026-03-03"]
        )
        self.assertEqual(session["expiries"]["20 mar Mensal"]["skew"], 0.18)
        self.assertEqual(
            session["expiries"]["20 mar Mensal"]["migrated_from"], "03/mar"
        )

    def test_versioned_history_is_keyed_by_range_and_method(self):
        store = skew_history._empty_versioned_store()
        stats_a = {
            "call_iv_mean": 20.0, "put_iv_mean": 25.0, "skew": 5.0,
            "count": 10, "paired_count": 4, "coverage": 0.4,
            "coverage_pct": 40.0, "call_valid_count": 4, "put_valid_count": 4,
            "available": True, "rejected": {}, "quality": {"method": skew_history.METHOD},
        }
        stats_b = dict(stats_a, call_iv_mean=21.0, put_iv_mean=26.0, skew=5.0)
        skew_history.update_versioned_history(
            store, "2026-03-03", "140-180", skew_history.METHOD,
            "20 mar Mensal", stats_a, strike_range=(140, 180),
            collected_at="2026-03-03T18:10:00",
        )
        skew_history.update_versioned_history(
            store, "2026-03-03", "180-220", skew_history.METHOD,
            "20 mar Mensal", stats_b, strike_range=(180, 220),
            collected_at="2026-03-03T18:11:00",
        )
        self.assertIn(skew_history.METHOD, store["series"])
        self.assertIn("140-180", store["series"][skew_history.METHOD])
        self.assertIn("180-220", store["series"][skew_history.METHOD])
        short = store["series"][skew_history.METHOD]["140-180"]["sessions"]["2026-03-03"]
        wide = store["series"][skew_history.METHOD]["180-220"]["sessions"]["2026-03-03"]
        self.assertEqual(short["expiries"]["20 mar Mensal"]["call_iv_mean"], 20.0)
        self.assertEqual(wide["expiries"]["20 mar Mensal"]["call_iv_mean"], 21.0)
        self.assertEqual(wide["range"], [180, 220])
        self.assertEqual(short["collected_at"], "2026-03-03T18:10:00")

    def test_main_uses_iso_history_and_keeps_legacy_records(self):
        with tempfile.TemporaryDirectory() as folder:
            data_dir = os.path.join(folder, "data")
            output_dir = os.path.join(folder, "output")
            os.makedirs(data_dir)
            os.makedirs(output_dir)
            legacy_path = os.path.join(folder, "legacy.json")
            with open(legacy_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "03/fev": {"old expiry": {"skew": 1.2, "call_iv_mean": 10.0,
                                              "put_iv_mean": 11.2, "count": 1}}
                }, fh)
            _write_close_csv(
                data_dir, "10 mar W2", "03mar",
                [_quote_row(160, "BOVAC160W2", "BOVAO160W2")],
                timestamp=datetime(2026, 3, 3, 18).timestamp(),
            )

            with patch.object(skew_history, "CSV_DIR", data_dir), \
                 patch.object(skew_history, "OUTPUT_DIR", output_dir), \
                 patch.object(skew_history, "HISTORY_FILE", legacy_path), \
                 patch.object(skew_history, "HISTORY_V2_FILE", None), \
                 patch.object(skew_history, "ask_strike_range", return_value=(140, 180)), \
                 patch.object(skew_history, "_parse_args",
                              return_value=type("Args", (), {
                                  "data_dir": data_dir,
                                  "output": os.path.join(output_dir, "skew.html"),
                                  "ref_date": "2026-03-03",
                                  "history_file": legacy_path,
                                  "history_v2_file": None,
                              })()), \
                 contextlib.redirect_stdout(io.StringIO()):
                skew_history.main()

            v2_path = os.path.join(folder, "legacy_v2.json")
            self.assertTrue(os.path.exists(v2_path))
            with open(v2_path, encoding="utf-8") as fh:
                store = json.load(fh)
            series = store["series"][skew_history.METHOD]["140-180"]
            self.assertIn("2026-03-03", series["sessions"])
            session = series["sessions"]["2026-03-03"]
            self.assertEqual(session["method"], skew_history.METHOD)
            self.assertEqual(session["range"], [140, 180])
            expiry = session["expiries"]["10 mar W2"]
            self.assertEqual(expiry["call_iv_mean"], 20.0)
            self.assertEqual(expiry["put_iv_mean"], 25.0)
            self.assertEqual(expiry["skew"], 5.0)
            # Cópia auditável do legado em data ISO, sem perder a origem.
            legacy_copy = store["series"][skew_history.LEGACY_METHOD]
            self.assertIn("2026-02-03", legacy_copy[skew_history.LEGACY_RANGE_KEY]["sessions"])
            # Registro legado antigo preservado no arquivo legado customizado.
            with open(legacy_path, encoding="utf-8") as fh:
                legacy_saved = json.load(fh)
            self.assertIn("03/fev", legacy_saved)
            self.assertEqual(legacy_saved["03/fev"]["old expiry"], {
                "skew": 1.2, "call_iv_mean": 10.0, "put_iv_mean": 11.2, "count": 1
            })

    def test_reference_date_ignores_future_files_and_keeps_output_stable(self):
        with tempfile.TemporaryDirectory() as folder:
            data_dir = os.path.join(folder, "data")
            output_dir = os.path.join(folder, "output")
            os.makedirs(data_dir)
            os.makedirs(output_dir)
            legacy_path = os.path.join(folder, "legacy.json")
            _write_close_csv(
                data_dir, "10 mar W2", "03mar",
                [_quote_row(160, "BOVAC160W2", "BOVAO160W2")],
                timestamp=datetime(2026, 3, 3, 18).timestamp(),
            )
            args = type("Args", (), {
                "data_dir": data_dir,
                "output": os.path.join(output_dir, "skew.html"),
                "ref_date": "2026-03-03",
                "history_file": legacy_path,
                "history_v2_file": None,
            })()

            def run_once():
                with patch.object(skew_history, "CSV_DIR", data_dir), \
                     patch.object(skew_history, "OUTPUT_DIR", output_dir), \
                     patch.object(skew_history, "HISTORY_FILE", legacy_path), \
                     patch.object(skew_history, "HISTORY_V2_FILE", None), \
                     patch.object(skew_history, "ask_strike_range", return_value=(140, 180)), \
                     patch.object(skew_history, "_parse_args", return_value=args), \
                     contextlib.redirect_stdout(io.StringIO()):
                    skew_history.main()
                with open(args.output, encoding="utf-8") as fh:
                    html = fh.read()
                with open(os.path.join(folder, "legacy_v2.json"), encoding="utf-8") as fh:
                    v2 = json.load(fh)
                return html, v2

            html_before, v2_before = run_once()
            # Arquivo posterior à data de referência não pode entrar na saída antiga.
            _write_close_csv(
                data_dir, "10 dez W2", "10dez",
                [_quote_row(160, "BOVAL160W2", "BOVAX160W2")],
                timestamp=datetime(2026, 12, 10, 18).timestamp(),
            )
            _write_close_csv(
                data_dir, "10 mar W2", "10mar",
                [_quote_row(160, "BOVAC160W2", "BOVAO160W2")],
            )
            html_after, v2_after = run_once()
            self.assertEqual(html_before, html_after)
            self.assertNotIn("2026-12-10", html_after)
            self.assertEqual(v2_before["series"], v2_after["series"])
            series = v2_after["series"][skew_history.METHOD]["140-180"]["sessions"]
            self.assertEqual(sorted(series), ["2026-03-03"])


class SkewHtmlTests(unittest.TestCase):
    def test_html_has_mobile_ux_pinned_chart_and_text_fallback(self):
        history = {
            "series": {
                skew_history.METHOD: {
                    "140-180": {
                        "sessions": {
                            "2026-03-03": {
                                "date": "2026-03-03",
                                "collected_at": "2026-03-03T18:00:00",
                                "expiries": {
                                    "10 mar W2": {
                                        "call_iv_mean": 20.0,
                                        "put_iv_mean": 25.0,
                                        "skew": 5.0,
                                        "coverage": 0.5,
                                        "timestamp": "2026-03-03T18:00:00",
                                    }
                                },
                            }
                        }
                    }
                }
            }
        }
        html = skew_history.generate_html(
            history,
            [{"date": "2026-03-03"}],
            "all", None, (140, 180),
            method=skew_history.METHOD,
            collected_at="2026-03-03T18:00:00",
        )
        self.assertIn("chart.js@4.4.7", html)
        self.assertEqual(html.count('id="selected-count"'), 1)
        self.assertEqual(html.count('id="total-dates"'), 1)
        self.assertIn('<details class="calendar-panel">', html)
        self.assertNotIn('<details class="calendar-panel" open', html)
        self.assertIn("selectLast(5)", html)
        self.assertIn("selectLast(20)", html)
        self.assertIn("selectLast(60)", html)
        self.assertIn("min-height: 44px", html)
        self.assertIn("overflow-x: hidden", html)
        self.assertIn("minmax(min(100%, 420px), 1fr)", html)
        self.assertIn("typeof window.Chart === 'undefined'", html)
        self.assertIn("renderTextFallbacks", html)
        self.assertIn('"date": "2026-03-03"', html)
        self.assertNotIn("2025", html)
        # Sem conflito de contagem: o total inicial aparece igual nos dois lados.
        self.assertIn('<strong id="selected-count">1</strong>', html)
        self.assertIn('<strong id="total-dates">1</strong>', html)

    def test_date_helpers_do_not_hardcode_year(self):
        self.assertEqual(
            skew_history.parse_date_to_datetime("03", "mar").year,
            datetime.now().year,
        )
        self.assertEqual(
            skew_history.parse_date_to_datetime("03", "mar", 2027).isoformat(),
            "2027-03-03T00:00:00",
        )
        self.assertEqual(
            skew_history.extract_expiry_label(
                "venc 9 out W2 fechamento (6posout).csv"
            ),
            "9 out W2",
        )


if __name__ == "__main__":
    unittest.main()
