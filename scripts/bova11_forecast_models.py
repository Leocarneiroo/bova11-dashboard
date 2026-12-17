#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Modelos de previsão direcional e faixa para o BOVA11.

Contrato público principal:

    walk_forward(rows: list[dict]) -> list[dict]

A entrada já deve vir filtrada pela integração, com uma linha por data de
referência (D) e os campos:

    date, target_date (ISO YYYY-MM-DD), spot, gex, dex, vex, tex, oi_total,
    pcr_oi, ret_1d, rv_5d, next_ret

``ret_1d``, ``rv_5d`` e ``next_ret`` são frações diárias (sem anualização).
``next_ret`` pode ser ``None`` para a data ainda não liquidada (normalmente a
data corrente). A função não altera as linhas de entrada.

Para cada data e para cada modelo da ordem canônica ``MODEL_SPECS`` devolve um
registro com as chaves:

    date, target_date, spot, model, version, signal, p_up, lower, upper,
    reason, gex, actual_close, actual_return, hit, in_range, origin

``signal`` é ``'alta'`` (p_up > 0,5), ``'queda'`` (p_up <= 0,5) ou
``'abstenção'``. Em abstenção ``p_up`` é ``None`` e ``reason`` explica o
motivo. ``lower``/``upper`` formam a faixa de fechamento pelo quantil 80 dos
retornos absolutos históricos já encerrados até D (sem condicionamento e sem
olhar para o futuro). ``origin`` é sempre ``'replay'``: estes registros são
reconstruções cronológicas, não emissões ao vivo.

Protocolo (auditoria de 17/12/2026):
  - treino expansivo com mínimo de 60 resultados já encerrados até D
    (``target_date <= date`` e ``date`` anterior estritamente à previsão);
  - variáveis em D: PCR de OI, GEX/(spot*OI), DEX/(spot*OI), VEX/OI,
    TEX/OI, ret_1d e rv_5d;
  - Referência: frequência histórica de altas no treino (sem pacotes);
  - Logística: padronizada com C=0,1 (scikit-learn quando disponível, com
    implementação equivalente em stdlib como fallback);
  - Random Forest: 120 árvores, profundidade 3, mínimo de 8 por folha,
    semente 42 (opcional, requer scikit-learn);
  - XGBoost: 60 árvores, profundidade 2, taxa 0,04, semente 42 (opcional);
  - nenhuma promoção automática, nenhum estado persistido entre chamadas.

