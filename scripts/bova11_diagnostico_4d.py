#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 — Diagnóstico 4D (GEX + DEX + VEX + TEX)
=================================================
Descreve os 4 sinais agregados de exposição de gregos em uma matriz
condicional de 16 combinações. A leitura é descritiva: não é previsão
de direção, probabilidade, força validada nem recomendação automática
de operações. Unidades, cobertura e limites metodológicos são explícitos.

Uso:
  python3 bova11_diagnostico_4d.py \\
      --data-dir /path/to/data \\
      --output /path/to/output/bova11_diagnostico_4d.html \\
      --ref-date 2026-03-25 \\
      --ref-tag 25mar \\
      --spot-d 188.50 \\
      --spot-d1 187.20

Dependências: Python 3 stdlib apenas
"""

import os
import re
import glob
import sys
import json
import math
import argparse
from datetime import datetime, date
from html import escape

from bova11_shared import (
    calc_dex_components,
    calc_gex_components,
    calc_tex_components,
    calc_vex_components,
    find_profile_roots,
    parse_b3_close_csv,
)
from bova11_ingest import discover_session_files, ingest_session
from bova11_shared import tag_to_iso_nearest
from bova11_exposure_scenarios import static_gex_scenario
from bova11_attribution import attribute_daily, attribution_summary_lines
from bova11_exposures import aggregate_exposure
from bova11_iv_surface import build_iv_surface, bs_greeks, stress_estimated_iv
from bova11_inventory import build_flow_scenario, simulate_inventory_uncertainty
from bova11_expiry_family import matches_expiry_label
from bova11_market_gamma import greek_is_valid, summarize_gamma_profiles, missing_previous_expiries
import bova11_tex_dex_vex as gamma_model
from bova11_exposure_scenarios import ESTIMATED_MIN_COVERAGE

# Thresholds in millions after removal of the legacy contract multiplier.
VEX_HIGH_THRESHOLD_M = 5.0
TEX_HIGH_THRESHOLD_M = 2.0

# Estimativa condicional: mesma convenção legada da matriz, mas separada do
# observado. Abaixo deste piso de cobertura por OI a classificação estimada
# fica indisponível (o valor parcial ainda pode ser exibido como parcial).

_ESTIMATED_METRIC_ORDER = ("gex", "dex", "vex", "tex")
_ESTIMATED_GREEKS = {
    "gex": "gamma",
    "dex": "delta",
    "vex": "vega",
    "tex": "theta",
}
_ESTIMATED_LABELS = {
    "gex": "GEX",
    "dex": "DEX",
    "vex": "VEX",
    "tex": "TEX",
}
_ESTIMATED_UNITS = {
    "gex": "R$ mi por movimento de 1% no spot (call+/put−)",
    "dex": "R$ em delta financeiro (Δ × OI × spot)",
    "vex": "Σ vega × OI na unidade bruta legada",
    "tex": "Σ theta × OI na unidade bruta legada",
}

# ═══════════════════════════════════════════════════════════════
# 1. PARSER B3
# ═══════════════════════════════════════════════════════════════

def _p(raw) -> float:
    """Parser robusto para números no formato brasileiro (B3 CSV)."""
    if not isinstance(raw, str):
        return float(raw) if raw == raw else 0.0
    s = raw.strip().rstrip("%").replace("\r", "")
    if s in ("", "-", "--"):
        return 0.0
    m = 1.0
    if s.endswith("k"):
        m = 1_000
        s = s[:-1]
    elif s.endswith("M"):
        m = 1_000_000
        s = s[:-1]
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s) * m
    except Exception:
        return 0.0


def load_b3(path: str, label: str = "", *, ref_date=None) -> list:
    """Lê CSV B3 (fechamento com Greeks) e retorna lista de dicts por strike."""
    if not label:
        filename = os.path.basename(path)
        match = re.match(r'venc_(.+?)_fechamento__', filename) or re.match(r'venc (.+?) fechamento', filename)
        label = match.group(1).replace('_', ' ') if match else ""
    rows = []
    for parsed in parse_b3_close_csv(path, ref_date=ref_date):
        if not matches_expiry_label(parsed["call_ticker"], parsed["put_ticker"], label):
            continue
        strike = parsed["strike"]
        if strike is None or strike <= 0:
            continue
        validity = {f"{side}_{greek}_valid": greek_is_valid(parsed[f"{side}_{greek}"], greek)
                    for side in ("call", "put") for greek in ("delta", "gamma", "theta", "vega")}
        rows.append({
            **validity,
            "strike": strike,
            **{key: parsed.get(key) for key in (
                "call_ticker", "call_last", "call_oi", "call_delta", "call_gamma",
                "call_theta", "call_vega", "call_iv", "call_trades", "call_bid", "call_ask",
                "put_bid", "put_ask", "put_trades", "put_iv", "put_gamma", "put_delta",
                "put_theta", "put_vega", "put_oi", "put_last", "put_ticker",
            )},
        })
    return rows


def load_volume_csv(path: str, label: str = "") -> dict:
    """Lê CSV de volume B3 e agrega call_vol / put_vol por strike."""
    if not path or not os.path.exists(path):
        return {}

    with open(path, "r", encoding="latin-1") as f:
        lines = f.readlines()

    volume_by_strike = {}
    for line in lines[1:]:
        c = line.strip().replace("\r", "").split(";")
        if len(c) < 10:
            continue
        if label and not matches_expiry_label(c[0], c[10] if len(c) > 10 else "", label):
            continue
        strike = _p(c[5])
        if strike == 0:
            continue
        if strike not in volume_by_strike:
            volume_by_strike[strike] = {"call_vol": 0.0, "put_vol": 0.0}
        volume_by_strike[strike]["call_vol"] += _p(c[1])
        volume_by_strike[strike]["put_vol"]  += _p(c[9])
    return volume_by_strike


# ═══════════════════════════════════════════════════════════════
# 2. DESCOBERTA DE ARQUIVOS
# ═══════════════════════════════════════════════════════════════

def normalize_tag(tag: str) -> str:
    """Remove sufixos pos/pre de uma tag (ex: '25posmar' -> '25mar')."""
    return re.sub(r"(pos|pre)([a-z]{3})$", r"\2", tag.lower())


def discover_expirations(data_dir: str, ref_tag: str) -> dict:
    """
    Retorna {nome_vencimento: filepath} para a tag de referência dada.
    Tenta tanto formato underscore quanto formato com espaços.
    """
    found = {}
    tag = ref_tag.strip()
    norm = normalize_tag(tag)

    # Padrão underscore: venc_6_mar_W1_fechamento__25mar_.csv
    for fp in sorted(glob.glob(os.path.join(data_dir, f"venc_*_fechamento__{tag}_.csv"))):
        m = re.match(r"venc_(.+?)_fechamento__", os.path.basename(fp))
        if m:
            venc = m.group(1).replace("_", " ")
            found[venc] = fp

    # Se não encontrou, tenta tag normalizada (sem pos/pre)
    if not found and norm != tag:
        for fp in sorted(glob.glob(os.path.join(data_dir, f"venc_*_fechamento__{norm}_.csv"))):
            m = re.match(r"venc_(.+?)_fechamento__", os.path.basename(fp))
            if m:
                venc = m.group(1).replace("_", " ")
                found[venc] = fp

    # Padrão com espaços: venc 6 mar W1 fechamento (25mar).csv
    for fp in sorted(glob.glob(os.path.join(data_dir, f"venc * fechamento ({tag}).csv"))):
        m = re.match(r"venc (.+) fechamento \(", os.path.basename(fp))
        if m and m.group(1) not in found:
            found[m.group(1)] = fp

    if not found and norm != tag:
        for fp in sorted(glob.glob(os.path.join(data_dir, f"venc * fechamento ({norm}).csv"))):
            m = re.match(r"venc (.+) fechamento \(", os.path.basename(fp))
            if m and m.group(1) not in found:
                found[m.group(1)] = fp

    return found


_MONTHS = {
    "jan": 1, "fev": 2, "mar": 3, "abr": 4,
    "mai": 5, "jun": 6, "jul": 7, "ago": 8,
    "set": 9, "out": 10, "nov": 11, "dez": 12,
}


def expiry_sort_key(expiry: str) -> tuple:
    """Ordena vencimentos por mês/dia e mantém Mensal após semanais do mesmo dia."""
    m = re.match(r"(\d{1,2})\s+([a-z]{3})", expiry.lower())
    if not m:
        return (99, 99, 99, expiry.lower())
    day = int(m.group(1))
    month = _MONTHS.get(m.group(2), 99)
    monthly_bias = 1 if "mensal" in expiry.lower() else 0
    return (month, day, monthly_bias, expiry.lower())


def discover_expirations_with_volume(data_dir: str, ref_tag: str) -> dict:
    """
    Descobre arquivos de fechamento e volume por vencimento.
    Retorna: {expiry_name: {'close': path_or_none, 'volume': path_or_none}}
    """
    close_files = {}
    volume_files = {}
    norm = normalize_tag(ref_tag)
    tags_to_try = [ref_tag] if ref_tag == norm else [ref_tag, norm]

    for tag in tags_to_try:
        for fp in sorted(glob.glob(os.path.join(data_dir, f"venc_*_fechamento__{tag}_.csv"))):
            m = re.match(r"venc_(.+?)_fechamento__", os.path.basename(fp))
            if m:
                venc = m.group(1).replace("_", " ")
                if venc not in close_files:
                    close_files[venc] = fp

        for fp in sorted(glob.glob(os.path.join(data_dir, f"venc * fechamento ({tag}).csv"))):
            m = re.match(r"venc (.+) fechamento \(", os.path.basename(fp))
            if m and m.group(1) not in close_files:
                close_files[m.group(1)] = fp

        for fp in sorted(glob.glob(os.path.join(data_dir, f"venc_*_fechamento__{tag}_Volume_.csv"))):
            m = re.match(r"venc_(.+?)_fechamento__", os.path.basename(fp))
            if m:
                venc = m.group(1).replace("_", " ")
                if venc not in volume_files:
                    volume_files[venc] = fp

        for fp in sorted(glob.glob(os.path.join(data_dir, f"venc * fechamento ({tag} Volume).csv"))):
            m = re.match(r"venc (.+) fechamento \(", os.path.basename(fp))
            if m and m.group(1) not in volume_files:
                volume_files[m.group(1)] = fp

    expiries = set(close_files) | set(volume_files)
    return {
        expiry: {"close": close_files.get(expiry), "volume": volume_files.get(expiry)}
        for expiry in sorted(expiries, key=expiry_sort_key)
    }


# ═══════════════════════════════════════════════════════════════
# 3. CÁLCULO DOS GREGOS AGREGADOS
# ═══════════════════════════════════════════════════════════════

def calc_greeks(rows: list, spot: float) -> dict:
    """
    Calcula GEX, DEX, VEX, TEX por strike a partir de uma lista de dicts.
    Retorna dict com listas por strike e totais.
    """
    strikes = []
    gex_net_list = []
    dex_net_list = []
    vex_net_list = []
    tex_net_list = []
    gex_call_list = []
    gex_put_list = []
    contributions = {k: {} for k in ("gex", "dex", "vex", "tex")}

    oi_known = all(r[f"{side}_oi"] is not None for r in rows for side in ("call", "put"))
    oi_total = sum(r["call_oi"] + r["put_oi"] for r in rows) if oi_known else None
    coverage = {greek: sum(r[f"{side}_oi"] for r in rows for side in ("call", "put")
                           if r.get(f"{side}_{greek}_valid", r.get(f"{side}_{greek}") is not None)) / oi_total
                if oi_total else 0.0 for greek in ("gamma", "delta", "vega", "theta")}

    for r in rows:
        s = r["strike"]
        c_oi = r["call_oi"]
        p_oi = r["put_oi"]

        gex_call, gex_put, gex_net = calc_gex_components(
            call_gamma=r["call_gamma"],
            put_gamma=r["put_gamma"],
            call_oi=c_oi,
            put_oi=p_oi,
            spot=spot,
        )
        dex_call, dex_put, dex_net = calc_dex_components(
            call_delta=r["call_delta"],
            put_delta=r["put_delta"],
            call_oi=c_oi,
            put_oi=p_oi,
            spot=spot,
        )
        vex_call, vex_put, vex_net = calc_vex_components(
            call_vega=r["call_vega"],
            put_vega=r["put_vega"],
            call_oi=c_oi,
            put_oi=p_oi,
        )
        tex_call, tex_put, tex_net = calc_tex_components(
            call_theta=r["call_theta"],
            put_theta=r["put_theta"],
            call_oi=c_oi,
            put_oi=p_oi,
        )

        for prefix, greek, call, put in (
            ("gex", "gamma", gex_call, gex_put), ("dex", "delta", dex_call, dex_put),
            ("vex", "vega", vex_call, vex_put), ("tex", "theta", tex_call, tex_put),
        ):
            for side, value in (("call", call), ("put", put)):
                key = f"{side}_{greek}"
                if (r[f"{side}_oi"] or 0) > 0 and r.get(key + "_valid", r.get(key) is not None):
                    series = contributions[prefix]
                    series[s] = series.get(s, 0) + value

        strikes.append(s)
        gex_net_list.append(gex_net)
        dex_net_list.append(dex_net)
        vex_net_list.append(vex_net)
        tex_net_list.append(tex_net)
        gex_call_list.append(gex_call)
        gex_put_list.append(gex_put)

    result = {"strikes": strikes, "gex_net": gex_net_list, "dex_net": dex_net_list,
              "vex_net": vex_net_list, "tex_net": tex_net_list,
              "gex_call": gex_call_list, "gex_put": gex_put_list}
    by_strike = {}
    for i, strike in enumerate(strikes):
        values = by_strike.setdefault(strike, {key: 0.0 for key in result if key != "strikes"})
        for key in values:
            values[key] += result[key][i]
    for row in rows:
        values = by_strike[row["strike"]]
        for prefix, greek in (("gex", "gamma"), ("dex", "delta"), ("vex", "vega"), ("tex", "theta")):
            for side in ("call", "put"):
                if row[f"{side}_oi"] is None or (row[f"{side}_oi"] > 0 and not row.get(f"{side}_{greek}_valid", row.get(f"{side}_{greek}") is not None)):
                    values[f"{prefix}_net"] = None
                    if prefix == "gex":
                        values[f"gex_{side}"] = None
    sorted_strikes = sorted(by_strike)
    return {"strikes": sorted_strikes, "coverage": coverage, "oi_total": oi_total,
            "contributions": {key: [series.get(k) for k in sorted_strikes]
                              for key, series in contributions.items()},
            **{key: [by_strike[strike][key] for strike in sorted_strikes] for key in result if key != "strikes"}}


def find_gamma_flip(strikes: list, gex_net: list) -> float:
    """Find an actual crossing in a supplied spot profile; no fallback strike."""
    roots = find_profile_roots([{"spot": spot, "gex_net": value} for spot, value in zip(strikes, gex_net)])
    return roots[0] if roots else None


def fmt_m(value: float) -> str:
    """Formata um valor em M ou B com 2 casas decimais."""
    if value is None:
        return "N/A"
    if abs(value) >= 1000:
        return f"{value / 1000:.2f}B"
    return f"{value:.2f}M"


# ═══════════════════════════════════════════════════════════════
# 4. MATRIZ DE CENÁRIOS
# ═══════════════════════════════════════════════════════════════

# Matriz descritiva: as chaves de sinal e os números 1..16 são preservados
# por compatibilidade. Os textos não atribuem direção, força, probabilidade
# nem sugerem operações.
_SCENARIO_ORDER = [
    ("SHORT", "POS", "ALTO", "ALTO"),
    ("SHORT", "POS", "ALTO", "BAIXO"),
    ("SHORT", "POS", "BAIXO", "ALTO"),
    ("SHORT", "POS", "BAIXO", "BAIXO"),
    ("SHORT", "NEG", "ALTO", "ALTO"),
    ("SHORT", "NEG", "ALTO", "BAIXO"),
    ("SHORT", "NEG", "BAIXO", "ALTO"),
    ("SHORT", "NEG", "BAIXO", "BAIXO"),
    ("LONG", "POS", "ALTO", "ALTO"),
    ("LONG", "POS", "ALTO", "BAIXO"),
    ("LONG", "POS", "BAIXO", "ALTO"),
    ("LONG", "POS", "BAIXO", "BAIXO"),
    ("LONG", "NEG", "ALTO", "ALTO"),
    ("LONG", "NEG", "ALTO", "BAIXO"),
    ("LONG", "NEG", "BAIXO", "ALTO"),
    ("LONG", "NEG", "BAIXO", "BAIXO"),
]

SCENARIOS = {}
INTERPRETACOES = {}
for _idx, _key in enumerate(_SCENARIO_ORDER, start=1):
    _sg, _sd, _sv, _st = _key
    _gex_txt = "GEX positivo" if _sg == "LONG" else "GEX negativo"
    _dex_txt = "DEX positivo" if _sd == "POS" else "DEX negativo"
    _vex_txt = "VEX acima do corte" if _sv == "ALTO" else "VEX abaixo do corte"
    _tex_txt = "TEX acima do corte" if _st == "ALTO" else "TEX abaixo do corte"
    _label = f"{_gex_txt} · {_dex_txt} · {_vex_txt} · {_tex_txt}"
    _reading = (
        f"Sinais observados: {_gex_txt.lower()}, {_dex_txt.lower()}, "
        f"{_vex_txt.lower()} e {_tex_txt.lower()}. Leitura condicional da "
        "exposição agregada modelada; não atribui direção, força, probabilidade "
        "nem posição de participantes."
    )
    SCENARIOS[_key] = (
        _idx,
        _label,
        _reading,
        "Cortes fixos de VEX/TEX; convenção modelada call+/put−, não observada.",
    )
    INTERPRETACOES[_idx] = (
        "Combinação descritiva dos quatro sinais observados nos gregos agregados. "
        "Não constitui previsão de direção, faixa ou recomendação automática; "
        "unidades, cobertura e cortes devem ser conferidos antes de qualquer leitura."
    )

INTERPRETACOES[5] += (
    " A auditoria de 17/12/2026 registrou esta combinação em 22 de 52 "
    "reconstruções restritas (15 quedas, 7 altas, nenhuma queda ≥ 2%); "
    "não há base para tratá-la como alerta de queda extrema."
)

# Frequência histórica apenas quando documentada; não inventar valores para
# as demais combinações.
DOCUMENTED_SCENARIO_FREQUENCY = {
    5: ("22/52 reconstruções restritas (15 quedas, 7 altas; nenhuma queda ≥ 2%); "
        "26 alertas na amostra ampla (15 quedas)."),
}
DEFAULT_SCENARIO_FREQUENCY = "Não documentada na auditoria de 17/12/2026."


def determine_signals(total_gex: float, total_dex: float, total_vex: float, total_tex: float):
    """Determina os 4 sinais binários a partir dos totais em M."""
    if any(value is None for value in (total_gex, total_dex, total_vex, total_tex)) or total_gex == 0 or total_dex == 0:
        return ("N/A", "N/A", "N/A", "N/A")
    sig_gex = "LONG"  if total_gex > 0 else "SHORT"
    sig_dex = "POS"   if total_dex > 0 else "NEG"
    sig_vex = "ALTO"  if abs(total_vex) > VEX_HIGH_THRESHOLD_M else "BAIXO"
    sig_tex = "ALTO"  if abs(total_tex) > TEX_HIGH_THRESHOLD_M else "BAIXO"
    return sig_gex, sig_dex, sig_vex, sig_tex


def determine_force(sig_gex, sig_dex, sig_vex, sig_tex) -> str:
    """Legado mantido por compatibilidade de API; força não é validada nem exibida.

    A auditoria de 17/12/2026 encontrou o máximo dos dois placares em 117 de 117
    reconstruções restritas. A função só deve voltar à apresentação após
    validação em dados posteriores.
    """
    bullish = sum([
        sig_gex == "SHORT",
        sig_dex == "POS",
        sig_vex == "ALTO",
        sig_tex == "ALTO",
    ])
    bearish = sum([
        sig_gex == "SHORT",
        sig_dex == "NEG",
        sig_vex == "ALTO",
        sig_tex == "ALTO",
    ])
    score = max(bullish, bearish)
    if score >= 3:
        return "FORTE"
    elif score >= 2:
        return "MODERADO"
    else:
        return "LEVE"


def fmt_qty(value: float) -> str:
    """Formata OI / volume em unidades compactas."""
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs(value) >= 1_000:
        return f"{value / 1_000:.1f}k"
    return f"{value:.0f}"


def _mid_price(bid: float, ask: float, last: float = 0.0) -> float:
    if bid > 0 and ask > 0:
        return (bid + ask) / 2.0
    if ask > 0:
        return ask
    if bid > 0:
        return bid
    return last if last > 0 else 0.0


def _trade_price(row: dict, option_type: str, action: str) -> float:
    bid = row.get(f"{option_type}_bid", 0.0)
    ask = row.get(f"{option_type}_ask", 0.0)
    last = row.get(f"{option_type}_last", 0.0)
    if action == "buy" and ask > 0:
        return ask
    if action == "sell" and bid > 0:
        return bid
    return _mid_price(bid, ask, last)


def _spread_ratio(row: dict, option_type: str) -> float:
    bid = row.get(f"{option_type}_bid", 0.0)
    ask = row.get(f"{option_type}_ask", 0.0)
    last = row.get(f"{option_type}_last", 0.0)
    mid = _mid_price(bid, ask, last)
    if mid <= 0:
        return 1.0
    return max(ask - bid, 0.0) / mid


def _option_volume(expiry: dict, strike: float, option_type: str) -> float:
    return expiry.get("volume", {}).get(strike, {}).get(f"{option_type}_vol", 0.0)


def _option_liquidity(expiry: dict, strike: float, option_type: str) -> float:
    row = expiry["rows"].get(strike)
    if not row:
        return -1e9

    price = _trade_price(row, option_type, "buy")
    if price <= 0:
        return -1e9

    oi = row.get(f"{option_type}_oi", 0.0)
    vol = _option_volume(expiry, strike, option_type)
    trades = row.get(f"{option_type}_trades", 0.0)
    spread_penalty = 6.0 * _spread_ratio(row, option_type)

    score = math.log1p(max(oi, 0.0))
    score += 0.70 * math.log1p(max(vol, 0.0))
    score += 0.25 * math.log1p(max(trades, 0.0))
    score -= spread_penalty

    if row.get(f"{option_type}_bid", 0.0) <= 0:
        score -= 0.5
    if row.get(f"{option_type}_ask", 0.0) <= 0:
        score -= 0.5
    return score


def _execution_row_score(row: dict) -> float:
    """Escolhe a linha mais operável quando um strike aparece duplicado."""
    score = row.get("call_oi", 0.0) + row.get("put_oi", 0.0)
    score += 250.0 * (row.get("call_trades", 0.0) + row.get("put_trades", 0.0))
    score += 50_000.0 if _mid_price(row.get("call_bid", 0.0), row.get("call_ask", 0.0), row.get("call_last", 0.0)) > 0 else 0.0
    score += 50_000.0 if _mid_price(row.get("put_bid", 0.0), row.get("put_ask", 0.0), row.get("put_last", 0.0)) > 0 else 0.0
    return score


def _collapse_rows_for_execution(rows: list) -> dict:
    best_rows = {}
    for row in rows:
        # Unknown liquidity or prices cannot support an execution suggestion.
        if any(row.get(f"{side}_{field}", 0.0) is None
               for side in ("call", "put") for field in ("oi", "trades", "bid", "ask", "last")):
            continue
        strike = row["strike"]
        score = _execution_row_score(row)
        current = best_rows.get(strike)
        if current is None or score > current["_score"]:
            picked = dict(row)
            picked["_score"] = score
            best_rows[strike] = picked
    return {
        strike: {k: v for k, v in row.items() if k != "_score"}
        for strike, row in best_rows.items()
    }


def _infer_strike_step(strikes: list) -> float:
    ordered = sorted(set(strikes))
    diffs = [b - a for a, b in zip(ordered, ordered[1:]) if (b - a) > 0]
    return min(diffs) if diffs else 1.0


def _parse_expiry_date(expiry_name: str, ref_date: str):
    ref_dt = datetime.strptime(ref_date, "%Y-%m-%d").date()
    m = re.match(r"(\d{1,2})\s+([a-z]{3})", expiry_name.lower())
    if not m:
        return None

    day = int(m.group(1))
    month = _MONTHS.get(m.group(2))
    if not month:
        return None

    year = ref_dt.year
    expiry_dt = date(year, month, day)
    if expiry_dt < ref_dt and (ref_dt.month - month) > 6:
        expiry_dt = date(year + 1, month, day)
    return expiry_dt


def _build_expiry_market(expiry_name: str, close_rows: list, volume_by_strike: dict, ref_date: str) -> dict:
    rows = _collapse_rows_for_execution(close_rows)
    strikes = sorted(rows.keys())
    expiry_dt = _parse_expiry_date(expiry_name, ref_date)
    ref_dt = datetime.strptime(ref_date, "%Y-%m-%d").date()
    dte = (expiry_dt - ref_dt).days if expiry_dt else None
    return {
        "expiry": expiry_name,
        "expiry_date": expiry_dt,
        "dte": dte,
        "is_monthly": "mensal" in expiry_name.lower(),
        "rows": rows,
        "volume": volume_by_strike or {},
        "strikes": strikes,
        "step": _infer_strike_step(strikes),
    }


def _expiry_bonus(expiry: dict, strategy_name: str) -> float:
    dte = expiry.get("dte")
    if dte is None:
        return 0.0

    if strategy_name in ("Broken Wing Butterfly", "Box de 3 Pontas"):
        target, width = 16.0, 10.0
    elif strategy_name in ("Compra de Straddle", "Compra de Call", "Compra de Put"):
        target, width = 12.0, 8.0
    elif strategy_name in ("Collar de Alta", "Collar de Baixa", "Venda Coberta", "Venda de Put"):
        target, width = 18.0, 12.0
    else:
        target, width = 14.0, 10.0

    score = 1.8 - abs(dte - target) / width
    if dte <= 1:
        score -= 2.5
    elif dte < 5:
        score -= 0.8
    elif dte > 45:
        score -= 0.6

    if expiry.get("is_monthly"):
        score += 0.25
    return score


def _make_leg(expiry: dict, strike: float, option_type: str, action: str, qty: int = 1) -> dict:
    row = expiry["rows"][strike]
    return {
        "action": action,
        "qty": qty,
        "option_type": "Call" if option_type == "call" else "Put",
        "strike": strike,
        "ticker": row.get(f"{option_type}_ticker", ""),
        "price": _trade_price(row, option_type, action),
        "oi": row.get(f"{option_type}_oi", 0.0),
        "volume": _option_volume(expiry, strike, option_type),
        "delta": row.get(f"{option_type}_delta", 0.0),
    }


def _net_premium(legs: list) -> float:
    total = 0.0
    for leg in legs:
        total += leg["qty"] * leg["price"] * (1.0 if leg["action"] == "buy" else -1.0)
    return total


def _premium_text(value: float) -> str:
    per_structure = abs(value) * 100.0
    if abs(value) < 0.005:
        return "Estrutura praticamente a zero: R$ 0.00/cota (~R$ 0 por 100 cotas)"
    if value < 0:
        return f"Recebe crédito de R$ {abs(value):.2f}/cota (~R$ {per_structure:.0f} por 100 cotas)"
    return f"Paga débito de R$ {value:.2f}/cota (~R$ {per_structure:.0f} por 100 cotas)"


def _strategy_result(title: str, expiry: dict, legs: list, model: str, why: str, risk: str = "") -> dict:
    net = _net_premium(legs)
    return {
        "title": title,
        "expiry": expiry["expiry"],
        "dte": expiry.get("dte"),
        "legs": legs,
        "net_premium": net,
        "premium_text": _premium_text(net),
        "model": model,
        "why": why,
        "risk": risk,
    }


def suggest_buy_call(expiries: list, spot: float):
    best = None
    for expiry in expiries:
        step = expiry["step"]
        for strike in expiry["strikes"]:
            row = expiry["rows"][strike]
            delta = row.get("call_delta", 0.0)
            price = _trade_price(row, "call", "buy")
            if price <= 0 or delta <= 0:
                continue
            if strike < spot - 2 * step or strike > spot + 8 * step:
                continue

            score = _option_liquidity(expiry, strike, "call") + _expiry_bonus(expiry, "Compra de Call")
            score -= abs(delta - 0.45) * 7.0
            score -= abs(strike - spot) * 0.22

            if best is None or score > best["score"]:
                best = {
                    "score": score,
                    "result": _strategy_result(
                        "Compra de Call",
                        expiry,
                        [_make_leg(expiry, strike, "call", "buy")],
                        "Call comprada com delta-alvo perto de 0.45.",
                        "Escolhida pela combinação entre delta, liquidez, spread e proximidade do spot.",
                        "Estratégia de débito simples; sofre com theta se o movimento não vier.",
                    ),
                }
    return best["result"] if best else None


def suggest_buy_put(expiries: list, spot: float):
    best = None
    for expiry in expiries:
        step = expiry["step"]
        for strike in expiry["strikes"]:
            row = expiry["rows"][strike]
            delta = abs(row.get("put_delta", 0.0))
            price = _trade_price(row, "put", "buy")
            if price <= 0 or delta <= 0:
                continue
            if strike < spot - 8 * step or strike > spot + 2 * step:
                continue

            score = _option_liquidity(expiry, strike, "put") + _expiry_bonus(expiry, "Compra de Put")
            score -= abs(delta - 0.45) * 7.0
            score -= abs(strike - spot) * 0.22

            if best is None or score > best["score"]:
                best = {
                    "score": score,
                    "result": _strategy_result(
                        "Compra de Put",
                        expiry,
                        [_make_leg(expiry, strike, "put", "buy")],
                        "Put comprada com delta-alvo perto de 0.45.",
                        "Escolhida pela combinação entre proteção direcional, liquidez e preço de execução.",
                        "Estratégia de débito simples; sofre com theta se a queda não acelerar.",
                    ),
                }
    return best["result"] if best else None


def suggest_buy_straddle(expiries: list, spot: float):
    best = None
    for expiry in expiries:
        step = expiry["step"]
        for strike in expiry["strikes"]:
            row = expiry["rows"][strike]
            call_price = _trade_price(row, "call", "buy")
            put_price = _trade_price(row, "put", "buy")
            if call_price <= 0 or put_price <= 0:
                continue
            if abs(strike - spot) > 2.0 * step:
                continue

            score = _option_liquidity(expiry, strike, "call")
            score += _option_liquidity(expiry, strike, "put")
            score += _expiry_bonus(expiry, "Compra de Straddle")
            score -= abs(strike - spot) * 0.45

            if best is None or score > best["score"]:
                best = {
                    "score": score,
                    "result": _strategy_result(
                        "Compra de Straddle",
                        expiry,
                        [
                            _make_leg(expiry, strike, "call", "buy"),
                            _make_leg(expiry, strike, "put", "buy"),
                        ],
                        "Straddle comprado no strike mais próximo do spot.",
                        "Escolhido pelo melhor equilíbrio entre ATM, liquidez dos dois lados e DTE intermediário.",
                        "Compra direta de volatilidade; theta e IV são fatores críticos.",
                    ),
                }
    return best["result"] if best else None


def suggest_sell_put(expiries: list, spot: float):
    best = None
    for expiry in expiries:
        step = expiry["step"]
        for strike in expiry["strikes"]:
            row = expiry["rows"][strike]
            credit = _trade_price(row, "put", "sell")
            delta = abs(row.get("put_delta", 0.0))
            if credit <= 0 or delta <= 0 or strike >= spot:
                continue
            if strike < spot - 10 * step:
                continue

            score = _option_liquidity(expiry, strike, "put") + _expiry_bonus(expiry, "Venda de Put")
            score -= abs(delta - 0.25) * 8.0
            score -= abs(strike - (spot - 4 * step)) * 0.12
            score += min(credit, 2.0) * 0.18

            if best is None or score > best["score"]:
                best = {
                    "score": score,
                    "result": _strategy_result(
                        "Venda de Put",
                        expiry,
                        [_make_leg(expiry, strike, "put", "sell")],
                        "Put vendida OTM com delta-alvo perto de 0.25.",
                        "Escolhida por liquidez, crédito recebido e distância razoável do spot.",
                        "Exige margem e tolerância a ser exercido abaixo do strike.",
                    ),
                }
    return best["result"] if best else None


def suggest_box_3_pontas(expiries: list, spot: float, gamma_flip: float):
    """
    Convenção do modelo:
      +1 Call ATM/levemente OTM
      -1 Call OTM
      -1 Put OTM
    """
    best = None
    for expiry in expiries:
        step = expiry["step"]
        target_put = min(gamma_flip - step, spot - 3 * step) if gamma_flip else (spot - 3 * step)
        for put_strike in expiry["strikes"]:
            if put_strike >= spot or put_strike < spot - 10 * step:
                continue
            put_row = expiry["rows"][put_strike]
            put_delta = abs(put_row.get("put_delta", 0.0))
            put_credit = _trade_price(put_row, "put", "sell")
            if put_credit <= 0 or not (0.15 <= put_delta <= 0.40):
                continue

            for call_long in expiry["strikes"]:
                if call_long <= put_strike or call_long < spot - 2 * step or call_long > spot + 3 * step:
                    continue
                row_long = expiry["rows"][call_long]
                call_long_delta = row_long.get("call_delta", 0.0)
                long_price = _trade_price(row_long, "call", "buy")
                if long_price <= 0 or not (0.35 <= call_long_delta <= 0.65):
                    continue

                for call_short in expiry["strikes"]:
                    if call_short <= call_long or call_short < spot + 2 * step or call_short > spot + 10 * step:
                        continue
                    row_short = expiry["rows"][call_short]
                    call_short_delta = row_short.get("call_delta", 0.0)
                    short_credit = _trade_price(row_short, "call", "sell")
                    if short_credit <= 0 or not (0.15 <= call_short_delta <= 0.40):
                        continue

                    legs = [
                        _make_leg(expiry, call_long, "call", "buy"),
                        _make_leg(expiry, call_short, "call", "sell"),
                        _make_leg(expiry, put_strike, "put", "sell"),
                    ]
                    net = _net_premium(legs)

                    score = _option_liquidity(expiry, put_strike, "put")
                    score += _option_liquidity(expiry, call_long, "call")
                    score += _option_liquidity(expiry, call_short, "call")
                    score += _expiry_bonus(expiry, "Box de 3 Pontas")
                    score -= abs(put_delta - 0.28) * 6.0
                    score -= abs(call_long_delta - 0.50) * 6.0
                    score -= abs(call_short_delta - 0.30) * 6.0
                    score -= abs(call_long - spot) * 0.18
                    score -= abs(put_strike - target_put) * 0.08
                    score += 0.40 if net <= 0 else -0.35 * net

                    if best is None or score > best["score"]:
                        best = {
                            "score": score,
                            "result": _strategy_result(
                                "Box de 3 Pontas",
                                expiry,
                                legs,
                                "Convenção do modelo: +1 Call ATM/OTM, -1 Call OTM e -1 Put OTM para baratear a alta.",
                                "Montada com base em delta-alvo, liquidez e strikes em torno do spot e do gamma flip.",
                                "Inclui put vendida descoberta; exige margem e controle de risco.",
                            ),
                        }
    return best["result"] if best else None


def suggest_broken_wing_butterfly(expiries: list, spot: float, bullish: bool = True):
    best = None
    for expiry in expiries:
        step = expiry["step"]
        for k1 in expiry["strikes"]:
            if bullish:
                if k1 < spot - 3 * step or k1 > spot + 6 * step:
                    continue
                row1 = expiry["rows"][k1]
                d1 = row1.get("call_delta", 0.0)
                if not (0.30 <= d1 <= 0.60):
                    continue
            else:
                if k1 > spot + 3 * step or k1 < spot - 6 * step:
                    continue
                row1 = expiry["rows"][k1]
                d1 = abs(row1.get("put_delta", 0.0))
                if not (0.30 <= d1 <= 0.60):
                    continue

            for k2 in expiry["strikes"]:
                if bullish:
                    if k2 <= k1:
                        continue
                else:
                    if k2 >= k1:
                        continue

                w1 = abs(k2 - k1)
                if w1 < step or w1 > 4 * step:
                    continue

                row2 = expiry["rows"][k2]
                d2 = row2.get("call_delta", 0.0) if bullish else abs(row2.get("put_delta", 0.0))
                if not (0.18 <= d2 <= 0.45):
                    continue

                for k3 in expiry["strikes"]:
                    if bullish:
                        if k3 <= k2:
                            continue
                    else:
                        if k3 >= k2:
                            continue

                    w2 = abs(k3 - k2)
                    if w2 <= w1 or w2 > 8 * step:
                        continue

                    row3 = expiry["rows"][k3]
                    d3 = row3.get("call_delta", 0.0) if bullish else abs(row3.get("put_delta", 0.0))
                    if not (0.08 <= d3 <= 0.30):
                        continue

                    option_type = "call" if bullish else "put"
                    legs = [
                        _make_leg(expiry, k1, option_type, "buy"),
                        _make_leg(expiry, k2, option_type, "sell", qty=2),
                        _make_leg(expiry, k3, option_type, "buy"),
                    ]
                    net = _net_premium(legs)

                    score = _option_liquidity(expiry, k1, option_type)
                    score += 1.2 * _option_liquidity(expiry, k2, option_type)
                    score += _option_liquidity(expiry, k3, option_type)
                    score += _expiry_bonus(expiry, "Broken Wing Butterfly")
                    score -= abs(d1 - 0.45) * 6.0
                    score -= abs(d2 - 0.34) * 7.0
                    score -= abs(d3 - 0.20) * 5.0
                    score += 0.35 if net <= 0.20 else -0.30 * max(net, 0.0)

                    if best is None or score > best["score"]:
                        label = "Broken Wing Butterfly"
                        note = "Borboleta assimétrica montada com 1 compra, 2 vendas no miolo e 1 compra na asa longa."
                        if bullish:
                            risk = "Estrutura de alta com risco definido e custo reduzido pela venda dupla no strike central."
                        else:
                            risk = "Estrutura de baixa com risco definido e custo reduzido pela venda dupla no strike central."
                        best = {
                            "score": score,
                            "result": _strategy_result(
                                label,
                                expiry,
                                legs,
                                note,
                                "Escolhida por delta-alvo, assimetria de asa e liquidez do miolo da borboleta.",
                                risk,
                            ),
                        }
    return best["result"] if best else None


def suggest_collar(expiries: list, spot: float, aggressive: bool):
    best = None
    title = "Collar de Alta" if aggressive else "Collar de Baixa"
    put_target = 0.22 if aggressive else 0.35
    call_target = 0.20 if aggressive else 0.28

    for expiry in expiries:
        step = expiry["step"]
        for put_strike in expiry["strikes"]:
            if put_strike >= spot or put_strike < spot - 10 * step:
                continue
            put_row = expiry["rows"][put_strike]
            put_delta = abs(put_row.get("put_delta", 0.0))
            if not (0.10 <= put_delta <= 0.50):
                continue

            for call_strike in expiry["strikes"]:
                if call_strike <= spot or call_strike > spot + 10 * step:
                    continue
                call_row = expiry["rows"][call_strike]
                call_delta = call_row.get("call_delta", 0.0)
                if not (0.10 <= call_delta <= 0.45):
                    continue

                legs = [
                    _make_leg(expiry, put_strike, "put", "buy"),
                    _make_leg(expiry, call_strike, "call", "sell"),
                ]
                net = _net_premium(legs)

                score = _option_liquidity(expiry, put_strike, "put")
                score += _option_liquidity(expiry, call_strike, "call")
                score += _expiry_bonus(expiry, title)
                score -= abs(put_delta - put_target) * 7.0
                score -= abs(call_delta - call_target) * 7.0
                score += 0.20 if net <= 0.20 else -0.20 * max(net, 0.0)

                if best is None or score > best["score"]:
                    best = {
                        "score": score,
                        "result": _strategy_result(
                            title,
                            expiry,
                            legs,
                            "Assume 100 cotas de BOVA11 em carteira para proteção via collar.",
                            "Montado para equilibrar hedge, upside residual e custo total da proteção.",
                            "Estratégia coberta; limita parte da alta em troca de proteção ou redução de custo.",
                        ),
                    }
    return best["result"] if best else None


def suggest_covered_call(expiries: list, spot: float):
    best = None
    for expiry in expiries:
        step = expiry["step"]
        for strike in expiry["strikes"]:
            if strike <= spot or strike > spot + 10 * step:
                continue
            row = expiry["rows"][strike]
            credit = _trade_price(row, "call", "sell")
            delta = row.get("call_delta", 0.0)
            if credit <= 0 or not (0.10 <= delta <= 0.40):
                continue

            score = _option_liquidity(expiry, strike, "call") + _expiry_bonus(expiry, "Venda Coberta")
            score -= abs(delta - 0.22) * 7.0
            score += min(credit, 2.0) * 0.15

            if best is None or score > best["score"]:
                best = {
                    "score": score,
                    "result": _strategy_result(
                        "Venda Coberta",
                        expiry,
                        [_make_leg(expiry, strike, "call", "sell")],
                        "Assume 100 cotas de BOVA11 em carteira para cobrir a call vendida.",
                        "Call escolhida por liquidez, delta moderado e crédito interessante sobre o spot atual.",
                        "Estratégia de renda com upside limitado acima do strike vendido.",
                    ),
                }
    return best["result"] if best else None


def generate_strategy_suggestions(estrutura: str, expiries: list, spot: float, gamma_flip: float, sig_dex: str) -> list:
    strategy_names = [item.strip() for item in estrutura.split(",") if item.strip()]
    suggestions = []

    for name in strategy_names:
        suggestion = None
        if name == "Compra de Call":
            suggestion = suggest_buy_call(expiries, spot)
        elif name == "Compra de Put":
            suggestion = suggest_buy_put(expiries, spot)
        elif name == "Compra de Straddle":
            suggestion = suggest_buy_straddle(expiries, spot)
        elif name == "Venda de Put":
            suggestion = suggest_sell_put(expiries, spot)
        elif name == "Box de 3 Pontas":
            suggestion = suggest_box_3_pontas(expiries, spot, gamma_flip)
        elif name == "Broken Wing Butterfly":
            suggestion = suggest_broken_wing_butterfly(expiries, spot, bullish=(sig_dex == "POS"))
        elif name == "Collar de Alta":
            suggestion = suggest_collar(expiries, spot, aggressive=True)
        elif name == "Collar de Baixa":
            suggestion = suggest_collar(expiries, spot, aggressive=False)
        elif name == "Venda Coberta":
            suggestion = suggest_covered_call(expiries, spot)

        if suggestion:
            suggestions.append(suggestion)

    return suggestions


def render_strategy_suggestions_html(suggestions: list) -> str:
    if not suggestions:
        return ""

    cards = []
    for suggestion in suggestions:
        legs_html = []
        for leg in suggestion["legs"]:
            verb = "Compra" if leg["action"] == "buy" else "Venda"
            details = [f"@ R$ {leg['price']:.2f}"]
            if leg.get("ticker"):
                details.append(escape(leg["ticker"]))
            if leg.get("delta"):
                details.append(f"Δ {leg['delta']:+.2f}")
            if leg.get("oi", 0.0) > 0:
                details.append(f"OI {fmt_qty(leg['oi'])}")
            if leg.get("volume", 0.0) > 0:
                details.append(f"Vol {fmt_qty(leg['volume'])}")

            legs_html.append(
                f"<li><strong>{verb} {leg['qty']} {leg['option_type']} {leg['strike']:.0f}</strong>"
                f"<span>{' | '.join(details)}</span></li>"
            )

        dte_label = f"{suggestion['dte']} DTE" if suggestion.get("dte") is not None else "DTE n/d"
        premium_class = "credit" if suggestion["net_premium"] < 0 else "debit"
        risk_html = f'<div class="suggest-risk">{escape(suggestion["risk"])}</div>' if suggestion.get("risk") else ""

        cards.append(
            f"""
            <div class="suggest-card">
              <div class="suggest-top">
                <div>
                  <div class="suggest-name">{escape(suggestion['title'])}</div>
                  <div class="suggest-meta">{escape(suggestion['expiry'])} &middot; {escape(dte_label)}</div>
                </div>
                <span class="badge-sm blue">STRIKES</span>
              </div>
              <div class="suggest-model">{escape(suggestion['model'])}</div>
              <ul class="suggest-legs">
                {''.join(legs_html)}
              </ul>
              <div class="suggest-premium {premium_class}">{escape(suggestion['premium_text'])}</div>
              <div class="suggest-why">{escape(suggestion['why'])}</div>
              {risk_html}
            </div>
            """
        )

    return f"""
    <div class="section-title">Sugestão de Strikes</div>
    <div class="suggestions-grid">
      {''.join(cards)}
    </div>
    """


# ═══════════════════════════════════════════════════════════════
# 5. GERAÇÃO DO HTML
# ═══════════════════════════════════════════════════════════════

def _fmt_br(value, decimals: int = 2, signed: bool = False) -> str:
    """Formata número em pt-BR com vírgula decimal e sinal explícito opcional."""
    if value is None:
        return "N/A"
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "N/A"
    if not math.isfinite(numeric):
        return "N/A"
    if signed and numeric != 0:
        raw = f"{numeric:+.{decimals}f}"
    else:
        raw = f"{numeric:.{decimals}f}"
    return raw.replace(".", ",")


def _fmt_exposure_br(value_m) -> str:
    """Formata exposição em milhões (entrada) como mi/bi em pt-BR com sinal."""
    if value_m is None:
        return "N/A"
    try:
        numeric = float(value_m)
    except (TypeError, ValueError):
        return "N/A"
    if not math.isfinite(numeric):
        return "N/A"
    if abs(numeric) >= 1000:
        return f"{_fmt_br(numeric / 1000, 2, True)} bi"
    return f"{_fmt_br(numeric, 2, True)} mi"


def _fmt_pct_br(value) -> str:
    if value is None:
        return "N/A"
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "N/A"
    if not math.isfinite(numeric):
        return "N/A"
    return f"{_fmt_br(numeric * 100, 1, False)}%"


def _cumulative_values(values: list) -> list:
    acc = 0.0
    out = []
    for value in values:
        if value is None or acc is None:
            acc = None
            out.append(None)
        else:
            acc += float(value)
            out.append(round(acc, 4))
    return out


def _series_summary(strikes: list, values: list, unit_label: str) -> str:
    valid = [(strike, value) for strike, value in zip(strikes, values)
             if value is not None and math.isfinite(float(value))]
    if not valid:
        return f"Sem valores válidos para resumir. Unidade: {unit_label}."
    min_s, min_v = min(valid, key=lambda item: item[1])
    max_s, max_v = max(valid, key=lambda item: item[1])
    peak_s, peak_v = max(valid, key=lambda item: abs(item[1]))
    return (
        f"{len(valid)} de {len(strikes)} strikes com valor válido. "
        f"Mínimo {_fmt_br(min_v, 2, True)} em {_fmt_br(min_s, 0)}; "
        f"máximo {_fmt_br(max_v, 2, True)} em {_fmt_br(max_s, 0)}; "
        f"maior magnitude {_fmt_br(peak_v, 2, True)} em {_fmt_br(peak_s, 0)}. "
        f"Unidade: {unit_label}."
    )


def _signal_display(kind: str, value: str) -> str:
    if value in ("N/A", None, "—"):
        return "N/A"
    if kind in ("gex", "dex"):
        if value in ("LONG", "POS"):
            return "Positivo (+)"
        if value in ("SHORT", "NEG"):
            return "Negativo (−)"
    if kind in ("vex", "tex"):
        return "Acima do corte" if value == "ALTO" else "Abaixo do corte"
    return str(value)


def _matrix_badge(kind: str, value: str) -> str:
    if kind == "gex":
        cls = "green" if value == "LONG" else "red"
        text = "Positivo (+)" if value == "LONG" else "Negativo (−)"
    elif kind == "dex":
        cls = "green" if value == "POS" else "red"
        text = "Positivo (+)" if value == "POS" else "Negativo (−)"
    else:
        cls = "amber" if value == "ALTO" else "blue"
        text = "≥ corte" if value == "ALTO" else "< corte"
    return f'<span class="badge-sm {cls}">{text}</span>'


def observed_detail(chains, spot, incomplete):
    """Atribuição estática, mantendo spot e gregas informadas fixos."""
    data = static_gex_scenario(chains, spot)
    entries = data["per_expiry"].values()
    if incomplete or data["partial"]:
        known = sum(e["n_legs"] - e["n_missing"] for e in entries)
        partial = sum(e["partial_net"] if e["partial"] else e["net"] for e in entries)
        return ('<p class="method-note">GEX observado parcial · contribuição conhecida '
                f'{_fmt_exposure_br(partial / 1e6) if known else "N/A"}. '
                'Compensação e impacto dos vencimentos indisponíveis por cobertura incompleta.</p>')
    net, gross = data["net"], data["gross"]
    compensation = _fmt_br(data["compensation_pct"]) + "%" if gross else "N/A"
    parts = [(e["label"], e["net"], e["gross"]) for e in entries]
    items = "".join(
        f'<div class="coverage-item"><div class="coverage-label">Sem {escape(label)}</div>'
        f'<div class="coverage-value">{_fmt_exposure_br((net - value) / 1e6)}</div>'
        f'<div class="sub">{_fmt_pct_br(amount / gross if gross else None)} do bruto removido</div></div>'
        for label, value, amount in parts
    )
    return f"""
    <section class="coverage-card">
      <div class="card-title">GEX sem cada vencimento · R$ por 1% de movimento</div>
      <p>GEX bruto {_fmt_exposure_br(gross / 1e6)} · Compensação {compensation}</p>
      <div class="coverage-grid">{items}</div>
      <p class="method-note">Cada cenário retira apenas o vencimento indicado, mantendo
      spot e gregas fixos. O bruto soma magnitudes antes de compensar calls e puts.</p>
    </section>"""


def partial_attribution(previous, current, args, previous_day, rate):
    """Decompõe somente séries pareadas com os 16 estados calculáveis."""
    def eligible(rows):
        return {(r["ticker"], r["exp_date"], r["side"], r["strike"]): r
                for r in rows if r["ticker"] and r["oi"] is not None
                and r["iv"] and r["gamma"] is not None}

    before, after = eligible(previous), eligible(current)
    keys = sorted(before.keys() & after.keys())
    if not keys:
        return None
    result = attribute_daily([before[k] for k in keys], [after[k] for k in keys],
                             spot_d1=args.spot_d1, spot_d=args.spot_d,
                             session_d1=previous_day, session_d=args.ref_date,
                             r=rate, iv_unit="decimal")
    if not result["complete"] or not result["reconciliation"]["reconciled"]:
        return None
    parts = result["common"]["contributions"]
    labels = {"spot": "spot", "oi": "OI", "iv": "IV", "time": "tempo"}
    detail = " · ".join(f"{labels[k]} {_fmt_exposure_br(parts[k] / 1e6)}" for k in labels)
    return (f"Variação parcial do GEX modelado · {len(keys)} séries comuns de {len(current)} "
            f"em D · R$ por 1% · {detail}. Exclui entradas, saídas e séries incompletas.")


def _estimated_finite(value):
    """Converte número finito sem transformar ausência/NaN em zero."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _estimated_legacy_contribution(metric, side, greek_value, oi, spot):
    """Contribuição por série na convenção legada da matriz 4D."""
    if metric == "gex":
        if side == "call":
            sign = 1.0
        elif side == "put":
            sign = -1.0
        else:
            return None
        if spot is None or spot <= 0:
            return None
        return sign * greek_value * oi * spot * spot * 0.01
    if metric == "dex":
        if spot is None or spot <= 0:
            return None
        return greek_value * oi * spot
    return greek_value * oi


