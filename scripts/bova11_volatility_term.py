#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Estrutura a termo de volatilidade, assimetria 25-delta e prêmios.

Módulo separado de ``bova11_iv_surface.py`` para concentrar cálculos de
volatilidade em formato decimal e anos coerentes:

* volatilidade forward por par de vencimentos;
* interpolação por Delta comparável (RR25 e BF25);
* movimento aproximado de um desvio-padrão (S × IV_ATM × √T);
* prêmio histórico de variância (somente após maturação) separado do
  diferencial corrente entre IV e volatilidade passada;
* correlação entre retornos logarítmicos do spot e mudanças de IV ATM a
  prazo constante em janelas de 20 e 60 pares completos;
* IV Rank de 365 dias com mínimo de 20 sessões anteriores.

Convenções:
  - IVs são decimais (0,20 = 20%) na API principal. A escala em pontos percentuais
    é indicada explicitamente ao carregar CSVs.
  - Prazos são em anos (dias corridos / 365) e devem ser coerentes entre si.
  - Nenhuma extrapolação silenciosa: sem pontos que envolvam o Delta desejado
    ou sem os dois lados do forward, o resultado fica indisponível (N/D).
"""

from __future__ import annotations

import math
import os
import re
import statistics
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from bova11_expiry_family import matches_expiry_label
from bova11_shared import (
    bs_delta,
    bs_price,
    expiry_label_to_iso_nearest,
    norm_cdf,
    parse_b3_close_csv,
    tag_to_iso_nearest,
)

DAYS_PER_YEAR = 365.0
TRADING_DAYS_PER_YEAR = 252.0
DEFAULT_LOOKBACK_DAYS = 365
DEFAULT_MIN_PRIOR_SESSIONS = 20
DEFAULT_MAX_REL_SPREAD = 1.0


# ═══════════════════════════════════════════════════════════════════════════════
# UTILITÁRIOS
# ═══════════════════════════════════════════════════════════════════════════════

def _finite(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def to_decimal_iv(value, *, percent=False) -> Optional[float]:
    """Normaliza IV conforme a unidade declarada pela fonte."""
    number = _finite(value)
    if number is None or number <= 0:
        return None
    if percent:
        number = number / 100.0
    return number if number > 0 else None


def to_pp(value: Optional[float]) -> Optional[float]:
    number = _finite(value)
    return number * 100.0 if number is not None else None


def _as_date(value) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _as_dict_date_series(series) -> Dict[date, float]:
    out: Dict[date, float] = {}
    if not series:
        return out
    items = series.items() if isinstance(series, Mapping) else series
    for key, raw in items:
        day = _as_date(key)
        value = _finite(raw)
        if day is not None and value is not None:
            out[day] = value
    return out


def _iso(day) -> Optional[str]:
    parsed = _as_date(day)
    return parsed.isoformat() if parsed else None


def _median(values: Sequence[float]) -> Optional[float]:
    valid = [v for v in values if _finite(v) is not None]
    return statistics.median(valid) if valid else None


# ═══════════════════════════════════════════════════════════════════════════════
# 1. VOLATILIDADE FORWARD
# ═══════════════════════════════════════════════════════════════════════════════

def forward_volatility(sigma_near, t_near, sigma_far, t_far, *, warnings=None) -> Optional[float]:
    """Volatilidade forward entre dois prazos no mesmo log(K/F).

    Fórmula: sqrt((σ₂²·T₂ − σ₁²·T₁) / (T₂ − T₁)).
    Rejeita T₂ ≤ T₁, prazos não positivos e numerador negativo, registrando
    o motivo em ``warnings`` quando uma lista é fornecida.
    """
    def warn(message):
        if warnings is not None:
            warnings.append(message)
        return None

    near = to_decimal_iv(sigma_near)
    far = to_decimal_iv(sigma_far)
    t1 = _finite(t_near)
    t2 = _finite(t_far)
    if near is None or far is None:
        return warn("IV inválida ou ausente para volatilidade forward.")
    if t1 is None or t2 is None or t1 <= 0 or t2 <= 0:
        return warn("Prazos devem ser positivos para volatilidade forward.")
    if t2 <= t1 + 1e-12:
        return warn(f"T2 <= T1: rejeitado par de prazos ({t1:.6f} → {t2:.6f}).")
    numerator = far * far * t2 - near * near * t1
    if numerator < 0:
        return warn(
            "Numerador de variância forward negativo: "
            f"σ₂²T₂={far * far * t2:.8f} < σ₁²T₁={near * near * t1:.8f}."
        )
    return math.sqrt(numerator / (t2 - t1))


# Alias curto para consumidores externos.
forward_vol = forward_volatility


def forward_volatility_detail(sigma_near, t_near, sigma_far, t_far) -> Dict[str, Any]:
    warnings: List[str] = []
    value = forward_volatility(sigma_near, t_near, sigma_far, t_far, warnings=warnings)
    return {
        "available": value is not None,
        "value": value,
        "forward_variance": value * value if value is not None else None,
        "warnings": warnings,
    }


def forward_volatility_curve(
    curve_near,
    curve_far,
    t_near,
    t_far,
) -> Dict[str, Any]:
    """Calcula a volatilidade forward em pontos comuns de log(K/F).

    As curvas são sequências de pares ``(log_moneyness, iv)`` ou dicts com
    chaves ``m``/``log_moneyness`` e ``iv``/``sigma``. Só há interpolação
    dentro do intervalo coberto pelas duas curvas.
    """
    warnings: List[str] = []
    pts1 = _normalize_curve(curve_near)
    pts2 = _normalize_curve(curve_far)
    result = {
        "available": False,
        "forward_vol": None,
        "forward_vol_atm": None,
        "points": [],
        "warnings": warnings,
        "reason": None,
    }
    if len(pts1) < 2 or len(pts2) < 2:
        result["reason"] = "curva_insuficiente"
        return result
    lo = max(pts1[0][0], pts2[0][0])
    hi = min(pts1[-1][0], pts2[-1][0])
    if hi < lo - 1e-12:
        result["reason"] = "sem_sobreposicao_log_moneyness"
        return result

    grid = sorted({m for m, _ in pts1 + pts2 if lo - 1e-12 <= m <= hi + 1e-12})
    if lo <= 0.0 <= hi and not any(abs(m) < 1e-12 for m in grid):
        grid.append(0.0)
        grid.sort()

    points = []
    for m in grid:
        iv1 = _interpolate_linear(pts1, m)
        iv2 = _interpolate_linear(pts2, m)
        if iv1 is None or iv2 is None:
            continue
        pair_warnings: List[str] = []
        fwd = forward_volatility(iv1, t_near, iv2, t_far, warnings=pair_warnings)
        warnings.extend(pair_warnings)
        if fwd is not None:
            points.append({
                "log_moneyness": m,
                "iv_near": iv1,
                "iv_far": iv2,
                "forward_vol": fwd,
            })
    result["points"] = points
    if points:
        result["available"] = True
        result["forward_vol"] = _median([p["forward_vol"] for p in points])
        atm_points = [p["forward_vol"] for p in points if abs(p["log_moneyness"]) < 1e-9]
        if atm_points:
            result["forward_vol_atm"] = atm_points[0]
    else:
        result["reason"] = "sem_pontos_validos"
    return result


# ═══════════════════════════════════════════════════════════════════════════════
# 2. SORRISO, DELTA E RR25/BF25
# ═══════════════════════════════════════════════════════════════════════════════

def _normalize_curve(curve) -> List[Tuple[float, float]]:
    """Normaliza pontos de curva para [(m, iv_decimal)] ordenados por m."""
    if not curve:
        return []
    grouped: Dict[float, List[float]] = {}
    for item in curve:
        if isinstance(item, Mapping):
            m = _finite(item.get("log_moneyness", item.get("m", item.get("log_k_f"))))
            iv = to_decimal_iv(item.get("iv", item.get("sigma")))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            m = _finite(item[0])
            iv = to_decimal_iv(item[1])
        else:
            continue
        if m is None or iv is None:
            continue
        grouped.setdefault(round(m, 12), []).append(iv)
    return sorted((m, sum(vals) / len(vals)) for m, vals in grouped.items())


def _interpolate_linear(points: Sequence[Tuple[float, float]], target: float) -> Optional[float]:
    """Interpolação linear sem extrapolação em uma sequência ordenada."""
    if not points:
        return None
    if target < points[0][0] - 1e-12 or target > points[-1][0] + 1e-12:
        return None
    for x, y in points:
        if abs(x - target) < 1e-12:
            return y
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 - 1e-12 <= target <= x1 + 1e-12:
            if abs(x1 - x0) < 1e-15:
                return (y0 + y1) / 2.0
            weight = (target - x0) / (x1 - x0)
            return y0 + (y1 - y0) * weight
    return None


def interpolate_iv_by_delta(points, target_delta) -> Optional[float]:
    """Interpola IV decimal em um Delta desejado, sem extrapolar.

    ``points`` aceita ``(delta, iv)`` ou dicts com ``delta`` e ``iv``.
    Para puts deve-se usar o Delta absoluto (0,25 para o put -0,25).
    """
    target = _finite(target_delta)
    if target is None or target <= 0 or target >= 1:
        return None
    cleaned: List[Tuple[float, float]] = []
    if not points:
        return None
    for item in points:
        if isinstance(item, Mapping):
            delta = _finite(item.get("delta", item.get("abs_delta")))
            iv = to_decimal_iv(item.get("iv", item.get("sigma")))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            delta = _finite(item[0])
            iv = to_decimal_iv(item[1])
        else:
            continue
        if delta is None or iv is None:
            continue
        cleaned.append((abs(delta), iv))
    if not cleaned:
        return None
    # Consolida deltas idênticos pela média antes de interpolar.
    grouped: Dict[float, List[float]] = {}
    for delta, iv in cleaned:
        grouped.setdefault(round(delta, 10), []).append(iv)
    ordered = sorted((delta, sum(vals) / len(vals)) for delta, vals in grouped.items())
    if target < ordered[0][0] - 1e-9 or target > ordered[-1][0] + 1e-9:
        return None
    return _interpolate_linear(ordered, target)


def rr25_bf25_from_ivs(call_iv_25, put_iv_25, atm_iv) -> Dict[str, Any]:
    """Calcula RR25 e BF25 a partir das IVs de 25 Delta e ATM.

    RR25 = IV call +0,25 − IV put −0,25 (decimal; também em p.p.).
    BF25 = (IV call +0,25 + IV put −0,25) / 2 − IV ATM.
    """
    call_iv = to_decimal_iv(call_iv_25)
    put_iv = to_decimal_iv(put_iv_25)
    atm = to_decimal_iv(atm_iv)
    missing = []
    if call_iv is None:
        missing.append("call_25")
    if put_iv is None:
        missing.append("put_25")
    if atm is None:
        missing.append("atm")
    if missing:
        return {
            "available": False,
            "rr25": None,
            "bf25": None,
            "rr25_pp": None,
            "bf25_pp": None,
            "call_iv_25": call_iv,
            "put_iv_25": put_iv,
            "atm_iv": atm,
            "reason": "sem_pontos_que_envolvam_" + "_".join(missing),
        }
    rr25 = call_iv - put_iv
    bf25 = (call_iv + put_iv) / 2.0 - atm
    return {
        "available": True,
        "rr25": rr25,
        "bf25": bf25,
        "rr25_pp": rr25 * 100.0,
        "bf25_pp": bf25 * 100.0,
        "call_iv_25": call_iv,
        "put_iv_25": put_iv,
        "atm_iv": atm,
        "reason": None,
    }


def _quote_reliable(record: Mapping, side: str, max_rel_spread: float, max_age_days) -> bool:
    flag_key = f"{side}_iv_reliable"
    if flag_key in record:
        if not record.get(flag_key):
            return False
    iv = to_decimal_iv(record.get(f"{side}_iv"))
    if iv is None:
        return False
    bid = _finite(record.get(f"{side}_bid"))
    ask = _finite(record.get(f"{side}_ask"))
    if (bid is not None or ask is not None):
        if bid is None or ask is None or bid <= 0 or ask <= 0 or ask < bid:
            return False
        mid = (bid + ask) / 2.0
        if mid <= 0:
            return False
        if (ask - bid) / mid > max_rel_spread + 1e-12:
            return False
    age = _finite(record.get(f"{side}_iv_age_days"))
    if max_age_days is not None and age is not None and age > max_age_days + 1e-9:
        return False
    return True


def _reliable_iv(record: Mapping, side: str, max_rel_spread: float, max_age_days) -> Optional[float]:
    if not _quote_reliable(record, side, max_rel_spread, max_age_days):
        return None
    return to_decimal_iv(record.get(f"{side}_iv"))


def _delta_from_record(record: Mapping, side: str, spot, forward, t_years, r, q, iv) -> Optional[float]:
    key = f"{side}_delta"
    explicit = _finite(record.get(key))
    if explicit is not None:
        if side == "call":
            return explicit if explicit > 0 else None
        return abs(explicit) if explicit < 0 else explicit
    strike = _finite(record.get("strike"))
    if strike is None or strike <= 0 or iv is None or t_years is None or t_years <= 0:
        return None
    if spot is not None and spot > 0:
        delta = bs_delta(spot, strike, iv, t_years, side, r=r, q=q)
    else:
        fwd = _finite(forward)
        if fwd is None or fwd <= 0:
            return None
        root_t = math.sqrt(t_years)
        d1 = (math.log(fwd / strike) + 0.5 * iv * iv * t_years) / (iv * root_t)
        delta = norm_cdf(d1) if side == "call" else norm_cdf(d1) - 1.0
    if delta is None:
        return None
    return abs(delta)


def _smile_points(records, forward, t_years, r=0.0, q=0.0, spot=None,
                  max_rel_spread=DEFAULT_MAX_REL_SPREAD, max_age_days=None):
    calls: List[Tuple[float, float]] = []
    puts: List[Tuple[float, float]] = []
    call_curve: List[Tuple[float, float]] = []
    put_curve: List[Tuple[float, float]] = []
    for record in records or []:
        if not isinstance(record, Mapping):
            continue
        strike = _finite(record.get("strike"))
        if strike is None or strike <= 0:
            continue
        for side, delta_points, curve_points in (
            ("call", calls, call_curve),
            ("put", puts, put_curve),
        ):
            iv = _reliable_iv(record, side, max_rel_spread, max_age_days)
            if iv is None:
                continue
            delta = _delta_from_record(record, side, spot, forward, t_years, r, q, iv)
            if delta is not None and 0 < delta < 1:
                delta_points.append((delta, iv))
            fwd = _finite(forward)
            if fwd is not None and fwd > 0:
                curve_points.append((math.log(strike / fwd), iv))
    return calls, puts, _normalize_curve(call_curve), _normalize_curve(put_curve)


def infer_forward(records, t_years, *, spot=None, r=0.0, q=0.0,
                  max_rel_spread=DEFAULT_MAX_REL_SPREAD) -> Optional[float]:
    """Forward por paridade put-call, com fallback explícito para o spot."""
    if t_years is None or t_years <= 0:
        return None
    estimates = []
    growth = math.exp((r - q) * t_years)
    for record in records or []:
        if not isinstance(record, Mapping):
            continue
        strike = _finite(record.get("strike"))
        if strike is None or strike <= 0:
            continue
        call_bid = _finite(record.get("call_bid"))
        call_ask = _finite(record.get("call_ask"))
        put_bid = _finite(record.get("put_bid"))
        put_ask = _finite(record.get("put_ask"))
        if None in (call_bid, call_ask, put_bid, put_ask):
            continue
        if call_bid <= 0 or call_ask <= 0 or put_bid <= 0 or put_ask <= 0:
            continue
        if call_ask < call_bid or put_ask < put_bid:
            continue
        call_mid = (call_bid + call_ask) / 2.0
        put_mid = (put_bid + put_ask) / 2.0
        if call_mid <= 0 or put_mid <= 0:
            continue
        if (call_ask - call_bid) / call_mid > max_rel_spread + 1e-12:
            continue
        if (put_ask - put_bid) / put_mid > max_rel_spread + 1e-12:
            continue
        estimates.append(strike + math.exp(r * t_years) * (call_mid - put_mid))
    if estimates:
        forward = _median(estimates)
        if forward is not None and forward > 0:
            return forward
    if spot is not None and _finite(spot) and float(spot) > 0:
        return float(spot) * growth
    return None


def compute_expiry_metrics(
    records,
    *,
    forward=None,
    t_years=None,
    r=0.0,
    q=0.0,
    spot=None,
    atm_iv=None,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
    max_age_days=None,
    target_delta=0.25,
) -> Dict[str, Any]:
    """Métricas de sorriso de um vencimento: ATM, RR25, BF25 e movimento."""
    t = _finite(t_years)
    result: Dict[str, Any] = {
        "available": False,
        "forward": _finite(forward),
        "t_years": t,
        "atm_iv": None,
        "call_25_iv": None,
        "put_25_iv": None,
        "rr25": None,
        "bf25": None,
        "rr25_pp": None,
        "bf25_pp": None,
        "expected_move": None,
        "reason": None,
        "warnings": [],
    }
    if t is None or t <= 0:
        result["reason"] = "prazo_invalido"
        return result
    fwd = _finite(forward)
    if fwd is None:
        fwd = infer_forward(records, t, spot=spot, r=r, q=q)
        result["forward"] = fwd
    if fwd is None or fwd <= 0:
        result["reason"] = "forward_indisponivel"
        return result

    calls, puts, call_curve, put_curve = _smile_points(
        records, fwd, t, r=r, q=q, spot=spot,
        max_rel_spread=max_rel_spread, max_age_days=max_age_days,
    )
    call_25 = interpolate_iv_by_delta(calls, target_delta)
    put_25 = interpolate_iv_by_delta(puts, target_delta)

    atm = to_decimal_iv(atm_iv) if atm_iv is not None else None
    if atm is None:
        c_atm = _interpolate_linear(call_curve, 0.0)
        p_atm = _interpolate_linear(put_curve, 0.0)
        if c_atm is not None and p_atm is not None:
            atm = (c_atm + p_atm) / 2.0
        elif c_atm is not None:
            atm = c_atm
        elif p_atm is not None:
            atm = p_atm

    metrics = rr25_bf25_from_ivs(call_25, put_25, atm)
    result.update({
        "atm_iv": atm,
        "call_25_iv": call_25,
        "put_25_iv": put_25,
        "rr25": metrics["rr25"],
        "bf25": metrics["bf25"],
        "rr25_pp": metrics["rr25_pp"],
        "bf25_pp": metrics["bf25_pp"],
        "available": metrics["available"],
        "reason": metrics["reason"],
    })
    if atm is not None:
        result["expected_move"] = expected_move(spot if spot is not None else fwd, atm, t)
    elif not metrics["available"]:
        result["reason"] = metrics["reason"]
    return result


def expected_move(spot, atm_iv, t_years) -> Dict[str, Any]:
    """Movimento aproximado de 1 desvio-padrão: S × IV_ATM × √T.

    Não é intervalo garantido nem probabilidade; apenas escala aproximada.
    """
    s = _finite(spot)
    iv = to_decimal_iv(atm_iv)
    t = _finite(t_years)
    if s is None or s <= 0 or iv is None or t is None or t < 0:
        return {
            "available": False,
            "abs": None,
            "pct": None,
            "pct_points": None,
            "formula": "S * IV_ATM * sqrt(T)",
            "note": "Movimento aproximado de 1 desvio-padrão; não é intervalo garantido.",
        }
    pct = iv * math.sqrt(t)
    return {
        "available": True,
        "abs": s * pct,
        "pct": pct,
        "pct_points": pct * 100.0,
        "formula": "S * IV_ATM * sqrt(T)",
        "note": "Movimento aproximado de 1 desvio-padrão; não é intervalo garantido.",
    }


# ═══════════════════════════════════════════════════════════════════════════════
# 3. SESSÃO, ESTRUTURA A TERMO E PAINEL HISTÓRICO
# ═══════════════════════════════════════════════════════════════════════════════

_FILENAME_TAG_RE = re.compile(r"\((\d{1,2})(?:pos|pre)?([a-z]{3})\)", re.IGNORECASE)
_FILENAME_EXPIRY_RE = re.compile(r"^venc\s+(.+?)\s+fechamento", re.IGNORECASE)


def _is_primary_close_file(filename: str) -> bool:
    lower = filename.lower()
    return (
        lower.endswith(".csv")
        and "fechamento" in lower
        and "volume" not in lower
        and " copy" not in lower
    )


def _expiry_label_from_filename(filename: str) -> str:
    match = _FILENAME_EXPIRY_RE.match(os.path.basename(filename))
    if not match:
        return ""
    return match.group(1).replace("_", " ").strip()


def _expiry_type(label: str) -> str:
    match = re.search(r"\bW([1-5])\b", str(label).upper())
    if match:
        return f"Semanal W{match.group(1)}"
    if re.search(r"mensal", str(label), re.IGNORECASE):
        return "Mensal"
    return "Outro"


def load_option_session(data_dir: str, session_date) -> List[Dict[str, Any]]:
    """Carrega os vencimentos de uma sessão a partir dos CSVs de fechamento.

    Retorna uma lista ordenada por prazo com ``label``, ``expiry_date``,
    ``t_years`` e ``records`` (IVs já em decimal). Não grava nada.
    """
    session = _as_date(session_date)
    if not session or not data_dir or not os.path.isdir(data_dir):
        return []
    expiries: Dict[str, Dict[str, Any]] = {}
    for filename in sorted(os.listdir(data_dir)):
        if not _is_primary_close_file(filename):
            continue
        tag_match = _FILENAME_TAG_RE.search(filename)
        if not tag_match:
            continue
        tag = f"{int(tag_match.group(1))}{tag_match.group(2).lower()}"
        tag_iso = tag_to_iso_nearest(tag, session)
        if tag_iso != session.isoformat():
            continue
        label = _expiry_label_from_filename(filename)
        if not label:
            continue
        exp_iso = expiry_label_to_iso_nearest(label, session)
        if not exp_iso:
            continue
        exp_date = date.fromisoformat(exp_iso)
        days = (exp_date - session).days
        if days <= 0:
            continue
        path = os.path.join(data_dir, filename)
        try:
            rows = parse_b3_close_csv(
                path, merge_volume=False, ref_date=session.isoformat()
            )
        except OSError:
            rows = []
        records = []
        for row in rows:
            strike = _finite(row.get("strike"))
            if strike is None or strike <= 0:
                continue
            call_ticker = (row.get("call_ticker") or "").strip()
            put_ticker = (row.get("put_ticker") or "").strip()
            if (call_ticker or put_ticker) and not matches_expiry_label(
                call_ticker, put_ticker, label
            ):
                continue
            normalized = dict(row)
            normalized["strike"] = strike
            normalized["call_iv"] = to_decimal_iv(row.get("call_iv"), percent=True)
            normalized["put_iv"] = to_decimal_iv(row.get("put_iv"), percent=True)
            records.append(normalized)
        records.sort(key=lambda rec: rec["strike"])
        current = expiries.get(label)
        if current is None or len(records) > len(current["records"]):
            expiries[label] = {
                "label": label,
                "expiry_date": exp_iso,
                "expiry_type": _expiry_type(label),
                "t_years": days / DAYS_PER_YEAR,
                "records": records,
            }
    return sorted(expiries.values(), key=lambda item: (item["t_years"], item["label"]))


def _curve_for_records(records, forward, t_years, *, r=0.0, q=0.0, spot=None,
                       max_rel_spread=DEFAULT_MAX_REL_SPREAD, max_age_days=None):
    calls, puts, call_curve, put_curve = _smile_points(
        records, forward, t_years, r=r, q=q, spot=spot,
        max_rel_spread=max_rel_spread, max_age_days=max_age_days,
    )
    # Curva combinada por log(K/F): média de call/put disponíveis no strike.
    combined: Dict[float, List[float]] = {}
    for m, iv in call_curve + put_curve:
        combined.setdefault(round(m, 12), []).append(iv)
    curve = sorted((m, sum(vals) / len(vals)) for m, vals in combined.items())
    return calls, puts, curve


def analyze_session_chain(
    expiries,
    *,
    session_date,
    spot=None,
    r=0.0,
    q=0.0,
    max_rel_spread=DEFAULT_MAX_REL_SPREAD,
) -> Dict[str, Any]:
    """Monta o painel de termo, RR25/BF25 e movimento esperado de uma sessão."""
    session = _as_date(session_date)
    warnings: List[str] = []
    rows: List[Dict[str, Any]] = []
    curves: List[Tuple[Dict[str, Any], List[Tuple[float, float]]]] = []

    for entry in expiries or []:
        label = str(entry.get("label") or "").strip()
        expiry_date = _as_date(entry.get("expiry_date"))
        t = _finite(entry.get("t_years"))
        if t is None and session and expiry_date:
            t = (expiry_date - session).days / DAYS_PER_YEAR
        if t is None or t <= 0:
            warnings.append(f"{label or 'vencimento'}: prazo inválido ou vencido.")
            continue
        records = entry.get("records") or []
        forward = _finite(entry.get("forward"))
        if forward is None:
            forward = infer_forward(records, t, spot=spot, r=r, q=q)
        metrics = compute_expiry_metrics(
            records,
            forward=forward,
            t_years=t,
            r=r,
            q=q,
            spot=spot,
            atm_iv=entry.get("atm_iv"),
            max_rel_spread=max_rel_spread,
        )
        metrics["label"] = label
        metrics["expiry_date"] = expiry_date.isoformat() if expiry_date else entry.get("expiry_date")
        metrics["expiry_type"] = entry.get("expiry_type") or _expiry_type(label)
        metrics["warnings"] = list(metrics.get("warnings") or [])
        rows.append(metrics)
        fwd = metrics.get("forward")
        if fwd is not None and fwd > 0:
            _, _, curve = _curve_for_records(
                records, fwd, t, r=r, q=q, spot=spot,
                max_rel_spread=max_rel_spread,
            )
            if curve:
                curves.append((metrics, curve))

    rows.sort(key=lambda item: (item.get("t_years") or 0.0, item.get("label") or ""))
    forward_vols = []
    for (near_row, near_curve), (far_row, far_curve) in zip(curves, curves[1:]):
        t1 = near_row.get("t_years")
        t2 = far_row.get("t_years")
        pair = forward_volatility_curve(near_curve, far_curve, t1, t2)
        detail = {
            "from_label": near_row.get("label"),
            "to_label": far_row.get("label"),
            "t_near": t1,
            "t_far": t2,
            "available": pair["available"],
            "forward_vol": pair["forward_vol"],
            "forward_vol_atm": pair.get("forward_vol_atm"),
            "forward_vol_pp": to_pp(pair["forward_vol"]),
            "forward_vol_atm_pp": to_pp(pair.get("forward_vol_atm")),
            "points": pair["points"],
            "warnings": pair["warnings"],
            "reason": pair.get("reason"),
        }
        if pair["warnings"]:
            warnings.extend(pair["warnings"])
        forward_vols.append(detail)

    front = next((row for row in rows if row.get("available")), None)
    expected = front.get("expected_move") if front else None
    if expected is None:
        for row in rows:
            if row.get("atm_iv") is not None:
                base = spot if spot is not None else row.get("forward")
                expected = expected_move(base, row.get("atm_iv"), row.get("t_years"))
                break

    return {
        "available": any(row.get("available") for row in rows),
        "session_date": session.isoformat() if session else None,
        "spot": _finite(spot),
        "expiries": rows,
        "forward_vols": forward_vols,
        "expected_move": expected,
        "warnings": warnings,
    }


def constant_maturity_iv(expiry_points, target_t_years) -> Optional[float]:
    """IV ATM a prazo constante por interpolação linear em T (sem extrapolar)."""
    target = _finite(target_t_years)
    if target is None or target < 0:
        return None
    points: Dict[float, List[float]] = {}
    for item in expiry_points or []:
        if isinstance(item, Mapping):
            t = _finite(item.get("t_years", item.get("t", item.get("T"))))
            iv = to_decimal_iv(item.get("atm_iv", item.get("iv")))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            t = _finite(item[0])
            iv = to_decimal_iv(item[1])
        else:
            continue
        if t is None or t <= 0 or iv is None:
            continue
        points.setdefault(round(t, 12), []).append(iv)
    if not points:
        return None
    ordered = sorted((t, sum(vals) / len(vals)) for t, vals in points.items())
    if target < ordered[0][0] - 1e-12 or target > ordered[-1][0] + 1e-12:
        return None
    return _interpolate_linear(ordered, target)


def realized_volatility(prices, *, annualization=TRADING_DAYS_PER_YEAR) -> Optional[float]:
    """Volatilidade realizada anualizada de uma sequência de preços."""
    values = []
    if isinstance(prices, Mapping):
        items = sorted(_as_dict_date_series(prices).items())
        values = [v for _, v in items if v > 0]
    else:
        for raw in prices or []:
            value = _finite(raw)
            if value is not None and value > 0:
                values.append(value)
    if len(values) < 3:
        return None
    returns = [math.log(values[i] / values[i - 1]) for i in range(1, len(values))]
    if len(returns) < 2:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    if variance <= 0:
        return None
    return math.sqrt(variance * annualization)


def realized_volatility_between(
    prices,
    start_date,
    end_date,
    *,
    annualization=TRADING_DAYS_PER_YEAR,
) -> Optional[float]:
    """Volatilidade realizada entre duas datas usando somente preços do intervalo."""
    start = _as_date(start_date)
    end = _as_date(end_date)
    if start is None or end is None or end <= start:
        return None
    series = _as_dict_date_series(prices)
    window = [value for day, value in sorted(series.items()) if start <= day <= end and value > 0]
    if len(window) < 3:
        return None
    return realized_volatility(window, annualization=annualization)


def current_iv_minus_realized(
    iv_current,
    prices,
    as_of=None,
    *,
    window=20,
    annualization=TRADING_DAYS_PER_YEAR,
) -> Dict[str, Any]:
    """Diferencial corrente IV − volatilidade realizada passada (não é prêmio histórico)."""
    iv = to_decimal_iv(iv_current)
    as_of_date = _as_date(as_of)
    series = _as_dict_date_series(prices)
    if as_of_date is not None:
        series = {d: v for d, v in series.items() if d <= as_of_date}
    ordered = sorted(series.items())
    if window and window > 0:
        ordered = ordered[-(int(window) + 1):]
    closes = [v for _, v in ordered if v > 0]
    rv = realized_volatility(closes, annualization=annualization)
    result = {
        "available": False,
        "iv": iv,
        "realized_vol": rv,
        "vol_diff": None,
        "vol_diff_pp": None,
        "variance_diff": None,
        "window": int(window) if window else None,
        "sessions": len(closes),
        "as_of": as_of_date.isoformat() if as_of_date else None,
        "reason": None,
    }
    if iv is None:
        result["reason"] = "iv_indisponivel"
        return result
    if rv is None:
        result["reason"] = "historico_insuficiente"
        return result
    result.update({
        "available": True,
        "vol_diff": iv - rv,
        "vol_diff_pp": (iv - rv) * 100.0,
        "variance_diff": iv * iv - rv * rv,
    })
    return result


def historical_variance_premium(
    samples,
    prices,
    *,
    ref_date=None,
    annualization=TRADING_DAYS_PER_YEAR,
) -> Dict[str, Any]:
    """Prêmio histórico de variância implícita menos realizada subsequente.

    Cada amostra deve trazer ``date``, ``implied_vol`` (decimal) e
    ``expiry_date`` ou ``tenor_days``. Só entra no cálculo se o vencimento já
    ocorreu até ``ref_date``; amostras ainda não maturadas ficam pendentes.
    """
    ref = _as_date(ref_date)
    prices_series = _as_dict_date_series(prices)
    if ref is not None:
        prices_series = {d: v for d, v in prices_series.items() if d <= ref}
    rows = []
    pending = 0
    skipped = 0
    reasons = {}
    for sample in samples or []:
        if not isinstance(sample, Mapping):
            continue
        sample_date = _as_date(sample.get("date"))
        iv = to_decimal_iv(sample.get("implied_vol", sample.get("iv")))
        maturity = _as_date(sample.get("expiry_date"))
        if maturity is None and sample_date and sample.get("tenor_days") is not None:
            days = _finite(sample.get("tenor_days"))
            if days and days > 0:
                maturity = sample_date + timedelta(days=int(round(days)))
        if sample_date is None or iv is None or maturity is None:
            skipped += 1
            reasons["amostra_incompleta"] = reasons.get("amostra_incompleta", 0) + 1
            continue
        if ref is not None and sample_date > ref:
            continue
        if ref is not None and maturity > ref:
            pending += 1
            continue
        rv = realized_volatility_between(
            prices_series, sample_date, maturity, annualization=annualization
        )
        if rv is None:
            skipped += 1
            reasons["precos_insuficientes"] = reasons.get("precos_insuficientes", 0) + 1
            continue
        rows.append({
            "date": sample_date.isoformat(),
            "expiry_date": maturity.isoformat(),
            "implied_vol": iv,
            "realized_vol": rv,
            "variance_premium": iv * iv - rv * rv,
            "vol_premium": iv - rv,
        })
    result = {
        "available": bool(rows),
        "count": len(rows),
        "pending": pending,
        "skipped": skipped,
        "mean_variance_premium": (
            sum(row["variance_premium"] for row in rows) / len(rows) if rows else None
        ),
        "mean_vol_premium": (
            sum(row["vol_premium"] for row in rows) / len(rows) if rows else None
        ),
        "samples": rows,
        "skipped_reasons": reasons,
        "reason": None,
    }
    if not rows:
        result["reason"] = "aguardando_maturacao" if pending else "sem_amostras_maturadas"
    return result


def correlation_spot_vs_iv(
    spot_series,
    iv_series,
    *,
    windows=(20, 60),
    ref_date=None,
) -> Dict[str, Any]:
    """Correlação entre retornos logarítmicos do spot e ΔIV ATM.

    As janelas usam os últimos N pares completos (retorno e mudança de IV nas
    mesmas datas). Série constante ou variância zero resulta em N/D.
    """
    ref = _as_date(ref_date)
    spots = _as_dict_date_series(spot_series)
    ivs = _as_dict_date_series(iv_series)
    if ref is not None:
        spots = {d: v for d, v in spots.items() if d <= ref}
        ivs = {d: v for d, v in ivs.items() if d <= ref}
    common = sorted(d for d in set(spots) & set(ivs) if spots[d] > 0 and ivs[d] > 0)
    pairs = []
    for prev, curr in zip(common, common[1:]):
        if spots[prev] <= 0 or spots[curr] <= 0:
            continue
        pairs.append((
            math.log(spots[curr] / spots[prev]),
            ivs[curr] - ivs[prev],
            curr,
        ))
    out_windows: Dict[int, Dict[str, Any]] = {}
    for window in windows:
        size = int(window)
        info = {
            "window": size,
            "available": False,
            "corr": None,
            "count": len(pairs),
            "reason": None,
        }
        if len(pairs) < size:
            info["reason"] = "pares_insuficientes"
            out_windows[size] = info
            continue
        selected = pairs[-size:]
        xs = [p[0] for p in selected]
        ys = [p[1] for p in selected]
        mean_x = sum(xs) / size
        mean_y = sum(ys) / size
        var_x = sum((x - mean_x) ** 2 for x in xs) / size
        var_y = sum((y - mean_y) ** 2 for y in ys) / size
        if var_x <= 1e-18 or var_y <= 1e-18:
            info["reason"] = "serie_constante"
            out_windows[size] = info
            continue
        cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / size
        corr = cov / math.sqrt(var_x * var_y)
        corr = max(-1.0, min(1.0, corr))
        info.update({"available": True, "corr": corr})
        out_windows[size] = info
    return {
        "available": any(item["available"] for item in out_windows.values()),
        "windows": out_windows,
        "pairs": len(pairs),
        "common_dates": len(common),
        "ref_date": ref.isoformat() if ref else None,
    }


def iv_rank_365(
    iv_series,
    *,
    ref_date=None,
    lookback_days=DEFAULT_LOOKBACK_DAYS,
    min_prior=DEFAULT_MIN_PRIOR_SESSIONS,
) -> Dict[str, Any]:
    """IV Rank de 365 dias com mínimo de 20 sessões anteriores comparáveis.

    Quando ``ref_date`` é informado, exige uma IV observada exatamente nessa
    data de referência: nunca promove o último valor antigo a "atual".
    """
    ref = _as_date(ref_date)
    series = {d: to_decimal_iv(v) for d, v in _as_dict_date_series(iv_series).items()}
    series = {d: v for d, v in series.items() if v is not None}
    if ref is not None:
        series = {d: v for d, v in series.items() if d <= ref}
    result = {
        "available": False,
        "value": None,
        "current": None,
        "min": None,
        "max": None,
        "prior_count": 0,
        "window_days": int(lookback_days),
        "min_prior": int(min_prior),
        "current_date": None,
        "reason": None,
    }
    if not series:
        result["reason"] = "sem_dados"
        return result
    current_date = max(series)
    if ref is not None and current_date != ref:
        result["current_date"] = current_date.isoformat()
        result["reason"] = "sem_iv_na_data_de_referencia"
        return result
    current = series[current_date]
    start = current_date - timedelta(days=int(lookback_days))
    prior = [
        value for day, value in series.items()
        if start <= day < current_date and value is not None
    ]
    result.update({
        "current_date": current_date.isoformat(),
        "current": current,
        "prior_count": len(prior),
    })
    if len(prior) < int(min_prior):
        result["reason"] = "sessoes_anteriores_insuficientes"
        return result
    values = prior + [current]
    low, high = min(values), max(values)
    result["min"] = low
    result["max"] = high
    if high - low <= 1e-12:
        result["reason"] = "serie_constante"
        return result
    result["value"] = (current - low) / (high - low) * 100.0
    result["available"] = True
    return result


def _normalize_expiry_points_for_date(day: date, points) -> List[Dict[str, float]]:
    """Normaliza pontos de um dia para ``[{t_years, atm_iv}]`` válidos."""
    converted: List[Dict[str, float]] = []
    seen: Dict[float, List[float]] = {}
    for point in points or []:
        if isinstance(point, Mapping):
            t = _finite(point.get("t_years", point.get("t", point.get("T"))))
            if t is None:
                exp_day = _as_date(point.get("expiry_date"))
                if exp_day:
                    t = (exp_day - day).days / DAYS_PER_YEAR
            iv = to_decimal_iv(point.get("atm_iv", point.get("iv")))
        elif isinstance(point, (tuple, list)) and len(point) >= 2:
            t = _finite(point[0])
            iv = to_decimal_iv(point[1])
        else:
            continue
        if t is None or t <= 0 or iv is None:
            continue
        seen.setdefault(round(t, 12), []).append(iv)
    for t in sorted(seen):
        vals = seen[t]
        converted.append({"t_years": t, "atm_iv": sum(vals) / len(vals)})
    return converted


def select_constant_maturity(
    expiry_points_by_date,
    ref_date,
    *,
    target_days=30,
) -> Dict[str, Any]:
    """Escolhe o prazo constante efetivo a partir dos pontos observados em D.

    Alvo padrão 30d. Se a IV ATM a 30d não existir/for interpolável em D
    (por exemplo, a cadeia de 17/12/2026 termina em 29d), usa o prazo menor
    disponível mais próximo em D e informa explicitamente o rótulo e o motivo.
    Nunca extrapola prazos nem usa valor antigo como atual.
    """
    ref = _as_date(ref_date)
    requested = int(target_days)
    target_t = float(requested) / DAYS_PER_YEAR
    base = {
        "requested_days": requested,
        "effective_days": requested,
        "requested_t_years": target_t,
        "effective_t_years": target_t,
        "label": f"{requested}d",
        "fallback_used": False,
        "reason": None,
        "available_at_ref": False,
        "ref_points": 0,
        "ref_date": ref.isoformat() if ref else None,
    }
    if ref is None:
        base["reason"] = "data_de_referencia_ausente"
        return base
    by_day: Dict[date, List[Any]] = {}
    for raw_day, points in (expiry_points_by_date or {}).items():
        day = _as_date(raw_day)
        if day is None:
            continue
        by_day[day] = points
    ref_points = _normalize_expiry_points_for_date(ref, by_day.get(ref) or [])
    base["ref_points"] = len(ref_points)
    if not ref_points:
        base["reason"] = "sem_pontos_de_iv_em_D"
        return base
    at_target = constant_maturity_iv(ref_points, target_t)
    if at_target is not None:
        base.update({
            "available_at_ref": True,
            "label": f"{requested}d (alvo constante em D)",
        })
        return base
    shorter = [p for p in ref_points if p["t_years"] < target_t - 1e-12]
    if not shorter:
        base["reason"] = "sem_prazo_menor_disponivel_em_D"
        return base
    chosen = max(shorter, key=lambda p: p["t_years"])
    effective_days = max(1, int(round(chosen["t_years"] * DAYS_PER_YEAR)))
    effective_t = effective_days / DAYS_PER_YEAR
    base.update({
        "effective_days": effective_days,
        "effective_t_years": effective_t,
        "label": (
            f"{effective_days}d (prazo menor disponível mais próximo em D; "
            f"alvo {requested}d)"
        ),
        "fallback_used": True,
        "reason": "prazo_alvo_nao_disponivel_em_D",
        "available_at_ref": True,
    })
    return base


def reconstruct_historical_expiry_points(
    data_dir: str,
    spot_series,
    *,
    ref_date=None,
    lookback_days=DEFAULT_LOOKBACK_DAYS,
    session_loader=None,
    chain_analyzer=None,
    r=0.0,
    q=0.0,
) -> Dict[str, Any]:
    """Reconstrói pontos de IV ATM por sessão a partir dos CSVs de fechamento.

    Usa ``load_option_session`` + ``analyze_session_chain`` em cada data com
    spot histórico disponível dentro da janela ``(D - lookback_days, D]``.
    Não há lookahead: datas/sessões futuras são descartadas antes de ler os
    CSVs e ``spot`` de cada sessão é o fechamento observado daquela data.
    Somente IV ATM efetivamente calculada da cadeia entra nos pontos; zeros,
    ausências e IV imputada não são preenchidos.
    """
    spots = _as_dict_date_series(spot_series)
    ref = _as_date(ref_date)
    if ref is None and spots:
        ref = max(spots)
    loader = session_loader or load_option_session
    analyzer = chain_analyzer or analyze_session_chain
    meta: Dict[str, Any] = {
        "ref_date": ref.isoformat() if ref else None,
        "window_start": None,
        "lookback_days": int(lookback_days),
        "sessions_considered": 0,
        "sessions_with_chain": 0,
        "sessions_with_atm_iv": 0,
        "sessions_without_atm_iv": 0,
        "source": "csv_option_sessions",
        "lookahead_used": False,
        "imputed_iv_used": False,
        "warnings": [],
    }
    points_by_date: Dict[str, List[Dict[str, float]]] = {}
    if ref is None:
        meta["warnings"].append("Data de referência e spots históricos ausentes.")
        return {"points_by_date": points_by_date, **meta}
    start = ref - timedelta(days=int(lookback_days))
    meta["window_start"] = start.isoformat()
    spots = {
        d: v for d, v in spots.items()
        if start < d <= ref and v is not None and v > 0
    }
    # Os nomes dos CSVs não trazem ano. Resolva cada tag uma vez, com a
    # mesma referência de data usada pelo backtest, antes de consultar preços.
    if session_loader is None:
        available_dates = set()
        for filename in os.listdir(data_dir) if data_dir and os.path.isdir(data_dir) else ():
            match = _FILENAME_TAG_RE.search(filename)
            if not match or not _is_primary_close_file(filename):
                continue
            try:
                file_day = date.fromtimestamp(os.path.getmtime(os.path.join(data_dir, filename)))
            except OSError:
                continue
            tag = f"{int(match.group(1))}{match.group(2).lower()}"
            available_dates.add(_as_date(tag_to_iso_nearest(tag, file_day)))
        spots = {day: value for day, value in spots.items() if day in available_dates}
    for day in sorted(spots):
        meta["sessions_considered"] += 1
        expiries = loader(data_dir, day)
        if not expiries:
            continue
        meta["sessions_with_chain"] += 1
        try:
            panel = analyzer(
                expiries,
                session_date=day.isoformat(),
                spot=spots[day],
                r=r,
                q=q,
            )
        except Exception as exc:  # sessão problemática não contamina a série
            meta["warnings"].append(f"{day.isoformat()}: falha ao analisar cadeia ({exc})")
            continue
        points: List[Dict[str, float]] = []
        for row in (panel or {}).get("expiries") or []:
            if not isinstance(row, Mapping):
                continue
            iv = to_decimal_iv(row.get("atm_iv"))
            t = _finite(row.get("t_years"))
            if iv is not None and t is not None and t > 0:
                points.append({"t_years": t, "atm_iv": iv})
        if points:
            points.sort(key=lambda item: (item["t_years"], item["atm_iv"]))
            points_by_date[day.isoformat()] = points
            meta["sessions_with_atm_iv"] += 1
        else:
            meta["sessions_without_atm_iv"] += 1
    return {"points_by_date": points_by_date, **meta}


def build_historical_volatility_panel(
    expiry_points_by_date,
    spot_series,
    *,
    ref_date=None,
    target_days=30,
    windows=(20, 60),
    min_prior=DEFAULT_MIN_PRIOR_SESSIONS,
) -> Dict[str, Any]:
    """Consolida IV ATM a prazo constante, IV Rank, correlação e prêmios.

    ``expiry_points_by_date`` mapeia data → lista de ``{t_years, atm_iv}``
    (ou ``{expiry_date, atm_iv}``). Somente dados até ``ref_date`` entram.
    O prazo alvo é 30d; se indisponível em D, usa o prazo menor disponível
    mais próximo em D e recalcula toda a série nesse mesmo prazo, com rótulo
    explícito. O valor corrente só existe se houver IV constante em D.
    """
    ref = _as_date(ref_date)
    requested_days = int(target_days)
    target_t = float(requested_days) / DAYS_PER_YEAR

    # 1) Normaliza todos os pontos até D antes de escolher o prazo efetivo.
    raw_by_day: Dict[date, List[Any]] = {}
    for raw_day, points in (expiry_points_by_date or {}).items():
        day = _as_date(raw_day)
        if day is None or (ref is not None and day > ref):
            continue
        raw_by_day[day] = points
    selection_ref = ref or (max(raw_by_day) if raw_by_day else None)
    selection = select_constant_maturity(
        raw_by_day, selection_ref, target_days=requested_days
    )
    effective_days = int(selection["effective_days"])
    effective_t = float(selection["effective_t_years"])
    maturity_label = selection["label"]

    # 2) Recalcula toda a série no MESMO prazo efetivo, sem imputar ausências.
    iv_by_date: Dict[date, float] = {}
    normalized_points: List[Dict[str, Any]] = []
    for day in sorted(raw_by_day):
        converted = _normalize_expiry_points_for_date(day, raw_by_day[day])
        if not converted:
            continue
        cm_iv = constant_maturity_iv(converted, effective_t)
        if cm_iv is not None:
            iv_by_date[day] = cm_iv
            normalized_points.append({
                "date": day.isoformat(),
                "implied_vol": cm_iv,
                "tenor_days": effective_days,
            })

    spots = _as_dict_date_series(spot_series)
    if ref is not None:
        spots = {d: v for d, v in spots.items() if d <= ref}
    as_of = ref
    current_iv = iv_by_date.get(as_of) if as_of is not None else None
    if as_of is None and iv_by_date:
        as_of = max(iv_by_date)
        current_iv = iv_by_date[as_of]

    maturity_info = dict(selection)
    maturity_info["label"] = maturity_label
    return {
        "target_days": effective_days,
        "requested_target_days": requested_days,
        "effective_target_days": effective_days,
        "constant_maturity_label": maturity_label,
        "maturity": maturity_info,
        "ref_date": ref.isoformat() if ref else None,
        "constant_maturity_iv": current_iv,
        "current_available": current_iv is not None,
        "current_reason": None if current_iv is not None else "sem_iv_constante_em_D",
        "sessions": len(iv_by_date),
        "iv_origin": "observed_session_chain_atm_iv",
        "imputed_iv_used": False,
        "lookahead_used": False,
        "iv_series": {d.isoformat(): v for d, v in sorted(iv_by_date.items())},
        "iv_rank": iv_rank_365(iv_by_date, ref_date=as_of, min_prior=min_prior),
        "correlation": correlation_spot_vs_iv(
            spots, iv_by_date, windows=windows, ref_date=as_of
        ),
        "variance_premium_historical": historical_variance_premium(
            normalized_points, spots, ref_date=as_of
        ),
        "current_iv_minus_realized": current_iv_minus_realized(
            current_iv, spots, as_of, window=20
        ),
    }


__all__ = [
    "DEFAULT_LOOKBACK_DAYS",
    "DEFAULT_MIN_PRIOR_SESSIONS",
    "DAYS_PER_YEAR",
    "TRADING_DAYS_PER_YEAR",
    "analyze_session_chain",
    "build_historical_volatility_panel",
    "compute_expiry_metrics",
    "constant_maturity_iv",
    "correlation_spot_vs_iv",
    "current_iv_minus_realized",
    "expected_move",
    "forward_vol",
    "forward_volatility",
    "forward_volatility_curve",
    "forward_volatility_detail",
    "historical_variance_premium",
    "infer_forward",
    "interpolate_iv_by_delta",
    "iv_rank_365",
    "load_option_session",
    "realized_volatility",
    "realized_volatility_between",
    "reconstruct_historical_expiry_points",
    "rr25_bf25_from_ivs",
    "select_constant_maturity",
    "to_decimal_iv",
]