O módulo não decide qual modelo vence. ``compute_metrics`` apenas resume
Brier, acerto direcional, cobertura e cobertura da faixa por modelo.
"""

from __future__ import annotations

import datetime as _dt
import math
import warnings
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "MODEL_SPECS",
    "MIN_TRAIN",
    "QUANTILE",
    "walk_forward",
    "compute_metrics",
    "summarize",
]

MIN_TRAIN = 60
QUANTILE = 0.80
SEED = 42
REFERENCE_MODEL = "Referência"
LOGISTIC_MODEL = "Logística"
RF_MODEL = "Random Forest"
XGB_MODEL = "XGBoost"

REFERENCE_VERSION = "referencia-freq-v1"
LOGISTIC_VERSION = "logistica-l2-c0.1-v1"
RF_VERSION = "rf-120-d3-leaf8-s42-v1"
XGB_VERSION = "xgb-60-d2-lr0.04-s42-v1"

MODEL_SPECS: Tuple[Tuple[str, str], ...] = (
    (REFERENCE_MODEL, REFERENCE_VERSION),
    (LOGISTIC_MODEL, LOGISTIC_VERSION),
    (RF_MODEL, RF_VERSION),
    (XGB_MODEL, XGB_VERSION),
)

_OUTPUT_KEYS = (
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
)

_ABSTENTION = "abstenção"


# ─────────────────────────────────────────────────────────────────────────────
# Helpers numéricos e de entrada
# ─────────────────────────────────────────────────────────────────────────────

def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _positive(value: Any) -> Optional[float]:
    number = _number(value)
    if number is None or number <= 0.0:
        return None
    return number


def _iso_date(value: Any, field: str) -> str:
    if isinstance(value, _dt.datetime):
        return value.date().isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        try:
            return _dt.date.fromisoformat(text).isoformat()
        except ValueError:
            pass
    raise ValueError(f"{field} deve ser uma data ISO YYYY-MM-DD: {value!r}")


def _features(row: Dict[str, Any]) -> Optional[List[float]]:
    """Vetor de 7 variáveis conhecidas em D; None se faltar algo essencial."""
    spot = _positive(row.get("spot"))
    oi = _positive(row.get("oi_total"))
    pcr = _number(row.get("pcr_oi"))
    gex = _number(row.get("gex"))
    dex = _number(row.get("dex"))
    vex = _number(row.get("vex"))
    tex = _number(row.get("tex"))
    ret = _number(row.get("ret_1d"))
    rv = _number(row.get("rv_5d"))
    if spot is None or oi is None:
        return None
    if any(v is None for v in (pcr, gex, dex, vex, tex, ret, rv)):
        return None
    notional = spot * oi
    if notional <= 0.0 or not math.isfinite(notional):
        return None
    values = [
        pcr,
        gex / notional,
        dex / notional,
        vex / oi,
        tex / oi,
        ret,
        rv,
    ]
    if not all(math.isfinite(v) for v in values):
        return None
    return values


def _quantile(values: Sequence[float], q: float) -> float:
    """Quantil linear (mesmo método de numpy.quantile padrão)."""
    ordered = sorted(values)
    if not ordered:
        raise ValueError("quantil de sequência vazia")
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _clamp_probability(value: float) -> float:
    if not math.isfinite(value):
        return 0.5
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return float(value)


def _signal_from_probability(p_up: float) -> str:
    return "alta" if p_up > 0.5 else "queda"


# ─────────────────────────────────────────────────────────────────────────────
# Backends opcionais (importação tardia para permitir fallback sem pacotes)
# ─────────────────────────────────────────────────────────────────────────────

def _load_sklearn() -> Optional[Dict[str, Any]]:
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
    except Exception:
        return None
    return {
        "RandomForestClassifier": RandomForestClassifier,
        "LogisticRegression": LogisticRegression,
        "make_pipeline": make_pipeline,
        "StandardScaler": StandardScaler,
    }


def _load_xgboost() -> Optional[Any]:
    try:
        from xgboost import XGBClassifier
    except Exception:
        return None
    return XGBClassifier


# ─────────────────────────────────────────────────────────────────────────────
# Regressão logística L2 em stdlib (fallback sem scikit-learn)
# ─────────────────────────────────────────────────────────────────────────────

def _sigmoid(z: float) -> float:
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _solve_linear(matrix: List[List[float]], vector: List[float]) -> List[float]:
    """Eliminação de Gauss com pivoteamento parcial para sistemas pequenos."""
    n = len(vector)
    a = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            a[pivot][col] = 1e-12
        if pivot != col:
            a[col], a[pivot] = a[pivot], a[col]
        pivot_value = a[col][col]
        for row in range(col + 1, n):
            factor = a[row][col] / pivot_value
            if factor == 0.0:
                continue
            for k in range(col, n + 1):
                a[row][k] -= factor * a[col][k]
    solution = [0.0] * n
    for row in range(n - 1, -1, -1):
        total = a[row][n] - sum(a[row][k] * solution[k] for k in range(row + 1, n))
        solution[row] = total / a[row][row]
    return solution


def _fit_logistic_fallback(
    x_train: Sequence[Sequence[float]],
    y_train: Sequence[int],
    x_current: Sequence[float],
    c_value: float = 0.1,
    max_iter: int = 60,
) -> float:
    """Regressão logística padronizada com penalidade L2 equivalente a C=0,1.

    Minimiza soma do log-loss + (1/(2C)) ||w||², sem penalizar o intercepto,
    com as mesmas variáveis padronizadas (média e desvio populacionais) usadas
    no pipeline scikit-learn. Retorna a probabilidade de alta.
    """
    n = len(x_train)
    p = len(x_train[0])
    means = [sum(row[j] for row in x_train) / n for j in range(p)]
    scales = []
    for j in range(p):
        variance = sum((row[j] - means[j]) ** 2 for row in x_train) / n
        scale = math.sqrt(variance)
        scales.append(scale if scale > 1e-12 else 1.0)

    z_rows = [
        [(row[j] - means[j]) / scales[j] for j in range(p)]
        for row in x_train
    ]
    design = [[1.0] + z for z in z_rows]
    y = [float(v) for v in y_train]

    mean_y = sum(y) / n
    if mean_y <= 0.0 or mean_y >= 1.0:
        mean_y = min(max(mean_y, 1e-6), 1.0 - 1e-6)
    weights = [math.log(mean_y / (1.0 - mean_y))] + [0.0] * p
    penalty = 1.0 / c_value
    dim = p + 1

    for _ in range(max_iter):
        grad = [0.0] * dim
        hess = [[0.0] * dim for _ in range(dim)]
        for x_row, target in zip(design, y):
            z = sum(weights[k] * x_row[k] for k in range(dim))
            pred = _sigmoid(z)
            diff = pred - target
            weight = max(pred * (1.0 - pred), 1e-12)
            for i in range(dim):
                xi = x_row[i]
                grad[i] += diff * xi
                hrow = hess[i]
                for j in range(dim):
                    hrow[j] += weight * xi * x_row[j]
        # Penalização apenas nos coeficientes das variáveis (índice >= 1).
        for i in range(1, dim):
            grad[i] += penalty * weights[i]
            hess[i][i] += penalty
        hess[0][0] += 1e-9
        for i in range(dim):
            hess[i][i] += 1e-9
        step = _solve_linear(hess, grad)
        weights = [weights[i] - step[i] for i in range(dim)]
        if max(abs(s) for s in step) < 1e-8:
            break

    z_current = [(x_current[j] - means[j]) / scales[j] for j in range(p)]
    linear = weights[0] + sum(weights[j + 1] * z_current[j] for j in range(p))
    return _clamp_probability(_sigmoid(linear))


# ─────────────────────────────────────────────────────────────────────────────
# Ajuste dos modelos candidatos
# ─────────────────────────────────────────────────────────────────────────────

def _fit_predict_logistic(
    x_train: Sequence[Sequence[float]],
    y_train: Sequence[int],
    x_current: Sequence[float],
    sklearn_backend: Optional[Dict[str, Any]],
) -> Tuple[Optional[float], Optional[str]]:
    if len(set(y_train)) < 2:
        return (1.0 if y_train[0] == 1 else 0.0), None
    if sklearn_backend is not None:
        try:
            model = sklearn_backend["make_pipeline"](
                sklearn_backend["StandardScaler"](),
                sklearn_backend["LogisticRegression"](
                    C=0.1, max_iter=2000, solver="lbfgs", random_state=SEED
                ),
            )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                model.fit(x_train, y_train)
                prob = float(model.predict_proba([x_current])[0][1])
            return _clamp_probability(prob), None
        except Exception:
            # Falha inesperada do backend: cai para a implementação stdlib.
            pass
    try:
        return _fit_logistic_fallback(x_train, y_train, x_current), None
    except Exception:
        return None, "falha no ajuste da regressão logística"


def _fit_predict_rf(
    x_train: Sequence[Sequence[float]],
    y_train: Sequence[int],
    x_current: Sequence[float],
    sklearn_backend: Optional[Dict[str, Any]],
) -> Tuple[Optional[float], Optional[str]]:
    if sklearn_backend is None:
        return None, "scikit-learn indisponível para Random Forest"
    if len(set(y_train)) < 2:
        return (1.0 if y_train[0] == 1 else 0.0), None
    try:
        model = sklearn_backend["RandomForestClassifier"](
            n_estimators=120,
            max_depth=3,
            min_samples_leaf=8,
            random_state=SEED,
            n_jobs=1,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model.fit(x_train, y_train)
            prob = float(model.predict_proba([x_current])[0][1])
        return _clamp_probability(prob), None
    except Exception:
        return None, "falha no ajuste do Random Forest"


def _fit_predict_xgb(
    x_train: Sequence[Sequence[float]],
    y_train: Sequence[int],
    x_current: Sequence[float],
    xgb_backend: Optional[Any],
) -> Tuple[Optional[float], Optional[str]]:
    if xgb_backend is None:
        return None, "xgboost indisponível para XGBoost"
    if len(set(y_train)) < 2:
        return (1.0 if y_train[0] == 1 else 0.0), None
    try:
        model = xgb_backend(
            n_estimators=60,
            max_depth=2,
            learning_rate=0.04,
            random_state=SEED,
            n_jobs=1,
            verbosity=0,
            eval_metric="logloss",
            objective="binary:logistic",
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model.fit(x_train, y_train)
            prob = float(model.predict_proba([x_current])[0][1])
        return _clamp_probability(prob), None
    except Exception:
        return None, "falha no ajuste do XGBoost"


# ─────────────────────────────────────────────────────────────────────────────
# Núcleo walk-forward
# ─────────────────────────────────────────────────────────────────────────────

def _settlement(
    spot: float,
    next_ret: Optional[float],
    signal: str,
    lower: Optional[float],
    upper: Optional[float],
) -> Tuple[Optional[float], Optional[float], Optional[bool], Optional[bool]]:
    if next_ret is None:
        return None, None, None, None
    actual_return = float(next_ret)
    actual_close = spot * (1.0 + actual_return)
    if signal == _ABSTENTION or actual_return == 0.0:
        hit = None
    elif signal == "alta":
        hit = actual_return > 0.0
    else:
        hit = actual_return < 0.0
    if lower is None or upper is None:
        in_range = None
    else:
        in_range = bool(lower <= actual_close <= upper)
    return actual_close, actual_return, hit, in_range


def walk_forward(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Executa a validação cronológica expansiva e retorna os registros.

    Ver o docstring do módulo para o contrato completo de entrada e saída.
    A saída é ordenada por ``date`` e, dentro de cada data, pela ordem canônica
    dos modelos em ``MODEL_SPECS``. Não há uso de dados futuros: a previsão de
    uma linha em D só treina com linhas de datas estritamente anteriores cujos
    alvos já estavam encerrados até D.
    """
    if rows is None:
        return []
    if not isinstance(rows, list):
        rows = list(rows)

    records: List[Dict[str, Any]] = []
    for index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            raise ValueError(f"linha {index} deve ser um dicionário")
        day = _iso_date(raw.get("date"), "date")
        target = _iso_date(raw.get("target_date"), "target_date")
        spot = _positive(raw.get("spot"))
        rv = _number(raw.get("rv_5d"))
        ret_1d = _number(raw.get("ret_1d"))
        next_ret = _number(raw.get("next_ret"))
        records.append(
            {
                "index": index,
                "date": day,
                "target_date": target,
                "spot": spot,
                "gex": _number(raw.get("gex")),
                "features": _features(raw),
                "ret_1d": ret_1d,
                "rv_5d": rv,
                "next_ret": next_ret,
            }
        )

    ordered = sorted(records, key=lambda item: (item["date"], item["target_date"], item["index"]))
    sklearn_backend = _load_sklearn()
    xgb_backend = _load_xgboost()
    output: List[Dict[str, Any]] = []

    for position, current in enumerate(ordered):
        day = current["date"]
        # Histórico elegível: sessões anteriores a D cujo alvo já fechou até D.
        history = [
            item
            for item in ordered
            if item["date"] < day
            and item["target_date"] <= day
            and item["next_ret"] is not None
        ]
        # Garantia extra contra lookahead caso a entrada venha fora de ordem.
        history = [item for item in history if item["index"] != current["index"]]

        history_returns = [item["next_ret"] for item in history]
        n_history = len(history_returns)
        spot = current["spot"]
        base_ok = spot is not None
        enough = base_ok and n_history >= MIN_TRAIN

        lower = upper = None
        if enough:
            q80 = _quantile([abs(value) for value in history_returns], QUANTILE)
            lower = spot * (1.0 - q80)
            upper = spot * (1.0 + q80)

        features_current = current["features"]
        if base_ok and not enough:
            insufficient_reason = (
                f"histórico insuficiente: {n_history} resultados encerrados "
                f"(mínimo {MIN_TRAIN})"
            )
        else:
            insufficient_reason = "dados insuficientes para previsão"

        predictions: Dict[str, Tuple[Optional[float], Optional[str]]] = {}

        # 1. Referência: frequência histórica de altas no treino expansivo.
        if not base_ok:
            predictions[REFERENCE_MODEL] = (None, "spot inválido ou ausente")
        elif not enough:
            predictions[REFERENCE_MODEL] = (None, insufficient_reason)
        else:
            up_count = sum(1 for value in history_returns if value > 0.0)
            predictions[REFERENCE_MODEL] = (up_count / n_history, None)

        # Treino supervisionado usa apenas linhas com todas as variáveis.
        feat_history = [item for item in history if item["features"] is not None]
        x_train = [item["features"] for item in feat_history]
        y_train = [1 if item["next_ret"] > 0.0 else 0 for item in feat_history]
        ml_enough = base_ok and len(y_train) >= MIN_TRAIN

        if not base_ok:
            ml_reason = "spot inválido ou ausente"
        elif features_current is None:
            ml_reason = "variáveis da linha ausentes ou inválidas"
        elif not ml_enough:
            ml_reason = (
                f"histórico com variáveis insuficiente: {len(y_train)} "
                f"resultados (mínimo {MIN_TRAIN})"
            )
        else:
            ml_reason = None

        if ml_reason is not None:
            predictions[LOGISTIC_MODEL] = (None, ml_reason)
            predictions[RF_MODEL] = (None, ml_reason)
            predictions[XGB_MODEL] = (None, ml_reason)
        else:
            predictions[LOGISTIC_MODEL] = _fit_predict_logistic(
                x_train, y_train, features_current, sklearn_backend
            )
            predictions[RF_MODEL] = _fit_predict_rf(
                x_train, y_train, features_current, sklearn_backend
            )
            predictions[XGB_MODEL] = _fit_predict_xgb(
                x_train, y_train, features_current, xgb_backend
            )

        for model, version in MODEL_SPECS:
            p_raw, failure_reason = predictions[model]
            if p_raw is None:
                signal = _ABSTENTION
                p_up: Optional[float] = None
                reason = failure_reason or "sinal indisponível"
            else:
                p_up = _clamp_probability(float(p_raw))
                signal = _signal_from_probability(p_up)
                if model == REFERENCE_MODEL:
                    reason = (
                        f"frequência histórica de alta em {n_history} resultados "
                        f"encerrados ({p_up:.4f})"
                    )
                else:
                    side = "acima de 0,5" if p_up > 0.5 else "igual ou abaixo de 0,5"
                    reason = f"probabilidade {side} em treino expansivo (n={len(y_train)})"

            actual_close, actual_return, hit, in_range = _settlement(
                spot if spot is not None else 0.0,
                current["next_ret"],
                signal,
                lower,
                upper,
            )
            if spot is None:
                actual_close = None
                actual_return = None
                hit = None
                in_range = None

            output.append(
                {
                    "date": day,
                    "target_date": current["target_date"],
                    "spot": spot,
                    "model": model,
                    "version": version,
                    "signal": signal,
                    "p_up": p_up,
                    "lower": lower,
                    "upper": upper,
                    "reason": reason,
                    "gex": current["gex"],
                    "actual_close": actual_close,
                    "actual_return": actual_return,
                    "hit": hit,
                    "in_range": in_range,
                    "origin": "replay",
                }
            )
    return output


