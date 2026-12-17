import csv
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import pandas as pd

import bova11_feature_build as features
from bova11_ingest import ingest_session
from bova11_shared import calc_gex_components


def _br(value):
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value).replace(".", ",")
    return str(value)


def _close23_row(
    call_ticker,
    put_ticker,
    strike,
    *,
    call_oi=None,
    put_oi=None,
    call_gamma=0.01,
    put_gamma=0.02,
    call_delta=0.5,
    put_delta=-0.5,
    call_iv=20.0,
    put_iv=21.0,
    call_bid=1.0,
    call_ask=1.05,
    put_bid=1.1,
    put_ask=1.15,
    call_vega=0.10,
    put_vega=0.12,
    call_theta=-0.10,
    put_theta=-0.09,
):
    row = ["0"] * 23
    row[0] = call_ticker
    row[1] = _br(10)
    row[2] = _br(call_oi)
    row[3] = _br(call_delta)
    row[4] = _br(call_gamma)
    row[5] = _br(call_theta)
    row[6] = _br(call_vega)
    row[7] = _br(call_iv)
    row[8] = _br(3)
    row[9] = _br(call_bid)
    row[10] = _br(call_ask)
    row[11] = _br(strike)
    row[12] = _br(put_bid)
    row[13] = _br(put_ask)
    row[14] = _br(4)
    row[15] = _br(put_iv)
    row[16] = _br(put_vega)
    row[17] = _br(put_theta)
    row[18] = _br(put_gamma)
    row[19] = _br(put_delta)
    row[20] = _br(put_oi)
    row[21] = _br(12)
    row[22] = put_ticker
    return ";".join(row)


def _close21_row(
    call_ticker,
    put_ticker,
    strike,
    *,
    call_gamma=0.01,
    put_gamma=0.02,
    call_delta=0.5,
    put_delta=-0.5,
    call_iv=20.0,
    put_iv=21.0,
    call_bid=1.0,
    call_ask=1.05,
    put_bid=1.1,
    put_ask=1.15,
):
    row = ["0"] * 21
    row[0] = call_ticker
    row[1] = _br(call_delta)
    row[2] = _br(call_gamma)
    row[3] = _br(-0.10)
    row[4] = _br(0.01)
    row[5] = _br(0.10)
    row[6] = _br(call_iv)
    row[7] = _br(3)
    row[8] = _br(call_bid)
    row[9] = _br(call_ask)
    row[10] = _br(strike)
    row[11] = _br(put_bid)
    row[12] = _br(put_ask)
    row[13] = _br(4)
    row[14] = _br(put_iv)
    row[15] = _br(0.12)
    row[16] = _br(0.01)
    row[17] = _br(-0.09)
    row[18] = _br(put_gamma)
    row[19] = _br(put_delta)
    row[20] = put_ticker
    return ";".join(row)


def _volume_row(
    call_ticker,
    put_ticker,
    strike,
    *,
    call_oi,
    put_oi,
    call_volume,
    put_volume,
    call_bid=1.0,
    call_ask=1.05,
    put_bid=1.1,
    put_ask=1.15,
):
    row = [""] * 11
    row[0] = call_ticker
    row[1] = _br(call_volume)
    row[2] = _br(call_oi)
    row[3] = _br(call_bid)
    row[4] = _br(call_ask)
    row[5] = _br(strike)
    row[6] = _br(put_bid)
    row[7] = _br(put_ask)
    row[8] = _br(put_oi)
    row[9] = _br(put_volume)
    row[10] = put_ticker
    return ";".join(row)


def _write_close(folder, label, tag, rows, schema=23):
    path = os.path.join(folder, f"venc {label} fechamento ({tag}).csv")
    header = ";".join(f"c{i}" for i in range(schema))
    with open(path, "w", encoding="latin-1") as fh:
        fh.write(header + "\n")
        for row in rows:
            fh.write(row + "\n")
    return os.path.basename(path)


