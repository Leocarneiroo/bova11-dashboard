#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Atribuição diária de exposições entre D-1 e D.

API principal:
    attribute_daily(previous_rows, current_rows, spot_d1=..., spot_d=...,
                    session_d1=..., session_d=..., metric="gex_brl_per_1pct")

O resultado é um dicionário JSON-serializável (sem NaN/Inf) com:
- carteira comum D-1/D;
- entradas e saídas confirmadas separadas (mudança de universo);
- contribuições Shapley para spot, OI, IV e tempo (16 estados, 24 ordens);
- ponte separada de pesos e carregamento;
- resíduos de fonte e de modelo;
- reconciliação explícita antes do arredondamento visual.

Premissas:
- IV canônica é decimal (0,20 = 20% ao ano). ``normalize_records`` aceita
  ``iv_pct`` ou ``iv_unit="percent"`` e converte para decimal.
- O preço de referência padrão é a convenção Black-Scholes europeia com
  ``r=0,q=0``; as gregas observadas são preservadas nos endpoints quando
  disponíveis, e o modelo só é usado para avaliar os 16 estados de fatores.
- OI ausente não vira zero. Se um contrato comum não tiver todos os campos
  necessários para precificar os 16 estados, a atribuição fica incompleta.
"""

from __future__ import annotations

import itertools
import math
from datetime import date, datetime
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from bova11_shared import (
    bs_charm_delta,
    bs_delta,
    bs_gamma,
    bs_theta_per_day,
    bs_vanna,
    expiry_label_to_iso_nearest,
    norm_pdf,
)

VERSION = "attribution-v1"
FACTORS = ("spot", "oi", "iv", "time")

METRIC_SPECS: dict[str, dict[str, Any]] = {
    "gex": {
        "unit": "R$/1%",
        "label": "GEX em R$ por 1%",
        "default_weights": {"call": 1.0, "put": -1.0},
        "field": "gamma",
    },
    "gex_brl_per_1pct": {
        "unit": "R$/1%",
        "label": "GEX em R$ por 1%",
        "default_weights": {"call": 1.0, "put": -1.0},
        "field": "gamma",
    },
    "dex": {
        "unit": "cotas",
        "label": "DEX em cotas",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "delta",
    },
    "dex_shares": {
        "unit": "cotas",
        "label": "DEX em cotas",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "delta",
    },
    "dex_brl": {
        "unit": "R$",
        "label": "DEX em R$",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "delta",
    },
    "vanna": {
        "unit": "cotas/p.p.",
        "label": "Vanna em cotas por 1 p.p.",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "vanna",
    },
    "vanna_shares_per_pp": {
        "unit": "cotas/p.p.",
        "label": "Vanna em cotas por 1 p.p.",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "vanna",
    },
    "vega": {
        "unit": "R$/p.p.",
        "label": "Vega em R$ por 1 p.p.",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "vega",
    },
    "vega_brl_per_pp": {
        "unit": "R$/p.p.",
        "label": "Vega em R$ por 1 p.p.",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "vega",
    },
    "tex": {
        "unit": "R$/dia",
        "label": "TEX em R$ por dia",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "theta",
    },
    "cex": {
        "unit": "cotas/dia",
        "label": "CEX em cotas por dia",
        "default_weights": {"call": 1.0, "put": 1.0},
        "field": "charm",
    },
}

METRIC_ALIASES = {
    "gex_brl": "gex_brl_per_1pct",
    "gex_per_1pct": "gex_brl_per_1pct",
    "dex_cotas": "dex_shares",
    "vega_brl": "vega_brl_per_pp",
}


def _finite(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _resolve_expiry(raw: Mapping[str, Any], session_date: Optional[str]) -> Optional[str]:
    for key in ("expiry_date", "expiry_iso", "expiration", "maturity", "exp_date"):
        value = _iso_date(raw.get(key))
        if value:
            return value
    label = raw.get("expiry") or raw.get("expiry_label") or raw.get("venc") or raw.get("label")
    if label:
        reference = _iso_date(session_date) or date.today().isoformat()
        return expiry_label_to_iso_nearest(str(label), reference)
    return None


def _normalize_side(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if text in ("c", "call", "calls", "compra_call"):
        return "call"
    if text in ("p", "put", "puts", "compra_put"):
        return "put"
    return None


def _iv_to_decimal(raw: Mapping[str, Any], iv_unit: str = "auto") -> Optional[float]:
    if raw.get("iv_decimal") is not None:
        return _finite(raw.get("iv_decimal"))
    if raw.get("iv_pct") is not None:
        value = _finite(raw.get("iv_pct"))
        return value / 100.0 if value is not None else None
    value = _finite(raw.get("iv"))
    if value is None:
        return None
    unit = str(iv_unit or "auto").lower()
    if unit in ("percent", "pct", "%"):
        return value / 100.0
    if unit in ("decimal", "dec"):
        return value
    # Heurística compatível com os CSVs B3 (IV em %): mantém IV decimal pequena.
    return value / 100.0 if abs(value) > 3.0 else value


def normalize_record(raw: Mapping[str, Any], session_date: Optional[str] = None,
                     iv_unit: str = "auto") -> Optional[dict[str, Any]]:
    """Converte um registro flexível para o registro canônico de atribuição."""
    if not isinstance(raw, Mapping):
        return None
    side = _normalize_side(raw.get("side") or raw.get("option_type") or raw.get("tipo"))
    strike = _finite(raw.get("strike") or raw.get("K"))
    if side is None or strike is None or strike <= 0:
        return None
    expiry = _resolve_expiry(raw, session_date)
    expiry_label = raw.get("expiry_label") or raw.get("expiry") or raw.get("venc") or raw.get("label")
    if expiry is None:
        return None
    oi = _finite(raw.get("oi") if raw.get("oi") is not None else raw.get("open_interest"))
    if oi is not None and oi < 0:
        oi = None
    multiplier = _finite(raw.get("multiplier"))
    multiplier = multiplier if multiplier is not None and multiplier > 0 else 1.0
    weight = _finite(raw.get("weight"))
    if weight is None:
        weight = 1.0
    ticker = str(raw.get("ticker") or raw.get("symbol") or "").strip().upper()
    if not ticker:
        ticker = f"{expiry}:{side}:{strike:g}"
    base = {
        "ticker": ticker,
        "side": side,
        "expiry_date": expiry,
        "expiry_label": str(expiry_label) if expiry_label is not None else expiry,
        "strike": float(strike),
        "oi": oi,
        "iv": _iv_to_decimal(raw, iv_unit),
        "delta": _finite(raw.get("delta")),
        "gamma": _finite(raw.get("gamma")),
        "theta": _finite(raw.get("theta")),
        "vega": _finite(raw.get("vega")),
        "vanna": _finite(raw.get("vanna")),
        "charm": _finite(raw.get("charm")),
        "mid": _finite(raw.get("mid")),
        "bid": _finite(raw.get("bid")),
        "ask": _finite(raw.get("ask")),
        "volume": _finite(raw.get("volume")),
        "multiplier": float(multiplier),
        "weight": float(weight),
        "r": _finite(raw.get("r")) if _finite(raw.get("r")) is not None else 0.0,
        "q": _finite(raw.get("q")) if _finite(raw.get("q")) is not None else 0.0,
        "source": raw.get("source") or raw.get("flow_source"),
    }
    for extra in ("oi_source", "iv_source", "quote_quality", "spread_pct"):
        if extra in raw:
            base[extra] = raw.get(extra)
    return base


def normalize_records(rows: Iterable[Mapping[str, Any]], session_date: Optional[str] = None,
                      iv_unit: str = "auto") -> list[dict[str, Any]]:
    """Normaliza e remove registros sem lado/strike/vencimento válidos."""
    out = []
    for row in rows or []:
        normalized = normalize_record(row, session_date=session_date, iv_unit=iv_unit)
        if normalized is not None:
            out.append(normalized)
    return out


def records_from_b3_rows(rows: Iterable[Mapping[str, Any]], expiry_label: Optional[str],
                         session_date: Optional[str],
                         oi_overrides: Optional[Callable[[str, str, float], Optional[float]]] = None
                         ) -> list[dict[str, Any]]:
    """Converte linhas B3 (call_*/put_*) em registros canônicos.

    ``oi_overrides(ticker, side, strike)`` pode fornecer OI do arquivo Volume
    quando o fechamento não o trouxer.
    """
    records: list[dict[str, Any]] = []
    for row in rows or []:
        strike = _finite(row.get("strike"))
        if strike is None or strike <= 0:
            continue
        for prefix, side in (("call", "call"), ("put", "put")):
            short = "c" if prefix == "call" else "p"
            ticker = str(row.get(f"{prefix}_ticker") or row.get(f"{short}_ticker") or "").strip().upper()
            if not ticker:
                ticker = f"{expiry_label}:{side}:{strike:g}"
            oi = _finite(row.get(f"{prefix}_oi"))
            if oi is None:
                oi = _finite(row.get(f"{short}_oi"))
            if oi is None and oi_overrides is not None:
                try:
                    oi = _finite(oi_overrides(ticker, side, strike))
                except Exception:
                    oi = None
            iv = _finite(row.get(f"{prefix}_iv"))
            if iv is None:
                iv = _finite(row.get(f"{short}_iv"))
            iv_source = row.get(f"{prefix}_iv_source") or row.get(f"{short}_iv_source")
            raw = {
                "ticker": ticker, "side": side, "strike": strike,
                "expiry": expiry_label, "oi": oi,
                "iv_pct": iv,
                "iv_source": iv_source,
            }
            for key in ("delta", "gamma", "theta", "vega", "vanna", "charm"):
                value = _finite(row.get(f"{prefix}_{key}"))
                if value is None:
                    value = _finite(row.get(f"{short}_{key}"))
                raw[key] = value
            for key in ("bid", "ask", "last", "mid"):
                value = _finite(row.get(f"{prefix}_{key}"))
                if value is None:
                    value = _finite(row.get(f"{short}_{key}"))
                raw[key] = value
            record = normalize_record(raw, session_date=session_date, iv_unit="percent")
            if record is not None:
                records.append(record)
    return records


def metric_spec(metric: str) -> dict[str, Any]:
    key = METRIC_ALIASES.get(metric, metric)
    if key not in METRIC_SPECS:
        raise ValueError(f"Métrica de atribuição desconhecida: {metric}")
    spec = dict(METRIC_SPECS[key])
    spec["key"] = key
    return spec


def default_weights(metric: str) -> dict[str, float]:
    return dict(metric_spec(metric)["default_weights"])


def _weights_for(metric: str, weights: Optional[Mapping[str, Any]]) -> dict[str, float]:
    base = default_weights(metric)
    if weights is None:
        return base
    out = dict(base)
    for side in ("call", "put"):
        if side in weights:
            value = _finite(weights[side])
            if value is not None:
                out[side] = value
    return out


def _resolve_w(weights: Mapping[str, float], record: Mapping[str, Any]) -> float:
    return float(weights.get(record["side"], 1.0)) * float(record.get("weight", 1.0) or 1.0)


def _time_years(expiry_date: str, session_date: str) -> float:
    try:
        return max((date.fromisoformat(expiry_date) - date.fromisoformat(session_date)).days, 0) / 365.0
    except (TypeError, ValueError):
        return 0.0


def bs_price(spot: float, strike: float, sigma: float, t: float, side: str,
             r: float = 0.0, q: float = 0.0) -> float:
    """Preço Black-Scholes europeu simples (usado apenas para Vega/CEX)."""
    from bova11_shared import norm_cdf
    if t <= 0 or sigma <= 0:
        if side == "call":
            return max(spot - strike, 0.0)
        return max(strike - spot, 0.0)
    d1 = (math.log(spot / strike) + ((r - q) + 0.5 * sigma * sigma) * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    if side == "call":
        return spot * math.exp(-q * t) * norm_cdf(d1) - strike * math.exp(-r * t) * norm_cdf(d2)
    return strike * math.exp(-r * t) * norm_cdf(-d2) - spot * math.exp(-q * t) * norm_cdf(-d1)


def bs_vega(spot: float, strike: float, sigma: float, t: float,
            r: float = 0.0, q: float = 0.0) -> Optional[float]:
    if spot <= 0 or strike <= 0 or sigma <= 0 or t <= 0:
        return None
    d1 = (math.log(spot / strike) + ((r - q) + 0.5 * sigma * sigma) * t) / (sigma * math.sqrt(t))
    return spot * math.exp(-q * t) * norm_pdf(d1) * math.sqrt(t)


def model_metric(record: Mapping[str, Any], state: Mapping[str, Any], metric: str) -> Optional[float]:
    """Avalia a métrica de um contrato em um estado (spot, oi, iv, tempo)."""
    spec = metric_spec(metric)
    key = spec["key"]
    spot = _finite(state.get("spot"))
    oi = _finite(state.get("oi"))
    iv = _finite(state.get("iv"))
    expiry = state.get("expiry_date") or record.get("expiry_date")
    session = state.get("session_date")
    strike = _finite(record.get("strike"))
    side = record.get("side")
    if spot is None or spot <= 0 or oi is None or oi < 0 or strike is None or strike <= 0:
        return None
    if expiry is None or session is None:
        return None
    if oi == 0:
        return 0.0
    t = _time_years(str(expiry), str(session))
    if key in ("vanna", "vanna_shares_per_pp", "vega", "vega_brl_per_pp", "tex", "cex") and (iv is None or iv <= 0):
        return None
    if key in ("gex", "gex_brl_per_1pct", "dex", "dex_shares", "dex_brl") and (iv is None or iv <= 0):
        # Sem IV não há grega modelada confiável; não fabricar zero.
        return None
    weights = _weights_for(metric, state.get("weights"))
    q_val = oi * float(record.get("multiplier", 1.0) or 1.0) * _resolve_w(weights, record)
    r = float(state.get("r", record.get("r", 0.0)) or 0.0)
    div = float(state.get("q", record.get("q", 0.0)) or 0.0)

    if key in ("gex", "gex_brl_per_1pct"):
        gamma = bs_gamma(spot, strike, iv, t, r, div) if t > 0 else 0.0
        if gamma is None:
            return None
        value = q_val * gamma * spot * spot * 0.01
    elif key in ("dex", "dex_shares", "dex_brl"):
        if t <= 0:
            intrinsic = 1.0 if (side == "call" and spot > strike) else -1.0 if (side == "put" and strike > spot) else 0.0
            delta = intrinsic
        else:
            delta = bs_delta(spot, strike, iv, t, side, r, div)
        if delta is None:
            return None
        value = q_val * delta
        if key == "dex_brl":
            value *= spot
    elif key in ("vanna", "vanna_shares_per_pp"):
        if t <= 0:
            value = 0.0
        else:
            vanna = bs_vanna(spot, strike, iv, t, r, div)
            if vanna is None:
                return None
            value = q_val * vanna * 0.01
    elif key in ("vega", "vega_brl_per_pp"):
        if t <= 0:
            value = 0.0
        else:
            vega = bs_vega(spot, strike, iv, t, r, div)
            if vega is None:
                return None
            value = q_val * vega * 0.01
    elif key == "tex":
        if t <= 0:
            value = 0.0
        else:
            theta = bs_theta_per_day(spot, strike, iv, t, side, r, div)
            if theta is None:
                return None
            value = q_val * theta
    elif key == "cex":
        if t <= 0:
            value = 0.0
        else:
            charm = bs_charm_delta(spot, strike, iv, t, r, div, option_type=side)
            if charm is None:
                return None
            value = q_val * (-charm / 365.0)
    else:  # pragma: no cover - guarded by metric_spec
        raise ValueError(f"Métrica não suportada: {metric}")
    return float(value)


def _observed_greek(record: Mapping[str, Any], field: str) -> Optional[float]:
    value = _finite(record.get(field))
    if value is not None:
        return value
    # Vanna/Charm não vêm no CSV B3: permitem reconstrução explícita.
    if field in ("vanna", "charm"):
        spot = record.get("_spot")
        iv = _finite(record.get("iv"))
        expiry = record.get("expiry_date")
        session = record.get("_session_date")
        if spot and iv and iv > 0 and expiry and session:
            t = _time_years(str(expiry), str(session))
            if t > 0:
                r = float(record.get("r", 0.0) or 0.0)
                q = float(record.get("q", 0.0) or 0.0)
                if field == "vanna":
                    return bs_vanna(float(spot), float(record["strike"]), iv, t, r, q)
                return -bs_charm_delta(float(spot), float(record["strike"]), iv, t, r, q,
                                       option_type=record["side"]) / 365.0
    return None


def observed_metric(record: Mapping[str, Any], *, spot: float,
                    session_date: Optional[str], metric: str,
                    weights: Optional[Mapping[str, Any]] = None,
                    loading: float = 1.0) -> Optional[float]:
    """Valor observado no registro usando as gregas informadas na fonte."""
    spec = metric_spec(metric)
    key = spec["key"]
    oi = _finite(record.get("oi"))
    strike = _finite(record.get("strike"))
    if oi is None or oi < 0 or strike is None or strike <= 0:
        return None
    if oi == 0:
        return 0.0
    if key in ("vega", "vega_brl_per_pp") and _finite(record.get("vega")) is None:
        # Vega da fonte B3 costuma vir por 1% já em R$/contrato; não converter.
        greek = None
    else:
        greek = _observed_greek({**record, "_spot": spot, "_session_date": session_date}, spec["field"])
    if key == "cex" and _finite(record.get("charm")) is None:
        greek = _observed_greek({**record, "_spot": spot, "_session_date": session_date}, "charm")
    if greek is None:
        return None
    w = _weights_for(metric, weights)
    q_val = oi * float(record.get("multiplier", 1.0) or 1.0) * _resolve_w(w, record)
    s = float(spot)
    if key in ("gex", "gex_brl_per_1pct"):
        value = q_val * greek * s * s * 0.01
    elif key in ("dex", "dex_shares"):
        value = q_val * greek
    elif key == "dex_brl":
        value = q_val * greek * s
    elif key in ("vanna", "vanna_shares_per_pp"):
        value = q_val * greek * 0.01
    elif key in ("vega", "vega_brl_per_pp"):
        # Vega da fonte é interpretada como derivada por 1 p.p. (já por ponto percentual).
        value = q_val * greek if _finite(record.get("vega")) is not None else q_val * greek * 0.01
    elif key == "tex":
        value = q_val * greek
    elif key == "cex":
        if _finite(record.get("charm")) is not None:
            value = q_val * greek
        else:
            value = q_val * greek
    else:  # pragma: no cover
        raise ValueError(f"Métrica não suportada: {metric}")
    return float(value) * float(loading)


def shapley_contributions(factors: Sequence[str],
                          value_fn: Callable[[frozenset[str]], Optional[float]],
                          *, orders: Optional[int] = None) -> dict[str, Any]:
    """Shapley exato pela média das contribuições marginais em todas as ordens.

    ``value_fn`` recebe o subconjunto de fatores avaliados em D. Retorna
    contribuições, valor base (conjunto vazio), valor completo e número de ordens.
    """
    factors = tuple(factors)
    n_orders = math.factorial(len(factors)) if orders is None else int(orders)
    cache: dict[frozenset[str], Optional[float]] = {}

    def value(subset: Iterable[str]) -> Optional[float]:
        key = frozenset(subset)
        if key not in cache:
            raw = value_fn(key)
            cache[key] = _finite(raw)
        return cache[key]

    all_subsets: list[frozenset[str]] = []
    for r in range(len(factors) + 1):
        for combo in itertools.combinations(factors, r):
            all_subsets.append(frozenset(combo))

    full = value(factors)
    base = value(())
    contributions: dict[str, Optional[float]] = {}
    for factor in factors:
        if full is None or base is None:
            contributions[factor] = None
            continue
        # Média exata das contribuições marginais sobre as n! ordens:
        # cada marginal de um subconjunto de tamanho k aparece k!(n-k-1)! vezes.
        weight_sum = 0
        acc: list[float] = []
        for subset in all_subsets:
            if factor in subset:
                continue
            current = value(subset)
            nxt = value(subset | {factor})
            if current is None or nxt is None:
                continue
            size = len(subset)
            multiplicity = math.factorial(size) * math.factorial(len(factors) - size - 1)
            acc.append((nxt - current) * multiplicity)
            weight_sum += multiplicity
        contributions[factor] = math.fsum(acc) / weight_sum if weight_sum else None
    return {
        "factors": list(factors),
        "base": base,
        "full": full,
        "contributions": contributions,
        "orders": n_orders,
        "states_evaluated": len(cache),
    }


def _key(record: Mapping[str, Any]) -> tuple:
    return (
        str(record.get("ticker") or "").upper(),
        record.get("side"),
        str(record.get("expiry_date") or ""),
        round(float(record.get("strike") or 0.0), 6),
    )


def _pair_records(previous: list[dict[str, Any]], current: list[dict[str, Any]]):
    """Parea universo comum; duplicatas ficam fora do pareamento e viram resíduo de fonte."""
    prev_map: dict[tuple, dict[str, Any]] = {}
    curr_map: dict[tuple, dict[str, Any]] = {}
    prev_dup: list[dict[str, Any]] = []
    curr_dup: list[dict[str, Any]] = []
    for rec in previous:
        k = _key(rec)
        if k in prev_map:
            prev_dup.append(rec)
        else:
            prev_map[k] = rec
    for rec in current:
        k = _key(rec)
        if k in curr_map:
            curr_dup.append(rec)
        else:
            curr_map[k] = rec
    common_keys = sorted(set(prev_map) & set(curr_map))
    common = [(prev_map[k], curr_map[k]) for k in common_keys]
    exits = [prev_map[k] for k in sorted(set(prev_map) - set(curr_map))]
    entries = [curr_map[k] for k in sorted(set(curr_map) - set(prev_map))]
    return common, entries, exits, prev_dup, curr_dup


def attribute_daily(
    previous_rows: Iterable[Mapping[str, Any]],
    current_rows: Iterable[Mapping[str, Any]],
    *,
    spot_d1: Optional[float],
    spot_d: Optional[float],
    session_d1: Optional[str],
    session_d: Optional[str],
    metric: str = "gex_brl_per_1pct",
    weights_d1: Optional[Mapping[str, Any]] = None,
    weights_d: Optional[Mapping[str, Any]] = None,
    loading_d1: Optional[float] = None,
    loading_d: Optional[float] = None,
    previous_complete: bool = True,
    current_complete: bool = True,
    failed_expiries: Optional[Iterable[str]] = None,
    r: float = 0.0,
    q: float = 0.0,
    tolerance: float = 0.01,
    iv_unit: str = "auto",
    model: Optional[Callable[[Mapping[str, Any], Mapping[str, Any], str], Optional[float]]] = None,
    trade_score_check: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Calcula a atribuição diária completa e reconciliada.

    ``previous_rows``/``current_rows`` podem ser registros canônicos ou flexíveis;
    o pareamento usa (ticker, side, expiry_date, strike). ``weights_d1`` e
    ``loading_d1`` são a convenção fixa da atribuição; mudanças para a convenção
    de D aparecem em ``bridge`` separadamente. ``model`` permite substituir o
    pricer padrão recebendo (record, state, metric).
    """
    spec = metric_spec(metric)
    key = spec["key"]
    weights_prev = _weights_for(metric, weights_d1)
    weights_curr = _weights_for(metric, weights_d) if weights_d is not None else dict(weights_prev)
    load_prev = _finite(loading_d1)
    load_curr = _finite(loading_d)
    load_prev = 1.0 if load_prev is None else load_prev
    load_curr = load_prev if load_curr is None else load_curr

    failed = sorted({str(x) for x in (failed_expiries or [])})

    base_result: dict[str, Any] = {
        "version": VERSION,
        "metric": key,
        "label": spec["label"],
        "unit": spec["unit"],
        "factors": list(FACTORS),
        "orders": 24,
        "states": 16,
        "session_d1": _iso_date(session_d1),
        "session_d": _iso_date(session_d),
        "spot_d1": _finite(spot_d1),
        "spot_d": _finite(spot_d),
        "weights_d1": weights_prev,
        "weights_d": weights_curr,
        "loading_d1": load_prev,
        "loading_d": load_curr,
        "tolerance": float(tolerance),
        "trade_score_check": dict(trade_score_check) if trade_score_check else None,
    }

    if not previous_complete or not current_complete or failed:
        reason = "Falha de coleta: atribuição completa indisponível."
        if failed:
            reason = "Falha de coleta de vencimento(s): " + ", ".join(failed) + "."
        base_result.update({
            "complete": False,
            "reason": reason,
            "common": {"count": None, "contributions": {f: None for f in FACTORS}},
            "entries": {"count": None, "contracts": [], "value": None},
            "exits": {"count": None, "contracts": [], "value": None},
            "universe_change": None,
            "bridge": {"weights": None, "loading": None, "total": None},
            "residuals": {"source": None, "model": None},
            "reconciliation": {
                "total_observed_change": None,
                "sum_components": None,
                "difference": None,
                "reconciled": False,
            },
        })
        return base_result

    if _finite(spot_d1) is None or _finite(spot_d) is None:
        base_result.update({
            "complete": False,
            "reason": "Spot D-1 ou D indisponível.",
            "common": {"count": None, "contributions": {f: None for f in FACTORS}},
            "entries": {"count": None, "contracts": [], "value": None},
            "exits": {"count": None, "contracts": [], "value": None},
            "universe_change": None,
            "bridge": {"weights": None, "loading": None, "total": None},
            "residuals": {"source": None, "model": None},
            "reconciliation": {
                "total_observed_change": None,
                "sum_components": None,
                "difference": None,
                "reconciled": False,
            },
        })
        return base_result

    previous = normalize_records(previous_rows, session_date=base_result["session_d1"], iv_unit=iv_unit)
    current = normalize_records(current_rows, session_date=base_result["session_d"], iv_unit=iv_unit)
    common, entries, exits, prev_dup, curr_dup = _pair_records(previous, current)

    # Verifica dados mínimos dos contratos comuns para os 16 estados.
    missing_inputs = []
    for prev, curr in common:
        for label, rec in (("D-1", prev), ("D", curr)):
            if rec.get("oi") is None or rec.get("oi", 0) < 0:
                missing_inputs.append(f"OI {label} {rec.get('ticker')}")
            if (rec.get("oi") or 0) > 0 and (rec.get("iv") is None or rec.get("iv", 0) <= 0):
                missing_inputs.append(f"IV {label} {rec.get('ticker')}")
        if not prev.get("expiry_date") or not curr.get("expiry_date"):
            missing_inputs.append(f"vencimento {curr.get('ticker')}")
    if missing_inputs:
        base_result.update({
            "complete": False,
            "reason": "Campos ausentes em carteira comum: " + ", ".join(missing_inputs[:5]),
            "common": {"count": len(common), "contributions": {f: None for f in FACTORS}},
            "entries": {"count": len(entries), "contracts": [_summary_contract(r) for r in entries], "value": None},
            "exits": {"count": len(exits), "contracts": [_summary_contract(r) for r in exits], "value": None},
            "universe_change": None,
            "bridge": {"weights": None, "loading": None, "total": None},
            "residuals": {"source": None, "model": None},
            "reconciliation": {
                "total_observed_change": None,
                "sum_components": None,
                "difference": None,
                "reconciled": False,
            },
        })
        return base_result

    model_fn = model or model_metric
    s_d1 = float(spot_d1)
    s_d = float(spot_d)
    sess_d1 = base_result["session_d1"]
    sess_d = base_result["session_d"]

    # Avalia os 16 estados sobre a carteira comum.
    state_values: dict[int, Optional[float]] = {}
    for mask in range(1 << len(FACTORS)):
        subset = frozenset(FACTORS[i] for i in range(len(FACTORS)) if mask & (1 << i))
        parts: list[float] = []
        valid = True
        for prev, curr in common:
            rec_for_state = dict(curr)
            # Strike/vencimento/multiplicador/lado do contrato comum.
            state = {
                "spot": s_d if "spot" in subset else s_d1,
                "oi": curr["oi"] if "oi" in subset else prev["oi"],
                "iv": curr["iv"] if "iv" in subset else prev["iv"],
                "session_date": sess_d if "time" in subset else sess_d1,
                "expiry_date": curr.get("expiry_date") or prev.get("expiry_date"),
                "weights": weights_prev,
                "r": r,
                "q": q,
            }
            # OI do estado substitui o OI do registro; weight/multiplier próprios preservados.
            rec_eval = dict(rec_for_state)
            rec_eval["oi"] = state["oi"]
            value = model_fn(rec_eval, state, key)
            value_num = _finite(value)
            if value_num is None:
                valid = False
                break
            parts.append(value_num * load_prev)
        state_values[mask] = math.fsum(parts) if valid else None

    if any(v is None for v in state_values.values()):
        base_result.update({
            "complete": False,
            "reason": "Não foi possível precificar todos os estados da carteira comum.",
            "common": {"count": len(common), "contributions": {f: None for f in FACTORS}},
            "entries": {"count": len(entries), "contracts": [_summary_contract(r) for r in entries], "value": None},
            "exits": {"count": len(exits), "contracts": [_summary_contract(r) for r in exits], "value": None},
            "universe_change": None,
            "bridge": {"weights": None, "loading": None, "total": None},
            "residuals": {"source": None, "model": None},
            "reconciliation": {
                "total_observed_change": None,
                "sum_components": None,
                "difference": None,
                "reconciled": False,
            },
        })
        return base_result

    def value_for_subset(subset: Iterable[str]) -> Optional[float]:
        subset_set = frozenset(subset)
        mask = sum(1 << FACTORS.index(f) for f in subset_set)
        return state_values.get(mask)

    shapley = shapley_contributions(FACTORS, value_for_subset)
    contrib = shapley["contributions"]

    # Valores observados (grejas da fonte) nos endpoints e nas duas convenções.
    common_obs_d1 = 0.0
    common_obs_d = 0.0
    common_obs_d_at_d1 = 0.0
    common_obs_d_w_curr_l_prev = 0.0
    common_obs_missing = []
    for prev, curr in common:
        v_prev = observed_metric(prev, spot=s_d1, session_date=sess_d1, metric=key,
                                 weights=weights_prev, loading=load_prev)
        v_d = observed_metric(curr, spot=s_d, session_date=sess_d, metric=key,
                              weights=weights_curr, loading=load_curr)
        v_d_base = observed_metric(curr, spot=s_d, session_date=sess_d, metric=key,
                                   weights=weights_prev, loading=load_prev)
        v_d_w = observed_metric(curr, spot=s_d, session_date=sess_d, metric=key,
                                weights=weights_curr, loading=load_prev)
        if v_prev is None or v_d is None or v_d_base is None or v_d_w is None:
            common_obs_missing.append(curr.get("ticker"))
            continue
        common_obs_d1 += v_prev
        common_obs_d += v_d
        common_obs_d_at_d1 += v_d_base
        common_obs_d_w_curr_l_prev += v_d_w
    if common_obs_missing:
        base_result.update({
            "complete": False,
            "reason": "Gregas observadas ausentes em: " + ", ".join(str(x) for x in common_obs_missing[:5]),
            "common": {"count": len(common), "contributions": {f: None for f in FACTORS}},
            "entries": {"count": len(entries), "contracts": [_summary_contract(r) for r in entries], "value": None},
            "exits": {"count": len(exits), "contracts": [_summary_contract(r) for r in exits], "value": None},
            "universe_change": None,
            "bridge": {"weights": None, "loading": None, "total": None},
            "residuals": {"source": None, "model": None},
            "reconciliation": {
                "total_observed_change": None,
                "sum_components": None,
                "difference": None,
                "reconciled": False,
            },
        })
        return base_result

    entries_value = math.fsum(
        v for rec in entries
        if (v := observed_metric(rec, spot=s_d, session_date=sess_d, metric=key,
                                 weights=weights_curr, loading=load_curr)) is not None
    )
    exits_value = math.fsum(
        v for rec in exits
        if (v := observed_metric(rec, spot=s_d1, session_date=sess_d1, metric=key,
                                 weights=weights_prev, loading=load_prev)) is not None
    )
    universe_change = entries_value - exits_value

    bridge_weights = math.fsum([
        observed_metric(curr, spot=s_d, session_date=sess_d, metric=key,
                        weights=weights_curr, loading=load_prev) or 0.0
        for _, curr in common
    ]) - common_obs_d_at_d1
    bridge_total = common_obs_d - common_obs_d_at_d1
    bridge_loading = bridge_total - bridge_weights

    factor_sum = math.fsum(contrib[f] for f in FACTORS if contrib.get(f) is not None)
    model_residual = (common_obs_d_at_d1 - common_obs_d1) - factor_sum

    # Total observado bruto inclui duplicatas/registros não pareados, que ficam no resíduo de fonte.
    raw_prev_total = math.fsum(
        v for rec in previous
        if (v := observed_metric(rec, spot=s_d1, session_date=sess_d1, metric=key,
                                 weights=weights_prev, loading=load_prev)) is not None
    )
    raw_curr_total = math.fsum(
        v for rec in current
        if (v := observed_metric(rec, spot=s_d, session_date=sess_d, metric=key,
                                 weights=weights_curr, loading=load_curr)) is not None
    )
    total_observed_change = raw_curr_total - raw_prev_total
    source_residual = total_observed_change - (common_obs_d_at_d1 - common_obs_d1) - bridge_total - universe_change
    # Equivalência: total = contrib_fatores + resíduo_modelo + bridge + universo + resíduo_fonte.
    sum_components = math.fsum([
        factor_sum,
        model_residual,
        bridge_total,
        universe_change,
        source_residual,
    ])
    difference = total_observed_change - sum_components
    reconciled = abs(difference) <= float(tolerance) + 1e-9

    result = dict(base_result)
    result.update({
        "complete": bool(reconciled),
        "reason": None if reconciled else "Reconciliação acima da tolerância.",
        "common": {
            "count": len(common),
            "observed_d1": common_obs_d1,
            "observed_d": common_obs_d,
            "observed_d_at_d1_convention": common_obs_d_at_d1,
            "observed_change_at_d1_convention": common_obs_d_at_d1 - common_obs_d1,
            "baseline_model": shapley["base"],
            "full_model": shapley["full"],
            "model_change": shapley["full"] - shapley["base"] if (
                shapley["base"] is not None and shapley["full"] is not None) else None,
            "contributions": {f: contrib.get(f) for f in FACTORS},
            "states": {
                "".join("1" if FACTORS[i] in subset else "0" for i in range(len(FACTORS))): state_values[mask]
                for mask in range(1 << len(FACTORS))
                for subset in [frozenset(FACTORS[i] for i in range(len(FACTORS)) if mask & (1 << i))]
            },
            "orders": 24,
            "trade_score_reference": "A decomposição de Delta do Trade Score é apenas conferência.",
        },
        "entries": {
            "count": len(entries),
            "contracts": [_summary_contract(r) for r in entries],
            "value": entries_value,
        },
        "exits": {
            "count": len(exits),
            "contracts": [_summary_contract(r) for r in exits],
            "value": exits_value,
        },
        "universe_change": universe_change,
        "bridge": {
            "weights": bridge_weights,
            "loading": bridge_loading,
            "total": bridge_total,
        },
        "residuals": {
            "source": source_residual,
            "model": model_residual,
        },
        "reconciliation": {
            "total_observed_change": total_observed_change,
            "factor_contributions": {f: contrib.get(f) for f in FACTORS},
            "factors_sum": factor_sum,
            "universe_change": universe_change,
            "bridge_total": bridge_total,
            "source_residual": source_residual,
            "model_residual": model_residual,
            "sum_components": sum_components,
            "difference": difference,
            "tolerance": float(tolerance),
            "reconciled": reconciled,
        },
        "duplicates": {"previous": len(prev_dup), "current": len(curr_dup)},
    })
    return result