def _estimated_bsm_for_record(record, spot, rate):
    iv = _estimated_finite(record.get("iv"))
    if iv is None or iv <= 0 or spot is None or spot <= 0:
        return None
    return bs_greeks(spot, record.get("strike"), iv, record.get("T"),
                     record.get("side"), rate) or None


def _estimated_missing_reason(record, greek):
    iv = _estimated_finite(record.get("iv"))
    if iv is None or iv <= 0:
        detail = record.get("iv_reason") or record.get("iv_method")
        suffix = f" ({detail})" if detail else ""
        return "sem IV válida na superfície" + suffix
    return f"{greek} indisponível no BSM"


def _estimated_add_reason(acc, reason, oi):
    bucket = acc["leg_reasons"].setdefault(reason, {"legs": 0, "oi": 0.0})
    bucket["legs"] += 1
    if oi is not None:
        bucket["oi"] += oi


def _estimated_metric_signal(metric, value_m):
    if value_m is None:
        return "N/A"
    if metric == "gex":
        if value_m > 0:
            return "LONG"
        if value_m < 0:
            return "SHORT"
        return "N/A"
    if metric == "dex":
        if value_m > 0:
            return "POS"
        if value_m < 0:
            return "NEG"
        return "N/A"
    if metric == "vex":
        return "ALTO" if abs(value_m) > VEX_HIGH_THRESHOLD_M else "BAIXO"
    if metric == "tex":
        return "ALTO" if abs(value_m) > TEX_HIGH_THRESHOLD_M else "BAIXO"
    return "N/A"


