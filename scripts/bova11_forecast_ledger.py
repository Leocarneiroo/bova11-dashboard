#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calendário de pregões da B3 (2026-2027) e ledger imutável de previsões.

Contrato público:
  - next_session(date_iso: str) -> Optional[str]
  - update_ledger(path, forecast: dict, prices: dict[str, float], now=None) -> list[dict]

Somente stdlib. O ledger é um arquivo JSONL append-only: cada linha é um
snapshot imutável de um registro de previsão. Emissão e liquidação nunca
reescrevem linhas anteriores; a liquidação acrescenta um novo snapshot com os
mesmos campos de emissão e os campos realizados preenchidos.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

__all__ = ["next_session", "update_ledger"]

SAO_PAULO = ZoneInfo("America/Sao_Paulo")

_SUPPORTED_YEARS = (2026, 2027)
_REGULAR_OPEN = dt.time(10, 0)
_REGULAR_CLOSE = dt.time(18, 0)
# Em 2026 a B3 fechou às 17h entre 09/03 e 02/11; nos demais dias, às 18h.
# Em 2027 adota-se corte conservador às 18h (a carta 057/2026-VNC não fixa
# horários de fechamento; usar 18h evita considerar o fechamento antes da hora).
_CLOSE_17_START = dt.date(2026, 3, 9)
_CLOSE_17_END = dt.date(2026, 11, 2)
_SPECIAL_OPEN = {
    dt.date(2026, 2, 18): dt.time(13, 0),
    dt.date(2027, 2, 10): dt.time(13, 0),
}

# Fins de semana e dias úteis sem sessão. 2026: divulgação da B3 de 09/01/2026.
# 2027: ofício B3 057/2026-VNC, pp. 3-4.
_NON_SESSION_DAYS = {
    # 2026
    dt.date(2026, 1, 1),
    dt.date(2026, 2, 16),
    dt.date(2026, 2, 17),
    dt.date(2026, 4, 3),
    dt.date(2026, 4, 21),
    dt.date(2026, 5, 1),
    dt.date(2026, 6, 4),
    dt.date(2026, 9, 7),
    dt.date(2026, 10, 12),
    dt.date(2026, 11, 2),
    dt.date(2026, 11, 20),
    dt.date(2026, 12, 24),
    dt.date(2026, 12, 25),
    dt.date(2026, 12, 31),
    # 2027
    dt.date(2027, 1, 1),
    dt.date(2027, 2, 8),
    dt.date(2027, 2, 9),
    dt.date(2027, 3, 26),
    dt.date(2027, 4, 21),
    dt.date(2027, 5, 27),
    dt.date(2027, 9, 7),
    dt.date(2027, 10, 12),
    dt.date(2027, 11, 2),
    dt.date(2027, 11, 15),
    dt.date(2027, 12, 24),
    dt.date(2027, 12, 31),
}

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_SIGNALS = ("alta", "queda", "abstenção")

_REQUIRED_FORECAST_KEYS = (
    "date",
    "target_date",
    "spot",
    "model",
    "version",
    "signal",
    "lower",
    "upper",
    "reason",
    "source_hash",
)

_LIFECYCLE_KEYS = (
    "issued_at",
    "origin",
    "actual_close",
    "actual_return",
    "hit",
    "in_range",
)


def _parse_iso_date(value: Any, field: str) -> dt.date:
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        raise ValueError(f"{field} deve ser uma data ISO YYYY-MM-DD: {value!r}")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} inválida: {value!r}") from exc


def _is_session(day: dt.date) -> bool:
    return (
        day.year in _SUPPORTED_YEARS
        and day.weekday() < 5
        and day not in _NON_SESSION_DAYS
    )


def _session_open(day: dt.date) -> dt.time:
    return _SPECIAL_OPEN.get(day, _REGULAR_OPEN)


def _session_close(day: dt.date) -> dt.time:
    if day.year == 2026 and _CLOSE_17_START <= day <= _CLOSE_17_END:
        return dt.time(17, 0)
    return _REGULAR_CLOSE


def next_session(date_iso: str) -> Optional[str]:
    """Retorna o próximo pregão da B3 estritamente após ``date_iso``.

    Cobre somente o calendário verificado de 2026 e 2027. Datas fora desses
    anos ou cujo próximo pregão cairia em 2028 ou depois retornam ``None``,
    sem extrapolar o calendário.
    """
    day = _parse_iso_date(date_iso, "date_iso")
    if day.year not in _SUPPORTED_YEARS:
        return None
    cursor = day + dt.timedelta(days=1)
    end = dt.date(max(_SUPPORTED_YEARS), 12, 31)
    while cursor <= end:
        if _is_session(cursor):
            return cursor.isoformat()
        cursor += dt.timedelta(days=1)
    return None


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} deve ser numérico: {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} deve ser finito: {value!r}")
    return number


def _positive_number(value: Any, field: str) -> float:
    number = _finite_number(value, field)
    if number <= 0:
        raise ValueError(f"{field} deve ser positivo: {value!r}")
    return number