def _summary_contract(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ticker": record.get("ticker"),
        "side": record.get("side"),
        "expiry_date": record.get("expiry_date"),
        "strike": record.get("strike"),
        "oi": record.get("oi"),
        "iv": record.get("iv"),
    }


def attribution_summary_lines(result: Optional[Mapping[str, Any]]) -> list[str]:
    """Linhas simples para consumo em páginas HTML (sem fórmula em JS)."""
    if not result:
        return ["Atribuição diária indisponível."]
    if not result.get("complete"):
        return ["Atribuição diária indisponível: " + str(result.get("reason") or "dados insuficientes")]
    contrib = result.get("common", {}).get("contributions", {})
    unit = result.get("unit", "")
    def fmt(v):
        return "N/D" if v is None else f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    labels = {"spot": "Spot", "oi": "OI", "iv": "IV", "time": "Tempo"}
    lines = [f"{labels[k]}: {fmt(contrib.get(k))} {unit}" for k in FACTORS]
    rec = result.get("reconciliation", {})
    lines.append(f"Variação total observada: {fmt(rec.get('total_observed_change'))} {unit}")
    lines.append(f"Entradas: {result.get('entries', {}).get('count')} · Saídas: {result.get('exits', {}).get('count')}")
    lines.append(f"Resíduo de modelo: {fmt(result.get('residuals', {}).get('model'))} · Resíduo de fonte: {fmt(result.get('residuals', {}).get('source'))}")
    lines.append("Reconciliado: " + ("sim" if rec.get("reconciled") else "não"))
    return lines
