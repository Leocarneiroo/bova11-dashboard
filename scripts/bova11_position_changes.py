#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rolagem possível, paredes, surpresa de OI, liquidez e risco de concentração.

Módulo de funções puras para a entrega 09 do Diagnóstico 4D. Todos os
resultados são dicionários serializáveis em JSON (sem NaN/Inf) e nunca
atribuem identidade a participantes: OI e volume não identificam quem abriu,
fechou ou rolou posição.

API principal:
- ``rollover_candidates(previous_rows, current_rows, forward=..., ...)``
- ``aggregate_walls(records, spot=..., ...)``
- ``wall_persistence(history, side=..., wall_type="oi", ...)``
- ``oi_surprise(current_delta, history_deltas, ...)``
- ``build_oi_surprises(current_changes, history_changes, ...)``
- ``liquidity_summary(current_rows, previous_rows=..., ...)``
- ``pin_risk(records, spot=..., ...)`` e ``pin_risk_by_expiry(...)``
"""

from __future__ import annotations

import math
import statistics
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Optional, Sequence

from bova11_shared import expiry_label_to_iso_nearest, is_b3_business_day

VERSION = "position-changes-v1"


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
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError:
        return None


def _norm_side(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if text in ("c", "call", "calls"):
        return "call"
    if text in ("p", "put", "puts"):
        return "put"
    return None


def _resolve_expiry(raw: Mapping[str, Any], session_date: Optional[str]) -> Optional[str]:
    for key in ("expiry_date", "expiry_iso", "expiry_iso_date", "exp_date", "maturity"):
        iso = _iso_date(raw.get(key))
        if iso:
            return iso
    label = raw.get("expiry") or raw.get("expiry_label") or raw.get("venc") or raw.get("label")
    if label:
        reference = _iso_date(session_date) or date.today().isoformat()
        return expiry_label_to_iso_nearest(str(label), reference)
    return None


def normalize_contract(raw: Mapping[str, Any], session_date: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Normaliza um contrato de opção (um lado) para as funções do módulo."""
    if not isinstance(raw, Mapping):
        return None
    side = _norm_side(raw.get("side") or raw.get("option_type") or raw.get("tipo"))
    strike = _finite(raw.get("strike") if raw.get("strike") is not None else raw.get("K"))
    if side is None or strike is None or strike <= 0:
        return None
    expiry = _resolve_expiry(raw, session_date)
    if expiry is None:
        return None
    oi = _finite(raw.get("oi") if raw.get("oi") is not None else raw.get("open_interest"))
    if oi is not None and oi < 0:
        oi = None
    multiplier = _finite(raw.get("multiplier"))
    multiplier = multiplier if multiplier is not None and multiplier > 0 else 1.0
    ticker = str(raw.get("ticker") or raw.get("symbol") or "").strip().upper()
    if not ticker:
        ticker = f"{expiry}:{side}:{strike:g}"
    return {
        "ticker": ticker,
        "side": side,
        "expiry_date": expiry,
        "strike": float(strike),
        "oi": oi,
        "oi_d1": _finite(raw.get("oi_d1")),
        "oi_change": _finite(raw.get("oi_change")),
        "bid": _finite(raw.get("bid")),
        "ask": _finite(raw.get("ask")),
        "mid": _finite(raw.get("mid")),
        "last": _finite(raw.get("last") if raw.get("last") is not None else raw.get("last_price")),
        "last_trade_date": _iso_date(raw.get("last_trade_date")),
        "volume": _finite(raw.get("volume")),
        "gamma": _finite(raw.get("gamma")),
        "delta": _finite(raw.get("delta")),
        "iv": _finite(raw.get("iv") if raw.get("iv") is not None else raw.get("iv_pct")),
        "multiplier": float(multiplier),
        "source": raw.get("source") or raw.get("flow_source"),
    }


def normalize_contracts(rows: Iterable[Any], session_date: Optional[str] = None) -> list[dict[str, Any]]:
    """Aceita contratos canônicos ou linhas B3 com call_*/put_* (ou c_*/p_*).

    Também aceita DataFrames pandas (usa ``to_dict("records")``).
    """
    if rows is None:
        return []
    if hasattr(rows, "to_dict") and not isinstance(rows, Mapping):
        try:
            rows = rows.to_dict("records")
        except Exception:
            rows = list(rows)
    out: list[dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, Mapping):
            continue
        # Linha com campos por lado (formato B3 / módulos atuais).
        split = any(k in raw for k in ("call_oi", "put_oi", "c_oi", "p_oi",
                                       "call_ticker", "put_ticker", "c_ticker", "p_ticker"))
        if split and raw.get("side") is None:
            strike = _finite(raw.get("strike"))
            if strike is None or strike <= 0:
                continue
            for prefix, short, side in (("call", "c", "call"), ("put", "p", "put")):
                ticker = str(raw.get(f"{prefix}_ticker") or raw.get(f"{short}_ticker") or "").strip().upper()
                if not ticker:
                    expiry_hint = _resolve_expiry(raw, session_date) or ""
                    ticker = f"{expiry_hint}:{side}:{strike:g}"
                record_raw = {
                    "ticker": ticker, "side": side, "strike": strike,
                    "expiry_date": raw.get("expiry_date") or raw.get("exp_date"),
                    "expiry": raw.get("expiry") or raw.get("expiry_label") or raw.get("label"),
                    "oi": raw.get(f"{prefix}_oi") if raw.get(f"{prefix}_oi") is not None else raw.get(f"{short}_oi"),
                    "oi_d1": raw.get(f"{prefix}_oi_d1") if raw.get(f"{prefix}_oi_d1") is not None else raw.get(f"{short}_oi_d1"),
                    "oi_change": raw.get(f"{prefix}_oi_change") if raw.get(f"{prefix}_oi_change") is not None else raw.get(f"{short}_oi_change"),
                    "bid": raw.get(f"{prefix}_bid") if raw.get(f"{prefix}_bid") is not None else raw.get(f"{short}_bid"),
                    "ask": raw.get(f"{prefix}_ask") if raw.get(f"{prefix}_ask") is not None else raw.get(f"{short}_ask"),
                    "mid": raw.get(f"{prefix}_mid") if raw.get(f"{prefix}_mid") is not None else raw.get(f"{short}_mid"),
                    "last": raw.get(f"{prefix}_last") if raw.get(f"{prefix}_last") is not None else raw.get(f"{short}_last"),
                    "volume": raw.get(f"{prefix}_volume") if raw.get(f"{prefix}_volume") is not None else raw.get(f"{short}_volume"),
                    "gamma": raw.get(f"{prefix}_gamma") if raw.get(f"{prefix}_gamma") is not None else raw.get(f"{short}_gamma"),
                    "delta": raw.get(f"{prefix}_delta") if raw.get(f"{prefix}_delta") is not None else raw.get(f"{short}_delta"),
                    "iv": raw.get(f"{prefix}_iv") if raw.get(f"{prefix}_iv") is not None else raw.get(f"{short}_iv"),
                    "multiplier": raw.get("multiplier", 1.0),
                    "source": raw.get("source"),
                }
                rec = normalize_contract(record_raw, session_date=session_date)
                if rec is not None:
                    out.append(rec)
            continue
        # Registro já canônico ou no formato de chain_oi_changes.
        rec = normalize_contract(raw, session_date=session_date)
        if rec is not None:
            out.append(rec)
    return out


