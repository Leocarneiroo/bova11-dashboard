"""Contract-level audit tests for Trade Score and Chain OI Changes (frente 04)."""

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bova11_chain_oi_changes as chain
import bova11_trade_score_james as trade_score
from bova11_trade_score_james import VolumeMap


def _chain_row(**overrides):
    row = {
        "underlying": "BOVA11",
        "ticker": "BOVAL175W1",
        "side": "Call",
        "expiry": "4 dez W1",
        "expiry_date": "2026-12-04",
        "strike": 175.0,
        "oi": 100.0,
        "volume": 1000.0,
        "bid": 1.0,
        "ask": 1.02,
        "iv": 25.0,
        "delta": 0.5,
        "gamma": 0.02,
        "theta": -0.1,
        "vega": 0.2,
        "rho": 0.01,
        "trades": 10,
        "dte": 4,
        "last_price": 1.01,
        "last_trade_date": "2026-11-30",
        "flow_source": "B3",
        "iv_source": "B3",
    }
    row.update(overrides)
    return row


def _trade_row(strike=175.0, c_ticker="BOVAL175W1", p_ticker="BOVAX175W1", **overrides):
    row = {
        "strike": strike,
        "c_ticker": c_ticker,
        "p_ticker": p_ticker,
        "call_ticker": c_ticker,
        "put_ticker": p_ticker,
        "expiry": "4 dez W1",
    }
    for side in ("c", "p"):
        row.update({
            f"{side}_oi": 100.0,
            f"{side}_delta": 0.5 if side == "c" else -0.5,
            f"{side}_gamma": 0.02,
            f"{side}_theta": -0.1,
            f"{side}_vega": 0.2,
            f"{side}_rho": 0.01,
            f"{side}_iv": 25.0,
            f"{side}_bid": 1.0,
            f"{side}_ask": 1.02,
            f"{side}_last": 1.01,
            f"{side}_trades": 10,
        })
    row.update(overrides)
    return row


def _volume(strike=175.0, c_vol=100.0, p_vol=100.0, c_oi=100.0, p_oi=100.0):
    return {strike: {"c_vol": c_vol, "p_vol": p_vol, "c_oi": c_oi, "p_oi": p_oi}}