def _write_volume(folder, label, tag, rows):
    path = os.path.join(folder, f"venc {label} fechamento ({tag} Volume).csv")
    with open(path, "w", encoding="latin-1") as fh:
        fh.write(
            "Ativo;Volume;C. Abertos;Bid;Ask;Strike;Bid;Ask;C. Abertos;Volume;Ativo\n"
        )
        for row in rows:
            fh.write(row + "\n")
    return os.path.basename(path)


class Audit1612Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data_dir = os.path.join(ROOT, "data")
        cls.files = sorted(
            name
            for name in os.listdir(cls.data_dir)
            if "(16dez" in name and "Volume" not in name and name.endswith(".csv")
        )
        cls.session = dt.date(2026, 12, 16)
        cls.spot = 161.05
        cls.row = features.build_session(
            cls.session, cls.files, cls.spot, data_dir=cls.data_dir
        )

    def test_1612_reproduces_total_oi_and_static_gex(self):
        self.assertIsNotNone(self.row)
        self.assertEqual(self.row["date"], "2026-12-16")
        self.assertEqual(self.row["n_exp"], 5)
        self.assertAlmostEqual(self.row["oi_total"], 205_334_261.0, places=2)
        self.assertAlmostEqual(
            self.row["gex"] / 1_000_000, -31.0601393564, places=4
        )
        self.assertEqual(self.row["oi_coverage"], 1.0)
        self.assertEqual(self.row["gex_coverage"], 1.0)
        self.assertEqual(self.row["dex_coverage"], 1.0)
        self.assertEqual(self.row["vol_coverage"], 1.0)
        self.assertTrue(self.row["oi_complete"])
        self.assertTrue(self.row["vol_complete"])
        self.assertGreater(self.row["liquidity_coverage"], 0.0)
        self.assertGreater(self.row["iv_coverage"], 0.0)

    def test_1612_parity_per_expiry(self):
        expected = {
            "venc 18 dez Mensal fechamento (16dez).csv": (
                86_073_000.0, -44.42, 170
            ),
            "venc 23 dez W4 fechamento (16dez).csv": (
                5_591_425.0, -5.47, 165
            ),
            "venc 30 dez W5 fechamento (16dez).csv": (
                2_439_362.0, 1.97, 165
            ),
            "venc 8 jan W1 fechamento (16dez).csv": (
                54_488_474.0, 1.24, 165
            ),
            "venc 15 jan Mensal fechamento (16dez).csv": (
                56_742_000.0, 15.61, 169
            ),
        }
        for fname, (oi, gex_mi, mp) in expected.items():
            row = features.build_session(
                self.session, [fname], self.spot, data_dir=self.data_dir
            )
            self.assertIsNotNone(row, fname)
            self.assertAlmostEqual(row["oi_total"], oi, places=2, msg=fname)
            self.assertAlmostEqual(row["gex"] / 1_000_000, gex_mi, places=1, msg=fname)
            self.assertEqual(row["max_pain"], mp, fname)
            self.assertEqual(row["n_exp"], 1, fname)

    def test_1612_family_validation_counts(self):
        ingested = ingest_session(
            self.session, self.files, data_dir=self.data_dir
        )
        self.assertEqual(len(ingested["expiries"]), 5)
        self.assertEqual(ingested["diagnostics"]["files_rejected"], 0)
        self.assertEqual(ingested["diagnostics"]["rows_rejected"], 164)
        self.assertEqual(ingested["diagnostics"]["duplicates_removed"], 0)
        by_label = {e["label"]: e for e in ingested["expiries"]}
        self.assertEqual(by_label["8 jan W1"]["exp_date"], "2027-01-08")
        self.assertEqual(by_label["8 jan W1"]["exp_type"], "Semanal W1")
        self.assertEqual(by_label["15 jan Mensal"]["exp_date"], "2027-01-15")
        self.assertEqual(by_label["15 jan Mensal"]["exp_type"], "Mensal")

    def test_existing_keys_survive(self):
        required = {
            "date", "gex", "dex", "vex", "tex", "oi_total", "pcr_oi",
            "vol_total", "pcr_vol", "iv_mean", "n_exp", "front_T",
            "front_gex", "front_oi", "front_call_atm", "front_put_atm",
            "front_skew", "front_iv", "front_mp", "front_dist_mp",
            "term_slope", "max_pain", "dist_mp", "top_oi_strike",
            "dist_top_oi", "oi_concentration", "iv_140_180",
            "skew_140_180", "iv_148_188", "skew_148_188", "iv_pm5pct",
            "skew_pm5pct", "iv_pm10pct", "skew_pm10pct", "iv_atm",
            "skew_atm", "skew_atm_2", "spread_atm",
        }
        self.assertTrue(required.issubset(self.row.keys()))


