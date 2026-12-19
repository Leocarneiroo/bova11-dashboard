#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare option open interest per identical contract across two B3 snapshots.

Contract identity is (ticker, side, expiry, strike). Open interest (contracts)
and financial volume (BRL) are kept as separate fields; no turnover or
participant inference is derived from financial volume.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
from datetime import date
from html import escape

from bova11_expiry_family import matches_expiry_label, week_from_label
from bova11_shared import (
    MESES_NUM,
    normalize_tag,
    expiry_label_to_iso_nearest,
    parse_b3_close_csv,
    parse_br_number,
    tag_to_iso_nearest,
)

from bova11_xlsx import load_options_snapshot
from bova11_position_changes import (
    build_oi_surprises,
    history_oi_changes,
    infer_forward,
    liquidity_summary,
    load_wall_history,
    rollover_candidates,
)


SPACE_RE = re.compile(r"^venc\s+(.+?)\s+fechamento\s+\(([^)]+)\)\.csv$", re.I)
UNDER_RE = re.compile(r"^venc_(.+?)_fechamento__([^_]+)(_Volume)?_\.csv$", re.I)


def _label_key(label):
    return re.sub(r"\s+", " ", str(label or "").replace("_", " ").strip().lower())


def _norm_side(value):
    text = str(value or "").strip().lower()
    if text in ("c", "call"):
        return "call"
    if text in ("p", "put"):
        return "put"
    return text


