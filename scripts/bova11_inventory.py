#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Cenários de inventário, fluxo exploratório e incerteza das exposições.

API pública para integração no Diagnóstico 4D e em ``bova11_exposures``:

- ``historical_reference()``: convenções históricas de cada indicador, sem
  alterar as séries legadas.
- ``portfolios()`` / ``weights_for(name)``: carteiras coerentes com o mesmo
  inventário aplicado a todas as gregas (call +1 / put −1, inversão, ambos
  vendidos e reduções relativas de 20% em cada lado).
- ``apply_inventory_to_row(row, weights)`` / ``apply_inventory_profile(profile,
  weights)``: aplica pesos de lado (+1/−1) às contribuições por lado saindo
  dos perfis existentes de ``bova11_tex_dex_vex``.
- ``build_inventory_bundle(per_exp_rows, tag, spot, spot_range, weights, ...)``:
  perfis por vencimento e agregado para uma carteira, com raízes e flip.
- ``build_flow_scenario(rows, prior_rows, forward=...)``: cenário
  exploratório de fluxo; sem dados anteriores retorna indisponível. OI e
  volume não identificam participante.
- ``simulate_inventory_uncertainty(...)``: 2.000 carteiras (semente
  registrada), com faixas uniformes de estresse para IV e pesos, separando
  incerteza de IV, de pesos e combinada. Retorna P10/P25/P50/P75/P90,
  frequência de sinais, ausência/quantidade de raízes e percentis de flip
  condicionados a existir raiz na faixa.

Unidades (mesma convenção do plano 02):
- GEX: R$ por movimento de 1% do spot = Q × Gamma × S² × 0,01.
- DEX: cotas = Q × Delta; em R$ = cotas × S.
- Vanna: cotas por 1 p.p. = Q × ∂Delta/∂IV × 0,01.
- Vega: R$ por 1 p.p. = Q × ∂Preço/∂IV × 0,01.
- TEX: R$ por dia = Q × Theta diário da opção comprada, após reverter o sinal do perfil legado.
- CEX: cotas por dia = Q × mudança diária de Delta pelo tempo.

