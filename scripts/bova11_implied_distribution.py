#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Distribuição neutra ao risco via Breeden–Litzenberger.

Seleciona calls europeias comparáveis por vencimento com preços confiáveis,
ajusta uma curva de preços decrescente e convexa dentro das ofertas e extrai
massas por strike com inclinações em passos desiguais e desconto consistente.

Regras explícitas:
  - não preenche strikes ausentes com modelo; cadeia esparsa ou incompatível
    é rejeitada com motivo;
  - não renormaliza uma faixa truncada: massa coberta e limites de cauda são
    reportados separadamente;
  - percentis, assimetria e excedência só são liberados quando identificáveis
    dentro da faixa coberta;
  - a medida é neutra ao risco, nunca frequência realizada.

Uso típico:
    result = build_implied_distribution(
        records, spot=161.05, forward=160.9, t_years=2 / 365,
        rate=0.0, flip=160.0,
    )
"""

from __future__ import annotations

import math
from datetime import date, datetime
from statistics import NormalDist
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from bova11_shared import norm_cdf

DEFAULT_MAX_REL_SPREAD = 1.0
DEFAULT_MIN_STRIKES = 4
DEFAULT_MAX_TAIL_FOR_MOMENTS = 0.02
PERCENTILE_LEVELS = (5, 10, 25, 50, 75, 90, 95)


def _finite(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_date(value) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def bs_call_price(spot, strike, sigma, t, r=0.0, q=0.0) -> Optional[float]:
    """Preço europeu de call (Black-Scholes-Merton), útil para testes sintéticos."""
    s = _finite(spot)
    k = _finite(strike)
    vol = _finite(sigma)
    ttl = _finite(t)
    if s is None or k is None or vol is None or ttl is None:
        return None
    if s <= 0 or k <= 0 or vol <= 0 or ttl <= 0:
        return None
    root_t = math.sqrt(ttl)
    d1 = (math.log(s / k) + ((r - q) + 0.5 * vol * vol) * ttl) / (vol * root_t)
    d2 = d1 - vol * root_t
    return s * math.exp(-q * ttl) * norm_cdf(d1) - k * math.exp(-r * ttl) * norm_cdf(d2)


def _style_is_european(record: Mapping) -> bool:
    for key in ("exercise_style", "option_style", "style"):
        value = record.get(key)
        if value is None or str(value).strip() == "":
            continue
        text = str(value).strip().lower()
        if text in ("european", "europeia", "europeu", "euro", "e"):
            return True
        return False
    return False


def _record_is_call(record: Mapping) -> bool:
    for key in ("option_type", "side", "type", "right"):
        value = record.get(key)
        if value is None:
            continue
        text = str(value).strip().lower()
        if text in ("call", "c", "compra"):
            return True
        if text in ("put", "p", "venda"):
            return False
    # Linhas pareadas da B3 têm call_bid/call_ask; ausência de campos de put
    # também indica registro de call.
    return True


def _expiry_matches(record: Mapping, expiry) -> bool:
    if expiry is None:
        return True
    wanted = str(expiry).strip().lower()
    wanted_iso = _as_date(expiry)
    for key in ("expiry", "expiry_date", "exp_date", "expiry_label", "vencimento"):
        value = record.get(key)
        if value is None or str(value).strip() == "":
            continue
        if str(value).strip().lower() == wanted:
            return True
        parsed = _as_date(value)
        if wanted_iso and parsed and parsed == wanted_iso:
            return True
        return False
    return True


def select_european_calls(
    records,
    *,
    expiry=None,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
) -> Dict[str, Any]:
    """Seleciona calls europeias com preço confiável e strike positivo.

    Aceita linhas pareadas da B3 (``call_bid``/``call_ask``) ou registros
    genéricos de call (``bid``/``ask`` ou ``price``/``mid``). Devolve as calls
    selecionadas e um contador de rejeições por motivo.
    """
    selected: List[Dict[str, Any]] = []
    rejected: Dict[str, int] = {}

    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1

    for record in records or []:
        if not isinstance(record, Mapping):
            reject("registro_invalido")
            continue
        if not _record_is_call(record):
            reject("nao_e_call")
            continue
        if not _style_is_european(record):
            reject("estilo_nao_europeu")
            continue
        if not _expiry_matches(record, expiry):
            reject("vencimento_diferente")
            continue
        strike = _finite(record.get("strike"))
        if strike is None or strike <= 0:
            reject("strike_invalido")
            continue

        if "call_bid" in record or "call_ask" in record:
            bid_raw = record.get("call_bid")
            ask_raw = record.get("call_ask")
        else:
            bid_raw = record.get("bid")
            ask_raw = record.get("ask")

        price_only = None
        if bid_raw is not None or ask_raw is not None:
            bid = _finite(bid_raw)
            ask = _finite(ask_raw)
            if bid is None or ask is None:
                reject("cotacao_incompleta")
                continue
            if bid <= 0 or ask <= 0:
                reject("cotacao_nao_positiva")
                continue
            if ask < bid:
                reject("cotacao_cruzada")
                continue
            mid = (bid + ask) / 2.0
            if mid <= 0:
                reject("cotacao_invalida")
                continue
            if (ask - bid) / mid > max_rel_spread + 1e-12:
                reject("spread_largo")
                continue
            lower, upper = bid, ask
        else:
            for key in ("price", "mid", "midpoint", "last"):
                candidate = _finite(record.get(key))
                if candidate is not None:
                    price_only = candidate
                    break
            if price_only is None or price_only <= 0:
                reject("preco_ausente")
                continue
            mid = price_only
            lower = upper = price_only

        call_iv = record.get("call_iv", record.get("iv"))
        selected.append({
            "strike": strike,
            "price": mid,
            "bid": lower,
            "ask": upper,
            "iv": _finite(call_iv),
            "ticker": record.get("call_ticker") or record.get("ticker"),
        })

    selected.sort(key=lambda row: row["strike"])
    return {
        "calls": selected,
        "rejected": rejected,
        "rejected_count": sum(rejected.values()),
        "filter_rules": [
            "somente calls (puts e linhas sem lado de call são rejeitadas)",
            "estilo de exercício explicitamente europeu; estilo ausente ou desconhecido é rejeitado",
            "vencimento compatível quando informado",
            "strike finito e positivo",
            "bid/ask finitos, positivos, não cruzados e spread relativo <= limite",
            "preço/mid positivo; sem preenchimento de strikes ausentes",
        ],
    }


def _pava_decreasing(values: Sequence[float]) -> List[float]:
    blocks: List[List[float]] = []
    for value in values:
        blocks.append([value, 1.0])
        while len(blocks) >= 2:
            prev_mean = blocks[-2][0] / blocks[-2][1]
            last_mean = blocks[-1][0] / blocks[-1][1]
            if prev_mean >= last_mean - 1e-15:
                break
            s2, c2 = blocks.pop()
            s1, c1 = blocks.pop()
            blocks.append([s1 + s2, c1 + c2])
    out: List[float] = []
    for total, count in blocks:
        out.extend([total / count] * int(round(count)))
    return out


def fit_convex_decreasing(
    strikes: Sequence[float],
    mids: Sequence[float],
    lower: Optional[Sequence[float]] = None,
    upper: Optional[Sequence[float]] = None,
    *,
    max_iterations: int = 6000,
    min_slope: Optional[float] = None,
) -> Dict[str, Any]:
    """Ajusta preços decrescentes e convexos dentro das ofertas [lower, upper].

    Usa projeções alternadas sobre o box das ofertas, o cone monotônico
    (PAVA decrescente) e as restrições de convexidade em passos desiguais.
    Se a interseção for vazia (cadeia incompatível), devolve motivo.
    """
    n = len(strikes)
    result = {
        "available": False,
        "fitted": None,
        "reason": None,
        "max_violation": None,
    }
    if n < 3:
        result["reason"] = "strikes_insuficientes_para_convexidade"
        return result
    if any(strikes[i + 1] <= strikes[i] for i in range(n - 1)):
        result["reason"] = "strikes_nao_ordenados"
        return result
    scale = max(1.0, max(abs(v) for v in mids))
    bounds_tol = 1e-9 * scale
    y = [float(v) for v in mids]
    lb = [max(0.0, float(lower[i])) if lower is not None and lower[i] is not None else 0.0
          for i in range(n)]
    ub = [float(upper[i]) if upper is not None and upper[i] is not None else math.inf
          for i in range(n)]
    for i in range(n):
        if lb[i] > ub[i] + bounds_tol:
            result["reason"] = "limites_de_oferta_incompativeis"
            return result

    def convexity_violation(vec):
        worst = 0.0
        for i in range(1, n - 1):
            dx_total = strikes[i + 1] - strikes[i - 1]
            if dx_total <= 0:
                continue
            weight_left = (strikes[i + 1] - strikes[i]) / dx_total
            chord = weight_left * vec[i - 1] + (1.0 - weight_left) * vec[i + 1]
            worst = max(worst, vec[i] - chord)
        return worst

    def monotone_violation(vec):
        return max((vec[i + 1] - vec[i] for i in range(n - 1)), default=0.0)

    def bound_violation(vec):
        worst = 0.0
        for i in range(n):
            worst = max(worst, lb[i] - vec[i], vec[i] - ub[i])
        return worst

    def slope_violation(vec):
        if min_slope is None:
            return 0.0
        worst = 0.0
        for i in range(n - 1):
            dx = strikes[i + 1] - strikes[i]
            worst = max(worst, min_slope * dx - (vec[i + 1] - vec[i]))
        return worst

    for _iteration in range(max_iterations):
        # 1) box das ofertas
        for i in range(n):
            if y[i] < lb[i]:
                y[i] = lb[i]
            elif y[i] > ub[i]:
                y[i] = ub[i]
        # 2) monotonicidade decrescente (PAVA)
        y = _pava_decreasing(y)
        # 3) convexidade em passos desiguais (projeção sequencial em halfspaces)
        for i in range(1, n - 1):
            dx_total = strikes[i + 1] - strikes[i - 1]
            if dx_total <= 0:
                continue
            weight_left = (strikes[i + 1] - strikes[i]) / dx_total
            weight_right = 1.0 - weight_left
            chord = weight_left * y[i - 1] + weight_right * y[i + 1]
            violation = y[i] - chord
            if violation > 1e-13:
                denom = 1.0 + weight_left ** 2 + weight_right ** 2
                step = violation / denom
                y[i] -= step
                y[i - 1] += weight_left * step
                y[i + 1] += weight_right * step
        # 4) limite inferior de inclinação (call não pode cair mais que df·ΔK)
        if min_slope is not None:
            for i in range(n - 1):
                dx = strikes[i + 1] - strikes[i]
                diff = y[i + 1] - y[i]
                required = min_slope * dx
                if diff < required - 1e-13:
                    violation = required - diff
                    y[i] -= violation / 2.0
                    y[i + 1] += violation / 2.0
        worst = max(
            bound_violation(y),
            monotone_violation(y),
            convexity_violation(y),
            slope_violation(y),
        )
        if worst <= 1e-9 * scale:
            break

    worst = max(
        bound_violation(y),
        monotone_violation(y),
        convexity_violation(y),
        slope_violation(y),
    )
    result["max_violation"] = worst
    if worst > 1e-6 * scale:
        if bound_violation(y) > 1e-6 * scale:
            result["reason"] = "inviavel_dentro_das_ofertas"
        elif convexity_violation(y) > 1e-6 * scale:
            result["reason"] = "precos_nao_convexos_incompativeis"
        elif slope_violation(y) > 1e-6 * scale:
            result["reason"] = "inclinacao_incompativel_com_limite_de_call"
        else:
            result["reason"] = "precos_nao_decrescentes_incompativeis"
        return result
    result["available"] = True
    result["fitted"] = y
    return result


def _quantile_from_masses(q, strikes, masses, lower_tail, upper_tail) -> Optional[float]:
    if not strikes or not masses:
        return None
    if q < lower_tail - 1e-9:
        return None
    if q > 1.0 - upper_tail + 1e-9:
        return None
    cumulative = lower_tail
    for strike, mass in zip(strikes, masses):
        cumulative += mass
        if cumulative >= q - 1e-12:
            return strike
    if q <= 1.0 - upper_tail + 1e-9:
        return strikes[-1]
    return None


def exceedance_probability(result: Mapping, level) -> Optional[float]:
    """P(S_T > nível) na medida neutra; N/D fora da faixa coberta."""
    if not result or not result.get("available"):
        return None
    lvl = _finite(level)
    if lvl is None:
        return None
    strikes = result.get("strikes") or []
    masses = result.get("masses") or []
    if not strikes or not masses:
        return None
    if lvl < strikes[0] - 1e-9 or lvl > strikes[-1] + 1e-9:
        return None
    total = sum(m for k, m in zip(strikes, masses) if k > lvl + 1e-12)
    total += float(result.get("upper_tail") or 0.0)
    return max(0.0, min(1.0, total))


def _finalize_distribution_from_calls(
    result: Dict[str, Any],
    strikes: Sequence[float],
    fitted: Sequence[float],
    *,
    rate,
    t_years,
    flip,
    max_tail_for_moments,
) -> bool:
    """Deriva massas, caudas, percentis e momentos de preços de call ajustados."""
    df = math.exp(-float(rate or 0.0) * float(t_years))
    growth = math.exp(float(rate or 0.0) * float(t_years))
    slopes = [
        (fitted[i + 1] - fitted[i]) / (strikes[i + 1] - strikes[i])
        for i in range(len(strikes) - 1)
    ]
    slope_tol = 1e-6 * max(1.0, max(abs(v) for v in fitted))
    if any(slope > slope_tol for slope in slopes) or any(
        slope < -df - slope_tol for slope in slopes
    ):
        result["reason"] = "inclinacao_incompativel_com_limite_de_call"
        return False
    masses = []
    mass_strikes = []
    mass_tol = 1e-6 * max(1.0, max(abs(v) for v in fitted))
    for i in range(1, len(strikes) - 1):
        raw_mass = growth * (slopes[i] - slopes[i - 1])
        if raw_mass < -mass_tol:
            result["reason"] = "massa_negativa_na_distribuicao"
            return False
        masses.append(max(0.0, raw_mass))
        mass_strikes.append(strikes[i])

    covered_mass = sum(masses)
    if covered_mass <= 0:
        result["reason"] = "massa_coberta_nula"
        return False
    lower_raw = 1.0 + growth * slopes[0]
    upper_raw = -growth * slopes[-1]
    lower_tail = max(0.0, min(1.0, lower_raw))
    upper_tail = max(0.0, min(1.0, upper_raw))

    percentiles = {}
    identifiable = {}
    for level in PERCENTILE_LEVELS:
        q = level / 100.0
        value = _quantile_from_masses(q, mass_strikes, masses, lower_tail, upper_tail)
        percentiles[level] = value
        identifiable[level] = value is not None

    result.update({
        "available": True,
        "reason": None,
        "strikes": list(strikes),
        "fitted_prices": list(fitted),
        "masses": masses,
        "mass_strikes": mass_strikes,
        "slopes": slopes,
        "covered_mass": covered_mass,
        "lower_tail": lower_tail,
        "upper_tail": upper_tail,
        "lower_tail_raw": lower_raw,
        "upper_tail_raw": upper_raw,
        "accounted_total": lower_tail + covered_mass + upper_tail,
        "percentiles": percentiles,
        "percentiles_identifiable": identifiable,
    })

    if lower_tail <= max_tail_for_moments and upper_tail <= max_tail_for_moments:
        mean = sum(m * k for k, m in zip(mass_strikes, masses))
        variance = sum(m * (k - mean) ** 2 for k, m in zip(mass_strikes, masses))
        if variance > 0:
            stdev = math.sqrt(variance)
            skew = sum(
                m * ((k - mean) / stdev) ** 3
                for k, m in zip(mass_strikes, masses)
            )
            result.update({
                "mean": mean,
                "stdev": stdev,
                "skewness": skew,
                "moments_available": True,
            })

    if flip is not None:
        result["exceedance_flip"] = exceedance_probability(result, flip)
    return True


def build_implied_distribution(
    records,
    *,
    spot=None,
    forward=None,
    t_years=None,
    rate=0.0,
    dividend_yield=0.0,
    expiry=None,
    flip=None,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
    min_strikes=DEFAULT_MIN_STRIKES,
    max_tail_for_moments=DEFAULT_MAX_TAIL_FOR_MOMENTS,
) -> Dict[str, Any]:
    """Constrói a distribuição neutra ao risco a partir de calls observadas."""
    result: Dict[str, Any] = {
        "available": False,
        "reason": None,
        "origin": "observed",
        "model_based": False,
        "is_model": False,
        "data_kind": "observed_option_prices",
        "method": "breeden_litzenberger_european_calls",
        "expiry": expiry,
        "forward": None,
        "t_years": _finite(t_years),
        "rate": float(rate or 0.0),
        "dividend_yield": float(dividend_yield or 0.0),
        "discount_factor": None,
        "strikes": [],
        "fitted_prices": [],
        "masses": [],
        "mass_strikes": [],
        "slopes": [],
        "covered_mass": None,
        "lower_tail": None,
        "upper_tail": None,
        "lower_tail_raw": None,
        "upper_tail_raw": None,
        "accounted_total": None,
        "percentiles": {level: None for level in PERCENTILE_LEVELS},
        "percentiles_identifiable": {level: False for level in PERCENTILE_LEVELS},
        "mean": None,
        "stdev": None,
        "skewness": None,
        "moments_available": False,
        "flip": _finite(flip),
        "exceedance_flip": None,
        "selection": None,
        "fit": None,
        "measure": "risk_neutral",
        "style_assumption": "somente calls com estilo de exercício explicitamente europeu",
        "note": (
            "Medida neutra ao risco derivada de preços observados; "
            "não é frequência realizada e não é intervalo garantido."
        ),
    }
    t = _finite(t_years)
    if t is None or t <= 0:
        result["reason"] = "prazo_invalido"
        return result

    fwd = _finite(forward)
    if fwd is None:
        s = _finite(spot)
        if s is not None and s > 0:
            fwd = s * math.exp((float(rate or 0.0) - float(dividend_yield or 0.0)) * t)
    if fwd is None or fwd <= 0:
        result["reason"] = "forward_ausente"
        return result
    result["forward"] = fwd
    df = math.exp(-float(rate or 0.0) * t)
    result["discount_factor"] = df

    selection = select_european_calls(
        records, expiry=expiry, max_rel_spread=max_rel_spread
    )
    result["selection"] = {
        "selected": len(selection["calls"]),
        "rejected": selection["rejected"],
        "rejected_count": selection["rejected_count"],
        "filter_rules": selection["filter_rules"],
        "max_rel_spread": max_rel_spread,
        "grouped_strikes": len({
            round(call["strike"], 10) for call in selection["calls"]
        }),
    }

    # Consolida strikes repetidos (média simples das ofertas/preços).
    grouped: Dict[float, List[Dict[str, Any]]] = {}
    for call in selection["calls"]:
        grouped.setdefault(round(call["strike"], 10), []).append(call)
    calls: List[Dict[str, Any]] = []
    for strike in sorted(grouped):
        group = grouped[strike]
        calls.append({
            "strike": strike,
            "price": sum(c["price"] for c in group) / len(group),
            "bid": sum(c["bid"] for c in group) / len(group),
            "ask": sum(c["ask"] for c in group) / len(group),
        })

    if len(calls) < int(min_strikes):
        result["reason"] = "strikes_confiaveis_insuficientes"
        return result
    strikes = [call["strike"] for call in calls]
    if len(set(strikes)) != len(strikes):
        result["reason"] = "strikes_duplicados"
        return result
    if not (strikes[0] < fwd < strikes[-1]):
        result["reason"] = "cobertura_insuficiente_do_forward"
        return result

    mids = [call["price"] for call in calls]
    lower = [call["bid"] for call in calls]
    upper = [call["ask"] for call in calls]
    fit = fit_convex_decreasing(
        strikes, mids, lower, upper, min_slope=-df
    )
    result["fit"] = {
        "available": fit["available"],
        "reason": fit.get("reason"),
        "max_violation": fit.get("max_violation"),
    }
    if not fit["available"]:
        result["reason"] = fit.get("reason") or "ajuste_inviavel"
        return result
    fitted = fit["fitted"]
    if not _finalize_distribution_from_calls(
        result,
        strikes,
        fitted,
        rate=rate,
        t_years=t,
        flip=flip,
        max_tail_for_moments=max_tail_for_moments,
    ):
        return result
    return result


def _call_price_from_forward(
    forward: float,
    strike: float,
    sigma: float,
    t_years: float,
    discount_factor: float,
) -> Optional[float]:
    """Preço de call europeu descontado a partir do forward (Black-76)."""
    if forward <= 0 or strike <= 0 or sigma <= 0 or t_years <= 0:
        return None
    root_t = math.sqrt(t_years)
    d1 = (math.log(forward / strike) + 0.5 * sigma * sigma * t_years) / (sigma * root_t)
    d2 = d1 - sigma * root_t
    return discount_factor * (
        forward * norm_cdf(d1) - strike * norm_cdf(d2)
    )


def _solve_linear_system(matrix: Sequence[Sequence[float]], vector: Sequence[float]):
    """Eliminação de Gauss com pivoteamento parcial (stdlib apenas)."""
    n = len(vector)
    aug = [list(map(float, matrix[i])) + [float(vector[i])] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-14:
            return None
        if pivot != col:
            aug[col], aug[pivot] = aug[pivot], aug[col]
        pivot_val = aug[col][col]
        for r in range(col + 1, n):
            factor = aug[r][col] / pivot_val
            if factor == 0:
                continue
            for c in range(col, n + 1):
                aug[r][c] -= factor * aug[col][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        rhs = aug[i][n] - sum(aug[i][j] * x[j] for j in range(i + 1, n))
        x[i] = rhs / aug[i][i]
    return x


def _fit_iv_polynomial(points: Sequence[Tuple[float, float]], forward: float):
    """Ajusta IV(m) = polinômio(m) por mínimos quadrados, m = ln(K/F)."""
    xs = [math.log(strike / forward) for strike, _ in points]
    ys = [iv for _, iv in points]
    degree = 2 if len(points) >= 4 else 1
    while degree >= 1:
        size = degree + 1
        design = []
        for x in xs:
            row = []
            power = 1.0
            for _ in range(size):
                row.append(power)
                power *= x
            design.append(row)
        matrix = [
            [sum(design[i][a] * design[i][b] for i in range(len(points)))
             for b in range(size)]
            for a in range(size)
        ]
        vector = [
            sum(design[i][a] * ys[i] for i in range(len(points)))
            for a in range(size)
        ]
        coeffs = _solve_linear_system(matrix, vector)
        if coeffs is not None:
            return degree, coeffs, xs
        degree -= 1
    return None


def _fitted_iv_value(degree: int, coeffs: Sequence[float], m: float) -> float:
    value = 0.0
    for power, coeff in enumerate(coeffs[: degree + 1]):
        value += coeff * (m ** power)
    return value


def _collect_reliable_iv_points(
    records,
    *,
    expiry=None,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
) -> Dict[str, Any]:
    """Coleta IVs observadas confiáveis por strike (calls e puts), sem inventar estilo."""
    rejected: Dict[str, int] = {}
    grouped: Dict[float, List[float]] = {}

    def reject(reason):
        rejected[reason] = rejected.get(reason, 0) + 1

    candidates = 0
    for record in records or []:
        if not isinstance(record, Mapping):
            reject("registro_invalido")
            continue
        if not _expiry_matches(record, expiry):
            reject("vencimento_diferente")
            continue
        strike = _finite(record.get("strike"))
        if strike is None or strike <= 0:
            reject("strike_invalido")
            continue
        any_side_present = False
        for side in ("call", "put"):
            iv_raw = record.get(f"{side}_iv")
            if iv_raw is None:
                continue
            any_side_present = True
            candidates += 1
            if f"{side}_iv_reliable" in record and not record.get(f"{side}_iv_reliable"):
                reject("iv_nao_confiavel")
                continue
            iv = _finite(iv_raw)
            if iv is None or iv <= 0:
                reject("iv_nao_positiva")
                continue
            bid = _finite(record.get(f"{side}_bid"))
            ask = _finite(record.get(f"{side}_ask"))
            if bid is not None or ask is not None:
                if bid is None or ask is None:
                    reject("cotacao_incompleta")
                    continue
                if bid <= 0 or ask <= 0:
                    reject("cotacao_nao_positiva")
                    continue
                if ask < bid:
                    reject("cotacao_cruzada")
                    continue
                mid = (bid + ask) / 2.0
                if mid <= 0:
                    reject("cotacao_invalida")
                    continue
                if (ask - bid) / mid > max_rel_spread + 1e-12:
                    reject("spread_largo")
                    continue
            age = _finite(record.get(f"{side}_iv_age_days"))
            if age is not None and age > 7 + 1e-9:
                reject("iv_envelhecida")
                continue
            grouped.setdefault(round(strike, 10), []).append(iv)
        if not any_side_present:
            reject("iv_ausente")

    points = [
        (strike, sum(vals) / len(vals))
        for strike, vals in sorted(grouped.items())
    ]
    return {
        "points": points,
        "candidates": candidates,
        "rejected": rejected,
        "rejected_count": sum(rejected.values()),
        "filter_rules": [
            "registros com strike finito e positivo",
            "vencimento compatível quando informado",
            "IV finita e positiva; flags de confiabilidade respeitadas",
            "bid/ask quando presentes: finitos, positivos, não cruzados e spread relativo <= limite",
            "média simples de call/put no mesmo strike; estilo de exercício não é inferido",
        ],
    }


def risk_neutral_lognormal(
    forward,
    atm_iv,
    t_years,
    *,
    rate=0.0,
    spot=None,
    flip=None,
    expiry=None,
    label=None,
) -> Dict[str, Any]:
    """Alternativa de MODELO: lognormal neutra ao risco ancorada em forward e IV ATM.

    S_T = F · exp(-0,5 σ² T + σ √T Z), com Z ~ N(0,1), F = forward e σ = IV ATM
    decimal. É um modelo explícito, não preços observados nem probabilidade real.
    """
    result: Dict[str, Any] = {
        "available": False,
        "reason": None,
        "origin": "model",
        "model_based": True,
        "is_model": True,
        "data_kind": "model_estimated",
        "method": "risk_neutral_lognormal",
        "measure": "risk_neutral",
        "expiry": expiry,
        "label": label,
        "forward": _finite(forward),
        "spot": _finite(spot),
        "atm_iv": _finite(atm_iv),
        "t_years": _finite(t_years),
        "rate": float(rate or 0.0),
        "discount_factor": None,
        "percentiles": {level: None for level in PERCENTILE_LEVELS},
        "percentiles_identifiable": {level: False for level in PERCENTILE_LEVELS},
        "mean": None,
        "stdev": None,
        "skewness": None,
        "moments_available": False,
        "flip": _finite(flip),
        "exceedance_flip": None,
        "assumptions": [
            "distribuição lognormal sob a medida neutra ao risco",
            "forward F como média da distribuição",
            "IV ATM observada/informada como parâmetro de volatilidade do modelo",
            "não afirma estilo de exercício dos contratos observados",
        ],
        "note": (
            "MODELO estimado (lognormal neutro ao risco via forward e IV ATM); "
            "não é distribuição observada, não inventa estilo de exercício e "
            "não representa frequência/probabilidade real."
        ),
    }
    fwd = _finite(forward)
    iv = _finite(atm_iv)
    t = _finite(t_years)
    if fwd is None or fwd <= 0:
        result["reason"] = "forward_ausente"
        return result
    if iv is None or iv <= 0:
        result["reason"] = "iv_atm_indisponivel"
        return result
    if t is None or t <= 0:
        result["reason"] = "prazo_invalido"
        return result
    sigma_root_t = iv * math.sqrt(t)
    drift = -0.5 * iv * iv * t
    normal = NormalDist()
    percentiles = {}
    for level in PERCENTILE_LEVELS:
        z = normal.inv_cdf(level / 100.0)
        percentiles[level] = fwd * math.exp(drift + sigma_root_t * z)
    variance_factor = math.expm1(iv * iv * t)
    stdev = fwd * math.sqrt(max(0.0, variance_factor))
    skew = (math.exp(iv * iv * t) + 2.0) * math.sqrt(max(0.0, math.expm1(iv * iv * t)))
    exceed = None
    lvl = _finite(flip)
    if lvl is not None:
        if lvl <= 0:
            exceed = 1.0
        else:
            d2 = (math.log(fwd / lvl) - 0.5 * iv * iv * t) / sigma_root_t
            exceed = max(0.0, min(1.0, norm_cdf(d2)))
    result.update({
        "available": True,
        "reason": None,
        "discount_factor": math.exp(-float(rate or 0.0) * t),
        "percentiles": percentiles,
        "percentiles_identifiable": {level: True for level in PERCENTILE_LEVELS},
        "mean": fwd,
        "stdev": stdev,
        "skewness": skew,
        "moments_available": True,
        "exceedance_flip": exceed,
    })
    return result


def build_surface_model_distribution(
    records,
    *,
    spot=None,
    forward=None,
    t_years=None,
    rate=0.0,
    dividend_yield=0.0,
    expiry=None,
    flip=None,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
    min_strikes=DEFAULT_MIN_STRIKES,
    max_tail_for_moments=DEFAULT_MAX_TAIL_FOR_MOMENTS,
) -> Dict[str, Any]:
    """Alternativa de MODELO: superfície IV ajustada a preços convexos/decrescentes.

    Coleta IVs observadas confiáveis (calls/puts, sem inferir estilo), ajusta
    IV(m) = polinômio em log(K/F), converte para preços de call via Black-76 e
    projeta a curva para preços não crescentes, convexos e sem arbitragem de
    inclinação (|ΔC/ΔK| <= fator de desconto). A distribuição resultante é
    explicitamente um modelo, não a distribuição observada de Breeden–Litzenberger.
    """
    result: Dict[str, Any] = {
        "available": False,
        "reason": None,
        "origin": "model",
        "model_based": True,
        "is_model": True,
        "data_kind": "model_estimated",
        "method": "iv_surface_arbitrage_free",
        "measure": "risk_neutral",
        "expiry": expiry,
        "forward": None,
        "t_years": _finite(t_years),
        "rate": float(rate or 0.0),
        "dividend_yield": float(dividend_yield or 0.0),
        "discount_factor": None,
        "strikes": [],
        "fitted_prices": [],
        "masses": [],
        "mass_strikes": [],
        "slopes": [],
        "covered_mass": None,
        "lower_tail": None,
        "upper_tail": None,
        "lower_tail_raw": None,
        "upper_tail_raw": None,
        "accounted_total": None,
        "percentiles": {level: None for level in PERCENTILE_LEVELS},
        "percentiles_identifiable": {level: False for level in PERCENTILE_LEVELS},
        "mean": None,
        "stdev": None,
        "skewness": None,
        "moments_available": False,
        "flip": _finite(flip),
        "exceedance_flip": None,
        "selection": None,
        "fit": None,
        "inputs_origin": "observed_iv_quotes_style_not_inferred",
        "assumptions": [
            "superfície IV suavizada por mínimos quadrados em log(K/F)",
            "preços de call ajustados para curvatura convexa e queda não crescente",
            "inclinação dentro do limite livre de arbitragem de call (>= -fator de desconto)",
            "não infere estilo de exercício nem representa probabilidades reais",
        ],
        "note": (
            "MODELO estimado a partir de uma superfície IV ajustada a preços "
            "convexos/decrescentes sem arbitragem; não são preços observados "
            "diretos e não representa frequência/probabilidade real."
        ),
    }
    t = _finite(t_years)
    if t is None or t <= 0:
        result["reason"] = "prazo_invalido"
        return result
    fwd = _finite(forward)
    if fwd is None:
        s = _finite(spot)
        if s is not None and s > 0:
            fwd = s * math.exp((float(rate or 0.0) - float(dividend_yield or 0.0)) * t)
    if fwd is None or fwd <= 0:
        result["reason"] = "forward_ausente"
        return result
    result["forward"] = fwd
    df = math.exp(-float(rate or 0.0) * t)
    result["discount_factor"] = df

    collected = _collect_reliable_iv_points(
        records, expiry=expiry, max_rel_spread=max_rel_spread
    )
    result["selection"] = {
        "points": len(collected["points"]),
        "candidates": collected["candidates"],
        "rejected": collected["rejected"],
        "rejected_count": collected["rejected_count"],
        "filter_rules": collected["filter_rules"],
        "max_rel_spread": max_rel_spread,
    }
    points = collected["points"]
    if len(points) < int(min_strikes):
        result["reason"] = "pontos_iv_confiaveis_insuficientes"
        return result
    strikes = [strike for strike, _ in points]
    if not (strikes[0] < fwd < strikes[-1]):
        result["reason"] = "cobertura_insuficiente_do_forward"
        return result

    fit_iv = _fit_iv_polynomial(points, fwd)
    if fit_iv is None:
        result["reason"] = "ajuste_iv_singular"
        return result
    degree, coeffs, _xs = fit_iv
    fitted_ivs = [
        _fitted_iv_value(degree, coeffs, math.log(strike / fwd))
        for strike in strikes
    ]
    if any(not math.isfinite(iv) or iv <= 1e-6 or iv > 5.0 for iv in fitted_ivs):
        result["reason"] = "iv_ajustada_invalida"
        return result
    raw_prices = [
        _call_price_from_forward(fwd, strike, iv, t, df)
        for strike, iv in zip(strikes, fitted_ivs)
    ]
    if any(price is None or not math.isfinite(price) or price < 0 for price in raw_prices):
        result["reason"] = "preco_modelo_invalido"
        return result
    fit = fit_convex_decreasing(
        strikes, raw_prices, lower=[df * max(fwd - k, 0.0) for k in strikes],
        upper=[df * fwd] * len(strikes), min_slope=-df
    )
    result["fit"] = {
        "available": fit["available"],
        "reason": fit.get("reason"),
        "max_violation": fit.get("max_violation"),
        "iv_degree": degree,
        "iv_coefficients": list(coeffs),
        "strikes": list(strikes),
        "iv_fitted": fitted_ivs,
        "raw_model_prices": raw_prices,
        "arbitrage_free": bool(fit["available"]),
    }
    if not fit["available"]:
        result["reason"] = fit.get("reason") or "ajuste_convexo_inviavel"
        return result
    if not _finalize_distribution_from_calls(
        result,
        strikes,
        fit["fitted"],
        rate=rate,
        t_years=t,
        flip=flip,
        max_tail_for_moments=max_tail_for_moments,
    ):
        return result
    result["arbitrage_free_checks"] = {
        "call_price_bounds": all(
            df * max(fwd - k, 0.0) - 1e-6 <= price <= df * fwd + 1e-6
            for k, price in zip(strikes, result["fitted_prices"])
        ),
        "non_negative_prices": all(v >= -1e-9 for v in result["fitted_prices"]),
        "decreasing_prices": all(
            result["fitted_prices"][i + 1] <= result["fitted_prices"][i] + 1e-9
            for i in range(len(result["fitted_prices"]) - 1)
        ),
        "convex_prices": all(
            mass >= -1e-12 for mass in result["masses"]
        ),
        "slope_within_call_bound": all(
            -df - 1e-6 <= slope <= 1e-6 for slope in result["slopes"]
        ),
    }
    if not all(result["arbitrage_free_checks"].values()):
        result["fit"]["arbitrage_free"] = False
        result.update(available=False, reason="violacao_dos_limites_de_preco")
    return result


def build_distribution_alternatives(
    records,
    *,
    spot=None,
    forward=None,
    t_years=None,
    rate=0.0,
    dividend_yield=0.0,
    expiry=None,
    atm_iv=None,
    flip=None,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
    min_strikes=DEFAULT_MIN_STRIKES,
    max_tail_for_moments=DEFAULT_MAX_TAIL_FOR_MOMENTS,
) -> Dict[str, Any]:
    """Constrói as alternativas de MODELO separadas da distribuição observada.

    * ``lognormal``: lognormal neutra ao risco via forward e IV ATM;
    * ``iv_surface``: superfície IV ajustada a preços convexos/decrescentes
      sem arbitragem, quando sustentável.
    Nenhuma das duas substitui a distribuição observada de Breeden–Litzenberger
    nem afirma estilo de exercício ou probabilidades reais.
    """
    t = _finite(t_years)
    fwd = _finite(forward)
    if fwd is None and spot is not None and t is not None and t > 0:
        s = _finite(spot)
        if s is not None and s > 0:
            fwd = s * math.exp((float(rate or 0.0) - float(dividend_yield or 0.0)) * t)
    atm = _finite(atm_iv)
    atm_source = "informada" if atm is not None else None
    if atm is None:
        try:
            import bova11_volatility_term as volatility_term
            metrics = volatility_term.compute_expiry_metrics(
                records,
                forward=fwd,
                t_years=t,
                r=rate,
                q=dividend_yield,
                spot=spot,
                max_rel_spread=max_rel_spread,
            )
            inferred = _finite(metrics.get("atm_iv"))
            if inferred is not None and inferred > 0:
                atm = inferred
                atm_source = "cadeia_observada_atm_iv"
        except Exception:
            atm = None
    lognormal = risk_neutral_lognormal(
        fwd, atm, t, rate=rate, spot=spot, flip=flip, expiry=expiry
    )
    surface = build_surface_model_distribution(
        records,
        spot=spot,
        forward=fwd,
        t_years=t,
        rate=rate,
        dividend_yield=dividend_yield,
        expiry=expiry,
        flip=flip,
        max_rel_spread=max_rel_spread,
        min_strikes=min_strikes,
        max_tail_for_moments=max_tail_for_moments,
    )
    return {
        "lognormal": lognormal,
        "iv_surface": surface,
        "forward": fwd,
        "atm_iv": atm,
        "atm_iv_source": atm_source,
        "t_years": t,
        "origin": "model",
        "model_based": True,
        "note": (
            "Alternativas de modelo, separadas de preços observados; "
            "não são probabilidades reais nem substituem Breeden–Litzenberger."
        ),
    }


__all__ = [
    "PERCENTILE_LEVELS",
    "bs_call_price",
    "build_distribution_alternatives",
    "build_implied_distribution",
    "build_surface_model_distribution",
    "exceedance_probability",
    "fit_convex_decreasing",
    "risk_neutral_lognormal",
    "select_european_calls",
]
