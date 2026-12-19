import copy
import datetime as dt
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import numpy as np

import bova11_exposure_backtest as bt
from bova11_shared import bs_delta, bs_gamma, bs_theta_per_day, find_profile_roots


def make_record(
    strike,
    *,
    call_iv=20.0,
    put_iv=21.0,
    call_oi=100000.0,
    put_oi=120000.0,
    call_gamma=0.01,
    put_gamma=0.012,
    call_delta=0.5,
    put_delta=-0.5,
    call_vega=10.0,
    put_vega=11.0,
    call_theta=-0.05,
    put_theta=-0.04,
    call_bid=1.0,
    call_ask=1.05,
    put_bid=1.1,
    put_ask=1.15,
    liquid=True,
    quote_valid=True,
    iv_source="B3_CSV",
):
    spread_call = (call_ask - call_bid) / ((call_ask + call_bid) / 2.0) if call_bid and call_ask else None
    spread_put = (put_ask - put_bid) / ((put_ask + put_bid) / 2.0) if put_bid and put_ask else None
    return {
        "strike": float(strike),
        "call_ticker": f"BOVAL{int(strike)}",
        "put_ticker": f"BOVAX{int(strike)}",
        "call_oi": call_oi,
        "put_oi": put_oi,
        "call_volume": 10.0,
        "put_volume": 12.0,
        "call_gamma": call_gamma,
        "put_gamma": put_gamma,
        "call_delta": call_delta,
        "put_delta": put_delta,
        "call_vega": call_vega,
        "put_vega": put_vega,
        "call_theta": call_theta,
        "put_theta": put_theta,
        "call_iv": call_iv,
        "put_iv": put_iv,
        "call_bid": call_bid,
        "call_ask": call_ask,
        "put_bid": put_bid,
        "put_ask": put_ask,
        "call_last": 1.03,
        "put_last": 1.12,
        "call_liquid": liquid,
        "put_liquid": liquid,
        "call_quote_valid": quote_valid,
        "put_quote_valid": quote_valid,
        "call_spread_rel": spread_call,
        "put_spread_rel": spread_put,
        "call_iv_reliable": bool(liquid and call_iv and call_iv > 0),
        "put_iv_reliable": bool(liquid and put_iv and put_iv > 0),
        "call_iv_source": iv_source,
        "put_iv_source": iv_source,
        "call_price_origin": "B3_CSV",
        "put_price_origin": "B3_CSV",
        "call_price_age_days": None,
        "put_price_age_days": None,
        "call_xlsx_quote": {"trade_date": "2026-12-16"} if iv_source == "XLSX" else None,
        "put_xlsx_quote": {"trade_date": "2026-12-16"} if iv_source == "XLSX" else None,
    }


def make_expiry(label="16 jan Mensal", exp_date="2027-01-16", exp_type="Mensal", days=30, records=None):
    return {
        "label": label,
        "exp_date": exp_date,
        "exp_type": exp_type,
        "days_to_expiry": days,
        "T": days / 365.0,
        "records": records if records is not None else [],
        "diagnostics": {},
    }


def make_session(strikes=(150, 152, 154, 156, 158), spot=154.0):
    records = [make_record(strike) for strike in strikes]
    return {
        "date": "2026-12-16",
        "spot": spot,
        "expiries": [make_expiry(records=records)],
        "diagnostics": {},
    }