# ─────────────────────────────────────────────────────────────────────────────
# Métricas descritivas (sem seleção ou promoção automática)
# ─────────────────────────────────────────────────────────────────────────────

def _side_metrics(items: Sequence[Dict[str, Any]], signal: str) -> Dict[str, Any]:
    group = [row for row in items if row.get("signal") == signal]
    hits = [row for row in group if row.get("hit") is not None]
    correct = sum(1 for row in hits if row.get("hit") is True)
    return {
        "n": len(group),
        "evaluated": len(hits),
        "correct": correct,
        "accuracy": (correct / len(hits)) if hits else None,
    }


def _metrics_for(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    settled = [row for row in rows if row.get("actual_return") is not None]
    pending = [row for row in rows if row.get("actual_return") is None]
    active = [row for row in settled if row.get("signal") in ("alta", "queda")]
    abstentions = [row for row in settled if row.get("signal") == _ABSTENTION]

    evaluated_hits = [row for row in active if row.get("hit") is not None]
    correct = sum(1 for row in evaluated_hits if row.get("hit") is True)
    brier_rows = [
        row
        for row in active
        if row.get("p_up") is not None
    ]
    brier = None
    if brier_rows:
        brier = sum(
            (float(row["p_up"]) - (1.0 if float(row["actual_return"]) > 0.0 else 0.0)) ** 2
            for row in brier_rows
        ) / len(brier_rows)

    range_rows = [
        row
        for row in settled
        if row.get("in_range") is not None
        and row.get("lower") is not None
        and row.get("upper") is not None
        and row.get("spot") not in (None, 0)
    ]
    covered = sum(1 for row in range_rows if row.get("in_range") is True)
    widths = [
        (float(row["upper"]) - float(row["lower"])) / float(row["spot"])
        for row in range_rows
    ]

    return {
        "n_total": len(rows),
        "n_settled": len(settled),
        "n_pending": len(pending),
        "n_active_settled": len(active),
        "n_abstention_settled": len(abstentions),
        "coverage": (len(active) / len(settled)) if settled else None,
        "evaluated": len(evaluated_hits),
        "correct": correct,
        "accuracy": (correct / len(evaluated_hits)) if evaluated_hits else None,
        "brier": brier,
        "by_signal": {
            "alta": _side_metrics(settled, "alta"),
            "queda": _side_metrics(settled, "queda"),
        },
        "range": {
            "n": len(range_rows),
            "covered": covered,
            "coverage": (covered / len(range_rows)) if range_rows else None,
            "mean_width_fraction": (
                sum(widths) / len(widths) if widths else None
            ),
        },
    }


def compute_metrics(rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Resume Brier, acerto, cobertura e faixa por modelo.

    Apenas descreve o resultado; não escolhe vencedor nem promove modelo.
    Modelos sem linhas na entrada são omitidos.
    """
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        model = row.get("model")
        if model is None:
            continue
        grouped.setdefault(str(model), []).append(row)
    canonical = [name for name, _ in MODEL_SPECS]
    ordered_names = [name for name in canonical if name in grouped]
    ordered_names.extend(name for name in grouped if name not in canonical)
    return {name: _metrics_for(grouped[name]) for name in ordered_names}


def summarize(rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Alias de :func:`compute_metrics` para relatórios."""
    return compute_metrics(rows)