def estimated_legacy_diagnostic(records, spot, *, rate=None, scale_hypothesis=False):
    """Diagnóstico condicional estimado, separado do observado.

    Compara dois modos na convenção legada da matriz 4D:

    * ``combined``: grega informada (``greek_sources[greek] == "input"``)
      prioritária; lacunas preenchidas por BSM uniforme com a IV da superfície.
    * ``bsm``: todas as gregas recalculadas por BSM com a IV da superfície.

    GEX usa call+/put−; DEX usa delta financeiro; VEX/TEX somam vega/theta × OI.
    Ausências não viram zero. A classificação só é emitida com
    ``scale_hypothesis=True`` e cobertura por OI >= ``ESTIMATED_MIN_COVERAGE``.
    """
    record_list = list(records or [])
    rate_value = gamma_model.DEFAULT_RATE if rate is None else rate
    spot_value = _estimated_finite(spot)
    total_legs = len(record_list)
    known_oi = 0.0
    unknown_oi_count = 0

    parsed = []
    for record in record_list:
        oi = _estimated_finite(record.get("oi"))
        if oi is None or oi < 0:
            unknown_oi_count += 1
            oi = None
        else:
            known_oi += oi
        parsed.append((record, oi))

    modes = {}
    for mode in ("combined", "bsm"):
        accs = {
            metric: {
                "any": False,
                "value": 0.0,
                "covered_oi": 0.0,
                "covered_legs": 0,
                "observed_oi": 0.0,
                "observed_legs": 0,
                "estimated_oi": 0.0,
                "estimated_legs": 0,
                "zero_legs": 0,
                "leg_reasons": {},
            }
            for metric in _ESTIMATED_METRIC_ORDER
        }

        for record, oi in parsed:
            side = str(record.get("side") or "").strip().lower()
            greeks = record.get("greeks") if isinstance(record.get("greeks"), dict) else {}
            sources = record.get("greek_sources") if isinstance(record.get("greek_sources"), dict) else {}
            bsm = _estimated_bsm_for_record(record, spot_value, rate_value)
            for metric in _ESTIMATED_METRIC_ORDER:
                acc = accs[metric]
                greek = _ESTIMATED_GREEKS[metric]
                if oi is None:
                    _estimated_add_reason(acc, "OI ausente", None)
                    continue
                if oi == 0:
                    # OI zero é zero observado conhecido; não exige grega.
                    acc["zero_legs"] += 1
                    acc["covered_legs"] += 1
                    acc["any"] = True
                    continue
                value = None
                origin = None
                if mode == "combined":
                    source = sources.get(greek)
                    informed = _estimated_finite(greeks.get(greek))
                    if source == "input" and informed is not None:
                        value = informed
                        origin = "observed"
                    elif bsm is not None:
                        candidate = _estimated_finite(bsm.get(greek))
                        if candidate is not None:
                            value = candidate
                            origin = "estimated"
                else:
                    if bsm is not None:
                        candidate = _estimated_finite(bsm.get(greek))
                        if candidate is not None:
                            value = candidate
                            origin = "estimated"
                if value is None:
                    _estimated_add_reason(acc, _estimated_missing_reason(record, greek), oi)
                    continue
                contribution = _estimated_legacy_contribution(metric, side, value, oi, spot_value)
                if contribution is None:
                    reason = "lado desconhecido" if side not in ("call", "put") else "spot inválido"
                    _estimated_add_reason(acc, reason, oi)
                    continue
                acc["any"] = True
                acc["value"] += contribution
                acc["covered_legs"] += 1
                acc["covered_oi"] += oi
                if origin == "observed":
                    acc["observed_oi"] += oi
                    acc["observed_legs"] += 1
                else:
                    acc["estimated_oi"] += oi
                    acc["estimated_legs"] += 1

        metrics = {}
        for metric in _ESTIMATED_METRIC_ORDER:
            acc = accs[metric]
            value = acc["value"] if acc["any"] else None
            if mode == "combined" and metric in ("vex", "tex") and not scale_hypothesis:
                value = None
            value_m = value / 1e6 if value is not None else None
            if total_legs == 0:
                coverage_oi = None
                coverage_count = None
            elif unknown_oi_count:
                coverage_oi = None
                coverage_count = acc["covered_legs"] / total_legs
            elif known_oi > 0:
                coverage_oi = acc["covered_oi"] / known_oi
                coverage_count = acc["covered_legs"] / total_legs
            else:
                coverage_oi = 1.0 if acc["covered_legs"] == total_legs else 0.0
                coverage_count = acc["covered_legs"] / total_legs
            low_coverage = bool(
                coverage_oi is not None
                and coverage_oi + 1e-12 < ESTIMATED_MIN_COVERAGE
            )
            blocking_reasons = []
            if total_legs == 0:
                blocking_reasons.append("sem registros na superfície de IV")
            if unknown_oi_count:
                blocking_reasons.append("cobertura de OI desconhecida (OI ausente)")
            if value is None:
                blocking_reasons.append("sem contribuição válida")
            if low_coverage:
                blocking_reasons.append(
                    f"cobertura baixa ({_fmt_pct_br(coverage_oi)} < "
                    f"{_fmt_pct_br(ESTIMATED_MIN_COVERAGE)} do OI)"
                )
            if value is not None and metric in ("gex", "dex") and value_m == 0:
                blocking_reasons.append("total zero: sinal neutro não classificável na matriz")
            if mode == "combined" and metric in ("vex", "tex") and not scale_hypothesis:
                blocking_reasons.append("hipótese explícita de escala de Vega/Theta não assumida")

            available = bool(
                value is not None
                and coverage_oi is not None
                and coverage_oi + 1e-12 >= ESTIMATED_MIN_COVERAGE
                and not (mode == "combined" and metric in ("vex", "tex") and not scale_hypothesis)
            )
            signal = _estimated_metric_signal(metric, value_m) if available else "N/A"
            if metric in ("gex", "dex") and value_m == 0:
                signal = "N/A"
            origin_shares = {}
            for key, oi_key, legs_key in (
                ("observed", "observed_oi", "observed_legs"),
                ("estimated", "estimated_oi", "estimated_legs"),
            ):
                share = (acc[oi_key] / known_oi) if known_oi > 0 else None
                origin_shares[key] = {
                    "oi": acc[oi_key],
                    "legs": acc[legs_key],
                    "share_oi": share,
                }
            unavailable_share = (
                max(known_oi - acc["covered_oi"], 0.0) / known_oi if known_oi > 0 else None
            )
            origin_shares["unavailable"] = {
                "oi": max(known_oi - acc["covered_oi"], 0.0),
                "legs": max(total_legs - acc["covered_legs"], 0),
                "share_oi": unavailable_share,
            }
            leg_reasons = [
                {"reason": reason, "legs": data["legs"], "oi": data["oi"],
                 "share_oi": (data["oi"] / known_oi) if known_oi > 0 else None}
                for reason, data in sorted(
                    acc["leg_reasons"].items(),
                    key=lambda item: (-item[1]["oi"], -item[1]["legs"], item[0]),
                )
            ]
            reasons = [item["reason"] for item in leg_reasons] + blocking_reasons
            # Preserva ordem, remove duplicatas exatas.
            reasons = list(dict.fromkeys(reasons))
            metrics[metric] = {
                "metric": metric,
                "label": _ESTIMATED_LABELS[metric],
                "greek": _ESTIMATED_GREEKS[metric],
                "unit": _ESTIMATED_UNITS[metric],
                "value": value,
                "value_m": value_m,
                "signal": signal,
                "available": available,
                "low_coverage": low_coverage,
                "coverage_oi": coverage_oi,
                "coverage_count": coverage_count,
                "covered_oi": acc["covered_oi"],
                "known_oi": known_oi,
                "covered_legs": acc["covered_legs"],
                "total_legs": total_legs,
                "zero_legs": acc["zero_legs"],
                "origins": origin_shares,
                "leg_reasons": leg_reasons,
                "reasons": reasons,
                "blocking_reasons": blocking_reasons,
                "experimental_scale": metric in ("vex", "tex"),
                "scale_hypothesis": bool(scale_hypothesis),
                "zero_total": bool(value_m == 0 and value is not None),
            }

        signals = {metric: metrics[metric]["signal"] for metric in _ESTIMATED_METRIC_ORDER}
        scenario_key = tuple(signals[metric] for metric in _ESTIMATED_METRIC_ORDER)
        scenario_reasons = []
        if not scale_hypothesis:
            scenario_reasons.append("hipótese explícita de escala não assumida; classificação experimental bloqueada")
        for metric in _ESTIMATED_METRIC_ORDER:
            metric_data = metrics[metric]
            if not metric_data["available"]:
                first = metric_data["blocking_reasons"][0] if metric_data["blocking_reasons"] else "indisponível"
                scenario_reasons.append(f"{metric_data['label']}: {first}")
            elif metric_data["signal"] == "N/A":
                if metric_data["zero_total"]:
                    scenario_reasons.append(
                        f"{metric_data['label']}: total zero não define sinal na matriz"
                    )
                else:
                    scenario_reasons.append(f"{metric_data['label']}: sinal indisponível")
        scenario_ready = bool(
            scale_hypothesis
            and not scenario_reasons
            and all(metrics[metric]["available"] for metric in _ESTIMATED_METRIC_ORDER)
            and all(signals[metric] != "N/A" for metric in _ESTIMATED_METRIC_ORDER)
            and scenario_key in SCENARIOS
        )
        if scenario_ready:
            scenario_num, scenario_name = SCENARIOS[scenario_key][:2]
            scenario_readings = INTERPRETACOES.get(scenario_num, "")
        else:
            scenario_key = None
            scenario_num = None
            scenario_name = "Indisponível"
            scenario_readings = ""
        modes[mode] = {
            "mode": mode,
            "label": ("Combinado (grega informada prioritária, lacunas BSM)"
                      if mode == "combined" else "BSM uniforme"),
            "metrics": metrics,
            "known_oi": known_oi,
            "unknown_oi_count": unknown_oi_count,
            "total_legs": total_legs,
            "min_coverage": ESTIMATED_MIN_COVERAGE,
            "scale_hypothesis": bool(scale_hypothesis),
            "experimental": True,
            "scenario_key": scenario_key,
            "scenario_num": scenario_num,
            "scenario_name": scenario_name,
            "scenario_interpretation": scenario_readings,
            "scenario_available": bool(scenario_num is not None),
            "scenario_reasons": list(dict.fromkeys(scenario_reasons)),
        }

    combined = modes["combined"]
    bsm = modes["bsm"]
    per_metric_agreement = {}
    for metric in _ESTIMATED_METRIC_ORDER:
        left = combined["metrics"][metric]["signal"]
        right = bsm["metrics"][metric]["signal"]
        if left == "N/A" or right == "N/A":
            per_metric_agreement[metric] = None
        else:
            per_metric_agreement[metric] = bool(left == right)
    both_scenarios = combined["scenario_available"] and bsm["scenario_available"]
    same_scenario = bool(
        both_scenarios and combined["scenario_num"] == bsm["scenario_num"]
    )
    agreement = {
        "both_scenarios_available": both_scenarios,
        "same_scenario": same_scenario if both_scenarios else None,
        "per_metric": per_metric_agreement,
        "divergent_metrics": [m for m in _ESTIMATED_METRIC_ORDER
                              if per_metric_agreement[m] is False],
        "agreeing_metrics": [m for m in _ESTIMATED_METRIC_ORDER
                             if per_metric_agreement[m] is True],
        "unavailable_metrics": [m for m in _ESTIMATED_METRIC_ORDER
                                if per_metric_agreement[m] is None],
    }
    return {
        "spot": spot_value,
        "rate": rate_value,
        "min_coverage": ESTIMATED_MIN_COVERAGE,
        "scale_hypothesis": bool(scale_hypothesis),
        "experimental": True,
        "total_legs": total_legs,
        "known_oi": known_oi,
        "unknown_oi_count": unknown_oi_count,
        "modes": modes,
        "combined": combined,
        "bsm": bsm,
        "agreement": agreement,
    }


