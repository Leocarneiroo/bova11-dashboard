import math
import os
import sys
import unittest
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_volatility_term as vt


def _quote(strike, call_iv=None, put_iv=None, call_delta=None, put_delta=None):
    rec = {"strike": float(strike)}
    if call_iv is not None:
        rec.update({
            "call_iv": call_iv,
            "call_bid": max(0.01, call_iv * 10),
            "call_ask": max(0.02, call_iv * 10 + 0.02),
        })
    if put_iv is not None:
        rec.update({
            "put_iv": put_iv,
            "put_bid": max(0.01, put_iv * 10),
            "put_ask": max(0.02, put_iv * 10 + 0.02),
        })
    if call_delta is not None:
        rec["call_delta"] = call_delta
    if put_delta is not None:
        rec["put_delta"] = put_delta
    return rec


def _flat_expiry_records(iv, forward=100.0, t=0.25, strikes=(80, 90, 100, 110, 120)):
    records = []
    for strike in strikes:
        rec = _quote(strike, call_iv=iv, put_iv=iv)
        # Deltas sintéticos monotônicos em torno do forward.
        m = math.log(strike / forward)
        d = 0.5 + (0.5 * math.erf(-m / (iv * math.sqrt(2 * t))))
        rec["call_delta"] = max(0.01, min(0.99, d))
        rec["put_delta"] = -max(0.01, min(0.99, 1 - d))
        records.append(rec)
    return records


class ForwardVolatilityTests(unittest.TestCase):
    def test_history_does_not_mix_strike_means_with_atm(self):
        import json
        from unittest.mock import mock_open, patch
        import bova11_quant_institucional as quant

        stats = {"call_iv_mean": 40, "put_iv_mean": 50}
        sessions = {"2026-12-15": {"expiries": {"18 dez Mensal": stats}},
                    "2026-12-16": {"expiries": {"18 dez Mensal": dict(stats, atm_iv_decimal=0.19)}}}
        payload = {"series": {"paired": {"all": {"sessions": sessions}}}}
        with patch("os.path.exists", return_value=True), patch(
                "builtins.open", mock_open(read_data=json.dumps(payload))):
            points = quant._history_expiry_points(date(2026, 12, 16))
        self.assertEqual(list(points), ["2026-12-16"])
        self.assertEqual(points["2026-12-16"][0]["atm_iv"], 0.19)

    def test_iv_scale_is_explicit_even_at_extremes(self):
        self.assertEqual(vt.to_decimal_iv(1.5, percent=True), 0.015)
        self.assertEqual(vt.to_decimal_iv(2.5), 2.5)

    def test_flat_curve_20_percent_produces_20_percent(self):
        value = vt.forward_volatility(0.20, 0.5, 0.20, 1.5)
        self.assertAlmostEqual(value, 0.20, places=12)
        # Aceita também entrada legada em pontos percentuais.
        self.assertAlmostEqual(vt.forward_volatility(vt.to_decimal_iv(20, percent=True), 0.5, 0.20, 1.5), 0.20, places=12)

    def test_rejects_t2_not_greater_and_negative_numerator_with_warning(self):
        warnings = []
        self.assertIsNone(vt.forward_volatility(0.20, 1.0, 0.20, 1.0, warnings=warnings))
        self.assertTrue(any("T2 <= T1" in w for w in warnings))

        warnings = []
        self.assertIsNone(vt.forward_volatility(0.50, 1.0, 0.20, 1.1, warnings=warnings))
        self.assertTrue(any("negativo" in w for w in warnings))

        warnings = []
        self.assertIsNone(vt.forward_volatility(0.20, 0.0, 0.20, 1.0, warnings=warnings))
        self.assertTrue(warnings)

    def test_forward_curve_same_log_moneyness_flat_curve(self):
        curve = [(-0.2, 0.20), (0.0, 0.20), (0.2, 0.20)]
        pair = vt.forward_volatility_curve(curve, curve, 0.25, 0.5)
        self.assertTrue(pair["available"])
        self.assertAlmostEqual(pair["forward_vol"], 0.20, places=12)
        self.assertAlmostEqual(pair["forward_vol_atm"], 0.20, places=12)
        self.assertTrue(all(abs(p["forward_vol"] - 0.20) < 1e-12 for p in pair["points"]))