class IngestionSyntheticTests(unittest.TestCase):
    def test_family_identity_duplicate_and_volume_match(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                _close21_row("BOVAL160", "BOVAX160", 160, call_gamma=0.02, put_gamma=0.03),
                _close21_row("BOVAL160", "BOVAX160", 160, call_gamma=0.02, put_gamma=0.03),
                _close21_row("BOVAL162", "BOVAX162", 162, call_gamma=0.01, put_gamma=0.02),
                _close21_row("BOVAL160W4", "BOVAX160W4", 160),
                _close21_row("BOVAM160", "BOVAL160", 160),
                _close21_row("BOVAL160", "BOVAL160", 160),
            ]
            close_name = _write_close(folder, "18 dez Mensal", "16dez", rows, schema=21)
            _write_volume(folder, "18 dez Mensal", "16dez", [
                _volume_row(
                    "BOVAL160", "BOVAX160", 160,
                    call_oi=1000, put_oi=2000, call_volume=10, put_volume=20,
                ),
                _volume_row(
                    "BOVAL162", "BOVAX162", 162,
                    call_oi=1500, put_oi=2500, call_volume=5, put_volume=7,
                ),
                _volume_row(
                    "BOVAL160W4", "BOVAX160W4", 160,
                    call_oi=999999, put_oi=999999, call_volume=999, put_volume=999,
                ),
            ])
            session = dt.date(2026, 12, 16)
            row = features.build_session(
                session, [close_name], 161.05, data_dir=folder
            )
            ingested = ingest_session(session, [close_name], data_dir=folder)
            records = ingested["expiries"][0]["records"]

            self.assertEqual(len(records), 2)
            self.assertAlmostEqual(row["oi_total"], 7000.0)
            self.assertAlmostEqual(row["vol_total"], 42.0)
            self.assertEqual(row["oi_coverage"], 1.0)
            self.assertEqual(row["vol_coverage"], 1.0)
            self.assertEqual(row["oi_complete"], True)
            self.assertEqual(row["vol_complete"], True)
            self.assertEqual(ingested["diagnostics"]["duplicates_removed"], 1)
            self.assertGreaterEqual(ingested["diagnostics"]["rows_rejected"], 3)
            expected_gex = (
                calc_gex_components(0.02, 0.03, 1000, 2000, 161.05)[2]
                + calc_gex_components(0.01, 0.02, 1500, 2500, 161.05)[2]
            )
            self.assertAlmostEqual(row["gex"], expected_gex, places=6)

    def test_missing_values_remain_null_with_partial_coverage(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                _close23_row(
                    "BOVAL160", "BOVAX160", 160,
                    call_oi=1000, put_oi=2000,
                    call_gamma=None, put_gamma=0.02,
                ),
                _close23_row(
                    "BOVAL162", "BOVAX162", 162,
                    call_oi=None, put_oi=500,
                    call_gamma=0.01, put_gamma=0.02,
                ),
            ]
            close_name = _write_close(folder, "18 dez Mensal", "16dez", rows)
            row = features.build_session(
                dt.date(2026, 12, 16), [close_name], 161.05, data_dir=folder
            )

            self.assertIsNone(row["oi_total"])
            self.assertAlmostEqual(row["oi_total_partial"], 3500.0)
            self.assertAlmostEqual(row["oi_coverage"], 0.75)
            self.assertIsNone(row["gex"])
            self.assertIsNone(row["dex"])
            self.assertIsNotNone(row["gex_partial"])
            self.assertEqual(row["gex_coverage"], 0.0)
            self.assertIsNone(row["max_pain"])
            self.assertIsNone(row["front_mp"])
            self.assertIsNone(row["front_oi"])
            self.assertIsNone(row["top_oi_strike"])
            self.assertIsNone(row["pcr_oi"])
            self.assertIsNone(row["vol_total"])
            self.assertEqual(row["vol_coverage"], 0.0)
            self.assertIsNone(row["vol_total_partial"])
            self.assertIsNone(row["pcr_vol"])
            # IV observada existe; a cobertura por OI fica 0 sem OI completo.
            self.assertAlmostEqual(row["iv_mean"], 20.5)
            self.assertEqual(row["iv_coverage"], 0.0)

    def test_missing_greek_keeps_observed_partial_and_oi_weight(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                _close23_row(
                    "BOVAL160", "BOVAX160", 160,
                    call_oi=1000, put_oi=2000,
                    call_gamma=None, put_gamma=0.02,
                ),
                _close23_row(
                    "BOVAL162", "BOVAX162", 162,
                    call_oi=0, put_oi=0,
                    call_gamma=0.0, put_gamma=0.0,
                ),
            ]
            close_name = _write_close(folder, "18 dez Mensal", "16dez", rows)
            row = features.build_session(
                dt.date(2026, 12, 16), [close_name], 161.05, data_dir=folder
            )
            self.assertAlmostEqual(row["oi_total"], 3000.0)
            self.assertIsNone(row["gex"])
            expected_partial = calc_gex_components(None, 0.02, 0, 2000, 161.05)[1]
            self.assertAlmostEqual(row["gex_partial"], expected_partial, places=6)
            self.assertAlmostEqual(row["gex_coverage"], 2000.0 / 3000.0)

    def test_conflicting_duplicate_preserves_null(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                _close23_row(
                    "BOVAL160", "BOVAX160", 160,
                    call_oi=1000, put_oi=2000,
                ),
                _close23_row(
                    "BOVAL160", "BOVAX160", 160,
                    call_oi=1500, put_oi=2000,
                ),
            ]
            close_name = _write_close(folder, "18 dez Mensal", "16dez", rows)
            ingested = ingest_session(
                dt.date(2026, 12, 16), [close_name], data_dir=folder
            )
            self.assertEqual(ingested["diagnostics"]["duplicates_removed"], 1)
            self.assertEqual(ingested["diagnostics"]["duplicate_conflicts"], 1)
            record = ingested["expiries"][0]["records"][0]
            self.assertIsNone(record["call_oi"])
            self.assertEqual(record["put_oi"], 2000.0)
            row = features.build_session(
                dt.date(2026, 12, 16), [close_name], 161.05, data_dir=folder
            )
            self.assertIsNone(row["oi_total"])
            self.assertAlmostEqual(row["oi_total_partial"], 2000.0)
            self.assertAlmostEqual(row["oi_coverage"], 0.5)

    def test_rejects_wrong_session_date_expired_and_wrong_side(self):
        with tempfile.TemporaryDirectory() as folder:
            wrong_date = _write_close(folder, "18 dez Mensal", "15dez", [
                _close23_row("BOVAL160", "BOVAX160", 160, call_oi=1, put_oi=1)
            ])
            expired = _write_close(folder, "15 dez Mensal", "16dez", [
                _close23_row("BOVAL160", "BOVAX160", 160, call_oi=1, put_oi=1)
            ])
            wrong_side = _write_close(folder, "18 dez Mensal", "16dez", [
                _close23_row("BOVAM160", "BOVAL160", 160, call_oi=1, put_oi=1)
            ])
            session = dt.date(2026, 12, 16)
            self.assertIsNone(
                features.build_session(session, [wrong_date], 161.05, data_dir=folder)
            )
            and_expired = ingest_session(session, [expired], data_dir=folder)
            self.assertEqual(len(and_expired["expiries"]), 0)
            self.assertEqual(and_expired["diagnostics"]["expired_files"], 1)
            self.assertIsNone(
                features.build_session(session, [wrong_side], 161.05, data_dir=folder)
            )