class MathAndMaskTests(unittest.TestCase):
    def test_bs_price_and_invert_iv_recover_synthetic_vol(self):
        for side, strike in (("call", 100.0), ("put", 100.0), ("call", 95.0), ("put", 105.0)):
            t = 0.5
            price = bt.bs_price(100.0, strike, 0.20, t, side)
            self.assertIsNotNone(price)
            recovered, reason = bt.invert_iv(price, 100.0, strike, t, side)
            self.assertEqual(reason, "")
            self.assertIsNotNone(recovered)
            self.assertLess(abs(recovered - 0.20), 1e-4)
        iv, reason = bt.invert_iv(None, 100.0, 100.0, 0.5, "call")
        self.assertIsNone(iv)
        self.assertEqual(reason, "preco_invalido")
        # Preço abaixo do valor intrínseco de uma call profunda.
        iv, reason = bt.invert_iv(0.01, 100.0, 50.0, 0.5, "call")
        self.assertIsNone(iv)
        self.assertEqual(reason, "abaixo_intrinseco")

    def test_reconstruct_greeks_uses_shared_black_scholes_convention(self):
        greeks = bt.reconstruct_greeks(100.0, 102.0, 0.25, 0.25, "put", r=0.1, q=0.02)
        self.assertAlmostEqual(greeks["gamma"], bs_gamma(100.0, 102.0, 0.25, 0.25, 0.1, 0.02))
        self.assertAlmostEqual(
            greeks["delta"], bs_delta(100.0, 102.0, 0.25, 0.25, "put", 0.1, 0.02)
        )
        self.assertAlmostEqual(
            greeks["theta"], bs_theta_per_day(100.0, 102.0, 0.25, 0.25, "put", 0.1, 0.02)
        )
        self.assertIsNotNone(greeks["vega"])
        missing = bt.reconstruct_greeks(100.0, 102.0, None, 0.25, "call")
        self.assertTrue(all(value is None for value in missing.values()))

    def test_apply_mask_patterns_and_immutability(self):
        expiries = []
        # Duas mensais + três semanais (padrão de 17/12).
        specs = [
            ("16 jan Mensal", "2027-01-16", "Mensal", 30),
            ("20 jan W3", "2027-01-20", "Semanal W3", 34),
            ("23 jan W4", "2027-01-23", "Semanal W4", 37),
            ("27 jan W5", "2027-01-27", "Semanal W5", 41),
            ("19 fev Mensal", "2027-02-19", "Mensal", 64),
        ]
        for label, exp_date, exp_type, days in specs:
            expiries.append(
                make_expiry(
                    label,
                    exp_date,
                    exp_type,
                    days,
                    [make_record(strike, iv_source="XLSX") for strike in range(145, 160, 2)],
                )
            )
        session = {"date": "2026-12-16", "spot": 152.0, "expiries": expiries, "diagnostics": {}}
        original = copy.deepcopy(session)

        masked, keys = bt.apply_mask(session, "pattern_17_12")
        self.assertEqual(session, original)  # não muta a entrada
        self.assertGreater(len(keys), 0)
        kept_monthlies = [e for e in masked["expiries"] if e["label"].endswith("Mensal")]
        self.assertEqual(len(kept_monthlies), 2)
        for exp in kept_monthlies:
            self.assertEqual(exp["records"][0]["call_iv"], 20.0)
            self.assertEqual(exp["records"][0]["call_gamma"], 0.01)
        weekly = [e for e in masked["expiries"] if "W" in e["label"]]
        self.assertEqual(len(weekly), 3)
        for exp in weekly:
            for record in exp["records"]:
                for side in ("call", "put"):
                    self.assertIsNone(record[f"{side}_iv"])
                    self.assertIsNone(record[f"{side}_gamma"])
                    self.assertIsNone(record[f"{side}_iv_source"])
                    self.assertIsNone(record[f"{side}_xlsx_quote"])
                    self.assertIsNone(record[f"{side}_last"])

        masked_exp, keys_exp = bt.apply_mask(session, "expiry")
        self.assertGreater(len(keys_exp), 0)
        for index, exp in enumerate(masked_exp["expiries"]):
            sample = exp["records"][0]
            if index % 2 == 0:
                self.assertIsNone(sample["call_iv"])
            else:
                self.assertEqual(sample["call_iv"], 20.0)

        masked_iso, keys_iso = bt.apply_mask(session, "isolated")
        total_legs = 5 * 8 * 2
        self.assertGreater(len(keys_iso), 0)
        self.assertLess(len(keys_iso), total_legs)
        self.assertAlmostEqual(len(keys_iso) / total_legs, 0.25, delta=0.06)
        masked_strikes, keys_strikes = bt.apply_mask(session, "strikes")
        self.assertGreater(len(keys_strikes), 0)
        self.assertGreater(len(keys_strikes), len(keys_iso) / 2)

    def test_apply_mask_removes_duplicates(self):
        session = make_session(strikes=(150, 152, 154))
        duplicate = copy.deepcopy(session["expiries"][0]["records"][0])
        session["expiries"][0]["records"].append(duplicate)
        masked, _ = bt.apply_mask(session, "isolated")
        self.assertEqual(len(masked["expiries"][0]["records"]), 3)
        self.assertGreaterEqual(masked["masking"]["duplicates_removed"], 1)


