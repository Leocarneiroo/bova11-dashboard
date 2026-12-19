#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backtest cronológico das exposições do Diagnóstico 4D do BOVA11.

Protocolo pré-registrado em ``docs/validacao_exposicoes_4d.md``. O módulo é
somente de pesquisa: não altera ``data/``, ``history/``, ``output/`` nem os
módulos diários existentes.

Contratos públicos principais:

    apply_mask(session, pattern) -> (masked_session, masked_keys)
    reconstruct_session(...) -> {predictions, contexts}
    run_reconstruction_backtest(...) -> dict
    run_walkforward_backtest(...) -> dict
    run_backtest(...) -> dict
    render_report(results) -> str
    main(argv=None) -> int

Reutiliza os leitores, fórmulas e modelos existentes sem editá-los:
``bova11_ingest``, ``bova11_shared``, ``bova11_feature_build``,
``bova11_tex_dex_vex``, ``bova11_forecast_ledger`` e
``bova11_forecast_models``.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import random
import statistics
import sys
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_BASEDIR, ".."))
if _BASEDIR not in sys.path:
    sys.path.insert(0, _BASEDIR)

from bova11_expiry_family import finite_number  # noqa: E402
from bova11_feature_build import (  # noqa: E402
    atm_iv,
    build_session,
    _side_contribution,
)
from bova11_forecast_ledger import next_session  # noqa: E402
import bova11_forecast_models as forecast_models  # noqa: E402
from bova11_ingest import MAX_REL_SPREAD, ingest_session, reconcile_records  # noqa: E402
from bova11_shared import (  # noqa: E402
    bs_delta,
    bs_gamma,
    bs_theta_per_day,
    calc_gex_components,
    find_profile_roots,
    norm_cdf,
    tag_to_iso_nearest,
)
from bova11_skew_history import (  # noqa: E402
    extract_date_from_filename,
    is_primary_fechamento_file,
)
from bova11_tex_dex_vex import (  # noqa: E402
    DEFAULT_RATE,
    _bs_vega,
    derive_forward_from_rows,
    interpolate_profile_iv,
    build_spot_grid,
)

__all__ = [
    "BACKTEST_VERSION",
    "SEED",
    "MASK_PATTERNS",
    "IV_METHODS",
    "PRIMARY_METRICS",
    "discover_sessions",
    "load_price_history",
    "load_session",
    "leg_key",
    "apply_mask",
    "bs_price",
    "invert_iv",
    "local_interpolation_map",
    "term_variance_iv",
    "reconstruct_session",
    "reconstruct_greeks",
    "apply_predictions",
    "build_gex_profile",
    "nearest_root",
    "compare_flip",
    "summarize_leg_errors",
    "summarize_exposure_session",
    "compute_price_features",
    "build_walkforward_rows",
    "build_expiry_events",
    "session_folds",
    "fit_hmm2",
    "hmm_filter_probs",
    "fit_platt",
    "apply_platt",
    "fit_linear",
    "apply_linear",
    "block_bootstrap_ci",
    "promotion_decision",
    "evaluate_target",
    "run_reconstruction_backtest",
    "run_walkforward_backtest",
    "run_backtest",
    "render_preregistration",
    "render_report",
    "main",
]

DATA_DIR = os.path.join(_ROOT, "data")
PRICES_DEFAULT = os.path.join(_ROOT, "history", "prices", "bova11_2026-12-17.csv")
REPORT_DEFAULT = os.path.join(_ROOT, "docs", "validacao_exposicoes_4d.md")
RESULT_MARKER = "<!-- RESULTADOS -->"

BACKTEST_VERSION = "exposure-backtest-v1"
METHOD_VERSIONS: Dict[str, str] = {
    "prior": "iv-prior-exact-v1",
    "interpolation": "iv-local-interp-r5-v1",
    "combined": "iv-combined-bisect-r5-term-prior-v1",
    "hmm": "hmm2-gauss-diag-em-v1",
    "forecast_models": ",".join(
        f"{name}:{version}" for name, version in forecast_models.MODEL_SPECS
    ),
}
SEED = 42
MASK_PATTERNS: Tuple[str, ...] = ("isolated", "strikes", "expiry", "pattern_17_12")
IV_METHODS: Tuple[str, ...] = ("prior", "interpolation", "combined")
MAX_STRIKE_GAP = 5.0
TERM_SURFACE_GAP = 10.0
MIN_FLIP_COVERAGE = 0.50
PRICE_SPOT_TOLERANCE = 1e-9

PRIMARY_METRICS: Dict[str, str] = {
    "volatilidade_futura": "MAE",
    "continuacao_reversao": "Brier",
    "movimento_apos_flip": "MAE",
    "parede_no_vencimento": "Brier",
}

WALK_FORWARD = {
    "min_train": 60,
    "calibration": 20,
    "test_step": 15,
    "bootstrap_block": 5,
    "bootstrap_samples": 1000,
    "bootstrap_seed": 42,
    "cutoff": "2026-12-17",
    "hmm_min_convergence": 0.80,
    "hmm_min_ordered": 0.80,
}

_SIDES = ("call", "put")
_GREEKS = ("gamma", "delta", "vega", "theta")
_METRICS = ("gex", "dex", "vex", "tex")


# ─────────────────────────────────────────────────────────────────────────────
# Utilidades numéricas e de data
# ─────────────────────────────────────────────────────────────────────────────


def _finite(value: Any) -> Optional[float]:
    number = finite_number(value)
    if number is None or not math.isfinite(number):
        return None
    return number


def _positive(value: Any) -> Optional[float]:
    number = _finite(value)
    return number if number is not None and number > 0 else None


def _mean(values: Iterable[Optional[float]]) -> Optional[float]:
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return sum(clean) / len(clean) if clean else None


def _median(values: Iterable[Optional[float]]) -> Optional[float]:
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return statistics.median(clean) if clean else None


def _sign(value: Optional[float], eps: float = 1e-12) -> int:
    if value is None or not math.isfinite(float(value)):
        return 0
    number = float(value)
    if number > eps:
        return 1
    if number < -eps:
        return -1
    return 0


def _valid_iv_decimal(value: Any) -> Optional[float]:
    number = _finite(value)
    if number is None or number <= 0:
        return None
    return number / 100.0


def observed_iv_decimal(record: Dict[str, Any], side: str) -> Optional[float]:
    return _valid_iv_decimal(record.get(f"{side}_iv"))


def anchor_iv_decimal(record: Dict[str, Any], side: str) -> Optional[float]:
    """IV utilizável como âncora; respeita o flag de qualidade quando presente."""
    if f"{side}_iv_reliable" in record and not record.get(f"{side}_iv_reliable"):
        return None
    return observed_iv_decimal(record, side)


# ─────────────────────────────────────────────────────────────────────────────
# Descoberta e leitura das sessões
# ─────────────────────────────────────────────────────────────────────────────


def discover_sessions(data_dir: str = DATA_DIR, cutoff: Optional[str] = None) -> Dict[str, List[str]]:
    """Mapeia data ISO -> arquivos primários de fechamento em ``data/``."""
    found: Dict[str, List[str]] = {}
    if not os.path.isdir(data_dir):
        return found
    for name in sorted(os.listdir(data_dir)):
        if not is_primary_fechamento_file(name):
            continue
        day, month, _ = extract_date_from_filename(name)
        if not day or not month:
            continue
        path = os.path.join(data_dir, name)
        try:
            reference = dt.datetime.fromtimestamp(os.path.getmtime(path)).date()
        except OSError:
            continue
        iso = tag_to_iso_nearest(f"{int(day)}{month}", reference)
        if not iso:
            continue
        if cutoff is not None and iso > cutoff:
            continue
        found.setdefault(iso, []).append(name)
    return {date: sorted(files) for date, files in sorted(found.items())}


def load_price_history(path: str = PRICES_DEFAULT) -> Dict[str, float]:
    """Carrega fechamentos date,close validando datas e duplicatas."""
    prices: Dict[str, float] = {}
    if not path or not os.path.exists(path):
        return prices
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or "date" not in reader.fieldnames or "close" not in reader.fieldnames:
            raise ValueError(f"CSV de preços inválido: {path}")
        for row in reader:
            day = str(row.get("date") or "").strip()
            try:
                day = dt.date.fromisoformat(day).isoformat()
            except ValueError as exc:
                raise ValueError(f"Data inválida em {path}: {row.get('date')!r}") from exc
            value = _positive(row.get("close"))
            if value is None:
                raise ValueError(f"Preço inválido em {path}: {row.get('close')!r}")
            if day in prices:
                raise ValueError(f"Data duplicada em {path}: {day}")
            prices[day] = value
    return dict(sorted(prices.items()))


def load_session(
    date_iso: str,
    files: Sequence[str],
    data_dir: str = DATA_DIR,
    spot: Optional[float] = None,
    max_rel_spread: Optional[float] = None,
) -> Dict[str, Any]:
    """Lê uma sessão pelo leitor unificado existente, sem alterar os arquivos."""
    ingested = ingest_session(
        date_iso,
        list(files),
        data_dir=data_dir,
        max_rel_spread=MAX_REL_SPREAD if max_rel_spread is None else max_rel_spread,
    )
    expiries = []
    for entry in ingested.get("expiries", []):
        exp = dict(entry)
        exp["records"] = [dict(record) for record in entry.get("records", [])]
        expiries.append(exp)
    return {
        "date": date_iso,
        "spot": _positive(spot),
        "expiries": expiries,
        "diagnostics": dict(ingested.get("diagnostics", {})),
    }


def leg_key(expiry: Dict[str, Any], record: Dict[str, Any], side: str) -> Tuple[Any, ...]:
    return (
        str(expiry.get("exp_date")),
        _finite(record.get("strike")),
        str(record.get("call_ticker") or ""),
        str(record.get("put_ticker") or ""),
        side,
    )


def _iter_legs(expiries: Sequence[Dict[str, Any]]):
    for exp in expiries:
        for record in exp.get("records", []):
            for side in _SIDES:
                yield exp, record, side, leg_key(exp, record, side)


# ─────────────────────────────────────────────────────────────────────────────
# Máscaras
# ─────────────────────────────────────────────────────────────────────────────


def _is_monthly(expiry: Dict[str, Any]) -> bool:
    label = str(expiry.get("label") or "")
    exp_type = str(expiry.get("exp_type") or "")
    return ("mensal" in label.lower()) or exp_type.strip().lower() == "mensal"


def _record_identity(record: Dict[str, Any]) -> Tuple[Any, ...]:
    strike = _finite(record.get("strike"))
    call_t = str(record.get("call_ticker") or "").strip().upper()
    put_t = str(record.get("put_ticker") or "").strip().upper()
    if call_t or put_t:
        return (strike, call_t, put_t)
    return (
        strike,
        _finite(record.get("call_bid")),
        _finite(record.get("call_ask")),
        _finite(record.get("put_bid")),
        _finite(record.get("put_ask")),
        _finite(record.get("call_oi")),
        _finite(record.get("put_oi")),
    )


def _strip_answer_fields(record: Dict[str, Any], side: str) -> None:
    record[f"{side}_gamma"] = None
    record[f"{side}_delta"] = None
    record[f"{side}_vega"] = None
    record[f"{side}_theta"] = None
    record[f"{side}_iv"] = None
    record[f"{side}_iv_reliable"] = False
    record[f"{side}_iv_source"] = None
    record[f"{side}_xlsx_quote"] = None
    record[f"{side}_last"] = None
    if record.get(f"{side}_price_origin") == "XLSX":
        record[f"{side}_price_origin"] = None
        record[f"{side}_price_age_days"] = None


def apply_mask(
    session: Dict[str, Any],
    pattern: str,
    seed: int = SEED,
) -> Tuple[Dict[str, Any], set]:
    """Oculta gregas/IV conforme o padrão e devolve uma cópia sem mutar a entrada.

    Duplicatas são reconciliadas antes da máscara e fontes auxiliares (XLSX e
    ``last``) são removidas das pernas ocultas.
    """
    if pattern not in MASK_PATTERNS:
        raise ValueError(f"padrão de máscara desconhecido: {pattern}")
    date_iso = str(session.get("date") or "")
    expiries_copy: List[Dict[str, Any]] = []
    duplicates_removed = 0
    for exp in sorted(session.get("expiries", []), key=lambda e: (str(e.get("exp_date")), str(e.get("label")))):
        stats = {"duplicates_removed": 0, "duplicate_conflicts": 0}
        reconciled = reconcile_records(
            [dict(record) for record in exp.get("records", [])], stats
        )
        # Remove repetições idênticas remanescentes por identidade de contrato.
        seen = set()
        unique = []
        for record in reconciled:
            identity = _record_identity(record)
            if identity in seen:
                duplicates_removed += 1
                continue
            seen.add(identity)
            unique.append(record)
        duplicates_removed += int(stats.get("duplicates_removed", 0))
        exp_copy = dict(exp)
        exp_copy["records"] = unique
        expiries_copy.append(exp_copy)

    masked_keys: set = set()
    date_number = 0
    if len(date_iso) >= 2 and date_iso[-2:].isdigit():
        date_number = int(date_iso[-2:])

    if pattern == "pattern_17_12":
        monthlies = sorted(
            [e for e in expiries_copy if _is_monthly(e)],
            key=lambda e: (str(e.get("exp_date")), str(e.get("label"))),
        )
        if len(monthlies) < 2:
            monthlies = sorted(
                expiries_copy, key=lambda e: (str(e.get("exp_date")), str(e.get("label")))
            )[:2]
        keep_ids = {id(e) for e in monthlies[:2]}
        for exp in expiries_copy:
            if id(exp) in keep_ids:
                continue
            for record in exp["records"]:
                for side in _SIDES:
                    masked_keys.add(leg_key(exp, record, side))
    elif pattern == "expiry":
        ordered = sorted(
            expiries_copy, key=lambda e: (str(e.get("exp_date")), str(e.get("label")))
        )
        for index, exp in enumerate(ordered):
            if index % 2 != 0:
                continue
            for record in exp["records"]:
                for side in _SIDES:
                    masked_keys.add(leg_key(exp, record, side))
    elif pattern == "isolated":
        ordered_legs = sorted(
            _iter_legs(expiries_copy),
            key=lambda item: (
                str(item[0].get("exp_date")),
                item[1].get("strike") or 0.0,
                str(item[1].get("call_ticker") or ""),
                str(item[1].get("put_ticker") or ""),
                item[2],
            ),
        )
        for index, (exp, record, side, key) in enumerate(ordered_legs):
            if (index + date_number) % 4 == 0:
                masked_keys.add(key)
    elif pattern == "strikes":
        for exp in expiries_copy:
            strikes = sorted(
                {
                    _finite(record.get("strike"))
                    for record in exp.get("records", [])
                    if _finite(record.get("strike")) is not None
                }
            )
            selected = {
                strike
                for index, strike in enumerate(strikes)
                if (index + date_number % 2) % 8 < 3
            }
            for record in exp.get("records", []):
                if _finite(record.get("strike")) in selected:
                    for side in _SIDES:
                        masked_keys.add(leg_key(exp, record, side))

    for exp in expiries_copy:
        for record in exp.get("records", []):
            for side in _SIDES:
                if leg_key(exp, record, side) in masked_keys:
                    _strip_answer_fields(record, side)

    masked_session = {
        "date": session.get("date"),
        "spot": session.get("spot"),
        "expiries": expiries_copy,
        "diagnostics": dict(session.get("diagnostics", {})),
        "masking": {
            "pattern": pattern,
            "seed": int(seed),
            "duplicates_removed": duplicates_removed,
            "masked_legs": len(masked_keys),
        },
    }
    return masked_session, masked_keys


# ─────────────────────────────────────────────────────────────────────────────
# Black-Scholes, inversão de IV e contexto de preço
# ─────────────────────────────────────────────────────────────────────────────


