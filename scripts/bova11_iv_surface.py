#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Superfície de IV e reconstrução de gregas (tarefa 03).

Funções públicas principais
---------------------------
``calculate_greeks`` / ``bs_greeks`` / ``binomial_greeks``
    Gregas por contrato. Europeias usam Black-Scholes/Merton (reaproveitando
    ``bova11_shared`` e ``give _bs_vega`` equivalente); americanas usam árvore
    binomial CRR com exercício antecipado. Estilo desconhecido só calcula em
    cenário explicitamente aproximado.

``implied_volatility`` / ``invert_iv``
    Inversão de preço por bisseção com limites de arbitragem. Retorna IV
    decimal; rejeita oferta cruzada, preço fora dos limites e prazo zero.

``build_iv_surface``
    Resolve a IV e as gregas por lado com a hierarquia:
    CSV válido > XLSX da sessão > inversão do preço (bissecção com spread
    aceitável) > interpolação local no mesmo lado/vencimento (limite R$ 5) >
    variância total entre vencimentos no mesmo log(K/F) > superfície anterior
    ajustada pela variação ATM comparável. Cada contrato registra método,
    origem (observado/recalculado/imputado) e idade. Sem âncora confiável, a IV
    fica ausente; nunca há extrapolação silenciosa.

``stress_estimated_iv`` / ``apply_iv_stress``
    Estressa somente campos estimados (IV imputada) com choque relativo
    (±20%) ou em pontos percentuais, distinguindo os dois tipos.

``observed_iv_records``
    Filtra apenas IV observada para IV Rank (imputada nunca entra).