def _identity(record: Mapping[str, Any]) -> tuple:
    return (
        str(record.get("ticker") or "").upper(),
        record.get("side"),
        record.get("expiry_date"),
        round(float(record.get("strike") or 0.0), 6),
    )


def infer_forward(rows: Iterable[Any], spot: Optional[float] = None,
                  session_date: Optional[str] = None) -> Optional[float]:
    """Forward de referência: spot informado ou strike com delta call ≈ 0,50."""
    if _finite(spot) is not None and float(spot) > 0:
        return float(spot)
    records = normalize_contracts(rows, session_date=session_date)
    calls = [r for r in records if r["side"] == "call" and r.get("delta") is not None]
    if calls:
        best = min(calls, key=lambda r: abs(float(r["delta"]) - 0.5))
        return float(best["strike"])
    strikes = sorted({r["strike"] for r in records})
    if not strikes:
        return None
    return float(statistics.median(strikes))


def strike_interval(strikes: Iterable[float], spot: Optional[float] = None) -> Optional[float]:
    """Intervalo de strike local relevante para pin risk (±1 intervalo)."""
    values = sorted({float(s) for s in strikes if _finite(s) is not None and float(s) > 0})
    if len(values) < 2:
        return None
    gaps = [b - a for a, b in zip(values, values[1:]) if b - a > 1e-9]
    if not gaps:
        return None
    if _finite(spot) is not None:
        spot_val = float(spot)
        if spot_val <= values[0]:
            return float(gaps[0])
        if spot_val >= values[-1]:
            return float(gaps[-1])
        for a, b in zip(values, values[1:]):
            if a <= spot_val <= b:
                local = b - a
                if local > 1e-9:
                    return float(local)
    return float(statistics.median(gaps))


def _unit_exposure(record: Mapping[str, Any], spot: Optional[float],
                   metric: str = "gex") -> tuple[Optional[float], Optional[str]]:
    side_sign = 1.0 if record.get("side") == "call" else -1.0
    gamma = _finite(record.get("gamma"))
    if metric == "gex" and gamma is not None and _finite(spot) is not None:
        return side_sign * gamma * float(spot) ** 2 * 0.01, "R$/1%"
    delta = _finite(record.get("delta"))
    if metric in ("dex", "delta") and delta is not None:
        return delta * (float(spot) if _finite(spot) is not None else 1.0), "R$" if _finite(spot) is not None else "cotas"
    if metric == "oi":
        return 1.0, "contratos"
    return None, None