def _finite(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def discover_expirations(data_dir, tag):
    """Pair exact-tag close and Volume files by expiry label."""
    found = {}
    wanted = str(tag).strip().lower()
    for name in os.listdir(data_dir):
        match = SPACE_RE.fullmatch(name)
        if match:
            label, token = match.group(1).strip(), match.group(2).strip().lower()
            is_volume = token.endswith(" volume")
            token = token[:-7].strip() if is_volume else token
        else:
            match = UNDER_RE.fullmatch(name)
            if not match:
                continue
            label, token, is_volume = match.group(1).replace("_", " ").strip(), match.group(2).lower(), bool(match.group(3))
        if token != wanted:
            continue
        item = found.setdefault(_label_key(label), {"label": label, "close": None, "volume": None})
        item["close" if not is_volume else "volume"] = os.path.join(data_dir, name)
    return sorted((item for item in found.values() if item["close"]), key=lambda x: x["label"].lower())


def _read_volume(path):
    by_ticker = {}
    if not path or not os.path.isfile(path):
        return by_ticker
    try:
        with open(path, encoding="latin-1", newline="") as source:
            for cols in csv.reader(source, delimiter=";"):
                if len(cols) < 11 or cols[5].strip().lower() == "strike":
                    continue
                for side, ticker_col, oi_col, vol_col in (("call", 0, 2, 1), ("put", 10, 8, 9)):
                    ticker = cols[ticker_col].strip().upper()
                    if ticker:
                        by_ticker[ticker] = {
                            "side": side,
                            "strike": parse_br_number(cols[5], none_on_blank=True),
                            "oi": parse_br_number(cols[oi_col], none_on_blank=True),
                            "volume": parse_br_number(cols[vol_col], none_on_blank=True),
                            "volume_raw": cols[vol_col].strip(),
                        }
    except OSError:
        return {}
    return by_ticker


def _volume_matches(market, exact):
    if market.get("volume") is None or exact is None:
        return False
    match = re.fullmatch(r"[\d.]+(?:,(\d+))?([km])?", market["volume_raw"], re.I)
    if not match:
        return False
    decimals, suffix = match.groups()
    scale = {"k": 1_000, "m": 1_000_000}.get((suffix or "").lower(), 1)
    return abs(market["volume"] - exact) <= scale / (2 * 10 ** len(decimals or "")) + 1e-7


def quote_quality(bid, ask, last_trade_date=None, ref_date=None):
    """Return mid, relative spread (%), quality label and quote age in days.

    One-sided, zero, inverted or non-finite books are not used to compute a
    spread and are labelled explicitly instead of being treated as free quotes.
    """
    bid_value = _finite(bid)
    ask_value = _finite(ask)
    mid = None
    spread_pct = None
    if bid_value is not None and ask_value is not None:
        if bid_value > 0 and ask_value > 0 and ask_value >= bid_value:
            mid = (bid_value + ask_value) / 2.0
            if mid > 0:
                spread_pct = (ask_value - bid_value) / mid * 100.0

    if bid_value is None and ask_value is None:
        label = "sem cotação"
    elif bid_value is None or ask_value is None:
        label = "unilateral"
    elif bid_value <= 0 and ask_value <= 0:
        label = "sem cotação"
    elif bid_value <= 0 or ask_value <= 0:
        label = "unilateral"
    elif ask_value < bid_value:
        label = "inconsistente"
    elif spread_pct is None:
        label = "sem cotação"
    elif spread_pct <= 5.0:
        label = "boa"
    elif spread_pct <= 15.0:
        label = "aceitável"
    else:
        label = "ampla"

    age_days = None
    if last_trade_date and ref_date:
        try:
            age_days = (date.fromisoformat(str(ref_date)) - date.fromisoformat(str(last_trade_date))).days
        except (TypeError, ValueError):
            age_days = None
        if age_days is not None and age_days < 0:
            age_days = None
    return mid, spread_pct, label, age_days


def _iv_quality(iv, price_quality, spread_pct):
    iv_value = _finite(iv)
    if iv_value is None or iv_value <= 0:
        return "ausente"
    if price_quality in ("sem cotação", "unilateral", "inconsistente"):
        return "sem cotação confiável"
    if spread_pct is not None and spread_pct > 15.0:
        return "spread amplo"
    return "ok"


def read_contracts(close_path, label, volume_path, ref_date):
    """Read each B3 contract with any verified workbook quote."""
    vol = _read_volume(volume_path)
    expiry = expiry_label_to_iso_nearest(label, ref_date)
    expiry = expiry if expiry and expiry >= ref_date else ""
    dte = (date.fromisoformat(expiry) - date.fromisoformat(ref_date)).days if expiry else None
    records = {}
    for row in parse_b3_close_csv(close_path, merge_volume=False, ref_date=ref_date):
        if not matches_expiry_label(row.get("call_ticker", ""), row.get("put_ticker", ""), label):
            continue
        for side in ("call", "put"):
            ticker = (row.get(f"{side}_ticker") or "").strip().upper()
            if not ticker:
                continue
            market = vol.get(ticker, {})
            oi = market.get("oi")
            if oi is None:
                oi = row.get(f"{side}_oi")
            record = {
                "underlying": "BOVA11", "ticker": ticker, "side": side.title(), "expiry": label,
                "expiry_date": expiry, "strike": row.get("strike"),
                "oi": oi, "oi_unit": "contratos", "volume": market.get("volume"),
                "volume_unit": "R$", "bid": row.get(f"{side}_bid"), "ask": row.get(f"{side}_ask"),
                "iv": row.get(f"{side}_iv"), "delta": row.get(f"{side}_delta"),
                "gamma": row.get(f"{side}_gamma"), "theta": row.get(f"{side}_theta"),
                "vega": row.get(f"{side}_vega"), "rho": row.get(f"{side}_rho"),
                "trades": row.get(f"{side}_trades"), "dte": dte,
                "last_price": row.get(f"{side}_last"), "last_trade_date": None,
                "flow_source": "B3", "iv_source": row.get(f"{side}_iv_source"),
            }
            if record["iv_source"] is None and record["iv"] is not None and record["iv"] > 0:
                record["iv_source"] = "B3"

            quote = row.get(f"{side}_xlsx_quote")
            if quote:
                if quote.last is not None and record["last_price"] in (None, quote.last):
                    record.update(last_price=quote.last, last_trade_date=quote.trade_date)
                agrees = _volume_matches(market, quote.volume)
                if quote.trade_date == ref_date and (agrees or market.get("volume") is None):
                    if quote.volume is not None:
                        record["volume"] = quote.volume
                        record["flow_source"] = "XLSX"
                    if quote.trades is not None:
                        record["trades"] = quote.trades
                        record["flow_source"] = "XLSX"
                elif (quote.trade_date and quote.trade_date < ref_date and agrees
                        and quote.trades and quote.trades == record["trades"]):
                    record.update(volume=None, trades=None, flow_source="Pregão anterior")

            mid, spread_pct, price_quality, age_days = quote_quality(
                record.get("bid"), record.get("ask"), record.get("last_trade_date"), ref_date
            )
            record.update({
                "mid": mid,
                "spread_pct": spread_pct,
                "quote_quality": price_quality,
                "quote_age_days": age_days,
                "iv_quality": _iv_quality(record.get("iv"), price_quality, spread_pct),
            })
            records[ticker] = record
    return list(records.values())


def append_xlsx_contracts(records, quotes, ref_date):
    existing = {contract_identity(r) for r in records if contract_identity(r) is not None}
    existing_tickers = {str(r.get("ticker") or "").strip().upper() for r in records}
    months = {number: name for name, number in MESES_NUM.items()}
    for key, quote in quotes.items():
        if quote.trade_date != ref_date or not quote.trades:
            continue
        if str(quote.ticker or "").strip().upper() in existing_tickers:
            continue
        expiry = date.fromisoformat(quote.expiry)
        family = quote.ticker[-2:] if quote.ticker[-2] == "W" else "Mensal"
        candidate = {
            "underlying": "BOVA11", "ticker": quote.ticker, "side": quote.side.title(),
            "expiry": f"{expiry.day} {months[expiry.month]} {family}", "expiry_date": quote.expiry,
            "strike": quote.strike, "oi": None, "oi_unit": "contratos", "volume": quote.volume,
            "volume_unit": "R$", "last_price": quote.last, "last_trade_date": quote.trade_date,
            "flow_source": "XLSX", "trades": quote.trades, "iv": None,
            "dte": (expiry - date.fromisoformat(ref_date)).days,
            "bid": None, "ask": None, "delta": None, "gamma": None, "theta": None,
            "vega": None, "rho": None, "iv_source": None,
        }
        identity = contract_identity(candidate)
        if identity in existing:
            continue
        mid, spread_pct, price_quality, age_days = quote_quality(
            None, None, quote.trade_date, ref_date
        )
        candidate.update({
            "mid": mid, "spread_pct": spread_pct, "quote_quality": price_quality,
            "quote_age_days": age_days, "iv_quality": "ausente",
        })
        records.append(candidate)
        existing_tickers.add(str(quote.ticker or "").strip().upper())
        if identity is not None:
            existing.add(identity)


def contract_identity(row):
    """Identity required to compare two collections: ticker, side, expiry, strike."""
    ticker = str(row.get("ticker") or "").strip().upper()
    side = _norm_side(row.get("side"))
    expiry = str(row.get("expiry_date") or "").strip()
    if not expiry:
        expiry = _label_key(row.get("expiry"))
    strike = _finite(row.get("strike"))
    if not ticker or side not in ("call", "put") or not expiry or strike is None or strike <= 0:
        return None
    return (ticker, side, expiry, round(strike, 6))


def compare_contracts(current, prior, ref_date):
    previous = {}
    for row in prior:
        key = contract_identity(row)
        if key is not None and key not in previous:
            previous[key] = row
    matched = set()
    result = []
    for now in current:
        key = contract_identity(now)
        old = previous.get(key, {}) if key is not None else {}
        if key is not None and key in previous:
            matched.add(key)
        old_oi, new_oi = old.get("oi"), now.get("oi")
        change = new_oi - old_oi if old_oi is not None and new_oi is not None else None
        pct = change / old_oi * 100 if change is not None and old_oi and old_oi > 0 else None
        direction = None
        if change is not None:
            direction = "aumento" if change > 0 else "queda" if change < 0 else "sem variação"
        result.append({
            **now,
            "ref_date": ref_date,
            "oi_d1": old_oi,
            "oi_d": new_oi,
            "oi_change": change,
            "oi_change_abs": abs(change) if change is not None else None,
            "oi_change_pct": pct,
            "oi_change_direction": direction,
            "volume_d1": old.get("volume"),
            "volume_d": now.get("volume"),
            "comparison_status": "comum" if old else "novo",
        })
    for key, old in previous.items():
        if key in matched:
            continue
        result.append({
            **old,
            "ref_date": ref_date,
            "oi_d1": old.get("oi"),
            "oi_d": None,
            "oi_change": None,
            "oi_change_abs": None,
            "oi_change_pct": None,
            "oi_change_direction": None,
            "volume_d1": old.get("volume"),
            "volume_d": None,
            "comparison_status": "ausente",
        })
    return sorted(
        result,
        key=lambda row: (
            row.get("oi_change") is None,
            -abs(row.get("oi_change") or 0),
            row.get("ticker", ""),
            row.get("expiry_date") or "",
        ),
    )


COLUMNS = [
    ("underlying", "Ativo"), ("ticker", "Ticker"), ("side", "Lado"), ("expiry", "Vencimento"),
    ("expiry_date", "Data do vencimento"), ("strike", "Strike (R$)"),
    ("oi_d1", "OI D-1 (contratos)"), ("oi_d", "OI D (contratos)"),
    ("oi_change", "Δ OI (contratos)"), ("oi_change_pct", "Δ OI (%)"),
    ("volume_d1", "Volume financeiro D-1 (R$)"), ("volume_d", "Volume financeiro D (R$)"),
    ("comparison_status", "Comparação"), ("quote_quality", "Qualidade da cotação"),
    ("spread_pct", "Spread relativo (%)"), ("flow_source", "Fonte do fluxo D"),
    ("last_price", "Último preço (R$)"), ("last_trade_date", "Data do último negócio"),
    ("quote_age_days", "Idade do último negócio (dias)"),
    ("bid", "Bid D (R$)"), ("ask", "Ask D (R$)"), ("mid", "Mid D (R$)"),
    ("iv", "IV D (%)"), ("iv_source", "Fonte IV D"), ("iv_quality", "Qualidade da IV"),
    ("delta", "Delta D"), ("gamma", "Gamma D"), ("theta", "Theta D"),
    ("vega", "Vega D"), ("rho", "Rho D"), ("trades", "Negócios D"), ("dte", "DTE (dias)"),
]

CORE_KEYS = {
    "ticker", "strike", "side", "expiry", "oi_d1", "oi_d", "oi_change", "oi_change_pct",
    "volume_d1", "volume_d", "comparison_status", "quote_quality", "spread_pct",
}
STICKY_KEYS = {"ticker", "strike"}


def _fmt_num(value, digits=2):
    number = _finite(value)
    if number is None:
        return "N/D"
    return f"{number:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_pct(value, digits=1):
    number = _finite(value)
    if number is None:
        return "N/D"
    return f"{number * 100:.{digits}f}%".replace(".", ",")


def _fmt_spread(value):
    number = _finite(value)
    if number is None:
        return "N/D"
    return f"{_fmt_num(number, 2)}%"


def load_chain_history(data_dir, current, prior, ref_date, previous_date=None, spot=None):
    """Carrega histórico anterior por vencimento para surpresa e persistência."""
    expiries = {}
    for rec in list(current or []) + list(prior or []):
        expiry_date = rec.get("expiry_date")
        label = rec.get("expiry") or rec.get("expiry_label") or ""
        if expiry_date and label and expiry_date not in expiries:
            expiries[expiry_date] = label
    sessions = {}
    cutoff = previous_date or ref_date
    for expiry_date, label in sorted(expiries.items()):
        week = week_from_label(label)
        exp_type = f"Semanal {week}" if week else "Mensal"
        history = load_wall_history(
            data_dir, label, cutoff, spot=spot, exp_date=expiry_date,
            exp_type=exp_type, max_sessions=20,
        )
        for snap in history:
            sessions.setdefault(snap["date"], []).extend(snap["records"])
        if previous_date:
            prev_rows = [r for r in (prior or []) if r.get("expiry_date") == expiry_date]
            if prev_rows:
                sessions.setdefault(previous_date, []).extend(prev_rows)
    return [{"date": d, "records": rows} for d, rows in sorted(sessions.items())]


def build_position_analysis(current, prior, ref_date, previous_date=None, spot=None,
                            history_sessions=None, rows=None):
    """Calcula rolagem possível, liquidez e surpresa para a página Chain OI."""
    forward = infer_forward(current or prior, spot=spot, session_date=ref_date)
    rollover = rollover_candidates(prior, current, forward=forward, session_date=ref_date)
    liquidity = liquidity_summary(
        current, prior, session_date=ref_date, previous_session_date=previous_date,
    )
    surprises = []
    if history_sessions:
        source_rows = rows if rows is not None else current
        current_changes = [
            {
                "ticker": rec.get("ticker"), "side": str(rec.get("side") or "").lower(),
                "expiry_date": rec.get("expiry_date"), "strike": rec.get("strike"),
                "oi_change": rec.get("oi_change"),
            }
            for rec in (source_rows or []) if rec.get("oi_change") is not None
        ]
        history_changes = history_oi_changes(history_sessions)
        prior_changes = {d: rows for d, rows in history_changes.items() if d < ref_date}
        surprises = build_oi_surprises(
            current_changes, prior_changes, forward=forward, session_date=ref_date,
        )
    available = [item for item in surprises if item.get("status") == "ok"]
    surprise_summary = {
        "available": len(available),
        "total": len([item for item in surprises]) or len(current or []),
        "status": "ok" if available else "N/D",
        "reason": None if available else "Janela curta de sessões comparáveis (histórico de 20 sessões não carregado).",
        "top": sorted(available, key=lambda item: abs(item.get("score") or 0.0), reverse=True)[:5],
    }
    return {
        "forward": forward,
        "rollover": rollover,
        "liquidity": liquidity,
        "surprise": surprise_summary,
    }


def render_position_panel(analysis):
    if not analysis:
        return ""
    rollover = analysis.get("rollover") or {}
    summary = rollover.get("summary") or {}
    candidates = rollover.get("candidates") or []
    liquidity = analysis.get("liquidity") or {}
    liq_summary = liquidity.get("summary") or {}
    change = liquidity.get("change_vs_previous") or {}
    surprise = analysis.get("surprise") or {}

    if candidates:
        rows_html = "".join(
            '<tr>'
            f'<td>{escape(str(c.get("side")))}</td>'
            f'<td>{escape(str(c.get("source_ticker") or ""))}</td>'
            f'<td>{escape(str(c.get("source_expiry") or ""))} · K{_fmt_num(c.get("source_strike"), 2)}</td>'
            f'<td>{escape(str(c.get("destination_ticker") or ""))}</td>'
            f'<td>{escape(str(c.get("destination_expiry") or ""))} · K{_fmt_num(c.get("destination_strike"), 2)}</td>'
            f'<td>{_fmt_num(c.get("quantity"), 0)}</td>'
            f'<td>{_fmt_pct(c.get("reduction_fraction"))}</td>'
            f'<td>{_fmt_num(c.get("strike_shift"), 2)}</td>'
            f'<td>{_fmt_num(c.get("exposure_transferred"), 2)}</td>'
            '</tr>'
            for c in candidates[:12]
        )
        rollover_html = (
            '<div class="table-wrap" style="max-height:260px"><table>'
            '<thead><tr><th>Lado</th><th>Origem</th><th>Venc. origem</th>'
            '<th>Destino</th><th>Venc. destino</th><th>Qtd. compatível</th>'
            '<th>Fração da redução</th><th>Deslocamento K</th><th>Exposição transferida (R$)</th></tr></thead>'
            f'<tbody>{rows_html}</tbody></table></div>'
        )
    else:
        rollover_html = '<p class="summary">Nenhum candidato de rolagem compatível na sessão.</p>'

    by_expiry_html = ""
    for expiry, item in sorted((liquidity.get("by_expiry") or {}).items()):
        by_expiry_html += (
            f'<tr><td>{escape(str(expiry or "N/D"))}</td><td>{_fmt_spread(item.get("spread_pct_median"))}</td>'
            f'<td>{_fmt_spread(item.get("spread_pct_oi_weighted"))}</td>'
            f'<td>{_fmt_pct(item.get("quoted_oi_fraction"))}</td>'
            f'<td>{item.get("unilateral_count", 0)}</td><td>{item.get("crossed_count", 0)}</td></tr>'
        )
    change_txt = (
        f"Δ spread mediano {_fmt_num(change.get('spread_pct_median_change_pp'), 2)} p.p. · "
        f"Δ fração OI cotado {_fmt_num(change.get('quoted_oi_fraction_change_pp'), 2)} p.p. · "
        f"Δ unilaterais {change.get('unilateral_count_change', 'N/D')}"
        if change else "Mudança diária indisponível (sem D-1 completo)."
    )
    if surprise.get("status") == "ok" and surprise.get("top"):
        surprise_txt = (
            f"{surprise.get('available', 0)}/{surprise.get('total', 0)} com surpresa disponível · "
            + "; ".join(
                f"{item.get('ticker')} ΔOI {_fmt_num(item.get('delta_oi'), 0)} · score {_fmt_num(item.get('score'), 2)}"
                for item in (surprise.get("top") or [])
            )
        )
    else:
        surprise_txt = f"N/D — {surprise.get('reason') or 'janela curta de sessões comparáveis'}"
    return f'''<section class="rollover-panel" aria-label="Rolagem possível, liquidez e surpresa de OI">
<div class="panel-title">Rolagem possível (hipótese) — sem atribuição de identidade</div>
<p class="summary">{escape(str(rollover.get("hypothesis") or ""))} Forward: {_fmt_num(analysis.get("forward"), 2)} · candidatos: {summary.get("candidate_count", 0)} · quantidade alocada: {_fmt_num(summary.get("allocated_contracts"), 0)} ({_fmt_pct(summary.get("allocated_fraction_of_reduction"))} da redução)</p>
{rollover_html}
<div class="panel-title" style="margin-top:14px">Liquidez e spread relativo ao ponto médio</div>
<p class="summary">Spread mediano: {_fmt_spread(liq_summary.get("spread_pct_median"))} · ponderado por OI: {_fmt_spread(liq_summary.get("spread_pct_oi_weighted"))} · fração do OI cotado (bilateral): {_fmt_pct(liq_summary.get("quoted_oi_fraction"))} · unilaterais: {liq_summary.get("unilateral_count", 0)} · cruzadas: {liq_summary.get("crossed_count", 0)}. {escape(change_txt)}</p>
<div class="table-wrap" style="max-height:220px"><table><thead><tr><th>Vencimento</th><th>Spread mediano</th><th>Spread ponderado OI</th><th>OI cotado bilateral</th><th>Unilaterais</th><th>Cruzadas</th></tr></thead><tbody>{by_expiry_html}</tbody></table></div>
<p class="summary">Cotação unilateral não é spread zero. <b>Surpresa de ΔOI:</b> {escape(surprise_txt)}</p>
</section>
'''


def render_html(rows, dates, output_path, analysis=None):
    data = json.dumps(rows, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    position_panel = render_position_panel(analysis)
    header_cells = []
    for key, title in COLUMNS:
        classes = []
        if key not in CORE_KEYS:
            classes.append("detail")
        if key in STICKY_KEYS:
            classes.append("sticky col-" + key)
        cls = f' class="{" ".join(classes)}"' if classes else ""
        header_cells.append(f'<th scope="col" data-key="{escape(key)}"{cls}>{escape(title)}</th>')
    headers = "".join(header_cells)
    cols_js = json.dumps([key for key, _ in COLUMNS])
    detail_js = json.dumps([key for key, _ in COLUMNS if key not in CORE_KEYS])
    titles_js = json.dumps({key: title for key, title in COLUMNS}, ensure_ascii=False)
    title_dates = escape(f"D-1: {dates.get('previous') or '—'} · D: {dates.get('current') or '—'}")
    html = f'''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Chain OI Changes</title>
<style>
:root{{--bg:#fafaf8;--fg:#1a1a18;--muted:#686862;--panel:#fff;--line:#ddd;--accent:#177d67;--pos:#116149;--neg:#a4262c}}
[data-theme=dark]{{--bg:#0d1117;--fg:#c9d1d9;--muted:#9aa4af;--panel:#161b22;--line:#30363d;--accent:#53c6a7;--pos:#6ee7b7;--neg:#fca5a5}}
*{{box-sizing:border-box}}
html,body{{max-width:100%;overflow-x:hidden}}
body{{margin:0;padding:20px;background:var(--bg);color:var(--fg);font:14px system-ui,sans-serif}}
header{{display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap;min-width:0}}
header>div{{min-width:0}} h1{{font-size:22px;margin:0;overflow-wrap:anywhere}}
.dates{{color:var(--muted);margin-top:5px}}
.controls{{display:flex;gap:8px;flex-wrap:wrap;margin:18px 0;min-width:0}}
.controls>*{{min-width:0;max-width:100%}}
input,select,button{{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:10px 12px;min-height:44px;font-size:14px}}
button{{cursor:pointer}} button:hover{{border-color:var(--accent)}}
button:focus-visible,input:focus-visible,select:focus-visible{{outline:2px solid var(--accent);outline-offset:2px}}
.controls input[type=search]{{flex:1 1 220px}}
.summary{{color:var(--muted);margin:8px 2px;line-height:1.5}}
.table-wrap{{width:100%;max-width:100%;overflow:auto;border:1px solid var(--line);border-radius:8px;background:var(--panel);max-height:calc(100vh - 230px);-webkit-overflow-scrolling:touch}}
table{{border-collapse:separate;border-spacing:0;width:100%;white-space:nowrap}}
th,td{{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;background:var(--panel)}}
th{{position:sticky;top:0;background:var(--panel);cursor:pointer;z-index:1}}
td:nth-child(-n+4),th:nth-child(-n+4){{text-align:left}}
tbody tr:hover td{{background:color-mix(in srgb,var(--accent) 8%,var(--panel))}}
th.sticky,td.sticky{{position:sticky;background:var(--panel);z-index:2}}
th.sticky{{z-index:4}}
.col-ticker{{left:0;min-width:118px;max-width:118px;overflow:hidden;text-overflow:ellipsis}}
.col-strike{{left:118px;min-width:78px;max-width:78px;box-shadow:1px 0 0 var(--line)}}
.detail{{display:none}} .show-detail .detail{{display:table-cell}}
.pos{{color:var(--pos)}} .neg{{color:var(--neg)}}
.rollover-panel{{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px 14px;margin:0 0 16px;min-width:0}}
.panel-title{{font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px}}
.rollover-panel .summary{{margin:6px 0}}
.rollover-panel th,.rollover-panel td{{font-size:12px;padding:6px 8px}}
@media(max-width:700px){{body{{padding:12px}}h1{{font-size:19px}}.controls>*{{flex:1 1 100%}}input,select,button{{width:100%}}.table-wrap{{max-height:70dvh}}}}
</style></head><body><header><div><h1>Chain OI Changes</h1><div class="dates">{title_dates}</div></div><button id="theme-toggle" type="button" aria-label="Alternar tema claro e escuro">◐ Tema</button></header>
{position_panel}
<div class="controls">
<label for="expiry" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Vencimento</label>
<select id="expiry" aria-label="Filtrar por vencimento"><option value="">Todos vencimentos</option></select>
<label for="side" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Lado</label>
<select id="side" aria-label="Filtrar por lado"><option value="">Calls e puts</option><option value="call">Call</option><option value="put">Put</option></select>
<label for="search" class="sr-only" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Buscar</label>
<input id="search" type="search" placeholder="Buscar ticker, vencimento ou strike" aria-label="Buscar ticker, vencimento ou strike">
<button id="toggle-details" type="button" aria-pressed="false">Mostrar detalhes</button>
<button id="download" type="button">Baixar CSV filtrado</button>
</div>
<div class="summary" id="count" aria-live="polite"></div>
<div class="table-wrap" role="region" aria-label="Tabela de contratos" tabindex="0"><table><thead><tr>{headers}</tr></thead><tbody id="body"></tbody></table></div>
<script>
const rows={data}, cols={cols_js}, detailKeys=new Set({detail_js}), titles={titles_js}; let sortKey='oi_change_abs', sortDesc=true;
const body=document.getElementById('body'), expiry=document.getElementById('expiry'), side=document.getElementById('side'), search=document.getElementById('search');
const fmt=v=>v===null||v===undefined?'':typeof v==='number'?new Intl.NumberFormat('pt-BR',{{maximumFractionDigits:4}}).format(v):String(v);
const fmtSigned=v=>v===null||v===undefined?'':(typeof v==='number'&&v>0?'+':'')+fmt(v);
const fmtDate=v=>{{if(!v)return '';const m=/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})$/.exec(String(v));return m?`${{m[3]}}/${{m[2]}}/${{m[1]}}`:String(v)}};
const fmtCell=(k,v,r)=>{{if(k==='oi_change'){{const d=r.oi_change_direction?` (${{r.oi_change_direction}})`:'';return fmtSigned(v)+d}}if(k==='oi_change_pct')return fmtSigned(v);if(k==='last_trade_date'||k==='expiry_date')return fmtDate(v);return fmt(v)}};
for(const x of [...new Set(rows.map(r=>r.expiry))].sort()){{const o=document.createElement('option');o.value=x;o.textContent=x;expiry.append(o)}}
function filtered(){{const q=search.value.toLowerCase().trim();return rows.filter(r=>(!expiry.value||r.expiry===expiry.value)&&(!side.value||String(r.side||'').toLowerCase()===side.value)&&(!q||[r.ticker,r.expiry,r.side,r.comparison_status,r.quote_quality,r.strike].some(v=>String(v??'').toLowerCase().includes(q)))).sort((a,b)=>{{const x=a[sortKey],y=b[sortKey];if(x==null)return y==null?0:1;if(y==null)return -1;const c=typeof x==='number'&&typeof y==='number'?x-y:String(x).localeCompare(String(y));return sortDesc?-c:c}})}}
function draw(){{const list=filtered();body.replaceChildren(...list.map(r=>{{const tr=document.createElement('tr');for(const k of cols){{const td=document.createElement('td');td.dataset.key=k;if(detailKeys.has(k))td.classList.add('detail');if(k==='ticker')td.classList.add('sticky','col-ticker');if(k==='strike')td.classList.add('sticky','col-strike');const text=fmtCell(k,r[k],r);td.textContent=text;if(k==='oi_change'){{const cls=r.oi_change>0?'pos':r.oi_change<0?'neg':null;if(cls)td.classList.add(cls);td.title=text}}tr.append(td)}}return tr}}));
const common=list.filter(r=>r.comparison_status==='comum').length, fresh=list.filter(r=>r.comparison_status==='novo').length, gone=list.filter(r=>r.comparison_status==='ausente').length;
document.getElementById('count').textContent=`${{list.length}} contratos · comuns: ${{common}} · novos: ${{fresh}} · ausentes: ${{gone}}`}}
document.querySelectorAll('th').forEach(th=>th.addEventListener('click',()=>{{if(sortKey===th.dataset.key)sortDesc=!sortDesc;else{{sortKey=th.dataset.key;sortDesc=false}}draw()}}));[expiry,side,search].forEach(x=>x.addEventListener('input',draw));
document.getElementById('toggle-details').onclick=e=>{{const on=document.body.classList.toggle('show-detail');e.currentTarget.setAttribute('aria-pressed',String(on));e.currentTarget.textContent=on?'Ocultar detalhes':'Mostrar detalhes'}};draw();
document.getElementById('download').onclick=()=>{{const list=filtered(), q=v=>'"'+String(v??'').replaceAll('"','""')+'"';const csv=[{json.dumps([title for _, title in COLUMNS])}.join(';'),...list.map(r=>cols.map(k=>q(r[k])).join(';'))].join('\\r\\n');const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\\ufeff'+csv],{{type:'text/csv;charset=utf-8'}}));a.download='bova11_chain_oi_changes.csv';a.click();URL.revokeObjectURL(a.href)}};
function setTheme(dark){{document.documentElement.toggleAttribute('data-theme',!!dark);if(dark)document.documentElement.setAttribute('data-theme','dark');try{{localStorage.setItem('bova11-theme',dark?'dark':'light')}}catch(e){{}}}}
document.getElementById('theme-toggle').onclick=()=>{{setTheme(document.documentElement.getAttribute('data-theme')!=='dark');parent.postMessage({{type:'bova11-theme',dark:document.documentElement.getAttribute('data-theme')==='dark'}},'*')}};
try{{setTheme(localStorage.getItem('bova11-theme')==='dark')}}catch(e){{}}
addEventListener('message',e=>{{if(e.data?.type==='bova11-theme')setTheme(!!e.data.dark)}});
</script></body></html>'''
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as target:
        target.write(html)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--ref-date", required=True)
    parser.add_argument("--ref-tag", required=True)
    parser.add_argument("--previous-tag", default="")
    parser.add_argument("--spot", type=float, default=None, help="Spot/forward opcional para prioridade de rolagem")
    args = parser.parse_args()
    current_files = discover_expirations(args.data_dir, args.ref_tag)
    if not current_files:
        print(f"Erro: nenhum CSV de fechamento encontrado para {args.ref_tag} em {args.data_dir}", file=sys.stderr)
        return 2
    current, prior = [], []
    previous_date = tag_to_iso_nearest(args.previous_tag, args.ref_date) if args.previous_tag else None
    for item in current_files:
        if not os.path.isfile(item["close"]):
            continue
        current.extend(read_contracts(item["close"], item["label"], item["volume"], args.ref_date))
    if args.previous_tag:
        for item in discover_expirations(args.data_dir, args.previous_tag):
            if item["close"] and os.path.isfile(item["close"]):
                prior.extend(read_contracts(item["close"], item["label"], item["volume"], previous_date or args.ref_date))
    if args.ref_tag.lower() == normalize_tag(args.ref_tag):
        append_xlsx_contracts(current, load_options_snapshot(args.data_dir, args.ref_date), args.ref_date)
    rows = compare_contracts(current, prior, args.ref_date)
    forward = infer_forward(current or prior, spot=args.spot, session_date=args.ref_date)
    history_sessions = load_chain_history(
        args.data_dir, current, prior, args.ref_date,
        previous_date=previous_date, spot=forward,
    )
    analysis = build_position_analysis(
        current, prior, args.ref_date, previous_date=previous_date, spot=args.spot,
        history_sessions=history_sessions, rows=rows,
    )
    render_html(rows, {"current": args.ref_date, "previous": previous_date}, args.output, analysis=analysis)
    print(f"Chain OI Changes: {len(rows)} contratos → {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