class SkewDeltaTests(unittest.TestCase):
    def test_rr25_and_bf25_from_22_26_and_atm_21(self):
        metrics = vt.rr25_bf25_from_ivs(0.22, 0.26, 0.21)
        self.assertTrue(metrics["available"])
        self.assertAlmostEqual(metrics["rr25"], -0.04, places=12)
        self.assertAlmostEqual(metrics["bf25"], 0.03, places=12)
        self.assertAlmostEqual(metrics["rr25_pp"], -4.0, places=10)
        self.assertAlmostEqual(metrics["bf25_pp"], 3.0, places=10)
        # Mesma entrada em pontos percentuais.
        legacy = vt.rr25_bf25_from_ivs(*(vt.to_decimal_iv(v, percent=True) for v in (22, 26, 21)))
        self.assertAlmostEqual(legacy["rr25"], -0.04, places=12)
        self.assertAlmostEqual(legacy["bf25"], 0.03, places=12)

    def test_expiry_metrics_interpolates_delta_without_extrapolation(self):
        records = [
            _quote(90, put_iv=0.26, put_delta=-0.25),
            _quote(100, call_iv=0.21, put_iv=0.21, call_delta=0.50, put_delta=-0.50),
            _quote(110, call_iv=0.22, call_delta=0.25),
        ]
        metrics = vt.compute_expiry_metrics(
            records, forward=100.0, t_years=0.25, spot=100.0
        )
        self.assertTrue(metrics["available"], metrics)
        self.assertAlmostEqual(metrics["atm_iv"], 0.21, places=12)
        self.assertAlmostEqual(metrics["call_25_iv"], 0.22, places=12)
        self.assertAlmostEqual(metrics["put_25_iv"], 0.26, places=12)
        self.assertAlmostEqual(metrics["rr25"], -0.04, places=12)
        self.assertAlmostEqual(metrics["bf25"], 0.03, places=12)

        sparse = [
            _quote(100, call_iv=0.21, put_iv=0.21, call_delta=0.50, put_delta=-0.50),
            _quote(110, call_iv=0.22, call_delta=0.40),
        ]
        missing = vt.compute_expiry_metrics(
            sparse, forward=100.0, t_years=0.25, spot=100.0
        )
        self.assertFalse(missing["available"])
        self.assertIsNone(missing["rr25"])
        self.assertIsNone(missing["bf25"])
        self.assertIn("sem_pontos", missing["reason"])

    def test_expected_move_is_approximate_std_not_guaranteed(self):
        move = vt.expected_move(100.0, 0.20, 0.25)
        self.assertTrue(move["available"])
        self.assertAlmostEqual(move["abs"], 10.0, places=10)
        self.assertAlmostEqual(move["pct"], 0.10, places=10)
        self.assertAlmostEqual(move["pct_points"], 10.0, places=10)
        self.assertIn("não é intervalo garantido", move["note"])

    def test_session_chain_forward_volatility_and_expected_move(self):
        expiry1 = {
            "label": "10 jan W2",
            "expiry_date": "2026-01-10",
            "t_years": 0.25,
            "records": _flat_expiry_records(0.20, t=0.25),
        }
        expiry2 = {
            "label": "10 fev W2",
            "expiry_date": "2026-02-10",
            "t_years": 0.50,
            "records": _flat_expiry_records(0.20, t=0.50),
        }
        panel = vt.analyze_session_chain(
            [expiry1, expiry2], session_date="2026-01-01", spot=100.0
        )
        self.assertEqual(len(panel["expiries"]), 2)
        self.assertEqual(len(panel["forward_vols"]), 1)
        self.assertTrue(panel["forward_vols"][0]["available"])
        self.assertAlmostEqual(panel["forward_vols"][0]["forward_vol"], 0.20, places=10)
        self.assertTrue(panel["expected_move"]["available"])
        self.assertAlmostEqual(panel["expected_move"]["abs"], 10.0, places=8)


