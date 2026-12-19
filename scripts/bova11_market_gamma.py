#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 Market Gamma
-------------------
Gera a curva de gamma líquida por strike no dia de referência,
com visão agregada e por vencimento.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from bova11_shared import calc_gex_components, resolve_spot, find_profile_roots, expiry_label_to_iso_nearest, tag_to_iso_nearest, parse_b3_close_csv
import bova11_tex_dex_vex as gamma_model
import bova11_exposure_scenarios as exposure_scenarios
from bova11_expiry_family import matches_expiry_label


MESES_NUM = {
    "jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
    "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12,
}


def _p(raw: str) -> float:
    s = str(raw).strip().replace("%", "")
    if s in ("", "-", "--", "None"):
        return 0.0
    mult = 1.0
    if s.endswith("k"):
        s = s[:-1]
        mult = 1_000.0
    elif s.endswith("M"):
        s = s[:-1]
        mult = 1_000_000.0
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s) * mult
    except Exception:
        return 0.0


def normalize_tag(tag: str) -> str:
    return re.sub(r"(pos|pre)([a-z]{3})$", r"\2", tag.lower())


def tag_to_iso(tag: str, year: int) -> str:
    t = normalize_tag(tag)
    m = re.match(r"(\d{1,2})([a-z]{3})$", t)
    if not m:
        return f"{year}-01-01"
    return f"{year}-{MESES_NUM.get(m.group(2), 1):02d}-{int(m.group(1)):02d}"


def is_primary_close(filename: str) -> bool:
    lower = filename.lower()
    return (
        lower.endswith(".csv")
        and "fechamento" in lower
        and "volume" not in lower
        and " copy" not in lower
    )


def extract_tag(filename: str) -> Optional[str]:
    m = re.search(r"fechamento__([a-zA-Z0-9]+)_\.csv$", filename)
    if m:
        return m.group(1)
    m = re.search(r"fechamento \(([a-zA-Z0-9]+)\)\.csv$", filename)
    if m:
        return m.group(1)
    return None


def extract_label(filename: str) -> str:
    m = re.match(r"venc_(.+?)_fechamento__", filename)
    if m:
        return m.group(1).replace("_", " ")
    m = re.match(r"venc (.+?) fechamento", filename)
    if m:
        return m.group(1)
    return ""


def discover_expiries_for_tag(data_dir: str, ref_tag: str, ref_date: Optional[str] = None) -> List[dict]:
    out = []
    target = normalize_tag(ref_tag)
    reference = ref_date or tag_to_iso(ref_tag, datetime.now().year)
    patterns = [
        os.path.join(data_dir, "venc * fechamento (*).csv"),
        os.path.join(data_dir, "venc_*_fechamento__*_.csv"),
    ]
    seen = set()
    for pat in patterns:
        for path in glob.glob(pat):
            fn = os.path.basename(path)
            if not is_primary_close(fn):
                continue
            tag = extract_tag(fn)
            if not tag or normalize_tag(tag) != target:
                continue
            label = extract_label(fn)
            if not label:
                continue
            key = (label.lower(), os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)
            out.append({"label": label, "path": path})
    out.sort(key=lambda x: (
        expiry_label_to_iso_nearest(x["label"], reference) or "9999-99-99",
        x["label"].lower(),
    ))
    return out


def missing_previous_expiries(data_dir, tag, ref_date: Optional[str] = None):
    reference = ref_date or tag_to_iso(tag, datetime.now().year)
    tags = {extract_tag(os.path.basename(path)) for path in glob.glob(os.path.join(data_dir, "*.csv"))
            if is_primary_close(os.path.basename(path))}
    resolved = {value: tag_to_iso_nearest(value, reference) for value in tags if value}
    previous = [value for value, iso in resolved.items() if iso and reference and iso < reference]
    previous_tag = max(previous, key=lambda value: tag_to_iso_nearest(value, reference)) if previous else None
    current = {entry["label"] for entry in discover_expiries_for_tag(data_dir, tag, reference)}
    prior = {entry["label"] for entry in discover_expiries_for_tag(data_dir, previous_tag, reference)} if previous_tag else set()
    missing = [label for label in (prior - current)
               if (expiry_label_to_iso_nearest(label, reference) or reference) > reference]
    missing.sort(key=lambda label: (
        expiry_label_to_iso_nearest(label, reference) or "9999-99-99", label.lower()))
    return {"previous_tag": previous_tag, "missing_expiries": missing}


def previous_session_context(data_dir: str, ref_tag: str, ref_iso: str, spot_history_file: Optional[str] = None):
    """Carrega a sessão anterior (tag, data, spot e cadeias) quando disponível."""
    tags = set()
    for path in glob.glob(os.path.join(data_dir, "*.csv")):
        fn = os.path.basename(path)
        if not is_primary_close(fn):
            continue
        tag = extract_tag(fn)
        if tag:
            tags.add(tag)
    resolved = {}
    for tag in tags:
        iso = tag_to_iso_nearest(tag, ref_iso)
        if iso and iso < ref_iso:
            resolved[tag] = iso
    if not resolved:
        return {"available": False, "reason": "Sessão anterior não encontrada."}
    prev_tag = max(resolved, key=lambda tag: resolved[tag])
    prev_iso = resolved[prev_tag]
    expiry_entries = discover_expiries_for_tag(data_dir, prev_tag, prev_iso)
    prev_rows = {}
    for entry in expiry_entries:
        if gamma_model._resolve_session_and_expiry_t(entry["label"], prev_tag, prev_iso) == 0:
            continue
        rows = gamma_model.parse_csv(entry["path"], ref_date=prev_iso)
        if rows:
            prev_rows[entry["label"]] = rows
    prev_spot = None
    if spot_history_file:
        try:
            with open(spot_history_file, encoding="utf-8") as fh:
                payload = json.load(fh)
            prev_spot = payload.get(prev_iso, {}).get("spot")
        except (OSError, ValueError, TypeError):
            prev_spot = None
    if not prev_rows:
        return {"available": False, "reason": "Sessão anterior sem cadeias válidas.", "previous_tag": prev_tag, "previous_iso": prev_iso}
    return {
        "available": True,
        "previous_tag": prev_tag,
        "previous_iso": prev_iso,
        "previous_spot": float(prev_spot) if prev_spot is not None else None,
        "rows": prev_rows,
    }


def greek_is_valid(raw, greek="gamma"):
    value = gamma_model.parse_num(raw)
    return value is not None and math.isfinite(value) and (value >= 0 if greek in ("gamma", "vega") else True)


def summarize_gamma_profiles(expiries, tag, spot, session_iso=None):
    """Reprice every expiry on the same spot grid before finding aggregate roots."""
    rows = [row for _, chain in expiries for row in chain]
    grid = gamma_model.build_spot_grid(rows, spot)
    summaries = [gamma_model.gamma_profile_summary(chain, label, tag, spot, spot_range=grid, session_iso=session_iso)
                 for label, chain in expiries]
    active = [summary for summary in summaries if summary.get("regime") != "Expirado"]
    empty = [label for (label, _), summary in zip(expiries, summaries)
             if summary.get("regime") != "Expirado" and summary.get("oi_total") == 0]
    oi_known = all(summary.get("oi_total") is not None for summary in active)
    total_oi = sum(summary.get("oi_total", 0) for summary in active) if oi_known else None
    valid_oi = sum(summary.get("oi_with_iv", 0) for summary in active)
    coverage = valid_oi / total_oi if total_oi else 0.0
    profile = gamma_model.aggregate_spot_profiles([summary["profile"] for summary in active])
    roots = find_profile_roots(profile) if coverage == 1.0 and not empty else []
    current = min(profile, key=lambda row: abs(row["spot"] - spot)) if profile else {}
    value = current.get("gex_net")
    regime = ("Long Gamma" if value > 0 else "Short Gamma" if value < 0 else "Neutro") if coverage == 1 and value is not None and not empty else "Indisponível"
    return {"profile": profile, "flip": min(roots, key=lambda value: abs(value - spot)) if roots else None,
            "flips": roots, "iv_coverage": coverage, "regime": regime,
            "empty_expiries": empty,
            "expired_expiries": [label for (label, _), summary in zip(expiries, summaries)
                                 if summary.get("regime") == "Expirado"]}


