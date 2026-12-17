import copy
import datetime as dt
import importlib.util
import math
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import bova11_forecast_models as models  # noqa: E402

EXPECTED_KEYS = {
    "date",
    "target_date",
    "spot",
    "model",
    "version",
    "signal",
    "p_up",
    "lower",
    "upper",
    "reason",
    "gex",
    "actual_close",
    "actual_return",
    "hit",
    "in_range",
    "origin",
}
MODEL_ORDER = ["Referência", "Logística", "Random Forest", "XGBoost"]


def make_rows(n=66, returns=None, *, start=dt.date(2026, 1, 2), spot0=160.0):
    """Fixtures sintéticas com datas consecutivas e alvo no dia seguinte."""
    rows = []
    spot = float(spot0)
    day = start
    for i in range(n):
        target = day + dt.timedelta(days=1)
        if returns is not None:
            ret = returns[i]
        elif i == n - 1:
            ret = None
        else:
            ret = 0.0025 * math.sin(i * 0.7) + 0.0008 * (1 if i % 3 else -1)
        rows.append(
            {
                "date": day.isoformat(),
                "target_date": target.isoformat(),
                "spot": spot,
                "gex": (-1.0 if i % 2 else 1.0) * (2.0e7 + 1.0e5 * i),
                "dex": (-1.0 if i % 4 < 2 else 1.0) * (3.0e9 + 1.0e6 * i),
                "vex": 1.8e9 * (1.0 + 0.1 * math.sin(i * 0.4)),
                "tex": -2.5e7 * (1.0 + 0.1 * math.cos(i * 0.3)),
                "oi_total": 2.05e8 * (1.0 + 0.01 * math.sin(i * 0.2)),
                "pcr_oi": 0.99 + 0.05 * math.sin(i / 5.0),
                "ret_1d": 0.004 * math.sin(i * 0.5) if i else 0.0,
                "rv_5d": 0.007 + 0.001 * math.cos(i / 7.0),
                "next_ret": ret,
            }
        )
        if ret is not None:
            spot = spot * (1.0 + ret)
        day = target
    return rows


def index_output(rows):
    return {(row["date"], row["model"]): row for row in rows}


