import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from bova11_chain_oi_changes import read_contracts
from bova11_shared import parse_b3_close_csv
from bova11_skew_history import read_fechamento_iv
from bova11_trade_score_james import calc_trade_scores
from bova11_xlsx import load_options_snapshot


@unittest.skipUnless(importlib.util.find_spec("openpyxl"), "XLSX requires openpyxl")
class OptionsWorkbookTests(unittest.TestCase):
    def setUp(self):
        from openpyxl import Workbook

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.close = self.data / "venc 4 dez W1 fechamento (30nov).csv"
        self.close.write_text(
            "Ativo;Delta;Gamma;Theta;Rho;Vega;Vol Impl;Negócios;Bid;Ask;Strike;Bid;Ask;Negócios;Vol Impl;Vega;Rho;Theta;Gamma;Delta;Ativo\n"
            "BOVAL175W1;0,5;0,02;-0,2;0,1;0,3;-;7;0;0;175;1;2;9;35%;0,3;-0,1;-0,2;0,02;-0,5;BOVAX175W1\n"
            "BOVAL176W1;0,5;0,02;-0,2;0,1;0,3;-;1;0;0;176;1;2;0;-;0,3;-0,1;-0,2;0,02;-0,5;BOVAX176W1\n",
            encoding="latin-1",
        )
        mtime = datetime(2026, 11, 30, 20).timestamp()
        os.utime(self.close, (mtime, mtime))
        self.volume = self.data / "venc 4 dez W1 fechamento (30nov Volume).csv"
        self.volume.write_text(
            "Ativo;Volume;OI;Bid;Ask;Strike;Bid;Ask;OI;Volume;Ativo\n"
            "BOVAL175W1;1,23k;800;0;0;175;1;2;100;2,34k;BOVAX175W1\n"
            "BOVAL176W1;50,00;20;0;0;176;1;2;60;0,00;BOVAX176W1\n",
            encoding="latin-1",
        )
        wb = Workbook(write_only=True)
        ws = wb.create_sheet()
        ws.append(["Cotações"])
        ws.append(["Ticker", "Vencimento", "Tipo", "Strike", "Último", "Data/Hora",
                   "Núm. de Neg.", "Vol. Financeiro", "Vol. Impl. (%)"])
        today = datetime(2026, 11, 30)
        friday = datetime(2026, 11, 27)
        weekly = datetime(2026, 12, 4)
        ws.append(["BOVAL175W1", weekly, "CALL", 175, 1.2, today, 7, 1231.98, 0.24])
        ws.append(["BOVAX175W1", weekly, "PUT", 175, 2.0, friday, 9, 2341.0, 0.80])
        ws.append(["BOVAL176W1", weekly, "CALL", 176, 0.5, friday, 1, 50.0, 0.33])
        ws.append(["BOVAX176W1", weekly, "PUT", 179, 2.0, today, 1, 15, 0.73])
        ws.append(["BOVAX175W5", datetime(2026, 12, 30), "PUT", 175, 3.44, today, 8, 1119.25, 0.25])
        ws.append(["BOVAL177W1", weekly, "CALL", 177])
        self.workbook = self.data / "bova11_options_2026-11-30.xlsx"
        wb.save(self.workbook)
        wb.close()

    def test_only_matching_same_day_quotes_fill_missing_close_fields(self):
        current, older = parse_b3_close_csv(self.close)
        self.assertEqual(current["call_last"], 1.2)
        self.assertEqual(current["call_iv"], 24)
        self.assertEqual(current["call_oi"], 800)
        self.assertEqual(current["call_gamma"], 0.02)
        self.assertEqual(current["put_iv"], 35)
        self.assertIsNone(current["put_last"])
        self.assertIsNone(older["call_iv"])
        self.assertIsNone(older["put_iv"])

    def test_snapshot_does_not_leak_to_d_minus_one_or_intraday_csv(self):
        for tag in ("27nov", "30prenov"):
            other = self.close.with_name(self.close.name.replace("30nov", tag))
            other.write_bytes(self.close.read_bytes())
            self.assertIsNone(parse_b3_close_csv(other)[0]["call_last"])

    def test_invalid_workbook_reports_the_file(self):
        self.workbook.write_bytes(b"not a workbook")
        with self.assertRaisesRegex(ValueError, self.workbook.name):
            load_options_snapshot(self.data, "2026-11-30")

    def test_chain_respects_explicit_reference_year(self):
        rows = read_contracts(self.close, "4 dez W1", self.volume, "2025-11-30")
        first = {row["ticker"]: row for row in rows}["BOVAL175W1"]
        self.assertIsNone(first["iv"])
        self.assertIsNone(first["last_price"])

    def test_skew_uses_the_same_iv_fallback_as_exposure_profiles(self):
        self.assertEqual(read_fechamento_iv(str(self.close))[0]["call_iv"], 24)

    def test_chain_keeps_volume_when_older_trade_count_is_unknown(self):
        text = self.close.read_text(encoding="latin-1")
        self.close.write_text(text.replace(";2;9;35%", ";2;-;35%"), encoding="latin-1")
        from openpyxl import load_workbook

        book = load_workbook(self.workbook)
        book.active["G4"] = None
        book.save(self.workbook)
        book.close()
        rows = read_contracts(self.close, "4 dez W1", self.volume, "2026-11-30")
        self.assertEqual({row["ticker"]: row for row in rows}["BOVAX175W1"]["volume"], 2340)

    def test_chain_displays_exact_volume_without_repeating_stale_flow(self):
        for path in (self.close, self.volume):
            text = path.read_text(encoding="latin-1")
            path.write_text(text.replace("BOVAL175W1", "boval175w1"), encoding="latin-1")
        output = self.data / "chain.html"
        subprocess.run([sys.executable, str(SCRIPTS / "bova11_chain_oi_changes.py"),
                        "--data-dir", str(self.data), "--output", str(output),
                        "--ref-date", "2026-11-30", "--ref-tag", "30nov"], check=True)
        payload = re.search(r"const rows=(.*?), cols=", output.read_text())[1]
        rows = {row["ticker"]: row for row in json.loads(payload)}
        self.assertNotIn("boval175w1", rows)
        self.assertEqual(rows["BOVAL175W1"]["oi_d"], 800)
        self.assertEqual(rows["BOVAL175W1"]["volume_d"], 1231.98)
        self.assertEqual(rows["BOVAL175W1"]["last_trade_date"], "2026-11-30")
        self.assertIsNone(rows["BOVAX175W1"]["volume_d"])
        self.assertIsNone(rows["BOVAX175W1"]["trades"])
        self.assertEqual(rows["BOVAX175W1"]["last_trade_date"], "2026-11-27")
        self.assertEqual(rows["BOVAX175W1"]["iv"], 35)
        self.assertEqual(rows["BOVAX175W5"]["expiry_date"], "2026-12-30")
        self.assertEqual(rows["BOVAX175W5"]["volume_d"], 1119.25)
        self.assertIsNone(rows["BOVAX175W5"]["oi_d"])
        self.assertIsNone(rows["BOVAX175W5"]["iv"])
        self.assertEqual(rows["BOVAX176W1"]["strike"], 176)


class TradeScoreSpreadTests(unittest.TestCase):
    def test_one_sided_book_contributes_no_spread_points(self):
        row = {"strike": 175}
        for side in ("c", "p"):
            row.update({f"{side}_{key}": value for key, value in {
                "oi": 100, "delta": 0.5, "gamma": 0.02, "vega": 0.1,
                "iv": 25, "bid": 1.0, "ask": 0.0,
            }.items()})
        volume = {175: {"c_vol": 100, "p_vol": 100}}
        rows = calc_trade_scores([row], [row], volume, volume, 175, 175,
                                 "4 dez W1", "27nov", "30nov")
        self.assertEqual(len(rows), 2)
        for record in rows:
            self.assertIsNone(record["spread_pct"])
            self.assertEqual(record["conv_sc"], 2.0)