def _estimated_origin_text(metric_data):
    parts = []
    for key, label in (("observed", "Observado"),
                       ("estimated", "Estimado"),
                       ("unavailable", "Indisponível")):
        item = metric_data["origins"][key]
        share = item["share_oi"]
        pct = _fmt_pct_br(share) if share is not None else "N/A"
        parts.append(f"{label} {pct} do OI ({item['legs']} séries)")
    return " · ".join(parts)


def _estimated_reason_text(metric_data):
    chunks = []
    for item in metric_data["leg_reasons"]:
        if item["share_oi"] is not None:
            weight = f"{_fmt_pct_br(item['share_oi'])} do OI, {item['legs']} séries"
        else:
            weight = f"{item['legs']} séries"
        chunks.append(f"{item['reason']} ({weight})")
    for reason in metric_data["blocking_reasons"]:
        if reason not in chunks:
            chunks.append(reason)
    return "; ".join(chunks) if chunks else "sem lacunas bloqueantes"


def _estimated_signals_text(metrics):
    return ", ".join(
        f"{metrics[m]['label']} {_signal_display(m, metrics[m]['signal'])}"
        for m in _ESTIMATED_METRIC_ORDER
    )


def estimated_diagnosis_detail(surface, args, *, scale_hypothesis=True, incomplete=False):
    """HTML do diagnóstico condicional estimado, separado do observado."""
    if incomplete:
        return ('<section class="coverage-card"><div class="card-title">Diagnóstico condicional estimado</div>'
                '<p>Indisponível por vencimentos ausentes ou vazios. A cobertura total do OI é desconhecida.</p></section>')
    records = (surface or {}).get("records") or []
    result = estimated_legacy_diagnostic(
        records, args.spot_d, rate=gamma_model.DEFAULT_RATE,
        scale_hypothesis=scale_hypothesis,
    )
    surface_coverage = (surface or {}).get("coverage") or {}
    combined = result["combined"]
    bsm = result["bsm"]
    agreement = result["agreement"]

    def scenario_line(mode_result):
        if mode_result["scenario_available"]:
            key = mode_result["scenario_key"]
            return (
                f'<p><strong>{escape(mode_result["label"])}:</strong> '
                f'cenário #{mode_result["scenario_num"]} — '
                f'{escape(mode_result["scenario_name"])}. '
                f'Sinais: {escape(_estimated_signals_text(mode_result["metrics"]))}.</p>'
            )
        reasons = "; ".join(mode_result["scenario_reasons"]) or "motivos não informados"
        return (
            f'<p><strong>{escape(mode_result["label"])}:</strong> '
            f'cenário Indisponível — {escape(reasons)}. '
            f'Sinais: {escape(_estimated_signals_text(mode_result["metrics"]))}.</p>'
        )

    labels = _ESTIMATED_LABELS
    if agreement["both_scenarios_available"]:
        if agreement["same_scenario"]:
            agreement_text = (
                f"Concordam no cenário #{combined['scenario_num']} e nos quatro sinais."
            )
        else:
            divergent = ", ".join(labels[m] for m in agreement["divergent_metrics"]) or "nenhuma métrica"
            agreeing = [labels[m] for m in agreement["agreeing_metrics"]]
            if len(agreeing) > 1:
                agreeing_text = ", ".join(agreeing[:-1]) + " e " + agreeing[-1]
            else:
                agreeing_text = agreeing[0] if agreeing else "nenhuma métrica"
            agreement_text = (
                f"Divergem entre si (#{combined['scenario_num']} vs #{bsm['scenario_num']}); "
                f"divergência de sinal em {divergent}; concordância em {agreeing_text}."
            )
    elif agreement["unavailable_metrics"]:
        missing = ", ".join(labels[m] for m in agreement["unavailable_metrics"])
        agreement_text = (
            f"Concordância indisponível para {missing} por ausência de sinal classificável."
        )
    else:
        agreement_text = "Concordância indisponível: um dos modos não tem cenário classificável."

    rows = []
    for metric in _ESTIMATED_METRIC_ORDER:
        combined_metric = combined["metrics"][metric]
        bsm_metric = bsm["metrics"][metric]

        def metric_cell(metric_data, mode):
            value_m = metric_data["value_m"]
            if value_m is None:
                value_text = "Indisponível"
            else:
                value_text = _fmt_exposure_br(value_m)
                if metric_data["coverage_oi"] != 1:
                    value_text += " (parcial)"
            signal_text = _signal_display(metric, metric_data["signal"])
            coverage_oi = _fmt_pct_br(metric_data["coverage_oi"])
            coverage_count = _fmt_pct_br(metric_data["coverage_count"])
            extra = ""
            if metric in ("vex", "tex"):
                if mode == "combined" and not scale_hypothesis:
                    extra = ('<div class="sub">Hipótese explícita de escala não assumida.</div>')
                else:
                    extra = ('<div class="sub">Escala experimental: Vega/Theta do provedor '
                             'não confirmados; hipótese explícita aplicada ao corte legado.</div>')
            return (
                f'<div><strong>Valor:</strong> {value_text} · <strong>Sinal:</strong> {signal_text}</div>'
                f'<div><strong>Cobertura OI:</strong> {coverage_oi} · '
                f'contratos {metric_data["covered_legs"]}/{metric_data["total_legs"]} ({coverage_count}) · '
                f'OI zero {metric_data["zero_legs"]} séries</div>'
                f'<div><strong>Origem:</strong> {_estimated_origin_text(metric_data)}</div>'
                f'<div><strong>Motivos:</strong> {escape(_estimated_reason_text(metric_data))}</div>'
                f'{extra}'
            )

        agree_flag = agreement["per_metric"][metric]
        agree_text = ("Concorda" if agree_flag is True else
                      "Diverge" if agree_flag is False else "Indisponível")
        rows.append(
            f'<tr><td class="scenario-name"><strong>{labels[metric]}</strong>'
            f'<div class="sub">{escape(_ESTIMATED_UNITS[metric])}</div></td>'
            f'<td class="small-text">{metric_cell(combined_metric, "combined")}</td>'
            f'<td class="small-text">{metric_cell(bsm_metric, "bsm")}</td>'
            f'<td class="small-text">{agree_text}</td></tr>'
        )

    surface_note = (
        f'IV por série na superfície: {surface_coverage.get("observed", 0)} observadas, '
        f'{surface_coverage.get("recalculated", 0)} recalculadas, '
        f'{surface_coverage.get("imputed", 0)} imputadas e '
        f'{surface_coverage.get("missing", 0)} ausentes de '
        f'{surface_coverage.get("total", len(records))} séries.'
    )
    scale_text = (
        "Hipótese explícita de escala: a escala de Vega e Theta do arquivo não é confirmada. "
        "No modo combinado, a grega informada tem prioridade e as lacunas são preenchidas por BSM; "
        "para VEX/TEX isso só é permitido sob a hipótese declarada de que as origens são comparáveis "
        "na convenção legada. O modo BSM uniforme usa Vega em R$ por 1,00 de volatilidade implícita "
        "e Theta por dia; aplicar os cortes legados de VEX/TEX também é experimental. Nenhuma "
        "ausência é somada como zero e as origens ficam separadas por cobertura."
        if scale_hypothesis else
        "Hipótese explícita de escala não assumida: a classificação experimental foi bloqueada e "
        "VEX/TEX combinado não somam grega informada a lacunas BSM."
    )
    return f"""
    <section class="coverage-card estimated-diagnostic" aria-labelledby="estimated-heading">
      <div class="card-title" id="estimated-heading">Diagnóstico condicional estimado · experimental (separado do observado)</div>
      <p class="method-note">Cenário condicional estimado, separado do observado e sem previsão de
      direção, força, probabilidade ou recomendação. Convenção legada da matriz: GEX em R$ mi por 1%
      (call+/put−, 0,01 × spot² × Σγ×OI), DEX em R$ (ΣΔ×OI×spot), VEX Σvega×OI e TEX Σtheta×OI;
      cortes legados VEX {_fmt_br(VEX_HIGH_THRESHOLD_M)} mi e TEX {_fmt_br(TEX_HIGH_THRESHOLD_M)} mi.
      Combinado: grega informada prioritária, lacunas BSM. BSM uniforme: todas as gregas por BSM
      com a IV da superfície. O diagnóstico observado e seus bloqueios permanecem inalterados.</p>
      <p class="method-note">{escape(scale_text)}</p>
      <p class="method-note">{escape(surface_note)}</p>
      <div class="estimated-summary">
        {scenario_line(combined)}
        {scenario_line(bsm)}
        <p><strong>Concordância:</strong> {escape(agreement_text)}</p>
        <p><strong>Motivos de indisponibilidade:</strong> cada linha abaixo resume Observado,
        Estimado, Indisponível, cobertura por OI e por contratos, e os motivos das lacunas;
        cobertura baixa (&lt; {_fmt_pct_br(ESTIMATED_MIN_COVERAGE)} do OI) ou total zero em GEX/DEX
        bloqueiam a classificação. O limite é experimental e não representa confiança estatística.</p>
      </div>
      <div class="table-scroll" role="region" aria-label="Diagnóstico condicional estimado" tabindex="0">
        <table class="matrix">
          <thead>
            <tr>
              <th>Métrica</th>
              <th>Combinado (informada + BSM)</th>
              <th>BSM uniforme</th>
              <th>Concordância</th>
            </tr>
          </thead>
          <tbody>
            {''.join(rows)}
          </tbody>
        </table>
      </div>
    </section>"""