class ReconstructionTests(unittest.TestCase):
    def _expiry_pricing(self, exp, spot=100.0, rate=0.0):
        return bt.expiry_pricing(exp, spot, rate=rate)

    def test_local_interpolation_respects_gap_limit_and_uses_existing_rule(self):
        records = [make_record(s) for s in (100, 104, 112)]
        records[0]["call_iv"] = 20.0
        records[0]["put_iv"] = 20.0
        records[1]["call_iv"] = None
        records[1]["put_iv"] = None
        records[2]["call_iv"] = 30.0
        records[2]["put_iv"] = 30.0
        exp = make_expiry(records=records)
        session = {"date": "2026-12-16", "spot": 104.0, "expiries": [exp]}
        masked, keys = bt.apply_mask(session, "isolated")
        # Usa máscara manual para garantir que só o strike 104 está oculto.
        masked = copy.deepcopy(session)
        masked["expiries"][0]["records"][1]["call_iv"] = None
        masked["expiries"][0]["records"][1]["put_iv"] = None
        keys = {
            bt.leg_key(masked["expiries"][0], masked["expiries"][0]["records"][1], side)
            for side in ("call", "put")
        }
        imap = bt.local_interpolation_map(masked["expiries"])
        self.assertEqual(imap, {})  # lacuna de R$ 8 > R$ 5

        # Agora com strike intermediário de R$ 102 e vizinhos a R$ 2 (lacuna R$ 4 <= R$ 5).
        records = [make_record(s) for s in (100, 102, 104)]
        records[0]["call_iv"] = records[0]["put_iv"] = 20.0
        records[1]["call_iv"] = records[1]["put_iv"] = None
        records[2]["call_iv"] = records[2]["put_iv"] = 24.0
        session = {"date": "2026-12-16", "spot": 102.0, "expiries": [make_expiry(records=records)]}
        imap = bt.local_interpolation_map(session["expiries"])
        self.assertEqual(len(imap), 2)
        for value in imap.values():
            self.assertAlmostEqual(value, 0.22)

    def test_combined_hierarchy_inversion_interpolation_term_and_prior(self):
        # 1) Inversão: cotação líquida sintética a 24% em strike isolado.
        strike = 100.0
        t = 0.5
        price = bt.bs_price(100.0, strike, 0.24, t, "call", r=0.0, q=0.0)
        record = make_record(
            strike,
            call_iv=None,
            put_iv=None,
            call_bid=price - 0.01,
            call_ask=price + 0.01,
            put_bid=price - 0.01,
            put_ask=price + 0.01,
        )
        exp = make_expiry(records=[record], days=int(t * 365))
        exp["T"] = t
        session = {"date": "2026-12-16", "spot": 100.0, "expiries": [exp]}
        masked, keys = bt.apply_mask(session, "isolated")
        masked["expiries"][0]["records"][0]["call_iv"] = None
        masked["expiries"][0]["records"][0]["put_iv"] = None
        masked["expiries"][0]["records"][0]["call_iv_reliable"] = False
        call_key = bt.leg_key(masked["expiries"][0], masked["expiries"][0]["records"][0], "call")
        bundle = bt.reconstruct_session(masked, {call_key}, "combined", None, 100.0, rate=0.0)
        pred = bundle["predictions"][call_key]
        self.assertEqual(pred["source"], "inversion")
        self.assertAlmostEqual(pred["iv"], 0.24, places=4)

        # 2) Interpolação local quando a cotação não é líquida.
        records = [make_record(s) for s in (100, 102, 104)]
        records[0]["call_iv"] = 20.0
        records[1]["call_iv"] = None
        records[1]["liquid"] = False
        records[1]["call_liquid"] = False
        records[2]["call_iv"] = 24.0
        for rec in records:
            rec["put_iv"] = None
            rec["put_liquid"] = False
        masked = {"date": "2026-12-16", "spot": 102.0, "expiries": [make_expiry(records=records)]}
        key = bt.leg_key(masked["expiries"][0], masked["expiries"][0]["records"][1], "call")
        bundle = bt.reconstruct_session(masked, {key}, "combined", None, 102.0, rate=0.0)
        self.assertEqual(bundle["predictions"][key]["source"], "interpolation")
        self.assertAlmostEqual(bundle["predictions"][key]["iv"], 0.22)

        # 3) Variância total entre prazos: T alvo 0,5 entre 0,25 (20%) e 0,75 (30%).
        target = make_expiry("16 jan Mensal", "2027-01-16", "Mensal", 182)
        target["T"] = 0.5
        target["records"] = [make_record(100.0, call_iv=None, put_iv=None, liquid=False)]
        target["records"][0]["call_liquid"] = False
        low = make_expiry("16 dez W1", "2026-12-16", "Semanal W1", 91)
        low["T"] = 0.25
        low["records"] = [make_record(100.0, call_iv=20.0, put_iv=20.0)]
        high = make_expiry("16 fev W1", "2027-02-16", "Semanal W1", 274)
        high["T"] = 0.75
        high["records"] = [make_record(100.0, call_iv=30.0, put_iv=30.0)]
        session = {"date": "2026-12-16", "spot": 100.0, "expiries": [target, low, high]}
        key = bt.leg_key(target, target["records"][0], "call")
        bundle = bt.reconstruct_session(session, {key}, "combined", None, 100.0, rate=0.0)
        self.assertEqual(bundle["predictions"][key]["source"], "term_variance")
        w1 = 0.20 ** 2 * 0.25
        w2 = 0.30 ** 2 * 0.75
        expected = math.sqrt((w1 + w2) / 2.0 / 0.5)
        self.assertAlmostEqual(bundle["predictions"][key]["iv"], expected, places=6)

        # 4) Curva plana de 20% entre prazos produz 20%.
        low["records"][0]["call_iv"] = 20.0
        high["records"][0]["call_iv"] = 20.0
        bundle_flat = bt.reconstruct_session(session, {key}, "combined", None, 100.0, rate=0.0)
        self.assertAlmostEqual(bundle_flat["predictions"][key]["iv"], 0.20, places=6)

        # 5) Prior exato e superfície anterior ajustada pela variação ATM.
        target = make_expiry(records=[make_record(100.0, call_iv=None, put_iv=None)])
        target["records"][0]["call_liquid"] = False
        session = {"date": "2026-12-17", "spot": 100.0, "expiries": [target]}
        key = bt.leg_key(target, target["records"][0], "call")
        prev_surface = {
            "date": "2026-12-16",
            "iv": {("2027-01-16", "call", 100.0): 0.20},
            "points": {("2027-01-16", "call"): [(100.0, 0.20)]},
            "atm": {("2027-01-16", "call"): 0.20},
        }
        prior_bundle = bt.reconstruct_session(session, {key}, "prior", prev_surface, 100.0, rate=0.0)
        self.assertEqual(prior_bundle["predictions"][key]["source"], "prior_exact")
        self.assertAlmostEqual(prior_bundle["predictions"][key]["iv"], 0.20)
        # Sem IV observada na sessão atual não há razão ATM: mantém prior bruto.
        combined_bundle = bt.reconstruct_session(session, {key}, "combined", prev_surface, 100.0, rate=0.0)
        self.assertIn(combined_bundle["predictions"][key]["source"], ("prior_raw", "prior_adjusted"))
        self.assertAlmostEqual(combined_bundle["predictions"][key]["iv"], 0.20)

        # 6) Abstenção sem nenhuma âncora.
        no_prev = bt.reconstruct_session(session, {key}, "prior", None, 100.0, rate=0.0)
        self.assertIsNone(no_prev["predictions"][key]["iv"])
        self.assertTrue(no_prev["predictions"][key]["source"].startswith("abstencao"))

    def test_apply_predictions_sets_only_reconstructed_legs(self):
        session = make_session(strikes=(100, 102, 104))
        masked, keys = bt.apply_mask(session, "isolated")
        key = sorted(keys)[0]
        preds = {key: {"iv": 0.2, "source": "inversion", "reason": "ok"}}
        bundle = bt.reconstruct_session(masked, {key}, "interpolation", None, 102.0, rate=0.0)
        est = bt.apply_predictions(masked, preds, bundle["contexts"], 102.0)
        exp = est["expiries"][0]
        exp_date, strike, _, _, side = key
        found = [r for r in exp["records"] if r["strike"] == strike]
        self.assertTrue(found)
        record = found[0]
        self.assertAlmostEqual(record[f"{side}_iv"], 20.0)
        self.assertIsNotNone(record[f"{side}_gamma"])
        self.assertFalse(record[f"{side}_iv_reliable"])
        # Os campos da outra perna (não prevista) permanecem como no insumo.
        other = "put" if side == "call" else "call"
        original = session["expiries"][0]["records"][0]
        self.assertEqual(record[f"{other}_iv"], original[f"{other}_iv"])
        # Original continua intacto.
        self.assertIsNotNone(original["call_gamma"])