def bs_price(
    spot: float,
    strike: float,
    sigma: float,
    t: float,
    option_type: str,
    r: float = 0.0,
    q: float = 0.0,
) -> Optional[float]:
    """Preço europeu de Merton/Black-Scholes coerente com as gregas existentes."""
    if spot <= 0 or strike <= 0 or sigma <= 0 or t <= 0:
        return None
    root_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + ((r - q) + 0.5 * sigma * sigma) * t) / (sigma * root_t)
    d2 = d1 - sigma * root_t
    disc_r = math.exp(-r * t)
    disc_q = math.exp(-q * t)
    kind = str(option_type).lower()
    if kind == "call":
        return spot * disc_q * norm_cdf(d1) - strike * disc_r * norm_cdf(d2)
    if kind == "put":
        return strike * disc_r * norm_cdf(-d2) - spot * disc_q * norm_cdf(-d1)
    return None


def invert_iv(
    mid: Optional[float],
    spot: float,
    strike: float,
    t: float,
    option_type: str,
    r: float = 0.0,
    q: float = 0.0,
    low: float = 1e-4,
    high: float = 5.0,
    iterations: int = 60,
) -> Tuple[Optional[float], str]:
    """Inverte IV por bisseção com limites de arbitragem; devolve (iv, motivo)."""
    mid_value = _positive(mid)
    if mid_value is None:
        return None, "preco_invalido"
    if spot <= 0 or strike <= 0 or t <= 0:
        return None, "contexto_invalido"
    kind = str(option_type).lower()
    if kind not in ("call", "put"):
        return None, "tipo_invalido"
    disc_r = math.exp(-r * t)
    disc_q = math.exp(-q * t)
    if kind == "call":
        intrinsic = max(spot * disc_q - strike * disc_r, 0.0)
        upper = spot * disc_q
    else:
        intrinsic = max(strike * disc_r - spot * disc_q, 0.0)
        upper = strike * disc_r
    tol = 1e-9
    if mid_value < intrinsic - tol:
        return None, "abaixo_intrinseco"
    if mid_value > upper + tol:
        return None, "acima_limite"
    price_low = bs_price(spot, strike, low, t, kind, r, q)
    price_high = bs_price(spot, strike, high, t, kind, r, q)
    if price_low is None or price_high is None:
        return None, "falha_precificacao"
    if mid_value < price_low:
        return None, "vol_abaixo_limite"
    if mid_value > price_high:
        return None, "vol_acima_limite"
    lo, hi = low, high
    for _ in range(iterations):
        mid_sigma = (lo + hi) / 2.0
        price = bs_price(spot, strike, mid_sigma, t, kind, r, q)
        if price is None:
            return None, "falha_precificacao"
        if price < mid_value:
            lo = mid_sigma
        else:
            hi = mid_sigma
    return (lo + hi) / 2.0, ""


def _to_tex_rows(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for record in records:
        rows.append(
            {
                "strike": _finite(record.get("strike")),
                "c_bid": _finite(record.get("call_bid")),
                "c_ask": _finite(record.get("call_ask")),
                "c_oi": _finite(record.get("call_oi")),
                "p_bid": _finite(record.get("put_bid")),
                "p_ask": _finite(record.get("put_ask")),
                "p_oi": _finite(record.get("put_oi")),
            }
        )
    return rows


def expiry_pricing(
    expiry: Dict[str, Any],
    spot: float,
    rate: float = DEFAULT_RATE,
) -> Optional[Dict[str, Any]]:
    """Resolve T, forward por paridade e q para um vencimento."""
    t_years = _finite(expiry.get("T"))
    if t_years is None:
        days = _finite(expiry.get("days_to_expiry"))
        t_years = days / 365.0 if days is not None else None
    if t_years is None or t_years <= 0 or spot is None or spot <= 0:
        return None
    forward = derive_forward_from_rows(_to_tex_rows(expiry.get("records", [])), t_years, rate=rate)
    source = "put_call_parity"
    if forward is None or forward <= 0:
        forward = spot * math.exp(rate * t_years)
        q = 0.0
        source = "fallback_q0"
    else:
        try:
            q = rate - math.log(forward / spot) / t_years
            if not math.isfinite(q):
                q = 0.0
                source = "fallback_q0"
        except (ValueError, ZeroDivisionError):
            q = 0.0
            forward = spot * math.exp(rate * t_years)
            source = "fallback_q0"
    return {
        "T": float(t_years),
        "r": float(rate),
        "q": float(q),
        "forward": float(forward),
        "spot": float(spot),
        "source": source,
    }


def reconstruct_greeks(
    spot: float,
    strike: float,
    sigma: Optional[float],
    t: Optional[float],
    side: str,
    r: float = 0.0,
    q: float = 0.0,
) -> Dict[str, Optional[float]]:
    """Gregas europeias a partir da IV estimada, usando funções compartilhadas."""
    out: Dict[str, Optional[float]] = {greek: None for greek in _GREEKS}
    if sigma is None or sigma <= 0 or t is None or t <= 0 or spot <= 0 or strike <= 0:
        return out
    out["gamma"] = bs_gamma(spot, strike, sigma, t, r, q)
    out["delta"] = bs_delta(spot, strike, sigma, t, side, r, q)
    out["vega"] = _bs_vega(spot, strike, sigma, t, r, q)
    out["theta"] = bs_theta_per_day(spot, strike, sigma, t, side, r, q)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Superfícies e reconstrução de IV
# ─────────────────────────────────────────────────────────────────────────────


def _expiry_tag(expiry: Dict[str, Any]) -> Tuple[str, str]:
    return (str(expiry.get("exp_date")), str(expiry.get("label") or ""))


def build_iv_surface(session: Dict[str, Any]) -> Dict[str, Any]:
    """Superfície observada de uma sessão para uso como sessão anterior."""
    iv_map: Dict[Tuple[str, str, float], float] = {}
    points: Dict[Tuple[str, str], List[Tuple[float, float]]] = {}
    atm: Dict[Tuple[str, str], Optional[float]] = {}
    spot = _finite(session.get("spot"))
    for exp in session.get("expiries", []):
        exp_date = str(exp.get("exp_date"))
        for side in _SIDES:
            pts = []
            for record in exp.get("records", []):
                strike = _finite(record.get("strike"))
                if strike is None:
                    continue
                iv = observed_iv_decimal(record, side)
                if iv is None:
                    continue
                iv_map[(exp_date, side, strike)] = iv
                pts.append((strike, iv))
            points[(exp_date, side)] = sorted(pts)
            if spot is not None and exp.get("records"):
                call_atm, put_atm = atm_iv(exp.get("records", []), spot)
                value = call_atm if side == "call" else put_atm
                atm[(exp_date, side)] = _valid_iv_decimal(value)
    return {
        "date": session.get("date"),
        "spot": spot,
        "iv": iv_map,
        "points": points,
        "atm": atm,
    }


def _anchor_map_from_expiries(expiries: Sequence[Dict[str, Any]]) -> Dict[Tuple[Any, ...], float]:
    """IVs válidas observadas (não ocultas) usadas como âncoras de reconstrução.

    Segue a convenção do ``interpolate_profile_iv`` existente: qualquer IV
    positiva e finita do CSV é âncora; liquidez e fonte são estratificadas
    separadamente no relatório.
    """
    anchors: Dict[Tuple[Any, ...], float] = {}
    for exp, record, side, key in _iter_legs(expiries):
        iv = observed_iv_decimal(record, side)
        if iv is not None:
            anchors[key] = iv
    return anchors


def local_interpolation_map(expiries: Sequence[Dict[str, Any]]) -> Dict[Tuple[Any, ...], float]:
    """Reutiliza ``interpolate_profile_iv`` (limite de R$ 5 entre strikes)."""
    result: Dict[Tuple[Any, ...], float] = {}
    for exp in expiries:
        records = exp.get("records", [])
        temp = []
        for record in records:
            call_iv = observed_iv_decimal(record, "call")
            put_iv = observed_iv_decimal(record, "put")
            temp.append(
                {
                    "strike": _finite(record.get("strike")),
                    "c_iv": call_iv * 100.0 if call_iv is not None else None,
                    "p_iv": put_iv * 100.0 if put_iv is not None else None,
                }
            )
        interpolated = interpolate_profile_iv(temp)
        for record, row in zip(records, interpolated):
            for side, short in (("call", "c"), ("put", "p")):
                key = leg_key(exp, record, side)
                if row.get(f"{short}_iv_interpolated") and row.get(f"{short}_iv") is not None:
                    result[key] = float(row[f"{short}_iv"]) / 100.0
    return result


def _surface_estimate_at_strike(
    points: Sequence[Tuple[float, float]],
    strike: float,
    max_gap: float,
) -> Optional[float]:
    if not points:
        return None
    for point_strike, iv in points:
        if abs(point_strike - strike) <= 1e-9:
            return iv
    lower = [p for p in points if p[0] < strike]
    upper = [p for p in points if p[0] > strike]
    if not lower or not upper:
        return None
    a, b = lower[-1], upper[0]
    if b[0] - a[0] > max_gap or b[0] <= a[0]:
        return None
    weight = (math.log(strike) - math.log(a[0])) / (math.log(b[0]) - math.log(a[0]))
    return a[1] + (b[1] - a[1]) * weight


def term_variance_iv(
    expiries: Sequence[Dict[str, Any]],
    anchors: Dict[Tuple[Any, ...], float],
    target_key: Tuple[Any, ...],
    target_expiry: Dict[str, Any],
) -> Optional[float]:
    """Interpola variância total no mesmo lado/strike entre prazos que cercam T."""
    exp_date, strike, call_t, put_t, side = target_key
    target_t = _finite(target_expiry.get("T"))
    if target_t is None:
        days = _finite(target_expiry.get("days_to_expiry"))
        target_t = days / 365.0 if days is not None else None
    if target_t is None or target_t <= 0 or strike is None:
        return None
    points_by_t: List[Tuple[float, float]] = []
    for exp in expiries:
        if str(exp.get("exp_date")) == exp_date and str(exp.get("label")) == str(target_expiry.get("label")):
            continue
        t_value = _finite(exp.get("T"))
        if t_value is None or t_value <= 0:
            continue
        anchors_side = sorted(
            (
                _finite(rec.get("strike")),
                anchors[leg_key(exp, rec, side)],
            )
            for rec in exp.get("records", [])
            if leg_key(exp, rec, side) in anchors and _finite(rec.get("strike")) is not None
        )
        surface_iv = _surface_estimate_at_strike(anchors_side, strike, TERM_SURFACE_GAP)
        if surface_iv is None or surface_iv <= 0:
            continue
        points_by_t.append((float(t_value), float(surface_iv)))
    if len(points_by_t) < 2:
        return None
    points_by_t.sort()
    lower = [p for p in points_by_t if p[0] < target_t]
    upper = [p for p in points_by_t if p[0] > target_t]
    if not lower or not upper:
        return None
    t1, s1 = lower[-1]
    t2, s2 = upper[0]
    if t2 <= t1:
        return None
    w1 = s1 * s1 * t1
    w2 = s2 * s2 * t2
    weight = (target_t - t1) / (t2 - t1)
    variance = w1 + (w2 - w1) * weight
    if not math.isfinite(variance) or variance <= 0:
        return None
    sigma = math.sqrt(variance / target_t)
    return sigma if math.isfinite(sigma) and sigma > 0 else None


def _current_atm_for_expiry(
    expiry: Dict[str, Any],
    side: str,
    spot: Optional[float],
) -> Optional[float]:
    if spot is None:
        return None
    call_atm, put_atm = atm_iv(expiry.get("records", []), spot)
    value = call_atm if side == "call" else put_atm
    return _valid_iv_decimal(value)


def _prior_iv(
    prev_surface: Optional[Dict[str, Any]],
    exp_date: str,
    strike: float,
    side: str,
    max_gap: float = MAX_STRIKE_GAP,
) -> Tuple[Optional[float], Optional[float], str]:
    if not prev_surface:
        return None, None, "sem_sessao_anterior"
    exact = prev_surface.get("iv", {}).get((exp_date, side, strike))
    if exact is not None:
        return exact, strike, "prior_exact"
    points = prev_surface.get("points", {}).get((exp_date, side), [])
    estimate = _surface_estimate_at_strike(points, strike, max_gap)
    if estimate is None:
        return None, None, "sem_iv_anterior"
    nearest = min(points, key=lambda p: (abs(p[0] - strike), p[0]))[0]
    return estimate, nearest, "prior_nearest"


def reconstruct_session(
    masked_session: Dict[str, Any],
    masked_keys: Iterable[Tuple[Any, ...]],
    method: str,
    prev_surface: Optional[Dict[str, Any]],
    spot: Optional[float],
    rate: float = DEFAULT_RATE,
) -> Dict[str, Any]:
    """Reconstrói IV para as pernas ocultas segundo o método escolhido."""
    if method not in IV_METHODS:
        raise ValueError(f"método de IV desconhecido: {method}")
    spot_value = _positive(spot)
    expiries = masked_session.get("expiries", [])
    contexts: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}
    lookup: Dict[Tuple[Any, ...], Tuple[Dict[str, Any], Dict[str, Any], str]] = {}
    for exp in expiries:
        key = _expiry_tag(exp)
        contexts[key] = expiry_pricing(exp, spot_value or 0.0, rate=rate)
        for record in exp.get("records", []):
            for side in _SIDES:
                lookup[leg_key(exp, record, side)] = (exp, record, side)
    anchors = _anchor_map_from_expiries(expiries)
    local_map = local_interpolation_map(expiries) if method in ("interpolation", "combined") else {}
    predictions: Dict[Tuple[Any, ...], Dict[str, Any]] = {}

    for key in sorted(masked_keys, key=repr):
        exp, record, side = lookup[key]
        exp_date, strike, _, _, _ = key
        ctx = contexts.get(_expiry_tag(exp))
        iv: Optional[float] = None
        source = ""
        reason = ""
        if method == "prior":
            iv, _, prior_source = _prior_iv(prev_surface, exp_date, strike, side)
            if iv is None:
                source = "abstencao"
                reason = prior_source
            else:
                source = prior_source
                reason = "ok"
        elif method == "interpolation":
            iv = local_map.get(key)
            if iv is None:
                source = "abstencao"
                reason = "sem_vizinhos_5"
            else:
                source = "interpolation"
                reason = "ok"
        else:
            # 1) inversão do preço médio quando a cotação é válida e líquida.
            bid = _positive(record.get(f"{side}_bid"))
            ask = _positive(record.get(f"{side}_ask"))
            quote_ok = record.get(f"{side}_quote_valid", True) is not False
            liquid_ok = record.get(f"{side}_liquid", True) is not False
            spread_rel = _finite(record.get(f"{side}_spread_rel"))
            if bid is not None and ask is not None and ask >= bid and bid > 0 and quote_ok and liquid_ok and ctx is not None:
                if spread_rel is None or spread_rel <= MAX_REL_SPREAD + 1e-12:
                    mid = (bid + ask) / 2.0
                    candidate, inv_reason = invert_iv(
                        mid, spot_value or 0.0, strike, ctx["T"], side, ctx["r"], ctx["q"]
                    )
                    if candidate is not None:
                        iv, source, reason = candidate, "inversion", "ok"
                    else:
                        reason = f"inversao:{inv_reason}"
            # 2) interpolação local existente (R$ 5).
            if iv is None:
                candidate = local_map.get(key)
                if candidate is not None:
                    iv, source, reason = candidate, "interpolation", "ok"
                else:
                    reason = reason or "sem_vizinhos_5"
            # 3) variância total entre prazos.
            if iv is None:
                candidate = term_variance_iv(expiries, anchors, key, exp)
                if candidate is not None:
                    iv, source, reason = candidate, "term_variance", "ok"
                else:
                    reason = reason if reason and reason != "ok" else "sem_prazos"
            # 4) superfície anterior ajustada pela variação ATM comparável.
            if iv is None:
                prior_iv, prior_strike, prior_source = _prior_iv(prev_surface, exp_date, strike, side)
                if prior_iv is not None and prior_strike is not None:
                    current_atm = _current_atm_for_expiry(exp, side, spot_value)
                    prev_atm = prev_surface.get("atm", {}).get((exp_date, side)) if prev_surface else None
                    ratio = None
                    if current_atm and prev_atm and prev_atm > 0:
                        candidate_ratio = current_atm / prev_atm
                        if math.isfinite(candidate_ratio) and 0.25 <= candidate_ratio <= 4.0:
                            ratio = candidate_ratio
                    if ratio is not None:
                        iv = prior_iv * ratio
                        source, reason = "prior_adjusted", "ok"
                    else:
                        iv = prior_iv
                        source, reason = "prior_raw", "ok"
                else:
                    reason = prior_source
            if iv is None:
                source = "abstencao"
                reason = reason or "sem_ancora"
        predictions[key] = {
            "iv": float(iv) if iv is not None and iv > 0 else None,
            "source": source or "abstencao",
            "reason": reason or "sem_ancora",
        }

    return {
        "predictions": predictions,
        "contexts": contexts,
        "anchors": anchors,
        "method": method,
    }