def research_detail(session, args, warning):
    """Cenário separado dos totais observados e da matriz histórica."""
    previous_tag = warning.get("previous_tag")
    previous_day = tag_to_iso_nearest(previous_tag, args.ref_date) if previous_tag else None
    rate = gamma_model.DEFAULT_RATE
    prior = None
    if previous_day and previous_day < args.ref_date:
        files = discover_session_files(previous_day, args.data_dir)
        previous = ingest_session(previous_day, files, args.data_dir)
        prior = build_iv_surface(previous, session_date=previous_day, spot=args.spot_d1,
                                 rate=rate, allow_approximate=True)
    surface = build_iv_surface(session, session_date=args.ref_date, spot=args.spot_d,
                               rate=rate, allow_approximate=True, previous_records=prior,
                               previous_session_date=previous_day, previous_spot=args.spot_d1)
    records = surface["records"]
    incomplete = bool(warning["empty_expiries"] or warning["missing_expiries"])
    modeled = []
    simulation_rows = {}
    for row in records:
        # Reprecificação uniforme evita misturar Vega e Theta do fornecedor
        # com gregas de escalas diferentes.
        greeks = bs_greeks(args.spot_d, row["strike"], row["iv"], row["T"], row["side"], rate) or {}
        modeled.append(dict(row, **{key: greeks.get(key) for key in
                                    ("gamma", "delta", "vega", "theta", "vanna")}, greeks=greeks,
                            source_by_field={k: "BSM" for k in greeks}))
        side = row["side"][0]
        pair = simulation_rows.setdefault(row["expiry"], {}).setdefault(row["strike"], {"strike": row["strike"]})
        pair[side + "_oi"] = row["oi"]
        pair[side + "_iv"] = row["iv_percent"]
    weights = [1 if row["side"] == "call" else -1 for row in records]
    cards = []
    for metric, label in (("gex_brl_per_pct", "GEX · R$/1%"), ("dex_brl", "DEX · R$"),
                          ("vanna_per_pp", "Vanna · cotas/p.p."), ("vega_brl_per_pp", "Vega · R$/p.p."),
                          ("tex_brl_per_day", "TEX · R$/dia")):
        result = aggregate_exposure(modeled, metric, args.spot_d, weights=weights)
        partial = incomplete or not result["complete"]
        value = result["partial"]
        text = _fmt_exposure_br(value / 1e6) if value is not None and result["covered_oi"] else "N/A"
        coverage = _fmt_pct_br(result["coverage"]) if not incomplete else "N/A"
        cards.append(f'<div class="coverage-item"><div class="coverage-label">{label}</div>'
                     f'<div class="coverage-value">{text}</div>'
                     f'{"Parcial" if partial else "Total"} · OI {coverage}</div>')
    combined = aggregate_exposure(records, "gex", args.spot_d, weights=weights)
    joined = _fmt_exposure_br(combined["partial"] / 1e6) if combined["covered_oi"] else "N/A"
    status = "parcial" if incomplete or not combined["complete"] else "completo"
    notes = [f'GEX combinado {status} · {joined} por 1% · prioridade para Gamma informado.']
    sources = surface["coverage"]
    notes.append(f'IV por série · {sources["observed"]} informadas, {sources["recalculated"]} '
                 f'recalculadas, {sources["imputed"]} imputadas e {sources["missing"]} ausentes.')
    if sources["imputed"] and combined["covered_oi"]:
        shocks = stress_estimated_iv(surface, relative=0.20)
        sensitivity = []
        for key in ("low", "high"):
            stressed = aggregate_exposure(shocks[key]["records"], "gex", args.spot_d, weights=weights)
            sensitivity.append(_fmt_exposure_br(stressed["partial"] / 1e6))
        notes.append(f'GEX combinado {status} com IV imputada −20% e +20% relativos · '
                     f'{sensitivity[0]} e {sensitivity[1]} por 1%. Gamma informado preservado.')
    if prior:
        earlier = {e["exp_date"]: e["records"] for e in previous["expiries"]}
        flow_weights = {}
        for expiry in session["expiries"]:
            label = expiry["label"]
            forward = args.spot_d * math.exp(rate * expiry["T"])
            flow = build_flow_scenario(expiry["records"], earlier.get(expiry["exp_date"]), forward)
            for leg in flow.get("legs", []):
                if leg["weight"] is not None:
                    flow_weights[label, leg["strike"], leg["side"]] = leg["weight"]
        selected = [r for r in records if (r["expiry"], r["strike"], r["side"]) in flow_weights]
        if selected:
            scores = [flow_weights[r["expiry"], r["strike"], r["side"]] for r in selected]
            flow_gex = aggregate_exposure(selected, "gex", args.spot_d, weights=scores)
            if flow_gex["covered_oi"]:
                notes.append(f'Fluxo exploratório · GEX parcial {_fmt_exposure_br(flow_gex["partial"] / 1e6)} '
                             f'por 1% em {flow_gex["covered_legs"]} de {len(records)} séries. '
                             'Pesos heurísticos de OI, volume, IV, prêmio e distância ao forward.')
        else:
            notes.append("Fluxo indisponível por falta de pares com evidência suficiente.")
        change = attribute_daily(prior["records"], records, spot_d1=args.spot_d1,
                                 spot_d=args.spot_d, session_d1=previous_day, session_d=args.ref_date,
                                 previous_complete=len(previous["expiries"]) == len(files),
                                 current_complete=not incomplete, r=rate, iv_unit="decimal")
        if change["complete"]:
            notes.append("Atribuição do GEX combinado, com estimativas quando disponíveis.")
            notes.extend(attribution_summary_lines(change))
        else:
            notes.extend(attribution_summary_lines(change))
            partial_note = partial_attribution(prior["records"], records, args, previous_day, rate)
            if partial_note:
                notes.append(partial_note)
    else:
        notes.append("Atribuição diária indisponível sem sessão anterior.")
    if not incomplete and modeled and all(r["oi"] is not None and (not r["oi"] or r["iv"])
                                         for r in modeled):
        sim = simulate_inventory_uncertainty(
            {k: list(v.values()) for k, v in simulation_rows.items()}, args.ref_tag,
            args.spot_d, session_iso=args.ref_date, rate=rate)
        if sim.get("available") and sim["complete_inputs"]:
            group = sim["by_source"]["combined"]
            roots = group["roots"]
            notes.append(f'Estresse de IV ±2 p.p. e pesos de 80% a 100% · {sim["n_simulations"]} simulações '
                         f'· {roots["valid_simulations"]} válidas · GEX positivo {_fmt_pct_br(group["gex"]["signals"]["Long Gamma"])} '
                         f'· sem raiz {_fmt_pct_br(roots["no_root"])} · múltiplas {_fmt_pct_br(roots["multiple_roots"])}.')
            if roots["flip_percentiles"]:
                notes.append("Flip quando há raiz · " + " · ".join(
                    f"{k.upper()} R$ {_fmt_br(v)}" for k, v in roots["flip_percentiles"].items()))
    else:
        notes.append("Simulação de inventário indisponível sem IV e OI completos.")
    estimated_html = estimated_diagnosis_detail(surface, args, scale_hypothesis=True, incomplete=incomplete)
    return f"""
    <section class="coverage-card">
      <div class="card-title">Carteira modelada · calls compradas e puts vendidas</div>
      <p class="method-note">Aproximação europeia, taxa anual {_fmt_pct_br(rate)}, carregamento q = 0,
      multiplicador 1. Pesos iguais em módulo para todas as gregas. Cenário experimental separado da matriz histórica.</p>
      <div class="coverage-grid">{''.join(cards)}</div>
      <ul class="coverage-notes">{''.join('<li>' + escape(note) + '</li>' for note in notes)}</ul>
    </section>{estimated_html}"""