class ContractTests(unittest.TestCase):
    def test_empty_and_input_immutability_and_schema(self):
        self.assertEqual(models.walk_forward([]), [])

        rows = make_rows(66)
        original = copy.deepcopy(rows)
        output = models.walk_forward(rows)

        self.assertEqual(rows, original)
        self.assertEqual(len(output), len(rows) * len(MODEL_ORDER))
        for row in output:
            self.assertEqual(set(row), EXPECTED_KEYS)
            self.assertEqual(row["origin"], "replay")
            self.assertIn(row["signal"], ("alta", "queda", "abstenção"))
            self.assertTrue(row["version"])
            self.assertTrue(row["reason"])

        # Ordem: data crescente e, dentro da data, ordem canônica dos modelos.
        dates = [row["date"] for row in output]
        self.assertEqual(dates, sorted(dates))
        for i in range(0, len(output), len(MODEL_ORDER)):
            block = output[i:i + len(MODEL_ORDER)]
            self.assertEqual({row["date"] for row in block}, {block[0]["date"]})
            self.assertEqual([row["model"] for row in block], MODEL_ORDER)

    def test_minimum_history_abstains_before_60_closed_outcomes(self):
        rows = make_rows(61)
        output = models.walk_forward(rows)
        indexed = index_output(output)

        first_active_date = rows[60]["date"]
        for i, row in enumerate(rows):
            for model in MODEL_ORDER:
                item = indexed[(row["date"], model)]
                if row["date"] < first_active_date:
                    self.assertEqual(item["signal"], "abstenção")
                    self.assertIsNone(item["p_up"])
                    self.assertIsNone(item["lower"])
                    self.assertIsNone(item["upper"])
                    self.assertIn("insuficiente", item["reason"])
                else:
                    self.assertNotEqual(item["signal"], "abstenção")
                    self.assertIsNotNone(item["p_up"])

    def test_reference_frequency_threshold_and_expanding_update(self):
        returns = [0.02] * 30 + [-0.01] * 30
        returns += [0.02, -0.01, None]
        rows = make_rows(63, returns=returns, spot0=100.0)
        output = models.walk_forward(rows)
        indexed = index_output(output)

        # Em row 60, histórico = 30 altas e 30 quedas -> p=0.50 e regra >0,5 => queda.
        day60 = rows[60]["date"]
        ref60 = indexed[(day60, "Referência")]
        self.assertEqual(ref60["p_up"], 0.5)
        self.assertEqual(ref60["signal"], "queda")
        self.assertIs(ref60["hit"], False)
        self.assertAlmostEqual(ref60["actual_return"], 0.02)
        self.assertAlmostEqual(ref60["actual_close"], rows[60]["spot"] * 1.02)
        q80 = 0.02  # 30 retornos 0,02 e 30 retornos 0,01 -> quantil 80 = 0,02
        self.assertAlmostEqual(ref60["lower"], rows[60]["spot"] * (1 - q80))
        self.assertAlmostEqual(ref60["upper"], rows[60]["spot"] * (1 + q80))
        self.assertIs(ref60["in_range"], True)  # limite superior inclusivo

        # Em row 61, o resultado de row 60 entra no treino expansivo: 31/61 > 0,5.
        day61 = rows[61]["date"]
        ref61 = indexed[(day61, "Referência")]
        self.assertAlmostEqual(ref61["p_up"], 31 / 61)
        self.assertEqual(ref61["signal"], "alta")
        self.assertIs(ref61["hit"], False)  # previu alta, retorno -0,01
        self.assertIsNotNone(ref61["lower"])
        self.assertIsNotNone(ref61["upper"])

        # Última linha sem next_ret permanece pendente.
        day62 = rows[62]["date"]
        for model in MODEL_ORDER:
            item = indexed[(day62, model)]
            self.assertIsNone(item["actual_close"])
            self.assertIsNone(item["actual_return"])
            self.assertIsNone(item["hit"])
            self.assertIsNone(item["in_range"])
            self.assertIsNotNone(item["lower"])
            self.assertIsNotNone(item["upper"])

    def test_tie_hits_none_and_settled_range_and_direction(self):
        returns = [-0.01] * 61 + [0.01, 0.0, None]
        rows = make_rows(64, returns=returns, spot0=100.0)
        output = models.walk_forward(rows)
        indexed = index_output(output)

        day60 = rows[60]["date"]
        ref60 = indexed[(day60, "Referência")]
        self.assertEqual(ref60["signal"], "queda")  # 0 altas em 60
        self.assertEqual(ref60["p_up"], 0.0)
        self.assertIs(ref60["hit"], True)  # -1%
        self.assertAlmostEqual(ref60["actual_return"], -0.01)
        self.assertIs(ref60["in_range"], True)
        self.assertAlmostEqual(
            ref60["lower"], rows[60]["spot"] * 0.99, places=8
        )
        self.assertAlmostEqual(
            ref60["upper"], rows[60]["spot"] * 1.01, places=8
        )

        day61 = rows[61]["date"]
        ref61 = indexed[(day61, "Referência")]
        self.assertEqual(ref61["signal"], "queda")
        self.assertIs(ref61["hit"], False)  # subiu 1%
        self.assertIs(ref61["in_range"], True)  # limite superior inclusivo

        day62 = rows[62]["date"]
        ref62 = indexed[(day62, "Referência")]
        self.assertEqual(ref62["signal"], "queda")
        self.assertEqual(ref62["actual_return"], 0.0)
        self.assertIsNone(ref62["hit"])  # empate separado, sem acerto/erro
        self.assertIs(ref62["in_range"], True)

    def test_missing_features_and_invalid_spot(self):
        rows = make_rows(62)
        rows[60]["pcr_oi"] = None
        output = models.walk_forward(rows)
        indexed = index_output(output)
        day60 = rows[60]["date"]

        # Referência não depende das variáveis correntes.
        self.assertNotEqual(indexed[(day60, "Referência")]["signal"], "abstenção")
        for model in ("Logística", "Random Forest", "XGBoost"):
            item = indexed[(day60, model)]
            self.assertEqual(item["signal"], "abstenção")
            self.assertIsNone(item["p_up"])
            self.assertIn("variáveis", item["reason"])
        self.assertIsNotNone(indexed[(day60, "Referência")]["lower"])
        self.assertIsNotNone(indexed[(day60, "Referência")]["upper"])

        # Spot ausente/inválido abstém todos e não inventa faixa.
        rows2 = make_rows(62)
        rows2[60]["spot"] = None
        out2 = models.walk_forward(rows2)
        idx2 = index_output(out2)
        for model in MODEL_ORDER:
            item = idx2[(rows2[60]["date"], model)]
            self.assertEqual(item["signal"], "abstenção")
            self.assertIsNone(item["p_up"])
            self.assertIsNone(item["lower"])
            self.assertIsNone(item["upper"])
            self.assertIsNone(item["actual_close"])
            self.assertIn("spot", item["reason"])

    def test_training_rows_with_missing_features_are_dropped(self):
        rows = make_rows(62)
        rows[10]["pcr_oi"] = None
        output = models.walk_forward(rows)
        indexed = index_output(output)
        day60 = rows[60]["date"]
        # 60 resultados encerrados na Referência, mas só 59 com variáveis completas.
        self.assertNotEqual(indexed[(day60, "Referência")]["signal"], "abstenção")
        for model in ("Logística", "Random Forest", "XGBoost"):
            item = indexed[(day60, model)]
            self.assertEqual(item["signal"], "abstenção")
            self.assertIn("59", item["reason"])

    def test_no_lookahead_future_rows_or_unclosed_targets(self):
        rows = make_rows(66)
        base = index_output(models.walk_forward(rows))
        cutoff = rows[61]["date"]

        mutated = copy.deepcopy(rows)
        for i in range(62, len(mutated)):
            mutated[i]["next_ret"] = 0.99 if i % 2 else -0.99
            mutated[i]["gex"] *= 100
            mutated[i]["spot"] *= 5
        alt = index_output(models.walk_forward(mutated))
        for i in range(0, 62):
            date = rows[i]["date"]
            for model in MODEL_ORDER:
                a = base[(date, model)]
                b = alt[(date, model)]
                for key in ("signal", "p_up", "lower", "upper", "reason"):
                    self.assertEqual(a[key], b[key], (date, model, key))

        # Linha anterior cujo alvo ainda não fechou até D não entra no treino.
        rows2 = make_rows(66)
        rows2[60]["target_date"] = rows2[62]["date"]
        rows2[60]["next_ret"] = 0.50
        out_a = index_output(models.walk_forward(rows2))
        rows3 = copy.deepcopy(rows2)
        rows3[60]["next_ret"] = -0.50
        out_b = index_output(models.walk_forward(rows3))
        target_day = rows2[61]["date"]
        for model in MODEL_ORDER:
            self.assertEqual(out_a[(target_day, model)]["p_up"],
                             out_b[(target_day, model)]["p_up"])
            self.assertEqual(out_a[(target_day, model)]["lower"],
                             out_b[(target_day, model)]["lower"])

    def test_unsorted_input_produces_same_predictions(self):
        rows = make_rows(64)
        reversed_rows = list(reversed(rows))
        out1 = index_output(models.walk_forward(rows))
        out2 = index_output(models.walk_forward(reversed_rows))
        self.assertEqual(out1, out2)

    def test_invalid_date_raises(self):
        rows = make_rows(1)
        rows[0]["date"] = "02/01/2026"
        with self.assertRaises(ValueError):
            models.walk_forward(rows)