def parse_gamma_curve(path: str, label: str, spot: float, *, ref_date=None) -> Dict[float, dict]:
    curve: Dict[float, dict] = {}
    for row in parse_b3_close_csv(path, ref_date=ref_date):
        if not matches_expiry_label(row["call_ticker"], row["put_ticker"], label):
            continue
        strike = row["strike"]
        c_oi, p_oi = row["call_oi"], row["put_oi"]
        if strike is None or strike <= 0:
            continue
        c_gamma = row["call_gamma"] if greek_is_valid(row["call_gamma"]) else 0.0
        p_gamma = row["put_gamma"] if greek_is_valid(row["put_gamma"]) else 0.0

        call_g, put_g, net_g = calc_gex_components(
            call_gamma=c_gamma,
            put_gamma=p_gamma,
            call_oi=c_oi,
            put_oi=p_oi,
            spot=spot,
        )

        if strike not in curve:
            curve[strike] = {"call_available": 0.0, "put_available": 0.0, "net_available": 0.0, "oi_total": 0.0, "oi_with_gamma": 0.0, "call_missing": False, "put_missing": False}
        values = curve[strike]
        values["call_available"] += call_g
        values["put_available"] += put_g
        values["net_available"] += net_g
        values["call_missing"] |= c_oi is None or (c_oi > 0 and not greek_is_valid(row["call_gamma"]))
        values["put_missing"] |= p_oi is None or (p_oi > 0 and not greek_is_valid(row["put_gamma"]))
        values["call"] = None if values["call_missing"] else values["call_available"]
        values["put"] = None if values["put_missing"] else values["put_available"]
        values["net"] = None if values["call_missing"] or values["put_missing"] else values["net_available"]
        values["oi_total"] = (values["oi_total"] + c_oi + p_oi
                              if values["oi_total"] is not None and c_oi is not None and p_oi is not None else None)
        curve[strike]["oi_with_gamma"] += ((c_oi or 0) if greek_is_valid(row["call_gamma"]) else 0) + ((p_oi or 0) if greek_is_valid(row["put_gamma"]) else 0)
    return curve


def find_flip(strikes: List[float], nets: List[float]) -> Optional[float]:
    roots = find_profile_roots([{"spot": strike, "gex_net": net} for strike, net in zip(strikes, nets)])
    return roots[0] if roots else None


def fetch_spot_close(ref_iso: str) -> Optional[float]:
    try:
        import yfinance as yf
    except Exception:
        return None
    d = datetime.strptime(ref_iso, "%Y-%m-%d").date()
    start = (d - timedelta(days=7)).isoformat()
    end = (d + timedelta(days=7)).isoformat()
    try:
        hist = yf.Ticker("BOVA11.SA").history(start=start, end=end)
    except Exception:
        return None
    if hist is None or len(hist) == 0:
        return None
    by_day = {}
    for idx, row in hist.iterrows():
        try:
            by_day[idx.date().isoformat()] = float(row["Close"])
        except Exception:
            pass
    if ref_iso in by_day:
        return by_day[ref_iso]
    prev = [k for k in by_day.keys() if k <= ref_iso]
    if prev:
        return by_day[sorted(prev)[-1]]
    return None


def to_curve_payload(curve: Dict[float, dict], spot: float, model=None, strike_min=None, strike_max=None) -> dict:
    strikes = sorted(curve.keys())
    calls = [curve[s]["call"] for s in strikes]
    puts = [curve[s]["put"] for s in strikes]
    nets = [curve[s]["net"] for s in strikes]

    if not strikes:
        return {
            "strikes": [], "call": [], "put": [], "net": [],
            "spot": spot, "flip": None, "gamma_atual": None,
            "gamma_min_neg": None, "gamma_max_pos": None, "gamma_score": None,
            "gamma_coverage": 0.0, "iv_coverage": 0.0, "regime": None, "spot_profile": [],
            "static_regime": None, "model_regime": None,
            "static": {"method": "Gamma do CSV B3 por strike (estático)", "regime": None,
                       "gamma_atual": None, "gamma_coverage": 0.0, "gamma_score": None,
                       "gamma_min_neg": None, "gamma_max_pos": None,
                       "fracao_cobertura": 0.0},
            "modeled": {"method": "Merton/Black-Scholes por spot com IV observada",
                        "regime": None, "flip": None, "flips": [], "iv_coverage": 0.0,
                        "flip_unavailable_reason": "Sem strikes visíveis para o modelo"},
        }

    gamma_atual = sum(nets) if all(value is not None for value in nets) else None
    gamma_available = sum(curve[strike].get("net_available", curve[strike]["net"] or 0) for strike in strikes)
    oi_known = all(curve[s].get("oi_total", 0) is not None for s in strikes)
    oi_total = sum(curve[s].get("oi_total", 0) for s in strikes) if oi_known else None
    oi_valid = sum(curve[s].get("oi_with_gamma", 0) for s in strikes)
    gamma_coverage = (oi_valid / oi_total if oi_total else 1.0) if oi_known else 0.0
    if gamma_coverage < 1:
        gamma_atual = None
    max_abs = max((abs(v) for v in nets if v is not None), default=1.0)
    gamma_score = (gamma_atual / max_abs if max_abs > 0 else 0.0) if gamma_atual is not None else None

    min_neg = None
    neg_points = [(s, v) for s, v in zip(strikes, nets) if v is not None and v < 0]
    if neg_points:
        min_neg = min(neg_points, key=lambda x: x[1])

    max_pos = None
    pos_points = [(s, v) for s, v in zip(strikes, nets) if v is not None and v > 0]
    if pos_points:
        max_pos = max(pos_points, key=lambda x: x[1])

    visible = [i for i, strike in enumerate(strikes)
               if (strike_min is None or strike >= strike_min) and (strike_max is None or strike <= strike_max)]
    static_regime = ("Long Gamma" if gamma_atual > 0 else "Short Gamma" if gamma_atual < 0 else "Neutro") if gamma_coverage == 1 and gamma_atual is not None else None
    model_flip = model.get("flip") if model else None
    model_flips = list(model.get("flips", [])) if model else []
    model_iv_coverage = model.get("iv_coverage") if model else None
    model_regime = model.get("regime") if model else None
    if not model:
        model_reason = "Perfil modelado indisponível para esta seleção"
    elif model_iv_coverage is None or model_iv_coverage < 1:
        model_reason = "Cobertura de IV observada insuficiente para o flip modelado"
    elif model_flip is None:
        model_reason = "Cobertura completa, mas sem troca de sinal de GEX(spot)"
    else:
        model_reason = None
    min_neg_value = {"strike": min_neg[0], "value": min_neg[1]} if min_neg else None
    max_pos_value = {"strike": max_pos[0], "value": max_pos[1]} if max_pos else None
    return {
        "strikes": [strikes[i] for i in visible],
        "call": [calls[i] for i in visible],
        "put": [puts[i] for i in visible],
        "net": [nets[i] for i in visible],
        "chart_net": [nets[i] if nets[i] is not None else (
            curve[strikes[i]].get("net_available") if curve[strikes[i]].get("oi_with_gamma") else None
        ) for i in visible],
        "spot": spot,
        "flip": model_flip,
        "spot_profile": model.get("profile", []) if model else [],
        "iv_coverage": model_iv_coverage,
        "gamma_coverage": gamma_coverage,
        "regime": static_regime,
        "static_regime": static_regime,
        "model_regime": model_regime,
        "gamma_atual": gamma_atual,
        "gamma_available": gamma_available,
        "gamma_min_neg": min_neg_value,
        "gamma_max_pos": max_pos_value,
        "gamma_score": gamma_score,
        "static": {
            "method": "Gamma do CSV B3 por strike (estático)",
            "origin": "Gamma observado nos CSVs B3; GEX é hipótese call+/put− e não posição observada de dealers",
            "units": "R$ por movimento de 1% do spot",
            "regime": static_regime,
            "gamma_atual": gamma_atual,
            "gamma_coverage": gamma_coverage,
            "gamma_score": gamma_score,
            "gamma_min_neg": min_neg_value,
            "gamma_max_pos": max_pos_value,
        },
        "modeled": {
            "method": "Merton/Black-Scholes por spot com IV observada",
            "origin": "IV e OI observados; perfil modelado sob hipótese call+/put−",
            "units": "R$ por movimento de 1% do spot",
            "regime": model_regime,
            "flip": model_flip,
            "flips": model_flips,
            "iv_coverage": model_iv_coverage,
            "flip_unavailable_reason": model_reason,
            "stability": model.get("stability") if model else None,
            "flip_distance_brl": _stability_value(model, "nearest", "distance_brl"),
            "flip_distance_pct": _stability_value(model, "nearest", "distance_pct"),
            "elasticity": _stability_value(model, "root", "elasticity"),
            "elasticity_suppressed": _stability_value(model, "root", "elasticity_suppressed"),
            "elasticity_suppression_reason": _stability_value(model, "root", "elasticity_suppression_reason"),
            "pairing": _stability_value(model, "root", "pairing"),
            "stability_status": _stability_value(model, "root", "status"),
        },
    }