def apply_predictions(
    masked_session: Dict[str, Any],
    predictions: Dict[Tuple[Any, ...], Dict[str, Any]],
    contexts: Dict[Tuple[str, str], Optional[Dict[str, Any]]],
    spot: float,
) -> Dict[str, Any]:
    """Cria uma sessão estimada separada, sem preencher ausências com zero."""
    expiries_out: List[Dict[str, Any]] = []
    for exp in masked_session.get("expiries", []):
        exp_copy = dict(exp)
        ctx = contexts.get(_expiry_tag(exp))
        records_out = []
        for record in exp.get("records", []):
            record_copy = dict(record)
            for side in _SIDES:
                key = leg_key(exp, record, side)
                prediction = predictions.get(key)
                if prediction is None:
                    continue
                iv = prediction.get("iv")
                if iv is None:
                    continue
                greeks = reconstruct_greeks(
                    spot,
                    _finite(record.get("strike")) or 0.0,
                    iv,
                    ctx["T"] if ctx else None,
                    side,
                    ctx["r"] if ctx else DEFAULT_RATE,
                    ctx["q"] if ctx else 0.0,
                )
                record_copy[f"{side}_iv"] = iv * 100.0
                record_copy[f"{side}_iv_source"] = f"reconstructed:{prediction.get('source')}"
                record_copy[f"{side}_iv_reliable"] = False
                for greek in _GREEKS:
                    record_copy[f"{side}_{greek}"] = greeks.get(greek)
            records_out.append(record_copy)
        exp_copy["records"] = records_out
        expiries_out.append(exp_copy)
    return {
        "date": masked_session.get("date"),
        "spot": spot,
        "expiries": expiries_out,
    }


def build_gex_profile(
    expiries: Sequence[Dict[str, Any]],
    iv_map: Dict[Tuple[Any, ...], Optional[float]],
    contexts: Dict[Tuple[str, str], Optional[Dict[str, Any]]],
    grid: Sequence[float],
) -> Tuple[List[Dict[str, Any]], float]:
    """Curva GEX(S) numa convenção única (mesma fórmula de ``calc_gex_components``).

    Vetorizada em NumPy para permitir o backtest completo; a fórmula é
    idêntica à de ``bs_gamma`` + ``calc_gex_components`` (call+, put−,
    multiplicador 1 e R$ por 1% de movimento).
    """
    legs = []
    sides = []
    total_oi = 0.0
    covered_oi = 0.0
    for exp, record, side, key in _iter_legs(expiries):
        oi = _finite(record.get(f"{side}_oi"))
        if oi is None or oi <= 0:
            continue
        total_oi += oi
        iv = iv_map.get(key)
        ctx = contexts.get(_expiry_tag(exp))
        strike = _finite(record.get("strike"))
        if iv is None or iv <= 0 or ctx is None or strike is None:
            continue
        covered_oi += oi
        legs.append((oi, strike, iv, ctx["T"], ctx["r"], ctx["q"]))
        sides.append(side)
    coverage = covered_oi / total_oi if total_oi > 0 else 0.0
    if not legs or not grid:
        return [{"spot": float(spot_value), "gex_net": 0.0} for spot_value in grid], coverage
    array = np.asarray(legs, dtype=float)
    oi_arr = array[:, 0]
    strike_arr = array[:, 1]
    sigma_arr = array[:, 2]
    t_arr = array[:, 3]
    r_arr = array[:, 4]
    q_arr = array[:, 5]
    sign_arr = np.where(np.array(sides) == "call", 1.0, -1.0)
    spots = np.asarray(list(grid), dtype=float)[:, None]
    root_t = np.sqrt(t_arr)[None, :]
    d1 = (
        np.log(spots / strike_arr[None, :])
        + ((r_arr - q_arr)[None, :] + 0.5 * sigma_arr[None, :] ** 2) * t_arr[None, :]
    ) / (sigma_arr[None, :] * root_t)
    pdf = np.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    gamma = (
        np.exp(-q_arr[None, :] * t_arr[None, :])
        * pdf
        / (spots * sigma_arr[None, :] * root_t)
    )
    contributions = (
        sign_arr[None, :]
        * oi_arr[None, :]
        * gamma
        * spots
        * spots
        * 0.01
    )
    nets = contributions.sum(axis=1)
    profile = [
        {"spot": float(spot_value), "gex_net": float(net)}
        for spot_value, net in zip(grid, nets)
    ]
    return profile, coverage


def nearest_root(roots: Sequence[float], spot: float) -> Optional[float]:
    if not roots:
        return None
    return min(roots, key=lambda value: (abs(value - spot), value))


def compare_flip(
    ref_roots: Optional[Sequence[float]],
    method_roots: Optional[Sequence[float]],
    spot: float,
    ref_coverage: float,
    method_coverage: float,
    min_coverage: float = MIN_FLIP_COVERAGE,
) -> Dict[str, Any]:
    """Compara raízes de flip sob a mesma convenção e cobertura mínima."""
    ref_eval = ref_roots is not None and ref_coverage >= min_coverage
    method_eval = method_roots is not None and method_coverage >= min_coverage
    out = {
        "ref_evaluable": bool(ref_eval),
        "method_evaluable": bool(method_eval),
        "evaluable": bool(ref_eval and method_eval),
        "ref_has_root": bool(ref_roots) if ref_roots is not None else None,
        "method_has_root": bool(method_roots) if method_roots is not None else None,
        "divergence": None,
        "flip_error": None,
        "ref_flip": None,
        "method_flip": None,
    }
    if not (ref_eval and method_eval):
        return out
    ref_has = bool(ref_roots)
    method_has = bool(method_roots)
    out["divergence"] = ref_has != method_has
    if ref_has and method_has:
        ref_flip = nearest_root(ref_roots, spot)
        method_flip = nearest_root(method_roots, spot)
        out["ref_flip"] = ref_flip
        out["method_flip"] = method_flip
        if ref_flip is not None and method_flip is not None:
            out["flip_error"] = abs(method_flip - ref_flip)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Erros de gregas, exposições e agregação
# ─────────────────────────────────────────────────────────────────────────────


def new_leg_acc() -> Dict[str, Any]:
    return {
        "n_masked": 0,
        "n_iv_ref": 0,
        "n_iv_pred": 0,
        "sum_iv_err_pp": 0.0,
        "greeks": {
            greek: {
                "n_ref": 0,
                "n_pred": 0,
                "sum_err": 0.0,
                "sum_oi": 0.0,
                "sum_oi_err": 0.0,
            }
            for greek in _GREEKS
        },
    }


def leg_acc_add(acc: Dict[str, Any], row: Dict[str, Any]) -> None:
    acc["n_masked"] += 1
    if row.get("iv_ref_present"):
        acc["n_iv_ref"] += 1
        error = row.get("iv_error_pp")
        if error is not None:
            acc["n_iv_pred"] += 1
            acc["sum_iv_err_pp"] += float(error)
    oi = _finite(row.get("oi"))
    ref_present = row.get("greek_ref_present", {})
    errors = row.get("greek_errors", {})
    for greek in _GREEKS:
        if not ref_present.get(greek):
            continue
        slot = acc["greeks"][greek]
        slot["n_ref"] += 1
        error = errors.get(greek)
        if error is None:
            continue
        slot["n_pred"] += 1
        slot["sum_err"] += float(error)
        if oi is not None and oi > 0:
            slot["sum_oi"] += oi
            slot["sum_oi_err"] += oi * float(error)


def leg_acc_finalize(acc: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "n_masked": acc["n_masked"],
        "n_iv_ref": acc["n_iv_ref"],
        "n_iv_pred": acc["n_iv_pred"],
        "iv_coverage": (acc["n_iv_pred"] / acc["n_iv_ref"]) if acc["n_iv_ref"] else None,
        "iv_mae_pp": (acc["sum_iv_err_pp"] / acc["n_iv_pred"]) if acc["n_iv_pred"] else None,
        "greeks": {},
    }
    for greek in _GREEKS:
        slot = acc["greeks"][greek]
        out["greeks"][greek] = {
            "n_ref": slot["n_ref"],
            "n": slot["n_pred"],
            "coverage": (slot["n_pred"] / slot["n_ref"]) if slot["n_ref"] else None,
            "mae": (slot["sum_err"] / slot["n_pred"]) if slot["n_pred"] else None,
            "oi_weighted_mae": (
                slot["sum_oi_err"] / slot["sum_oi"] if slot["sum_oi"] > 0 else None
            ),
        }
    return out