def build_html(
    ref_date: str,
    ref_tag: str,
    spot_d: float,
    spot_d1: float,
    total_gex: float,
    total_dex: float,
    total_vex: float,
    total_tex: float,
    gex_descoberto: float,
    gamma_flip: float,
    sig_gex: str,
    sig_dex: str,
    sig_vex: str,
    sig_tex: str,
    scenario_key: tuple,
    per_strike: dict,
    strategy_suggestions: list,
) -> str:
    # Mantido na assinatura por compatibilidade; sugestões automáticas não são
    # exibidas (Frente 03: leitura descritiva, sem indicação automática).
    del strategy_suggestions

    try:
        date_br = datetime.strptime(ref_date, "%Y-%m-%d").strftime("%d/%m/%Y")
    except (TypeError, ValueError):
        date_br = str(ref_date)

    available = scenario_key in SCENARIOS
    if available:
        scenario_num, scenario_name, _, _ = SCENARIOS[scenario_key]
        interpretacao = INTERPRETACOES.get(scenario_num, "")
    else:
        scenario_num = "—"
        scenario_name = "Diagnóstico indisponível"
        interpretacao = (
            "Cobertura incompleta ou exposição neutra: classificação condicional "
            "indisponível; não há atribuição de direção, força ou recomendação."
        )

    collection_warning = per_strike.get("collection_warning") or {}
    missing = collection_warning.get("missing_expiries") or []
    empty = collection_warning.get("empty_expiries") or []
    expired = collection_warning.get("expired_expiries") or []

    def _join_labels(items):
        return ", ".join(escape(str(item)) for item in items)

    if empty:
        interpretacao += " Vencimentos sem OI válido: " + _join_labels(empty) + "."
    if missing:
        interpretacao += " Vencimentos ativos ausentes versus D-1: " + _join_labels(missing) + "."
    if expired:
        interpretacao += " Vencimentos vencidos ignorados: " + _join_labels(expired) + "."

    coverage = per_strike.get("coverage") or {}
    gamma_model_info = per_strike.get("gamma_model") or {}
    if not isinstance(gamma_model_info, dict):
        gamma_model_info = {}
    iv_cov = gamma_model_info.get("iv_coverage")

    spot_str = _fmt_br(spot_d)
    spot_d1_str = _fmt_br(spot_d1)
    gex_str = _fmt_exposure_br(total_gex)
    dex_str = _fmt_exposure_br(total_dex)
    vex_str = _fmt_exposure_br(total_vex)
    tex_str = _fmt_exposure_br(total_tex)

    if gamma_flip is not None:
        gfstr = _fmt_br(gamma_flip, 2)
        gf_sub = "Zero da curva GEX modelada"
        if iv_cov is not None:
            gf_sub += f" · cobertura de IV {_fmt_pct_br(iv_cov)}"
    else:
        gfstr = "N/A"
        if missing or empty or iv_cov is None:
            gf_sub = "Indisponível por cobertura desconhecida ou vencimentos ausentes."
        elif float(iv_cov) < 1.0:
            gf_sub = (
                f"Indisponível: cobertura de IV {_fmt_pct_br(iv_cov)} (requer 100%); "
                "não preencher com o GEX estático."
            )
        else:
            gf_sub = (
                "Indisponível: sem cruzamento de sinal na curva GEX modelada; "
                "não preencher com o GEX estático."
            )

    gex_badge_cls = "green" if sig_gex == "LONG" else "red" if sig_gex == "SHORT" else "blue"
    dex_badge_cls = "green" if sig_dex == "POS" else "red" if sig_dex == "NEG" else "blue"
    vex_badge_cls = "amber" if sig_vex == "ALTO" else "blue"
    tex_badge_cls = "amber" if sig_tex == "ALTO" else "blue"

    gex_val_cls = "green" if total_gex is not None and total_gex > 0 else "red" if total_gex is not None and total_gex < 0 else "blue"
    dex_val_cls = "green" if total_dex is not None and total_dex > 0 else "red" if total_dex is not None and total_dex < 0 else "blue"
    vex_val_cls = "amber" if total_vex is not None and abs(total_vex) > VEX_HIGH_THRESHOLD_M else "blue"
    tex_val_cls = "amber" if total_tex is not None and abs(total_tex) > TEX_HIGH_THRESHOLD_M else "blue"

    if total_gex is None:
        gex_sub = "Indisponível"
    else:
        gex_signal = "positivo" if total_gex > 0 else "negativo" if total_gex < 0 else "neutro"
        gex_sub = f"Sinal {gex_signal} · cobertura OI {_fmt_pct_br(coverage.get('gamma'))}"
    if total_dex is None:
        dex_sub = "Indisponível"
    else:
        dex_signal = "positivo" if total_dex > 0 else "negativo" if total_dex < 0 else "neutro"
        dex_sub = f"Sinal {dex_signal} · cobertura OI {_fmt_pct_br(coverage.get('delta'))}"
    vex_sub = (
        "Indisponível" if total_vex is None
        else f"Σ vega × OI · cobertura OI {_fmt_pct_br(coverage.get('vega'))} · escala do provedor não confirmada"
    )
    tex_sub = (
        "Indisponível" if total_tex is None
        else f"Σ theta × OI (unidade bruta) · cobertura OI {_fmt_pct_br(coverage.get('theta'))}"
    )

    pct_change = ((spot_d - spot_d1) / spot_d1 * 100) if spot_d1 else 0.0
    pct_sign = "+" if pct_change >= 0 else ""
    pct_color = "green" if pct_change >= 0 else "red"
    pct_str = f"{pct_sign}{_fmt_br(pct_change, 2)}%"

    strikes = list(per_strike.get("strikes") or [])
    def display_series(key, total, text, subtitle, greek):
        values = per_strike.get(key + "_net") or []
        if total is None and key in per_strike.get("contributions", {}):
            values = per_strike["contributions"][key]
            known = [v for v in values if v is not None]
            if known:
                text = _fmt_exposure_br(sum(known) / 1e6)
                subtitle = f"Parcial · cobertura OI {_fmt_pct_br(coverage.get(greek))}"
        return [None if v is None else round(v / 1e6, 4) for v in values], text, subtitle

    gex_vals_m, gex_str, gex_sub = display_series("gex", total_gex, gex_str, gex_sub, "gamma")
    dex_vals_m, dex_str, dex_sub = display_series("dex", total_dex, dex_str, dex_sub, "delta")
    vex_vals_m, vex_str, vex_sub = display_series("vex", total_vex, vex_str, vex_sub, "vega")
    tex_vals_m, tex_str, tex_sub = display_series("tex", total_tex, tex_str, tex_sub, "theta")
    partial_charts = any(x is None for x in (total_gex, total_dex, total_vex, total_tex))
    oi = per_strike.get("oi_total")
    oi_text = f"{oi:,.0f}".replace(",", ".") if oi is not None else "N/A"
    tex_cum_m = _cumulative_values(tex_vals_m)
    if total_tex is None:
        acc = 0
        for i, value in enumerate(tex_vals_m):
            if value is not None:
                acc += value
                tex_cum_m[i] = round(acc, 4)

    chart_strikes = json.dumps(strikes)
    chart_gex_net = json.dumps(gex_vals_m)
    chart_dex_net = json.dumps(dex_vals_m)
    chart_vex_net = json.dumps(vex_vals_m)
    chart_tex_net = json.dumps(tex_cum_m)

    gex_summary = _series_summary(strikes, gex_vals_m, "R$ mi por movimento de 1% no spot")
    dex_summary = _series_summary(strikes, dex_vals_m, "R$ mi em delta financeiro (Δ × OI × spot)")
    vex_summary = _series_summary(strikes, vex_vals_m, "mi em vega × OI (escala do provedor não confirmada)")
    tex_summary = _series_summary(strikes, tex_cum_m, "mi acumulado em theta × OI (unidade bruta)")

    table_rows = ""
    for key, (num, name, reading, _note) in sorted(SCENARIOS.items(), key=lambda item: item[1][0]):
        sg, sd, sv, st = key
        is_active = bool(available and key == scenario_key)
        row_class = ' class="active-row"' if is_active else ""
        prefix = "Atual: " if is_active else ""
        frequency = DOCUMENTED_SCENARIO_FREQUENCY.get(num, DEFAULT_SCENARIO_FREQUENCY)
        table_rows += (
            f'<tr{row_class}>'
            f'<td class="mono">#{num}</td>'
            f'<td>{_matrix_badge("gex", sg)}</td>'
            f'<td>{_matrix_badge("dex", sd)}</td>'
            f'<td>{_matrix_badge("vex", sv)}</td>'
            f'<td>{_matrix_badge("tex", st)}</td>'
            f'<td class="scenario-name">{prefix}{escape(name)}</td>'
            f'<td class="small-text">{escape(reading)}</td>'
            f'<td class="small-text">{escape(frequency)}</td>'
            f'</tr>\n'
        )

    coverage_items = "".join(
        f'<div class="coverage-item"><div class="coverage-label">{label}</div>'
        f'<div class="coverage-value">{_fmt_pct_br(coverage.get(key))}</div></div>'
        for label, key in (
            ("Gamma", "gamma"),
            ("Delta", "delta"),
            ("Vega", "vega"),
            ("Theta", "theta"),
        )
    )
    coverage_items += (
        '<div class="coverage-item"><div class="coverage-label">IV na curva modelada</div>'
        f'<div class="coverage-value">{"N/A" if iv_cov is None else _fmt_pct_br(iv_cov)}</div></div>'
    )

    coverage_notes = []
    if collection_warning.get("no_gamma"):
        coverage_notes.append("Sem Gamma informado: " + _join_labels(collection_warning["no_gamma"]))
    if empty:
        coverage_notes.append("Vencimentos sem OI válido: " + _join_labels(empty))
    if missing:
        coverage_notes.append("Vencimentos ativos ausentes versus D-1: " + _join_labels(missing))
    if expired:
        coverage_notes.append("Vencimentos vencidos ignorados: " + _join_labels(expired))
    if not coverage_notes:
        coverage_notes.append("Nenhuma ressalva de vencimentos reportada para esta fotografia.")
    coverage_notes_html = "".join(f"<li>{note}</li>" for note in coverage_notes)

    vex_decimal_text = "N/A" if total_vex is None else _fmt_exposure_br(total_vex * 0.01)

    css = """
  @import url('https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

  :root {
    --bg:#FAFAF8; --bg2:#F2F1EE; --bg3:#E8E7E3; --card:#FFFFFF;
    --border:rgba(0,0,0,0.08); --border2:rgba(0,0,0,0.14);
    --t1:#1A1A18; --t2:#6B6960; --t3:#9C9A91;
    --green:#148A63; --amber:#B8720A; --red:#B33530; --blue:#2E6BBF;
    --font:'Instrument Sans',system-ui,sans-serif;
    --mono:'JetBrains Mono',monospace;
  }
  [data-theme="dark"] {
    --bg:#0d1117; --bg2:#161b22; --bg3:#21262d; --card:#21262d;
    --border:rgba(255,255,255,0.1); --border2:rgba(255,255,255,0.16);
    --t1:#c9d1d9; --t2:#8b949e; --t3:#636c76;
    --green:#3fb950; --amber:#d29922; --red:#f85149; --blue:#58a6ff;
  }

  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  html { -webkit-text-size-adjust: 100%; }
  body {
    font-family: var(--font);
    background: var(--bg);
    color: var(--t1);
    min-height: 100vh;
    padding-bottom: 40px;
    max-width: 100%;
    overflow-x: hidden;
  }
  canvas, img, svg { max-width: 100%; }

  .page-header {
    background: var(--bg2);
    border-bottom: 1px solid var(--border2);
    padding: 14px clamp(12px, 3vw, 32px);
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 10px;
    position: sticky;
    top: 0;
    z-index: 100;
    max-width: 100%;
  }
  .header-left { min-width: 0; flex: 1 1 220px; }
  .header-left h1 {
    font-size: clamp(1.02rem, 2.4vw, 1.25rem);
    font-weight: 700;
    color: var(--t1);
    letter-spacing: -0.02em;
    overflow-wrap: anywhere;
  }
  .header-left .subtitle {
    font-size: 0.78rem;
    color: var(--t3);
    font-family: var(--mono);
    margin-top: 2px;
    overflow-wrap: anywhere;
  }
  .theme-btn {
    background: var(--bg3);
    border: 1px solid var(--border2);
    border-radius: 8px;
    padding: 8px 12px;
    min-width: 44px;
    min-height: 44px;
    font-size: 0.82rem;
    color: var(--t2);
    cursor: pointer;
    font-family: var(--font);
    transition: all 0.2s;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
  }
  .theme-btn:hover { color: var(--t1); border-color: var(--blue); }
  .theme-btn:focus-visible, summary:focus-visible, .table-scroll:focus-visible {
    outline: 2px solid var(--blue);
    outline-offset: 2px;
  }

  .container {
    width: 100%;
    max-width: 1400px;
    margin: 0 auto;
    padding: 18px clamp(12px, 3vw, 32px);
  }
  .method-note {
    font-size: 0.82rem;
    color: var(--t2);
    line-height: 1.55;
    margin-bottom: 16px;
    padding: 10px 12px;
    background: var(--bg2);
    border: 1px solid var(--border);
    border-radius: 10px;
  }

  .stats-strip {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    gap: 12px;
    margin-bottom: 20px;
  }
  @media (max-width: 1100px) { .stats-strip { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
  @media (max-width: 600px)  { .stats-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; } }

  .stat-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 12px clamp(10px, 1.5vw, 16px);
    min-width: 0;
  }
  .stat-card .label {
    font-size: 0.68rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    margin-bottom: 6px;
    line-height: 1.3;
    overflow-wrap: anywhere;
  }
  .stat-card .value {
    font-size: clamp(0.98rem, 3.2vw, 1.3rem);
    font-weight: 700;
    font-family: var(--mono);
    color: var(--t1);
    line-height: 1.15;
    overflow-wrap: anywhere;
  }
  .stat-card .value.green { color: var(--green); }
  .stat-card .value.red   { color: var(--red); }
  .stat-card .value.amber { color: var(--amber); }
  .stat-card .value.blue  { color: var(--blue); }
  .stat-card .sub {
    font-size: 0.68rem;
    color: var(--t3);
    margin-top: 4px;
    font-family: var(--mono);
    line-height: 1.4;
    overflow-wrap: anywhere;
  }

  .main-row {
    display: grid;
    grid-template-columns: minmax(0, 60fr) minmax(0, 40fr);
    gap: 16px;
    margin-bottom: 16px;
  }
  @media (max-width: 900px) { .main-row { grid-template-columns: minmax(0, 1fr); } }

  .card, .coverage-card, .research-detail {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 18px clamp(12px, 2vw, 24px);
    min-width: 0;
  }
  .card-title {
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.07em;
    margin-bottom: 12px;
  }

  .scenario-name-large {
    font-size: clamp(1.08rem, 2.6vw, 1.45rem);
    font-weight: 800;
    color: var(--t1);
    letter-spacing: -0.02em;
    line-height: 1.25;
    margin-bottom: 4px;
    overflow-wrap: anywhere;
  }
  .scenario-num {
    font-size: 0.75rem;
    font-family: var(--mono);
    color: var(--t3);
    margin-bottom: 14px;
    overflow-wrap: anywhere;
  }

  .signals-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
    margin-bottom: 14px;
  }
  .signal-block {
    background: var(--bg2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 10px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 6px;
    min-width: 0;
  }
  .signal-label {
    font-size: 0.7rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }

  .badge {
    display: inline-block;
    padding: 4px 10px;
    border-radius: 20px;
    font-size: 0.74rem;
    font-weight: 700;
    letter-spacing: 0.02em;
    font-family: var(--mono);
    max-width: 100%;
    overflow-wrap: anywhere;
  }
  .badge.green { background: rgba(63,185,80,0.15);  color: var(--green); border: 1px solid rgba(63,185,80,0.3); }
  .badge.red   { background: rgba(248,81,73,0.15);   color: var(--red);   border: 1px solid rgba(248,81,73,0.3); }
  .badge.amber { background: rgba(210,153,34,0.15);  color: var(--amber); border: 1px solid rgba(210,153,34,0.3); }
  .badge.blue  { background: rgba(88,166,255,0.15);  color: var(--blue);  border: 1px solid rgba(88,166,255,0.3); }

  .badge-sm {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 12px;
    font-size: 0.68rem;
    font-weight: 700;
    font-family: var(--mono);
    white-space: nowrap;
  }
  .badge-sm.green { background: rgba(63,185,80,0.15);  color: var(--green); }
  .badge-sm.red   { background: rgba(248,81,73,0.15);   color: var(--red); }
  .badge-sm.amber { background: rgba(210,153,34,0.15);  color: var(--amber); }
  .badge-sm.blue  { background: rgba(88,166,255,0.15);  color: var(--blue); }

  .interpretacao {
    font-size: 0.87rem;
    color: var(--t2);
    line-height: 1.55;
    margin-bottom: 12px;
    padding: 10px 12px;
    background: var(--bg2);
    border: 1px solid var(--border);
    border-left: 3px solid var(--blue);
    border-radius: 8px;
    overflow-wrap: anywhere;
  }
  .caveat {
    font-size: 0.8rem;
    color: var(--t3);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }

  .method-list { display: grid; gap: 10px; }
  .method-list div { min-width: 0; }
  .method-list dt {
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--t1);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    margin-bottom: 2px;
  }
  .method-list dd {
    font-size: 0.8rem;
    color: var(--t2);
    line-height: 1.5;
    overflow-wrap: anywhere;
  }

  .coverage-card { margin-bottom: 16px; }
  .coverage-grid {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 8px;
    margin-bottom: 12px;
  }
  @media (max-width: 800px) { .coverage-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .coverage-item {
    background: var(--bg2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 10px;
    min-width: 0;
  }
  .coverage-label {
    font-size: 0.67rem;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    overflow-wrap: anywhere;
  }
  .coverage-value {
    font-family: var(--mono);
    font-size: 0.92rem;
    font-weight: 700;
    color: var(--t1);
    margin-top: 2px;
  }
  .coverage-notes {
    list-style: disc;
    padding-left: 18px;
    color: var(--t2);
    font-size: 0.8rem;
    line-height: 1.5;
  }
  .coverage-notes li { overflow-wrap: anywhere; }

  .section-title {
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.07em;
    margin-bottom: 10px;
    margin-top: 20px;
  }

  .charts-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 14px;
    margin-bottom: 18px;
  }
  @media (max-width: 800px) { .charts-grid { grid-template-columns: minmax(0, 1fr); } }
  .chart-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px clamp(12px, 1.5vw, 18px);
    min-width: 0;
    overflow: hidden;
  }
  .chart-card .chart-title {
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    margin-bottom: 10px;
    line-height: 1.4;
    overflow-wrap: anywhere;
  }
  .chart-wrap {
    position: relative;
    height: 200px;
    width: 100%;
    min-width: 0;
  }
  .chart-wrap canvas { max-width: 100% !important; }
  .chart-fallback { display: none; }
  .no-chart .chart-wrap { display: none; }
  .no-chart .chart-fallback { display: block; }
  .fallback-title {
    font-size: 0.7rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    margin-bottom: 4px;
  }
  .chart-fallback p {
    font-size: 0.8rem;
    line-height: 1.5;
    color: var(--t2);
    overflow-wrap: anywhere;
  }

  .research-detail { padding: 0; }
  .research-detail summary {
    min-height: 44px;
    padding: 12px 16px;
    cursor: pointer;
    font-size: 0.82rem;
    font-weight: 700;
    color: var(--t1);
    display: flex;
    align-items: center;
    gap: 8px;
    list-style: none;
  }
  .research-detail summary::-webkit-details-marker { display: none; }
  .research-detail summary::before {
    content: "▸";
    color: var(--t3);
    font-size: 0.8rem;
  }
  .research-detail[open] summary::before { content: "▾"; }
  .research-body {
    border-top: 1px solid var(--border);
    padding: 14px 16px 16px;
    min-width: 0;
  }
  .research-note {
    font-size: 0.8rem;
    color: var(--t2);
    line-height: 1.5;
    margin-bottom: 12px;
    overflow-wrap: anywhere;
  }
  .table-scroll {
    overflow-x: auto;
    max-width: 100%;
    -webkit-overflow-scrolling: touch;
    border: 1px solid var(--border);
    border-radius: 10px;
  }
  table.matrix {
    width: 100%;
    min-width: 820px;
    border-collapse: collapse;
    font-size: 0.8rem;
  }
  table.matrix th {
    text-align: left;
    padding: 8px 10px;
    font-size: 0.66rem;
    font-weight: 700;
    color: var(--t3);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    border-bottom: 1px solid var(--border2);
    white-space: nowrap;
  }
  table.matrix td {
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
    color: var(--t2);
  }
  table.matrix tr:last-child td { border-bottom: none; }
  table.matrix tr.active-row td {
    background: rgba(88,166,255,0.07);
    color: var(--t1);
  }
  table.matrix tr.active-row .scenario-name {
    color: var(--blue);
    font-weight: 700;
  }
  table.matrix .mono { font-family: var(--mono); color: var(--t3); font-size: 0.72rem; }
  table.matrix .scenario-name { font-weight: 600; min-width: 180px; white-space: normal; }
  table.matrix .small-text { font-size: 0.75rem; min-width: 180px; line-height: 1.45; }
  table.matrix tr:hover td { background: var(--bg2); }
  table.matrix tr.active-row:hover td { background: rgba(88,166,255,0.12); }

  @media (max-width: 480px) {
    .signals-grid { grid-template-columns: minmax(0, 1fr); }
    .coverage-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .card, .coverage-card { padding: 14px 12px; }
    .signal-block { padding: 8px; }
  }
"""

    js = """
  var ChartReady = function() {
    return !window.__chartFailed && typeof Chart !== 'undefined';
  };
  var _baseToggle = (typeof toggleTheme === 'function') ? toggleTheme : function() {};
  toggleTheme = function() {
    _baseToggle();
    initCharts();
  };

  var labels = __LABELS__;
  var gexNet = __GEX__;
  var dexNet = __DEX__;
  var vexNet = __VEX__;
  var texNet = __TEX__;

  function isDark() { return document.documentElement.getAttribute('data-theme') === 'dark'; }

  function palette() {
    var d = isDark();
    return {
      grid:  d ? 'rgba(255,255,255,0.08)' : 'rgba(0,0,0,0.08)',
      tick:  d ? '#8b949e' : '#6B6960',
      green: d ? '#3fb950' : '#148A63',
      red:   d ? '#f85149' : '#B33530',
      blue:  d ? '#58a6ff' : '#2E6BBF',
      amber: d ? '#d29922' : '#B8720A',
      gold:  d ? '#d29922' : '#B8720A'
    };
  }

  var charts = {};

  function makeOpts() {
    var p = palette();
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: { duration: 250 },
      plugins: { legend: { display: false }, tooltip: { mode: 'index', intersect: false } },
      scales: {
        x: { ticks: { color: p.tick, font: { size: 10 }, maxRotation: 45, minRotation: 0 }, grid: { color: p.grid } },
        y: { ticks: { color: p.tick, font: { size: 10 } }, grid: { color: p.grid } }
      }
    };
  }

  function buildChart(id, cfg) {
    var element = document.getElementById(id);
    if (!element || !ChartReady()) { return; }
    if (charts[id]) { charts[id].destroy(); }
    charts[id] = new Chart(element.getContext('2d'), cfg);
  }

  function initCharts() {
    if (!ChartReady()) {
      document.body.classList.add('no-chart');
      return;
    }
    document.body.classList.remove('no-chart');
    var p = palette();

    buildChart('chartGex', {
      type: 'bar',
      data: { labels: labels, datasets: [{
        label: 'GEX estático (R$ mi por 1%)',
        data: gexNet,
        backgroundColor: gexNet.map(function(v) { return v === null ? 'rgba(140,140,140,0.3)' : (v >= 0 ? 'rgba(20,138,99,0.65)' : 'rgba(179,53,48,0.65)'); }),
        borderColor: gexNet.map(function(v) { return v === null ? p.tick : (v >= 0 ? p.green : p.red); }),
        borderWidth: 1
      }] },
      options: makeOpts()
    });

    buildChart('chartDex', {
      type: 'bar',
      data: { labels: labels, datasets: [{
        label: 'DEX estático (R$ mi)',
        data: dexNet,
        backgroundColor: dexNet.map(function(v) { return v === null ? 'rgba(140,140,140,0.3)' : (v >= 0 ? 'rgba(20,138,99,0.55)' : 'rgba(179,53,48,0.55)'); }),
        borderColor: dexNet.map(function(v) { return v === null ? p.tick : (v >= 0 ? p.green : p.red); }),
        borderWidth: 1
      }] },
      options: makeOpts()
    });

    buildChart('chartVex', {
      type: 'bar',
      data: { labels: labels, datasets: [{
        label: 'VEX (vega × OI, mi; escala não confirmada)',
        data: vexNet,
        backgroundColor: vexNet.map(function(v) { return v === null ? 'rgba(140,140,140,0.3)' : (v >= 0 ? 'rgba(46,107,191,0.55)' : 'rgba(184,114,10,0.55)'); }),
        borderColor: vexNet.map(function(v) { return v === null ? p.tick : (v >= 0 ? p.blue : p.amber); }),
        borderWidth: 1
      }] },
      options: makeOpts()
    });

    var texCum = texNet;
    buildChart('chartTex', {
      type: 'line',
      data: { labels: labels, datasets: [{
        label: 'TEX acumulado (mi; theta × OI, unidade bruta)',
        data: texCum,
        borderColor: p.gold,
        backgroundColor: 'rgba(184,114,10,0.12)',
        borderWidth: 2,
        pointRadius: 2,
        fill: true,
        tension: 0.3
      }] },
      options: makeOpts()
    });
  }

  if (ChartReady()) {
    initCharts();
  } else {
    document.body.classList.add('no-chart');
  }
"""
    js = (js
          .replace("__LABELS__", chart_strikes)
          .replace("__GEX__", chart_gex_net)
          .replace("__DEX__", chart_dex_net)
          .replace("__VEX__", chart_vex_net)
          .replace("__TEX__", chart_tex_net))

    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>BOVA11 Diagnóstico 4D — {escape(date_br)}</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js" onerror="window.__chartFailed = true"></script>