Os sinais de fluxo são exploratórios e usam distribuição uniforme em faixas
de estresse documentadas; não recebem probabilidade empírica e não validam
acurácia de inventário de dealers, que não é observado nos CSVs.
"""

from __future__ import annotations

import copy
import math
from math import fsum, tanh

try:  # numpy é usado apenas na simulação vetorizada
    import numpy as np
except Exception:  # pragma: no cover - dependência opcional em ambiente mínimo
    np = None

from bova11_shared import find_profile_roots

# Faixa inicial de estresse dos pesos: redução relativa uniforme de até 20%.
# A distribuição é de estresse, não uma probabilidade empírica do inventário.
WEIGHT_STRESS_BAND = (0.8, 1.0)
IV_STRESS_BAND_PP = (-2.0, 2.0)
DEFAULT_SIMULATIONS = 2000
DEFAULT_SIMULATION_SEED = 20261219
DEFAULT_SPOT_GRID_POINTS = 41
DEFAULT_SPOT_GRID_SPAN = 0.15

SIDE_NAMES = ("call", "put")
METRIC_PREFIXES = ("gex", "dex", "vanna", "vega", "tex", "cex")


def historical_reference():
    """Convenções históricas por indicador; preserva as séries legadas."""
    return {
        "gex": {
            "weights": {"call": 1.0, "put": -1.0},
            "unit": "R$ por movimento de 1% do spot",
            "formula": "OI × gamma × spot² × 0,01 (call +, put −)",
            "origin": "Gamma observado/modelado; hipótese call+/put−, não posição observada de dealers",
        },
        "dex_retail": {
            "weights": {"call": 1.0, "put": 1.0},
            "unit": "cotas do ativo; delta financeiro = cotas × spot em R$",
            "formula": "OI × delta (comprador); FM usa sinal invertido",
            "origin": "Modelado (Merton/Black-Scholes) com IV e OI observados",
        },
        "vex": {
            "weights": {"call": 1.0, "put": 1.0},
            "unit": "cotas por 1,00 de volatilidade (100 p.p.); ×0,01 para 1 p.p.",
            "formula": "OI × vanna (∂Δ/∂σ); Vanna não é Vega",
            "origin": "Modelado (Merton/Black-Scholes) com IV e OI observados",
        },
        "vega": {
            "weights": {"call": 1.0, "put": 1.0},
            "unit": "R$ por 1,00 de volatilidade (100 p.p.); ×0,01 para 1 p.p.",
            "formula": "OI × vega (spot·φ(d1)·√T)",
            "origin": "Modelado (Merton/Black-Scholes) com IV e OI observados",
        },
        "tex": {
            "weights": {"call": 1.0, "put": 1.0},
            "unit": "R$ por dia corrido (perspectiva do vendedor)",
            "formula": "−OI × theta diário",
            "origin": "Modelado (Merton/Black-Scholes) com IV e OI observados",
        },
        "cex": {
            "weights": {"call": 1.0, "put": 1.0},
            "unit": "cotas por dia",
            "formula": "OI × charm de calendário / 365",
            "origin": "Modelado (Merton/Black-Scholes) com IV e OI observados",
        },
    }


# Carteiras coerentes: os mesmos pesos de lado multiplicam todas as gregas.
PORTFOLIO_DEFINITIONS = {
    "reference": {
        "label": "Referência coerente — call +1 / put −1",
        "weights": {"call": 1.0, "put": -1.0},
        "note": "Mesma hipótese de lado para todas as gregas da carteira.",
    },
    "inverted": {
        "label": "Inversão global — call −1 / put +1",
        "weights": {"call": -1.0, "put": 1.0},
        "note": "Inverte o sinal de todas as gregas e conserva as raízes de GEX(spot).",
    },
    "both_sold": {
        "label": "Ambos vendidos — call −1 / put −1",
        "weights": {"call": -1.0, "put": -1.0},
        "note": "Carteira vendida nos dois lados, com o mesmo inventário aplicado a todas as gregas.",
    },
    "call_reduced_20": {
        "label": "Redução de 20% em calls — call +0,8 / put −1",
        "weights": {"call": 0.8, "put": -1.0},
        "note": "Redução relativa de 20% apenas no lado call.",
    },
    "put_reduced_20": {
        "label": "Redução de 20% em puts — call +1 / put −0,8",
        "weights": {"call": 1.0, "put": -0.8},
        "note": "Redução relativa de 20% apenas no lado put.",
    },
    "both_reduced_20": {
        "label": "Redução de 20% nos dois lados — call +0,8 / put −0,8",
        "weights": {"call": 0.8, "put": -0.8},
        "note": "Redução relativa de 20% em calls e puts.",
    },
}


def portfolios():
    """Retorna cópia das carteiras coerentes documentadas."""
    return copy.deepcopy(PORTFOLIO_DEFINITIONS)


def weights_for(name_or_weights):
    """Aceita nome de carteira, dict de pesos ou ``None`` (referência)."""
    if name_or_weights is None:
        return dict(PORTFOLIO_DEFINITIONS["reference"]["weights"])
    if isinstance(name_or_weights, str):
        if name_or_weights not in PORTFOLIO_DEFINITIONS:
            raise KeyError(f"Carteira desconhecida: {name_or_weights}")
        return dict(PORTFOLIO_DEFINITIONS[name_or_weights]["weights"])
    weights = dict(name_or_weights)
    return {side: weights.get(side) for side in SIDE_NAMES}


def _finite(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _row_value(row, side, field):
    short = "c" if side == "call" else "p"
    long = "call" if side == "call" else "put"
    for key in (f"{short}_{field}", f"{long}_{field}", f"{short}{field}", f"{long}{field}"):
        if key in row:
            return row.get(key)
    return None


def _raw_side_value(row, metric, side):
    """Valor por lado na convenção de opção comprada (base para os pesos)."""
    if metric == "gex":
        value = _finite(row.get("gex_call" if side == "call" else "gex_put"))
        if value is None:
            return None
        # O perfil existente já traz put negativo pela convenção call+/put−.
        # A base coerente usa gamma positivo dos dois lados e os pesos decidem o sinal.
        return value if side == "call" else -value
    if metric == "dex":
        if side == "call":
            value = row.get("dex_retail_call", row.get("dex_call"))
        else:
            value = row.get("dex_retail_put", row.get("dex_put"))
        return _finite(value)
    if metric == "vanna":
        if side == "call":
            value = row.get("vanna_call", row.get("vex_call"))
        else:
            value = row.get("vanna_put", row.get("vex_put"))
        value = _finite(value)
        return None if value is None else value * 0.01
    if metric == "vega":
        value = _finite(row.get(f"vega_{side}"))
        return None if value is None else value * 0.01
    if metric == "tex":
        # O perfil legado expressa o theta do vendedor.
        value = _finite(row.get(f"tex_{side}"))
        return None if value is None else -value
    if metric == "cex":
        value = row.get(f"cex_{side}")
        return _finite(value)
    return None


def _weighted(value, weight):
    if weight is None:
        return None
    weight = _finite(weight)
    if weight is None:
        return None
    if weight == 0:
        return 0.0
    if value is None:
        return None
    return value * weight


def apply_inventory_to_row(row, weights):
    """Aplica os mesmos pesos de lado a todas as gregas de uma linha de perfil."""
    weights = weights_for(weights)
    out = {
        "spot": row.get("spot"),
        "iv_coverage": row.get("iv_coverage"),
        "oi_total": row.get("oi_total"),
        "oi_with_iv": row.get("oi_with_iv"),
    }
    gross = 0.0
    gross_known = True
    for metric in METRIC_PREFIXES:
        call_value = _weighted(_raw_side_value(row, metric, "call"), weights.get("call"))
        put_value = _weighted(_raw_side_value(row, metric, "put"), weights.get("put"))
        out[f"{metric}_call"] = call_value
        out[f"{metric}_put"] = put_value
        if call_value is None or put_value is None:
            out[f"{metric}_net"] = None
        else:
            out[f"{metric}_net"] = call_value + put_value
        if metric == "gex":
            if call_value is not None and put_value is not None:
                gross += abs(call_value) + abs(put_value)
            else:
                gross_known = False
        if metric == "dex":
            out["dex_fm_call"] = None if call_value is None else -call_value
            out["dex_fm_put"] = None if put_value is None else -put_value
            out["dex_fm_net"] = None if out["dex_fm_call"] is None or out["dex_fm_put"] is None else out["dex_fm_call"] + out["dex_fm_put"]
        if metric == "vanna":
            # Compatibilidade com o nome legado VEX (que é Vanna no perfil).
            out["vex_call"] = call_value
            out["vex_put"] = put_value
            out["vex_net"] = out["vanna_net"]
    out["gex_gross"] = gross if gross_known else None
    for key in row:
        if key.startswith("partial_"):
            out[key] = row.get(key)
    return out


def apply_inventory_profile(profile, weights):
    """Aplica a carteira a uma lista de linhas de perfil por spot."""
    return [apply_inventory_to_row(row, weights) for row in profile]


def aggregate_inventory_profiles(profiles, weights=None):
    """Agrega perfis por vencimento já com a mesma carteira aplicada."""
    if weights is not None:
        profiles = [apply_inventory_profile(profile, weights) for profile in profiles]
    keys = [f"{metric}_{side}" for metric in METRIC_PREFIXES for side in ("call", "put", "net")]
    agg = {}
    for profile in profiles:
        for row in profile:
            spot = float(row["spot"])
            if spot not in agg:
                agg[spot] = {"spot": spot, "oi_total": 0.0, "oi_with_iv": 0.0}
                for key in keys:
                    agg[spot][key] = 0.0
                agg[spot]["gex_gross"] = 0.0
            for key in keys:
                value = row.get(key)
                agg[spot][key] = agg[spot][key] + float(value) if agg[spot][key] is not None and value is not None else None
            gross = row.get("gex_gross")
            agg[spot]["gex_gross"] = (agg[spot]["gex_gross"] + gross
                                      if agg[spot]["gex_gross"] is not None and gross is not None else None)
            for key in ("oi_total", "oi_with_iv"):
                old, value = agg[spot][key], row.get(key)
                agg[spot][key] = old + value if old is not None and value is not None else None
    ordered = []
    for spot in sorted(agg):
        row = agg[spot]
        row["iv_coverage"] = (row["oi_with_iv"] / row["oi_total"]
                              if row["oi_total"] and row["oi_with_iv"] is not None else None)
        for metric in METRIC_PREFIXES:
            call, put = row[f"{metric}_call"], row[f"{metric}_put"]
            row[f"{metric}_net"] = call + put if call is not None and put is not None else None
        ordered.append(row)
    return ordered


def build_inventory_bundle(per_exp_rows, tag, spot, spot_range, weights=None,
                           session_iso=None, rate=None):
    """Perfis observados reexpressos pela carteira, por vencimento e agregado."""
    import bova11_tex_dex_vex as tex

    weights = weights_for(weights)
    rate = tex.DEFAULT_RATE if rate is None else rate
    per_exp = {}
    for label, rows in per_exp_rows.items():
        profile = tex.build_unified_spot_profile(
            rows, label, tag, spot_range, spot_ref=spot, rate=rate,
            session_iso=session_iso,
        )
        per_exp[label] = apply_inventory_profile(profile, weights)
    aggregate = aggregate_inventory_profiles(list(per_exp.values()))
    roots = find_profile_roots(aggregate)
    current = min(aggregate, key=lambda row: abs(row["spot"] - float(spot))) if aggregate else {}
    value = current.get("gex_net")
    regime = ("Long Gamma" if value > 0 else "Short Gamma" if value < 0 else "Neutro") if value is not None else "Indisponível"
    return {
        "weights": weights,
        "by_expiry": per_exp,
        "aggregate": aggregate,
        "flips": roots,
        "flip": min(roots, key=lambda value: (abs(value - float(spot)), value)) if roots else None,
        "regime": regime,
        "spot": float(spot),
    }


# ---------------------------------------------------------------------------
# Fluxo exploratório
# ---------------------------------------------------------------------------

FLOW_SIGNAL_DOCS = {
    "delta_oi": "ΔOI relativo ao OI anterior: tanh((OI − OI_anterior) / max(OI_anterior, 1)).",
    "volume": "Variação de volume relativa ao volume anterior: tanh((Vol − Vol_anterior) / max(Vol_anterior, 1)).",
    "iv_change": "Variação de IV em p.p. normalizada por tanh(diff / 5 p.p.).",
    "premium_per_delta": "Prêmio (mid ou último) dividido por |delta|, variação relativa ao anterior com tanh.",
    "distance_to_forward": "Proximidade ao forward: −tanh(|K/F − 1| / 0,10); perto do forward pesa mais.",
}
FLOW_COEFFICIENTS = {
    "delta_oi": 0.35,
    "volume": 0.25,
    "iv_change": 0.20,
    "premium_per_delta": 0.10,
    "distance_to_forward": 0.10,
}


def flow_scenario_metadata():
    return {
        "coefficients": dict(FLOW_COEFFICIENTS),
        "signals": dict(FLOW_SIGNAL_DOCS),
        "weight_bounds": [-1.0, 1.0],
        "normalization": "Sinais normalizados com a sessão anterior e limitados por tanh; score limitado a [−1, 1].",
        "limitation": "OI e volume não identificam participante; cenário exploratório, sem probabilidade empírica de dealer.",
    }


def _mid_price(row, side):
    bid = _finite(_row_value(row, side, "bid"))
    ask = _finite(_row_value(row, side, "ask"))
    if bid is not None and ask is not None and ask >= bid > 0:
        return (bid + ask) / 2.0
    return _finite(_row_value(row, side, "last"))


def build_flow_scenario(rows, prior_rows, forward=None):
    """Cenário exploratório de fluxo; sem evidência anterior fica indisponível."""
    metadata = flow_scenario_metadata()
    if not rows or not prior_rows:
        return {"available": False, "reason": "Sem dados anteriores para normalizar o fluxo.", **metadata}
    if forward is None or not math.isfinite(float(forward)) or float(forward) <= 0:
        return {"available": False, "reason": "Forward ausente; distância ao forward indisponível.", **metadata}
    forward = float(forward)
    prior = {}
    for row in prior_rows:
        strike = _finite(row.get("strike"))
        if strike is None:
            continue
        prior[strike] = row
    legs = []
    weights = {"call": {}, "put": {}}
    for row in rows:
        strike = _finite(row.get("strike"))
        if strike is None:
            continue
        old = prior.get(strike)
        for side in SIDE_NAMES:
            oi = _finite(_row_value(row, side, "oi"))
            old_oi = _finite(_row_value(old, side, "oi")) if old else None
            iv = _finite(_row_value(row, side, "iv"))
            old_iv = _finite(_row_value(old, side, "iv")) if old else None
            volume = _finite(_row_value(row, side, "volume"))
            old_volume = _finite(_row_value(old, side, "volume")) if old else None
            delta = _finite(_row_value(row, side, "delta"))
            old_delta = _finite(_row_value(old, side, "delta")) if old else None
            premium = _mid_price(row, side) if old else None
            old_premium = _mid_price(old, side) if old else None
            if (oi is None or old_oi is None or iv is None or old_iv is None
                    or delta is None or old_delta is None or premium is None or old_premium is None
                    or abs(delta) < 1e-9 or abs(old_delta) < 1e-9):
                weights[side][strike] = None
                legs.append({"strike": strike, "side": side, "weight": None, "reason": "Evidência insuficiente na sessão anterior."})
                continue
            signals = {
                "delta_oi": tanh((oi - old_oi) / max(abs(old_oi), 1.0)),
                "volume": (tanh((volume - old_volume) / max(abs(old_volume), 1.0))
                           if volume is not None and old_volume is not None else 0.0),
                "iv_change": tanh((iv - old_iv) / 5.0),
                "premium_per_delta": tanh(
                    ((premium / abs(delta)) - (old_premium / abs(old_delta)))
                    / max(abs(old_premium / abs(old_delta)), 1e-9)
                ),
                "distance_to_forward": -tanh((abs(strike - forward) / forward) / 0.10),
            }
            raw_score = fsum(FLOW_COEFFICIENTS[name] * signals[name] for name in FLOW_COEFFICIENTS)
            weight = max(-1.0, min(1.0, raw_score))
            weights[side][strike] = weight
            legs.append({
                "strike": strike, "side": side, "weight": weight,
                "signals": signals,
                "oi": oi, "volume": volume, "iv": iv,
                "premium_per_delta": premium / abs(delta),
                "distance_to_forward_pct": 100.0 * (strike / forward - 1.0),
            })
    available = any(leg["weight"] is not None for leg in legs)
    if not available:
        return {"available": False, "reason": "Nenhuma perna com evidência completa na sessão anterior.",
                "legs": legs, **metadata}
    return {
        "available": True,
        "reason": None,
        "weights": weights,
        "legs": legs,
        "forward": forward,
        **metadata,
    }


# ---------------------------------------------------------------------------
# Simulação de incerteza
# ---------------------------------------------------------------------------

def default_simulation_grid(spot, points=DEFAULT_SPOT_GRID_POINTS, span=DEFAULT_SPOT_GRID_SPAN):
    """Grade moderada em torno do spot para raízes da simulação."""
    spot = float(spot)
    points = max(int(points), 5)
    low = spot * (1.0 - float(span))
    high = spot * (1.0 + float(span))
    step = (high - low) / (points - 1)
    grid = [round(low + i * step, 6) for i in range(points)]
    grid.append(round(spot, 6))
    return sorted(set(grid))


def _extract_sim_groups(per_exp_rows, tag, spot, session_iso, rate):
    import bova11_tex_dex_vex as tex

    groups = []
    warnings = []
    complete = True
    for label, rows in per_exp_rows.items():
        if not rows:
            complete = False
            warnings.append(f"{label}: cadeia vazia.")
            continue
        ctx = tex.resolve_pricing_context(rows, label, tag, spot, rate=rate, session_iso=session_iso)
        t_years = ctx.get("t_years")
        q = ctx.get("q") or 0.0
        if not t_years or t_years <= 0:
            if rows:
                warnings.append(f"{label}: vencimento expirado/sem prazo positivo.")
            continue
        for side in SIDE_NAMES:
            strikes, ivs, ois = [], [], []
            for row in rows:
                oi = _finite(_row_value(row, side, "oi"))
                iv = _finite(_row_value(row, side, "iv"))
                strike = _finite(row.get("strike"))
                if oi is None:
                    complete = False
                    warnings.append(f"{label} {side}: OI desconhecido.")
                    continue
                if oi <= 0:
                    continue
                if strike is None or iv is None or iv <= 0:
                    complete = False
                    warnings.append(f"{label} {side} K{strike}: IV ausente para OI positivo.")
                    continue
                strikes.append(strike)
                ivs.append(iv)
                ois.append(oi)
            if strikes:
                groups.append({
                    "label": label, "side": side, "t": float(t_years), "q": float(q),
                    "strikes": np.asarray(strikes, dtype=float),
                    "ivs": np.asarray(ivs, dtype=float) / 100.0,
                    "ois": np.asarray(ois, dtype=float),
                })
    return groups, complete, warnings


_NP_ERF = np.vectorize(math.erf) if np is not None else None


def _np_bs_values(spot, strikes, sigma, t, r, q, side):
    """Vetorizado: spot escalar, sigma matrix (n_sims, n_contracts)."""
    root_t = math.sqrt(t)
    log_sk = np.log(spot / strikes)[None, :]
    d1 = (log_sk + (r - q + 0.5 * sigma * sigma) * t) / (sigma * root_t)
    d2 = d1 - sigma * root_t
    pdf = np.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    cdf = 0.5 * (1.0 + _NP_ERF(d1 / math.sqrt(2.0)))
    eq = math.exp(-q * t)
    if side == "call":
        delta = eq * cdf
    else:
        delta = eq * (cdf - 1.0)
    gamma = eq * pdf / (spot * sigma * root_t)
    vanna = -eq * pdf * d2 / sigma
    vega = spot * eq * pdf * root_t
    front = -(spot * eq * pdf * sigma) / (2.0 * root_t)
    cdf_d2 = 0.5 * (1.0 + _NP_ERF(d2 / math.sqrt(2.0)))
    if side == "call":
        theta_day = (front + q * spot * eq * cdf - r * strikes[None, :] * math.exp(-r * t) * cdf_d2) / 365.0
        charm_base = pdf * ((2.0 * (r - q) * t) - (d2 * sigma * root_t)) / (2.0 * t * sigma * root_t)
        charm = -eq * ((-q * cdf) + charm_base)
    else:
        theta_day = (front - q * spot * eq * (1.0 - cdf) + r * strikes[None, :] * math.exp(-r * t) * (1.0 - cdf_d2)) / 365.0
        charm_base = pdf * ((2.0 * (r - q) * t) - (d2 * sigma * root_t)) / (2.0 * t * sigma * root_t)
        charm = -eq * ((-q * (cdf - 1.0)) + charm_base)
    return {
        "delta": delta, "gamma": gamma, "vanna": vanna, "vega": vega,
        "theta": theta_day, "cex": charm / 365.0,
    }


def _np_gamma(spot, strikes, sigma, t, r, q):
    root_t = math.sqrt(t)
    d1 = (np.log(spot / strikes)[None, :] + (r - q + 0.5 * sigma * sigma) * t) / (sigma * root_t)
    pdf = np.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    return math.exp(-q * t) * pdf / (spot * sigma * root_t)


def _roots_for_simulation(profile, spots, spot_ref):
    roots_by_sim = []
    for row in profile:
        prev = None
        zero_spots = []
        roots = []
        for spot, value in zip(spots, row):
            if value is None or not math.isfinite(float(value)):
                prev = None
                zero_spots = []
                continue
            value = float(value)
            if value == 0:
                if prev is not None:
                    zero_spots.append(spot)
                continue
            if prev is not None and prev[1] * value < 0:
                x0, y0 = prev
                root = sum(zero_spots) / len(zero_spots) if zero_spots else x0 - y0 * (spot - x0) / (value - y0)
                roots.append(root)
            prev = (spot, value)
            zero_spots = []
        nearest = min(roots, key=lambda value: (abs(value - spot_ref), value)) if roots else None
        roots_by_sim.append({"count": len(roots), "roots": roots, "nearest": nearest})
    return roots_by_sim


def _percentiles(values):
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not clean:
        return {"p10": None, "p25": None, "p50": None, "p75": None, "p90": None}
    p10, p25, p50, p75, p90 = np.percentile(clean, [10, 25, 50, 75, 90])
    return {"p10": float(p10), "p25": float(p25), "p50": float(p50), "p75": float(p75), "p90": float(p90)}


def _summarize_simulated(values, n_sims):
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    dist = _percentiles(clean)
    pos = sum(1 for value in clean if value > 0)
    neg = sum(1 for value in clean if value < 0)
    zero = sum(1 for value in clean if value == 0)
    denom = len(clean) or 1
    return {
        "percentiles": dist,
        "signals": {
            "Long Gamma": pos / denom,
            "Short Gamma": neg / denom,
            "Neutro": zero / denom,
        },
        "valid_simulations": len(clean),
        "invalid_simulations": max(0, n_sims - len(clean)),
        "min": min(clean) if clean else None,
        "max": max(clean) if clean else None,
    }


def _run_simulation_stream(groups, weights, n_sims, seed, *, with_iv, with_weights,
                           spot, grid, rate, need_profile):
    rng = np.random.default_rng(seed)
    n_groups = len(groups)
    iv_shift = rng.uniform(IV_STRESS_BAND_PP[0], IV_STRESS_BAND_PP[1], size=(n_sims, n_groups)) if with_iv else np.zeros((n_sims, n_groups))
    weight_scale = rng.uniform(WEIGHT_STRESS_BAND[0], WEIGHT_STRESS_BAND[1], size=(n_sims, n_groups)) if with_weights else np.ones((n_sims, n_groups))
    metrics = {key: np.zeros(n_sims) for key in ("gex", "dex", "vanna", "vega", "tex", "cex")}
    profile = np.zeros((n_sims, len(grid))) if need_profile else None
    for index, group in enumerate(groups):
        side = group["side"]
        base_weight = weights.get(side)
        if base_weight is None:
            metrics = {key: np.full(n_sims, np.nan) for key in metrics}
            return metrics, profile, {"invalid_weight": True}
        effective_weight = float(base_weight) * weight_scale[:, index]
        sigma = group["ivs"][None, :] + iv_shift[:, index][:, None] / 100.0
        sigma = np.where(sigma > 0, sigma, np.nan)
        t, r, q = group["t"], rate, group["q"]
        strikes, ois = group["strikes"], group["ois"]
        vals = _np_bs_values(spot, strikes, sigma, t, r, q, side)
        for key in ("delta", "gamma", "vanna", "vega", "theta", "cex"):
            carry = np.sum(vals[key] * ois[None, :], axis=1)
            if key == "delta":
                metrics["dex"] += effective_weight * carry
            elif key == "gamma":
                metrics["gex"] += effective_weight * carry
            elif key == "vanna":
                metrics["vanna"] += effective_weight * carry
            elif key == "vega":
                metrics["vega"] += effective_weight * carry
            elif key == "theta":
                metrics["tex"] += effective_weight * carry
            elif key == "cex":
                metrics["cex"] += effective_weight * carry
        if need_profile:
            for j, grid_spot in enumerate(grid):
                gamma_grid = _np_gamma(grid_spot, strikes, sigma, t, r, q)
                profile[:, j] += effective_weight * np.sum(gamma_grid * ois[None, :], axis=1)
    if need_profile:
        for j, grid_spot in enumerate(grid):
            profile[:, j] *= (grid_spot ** 2) * 0.01
    metrics["gex"] *= (spot ** 2) * 0.01
    # Unidades explícitas em 1 p.p. para Vanna e Vega.
    metrics["vanna"] *= 0.01
    metrics["vega"] *= 0.01
    return metrics, profile, {}


def simulate_inventory_uncertainty(per_exp_rows, tag, spot, *, weights=None,
                                   session_iso=None, rate=None, n_sims=DEFAULT_SIMULATIONS,
                                   seed=DEFAULT_SIMULATION_SEED, spot_grid=None,
                                   include_roots_by_source=False):
    """Simula incerteza de IV e de pesos em faixas uniformes documentadas.

    Retorna dicionário JSON-serializável com percentis por métrica e fonte,
    frequência de sinais, contagem de raízes e percentis de flip condicionados
    a existir raiz na faixa.
    """
    if np is None:
        return {"available": False, "reason": "NumPy indisponível para a simulação."}
    import bova11_tex_dex_vex as tex

    weights = weights_for(weights)
    rate = tex.DEFAULT_RATE if rate is None else rate
    n_sims = max(int(n_sims), 1)
    spot = float(spot)
    if any(value is None for value in weights.values()):
        return {"available": False, "reason": "Pesos de lado ausentes."}
    groups, complete, warnings = _extract_sim_groups(per_exp_rows, tag, spot, session_iso, rate)
    if not complete:
        return {"available": False, "complete_inputs": False,
                "reason": "Cobertura incompleta de OI ou IV.", "warnings": warnings}
    if not groups:
        return {"available": False, "reason": "Sem contratos com IV e OI para simular.",
                "warnings": warnings}
    grid = sorted(float(v) for v in (spot_grid or default_simulation_grid(spot)))
    stream_specs = (
        ("iv", True, False, seed + 1),
        ("weights", False, True, seed + 2),
        ("combined", True, True, seed + 3),
    )
    result = {
        "available": True,
        "complete_inputs": complete,
        "warnings": warnings,
        "seed": int(seed),
        "stream_seeds": {name: int(s) for name, _, _, s in stream_specs},
        "n_simulations": n_sims,
        "spot": spot,
        "grid": [float(v) for v in grid],
        "bands": {
            "iv_shift_pp": {"distribution": "uniform", "low": IV_STRESS_BAND_PP[0], "high": IV_STRESS_BAND_PP[1]},
            "weight_scale": {"distribution": "uniform", "low": WEIGHT_STRESS_BAND[0], "high": WEIGHT_STRESS_BAND[1]},
            "note": "Faixas de estresse; não representam probabilidade empírica do inventário.",
        },
        "units": {
            "gex": "R$ por 1% do spot",
            "dex": "cotas; R$ = cotas × spot",
            "vanna": "cotas por 1 p.p. de IV",
            "vega": "R$ por 1 p.p. de IV",
            "tex": "R$ por dia",
            "cex": "cotas por dia",
        },
        "weights": weights,
        "by_source": {},
        "historical_reference": historical_reference(),
    }
    root_summary_by_source = {}
    for name, with_iv, with_weights, stream_seed in stream_specs:
        need_profile = include_roots_by_source or name == "combined"
        metrics, profile, meta = _run_simulation_stream(
            groups, weights, n_sims, stream_seed, with_iv=with_iv,
            with_weights=with_weights, spot=spot, grid=grid, rate=rate,
            need_profile=need_profile,
        )
        source = {}
        for metric_name, values in metrics.items():
            source[metric_name] = _summarize_simulated(values, n_sims)
        source["dex_brl"] = {
            "percentiles": {key: (value * spot if value is not None else None)
                            for key, value in source["dex"]["percentiles"].items()},
            "unit": "R$ (cotas × spot inicial)",
        }
        if need_profile:
            valid = np.isfinite(profile).all(axis=1)
            roots_by_sim = _roots_for_simulation(profile[valid], grid, spot)
            n_valid = len(roots_by_sim)
            counts = [item["count"] for item in roots_by_sim]
            flips = [item["nearest"] for item in roots_by_sim if item["count"] > 0]
            source["roots"] = {
                "valid_simulations": n_valid,
                "invalid_simulations": n_sims - n_valid,
                "no_root": counts.count(0) / n_valid if n_valid else None,
                "single_root": counts.count(1) / n_valid if n_valid else None,
                "multiple_roots": sum(c >= 2 for c in counts) / n_valid if n_valid else None,
                "flip_percentiles": _percentiles(flips) if flips else None,
                "flip_conditioned_on_root": True,
                "root_simulations": len(flips),
                "range": [grid[0], grid[-1]],
            }
            root_summary_by_source[name] = source["roots"]
        result["by_source"][name] = source
    result["metrics"] = result["by_source"]["combined"]
    result["roots"] = result["by_source"]["combined"].get("roots")
    result["by_source"]["iv"]["roots"] = root_summary_by_source.get("iv")
    result["by_source"]["weights"]["roots"] = root_summary_by_source.get("weights")
    result["note"] = (
        "Cenário de estresse condicional; valida utilidade do cenário, não acurácia do "
        "inventário de dealers, que não é observado. OI e volume não identificam participante."
    )
    return result


def simulation_stability(first, second, tolerance=0.05):
    """Compara percentis e frequências entre simulações com n e 2n.

    A diferença de percentis é normalizada pela amplitude do próprio
    percentil/faixa (não por um valor isolado perto de zero), evitando que
    quantis próximos de zero pareçam instáveis.
    """
    diffs = {}
    stable = True
    for metric_name, metric in first.get("by_source", {}).get("combined", {}).items():
        if not isinstance(metric, dict) or "percentiles" not in metric:
            continue
        other = second.get("by_source", {}).get("combined", {}).get(metric_name, {})
        values = [abs(v) for v in list(metric["percentiles"].values())
                  + list(other.get("percentiles", {}).values()) if v is not None]
        scale_span = max(values) if values else 0.0
        for key, value in metric["percentiles"].items():
            other_value = other.get("percentiles", {}).get(key)
            if value is None or other_value is None:
                diffs[f"{metric_name}.{key}"] = None
                continue
            scale = max(scale_span, abs(value), abs(other_value), 1e-9)
            diff = abs(value - other_value) / scale
            diffs[f"{metric_name}.{key}"] = diff
            if diff > tolerance:
                stable = False
        for key in ("Long Gamma", "Short Gamma", "Neutro"):
            value = metric.get("signals", {}).get(key)
            other_value = other.get("signals", {}).get(key)
            if value is not None and other_value is not None:
                diff = abs(value - other_value)
                diffs[f"{metric_name}.signals.{key}"] = diff
                if diff > tolerance:
                    stable = False
    for key, value in first.get("roots", {}).items():
        if key not in ("no_root", "single_root", "multiple_roots"):
            continue
        other_value = second.get("roots", {}).get(key)
        if value is not None and other_value is not None:
            diff = abs(value - other_value)
            diffs[f"roots.{key}"] = diff
            if diff > tolerance:
                stable = False
    return {"stable": stable, "tolerance": tolerance, "differences": diffs}