def rollover_candidates(
    previous_rows: Iterable[Any],
    current_rows: Iterable[Any],
    *,
    forward: Optional[float] = None,
    spot: Optional[float] = None,
    session_date: Optional[str] = None,
    multiplier: Optional[float] = None,
    exposure_metric: str = "gex",
) -> dict[str, Any]:
    """Aloca reduções de OI contra aumentos posteriores do mesmo lado.

    Prioridade do destino para cada origem: mesmo strike, menor distância ao
    forward e prazo mais próximo. Cada saldo (origem e destino) é consumido uma
    única vez. O resultado é candidatos sob hipótese, sem identidade.
    """
    previous = normalize_contracts(previous_rows, session_date=session_date)
    current = normalize_contracts(current_rows, session_date=session_date)
    prev_map = {}
    for rec in previous:
        key = _identity(rec)
        if key not in prev_map:
            prev_map[key] = rec
    fwd = infer_forward(current or previous, spot=spot, session_date=session_date)
    if _finite(forward) is not None:
        fwd = float(forward)

    sources: list[dict[str, Any]] = []
    destinations: list[dict[str, Any]] = []
    for rec in current:
        key = _identity(rec)
        old = prev_map.get(key)
        oi_d = rec.get("oi")
        if oi_d is None:
            continue
        oi_d1 = old.get("oi") if old is not None else rec.get("oi_d1")
        if oi_d1 is None:
            continue
        expiry = rec.get("expiry_date")
        if session_date and _iso_date(expiry) and _iso_date(expiry) <= _iso_date(session_date):
            continue
        delta = oi_d - oi_d1
        if delta == 0:
            continue
        entry = {
            "ticker": rec["ticker"], "side": rec["side"], "expiry_date": expiry,
            "strike": rec["strike"], "oi_d1": oi_d1, "oi_d": oi_d,
            "delta_oi": delta, "unit_exposure": _unit_exposure(rec, fwd, exposure_metric)[0],
            "exposure_unit": _unit_exposure(rec, fwd, exposure_metric)[1],
            "multiplier": float(multiplier if multiplier is not None else rec.get("multiplier", 1.0) or 1.0),
        }
        if delta < 0 and old is not None:
            sources.append(dict(entry, remaining=-delta, reduction=-delta))
        elif delta > 0:
            destinations.append(dict(entry, remaining=delta, increase=delta))

    # Ordem determinística das origens; destinos recebem prioridade por origem.
    sources.sort(key=lambda r: (r["expiry_date"] or "", r["side"], r["strike"], r["ticker"]))
    candidates: list[dict[str, Any]] = []
    for source in sources:
        if source["remaining"] <= 1e-12:
            continue
        eligible = [
            dest for dest in destinations
            if dest["remaining"] > 1e-12
            and dest["side"] == source["side"]
            and (dest["expiry_date"] or "") > (source["expiry_date"] or "")
        ]
        eligible.sort(key=lambda dest: (
            0 if abs(dest["strike"] - source["strike"]) <= 1e-9 else 1,
            abs(dest["strike"] - fwd) if fwd is not None else abs(dest["strike"] - source["strike"]),
            dest["expiry_date"] or "",
            dest["strike"],
            dest["ticker"],
        ))
        for dest in eligible:
            if source["remaining"] <= 1e-12:
                break
            if dest["remaining"] <= 1e-12:
                continue
            quantity = min(source["remaining"], dest["remaining"])
            if quantity <= 1e-12:
                continue
            source["remaining"] -= quantity
            dest["remaining"] -= quantity
            src_exp = _finite(source.get("unit_exposure"))
            dst_exp = _finite(dest.get("unit_exposure"))
            transferred = quantity * dst_exp if dst_exp is not None else None
            removed = quantity * src_exp if src_exp is not None else None
            candidates.append({
                "hypothesis": "rolagem possível sob hipótese; OI não identifica participante",
                "side": source["side"],
                "source_ticker": source["ticker"],
                "source_expiry": source["expiry_date"],
                "source_strike": source["strike"],
                "source_reduction": source["reduction"],
                "destination_ticker": dest["ticker"],
                "destination_expiry": dest["expiry_date"],
                "destination_strike": dest["strike"],
                "destination_increase": dest["increase"],
                "quantity": quantity,
                "reduction_fraction": quantity / source["reduction"] if source["reduction"] else None,
                "destination_fraction": quantity / dest["increase"] if dest["increase"] else None,
                "strike_shift": dest["strike"] - source["strike"],
                "tenor_shift_days": _days_between(source["expiry_date"], dest["expiry_date"]),
                "exposure_transferred": transferred,
                "source_exposure_removed": removed,
                "exposure_transferred_unit": dest.get("exposure_unit"),
                "notional_transferred": quantity * dest["strike"] * dest.get("multiplier", 1.0),
                "notional_unit": "R$ (strike × contratos)",
            })

    total_reduction = math.fsum(s["reduction"] for s in sources)
    allocated = math.fsum(c["quantity"] for c in candidates)
    total_increase = math.fsum(d["increase"] for d in destinations)
    by_side: dict[str, dict[str, float]] = {}
    for side in ("call", "put"):
        side_cands = [c for c in candidates if c["side"] == side]
        side_src = math.fsum(s["reduction"] for s in sources if s["side"] == side)
        side_dst = math.fsum(d["increase"] for d in destinations if d["side"] == side)
        side_alloc = math.fsum(c["quantity"] for c in side_cands)
        by_side[side] = {
            "candidates": len(side_cands),
            "allocated_contracts": side_alloc,
            "total_reduction": side_src,
            "total_increase": side_dst,
            "allocated_fraction_of_reduction": side_alloc / side_src if side_src > 0 else None,
        }
    return {
        "version": VERSION,
        "hypothesis": "Rolagem possível: alocação sob hipótese; não identifica participante nem atribui identidade.",
        "forward": fwd,
        "exposure_metric": exposure_metric,
        "candidates": candidates,
        "summary": {
            "candidate_count": len(candidates),
            "total_reduction": total_reduction,
            "total_increase": total_increase,
            "allocated_contracts": allocated,
            "allocated_fraction_of_reduction": allocated / total_reduction if total_reduction > 0 else None,
            "allocated_fraction_of_increase": allocated / total_increase if total_increase > 0 else None,
            "by_side": by_side,
        },
    }


def _days_between(start: Optional[str], end: Optional[str]) -> Optional[int]:
    if not start or not end:
        return None
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except ValueError:
        return None


def _select_top(rows: list[dict[str, Any]], *, spot: Optional[float],
                abs_value: bool = False) -> Optional[dict[str, Any]]:
    if not rows:
        return None
    def magnitude(row):
        value = row["value"]
        return abs(value) if abs_value and value is not None else value
    valid = [r for r in rows if r.get("value") is not None]
    if not valid:
        return None
    top_value = max(magnitude(r) for r in valid)
    tied = [r for r in valid if abs(magnitude(r) - top_value) <= 1e-9 * max(1.0, abs(top_value))]
    def tie_key(row):
        dist = abs(row["strike"] - spot) if spot is not None else 0.0
        return (dist, row["strike"])
    chosen = min(tied, key=tie_key)
    return {
        **chosen,
        "tied_strikes": sorted(r["strike"] for r in tied),
        "tie_count": len(tied),
        "distance_abs": abs(chosen["strike"] - spot) if spot is not None else None,
        "distance_pct": (chosen["strike"] / spot - 1.0) * 100.0 if spot not in (None, 0) else None,
    }


def aggregate_walls(
    rows: Iterable[Any],
    *,
    spot: float,
    session_date: Optional[str] = None,
    top_n: int = 5,
) -> dict[str, Any]:
    """Paredes separadas por OI e por exposição (GEX bruto por strike)."""
    records = normalize_contracts(rows, session_date=session_date)
    spot_val = _finite(spot)
    if spot_val is None or spot_val <= 0:
        return {"spot": None, "by_side": {}, "status": "Spot indisponível"}
    buckets: dict[str, dict[float, dict[str, Any]]] = {"call": {}, "put": {}}
    for rec in records:
        if rec.get("oi") is None or rec["oi"] <= 0:
            continue
        strike = rec["strike"]
        item = buckets[rec["side"]].setdefault(strike, {
            "side": rec["side"], "strike": strike, "oi": 0.0,
            "gamma_oi": 0.0, "gamma_complete": True, "exposure": 0.0, "exposure_complete": True,
        })
        item["oi"] += rec["oi"]
        gamma = _finite(rec.get("gamma"))
        if gamma is None:
            item["gamma_complete"] = False
            item["exposure_complete"] = False
        else:
            item["gamma_oi"] += rec["oi"] * gamma
            item["exposure"] += rec["oi"] * gamma * spot_val * spot_val * 0.01

    by_side: dict[str, Any] = {}
    for side, strikes_map in buckets.items():
        rows_oi = []
        rows_exp = []
        for strike in sorted(strikes_map):
            item = strikes_map[strike]
            # Exposição de parede é o módulo do GEX bruto do lado no strike; sinal fica em gex_signed.
            gex_signed = item["exposure"] if side == "call" else -item["exposure"]
            row_oi = {
                "side": side, "strike": strike, "value": item["oi"],
                "oi": item["oi"],
                "exposure": item["exposure"] if item["exposure_complete"] else None,
                "gamma_oi": item["gamma_oi"] if item["gamma_complete"] else None,
                "distance_abs": abs(strike - spot_val),
                "distance_pct": (strike / spot_val - 1.0) * 100.0,
            }
            row_exp = {
                "side": side, "strike": strike,
                "value": item["exposure"] if item["exposure_complete"] else None,
                "gex_signed": gex_signed if item["exposure_complete"] else None,
                "gamma_oi": item["gamma_oi"] if item["gamma_complete"] else None,
                "oi": item["oi"],
                "distance_abs": abs(strike - spot_val),
                "distance_pct": (strike / spot_val - 1.0) * 100.0,
            }
            rows_oi.append(row_oi)
            rows_exp.append(row_exp)
        ranked_oi = sorted(
            rows_oi, key=lambda r: (-r["value"], abs(r["strike"] - spot_val), r["strike"])
        )
        ranked_exp = sorted(
            (r for r in rows_exp if r["value"] is not None),
            key=lambda r: (-r["value"], abs(r["strike"] - spot_val), r["strike"]),
        )
        by_side[side] = {
            "by_oi": _select_top(rows_oi, spot=spot_val),
            "by_exposure": _select_top(rows_exp, spot=spot_val),
            "top_oi": ranked_oi[:top_n],
            "top_exposure": ranked_exp[:top_n],
            "strikes_with_oi": len(rows_oi),
        }
    return {
        "version": VERSION,
        "spot": spot_val,
        "strike_interval": strike_interval([r["strike"] for r in records], spot_val),
        "by_side": by_side,
        "note": "Paredes descritivas; OI e gregas não identificam o participante.",
    }