class AggregationAndFlipTests(unittest.TestCase):
    def test_summarize_leg_errors_coverage_and_oi_weighting(self):
        rows = [
            {
                "iv_ref_present": True,
                "iv_error_pp": 2.0,
                "greek_ref_present": {"gamma": True, "delta": True, "vega": False, "theta": False},
                "greek_errors": {"gamma": 0.01, "delta": 0.02, "vega": None, "theta": None},
                "oi": 100.0,
            },
            {
                "iv_ref_present": True,
                "iv_error_pp": None,
                "greek_ref_present": {"gamma": True, "delta": True, "vega": False, "theta": False},
                "greek_errors": {"gamma": None, "delta": None, "vega": None, "theta": None},
                "oi": 300.0,
            },
        ]
        summary = bt.summarize_leg_errors(rows)
        self.assertEqual(summary["n_masked"], 2)
        self.assertEqual(summary["n_iv_ref"], 2)
        self.assertEqual(summary["n_iv_pred"], 1)
        self.assertAlmostEqual(summary["iv_coverage"], 0.5)
        self.assertAlmostEqual(summary["iv_mae_pp"], 2.0)
        gamma = summary["greeks"]["gamma"]
        self.assertEqual(gamma["n_ref"], 2)
        self.assertEqual(gamma["n"], 1)
        self.assertAlmostEqual(gamma["coverage"], 0.5)
        self.assertAlmostEqual(gamma["mae"], 0.01)
        self.assertAlmostEqual(gamma["oi_weighted_mae"], 0.01)

    def test_summarize_exposure_normalized_by_gross_and_abstention(self):
        records = [
            make_record(100.0, call_gamma=0.02, put_gamma=0.0, call_oi=100.0, put_oi=0.0, call_delta=0.5, put_delta=0.0),
            make_record(102.0, call_gamma=0.01, put_gamma=0.0, call_oi=200.0, put_oi=0.0, call_delta=0.25, put_delta=0.0),
        ]
        exp = make_expiry(records=records)
        ref_expiries = [exp]
        estimated = copy.deepcopy(ref_expiries)
        estimated[0]["records"][0]["call_gamma"] = 0.03  # +0.01 no primeiro strike
        result = bt.summarize_exposure_session(estimated, ref_expiries, 100.0)
        # GEX: bruto = (0.02*100 + 0.01*200) * 100^2 * 0.01 = 400
        # Diferença = 0.01*100 * 100 = 100 -> erro/bruto = 0.25.
        self.assertAlmostEqual(result["gex"]["gross_coverage"], 1.0)
        self.assertAlmostEqual(result["gex"]["error_norm"], 0.25)
        self.assertTrue(result["gex"]["signal_agree"])

        # Sem contribuição estimada nas pernas mascaradas, erro não vira zero silencioso.
        missing = bt.summarize_exposure_session(
            ref_expiries, ref_expiries, 100.0,
            masked_keys={bt.leg_key(exp, records[1], "call")},
        )
        # Mesmo com perna mascarada idêntica, conta como coberta; remove a contribuição:
        empty = copy.deepcopy(ref_expiries)
        empty[0]["records"][1]["call_gamma"] = None
        result_missing = bt.summarize_exposure_session(
            empty, ref_expiries, 100.0,
            masked_keys={bt.leg_key(exp, records[1], "call")},
        )
        self.assertIsNone(result_missing["gex"]["error_norm"])
        self.assertLess(result_missing["gex"]["gross_coverage"], 1.0)
        self.assertEqual(result_missing["gex"]["n_missing"], 1)

    def test_gex_profile_and_flip_comparison(self):
        # Curva sintética: GEX líquido troca de sinal perto de 100.
        exp = make_expiry(records=[make_record(100.0, call_iv=20.0, put_iv=20.0, call_oi=1000.0, put_oi=0.0)])
        ctx = bt.expiry_pricing(exp, 100.0, rate=0.0)
        key = bt.leg_key(exp, exp["records"][0], "call")
        grid = [80.0, 90.0, 100.0, 110.0, 120.0]
        profile, coverage = bt.build_gex_profile([exp], {key: 0.2}, {bt._expiry_tag(exp): ctx}, grid)
        self.assertAlmostEqual(coverage, 1.0)
        self.assertTrue(all(row["gex_net"] > 0 for row in profile))  # call comprada, gamma positivo
        roots = find_profile_roots(profile)
        self.assertEqual(roots, [])

        # Duas raízes sintéticas diretas para comparar existência/erro.
        self.assertEqual(bt.nearest_root([98.0, 102.0], 101.0), 102.0)
        self.assertEqual(bt.nearest_root([99.0, 101.0], 100.0), 99.0)
        comparison = bt.compare_flip([100.0], [100.5], 100.0, 0.9, 0.8)
        self.assertTrue(comparison["evaluable"])
        self.assertFalse(comparison["divergence"])
        self.assertAlmostEqual(comparison["flip_error"], 0.5)
        divergent = bt.compare_flip([100.0], [], 100.0, 0.9, 0.8)
        self.assertTrue(divergent["divergence"])
        self.assertIsNone(divergent["flip_error"])
        low_cov = bt.compare_flip([100.0], [100.0], 100.0, 0.4, 0.9)
        self.assertFalse(low_cov["evaluable"])
        self.assertIsNone(low_cov["divergence"])