class PriceFeaturesTests(unittest.TestCase):
    def _frame(self, closes):
        dates = pd.date_range("2026-11-01", periods=len(closes), freq="B")
        return pd.DataFrame({
            "Open": closes,
            "High": [value + 1 for value in closes],
            "Low": [value - 1 for value in closes],
            "Close": closes,
            "Volume": [1000] * len(closes),
        }, index=dates)

    def test_rsi_distinguishes_up_down_flat_and_short_history(self):
        rising = list(range(100, 116))
        falling = list(range(115, 99, -1))
        flat = [100.0] * 16
        self.assertEqual(
            features.price_features(self._frame(rising), 14)["rsi_14"], 100.0
        )
        self.assertEqual(
            features.price_features(self._frame(falling), 14)["rsi_14"], 0.0
        )
        self.assertEqual(
            features.price_features(self._frame(flat), 14)["rsi_14"], 50.0
        )
        self.assertIsNone(
            features.price_features(self._frame(rising), 13)["rsi_14"]
        )

    def test_missing_previous_price_stays_null(self):
        out = features.price_features(self._frame([100.0, 101.0]), 0)
        self.assertIsNone(out["ret_1d"])
        self.assertIsNone(out["gap"])
        self.assertIsNone(out["range_intraday"])
        self.assertIsNone(out["vol_ratio"])


