import csv
import math
import os
import sys
import unittest
from datetime import date, timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_quant_institucional as quant
import bova11_volatility_term as vt

REF = date(2026, 12, 17)
PRICES_PATH = os.path.join(ROOT, "history", "prices", "bova11_2026-12-17.csv")


def load_reference_spots():
    spots = {}
    with open(PRICES_PATH, encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            day = date.fromisoformat(row["date"])
            if day <= REF:
                spots[day] = float(row["close"])
    return spots


class HistoricalReconstructionTests(unittest.TestCase):
    def test_reconstruction_uses_historical_spot_and_rejects_lookahead(self):
        ref = date(2026, 12, 17)
        spots = {
            date(2025, 12, 17): 120.0,       # fora da janela de 365 dias
            date(2026, 12, 16): 161.05,
            date(2026, 12, 17): 162.69,
            date(2026, 12, 18): 999.99,     # futuro: não pode ser lido
        }
        loaded_dates = []
        analyzed_spots = {}

        def fake_loader(data_dir, day):
            loaded_dates.append(day)
            return [{"label": "sintetico"}]

        def fake_analyzer(expiries, *, session_date, spot, r=0.0, q=0.0):
            analyzed_spots[session_date] = spot
            if session_date == "2026-12-17":
                return {"expiries": [
                    {"t_years": 29 / 365, "atm_iv": 0.189},
                    {"t_years": 22 / 365, "atm_iv": 0.0},     # zero inválido
                    {"t_years": 6 / 365, "atm_iv": None},     # ausente
                ]}
            return {"expiries": [{"t_years": 29 / 365, "atm_iv": 0.25}]}

        result = vt.reconstruct_historical_expiry_points(
            "data",
            spots,
            ref_date=ref,
            lookback_days=365,
            session_loader=fake_loader,
            chain_analyzer=fake_analyzer,
        )
        self.assertEqual(
            sorted(result["points_by_date"]),
            ["2026-12-16", "2026-12-17"],
        )
        self.assertNotIn(date(2026, 12, 18), loaded_dates)
        self.assertNotIn(date(2025, 12, 17), loaded_dates)
        self.assertEqual(loaded_dates, [date(2026, 12, 16), date(2026, 12, 17)])
        self.assertEqual(analyzed_spots["2026-12-16"], 161.05)
        self.assertEqual(analyzed_spots["2026-12-17"], 162.69)
        self.assertFalse(result["lookahead_used"])
        self.assertFalse(result["imputed_iv_used"])
        # Zero e ausente não viram pontos/IVs.
        self.assertEqual(result["points_by_date"]["2026-12-17"], [
            {"t_years": 29 / 365, "atm_iv": 0.189},
        ])
        self.assertEqual(result["sessions_with_atm_iv"], 2)

    def test_fallback_to_shorter_maturity_recomputes_entire_series(self):
        ref = date(2026, 12, 17)
        points_by_date = {}
        for offset in range(4, 0, -1):
            day = ref - timedelta(days=offset)
            points_by_date[day.isoformat()] = [
                {"t_years": 29 / 365, "atm_iv": 0.25},
                {"t_years": 60 / 365, "atm_iv": 0.35},
            ]
        # Em D não há 30d (nem prazo >=30): cadeia termina em 29d.
        points_by_date[ref.isoformat()] = [
            {"t_years": 22 / 365, "atm_iv": 0.30},
            {"t_years": 29 / 365, "atm_iv": 0.20},
        ]
        spots = {d: 100.0 for d in [ref - timedelta(days=i) for i in range(5)]}
        panel = vt.build_historical_volatility_panel(
            points_by_date, spots, ref_date=ref, target_days=30, windows=(20, 60)
        )
        self.assertEqual(panel["requested_target_days"], 30)
        self.assertEqual(panel["effective_target_days"], 29)
        self.assertTrue(panel["maturity"]["fallback_used"])
        self.assertEqual(panel["maturity"]["reason"], "prazo_alvo_nao_disponivel_em_D")
        self.assertIn("29d", panel["constant_maturity_label"])
        self.assertIn("30d", panel["constant_maturity_label"])
        self.assertAlmostEqual(panel["constant_maturity_iv"], 0.20, places=12)
        # Toda a série foi recalculada em 29d: datas antigas usam a expiração
        # exata de 29d (0,25), e não uma interpolação em 30d.
        for offset in range(4, 0, -1):
            iso = (ref - timedelta(days=offset)).isoformat()
            self.assertAlmostEqual(panel["iv_series"][iso], 0.25, places=12)
        self.assertEqual(panel["iv_origin"], "observed_session_chain_atm_iv")
        self.assertFalse(panel["imputed_iv_used"])
        self.assertFalse(panel["lookahead_used"])

    def test_missing_iv_at_ref_never_uses_last_old_value_as_current(self):
        ref = date(2026, 12, 17)
        start = ref - timedelta(days=30)
        spots = {}
        points_by_date = {}
        for i in range(30):
            day = start + timedelta(days=i)
            spots[day] = 100.0 + 0.1 * i
            if day < ref:
                points_by_date[day.isoformat()] = [
                    {"t_years": 30 / 365, "atm_iv": 0.20 + 0.001 * i},
                ]
        # Em D existe sessão, mas apenas IV zero/ausente.
        spots[ref] = 103.0
        points_by_date[ref.isoformat()] = [
            {"t_years": 30 / 365, "atm_iv": 0.0},
            {"t_years": 10 / 365, "atm_iv": None},
        ]
        panel = vt.build_historical_volatility_panel(
            points_by_date, spots, ref_date=ref, target_days=30
        )
        self.assertIsNone(panel["constant_maturity_iv"])
        self.assertFalse(panel["current_available"])
        self.assertEqual(panel["current_reason"], "sem_iv_constante_em_D")
        self.assertNotIn(ref.isoformat(), panel["iv_series"])
        self.assertFalse(panel["iv_rank"]["available"])
        self.assertEqual(panel["iv_rank"]["reason"], "sem_iv_na_data_de_referencia")
        self.assertIsNone(panel["iv_rank"]["current"])
        self.assertFalse(panel["current_iv_minus_realized"]["available"])
        self.assertEqual(panel["current_iv_minus_realized"]["reason"], "iv_indisponivel")

    def test_iv_rank_requires_current_value_on_reference_date(self):
        ref = date(2026, 12, 17)
        series = {
            date(2026, 11, 1) + timedelta(days=i): 0.20 + 0.002 * i
            for i in range(30)
        }
        last = max(series)
        missing_at_ref = vt.iv_rank_365(series, ref_date=ref)
        self.assertFalse(missing_at_ref["available"])
        self.assertEqual(missing_at_ref["reason"], "sem_iv_na_data_de_referencia")
        self.assertIsNone(missing_at_ref["current"])
        at_last = vt.iv_rank_365(series, ref_date=last)
        self.assertTrue(at_last["available"])
        self.assertEqual(at_last["current_date"], last.isoformat())


class HistoricalReference17DecTests(unittest.TestCase):
    def test_reference_29d_reconstruction_matches_reported_numbers(self):
        spots = load_reference_spots()
        reconstruction = vt.reconstruct_historical_expiry_points(
            os.path.join(ROOT, "data"),
            spots,
            ref_date=REF,
            lookback_days=365,
        )
        self.assertFalse(reconstruction["lookahead_used"])
        self.assertFalse(reconstruction["imputed_iv_used"])
        self.assertGreaterEqual(reconstruction["sessions_with_atm_iv"], 141)
        panel = vt.build_historical_volatility_panel(
            reconstruction["points_by_date"],
            spots,
            ref_date=REF,
            target_days=30,
            windows=(20, 60),
        )
        self.assertTrue(panel["maturity"]["fallback_used"])
        self.assertEqual(panel["effective_target_days"], 29)
        self.assertIn("29d", panel["constant_maturity_label"])
        self.assertAlmostEqual(panel["constant_maturity_iv"], 0.1890632271, places=6)
        rank = panel["iv_rank"]
        self.assertTrue(rank["available"])
        self.assertEqual(rank["current_date"], REF.isoformat())
        self.assertEqual(rank["prior_count"], 139)
        self.assertAlmostEqual(rank["value"], 17.7926962232, places=4)
        self.assertEqual(len(panel["iv_series"]), 140)
        self.assertNotIn("2025-12-17", panel["iv_series"])
        current = panel["current_iv_minus_realized"]
        self.assertTrue(current["available"])
        self.assertAlmostEqual(current["iv"], 0.1890632271, places=6)
        self.assertAlmostEqual(current["vol_diff_pp"], -8.8112704063, places=4)
        self.assertAlmostEqual(current["iv"], panel["constant_maturity_iv"], places=12)
        correlation = panel["correlation"]
        self.assertTrue(correlation["windows"][20]["available"])
        self.assertTrue(correlation["windows"][60]["available"])
        self.assertGreaterEqual(correlation["windows"][20]["count"], 20)
        self.assertGreaterEqual(correlation["windows"][60]["count"], 60)
        premium = panel["variance_premium_historical"]
        self.assertTrue(premium["available"])
        self.assertGreater(premium["count"], 0)
        self.assertGreater(premium["pending"], 0)
        self.assertNotEqual(premium["mean_variance_premium"], current["variance_diff"])

    def test_quant_reference_exposes_attempts_filters_and_model_alternatives(self):
        result = quant.build_option_analysis(
            "2026-12-17",
            spot=162.69,
            data_dir=os.path.join(ROOT, "data"),
        )
        hist = result["term"]["historical"]
        self.assertEqual(hist["effective_target_days"], 29)
        self.assertAlmostEqual(hist["constant_maturity_iv"], 0.1890632271, places=6)
        self.assertAlmostEqual(hist["iv_rank"]["value"], 17.7926962232, places=4)
        self.assertAlmostEqual(
            hist["current_iv_minus_realized"]["vol_diff_pp"],
            -8.8112704063,
            places=4,
        )
        self.assertEqual(hist["reconstruction"]["source"], "csv_option_sessions")
        self.assertFalse(hist["reconstruction"]["lookahead_used"])
        self.assertFalse(hist["reconstruction"]["imputed_iv_used"])

        # BL observado é preservado apenas para calls europeias confirmadas.
        # CSVs da B3 não trazem estilo explícito: todas as tentativas explicam
        # a rejeição em vez de inventar estilo.
        self.assertIsNone(result["distribution"])
        attempts = result["distribution_attempts"]
        self.assertEqual(len(attempts), len(result["term"]["expiries"]))
        self.assertEqual(len(attempts), 5)
        for attempt in attempts:
            self.assertFalse(attempt["available"])
            selection = attempt["selection"]
            self.assertGreater(selection["rejected"].get("estilo_nao_europeu", 0), 0)
            self.assertEqual(selection["selected"], 0)
            self.assertTrue(selection.get("filter_rules"))
            self.assertIn("europeu", " ".join(selection["filter_rules"]))
            self.assertIn("lognormal", attempt["model_alternatives"])
            self.assertIn("iv_surface", attempt["model_alternatives"])

        models = {item["label"]: item for item in result["model_alternatives"]}
        self.assertEqual(len(models), 5)
        jan = models["15 jan Mensal"]
        self.assertAlmostEqual(jan["atm_iv"], 0.1890632271, places=6)
        lognormal = jan["lognormal"]
        self.assertTrue(lognormal["available"])
        self.assertEqual(lognormal["origin"], "model")
        self.assertTrue(lognormal["model_based"])
        self.assertIn("não representa", lognormal["note"])
        surface = jan["iv_surface"]
        self.assertTrue(surface["available"])
        self.assertEqual(surface["origin"], "model")
        self.assertTrue(surface["model_based"])
        self.assertEqual(surface["method"], "iv_surface_arbitrage_free")
        self.assertTrue(all(surface["arbitrage_free_checks"].values()))
        self.assertIn("style_not_inferred", surface["inputs_origin"])
        self.assertNotIn("exercise_style", surface)
        # Maturidades sem IV ATM/cobertura ficam N/D com motivo explícito.
        self.assertFalse(models["23 dez W4"]["lognormal"]["available"])
        self.assertEqual(models["23 dez W4"]["lognormal"]["reason"], "iv_atm_indisponivel")
        self.assertFalse(models["23 dez W4"]["iv_surface"]["available"])
        self.assertEqual(
            models["23 dez W4"]["iv_surface"]["reason"],
            "pontos_iv_confiaveis_insuficientes",
        )

        html = quant._render_option_analysis_section(result)
        self.assertIn("29d", html)
        self.assertIn("30d", html)
        self.assertIn("Tentativas por vencimento e filtros", html)
        self.assertIn("Distribuição suprimida", html)
        self.assertIn("estilo_nao_europeu", html)
        self.assertIn("Alternativas modeladas (estimado, não observado)", html)
        self.assertIn("Origem: Modelo (estimado)", html)
        self.assertIn("não representa frequência/probabilidade real", html)
        for label in ("18 dez Mensal", "23 dez W4", "30 dez W5", "8 jan W1", "15 jan Mensal"):
            self.assertIn(label, html)


if __name__ == "__main__":
    unittest.main()