def is_consecutive_session(previous_date: Any, current_date: Any, *,
                           trading_days: Optional[Sequence[str]] = None,
                           holidays: Optional[Iterable[str]] = None) -> bool:
    """True quando current é a próxima sessão após previous (sem lacuna)."""
    prev_iso, curr_iso = _iso_date(previous_date), _iso_date(current_date)
    if not prev_iso or not curr_iso:
        return False
    prev_d, curr_d = date.fromisoformat(prev_iso), date.fromisoformat(curr_iso)
    if curr_d <= prev_d:
        return False
    if trading_days:
        seq = sorted({_iso_date(d) for d in trading_days if _iso_date(d)})
        if prev_iso in seq:
            idx = seq.index(prev_iso)
            return idx + 1 < len(seq) and seq[idx + 1] == curr_iso
    holiday_set = {date.fromisoformat(_iso_date(h)) for h in (holidays or []) if _iso_date(h)}
    if not is_b3_business_day(curr_d) or curr_d in holiday_set:
        return False
    cursor = prev_d + timedelta(days=1)
    while cursor < curr_d:
        if is_b3_business_day(cursor) and cursor not in holiday_set:
            return False
        cursor += timedelta(days=1)
    return True


def _normalize_history(history: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}
    for item in history or []:
        if not isinstance(item, Mapping):
            continue
        iso = _iso_date(item.get("date") or item.get("session_date"))
        if not iso:
            continue
        by_date[iso] = dict(item, date=iso)
    return [by_date[d] for d in sorted(by_date)]