class WalkForwardPrimitiveTests(unittest.TestCase):
    def test_price_features_and_expiry_events(self):
        prices = {
            "2026-12-09": 99.0,
            "2026-12-10": 100.0,
            "2026-12-11": 101.0,
            "2026-12-14": 100.0,
            "2026-12-15": 102.0,
            "2026-12-16": 101.0,
            "2026-12-17": 103.0,
        }
        features = bt.compute_price_features(prices)
        self.assertAlmostEqual(features["2026-12-11"]["ret_1d"], 0.01)
        self.assertIsNotNone(features["2026-12-17"]["rv_5d"])
        self.assertIsNotNone(features["2026-12-17"]["abs_ret_5d"])
        rows = [
            {
                "date": "2026-12-16",
                "spot": 101.0,
                "session_index": 0,
                "front_exp_date": "2026-12-17",
                "front_wall_strike": 103.0,
                "wall_distance": abs(101.0 - 103.0) / 101.0,
                "gamma_regime": "short_gamma",
            }
        ]
        events = bt.build_expiry_events(rows, prices, "2026-12-17")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_target_date"], "2026-12-17")
        self.assertEqual(events[0]["expiry_pin"], 1.0)
        # Fora da véspera (próximo pregão diferente do vencimento) não cria evento.
        rows[0]["date"] = "2026-12-15"
        self.assertEqual(bt.build_expiry_events(rows, prices, "2026-12-17"), [])

    def test_session_folds_and_evaluate_target_exclusions(self):
        folds = bt.session_folds(100, min_train=20, calibration=5, test_step=10)
        self.assertEqual(folds[0], {"train_end": 20, "cal_end": 25, "test_start": 25, "test_end": 35})
        self.assertEqual(folds[-1]["test_end"], 100)

        dates = [(dt.date(2026, 3, 2) + dt.timedelta(days=i)).isoformat() for i in range(60)]
        session_rows = [{"date": day, "session_index": i} for i, day in enumerate(dates)]
        # Última data do treino/bloco de teste; corte antes do último alvo.
        cutoff = dates[54]
        target_rows = []
        for i in range(60):
            next_day = dates[i + 1] if i + 1 < len(dates) else "2026-05-05"
            target_rows.append(
                {
                    "date": dates[i],
                    "session_index": i,
                    "target_date": next_day,
                    "ret_1d": 0.01 if i % 2 else -0.01,
                    "rv_5d": 0.2,
                    "d_iv": 0.001,
                    "gex": 1.0,
                    "gamma_regime": "long_gamma",
                    "abs_ret_5d": 0.01,
                    "wall_distance": 0.01,
                    "_label_value": 1.0 if i % 3 else 0.0,
                }
            )
        # Um alvo no bloco de treino/calibração que invade a primeira data de teste deve sair.
        target_rows[23]["target_date"] = dates[25]  # calibração (20..24) sobrepõe teste em 25
        # Um alvo do primeiro bloco de teste posterior ao corte fica pendente.
        target_rows[34]["target_date"] = "2026-06-01"
        result = bt.evaluate_target(
            "parede_no_vencimento",
            target_rows,
            session_rows,
            lambda row: row.get("_label_value"),
            cutoff=cutoff,
            min_train=20,
            calibration=5,
            test_step=10,
        )
        self.assertTrue(result["folds"])
        first_fold = result["folds"][0]
        self.assertEqual(first_fold["first_test_date"], dates[25])
        # Calibração 20..24 tem 5 linhas, mas as de índice 23 e 24 têm target_date >= first_test_date.
        self.assertEqual(first_fold["n_calib"], 3)
        # Treino 0..19: a linha 19 tem target_date = dates[20] < dates[25] => incluída.
        self.assertEqual(first_fold["n_train"], 20)
        # Teste do primeiro bloco (25..34): linhas com target_date <= cutoff são 25..33 (9);
        # a linha 34 tem alvo em 2026-06-01 > cutoff e fica pendente.
        self.assertEqual(first_fold["n_test"], 9)
        self.assertEqual(first_fold["n_test_pending"], 1)
        # Todas as previsões são binárias válidas e calibradas.
        for candidate in result["candidates"].values():
            self.assertGreaterEqual(candidate["metric"], 0.0)
            self.assertLessEqual(candidate["metric"], 1.0)
            self.assertLessEqual(candidate["coverage"], 1.0)

    def test_evaluate_target_is_invariant_to_future_rows(self):
        dates = [(dt.date(2026, 3, 2) + dt.timedelta(days=i)).isoformat() for i in range(35)]
        session_rows = [{"date": day, "session_index": i} for i, day in enumerate(dates)]
        cutoff = dates[34]
        base_rows = []
        for i in range(34):
            base_rows.append(
                {
                    "date": dates[i],
                    "session_index": i,
                    "target_date": dates[i + 1],
                    "ret_1d": 0.01 if i % 2 else -0.01,
                    "rv_5d": 0.2,
                    "d_iv": 0.001,
                    "gamma_regime": "long_gamma" if i % 2 else "short_gamma",
                    "abs_ret_5d": 0.01,
                    "wall_distance": 0.01,
                    "label": 1.0 if i % 2 else 0.0,
                }
            )
        # Muda rótulos e features de linhas posteriores à data 25 (bloco de teste).
        mutated = copy.deepcopy(base_rows)
        for row in mutated:
            if row["session_index"] > 25:
                row["label"] = 1.0 - row["label"]
                row["gamma_regime"] = "short_gamma"
                row["wall_distance"] = 0.2
        result_a = bt.evaluate_target(
            "parede_no_vencimento", base_rows, session_rows,
            lambda row: row.get("label"), cutoff=cutoff,
            min_train=20, calibration=5, test_step=10,
        )
        result_b = bt.evaluate_target(
            "parede_no_vencimento", mutated, session_rows,
            lambda row: row.get("label"), cutoff=cutoff,
            min_train=20, calibration=5, test_step=10,
        )
        date = dates[25]
        for candidate in ("historico", "convencao_atual", "sem_gregas"):
            self.assertEqual(
                result_a["predictions"][candidate][date]["pred"],
                result_b["predictions"][candidate][date]["pred"],
            )

    def test_hmm_two_states_ordering_filtering_causality_and_failure(self):
        rng = np.random.default_rng(42)
        rows = []
        for t in range(120):
            high = (t // 20) % 2 == 1
            ret = (0.04 if high else 0.006) * (1 if t % 2 else -1) + float(rng.normal(0, 0.001))
            rv = 0.45 if high else 0.10
            div = 0.05 if high else 0.01
            rows.append([ret, rv, div])
        array = np.asarray(rows)
        params = bt.fit_hmm2(array, seed=42)
        self.assertIsNotNone(params)
        self.assertTrue(params["converged"])
        self.assertTrue(params["ordered"])
        self.assertGreater(params["covs"][1, 0], params["covs"][0, 0])
        self.assertTrue(params["separated"])
        params2 = bt.fit_hmm2(array, seed=42)
        self.assertTrue(np.allclose(params["means"], params2["means"]))
        self.assertTrue(np.allclose(params["trans"], params2["trans"]))
        full = bt.hmm_filter_probs(array, params)
        prefix = bt.hmm_filter_probs(array[:60], params)
        self.assertEqual(full.shape, (120, 2))
        self.assertTrue(np.allclose(full[:60], prefix, atol=1e-12))
        self.assertTrue(np.allclose(full.sum(axis=1), np.ones(120)))
        self.assertTrue(np.all(full >= 0.0))
        # Falha de convergência ou estados não separados.
        self.assertIsNone(bt.fit_hmm2(array, max_iter=1))
        constant = np.ones((30, 3))
        constant[:, 0] = 0.0
        const_params = bt.fit_hmm2(constant, seed=42)
        self.assertTrue(const_params is None or not const_params["separated"])

    def test_calibrators_bootstrap_and_promotion(self):
        identity = bt.fit_platt([0.4, 0.4, 0.4, 0.4, 0.4], [0, 1, 0, 1, 0])
        self.assertTrue(identity["identity"])
        self.assertAlmostEqual(bt.apply_platt(identity, 0.4), 0.4)
        calibrated = bt.fit_platt([0.1, 0.2, 0.7, 0.8, 0.9, 0.85], [0, 0, 1, 1, 1, 1])
        self.assertFalse(calibrated["identity"])
        self.assertGreater(bt.apply_platt(calibrated, 0.8), bt.apply_platt(calibrated, 0.2))
        linear = bt.fit_linear([0.01, 0.02, 0.03, 0.04, 0.05], [0.02, 0.04, 0.06, 0.08, 0.10])
        self.assertAlmostEqual(linear["b"], 2.0)
        self.assertAlmostEqual(bt.apply_linear(linear, 0.03), 0.06)
        self.assertTrue(bt.fit_linear([0.1] * 4, [0.2] * 4)["identity"])

        diffs = [-0.02, -0.01, -0.03, -0.015, -0.025, -0.02]
        ci_a = bt.block_bootstrap_ci(diffs, block=3, samples=200, seed=42)
        ci_b = bt.block_bootstrap_ci(diffs, block=3, samples=200, seed=42)
        self.assertEqual(ci_a, ci_b)
        self.assertLess(ci_a["ci_high"], 0.0)
        mixed = [-0.1, 0.1, -0.05, 0.08, 0.01, -0.02, 0.03]
        ci_mixed = bt.block_bootstrap_ci(mixed, block=2, samples=200, seed=42)
        self.assertLessEqual(ci_mixed["ci_low"], 0.0)
        self.assertGreaterEqual(ci_mixed["ci_high"], 0.0)
        self.assertIsNone(bt.block_bootstrap_ci([0.1], block=2, samples=10, seed=1))

        better = {"ci_low": -0.2, "ci_high": -0.05}
        self.assertEqual(bt.promotion_decision(0.2, 0.3, better, 0.9, 0.9, stable=True), "promover")
        self.assertEqual(bt.promotion_decision(0.2, 0.3, better, 0.8, 0.9, stable=True), "nao_promover")
        self.assertEqual(bt.promotion_decision(0.2, 0.3, better, 0.9, 0.9, stable=False), "inconclusivo")
        inconclusive = {"ci_low": -0.1, "ci_high": 0.1}
        self.assertEqual(bt.promotion_decision(0.2, 0.3, inconclusive, 0.9, 0.9), "inconclusivo")
        worse = {"ci_low": 0.05, "ci_high": 0.2}
        self.assertEqual(bt.promotion_decision(0.4, 0.3, worse, 0.9, 0.9), "nao_promover")


class RealDataAndReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.has_data = os.path.isdir(bt.DATA_DIR) and os.path.exists(bt.PRICES_DEFAULT)

    def test_dashboard_audit_only_scores_masked_ivs_with_reference(self):
        from unittest.mock import patch
        sessions = bt.discover_sessions(bt.DATA_DIR, cutoff="2026-12-17")
        dates = ("2026-12-16", "2026-12-17")
        subset = {day: sessions[day] for day in dates}
        with patch.object(bt, "discover_sessions", return_value=subset):
            audit = bt.audit_dashboard_surface()
        # O layout de volume em 17/12 não fornece respostas para pontuar.
        self.assertEqual(audit["sessions"], 1)
        self.assertGreater(audit["recovered"], 0)
        self.assertLessEqual(audit["recovered"], audit["reference"])
        self.assertGreaterEqual(audit["mae_pp"], 0)

    def test_real_16_12_reproduces_17_12_pattern_on_complete_day(self):
        if not self.has_data:
            self.skipTest("dados locais ausentes")
        sessions = bt.discover_sessions(bt.DATA_DIR, cutoff="2026-12-17")
        if "2026-12-16" not in sessions:
            self.skipTest("CSV de 16/12 ausente")
        result = bt.run_reconstruction_backtest(
            patterns=("pattern_17_12",),
            methods=("prior", "combined"),
            max_sessions=2,
        )
        data = result["patterns"]["pattern_17_12"]
        self.assertGreaterEqual(data["sessions"], 1)
        self.assertGreater(data["masked_legs"], 0)
        combined = data["methods"]["combined"]
        self.assertIsNotNone(combined["legs"]["iv_coverage"])
        self.assertGreater(combined["legs"]["iv_coverage"], 0.0)
        self.assertIsNotNone(combined["exposure"]["gex"]["mean_error_norm"])
        self.assertGreater(combined["flip"]["sessions"], 0)
        native = result["dataset"]["native_17_12"]
        # O leitor unificado atual já lê os cinco vencimentos de 17/12.
        if native is not None:
            self.assertEqual(native["expiries_parsed"], 5)
            self.assertEqual(native["monthlies_with_greeks"], 2)

    def test_report_preserves_preregistration_prefix(self):
        if not self.has_data:
            self.skipTest("dados locais ausentes")
        recon = bt.run_reconstruction_backtest(
            patterns=("pattern_17_12",), methods=("combined",), max_sessions=2, evaluate_flip=False
        )
        results = {
            "version": bt.BACKTEST_VERSION,
            "seed": bt.SEED,
            "cutoff": "2026-12-17",
            "reconstruction": recon,
            "walkforward": {},
        }
        text = bt.render_report(results)
        self.assertIn("Pré-registro", text)
        self.assertIn("pattern_17_12", text)
        self.assertIn("Reprodução", text)
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.md")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("# Pr\u00e9-registro imut\u00e1vel\n\n" + bt.RESULT_MARKER + "\n")
            bt.write_report(path, results)
            with open(path, encoding="utf-8") as stream:
                content = stream.read()
            self.assertTrue(content.startswith("# Pr\u00e9-registro imut\u00e1vel\n\n" + bt.RESULT_MARKER))
            self.assertIn("Resultados da reconstrução", content)
            bt.write_report(path, results)
            self.assertEqual(content.count("Pr\u00e9-registro imut\u00e1vel"), 1)


if __name__ == "__main__":
    unittest.main()
