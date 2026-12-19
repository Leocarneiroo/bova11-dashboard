import datetime as dt
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_exposures as exposures
from bova11_shared import b3_holidays, count_business_days, is_b3_business_day, resolve_time_context


def side_record(**overrides):
    record = {
        "date": "2026-12-17",
        "expiry": "18 dez Mensal",
        "exp_date": "2026-12-18",
        "ticker": "BOVAL100",
        "side": "call",
        "strike": 100.0,
        "oi": 10.0,
        "bid": 1.0,
        "ask": 1.1,
        "iv": 0.20,
        "greeks": {
            "delta": 0.5, "gamma": 0.02, "theta": -0.1,
            "vega": 20.0, "vanna": -0.2, "charm": 0.01,
        },
        "source_by_field": {
            "oi": "B3_CSV", "delta": "B3_CSV", "gamma": "B3_CSV",
            "theta": "B3_CSV", "vega": "B3_CSV",
        },
        "caveats": [],
    }
    record.update(overrides)
    return record


class ExposureUnitsContractTests(unittest.TestCase):
    def test_specs_separate_vanna_and_vega_and_preserve_legacy_v1(self):
        metadata = exposures.exposure_metadata()
        units = metadata["units"]
        self.assertIn("vanna_per_pp", units)
        self.assertIn("vega_brl_per_pp", units)
        self.assertEqual(units["vanna_per_pp"]["unit_key"], "shares_per_pp")
        self.assertEqual(units["vega_brl_per_pp"]["unit_key"], "brl_per_pp")
        self.assertIn("0,01", units["vanna_per_pp"]["formula"])
        self.assertIn("0,01", units["vega_brl_per_pp"]["formula"])
        self.assertNotEqual(units["vanna_per_pp"]["unit"], units["vega_brl_per_pp"]["unit"])
        # Legado preservado com versão e nome explícito.
        self.assertEqual(metadata["legacy_version"], "legacy_v1")
        legacy = metadata["legacy_units"]
        for key in ("gex", "dex_retail", "dex_fm", "vex", "vega", "tex", "cex"):
            self.assertIn(key, legacy)
            self.assertEqual(legacy[key]["version"], "legacy_v1")
            self.assertTrue(legacy[key]["legacy"])
        self.assertIn("Vanna", legacy["vex"]["label"])
        self.assertIn("Vega", legacy["vex"]["label"])
        # 16 combinações antigas ficam identificadas como legado.
        self.assertEqual(len(metadata["legacy_4d_combinations"]), 16)
        self.assertTrue(all(
            item["version"] == "legacy_v1" and item["status"] == "legacy_until_recalibration"
            for item in metadata["legacy_4d_combinations"]
        ))
        # O corte de Vega não é transferido para Vanna.
        self.assertEqual(metadata["legacy_thresholds"]["vex_high"], 5.0)
        self.assertNotIn("vanna_high", metadata["legacy_thresholds"])
        self.assertIn("não é transferido para Vanna", metadata["legacy_thresholds"]["note"])

    def test_canonical_formula_and_inverted_quantity(self):
        record = side_record()
        result = exposures.side_exposure_contributions(record, spot=100.0)
        self.assertAlmostEqual(result["gex_brl_per_pct"]["value"], 20.0)
        self.assertAlmostEqual(result["dex_shares"]["value"], 5.0)
        self.assertAlmostEqual(result["dex_brl"]["value"], 500.0)
        self.assertAlmostEqual(result["vega_brl_per_pp"]["value"], 2.0)
        self.assertAlmostEqual(result["vanna_per_pp"]["value"], -0.02)
        self.assertAlmostEqual(result["tex_brl_per_day"]["value"], -1.0)
        self.assertAlmostEqual(result["cex_shares_per_day"]["value"], 0.1)
        self.assertEqual(result["gex_brl_per_pct"]["version"], exposures.EXPOSURE_VERSION)
        self.assertEqual(result["gex_brl_per_pct"]["scenario"], "base")
        self.assertIn("R$", result["gex_brl_per_pct"]["unit"])

        # Inverter Q inverte todos os sinais.
        inverted = exposures.side_exposure_contributions(record, spot=100.0, weight=-1.0)
        for metric in exposures.EXPOSURE_SPECS:
            self.assertAlmostEqual(
                inverted[metric]["value"], -result[metric]["value"], msg=metric
            )

        # Put com Delta já negativo não é invertida novamente pelo lado.
        put = side_record(
            ticker="BOVAX100", side="put",
            greeks={"delta": -0.5, "gamma": 0.02, "theta": -0.1,
                    "vega": 20.0, "vanna": -0.2, "charm": 0.01},
        )
        put_result = exposures.side_exposure_contributions(put, spot=100.0)
        self.assertAlmostEqual(put_result["dex_shares"]["value"], -5.0)
        self.assertAlmostEqual(put_result["dex_brl"]["value"], -500.0)
        # OI zero é observado e vale zero, não ausência.
        zero = side_record(oi=0.0, greeks={})
        zero_result = exposures.side_exposure_contributions(zero, spot=100.0)
        for metric in exposures.EXPOSURE_SPECS:
            self.assertEqual(zero_result[metric]["value"], 0.0)

    def test_side_record_has_provenance_and_decimal_iv(self):
        rows = [{
            "strike": 100.0, "call_ticker": "BOVAL100", "put_ticker": "BOVAX100",
            "call_oi": 100.0, "put_oi": 50.0,
            "call_bid": 1.0, "call_ask": 1.1,
            "put_bid": 1.2, "put_ask": 1.3,
            "call_iv": 20.0, "put_iv": 22.0,
            "call_delta": 0.5, "call_gamma": 0.0,
            "call_theta": -0.1, "call_vega": 3.0,
            "put_delta": -0.5, "put_gamma": 0.0,
            "put_theta": -0.1, "put_vega": 3.0,
            "call_price_origin": "B3_CSV", "put_price_origin": "B3_CSV",
            "call_iv_source": "B3_CSV", "put_iv_source": "B3_CSV",
        }]
        records = exposures.normalize_side_records(
            [{"label": "18 dez Mensal", "exp_date": "2026-12-18", "records": rows}],
            session_date="2026-12-17", spot=100.0, rate=0.0,
            exercise_style="european",
        )
        self.assertEqual(len(records), 2)
        call = next(r for r in records if r["side"] == "call")
        for field in ("date", "expiry", "ticker", "strike", "oi", "bid", "ask",
                      "iv", "greeks", "source_by_field", "caveats"):
            self.assertIn(field, call)
        self.assertEqual(call["date"], "2026-12-17")
        self.assertEqual(call["iv"], 0.20)
        self.assertEqual(call["iv_percent"], 20.0)
        # Grega observada zero é preservada, não recalculada.
        self.assertEqual(call["gamma"], 0.0)
        self.assertEqual(call["source_by_field"]["gamma"], "B3_CSV")
        self.assertIsNone(call["timestamp"])
        # Vanna/Charm calculados por BSM têm fonte explícita.
        self.assertEqual(call["source_by_field"]["vanna"], "BSM")
        self.assertIsNotNone(call["greeks"]["vanna"])

    def test_metric_result_has_coverage_partial_scenario_version_and_missing(self):
        complete = exposures.aggregate_exposure([side_record(), side_record()], "gex", spot=100.0)
        self.assertAlmostEqual(complete["value"], 40.0)
        self.assertEqual(complete["version"], exposures.EXPOSURE_VERSION)
        self.assertEqual(complete["scenario"], "base")
        self.assertEqual(complete["coverage_by_oi"], 1.0)
        self.assertEqual(complete["coverage_by_count"], 1.0)
        self.assertEqual(complete["missing_count"], 0)
        self.assertIn("unit", complete)
        self.assertIn("partial", complete)

        # OI desconhecido: valor completo indisponível, sem percentual global enganoso.
        unknown = side_record(oi=None)
        partial = side_record(oi=10.0)
        result = exposures.aggregate_exposure([partial, unknown], "gex", spot=100.0)
        self.assertIsNone(result["value"])
        self.assertAlmostEqual(result["partial"], 20.0)
        self.assertIsNone(result["coverage_by_oi"])
        self.assertAlmostEqual(result["coverage_by_count"], 0.5)
        self.assertEqual(result["unknown_oi_count"], 1)
        self.assertEqual(result["missing_count"], 1)
        self.assertEqual(result["known_oi"], 10.0)
        self.assertIn("cobertura_por_oi_indisponivel_com_oi_desconhecido", result["caveats"])

        # Grega ausente em OI positivo reduz cobertura e é contada.
        missing_greek = side_record(greeks={"delta": 0.5})
        miss = exposures.aggregate_exposure([missing_greek], "gex", spot=100.0)
        self.assertIsNone(miss["value"])
        self.assertEqual(miss["missing_count"], 1)
        self.assertEqual(miss["coverage_by_oi"], 0.0)

    def test_combined_view_chooses_single_origin_per_field(self):
        observed = side_record(
            greeks={"delta": 0.5, "gamma": 0.02, "theta": -0.1,
                    "vega": 20.0, "vanna": None, "charm": None},
            origin="observed",
        )
        imputed = side_record(
            greeks={"delta": 0.6, "gamma": 0.03, "theta": -0.2,
                    "vega": 25.0, "vanna": -0.2, "charm": 0.01},
            origin="imputed", iv=None,
        )
        combined = exposures.combine_views([
            {"origin": "imputed", "records": [imputed]},
            {"origin": "observed", "records": [observed]},
        ])
        self.assertEqual(len(combined), 1)
        rec = combined[0]
        # Campo observado vence e não há média entre origens.
        self.assertEqual(rec["delta"], 0.5)
        self.assertEqual(rec["field_origins"]["delta"], "observed")
        # Campo ausente no observado vem de uma única origem imputada.
        self.assertEqual(rec["vanna"], -0.2)
        self.assertEqual(rec["field_origins"]["vanna"], "imputed")
        self.assertEqual(rec["origin_by_field"]["iv"], "observed")
        self.assertIn("observed", rec["combined_from"])
        self.assertIn("imputed", rec["combined_from"])

    def test_aggregation_blocks_unverified_units_and_converts_confirmed_scales(self):
        rows = [side_record()]
        for metric in ("vega_brl_per_pp", "tex_brl_per_day"):
            self.assertIsNone(exposures.aggregate_exposure(rows, metric, 100)["partial"])
        units = exposures.validate_series_conventions(rows, supplier_expectations={
            "vega_scale": "per_percentage_point", "theta_basis": "per_year"})
        self.assertAlmostEqual(exposures.aggregate_exposure(
            rows, "vega_brl_per_pp", 100, validation=units)["value"], 200)
        self.assertAlmostEqual(exposures.aggregate_exposure(
            rows, "tex_brl_per_day", 100, validation=units)["value"], -1 / 365)

    def test_supplier_conventions_inconclusive_blocks_incompatible_sum(self):
        record = side_record(
            strike=100.0, side="call", oi=100.0, iv=20.0, T=30 / 365.0,
            greeks={"delta": 0.5, "gamma": 0.02, "theta": -1.0, "vega": 20.0},
            exercise_style="unknown",
        )
        validation = exposures.validate_series_conventions(
            [record], spot=100.0, rate=0.0, q=0.0
        )
        self.assertEqual(validation["oi_unit"]["status"], "confirmed_contracts")
        self.assertTrue(validation["oi_unit"]["summable"])
        self.assertEqual(validation["vega_scale"]["status"], "inconclusive")
        self.assertEqual(validation["vega_scale"]["original_unit"], "supplier_raw")
        self.assertFalse(validation["vega_scale"]["summable"])
        self.assertFalse(exposures.can_sum_metric(validation, "vega_brl_per_pp"))
        self.assertEqual(validation["theta_basis"]["status"], "inconclusive")
        self.assertFalse(exposures.can_sum_metric(validation, "tex_brl_per_day"))
        self.assertEqual(validation["exercise_style"]["status"], "unknown")
        self.assertIn("escala_vega_inconclusiva_soma_bloqueada", validation["warnings"])

        confirmed = exposures.validate_series_conventions(
            [record], spot=100.0,
            supplier_expectations={
                "vega_scale": "per_unit_vol",
                "theta_basis": "per_calendar_day",
                "exercise_style": "european",
                "multiplier": 1.0,
                "quote_factor": 1.0,
            },
        )
        self.assertTrue(confirmed["vega_scale"]["summable"])
        self.assertTrue(confirmed["theta_basis"]["summable"])
        self.assertTrue(exposures.can_sum_metric(confirmed, "vega_brl_per_pp"))
        self.assertTrue(exposures.can_sum_metric(confirmed, "tex_brl_per_day"))

    def test_b3_calendar_pricing_context_and_real_17dez_normalization(self):
        # Calendário centralizado: feriado não é dia útil; D0 é o vencimento.
        self.assertIn(dt.date(2026, 12, 25), b3_holidays(2026))
        self.assertFalse(is_b3_business_day(dt.date(2026, 12, 25)))
        self.assertFalse(is_b3_business_day(dt.date(2026, 12, 24)))
        self.assertFalse(is_b3_business_day(dt.date(2026, 12, 31)))
        self.assertEqual(count_business_days("2026-12-24", "2026-12-28"), 1)
        ctx = resolve_time_context("2026-12-17", "2026-12-17")
        self.assertEqual(ctx["calendar_days"], 0)
        self.assertEqual(ctx["D0"], "2026-12-17")
        self.assertEqual(ctx["T"], 0.0)
        # normalize_session documentada para os 5 vencimentos de 17/12.
        data_dir = os.path.join(ROOT, "data")
        normalized = exposures.normalize_session(
            "2026-12-17", data_dir=data_dir, spot=162.69
        )
        self.assertEqual(len(normalized["expiries"]), 5)
        self.assertEqual(len(normalized["side_records_by_expiry"]), 5)
        self.assertEqual(len(normalized["side_records"]), 386)
        weekly = normalized["side_records_by_expiry"]["23 dez W4"]["records"]
        self.assertTrue(all(r["iv"] is None and r["delta"] is None for r in weekly))
        self.assertTrue(all(r["source_by_field"]["oi"] == "B3_CSV" for r in weekly))
        self.assertTrue(all("taxa_fixa_fallback" in r["pricing_context"]["warnings"]
                            for r in normalized["side_records"]))
        self.assertEqual(
            normalized["side_records"][0]["pricing_context"]["rate_source"],
            "fixed_fallback",
        )


if __name__ == "__main__":
    unittest.main()
