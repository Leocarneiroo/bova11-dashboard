#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unidades e exposições canônicas do BOVA11 (tarefa 02).

Este módulo concentra o contrato de unidades da frente 4D, sem alterar as
fórmulas históricas de ``bova11_shared.calc_*_components``:

* ``vex`` legado (4D = Vega × OI; perfis = Vanna × OI) continua disponível,
  identificado como ``legacy_v1`` e com nome explícito.
* Novas chaves separam ``vanna_per_pp`` (cotas por 1 p.p. de IV) e
  ``vega_brl_per_pp`` (R$ por 1 p.p. de IV).
* Registros por lado guardam data, vencimento, ticker, strike, OI, ofertas,
  IV decimal, gregas, fonte por campo, horário quando disponível e ressalvas.
* Resultados por métrica expõem valor, unidade, cenário, versão, contribuição
  parcial, cobertura por OI e por contagem e ausências.
* A visão combinada escolhe uma única origem por campo (informado,
  recalculado ou imputado), sem somar origens diferentes no mesmo campo.

Convenções canônicas por lado (Q = OI × multiplicador × peso assinado):

    GEX (R$ por 1%)        = Q × Gamma × S² × 0,01
    DEX em cotas           = Q × Delta
    DEX em R$              = Q × Delta × S
    Vanna (cotas por p.p.) = Q × ∂Delta/∂IV × 0,01
    Vega (R$ por p.p.)     = Q × ∂Preço/∂IV × 0,01
    TEX (R$ por dia)       = Q × Theta diário
    CEX (cotas por dia)    = Q × ΔDelta diário pelo tempo