class VolatilityHistoryTests(unittest.TestCase):
    def _series(self, days=80, base=100.0, iv_base=0.20):
        start = date(2026, 1, 1)
        spots = {}
        ivs = {}
        spot = base
        for i in range(days):
            day = start + timedelta(days=i)
            spot = spot * (1.0 + 0.01 * math.sin(i / 3.0))
            spots[day] = spot
            ivs[day] = iv_base + 0.005 * math.cos(i / 4.0)
        return spots, ivs

    def test_historical_variance_premium_waits_for_maturity_and_is_separate(self):
        start = date(2026, 1, 1)
        prices = {
            start + timedelta(days=i): 100.0 * (1.0 + 0.01 * i + 0.02 * math.sin(i))
            for i in range(60)
        }
        sample = {
            "date": start,
            "expiry_date": start + timedelta(days=30),
            "implied_vol": 0.25,
        }
        pending = vt.historical_variance_premium(
            [sample], prices, ref_date=start + timedelta(days=10)
        )
        self.assertFalse(pending["available"])
        self.assertEqual(pending["pending"], 1)
        self.assertEqual(pending["reason"], "aguardando_maturacao")

        matured = vt.historical_variance_premium(
            [sample], prices, ref_date=start + timedelta(days=45)
        )
        self.assertTrue(matured["available"])
        self.assertEqual(matured["count"], 1)
        row = matured["samples"][0]
        self.assertAlmostEqual(row["variance_premium"], 0.25 ** 2 - row["realized_vol"] ** 2)
        self.assertAlmostEqual(row["vol_premium"], 0.25 - row["realized_vol"])

        current = vt.current_iv_minus_realized(
            0.25, prices, start + timedelta(days=45), window=20
        )
        self.assertTrue(current["available"])
        self.assertAlmostEqual(current["vol_diff"], 0.25 - current["realized_vol"])
        self.assertNotIn("pending", current)
        self.assertNotIn("samples", current)

    def test_correlation_windows_complete_pairs_constant_and_future_invariance(self):
        spots, ivs = self._series(days=80)
        ref = date(2026, 3, 15)
        result = vt.correlation_spot_vs_iv(spots, ivs, windows=(20, 60), ref_date=ref)
        self.assertIn(20, result["windows"])
        self.assertIn(60, result["windows"])
        self.assertTrue(result["windows"][60]["available"])
        self.assertGreaterEqual(result["windows"][60]["count"], 60)
        self.assertGreaterEqual(result["windows"][20]["count"], 20)
        self.assertGreaterEqual(result["windows"][20]["corr"], -1.0)
        self.assertLessEqual(result["windows"][20]["corr"], 1.0)

        constant = {day: 0.20 for day in spots}
        flat = vt.correlation_spot_vs_iv(spots, constant, windows=(20, 60), ref_date=ref)
        self.assertFalse(flat["windows"][20]["available"])
        self.assertEqual(flat["windows"][20]["reason"], "serie_constante")

        # Dados futuros não alteram o painel de D.
        spots_future = dict(spots)
        ivs_future = dict(ivs)
        for extra in range(1, 10):
            day = ref + timedelta(days=extra)
            spots_future[day] = 999.0 + extra
            ivs_future[day] = 0.90
        result_after = vt.correlation_spot_vs_iv(
            spots_future, ivs_future, windows=(20, 60), ref_date=ref
        )
        self.assertEqual(result, result_after)

    def test_iv_rank_365_requires_20_prior_and_ignores_future(self):
        start = date(2025, 1, 1)
        series = {
            start + timedelta(days=i): 0.20 + 0.001 * i
            for i in range(25)
        }
        ref = max(series)
        rank = vt.iv_rank_365(series, ref_date=ref)
        self.assertTrue(rank["available"])
        self.assertEqual(rank["prior_count"], 24)
        self.assertAlmostEqual(rank["value"], (rank["current"] - rank["min"]) / (rank["max"] - rank["min"]) * 100)

        short = {d: v for d, v in list(series.items())[:10]}
        insufficient = vt.iv_rank_365(short, ref_date=max(short))
        self.assertFalse(insufficient["available"])
        self.assertEqual(insufficient["reason"], "sessoes_anteriores_insuficientes")

        constant = {d: 0.20 for d in series}
        flat = vt.iv_rank_365(constant, ref_date=ref)
        self.assertFalse(flat["available"])
        self.assertEqual(flat["reason"], "serie_constante")

        future = dict(series)
        future[ref + timedelta(days=2)] = 0.90
        self.assertEqual(rank, vt.iv_rank_365(future, ref_date=ref))

    def test_build_historical_panel_for_constant_maturity(self):
        start = date(2026, 1, 1)
        spots = {}
        expiry_points = {}
        for i in range(70):
            day = start + timedelta(days=i)
            spots[day] = 100.0 + 0.2 * i + math.sin(i)
            expiry_points[day] = [
                {"t_years": 0.05, "atm_iv": 0.20},
                {"t_years": 0.15, "atm_iv": 0.20},
            ]
        ref = start + timedelta(days=69)
        panel = vt.build_historical_volatility_panel(
            expiry_points, spots, ref_date=ref, target_days=30
        )
        self.assertAlmostEqual(panel["constant_maturity_iv"], 0.20, places=10)
        self.assertTrue(panel["iv_rank"]["available"] or panel["iv_rank"]["reason"] == "serie_constante")
        self.assertFalse(panel["correlation"]["windows"][20]["available"])
        self.assertEqual(panel["correlation"]["windows"][20]["reason"], "serie_constante")

    def test_constant_maturity_does_not_extrapolate(self):
        points = [{"t_years": 0.1, "atm_iv": 0.20}, {"t_years": 0.2, "atm_iv": 0.24}]
        self.assertAlmostEqual(vt.constant_maturity_iv(points, 0.15), 0.22)
        self.assertIsNone(vt.constant_maturity_iv(points, 0.05))
        self.assertIsNone(vt.constant_maturity_iv(points, 0.30))