class FallbackTests(unittest.TestCase):
    def test_without_optional_packages_reference_and_logistic_still_work(self):
        rows = make_rows(64)
        with patch.object(models, "_load_sklearn", return_value=None), \
                patch.object(models, "_load_xgboost", return_value=None):
            output = models.walk_forward(rows)
        indexed = index_output(output)
        day60 = rows[60]["date"]
        ref = indexed[(day60, "Referência")]
        logit = indexed[(day60, "Logística")]
        self.assertNotEqual(ref["signal"], "abstenção")
        self.assertNotEqual(logit["signal"], "abstenção")
        self.assertTrue(0.0 <= logit["p_up"] <= 1.0)
        self.assertEqual(logit["model"], "Logística")
        for model in ("Random Forest", "XGBoost"):
            item = indexed[(day60, model)]
            self.assertEqual(item["signal"], "abstenção")
            self.assertIsNone(item["p_up"])
            self.assertIn("indisponível", item["reason"])

    def test_backend_failure_abstains_instead_of_crashing(self):
        rows = make_rows(62)
        with patch.object(models, "_load_sklearn", return_value=None), \
                patch.object(models, "_load_xgboost", return_value=None):
            # Força erro inesperado no ajuste para validar abstenção defensiva.
            with patch.object(models, "_fit_logistic_fallback", side_effect=RuntimeError("boom")):
                output = models.walk_forward(rows)
        indexed = index_output(output)
        logit = indexed[(rows[60]["date"], "Logística")]
        self.assertEqual(logit["signal"], "abstenção")
        self.assertIsNone(logit["p_up"])
        self.assertIn("falha", logit["reason"])

    @unittest.skipUnless(
        importlib.util.find_spec("sklearn") is not None
        and importlib.util.find_spec("xgboost") is not None,
        "scikit-learn/xgboost ausentes",
    )
    def test_installed_optional_backends_run_walk_forward(self):
        rows = make_rows(62)
        output = models.walk_forward(rows)
        indexed = index_output(output)
        day60 = rows[60]["date"]
        for model in MODEL_ORDER:
            item = indexed[(day60, model)]
            self.assertNotEqual(item["signal"], "abstenção")
            self.assertTrue(0.0 <= item["p_up"] <= 1.0)

    @unittest.skipUnless(
        importlib.util.find_spec("sklearn") is not None,
        "scikit-learn ausente",
    )
    def test_fallback_logistic_matches_sklearn_approximately(self):
        rows = make_rows(64)
        day60 = rows[60]["date"]
        with patch.object(models, "_load_xgboost", return_value=None):
            full = index_output(models.walk_forward(rows))
            with patch.object(models, "_load_sklearn", return_value=None):
                fallback = index_output(models.walk_forward(rows))
        p_sk = full[(day60, "Logística")]["p_up"]
        p_fb = fallback[(day60, "Logística")]["p_up"]
        self.assertAlmostEqual(p_sk, p_fb, places=4)