def summarize_leg_errors(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    acc = new_leg_acc()
    for row in rows:
        leg_acc_add(acc, row)
    return leg_acc_finalize(acc)


def _leg_row(
    date_iso: str,
    pattern: str,
    method: str,
    key: Tuple[Any, ...],
    expiry: Dict[str, Any],
    ref_record: Dict[str, Any],
    prediction: Dict[str, Any],
    context: Optional[Dict[str, Any]],
    spot: float,
) -> Dict[str, Any]:
    exp_date, strike, _, _, side = key
    iv_ref = observed_iv_decimal(ref_record, side)
    iv_pred = prediction.get("iv")
    iv_error_pp = (
        abs(iv_pred - iv_ref) * 100.0
        if iv_pred is not None and iv_ref is not None
        else None
    )
    pred_greeks = reconstruct_greeks(
        spot,
        strike or 0.0,
        iv_pred,
        context["T"] if context else None,
        side,
        context["r"] if context else DEFAULT_RATE,
        context["q"] if context else 0.0,
    )
    greek_ref_present = {}
    greek_errors = {}
    for greek in _GREEKS:
        ref_value = _finite(ref_record.get(f"{side}_{greek}"))
        greek_ref_present[greek] = ref_value is not None
        if ref_value is not None and pred_greeks.get(greek) is not None:
            greek_errors[greek] = abs(pred_greeks[greek] - ref_value)
        else:
            greek_errors[greek] = None
    forward = context["forward"] if context else spot
    distance = abs((strike or 0.0) / forward - 1.0) if forward and forward > 0 else None
    if distance is None:
        distance_bucket = "desconhecida"
    elif distance <= 0.02:
        distance_bucket = "ATM_ate_2pct"
    elif distance <= 0.05:
        distance_bucket = "proximo_2_5pct"
    else:
        distance_bucket = "asa_mais_5pct"
    days = _finite(expiry.get("days_to_expiry"))
    if days is None:
        tenor_bucket = "desconhecido"
    elif days <= 1:
        tenor_bucket = "D0_D1"
    elif days <= 7:
        tenor_bucket = "curto_2_7"
    elif days <= 30:
        tenor_bucket = "medio_8_30"
    else:
        tenor_bucket = "longo_31_mais"
    source_ref = str(ref_record.get(f"{side}_iv_source") or "desconhecida")
    liquid = bool(ref_record.get(f"{side}_liquid")) if f"{side}_liquid" in ref_record else None
    liquidity = "liquida" if liquid else ("nao_liquida" if liquid is False else "desconhecida")
    return {
        "date": date_iso,
        "pattern": pattern,
        "method": method,
        "exp_date": exp_date,
        "strike": strike,
        "side": side,
        "days_to_expiry": days,
        "oi": _finite(ref_record.get(f"{side}_oi")),
        "iv_ref_present": iv_ref is not None,
        "iv_error_pp": iv_error_pp,
        "greek_ref_present": greek_ref_present,
        "greek_errors": greek_errors,
        "liquidity": liquidity,
        "source_ref": source_ref,
        "distance": distance,
        "distance_bucket": distance_bucket,
        "tenor_bucket": tenor_bucket,
        "recon_source": prediction.get("source"),
        "recon_reason": prediction.get("reason"),
    }


def summarize_exposure_session(
    estimated_expiries: Sequence[Dict[str, Any]],
    reference_expiries: Sequence[Dict[str, Any]],
    spot: float,
    masked_keys: Optional[Iterable[Tuple[Any, ...]]] = None,
) -> Dict[str, Any]:
    """Erro normalizado pelo bruto no universo coberto comum, por métrica.

    Quando ``masked_keys`` é informado, o erro só é reportado se ao menos uma
    perna oculta tiver contribuição estimada; caso contrário fica ``None`` em
    vez de um zero enganoso sobre as pernas não mascaradas.
    """
    masked_set = set(masked_keys) if masked_keys is not None else None
    reference_map = {}
    for exp, record, side, key in _iter_legs(reference_expiries):
        reference_map[key] = (record, side)
    estimated_map = {}
    for exp, record, side, key in _iter_legs(estimated_expiries):
        estimated_map[key] = (record, side)
    out: Dict[str, Any] = {}
    for metric in _METRICS:
        gross_full = 0.0
        gross_covered = 0.0
        covered_ref = 0.0
        covered_est = 0.0
        n_ref = 0
        n_covered = 0
        missing = 0
        masked_recovered = 0
        for key, (ref_record, side) in reference_map.items():
            ref_value = _side_contribution(ref_record, side, metric, spot)
            if ref_value is None:
                continue
            n_ref += 1
            gross_full += abs(ref_value)
            est_pair = estimated_map.get(key)
            est_value = (
                _side_contribution(est_pair[0], est_pair[1], metric, spot)
                if est_pair is not None
                else None
            )
            if est_value is None:
                missing += 1
                continue
            n_covered += 1
            if masked_set is not None and key in masked_set and abs(ref_value) > 1e-18:
                masked_recovered += 1
            gross_covered += abs(ref_value)
            covered_ref += ref_value
            covered_est += est_value
        no_masked_recovery = masked_set is not None and masked_recovered == 0
        if no_masked_recovery:
            error_norm = None
        else:
            error_norm = (
                abs(covered_est - covered_ref) / gross_covered if gross_covered > 0 else None
            )
        ref_sign = _sign(covered_ref)
        est_sign = _sign(covered_est)
        signal_agree = (
            None if (no_masked_recovery or ref_sign == 0) else (ref_sign == est_sign)
        )
        out[metric] = {
            "error_norm": error_norm,
            "gross_coverage": (gross_covered / gross_full) if gross_full > 0 else None,
            "signal_agree": signal_agree,
            "n_ref": n_ref,
            "n_covered": n_covered,
            "n_missing": missing,
            "ref_net_covered": covered_ref,
            "est_net_covered": covered_est,
        }
    return out


def _finalize_exposure(accumulators: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for metric in _METRICS:
        errors = accumulators[metric]["errors"]
        signals = accumulators[metric]["signals"]
        coverage = accumulators[metric]["coverage"]
        out[metric] = {
            "n_sessions": len(coverage),
            "n_error_sessions": len(errors),
            "mean_error_norm": _mean(errors),
            "median_error_norm": _median(errors),
            "signal_agreement": (
                sum(1 for flag in signals if flag) / len(signals) if signals else None
            ),
            "signal_n": len(signals),
            "mean_gross_coverage": _mean(coverage),
        }
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Backtest de reconstrução
# ─────────────────────────────────────────────────────────────────────────────


def run_reconstruction_backtest(
    data_dir: str = DATA_DIR,
    prices_path: str = PRICES_DEFAULT,
    cutoff: Optional[str] = None,
    patterns: Sequence[str] = MASK_PATTERNS,
    methods: Sequence[str] = IV_METHODS,
    seed: int = SEED,
    rate: float = DEFAULT_RATE,
    evaluate_flip: bool = True,
    max_sessions: Optional[int] = None,
) -> Dict[str, Any]:
    """Backtest cronológico da recuperação de IV/gregas/exposições/flip."""
    cutoff = cutoff or WALK_FORWARD["cutoff"]
    files_by_date = discover_sessions(data_dir, cutoff=cutoff)
    prices = load_price_history(prices_path)
    dates = [d for d in sorted(files_by_date) if d <= cutoff and d in prices]
    if max_sessions is not None:
        dates = dates[-max_sessions:]

    pattern_data: Dict[str, Dict[str, Any]] = {}
    for pattern in patterns:
        pattern_data[pattern] = {
            "sessions": 0,
            "masked_legs": 0,
            "skipped_pattern": 0,
            "methods": {
                method: {
                    "leg_acc": new_leg_acc(),
                    "exposure": {
                        metric: {"errors": [], "signals": [], "coverage": []}
                        for metric in _METRICS
                    },
                    "flip": {
                        "sessions": 0,
                        "ref_insufficient": 0,
                        "method_insufficient": 0,
                        "evaluable": 0,
                        "divergence": 0,
                        "both_roots": 0,
                        "errors": [],
                        "ref_coverage": [],
                        "method_coverage": [],
                    },
                    "abstention_reasons": Counter(),
                    "strat": {
                        dim: {}
                        for dim in ("liquidity", "source_ref", "distance_bucket", "tenor_bucket")
                    },
                }
                for method in methods
            },
        }

    previous_surface: Optional[Dict[str, Any]] = None
    previous_date: Optional[str] = None
    skipped_sessions: List[Dict[str, Any]] = []
    n_with_expiries = 0
    native_17_12 = None

    for date_iso in dates:
        files = files_by_date[date_iso]
        spot = prices[date_iso]
        observed = load_session(date_iso, files, data_dir=data_dir, spot=spot)
        if not observed["expiries"]:
            skipped_sessions.append({"date": date_iso, "reason": "sem_vencimentos_apos_ingestao"})
            continue
        n_with_expiries += 1
        if date_iso == "2026-12-17":
            expiries = observed["expiries"]
            monthly_with_greeks = sum(
                1
                for exp in expiries
                if _is_monthly(exp)
                and any(
                    exp["records"][i].get("call_gamma") is not None
                    for i in range(len(exp["records"]))
                )
            )
            native_17_12 = {
                "expiries_parsed": len(expiries),
                "monthlies_with_greeks": monthly_with_greeks,
                "labels": [exp["label"] for exp in expiries],
                "diagnostics": observed["diagnostics"],
            }
        all_records = [record for exp in observed["expiries"] for record in exp["records"]]
        grid = build_spot_grid(all_records, spot) if evaluate_flip else []
        ref_contexts = {
            _expiry_tag(exp): expiry_pricing(exp, spot, rate=rate)
            for exp in observed["expiries"]
        }
        ref_surface = build_iv_surface(observed)
        ref_iv_map = {
            key: observed_iv_decimal(record, side)
            for _, record, side, key in _iter_legs(observed["expiries"])
        }
        ref_profile = None
        ref_roots = None
        ref_coverage = 0.0
        if evaluate_flip:
            ref_profile, ref_coverage = build_gex_profile(
                observed["expiries"], ref_iv_map, ref_contexts, grid
            )
            ref_roots = find_profile_roots(ref_profile)

        for pattern in patterns:
            masked_session, masked_keys = apply_mask(observed, pattern, seed=seed)
            if not masked_keys:
                pattern_data[pattern]["skipped_pattern"] += 1
                continue
            masked_expiries = masked_session["expiries"]
            reference_lookup = {}
            for exp, record, side, key in _iter_legs(observed["expiries"]):
                reference_lookup[key] = (exp, record, side)

            def _has_reference_answer(key: Tuple[Any, ...]) -> bool:
                record = reference_lookup[key][1]
                side = key[-1]
                if observed_iv_decimal(record, side) is not None:
                    return True
                return any(_finite(record.get(f"{side}_{greek}")) is not None for greek in _GREEKS)

            if not any(_has_reference_answer(key) for key in masked_keys):
                pattern_data[pattern]["skipped_pattern"] += 1
                continue
            pattern_data[pattern]["sessions"] += 1
            pattern_data[pattern]["masked_legs"] += len(masked_keys)

            for method in methods:
                method_data = pattern_data[pattern]["methods"][method]
                bundle = reconstruct_session(
                    masked_session,
                    masked_keys,
                    method,
                    previous_surface,
                    spot,
                    rate=rate,
                )
                predictions = bundle["predictions"]
                contexts = bundle["contexts"]
                for key in sorted(masked_keys, key=repr):
                    exp_ref, record_ref, side = reference_lookup[key]
                    prediction = predictions[key]
                    if prediction.get("iv") is None:
                        method_data["abstention_reasons"][prediction.get("reason") or "sem_ancora"] += 1
                    ctx = contexts.get(_expiry_tag(exp_ref))
                    row = _leg_row(
                        date_iso,
                        pattern,
                        method,
                        key,
                        exp_ref,
                        record_ref,
                        prediction,
                        ctx,
                        spot,
                    )
                    leg_acc_add(method_data["leg_acc"], row)
                    for dim in ("liquidity", "source_ref", "distance_bucket", "tenor_bucket"):
                        bucket = str(row.get(dim))
                        bucket_acc = method_data["strat"][dim].setdefault(bucket, new_leg_acc())
                        leg_acc_add(bucket_acc, row)

                estimated = apply_predictions(masked_session, predictions, contexts, spot)
                exposure_summary = summarize_exposure_session(
                    estimated["expiries"], observed["expiries"], spot, masked_keys=masked_keys
                )
                for metric in _METRICS:
                    slot = method_data["exposure"][metric]
                    value = exposure_summary[metric]
                    if value["error_norm"] is not None:
                        slot["errors"].append(value["error_norm"])
                    if value["signal_agree"] is not None:
                        slot["signals"].append(bool(value["signal_agree"]))
                    if value["gross_coverage"] is not None:
                        slot["coverage"].append(value["gross_coverage"])

                if evaluate_flip:
                    flip_slot = method_data["flip"]
                    flip_slot["sessions"] += 1
                    est_iv_map = {}
                    for exp, record, side, key in _iter_legs(masked_expiries):
                        if key in masked_keys:
                            est_iv_map[key] = predictions.get(key, {}).get("iv")
                        else:
                            est_iv_map[key] = observed_iv_decimal(record, side)
                    est_profile, est_coverage = build_gex_profile(
                        masked_expiries, est_iv_map, contexts, grid
                    )
                    if not any(est_iv_map.get(key) is not None for key in masked_keys):
                        # Sem nenhuma perna oculta recuperada, a curva usa só o
                        # que não foi mascarado e não compara flip do método.
                        est_coverage = 0.0
                    est_roots = find_profile_roots(est_profile)
                    comparison = compare_flip(
                        ref_roots,
                        est_roots,
                        spot,
                        ref_coverage,
                        est_coverage,
                    )
                    flip_slot["ref_coverage"].append(ref_coverage)
                    flip_slot["method_coverage"].append(est_coverage)
                    if not comparison["ref_evaluable"]:
                        flip_slot["ref_insufficient"] += 1
                    if not comparison["method_evaluable"]:
                        flip_slot["method_insufficient"] += 1
                    if comparison["evaluable"]:
                        flip_slot["evaluable"] += 1
                        if comparison["divergence"]:
                            flip_slot["divergence"] += 1
                        if comparison["flip_error"] is not None:
                            flip_slot["both_roots"] += 1
                            flip_slot["errors"].append(comparison["flip_error"])

        previous_surface = ref_surface
        previous_date = date_iso

    patterns_out: Dict[str, Any] = {}
    for pattern, data in pattern_data.items():
        methods_out = {}
        for method, method_data in data["methods"].items():
            flip = method_data["flip"]
            methods_out[method] = {
                "legs": leg_acc_finalize(method_data["leg_acc"]),
                "exposure": _finalize_exposure(method_data["exposure"]),
                "flip": {
                    "sessions": flip["sessions"],
                    "ref_insufficient": flip["ref_insufficient"],
                    "method_insufficient": flip["method_insufficient"],
                    "evaluable": flip["evaluable"],
                    "divergence_count": flip["divergence"],
                    "divergence_rate": (
                        flip["divergence"] / flip["evaluable"] if flip["evaluable"] else None
                    ),
                    "both_roots": flip["both_roots"],
                    "flip_mae_brl": _mean(flip["errors"]),
                    "median_flip_error_brl": _median(flip["errors"]),
                    "mean_ref_coverage": _mean(flip["ref_coverage"]),
                    "mean_method_coverage": _mean(flip["method_coverage"]),
                },
                "abstention_reasons": dict(
                    sorted(method_data["abstention_reasons"].items(), key=lambda item: (-item[1], item[0]))
                ),
                "stratification": {
                    dim: {
                        bucket: leg_acc_finalize(acc)
                        for bucket, acc in sorted(method_data["strat"][dim].items())
                    }
                    for dim in method_data["strat"]
                },
            }
        patterns_out[pattern] = {
            "sessions": data["sessions"],
            "masked_legs": data["masked_legs"],
            "skipped_pattern": data["skipped_pattern"],
            "methods": methods_out,
        }

    return {
        "meta": {
            "version": BACKTEST_VERSION,
            "method_versions": dict(METHOD_VERSIONS),
            "seed": int(seed),
            "cutoff": cutoff,
            "data_dir": os.path.abspath(data_dir),
            "prices_path": os.path.abspath(prices_path),
            "rate": float(rate),
            "min_flip_coverage": MIN_FLIP_COVERAGE,
        },
        "dataset": {
            "sessions_discovered": len(files_by_date),
            "sessions_with_prices": len(dates),
            "sessions_with_expiries": n_with_expiries,
            "skipped": skipped_sessions,
            "native_17_12": native_17_12,
            "last_previous_date": previous_date,
        },
        "patterns": patterns_out,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Features de preço e base walk-forward
# ─────────────────────────────────────────────────────────────────────────────


def compute_price_features(prices: Dict[str, float]) -> Dict[str, Dict[str, Any]]:
    """Ret_1d, volatilidade realizada recente e retorno absoluto médio recente."""
    dates = sorted(prices)
    returns: Dict[str, Optional[float]] = {}
    out: Dict[str, Dict[str, Any]] = {}
    for index, day in enumerate(dates):
        if index > 0:
            previous = dates[index - 1]
            returns[day] = prices[day] / prices[previous] - 1.0
        else:
            returns[day] = None
        history = [returns[dates[i]] for i in range(max(0, index - 4), index + 1)]
        clean = [value for value in history if value is not None]
        rv5 = None
        if len(clean) >= 5:
            rv5 = statistics.stdev(clean) * math.sqrt(252.0)
        abs5 = _mean([abs(value) for value in clean[-5:]]) if clean else None
        out[day] = {
            "spot": prices[day],
            "ret_1d": returns[day],
            "rv_5d": rv5,
            "abs_ret_5d": abs5,
        }
    return out


def _session_expiry_wall(expiries: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not expiries:
        return None
    front = min(expiries, key=lambda exp: (str(exp.get("exp_date")), str(exp.get("label"))))
    totals: Dict[float, float] = {}
    known = False
    for record in front.get("records", []):
        strike = _finite(record.get("strike"))
        call_oi = finite_number(record.get("call_oi"))
        put_oi = finite_number(record.get("put_oi"))
        if strike is None or call_oi is None or put_oi is None or call_oi < 0 or put_oi < 0:
            continue
        known = True
        totals[strike] = totals.get(strike, 0.0) + call_oi + put_oi
    if not known or not totals:
        return None
    wall = max(sorted(totals), key=lambda strike: (totals[strike], -strike))
    return {
        "front_exp_date": str(front.get("exp_date")),
        "front_days_to_expiry": _finite(front.get("days_to_expiry")),
        "front_wall_strike": wall,
        "front_wall_oi": totals[wall],
    }


def build_walkforward_rows(
    data_dir: str = DATA_DIR,
    prices_path: str = PRICES_DEFAULT,
    cutoff: Optional[str] = None,
    rate: float = DEFAULT_RATE,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Monta linha por sessão com dados disponíveis até D e alvos não futuros."""
    cutoff = cutoff or WALK_FORWARD["cutoff"]
    files_by_date = discover_sessions(data_dir, cutoff=cutoff)
    prices = load_price_history(prices_path)
    price_features = compute_price_features(prices)
    rows: List[Dict[str, Any]] = []
    diagnostics = {"sessions_discovered": len(files_by_date), "skipped": []}
    previous_iv_atm: Optional[float] = None
    previous_flip_row: Optional[Dict[str, Any]] = None

    for date_iso in sorted(files_by_date):
        if date_iso > cutoff:
            continue
        if date_iso not in prices or date_iso not in price_features:
            diagnostics["skipped"].append({"date": date_iso, "reason": "sem_preco"})
            continue
        files = files_by_date[date_iso]
        spot = prices[date_iso]
        features = build_session(
            dt.date.fromisoformat(date_iso), files, spot, data_dir=data_dir
        )
        if not features:
            diagnostics["skipped"].append({"date": date_iso, "reason": "sem_features"})
            continue
        observed = load_session(date_iso, files, data_dir=data_dir, spot=spot)
        if not observed["expiries"]:
            diagnostics["skipped"].append({"date": date_iso, "reason": "sem_vencimentos"})
            continue
        expiries = observed["expiries"]
        contexts = {
            _expiry_tag(exp): expiry_pricing(exp, spot, rate=rate) for exp in expiries
        }
        all_records = [record for exp in expiries for record in exp["records"]]
        grid = build_spot_grid(all_records, spot)
        iv_map = {
            key: observed_iv_decimal(record, side)
            for _, record, side, key in _iter_legs(expiries)
        }
        profile, coverage = build_gex_profile(expiries, iv_map, contexts, grid)
        roots = find_profile_roots(profile) if coverage >= MIN_FLIP_COVERAGE else []
        flip = nearest_root(roots, spot) if roots else None

        wall = _session_expiry_wall(expiries)
        iv_atm = _finite(features.get("iv_atm"))
        iv_atm_decimal = iv_atm / 100.0 if iv_atm is not None and iv_atm > 0 else None
        d_iv = (
            iv_atm_decimal - previous_iv_atm
            if iv_atm_decimal is not None and previous_iv_atm is not None
            else None
        )
        if iv_atm_decimal is not None:
            previous_iv_atm = iv_atm_decimal
        target_date = next_session(date_iso)
        next_ret = None
        if target_date and target_date in prices:
            next_ret = prices[target_date] / spot - 1.0
        flip_cross = False
        if previous_flip_row is not None:
            prev_flip = previous_flip_row.get("flip")
            prev_spot = previous_flip_row.get("spot")
            if prev_flip is not None and flip is not None and prev_spot is not None:
                before = prev_spot - prev_flip
                after = spot - flip
                flip_cross = before * after < 0
        row = dict(features)
        row.update(
            {
                "date": date_iso,
                "spot": spot,
                "target_date": target_date,
                "next_ret": next_ret,
                "ret_1d": price_features[date_iso]["ret_1d"],
                "rv_5d": price_features[date_iso]["rv_5d"],
                "abs_ret_5d": price_features[date_iso]["abs_ret_5d"],
                "d_iv": d_iv,
                "flip": flip,
                "flip_roots": roots,
                "flip_coverage": coverage,
                "flip_cross": flip_cross,
                "gamma_regime": (
                    "long_gamma"
                    if features.get("gex") is not None and features.get("gex") > 0
                    else "short_gamma"
                    if features.get("gex") is not None and features.get("gex") < 0
                    else "indisponivel"
                ),
            }
        )
        if wall:
            row.update(wall)
            row["wall_distance"] = (
                abs(spot - wall["front_wall_strike"]) / spot if spot > 0 else None
            )
        else:
            row.update(
                {
                    "front_exp_date": None,
                    "front_days_to_expiry": None,
                    "front_wall_strike": None,
                    "front_wall_oi": None,
                    "wall_distance": None,
                }
            )
        rows.append(row)
        previous_flip_row = row

    for index, row in enumerate(rows):
        row["session_index"] = index
    return rows, diagnostics


def build_expiry_events(
    rows: Sequence[Dict[str, Any]],
    prices: Dict[str, float],
    cutoff: str,
) -> List[Dict[str, Any]]:
    """Eventos de véspera de vencimento para a meta de proximidade da parede."""
    events = []
    for row in rows:
        exp_date = row.get("front_exp_date")
        wall = row.get("front_wall_strike")
        if not exp_date or wall is None or row.get("wall_distance") is None:
            continue
        if next_session(row["date"]) != exp_date:
            continue
        if exp_date > cutoff or exp_date not in prices or prices[exp_date] <= 0:
            continue
        close = prices[exp_date]
        pin = abs(close / wall - 1.0) <= 0.01
        event = dict(row)
        event.update(
            {
                "event_date": row["date"],
                "event_target_date": exp_date,
                "target_date": exp_date,
                "expiry_close": close,
                "expiry_pin": 1.0 if pin else 0.0,
                "expiry_return": close / row["spot"] - 1.0 if row.get("spot") else None,
            }
        )
        events.append(event)
    return events


# ─────────────────────────────────────────────────────────────────────────────
# HMM, calibração, bootstrap e avaliação walk-forward
# ─────────────────────────────────────────────────────────────────────────────


def _logsumexp(values: np.ndarray) -> float:
    max_value = float(np.max(values))
    if not math.isfinite(max_value):
        return max_value
    return max_value + math.log(float(np.sum(np.exp(values - max_value))))


def _emission_logprob(x: np.ndarray, means: np.ndarray, covs: np.ndarray) -> np.ndarray:
    diff = x[:, None, :] - means[None, :, :]
    var = covs[None, :, :]
    return -0.5 * np.sum(np.log(2.0 * math.pi * var) + (diff * diff) / var, axis=2)


def _hmm_forward_backward(
    logb: np.ndarray,
    weights: np.ndarray,
    trans: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, float]:
    n, states = logb.shape
    eps = 1e-12
    log_pi = np.log(np.clip(weights, eps, 1.0))
    log_a = np.log(np.clip(trans, eps, 1.0))
    alpha = np.zeros((n, states))
    beta = np.zeros((n, states))
    alpha[0] = log_pi + logb[0]
    scale = _logsumexp(alpha[0])
    alpha[0] -= scale
    loglik = scale
    for t in range(1, n):
        for j in range(states):
            alpha[t, j] = _logsumexp(alpha[t - 1] + log_a[:, j]) + logb[t, j]
        scale = _logsumexp(alpha[t])
        alpha[t] -= scale
        loglik += scale
    for t in range(n - 2, -1, -1):
        for i in range(states):
            beta[t, i] = _logsumexp(
                log_a[i, :] + logb[t + 1, :] + beta[t + 1, :]
            )
        scale = _logsumexp(alpha[t] + beta[t])
        if math.isfinite(scale):
            beta[t] -= scale
    gamma = alpha + beta
    gamma = gamma - gamma.max(axis=1, keepdims=True)
    gamma = np.exp(gamma)
    gamma /= gamma.sum(axis=1, keepdims=True)
    xi_sum = np.zeros((states, states))
    for t in range(n - 1):
        log_xi = (
            alpha[t, :, None]
            + log_a
            + logb[t + 1, None, :]
            + beta[t + 1, None, :]
        )
        max_log = float(np.max(log_xi))
        xi = np.exp(log_xi - max_log)
        total = float(np.sum(xi))
        if total > 0:
            xi_sum += xi / total
    return gamma, xi_sum, float(loglik)


def fit_hmm2(
    X: Sequence[Sequence[float]],
    seed: int = SEED,
    max_iter: int = 200,
    tol: float = 1e-6,
) -> Optional[Dict[str, Any]]:
    """HMM gaussiano de 2 estados (EM/Baum-Welch) determinístico em NumPy.

    Estados são ordenados por variância crescente da primeira dimensão
    (retorno). Retorna ``None`` se o ajuste não convergir ou for degenerado.
    """
    array = np.asarray(X, dtype=float)
    if array.ndim != 2 or array.shape[0] < 6 or array.shape[1] < 1:
        return None
    if not np.isfinite(array).all():
        return None
    n, dim = array.shape
    floor = 1e-4
    vol_proxy = array[:, 1] if dim > 1 else np.abs(array[:, 0])
    order = np.argsort(vol_proxy)
    best: Optional[Dict[str, Any]] = None
    rng = random.Random(int(seed))
    quantiles = (0.5, 0.3, 0.7)
    for restart, quantile in enumerate(quantiles):
        split = max(1, min(n - 1, int(round(n * quantile))))
        low_idx = order[:split]
        high_idx = order[split:]
        if len(low_idx) < 2 or len(high_idx) < 2:
            continue
        means = np.vstack(
            [
                array[low_idx].mean(axis=0),
                array[high_idx].mean(axis=0),
            ]
        )
        covs = np.vstack(
            [
                array[low_idx].var(axis=0) + floor,
                array[high_idx].var(axis=0) + floor,
            ]
        )
        weights = np.array([0.5, 0.5], dtype=float)
        trans = np.array([[0.95, 0.05], [0.05, 0.95]], dtype=float)
        if restart > 0:
            noise = np.array(
                [[rng.uniform(-0.01, 0.01) for _ in range(dim)] for _ in range(2)]
            )
            means = means + noise
        previous_ll: Optional[float] = None
        converged = False
        iterations = 0
        for iteration in range(1, max_iter + 1):
            iterations = iteration
            logb = _emission_logprob(array, means, covs)
            gamma, xi_sum, loglik = _hmm_forward_backward(logb, weights, trans)
            if not math.isfinite(loglik):
                converged = False
                break
            if previous_ll is not None and abs(loglik - previous_ll) < tol * max(1.0, abs(loglik)):
                converged = True
                previous_ll = loglik
                break
            previous_ll = loglik
            gamma_sum = gamma.sum(axis=0)
            if np.any(gamma_sum < 1e-8):
                break
            weights = np.clip(gamma_sum / n, 1e-6, 1.0)
            weights /= weights.sum()
            # Transição agregada a partir de xi_sum (forward-backward com a trans atual).
            trans = np.zeros((2, 2))
            row_sums = xi_sum.sum(axis=1)
            for i in range(2):
                if row_sums[i] > 0:
                    trans[i, :] = xi_sum[i, :] / row_sums[i]
                else:
                    trans[i, :] = [0.95, 0.05] if i == 0 else [0.05, 0.95]
            trans = np.clip(trans, 1e-6, 1.0)
            trans /= trans.sum(axis=1, keepdims=True)
            means = (gamma.T @ array) / gamma_sum[:, None]
            covs = np.zeros((2, dim))
            for k in range(2):
                weights_k = gamma[:, k]
                diff = array - means[k]
                covs[k] = (weights_k[:, None] * diff * diff).sum(axis=0) / max(
                    gamma_sum[k], 1e-8
                )
            covs = np.clip(covs, floor, 1e6)
        if not converged:
            continue
        if not (np.all(np.isfinite(weights)) and np.all(np.isfinite(trans)) and np.all(np.isfinite(means)) and np.all(np.isfinite(covs))):
            continue
        params = {
            "weights": weights,
            "trans": trans,
            "means": means,
            "covs": covs,
            "loglik": float(previous_ll if previous_ll is not None else loglik),
            "iterations": iterations,
            "converged": True,
            "seed": int(seed),
        }
        if best is None or params["loglik"] > best["loglik"]:
            best = params
    if best is None:
        return None
    order_states = np.argsort(best["covs"][:, 0])
    best = dict(best)
    best["weights"] = best["weights"][order_states]
    best["trans"] = best["trans"][np.ix_(order_states, order_states)]
    best["means"] = best["means"][order_states]
    best["covs"] = best["covs"][order_states]
    best["ordered"] = bool(np.all(np.diff(best["covs"][:, 0]) >= 0))
    ratio = (
        math.sqrt(best["covs"][1, 0] / best["covs"][0, 0])
        if best["covs"][0, 0] > 0
        else 0.0
    )
    best["vol_ratio"] = float(ratio)
    best["separated"] = bool(ratio >= 1.05 and float(np.min(best["weights"])) > 0.01)
    return best


def hmm_filter_probs(X: Sequence[Sequence[float]], params: Dict[str, Any]) -> np.ndarray:
    """Probabilidades filtradas causais P(estado_t | x_1..t)."""
    array = np.asarray(X, dtype=float)
    if array.ndim == 1:
        array = array.reshape(-1, 1)
    logb = _emission_logprob(array, params["means"], params["covs"])
    weights = params["weights"]
    trans = params["trans"]
    eps = 1e-12
    log_pi = np.log(np.clip(weights, eps, 1.0))
    log_a = np.log(np.clip(trans, eps, 1.0))
    n, states = logb.shape
    filtered = np.zeros((n, states))
    alpha = log_pi + logb[0]
    scale = _logsumexp(alpha)
    alpha -= scale
    filtered[0] = np.exp(alpha)
    for t in range(1, n):
        for j in range(states):
            alpha[j] = _logsumexp(alpha + log_a[:, j]) + logb[t, j]
        scale = _logsumexp(alpha)
        if math.isfinite(scale):
            alpha -= scale
        filtered[t] = np.exp(alpha)
        filtered[t] /= filtered[t].sum()
    return filtered


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exp_value = math.exp(value)
    return exp_value / (1.0 + exp_value)


def _logit(prob: float) -> float:
    clipped = min(max(float(prob), 1e-9), 1.0 - 1e-9)
    return math.log(clipped / (1.0 - clipped))


def fit_platt(raw_probs: Sequence[Optional[float]], y: Sequence[Optional[float]]) -> Dict[str, Any]:
    """Calibração Platt (logística de 1 variável no logit) no bloco de calibração."""
    pairs = [
        (_logit(float(p)), float(t))
        for p, t in zip(raw_probs, y)
        if p is not None and t is not None and math.isfinite(float(p)) and float(t) in (0.0, 1.0)
    ]
    if len(pairs) < 5:
        return {"a": 0.0, "b": 1.0, "identity": True, "n": len(pairs)}
    z = np.array([p[0] for p in pairs])
    target = np.array([p[1] for p in pairs])
    if float(np.std(z)) < 1e-6 or len(set(target.tolist())) < 2:
        return {"a": 0.0, "b": 1.0, "identity": True, "n": len(pairs)}
    params = np.array([0.0, 1.0])
    reg = 1e-3
    for _ in range(60):
        linear = params[0] + params[1] * z
        prob = 1.0 / (1.0 + np.exp(-np.clip(linear, -30, 30)))
        weight = np.clip(prob * (1.0 - prob), 1e-9, None)
        grad = np.array(
            [
                float(np.sum(prob - target) + reg * params[0]),
                float(np.sum((prob - target) * z) + reg * params[1]),
            ]
        )
        hess = np.array(
            [
                [float(np.sum(weight) + reg), float(np.sum(weight * z))],
                [float(np.sum(weight * z)), float(np.sum(weight * z * z) + reg)],
            ]
        )
        try:
            step = np.linalg.solve(hess, grad)
        except np.linalg.LinAlgError:
            return {"a": 0.0, "b": 1.0, "identity": True, "n": len(pairs)}
        params -= step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    if not np.isfinite(params).all():
        return {"a": 0.0, "b": 1.0, "identity": True, "n": len(pairs)}
    return {
        "a": float(params[0]),
        "b": float(params[1]),
        "identity": False,
        "n": len(pairs),
    }


def apply_platt(params: Dict[str, Any], prob: Optional[float]) -> Optional[float]:
    if prob is None:
        return None
    value = float(prob)
    if not math.isfinite(value):
        return None
    if params.get("identity"):
        return min(max(value, 1e-6), 1.0 - 1e-6)
    linear = params["a"] + params["b"] * _logit(value)
    return min(max(_sigmoid(linear), 1e-6), 1.0 - 1e-6)


def fit_linear(raw_values: Sequence[Optional[float]], y: Sequence[Optional[float]]) -> Dict[str, Any]:
    """Escala linear sem intercepto ajustada só no bloco de calibração."""
    pairs = [
        (float(x), float(t))
        for x, t in zip(raw_values, y)
        if x is not None and t is not None and math.isfinite(float(x)) and math.isfinite(float(t))
    ]
    if len(pairs) < 5:
        return {"b": 1.0, "identity": True, "n": len(pairs)}
    x = np.array([p[0] for p in pairs])
    target = np.array([p[1] for p in pairs])
    denominator = float(np.sum(x * x))
    if denominator < 1e-12:
        return {"b": 1.0, "identity": True, "n": len(pairs)}
    b = float(np.sum(x * target) / denominator)
    if not math.isfinite(b) or b <= 0:
        return {"b": 1.0, "identity": True, "n": len(pairs)}
    return {"b": b, "identity": False, "n": len(pairs)}


def apply_linear(params: Dict[str, Any], value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if params.get("identity"):
        return max(0.0, number)
    return max(0.0, params["b"] * number)


def block_bootstrap_ci(
    differences: Sequence[float],
    block: int = WALK_FORWARD["bootstrap_block"],
    samples: int = WALK_FORWARD["bootstrap_samples"],
    seed: int = WALK_FORWARD["bootstrap_seed"],
    alpha: float = 0.05,
) -> Optional[Dict[str, Any]]:
    """IC de 95% para média de diferenças por reamostragem em blocos móveis."""
    values = [float(v) for v in differences if v is not None and math.isfinite(float(v))]
    n = len(values)
    if n < 2:
        return None
    block = max(1, min(int(block), n))
    rng = random.Random(int(seed))
    means = []
    for _ in range(int(samples)):
        chosen = []
        while len(chosen) < n:
            start = rng.randrange(n)
            for offset in range(block):
                chosen.append(values[(start + offset) % n])
                if len(chosen) >= n:
                    break
        means.append(sum(chosen) / n)
    means.sort()
    low_index = max(0, int(math.floor((alpha / 2.0) * samples)) - 1)
    high_index = min(samples - 1, int(math.ceil((1.0 - alpha / 2.0) * samples)) - 1)
    return {
        "n": n,
        "block": block,
        "samples": int(samples),
        "seed": int(seed),
        "mean_diff": sum(values) / n,
        "ci_low": means[low_index],
        "ci_high": means[high_index],
    }


def promotion_decision(
    candidate_metric: Optional[float],
    baseline_metric: Optional[float],
    bootstrap: Optional[Dict[str, Any]],
    candidate_coverage: Optional[float],
    baseline_coverage: Optional[float],
    stable: bool = True,
) -> str:
    """Promoção só com IC 95% inteiramente abaixo de zero e sem perda de cobertura."""
    if candidate_metric is None or baseline_metric is None or bootstrap is None or not stable:
        return "inconclusivo"
    if candidate_coverage is None or baseline_coverage is None:
        return "inconclusivo"
    if candidate_coverage + 1e-12 < baseline_coverage:
        return "nao_promover"
    if bootstrap["ci_high"] < 0:
        return "promover"
    if bootstrap["ci_low"] > 0:
        return "nao_promover"
    return "inconclusivo"


def session_folds(
    n_sessions: int,
    min_train: int = WALK_FORWARD["min_train"],
    calibration: int = WALK_FORWARD["calibration"],
    test_step: int = WALK_FORWARD["test_step"],
) -> List[Dict[str, int]]:
    folds = []
    start = int(min_train) + int(calibration)
    while start < n_sessions:
        folds.append(
            {
                "train_end": start - int(calibration),
                "cal_end": start,
                "test_start": start,
                "test_end": min(n_sessions, start + int(test_step)),
            }
        )
        start += int(test_step)
    return folds


def _calibration_bins(probs: Sequence[float], targets: Sequence[float], bins: int = 5) -> Tuple[List[Dict[str, Any]], Optional[float]]:
    if not probs:
        return [], None
    table = []
    ece = 0.0
    total = len(probs)
    for index in range(bins):
        low = index / bins
        high = (index + 1) / bins
        members = [
            (p, t)
            for p, t in zip(probs, targets)
            if (low <= p < high) or (index == bins - 1 and p >= low)
        ]
        if not members:
            table.append(
                {
                    "range": f"{low:.1f}-{high:.1f}",
                    "n": 0,
                    "mean_pred": None,
                    "observed": None,
                }
            )
            continue
        mean_pred = sum(p for p, _ in members) / len(members)
        observed = sum(t for _, t in members) / len(members)
        ece += (len(members) / total) * abs(mean_pred - observed)
        table.append(
            {
                "range": f"{low:.1f}-{high:.1f}",
                "n": len(members),
                "mean_pred": mean_pred,
                "observed": observed,
            }
        )
    return table, ece


def _hmm_feature_vector(row: Dict[str, Any]) -> Optional[List[float]]:
    ret = _finite(row.get("ret_1d"))
    rv = _finite(row.get("rv_5d"))
    d_iv = _finite(row.get("d_iv"))
    if ret is None or rv is None or d_iv is None:
        return None
    return [ret, rv, d_iv]


def evaluate_target(
    target_name: str,
    target_rows: Sequence[Dict[str, Any]],
    session_rows: Sequence[Dict[str, Any]],
    label_getter,
    *,
    cutoff: str,
    min_train: int = WALK_FORWARD["min_train"],
    calibration: int = WALK_FORWARD["calibration"],
    test_step: int = WALK_FORWARD["test_step"],
    directional_p_up: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Avalia candidatos walk-forward numa meta binária ou de magnitude."""
    metric = PRIMARY_METRICS[target_name]
    is_probability = metric == "Brier"
    folds_def = session_folds(len(session_rows), min_train, calibration, test_step)
    if not folds_def:
        return {
            "target": target_name,
            "primary_metric": metric,
            "n_events": len(target_rows),
            "candidates": {},
            "folds": [],
            "note": "historico insuficiente para dobras walk-forward",
        }
    date_to_index = {row["date"]: int(row.get("session_index", index)) for index, row in enumerate(session_rows)}
    # Garante session_index coerente para eventos derivados.
    prepared = []
    for row in target_rows:
        item = dict(row)
        if "session_index" not in item:
            event_date = item.get("date") or item.get("event_date")
            if event_date not in date_to_index:
                continue
            item["session_index"] = date_to_index[event_date]
        label = label_getter(item)
        if label is None:
            continue
        item["_label"] = float(label)
        prepared.append(item)
    prepared.sort(key=lambda r: (int(r["session_index"]), str(r.get("date"))))

    candidates = [
        "historico",
        "convencao_atual",
        "sem_gregas",
        "hmm",
    ]
    if target_name == "continuacao_reversao":
        # O modelo direcional existente também entra como referência.
        candidates.append("modelo_direcional")

    predictions: Dict[str, Dict[str, Dict[str, Any]]] = {
        candidate: {} for candidate in candidates
    }
    fold_infos = []
    hmm_fits = []
    n_pending = 0

    for fold_index, fold in enumerate(folds_def):
        test_rows_all = [
            row for row in prepared if fold["test_start"] <= int(row["session_index"]) < fold["test_end"]
        ]
        if not test_rows_all:
            continue
        first_test_date = str(session_rows[fold["test_start"]]["date"])
        matured_test = [
            row
            for row in test_rows_all
            if row.get("target_date") and row["target_date"] <= cutoff
        ]
        n_pending += len(test_rows_all) - len(matured_test)
        if not matured_test:
            continue
        train = [
            row
            for row in prepared
            if int(row["session_index"]) < fold["train_end"]
            and row.get("target_date")
            and row["target_date"] < first_test_date
            and row["target_date"] <= cutoff
        ]
        calib = [
            row
            for row in prepared
            if fold["train_end"] <= int(row["session_index"]) < fold["cal_end"]
            and row.get("target_date")
            and row["target_date"] < first_test_date
            and row["target_date"] <= cutoff
        ]
        if not train:
            continue
        y_train = [row["_label"] for row in train]
        y_calib = [row["_label"] for row in calib]
        y_test = [row["_label"] for row in matured_test]
        n_train = len(train)
        n_calib = len(calib)
        n_test = len(matured_test)

        def predict_historico(train_rows, calib_rows, test_rows):
            mean_y = sum(r["_label"] for r in train_rows) / len(train_rows)
            raw_cal = [mean_y for _ in calib_rows]
            raw_test = [mean_y for _ in test_rows]
            return raw_cal, raw_test

        def predict_regime(train_rows, calib_rows, test_rows, value_fn):
            global_mean = sum(value_fn(r) for r in train_rows) / len(train_rows)
            group_values: Dict[str, List[float]] = {}
            for row in train_rows:
                regime = str(row.get("gamma_regime") or "indisponivel")
                group_values.setdefault(regime, []).append(value_fn(row))
            group_mean = {
                regime: sum(vals) / len(vals) for regime, vals in group_values.items()
            }
            raw_cal = [
                group_mean.get(str(r.get("gamma_regime") or "indisponivel"), global_mean)
                for r in calib_rows
            ]
            raw_test = [
                group_mean.get(str(r.get("gamma_regime") or "indisponivel"), global_mean)
                for r in test_rows
            ]
            return raw_cal, raw_test

        def predict_sem_gregas(train_rows, calib_rows, test_rows):
            if target_name == "volatilidade_futura" or target_name == "movimento_apos_flip":
                raw_cal = [_finite(r.get("abs_ret_5d")) for r in calib_rows]
                raw_test = [_finite(r.get("abs_ret_5d")) for r in test_rows]
                fallback = sum(r["_label"] for r in train_rows) / len(train_rows)
                raw_cal = [v if v is not None else fallback for v in raw_cal]
                raw_test = [v if v is not None else fallback for v in raw_test]
                return raw_cal, raw_test
            if target_name == "continuacao_reversao":
                groups: Dict[str, List[float]] = {}
                for row in train_rows:
                    ret = _finite(row.get("ret_1d"))
                    key = "alta" if ret is not None and ret > 0 else "baixa" if ret is not None and ret < 0 else "indisponivel"
                    groups.setdefault(key, []).append(row["_label"])
                global_mean = sum(r["_label"] for r in train_rows) / len(train_rows)
                group_mean = {k: sum(v) / len(v) for k, v in groups.items()}
                def value(row):
                    ret = _finite(row.get("ret_1d"))
                    key = "alta" if ret is not None and ret > 0 else "baixa" if ret is not None and ret < 0 else "indisponivel"
                    return group_mean.get(key, global_mean)
                return [value(r) for r in calib_rows], [value(r) for r in test_rows]
            # parede_no_vencimento: frequência histórica por proximidade à parede
            near_limit = 0.03
            groups: Dict[str, List[float]] = {}
            for row in train_rows:
                dist = _finite(row.get("wall_distance"))
                key = "perto" if dist is not None and dist <= near_limit else "longe"
                groups.setdefault(key, []).append(row["_label"])
            global_mean = sum(r["_label"] for r in train_rows) / len(train_rows)
            group_mean = {k: sum(v) / len(v) for k, v in groups.items()}
            def value(row):
                dist = _finite(row.get("wall_distance"))
                key = "perto" if dist is not None and dist <= near_limit else "longe"
                return group_mean.get(key, global_mean)
            return [value(r) for r in calib_rows], [value(r) for r in test_rows]

        candidates_raw = {
            "historico": predict_historico(train, calib, matured_test),
            "convencao_atual": predict_regime(train, calib, matured_test, lambda r: r["_label"]),
            "sem_gregas": predict_sem_gregas(train, calib, matured_test),
        }

        # Modelo direcional existente convertido em probabilidade de continuação.
        if target_name == "continuacao_reversao" and directional_p_up is not None:
            raw_cal, raw_test = [], []
            for rows_group, target_list in ((calib, raw_cal), (matured_test, raw_test)):
                for row in rows_group:
                    p_up = directional_p_up.get(row["date"])
                    ret = _finite(row.get("ret_1d"))
                    if p_up is None or ret is None or ret == 0:
                        target_list.append(None)
                    else:
                        target_list.append(float(p_up) if ret > 0 else 1.0 - float(p_up))
            candidates_raw["modelo_direcional"] = (raw_cal, raw_test)

        # HMM ajustado somente no treino; filtragem causal até cada data.
        hmm_raw_cal: List[Optional[float]] = [None] * len(calib)
        hmm_raw_test: List[Optional[float]] = [None] * len(matured_test)
        hmm_train_features = []
        hmm_train_indices = []
        for idx, row in enumerate(train):
            vector = _hmm_feature_vector(row)
            if vector is not None:
                hmm_train_features.append(vector)
                hmm_train_indices.append(idx)
        fit_ok = False
        if len(hmm_train_features) >= 20:
            train_array = np.asarray(hmm_train_features, dtype=float)
            mean = train_array.mean(axis=0)
            scale = train_array.std(axis=0)
            scale = np.where(scale > 1e-9, scale, 1.0)
            standardized_train = (train_array - mean) / scale
            params = fit_hmm2(standardized_train, seed=SEED + fold_index)
            if params is not None and params.get("converged"):
                fit_ok = True
                hmm_fits.append(
                    {
                        "fold": fold_index,
                        "converged": True,
                        "iterations": params.get("iterations"),
                        "vol_ratio": params.get("vol_ratio"),
                        "separated": params.get("separated"),
                        "ordered": params.get("ordered"),
                        "n_train": len(hmm_train_features),
                    }
                )
                # Estatística da meta por estado no treino.
                filtered_train = hmm_filter_probs(standardized_train, params)
                state_values = []
                for state in range(2):
                    members = [
                        train[hmm_train_indices[i]]["_label"]
                        for i in range(len(hmm_train_indices))
                        if filtered_train[i, state] >= 0.5
                    ]
                    if not members:
                        members = [train[i]["_label"] for i in range(len(train))]
                    state_values.append(sum(members) / len(members))
                # Filtragem causal ao longo da sequência do treino até o teste.
                sequence = []
                sequence_meta = []
                for idx, row in enumerate(train):
                    vector = _hmm_feature_vector(row)
                    if vector is not None:
                        sequence.append(vector)
                        sequence_meta.append(("train", idx))
                for idx, row in enumerate(calib):
                    vector = _hmm_feature_vector(row)
                    if vector is not None:
                        sequence.append(vector)
                        sequence_meta.append(("calib", idx))
                for idx, row in enumerate(matured_test):
                    vector = _hmm_feature_vector(row)
                    if vector is not None:
                        sequence.append(vector)
                        sequence_meta.append(("test", idx))
                if sequence:
                    sequence_array = (np.asarray(sequence, dtype=float) - mean) / scale
                    filtered = hmm_filter_probs(sequence_array, params)
                    for meta, probs in zip(sequence_meta, filtered):
                        kind, idx = meta
                        value = float(probs[0] * state_values[0] + probs[1] * state_values[1])
                        if kind == "calib":
                            hmm_raw_cal[idx] = value
                        elif kind == "test":
                            hmm_raw_test[idx] = value
            else:
                hmm_fits.append(
                    {
                        "fold": fold_index,
                        "converged": False,
                        "iterations": None,
                        "vol_ratio": None,
                        "separated": False,
                        "ordered": False,
                        "n_train": len(hmm_train_features),
                    }
                )
        else:
            hmm_fits.append(
                {
                    "fold": fold_index,
                    "converged": False,
                    "iterations": None,
                    "vol_ratio": None,
                    "separated": False,
                    "ordered": False,
                    "n_train": len(hmm_train_features),
                }
            )
        candidates_raw["hmm"] = (hmm_raw_cal, hmm_raw_test)

        for candidate, (raw_cal, raw_test) in candidates_raw.items():
            if is_probability:
                calibrator = fit_platt(raw_cal, y_calib)
            else:
                calibrator = fit_linear(raw_cal, y_calib)
            for row, y_value, raw_value in zip(matured_test, y_test, raw_test):
                if candidate == "hmm" and not fit_ok:
                    pred_value = None
                else:
                    pred_value = (
                        apply_platt(calibrator, raw_value)
                        if is_probability
                        else apply_linear(calibrator, raw_value)
                    )
                if pred_value is not None:
                    predictions[candidate][row["date"]] = {
                        "y": y_value,
                        "pred": pred_value,
                        "date": row["date"],
                    }
        fold_infos.append(
            {
                "fold": fold_index,
                "train_end": fold["train_end"],
                "cal_end": fold["cal_end"],
                "test_start": fold["test_start"],
                "test_end": fold["test_end"],
                "first_test_date": first_test_date,
                "n_train": n_train,
                "n_calib": n_calib,
                "n_test": n_test,
                "n_test_pending": len(test_rows_all) - len(matured_test),
                "hmm_fit": bool(fit_ok),
            }
        )

    # Estabilidade global do HMM.
    hmm_converged = sum(1 for item in hmm_fits if item.get("converged"))
    hmm_ordered = sum(
        1 for item in hmm_fits if item.get("converged") and item.get("separated") and item.get("ordered")
    )
    hmm_rate_conv = hmm_converged / len(hmm_fits) if hmm_fits else 0.0
    hmm_rate_ordered = hmm_ordered / len(hmm_fits) if hmm_fits else 0.0
    hmm_stable = (
        bool(hmm_fits)
        and hmm_rate_conv >= WALK_FORWARD["hmm_min_convergence"]
        and hmm_rate_ordered >= WALK_FORWARD["hmm_min_ordered"]
    )
    if not hmm_stable:
        predictions.pop("hmm", None)

    eligible_test_dates: set = set()
    for fold in fold_infos:
        eligible_test_dates.update(
            row["date"]
            for row in prepared
            if fold["test_start"] <= int(row["session_index"]) < fold["test_end"]
            and row.get("target_date")
            and row["target_date"] <= cutoff
        )
    baseline_by_date = {
        date: item["pred"] for date, item in predictions.get("historico", {}).items()
    }
    baseline_losses = {}
    for date, item in predictions.get("historico", {}).items():
        y = item["y"]
        pred = item["pred"]
        baseline_losses[date] = (pred - y) ** 2 if is_probability else abs(pred - y)

    candidates_out: Dict[str, Any] = {}
    baseline_metric = None
    for candidate, by_date in predictions.items():
        items = sorted(by_date.values(), key=lambda item: item["date"])
        if not items:
            candidates_out[candidate] = {
                "n": 0,
                "coverage": 0.0 if eligible_test_dates else None,
                "abstentions": len(eligible_test_dates),
                "metric": None,
                "ece": None,
                "calibration": [],
                "vs_baseline": None,
                "decision": "inconclusivo",
            }
            continue
        ys = [item["y"] for item in items]
        preds = [item["pred"] for item in items]
        if is_probability:
            losses = [(p - y) ** 2 for p, y in zip(preds, ys)]
            calibration, ece = _calibration_bins(preds, ys)
        else:
            losses = [abs(p - y) for p, y in zip(preds, ys)]
            calibration, ece = [], None
        metric_value = sum(losses) / len(losses)
        if candidate == "historico":
            baseline_metric = metric_value
        common_diffs = []
        for item in items:
            date = item["date"]
            if date in baseline_losses and candidate != "historico":
                candidate_loss = (
                    (item["pred"] - item["y"]) ** 2
                    if is_probability
                    else abs(item["pred"] - item["y"])
                )
                common_diffs.append(candidate_loss - baseline_losses[date])
        bootstrap = (
            block_bootstrap_ci(common_diffs)
            if candidate != "historico"
            else None
        )
        coverage = len(items) / len(eligible_test_dates) if eligible_test_dates else None
        baseline_coverage = (
            len(predictions.get("historico", {})) / len(eligible_test_dates)
            if eligible_test_dates
            else None
        )
        decision = (
            promotion_decision(
                metric_value,
                baseline_metric,
                bootstrap,
                coverage,
                baseline_coverage,
                stable=(hmm_stable if candidate == "hmm" else True),
            )
            if candidate != "historico"
            else "referencia"
        )
        candidates_out[candidate] = {
            "n": len(items),
            "coverage": coverage,
            "abstentions": max(0, len(eligible_test_dates) - len(items)),
            "metric": metric_value,
            "ece": ece,
            "calibration": calibration,
            "vs_baseline": bootstrap,
            "decision": decision,
        }

    return {
        "target": target_name,
        "primary_metric": metric,
        "n_events": len(prepared),
        "n_test_eligible": len(eligible_test_dates),
        "n_pending": n_pending,
        "hmm": {
            "folds": len(hmm_fits),
            "converged": hmm_converged,
            "ordered": hmm_ordered,
            "convergence_rate": hmm_rate_conv,
            "ordered_rate": hmm_rate_ordered,
            "stable": hmm_stable,
            "details": hmm_fits,
        },
        "candidates": candidates_out,
        "folds": fold_infos,
        "predictions": predictions,
    }


def run_walkforward_backtest(
    data_dir: str = DATA_DIR,
    prices_path: str = PRICES_DEFAULT,
    cutoff: Optional[str] = None,
    rate: float = DEFAULT_RATE,
) -> Dict[str, Any]:
    """Executa as quatro metas walk-forward com as referências pré-registradas."""
    cutoff = cutoff or WALK_FORWARD["cutoff"]
    rows, diagnostics = build_walkforward_rows(data_dir, prices_path, cutoff, rate=rate)
    prices = load_price_history(prices_path)
    if not rows:
        return {
            "dataset": diagnostics,
            "targets": {},
            "note": "sem sessões utilizáveis",
        }

    # Modelo direcional existente para a meta de continuação/reversão.
    directional_rows = []
    for row in rows:
        directional_rows.append(
            {
                "date": row["date"],
                "target_date": row.get("target_date") or row["date"],
                "spot": row.get("spot"),
                "gex": row.get("gex"),
                "dex": row.get("dex"),
                "vex": row.get("vex"),
                "tex": row.get("tex"),
                "oi_total": row.get("oi_total"),
                "pcr_oi": row.get("pcr_oi"),
                "ret_1d": row.get("ret_1d"),
                "rv_5d": row.get("rv_5d"),
                "next_ret": row.get("next_ret"),
            }
        )
    directional_p_up: Dict[str, float] = {}
    try:
        forecast_records = forecast_models.walk_forward(directional_rows)
        for record in forecast_records:
            if record.get("model") == "Logística" and record.get("p_up") is not None:
                directional_p_up[record["date"]] = float(record["p_up"])
        forecast_note = {
            "models": [name for name, _ in forecast_models.MODEL_SPECS],
            "directional_rows": len(forecast_records),
        }
    except Exception as exc:  # pragma: no cover - salvaguarda de pesquisa
        forecast_note = {"error": f"{type(exc).__name__}: {exc}"}

    vol_rows = []
    continuation_rows = []
    flip_rows = []
    for row in rows:
        next_ret = _finite(row.get("next_ret"))
        target_ok = bool(row.get("target_date") and row["target_date"] <= cutoff)
        if next_ret is not None and target_ok:
            vol = dict(row)
            vol["_target_abs_ret"] = abs(next_ret)
            vol_rows.append(vol)
            ret_current = _finite(row.get("ret_1d"))
            if ret_current is not None and ret_current != 0 and next_ret != 0:
                continuation = dict(row)
                continuation["_target_continuation"] = (
                    1.0 if ret_current * next_ret > 0 else 0.0
                )
                continuation_rows.append(continuation)
        if row.get("flip_cross") and next_ret is not None and target_ok:
            flip_event = dict(row)
            flip_event["_target_abs_ret"] = abs(next_ret)
            flip_rows.append(flip_event)

    expiry_events = build_expiry_events(rows, prices, cutoff)

    targets = {}
    targets["volatilidade_futura"] = evaluate_target(
        "volatilidade_futura",
        vol_rows,
        rows,
        lambda row: row.get("_target_abs_ret"),
        cutoff=cutoff,
    )
    targets["continuacao_reversao"] = evaluate_target(
        "continuacao_reversao",
        continuation_rows,
        rows,
        lambda row: row.get("_target_continuation"),
        cutoff=cutoff,
        directional_p_up=directional_p_up,
    )
    targets["movimento_apos_flip"] = evaluate_target(
        "movimento_apos_flip",
        flip_rows,
        rows,
        lambda row: row.get("_target_abs_ret"),
        cutoff=cutoff,
    )
    targets["parede_no_vencimento"] = evaluate_target(
        "parede_no_vencimento",
        expiry_events,
        rows,
        lambda row: row.get("expiry_pin"),
        cutoff=cutoff,
    )

    return {
        "dataset": {
            **diagnostics,
            "sessions_usable": len(rows),
            "first_session": rows[0]["date"],
            "last_session": rows[-1]["date"],
            "sessions_with_flip": sum(1 for row in rows if row.get("flip") is not None),
            "flip_crossings": sum(1 for row in rows if row.get("flip_cross")),
            "expiry_events": len(expiry_events),
            "matured_next_returns": len(vol_rows),
            "continuation_events": len(continuation_rows),
            "flip_cross_events": len(flip_rows),
            "forecast_models": forecast_note,
        },
        "meta": {
            "version": BACKTEST_VERSION,
            "seed": SEED,
            "cutoff": cutoff,
            "window": dict(WALK_FORWARD),
        },
        "targets": targets,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Orquestração, relatório e CLI
# ─────────────────────────────────────────────────────────────────────────────


def run_backtest(
    data_dir: str = DATA_DIR,
    prices_path: str = PRICES_DEFAULT,
    cutoff: Optional[str] = None,
    seed: int = SEED,
    max_sessions: Optional[int] = None,
) -> Dict[str, Any]:
    """Executa reconstrução e walk-forward com o protocolo pré-registrado."""
    cutoff = cutoff or WALK_FORWARD["cutoff"]
    reconstruction = run_reconstruction_backtest(
        data_dir=data_dir,
        prices_path=prices_path,
        cutoff=cutoff,
        seed=seed,
        max_sessions=max_sessions,
    )
    walkforward = run_walkforward_backtest(
        data_dir=data_dir,
        prices_path=prices_path,
        cutoff=cutoff,
    )
    return {
        "version": BACKTEST_VERSION,
        "seed": int(seed),
        "cutoff": cutoff,
        "reconstruction": reconstruction,
        "walkforward": walkforward,
    }


def render_preregistration() -> str:
    return """## 1. Pré-registro (escrito antes de abrir o teste final)

- **Versão:** `exposure-backtest-v1` · **Corte:** `2026-12-17` · **Semente:** `42`. Versões congeladas: `iv-prior-exact-v1`, `iv-local-interp-r5-v1`, `iv-combined-bisect-r5-term-prior-v1`, `hmm2-gauss-diag-em-v1` e os modelos de `bova11_forecast_models` (`referencia-freq-v1`, `logistica-l2-c0.1-v1`, `rf-120-d3-leaf8-s42-v1`, `xgb-60-d2-lr0.04-s42-v1`).
- **Reconstrução:** sessões em ordem cronológica; dados até D; máscaras determinísticas `isolated` (1 em cada 4 pernas), `strikes` (blocos de 3 strikes a cada 8), `expiry` (vencimentos alternados) e `pattern_17_12` (duas primeiras mensais preservadas, demais ocultas). Pernas ocultas perdem gregas, IV, XLSX e `last`; duplicatas são reconciliadas antes.
- **Métodos de IV:** `prior` (mesmo contrato na sessão anterior), `interpolation` (strikes vizinhos do mesmo lado/vencimento, distância máxima R$ 5) e `combined` (inversão por bisseção com limites de arbitragem e spread ≤ 50%, depois interpolação local, variância total entre prazos no mesmo log(K/F), superfície anterior ajustada pela variação ATM e abstenção).
- **Gregas:** Black-Scholes/Merton europeu com taxa `DEFAULT_RATE` (13,75% a.a.), forward por paridade put-call e fallback explícito `q=0` quando a paridade falha. Erro medido contra gregas observadas do CSV.
- **Métricas:** cobertura de IV; erro absoluto e ponderado por OI de gamma, delta, vega e theta; erro de exposição normalizado pelo bruto no universo coberto comum (GEX, DEX, VEX-legado, TEX), com cobertura de bruto e sinal; flip por `find_profile_roots` na mesma convenção, exigindo cobertura de OI por IV ≥ 50% em ambas as curvas; erro do flip em R$ e divergência de existência de raiz. Estratificação por liquidez, fonte da IV, distância ao forward e prazo, com D0/D1 destacado.
- **Walk-forward:** treino expansivo mínimo de 60 sessões, calibração de 20 sessões, blocos de teste de 15 sessões. Treino e calibração só usam alvos com `target_date` anterior à primeira data do teste e ≤ corte; alvos não maturados ficam fora. Calibração Platt para probabilidades e escala linear sem intercepto para magnitudes, identidade com menos de 5 casos.
- **Metas e métricas principais:** `volatilidade_futura` (MAE de |retorno D→D+1|), `continuacao_reversao` (Brier de continuação), `movimento_apos_flip` (MAE de |retorno| após cruzamento do flip), `parede_no_vencimento` (Brier de fechamento do vencimento frente em até 1% do strike de maior OI na véspera).
- **Referências:** `historico` (frequência/média expansiva), `convencao_atual` (regra de regime existente: GEX > 0 Long Gamma, GEX < 0 Short Gamma), `sem_gregas` (volatilidade recente ou distância histórica à parede), `modelo_direcional` (Logística de `bova11_forecast_models` convertida em continuação) e `hmm` (2 estados gaussianos, covariância diagonal, retorno/volatilidade/mudança de IV, Baum-Welch semente 42 no treino, estados ordenados por volatilidade, filtragem causal forward; só permanece se convergir em ≥ 80% das dobras e separar estados em ≥ 80%).
- **Comparação e promoção:** mesmas datas para candidato e referência; IC 95% por blocos móveis de 5 observações, 1.000 reamostragens, semente 42; Brier e ECE (5 faixas) para probabilidades, MAE para magnitudes. Promoção só com IC 95% inteiramente abaixo de zero contra `historico` e sem perda de cobertura; caso contrário, experimental. Nenhum resultado altera placar, sinais ou históricos. A execução é retrospectiva e não substitui teste prospectivo."""


def _fmt(value: Optional[float], decimals: int = 4, percent: bool = False) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    number = float(value)
    if percent:
        number *= 100.0
        return f"{number:.{decimals}f}%"
    return f"{number:.{decimals}f}"


def _fmt_signed(value: Optional[float], decimals: int = 4) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    return f"{float(value):+.{decimals}f}"


def _render_reconstruction(reconstruction: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    dataset = reconstruction.get("dataset", {})
    lines.append("## 2. Resultados da reconstrução de IV, gregas, exposições e flip")
    lines.append("")
    lines.append(
        f"Sessões descobertas: **{dataset.get('sessions_discovered')}** · com preço: **{dataset.get('sessions_with_prices')}** · "
        f"com vencimentos após ingestão: **{dataset.get('sessions_with_expiries')}** · "
        f"descartadas: **{len(dataset.get('skipped', []))}**."
    )
    native = dataset.get("native_17_12")
    if native:
        lines.append("")
        diag = native.get("diagnostics") or {}
        missing_exp = diag.get("missing_greeks_expiries")
        if native.get("expiries_parsed") == 5 and native.get("monthlies_with_greeks") == 2 and missing_exp:
            lines.append(
                "**17/12 nativo:** a ingestão atual leu "
                f"{native.get('expiries_parsed')} vencimentos "
                f"({', '.join(native.get('labels', []))}), "
                f"{native.get('monthlies_with_greeks')} mensais com gregas; os semanais "
                f"({', '.join(missing_exp)}) vieram do layout de volume sem gregas/IV — "
                "exatamente o padrão de 17/12. O mesmo padrão foi reproduzido nos dias completos "
                "pela máscara `pattern_17_12`."
            )
        else:
            lines.append(
                "**17/12 nativo:** a ingestão atual leu "
                f"{native.get('expiries_parsed')} vencimentos ({', '.join(native.get('labels', []))}), "
                f"{native.get('monthlies_with_greeks')} mensais com gregas; o padrão de 17/12 foi "
                "reproduzido nos dias completos pela máscara `pattern_17_12`."
            )
    lines.append("")
    for pattern in MASK_PATTERNS:
        data = reconstruction.get("patterns", {}).get(pattern)
        if not data:
            continue
        lines.append(
            f"### Máscara `{pattern}` — {data.get('sessions')} sessões, {data.get('masked_legs')} pernas ocultas "
            f"({data.get('skipped_pattern')} sessões sem pernas elegíveis)"
        )
        lines.append("")
        lines.append(
            "| Método | IV cob. | Abstenções c/ ref. | IV MAE (p.p.) | gamma MAE / OI | delta MAE / OI | vega MAE / OI | theta MAE / OI | GEX err | DEX err | VEX err | TEX err | flip erro R$ | div. raiz |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        coverage_parts = []
        for method in IV_METHODS:
            method_data = data.get("methods", {}).get(method)
            if not method_data:
                continue
            legs = method_data.get("legs", {})
            greeks = legs.get("greeks", {})
            exposure = method_data.get("exposure", {})
            flip = method_data.get("flip", {})
            abstentions = max(
                0, int(legs.get("n_iv_ref") or 0) - int(legs.get("n_iv_pred") or 0)
            )
            coverage_parts.append(
                f"{method}: "
                + "/".join(
                    _fmt(exposure.get(metric, {}).get("mean_gross_coverage"), 3)
                    for metric in _METRICS
                )
            )

            def greek_cell(name: str) -> str:
                item = greeks.get(name, {})
                return f"{_fmt(item.get('mae'), 4)} / {_fmt(item.get('oi_weighted_mae'), 4)}"

            lines.append(
                "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    method,
                    _fmt(legs.get("iv_coverage"), 3),
                    abstentions,
                    _fmt(legs.get("iv_mae_pp"), 2),
                    greek_cell("gamma"),
                    greek_cell("delta"),
                    greek_cell("vega"),
                    greek_cell("theta"),
                    _fmt(exposure.get("gex", {}).get("mean_error_norm"), 4),
                    _fmt(exposure.get("dex", {}).get("mean_error_norm"), 4),
                    _fmt(exposure.get("vex", {}).get("mean_error_norm"), 4),
                    _fmt(exposure.get("tex", {}).get("mean_error_norm"), 4),
                    _fmt(flip.get("flip_mae_brl"), 3),
                    _fmt(flip.get("divergence_rate"), 3),
                )
            )
        lines.append("")
        lines.append(
            "Cobertura média do bruto (GEX/DEX/VEX/TEX): " + "; ".join(coverage_parts) + "."
        )
        signal_parts = []
        for method in IV_METHODS:
            method_data = data.get("methods", {}).get(method)
            if not method_data:
                continue
            exposure = method_data.get("exposure", {})
            signal_parts.append(
                f"{method}: "
                + "/".join(
                    _fmt(exposure.get(metric, {}).get("signal_agreement"), 3)
                    for metric in _METRICS
                )
            )
        lines.append("")
        lines.append(
            "Concordância de sinal (GEX/DEX/VEX/TEX): " + "; ".join(signal_parts) + "."
        )
        lines.append("")
        # Detalhamento do método combinado (cobertura, sinal, motivos, flip).
        combined = data.get("methods", {}).get("combined")
        if combined:
            lines.append(
                "Método `combined` — cobertura/sinal: "
                + "; ".join(
                    f"{metric}: cobertura {_fmt(combined.get('exposure', {}).get(metric, {}).get('mean_gross_coverage'), 3)}, "
                    f"sinal {_fmt(combined.get('exposure', {}).get(metric, {}).get('signal_agreement'), 3)} "
                    f"(n={combined.get('exposure', {}).get(metric, {}).get('signal_n')})"
                    for metric in _METRICS
                )
                + "."
            )
            flip = combined.get("flip", {})
            lines.append("")
            lines.append(
                f"Flip `combined`: {flip.get('evaluable')} sessões avaliáveis de {flip.get('sessions')} "
                f"(referência insuficiente em {flip.get('ref_insufficient')}; método insuficiente em {flip.get('method_insufficient')}); "
                f"cobertura média referência/método {_fmt(flip.get('mean_ref_coverage'), 3)}/{_fmt(flip.get('mean_method_coverage'), 3)}; "
                f"divergências de existência {flip.get('divergence_count')} ({_fmt(flip.get('divergence_rate'), 3)}); "
                f"erro mediano {_fmt(flip.get('median_flip_error_brl'), 3)}."
            )
            reasons = combined.get("abstention_reasons", {})
            if reasons:
                lines.append("")
                lines.append(
                    "Motivos de abstenção (`combined`): "
                    + ", ".join(f"`{key}` {value}" for key, value in list(reasons.items())[:8])
                    + "."
                )
        lines.append("")

    # Estratificação do método combinado no padrão 17/12 e no agregado dos padrões.
    lines.append("### Estratificação — método `combined`, padrão `pattern_17_12`")
    lines.append("")
    lines.append("| Dimensão | Faixa | Pernas | IV cob. | IV MAE (p.p.) | gamma MAE | gamma OI | delta MAE | vega MAE | theta MAE |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    target_pattern = reconstruction.get("patterns", {}).get("pattern_17_12")
    if target_pattern and target_pattern.get("methods", {}).get("combined"):
        strat = target_pattern["methods"]["combined"].get("stratification", {})
        for dim in ("liquidity", "source_ref", "distance_bucket", "tenor_bucket"):
            for bucket, summary in sorted(strat.get(dim, {}).items()):
                greeks = summary.get("greeks", {})
                lines.append(
                    "| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                        dim,
                        bucket,
                        summary.get("n_masked"),
                        _fmt(summary.get("iv_coverage"), 3),
                        _fmt(summary.get("iv_mae_pp"), 2),
                        _fmt(greeks.get("gamma", {}).get("mae"), 4),
                        _fmt(greeks.get("gamma", {}).get("oi_weighted_mae"), 4),
                        _fmt(greeks.get("delta", {}).get("mae"), 4),
                        _fmt(greeks.get("vega", {}).get("mae"), 4),
                        _fmt(greeks.get("theta", {}).get("mae"), 4),
                    )
                )
    else:
        lines.append("| — | — | — | — | — | — | — | — | — | — |")
    lines.append("")
    return lines


def _render_walkforward(walkforward: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    dataset = walkforward.get("dataset", {})
    lines.append("## 3. Resultados walk-forward (fora da amostra)")
    lines.append("")
    lines.append(
        f"Sessões utilizáveis: **{dataset.get('sessions_usable')}** ({dataset.get('first_session')} a {dataset.get('last_session')}) · "
        f"retornos maduros: **{dataset.get('matured_next_returns')}** · continuação: **{dataset.get('continuation_events')}** · "
        f"cruzamentos de flip: **{dataset.get('flip_crossings')}** · eventos de vencimento: **{dataset.get('expiry_events')}** · "
        f"datas com flip: **{dataset.get('sessions_with_flip')}**."
    )
    lines.append("")
    for target_name in ("volatilidade_futura", "continuacao_reversao", "movimento_apos_flip", "parede_no_vencimento"):
        target = walkforward.get("targets", {}).get(target_name)
        if not target:
            continue
        lines.append(
            f"### Meta `{target_name}` — métrica principal **{target.get('primary_metric')}** · "
            f"eventos {target.get('n_events')} · teste elegível {target.get('n_test_eligible')} · pendentes {target.get('n_pending')}"
        )
        lines.append("")
        lines.append("| Candidato | n | Cobertura | Abstenções | Métrica | ECE | Δ IC95% vs histórico | Decisão |")
        lines.append("|---|---:|---:|---:|---:|---:|---|---|")
        for candidate in ("historico", "convencao_atual", "sem_gregas", "modelo_direcional", "hmm"):
            info = target.get("candidates", {}).get(candidate)
            if not info:
                continue
            boot = info.get("vs_baseline")
            ci = (
                f"{_fmt_signed(boot.get('mean_diff'), 4)} [{_fmt(boot.get('ci_low'), 4)}, {_fmt(boot.get('ci_high'), 4)}]"
                if boot
                else "—"
            )
            lines.append(
                "| {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    candidate,
                    info.get("n"),
                    _fmt(info.get("coverage"), 3),
                    info.get("abstentions"),
                    _fmt(info.get("metric"), 4),
                    _fmt(info.get("ece"), 4),
                    ci,
                    info.get("decision"),
                )
            )
        calibration_lines = []
        for candidate in ("historico", "convencao_atual", "sem_gregas", "modelo_direcional", "hmm"):
            info = target.get("candidates", {}).get(candidate)
            if not info or not info.get("calibration"):
                continue
            parts = []
            for bucket in info["calibration"]:
                if not bucket.get("n"):
                    continue
                parts.append(
                    f"{bucket['range']}: n={bucket['n']} "
                    f"{_fmt(bucket.get('mean_pred'), 3)}→{_fmt(bucket.get('observed'), 3)}"
                )
            if parts:
                calibration_lines.append(f"`{candidate}` — " + "; ".join(parts))
        if calibration_lines:
            lines.append("")
            lines.append("Faixas de calibração (previsto→observado): " + " · ".join(calibration_lines) + ".")
        hmm = target.get("hmm", {})
        lines.append("")
        lines.append(
            f"HMM: {hmm.get('converged')}/{hmm.get('folds')} dobras convergiram; "
            f"{hmm.get('ordered')} com estados ordenados/separação; estável={hmm.get('stable')}."
        )
        if not hmm.get("stable"):
            lines.append("HMM não atingiu o critério pré-registrado de estabilidade: prevalece apenas a referência.")
        lines.append("")
    promoted = []
    for target_name, target in walkforward.get("targets", {}).items():
        for candidate, info in target.get("candidates", {}).items():
            if info.get("decision") == "promover":
                promoted.append(f"{target_name}/{candidate}")
    if promoted:
        lines.append(
            "**Promoção:** candidatos que atenderam ao critério pré-registrado: "
            + ", ".join(promoted)
            + " (ainda dependem de decisão humana e teste prospectivo)."
        )
    else:
        lines.append(
            "**Promoção:** nenhum candidato atendeu ao critério pré-registrado; todos permanecem experimentais."
        )
    lines.append("")
    return lines


def _render_results_body(results: Dict[str, Any]) -> str:
    lines: List[str] = []
    recon = results.get("reconstruction", {})
    lines.extend(_render_reconstruction(recon))
    walk = results.get("walkforward", {})
    if walk:
        lines.extend(_render_walkforward(walk))
    lines.append("## 4. Limitações e leitura")
    lines.append("")
    lines.append(
        "- **Retrospectivo:** a auditoria de 17/12 e os relatórios anteriores já examinaram parte da amostra; "
        "não é um teste prospectivo independente. Nenhum candidato é promovido ao placar ou às recomendações."
    )
    native = recon.get("dataset", {}).get("native_17_12") or {}
    if native.get("expiries_parsed") == 5 and native.get("monthlies_with_greeks") == 2:
        lines.append(
            "- **17/12 nativo:** a ingestão leu cinco vencimentos; os três semanais vieram do layout de volume "
            "sem gregas/IV e as duas mensais têm gregas. O padrão foi reproduzido também em dias completos pela máscara "
            "`pattern_17_12`; pernas ocultas já sem resposta observada não são contabilizadas como erro."
        )
    else:
        lines.append(
            "- **17/12 nativo:** a ingestão não leu os cinco vencimentos esperados; o padrão foi reproduzido em dias "
            "completos pela máscara `pattern_17_12` e a diferença fica registrada como limitação."
        )
    lines.append(
        "- **Gregas de referência:** as gregas observadas dos CSVs vêm do modelo do provedor (possivelmente americanas, "
        "outra taxa/forward); a reconstrução usa Black-Scholes/Merton europeu com taxa fixa e forward por paridade. "
        "O erro inclui, portanto, diferença de modelo, não só de IV."
    )
    lines.append(
        "- **Cobertura e abstenções:** IV observada falta em parte das pernas; os métodos não preenchem lacunas "
        "silenciosamente. O erro de exposição é calculado no universo coberto comum e a cobertura de bruto é exibida. "
        "O VEX segue a convenção legada de vega×OI (escala do provedor não confirmada)."
    )
    lines.append(
        "- **Flips:** a curva de referência e a estimada usam a mesma convenção BS(S), mesma grade de spots e o "
        "mesmo limite de cobertura (≥ 50% do OI com IV). Sessões com cobertura insuficiente são abstenções, não "
        "divergências. O flip é uma raiz de GEX(S), não uma posição observada de dealers."
    )
    lines.append(
        "- **Walk-forward:** amostras de cruzamento de flip e de vencimento são pequenas; intervalos por blocos "
        "móveis não corrigem seleção retrospectiva nem múltiplas comparações. A calibração usa apenas 20 sessões por dobra; "
        "com poucos níveis brutos (por exemplo, regime Long/Short) o Platt pode ficar extremo e piorar ECE/Brier, o que "
        "é reportado sem promoção. O HMM é opcional e isolado da execução diária; se instável, apenas a referência permanece."
    )
    lines.append(
        "- **Sem dados de dealers:** o exercício valida utilidade condicional dos cenários, nunca acurácia de "
        "inventário real ou intenção de participantes."
    )
    lines.append("")
    lines.append("## 5. Reprodução")
    lines.append("")
    lines.append("```bash")
    lines.append("python3 -m unittest discover -s tests -p 'test_exposure_backtest.py' -v")
    lines.append("python3 scripts/bova11_exposure_backtest.py --report docs/validacao_exposicoes_4d.md")
    lines.append("git diff --check")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def render_report(results: Dict[str, Any], include_preregistration: bool = True) -> str:
    body = _render_results_body(results)
    if not include_preregistration:
        return body
    return render_preregistration() + "\n\n" + body


def write_report(path: str, results: Dict[str, Any]) -> None:
    body = RESULT_MARKER + "\n\n" + _render_results_body(results)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as stream:
            existing = stream.read()
    else:
        existing = render_preregistration() + "\n\n" + RESULT_MARKER + "\n"
    if RESULT_MARKER in existing:
        prefix = existing.split(RESULT_MARKER, 1)[0]
        content = prefix + body
    else:
        content = render_preregistration() + "\n\n" + body
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(content.rstrip() + "\n")


def audit_dashboard_surface(data_dir=DATA_DIR, prices_path=PRICES_DEFAULT, cutoff=None):
    """Verificação adicional da IV usada pelo 4D. Não altera o protocolo original."""
    from bova11_iv_surface import build_iv_surface as dashboard_surface

    files = discover_sessions(data_dir, cutoff=cutoff or WALK_FORWARD["cutoff"])
    prices = load_price_history(prices_path)
    previous = None
    reference = recovered = sessions = 0
    errors = []
    for day in sorted(files.keys() & prices.keys()):
        spot = prices[day]
        original = load_session(day, files[day], data_dir=data_dir, spot=spot)
        masked, hidden = apply_mask(original, "pattern_17_12")
        targets = {}
        for expiry, row, side, key in _iter_legs(original["expiries"]):
            iv = observed_iv_decimal(row, side)
            if key in hidden and iv is not None:
                targets[(expiry["exp_date"], row["strike"], side, row[side + "_ticker"])] = iv
        context = dict(session_date=day, spot=spot, rate=DEFAULT_RATE, allow_approximate=True)
        if targets:
            sessions += 1
            reference += len(targets)
            estimate = dashboard_surface(masked, previous_records=previous,
                                         previous_spot=previous["spot"] if previous else None,
                                         **context)
            for leg in estimate["records"]:
                key = (leg["exp_date"], leg["strike"], leg["side"], leg["ticker"])
                if key not in targets or leg["iv"] is None:
                    continue
                if leg["iv_observed"]:
                    raise ValueError(f"IV oculta reapareceu como observada em {day}: {key}")
                recovered += 1
                errors.append(abs(leg["iv"] - targets[key]) * 100)
        # A aba reconstrói D-1 sem carregar estimativas recursivas.
        previous = dashboard_surface(original, **context)
    return dict(sessions=sessions, reference=reference, recovered=recovered,
                coverage=recovered / reference if reference else None, mae_pp=_mean(errors))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backtest cronológico das exposições do Diagnóstico 4D"
    )
    parser.add_argument("--data-dir", default=DATA_DIR, help="diretório dos CSVs B3")
    parser.add_argument("--prices", default=PRICES_DEFAULT, help="CSV de fechamentos do ETF")
    parser.add_argument("--cutoff", default=WALK_FORWARD["cutoff"], help="data ISO de corte")
    parser.add_argument("--seed", type=int, default=SEED, help="semente determinística")
    parser.add_argument("--max-sessions", type=int, default=None, help="limita sessões da reconstrução")
    parser.add_argument("--report", default=None, help="arquivo markdown de saída")
    parser.add_argument("--json", default=None, help="salva resultados completos em JSON")
    parser.add_argument("--skip-walkforward", action="store_true", help="só reconstrução")
    parser.add_argument("--audit-dashboard", action="store_true",
                        help="audita somente a superfície de IV do 4D com a máscara de 17/12")
    args = parser.parse_args(argv)
    if args.audit_dashboard:
        print(json.dumps(audit_dashboard_surface(args.data_dir, args.prices, args.cutoff)))
        return 0

    if args.skip_walkforward:
        results = {
            "version": BACKTEST_VERSION,
            "seed": args.seed,
            "cutoff": args.cutoff,
            "reconstruction": run_reconstruction_backtest(
                data_dir=args.data_dir,
                prices_path=args.prices,
                cutoff=args.cutoff,
                seed=args.seed,
                max_sessions=args.max_sessions,
            ),
            "walkforward": {},
        }
    else:
        results = run_backtest(
            data_dir=args.data_dir,
            prices_path=args.prices,
            cutoff=args.cutoff,
            seed=args.seed,
            max_sessions=args.max_sessions,
        )
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)) or ".", exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as stream:
            json.dump(results, stream, ensure_ascii=False, indent=2, default=str)
    if args.report:
        write_report(args.report, results)
    print(f"Backtest {results['version']} concluído (corte {results['cutoff']}).")
    if args.report:
        print(f"Relatório: {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
