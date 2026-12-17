import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_quant_institucional as quant


REF = date(2026, 12, 16)
FUTURE = date(2026, 12, 17)


def make_close_frame(dates, closes, ticker, high_factor=1.01, low_factor=0.99):
    idx = pd.DatetimeIndex(dates)
    close = pd.Series(closes, index=idx, dtype=float)
    columns = pd.MultiIndex.from_tuples([
        ("High", ticker),
        ("Low", ticker),
        ("Close", ticker),
        ("Adj Close", ticker),
    ])
    frame = pd.DataFrame(
        {
            ("High", ticker): close * high_factor,
            ("Low", ticker): close * low_factor,
            ("Close", ticker): close,
            ("Adj Close", ticker): close * 0.5,
        },
        index=idx,
    )
    frame.columns = columns
    return frame


def build_fixture_dates():
    # 120 pregões úteis até REF + dois dias futuros
    business = pd.bdate_range(end=pd.Timestamp(REF), periods=120)
    dates = list(business) + [pd.Timestamp(FUTURE), pd.Timestamp("2026-12-18")]
    return dates


def build_market_frames(drop_ibov_last=True):
    dates = build_fixture_dates()
    business_count = len(dates) - 2
    closes = list(np.linspace(150.0, 161.05, business_count)) + [162.0, 163.0]
    bova = make_close_frame(dates, closes, quant.TICKER)
    ibov_dates = list(dates)
    ibov_values = list(np.linspace(120000.0, 145000.0, len(dates)))
    if drop_ibov_last:
        # o último pregão da referência não tem IBOV; o ETF deve permanecer
        ref_pos = [i for i, d in enumerate(ibov_dates) if d.date() == REF][0]
        ibov_dates.pop(ref_pos)
        ibov_values.pop(ref_pos)
    ibov = make_close_frame(ibov_dates, ibov_values, quant.BENCH)
    return bova, ibov


def fake_download(record=None, bova=None, ibov=None):
    bova = bova if bova is not None else build_market_frames()[0]
    ibov = ibov if ibov is not None else build_market_frames()[1]

    def _download(ticker, **kwargs):
        if record is not None:
            record.append((ticker, kwargs))
        if ticker == quant.TICKER:
            return bova.copy()
        if ticker == quant.BENCH:
            return ibov.copy()
        return pd.DataFrame()

    return _download


class QuantDownloadAndPricesTests(unittest.TestCase):
    def test_download_limits_to_ref_uses_unadjusted_close_and_keeps_etf_without_ibov(self):
        bova, ibov = build_market_frames(drop_ibov_last=True)
        calls = []
        with mock.patch.object(quant.yf, "download", side_effect=fake_download(calls, bova, ibov)):
            df = quant.download_data(ref_date=REF.isoformat())

        self.assertFalse(df.empty)
        self.assertEqual(df.index.max().date(), REF)
        self.assertTrue((df.index.date <= REF).all())
        self.assertNotIn(FUTURE, set(df.index.date))
        self.assertEqual(df.loc[pd.Timestamp(REF), "Close"], 161.05)
        self.assertTrue(pd.isna(df.loc[pd.Timestamp(REF), "IBOV_Close"]))
        indicators = quant.calcular_indicadores(df, REF)
        self.assertTrue(pd.isna(indicators.loc[pd.Timestamp(REF), "R_pct"]))
        # último pregão comum é anterior à referência
        self.assertLess(df["IBOV_Close"].dropna().index.max().date(), REF)

        self.assertTrue(calls)
        for ticker, kwargs in calls:
            self.assertIn(ticker, (quant.TICKER, quant.BENCH))
            self.assertIs(kwargs.get("auto_adjust"), False)
            end_value = kwargs["end"]
            end_date = end_value.date() if hasattr(end_value, "date") else end_value
            self.assertEqual(end_date, FUTURE)

        rows = quant.build_prices_rows(df, REF)
        self.assertEqual(rows[-1][0], REF.isoformat())
        self.assertEqual(rows[-1][1], "161.05")
        self.assertTrue(all(row[0] <= REF.isoformat() for row in rows))

    def test_prices_csv_is_atomic_utf8_simple_with_iso_and_dot_decimal(self):
        bova, ibov = build_market_frames()
        with mock.patch.object(quant.yf, "download", side_effect=fake_download(None, bova, ibov)):
            df = quant.download_data(ref_date=REF)
        rows = quant.build_prices_rows(df, REF)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "prices.csv")
            quant.write_prices_csv_atomic(target, rows)
            with open(target, "rb") as handle:
                raw = handle.read()
            text = raw.decode("utf-8")
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(text.splitlines()[0], "date,close")
            parsed = list(csv.reader(text.splitlines()))
            self.assertEqual(parsed[0], ["date", "close"])
            self.assertEqual(parsed[-1], [REF.isoformat(), "161.05"])
            dates = [row[0] for row in parsed[1:]]
            self.assertEqual(dates, sorted(dates))
            self.assertTrue(all(len(row[0]) == 10 and row[0][4] == "-" for row in parsed[1:]))
            self.assertTrue(all("." in row[1] and "," not in row[1] for row in parsed[1:]))
            self.assertEqual([f for f in os.listdir(tmpdir) if f.endswith(".tmp")], [])

    def test_prices_csv_failure_preserves_original_and_cleans_temp_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "prices.csv")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("date,close\n2026-12-15,150.00\n")
            with mock.patch.object(quant.os, "replace", side_effect=OSError("disco cheio")):
                with self.assertRaises(OSError):
                    quant.write_prices_csv_atomic(target, [("2026-12-16", "161.05")])
            with open(target, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "date,close\n2026-12-15,150.00\n")
            self.assertEqual(sorted(os.listdir(tmpdir)), ["prices.csv"])

    def test_prices_rows_do_not_depend_on_ibov_column(self):
        idx = pd.to_datetime(["2026-12-15", "2026-12-16", "2026-12-17"])
        df = pd.DataFrame({"Close": [160.3, 161.05, 999.0]}, index=idx)
        self.assertEqual(
            quant.build_prices_rows(df, REF),
            [("2026-12-15", "160.30"), ("2026-12-16", "161.05")],
        )