Unidades
--------
IV é decimal (0.20 = 20%). ``delta``, ``gamma``, ``vega``, ``vanna`` e
``charm`` seguem ``bova11_shared``: vega em R$ por 1,00 de volatilidade
decimal, vanna em delta por 1,00 de volatilidade decimal, theta diário,
charm de calendário (CEX diário = charm / 365). Para 1 p.p. de IV,
multiplicar vega/vanna por 0,01.
"""

from __future__ import annotations

import datetime as dt
import math

from bova11_expiry_family import finite_number
from bova11_shared import (
    bs_charm_delta,
    bs_delta,
    bs_gamma,
    bs_price,
    bs_theta_per_day,
    bs_vanna,
    bs_vega,
    expiry_label_to_iso_nearest,
    resolve_time_context,
)
from bova11_tex_dex_vex import _bs_vega as _tex_bs_vega

IV_SURFACE_VERSION = "iv_surface_v2"
DEFAULT_MAX_REL_SPREAD = 0.50
DEFAULT_MAX_STRIKE_DISTANCE = 5.0
IV_MIN = 1e-4
IV_MAX = 5.0
IV_ITERATIONS = 120
IV_TOLERANCE = 1e-8

OBSERVED = "observed"
RECALCULATED = "recalculated"
IMPUTED = "imputed"

METHOD_CSV = "csv_observed"
METHOD_XLSX = "xlsx_session"
METHOD_INVERSION = "bisection_inversion"
METHOD_LOCAL = "local_interpolation"
METHOD_VARIANCE = "term_total_variance"
METHOD_PREVIOUS = "previous_surface_adjusted"

IV_METHODS = (
    METHOD_CSV, METHOD_XLSX, METHOD_INVERSION,
    METHOD_LOCAL, METHOD_VARIANCE, METHOD_PREVIOUS,
)


def _iv_decimal(value, *, percent=False):
    number = finite_number(value)
    if number is None or number <= 0:
        return None
    return number / 100.0 if percent else number


def _valid_greek(name, value):
    number = finite_number(value)
    if number is None:
        return None
    if name in ("gamma", "vega") and number < 0:
        return None
    return number


# ---------------------------------------------------------------------------
# Precificação e gregas
# ---------------------------------------------------------------------------

def bsm_price(spot, strike, sigma, t, option_type, r=0.0, q=0.0):
    """Preço europeu Black-Scholes/Merton (reusa ``bova11_shared.bs_price``)."""
    return bs_price(spot, strike, sigma, t, option_type, r, q)


def bs_greeks(spot, strike, sigma, t, option_type, r=0.0, q=0.0):
    """Gregas europeias por contrato com as mesmas convenções de ``bova11_shared``.

    Preserva gregas iguais a zero (retorna o valor observado) e devolve None
    para prazo/volatilidade inválidos.
    """
    spot_v = finite_number(spot)
    strike_v = finite_number(strike)
    sigma_v = finite_number(sigma)
    t_v = finite_number(t)
    opt = str(option_type or "").lower()
    if (spot_v is None or strike_v is None or sigma_v is None or t_v is None
            or spot_v <= 0 or strike_v <= 0 or sigma_v <= 0 or t_v <= 0
            or opt not in ("call", "put")):
        return None
    price = bs_price(spot_v, strike_v, sigma_v, t_v, opt, r, q)
    delta = bs_delta(spot_v, strike_v, sigma_v, t_v, opt, r, q)
    gamma = bs_gamma(spot_v, strike_v, sigma_v, t_v, r, q)
    theta = bs_theta_per_day(spot_v, strike_v, sigma_v, t_v, opt, r, q, 365.0)
    vega = _tex_bs_vega(spot_v, strike_v, sigma_v, t_v, r, q)
    if vega is None:
        vega = bs_vega(spot_v, strike_v, sigma_v, t_v, r, q)
    vanna = bs_vanna(spot_v, strike_v, sigma_v, t_v, r, q)
    charm = bs_charm_delta(spot_v, strike_v, sigma_v, t_v, r, q, option_type=opt)
    return {
        "price": price,
        "delta": delta,
        "gamma": gamma,
        "theta": theta,
        "theta_per_day": theta,
        "vega": vega,
        "vega_per_unit": vega,
        "vega_per_pp": vega * 0.01 if vega is not None else None,
        "vanna": vanna,
        "vanna_per_unit": vanna,
        "vanna_per_pp": vanna * 0.01 if vanna is not None else None,
        "charm": charm,
        "charm_annual": charm,
        "charm_daily": charm / 365.0 if charm is not None else None,
        "exercise_style": "european",
        "method": "bsm_european",
    }


def _intrinsic(spot, strike, option_type):
    opt = str(option_type or "").lower()
    if opt == "call":
        return max(spot - strike, 0.0)
    return max(strike - spot, 0.0)


def binomial_price(spot, strike, sigma, t, option_type, r=0.0, q=0.0,
                   steps=200, american=True):
    tree = _crr_tree(spot, strike, sigma, t, option_type, r, q, steps, american)
    return tree[0] if tree is not None else None


def _crr_tree(spot, strike, sigma, t, option_type, r, q, steps, american):
    """Preço CRR binomial com exercício antecipado opcional (default americana)."""
    spot_v = finite_number(spot)
    strike_v = finite_number(strike)
    sigma_v = finite_number(sigma)
    t_v = finite_number(t)
    opt = str(option_type or "").lower()
    steps = int(steps or 200)
    if (spot_v is None or strike_v is None or opt not in ("call", "put")
            or spot_v <= 0 or strike_v <= 0 or steps < 1):
        return None
    if t_v is None or t_v < 0:
        return None
    if t_v == 0:
        return _intrinsic(spot_v, strike_v, opt), None, None
    if sigma_v is None or sigma_v <= 0:
        return None
    dt_step = t_v / steps
    growth = math.exp((float(r) - float(q)) * dt_step)
    up = math.exp(sigma_v * math.sqrt(dt_step))
    down = 1.0 / up
    disc = math.exp(-float(r) * dt_step)
    denom = up - down
    if denom <= 0:
        return None
    prob = (growth - down) / denom
    if not (0.0 <= prob <= 1.0):
        return None
    # Valores terminais dos nós j = 0..steps (j subidas).
    values = []
    for j in range(steps + 1):
        price_underlying = spot_v * (up ** j) * (down ** (steps - j))
        payoff = max(price_underlying - strike_v, 0.0) if opt == "call" else max(strike_v - price_underlying, 0.0)
        values.append(payoff)
    delta = gamma = None
    for step in range(steps - 1, -1, -1):
        # O preço CRR é linear entre nós. Usar as inclinações da própria árvore
        # evita derivar uma quebra de inclinação com um choque infinitesimal.
        if step == 1:
            upper = (values[2] - values[1]) / (spot_v * (up ** 2 - 1))
            lower = (values[1] - values[0]) / (spot_v * (1 - down ** 2))
            gamma = 2 * (upper - lower) / (spot_v * (up ** 2 - down ** 2))
        elif step == 0:
            delta = (values[1] - values[0]) / (spot_v * denom)
        next_values = []
        for j in range(step + 1):
            continuation = disc * (prob * values[j + 1] + (1.0 - prob) * values[j])
            if american:
                underlying = spot_v * (up ** j) * (down ** (step - j))
                exercise = max(underlying - strike_v, 0.0) if opt == "call" else max(strike_v - underlying, 0.0)
                next_values.append(max(continuation, exercise))
            else:
                next_values.append(continuation)
        values = next_values
    return values[0], delta, gamma


def binomial_greeks(spot, strike, sigma, t, option_type, r=0.0, q=0.0,
                    steps=200, american=True):
    """Delta e Gamma pelos nós CRR. Demais sensibilidades por choque central."""
    def tree(vol, tenor):
        return _crr_tree(spot, strike, vol, tenor, option_type, r, q, steps, american)

    result = tree(sigma, t)
    if result is None or result[2] is None:
        return None
    base, delta, gamma = result
    vol, tenor = float(sigma), float(t)
    h_sigma = min(vol / 2, max(vol * 1e-4, 1e-5))
    h_t = min(tenor / 2, max(tenor * 1e-3, 1 / 3650))
    up, down = tree(vol + h_sigma, tenor), tree(vol - h_sigma, tenor)
    vega = vanna = None
    if up and down:
        vega = (up[0] - down[0]) / (2 * h_sigma)
        vanna = (up[1] - down[1]) / (2 * h_sigma)
    longer, shorter = tree(vol, tenor + h_t), tree(vol, tenor - h_t)
    theta = charm = None
    if longer and shorter:
        theta = (shorter[0] - longer[0]) / (2 * h_t * 365)
        charm = (shorter[1] - longer[1]) / (2 * h_t)
    return {
        "price": base,
        "delta": delta,
        "gamma": gamma,
        "theta": theta,
        "theta_per_day": theta,
        "vega": vega,
        "vega_per_unit": vega,
        "vega_per_pp": vega * 0.01 if vega is not None else None,
        "vanna": vanna,
        "vanna_per_unit": vanna,
        "vanna_per_pp": vanna * 0.01 if vanna is not None else None,
        "charm": charm,
        "charm_annual": charm,
        "charm_daily": charm / 365.0 if charm is not None else None,
        "exercise_style": "american" if american else "european",
        "method": "binomial_crr_american" if american else "binomial_crr_european",
        "steps": steps,
    }


def calculate_greeks(spot, strike, sigma, t, option_type, r=0.0, q=0.0,
                     exercise_style="european", steps=200, allow_approximate=False):
    """Calcula gregas conforme o estilo de exercício da série.

    ``unknown`` só devolve valores com ``allow_approximate=True`` e marca o
    cenário como aproximado (BSM europeu).
    """
    style = str(exercise_style or "unknown").strip().lower()
    if style in ("european", "europeia", "europeu"):
        return bs_greeks(spot, strike, sigma, t, option_type, r, q)
    if style in ("american", "americana", "americano"):
        return binomial_greeks(spot, strike, sigma, t, option_type, r, q,
                               steps=steps, american=True)
    if style in ("unknown", "", "desconhecido", "none"):
        if not allow_approximate:
            return None
        result = bs_greeks(spot, strike, sigma, t, option_type, r, q)
        if result is None:
            return None
        result = dict(result)
        result.update({
            "exercise_style": "unknown",
            "method": "bsm_european_approximate_unknown_style",
            "approximate": True,
            "caveat": "Estilo de exercício desconhecido: cenário explicitamente aproximado.",
        })
        return result
    return None


# Aliases documentados
compute_greeks = calculate_greeks
american_greeks = lambda *args, **kwargs: calculate_greeks(
    *args, **{**kwargs, "exercise_style": "american"}
)
european_greeks = lambda *args, **kwargs: calculate_greeks(
    *args, **{**kwargs, "exercise_style": "european"}
)


# ---------------------------------------------------------------------------
# Ofertas, limites e inversão de IV
# ---------------------------------------------------------------------------

def quote_metrics(bid, ask, max_rel_spread=DEFAULT_MAX_REL_SPREAD):
    """Classifica oferta: cruzada, unilateral, aceitável e spread relativo."""
    bid_v = finite_number(bid)
    ask_v = finite_number(ask)
    if bid_v is None or ask_v is None or bid_v < 0 or ask_v < 0:
        return {
            "valid": False, "two_sided": False, "crossed": False,
            "acceptable": False, "mid": None, "spread_rel": None,
            "reason": "cotacao_ausente",
        }
    if bid_v > 0 and ask_v > 0 and bid_v > ask_v:
        return {
            "valid": False, "two_sided": True, "crossed": True,
            "acceptable": False, "mid": None, "spread_rel": None,
            "reason": "oferta_cruzada",
        }
    if bid_v <= 0 or ask_v <= 0 or ask_v < bid_v:
        return {
            "valid": False, "two_sided": False, "crossed": False,
            "acceptable": False, "mid": None, "spread_rel": None,
            "reason": "cotacao_unilateral",
        }
    mid = (bid_v + ask_v) / 2.0
    if mid <= 0:
        return {
            "valid": False, "two_sided": False, "crossed": False,
            "acceptable": False, "mid": None, "spread_rel": None,
            "reason": "cotacao_invalida",
        }
    spread_rel = (ask_v - bid_v) / mid
    acceptable = spread_rel <= float(max_rel_spread)
    return {
        "valid": True, "two_sided": True, "crossed": False,
        "acceptable": acceptable, "mid": mid, "spread_rel": spread_rel,
        "reason": None if acceptable else "spread_acima_do_limite",
    }


def arbitrage_bounds(spot, strike, t, option_type, r=0.0, q=0.0,
                     exercise_style="european"):
    """Limites inferior e superior de preço (europeu ou americano simples)."""
    spot_v = finite_number(spot)
    strike_v = finite_number(strike)
    t_v = finite_number(t)
    opt = str(option_type or "").lower()
    if spot_v is None or strike_v is None or t_v is None or opt not in ("call", "put"):
        return None
    if t_v <= 0:
        intrinsic = _intrinsic(spot_v, strike_v, opt)
        return intrinsic, intrinsic
    style = str(exercise_style or "european").lower()
    disc_s = spot_v * math.exp(-float(q) * t_v)
    disc_k = strike_v * math.exp(-float(r) * t_v)
    if style in ("american", "americana", "americano"):
        if opt == "call":
            return max(spot_v - strike_v, 0.0), spot_v
        return max(strike_v - spot_v, 0.0), strike_v
    if opt == "call":
        return max(disc_s - disc_k, 0.0), disc_s
    return max(disc_k - disc_s, 0.0), disc_k


def invert_iv(price, spot, strike, t, option_type, r=0.0, q=0.0,
              exercise_style="european", steps=200,
              iv_min=IV_MIN, iv_max=IV_MAX, tol=IV_TOLERANCE,
              max_iter=IV_ITERATIONS):
    """Recupera IV decimal de um preço por bissecção com limites de arbitragem."""
    def failure(reason, **extra):
        return {
            "iv": None, "converged": False, "method": METHOD_INVERSION,
            "reason": reason, "iterations": 0,
            "bounds": None, "price": finite_number(price),
            **extra,
        }
    price_v = finite_number(price)
    spot_v = finite_number(spot)
    strike_v = finite_number(strike)
    t_v = finite_number(t)
    opt = str(option_type or "").strip().lower()
    if opt not in ("call", "put") or spot_v is None or strike_v is None or t_v is None:
        return failure("entrada_invalida")
    if spot_v <= 0 or strike_v <= 0:
        return failure("spot_ou_strike_invalido")
    if t_v <= 0:
        return failure("prazo_zero")
    if price_v is None:
        return failure("preco_ausente")
    style = str(exercise_style or "unknown").strip().lower()
    if style in ("american", "americana", "americano"):
        price_fn = lambda sigma: binomial_price(
            spot_v, strike_v, sigma, t_v, opt, r, q, steps=steps, american=True
        )
        bound_style = "american"
    else:
        price_fn = lambda sigma: bs_price(spot_v, strike_v, sigma, t_v, opt, r, q)
        bound_style = "european"
    bounds = arbitrage_bounds(spot_v, strike_v, t_v, opt, r, q, bound_style)
    lower, upper = bounds
    eps = max(1e-10, abs(price_v) * 1e-12)
    if price_v <= lower + eps:
        return failure("preco_no_limite_inferior_arbitragem", bounds=bounds)
    if price_v >= upper - eps:
        return failure("preco_no_limite_superior_arbitragem", bounds=bounds)
    if style in ("american", "americana", "americano"):
        intrinsic = _intrinsic(spot_v, strike_v, opt)
        if price_v < intrinsic - eps:
            return failure("preco_abaixo_do_intrinseco", bounds=bounds)
    low_sigma, high_sigma = float(iv_min), float(iv_max)
    low_price = price_fn(low_sigma)
    high_price = price_fn(high_sigma)
    if low_price is None or high_price is None:
        return failure("falha_ao_precificar", bounds=bounds)

    def objective(sigma):
        value = price_fn(sigma)
        return None if value is None else value - price_v

    f_low = objective(low_sigma)
    f_high = objective(high_sigma)
    if f_low is None or f_high is None:
        return failure("falha_ao_precificar", bounds=bounds)
    if f_low > 0 or f_high < 0:
        if abs(f_low) <= max(1e-8, price_v * 1e-10):
            return {
                "iv": low_sigma, "converged": True, "method": METHOD_INVERSION,
                "reason": None, "iterations": 0, "bounds": bounds,
                "price": price_v,
            }
        if abs(f_high) <= max(1e-8, price_v * 1e-10):
            return {
                "iv": high_sigma, "converged": True, "method": METHOD_INVERSION,
                "reason": None, "iterations": 0, "bounds": bounds,
                "price": price_v,
            }
        return failure("preco_fora_dos_limites_de_volatilidade", bounds=bounds)
    iterations = 0
    mid_sigma = (low_sigma + high_sigma) / 2.0
    for iterations in range(1, int(max_iter) + 1):
        mid_sigma = (low_sigma + high_sigma) / 2.0
        f_mid = objective(mid_sigma)
        if f_mid is None:
            return failure("falha_ao_precificar", bounds=bounds)
        if abs(f_mid) <= max(1e-10, price_v * 1e-12) or (high_sigma - low_sigma) <= tol:
            return {
                "iv": mid_sigma, "converged": True, "method": METHOD_INVERSION,
                "reason": None, "iterations": iterations, "bounds": bounds,
                "price": price_v,
            }
        if f_mid < 0:
            low_sigma, f_low = mid_sigma, f_mid
        else:
            high_sigma, f_high = mid_sigma, f_mid
    return {
        "iv": mid_sigma,
        "converged": abs(f_mid) <= max(1e-6, price_v * 1e-8),
        "method": METHOD_INVERSION,
        "reason": None if abs(f_mid) <= max(1e-6, price_v * 1e-8) else "nao_convergiu",
        "iterations": iterations,
        "bounds": bounds,
        "price": price_v,
    }


def implied_volatility(price, spot, strike, t, option_type, r=0.0, q=0.0,
                       exercise_style="european", steps=200, tol=IV_TOLERANCE,
                       max_iter=IV_ITERATIONS):
    """Atalho que devolve a IV decimal (ou None) por bissecção."""
    result = invert_iv(
        price, spot, strike, t, option_type, r=r, q=q,
        exercise_style=exercise_style, steps=steps, tol=tol, max_iter=max_iter,
    )
    return result["iv"] if result.get("converged") else None


# Aliases documentados
invert_iv_from_price = invert_iv
recover_iv_from_price = invert_iv
implied_vol = implied_volatility


# ---------------------------------------------------------------------------
# Normalização de entrada da superfície
# ---------------------------------------------------------------------------

def _group_input_records(records, default_expiry=None, default_exp_date=None):
    """Aceita ingest_session, mapa label->linhas, lista de vencimentos ou linhas."""
    if isinstance(records, dict) and "expiries" in records:
        return [
            {
                "label": e.get("label"),
                "exp_date": e.get("exp_date"),
                "T": e.get("T"),
                "days_to_expiry": e.get("days_to_expiry"),
                "records": e.get("records") or [],
            }
            for e in records.get("expiries") or []
        ], records.get("session")
    if isinstance(records, dict):
        groups = []
        for label, value in records.items():
            if isinstance(value, dict) and "records" in value:
                groups.append(dict(value, label=value.get("label") or label))
            else:
                groups.append({"label": label, "records": list(value or [])})
        return groups, None
    if isinstance(records, list):
        if any(isinstance(item, dict) and "records" in item for item in records):
            return [
                {
                    "label": item.get("label") or item.get("expiry"),
                    "exp_date": item.get("exp_date") or item.get("expiry_date"),
                    "T": item.get("T"),
                    "days_to_expiry": item.get("days_to_expiry"),
                    "records": item.get("records") or [],
                }
                for item in records
            ], None
        return [{
            "label": default_expiry, "exp_date": default_exp_date,
            "T": None, "days_to_expiry": None, "records": list(records),
        }], None
    return [], None


def _prefixed_get(row, prefix, side, field):
    alt = "c" if side == "call" else "p"
    keys = []
    if prefix:
        keys.append(f"{prefix}_{field}")
    keys.extend((f"{side}_{field}", f"{alt}_{field}", field))
    for key in keys:
        if key in row:
            return row.get(key)
    return None


def _normalize_input_contracts(records, *, session_date=None, spot=None,
                               default_expiry=None, default_exp_date=None):
    groups, session_from_records = _group_input_records(
        records, default_expiry=default_expiry, default_exp_date=default_exp_date
    )
    session_iso = (
        session_date.isoformat() if hasattr(session_date, "isoformat")
        else (session_date or session_from_records)
    )
    if session_iso and not isinstance(session_iso, str):
        session_iso = str(session_iso)
    contracts = []
    group_meta = []
    for group in groups:
        label = group.get("label") or default_expiry
        exp_date = group.get("exp_date") or default_exp_date
        if not exp_date and label and session_iso:
            exp_date = expiry_label_to_iso_nearest(label, session_iso)
        time_ctx = resolve_time_context(session_iso, exp_date) if session_iso and exp_date else None
        group_t = finite_number(group.get("T"))
        if group_t is None and group.get("days_to_expiry") is not None:
            group_t = finite_number(group.get("days_to_expiry"))
            if group_t is not None:
                group_t /= 365.0
        if group_t is None and time_ctx:
            group_t = time_ctx["T"]
        group_meta.append({
            "label": label, "exp_date": exp_date, "T": group_t,
            "time": time_ctx, "rows": group.get("records") or [],
        })
        for row in group.get("records") or []:
            if not isinstance(row, dict):
                continue
            has_call = any(k.startswith(("call_", "c_")) for k in row)
            has_put = any(k.startswith(("put_", "p_")) for k in row)
            flat_side = row.get("side") or row.get("option_type")
            if flat_side and not (has_call or has_put):
                sides = [(str(flat_side).lower(), None)]
            elif has_call or has_put:
                sides = [("call", "call"), ("put", "put")]
            else:
                continue
            for side, prefix in sides:
                strike = finite_number(_prefixed_get(row, prefix, side, "strike"))
                if strike is None or strike <= 0:
                    continue
                if prefix == "call" and not any(k.startswith(("call_", "c_")) for k in row):
                    continue
                if prefix == "put" and not any(k.startswith(("put_", "p_")) for k in row):
                    continue
                ticker = _prefixed_get(row, prefix, side, "ticker")
                if ticker is None and prefix:
                    ticker = row.get(f"{prefix}_ticker")
                if ticker is None:
                    ticker = row.get("ticker")
                ticker = str(ticker).strip().upper() if ticker else None
                oi = finite_number(_prefixed_get(row, prefix, side, "oi"))
                if oi is not None and oi < 0:
                    oi = None
                bid = finite_number(_prefixed_get(row, prefix, side, "bid"))
                ask = finite_number(_prefixed_get(row, prefix, side, "ask"))
                last = finite_number(_prefixed_get(row, prefix, side, "last"))
                if bid is not None and bid < 0:
                    bid = None
                if ask is not None and ask < 0:
                    ask = None
                raw_iv = _iv_decimal(_prefixed_get(row, prefix, side, "iv"), percent=bool(prefix))
                raw_source = None
                for key in (
                    f"{prefix}_{side}_iv_source" if prefix else None,
                    f"{side}_iv_source", "iv_source",
                ):
                    if key and row.get(key):
                        raw_source = row.get(key)
                        break
                if raw_source is None and row.get(f"{side}_price_origin"):
                    raw_source = row.get(f"{side}_price_origin")
                xlsx_quote = row.get(f"{side}_xlsx_quote") or row.get("xlsx_quote")
                if xlsx_quote is None and prefix:
                    xlsx_quote = row.get(f"{prefix}_xlsx_quote")
                raw_greeks = {}
                for name in ("delta", "gamma", "theta", "vega", "vanna", "charm",
                             "charm_daily", "charm_annual"):
                    raw_greeks[name] = finite_number(_prefixed_get(row, prefix, side, name))
                row_t = finite_number(row.get("T"))
                if row_t is None and row.get("t") is not None:
                    row_t = finite_number(row.get("t"))
                if row_t is None and row.get("days_to_expiry") is not None:
                    days = finite_number(row.get("days_to_expiry"))
                    row_t = days / 365.0 if days is not None else None
                t_years = row_t if row_t is not None else group_t
                row_exp_date = row.get("exp_date") or row.get("expiry_date") or exp_date
                row_label = row.get("expiry") or label
                if row_exp_date is None and row_label and session_iso:
                    row_exp_date = expiry_label_to_iso_nearest(row_label, session_iso)
                if row_label is None and row_exp_date:
                    row_label = row_exp_date
                row_time_ctx = resolve_time_context(session_iso, row_exp_date) if session_iso and row_exp_date else time_ctx
                if t_years is None and row_time_ctx:
                    t_years = row_time_ctx["T"]
                iv_age = finite_number(row.get("iv_age_days"))
                if iv_age is None:
                    iv_age = finite_number(row.get(f"{side}_price_age_days"))
                style = row.get("exercise_style")
                contracts.append({
                    "date": session_iso,
                    "expiry": row_label,
                    "exp_date": row_exp_date,
                    "T": t_years,
                    "time": row_time_ctx,
                    "ticker": ticker,
                    "side": side,
                    "strike": strike,
                    "oi": oi,
                    "bid": bid,
                    "ask": ask,
                    "last": last,
                    "raw_iv": raw_iv,
                    "raw_iv_source": raw_source,
                    "xlsx_quote": xlsx_quote,
                    "raw_greeks": raw_greeks,
                    "input_age_days": iv_age,
                    "exercise_style": style,
                    "input_row": row,
                    "iv": None,
                    "iv_method": None,
                    "iv_origin": None,
                    "iv_age_days": None,
                    "iv_reason": None,
                    "iv_caveats": [],
                })
    return contracts, group_meta


# ---------------------------------------------------------------------------
# Hierarquia de IV
# ---------------------------------------------------------------------------

def _xlsx_iv_info(quote, session_iso, side):
    if quote is None:
        return None, "ausencia_xlsx"
    if isinstance(quote, dict):
        trade_date = quote.get("trade_date")
        iv_raw = quote.get("iv")
        quote_side = quote.get("side")
    else:
        trade_date = getattr(quote, "trade_date", None)
        iv_raw = getattr(quote, "iv", None)
        quote_side = getattr(quote, "side", None)
    if quote_side and str(quote_side).lower() != side:
        return None, "xlsx_lado_incompativel"
    if not session_iso or not trade_date:
        return None, "xlsx_data_ausente"
    if session_iso and trade_date:
        trade_iso = str(trade_date)[:10]
        if trade_iso != session_iso:
            return None, "cotacao_xlsx_antiga"
    iv_value = _iv_decimal(iv_raw, percent=True)
    if iv_value is None:
        return None, "iv_xlsx_ausente"
    age = 0
    if session_iso and trade_date:
        try:
            age = max(0, (dt.date.fromisoformat(session_iso) - dt.date.fromisoformat(str(trade_date)[:10])).days)
        except ValueError:
            age = 0
    return {"iv": iv_value, "age_days": age, "trade_date": trade_date}, None


def _stage_a_contract(contract, spot, rate, q, max_rel_spread, exercise_style,
                      allow_approximate, steps):
    """Níveis 1-3: CSV válido, XLSX da sessão, inversão do preço por bissecção."""
    quote = quote_metrics(contract.get("bid"), contract.get("ask"), max_rel_spread)
    contract["quote"] = quote
    caveats = []
    if quote.get("crossed"):
        caveats.append("oferta_cruzada")
    elif not quote.get("two_sided"):
        caveats.append("cotacao_unilateral_ou_ausente")
    elif not quote.get("acceptable"):
        caveats.append("spread_acima_do_limite")
    t = finite_number(contract.get("T"))
    if t is not None and t <= 0:
        contract["iv_reason"] = "prazo_zero"
        contract["iv_caveats"] = sorted(set(caveats + ["prazo_zero"]))
        return
    style = str(contract.get("exercise_style") or exercise_style or "unknown").strip().lower()
    if style in ("unknown", "", "desconhecido", "none") and not allow_approximate:
        # A inversão ainda pode ser marcada como aproximada; o cenário fica
        # explícito nos caveats e o recálculo de gregas depende de aprovação.
        pass
    raw_iv = contract.get("raw_iv")
    raw_source = str(contract.get("raw_iv_source") or "").strip().upper()
    input_row = contract.get("input_row") or {}
    input_origin = str(input_row.get("iv_origin") or input_row.get("origin") or "").lower()
    # 1) CSV válido (ou IV já marcada XLSX no registro de entrada)
    if raw_iv is not None and input_origin not in (IMPUTED, "interpolated", "estimated"):
        if not quote.get("crossed"):
            if raw_source == "XLSX":
                info, reason = _xlsx_iv_info(
                    contract.get("xlsx_quote"),
                    contract.get("date"),
                    contract.get("side"),
                )
                if info is not None:
                    contract.update({
                        "iv": info["iv"], "iv_method": METHOD_XLSX,
                        "iv_origin": OBSERVED, "iv_age_days": info["age_days"],
                        "iv_reason": None, "iv_source": "XLSX",
                    })
                    contract["iv_caveats"] = sorted(set(caveats))
                    return
                # Se a origem XLSX era só marcador e a data não confirma,
                # tenta o XLSX da sessão abaixo sem aceitar cotação antiga.
                caveats.append(reason or "xlsx_invalido")
            else:
                contract.update({
                    "iv": raw_iv, "iv_method": METHOD_CSV,
                    "iv_origin": OBSERVED, "iv_age_days": 0,
                    "iv_reason": None, "iv_source": raw_source or "B3_CSV",
                })
                contract["iv_caveats"] = sorted(set(caveats))
                return
        else:
            caveats.append("iv_csv_rejeitada_por_oferta_cruzada")
    # 2) XLSX da sessão
    xlsx_info, xlsx_reason = _xlsx_iv_info(
        contract.get("xlsx_quote"), contract.get("date"), contract.get("side")
    )
    if xlsx_info is not None:
        contract.update({
            "iv": xlsx_info["iv"], "iv_method": METHOD_XLSX,
            "iv_origin": OBSERVED, "iv_age_days": xlsx_info["age_days"],
            "iv_reason": None, "iv_source": "XLSX",
        })
        contract["iv_caveats"] = sorted(set(caveats))
        return
    if xlsx_reason and contract.get("xlsx_quote") is not None:
        caveats.append(xlsx_reason)
    # 3) Inversão do preço com spread aceitável
    spot_v = finite_number(spot)
    if quote.get("two_sided") and quote.get("acceptable") and not quote.get("crossed"):
        if not spot_v or spot_v <= 0:
            contract["iv_reason"] = "spot_ausente_para_inversao"
        else:
            style_for_inv = style if style in ("american", "americana", "americano") else "european"
            result = invert_iv(
                quote["mid"], spot_v, contract["strike"], t,
                contract["side"], r=rate, q=q,
                exercise_style=style_for_inv, steps=steps,
            )
            if result.get("iv") is not None and result.get("reason") is None:
                contract.update({
                    "iv": result["iv"], "iv_method": METHOD_INVERSION,
                    "iv_origin": RECALCULATED, "iv_age_days": 0,
                    "iv_reason": None, "iv_source": "price_inversion",
                    "iv_inversion": result,
                })
                if style in ("unknown", "", "desconhecido", "none"):
                    caveats.append("inversao_bsm_aproximada_estilo_desconhecido")
                contract["iv_caveats"] = sorted(set(caveats))
                return
            contract["iv_reason"] = result.get("reason") or "inversao_falhou"
            contract["iv_inversion"] = result
    else:
        if quote.get("crossed"):
            contract["iv_reason"] = "oferta_cruzada"
        elif not quote.get("two_sided"):
            contract["iv_reason"] = "cotacao_unilateral_ou_ausente"
        elif not quote.get("acceptable"):
            contract["iv_reason"] = "spread_acima_do_limite"
        else:
            contract["iv_reason"] = "preco_indisponivel_para_inversao"
    contract["iv_caveats"] = sorted(set(caveats + ([contract["iv_reason"]] if contract.get("iv_reason") else [])))


def _anchor_iv_map(contracts, include_methods):
    grouped = {}
    for c in contracts:
        if c.get("iv") is None or c.get("iv_method") not in include_methods:
            continue
        key = (c.get("expiry"), c.get("exp_date"), c.get("side"))
        grouped.setdefault(key, []).append((float(c["strike"]), c["iv"], c))
    for key in grouped:
        grouped[key].sort(key=lambda item: item[0])
    return grouped


def _interp_curve(points, x):
    """Interpola linearmente em x; exige bracketing (não extrapola)."""
    if not points:
        return None
    for strike, iv, _ in points:
        if abs(strike - x) <= 1e-9:
            return iv
    lower = [p for p in points if p[0] < x]
    upper = [p for p in points if p[0] > x]
    if not lower or not upper:
        return None
    a, b = lower[-1], upper[0]
    if b[0] == a[0]:
        return None
    return a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0])


def _stage_b_local(contracts, max_strike_distance):
    """Nível 4: interpolação local no mesmo lado/vencimento, limite R$ 5."""
    anchors_grouped = _anchor_iv_map(
        contracts, {METHOD_CSV, METHOD_XLSX, METHOD_INVERSION}
    )
    for c in contracts:
        if c.get("iv") is not None:
            continue
        if c.get("iv_reason") == "prazo_zero":
            continue
        key = (c.get("expiry"), c.get("exp_date"), c.get("side"))
        points = anchors_grouped.get(key, [])
        strike = float(c["strike"])
        lower = [p for p in points if p[0] < strike]
        upper = [p for p in points if p[0] > strike]
        if not lower or not upper:
            c["iv_reason"] = c.get("iv_reason") or "sem_vizinhos"
            c.setdefault("iv_caveats", []).append("sem_vizinhos_para_interpolacao")
            continue
        a, b = lower[-1], upper[0]
        if b[0] - a[0] > float(max_strike_distance) + 1e-12:
            c["iv_reason"] = c.get("iv_reason") or "vizinhos_acima_de_5_reais"
            c.setdefault("iv_caveats", []).append("vizinhos_acima_de_5_reais")
            continue
        iv_value = a[1] + (b[1] - a[1]) * (strike - a[0]) / (b[0] - a[0])
        c.update({
            "iv": iv_value,
            "iv_method": METHOD_LOCAL,
            "iv_origin": IMPUTED,
            "iv_age_days": 0,
            "iv_reason": None,
            "iv_interpolation": {
                "lower_strike": a[0], "upper_strike": b[0],
                "lower_iv": a[1], "upper_iv": b[1],
                "lower_ticker": a[2].get("ticker"),
                "upper_ticker": b[2].get("ticker"),
            },
        })


def _interp_at_moneyness(points, x):
    if not points:
        return None
    ordered = sorted(points, key=lambda item: item[0])
    for xval, iv in ordered:
        if abs(xval - x) <= 1e-10:
            return iv
    lower = [p for p in ordered if p[0] < x]
    upper = [p for p in ordered if p[0] > x]
    if not lower or not upper:
        return None
    a, b = lower[-1], upper[0]
    if b[0] <= a[0]:
        return None
    return a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0])


def _stage_c_variance(contracts, spot, rate, q):
    """Nível 5: variância total entre vencimentos no mesmo log(K/F)."""
    spot_v = finite_number(spot)
    if not spot_v or spot_v <= 0:
        return
    anchor_methods = {METHOD_CSV, METHOD_XLSX, METHOD_INVERSION, METHOD_LOCAL}
    expiries = {}
    for c in contracts:
        t = finite_number(c.get("T"))
        exp_key = (c.get("expiry"), c.get("exp_date"))
        slot = expiries.setdefault(exp_key, {"T": t, "points": {}})
        if t is not None:
            slot["T"] = t
        if c.get("iv") is not None and c.get("iv_method") in anchor_methods and t and t > 0:
            forward = spot_v * math.exp((rate - q) * t)
            if forward > 0:
                xval = math.log(float(c["strike"]) / forward)
                slot["points"].setdefault(c["side"], []).append((xval, c["iv"]))
    for c in contracts:
        if c.get("iv") is not None:
            continue
        if c.get("iv_reason") == "prazo_zero":
            continue
        t_target = finite_number(c.get("T"))
        if not t_target or t_target <= 0:
            c["iv_reason"] = c.get("iv_reason") or "prazo_zero"
            continue
        target_key = (c.get("expiry"), c.get("exp_date"))
        forward_target = spot_v * math.exp((rate - q) * t_target)
        if forward_target <= 0:
            continue
        x_target = math.log(float(c["strike"]) / forward_target)
        samples = []
        for exp_key, slot in expiries.items():
            if exp_key == target_key:
                continue
            t_other = slot.get("T")
            if not t_other or t_other <= 0:
                continue
            iv_other = _interp_at_moneyness(slot["points"].get(c["side"], []), x_target)
            if iv_other is None:
                continue
            samples.append((t_other, iv_other * iv_other * t_other, exp_key, iv_other))
        if len(samples) < 2:
            c["iv_reason"] = c.get("iv_reason") or "sem_dois_prazos_para_variancia"
            continue
        samples.sort(key=lambda item: item[0])
        lower = [s for s in samples if s[0] < t_target - 1e-12]
        upper = [s for s in samples if s[0] > t_target + 1e-12]
        if not lower or not upper:
            c["iv_reason"] = c.get("iv_reason") or "prazo_fora_da_faixa_sem_extrapolar"
            continue
        t_low, w_low, _, iv_low = lower[-1]
        t_high, w_high, _, iv_high = upper[0]
        if w_high <= w_low + 1e-15:
            c["iv_reason"] = "variancia_temporal_decrescente"
            c.setdefault("iv_caveats", []).append("variancia_temporal_decrescente")
            continue
        ratio = (t_target - t_low) / (t_high - t_low)
        w_target = w_low + (w_high - w_low) * ratio
        if w_target <= 0:
            c["iv_reason"] = "variancia_total_nao_positiva"
            continue
        iv_value = math.sqrt(w_target / t_target)
        c.update({
            "iv": iv_value,
            "iv_method": METHOD_VARIANCE,
            "iv_origin": IMPUTED,
            "iv_age_days": 0,
            "iv_reason": None,
            "iv_variance": {
                "t_low": t_low, "t_high": t_high,
                "w_low": w_low, "w_high": w_high,
                "iv_low_at_x": iv_low, "iv_high_at_x": iv_high,
                "x_target": x_target,
            },
        })


def _atm_iv_from_contracts(contracts, side, spot, expiry_key=None, require_anchor=True):
    spot_v = finite_number(spot)
    if not spot_v or spot_v <= 0:
        return None
    points = []
    for c in contracts:
        if c.get("side") != side or c.get("iv") is None:
            continue
        if require_anchor and c.get("iv_origin") == IMPUTED:
            continue
        if expiry_key is not None:
            if (c.get("expiry"), c.get("exp_date")) != expiry_key:
                continue
        points.append((float(c["strike"]), c["iv"]))
    if not points:
        return None
    points.sort()
    for strike, iv in points:
        if abs(strike - spot_v) <= 1e-9:
            return iv
    lower = [p for p in points if p[0] < spot_v]
    upper = [p for p in points if p[0] > spot_v]
    if not lower or not upper:
        return None
    a, b = lower[-1], upper[0]
    return a[1] + (b[1] - a[1]) * (spot_v - a[0]) / (b[0] - a[0])


def _previous_key(contract):
    return contract["exp_date"], contract["side"], contract["strike"]


def _atm_change_for(contract, current_contracts, previous_contracts, spot,
                    atm_change, previous_spot):
    target_exp = (contract.get("expiry"), contract.get("exp_date"))
    side = contract.get("side")
    if isinstance(atm_change, dict):
        for key in (
            (target_exp[0], side), (target_exp[1], side),
            target_exp[0], target_exp[1], (side, target_exp[0]), side, "default",
        ):
            if key in atm_change:
                value = finite_number(atm_change[key])
                if value is not None:
                    return value
        return None
    if atm_change is not None:
        value = finite_number(atm_change)
        if value is not None:
            return value
        return None
    current_atm = _atm_iv_from_contracts(current_contracts, side, spot, target_exp)
    previous_atm = _atm_iv_from_contracts(
        previous_contracts, side, previous_spot or spot, target_exp
    )
    if current_atm is not None and previous_atm is not None:
        return current_atm - previous_atm
    # Parear âncoras pelo mesmo vencimento antes de combinar variações.
    from statistics import median
    common = {(c["expiry"], c["exp_date"]) for c in current_contracts} & {
        (c["expiry"], c["exp_date"]) for c in previous_contracts
    }
    changes = []
    for key in common:
        current = _atm_iv_from_contracts(current_contracts, side, spot, key)
        prior = _atm_iv_from_contracts(previous_contracts, side, previous_spot or spot, key)
        if current is not None and prior is not None:
            changes.append(current - prior)
    return median(changes) if changes else None


def _stage_d_previous(contracts, previous_contracts, spot, atm_change,
                      previous_spot, previous_session_date=None,
                      current_session_date=None):
    """Nível 6: superfície anterior ajustada pela variação ATM comparável."""
    if not previous_contracts:
        return
    lookup = {_previous_key(row): row for row in previous_contracts
              if row.get("exp_date") and row.get("iv") is not None}
    for c in contracts:
        if c.get("iv") is not None:
            continue
        if c.get("iv_reason") == "prazo_zero":
            continue
        prev = lookup.get(_previous_key(c))
        if prev is not None:
            prev_day = prev.get("date") or previous_session_date
            current_day = c.get("date") or current_session_date
            if not prev_day or not current_day or str(prev_day) >= str(current_day):
                prev = None
        if prev is None:
            c.setdefault("iv_caveats", []).append("sem_d_minus_1_correspondente")
            c["iv_reason"] = c.get("iv_reason") or "sem_d_minus_1"
            continue
        change = _atm_change_for(
            c, contracts, previous_contracts, spot, atm_change, previous_spot
        )
        if change is None:
            c.setdefault("iv_caveats", []).append("sem_variacao_atm_comparavel")
            c["iv_reason"] = c.get("iv_reason") or "sem_variacao_atm_comparavel"
            continue
        iv_value = prev["iv"] + change
        if iv_value <= 0:
            c.setdefault("iv_caveats", []).append("iv_anterior_ajustada_nao_positiva")
            c["iv_reason"] = "iv_anterior_ajustada_nao_positiva"
            continue
        age_days = None
        current_date = current_session_date or c.get("date")
        prev_date = previous_session_date or prev.get("date")
        if current_date and prev_date:
            try:
                age_days = max(1, (dt.date.fromisoformat(str(current_date)) - dt.date.fromisoformat(str(prev_date))).days)
            except ValueError:
                age_days = None
        if age_days is None:
            age_days = 1
        c.update({
            "iv": iv_value,
            "iv_method": METHOD_PREVIOUS,
            "iv_origin": IMPUTED,
            "iv_age_days": age_days,
            "iv_reason": None,
            "iv_previous": {
                "previous_iv": prev["iv"],
                "previous_method": prev.get("iv_method"),
                "atm_change": change,
                "previous_date": prev_date,
            },
        })


# ---------------------------------------------------------------------------
# Resolução de gregas e montagem da superfície
# ---------------------------------------------------------------------------

def _resolve_contract_greeks(contract, spot, rate, q, exercise_style,
                             allow_approximate, steps):
    raw = dict(contract.get("raw_greeks") or {})
    greeks = {
        "delta": _valid_greek("delta", raw.get("delta")),
        "gamma": _valid_greek("gamma", raw.get("gamma")),
        "theta": _valid_greek("theta", raw.get("theta")),
        "vega": _valid_greek("vega", raw.get("vega")),
        "vanna": _valid_greek("vanna", raw.get("vanna")),
        "charm": _valid_greek("charm", raw.get("charm")),
    }
    charm_daily = _valid_greek("charm", raw.get("charm_daily"))
    sources = {name: ("input" if value is not None else None) for name, value in greeks.items()}
    iv_value = finite_number(contract.get("iv"))
    t = finite_number(contract.get("T"))
    spot_v = finite_number(spot)
    style = str(contract.get("exercise_style") or exercise_style or "unknown").strip().lower()
    scenario = "base"
    caveats = set(contract.get("iv_caveats") or [])
    if (iv_value is not None and iv_value > 0 and t is not None and t > 0
            and spot_v and spot_v > 0):
        if style in ("european", "europeia", "europeu"):
            computed = bs_greeks(spot_v, contract["strike"], iv_value, t,
                                 contract["side"], rate, q)
            method = "BSM"
        elif style in ("american", "americana", "americano"):
            computed = binomial_greeks(
                spot_v, contract["strike"], iv_value, t, contract["side"],
                rate, q, steps=steps, american=True,
            )
            method = "BINOMIAL"
        elif style in ("unknown", "", "desconhecido", "none"):
            if allow_approximate:
                computed = bs_greeks(spot_v, contract["strike"], iv_value, t,
                                     contract["side"], rate, q)
                method = "BSM_APPROXIMATE"
                scenario = "approximate_style"
                caveats.add("estilo_exercicio_desconhecido_cenario_aproximado")
            else:
                computed = None
                method = None
                if any(greeks[name] is None for name in greeks):
                    caveats.add("estilo_exercicio_desconhecido_sem_recalculo")
        else:
            computed = None
            method = None
        if computed:
            for name in ("delta", "gamma", "theta", "vega", "vanna", "charm"):
                if greeks.get(name) is None and computed.get(name) is not None:
                    greeks[name] = computed[name]
                    sources[name] = method
            if charm_daily is None and computed.get("charm_daily") is not None:
                charm_daily = computed["charm_daily"]
                sources["charm_daily"] = method
    if greeks.get("charm") is not None and charm_daily is None:
        charm_daily = greeks["charm"] / 365.0
    if charm_daily is not None and greeks.get("charm") is None:
        greeks["charm"] = charm_daily * 365.0
    contract.update({
        "greeks": greeks,
        "delta": greeks["delta"],
        "gamma": greeks["gamma"],
        "theta": greeks["theta"],
        "vega": greeks["vega"],
        "vanna": greeks["vanna"],
        "charm": greeks["charm"],
        "charm_daily": charm_daily,
        "greek_sources": sources,
        "scenario": scenario,
        "iv_caveats": sorted(caveats),
        "warnings": sorted(caveats),
        "iv_reliable": bool(
            iv_value is not None and contract.get("iv_origin") in (OBSERVED, RECALCULATED)
        ),
        "iv_observed": contract.get("iv_origin") == OBSERVED,
        "iv_imputed": contract.get("iv_origin") == IMPUTED,
        "iv_decimal": iv_value,
        "iv_percent": iv_value * 100.0 if iv_value is not None else None,
    })
    contract["fields_origin"] = {
        "iv": contract.get("iv_origin"),
        "delta": "observed" if sources.get("delta") == "input" else ("recalculated" if sources.get("delta") else None),
        "gamma": "observed" if sources.get("gamma") == "input" else ("recalculated" if sources.get("gamma") else None),
        "theta": "observed" if sources.get("theta") == "input" else ("recalculated" if sources.get("theta") else None),
        "vega": "observed" if sources.get("vega") == "input" else ("recalculated" if sources.get("vega") else None),
        "vanna": "observed" if sources.get("vanna") == "input" else ("recalculated" if sources.get("vanna") else None),
        "charm": "observed" if sources.get("charm") == "input" else ("recalculated" if sources.get("charm") else None),
    }


def _prepare_previous_surface(previous_records, previous_session_date, spot,
                              rate, q, exercise_style, allow_approximate,
                              max_rel_spread, steps):
    if not previous_records:
        return []
    if isinstance(previous_records, dict) and previous_records.get("version") == IV_SURFACE_VERSION and "records" in previous_records:
        return list(previous_records.get("records") or [])
    return build_iv_surface(
        previous_records,
        session_date=previous_session_date,
        spot=spot,
        rate=rate,
        q=q,
        exercise_style=exercise_style,
        allow_approximate=allow_approximate,
        max_rel_spread=max_rel_spread,
        steps=steps,
        previous_records=None,
    )["records"]


def build_iv_surface(records, *, session_date=None, spot=None, rate=0.0,
                     q=0.0, expiry_label=None, exp_date=None,
                     previous_records=None, previous_session_date=None,
                     previous_spot=None, atm_change=None,
                     exercise_style="unknown", allow_approximate=False,
                     max_rel_spread=DEFAULT_MAX_REL_SPREAD,
                     max_strike_distance=DEFAULT_MAX_STRIKE_DISTANCE,
                     steps=200):
    """Constrói a superfície por contrato lateral com hierarquia de IV.

    ``records`` aceita o retorno de ``ingest_session``, mapa
    ``{rótulo: linhas}``, lista de vencimentos com ``records`` ou linhas B3
    pareadas/por lado. Retorna dicionário versionado com ``records`` (também
    expostos como ``contracts``), cobertura por origem/método e metadados.
    """
    rate_v = float(rate or 0.0)
    q_v = float(q if q is not None else 0.0)
    contracts, group_meta = _normalize_input_contracts(
        records, session_date=session_date, spot=spot,
        default_expiry=expiry_label, default_exp_date=exp_date,
    )
    session_iso = (
        session_date.isoformat() if hasattr(session_date, "isoformat")
        else (session_date or (contracts[0].get("date") if contracts else None))
    )
    if not session_iso and isinstance(records, dict) and "records" in records and records.get("version") == IV_SURFACE_VERSION:
        session_iso = records.get("session")
    for contract in contracts:
        if contract.get("date") is None:
            contract["date"] = session_iso
    for contract in contracts:
        _stage_a_contract(
            contract, spot, rate_v, q_v, max_rel_spread,
            exercise_style, allow_approximate, steps,
        )
    _stage_b_local(contracts, max_strike_distance)
    _stage_c_variance(contracts, spot, rate_v, q_v)
    previous_contracts = _prepare_previous_surface(
        previous_records, previous_session_date, previous_spot or spot, rate_v, q_v,
        exercise_style, allow_approximate, max_rel_spread, steps,
    )
    _stage_d_previous(
        contracts, previous_contracts, spot, atm_change, previous_spot,
        previous_session_date=previous_session_date,
        current_session_date=session_iso,
    )
    for contract in contracts:
        _resolve_contract_greeks(
            contract, spot, rate_v, q_v, exercise_style,
            allow_approximate, steps,
        )
        contract.pop("input_row", None)
    observed = sum(1 for c in contracts if c.get("iv_origin") == OBSERVED and c.get("iv") is not None)
    recalculated = sum(1 for c in contracts if c.get("iv_origin") == RECALCULATED and c.get("iv") is not None)
    imputed = sum(1 for c in contracts if c.get("iv_origin") == IMPUTED and c.get("iv") is not None)
    missing = sum(1 for c in contracts if c.get("iv") is None)
    methods = {}
    for c in contracts:
        method = c.get("iv_method") or "ausente"
        methods[method] = methods.get(method, 0) + 1
    by_expiry = {}
    for c in contracts:
        by_expiry.setdefault(c.get("expiry"), []).append(c)
    return {
        "version": IV_SURFACE_VERSION,
        "session": session_iso,
        "spot": spot,
        "rate": rate_v,
        "q": q_v,
        "exercise_style": exercise_style,
        "allow_approximate": bool(allow_approximate),
        "records": contracts,
        "contracts": contracts,
        "group_meta": group_meta,
        "coverage": {
            "total": len(contracts),
            "observed": observed,
            "recalculated": recalculated,
            "imputed": imputed,
            "missing": missing,
            "methods": methods,
        },
        "complete": bool(contracts) and missing == 0,
        "by_expiry": by_expiry,
    }


def build_surface_from_session(session, fnames=None, data_dir=None, spot=None,
                               **kwargs):
    """Atalho: normaliza a sessão via ingestão e constrói a superfície."""
    from bova11_ingest import discover_session_files, ingest_session

    if fnames is None:
        fnames = discover_session_files(session, data_dir=data_dir)
    ingested = ingest_session(session, fnames, data_dir=data_dir)
    return build_iv_surface(ingested, session_date=session, spot=spot, **kwargs)


# ---------------------------------------------------------------------------
# Estresse e IV observada para IV Rank
# ---------------------------------------------------------------------------

def _surface_records(surface_or_records):
    if isinstance(surface_or_records, dict) and "records" in surface_or_records:
        return surface_or_records["records"], surface_or_records
    return list(surface_or_records or []), None


def apply_iv_stress(surface_or_records, *, relative=None, pp=None):
    """Aplica choque apenas às IVs imputadas (estimadas).

    ``relative=0.20`` multiplica por 1,20 (choque relativo de +20%);
    ``pp=2.0`` soma 0,02 (dois pontos percentuais). Não são equivalentes e o
    tipo do choque fica registrado no resultado.
    """
    if relative is not None and pp is not None:
        raise ValueError("informe apenas relative ou pp")
    records, surface = _surface_records(surface_or_records)
    if relative is not None:
        relative_v = float(relative)
        shock = {"type": "relative_iv", "relative": relative_v}
    elif pp is not None:
        pp_v = float(pp)
        shock = {"type": "percentage_points", "pp": pp_v}
    else:
        shock = {"type": "none"}
    output = []
    for record in records:
        item = dict(record)
        item["greeks"] = dict(record.get("greeks") or {})
        item["iv_caveats"] = list(record.get("iv_caveats") or [])
        if record.get("iv") is not None and record.get("iv_origin") == IMPUTED:
            if relative is not None:
                new_iv = record["iv"] * (1.0 + relative_v)
            elif pp is not None:
                new_iv = record["iv"] + pp_v / 100.0
            else:
                new_iv = record["iv"]
            if not math.isfinite(new_iv) or new_iv <= 0:
                raise ValueError("choque produz IV não positiva ou inválida")
            if relative is not None or pp is not None:
                item["iv"] = new_iv
                item["stress_shock"] = dict(shock)
                item["iv_caveats"].append(f"choque_{shock['type']}")
                context = surface or {}
                _resolve_contract_greeks(
                    item, context.get("spot"), context.get("rate", 0.0), context.get("q", 0.0),
                    context.get("exercise_style", "unknown"), context.get("allow_approximate", False),
                    context.get("steps", 200),
                )
                item["scenario"] = (f"iv_relative_{relative_v:+.4f}" if relative is not None
                                    else f"iv_pp_{pp_v:+.2f}")
        output.append(item)
    if surface is None:
        return output
    stressed = dict(surface)
    stressed["records"] = output
    stressed["contracts"] = output
    stressed["by_expiry"] = {}
    for item in output:
        stressed["by_expiry"].setdefault(item.get("expiry"), []).append(item)
    stressed["stress"] = shock
    return stressed


stress_surface = apply_iv_stress


def stress_estimated_iv(surface, relative=0.20, pp=None):
    """Cenários baixo/alto de estresse apenas sobre campos estimados."""
    if pp is not None:
        low = apply_iv_stress(surface, pp=-abs(float(pp)))
        high = apply_iv_stress(surface, pp=abs(float(pp)))
        shock = {"type": "percentage_points", "pp": abs(float(pp))}
    else:
        rel = abs(float(relative))
        low = apply_iv_stress(surface, relative=-rel)
        high = apply_iv_stress(surface, relative=rel)
        shock = {"type": "relative_iv", "relative": rel}
    return {"low": low, "high": high, "shock": shock}


def observed_iv_records(surface_or_records):
    """Registros com IV observada (CSV/XLSX), excluindo imputada/recalculada."""
    records, _ = _surface_records(surface_or_records)
    out = []
    for record in records:
        if record.get("iv") is None:
            continue
        if record.get("iv_origin") != OBSERVED:
            continue
        if record.get("iv_observed") is False or record.get("iv_imputed"):
            continue
        out.append(record)
    return out


iv_rank_input = observed_iv_records
observed_iv_for_rank = observed_iv_records
build_surface = build_iv_surface
implied_vol_from_price = implied_volatility
greeks_for_style = calculate_greeks


__all__ = [
    "IV_SURFACE_VERSION",
    "DEFAULT_MAX_REL_SPREAD",
    "DEFAULT_MAX_STRIKE_DISTANCE",
    "IV_METHODS",
    "OBSERVED",
    "RECALCULATED",
    "IMPUTED",
    "METHOD_CSV",
    "METHOD_XLSX",
    "METHOD_INVERSION",
    "METHOD_LOCAL",
    "METHOD_VARIANCE",
    "METHOD_PREVIOUS",
    "bsm_price",
    "bs_greeks",
    "binomial_price",
    "binomial_greeks",
    "calculate_greeks",
    "compute_greeks",
    "american_greeks",
    "european_greeks",
    "quote_metrics",
    "arbitrage_bounds",
    "invert_iv",
    "invert_iv_from_price",
    "recover_iv_from_price",
    "implied_volatility",
    "implied_vol",
    "build_iv_surface",
    "build_surface",
    "build_surface_from_session",
    "implied_vol_from_price",
    "greeks_for_style",
    "apply_iv_stress",
    "stress_surface",
    "stress_estimated_iv",
    "observed_iv_records",
    "iv_rank_input",
    "observed_iv_for_rank",
]