class ChainContractIdentityTests(unittest.TestCase):
    def test_identity_requires_ticker_side_expiry_and_strike(self):
        current = _chain_row()
        mismatches = (
            {"side": "Put"},
            {"strike": 176.0},
            {"expiry": "11 dez W1", "expiry_date": "2026-12-11"},
            {"ticker": "BOVAL176W1"},
        )
        for change in mismatches:
            with self.subTest(change=change):
                prior = _chain_row(**change)
                rows = chain.compare_contracts([current], [prior], "2026-11-30")
                now = next(row for row in rows if row["ticker"] == current["ticker"])
                self.assertEqual(now["comparison_status"], "novo")
                self.assertIsNone(now["oi_change"])
                self.assertIsNone(now["oi_d1"])
                self.assertEqual(
                    sum(1 for row in rows if row["comparison_status"] == "ausente"), 1
                )

    def test_identical_contracts_are_compared_and_new_absent_separated(self):
        common = _chain_row()
        fresh = _chain_row(ticker="BOVAL176W1", strike=176.0, oi=50.0, volume=300.0)
        old_common = _chain_row(oi=80.0, volume=900.0)
        absent = _chain_row(ticker="BOVAL174W1", strike=174.0, oi=70.0, volume=700.0)
        rows = chain.compare_contracts([common, fresh], [old_common, absent], "2026-11-30")
        by_key = {(row["ticker"], row["strike"], row["comparison_status"]): row for row in rows}
        matched = by_key[("BOVAL175W1", 175.0, "comum")]
        self.assertEqual(matched["oi_d1"], 80.0)
        self.assertEqual(matched["oi_d"], 100.0)
        self.assertEqual(matched["oi_change"], 20.0)
        self.assertEqual(matched["oi_change_pct"], 25.0)
        self.assertEqual(matched["oi_change_direction"], "aumento")
        self.assertEqual(matched["volume_d1"], 900.0)
        self.assertEqual(matched["volume_d"], 1000.0)
        self.assertIn(("BOVAL176W1", 176.0, "novo"), by_key)
        gone = by_key[("BOVAL174W1", 174.0, "ausente")]
        self.assertIsNone(gone["oi_d"])
        self.assertEqual(gone["oi_d1"], 70.0)
        self.assertEqual(gone["volume_d1"], 700.0)
        self.assertIsNone(gone["volume_d"])

    def test_financial_volume_is_not_mixed_with_oi_and_quality_is_reported(self):
        row = _chain_row(oi=100.0, volume=1234.56, bid=10.0, ask=10.5)
        rows = chain.compare_contracts([row], [row], "2026-11-30")
        matched = rows[0]
        self.assertEqual(matched["oi_change"], 0.0)
        self.assertEqual(matched["volume_d"], 1234.56)
        self.assertNotIn("turnover", matched)
        mid, spread, quality, age = chain.quote_quality(10.0, 10.5, "2026-11-29", "2026-11-30")
        self.assertAlmostEqual(mid, 10.25)
        self.assertAlmostEqual(spread, (0.5 / 10.25) * 100)
        self.assertEqual(quality, "boa")
        self.assertEqual(age, 1)
        self.assertIsNone(chain.quote_quality(1.0, 0.0)[1])
        self.assertEqual(chain.quote_quality(1.0, 0.0)[2], "unilateral")
        self.assertEqual(chain.quote_quality(1.0, 2.0)[2], "ampla")

    def test_read_contracts_preserves_missing_greeks_and_quote_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            close = folder / "venc 4 dez W1 fechamento (30nov).csv"
            header = (
                "Ativo;Último;C. Abertos;Delta;Gamma;Theta;Vega;Vol Impl;Negócios;Bid;Ask;"
                "Strike;Bid;Ask;Negócios;Vol Impl;Vega;Theta;Gamma;Delta;C. Abertos;Último;Ativo\n"
            )
            row = (
                "BOVAL175W1;1,00;100;0,50;-;-;-;-;5;1,00;1,02;"
                "175;0,00;2,00;0;30;0,20;-0,10;0,02;-0,50;80;2,00;BOVAX175W1\n"
            )
            close.write_text(header + row, encoding="latin-1")
            records = chain.read_contracts(str(close), "4 dez W1", None, "2026-11-30")
            by_ticker = {record["ticker"]: record for record in records}
            call = by_ticker["BOVAL175W1"]
            self.assertEqual(call["side"], "Call")
            self.assertIsNone(call["gamma"])
            self.assertIsNone(call["iv"])
            self.assertEqual(call["delta"], 0.5)
            self.assertEqual(call["quote_quality"], "boa")
            self.assertEqual(call["iv_quality"], "ausente")
            put = by_ticker["BOVAX175W1"]
            self.assertEqual(put["quote_quality"], "unilateral")
            self.assertIsNone(put["spread_pct"])
            self.assertEqual(put["iv"], 30.0)
            self.assertEqual(put["iv_quality"], "sem cotação confiável")

    def test_chain_html_mobile_export_and_detail_columns(self):
        rows = [{
            **_chain_row(),
            "ref_date": "2026-11-30", "oi_d1": 80.0, "oi_d": 100.0, "oi_change": 20.0,
            "oi_change_abs": 20.0, "oi_change_pct": 25.0, "oi_change_direction": "aumento",
            "volume_d1": 900.0, "volume_d": 1000.0, "comparison_status": "comum",
            "quote_quality": "boa", "spread_pct": 2.0, "mid": 1.01,
            "quote_age_days": 0, "iv_quality": "ok",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "chain.html"
            chain.render_html(rows, {"current": "2026-11-30", "previous": "2026-11-27"}, str(output))
            html = output.read_text(encoding="utf-8")
        self.assertIn('name="viewport"', html)
        self.assertIn("overflow:auto", html)
        self.assertIn("min-height:44px", html)
        self.assertIn("min-width:0", html)
        self.assertIn("th.sticky,td.sticky", html)
        self.assertIn("toggle-details", html)
        self.assertIn("aria-label", html)
        self.assertIn("Baixar CSV filtrado", html)
        self.assertIn("bova11_chain_oi_changes.csv", html)
        self.assertIn("OI D (contratos)", html)
        self.assertIn("Volume financeiro D (R$)", html)
        self.assertIn("Qualidade da cotação", html)
        self.assertIn("const rows=", html)
        self.assertIn("detailKeys", html)
        self.assertNotIn("background:#21262d;border:1px solid #30363d", html)


class TradeScoreContractTests(unittest.TestCase):
    def test_cross_ticker_or_expiry_does_not_match(self):
        row_d = _trade_row()
        row_d1 = _trade_row(c_ticker="BOVAL176W1", p_ticker="BOVAX176W1")
        results = trade_score.calc_trade_scores(
            [row_d1], [row_d], _volume(), _volume(), 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        self.assertEqual(results, [])

        row_expiry = _trade_row(expiry="11 dez W1")
        results = trade_score.calc_trade_scores(
            [row_expiry], [row_d], _volume(), _volume(), 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        self.assertEqual(results, [])

        same = trade_score.calc_trade_scores(
            [row_d], [row_d], _volume(), _volume(), 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        self.assertEqual({item["side"] for item in same}, {"CALL", "PUT"})

    def test_volume_lookup_uses_ticker_index_not_strike_aggregate(self):
        row = _trade_row()
        prior = _trade_row()
        vol_d = VolumeMap(
            {175.0: {"c_vol": 999.0, "p_vol": 999.0, "c_oi": 999.0, "p_oi": 999.0}},
            by_ticker={
                "BOVAL175W1": {"side": "c", "strike": 175.0, "volume": 50.0, "oi": 100.0},
                "BOVAX175W1": {"side": "p", "strike": 175.0, "volume": 60.0, "oi": 100.0},
            },
        )
        vol_d1 = VolumeMap(
            {175.0: {"c_vol": 1.0, "p_vol": 1.0, "c_oi": 1.0, "p_oi": 1.0}},
            by_ticker={
                "BOVAL175W1": {"side": "c", "strike": 175.0, "volume": 40.0, "oi": 100.0},
                "BOVAX175W1": {"side": "p", "strike": 175.0, "volume": 50.0, "oi": 100.0},
            },
        )
        results = trade_score.calc_trade_scores(
            [prior], [row], vol_d1, vol_d, 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        by_side = {item["side"]: item for item in results}
        self.assertEqual(by_side["CALL"]["vol_d"], 50.0)
        self.assertEqual(by_side["CALL"]["d_vol"], 10.0)
        self.assertEqual(by_side["PUT"]["vol_d"], 60.0)
        self.assertEqual(by_side["PUT"]["d_vol"], 10.0)

        empty_ticker_map = VolumeMap(
            {175.0: {"c_vol": 50.0, "p_vol": 50.0, "c_oi": 100.0, "p_oi": 100.0}},
            by_ticker={},
        )
        self.assertEqual(
            trade_score.calc_trade_scores(
                [prior], [row], empty_ticker_map, empty_ticker_map, 170.0, 171.0,
                "4 dez W1", "27nov", "30nov",
            ),
            [],
        )

    def test_financial_volume_is_not_treated_as_quantity_or_turnover(self):
        row = _trade_row(c_vol=1_000_000_000.0, p_vol=1_000_000_000.0)
        vol = _volume(strike=175.0, c_vol=1_000_000_000.0, p_vol=1_000_000_000.0)
        results = trade_score.calc_trade_scores(
            [row], [row], vol, vol, 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        call = next(item for item in results if item["side"] == "CALL")
        self.assertIsNone(call["quantity_d"])
        self.assertIsNone(call["turnover"])
        self.assertEqual(call["turnover_sc"], 0.0)
        self.assertEqual(call["vol_d"], 1_000_000_000.0)
        self.assertIn("quantity", call["missing"])

        row_with_qty = _trade_row(c_quantity=30.0)
        results = trade_score.calc_trade_scores(
            [row_with_qty], [row_with_qty], vol, vol, 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        call = next(item for item in results if item["side"] == "CALL")
        self.assertEqual(call["quantity_d"], 30.0)
        self.assertAlmostEqual(call["turnover"], 0.3)
        self.assertEqual(call["turnover_sc"], 10.0)

    def test_missing_greeks_stay_null_and_do_not_infer_signal(self):
        row = _trade_row(
            c_delta=None, c_gamma=None, c_vega=None, c_iv=None,
            p_delta=None, p_gamma=None, p_vega=None, p_iv=None,
        )
        results = trade_score.calc_trade_scores(
            [row], [row], _volume(), _volume(), 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        self.assertEqual(len(results), 2)
        for item in results:
            self.assertIsNone(item["delta"])
            self.assertIsNone(item["gamma"])
            self.assertIsNone(item["vega"])
            self.assertIsNone(item["d_iv"])
            self.assertIsNone(item["gamma_sc"])
            self.assertEqual(item["driver"], "INDISPONIVEL")
            self.assertEqual(item["bias"], "INDISPONIVEL")
            self.assertEqual(item["signal_status"], "indisponivel")
            self.assertIn("gamma_d", item["missing"])
            self.assertIn("delta_d", item["missing"])
            self.assertIn("iv_d", item["missing"])

    def test_quote_quality_spread_and_iv_quality(self):
        row = _trade_row(c_bid=10.0, c_ask=10.5, p_bid=1.0, p_ask=0.0)
        results = trade_score.calc_trade_scores(
            [row], [row], _volume(), _volume(), 170.0, 171.0,
            "4 dez W1", "27nov", "30nov",
        )
        by_side = {item["side"]: item for item in results}
        call = by_side["CALL"]
        self.assertAlmostEqual(call["mid"], 10.25)
        self.assertAlmostEqual(call["spread_pct"], 4.9)
        self.assertEqual(call["quote_quality"], "boa")
        self.assertEqual(call["iv_quality"], "ok")
        put = by_side["PUT"]
        self.assertIsNone(put["spread_pct"])
        self.assertEqual(put["quote_quality"], "unilateral")
        self.assertEqual(put["iv_quality"], "sem cotação confiável")

    def test_parse_vol_keeps_ticker_index_and_financial_volume(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "venc 4 dez W1 fechamento (30nov Volume).csv"
            path.write_text(
                "Ativo;Volume;OI;Bid;Ask;Strike;Bid;Ask;OI;Volume;Ativo\n"
                "BOVAL175W1;1,23k;800;0;0;175;1;2;100;2,34k;BOVAX175W1\n",
                encoding="latin-1",
            )
            parsed = trade_score.parse_vol(str(path))
            self.assertEqual(parsed[175.0]["c_vol"], 1230.0)
            self.assertEqual(parsed[175.0]["p_vol"], 2340.0)
            self.assertEqual(parsed.by_ticker["BOVAL175W1"]["volume"], 1230.0)
            self.assertEqual(parsed.by_ticker["BOVAX175W1"]["oi"], 100.0)
            self.assertEqual(parsed.by_ticker["BOVAX175W1"]["side"], "p")

    def test_trade_score_html_is_heuristic_responsive_and_preserves_theme(self):
        row = {
            "k": 184.0, "score": 73.0, "d_iv": None, "d_oi": 8400.0, "vol_d": 1200.0,
            "bias": "NEUTRAL", "conviction": "STRONG", "side": "PUT", "venc": "29 mai W5",
            "driver": "MIXED/MIX", "inst_sc": 36.0, "flow_sc": 27.0, "conv_sc": 10.0,
            "spread_pct": 12.0, "quote_quality": "aceitável", "missing": ["quantity"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            old = trade_score.OUTPUT_DIR
            trade_score.OUTPUT_DIR = tmp
            try:
                trade_score.gen_html(
                    {"29 mai W5": [row]}, "trade.html", "27/Mai", "28/Mai", 172.54, 171.70
                )
                html = (Path(tmp) / "trade.html").read_text(encoding="utf-8")
            finally:
                trade_score.OUTPUT_DIR = old
        self.assertIn('<script src="shared.js"></script>', html)
        self.assertNotIn("background:#21262d;border:1px solid #30363d", html)
        self.assertIn("background:var(--bg2);border:1px solid var(--brd)", html)
        self.assertNotIn("institucional", html.lower())
        self.assertIn("Leitura heurística", html)
        self.assertIn("Baixar CSV filtrado", html)
        self.assertIn("Qualidade da cotação", html)
        self.assertIn("Faltantes", html)
        self.assertIn("min-height:44px", html)
        self.assertIn("min-width:0", html)
        self.assertIn("overflow:auto", html)
        self.assertIn("overflow-x:hidden", html)
        self.assertIn("@media(max-width:700px)", html)
        self.assertIn("aria-label", html)
        self.assertIn('role="region"', html)
        self.assertIn("K184", html)


if __name__ == "__main__":
    unittest.main()