<script src="shared.js"></script>
<style>{css}</style>
</head>
<body>

<header class="page-header">
  <div class="header-left">
    <h1>BOVA11 Diagnóstico 4D</h1>
    <div class="subtitle">Data-base {escape(date_br)} ({escape(str(ref_tag))}) &middot; Spot D R$ {spot_str} &middot; variação {pct_str} vs D-1 R$ {spot_d1_str}</div>
  </div>
  <button class="theme-btn" id="theme-btn" type="button" onclick="toggleTheme()" aria-label="Alternar tema claro e escuro">◐ Tema</button>
</header>

<main class="container">

  <p class="method-note">Leitura descritiva e condicional dos sinais agregados, não previsão de direção, força ou probabilidade. Convenção modelada call+/put− (não representa posição observada de participantes); valores em R$ com multiplicador 1. GEX: R$ mi por movimento de 1% no spot. DEX: R$ em delta financeiro. VEX: Σ vega × OI, escala do provedor não confirmada. TEX legado: Σ theta × OI na unidade do arquivo. Base diária não confirmada.</p>

  <div class="stats-strip">
    <div class="stat-card">
      <div class="label">Spot D</div>
      <div class="value mono">R$ {spot_str}</div>
      <div class="sub" style="color:var(--{pct_color});">Variação {pct_str} vs D-1</div>
    </div>
    <div class="stat-card">
      <div class="label">Gamma Flip</div>
      <div class="value mono">{gfstr}</div>
      <div class="sub">{gf_sub}</div>
    </div>
    <div class="stat-card">
      <div class="label">GEX (R$ mi / 1%)</div>
      <div class="value mono {gex_val_cls}">{gex_str}</div>
      <div class="sub">{gex_sub}</div>
    </div>
    <div class="stat-card">
      <div class="label">DEX (R$)</div>
      <div class="value mono {dex_val_cls}">{dex_str}</div>
      <div class="sub">{dex_sub}</div>
    </div>
    <div class="stat-card">
      <div class="label">VEX (vega × OI)</div>
      <div class="value mono {vex_val_cls}">{vex_str}</div>
      <div class="sub">{vex_sub}</div>
    </div>
    <div class="stat-card">
      <div class="label">TEX (theta × OI)</div>
      <div class="value mono {tex_val_cls}">{tex_str}</div>
      <div class="sub">{tex_sub}</div>
    </div>
  </div>

  {per_strike.get("observed_detail", "")}

  <div class="main-row">

    <section class="card" aria-labelledby="scenario-heading">
      <div class="card-title" id="scenario-heading">Cenário condicional observado</div>
      <div class="scenario-name-large">{escape(scenario_name)}</div>
      <div class="scenario-num">Combinação #{escape(str(scenario_num))} da matriz descritiva de 16 sinais</div>

      <div class="signals-grid">
        <div class="signal-block">
          <span class="signal-label">GEX</span>
          <span class="badge {gex_badge_cls}">{_signal_display("gex", sig_gex)}</span>
        </div>
        <div class="signal-block">
          <span class="signal-label">DEX</span>
          <span class="badge {dex_badge_cls}">{_signal_display("dex", sig_dex)}</span>
        </div>
        <div class="signal-block">
          <span class="signal-label">VEX</span>
          <span class="badge {vex_badge_cls}">{_signal_display("vex", sig_vex)}</span>
        </div>
        <div class="signal-block">
          <span class="signal-label">TEX</span>
          <span class="badge {tex_badge_cls}">{_signal_display("tex", sig_tex)}</span>
        </div>
      </div>

      <div class="interpretacao">{interpretacao}</div>
      <p class="caveat">Sinais acima são cortes descritivos das somas observadas. Não há direção, força ou probabilidade validadas, nem recomendação automática de operações.</p>
    </section>

    <section class="card" aria-labelledby="method-heading">
      <div class="card-title" id="method-heading">Método, unidades e limites</div>
      <dl class="method-list">
        <div>
          <dt>GEX estático</dt>
          <dd>R$ mi por movimento de 1% no spot: 0,01 × spot² × Σ(gamma_call × OI_call − gamma_put × OI_put), multiplicador 1. Convenção modelada call+/put−, não posição observada.</dd>
        </div>
        <div>
          <dt>DEX estático</dt>
          <dd>R$ em delta financeiro: spot × Σ(delta assinado × OI), multiplicador 1 — não é delta em cotas. O sinal descreve a soma modelada, não uma direção futura.</dd>
        </div>
        <div>
          <dt>VEX</dt>
          <dd>Σ(vega × OI) em unidades do arquivo — vega, não vanna; escala do provedor não confirmada. Se a IV vier em unidade decimal, +1 ponto percentual equivale a 0,01 e a exposição desta fotografia seria {vex_decimal_text}. O corte fixo de {_fmt_br(VEX_HIGH_THRESHOLD_M, 2)} mi na unidade bruta é mantido até confirmação da escala.</dd>
        </div>
        <div>
          <dt>TEX</dt>
          <dd>Σ(theta × OI) em milhões de unidades brutas. A base diária do arquivo não foi confirmada. Multiplicador 1. O corte fixo de {_fmt_br(TEX_HIGH_THRESHOLD_M, 2)} mi é descritivo e não tem probabilidade validada.</dd>
        </div>
        <div>
          <dt>Gamma flip</dt>
          <dd>Cruzamento de sinal zero na curva GEX(spot) modelada com IV observada; exige cobertura de IV 100%. É independente do GEX estático e não deve ser preenchido por ele.</dd>
        </div>
      </dl>
    </section>
  </div>

  <section class="coverage-card" aria-labelledby="coverage-heading">
    <div class="card-title" id="coverage-heading">Cobertura e ressalvas</div>
    <p class="method-note">OI informado nos vencimentos carregados · {oi_text} contratos. A cobertura indica a parcela desse OI com cada grega disponível.</p>
    <div class="coverage-grid">{coverage_items}</div>
    <ul class="coverage-notes">{coverage_notes_html}</ul>
  </section>

  <div class="section-title">Séries por strike</div>
  {'<p class="method-note">Séries parciais · somente contribuições observadas. O TEX acumula as parcelas disponíveis. Lacunas indicam ausência de dados.</p>' if partial_charts else ''}
  <div class="charts-grid">
    <div class="chart-card">
      <div class="chart-title">GEX estático por strike — R$ mi por 1% no spot</div>
      <div class="chart-wrap"><canvas id="chartGex" role="img" aria-label="Gráfico de GEX estático por strike"></canvas></div>
      <div class="chart-fallback"><div class="fallback-title">Resumo textual</div><p>{escape(gex_summary)}</p></div>
    </div>
    <div class="chart-card">
      <div class="chart-title">DEX estático por strike — R$ mi (Δ × OI × spot)</div>
      <div class="chart-wrap"><canvas id="chartDex" role="img" aria-label="Gráfico de DEX estático por strike"></canvas></div>
      <div class="chart-fallback"><div class="fallback-title">Resumo textual</div><p>{escape(dex_summary)}</p></div>
    </div>
    <div class="chart-card">
      <div class="chart-title">VEX por strike — mi em vega × OI (escala não confirmada)</div>
      <div class="chart-wrap"><canvas id="chartVex" role="img" aria-label="Gráfico de VEX por strike"></canvas></div>
      <div class="chart-fallback"><div class="fallback-title">Resumo textual</div><p>{escape(vex_summary)}</p></div>
    </div>
    <div class="chart-card">
      <div class="chart-title">TEX acumulado por strike — mi (theta × OI, unidade bruta)</div>
      <div class="chart-wrap"><canvas id="chartTex" role="img" aria-label="Gráfico de TEX acumulado por strike"></canvas></div>
      <div class="chart-fallback"><div class="fallback-title">Resumo textual</div><p>{escape(tex_summary)}</p></div>
    </div>
  </div>

  <details class="research-detail">
    <summary>Matriz de pesquisa 4D — 16 combinações (detalhe descritivo)</summary>
    <div class="research-body">
      <p class="research-note">Mapa descritivo das 16 combinações dos quatro sinais observados; não é tabela de probabilidades nem recomendação. Cobertura desta fotografia: Gamma {_fmt_pct_br(coverage.get('gamma'))}, Delta {_fmt_pct_br(coverage.get('delta'))}, Vega {_fmt_pct_br(coverage.get('vega'))}, Theta {_fmt_pct_br(coverage.get('theta'))}, IV na curva modelada {'N/A' if iv_cov is None else _fmt_pct_br(iv_cov)}. Frequência histórica só é exibida quando documentada na auditoria de 17/12/2026, que tratou reconstruções restritas e amplas sem validar direção, força ou alerta extremo.</p>
      <div class="table-scroll" role="region" aria-label="Matriz descritiva 4D" tabindex="0">
        <table class="matrix">
          <thead>
            <tr>
              <th>#</th>
              <th>GEX</th>
              <th>DEX</th>
              <th>VEX</th>
              <th>TEX</th>
              <th>Leitura descritiva</th>
              <th>Frequência histórica documentada</th>
            </tr>
          </thead>
          <tbody>
            {table_rows}
          </tbody>
        </table>
      </div>
    </div>
  </details>