def wall_persistence(
    history: Iterable[Mapping[str, Any]],
    *,
    side: str,
    wall_type: str = "oi",
    strike: Optional[float] = None,
    trading_days: Optional[Sequence[str]] = None,
    holidays: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """Sessões consecutivas no topo, velocidade e distância ao spot.

    Cada item de ``history`` deve ter ``date``, ``spot`` e ``records`` (ou
    ``rows``). A sequência reinicia quando o strike do topo muda ou quando
    existe lacuna de sessão entre as datas.
    """
    side_norm = _norm_side(side)
    if side_norm is None:
        raise ValueError("Lado inválido; use 'call' ou 'put'.")
    if wall_type not in ("oi", "exposure"):
        raise ValueError("wall_type deve ser 'oi' ou 'exposure'.")
    sessions = _normalize_history(history)
    snapshots: list[dict[str, Any]] = []
    for session in sessions:
        rows = session.get("records", session.get("rows", []))
        walls = aggregate_walls(rows, spot=float(session.get("spot") or 0.0),
                                session_date=session["date"])
        wall = walls.get("by_side", {}).get(side_norm, {}).get(f"by_{wall_type}")
        snapshots.append({"date": session["date"], "spot": walls.get("spot"), "wall": wall})
    if not snapshots:
        return {"version": VERSION, "status": "N/D", "reason": "Histórico ausente",
                "consecutive_sessions": None}
    last = snapshots[-1]
    target_wall = last["wall"]
    if target_wall is None:
        return {"version": VERSION, "status": "N/D", "reason": "Parede indisponível",
                "consecutive_sessions": None, "date": last["date"]}
    top_strike = float(strike) if _finite(strike) is not None else float(target_wall["strike"])

    run: list[dict[str, Any]] = []
    reset_reason = None
    for idx in range(len(snapshots) - 1, -1, -1):
        snap = snapshots[idx]
        wall = snap["wall"]
        if wall is None or abs(float(wall["strike"]) - top_strike) > 1e-9:
            break
        if run:
            later = run[-1]  # run está em ordem decrescente; run[-1] é o mais recente adjacente
            if not is_consecutive_session(snap["date"], later["date"],
                                          trading_days=trading_days, holidays=holidays):
                reset_reason = "lacuna"
                break
        run.append(snap)
    run.reverse()  # mais antigo -> mais recente
    count = len(run)
    first_wall = run[0]["wall"] if run else None
    last_wall = run[-1]["wall"] if run else None
    speed_brl = None
    speed_oi = None
    if count >= 2 and first_wall and last_wall:
        first_exp = _finite(first_wall.get("exposure") if wall_type == "oi" else first_wall.get("value"))
        last_exp = _finite(last_wall.get("exposure") if wall_type == "oi" else last_wall.get("value"))
        if first_exp is not None and last_exp is not None:
            speed_brl = (last_exp - first_exp) / (count - 1)
        first_oi = _finite(first_wall.get("oi"))
        last_oi = _finite(last_wall.get("oi"))
        if first_oi is not None and last_oi is not None:
            speed_oi = (last_oi - first_oi) / (count - 1)
    return {
        "version": VERSION,
        "status": "ok",
        "side": side_norm,
        "wall_type": wall_type,
        "top_strike": top_strike,
        "date": snapshots[-1]["date"],
        "spot": snapshots[-1]["spot"],
        "consecutive_sessions": count,
        "run_start_date": run[0]["date"] if run else None,
        "current_value": last_wall.get("value"),
        "current_oi": last_wall.get("oi"),
        "distance_abs": last_wall.get("distance_abs"),
        "distance_pct": last_wall.get("distance_pct"),
        "speed_brl_per_session": speed_brl,
        "oi_speed_per_session": speed_oi,
        "reset_reason": reset_reason,
        "sessions_evaluated": len(snapshots),
        "note": "Sequência reinicia em lacuna de sessão ou troca de strike no topo.",
    }


def _median(values: Sequence[float]) -> Optional[float]:
    vals = [float(v) for v in values if _finite(v) is not None]
    return float(statistics.median(vals)) if vals else None


def oi_surprise(
    current_delta: Optional[float],
    history_deltas: Iterable[Any],
    *,
    window: int = 20,
    min_obs: int = 5,
) -> dict[str, Any]:
    """Surpresa de ΔOI por mediana e MAD das até 20 sessões anteriores.

    ``history_deltas`` pode conter números ou registros com ``delta_oi`` /
    ``oi_change``. Ordem esperada: mais antigo -> mais recente. Janela curta
    (< ``min_obs``), MAD zero ou ΔOI ausente produzem N/D explícito.
    """
    deltas: list[float] = []
    if history_deltas is None:
        history_iter: Iterable[Any] = []
    elif isinstance(history_deltas, Mapping):
        history_iter = []
    else:
        history_iter = history_deltas
    for item in history_iter:
        if isinstance(item, Mapping):
            value = item.get("delta_oi", item.get("oi_change", item.get("delta")))
        else:
            value = item
        num = _finite(value)
        if num is not None:
            deltas.append(num)
    deltas = deltas[-int(window):] if window and window > 0 else deltas
    current = _finite(current_delta)
    base = {
        "version": VERSION,
        "current_delta": current,
        "window": len(deltas),
        "median": None,
        "mad": None,
        "score": None,
        "status": "N/D",
        "reason": None,
    }
    if current is None:
        base["reason"] = "ΔOI atual ausente"
        return base
    if len(deltas) < int(min_obs):
        base["reason"] = "Janela curta de sessões comparáveis"
        return base
    med = _median(deltas)
    if med is None:
        base["reason"] = "Janela curta de sessões comparáveis"
        return base
    mad = _median([abs(v - med) for v in deltas])
    base["median"] = med
    base["mad"] = mad
    if mad is None or mad == 0:
        base["reason"] = "MAD zero"
        return base
    score = 0.6745 * (current - med) / mad
    base["status"] = "ok"
    base["score"] = score
    base["reason"] = None
    return base


def build_oi_surprises(
    current_changes: Iterable[Mapping[str, Any]],
    history_changes: Mapping[str, Sequence[Mapping[str, Any]]] | Sequence[Mapping[str, Any]],
    *,
    forward: Optional[float] = None,
    session_date: Optional[str] = None,
    window: int = 20,
    min_obs: int = 5,
    tenor_tolerance_days: int = 0,
    moneyness_tolerance: float = 0.02,
) -> list[dict[str, Any]]:
    """Calcula surpresa para uma lista de contratos comparáveis por lado,
    prazo e distância ao forward.

    ``history_changes`` pode ser um mapeamento ``{data: [mudanças]}`` ou uma
    lista de sessões ``{"date": ..., "changes": [...], "forward": ...}``.
    Cada mudança histórica deve conter ``side``, ``expiry_date``, ``strike`` e
    ``delta_oi``/``oi_change``; opcionalmente ``forward``.
    """
    if isinstance(history_changes, Mapping):
        raw_sessions = [{"date": d, "changes": rows} for d, rows in sorted(history_changes.items())]
    else:
        raw_sessions = [dict(s) for s in (history_changes or []) if isinstance(s, Mapping)]
    sessions = []
    for s in raw_sessions:
        iso = _iso_date(s.get("date") or s.get("session_date"))
        if not iso:
            continue
        changes = s.get("changes", s.get("rows", []))
        sessions.append({
            "date": iso,
            "changes": list(changes or []),
            "forward": _finite(s.get("forward")) if s.get("forward") is not None else _finite(forward),
        })
    sessions.sort(key=lambda s: s["date"])
    out: list[dict[str, Any]] = []
    for target in current_changes or []:
        if not isinstance(target, Mapping):
            continue
        side = _norm_side(target.get("side") or target.get("option_type"))
        strike = _finite(target.get("strike"))
        expiry = _resolve_expiry(target, session_date)
        delta = _finite(target.get("delta_oi", target.get("oi_change")))
        t_forward = _finite(target.get("forward")) if target.get("forward") is not None else _finite(forward)
        if side is None or strike is None or expiry is None:
            continue
        target_expiry = date.fromisoformat(expiry)
        target_money = ((strike - t_forward) / t_forward) if t_forward else None
        comparable: list[float] = []
        used_dates: list[str] = []
        for session in reversed(sessions):
            if session_date and session["date"] >= _iso_date(session_date):
                continue
            fwd = session.get("forward") or t_forward
            if fwd is None or fwd <= 0:
                continue
            for change in session["changes"]:
                if not isinstance(change, Mapping):
                    continue
                if _norm_side(change.get("side") or change.get("option_type")) != side:
                    continue
                c_strike = _finite(change.get("strike"))
                c_delta = _finite(change.get("delta_oi", change.get("oi_change")))
                c_expiry = _resolve_expiry(change, session["date"])
                if c_strike is None or c_delta is None:
                    continue
                if c_expiry:
                    c_expiry_date = date.fromisoformat(c_expiry)
                    if abs((c_expiry_date - target_expiry).days) > tenor_tolerance_days:
                        continue
                if target_money is not None:
                    c_money = (c_strike - fwd) / fwd
                    if abs(c_money - target_money) > moneyness_tolerance:
                        continue
                comparable.append(c_delta)
                if session["date"] not in used_dates:
                    used_dates.append(session["date"])
            if len(comparable) >= window:
                break
        surprise = oi_surprise(delta, comparable[-window:], window=window, min_obs=min_obs)
        out.append({
            "ticker": target.get("ticker"),
            "side": side,
            "expiry_date": expiry,
            "strike": strike,
            "delta_oi": delta,
            **surprise,
            "comparable_sessions": len(used_dates),
            "criteria": {
                "side": side,
                "tenor_tolerance_days": tenor_tolerance_days,
                "moneyness_tolerance": moneyness_tolerance,
            },
        })
    return out


def quote_liquidity(row: Mapping[str, Any], *, prior: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Liquidez de um contrato: spread relativo ao mid e fração de OI cotado.

    Cotação unilateral não é spread zero: o spread fica None e o status é
    explicitamente ``unilateral``. Cotação cruzada (ask < bid) também é
    sinalizada e não gera spread utilizável.
    """
    bid = _finite(row.get("bid"))
    ask = _finite(row.get("ask"))
    oi = _finite(row.get("oi"))
    mid = _finite(row.get("mid"))
    status = "sem cotação"
    crossed = False
    two_sided = False
    any_quote = False
    spread_pct = None
    if bid is not None or ask is not None:
        if bid is not None and ask is not None:
            if bid > 0 and ask > 0 and ask > bid:
                two_sided = True
                any_quote = True
                mid = (bid + ask) / 2.0 if mid is None else mid
                spread_pct = (ask - bid) / mid * 100.0 if mid and mid > 0 else None
                status = "bilateral"
            elif bid > 0 and ask > 0 and ask == bid:
                two_sided = True
                any_quote = True
                mid = bid if mid is None else mid
                spread_pct = 0.0
                status = "bilateral"
            elif bid > 0 and ask > 0 and ask < bid:
                crossed = True
                any_quote = True
                mid = None
                spread_pct = None
                status = "cruzada"
            elif (bid is not None and bid > 0) or (ask is not None and ask > 0):
                any_quote = True
                status = "unilateral"
            else:
                status = "sem cotação"
        else:
            if (bid is not None and bid > 0) or (ask is not None and ask > 0):
                any_quote = True
                status = "unilateral"
            else:
                status = "sem cotação"
    prior_spread = None
    prior_oi = None
    if prior is not None:
        prior_info = quote_liquidity(prior)
        prior_spread = prior_info["spread_pct"]
        prior_oi = _finite(prior.get("oi"))
    spread_change = (
        spread_pct - prior_spread if spread_pct is not None and prior_spread is not None else None
    )
    oi_change = oi - prior_oi if oi is not None and prior_oi is not None else None
    return {
        "ticker": row.get("ticker"),
        "side": row.get("side"),
        "expiry_date": row.get("expiry_date"),
        "strike": _finite(row.get("strike")),
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "spread_pct": spread_pct,
        "status": status,
        "crossed": crossed,
        "two_sided_quote": two_sided,
        "any_quote": any_quote,
        "quoted_oi": oi if two_sided and oi is not None else 0.0 if oi is not None else None,
        "any_quoted_oi": oi if any_quote and oi is not None else 0.0 if oi is not None else None,
        "oi": oi,
        "oi_change_daily": oi_change,
        "spread_change_pp": spread_change,
        "last_trade_date": row.get("last_trade_date"),
        "quote_age_days": (
            (_days_between(row.get("last_trade_date"), row.get("_ref_date")))
            if row.get("last_trade_date") and row.get("_ref_date") else None
        ),
    }


def _aggregate_liquidity(items: list[dict[str, Any]]) -> dict[str, Any]:
    known_oi = [x for x in items if x.get("oi") is not None and x["oi"] >= 0]
    total_oi = math.fsum(x["oi"] for x in known_oi)
    quoted_oi = math.fsum(x["quoted_oi"] for x in known_oi if x.get("quoted_oi") is not None)
    any_quoted_oi = math.fsum(x["any_quoted_oi"] for x in known_oi if x.get("any_quoted_oi") is not None)
    spreads = [x for x in items if x["spread_pct"] is not None]
    weighted_spread = None
    if spreads:
        weight_sum = math.fsum((x.get("oi") or 0.0) for x in spreads)
        if weight_sum > 0:
            weighted_spread = math.fsum(x["spread_pct"] * (x.get("oi") or 0.0) for x in spreads) / weight_sum
        else:
            weighted_spread = statistics.median(x["spread_pct"] for x in spreads)
    return {
        "contracts": len(items),
        "known_oi_contracts": len(known_oi),
        "total_oi_known": total_oi if known_oi else None,
        "quoted_oi": quoted_oi if known_oi else None,
        "quoted_oi_fraction": quoted_oi / total_oi if total_oi > 0 else None,
        "any_quoted_oi_fraction": any_quoted_oi / total_oi if total_oi > 0 else None,
        "spread_pct_median": statistics.median(x["spread_pct"] for x in spreads) if spreads else None,
        "spread_pct_oi_weighted": weighted_spread,
        "bilateral_count": sum(1 for x in items if x["status"] == "bilateral"),
        "unilateral_count": sum(1 for x in items if x["status"] == "unilateral"),
        "crossed_count": sum(1 for x in items if x["status"] == "cruzada"),
        "no_quote_count": sum(1 for x in items if x["status"] == "sem cotação"),
    }


def liquidity_summary(
    current_rows: Iterable[Any],
    previous_rows: Optional[Iterable[Any]] = None,
    *,
    session_date: Optional[str] = None,
    previous_session_date: Optional[str] = None,
) -> dict[str, Any]:
    """Resumo de liquidez por contrato/vencimento com mudança diária."""
    current = normalize_contracts(current_rows, session_date=session_date)
    previous = normalize_contracts(previous_rows, session_date=previous_session_date or session_date) if previous_rows else []
    prev_map = {_identity(r): r for r in previous}
    ref = _iso_date(session_date)
    contracts: list[dict[str, Any]] = []
    for rec in current:
        prior = prev_map.get(_identity(rec))
        row = dict(rec, _ref_date=ref)
        info = quote_liquidity(row, prior=prior)
        info["ticker"] = rec.get("ticker")
        contracts.append(info)
    summary = _aggregate_liquidity(contracts)
    by_expiry: dict[str, Any] = {}
    for expiry in sorted({c.get("expiry_date") or "" for c in contracts}):
        items = [c for c in contracts if (c.get("expiry_date") or "") == expiry]
        by_expiry[expiry] = _aggregate_liquidity(items)
    change = None
    if previous:
        prev_normalized = []
        for rec in previous:
            prev_info = quote_liquidity(dict(rec, _ref_date=_iso_date(previous_session_date) or ref))
            prev_normalized.append(prev_info)
        prev_summary = _aggregate_liquidity(prev_normalized)
        def _delta(key):
            a, b = summary.get(key), prev_summary.get(key)
            if a is None or b is None:
                return None
            return a - b
        change = {
            "spread_pct_median_change_pp": _delta("spread_pct_median"),
            "spread_pct_oi_weighted_change_pp": _delta("spread_pct_oi_weighted"),
            "quoted_oi_fraction_change": _delta("quoted_oi_fraction"),
            "quoted_oi_fraction_change_pp": (
                _delta("quoted_oi_fraction") * 100.0 if _delta("quoted_oi_fraction") is not None else None
            ),
            "unilateral_count_change": (
                summary["unilateral_count"] - prev_summary["unilateral_count"]
            ),
            "previous_summary": prev_summary,
        }
    return {
        "version": VERSION,
        "contracts": contracts,
        "summary": summary,
        "by_expiry": by_expiry,
        "change_vs_previous": change,
        "note": "Cotação unilateral não tem spread; spread é relativo ao ponto médio do book bilateral.",
    }


def historical_band_frequency(
    samples: Iterable[Any],
    *,
    min_obs: int = 20,
) -> dict[str, Any]:
    """Frequência histórica de fechamento na faixa; N/D com amostra curta.

    ``samples`` pode conter booleanos, números (close) ou dicionários com
    ``in_band`` ou ``close``/``lower``/``upper``.
    """
    outcomes: list[bool] = []
    for sample in samples or []:
        if isinstance(sample, Mapping):
            if "in_band" in sample and sample.get("in_band") is not None:
                outcomes.append(bool(sample["in_band"]))
                continue
            close = _finite(sample.get("close") or sample.get("spot") or sample.get("settlement"))
            lower = _finite(sample.get("lower"))
            upper = _finite(sample.get("upper"))
            if close is not None and lower is not None and upper is not None:
                outcomes.append(lower <= close <= upper)
        else:
            outcomes.append(bool(sample))
    n = len(outcomes)
    hits = sum(1 for x in outcomes if x)
    validated = n >= int(min_obs)
    return {
        "n": n,
        "hits": hits,
        "frequency": hits / n if validated and n else None,
        "min_obs": int(min_obs),
        "validated": validated,
        "status": "validado" if validated else "N/D — amostra histórica insuficiente",
        "note": "Frequência observada descritiva; não transforma o indicador em probabilidade garantida.",
    }


def _pin_for_group(records: list[dict[str, Any]], *, expiry_date: Optional[str], spot: float,
                   historical_frequency: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    spot_val = float(spot)
    valid = [r for r in records if r.get("strike") is not None and r["strike"] > 0]
    strikes = sorted({r["strike"] for r in valid})
    step = strike_interval(strikes, spot_val)
    known_oi = [r for r in valid if r.get("oi") is not None and r["oi"] >= 0]
    missing_oi = sum(1 for r in valid if r.get("oi") is None or r["oi"] < 0)
    total_oi = math.fsum(r["oi"] for r in known_oi)
    if step is None or not valid:
        return {
            "version": VERSION, "expiry_date": expiry_date, "spot": spot_val,
            "status": "N/D", "reason": "Strikes insuficientes para intervalo",
            "strike_interval": None, "band_lower": None, "band_upper": None,
            "oi_fraction": None, "gross_gamma_share": None,
            "dominant_strike": None, "distance_to_dominant_strike": None,
            "is_probability": False, "validation": historical_frequency,
        }
    lower, upper = spot_val - step, spot_val + step
    eps = 1e-9
    band = [r for r in valid if lower - eps <= r["strike"] <= upper + eps]
    band_known_oi = [r for r in band if r.get("oi") is not None and r["oi"] >= 0]
    band_oi = math.fsum(r["oi"] for r in band_known_oi)
    oi_fraction = band_oi / total_oi if total_oi > 0 and missing_oi == 0 else (band_oi / total_oi if total_oi > 0 else None)

    # Gamma bruto (OI × gamma, sem sinal), em base de índice e em R$/1%.
    gamma_known = [r for r in valid if r.get("oi") is not None and r["oi"] > 0 and r.get("gamma") is not None]
    gamma_missing = any(
        r.get("oi") is not None and r["oi"] > 0 and r.get("gamma") is None for r in valid
    )
    band_gamma_oi = math.fsum(r["oi"] * r["gamma"] for r in band
                              if r.get("oi") is not None and r["oi"] > 0 and r.get("gamma") is not None)
    total_gamma_oi = math.fsum(r["oi"] * r["gamma"] for r in gamma_known)
    gross_gamma_share = (
        band_gamma_oi / total_gamma_oi if total_gamma_oi > 0 and not gamma_missing else None
    )
    band_gamma_brl = band_gamma_oi * spot_val * spot_val * 0.01
    total_gamma_brl = total_gamma_oi * spot_val * spot_val * 0.01

    oi_rows = [r for r in valid if r.get("oi") is not None and r["oi"] >= 0]
    dominant = None
    if oi_rows:
        top_val = max(r["oi"] for r in oi_rows)
        tied = [r for r in oi_rows if abs(r["oi"] - top_val) <= 1e-9 * max(1.0, top_val)]
        chosen = min(tied, key=lambda r: (abs(r["strike"] - spot_val), r["strike"]))
        dominant = chosen["strike"]
    return {
        "version": VERSION,
        "expiry_date": expiry_date,
        "spot": spot_val,
        "status": "ok",
        "reason": None,
        "strike_interval": step,
        "band_lower": lower,
        "band_upper": upper,
        "band_oi": band_oi,
        "total_oi_known": total_oi,
        "oi_missing_contracts": missing_oi,
        "oi_complete": missing_oi == 0,
        "oi_fraction": oi_fraction,
        "gross_gamma_oi_band": band_gamma_oi if not gamma_missing else None,
        "gross_gamma_oi_total": total_gamma_oi if total_gamma_oi > 0 else None,
        "gross_gamma_share": gross_gamma_share,
        "gross_gamma_brl_band": band_gamma_brl if not gamma_missing else None,
        "gross_gamma_brl_total": total_gamma_brl if total_gamma_brl > 0 else None,
        "gamma_complete": not gamma_missing,
        "dominant_strike": dominant,
        "distance_to_dominant_strike": (dominant - spot_val) if dominant is not None else None,
        "distance_to_dominant_strike_pct": (
            (dominant / spot_val - 1.0) * 100.0 if dominant is not None and spot_val else None
        ),
        "is_probability": False,
        "validation": dict(historical_frequency) if historical_frequency else None,
        "status_label": (
            "Indicador descritivo; validação histórica ausente — não é probabilidade"
            if not historical_frequency or not historical_frequency.get("validated")
            else "Indicador descritivo com frequência histórica observada; não é garantia"
        ),
    }


def pin_risk(
    rows: Iterable[Any],
    *,
    spot: float,
    session_date: Optional[str] = None,
    historical_frequency: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Pin risk de um vencimento: fração de OI e gamma bruto em ±1 strike do spot."""
    records = normalize_contracts(rows, session_date=session_date)
    expiry = records[0].get("expiry_date") if records else None
    return _pin_for_group(records, expiry_date=expiry, spot=spot,
                          historical_frequency=historical_frequency)


def pin_risk_by_expiry(
    rows: Iterable[Any],
    *,
    spot: float,
    session_date: Optional[str] = None,
    historical_frequency: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    """Calcula pin risk por vencimento, com denominador explícito."""
    records = normalize_contracts(rows, session_date=session_date)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        grouped.setdefault(rec.get("expiry_date") or "", []).append(rec)
    return {
        expiry: _pin_for_group(
            recs, expiry_date=expiry or None, spot=spot,
            historical_frequency=(historical_frequency or {}).get(expiry),
        )
        for expiry, recs in sorted(grouped.items())
    }


def _label_key(label: Any) -> str:
    import re
    return re.sub(r"\s+", " ", str(label or "").replace("_", " ").strip().lower())


def discover_history_files(data_dir: Any, expiry_label: str, ref_date: Any, *,
                           max_sessions: int = 20) -> list[dict[str, str]]:
    """Lista fechamentos anteriores do mesmo vencimento em ``data_dir``.

    Retorna sessões ordenadas (mais antiga -> mais recente), sem a sessão de
    referência, ignorando arquivos de Volume e duplicatas pre/pos.
    """
    import os
    import re
    from bova11_shared import tag_to_iso_nearest
    data_dir = str(data_dir)
    ref_iso = _iso_date(ref_date)
    wanted = _label_key(expiry_label)
    if not ref_iso or not os.path.isdir(data_dir):
        return []
    chosen: dict[str, tuple[tuple[int, float], str, str]] = {}
    for name in os.listdir(data_dir):
        lower = name.lower()
        if not lower.endswith(".csv") or "volume" in lower or " copy" in lower:
            continue
        match = re.match(r"^venc\s+(.+?)\s+fechamento\s+\(([^ )]+)\)\.csv$", name, re.I)
        if match:
            label, tag = match.group(1), match.group(2)
        else:
            match = re.match(r"^venc_(.+?)_fechamento__([^_]+)_\.csv$", name, re.I)
            if not match:
                continue
            label, tag = match.group(1), match.group(2)
        if _label_key(label) != wanted:
            continue
        iso = tag_to_iso_nearest(tag, ref_iso)
        if not iso or iso >= ref_iso:
            continue
        priority = 2 if "pos" in tag.lower() else 0 if "pre" in tag.lower() else 1
        path = os.path.join(data_dir, name)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        current = chosen.get(iso)
        if current is None or (priority, mtime) > current[0]:
            chosen[iso] = ((priority, mtime), tag, path)
    ordered = sorted(chosen)
    if max_sessions and max_sessions > 0:
        ordered = ordered[-int(max_sessions):]
    return [{"date": iso, "tag": chosen[iso][1], "path": chosen[iso][2]} for iso in ordered]


def load_wall_history(data_dir: Any, expiry_label: str, ref_date: Any, *,
                      spot: float, exp_date: Optional[str] = None,
                      exp_type: Optional[str] = None, max_sessions: int = 20
                      ) -> list[dict[str, Any]]:
    """Carrega até ``max_sessions`` sessões anteriores para persistência de paredes/surpresa."""
    from bova11_shared import parse_b3_close_csv
    try:
        from bova11_expiry_family import (
            collapse_option_records_by_strike, collapse_option_rows_by_strike,
            filter_expiry_family, matches_expiry_label,
        )
    except ImportError:  # pragma: no cover
        return []
    history = []
    for entry in discover_history_files(data_dir, expiry_label, ref_date, max_sessions=max_sessions):
        rows_raw = parse_b3_close_csv(entry["path"], merge_volume=True, ref_date=entry["date"])
        if not rows_raw:
            continue
        if exp_date and exp_type:
            try:
                import pandas as pd
                frame = filter_expiry_family(pd.DataFrame(rows_raw), exp_date, exp_type)
                rows_raw = frame.to_dict("records") if not frame.empty else []
            except Exception:
                rows_raw = [
                    row for row in rows_raw
                    if matches_expiry_label(row.get("call_ticker", ""), row.get("put_ticker", ""), expiry_label)
                ]
        else:
            rows_raw = [
                row for row in rows_raw
                if matches_expiry_label(row.get("call_ticker", ""), row.get("put_ticker", ""), expiry_label)
            ]
        if not rows_raw:
            continue
        collapsed = collapse_option_records_by_strike(rows_raw)
        records = [dict(row, expiry_date=exp_date) for row in collapsed]
        history.append({"date": entry["date"], "spot": spot, "records": records})
    return history


def history_oi_changes(history: Iterable[Mapping[str, Any]], *,
                       session_date: Optional[str] = None) -> dict[str, list[dict[str, Any]]]:
    """Deriva ΔOI por contrato entre sessões consecutivas do histórico."""
    sessions = _normalize_history(history)
    changes: dict[str, list[dict[str, Any]]] = {}
    previous: dict[tuple, dict[str, Any]] = {}
    for session in sessions:
        records = normalize_contracts(session.get("records", session.get("rows", [])),
                                      session_date=session["date"])
        current_map = {}
        for rec in records:
            key = _identity(rec)
            if key not in current_map:
                current_map[key] = rec
        deltas = []
        for key, rec in current_map.items():
            old = previous.get(key)
            if old is None or old.get("oi") is None or rec.get("oi") is None:
                continue
            delta = rec["oi"] - old["oi"]
            if delta != 0:
                deltas.append({
                    "ticker": rec.get("ticker"), "side": rec.get("side"),
                    "expiry_date": rec.get("expiry_date"), "strike": rec.get("strike"),
                    "delta_oi": delta,
                })
        if deltas:
            changes[session["date"]] = deltas
        previous = current_map
    return changes
