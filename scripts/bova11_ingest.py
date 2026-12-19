#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Leitura unificada das cadeias B3 para treino e pesquisa.

Responsabilidades:
- validar data do arquivo, vencimento, ticker, lado e strike;
- filtrar a família correta (mensal x semanal W1..W5) usando o rótulo do arquivo;
- reconciliar duplicatas por identidade (strike + tickers), sem dobrar OI/volume;
- casar o arquivo Volume pela identidade do contrato, não apenas pelo strike;
- preservar ausências como None e registrar cobertura/liquidez por perna.
"""

from __future__ import annotations

import datetime as dt
import os
import re

from bova11_shared import (
    b3_layout_kind,
    detect_b3_schema,
    expiry_label_to_iso_nearest,
    parse_b3_close_csv,
    parse_br_number,
    tag_to_iso_nearest,
)
from bova11_expiry_family import (
    expected_ticker_family,
    finite_number,
    parse_ticker_family,
    week_from_label,
)

MAX_REL_SPREAD = 0.50

_CLOSE_RE = re.compile(
    r"^venc (.+?) fechamento \(([^ )]+)\)\.csv$", re.IGNORECASE
)
_CLOSE_ALT_RE = re.compile(
    r"^venc_(.+?)_fechamento__([^_]+)_\.csv$", re.IGNORECASE
)


def _as_date(value):
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def parse_close_filename(filename):
    """Retorna (rótulo_vencimento, tag_sessao) ou (None, None)."""
    base = os.path.basename(str(filename))
    match = _CLOSE_RE.match(base) or _CLOSE_ALT_RE.match(base)
    if not match:
        return None, None
    label = match.group(1).replace("_", " ").strip()
    tag = match.group(2).strip()
    return label, tag


def volume_path_for(close_path):
    """Caminho convencional do Volume companheiro, se aplicável."""
    path = os.fspath(close_path)
    base = os.path.basename(path)
    if " Volume).csv" in base or base.endswith("_Volume_.csv"):
        return None
    repl = re.search(r"\([^)]+\)\.csv$", path)
    if repl:
        return re.sub(r"\)\.csv$", " Volume).csv", path)
    if path.endswith("_.csv"):
        return path[:-5] + "_Volume_.csv"
    return None


def _expiry_type(label):
    week = week_from_label(label)
    if week:
        return f"Semanal {week}"
    if re.search(r"\bsemanal\b", str(label), re.IGNORECASE):
        return "Semanal"
    return "Mensal"


def _valid_oi(value):
    value = finite_number(value)
    if value is None or value < 0:
        return None
    return value


def _valid_nonneg(value):
    value = finite_number(value)
    if value is None or value < 0:
        return None
    return value


def _same_value(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return a == b


def _reconcile_group(group, stats):
    """Concilia linhas com a mesma identidade; conflito vira ausência."""
    if len(group) == 1:
        return group[0]
    stats["duplicates_removed"] += len(group) - 1
    keys = []
    for row in group:
        for key in row:
            if key not in keys:
                keys.append(key)
    merged = {}
    conflicts = []
    for key in keys:
        if key.endswith("_xlsx_quote"):
            merged[key] = next(
                (row.get(key) for row in group if row.get(key) is not None), None
            )
            continue
        values = [row.get(key) for row in group if row.get(key) is not None]
        if not values:
            merged[key] = None
            continue
        first = values[0]
        if all(_same_value(first, value) for value in values[1:]):
            merged[key] = first
        else:
            merged[key] = None
            conflicts.append(key)
            stats.setdefault("conflict_fields", []).append(key)
            stats["duplicate_conflicts"] += 1
    merged["conflict_fields"] = sorted(set(conflicts))
    merged["conflict"] = bool(conflicts)
    return merged


def _row_identity_core(strike, call_ticker, put_ticker):
    call_t = str(call_ticker or "").strip().upper()
    put_t = str(put_ticker or "").strip().upper()
    return strike, call_t, put_t, bool(call_t and put_t)


def reconcile_records(rows, stats=None):
    """Dedup/reconciliação por identidade; sem tickers usa a linha completa."""
    stats = stats if stats is not None else {}
    stats.setdefault("duplicates_removed", 0)
    stats.setdefault("duplicate_conflicts", 0)
    groups = {}
    order = []
    for row in rows:
        strike, call_t, put_t, has_pair = _row_identity_core(
            row.get("strike"), row.get("call_ticker"), row.get("put_ticker")
        )
        scope = (
            row.get("session") or row.get("date"),
            row.get("exp_date") or row.get("expiry") or row.get("label"),
        )
        if has_pair:
            identity = ("ticker", scope, strike, call_t, put_t)
        elif call_t or put_t:
            identity = ("side_ticker", scope, strike, call_t, put_t, row.get("side"))
        else:
            payload = tuple(
                sorted(
                    (k, repr(v))
                    for k, v in row.items()
                    if not k.endswith("_xlsx_quote")
                )
            )
            identity = ("row", scope, strike, call_t, put_t, payload)
        if identity not in groups:
            groups[identity] = []
            order.append(identity)
        groups[identity].append(row)
    return [_reconcile_group(groups[item], stats) for item in order]


def read_volume_records(path, exp_date, exp_type, stats=None):
    """Lê Volume por (call_ticker, put_ticker, strike) com validação de família."""
    stats = stats if stats is not None else {}
    stats.setdefault("volume_rows_rejected", 0)
    stats.setdefault("volume_duplicates_removed", 0)
    stats.setdefault("duplicates_removed", 0)
    stats.setdefault("duplicate_conflicts", 0)
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="latin-1") as source:
            lines = source.readlines()
    except OSError:
        return {}
    if len(lines) < 2:
        return {}

    expected = {
        "call": expected_ticker_family(exp_date, exp_type, "call"),
        "put": expected_ticker_family(exp_date, exp_type, "put"),
    }
    valid = []
    for line in lines[1:]:
        cols = line.strip().replace("\r", "").split(";")
        if len(cols) < 11:
            stats["volume_rows_rejected"] += 1
            continue
        strike = finite_number(parse_br_number(cols[5], none_on_blank=True))
        call_t = str(cols[0] or "").strip().upper()
        put_t = str(cols[10] or "").strip().upper()
        if strike is None or strike <= 0 or not call_t or not put_t:
            stats["volume_rows_rejected"] += 1
            continue
        call_ok = parse_ticker_family(call_t) == expected["call"]
        put_ok = parse_ticker_family(put_t) == expected["put"]
        if not call_ok or not put_ok:
            stats["volume_rows_rejected"] += 1
            continue
        valid.append({
            "strike": strike,
            "call_ticker": call_t,
            "put_ticker": put_t,
            "call_volume": _valid_nonneg(parse_br_number(cols[1], none_on_blank=True)),
            "call_oi": _valid_oi(parse_br_number(cols[2], none_on_blank=True)),
            "call_bid": _valid_nonneg(parse_br_number(cols[3], none_on_blank=True)),
            "call_ask": _valid_nonneg(parse_br_number(cols[4], none_on_blank=True)),
            "put_bid": _valid_nonneg(parse_br_number(cols[6], none_on_blank=True)),
            "put_ask": _valid_nonneg(parse_br_number(cols[7], none_on_blank=True)),
            "put_oi": _valid_oi(parse_br_number(cols[8], none_on_blank=True)),
            "put_volume": _valid_nonneg(parse_br_number(cols[9], none_on_blank=True)),
        })

    local_stats = {
        "duplicates_removed": 0,
        "duplicate_conflicts": 0,
        "conflict_fields": [],
    }
    reconciled = reconcile_records(valid, local_stats)
    stats["volume_duplicates_removed"] += local_stats["duplicates_removed"]
    stats["duplicate_conflicts"] = (
        stats.get("duplicate_conflicts", 0) + local_stats["duplicate_conflicts"]
    )
    stats.setdefault("conflict_fields", []).extend(local_stats["conflict_fields"])
    out = {}
    for row in reconciled:
        out[(row["call_ticker"], row["put_ticker"], row["strike"])] = row
    return out


def _quote_metrics(bid, ask, max_rel_spread):
    bid = finite_number(bid)
    ask = finite_number(ask)
    if bid is None or ask is None or bid < 0 or ask <= 0 or ask < bid:
        return {
            "quote_valid": False,
            "liquid": False,
            "spread_rel": None,
            "spread_over_ask": None,
        }
    mid = (bid + ask) / 2.0
    if mid <= 0:
        return {
            "quote_valid": False,
            "liquid": False,
            "spread_rel": None,
            "spread_over_ask": None,
        }
    spread_rel = (ask - bid) / mid
    liquid = bid > 0 and spread_rel <= max_rel_spread
    return {
        "quote_valid": True,
        "liquid": liquid,
        "spread_rel": spread_rel,
        "spread_over_ask": (ask - bid) / ask,
    }


def _xlsx_trade_date(quote):
    if quote is None:
        return None
    if isinstance(quote, dict):
        value = quote.get("trade_date")
    else:
        value = getattr(quote, "trade_date", None)
    return str(value) if value else None


def _enrich_record(row, session_date, max_rel_spread):
    """Acrescenta liquidez, qualidade de IV e proveniência/idade da cotação."""
    for side in ("call", "put"):
        quote = _quote_metrics(
            row.get(f"{side}_bid"),
            row.get(f"{side}_ask"),
            max_rel_spread,
        )
        row[f"{side}_quote_valid"] = quote["quote_valid"]
        row[f"{side}_liquid"] = quote["liquid"]
        row[f"{side}_spread_rel"] = quote["spread_rel"]
        row[f"{side}_spread_over_ask"] = quote["spread_over_ask"]
        iv = finite_number(row.get(f"{side}_iv"))
        row[f"{side}_iv_reliable"] = bool(
            quote["liquid"] and iv is not None and iv > 0
        )
        raw_source = row.get(f"{side}_iv_source")
        iv_source = raw_source or ("B3_CSV" if iv is not None else None)
        row[f"{side}_iv_source"] = iv_source

        if iv_source == "XLSX":
            origin = "XLSX"
            trade_date = _xlsx_trade_date(row.get(f"{side}_xlsx_quote"))
            age = None
            if trade_date:
                try:
                    trade_day = dt.date.fromisoformat(trade_date[:10])
                    age = (session_date - trade_day).days
                    if age < 0:
                        age = None
                except ValueError:
                    age = None
        elif any(
            row.get(f"{side}_{field}") is not None
            for field in ("bid", "ask", "iv", "last", "delta", "gamma", "theta", "vega")
        ):
            origin = "B3_CSV"
            age = None
        else:
            origin = None
            age = None
        row[f"{side}_price_origin"] = origin
        row[f"{side}_price_age_days"] = age
    return row


def discover_session_files(session, data_dir=None):
    """Lista os CSVs principais (fechamento ou volume-layout) de uma sessão."""
    session_date = _as_date(session)
    data_dir = data_dir or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "data"
    )
    found = []
    try:
        names = sorted(os.listdir(data_dir))
    except OSError:
        return found
    for name in names:
        if not name.lower().endswith(".csv") or "volume" in name.lower():
            continue
        label, tag = parse_close_filename(name)
        if not label or not tag:
            continue
        if tag_to_iso_nearest(tag, session_date) == session_date.isoformat():
            found.append(name)
    return found


def ingest_session(session, fnames, data_dir=None, max_rel_spread=MAX_REL_SPREAD):
    """Lê uma sessão e devolve vencimentos validados, reconciliados e separados.

    ``fnames`` são nomes (ou caminhos) de arquivos de fechamento; o Volume
    companheiro é localizado automaticamente. Retorna ``{'session', 'expiries',
    'diagnostics'}``; cada vencimento traz ``records`` (uma linha por par de
    contratos) e ``T`` em anos.
    """
    session_date = _as_date(session)
    data_dir = data_dir or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "data"
    )
    max_rel_spread = MAX_REL_SPREAD if max_rel_spread is None else float(max_rel_spread)
    diagnostics = {
        "files_considered": 0,
        "files_rejected": 0,
        "reject_reasons": {},
        "expired_files": 0,
        "rows_read": 0,
        "rows_rejected": 0,
        "duplicates_removed": 0,
        "duplicate_conflicts": 0,
        "oi_conflicts": 0,
        "volume_rows_rejected": 0,
        "volume_duplicates_removed": 0,
        "files_used": [],
        "empty_files": [],
        "missing_greeks_files": [],
        "missing_greeks_expiries": [],
        "warnings": [],
        "layout_counts": {"11": 0, "21": 0, "23": 0, "unknown": 0},
    }
    expiries = []
    seen_paths = set()

    for fname in sorted(fnames):
        diagnostics["files_considered"] += 1
        label, tag = parse_close_filename(fname)
        if not label or not tag:
            diagnostics["files_rejected"] += 1
            diagnostics["reject_reasons"]["filename"] = (
                diagnostics["reject_reasons"].get("filename", 0) + 1
            )
            continue
        tag_iso = tag_to_iso_nearest(tag, session_date)
        if not tag_iso or tag_iso != session_date.isoformat():
            diagnostics["files_rejected"] += 1
            diagnostics["reject_reasons"]["session_date_mismatch"] = (
                diagnostics["reject_reasons"].get("session_date_mismatch", 0) + 1
            )
            continue
        exp_iso = expiry_label_to_iso_nearest(label, session_date)
        if not exp_iso:
            diagnostics["files_rejected"] += 1
            diagnostics["reject_reasons"]["expiry_label"] = (
                diagnostics["reject_reasons"].get("expiry_label", 0) + 1
            )
            continue
        exp_date = dt.date.fromisoformat(exp_iso)
        if exp_date <= session_date:
            diagnostics["expired_files"] += 1
            continue
        exp_type = _expiry_type(label)

        path = fname if os.path.isabs(fname) else os.path.join(data_dir, fname)
        path_key = os.path.abspath(path)
        if path_key in seen_paths:
            continue
        seen_paths.add(path_key)
        if not os.path.exists(path):
            diagnostics["files_rejected"] += 1
            diagnostics["reject_reasons"]["missing_file"] = (
                diagnostics["reject_reasons"].get("missing_file", 0) + 1
            )
            continue

        expected = {
            "call": expected_ticker_family(exp_iso, exp_type, "call"),
            "put": expected_ticker_family(exp_iso, exp_type, "put"),
        }
        with open(path, "r", encoding="latin-1") as source_file:
            file_lines = source_file.readlines()
        if len(file_lines) < 2 or not any(
            line.strip() for line in file_lines[1:]
        ):
            diagnostics["empty_files"].append(os.path.basename(path))
            diagnostics["warnings"].append(
                f"Arquivo vazio ignorado: {os.path.basename(path)}"
            )
            continue
        schema = detect_b3_schema(file_lines[0])
        layout = b3_layout_kind(schema)
        layout_key = str(schema) if schema in (11, 21, 23) else "unknown"
        diagnostics["layout_counts"][layout_key] += 1
        expiry_warnings = []
        has_greeks = layout == "greeks"
        exp_label = label
        if layout == "volume":
            main_stats = {
                "volume_rows_rejected": diagnostics["volume_rows_rejected"],
                "volume_duplicates_removed": diagnostics["volume_duplicates_removed"],
                "duplicates_removed": 0,
                "duplicate_conflicts": 0,
                "conflict_fields": [],
            }
            vol_map_main = read_volume_records(
                path, exp_iso, exp_type, stats=main_stats
            )
            diagnostics["volume_rows_rejected"] = main_stats["volume_rows_rejected"]
            diagnostics["volume_duplicates_removed"] = main_stats["volume_duplicates_removed"]
            diagnostics["duplicates_removed"] += main_stats.get("duplicates_removed", 0) + main_stats.get("volume_duplicates_removed", 0)
            diagnostics["duplicate_conflicts"] += main_stats.get("duplicate_conflicts", 0)
            diagnostics["rows_read"] += sum(
                1 for line in file_lines[1:] if line.strip()
            )
            raw_rows = list(vol_map_main.values())
            diagnostics["missing_greeks_files"].append(os.path.basename(path))
            diagnostics["missing_greeks_expiries"].append(exp_label)
            warning = (
                f"Arquivo de gregas ausente para {exp_label}: usando layout de "
                f"volume ({os.path.basename(path)}); gregas e IV ficam indisponíveis."
            )
            expiry_warnings.append(warning)
            diagnostics["warnings"].append(warning)
        else:
            raw_rows = parse_b3_close_csv(
                path, merge_volume=False, ref_date=session_date.isoformat()
            )
            diagnostics["rows_read"] += len(raw_rows)
        valid_rows = []
        for row in raw_rows:
            strike = finite_number(row.get("strike"))
            if strike is None or strike <= 0:
                diagnostics["rows_rejected"] += 1
                diagnostics["reject_reasons"]["strike"] = (
                    diagnostics["reject_reasons"].get("strike", 0) + 1
                )
                continue
            call_t = str(row.get("call_ticker") or "").strip().upper()
            put_t = str(row.get("put_ticker") or "").strip().upper()
            call_family = parse_ticker_family(call_t)
            put_family = parse_ticker_family(put_t)
            if (
                not call_t or not put_t
                or call_family != expected["call"]
                or put_family != expected["put"]
            ):
                diagnostics["rows_rejected"] += 1
                diagnostics["reject_reasons"]["ticker_side"] = (
                    diagnostics["reject_reasons"].get("ticker_side", 0) + 1
                )
                continue
            normalized = dict(row)
            normalized["strike"] = strike
            normalized["call_ticker"] = call_t
            normalized["put_ticker"] = put_t
            normalized["session"] = session_date.isoformat()
            normalized["exp_date"] = exp_iso
            normalized["expiry"] = label
            for side in ("call", "put"):
                for field in (
                    "oi", "delta", "gamma", "theta", "vega", "iv",
                    "bid", "ask", "last", "trades", "volume", "rho",
                ):
                    key = f"{side}_{field}"
                    if key in normalized:
                        value = finite_number(normalized.get(key))
                        if field in ("oi", "volume", "bid", "ask") and value is not None and value < 0:
                            value = None
                        normalized[key] = value
                    else:
                        normalized[key] = None
            valid_rows.append(normalized)

        vol_path = volume_path_for(path)
        vol_map = {}
        if vol_path and os.path.exists(vol_path):
            vol_stats = {
                "volume_rows_rejected": diagnostics["volume_rows_rejected"],
                "volume_duplicates_removed": diagnostics["volume_duplicates_removed"],
                "duplicates_removed": 0,
                "duplicate_conflicts": 0,
            }
            vol_map = read_volume_records(
                vol_path, exp_iso, exp_type, stats=vol_stats
            )
            diagnostics["volume_rows_rejected"] = vol_stats["volume_rows_rejected"]
            diagnostics["volume_duplicates_removed"] = vol_stats["volume_duplicates_removed"]

        if layout != "volume":
            for row in valid_rows:
                key = (
                    row["call_ticker"],
                    row["put_ticker"],
                    row["strike"],
                ) if row["call_ticker"] and row["put_ticker"] else None
                vol = vol_map.get(key) if key else None
                for side in ("call", "put"):
                    row[f"{side}_volume"] = vol.get(f"{side}_volume") if vol else row.get(f"{side}_volume")
                    if vol:
                        for field in ("bid", "ask"):
                            if row.get(f"{side}_{field}") is None and vol.get(f"{side}_{field}") is not None:
                                row[f"{side}_{field}"] = vol[f"{side}_{field}"]
                    if vol and row.get(f"{side}_oi") is None and vol.get(f"{side}_oi") is not None:
                        row[f"{side}_oi"] = vol[f"{side}_oi"]
                    elif (
                        vol
                        and row.get(f"{side}_oi") is not None
                        and vol.get(f"{side}_oi") is not None
                        and not _same_value(row.get(f"{side}_oi"), vol.get(f"{side}_oi"))
                    ):
                        diagnostics["oi_conflicts"] += 1

        local_stats = {
            "duplicates_removed": 0,
            "duplicate_conflicts": 0,
            "conflict_fields": [],
        }
        local_stats["conflict_fields"] = []
        records = reconcile_records(valid_rows, local_stats)
        diagnostics["duplicates_removed"] += local_stats["duplicates_removed"]
        diagnostics["duplicate_conflicts"] += local_stats["duplicate_conflicts"]
        diagnostics.setdefault("conflict_fields", []).extend(local_stats["conflict_fields"])
        records = [
            _enrich_record(row, session_date, max_rel_spread)
            for row in records
        ]
        records.sort(
            key=lambda row: (
                row.get("strike") is None,
                row.get("strike") or 0.0,
                row.get("call_ticker") or "",
                row.get("put_ticker") or "",
            )
        )
        if not records:
            continue
        diagnostics["files_used"].append(os.path.basename(path))
        expiries.append({
            "label": label,
            "exp_date": exp_iso,
            "exp_type": exp_type,
            "days_to_expiry": (exp_date - session_date).days,
            "T": (exp_date - session_date).days / 365.0,
            "records": records,
            "source_path": path,
            "volume_path": vol_path if vol_path and os.path.exists(vol_path) else None,
            "layout": layout,
            "has_greeks": has_greeks,
            "warnings": expiry_warnings,
            "diagnostics": {
                "rows_read": len(raw_rows),
                "rows_valid": len(records),
                "duplicates_removed": local_stats["duplicates_removed"],
                "duplicate_conflicts": local_stats["duplicate_conflicts"],
                "volume_rows_matched": len(vol_map),
            },
        })

    diagnostics["missing_greeks"] = len(diagnostics["missing_greeks_expiries"])
    diagnostics["missing_greeks_count"] = len(diagnostics["missing_greeks_files"])
    expiries.sort(key=lambda item: (item["exp_date"], item["label"]))
    return {
        "session": session_date.isoformat(),
        "expiries": expiries,
        "diagnostics": diagnostics,
    }