def _forced_replay(forecast: Dict[str, Any]) -> bool:
    """Detecta origem forçada 'replay' sem permitir forçar 'live'."""
    if forecast.get("origin") == "replay" or forecast.get("replay") is True:
        return True
    extras = forecast.get("extras")
    if not isinstance(extras, dict):
        return False
    return (
        extras.get("origin") == "replay"
        or extras.get("forced_origin") == "replay"
        or extras.get("replay") is True
        or extras.get("force_replay") is True
    )


def _validate_forecast(
    forecast: Any,
) -> Tuple[Dict[str, Any], dt.date, dt.date]:
    if not isinstance(forecast, dict):
        raise ValueError("forecast deve ser um dicionário")

    missing = [key for key in _REQUIRED_FORECAST_KEYS if key not in forecast]
    if missing:
        raise ValueError("forecast sem chaves obrigatórias: " + ", ".join(missing))

    date_d = _parse_iso_date(forecast["date"], "date")
    target_d = _parse_iso_date(forecast["target_date"], "target_date")

    if not _is_session(date_d):
        raise ValueError(f"date não é pregão verificado da B3 em 2026 ou 2027: {forecast['date']!r}")

    expected_target = next_session(forecast["date"])
    if expected_target is None:
        raise ValueError(
            f"não há próximo pregão verificável no calendário para {forecast['date']!r}"
        )
    if forecast["target_date"] != expected_target:
        raise ValueError(
            "target_date deve ser o próximo pregão da B3 após date "
            f"({expected_target}), recebido {forecast['target_date']!r}"
        )

    _positive_number(forecast["spot"], "spot")

    for key in ("model", "version"):
        value = forecast[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} deve ser texto não vazio")

    signal = forecast["signal"]
    if signal not in _SIGNALS:
        raise ValueError(f"signal inválido: {signal!r}")

    p_up = forecast.get("p_up")
    if p_up is not None:
        p_up_value = _finite_number(p_up, "p_up")
        if not 0.0 <= p_up_value <= 1.0:
            raise ValueError("p_up deve estar entre 0 e 1")

    lower = forecast["lower"]
    upper = forecast["upper"]
    if (lower is None) != (upper is None):
        raise ValueError("lower e upper devem ser ambos numéricos ou ambos None")
    if lower is not None:
        lower_value = _finite_number(lower, "lower")
        upper_value = _finite_number(upper, "upper")
        if lower_value > upper_value:
            raise ValueError("lower deve ser menor ou igual a upper")

    reason = forecast["reason"]
    if reason is not None and not isinstance(reason, str):
        raise ValueError("reason deve ser texto ou None")

    source_hash = forecast["source_hash"]
    if not isinstance(source_hash, str) or not source_hash.strip():
        raise ValueError("source_hash deve ser texto não vazio")

    extras = forecast.get("extras")
    if extras is None:
        extras = {}
    if not isinstance(extras, dict):
        raise ValueError("extras deve ser um dicionário")

    # Cópia preservando as chaves originais, exceto campos de ciclo de vida,
    # que são sempre derivados/controlados pelo ledger.
    base = copy.deepcopy(forecast)
    for key in _LIFECYCLE_KEYS:
        base.pop(key, None)
    base["p_up"] = p_up
    base["extras"] = copy.deepcopy(extras)
    return base, date_d, target_d


def _validate_prices(prices: Any) -> Dict[str, float]:
    if not isinstance(prices, dict):
        raise ValueError("prices deve ser um dicionário data ISO -> preço")
    validated: Dict[str, float] = {}
    for key, value in prices.items():
        if not isinstance(key, str):
            raise ValueError(f"chave de preço deve ser data ISO: {key!r}")
        _parse_iso_date(key, "chave de prices")
        validated[key] = _positive_number(value, f"prices[{key!r}]")
    return validated


def _coerce_now(now: Any) -> dt.datetime:
    if now is None:
        return dt.datetime.now(SAO_PAULO)
    if isinstance(now, dt.datetime):
        value = now
    elif isinstance(now, str):
        text = now.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            value = dt.datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"now inválido: {now!r}") from exc
    else:
        raise ValueError("now deve ser datetime, string ISO ou None")
    if value.tzinfo is None:
        return value.replace(tzinfo=SAO_PAULO)
    return value.astimezone(SAO_PAULO)


def _classify_origin(
    now_dt: dt.datetime, date_d: dt.date, target_d: dt.date, forced_replay: bool
) -> str:
    if forced_replay:
        return "replay"
    close_d = dt.datetime.combine(date_d, _session_close(date_d), tzinfo=SAO_PAULO)
    open_target = dt.datetime.combine(target_d, _session_open(target_d), tzinfo=SAO_PAULO)
    if now_dt < close_d:
        return "pre_close"
    if now_dt < open_target:
        return "live"
    return "late"


