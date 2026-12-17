"""Conecta a coleta diária ao estudo cronológico, ao registro e às duas páginas."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from statistics import stdev

from bova11_feature_build import build_session
from bova11_forecast_ledger import next_session, update_ledger
from bova11_forecast_models import walk_forward
from bova11_forecast_views import render_views
from bova11_shared import expiry_label_to_iso_nearest, tag_to_iso_nearest


_FILENAME = re.compile(r"venc (.+) fechamento \((\d{1,2}(?:pre|pos)?[a-z]{3})( Volume)?\)\.csv$", re.I)
_REQUIRED = ("oi_total", "pcr_oi", "gex", "dex", "vex", "tex")


def load_closes(path, ref_date):
    """Uma única fonte por série. Nunca completar lacunas com um spot de outra origem."""
    prices = {}
    if not path.is_file():
        return prices
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            day = date.fromisoformat(row["date"]).isoformat()
            if day > ref_date:
                continue
            value = float(row["close"])
            if not math.isfinite(value) or value <= 0 or day in prices:
                raise ValueError(f"Preço inválido ou duplicado em {day}")
            prices[day] = round(value, 2)
    return prices


def price_windows(prices):
    """Só usa retornos de pregões consecutivos, inclusive dentro da janela móvel."""
    window = []
    previous = None
    for day in sorted(prices):
        if previous and next_session(previous) == day:
            window.append(prices[day] / prices[previous] - 1)
            window = window[-5:]
        else:
            window = []
        if len(window) == 5:
            yield day, window[-1], stdev(window)
        previous = day


def snapshots(folder, ref_date, ref_tag):
    """Escolhe uma única coleta por data, sem combinar arquivos pré e pós."""
    sessions = defaultdict(lambda: defaultdict(list))
    for path in sorted(folder.glob("*.csv")):
        match = _FILENAME.fullmatch(path.name)
        if not match:
            continue
        label, tag, volume = match.groups()
        day = tag_to_iso_nearest(tag, datetime.fromtimestamp(path.stat().st_mtime))
        if not day or day > ref_date:
            continue
        expiry = expiry_label_to_iso_nearest(label, day)
        if expiry and expiry > day:
            sessions[day][tag].append((path, expiry, bool(volume)))
    for day, options in sorted(sessions.items()):
        tag = ref_tag if day == ref_date else max(
            options, key=lambda t: (2 if "pos" in t else 0 if "pre" in t else 1, t)
        )
        yield day, options.get(tag, [])


def usable(row):
    return (row and all(row.get(k) is not None and math.isfinite(row[k]) for k in _REQUIRED)
            and row["oi_total"] > 0 and row.get("n_exp", 0) >= 5)


def prepare_rows(folder, ref_date, ref_tag, spot, prices):
    windows = {d: (r, vol) for d, r, vol in price_windows(prices)}
    rows, current = [], {}
    digest = hashlib.sha256()
    relevant = {day: value for day, value in prices.items() if next_session(day)}
    digest.update(json.dumps(relevant, sort_keys=True).encode())
    expected = set()
    for day, files in snapshots(folder, ref_date, ref_tag):
        closes = [path.name for path, _, volume in files if not volume]
        observed = {exp for _, exp, volume in files if not volume}
        active = {exp for exp in expected if exp > day} | {exp for _, exp, _ in files}
        expected = active
        if day != ref_date and (day not in windows or len(observed) < 5):
            continue
        s = spot if day == ref_date else prices[day]
        for path, _, _ in files:
            digest.update(path.name.encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        extra = folder / f"bova11_options_{day}.xlsx"
        if extra.is_file():
            digest.update(hashlib.sha256(extra.read_bytes()).digest())
        if not closes or observed != active or not next_session(day):
            continue
        row = build_session(date.fromisoformat(day), closes, s, data_dir=str(folder))
        if not usable(row) or row["n_exp"] != len(observed):
            continue
        target = next_session(day)
        if day == ref_date:
            current = row
        if day not in windows or not target or (day < ref_date and target not in prices):
            continue
        ret, rv = windows[day]
        rows.append({**row, "date": day, "spot": s, "target_date": target,
                     "ret_1d": ret, "rv_5d": rv,
                     "next_ret": prices[target] / s - 1 if target in prices else None})
    digest.update(f"{ref_date}:{spot}".encode())
    return rows, current, digest.hexdigest()


def scoreboard_rows(results, ledger, ref_date):
    """Uma linha por previsão. A emissão preservada tem prioridade sobre a simulação."""
    def key(row):
        return row["date"], row["target_date"], row["model"], row["version"]

    records = []
    issued = set()
    for row in ledger:
        if row["date"] > ref_date:
            continue
        if row["target_date"] > ref_date:
            row = dict(row, actual_close=None, actual_return=None, hit=None, in_range=None)
        records.append(row)
        issued.add(key(row))
    records.extend(row for row in results if row["target_date"] <= ref_date
                   and row["lower"] is not None and row["upper"] is not None
                   and key(row) not in issued)
    return records


def generate_daily(data_dir, history_dir, output_dir, ref_date, ref_tag, spot, prev_spot,
                   prices_path, *, now=None):
    prices = load_closes(Path(prices_path), ref_date)
    warnings = []
    target = next_session(ref_date)
    if target is None:
        warnings.append("Sem calendário de negociação confirmado para o próximo pregão.")
    if ref_date not in prices:
        warnings.append("Fechamento de referência indisponível na série do ETF.")
    elif round(spot, 2) != prices[ref_date]:
        warnings.append("Divergência entre o spot manual e o fechamento do ETF.")
    rows, current, fingerprint = prepare_rows(Path(data_dir), ref_date, ref_tag, spot, prices)
    if not current:
        warnings.append("Coleta incompleta ou insuficiente para comparar exposições.")
    if warnings:
        rows = [r for r in rows if r["date"] < ref_date]
    results = walk_forward(rows) if rows else []
    today = [r for r in results if r["date"] == ref_date
             and r["lower"] is not None and r["upper"] is not None]
    reference = next((r for r in today if r["model"] == "Referência"), None)
    if not reference and not warnings:
        warnings.append("Histórico insuficiente para calcular a faixa de fechamento.")
    forecast = {
        "date": ref_date, "target_date": target, "spot": spot, "prev_spot": prev_spot,
        "model": "Faixa histórica", "version": "1", "signal": "abstenção", "p_up": None,
        "lower": reference.get("lower") if reference else None,
        "upper": reference.get("upper") if reference else None,
        "reason": "Sem vantagem direcional validada. A faixa estima apenas o fechamento.",
        "warnings": warnings, "source_hash": fingerprint, "origin": "replay",
        **{k: current.get(k) for k in ("oi_total", "pcr_oi", "gex", "dex", "iv_coverage")},
    }
    settled = []
    if target:
        ledger = Path(history_dir) / "bova11_forecasts.jsonl"
        for item in [*today, forecast]:
            issuance = {**item, "source_hash": fingerprint, "extras": {
                "source": "Yahoo Finance · BOVA11.SA", "features": {
                    key: current.get(key) for key in (*_REQUIRED, "n_exp")
                },
            }}
            if not warnings:
                issuance.pop("origin", None)
            settled = update_ledger(ledger, issuance, prices, now=now)
        # Uma coleta preliminar pode ter o mesmo hash da emissão após o fechamento.
        candidates = (r for r in settled if r["date"] == ref_date
                      and r["model"] == forecast["model"] and r["version"] == forecast["version"]
                      and r.get("source_hash") == fingerprint
                      and (r["origin"] == "replay") == bool(warnings))
        original = max(candidates, key=lambda r: r["origin"] in ("live", "late"), default=None)
        if original:
            forecast.update(origin=original["origin"], issued_at=original["issued_at"])
    if output_dir is not None:
        render_views(output_dir, forecast, scoreboard_rows(results, settled, ref_date))
    return forecast