class PageIntegrationTests(unittest.TestCase):
    def test_skew_history_html_renders_term_panel_with_nd_when_missing(self):
        import bova11_skew_history as skew_history

        history = {
            "series": {
                skew_history.METHOD: {
                    "140-180": {
                        "sessions": {
                            "2026-12-16": {
                                "date": "2026-12-16",
                                "expiries": {
                                    "15 jan Mensal": {
                                        "call_iv_mean": 20.0,
                                        "put_iv_mean": 24.0,
                                        "skew": 4.0,
                                        "coverage": 0.5,
                                    }
                                },
                            }
                        }
                    }
                }
            }
        }
        term_panel = {
            "session_date": "2026-12-16",
            "expiries": [{
                "label": "15 jan Mensal",
                "t_years": 30 / 365,
                "forward": 162.0,
                "atm_iv": 0.20,
                "rr25_pp": -4.0,
                "bf25_pp": 3.0,
                "expected_move": {
                    "available": True,
                    "abs": 9.3,
                    "pct": 0.0575,
                    "formula": "S * IV_ATM * sqrt(T)",
                    "note": "Movimento aproximado de 1 desvio-padrão; não é intervalo garantido.",
                },
            }],
            "forward_vols": [],
            "expected_move": None,
            "historical": {
                "iv_rank": {"available": False, "reason": "sessoes_anteriores_insuficientes", "prior_count": 5},
                "correlation": {"windows": {20: {"available": False, "reason": "pares_insuficientes", "count": 3}, 60: {"available": False, "reason": "pares_insuficientes", "count": 3}}},
                "variance_premium_historical": {"available": False, "reason": "aguardando_maturacao", "pending": 2},
                "current_iv_minus_realized": {"available": False, "reason": "historico_insuficiente"},
            },
            "warnings": [],
        }
        html = skew_history.generate_html(
            history,
            [{"date": "2026-12-16"}],
            "all", None, (140, 180), method=skew_history.METHOD,
            term_panel=term_panel,
        )
        self.assertIn('id="term-structure"', html)
        self.assertIn("RR25", html)
        self.assertIn("BF25", html)
        self.assertIn("15 jan Mensal", html)
        self.assertIn("-4.00%", html)
        self.assertIn("3.00%", html)
        self.assertIn("não é intervalo garantido", html)
        self.assertIn("Prêmio histórico de variância", html)
        self.assertIn("Diferencial corrente IV", html)
        self.assertIn("sessoes_anteriores_insuficientes", html)

    def test_quant_page_renders_term_and_distribution_with_rejection_reason(self):
        import bova11_quant_institucional as quant

        rendered = quant._render_option_analysis_section({
            "ref_date": "2026-12-16",
            "term": {
                "session_date": "2026-12-16",
                "expiries": [],
                "forward_vols": [],
                "warnings": ["Sem arquivos de fechamento para a data de referência."],
                "historical": {},
            },
            "distribution": None,
            "distribution_attempts": [{"label": "15 jan Mensal", "available": False, "reason": "inviavel_dentro_das_ofertas"}],
        })
        self.assertIn("Estrutura a termo", rendered)
        self.assertIn("Distribuição neutra ao risco", rendered)
        self.assertIn("Distribuição suprimida", rendered)
        self.assertIn("inviavel_dentro_das_ofertas", rendered)

        import bova11_implied_distribution as dist
        strikes = [50 + 5 * i for i in range(21)]
        records = []
        for strike in strikes:
            price = dist.bs_call_price(100.0, strike, 0.20, 1.0)
            records.append({"strike": strike, "price": price, "option_type": "call", "exercise_style": "european"})
        result = dist.build_implied_distribution(
            records, spot=100.0, forward=100.0, t_years=1.0, flip=100.0
        )
        result["expiry_label"] = "15 jan Mensal"
        rendered_dist = quant._render_option_analysis_section({
            "ref_date": "2026-12-16",
            "term": {
                "session_date": "2026-12-16",
                "expiries": [{
                    "label": "15 jan Mensal",
                    "t_years": 30 / 365,
                    "forward": 100.0,
                    "atm_iv": 0.20,
                    "rr25_pp": -4.0,
                    "bf25_pp": 3.0,
                    "expected_move": {"available": True, "abs": 9.3, "pct": 0.0575},
                }],
                "forward_vols": [],
                "historical": {},
                "warnings": [],
            },
            "distribution": result,
            "distribution_attempts": [],
        })
        self.assertIn("Massa coberta", rendered_dist)
        self.assertIn("Percentil", rendered_dist)
        self.assertIn("P50", rendered_dist)
        self.assertIn("Medida neutra ao risco", rendered_dist)
        self.assertIn("não é frequência realizada", rendered_dist)


if __name__ == "__main__":
    unittest.main()