DEX financeiro é equivalente direcional, não P&L. Não se inverte novamente a
put cujo Delta já é negativo: o sinal vem do inventário assinado (peso).
"""

from __future__ import annotations

import datetime as dt
import math
import os
from math import fsum

from bova11_expiry_family import finite_number
from bova11_shared import (
    bs_charm_delta,
    bs_delta,
    bs_gamma,
    bs_theta_per_day,
    bs_vanna,
    bs_vega,
    expiry_label_to_iso_nearest,
    resolve_time_context,
    tag_to_iso_nearest,
)

EXPOSURE_VERSION = "exposures_v2"
LEGACY_EXPOSURE_VERSION = "legacy_v1"
DEFAULT_MULTIPLIER = 1.0
DEFAULT_RISK_FREE_RATE = float(os.environ.get("BOVA11_RISK_FREE_RATE", "0.1375"))

OBSERVED = "observed"
RECALCULATED = "recalculated"
IMPUTED = "imputed"
ORIGIN_PRIORITY = {OBSERVED: 0, RECALCULATED: 1, IMPUTED: 2}

# Especificações canônicas (unidades distintas e explícitas).
EXPOSURE_SPECS = {
    "gex_brl_per_pct": {
        "greek": "Gamma",
        "label": "GEX — Gamma Exposure",
        "unit": "R$ por movimento de 1% do spot",
        "unit_key": "brl_per_pct",
        "formula": "Q × Gamma × S² × 0,01",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton a partir de IV e inventário; sinais vêm do peso do inventário, não de posição observada de dealers",
    },
    "dex_shares": {
        "greek": "Delta",
        "label": "DEX em cotas",
        "unit": "cotas do ativo (equivalente direcional, não P&L)",
        "unit_key": "shares",
        "formula": "Q × Delta",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton a partir de IV e inventário",
    },
    "dex_brl": {
        "greek": "Delta",
        "label": "DEX financeiro",
        "unit": "R$ (delta financeiro = cotas × spot; equivalente direcional, não P&L)",
        "unit_key": "brl",
        "formula": "Q × Delta × S",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton a partir de IV e inventário",
    },
    "vanna_per_pp": {
        "greek": "Vanna",
        "label": "Vanna — Exposição a Volatilidade",
        "unit": "cotas por 1 ponto percentual de IV (∂Delta/∂IV × 0,01)",
        "unit_key": "shares_per_pp",
        "formula": "Q × ∂Delta/∂IV × 0,01",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton a partir de IV e inventário",
        "warning": "Vanna não é Vega: mede Delta por p.p. de IV, não preço por p.p.",
    },
    "vega_brl_per_pp": {
        "greek": "Vega",
        "label": "Vega — Exposição a Volatilidade",
        "unit": "R$ por 1 ponto percentual de IV (∂Preço/∂IV × 0,01)",
        "unit_key": "brl_per_pp",
        "formula": "Q × ∂Preço/∂IV × 0,01",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton a partir de IV e inventário",
        "warning": "Escala do Vega do fornecedor precisa ser validada; 1 p.p. = 0,01 de volatilidade decimal.",
    },
    "tex_brl_per_day": {
        "greek": "Theta",
        "label": "TEX — Theta Exposure",
        "unit": "R$ por dia corrido (Theta diário × Q)",
        "unit_key": "brl_per_day",
        "formula": "Q × Theta diário",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton; base diária precisa ser confirmada contra o fornecedor",
    },
    "cex_shares_per_day": {
        "greek": "Charm",
        "label": "CEX — Charm Exposure",
        "unit": "cotas por dia (mudança diária de Delta pelo tempo × Q)",
        "unit_key": "shares_per_day",
        "formula": "Q × ΔDelta diário pelo tempo",
        "scenario": "base",
        "version": EXPOSURE_VERSION,
        "origin": "Modelado por Black-Scholes/Merton",
    },
}

METRIC_ALIASES = {
    "gex": "gex_brl_per_pct",
    "gex_brl": "gex_brl_per_pct",
    "dex": "dex_shares",
    "dex_financial": "dex_brl",
    "vanna": "vanna_per_pp",
    "vega": "vega_brl_per_pp",
    "tex": "tex_brl_per_day",
    "cex": "cex_shares_per_day",
}

# Especificações históricas preservadas apenas para leitura/comparação.
LEGACY_EXPOSURE_SPECS = {
    "gex": {
        "greek": "Gamma",
        "label": "GEX — Gamma Exposure",
        "unit": "R$ por movimento de 1% do spot (hipótese call+/put−)",
        "formula": "OI × gamma × spot² × 0,01",
        "origin": "Modelado (Merton/Black-Scholes) a partir de IV e OI observados",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": "gex_brl_per_pct",
    },
    "dex_retail": {
        "greek": "Delta (comprador)",
        "label": "DEX comprador",
        "unit": "cotas do ativo (delta × OI); delta financeiro = cotas × spot em R$",
        "formula": "OI × delta",
        "origin": "Modelado (Merton/Black-Scholes) a partir de IV e OI observados",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": "dex_shares",
    },
    "dex_fm": {
        "greek": "Delta (formador)",
        "label": "DEX formador de mercado",
        "unit": "cotas do ativo (delta × OI, sinal invertido); delta financeiro = cotas × spot em R$",
        "formula": "−OI × delta",
        "origin": "Hipótese de hedge contrário ao comprador; não representa posição observada de dealers",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": "dex_shares",
    },
    "vex": {
        "greek": "Vanna (perfis) / Vega (4D)",
        "label": "VEX — Vanna Exposure (perfis); legado 4D usava Vega",
        "unit": "cotas por 1,00 de volatilidade implícita (100 p.p.); para 1 p.p. multiplicar por 0,01",
        "formula": "OI × vanna (∂Δ/∂σ) nos perfis; OI × vega no legado 4D",
        "origin": "Modelado (Merton/Black-Scholes) a partir de IV e OI observados",
        "warning": "VEX aqui é Vanna × OI, não Vega × OI; no 4D legado significava Vega e as duas leituras não se somam",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": ["vanna_per_pp", "vega_brl_per_pp"],
    },
    "vega": {
        "greek": "Vega",
        "label": "Exposição de Vega",
        "unit": "R$ por 1,00 de volatilidade implícita (100 p.p.); para 1 p.p. multiplicar por 0,01",
        "formula": "OI × vega (spot·φ(d1)·√T)",
        "origin": "Modelado (Merton/Black-Scholes) a partir de IV e OI observados",
        "warning": "Escala do vega do fornecedor (por 1,00 ou 1 p.p.) precisa ser confirmada; não confundir com Vanna",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": "vega_brl_per_pp",
    },
    "tex": {
        "greek": "Theta",
        "label": "TEX — Theta Exposure",
        "unit": "R$ por dia corrido (theta diário × OI, perspectiva do vendedor); confirmar base diária do arquivo B3",
        "formula": "−OI × theta_diário",
        "origin": "Modelado (Merton/Black-Scholes) a partir de IV e OI observados",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": "tex_brl_per_day",
    },
    "cex": {
        "greek": "Charm",
        "label": "CEX — Charm Exposure",
        "unit": "cotas por dia (charm de calendário / 365 × OI)",
        "formula": "OI × (charm_tau / 365)",
        "origin": "Modelado (Merton/Black-Scholes) a partir de IV e OI observados",
        "version": LEGACY_EXPOSURE_VERSION,
        "legacy": True,
        "canonical_key": "cex_shares_per_day",
    },
}

# As 16 combinações históricas do Diagnóstico 4D permanecem identificadas como
# legado até recalibração; nenhum corte de Vega é transferido para Vanna.
LEGACY_4D_COMBINATIONS = tuple(
    {
        "gex": gex,
        "dex": dex,
        "vex": vex,
        "tex": tex,
        "version": LEGACY_EXPOSURE_VERSION,
        "status": "legacy_until_recalibration",
    }
    for gex in ("LONG", "SHORT")
    for dex in ("POS", "NEG")
    for vex in ("ALTO", "BAIXO")
    for tex in ("ALTO", "BAIXO")
)

LEGACY_THRESHOLDS_M = {
    "vex_high": 5.0,
    "tex_high": 2.0,
    "version": LEGACY_EXPOSURE_VERSION,
    "note": "cortes históricos em R$ mi; o corte de Vega do 4D não é transferido para Vanna",
}


def resolve_metric(metric):
    """Resolve aliases para a chave canônica de métrica."""
    key = str(metric or "").strip()
    key = METRIC_ALIASES.get(key, key)
    if key not in EXPOSURE_SPECS:
        raise KeyError(f"métrica desconhecida: {metric}")
    return key


def exposure_metadata():
    """Metadados versionados das unidades canônicas e legadas."""
    return {
        "version": EXPOSURE_VERSION,
        "units": {k: dict(v) for k, v in EXPOSURE_SPECS.items()},
        "canonical_units": {k: dict(v) for k, v in EXPOSURE_SPECS.items()},
        "legacy_units": {k: dict(v) for k, v in LEGACY_EXPOSURE_SPECS.items()},
        "legacy_version": LEGACY_EXPOSURE_VERSION,
        "legacy_4d_combinations": [dict(item) for item in LEGACY_4D_COMBINATIONS],
        "legacy_thresholds": dict(LEGACY_THRESHOLDS_M),
        "coverage_policy": (
            "OI e IV observados vêm dos CSVs B3/XLSX; ausências permanecem nulas e "
            "nunca viram zero. Cobertura é informada por OI (quando todo o OI é "
            "conhecido) e por contagem de lados. Sem OI completo, não há percentual "
            "global enganoso: mostra-se contagem e OI conhecido. O perfil observado "
            "não preenche lacunas com o estimado."
        ),
    }


def _iv_decimal(value, *, percent=False):
    """Converte IV percentual histórica (20) ou decimal (0.20) para decimal."""
    number = finite_number(value)
    if number is None or number <= 0:
        return None
    return number / 100.0 if percent else number


def _safe_float(value):
    return finite_number(value)


def _valid_greek(name, value):
    number = finite_number(value)
    if number is None:
        return None
    if name in ("gamma", "vega") and number < 0:
        return None
    return number


def _xlsx_trade_date(row, side):
    quote = row.get(f"{side}_xlsx_quote")
    if quote is None:
        return None
    if isinstance(quote, dict):
        value = quote.get("trade_date")
    else:
        value = getattr(quote, "trade_date", None)
    return str(value) if value else None


def _quote_caveats(row, side, session_date):
    caveats = []
    bid = finite_number(row.get(f"{side}_bid"))
    ask = finite_number(row.get(f"{side}_ask"))
    if bid is not None and ask is not None and bid > ask and bid > 0:
        caveats.append("oferta_cruzada")
    if bid is None or ask is None or bid <= 0 or ask < bid:
        caveats.append("cotacao_unilateral_ou_ausente")
    elif finite_number(row.get(f"{side}_spread_rel")) is not None:
        spread_rel = finite_number(row.get(f"{side}_spread_rel"))
        if spread_rel is not None and spread_rel > 0.50:
            caveats.append("spread_relativo_acima_de_50pct")
    if row.get(f"{side}_price_origin") == "XLSX":
        age = finite_number(row.get(f"{side}_price_age_days"))
        if age is not None and age > 0:
            caveats.append(f"cotacao_xlsx_com_idade_{int(age)}d")
    if row.get("conflict"):
        caveats.append("conflito_duplicata")
    if row.get("conflict_fields"):
        for field in row.get("conflict_fields") or []:
            caveats.append(f"campo_conflitante:{field}")
    return sorted(set(caveats))


def _field_sources(row, side, greeks):
    raw_source = row.get(f"{side}_iv_source")
    price_origin = row.get(f"{side}_price_origin")
    source = raw_source or price_origin or "B3_CSV"
    sources = {
        "oi": source if finite_number(row.get(f"{side}_oi")) is not None else None,
        "bid": source if finite_number(row.get(f"{side}_bid")) is not None else None,
        "ask": source if finite_number(row.get(f"{side}_ask")) is not None else None,
        "iv": raw_source if _iv_decimal(row.get(f"{side}_iv")) is not None else None,
    }
    for name in ("delta", "gamma", "theta", "vega"):
        sources[name] = source if greeks.get(name) is not None else None
    for name in ("vanna", "charm"):
        sources[name] = "BSM" if greeks.get(name) is not None else None
    return sources


def _pricing_context_for(rows, label, exp_date, session_date, spot, rate=None):
    """Resolve T, taxa, forward por paridade e carregamento com proveniência."""
    reference_rate = DEFAULT_RISK_FREE_RATE if rate is None else float(rate)
    if rate is None:
        rate_source = (
            "env:BOVA11_RISK_FREE_RATE"
            if "BOVA11_RISK_FREE_RATE" in os.environ
            else "fixed_fallback"
        )
        fixed = True
    else:
        rate_source = "argument"
        fixed = False
    warnings = []
    if fixed:
        warnings.append("taxa_fixa_fallback")
    session_iso = (
        session_date.isoformat() if hasattr(session_date, "isoformat")
        else (str(session_date) if session_date else None)
    )
    time_ctx = None
    if session_iso and exp_date:
        time_ctx = resolve_time_context(session_iso, exp_date)
    t_years = time_ctx["T"] if time_ctx else None
    forward = None
    q = 0.0
    forward_source = "fallback_spot"
    if t_years is not None and t_years > 0:
        converted = [
            {
                "strike": r.get("strike"),
                "c_bid": r.get("call_bid"), "c_ask": r.get("call_ask"),
                "c_oi": r.get("call_oi"),
                "p_bid": r.get("put_bid"), "p_ask": r.get("put_ask"),
                "p_oi": r.get("put_oi"),
            }
            for r in rows
        ]
        try:
            import bova11_tex_dex_vex as tex_model
            ctx = tex_model.resolve_pricing_context(
                converted, label or "", "", spot, rate=reference_rate,
                session_iso=session_iso,
            )
            if ctx.get("t_years") is not None:
                t_years = ctx["t_years"]
            if ctx.get("forward") is not None:
                forward = ctx["forward"]
                forward_source = "put_call_parity"
            q = ctx.get("q") or 0.0
        except Exception as exc:  # fallback explícito, nunca silencioso
            warnings.append(f"forward_paridade_indisponivel:{exc}")
    if forward is not None and spot and t_years and t_years > 0:
        try:
            q = reference_rate - math.log(float(forward) / float(spot)) / float(t_years)
        except Exception:
            q = 0.0
    if forward is None:
        warnings.append("forward_fallback_spot")
    return {
        "rate": reference_rate,
        "rate_source": rate_source,
        "fixed_rate_fallback": fixed,
        "session_date": session_iso,
        "expiry_date": exp_date,
        "t_years": t_years,
        "forward": forward,
        "forward_source": forward_source,
        "q": q,
        "time": time_ctx,
        "warnings": warnings,
    }


def normalize_side_records(records, *, session_date=None, spot=None, rate=None,
                           exercise_style="unknown", default_multiplier=DEFAULT_MULTIPLIER,
                           allow_approximate_greeks=False):
    """Normaliza fechamentos/pares em registros por lado com fontes e ressalvas.

    Aceita:
    - o dicionário de ``ingest_session`` (chave ``expiries``);
    - uma lista de dicionários de vencimento (com ``label``/``records``);
    - um mapa ``{label: [linhas]}``;
    - uma lista de linhas B3 pareadas (``call_*``/``put_*`` ou ``c_*``/``p_*``)
      ou de registros já por lado (com ``side``/``option_type``).
    """
    session_iso = session_date.isoformat() if hasattr(session_date, "isoformat") else session_date
    grouped = []
    if isinstance(records, dict) and "expiries" in records:
        session_iso = session_iso or records.get("session")
        grouped = [
            dict(entry, records=entry.get("records") or [])
            for entry in records.get("expiries") or []
        ]
    elif isinstance(records, dict):
        grouped = [
            {"label": label, "records": rows}
            for label, rows in records.items()
        ]
    elif isinstance(records, list) and records and isinstance(records[0], dict) and "records" in records[0]:
        grouped = [dict(entry) for entry in records]
    else:
        grouped = [{"label": None, "records": list(records or [])}]

    output = []
    cache_context = {}
    for entry in grouped:
        label = entry.get("label") or entry.get("expiry")
        exp_date = entry.get("exp_date") or entry.get("expiry_date")
        if not exp_date and label and session_iso:
            exp_date = expiry_label_to_iso_nearest(label, session_iso)
        rows = entry.get("records") or []
        ctx_key = (label, exp_date, session_iso)
        if spot is not None and rows:
            if ctx_key not in cache_context:
                cache_context[ctx_key] = _pricing_context_for(
                    rows, label, exp_date, session_iso, spot, rate=rate
                )
            pricing = dict(cache_context[ctx_key])
        else:
            t_years = entry.get("T")
            if t_years is None and entry.get("days_to_expiry") is not None:
                t_years = float(entry["days_to_expiry"]) / 365.0
            time_ctx = resolve_time_context(session_iso, exp_date) if session_iso and exp_date else None
            if t_years is None and time_ctx:
                t_years = time_ctx["T"]
            rate_value = DEFAULT_RISK_FREE_RATE if rate is None else float(rate)
            pricing = {
                "rate": rate_value,
                "rate_source": "env:BOVA11_RISK_FREE_RATE" if "BOVA11_RISK_FREE_RATE" in os.environ else "fixed_fallback",
                "fixed_rate_fallback": rate is None,
                "session_date": session_iso,
                "expiry_date": exp_date,
                "t_years": t_years,
                "forward": None,
                "forward_source": "fallback_spot",
                "q": 0.0,
                "time": time_ctx,
                "warnings": ["taxa_fixa_fallback"] if rate is None else [],
            }
        t_years = pricing.get("t_years")
        q = pricing.get("q") or 0.0
        rate_value = pricing.get("rate") or 0.0
        for index, row in enumerate(rows):
            if row.get("side") or row.get("option_type"):
                sides_rows = [(str(row.get("side") or row.get("option_type")).lower(), None, row)]
            else:
                sides_rows = [("call", "call", row), ("put", "put", row)]
            for side, prefix, source_row in sides_rows:
                if prefix:
                    def get(field, _row=source_row, _prefix=prefix, _side=side):
                        alt = "c" if _side == "call" else "p"
                        for key in (
                            f"{_prefix}_{field}", f"{_side}_{field}",
                            f"{alt}_{field}", field,
                        ):
                            if key in _row:
                                return _row.get(key)
                        return None
                    iso_row = source_row
                else:
                    def get(field, _row=source_row):
                        return _row.get(f"{field}")
                    iso_row = source_row
                strike = _safe_float(get("strike"))
                oi = finite_number(get("oi"))
                if oi is not None and oi < 0:
                    oi = None
                if strike is None or strike <= 0:
                    continue
                ticker = str(get("ticker") or get("ticker_side") or "").strip().upper() or None
                if prefix and ticker is None:
                    ticker = str(source_row.get(f"{prefix}_ticker") or "").strip().upper() or None
                bid = finite_number(get("bid"))
                ask = finite_number(get("ask"))
                if bid is not None and bid < 0:
                    bid = None
                if ask is not None and ask < 0:
                    ask = None
                iv_value = _iv_decimal(get("iv"), percent=bool(prefix))
                greeks = {}
                for greek in ("delta", "gamma", "theta", "vega"):
                    greeks[greek] = _valid_greek(greek, get(greek))
                # Vanna/Charm não vêm do CSV; calcula por BSM apenas quando o
                # estilo é conhecido (europeu) ou o cenário é explicitamente aproximado.
                style_lower = str(exercise_style or "unknown").strip().lower()
                can_bsm = style_lower in ("european", "europeia", "europeu") or (
                    style_lower in ("unknown", "", "desconhecido", "none")
                    and allow_approximate_greeks
                )
                vanna_value = _safe_float(get("vanna"))
                charm_annual = _safe_float(get("charm_annual"))
                charm_daily = _safe_float(get("charm_daily"))
                charm_raw = _safe_float(get("charm"))
                if can_bsm and vanna_value is None and iv_value and t_years and t_years > 0:
                    vanna_value = bs_vanna(spot, strike, iv_value, t_years, rate_value, q) if spot else None
                if can_bsm and charm_annual is None and charm_daily is None and charm_raw is None:
                    if iv_value and t_years and t_years > 0 and spot:
                        charm_annual = bs_charm_delta(
                            spot, strike, iv_value, t_years, rate_value, q, option_type=side
                        )
                if charm_daily is None and charm_annual is not None:
                    charm_daily = charm_annual / 365.0
                if charm_daily is None and charm_raw is not None:
                    charm_daily = charm_raw
                charm_annual = charm_annual if charm_annual is not None else (
                    charm_daily * 365.0 if charm_daily is not None else None
                )
                greeks["vanna"] = vanna_value
                greeks["charm"] = charm_daily
                greeks["charm_annual"] = charm_annual
                # Se IV existe e grega ausente, recalcula por BSM europeu somente
                # em estilo europeu conhecido ou cenário aproximado autorizado.
                recalculated = {}
                if can_bsm and iv_value and t_years and t_years > 0 and spot:
                    def _fill(name, fn):
                        if greeks.get(name) is None:
                            value = fn()
                            if value is not None:
                                greeks[name] = value
                                recalculated[name] = (
                                    "BSM_EUROPEAN_APPROXIMATE"
                                    if style_lower in ("unknown", "", "desconhecido", "none")
                                    else "BSM_EUROPEAN"
                                )
                    _fill("delta", lambda: bs_delta(spot, strike, iv_value, t_years, side, rate_value, q))
                    _fill("gamma", lambda: bs_gamma(spot, strike, iv_value, t_years, rate_value, q))
                    _fill("theta", lambda: bs_theta_per_day(
                        spot, strike, iv_value, t_years, side, rate_value, q,
                        day_basis=365.0,
                    ))
                    _fill("vega", lambda: bs_vega(spot, strike, iv_value, t_years, rate_value, q))
                # Visão plana por lado para extrair fontes/ressalvas também de
                # registros já normalizados (sem prefixo call_/put_).
                if prefix:
                    field_row = iso_row
                else:
                    field_row = dict(source_row)
                    for field in ("oi", "bid", "ask", "iv", "delta", "gamma",
                                  "theta", "vega", "vanna", "charm",
                                  "iv_source", "price_origin", "spread_rel",
                                  "price_age_days", "xlsx_quote"):
                        if f"{side}_{field}" not in field_row and field in field_row:
                            field_row[f"{side}_{field}"] = field_row.get(field)
                sources = _field_sources(field_row, side, greeks)
                for field, method in recalculated.items():
                    sources[field] = method
                caveats = _quote_caveats(field_row, side, session_iso)
                if style_lower in (None, "", "unknown", "desconhecido", "none") and recalculated:
                    caveats.append("estilo_exercicio_desconhecido_cenario_aproximado")
                if style_lower in ("unknown", "desconhecido", "none") and not can_bsm and iv_value and t_years and t_years > 0:
                    caveats.append("estilo_exercicio_desconhecido_sem_recalculo")
                if iv_value is None:
                    caveats.append("iv_ausente")
                timestamp = None
                for key in ("timestamp", "trade_time", "data_hora"):
                    if source_row.get(key):
                        timestamp = source_row.get(key)
                        break
                if timestamp is None:
                    timestamp = _xlsx_trade_date(field_row, side)
                record = {
                    "date": session_iso,
                    "expiry": label,
                    "exp_date": exp_date,
                    "ticker": ticker,
                    "side": side,
                    "strike": strike,
                    "oi": oi,
                    "multiplier": float(default_multiplier),
                    "bid": bid,
                    "ask": ask,
                    "last": finite_number(get("last")),
                    "iv": iv_value,
                    "iv_percent": iv_value * 100.0 if iv_value is not None else None,
                    "greeks": greeks,
                    "delta": greeks.get("delta"),
                    "gamma": greeks.get("gamma"),
                    "theta": greeks.get("theta"),
                    "vega": greeks.get("vega"),
                    "vanna": greeks.get("vanna"),
                    "charm": greeks.get("charm"),
                    "charm_annual": greeks.get("charm_annual"),
                    "source_by_field": sources,
                    "sources": sources,
                    "origin_by_field": {
                        k: (OBSERVED if v and not str(v).startswith("BSM") else RECALCULATED if v else None)
                        for k, v in sources.items()
                    },
                    "recalculated_greeks": recalculated,
                    "caveats": sorted(set(caveats)),
                    "warnings": sorted(set(caveats)),
                    "timestamp": timestamp,
                    "T": t_years,
                    "expiry_date": exp_date,
                    "exercise_style": exercise_style or "unknown",
                    "pricing_context": pricing,
                    "quote_valid": bool(
                        bid is not None and ask is not None and bid > 0
                        and ask >= bid
                    ),
                    "spread_rel": (
                        (ask - bid) / ((ask + bid) / 2.0)
                        if bid is not None and ask is not None and bid > 0
                        and ask >= bid and (ask + bid) > 0 else None
                    ),
                }
                output.append(record)
    return output


def normalize_session(session, fnames=None, data_dir=None, spot=None, rate=None,
                      exercise_style="unknown", multiplier=DEFAULT_MULTIPLIER):
    """Normaliza uma sessão inteira (ex.: cinco vencimentos de 17/12/2026).

    Retorna ``ingest_session`` enriquecido com ``side_records``, ``pricing`` e
    ``greeks_available``; não altera CSVs nem históricos.
    """
    from bova11_ingest import discover_session_files, ingest_session

    if fnames is None:
        fnames = discover_session_files(session, data_dir=data_dir)
    ingested = ingest_session(session, fnames, data_dir=data_dir)
    side_records = normalize_side_records(
        ingested, session_date=ingested["session"], spot=spot, rate=rate,
        exercise_style=exercise_style, default_multiplier=multiplier,
    )
    by_label = {}
    for record in side_records:
        bucket = by_label.setdefault(record["expiry"], {
            "label": record["expiry"], "exp_date": record["exp_date"],
            "records": [], "pricing": record["pricing_context"],
        })
        bucket["records"].append(record)
    return {
        **ingested,
        "side_records": side_records,
        "side_records_by_expiry": by_label,
        "spot": spot,
    }


def signed_quantity(oi, multiplier=1.0, weight=1.0):
    """Quantidade equivalente Q = OI × multiplicador × peso assinado."""
    oi_value = finite_number(oi)
    mult = finite_number(multiplier)
    weight_value = finite_number(weight)
    if oi_value is None or oi_value < 0 or mult is None or mult <= 0:
        return None
    if weight_value is None or not math.isfinite(weight_value):
        return None
    return oi_value * mult * weight_value


def _record_greeks(record):
    greeks = record.get("greeks") if isinstance(record.get("greeks"), dict) else {}
    def value(name):
        if greeks.get(name) is not None:
            return greeks.get(name)
        return record.get(name)
    return {
        "delta": _valid_greek("delta", value("delta")),
        "gamma": _valid_greek("gamma", value("gamma")),
        "theta": _valid_greek("theta", value("theta")),
        "vega": _valid_greek("vega", value("vega")),
        "vanna": _safe_float(value("vanna")),
        "charm": _safe_float(record.get("charm_daily") if record.get("charm_daily") is not None else value("charm")),
    }


def calc_gex_brl_per_pct(q, gamma, spot):
    """GEX em R$ por 1% do spot: Q × Gamma × S² × 0,01."""
    return float(q) * float(gamma) * float(spot) * float(spot) * 0.01


def calc_dex_shares(q, delta):
    """DEX em cotas: Q × Delta."""
    return float(q) * float(delta)


def calc_dex_brl(q, delta, spot):
    """DEX financeiro: Q × Delta × S (equivalente direcional, não P&L)."""
    return float(q) * float(delta) * float(spot)


def calc_vanna_per_pp(q, vanna):
    """Vanna em cotas por 1 p.p. de IV: Q × ∂Delta/∂IV × 0,01."""
    return float(q) * float(vanna) * 0.01


def calc_vega_brl_per_pp(q, vega):
    """Vega em R$ por 1 p.p. de IV: Q × ∂Preço/∂IV × 0,01."""
    return float(q) * float(vega) * 0.01


def calc_tex_brl_per_day(q, theta_daily):
    """TEX em R$ por dia: Q × Theta diário."""
    return float(q) * float(theta_daily)


def calc_cex_shares_per_day(q, charm_daily):
    """CEX em cotas por dia: Q × variação diária de Delta pelo tempo."""
    return float(q) * float(charm_daily)


def side_exposure_contributions(record, spot=None, *, multiplier=None, weight=1.0,
                                scenario="base", version=EXPOSURE_VERSION):
    """Contribuição por métrica de um registro lateral (Q assinado, sem reinverter put)."""
    spot_value = _safe_float(spot if spot is not None else record.get("spot"))
    rec_multiplier = record.get("multiplier", DEFAULT_MULTIPLIER) if multiplier is None else multiplier
    oi = finite_number(record.get("oi"))
    q = signed_quantity(oi, rec_multiplier, weight)
    greeks = _record_greeks(record)
    source_map = record.get("source_by_field") or record.get("sources") or {}
    results = {}
    for metric, spec in EXPOSURE_SPECS.items():
        metric_key = metric
        value = None
        status = "ok"
        if oi is None:
            status = "oi_desconhecido"
        elif q is None:
            status = "quantidade_invalida"
        elif metric_key == "gex_brl_per_pct":
            if spot_value is None or spot_value <= 0:
                status = "spot_invalido"
            elif oi == 0:
                value = 0.0
            elif greeks["gamma"] is None:
                status = "gamma_ausente"
            else:
                value = q * greeks["gamma"] * spot_value * spot_value * 0.01
        elif metric_key == "dex_shares":
            if oi == 0:
                value = 0.0
            elif greeks["delta"] is None:
                status = "delta_ausente"
            else:
                value = q * greeks["delta"]
        elif metric_key == "dex_brl":
            if spot_value is None or spot_value <= 0:
                status = "spot_invalido"
            elif oi == 0:
                value = 0.0
            elif greeks["delta"] is None:
                status = "delta_ausente"
            else:
                value = q * greeks["delta"] * spot_value
        elif metric_key == "vanna_per_pp":
            if oi == 0:
                value = 0.0
            elif greeks["vanna"] is None:
                status = "vanna_ausente"
            else:
                value = q * greeks["vanna"] * 0.01
        elif metric_key == "vega_brl_per_pp":
            if oi == 0:
                value = 0.0
            elif greeks["vega"] is None:
                status = "vega_ausente"
            else:
                value = q * greeks["vega"] * 0.01
        elif metric_key == "tex_brl_per_day":
            if oi == 0:
                value = 0.0
            elif greeks["theta"] is None:
                status = "theta_ausente"
            else:
                value = q * greeks["theta"]
        elif metric_key == "cex_shares_per_day":
            if oi == 0:
                value = 0.0
            elif greeks["charm"] is None:
                status = "charm_ausente"
            else:
                value = q * greeks["charm"]
        field_greek = spec.get("greek", "").lower()
        field_source = source_map.get(
            "vanna" if metric_key == "vanna_per_pp" else
            "vega" if metric_key == "vega_brl_per_pp" else
            "theta" if metric_key == "tex_brl_per_day" else
            "charm" if metric_key == "cex_shares_per_day" else
            "gamma" if metric_key == "gex_brl_per_pct" else "delta"
        )
        results[metric_key] = {
            "metric": metric_key,
            "value": value,
            "partial": value,
            "unit": spec["unit"],
            "scenario": scenario,
            "version": version,
            "source_field": field_source,
            "status": status,
        }
    return results


def aggregate_exposure(records, metric, spot=None, *, scenario="base",
                       version=EXPOSURE_VERSION, multiplier=None, weight=1.0,
                       weights=None, origins=True, validation=None):
    """Agrega uma métrica entre registros com cobertura por OI e contagem.

    ``value`` só existe quando OI e contribuições estão completos; ``partial``
    traz a soma das contribuições válidas. Com OI desconhecido, a cobertura
    por OI fica ``None`` e a cobertura por contagem continua explícita.
    """
    metric_key = resolve_metric(metric)
    spec = EXPOSURE_SPECS[metric_key]
    components = []
    partial_values = []
    covered_oi = 0.0
    known_oi = 0.0
    total_legs = len(records or [])
    covered_legs = 0
    unknown_oi_count = 0
    missing_count = 0
    any_valid = False
    origins_summary = {OBSERVED: 0, RECALCULATED: 0, IMPUTED: 0, "unknown": 0}
    for index, record in enumerate(records or []):
        if weights is not None:
            leg_weight = weights[index] if index < len(weights) else weight
        else:
            leg_weight = weight
        contribution = side_exposure_contributions(
            record, spot=spot, multiplier=multiplier, weight=leg_weight,
            scenario=scenario, version=version,
        )[metric_key]
        oi = finite_number(record.get("oi"))
        if oi is None or oi < 0:
            unknown_oi_count += 1
        else:
            known_oi += oi
        value = contribution["value"]
        # Não misturar valores brutos do fornecedor com gregas do modelo.
        greek = spec["greek"].lower()
        source = contribution["source_field"] or record.get("greek_sources", {}).get(greek)
        if oi and value is not None and greek in ("vega", "theta") and (
                source == "input" or str(source).upper().startswith(("B3", "XLSX"))):
            if not validation or not can_sum_metric(validation, metric_key):
                value = None
                contribution["status"] = "unidade_nao_confirmada"
            elif greek == "vega" and validation["vega_scale"]["inferred_unit"] == "per_percentage_point":
                value *= 100
            elif greek == "theta" and validation["theta_basis"]["inferred_unit"] == "per_year":
                value /= 365
        if value is not None:
            covered_legs += 1
            any_valid = True
            partial_values.append(value)
            if oi is not None and oi >= 0:
                covered_oi += oi
        else:
            missing_count += 1
        if origins:
            origin = record.get("origin")
            if not origin:
                source = contribution.get("source_field")
                if source in ("BSM", "BSM_EUROPEAN_APPROXIMATE") or source is None:
                    origin = RECALCULATED if value is not None else "unknown"
                elif str(source).upper().startswith("B3") or str(source).upper().startswith("XLSX"):
                    origin = OBSERVED
                else:
                    origin = "unknown"
            origins_summary[origin] = origins_summary.get(origin, 0) + 1
        components.append({
            "index": index,
            "ticker": record.get("ticker"),
            "side": record.get("side"),
            "expiry": record.get("expiry"),
            "strike": record.get("strike"),
            "oi": oi,
            "weight": leg_weight,
            "value": value,
            "status": contribution["status"],
            "source_field": contribution.get("source_field"),
        })
    complete = bool(total_legs) and missing_count == 0 and unknown_oi_count == 0
    partial = fsum(partial_values) if any_valid else None
    value = partial if complete else None
    if unknown_oi_count:
        coverage_by_oi = None
    elif known_oi > 0:
        coverage_by_oi = covered_oi / known_oi
    else:
        coverage_by_oi = 1.0 if complete else 0.0
    coverage_by_count = covered_legs / total_legs if total_legs else None
    return {
        "metric": metric_key,
        "greek": spec["greek"],
        "label": spec["label"],
        "value": value,
        "partial": partial,
        "unit": spec["unit"],
        "unit_key": spec["unit_key"],
        "formula": spec["formula"],
        "scenario": scenario,
        "version": version,
        "complete": complete,
        "coverage": coverage_by_oi,
        "coverage_by_oi": coverage_by_oi,
        "coverage_by_count": coverage_by_count,
        "known_oi": known_oi,
        "covered_oi": covered_oi,
        "unknown_oi_count": unknown_oi_count,
        "missing_count": missing_count,
        "covered_legs": covered_legs,
        "total_legs": total_legs,
        "origins": origins_summary if origins else None,
        "components": components,
        "caveats": [
            "cobertura_por_oi_indisponivel_com_oi_desconhecido"
        ] if unknown_oi_count else [],
    }


def compact_exposure_summary(records, spot, *, scenario="base", version=EXPOSURE_VERSION):
    """Resumo por métrica (valor, parcial, cobertura OI/contagem, ausências)."""
    return {
        metric: aggregate_exposure(
            records, metric, spot=spot, scenario=scenario, version=version
        )
        for metric in EXPOSURE_SPECS
    }


def _record_key(record):
    return (
        record.get("date"),
        record.get("exp_date") or record.get("expiry"),
        record.get("ticker"),
        record.get("side"),
        finite_number(record.get("strike")),
    )


def combine_views(views):
    """Escolhe uma única origem por campo (informado > recalculado > imputado).

    ``views`` pode ser uma lista de ``{'origin': ..., 'records': [...]}`` ou
    um mapa ``{origin: [records]}``. Para cada contrato e campo, o valor vem
    de uma única origem; nunca há média ou soma entre origens no mesmo campo.
    """
    if isinstance(views, dict):
        normalized_views = [
            {"origin": origin, "records": records}
            for origin, records in views.items()
        ]
    else:
        normalized_views = list(views or [])
    priority = {origin: ORIGIN_PRIORITY.get(origin, 99) for origin in ORIGIN_PRIORITY}
    normalized_views.sort(key=lambda item: priority.get(item.get("origin"), 99))
    combined = {}
    order = []
    fields = (
        "oi", "bid", "ask", "last", "iv", "delta", "gamma", "theta",
        "vega", "vanna", "charm",
    )
    for view in normalized_views:
        origin = view.get("origin") or "unknown"
        for record in view.get("records") or []:
            key = _record_key(record)
            if key not in combined:
                combined[key] = {
                    **record,
                    "field_origins": {},
                    "origin_by_field": {},
                    "combined_from": [],
                }
                order.append(key)
            target = combined[key]
            target["combined_from"].append(origin)
            greeks = record.get("greeks") if isinstance(record.get("greeks"), dict) else {}
            for field in fields:
                if field in ("delta", "gamma", "theta", "vega", "vanna", "charm"):
                    value = greeks.get(field, record.get(field))
                elif field == "iv":
                    value = record.get("iv")
                else:
                    value = record.get(field)
                if value is None:
                    continue
                if target["field_origins"].get(field) is not None:
                    continue
                if field in ("delta", "gamma", "theta", "vega", "vanna", "charm"):
                    target.setdefault("greeks", {})[field] = value
                    target[field] = value
                else:
                    target[field] = value
                target["field_origins"][field] = origin
                target["origin_by_field"][field] = origin
            if not target.get("source_by_field"):
                target["source_by_field"] = dict(record.get("source_by_field") or {})
    return [combined[key] for key in order]


def validate_series_conventions(records, spot=None, rate=0.0, q=0.0,
                                supplier_expectations=None, exercise_style=None):
    """Valida OI, fator de cotação, multiplicador, Vega, Theta e estilo.

    Quando inconclusivo, mantém a unidade original identificada e marca
    ``summable=False`` para impedir soma incompatível. As amostras do
    fornecedor podem ser passadas em ``supplier_expectations`` (por exemplo
    ``{'vega_scale': 'per_unit_vol', 'theta_basis': 'per_calendar_day'}``) ou inferidas
    comparando CSV e Black-Scholes quando há spot/IV/T.
    """
    expectations = dict(supplier_expectations or {})
    oi_values = [finite_number(r.get("oi")) for r in records or []]
    oi_known = [v for v in oi_values if v is not None]
    oi_fractional = any(abs(v - round(v)) > 1e-9 for v in oi_known)
    quote_factor = expectations.get("quote_factor", 1.0)
    multiplier = expectations.get("multiplier", DEFAULT_MULTIPLIER)
    vega_ratios = []
    theta_ratios = []
    spot_value = _safe_float(spot)
    for record in records or []:
        if spot_value is None or not spot_value > 0:
            break
        strike = _safe_float(record.get("strike"))
        iv = _iv_decimal(record.get("iv")) or _iv_decimal(record.get("iv_percent"), percent=True)
        t = _safe_float(record.get("T") if record.get("T") is not None else record.get("t"))
        side = str(record.get("side") or "call").lower()
        if not strike or not iv or not t or t <= 0:
            continue
        greeks = record.get("greeks") if isinstance(record.get("greeks"), dict) else record
        vega_csv = finite_number(greeks.get("vega"))
        theta_csv = finite_number(greeks.get("theta"))
        vega_bs = bs_vega(spot_value, strike, iv, t, rate, q)
        theta_bs = bs_theta_per_day(spot_value, strike, iv, t, side, rate, q, 365.0)
        if vega_csv is not None and vega_bs and vega_bs > 0:
            vega_ratios.append(vega_csv / vega_bs)
        if theta_csv is not None and theta_bs and abs(theta_bs) > 1e-12:
            theta_ratios.append(theta_csv / theta_bs)
    def _near(values, target, tol):
        return values and all(abs(v - target) <= tol * abs(target) for v in values)
    vega_info = {
        "original_unit": "supplier_raw",
        "status": "inconclusive",
        "inferred_unit": None,
        "summable": False,
        "ratio_samples": vega_ratios[:10],
    }
    if expectations.get("vega_scale") in ("per_unit_vol", "per_percentage_point"):
        unit = expectations["vega_scale"]
        vega_info.update(
            inferred_unit=unit,
            status="confirmed_supplier_sample",
            summable=True,
            original_unit=unit,
        )
    elif vega_ratios:
        if _near(vega_ratios, 1.0, 0.15):
            vega_info.update(
                inferred_unit="per_unit_vol",
                status="confirmed_against_bsm",
                summable=True,
                original_unit="per_unit_vol",
            )
        elif _near(vega_ratios, 0.01, 0.15):
            vega_info.update(
                inferred_unit="per_percentage_point",
                status="confirmed_against_bsm",
                summable=True,
                original_unit="per_percentage_point",
            )
    theta_info = {
        "original_unit": "supplier_raw",
        "status": "inconclusive",
        "inferred_unit": None,
        "summable": False,
        "ratio_samples": theta_ratios[:10],
    }
    if expectations.get("theta_basis") in ("per_calendar_day", "per_year"):
        unit = expectations["theta_basis"]
        theta_info.update(
            inferred_unit=unit,
            status="confirmed_supplier_sample",
            summable=True,
            original_unit=unit,
        )
    elif theta_ratios:
        if _near(theta_ratios, 1.0, 0.15):
            theta_info.update(
                inferred_unit="per_calendar_day",
                status="confirmed_against_bsm",
                summable=True,
                original_unit="per_calendar_day",
            )
        elif _near(theta_ratios, 365.0, 0.15):
            theta_info.update(
                inferred_unit="per_year",
                status="confirmed_against_bsm",
                summable=True,
                original_unit="per_year",
            )
    styles = {str(r.get("exercise_style") or "unknown").lower() for r in records or []}
    style = exercise_style or expectations.get("exercise_style")
    if style:
        style_info = {
            "exercise_style": str(style).lower(),
            "status": "declared",
            "allows_exact_european_reset": str(style).lower() == "european",
        }
    elif styles and styles != {"unknown"}:
        style_info = {
            "exercise_style": next(iter(styles)),
            "status": "inferred_from_records",
            "allows_exact_european_reset": styles == {"european"},
        }
    else:
        style_info = {
            "exercise_style": "unknown",
            "status": "unknown",
            "approximate_only": True,
            "allows_exact_european_reset": False,
        }
    warnings = []
    if oi_fractional:
        warnings.append("oi_fracionario_unidade_nao_confirmada")
    if not vega_info["summable"]:
        warnings.append("escala_vega_inconclusiva_soma_bloqueada")
    if not theta_info["summable"]:
        warnings.append("base_theta_inconclusiva_soma_bloqueada")
    if style_info["status"] == "unknown":
        warnings.append("estilo_exercicio_desconhecido_apenas_cenario_aproximado")
    return {
        "oi_unit": {
            "original_unit": "contracts",
            "status": "confirmed_contracts" if oi_known and not oi_fractional else (
                "inconclusive" if oi_fractional else "sem_oi"
            ),
            "summable": not oi_fractional,
            "known_count": len(oi_known),
            "unknown_count": len(oi_values) - len(oi_known),
        },
        "quote_factor": {
            "original_unit": "price_per_share",
            "value": quote_factor,
            "status": "assumed_project_spec",
            "summable": True,
        },
        "multiplier": {
            "original_unit": "contracts",
            "value": multiplier,
            "status": "assumed_project_spec",
            "summable": True,
        },
        "vega_scale": vega_info,
        "theta_basis": theta_info,
        "exercise_style": style_info,
        "warnings": warnings,
    }


def can_sum_metric(validation, metric):
    """Indica se a métrica pode ser somada sob as unidades validadas."""
    key = resolve_metric(metric)
    if key in ("vega_brl_per_pp",):
        return bool(validation.get("vega_scale", {}).get("summable"))
    if key in ("tex_brl_per_day",):
        return bool(validation.get("theta_basis", {}).get("summable"))
    if key in ("gex_brl_per_pct", "dex_shares", "dex_brl"):
        return bool(validation.get("oi_unit", {}).get("summable"))
    return bool(validation.get("oi_unit", {}).get("summable"))


__all__ = [
    "EXPOSURE_VERSION",
    "LEGACY_EXPOSURE_VERSION",
    "EXPOSURE_SPECS",
    "LEGACY_EXPOSURE_SPECS",
    "LEGACY_4D_COMBINATIONS",
    "LEGACY_THRESHOLDS_M",
    "METRIC_ALIASES",
    "OBSERVED",
    "RECALCULATED",
    "IMPUTED",
    "exposure_metadata",
    "resolve_metric",
    "normalize_side_records",
    "normalize_session",
    "signed_quantity",
    "calc_gex_brl_per_pct",
    "calc_dex_shares",
    "calc_dex_brl",
    "calc_vanna_per_pp",
    "calc_vega_brl_per_pp",
    "calc_tex_brl_per_day",
    "calc_cex_shares_per_day",
    "side_exposure_contributions",
    "aggregate_exposure",
    "compact_exposure_summary",
    "combine_views",
    "validate_series_conventions",
    "can_sum_metric",
]