</main>

<script>{js}</script>
</body>
</html>"""

    return html


# ═══════════════════════════════════════════════════════════════
# 6. MAIN
# ═══════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="BOVA11 Diagnostico 4D — GEX+DEX+VEX+TEX -> 16 Cenarios"
    )
    parser.add_argument("--data-dir",  required=True,              help="Diretorio com os CSVs B3")
    parser.add_argument("--output",    required=True,              help="Caminho do HTML de saida")
    parser.add_argument("--ref-date",  required=True,              help="Data de referencia ISO (ex: 2026-03-25)")
    parser.add_argument("--ref-tag",   required=True,              help="Tag original do CSV (ex: 25mar)")
    parser.add_argument("--spot-d",    required=True, type=float,  help="Spot price D")
    parser.add_argument("--spot-d1",   required=True, type=float,  help="Spot price D-1")
    args = parser.parse_args()

    print(f"  [15/15] BOVA11 Diagnostico 4D")
    print(f"  Referencia: {args.ref_date} (tag: {args.ref_tag})")
    print(f"  Spot D: {args.spot_d:.2f}  |  Spot D-1: {args.spot_d1:.2f}")

    # 1. Discover CSV files
    expirations = discover_expirations_with_volume(args.data_dir, args.ref_tag)

    if not expirations:
        print(f"  ERRO: Nenhum CSV encontrado em '{args.data_dir}' para tag '{args.ref_tag}'")
        sys.exit(1)

    print(f"  Vencimentos encontrados: {list(expirations.keys())}")

    files = [os.path.abspath(item["close"]) for item in expirations.values() if item.get("close")]
    session = ingest_session(args.ref_date, files, data_dir=args.data_dir)
    chains = {item["label"]: item["records"] for item in session["expiries"]}
    expired = [label for label in expirations
               if gamma_model._resolve_session_and_expiry_t(label, args.ref_tag, args.ref_date) == 0]
    empty = [label for label in expirations if label not in chains and label not in expired]
    market_expiries = []
    model_expiries = []
    all_rows = []
    for label, rows in chains.items():
        for row in rows:
            for side in ("call", "put"):
                for greek in ("gamma", "delta", "vega", "theta"):
                    key = f"{side}_{greek}"
                    row.setdefault(key, None)
                    row[key + "_valid"] = greek_is_valid(row[key], greek)
        all_rows.extend(rows)
        profile_rows = [
            {"strike": row["strike"], **{
                f"{side[0]}_{field}": row.get(f"{side}_{field}")
                for side in ("call", "put") for field in ("ticker", "oi", "iv", "bid", "ask")
            }} for row in rows
        ]
        model_expiries.append((label, profile_rows))
        volumes = load_volume_csv(expirations[label].get("volume"), label)
        market_expiries.append(_build_expiry_market(label, rows, volumes, args.ref_date))
        print(f"    {label}: {len(rows)} strikes carregados")

    if not all_rows:
        sys.exit("Nenhum contrato válido nos arquivos da sessão.")

    per_strike = calc_greeks(all_rows, args.spot_d)
    model = summarize_gamma_profiles(model_expiries, args.ref_tag, args.spot_d, session_iso=args.ref_date)
    collection_warning = missing_previous_expiries(args.data_dir, args.ref_tag, args.ref_date)
    collection_warning["empty_expiries"] = sorted(set(empty + model["empty_expiries"]))
    collection_warning["expired_expiries"] = expired
    per_strike["collection_warning"] = collection_warning
    incomplete = bool(collection_warning["missing_expiries"] or collection_warning["empty_expiries"])
    if incomplete or any(row[side + "_oi"] is None for row in all_rows for side in ("call", "put")):
        per_strike["coverage"] = dict.fromkeys(per_strike["coverage"])
        model.update(flip=None, iv_coverage=None)
    uncovered = [label for label, rows in chains.items()
                 if not any(row[side + "_gamma_valid"] for row in rows for side in ("call", "put"))]
    collection_warning["no_gamma"] = uncovered
    per_strike["observed_detail"] = observed_detail(chains, args.spot_d, incomplete)

    per_strike["observed_detail"] += research_detail(session, args, collection_warning)

    # 5. Aggregate totals (in millions)
    total_gex = sum(per_strike["gex_net"]) / 1e6 if per_strike["coverage"]["gamma"] == 1 else None
    total_dex = sum(per_strike["dex_net"]) / 1e6 if per_strike["coverage"]["delta"] == 1 else None
    total_vex = sum(per_strike["vex_net"]) / 1e6 if per_strike["coverage"]["vega"] == 1 else None
    total_tex = sum(per_strike["tex_net"]) / 1e6 if per_strike["coverage"]["theta"] == 1 else None

    if total_gex is None:
        gex_descoberto = None
    elif total_gex >= 0:
        gex_descoberto = sum(abs(v) for v in per_strike["gex_net"] if v < 0) / 1e6
    else:
        gex_descoberto = sum(abs(v) for v in per_strike["gex_net"] if v > 0) / 1e6

    gamma_flip = model["flip"] if not collection_warning["missing_expiries"] else None
    per_strike["gamma_model"] = model

    print(f"  GEX: {fmt_m(total_gex)}  DEX: {fmt_m(total_dex)}  VEX: {fmt_m(total_vex)}  TEX: {fmt_m(total_tex)}")
    flip_display = f"{gamma_flip:.2f}" if gamma_flip is not None else "N/A"
    print(f"  Gamma Flip: {flip_display}  |  GEX Descoberto: {fmt_m(gex_descoberto)}")

    # 6. Determine signals and scenario
    sig_gex, sig_dex, sig_vex, sig_tex = determine_signals(total_gex, total_dex, total_vex, total_tex)
    if collection_warning["missing_expiries"] or collection_warning["empty_expiries"]:
        sig_gex = sig_dex = sig_vex = sig_tex = "N/A"
    scenario_key = (sig_gex, sig_dex, sig_vex, sig_tex)

    print(f"  Sinais: GEX={sig_gex}  DEX={sig_dex}  VEX={sig_vex}  TEX={sig_tex}")
    print(f"  Cenario condicional: {SCENARIOS[scenario_key][1] if scenario_key in SCENARIOS else 'N/A — gregos incompletos ou neutros'}")

    # Compatibilidade de API e de teste: a função legada é chamada com estrutura
    # vazia para não gerar indicações automáticas; nada disso é exibido no HTML.
    strategy_suggestions = generate_strategy_suggestions(
        estrutura="",
        expiries=market_expiries,
        spot=args.spot_d,
        gamma_flip=gamma_flip,
        sig_dex=sig_dex,
    )

    # 7. Generate HTML
    html = build_html(
        ref_date       = args.ref_date,
        ref_tag        = args.ref_tag,
        spot_d         = args.spot_d,
        spot_d1        = args.spot_d1,
        total_gex      = total_gex,
        total_dex      = total_dex,
        total_vex      = total_vex,
        total_tex      = total_tex,
        gex_descoberto = gex_descoberto,
        gamma_flip     = gamma_flip,
        sig_gex        = sig_gex,
        sig_dex        = sig_dex,
        sig_vex        = sig_vex,
        sig_tex        = sig_tex,
        scenario_key   = scenario_key,
        per_strike     = per_strike,
        strategy_suggestions = strategy_suggestions,
    )

    # 8. Write output
    out_dir = os.path.dirname(args.output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"  HTML gerado: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