class LiquidityCoverageTests(unittest.TestCase):
    def test_wide_quotes_excluded_from_iv_and_coverage_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                _close23_row(
                    "BOVAL160", "BOVAX160", 160,
                    call_oi=100, put_oi=100,
                    call_iv=20.0, put_iv=21.0,
                    call_bid=1.0, call_ask=1.05,
                    put_bid=1.2, put_ask=1.25,
                ),
                _close23_row(
                    "BOVAL162", "BOVAX162", 162,
                    call_oi=100, put_oi=100,
                    call_iv=95.0, put_iv=22.0,
                    call_bid=0.2, call_ask=5.0,
                    put_bid=0.3, put_ask=0.35,
                ),
                _close23_row(
                    "BOVAL164", "BOVAX164", 164,
                    call_oi=100, put_oi=100,
                    call_iv=20.0, put_iv=99.0,
                    call_bid=1.0, call_ask=1.05,
                    put_bid=0.2, put_ask=5.0,
                ),
            ]
            close_name = _write_close(folder, "18 dez Mensal", "16dez", rows)
            row = features.build_session(
                dt.date(2026, 12, 16), [close_name], 161.5, data_dir=folder
            )
            self.assertAlmostEqual(row["front_call_atm"], 20.0)
            self.assertAlmostEqual(row["front_put_atm"], 21.75)
            self.assertAlmostEqual(row["front_skew"], 1.75)
            self.assertAlmostEqual(row["iv_mean"], 20.75)
            self.assertAlmostEqual(row["iv_coverage"], 4.0 / 6.0)
            self.assertAlmostEqual(row["quote_coverage"], 1.0)
            self.assertAlmostEqual(row["liquidity_coverage"], 4.0 / 6.0)
            self.assertIsNotNone(row["spread_atm"])
            self.assertIsNotNone(row["spread_median"])
            self.assertEqual(row["price_age_coverage"], 0.0)
            self.assertIsNone(row["price_age_max_days"])

    def test_no_reliable_points_makes_iv_unavailable(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                _close23_row(
                    "BOVAL162", "BOVAX162", 162,
                    call_oi=100, put_oi=100,
                    call_iv=95.0, put_iv=99.0,
                    call_bid=0.2, call_ask=5.0,
                    put_bid=0.1, put_ask=5.0,
                ),
                _close23_row(
                    "BOVAL164", "BOVAX164", 164,
                    call_oi=100, put_oi=100,
                    call_iv=96.0, put_iv=98.0,
                    call_bid=0.2, call_ask=5.0,
                    put_bid=0.1, put_ask=5.0,
                ),
            ]
            close_name = _write_close(folder, "18 dez Mensal", "16dez", rows)
            row = features.build_session(
                dt.date(2026, 12, 16), [close_name], 163.0, data_dir=folder
            )
            self.assertIsNone(row["front_call_atm"])
            self.assertIsNone(row["front_put_atm"])
            self.assertIsNone(row["front_iv"])
            self.assertIsNone(row["iv_atm"])
            self.assertIsNone(row["iv_mean"])
            self.assertIsNone(row["iv_140_180"])
            self.assertEqual(row["liquidity_coverage"], 0.0)
            self.assertEqual(row["iv_coverage"], 0.0)
            self.assertEqual(row["quote_coverage"], 1.0)