def _settlement_fields(
    record: Dict[str, Any],
    prices: Dict[str, float],
    now_dt: dt.datetime,
) -> Dict[str, Any]:
    """Realização apenas se o fechamento alvo já ocorreu e há preço exato."""
    result: Dict[str, Any] = {
        "actual_close": None,
        "actual_return": None,
        "hit": None,
        "in_range": None,
    }
    target_key = record["target_date"]
    target_d = _parse_iso_date(target_key, "target_date")
    target_close = dt.datetime.combine(target_d, _session_close(target_d), tzinfo=SAO_PAULO)
    if now_dt < target_close or target_key not in prices:
        return result

    actual_close = prices[target_key]
    spot = float(record["spot"])
    actual_return = 0.0 if actual_close == spot else actual_close / spot - 1.0

    signal = record["signal"]
    if signal == "abstenção" or actual_return == 0.0:
        hit = None
    elif signal == "alta":
        hit = actual_return > 0.0
    else:
        hit = actual_return < 0.0

    lower = record["lower"]
    upper = record["upper"]
    in_range = (
        float(lower) <= actual_close <= float(upper)
        if lower is not None and upper is not None
        else None
    )

    result.update(
        {
            "actual_close": actual_close,
            "actual_return": actual_return,
            "hit": hit,
            "in_range": in_range,
        }
    )
    return result


def _mode_for_origin(origin: str) -> str:
    if origin == "replay":
        return "replay"
    if origin == "pre_close":
        return "pre_close"
    return "auto"


def _identity(record: Dict[str, Any]) -> Tuple[str, str, str, str, str]:
    try:
        return (
            str(record["date"]),
            str(record["target_date"]),
            str(record["model"]),
            str(record["version"]),
            _mode_for_origin(str(record["origin"])),
        )
    except KeyError as exc:
        raise ValueError(f"registro do ledger sem chave obrigatória: {exc}") from exc


def _read_ledger(
    path: Path,
) -> Tuple[List[Tuple[str, str, str, str, str]], Dict[Tuple[str, str, str, str, str], Dict[str, Any]]]:
    order: List[Tuple[str, str, str, str, str]] = []
    latest: Dict[Tuple[str, str, str, str, str], Dict[str, Any]] = {}
    if not path.exists():
        return order, latest

    with path.open("r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"ledger inválido na linha {lineno}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"ledger inválido na linha {lineno}: esperado objeto")
            key = _identity(record)
            if key not in latest:
                order.append(key)
            latest[key] = record
    return order, latest


def _append_record(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _base_without_lifecycle(record: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: copy.deepcopy(value)
        for key, value in record.items()
        if key not in _LIFECYCLE_KEYS
    }


def update_ledger(
    path: Any,
    forecast: Dict[str, Any],
    prices: Dict[str, float],
    now: Any = None,
) -> List[Dict[str, Any]]:
    """Registra a emissão idempotente, liquida pendências e retorna o ledger.

    Um novo registro (ou uma chamada idempotente) liquida todos os registros
    pendentes cujo fechamento-alvo já ocorreu e cujo preço exato está em
    ``prices``. Retorna o último snapshot de cada identidade, na ordem da
    primeira emissão. O arquivo é JSONL append-only e nunca é reescrito.
    """
    if not isinstance(path, (str, os.PathLike)):
        raise ValueError("path deve ser um caminho de arquivo")

    # Toda validação ocorre antes de qualquer leitura/escrita no arquivo.
    base, date_d, target_d = _validate_forecast(forecast)
    prices_validated = _validate_prices(prices)
    now_dt = _coerce_now(now)
    forced_replay = _forced_replay(forecast)
    origin = _classify_origin(now_dt, date_d, target_d, forced_replay)
    identity = (
        base["date"],
        base["target_date"],
        base["model"],
        base["version"],
        _mode_for_origin(origin),
    )

    ledger_path = Path(path)
    order, latest = _read_ledger(ledger_path)
    existing = latest.get(identity)

    if existing is not None:
        if _base_without_lifecycle(existing) != base:
            raise ValueError(
                "previsão já registrada com a mesma identidade (date, target_date, "
                "model, version, origem) e conteúdo diferente; registro imutável"
            )
        # Emissão original preservada: issued_at e origin nunca são recalculados.
    else:
        record = copy.deepcopy(base)
        record["issued_at"] = now_dt.isoformat()
        record["origin"] = origin
        record.update(_settlement_fields(base, prices_validated, now_dt))
        _append_record(ledger_path, record)
        order.append(identity)
        latest[identity] = record

    # Liquidação em cascata: todos os pendentes elegíveis, não só a identidade
    # corrente, inclusive quando a chamada é idempotente.
    for key in order:
        record = latest[key]
        if record.get("actual_close") is not None:
            continue
        settlement = _settlement_fields(record, prices_validated, now_dt)
        if settlement["actual_close"] is None:
            continue
        candidate = copy.deepcopy(record)
        candidate.update(settlement)
        if candidate != record:
            _append_record(ledger_path, candidate)
            latest[key] = candidate

    return [copy.deepcopy(latest[key]) for key in order]