class MetricsTests(unittest.TestCase):
    def test_brier_accuracy_coverage_and_range(self):
        rows = [
            {"model": "Referência", "signal": "alta", "p_up": 0.8,
             "actual_return": 0.02, "hit": True, "in_range": True,
             "lower": 95.0, "upper": 105.0, "spot": 100.0},
            {"model": "Referência", "signal": "alta", "p_up": 0.6,
             "actual_return": -0.02, "hit": False, "in_range": True,
             "lower": 95.0, "upper": 105.0, "spot": 100.0},
            {"model": "Referência", "signal": "queda", "p_up": 0.3,
             "actual_return": -0.01, "hit": True, "in_range": True,
             "lower": 95.0, "upper": 105.0, "spot": 100.0},
            {"model": "Referência", "signal": "queda", "p_up": 0.4,
             "actual_return": 0.07, "hit": False, "in_range": False,
             "lower": 95.0, "upper": 105.0, "spot": 100.0},
            {"model": "Referência", "signal": "abstenção", "p_up": None,
             "actual_return": 0.01, "hit": None, "in_range": True,
             "lower": 95.0, "upper": 105.0, "spot": 100.0},
            {"model": "Referência", "signal": "alta", "p_up": 0.7,
             "actual_return": None, "hit": None, "in_range": None,
             "lower": 95.0, "upper": 105.0, "spot": 100.0},
        ]
        metrics = models.compute_metrics(rows)["Referência"]
        self.assertEqual(metrics["n_total"], 6)
        self.assertEqual(metrics["n_settled"], 5)
        self.assertEqual(metrics["n_pending"], 1)
        self.assertEqual(metrics["n_active_settled"], 4)
        self.assertEqual(metrics["n_abstention_settled"], 1)
        self.assertAlmostEqual(metrics["coverage"], 4 / 5)
        self.assertEqual(metrics["evaluated"], 4)
        self.assertEqual(metrics["correct"], 2)
        self.assertAlmostEqual(metrics["accuracy"], 0.5)
        expected_brier = (0.04 + 0.36 + 0.09 + 0.36) / 4
        self.assertAlmostEqual(metrics["brier"], expected_brier)
        self.assertEqual(metrics["by_signal"]["alta"]["correct"], 1)
        self.assertEqual(metrics["by_signal"]["alta"]["n"], 2)
        self.assertEqual(metrics["by_signal"]["queda"]["correct"], 1)
        self.assertEqual(metrics["by_signal"]["queda"]["n"], 2)
        self.assertEqual(metrics["range"]["n"], 5)
        self.assertEqual(metrics["range"]["covered"], 4)
        self.assertAlmostEqual(metrics["range"]["coverage"], 4 / 5)
        self.assertAlmostEqual(metrics["range"]["mean_width_fraction"], 0.1)

        # sem promoção automática: nenhum campo de vencedor/modelo promovido
        forbidden = {"winner", "promoted", "selected", "champion"}
        self.assertFalse(forbidden.intersection(metrics))

    def test_metrics_from_walk_forward_reference(self):
        rows = make_rows(
            64, returns=[-0.01] * 60 + [-0.01, -0.01, 0.01, None], spot0=100.0
        )
        output = models.walk_forward(rows)
        metrics = models.compute_metrics(output)
        self.assertEqual(list(metrics), MODEL_ORDER)
        ref = metrics["Referência"]
        self.assertEqual(ref["n_settled"], 63)
        self.assertEqual(ref["n_active_settled"], 3)
        self.assertAlmostEqual(ref["accuracy"], 2 / 3)
        self.assertIsNotNone(ref["brier"])
        self.assertIsNotNone(ref["range"]["coverage"])

    def test_summarize_alias(self):
        rows = make_rows(62)
        with patch.object(models, "_load_sklearn", return_value=None), \
                patch.object(models, "_load_xgboost", return_value=None):
            output = models.walk_forward(rows)
        self.assertEqual(models.summarize(output), models.compute_metrics(output))


if __name__ == "__main__":
    unittest.main()