class VersionedOutputTests(unittest.TestCase):
    def test_resolve_output_never_overwrites_existing_or_legacy(self):
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "base.csv")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("old")
            resolved = features.resolve_output_path(out_path=target)
            self.assertNotEqual(os.path.abspath(target), resolved)
            self.assertFalse(os.path.exists(resolved))
            with open(target, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "old")
            with self.assertRaises(ValueError):
                features.resolve_output_path(
                    out_path=target, legacy_cache=target
                )

    def test_build_writes_versioned_csv_and_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            data_dir = os.path.join(folder, "data")
            os.makedirs(data_dir)
            close_name = _write_close(
                data_dir, "18 dez Mensal", "16dez",
                [
                    _close23_row(
                        "BOVAL160", "BOVAX160", 160,
                        call_oi=1000, put_oi=2000,
                    ),
                    _close23_row(
                        "BOVAL162", "BOVAX162", 162,
                        call_oi=1500, put_oi=2500,
                    ),
                ],
            )
            stamp = dt.datetime(2026, 12, 17, 12, 0).timestamp()
            os.utime(os.path.join(data_dir, close_name), (stamp, stamp))
            prices_path = os.path.join(folder, "prices.csv")
            with open(prices_path, "w", encoding="utf-8") as fh:
                fh.write("Price,Close,High,Low,Open,Volume\n")
                fh.write("Date,,,,,\n")
                fh.write("2026-12-15,160.0,161,159,160,1000\n")
                fh.write("2026-12-16,161.05,162,160,161,1200\n")
                fh.write("2026-12-17,162.0,163,161,161.5,1300\n")
            out_path = os.path.join(folder, "features_v2.csv")
            rows = features.build(
                data_dir=data_dir,
                prices_path=prices_path,
                out_path=out_path,
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["feature_version"], features.FEATURE_VERSION)
            self.assertEqual(rows[0]["oi_total"], 7000.0)
            self.assertTrue(os.path.exists(out_path))
            self.assertTrue(os.path.exists(out_path + ".manifest.json"))
            with open(out_path, encoding="utf-8") as fh:
                reader = list(csv.DictReader(fh))
            self.assertEqual(len(reader), 1)
            self.assertEqual(reader[0]["date"], "2026-12-16")
            self.assertEqual(reader[0]["oi_total"], "7000.0")
            with open(out_path + ".manifest.json", encoding="utf-8") as fh:
                manifest = json.load(fh)
            self.assertEqual(manifest["schema_version"], features.FEATURE_VERSION)
            self.assertEqual(manifest["rows"], 1)
            self.assertIn(close_name, manifest["inputs"])
            self.assertEqual(len(manifest["inputs"][close_name]), 64)


if __name__ == "__main__":
    unittest.main()