class QuantSpotDivergenceTests(unittest.TestCase):
    def _capped_df(self):
        bova, ibov = build_market_frames(drop_ibov_last=False)
        with mock.patch.object(quant.yf, "download", side_effect=fake_download(None, bova, ibov)):
            return quant.download_data(ref_date=REF)

    def test_divergences_expose_manual_and_quant_without_substituting(self):
        df = self._capped_df()
        d_last = REF
        d_diff = df.index[-6].date()
        d_close = df.index[-11].date()
        future_record = FUTURE
        # uma data de fim de semana dentro do intervalo não existe na série Quant
        d_unmatched = df.index[-3].date()
        while d_unmatched.weekday() < 5:
            d_unmatched -= timedelta(days=1)

        close_last = float(df.loc[pd.Timestamp(d_last), "Close"])
        close_diff = float(df.loc[pd.Timestamp(d_diff), "Close"])
        close_close = float(df.loc[pd.Timestamp(d_close), "Close"])
        history = {
            d_last.isoformat(): {"date": d_last.isoformat(), "spot": close_last, "source": "manual_ok", "tag": "16dez", "timestamp": "2026-12-16T18:00:00"},
            d_diff.isoformat(): {"date": d_diff.isoformat(), "spot": close_diff + 0.25, "source": "runner_manual", "tag": "10dez", "timestamp": "2026-12-10T18:00:00"},
            d_close.isoformat(): {"date": d_close.isoformat(), "spot": close_close + 0.004, "source": "manual_tol", "tag": "5dez", "timestamp": "2026-12-05T18:00:00"},
            d_unmatched.isoformat(): {"date": d_unmatched.isoformat(), "spot": 123.45, "source": "manual_sem_quant", "tag": "x", "timestamp": "2026-12-01T10:00:00"},
            future_record.isoformat(): {"date": future_record.isoformat(), "spot": 999.99, "source": "manual_futuro", "tag": "17dez", "timestamp": "2026-12-17T18:00:00"},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_path = os.path.join(tmpdir, "spots.json")
            with open(hist_path, "w", encoding="utf-8") as handle:
                json.dump(history, handle, ensure_ascii=False)

            report = quant.build_spot_report(df, hist_path, ref_date=REF)
            self.assertEqual(report["manual_in_range"], 4)
            self.assertEqual(report["compared"], 3)
            self.assertEqual(report["concordant"], 2)
            self.assertEqual(report["divergence_count"], 1)
            div = report["divergences"][0]
            self.assertEqual(div["date"], d_diff.isoformat())
            self.assertAlmostEqual(div["manual_spot"], close_diff + 0.25)
            self.assertAlmostEqual(div["quant_close"], close_diff)
            self.assertAlmostEqual(div["diff"], 0.25)
            self.assertEqual(div["source"], "runner_manual")
            self.assertEqual(div["timestamp"], "2026-12-10T18:00:00")
            self.assertEqual(len(report["unmatched"]), 1)
            self.assertEqual(report["unmatched"][0]["source"], "manual_sem_quant")

            # adicionar dados futuros não altera o relatório histórico
            report_before = dict(report)
            history2 = dict(history)
            history2["2026-12-30"] = {"date": "2026-12-30", "spot": 888.88, "source": "futuro_extra", "timestamp": "2026-12-30T18:00:00"}
            with open(hist_path, "w", encoding="utf-8") as handle:
                json.dump(history2, handle, ensure_ascii=False)
            report_after = quant.build_spot_report(df, hist_path, ref_date=REF)
            self.assertEqual(report_before, report_after)

            # a série Quant não é substituída: preços exportados continuam os do Yahoo
            rows = quant.build_prices_rows(df, REF)
            close_map = dict(rows)
            self.assertEqual(close_map[d_diff.isoformat()], f"{close_diff:.2f}")
            self.assertNotEqual(close_map[d_diff.isoformat()], f"{close_diff + 0.25:.2f}")

            # HTML expõe divergência, fonte, cobertura e ignora futuro
            old_output = quant.OUTPUT_DIR
            quant.OUTPUT_DIR = tmpdir
            try:
                out = quant.gerar_html(df, spot_report=report, ref_date=REF)
                with open(out, encoding="utf-8") as handle:
                    html = handle.read()
            finally:
                quant.OUTPUT_DIR = old_output
            self.assertIn("runner_manual", html)
            self.assertIn("Preservado (não substituído)", html)
            self.assertIn(d_diff.strftime("%d/%m/%Y"), html)
            self.assertIn("2026-12-10T18:00:00", html)
            self.assertIn("manual_sem_quant", html)
            self.assertIn(f"{close_diff + 0.25:.2f}", html)
            self.assertNotIn(FUTURE.isoformat(), html)
            self.assertNotIn("999.99", html)
            self.assertNotIn("manual_futuro", html)

    def test_html_shows_source_coverage_and_missing_ibov_without_future(self):
        bova, _ = build_market_frames(drop_ibov_last=False)
        calls = fake_download(None, bova, pd.DataFrame())
        with mock.patch.object(quant.yf, "download", side_effect=calls):
            df = quant.download_data(ref_date=REF)
        df = quant.calcular_indicadores(df, REF)
        with tempfile.TemporaryDirectory() as tmpdir:
            old_output = quant.OUTPUT_DIR
            quant.OUTPUT_DIR = tmpdir
            try:
                out = quant.gerar_html(df, ref_date=REF)
                with open(out, encoding="utf-8") as handle:
                    html = handle.read()
            finally:
                quant.OUTPUT_DIR = old_output
        self.assertIn("Yahoo Finance (yfinance)", html)
        self.assertIn("Close não ajustado", html)
        self.assertIn("Cobertura:", html)
        self.assertIn("Data de referência (D): 16/12/2026", html)
        self.assertIn("IBOV (^BVSP) indisponível", html)
        self.assertNotIn("2026-12-17", html)
        self.assertNotIn("17/12/2026", html)


class QuantHtmlUxTests(unittest.TestCase):
    def _render(self, ref_date=REF):
        bova, ibov = build_market_frames(drop_ibov_last=False)
        with mock.patch.object(quant.yf, "download", side_effect=fake_download(None, bova, ibov)):
            df = quant.download_data(ref_date=ref_date)
        df = quant.calcular_indicadores(df, ref_date)
        with tempfile.TemporaryDirectory() as tmpdir:
            old_output = quant.OUTPUT_DIR
            quant.OUTPUT_DIR = tmpdir
            try:
                with open(quant.gerar_html(df, ref_date=ref_date), encoding="utf-8") as handle:
                    return handle.read()
            finally:
                quant.OUTPUT_DIR = old_output

    def test_html_has_zoom_buttons_mobile_rules_and_text_fallback(self):
        html = self._render()
        self.assertIn('name="viewport"', html)
        self.assertIn("chart.js@4.4.0", html)
        self.assertNotIn("chartjs-plugin-zoom", html)
        self.assertNotIn("wheel", html.lower())
        self.assertIn('data-window="5"', html)
        self.assertIn('data-window="20"', html)
        self.assertIn('data-window="60"', html)
        self.assertIn(">Reset</button>", html)
        self.assertIn('data-zoom="in"', html)
        self.assertIn('data-zoom="out"', html)
        self.assertIn("min-height: 44px", html)
        self.assertIn("@media (max-width: 640px)", html)
        self.assertIn("overflow-x: hidden", html)
        self.assertIn("overflow-x: auto", html)
        self.assertIn('id="chart-fallback"', html)
        self.assertIn("typeof Chart === 'undefined'", html)
        self.assertIn("Resumo textual dos indicadores", html)
        self.assertIn('<script src="shared.js"></script>', html)

    def test_adding_future_prices_does_not_change_output(self):
        dates = build_fixture_dates()
        business_count = len(dates) - 2
        closes = list(np.linspace(150.0, 161.05, business_count)) + [162.0, 163.0]
        bova_full = make_close_frame(dates, closes, quant.TICKER)
        ibov_full = make_close_frame(dates, np.linspace(120000.0, 145000.0, len(dates)), quant.BENCH)
        future_mask = [d.date() <= REF for d in dates]
        bova_no_future = bova_full.loc[future_mask]
        ibov_no_future = ibov_full.loc[future_mask]

        def render(bova_frame, ibov_frame):
            with mock.patch.object(quant.yf, "download", side_effect=fake_download(None, bova_frame, ibov_frame)):
                df = quant.download_data(ref_date=REF)
            df = quant.calcular_indicadores(df, REF)
            rows = quant.build_prices_rows(df, REF)
            with tempfile.TemporaryDirectory() as tmpdir:
                old_output = quant.OUTPUT_DIR
                quant.OUTPUT_DIR = tmpdir
                try:
                    with open(quant.gerar_html(df, ref_date=REF), encoding="utf-8") as handle:
                        html = handle.read()
                finally:
                    quant.OUTPUT_DIR = old_output
            return rows, html

        rows_a, html_a = render(bova_no_future, ibov_no_future)
        rows_b, html_b = render(bova_full, ibov_full)
        self.assertEqual(rows_a, rows_b)
        self.assertEqual(html_a, html_b)


class QuantMainCliTests(unittest.TestCase):
    def test_main_cli_writes_html_and_prices_output_with_fixtures(self):
        bova, ibov = build_market_frames(drop_ibov_last=True)
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_path = os.path.join(tmpdir, "spots.json")
            prices_path = os.path.join(tmpdir, "out", "prices.csv")
            with open(hist_path, "w", encoding="utf-8") as handle:
                json.dump({
                    "2026-12-15": {"date": "2026-12-15", "spot": 999.99, "source": "runner_manual", "timestamp": "2026-12-15T18:00:00"},
                    FUTURE.isoformat(): {"date": FUTURE.isoformat(), "spot": 777.77, "source": "future", "timestamp": "2026-12-17T18:00:00"},
                }, handle)
            old_output = quant.OUTPUT_DIR
            quant.OUTPUT_DIR = tmpdir
            try:
                with mock.patch.object(quant.yf, "download", side_effect=fake_download(None, bova, ibov)):
                    quant.main([
                        "--ref-date=2026-12-16",
                        f"--spot-history-file={hist_path}",
                        f"--prices-output={prices_path}",
                    ])
            finally:
                quant.OUTPUT_DIR = old_output

            self.assertTrue(os.path.exists(os.path.join(tmpdir, "bova11_quant_institucional.html")))
            with open(os.path.join(tmpdir, "bova11_quant_institucional.html"), encoding="utf-8") as handle:
                html = handle.read()
            self.assertIn("runner_manual", html)
            self.assertNotIn("777.77", html)
            self.assertNotIn("future", html)
            self.assertTrue(os.path.exists(prices_path))
            with open(prices_path, encoding="utf-8") as handle:
                lines = handle.read().splitlines()
            self.assertEqual(lines[0], "date,close")
            self.assertEqual(lines[-1], "2026-12-16,161.05")

    def test_main_cli_degraded_does_not_overwrite_prices_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prices_path = os.path.join(tmpdir, "prices.csv")
            with open(prices_path, "w", encoding="utf-8") as handle:
                handle.write("date,close\n2026-12-15,150.00\n")
            old_output = quant.OUTPUT_DIR
            quant.OUTPUT_DIR = tmpdir
            try:
                with mock.patch.object(quant, "download_data", return_value=pd.DataFrame()):
                    quant.main(["--ref-date=2026-12-16", f"--prices-output={prices_path}"])
            finally:
                quant.OUTPUT_DIR = old_output
            with open(prices_path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "date,close\n2026-12-15,150.00\n")


if __name__ == "__main__":
    unittest.main()