def _stability_value(model, kind, key):
    if not model:
        return None
    stability = model.get("stability")
    if not isinstance(stability, dict):
        return None
    if kind == "root":
        return stability.get(key)
    nearest = None
    for item in stability.get("roots_detail", []) or []:
        if item.get("is_nearest"):
            nearest = item
            break
    return nearest.get(key) if nearest else None


def build_html(payload: dict) -> str:
    js = json.dumps(payload, ensure_ascii=False)
    html = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Market Gamma</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
  <script src="shared.js"></script>
  <style>
    :root {
      --bg:#f4f6fb; --surface:#ffffff; --surface2:#eef2fa; --text:#111827; --muted:#5b6577;
      --line:#d4ddeb; --blue:#2563eb; --green:#15803d; --red:#b91c1c; --gold:#b45309;
      --font:'Instrument Sans',system-ui,sans-serif; --mono:'JetBrains Mono',ui-monospace,monospace;
    }
    [data-theme="dark"] {
      --bg:#0f172a; --surface:#111c31; --surface2:#1a2a45; --text:#e7edf7; --muted:#9fb0c8;
      --line:#314a70; --blue:#60a5fa; --green:#4ade80; --red:#f87171; --gold:#facc15;
    }
    *{box-sizing:border-box;margin:0;padding:0}
    html,body{max-width:100%;overflow-x:hidden}
    body{background:var(--bg);color:var(--text);font-family:var(--font);padding:16px;line-height:1.45}
    #theme-toggle{position:fixed;top:10px;right:10px;z-index:10;border:1px solid var(--line);background:var(--surface);color:var(--text);min-height:44px;min-width:44px;padding:8px 12px;border-radius:10px;cursor:pointer;font:600 .9rem var(--font)}
    #theme-toggle:focus-visible,.sel:focus-visible,.view-btn:focus-visible{outline:3px solid var(--blue);outline-offset:2px}
    .page{max-width:1360px;margin:0 auto;min-width:0}
    h1{text-align:center;font-size:clamp(1.7rem,6vw,2.8rem);letter-spacing:-.03em;margin:6px 0 10px;padding-right:72px}
    h2{font-size:clamp(1rem,3.4vw,1.2rem);margin-bottom:4px}
    .bar{display:flex;gap:10px;justify-content:center;align-items:center;flex-wrap:wrap;margin-bottom:10px;min-width:0}
    .sel{min-height:44px;max-width:100%;border:1px solid var(--line);background:var(--surface);color:var(--text);padding:8px 12px;border-radius:10px;font-weight:600;font-size:1rem}
    #meta{flex:1 1 240px;min-width:0;font-size:.9rem;color:var(--muted);border:0;background:transparent;padding:4px 0;text-align:center}
    .view-toggle{display:flex;gap:8px;flex-wrap:wrap;justify-content:center}
    .view-btn{min-height:44px;border:1px solid var(--line);background:var(--surface);color:var(--text);border-radius:10px;padding:8px 12px;font-weight:600;cursor:pointer;font-size:.9rem}
    .view-btn[aria-pressed="true"]{background:var(--blue);border-color:var(--blue);color:#fff}
    .method{color:var(--muted);margin:0 auto 12px;max-width:960px;font-size:.88rem;text-align:center}
    .panels{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;margin-top:14px}
    .panel{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:14px;min-width:0}
    .panel-head{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:baseline;justify-content:space-between;margin-bottom:6px}
    .tag{font:.72rem var(--mono);color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
    .panel p{font-size:.9rem;color:var(--muted);margin-bottom:10px}
    .chart-box{position:relative;width:100%;height:clamp(240px,55vw,420px);min-width:0}
    canvas{display:block;width:100%!important;height:100%!important;max-width:100%}
    .cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-top:12px}
    .card{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:10px;min-width:0}
    .card .k{font:.68rem var(--mono);color:var(--muted);text-transform:uppercase;letter-spacing:.04em;overflow-wrap:anywhere}
    .card .v{margin-top:4px;font:700 clamp(.95rem,3vw,1.25rem) var(--mono);overflow-wrap:anywhere}
    .card .sign{font-size:.78rem;color:var(--muted);margin-top:2px}
    .pos{color:var(--green)} .neg{color:var(--red)} .neutral{color:var(--muted)}
    .fallback{display:none;background:var(--surface2);border:1px solid var(--line);border-radius:10px;padding:12px;font-size:.9rem;white-space:pre-line}
    details{margin-top:12px;font-size:.9rem;color:var(--muted)}
    summary{cursor:pointer;min-height:44px;display:flex;align-items:center}
    .table-scroll{overflow-x:auto;margin-top:8px}
    table{border-collapse:collapse;width:100%;min-width:320px;font:0.82rem var(--mono)}
    th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:right}
    th:first-child,td:first-child{text-align:left}
    @media(max-width:900px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
    @media(max-width:520px){
      body{padding:10px}
      h1{text-align:left;padding-right:60px}
      .bar{align-items:stretch}
      #mode{width:100%}
      .view-toggle{width:100%}
      .view-btn{flex:1 1 100%}
      .cards{grid-template-columns:minmax(0,1fr)}
      .panel{padding:12px;border-radius:12px}
    }
  </style>
</head>
<body>
  <button id="theme-toggle" type="button" onclick="toggleTheme()" aria-label="Alternar tema claro e escuro">◐ Tema</button>
  <main class="page">
    <h1>Market Gamma</h1>
    <div class="bar">
      <label for="mode" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Vencimento</label>
      <select id="mode" class="sel"></select>
      <div id="meta" role="status" aria-live="polite"></div>
      <div class="view-toggle" role="group" aria-label="Alternar visão de GEX">
        <button type="button" id="btnStatic" class="view-btn" aria-pressed="true">GEX estático por strike</button>
        <button type="button" id="btnModeled" class="view-btn" aria-pressed="false">GEX modelado por spot</button>
      </div>
    </div>
    <p class="method" id="methodNote"></p>
    <p class="method">Unidades: R$ por movimento de 1% do spot. Perfis estático (gamma do CSV B3 por strike) e modelado (Merton/Black-Scholes por spot com IV observada) são separados: o modelo não preenche lacunas do estático e vice-versa. GEX é uma hipótese call+/put−; posições de dealers não são observadas e não há previsão de direção.</p>

    <div class="panels">
      <section class="panel" aria-labelledby="staticTitle">
        <div class="panel-head"><h2 id="staticTitle">Perfil estático por strike — gamma do CSV B3</h2><span class="tag" id="staticMethod">estático</span></div>
        <p id="staticNote">Calcula GEX por strike usando o gamma do CSV B3 no spot atual. Não depende da IV nem do perfil modelado. Cobertura de gamma/IO e sinais ausentes aparecem como N/A.</p>
        <div class="chart-box" id="staticChartBox"><canvas id="gamma" role="img" aria-label="Curva de GEX estático por strike"></canvas></div>
        <div class="cards" id="staticCards">
          <div class="card"><div class="k">GEX líquido no spot · R$/1%</div><div class="v" id="c-atual">-</div><div class="sign" id="s-atual"></div></div>
          <div class="card"><div class="k">Regime estático</div><div class="v" id="c-regime">-</div><div class="sign">Convenção call+/put−</div></div>
          <div class="card"><div class="k">GEX agregado / maior |GEX|</div><div class="v" id="c-score">-</div><div class="sign">Normalizado</div></div>
          <div class="card"><div class="k">Cobertura de gamma do CSV</div><div class="v" id="c-gcov">-</div><div class="sign">OI com gamma válido</div></div>
          <div class="card"><div class="k">Mínimo negativo / máximo positivo</div><div class="v" id="c-ext">-</div><div class="sign" id="s-ext"></div></div>
        </div>
      </section>

      <section class="panel" aria-labelledby="modeledTitle">
        <div class="panel-head"><h2 id="modeledTitle">Perfil modelado por spot — Merton/Black-Scholes</h2><span class="tag" id="modeledMethod">modelado</span></div>
        <p id="modeledNote">Simula GEX(spot) com IV observada. O flip só é exibido com cobertura completa de IV e troca real de sinal; caso contrário permanece indisponível com o motivo explícito.</p>
        <div class="chart-box" id="modeledChartBox"><canvas id="gammaModeled" role="img" aria-label="Curva de GEX modelado por spot simulado"></canvas></div>
        <div class="cards" id="modeledCards">
          <div class="card"><div class="k">Regime modelado</div><div class="v" id="m-regime">-</div><div class="sign">Cobertura completa exigida</div></div>
          <div class="card"><div class="k">Flip modelado · R$</div><div class="v" id="m-flip">-</div><div class="sign" id="s-flip"></div></div>
          <div class="card"><div class="k">Cobertura de IV observada</div><div class="v" id="m-ivcov">-</div><div class="sign">Peso no OI</div></div>
          <div class="card"><div class="k">Raízes de GEX(spot)</div><div class="v" id="m-roots">-</div><div class="sign">Mudanças de sinal</div></div>
          <div class="card"><div class="k">Motivo de flip ausente</div><div class="v" id="m-reason" style="font-size:.82rem;font-weight:600">-</div><div class="sign">Transparência de cobertura</div></div>
        </div>
        <div id="stabilityContent"></div>
      </section>

      <section class="panel" id="scenarioPanel" aria-labelledby="scenarioTitle">
        <div class="panel-head"><h2 id="scenarioTitle">Compensação e retirada de vencimentos</h2><span class="tag">hipótese</span></div>
        <p>Bruto = soma dos módulos antes de agregar por strike. A retirada isolada/sequencial é estática no spot atual; passagem de tempo e rolagem ficam separadas como hipóteses. GEX bruto/dia só é exibido para prazo positivo.</p>
        <div id="scenarioContent"></div>
      </section>

      <section class="panel" id="estimatedScenarioPanel" aria-labelledby="estimatedScenarioTitle">
        <div class="panel-head"><h2 id="estimatedScenarioTitle">Cenários estimados · separados do observado</h2><span class="tag" id="estimatedScenarioTag">Estimado</span></div>
        <p>Estimado parcial com cobertura explícita: Gamma informado prioritário + lacunas BSM e BSM uniforme (q=0, r=DEFAULT_RATE), reprecificados por spot. Sem zero imputado: OI, IV ou Gamma ausentes permanecem nulos e reduzem a cobertura. Raízes múltiplas são preservadas; inversão de regime é indeterminada se faltar regime. Hipóteses de inventário não são posição real de dealers.</p>
        <div id="estimatedScenarioContent"></div>
      </section>
    </div>

    <div id="fallback" class="fallback" role="status"></div>
    <details>
      <summary>Ver resumo textual e dados por strike</summary>
      <div id="textSummary"></div>
      <div class="table-scroll"><table id="dataTable"><thead><tr><th>Strike</th><th>Call GEX</th><th>Put GEX</th><th>Net GEX</th></tr></thead><tbody></tbody></table></div>
      <div class="table-scroll"><table id="modelTable"><thead><tr><th>Spot</th><th>GEX modelado</th><th>IV coverage</th></tr></thead><tbody></tbody></table></div>
    </details>
  </main>

<script>
const DATA = __PAYLOAD__;
let chartStatic = null;
let chartModeled = null;
let viewMode = 'static';
const nf = (v, digits=2) => v == null || !Number.isFinite(v) ? 'N/A' : v.toLocaleString('pt-BR', {minimumFractionDigits: digits, maximumFractionDigits: digits});

function fmtNum(v){
  if (v === null || v === undefined || !Number.isFinite(v)) return 'N/A';
  const a = Math.abs(v);
  const sign = v > 0 ? '+' : v < 0 ? '−' : '';
  if (a >= 1e9) return sign + (a/1e9).toLocaleString('pt-BR', {maximumFractionDigits:2}) + 'B';
  if (a >= 1e6) return sign + (a/1e6).toLocaleString('pt-BR', {maximumFractionDigits:1}) + 'M';
  if (a >= 1e3) return sign + (a/1e3).toLocaleString('pt-BR', {maximumFractionDigits:1}) + 'k';
  return sign + a.toLocaleString('pt-BR', {maximumFractionDigits:0});
}
function signText(v){ return v == null || !Number.isFinite(v) ? 'Indisponível' : v > 0 ? 'Positivo' : v < 0 ? 'Negativo' : 'Neutro'; }
function signClass(v){ return v == null || !Number.isFinite(v) ? 'neutral' : v > 0 ? 'pos' : v < 0 ? 'neg' : 'neutral'; }
function setCardValue(id, value, signId){
  const el = document.getElementById(id);
  const txt = fmtNum(value);
  el.textContent = txt;
  el.className = 'v ' + signClass(value);
  if (signId) document.getElementById(signId).textContent = signText(value);
}
function cssVar(name){ return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#5b6577'; }
function rankedExpiries(){
  const keys = Object.keys(DATA.curves || {});
  const only = keys.filter(k => k !== 'AGREGADO').sort((a,b) => String(DATA.expiry_dates[a] || '').localeCompare(String(DATA.expiry_dates[b] || '')) || a.localeCompare(b));
  return ['AGREGADO', ...only];
}
function populateSelect(){
  const sel = document.getElementById('mode');
  sel.innerHTML = '';
  rankedExpiries().forEach(k => {
    if (!DATA.curves[k]) return;
    const o = document.createElement('option');
    o.value = k;
    const iso = DATA.expiry_dates && DATA.expiry_dates[k];
    const dateLabel = iso ? ' · ' + iso.split('-').reverse().join('/') : '';
    o.textContent = k === 'AGREGADO' ? 'Visão completa (agregado)' : k + dateLabel;
    sel.appendChild(o);
  });
  sel.value = 'AGREGADO';
}
function updateCards(c){
  document.getElementById('meta').textContent = `${DATA.asset} · ${DATA.ref_display} · Spot R$ ${nf(c.spot)} · ${c.static_regime || 'regime estático N/A'} · IV ${c.iv_coverage == null ? 'N/A' : (100*c.iv_coverage).toLocaleString('pt-BR',{maximumFractionDigits:1})+'%'}`;
  const missing = DATA.collection_warning?.missing_expiries || [];
  const empty = DATA.collection_warning?.empty_expiries || [];
  if (missing.length) document.getElementById('meta').textContent += ' · Coleta parcial: ' + missing.join(', ');
  if (empty.length) document.getElementById('meta').textContent += ' · Vencimentos sem OI válido: ' + empty.join(', ');
  setCardValue('c-atual', c.static?.gamma_atual ?? c.gamma_atual, 's-atual');
  document.getElementById('c-regime').textContent = c.static_regime || 'Indisponível';
  document.getElementById('c-regime').className = 'v ' + signClass(c.static?.gamma_atual ?? c.gamma_atual);
  document.getElementById('c-score').textContent = c.gamma_score == null ? 'N/A' : nf(c.gamma_score);
  document.getElementById('c-gcov').textContent = c.gamma_coverage == null ? 'N/A' : (100*c.gamma_coverage).toLocaleString('pt-BR',{maximumFractionDigits:1})+'%';
  const mn = c.gamma_min_neg, mx = c.gamma_max_pos;
  const ext = document.getElementById('c-ext');
  ext.textContent = (mn || mx) ? `${mn ? 'R$ '+nf(mn.strike)+' '+fmtNum(mn.value) : 'sem neg'} · ${mx ? 'R$ '+nf(mx.strike)+' '+fmtNum(mx.value) : 'sem pos'}` : 'N/A';
  ext.className = 'v';
  document.getElementById('m-regime').textContent = c.modeled?.regime || (c.modeled?.flip_unavailable_reason ? 'Indisponível' : 'N/A');
  document.getElementById('m-regime').className = 'v ' + signClass(c.modeled?.regime === 'Long Gamma' ? 1 : c.modeled?.regime === 'Short Gamma' ? -1 : null);
  document.getElementById('m-flip').textContent = c.modeled?.flip != null ? 'R$ ' + nf(c.modeled.flip) : 'N/A';
  document.getElementById('s-flip').textContent = c.modeled?.flip != null ? 'Cruzamento de sinal' : (c.modeled?.flip_unavailable_reason || 'Indisponível');
  document.getElementById('m-ivcov').textContent = c.modeled?.iv_coverage == null ? 'N/A' : (100*c.modeled.iv_coverage).toLocaleString('pt-BR',{maximumFractionDigits:1})+'%';
  document.getElementById('m-roots').textContent = c.modeled?.flips?.length ? c.modeled.flips.map(x => 'R$ ' + nf(x)).join(', ') : (c.modeled?.flip != null ? '1 raiz' : '0');
  document.getElementById('m-reason').textContent = c.modeled?.flip_unavailable_reason || 'Flip disponível';
}
function renderStability(c){
  const el = document.getElementById('stabilityContent');
  if (!el) return;
  const st = c.modeled && c.modeled.stability;
  if (!st) { el.innerHTML = '<p class="tag">Estabilidade do flip indisponível para esta visão.</p>'; return; }
  const roots = st.roots_detail || [];
  const rows = roots.map(r => `<tr><td>R$ ${nf(r.root)}</td><td>${r.is_nearest ? 'Mais próxima' : ''}</td><td>${nf(r.distance_brl)}</td><td>${nf(r.distance_pct)}%</td><td>${nf(r.slope, 4)}</td><td>${r.crossing_direction > 0 ? 'Neg→Pos' : r.crossing_direction < 0 ? 'Pos→Neg' : 'N/D'}</td></tr>`).join('');
  const pairing = st.pairing;
  const pairRows = pairing ? (pairing.pairs || []).map(p => `<tr><td>${p.status}</td><td>${p.prev_root == null ? '—' : 'R$ ' + nf(p.prev_root)}</td><td>${p.curr_root == null ? '—' : 'R$ ' + nf(p.curr_root)}</td><td>${p.shift_brl == null ? '—' : nf(p.shift_brl)}</td></tr>`).join('') : '';
  const eps = st.elasticity != null ? nf(st.elasticity) : ('suprimida (' + (st.elasticity_suppression_reason || 'N/A') + ')');
  el.innerHTML = `
    <div class="table-scroll">
      <table>
        <thead><tr><th>Raiz GEX(S)</th><th>Destaque</th><th>Distância R$</th><th>100×(spot/flip−1)</th><th>Inclinação local</th><th>Sentido</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="6">Sem raiz na faixa (' + (st.status || 'N/A') + ')</td></tr>'}</tbody>
      </table>
    </div>
    <p class="method">Status: ${st.status || 'N/A'} · Faixa de dados: R$ ${st.data_range ? nf(st.data_range[0]) + '–' + nf(st.data_range[1]) : 'N/A'} · Elasticidade S×GEX′/GEX: ${eps} · Regra: ${st.elasticity_suppression_rule || ''}</p>
    ${pairing ? `<div class="table-scroll"><table><thead><tr><th>Par D−1→D</th><th>Raiz D−1</th><th>Raiz D</th><th>Deslocamento R$</th></tr></thead><tbody>${pairRows || '<tr><td colspan="4">Sem pares disponíveis</td></tr>'}</tbody></table></div>` : '<p class="tag">Pareamento D−1→D indisponível sem sessão anterior.</p>'}
  `;
}
function _fmtMoney(v){
  if (v == null || !Number.isFinite(v)) return 'N/A';
  const a = Math.abs(v);
  if (a >= 1e6) return (v/1e6).toLocaleString('pt-BR',{maximumFractionDigits:2}) + ' mi';
  if (a >= 1e3) return (v/1e3).toLocaleString('pt-BR',{maximumFractionDigits:1}) + ' mil';
  return nf(v);
}
function renderScenarios(){
  const el = document.getElementById('scenarioContent');
  if (!el) return;
  const sc = DATA.expiry_scenarios;
  const sens = DATA.flip_sensitivity;
  if (!sc || !sc.static) { el.innerHTML = '<p class="tag">Cenários de compensação indisponíveis.</p>'; return; }
  const base = sc.static;
  const removal = (sc.removal || {}).individual || [];
  const sequential = (sc.removal || {}).sequential || [];
  const buckets = base.dte_buckets || [];
  const removalRows = removal.map(item => `<tr><td>${item.removed}</td><td>${_fmtMoney(item.net)}</td><td>${_fmtMoney(item.gross)}</td><td>${item.compensation == null ? 'N/A' : nf(100*item.compensation)+'%'}</td><td>${item.regime}</td><td>${_inversionText(item.regime_inverted)}</td></tr>`).join('');
  const seqRows = sequential.map(item => `<tr><td>${item.removed_sequence.join(' → ')}</td><td>${_fmtMoney(item.net)}</td><td>${_fmtMoney(item.gross)}</td><td>${item.regime}${item.regime_inverted ? ' (invertido)' : ''}</td></tr>`).join('');
  const bucketRows = buckets.map(b => `<tr><td>${b.bucket}</td><td>${(b.expiries || []).join(', ')}</td><td>${_fmtMoney(b.net)}</td><td>${_fmtMoney(b.gross)}</td><td>${b.gross_gex_per_day == null ? 'N/A (prazo não positivo)' : _fmtMoney(b.gross_gex_per_day)}</td></tr>`).join('');
  const sensRows = sens ? Object.entries(sens.scenarios || {}).map(([name, item]) => `<tr><td>${name}</td><td>${item.flip == null ? 'N/A' : 'R$ '+nf(item.flip)}</td><td>${item.regime || 'Indisponível'}</td><td>${item.status || ''}</td></tr>`).join('') : '';
  el.innerHTML = `
    <div class="cards">
      <div class="card"><div class="k">GEX líquido</div><div class="v">${_fmtMoney(base.net)}</div><div class="sign">Soma das pernas</div></div>
      <div class="card"><div class="k">GEX bruto</div><div class="v">${_fmtMoney(base.gross)}</div><div class="sign">Módulos antes do strike</div></div>
      <div class="card"><div class="k">Compensação</div><div class="v">${base.compensation == null ? 'N/A' : nf(100*base.compensation)+'%'}</div><div class="sign">1 − |líquido|/bruto</div></div>
      <div class="card"><div class="k">Regime</div><div class="v">${base.regime}</div><div class="sign">Spot R$ ${nf(base.spot)}</div></div>
      <div class="card"><div class="k">Parede call / put</div><div class="v" style="font-size:.85rem">${base.walls && base.walls.call ? 'K'+base.walls.call.strike : 'N/A'} / ${base.walls && base.walls.put ? 'K'+base.walls.put.strike : 'N/A'}</div><div class="sign">Maior módulo por lado</div></div>
    </div>
    <div class="table-scroll"><table><thead><tr><th>Retirada isolada</th><th>Net remanescente</th><th>Bruto remanescente</th><th>Compensação</th><th>Regime</th><th>Inverteu?</th></tr></thead><tbody>${removalRows || '<tr><td colspan="6">Sem vencimentos</td></tr>'}</tbody></table></div>
    <div class="table-scroll"><table><thead><tr><th>Retirada sequencial</th><th>Net</th><th>Bruto</th><th>Regime</th></tr></thead><tbody>${seqRows || '<tr><td colspan="4">Sem dados</td></tr>'}</tbody></table></div>
    <div class="table-scroll"><table><thead><tr><th>Faixa de dias</th><th>Vencimentos</th><th>Net</th><th>Bruto</th><th>GEX bruto/dia</th></tr></thead><tbody>${bucketRows || '<tr><td colspan="5">Sem dados</td></tr>'}</tbody></table></div>
    ${sensRows ? `<div class="table-scroll"><table><thead><tr><th>Cenário de dispersão</th><th>Flip</th><th>Regime</th><th>Status</th></tr></thead><tbody>${sensRows}</tbody></table></div>` : ''}
  `;
}
function _fmtCov(v){
  return v == null || !Number.isFinite(v) ? 'cobertura OI desconhecida (OI ausente)' : (100*v).toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})+'% OI';
}
function _fmtFlip(v){ return v == null || !Number.isFinite(v) ? 'N/A' : 'R$ '+nf(v); }
function _inversionText(v){ return v === true ? 'Sim' : v === false ? 'Não' : 'Indeterminada'; }
function renderEstimatedScenarios(){
  const el = document.getElementById('estimatedScenarioContent');
  if (!el) return;
  const est = DATA.estimated_scenarios;
  if (!est || !est.available) {
    el.innerHTML = `<p class="tag">Estimado indisponível: ${(est && est.reason) ? est.reason : 'sem superfície de IV'}.</p>`;
    return;
  }
  const ag = est.agreement || {};
  const agreementLabel = ag.agreement === true ? 'concordante' : ag.agreement === false ? 'divergente' : 'indeterminada';
  const agreementBox = `
    <div class="panel" style="margin-bottom:10px">
      <div class="panel-head"><strong>Concordância entre modelos</strong><span class="tag">Estimado</span></div>
      <p><strong>Concordância:</strong> ${agreementLabel}${ag.highlight ? ` · <span class="neg"><strong>${ag.highlight}</strong></span>` : ''}</p>
      <p class="tag">Regimes: ${Object.entries(ag.regimes || {}).map(([k,v]) => k+'='+(v || 'Indisponível')).join(' · ')}${ag.flip_diff_brl != null ? ' · Diferença de flip R$ '+nf(ag.flip_diff_brl)+' ('+nf(ag.flip_diff_pct)+'% do spot)' : ''}</p>
    </div>`;
  const order = est.model_order || Object.keys(est.models || {});
  const modelsHtml = order.map(name => {
    const m = (est.models || {})[name];
    if (!m) return '';
    const buckets = (m.dte_buckets || []).map(b => `<tr><td>${b.bucket}</td><td>${(b.expiries || []).join(', ')}</td><td>${_fmtMoney(b.net)}</td><td>${_fmtMoney(b.gross)}</td><td>${b.gross_gex_per_day == null ? 'N/A (prazo não positivo)' : _fmtMoney(b.gross_gex_per_day)}</td><td>${_fmtCov(b.coverage)}${b.partial ? ' · parcial' : ''}</td></tr>`).join('');
    const removal = (m.removal || {}).isolated || [];
    const seq = (m.removal || {}).sequential || [];
    const isoRows = removal.map(i => `<tr><td>${i.removed}</td><td>${_fmtMoney(i.net)}</td><td>${_fmtMoney(i.gross)}</td><td>${i.compensation == null ? 'N/A' : nf(100*i.compensation)+'%'}</td><td>${i.regime || 'Indisponível'}</td><td>${_inversionText(i.regime_inverted)}</td><td>${_fmtCov(i.coverage)}</td></tr>`).join('');
    const seqRows = seq.map(i => `<tr><td>${(i.removed_sequence || []).join(' → ')}</td><td>${_fmtMoney(i.net)}</td><td>${_fmtMoney(i.gross)}</td><td>${i.regime || 'Indisponível'}</td><td>${_inversionText(i.regime_inverted)}</td><td>${_fmtCov(i.coverage)}</td></tr>`).join('');
    const sensRows = Object.entries((m.sensitivity || {}).scenarios || {}).map(([label, it]) => `<tr><td>${label}</td><td>${_fmtFlip(it.flip)}</td><td>${(it.flips || []).length}</td><td>${it.regime || 'Indisponível'}</td><td>${_fmtMoney(it.net)}</td><td>${_fmtCov(it.coverage)}</td><td>${it.flip_status || it.status || ''}</td></tr>`).join('');
    const invRows = Object.values((m.inventory_hypotheses || {}).hypotheses || {}).map(it => `<tr><td>${it.label || it.name}</td><td>${_fmtFlip(it.flip)}</td><td>${(it.flips || []).length}</td><td>${it.regime || 'Indisponível'}</td><td>${_fmtMoney(it.net)}</td><td>${_fmtCov(it.coverage)}</td></tr>`).join('');
    const st = m.stability || {};
    const roots = (m.flips || []).map(r => 'R$ '+nf(r)).join(', ') || 'N/A';
    const walls = m.walls || {};
    return `
      <section class="panel" style="margin-bottom:10px">
        <div class="panel-head"><h2>${m.title}</h2><span class="tag">Estimado · ${m.partial ? 'parcial' : 'completo'}</span></div>
        <p class="method">${m.method} Regime e flip exigem cobertura de OI de pelo menos ${_fmtCov(est.min_coverage)} (limite experimental).</p>
        <div class="cards">
          <div class="card"><div class="k">GEX líquido · Estimado</div><div class="v">${_fmtMoney(m.net)}</div><div class="sign">Cobertura ${_fmtCov(m.coverage)}</div></div>
          <div class="card"><div class="k">GEX bruto · Estimado</div><div class="v">${_fmtMoney(m.gross)}</div><div class="sign">Módulos antes do strike</div></div>
          <div class="card"><div class="k">Compensação · Estimado</div><div class="v">${m.compensation == null ? 'N/A' : nf(100*m.compensation)+'%'}</div><div class="sign">Parcial com cobertura explícita</div></div>
          <div class="card"><div class="k">Regime estimado</div><div class="v">${m.regime || 'Indisponível'}</div><div class="sign">${m.partial ? 'Estimado parcial' : 'Estimado'}</div></div>
          <div class="card"><div class="k">Flip estimado · R$</div><div class="v">${_fmtFlip(m.flip)}</div><div class="sign">${(m.flips || []).length} raiz(es): ${roots}</div></div>
        </div>
        <p class="tag">Cobertura por OI ${_fmtCov(m.coverage)} · cobertura por contagem ${_fmtCov(m.coverage_by_count)} · fontes: ${m.informed_legs || 0} informadas / ${m.bsm_legs || 0} BSM · ausências ${m.missing_legs || 0} pernas · OI desconhecido ${m.unknown_oi_count || 0} · paredes call ${walls.call ? 'K'+walls.call.strike : 'N/A'} / put ${walls.put ? 'K'+walls.put.strike : 'N/A'}.</p>
        <div class="table-scroll"><table><thead><tr><th>Faixa DTE</th><th>Vencimentos</th><th>Net Estimado</th><th>Bruto</th><th>GEX bruto/dia</th><th>Cobertura</th></tr></thead><tbody>${buckets || '<tr><td colspan="6">Sem dados</td></tr>'}</tbody></table></div>
        <div class="table-scroll"><table><thead><tr><th>Retirada isolada · Estimado</th><th>Net remanescente</th><th>Bruto</th><th>Compensação</th><th>Regime</th><th>Inverteu?</th><th>Cobertura</th></tr></thead><tbody>${isoRows || '<tr><td colspan="7">Sem vencimentos</td></tr>'}</tbody></table></div>
        <div class="table-scroll"><table><thead><tr><th>Retirada sequencial · Estimado</th><th>Net</th><th>Bruto</th><th>Regime</th><th>Inverteu?</th><th>Cobertura</th></tr></thead><tbody>${seqRows || '<tr><td colspan="6">Sem dados</td></tr>'}</tbody></table></div>
        <div class="table-scroll"><table><thead><tr><th>Cenário · IV ±2 p.p. / tempo D±1 / OI top ±20%</th><th>Flip</th><th>Raízes</th><th>Regime</th><th>Net</th><th>Cobertura</th><th>Status</th></tr></thead><tbody>${sensRows || '<tr><td colspan="7">Sem cenários</td></tr>'}</tbody></table></div>
        <div class="table-scroll"><table><thead><tr><th>Hipótese de inventário (não é posição real)</th><th>Flip</th><th>Raízes</th><th>Regime</th><th>Net</th><th>Cobertura</th></tr></thead><tbody>${invRows || '<tr><td colspan="6">Sem hipóteses</td></tr>'}</tbody></table></div>
        <p class="tag">Estabilidade estimada: ${st.n_finite_flips || 0} de ${st.n_scenarios || 0} cenários com raiz · faixa de flip ${st.flip_range_brl == null ? 'N/A' : 'R$ '+nf(st.flip_range_brl)} · múltiplas raízes em ${(st.multiple_root_scenarios || []).length} cenário(s) · sem raiz em ${(st.no_root_scenarios || []).length} · regime ${st.regime_stable ? 'estável' : 'instável/indeterminado'} · status ${st.status || 'N/A'}.</p>
      </section>`;
  }).join('');
  const notes = (est.notes || []).map(n => `<li>${n}</li>`).join('');
  el.innerHTML = agreementBox + modelsHtml + `<ul class="method" style="text-align:left">${notes}</ul>`;
}
function updateTextDetails(c){
  renderStability(c);
  renderScenarios();
  renderEstimatedScenarios();
  const summary = document.getElementById('textSummary');
  const est = DATA.estimated_scenarios;
  let estimatedText = '';
  if (est && est.available && est.models) {
    estimatedText = ' Estimado: ' + Object.entries(est.models).map(([name, m]) => `${name}: ${m.regime || 'Indisponível'}, net ${_fmtMoney(m.net)}, cobertura ${_fmtCov(m.coverage)}, flip ${_fmtFlip(m.flip)} (${(m.flips || []).length} raízes)`).join('; ') + `. Concordância: ${est.agreement && est.agreement.divergent ? (est.agreement.highlight || 'divergente') : (est.agreement && est.agreement.agreement === true ? 'concordante' : 'indeterminada')}.`;
  }
  summary.textContent = `Estático: ${c.static_regime || 'Indisponível'}; GEX R$ ${fmtNum(c.static?.gamma_atual ?? c.gamma_atual)} por 1%; cobertura de gamma ${c.gamma_coverage == null ? 'N/A' : (100*c.gamma_coverage).toFixed(1)}%. Modelado: ${c.modeled?.regime || 'Indisponível'}; flip ${c.modeled?.flip != null ? 'R$ '+nf(c.modeled.flip) : 'indisponível ('+(c.modeled?.flip_unavailable_reason||'sem perfil')+')'}; cobertura de IV ${c.modeled?.iv_coverage == null ? 'N/A' : (100*c.modeled.iv_coverage).toFixed(1)}%.${estimatedText}`;
  const body = document.querySelector('#dataTable tbody');
  body.innerHTML = c.strikes.map((s,i) => `<tr><td>${nf(s)}</td><td>${fmtNum(c.call[i])}</td><td>${fmtNum(c.put[i])}</td><td>${fmtNum(c.net[i])}</td></tr>`).join('');
  const mbody = document.querySelector('#modelTable tbody');
  mbody.innerHTML = (c.spot_profile || []).filter((_,i)=> i % Math.max(1, Math.floor((c.spot_profile||[]).length/80)) === 0)
    .map(r => `<tr><td>${nf(r.spot)}</td><td>${fmtNum(r.gex_net)}</td><td>${r.iv_coverage == null ? 'N/A' : (100*r.iv_coverage).toFixed(1)+'%'}</td></tr>`).join('');
}
function makeLineChart(canvasId, labels, datasets, yTitle, plugins=[]){
  if (typeof Chart === 'undefined') throw new Error('Chart.js indisponível');
  const text = cssVar('--text'), muted = cssVar('--muted'), line = cssVar('--line');
  const canvas = document.getElementById(canvasId);
  if (!canvas) return null;
  return new Chart(canvas.getContext('2d'), {
    type: 'line',
    data: {labels, datasets},
    plugins,
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: {mode:'index', intersect:false},
      plugins: {
        legend: {labels:{color:text}},
        tooltip: {callbacks:{label: ctx => `${ctx.dataset.label}: ${fmtNum(ctx.parsed.y)} R$/1%`}}
      },
      scales: {
        x: {ticks:{color:muted, maxRotation:45, autoSkip:true}, grid:{color:line}, title:{display:true, text:canvasId === 'gamma' ? 'Strike (R$)' : 'Spot simulado (R$)', color:muted}},
        y: {ticks:{color:muted, callback: v => fmtNum(v)}, grid:{color:line}, title:{display:true, text:yTitle, color:muted}}
      }
    }
  });
}
function drawStatic(c){
  const net = c.chart_net || c.net;
  const pos = net.map(v => v != null && v > 0 ? v : null);
  const neg = net.map(v => v != null && v < 0 ? v : null);
  const spotIdx = c.strikes.length ? c.strikes.reduce((best, s, i) => Math.abs(s-c.spot) < Math.abs(c.strikes[best]-c.spot) ? i : best, 0) : 0;
  const vlinePlugin = {id:'vline', afterDatasetsDraw(ch){
    const {ctx, chartArea:{top,bottom}, scales:{x}} = ch; if (!c.strikes.length) return;
    ctx.save(); ctx.strokeStyle = cssVar('--blue'); ctx.lineWidth = 1.5;
    const xp = x.getPixelForValue(spotIdx); ctx.beginPath(); ctx.moveTo(xp, top); ctx.lineTo(xp, bottom); ctx.stroke(); ctx.restore();
  }};
  if (chartStatic) chartStatic.destroy();
  chartStatic = makeLineChart('gamma', c.strikes.map(s => nf(s)), [
    {label:'Positivo', data:pos, borderColor:cssVar('--green'), backgroundColor:'rgba(34,197,94,.20)', fill:true, pointRadius:0, tension:.25},
    {label:'Negativo', data:neg, borderColor:cssVar('--red'), backgroundColor:'rgba(239,68,68,.20)', fill:true, pointRadius:0, tension:.25},
    {label:'GEX líquido por strike', data:net, borderColor:cssVar('--gold'), pointRadius:2, tension:.25, fill:false},
  ], 'GEX estático · R$ por 1%', [vlinePlugin]);
}
function drawModeled(c){
  const profile = c.estimated_profile || c.spot_profile || [];
  if (chartModeled) chartModeled.destroy();
  chartModeled = makeLineChart('gammaModeled', profile.map(r => nf(r.spot)),
    [{label:'GEX modelado por spot', data:profile.map(r => r.gex_net ?? (r.oi_with_iv > 0 ? r.partial_gex_net : null)), borderColor:cssVar('--blue'), backgroundColor:'rgba(37,99,235,.16)', fill:true, pointRadius:0, tension:.25}],
    'GEX modelado · R$ por 1%');
}
function showFallback(message){
  const fb = document.getElementById('fallback');
  fb.style.display = 'block';
  fb.textContent = message;
  document.getElementById('staticChartBox').style.display = 'none';
  document.getElementById('modeledChartBox').style.display = 'none';
  document.querySelector('details').open = true;
}
function setView(mode){
  viewMode = mode;
  document.getElementById('btnStatic').setAttribute('aria-pressed', String(mode === 'static'));
  document.getElementById('btnModeled').setAttribute('aria-pressed', String(mode === 'modeled'));
  document.getElementById('staticChartBox').style.display = mode === 'static' ? '' : 'none';
  document.getElementById('modeledChartBox').style.display = mode === 'modeled' ? '' : 'none';

  draw();
}
function draw(){
  const c = DATA.curves[document.getElementById('mode').value];
  if (!c) return;
  const isStatic = viewMode === 'static';
  const estimated = c.estimated_profile && (!isStatic || !c.gamma_coverage);
  const coverage = estimated ? c.estimated_coverage : isStatic ? c.gamma_coverage : c.iv_coverage;
  const source = estimated ? 'Estimativa com IV reconstruída' : isStatic ? 'Gamma informado' : 'Modelo com IV observada';
  document.getElementById('methodNote').textContent = source + (coverage < 1 ? ' · parcial' : '') +
    ' · cobertura por OI ' + (coverage == null ? 'desconhecida' : nf(100*coverage)+'%') +
    (coverage > 0 ? '. Cartões e tabelas preservam os totais completos.' : '. Sem dados suficientes para a curva.');
  updateCards(c);
  updateTextDetails(c);
  document.getElementById('staticChartBox').style.display = viewMode === 'static' ? '' : 'none';
  document.getElementById('modeledChartBox').style.display = viewMode === 'modeled' ? '' : 'none';
  try {
    if (viewMode === 'static' && c.strikes.length) drawStatic(c);
    if (viewMode === 'modeled' && (c.spot_profile || []).length) drawModeled(c);
  } catch (err) {
    showFallback('Não foi possível desenhar o gráfico (' + err.message + '). Resumo textual: ' + document.getElementById('textSummary').textContent);
  }
}
populateSelect();
document.getElementById('mode').addEventListener('change', draw);
document.getElementById('btnStatic').addEventListener('click', () => setView('static'));
document.getElementById('btnModeled').addEventListener('click', () => setView('modeled'));
if (typeof Chart === 'undefined') {
  setView('static');
  showFallback('Biblioteca de gráficos externa (Chart.js 4.4.0) indisponível. Use o resumo textual e as tabelas abaixo.');
} else {
  setView('static');
}
window.addEventListener('bova11:themechange', () => draw());
</script>
</body>
</html>
"""
    return html.replace("__PAYLOAD__", js)


def _build_estimated_scenarios(data_dir, ref_iso, spot, previous=None, rate=None,
                               observed_regime=None, observed_flip=None):
    """Superfície de IV no mesmo padrão do research_detail do 4D (inclui D−1)."""
    from bova11_ingest import discover_session_files, ingest_session
    from bova11_iv_surface import build_iv_surface

    rate_value = gamma_model.DEFAULT_RATE if rate is None else float(rate)
    label = exposure_scenarios.ESTIMATED_LABEL
    try:
        files = discover_session_files(ref_iso, data_dir)
        if not files:
            return {
                "available": False, "label": label, "estimate": True,
                "reason": "Sem arquivos de sessão para a superfície de IV.",
                "models": {}, "agreement": None,
            }
        session = ingest_session(ref_iso, files, data_dir)
        previous_iso = previous.get("previous_iso") if previous else None
        previous_spot = previous.get("previous_spot") if previous else None
        prior = None
        if previous_iso and previous_iso < ref_iso and previous_spot is not None and previous_spot > 0:
            previous_files = discover_session_files(previous_iso, data_dir)
            if previous_files:
                previous_session = ingest_session(previous_iso, previous_files, data_dir)
                prior_spot = float(previous_spot)
                prior = build_iv_surface(
                    previous_session, session_date=previous_iso, spot=prior_spot,
                    rate=rate_value, allow_approximate=True,
                )
        surface = build_iv_surface(
            session, session_date=ref_iso, spot=float(spot), rate=rate_value, q=0.0,
            allow_approximate=True, previous_records=prior,
            previous_session_date=previous_iso if prior else None,
            previous_spot=prior_spot if prior else None,
        )
        return exposure_scenarios.build_estimated_scenarios(
            surface, float(spot), session_iso=ref_iso, rate=rate_value, q=0.0,
            observed_regime=observed_regime, observed_flip=observed_flip,
        )
    except Exception as exc:  # superfície/estimativa não pode derrubar a página
        return {
            "available": False, "label": label, "estimate": True,
            "reason": f"Superfície de IV indisponível para cenário estimado: {exc}",
            "models": {}, "agreement": None,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="BOVA11 Market Gamma")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--ref-date", required=True)
    parser.add_argument("--ref-tag", required=True)
    parser.add_argument("--spot", type=float, default=None)
    parser.add_argument("--spot-history-file", default=os.path.join(os.path.dirname(__file__), "..", "history", "bova11_spot_history.json"))
    parser.add_argument("--strike-min", type=float, default=None)
    parser.add_argument("--strike-max", type=float, default=None)
    args = parser.parse_args()

    year = datetime.now().year
    ref_iso = args.ref_date
    spot, spot_source, spot_warning = resolve_spot(
        spot=args.spot,
        spot_history_file=args.spot_history_file,
        ref_date=ref_iso,
        ref_tag=args.ref_tag,
        fetcher=fetch_spot_close,
    )

    expiries = discover_expiries_for_tag(args.data_dir, args.ref_tag, ref_iso)
    if not expiries:
        raise SystemExit(f"Nenhum vencimento encontrado para tag {args.ref_tag}")
    if spot is None or spot <= 0:
        raise SystemExit(spot_warning or f"Spot indisponível para {ref_iso}. Informe --spot ou use histórico manual.")

    strike_min = args.strike_min
    strike_max = args.strike_max

    curves = {}
    model_expiries = []
    expired_expiries = []
    agg: Dict[float, dict] = {}

    for e in expiries:
        if gamma_model._resolve_session_and_expiry_t(e["label"], args.ref_tag, ref_iso) == 0:
            expired_expiries.append(e["label"])
            continue
        c = parse_gamma_curve(e["path"], e["label"], float(spot), ref_date=ref_iso)
        model_rows = gamma_model.parse_csv(e["path"], ref_date=ref_iso)
        model_expiries.append((e["label"], model_rows))
        model = gamma_model.gamma_profile_summary(model_rows, e["label"], args.ref_tag, float(spot), session_iso=ref_iso)
        payload = to_curve_payload(c, float(spot), model, strike_min, strike_max)
        if payload["strikes"]:
            curves[e["label"]] = payload
        for s, vals in c.items():
            if s not in agg:
                agg[s] = {key: 0.0 for key in ("call", "put", "net", "call_available", "put_available", "net_available", "oi_total", "oi_with_gamma")}
            for key in ("call", "put", "net"):
                agg[s][key] = None if agg[s][key] is None or vals[key] is None else agg[s][key] + vals[key]
            for key in ("call_available", "put_available", "net_available", "oi_total", "oi_with_gamma"):
                agg[s][key] = agg[s][key] + vals[key] if agg[s][key] is not None and vals[key] is not None else None

    model = summarize_gamma_profiles(model_expiries, args.ref_tag, float(spot), session_iso=ref_iso)
    model_rows_by_expiry = dict(model_expiries)
    previous = previous_session_context(args.data_dir, args.ref_tag, ref_iso, args.spot_history_file)
    if any(not c["iv_coverage"] for c in curves.values()):
        reconstructed = gamma_model.reconstruct_chart_rows(
            args.data_dir, ref_iso, float(spot), previous.get("previous_iso"),
            previous.get("previous_spot"), model_rows_by_expiry)
        for label, rows in reconstructed.items():
            if label not in curves:
                continue
            curve = curves[label]
            estimate = gamma_model.gamma_profile_summary(rows, label, args.ref_tag, float(spot), session_iso=ref_iso)
            curve["estimated_profile"] = estimate["profile"]
            curve["estimated_coverage"] = estimate["iv_coverage"]
            if not curve["gamma_coverage"]:
                context = gamma_model.resolve_pricing_context(rows, label, args.ref_tag, spot, session_iso=ref_iso)
                by_strike = {}
                for row in rows:
                    strike = row["strike"]
                    for side, sign in (("c", 1), ("p", -1)):
                        oi = row.get(side + "_oi")
                        sigma = gamma_model._sigma_from_iv(row.get(side + "_iv"))
                        if not oi or not sigma:
                            continue
                        gamma = gamma_model.bs_gamma(spot=spot, strike=strike, sigma=sigma,
                            t=context["t_years"], r=context["rate"], q=context["q"])
                        if gamma is not None:
                            by_strike[strike] = by_strike.get(strike, 0) + sign * gamma * oi * spot ** 2 * 0.01
                curve["chart_net"] = [by_strike.get(k) for k in curve["strikes"]]
    stability = exposure_scenarios.model_flip_stability(
        model_rows_by_expiry, args.ref_tag, float(spot), session_iso=ref_iso,
        prev_per_exp_rows=previous.get("rows") if previous.get("available") else None,
        prev_tag=previous.get("previous_tag"), prev_spot=previous.get("previous_spot"),
        prev_session_iso=previous.get("previous_iso"),
    )
    model["stability"] = stability
    if stability.get("flips"):
        model["flips"] = stability["flips"]
        model["flip"] = stability["flip"]
    sensitivity = exposure_scenarios.flip_sensitivity(
        model_rows_by_expiry, args.ref_tag, float(spot), session_iso=ref_iso,
    )
    static_scenario = exposure_scenarios.static_gex_scenario(
        model_rows_by_expiry, float(spot), session_iso=ref_iso,
    )
    removal = exposure_scenarios.removal_scenarios(
        model_rows_by_expiry, float(spot), session_iso=ref_iso,
        tag=args.ref_tag, rate=gamma_model.DEFAULT_RATE,
    )
    curves = {"AGREGADO": to_curve_payload(agg, float(spot), model, strike_min, strike_max), **curves}

    collection_warning = missing_previous_expiries(args.data_dir, args.ref_tag, ref_iso)
    collection_warning["empty_expiries"] = model["empty_expiries"]
    collection_warning["expired_expiries"] = expired_expiries
    if collection_warning["missing_expiries"] or collection_warning["empty_expiries"]:
        estimated_scenarios = {
            "available": False, "label": exposure_scenarios.ESTIMATED_LABEL,
            "estimate": True,
            "reason": "Coleta incompleta de vencimentos; cenário estimado agregado indisponível.",
            "models": {}, "agreement": None,
        }
    else:
        observed_regime = (static_scenario.get("regime")
                           if static_scenario and not static_scenario.get("partial") else None)
        observed_flip = (model.get("flip")
                         if model.get("iv_coverage") == 1.0 else None)
        estimated_scenarios = _build_estimated_scenarios(
            args.data_dir, ref_iso, float(spot), previous=previous,
            rate=gamma_model.DEFAULT_RATE,
            observed_regime=observed_regime, observed_flip=observed_flip,
        )
    payload = {
        "collection_warning": collection_warning,
        "asset": "BOVA11",
        "ref_date": ref_iso,
        "ref_display": datetime.strptime(ref_iso, "%Y-%m-%d").strftime("%d/%m/%Y"),
        "units": "GEX em R$ por movimento de 1% do spot; GEX estático usa gamma do CSV B3; perfil modelado usa Merton/Black-Scholes por spot com IV observada",
        "methodology": {
            "static": "Distribuição por strike com gamma do CSV B3 no spot atual; hipótese call+/put−, não posição observada de dealers",
            "modeled": "Simulação GEX(spot) com Merton/Black-Scholes e IV observada; flip só existe com cobertura completa e troca de sinal; lacunas não são preenchidas pelo estático",
            "coverage": "OI e IV ausentes reduzem a cobertura; valores desconhecidos ficam nulos e nunca viram zero",
            "stability": "Raízes na curva agregada GEX(S), refinadas junto aos cruzamentos; elasticidade suprimida quando |líquido| ≤ 1% do bruto; retirada de vencimentos é hipótese estática, com passagem de tempo e rolagem separadas.",
            "estimated": "Cenários estimados separados do observado (Gamma informado + lacunas BSM e BSM uniforme q=0); parciais rotulados Estimado com cobertura; sem zero imputado e inventário apenas como hipótese.",
        },
        "expiry_dates": {
            entry["label"]: expiry_label_to_iso_nearest(entry["label"], ref_iso)
            for entry in expiries
        },
        "curves": curves,
        "expiry_scenarios": {"static": static_scenario, "removal": removal},
        "estimated_scenarios": {**estimated_scenarios, "min_coverage": exposure_scenarios.ESTIMATED_MIN_COVERAGE},
        "flip_sensitivity": sensitivity,
        "previous_session": {
            "available": bool(previous.get("available")),
            "tag": previous.get("previous_tag"),
            "date": previous.get("previous_iso"),
            "spot": previous.get("previous_spot"),
            "reason": previous.get("reason"),
        },
    }

    if collection_warning["missing_expiries"] or collection_warning["empty_expiries"]:
        # Vencimentos individuais continuam consultáveis. A carteira está incompleta.
        aggregate = to_curve_payload({}, float(spot))
        aggregate["gamma_coverage"] = aggregate["iv_coverage"] = None
        aggregate["modeled"]["flip_unavailable_reason"] = "Coleta incompleta de vencimentos"
        curves["AGREGADO"] = aggregate
        payload["expiry_scenarios"] = payload["flip_sensitivity"] = None
    if collection_warning["missing_expiries"]:
        print("⚠️ Vencimentos ativos ausentes versus " + str(collection_warning["previous_tag"]) + ": " + ", ".join(collection_warning["missing_expiries"]))
    html = build_html(payload)
    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(html)

    if spot_warning:
        print(f"⚠️ {spot_warning}")
    print(f"✅ Market Gamma: {args.output} | spot={float(spot):.2f} ({spot_source})")


if __name__ == "__main__":
    main()
