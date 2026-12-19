#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 Skew History — Evolução da Volatilidade Implícita
=========================================================
Análise histórica do skew de volatilidade ao longo do tempo.

Funcionalidades:
- IV pareada (call e put no mesmo strike) com controle de liquidez
- Persistência versionada por data ISO, faixa de strikes e método
- Migração por cópia do histórico legado (sem sobrescrever a origem)
- Filtro interativo de datas no HTML (atalhos de 5, 20 e 60 pregões)
- Gráficos separados para CALL e PUT, com resumo textual de fallback

Uso:
  python3 bova11_skew_history.py [--ref-date YYYY-MM-DD] [--data-dir DIR]
                                 [--output ARQUIVO.html]
"""

from __future__ import annotations

import os
import re
import json
import math
from datetime import date, datetime, timedelta
from html import escape as html_escape
from typing import Optional

from bova11_expiry_family import matches_expiry_label
from bova11_shared import (
    build_manual_spot_map,
    expiry_label_to_iso_nearest,
    parse_b3_close_csv,
    tag_to_iso_nearest,
)
import bova11_volatility_term as volatility_term

# ═══════════════════════════════════════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════════════════════════════════════

_BASEDIR     = os.path.dirname(os.path.abspath(__file__))
CSV_DIR      = os.path.join(_BASEDIR, '..', 'data')
OUTPUT_DIR   = os.path.join(_BASEDIR, '..', 'output')
DEFAULT_HISTORY_FILE = os.path.join(_BASEDIR, '..', 'history', 'bova11_skew_history.json')
DEFAULT_SPOT_HISTORY_FILE = os.path.join(_BASEDIR, '..', 'history', 'bova11_spot_history.json')
HISTORY_FILE = DEFAULT_HISTORY_FILE
SPOT_HISTORY_FILE = DEFAULT_SPOT_HISTORY_FILE
HISTORY_V2_FILE: Optional[str] = None  # derivado de HISTORY_FILE quando None

# Filtros de strike
STRIKE_MIN_DEFAULT = 140
STRIKE_MAX_DEFAULT = 180

# Versão do armazenamento e método de cálculo da IV pareada
SCHEMA_VERSION = 2
METHOD = "paired_iv_quality_v1"
LEGACY_METHOD = "legacy_unpaired_v0"
LEGACY_RANGE_KEY = "unspecified"

# Limites de qualidade para considerar uma cotação utilizável
MAX_RELATIVE_SPREAD = 1.00   # (ask - bid) / midpoint <= 100%
MAX_QUOTE_AGE_DAYS = 0       # IV de pregão anterior não entra no par do dia

# ═══════════════════════════════════════════════════════════════════════════════
# PARSERS
# ═══════════════════════════════════════════════════════════════════════════════

def parse_num(s):
    """Converte string numérica brasileira para float."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        value = float(s)
        return value if math.isfinite(value) else None
    s = str(s).strip().replace('\r', '').replace('%', '')
    if s in ('-', '', '--', 'nan', 'NA'):
        return None
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        parts = s.split(',')
        if len(parts) == 2 and len(parts[1]) <= 2:
            s = s.replace(',', '.')
        else:
            s = s.replace(',', '')
    try:
        value = float(s)
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def extract_date_from_filename(filename):
    """Extrai a data do nome do arquivo."""
    pattern1 = r'\((\d{1,2})(?:pos|pre)?([a-z]{3})\)'
    match = re.search(pattern1, filename, re.IGNORECASE)
    if match:
        dia = match.group(1).zfill(2)
        mes_str = match.group(2).lower()
        return dia, mes_str, f"{dia}/{mes_str}"

    pattern2 = r'__(\d{1,2})(?:pos|pre)?([a-z]{3})_'
    match = re.search(pattern2, filename, re.IGNORECASE)
    if match:
        dia = match.group(1).zfill(2)
        mes_str = match.group(2).lower()
        return dia, mes_str, f"{dia}/{mes_str}"

    return None, None, None


def extract_expiry_label(filename):
    """Extrai o rótulo do vencimento do nome do arquivo."""
    filename = os.path.basename(filename)
    match = re.match(r'venc_(.+?)_fechamento__', filename, re.IGNORECASE) \
        or re.match(r'venc\s+(.+?)\s+fechamento', filename, re.IGNORECASE)
    if not match:
        return ""
    return match.group(1).replace('_', ' ').strip()


def parse_date_to_datetime(dia, mes_str, ano=None):
    """Converte dia/mês para objeto datetime, sem ano fixo."""
    meses = {
        'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
        'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12
    }
    mes = meses.get(str(mes_str).lower(), 1)
    use_year = int(ano) if ano is not None else datetime.now().year
    return datetime(use_year, mes, int(dia))


def format_date_label(dia, mes_str):
    """Formata para exibição amigável."""
    meses = {
        'jan': 'Jan', 'fev': 'Fev', 'mar': 'Mar', 'abr': 'Abr',
        'mai': 'Mai', 'jun': 'Jun', 'jul': 'Jul', 'ago': 'Ago',
        'set': 'Set', 'out': 'Out', 'nov': 'Nov', 'dez': 'Dez'
    }
    mes = meses.get(str(mes_str).lower(), str(mes_str).capitalize())
    return f"{int(dia)}/{mes}"


def is_primary_fechamento_file(filename):
    lower = filename.lower()
    return (
        lower.endswith('.csv')
        and 'fechamento' in lower
        and 'volume' not in lower
        and ' copy' not in lower
    )


# ═══════════════════════════════════════════════════════════════════════════════
# LEITURA DE CSV
# ═══════════════════════════════════════════════════════════════════════════════

def _quote_trade_date(row, side):
    quote = row.get(f"{side}_xlsx_quote")
    if quote is None:
        return None
    value = getattr(quote, 'trade_date', None)
    if value is None and isinstance(quote, dict):
        value = quote.get('trade_date')
    return value


def _quote_age_days(row, side, session_date):
    trade_date = _quote_trade_date(row, side)
    if not trade_date or not session_date:
        return 0
    try:
        return max(0, (date.fromisoformat(session_date) - date.fromisoformat(trade_date)).days)
    except (TypeError, ValueError):
        return 0


def read_fechamento_iv(filepath, session_date=None):
    """Lê CSV de fechamento e extrai IV, quotes e metadados de qualidade.

    Mantém as chaves históricas ``strike``, ``call_iv`` e ``put_iv`` e acrescenta
    bid/ask, origem e idade do preço/IV para o controle de qualidade.
    """
    records = []
    filename = os.path.basename(filepath)
    label = extract_expiry_label(filename)

    rows = parse_b3_close_csv(
        filepath,
        merge_volume=False,
        ref_date=session_date,
    )

    # Fallback para layouts não reconhecidos pelo parser compartilhado.
    if not rows:
        try:
            with open(filepath, 'r', encoding='latin-1') as f:
                lines = f.readlines()
        except Exception as exc:
            print(f"  ⚠️ Erro ao ler {filepath}: {exc}")
            return records
        if not lines:
            return records
        header = [h.strip().upper() for h in lines[0].strip().replace('\r', '').split(';')]
        strike_idx = call_iv_idx = put_iv_idx = None
        for i, h in enumerate(header):
            if 'STRIKE' in h or 'EXER' in h:
                strike_idx = i
            elif 'VOL' in h and 'IMPL' in h:
                if call_iv_idx is None:
                    call_iv_idx = i
                else:
                    put_iv_idx = i
        if strike_idx is None:
            return records
        for line in lines[1:]:
            line = line.strip().replace('\r', '')
            if not line:
                continue
            parts = line.split(';')
            if len(parts) <= strike_idx:
                continue
            if not matches_expiry_label(
                parts[0].strip(), parts[-1].strip() if parts else "", label
            ):
                continue
            strike = parse_num(parts[strike_idx])
            if strike is None or strike <= 0:
                continue
            records.append({
                'strike': strike,
                'call_iv': parse_num(parts[call_iv_idx]) if call_iv_idx is not None and call_iv_idx < len(parts) else None,
                'put_iv': parse_num(parts[put_iv_idx]) if put_iv_idx is not None and put_iv_idx < len(parts) else None,
                'call_ticker': parts[0].strip(),
                'put_ticker': parts[-1].strip(),
                'call_bid': None, 'call_ask': None,
                'put_bid': None, 'put_ask': None,
                'call_iv_source': None, 'put_iv_source': None,
                'call_iv_age_days': 0, 'put_iv_age_days': 0,
                'call_price_age_days': 0, 'put_price_age_days': 0,
            })
        return records

    for row in rows:
        strike = row.get('strike')
        if strike is None or strike <= 0:
            continue
        call_ticker = (row.get('call_ticker') or '').strip()
        put_ticker = (row.get('put_ticker') or '').strip()
        if not matches_expiry_label(call_ticker, put_ticker, label):
            continue

        call_iv = row.get('call_iv')
        put_iv = row.get('put_iv')
        call_source = row.get('call_iv_source') if call_iv is not None else None
        put_source = row.get('put_iv_source') if put_iv is not None else None
        call_iv_age = _quote_age_days(row, 'call', session_date) if call_source == 'XLSX' else 0
        put_iv_age = _quote_age_days(row, 'put', session_date) if put_source == 'XLSX' else 0

        records.append({
            'strike': float(strike),
            'call_iv': call_iv,
            'put_iv': put_iv,
            'call_ticker': call_ticker,
            'put_ticker': put_ticker,
            'call_bid': row.get('call_bid'),
            'call_ask': row.get('call_ask'),
            'put_bid': row.get('put_bid'),
            'put_ask': row.get('put_ask'),
            'call_iv_source': call_source or ('CSV' if call_iv is not None else None),
            'put_iv_source': put_source or ('CSV' if put_iv is not None else None),
            'call_iv_age_days': call_iv_age,
            'put_iv_age_days': put_iv_age,
            'call_price_age_days': _quote_age_days(row, 'call', session_date),
            'put_price_age_days': _quote_age_days(row, 'put', session_date),
        })

    return records


# ═══════════════════════════════════════════════════════════════════════════════
# CÁLCULO DE IV PAREADA E QUALIDADE
# ═══════════════════════════════════════════════════════════════════════════════

def _is_positive_number(value):
    return (
        isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _is_finite_number(value):
    return (
        isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _side_quality(record, side, max_relative_spread, max_quote_age_days):
    """Retorna (ok, motivo, spread_relativo) para um lado da opção."""
    iv = record.get(f"{side}_iv")
    if iv is None:
        return False, "iv_missing", None
    if not _is_positive_number(iv):
        return False, "iv_invalid", None

    bid = record.get(f"{side}_bid")
    ask = record.get(f"{side}_ask")
    if bid is None or ask is None:
        return False, "quote_missing", None
    if not _is_finite_number(bid) or not _is_finite_number(ask):
        return False, "quote_invalid", None
    bid, ask = float(bid), float(ask)
    if bid <= 0 or ask <= 0 or ask < bid:
        return False, "quote_invalid", None

    midpoint = (bid + ask) / 2.0
    if midpoint <= 0:
        return False, "quote_invalid", None
    relative_spread = (ask - bid) / midpoint
    if relative_spread > max_relative_spread + 1e-12:
        return False, "wide_spread", relative_spread

    age = record.get(f"{side}_iv_age_days")
    if age is None:
        age = 0
    try:
        age = float(age)
    except (TypeError, ValueError):
        return False, "age_invalid", relative_spread
    if age > max_quote_age_days:
        return False, "stale_quote", relative_spread

    return True, None, relative_spread


def calc_iv_stats(
    records,
    strike_min,
    strike_max,
    *,
    max_relative_spread: float = MAX_RELATIVE_SPREAD,
    max_quote_age_days: int = MAX_QUOTE_AGE_DAYS,
):
    """Calcula estatísticas de IV pareada filtrando por faixa e liquidez.

    Só entram nas médias e no skew os strikes em que call e put passam pelo
    controle de qualidade no mesmo strike. Sem nenhum par confiável, as médias
    e o skew ficam indisponíveis (``None``), preservando cobertura e motivos.
    """
    filtered = [r for r in records if strike_min <= r['strike'] <= strike_max]
    if not filtered:
        return None

    paired = []
    rejected = {}
    call_valid = put_valid = 0

    for row in filtered:
        c_ok, c_reason, _ = _side_quality(
            row, 'call', max_relative_spread, max_quote_age_days
        )
        p_ok, p_reason, _ = _side_quality(
            row, 'put', max_relative_spread, max_quote_age_days
        )
        if c_ok:
            call_valid += 1
        if p_ok:
            put_valid += 1
        if c_ok and p_ok:
            paired.append(row)
        else:
            for side, ok, reason in (('call', c_ok, c_reason), ('put', p_ok, p_reason)):
                if not ok:
                    key = f"{side}_{reason}"
                    rejected[key] = rejected.get(key, 0) + 1

    call_ivs = [float(r['call_iv']) for r in paired]
    put_ivs = [float(r['put_iv']) for r in paired]

    stats = {
        'count': len(filtered),
        'paired_count': len(paired),
        'coverage': round(len(paired) / len(filtered), 4) if filtered else 0.0,
        'coverage_pct': round(100.0 * len(paired) / len(filtered), 2) if filtered else 0.0,
        'call_valid_count': call_valid,
        'put_valid_count': put_valid,
        'call_iv_mean': round(sum(call_ivs) / len(call_ivs), 2) if call_ivs else None,
        'put_iv_mean': round(sum(put_ivs) / len(put_ivs), 2) if put_ivs else None,
        'call_iv_min': round(min(call_ivs), 2) if call_ivs else None,
        'call_iv_max': round(max(call_ivs), 2) if call_ivs else None,
        'put_iv_min': round(min(put_ivs), 2) if put_ivs else None,
        'put_iv_max': round(max(put_ivs), 2) if put_ivs else None,
        'rejected': rejected,
        'quality': {
            'max_relative_spread': max_relative_spread,
            'max_quote_age_days': max_quote_age_days,
            'method': METHOD,
        },
    }

    if stats['put_iv_mean'] is not None and stats['call_iv_mean'] is not None:
        stats['skew'] = round(stats['put_iv_mean'] - stats['call_iv_mean'], 2)
        stats['available'] = True
    else:
        stats['skew'] = None
        stats['available'] = False

    return stats


# ═══════════════════════════════════════════════════════════════════════════════
# HISTÓRICO (JSON) — LEGADO E VERSIONADO
# ═══════════════════════════════════════════════════════════════════════════════

def _resolve_global_path(path, base_dir):
    if path is None:
        return None
    path = os.fspath(path)
    if os.path.isabs(path):
        return path
    return os.path.join(base_dir, path)


def _legacy_path(path=None):
    if path is not None:
        return _resolve_global_path(path, OUTPUT_DIR)
    return _resolve_global_path(HISTORY_FILE, OUTPUT_DIR)


def _versioned_path(legacy_path=None, path=None):
    if path is not None:
        return _resolve_global_path(path, OUTPUT_DIR)
    if HISTORY_V2_FILE:
        default_v2 = os.path.join(_BASEDIR, '..', 'history', 'bova11_skew_history_v2.json')
        if os.path.abspath(os.path.expanduser(HISTORY_V2_FILE)) != os.path.abspath(default_v2):
            return _resolve_global_path(HISTORY_V2_FILE, OUTPUT_DIR)
    legacy = legacy_path or _legacy_path()
    if os.path.abspath(legacy) != os.path.abspath(DEFAULT_HISTORY_FILE):
        base, ext = os.path.splitext(legacy)
        return base + '_v2' + (ext or '.json')
    return os.path.join(_BASEDIR, '..', 'history', 'bova11_skew_history_v2.json')


def load_history(path=None):
    """Carrega dados históricos do arquivo JSON legado (somente leitura lógica)."""
    filepath = _legacy_path(path)
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                payload = json.load(f)
                return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}
    return {}


def save_history(history, path=None):
    """Salva dados históricos no arquivo JSON legado."""
    filepath = _legacy_path(path)
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def _empty_versioned_store():
    return {
        'schema_version': SCHEMA_VERSION,
        'method': METHOD,
        'series': {},
    }


def load_versioned_history(path=None, legacy_path=None):
    filepath = _versioned_path(legacy_path, path)
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            if isinstance(payload, dict) and isinstance(payload.get('series'), dict):
                return payload
        except Exception:
            pass
    return _empty_versioned_store()


def save_versioned_history(store, path=None, legacy_path=None):
    filepath = _versioned_path(legacy_path, path)
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(store, f, ensure_ascii=False, indent=2)


def update_history(history, date_str, vencimento, stats):
    """Atualiza o histórico legado com novos dados (compatibilidade)."""
    if date_str not in history:
        history[date_str] = {}

    history[date_str][vencimento] = {
        'call_iv_mean': stats.get('call_iv_mean'),
        'put_iv_mean': stats.get('put_iv_mean'),
        'skew': stats.get('skew'),
        'count': stats.get('count'),
        'timestamp': datetime.now().isoformat()
    }


def _stats_snapshot(stats):
    keys = (
        'call_iv_mean', 'put_iv_mean', 'skew', 'count', 'paired_count',
        'coverage', 'coverage_pct', 'call_valid_count', 'put_valid_count',
        'call_iv_min', 'call_iv_max', 'put_iv_min', 'put_iv_max',
        'available', 'rejected', 'quality', 'migrated_from',
    )
    return {key: stats.get(key) for key in keys if key in stats or key != 'migrated_from'}


def update_versioned_history(
    store,
    iso_date,
    range_key,
    method,
    expiry_label,
    stats,
    *,
    strike_range=None,
    collected_at=None,
):
    """Grava estatística em série keyed por método, faixa e data ISO."""
    if not isinstance(store.get('series'), dict):
        store['series'] = {}
    store['schema_version'] = SCHEMA_VERSION
    store.setdefault('method', METHOD)

    by_method = store['series'].setdefault(method, {})
    series = by_method.setdefault(range_key, {
        'method': method,
        'range_key': range_key,
        'range': list(strike_range) if strike_range is not None else None,
        'sessions': {},
    })
    if strike_range is not None:
        series['range'] = list(strike_range)
    sessions = series.setdefault('sessions', {})

    now = collected_at or datetime.now().isoformat(timespec='seconds')
    session = sessions.setdefault(iso_date, {
        'date': iso_date,
        'method': method,
        'range_key': range_key,
        'range': list(strike_range) if strike_range is not None else None,
        'collected_at': now,
        'expiries': {},
    })
    if strike_range is not None:
        session['range'] = list(strike_range)

    snapshot = _stats_snapshot(stats)
    previous = session['expiries'].get(expiry_label)
    comparable_previous = None
    if isinstance(previous, dict):
        comparable_previous = {
            key: previous.get(key) for key in snapshot
        }
    if previous is None:
        record = dict(snapshot)
        record['timestamp'] = now
        session['collected_at'] = now
    elif comparable_previous == snapshot:
        record = dict(previous)
    else:
        record = dict(snapshot)
        record['timestamp'] = now
        session['collected_at'] = now
    session['expiries'][expiry_label] = record
    return session


def _iso_tag_not_after(tag, anchor_date):
    """Resolve dia/mês para a data mais recente que não ultrapassa a âncora."""
    match = re.fullmatch(r'(\d{1,2})([a-z]{3})', str(tag).strip().lower())
    if not match:
        return None
    day, month_str = int(match.group(1)), match.group(2)
    month = {
        'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
        'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12,
    }.get(month_str)
    if not month:
        return None
    candidates = []
    for year in range(anchor_date.year - 2, anchor_date.year + 2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate <= anchor_date:
            candidates.append(candidate)
    return max(candidates).isoformat() if candidates else None


def _resolve_session_iso(dia, mes, path, reference_date=None):
    """Resolve a data da sessão sem ano fixo, respeitando a data de referência."""
    tag = f"{int(dia)}{str(mes).lower()}"
    try:
        mtime_date = datetime.fromtimestamp(os.path.getmtime(path)).date()
    except OSError:
        mtime_date = None
    if reference_date is None:
        anchor = mtime_date or datetime.now().date()
        return tag_to_iso_nearest(tag, anchor)

    match = re.fullmatch(r'(\d{1,2})([a-z]{3})', tag)
    month = {
        'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
        'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12,
    }.get(match.group(2)) if match else None
    if not month:
        return _iso_tag_not_after(tag, reference_date)
    day = int(match.group(1))
    try:
        same_year = date(reference_date.year, month, day)
    except ValueError:
        return _iso_tag_not_after(tag, reference_date)
    if same_year <= reference_date:
        return same_year.isoformat()

    try:
        previous_year = date(reference_date.year - 1, month, day)
    except ValueError:
        previous_year = None

    # Arquivo modificado no mesmo ano da referência, depois dela: é sessão
    # posterior (futura) e deve ser excluído pelo filtro de data.
    if mtime_date is not None and mtime_date.year == reference_date.year \
            and mtime_date > reference_date:
        return same_year.isoformat()
    if previous_year is not None and mtime_date is not None:
        if abs((previous_year - mtime_date).days) <= 45:
            return previous_year.isoformat()
    if mtime_date is not None and abs((same_year - mtime_date).days) <= 45:
        return same_year.isoformat()
    # Sem evidência de ano anterior, mantém a data posterior para ser filtrada.
    return same_year.isoformat()


def migrate_legacy_copy(legacy_data, store, reference_date=None):
    """Copia registros legados para a nova versão ISO, sem apagar a origem."""
    if not isinstance(legacy_data, dict):
        return 0
    anchor = reference_date or date.today()
    migrated = 0
    new_method_dates = set()
    for method_name, by_range in (store.get('series') or {}).items():
        if method_name == LEGACY_METHOD or not isinstance(by_range, dict):
            continue
        for series in by_range.values():
            if isinstance(series, dict):
                new_method_dates.update((series.get('sessions') or {}).keys())

    for legacy_key, expiries in legacy_data.items():
        if not isinstance(legacy_key, str) or not isinstance(expiries, dict):
            continue
        match = re.fullmatch(r'(\d{1,2})/([a-z]{3})', legacy_key.strip(), re.IGNORECASE)
        if not match:
            continue
        dia, mes = match.groups()
        iso_date = _iso_tag_not_after(f"{int(dia)}{mes.lower()}", anchor)
        if not iso_date or iso_date in new_method_dates:
            continue
        for expiry_label, stats in expiries.items():
            if not isinstance(stats, dict):
                continue
            # Não sobrescreve dados já coletados na versão nova.
            existing = (
                store.get('series', {})
                .get(LEGACY_METHOD, {})
                .get(LEGACY_RANGE_KEY, {})
                .get('sessions', {})
                .get(iso_date, {})
                .get('expiries', {})
                .get(expiry_label)
            )
            if existing is not None:
                continue
            copied = dict(stats)
            copied.setdefault('call_iv_mean', stats.get('call_iv_mean'))
            copied.setdefault('put_iv_mean', stats.get('put_iv_mean'))
            copied.setdefault('skew', stats.get('skew'))
            copied.setdefault('count', stats.get('count'))
            copied.setdefault('available', stats.get('skew') is not None)
            copied['migrated_from'] = legacy_key
            update_versioned_history(
                store,
                iso_date,
                LEGACY_RANGE_KEY,
                LEGACY_METHOD,
                expiry_label,
                copied,
                strike_range=None,
                collected_at=stats.get('timestamp') or stats.get('collected_at'),
            )
            migrated += 1
    return migrated


# ═══════════════════════════════════════════════════════════════════════════════
# INTERFACE DO USUÁRIO
# ═══════════════════════════════════════════════════════════════════════════════

def ask_filter_type():
    """Retorna sempre 'all' para processar todos os vencimentos."""
    return 'all', None


def ask_strike_range():
    """Pergunta o range de strikes para filtrar."""
    print("\n" + "=" * 65)
    print("  RANGE DE STRIKES")
    print("=" * 65)
    print(f"  Padrão: {STRIKE_MIN_DEFAULT} a {STRIKE_MAX_DEFAULT}")

    try:
        min_str = input(f"  Strike mínimo [{STRIKE_MIN_DEFAULT}]: ").strip()
        max_str = input(f"  Strike máximo [{STRIKE_MAX_DEFAULT}]: ").strip()

        min_val = int(min_str) if min_str else STRIKE_MIN_DEFAULT
        max_val = int(max_str) if max_str else STRIKE_MAX_DEFAULT

        return min_val, max_val
    except Exception:
        print("  ⚠️ Entrada inválida, usando padrão")
        return STRIKE_MIN_DEFAULT, STRIKE_MAX_DEFAULT


# ═══════════════════════════════════════════════════════════════════════════════
# GERAÇÃO DE HTML COM FILTRO INTERATIVO
# ═══════════════════════════════════════════════════════════════════════════════

def _to_iso_date(value, reference_date=None):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    text = value.strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        return text
    match = re.fullmatch(r'(\d{1,2})/([a-z]{3})', text, re.IGNORECASE)
    if match:
        anchor = reference_date or datetime.now().date()
        return tag_to_iso_nearest(f"{int(match.group(1))}{match.group(2).lower()}", anchor)
    return None


def _normalize_history_input(history_data, method=None, range_key=None):
    """Normaliza histórico legado ou versionado para {ISO: expiries}."""
    if not isinstance(history_data, dict):
        return {}
    sessions = {}
    # Estrutura versionada completa: series -> method -> range -> sessions
    if isinstance(history_data.get('series'), dict):
        for method_name, by_range in history_data['series'].items():
            if method is not None and method_name != method:
                continue
            if not isinstance(by_range, dict):
                continue
            for key, series in by_range.items():
                if range_key is not None and key != range_key:
                    continue
                if not isinstance(series, dict):
                    continue
                for iso_date, session in (series.get('sessions') or {}).items():
                    if isinstance(session, dict) and isinstance(session.get('expiries'), dict):
                        sessions.setdefault(iso_date, {}).update(session['expiries'])
        return sessions
    for key, value in history_data.items():
        if not isinstance(value, dict):
            continue
        if 'expiries' in value and isinstance(value['expiries'], dict):
            iso_date = _to_iso_date(value.get('date') or key)
            if iso_date:
                sessions.setdefault(iso_date, {}).update(value['expiries'])
            continue
        iso_date = key if re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(key)) else _to_iso_date(str(key))
        if iso_date:
            sessions.setdefault(iso_date, {}).update(value)
    return sessions


def _quality_records_for_term(records):
    """Converte registros do skew (IV em %) para a API decimal do termo."""
    converted = []
    for row in records or []:
        if not isinstance(row, dict):
            continue
        normalized = dict(row)
        for side in ('call', 'put'):
            normalized[f'{side}_iv'] = volatility_term.to_decimal_iv(row.get(f'{side}_iv'), percent=True)
            ok, _reason, _spread = _side_quality(
                row, side, MAX_RELATIVE_SPREAD, MAX_QUOTE_AGE_DAYS
            )
            normalized[f'{side}_iv_reliable'] = bool(ok)
        converted.append(normalized)
    return converted


def _expiry_t_years(label, iso_date):
    try:
        session = date.fromisoformat(iso_date)
    except (TypeError, ValueError):
        return None
    exp_iso = expiry_label_to_iso_nearest(label, session)
    if not exp_iso:
        return None
    days = (date.fromisoformat(exp_iso) - session).days
    return days / volatility_term.DAYS_PER_YEAR if days > 0 else None


def build_volatility_term_panel(
    raw_sessions,
    stats_sessions,
    spot_history_file=None,
    *,
    reference_date=None,
    panel_iso=None,
):
    """Monta o painel de termo/prêmio da sessão de referência para o HTML."""
    spot_map = build_manual_spot_map(spot_history_file or SPOT_HISTORY_FILE)
    raw_sessions = raw_sessions or {}
    stats_sessions = stats_sessions or {}
    ref_iso = panel_iso
    if ref_iso is None:
        candidates = set(raw_sessions) | set(stats_sessions)
        if reference_date is not None:
            candidates = {d for d in candidates if d <= reference_date.isoformat()}
        ref_iso = max(candidates) if candidates else None
    spot = spot_map.get(ref_iso) if ref_iso else None

    raw_entries = raw_sessions.get(ref_iso) if ref_iso else None
    if raw_entries:
        term = volatility_term.analyze_session_chain(
            raw_entries, session_date=ref_iso, spot=spot
        )
    else:
        term = {
            'available': False,
            'session_date': ref_iso,
            'spot': spot,
            'expiries': [],
            'forward_vols': [],
            'expected_move': None,
            'warnings': ['Cadeia bruta indisponível para a sessão de referência.'],
        }

    expiry_points_by_date = {}
    all_isos = set(stats_sessions) | set(raw_sessions)
    for iso_date in sorted(all_isos):
        if reference_date is not None and iso_date > reference_date.isoformat():
            continue
        points = []
        if iso_date == ref_iso and term.get('expiries'):
            for row in term['expiries']:
                if row.get('atm_iv') is not None and row.get('t_years'):
                    points.append({'t_years': row['t_years'], 'atm_iv': row['atm_iv']})
        if not points:
            for entry in raw_sessions.get(iso_date, []) or []:
                t = entry.get('t_years') or _expiry_t_years(entry.get('label'), iso_date)
                if entry.get('atm_iv') is not None and t:
                    points.append({'t_years': t, 'atm_iv': entry['atm_iv']})
        if not points:
            for label, stats in (stats_sessions.get(iso_date) or {}).items():
                if not isinstance(stats, dict):
                    continue
                atm = stats.get('atm_iv_decimal')
                if atm is None:
                    continue
                t = _expiry_t_years(label, iso_date)
                if t:
                    points.append({'t_years': t, 'atm_iv': atm})
        if points:
            expiry_points_by_date[iso_date] = points

    term['historical'] = volatility_term.build_historical_volatility_panel(
        expiry_points_by_date,
        spot_map,
        ref_date=ref_iso,
        target_days=30,
        windows=(20, 60),
    )
    return term


def _fmt_pct_points(value, digits=2):
    if value is None:
        return 'N/D'
    return f"{value:,.{digits}f}%"


def _fmt_decimal_as_pct(value, digits=2):
    if value is None:
        return 'N/D'
    return f"{value * 100.0:,.{digits}f}%"


def _fmt_number(value, digits=2):
    if value is None:
        return 'N/D'
    return f"{value:,.{digits}f}"


def _render_term_panel_html(term_panel):
    if not isinstance(term_panel, dict):
        term_panel = {}
    session = term_panel.get('session_date') or 'N/D'
    parts = [f"""
        <section class="chart-card" id="term-structure" aria-label="Estrutura a termo e assimetria de volatilidade" style="margin-bottom:12px;">
            <h2 class="chart-title">🌡️ Estrutura a termo, RR25/BF25 e prêmio de volatilidade</h2>
            <p class="meta">Sessão: {html_escape(str(session))} · IV decimal convertida para % apenas na exibição · N/D quando não há pontos que envolvam o Delta desejado.</p>"""]

    expiries = term_panel.get('expiries') or []
    if expiries:
        parts.append("""
            <div class="table-wrap">
            <table>
                <thead><tr>
                    <th>Vencimento</th><th>Prazo (dias)</th><th>Forward</th>
                    <th>IV ATM</th><th>RR25 (p.p.)</th><th>BF25 (p.p.)</th>
                    <th>Movimento 1σ aprox. (R$ / %)</th>
                </tr></thead><tbody>""")
        for row in expiries:
            days = (row.get('t_years') or 0.0) * 365.0
            move = row.get('expected_move') or {}
            if move.get('available'):
                move_txt = f"R$ {_fmt_number(move.get('abs'))} / {_fmt_decimal_as_pct(move.get('pct'))}"
            else:
                move_txt = 'N/D'
            rr = row.get('rr25_pp')
            bf = row.get('bf25_pp')
            parts.append(
                "<tr>"
                f"<td>{html_escape(str(row.get('label') or 'N/D'))}</td>"
                f"<td>{_fmt_number(days, 1)}</td>"
                f"<td>{_fmt_number(row.get('forward'))}</td>"
                f"<td>{_fmt_decimal_as_pct(row.get('atm_iv'))}</td>"
                f"<td>{_fmt_pct_points(rr)}</td>"
                f"<td>{_fmt_pct_points(bf)}</td>"
                f"<td>{move_txt}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")
    else:
        reason = '; '.join(term_panel.get('warnings') or []) or 'sem vencimentos com dados confiáveis'
        parts.append(f'<p class="meta">Estrutura a termo indisponível: {html_escape(str(reason))}</p>')

    forward_vols = term_panel.get('forward_vols') or []
    if forward_vols:
        parts.append("""
            <h3 class="chart-title" style="margin-top:12px;">Volatilidade forward por log(K/F)</h3>
            <div class="table-wrap">
            <table>
                <thead><tr><th>Par</th><th>T1 → T2 (anos)</th><th>Vol forward</th><th>ATM</th><th>Observação</th></tr></thead><tbody>""")
        for row in forward_vols:
            note = '; '.join(row.get('warnings') or []) or str(row.get('reason') or '')
            parts.append(
                "<tr>"
                f"<td>{html_escape(str(row.get('from_label')))} → {html_escape(str(row.get('to_label')))}</td>"
                f"<td>{_fmt_number(row.get('t_near'), 4)} → {_fmt_number(row.get('t_far'), 4)}</td>"
                f"<td>{_fmt_decimal_as_pct(row.get('forward_vol'))}</td>"
                f"<td>{_fmt_decimal_as_pct(row.get('forward_vol_atm'))}</td>"
                f"<td>{html_escape(note or 'ok')}</td>"
                "</tr>"
            )
        parts.append("</tbody></table></div>")

    move = term_panel.get('expected_move') or {}
    if not move.get('available'):
        for row in expiries:
            candidate = row.get('expected_move') or {}
            if candidate.get('available'):
                move = candidate
                break
    if move.get('available'):
        parts.append(
            '<p class="source-note" style="margin-top:10px;">Movimento aproximado de 1 desvio-padrão: '
            f"R$ {_fmt_number(move.get('abs'))} ({_fmt_decimal_as_pct(move.get('pct'))}) · "
            f"{html_escape(str(move.get('formula') or ''))} · {html_escape(str(move.get('note') or 'não é intervalo garantido'))}</p>"
        )

    hist = term_panel.get('historical') or {}
    rank = hist.get('iv_rank') or {}
    corr = hist.get('correlation') or {}
    vp = hist.get('variance_premium_historical') or {}
    current = hist.get('current_iv_minus_realized') or {}
    parts.append("""
            <h3 class="chart-title" style="margin-top:12px;">Histórico comparável (até D)</h3>
            <div class="stats-grid">""")
    rank_txt = _fmt_pct_points(rank.get('value'), 1) if rank.get('available') else 'N/D'
    rank_sub = f"{rank.get('prior_count', 0)} sessões anteriores · janela 365d"
    if not rank.get('available') and rank.get('reason'):
        rank_sub += f" · {rank.get('reason')}"
    parts.append(f"""
                <div class="stat-card"><div class="label">IV Rank 365d</div><div class="value">{rank_txt}</div><div class="sub">{html_escape(rank_sub)}</div></div>""")
    windows = corr.get('windows') or {}
    for window in (20, 60):
        info = windows.get(window) or {}
        corr_txt = _fmt_number(info.get('corr'), 3) if info.get('available') else 'N/D'
        corr_sub = f"{info.get('count', 0)} pares completos"
        if not info.get('available') and info.get('reason'):
            corr_sub += f" · {info.get('reason')}"
        parts.append(f"""
                <div class="stat-card"><div class="label">Correlação spot × ΔIV ATM ({window})</div><div class="value">{corr_txt}</div><div class="sub">{html_escape(corr_sub)}</div></div>""")
    vp_txt = (_fmt_pct_points(vp.get('mean_variance_premium', 0) * 100.0, 3)
              if vp.get('available') else 'N/D')
    vp_sub = (
        f"{vp.get('count', 0)} amostras maduras · {vp.get('pending', 0)} pendentes"
        if vp.get('available') else f"{vp.get('reason') or 'N/D'} · {vp.get('pending', 0)} pendentes"
    )
    parts.append(f"""
                <div class="stat-card"><div class="label">Prêmio histórico de variância (maduro)</div><div class="value">{vp_txt}</div><div class="sub">{html_escape(vp_sub)}</div></div>""")
    cur_txt = _fmt_pct_points(current.get('vol_diff_pp'), 2) if current.get('available') else 'N/D'
    cur_sub = (
        f"IV {_fmt_decimal_as_pct(current.get('iv'))} − vol realizada {_fmt_decimal_as_pct(current.get('realized_vol'))} (passada)"
        if current.get('available') else str(current.get('reason') or 'N/D')
    )
    parts.append(f"""
                <div class="stat-card"><div class="label">Diferencial corrente IV − vol realizada</div><div class="value">{cur_txt}</div><div class="sub">{html_escape(cur_sub)}</div></div>
            </div>
            <p class="source-note">O prêmio histórico só entra após a maturação (IV implícita menos volatilidade realizada subsequente no mesmo prazo); o diferencial corrente usa apenas volatilidade realizada passada e não é o prêmio realizado.</p>""")

    warnings = term_panel.get('warnings') or []
    if warnings:
        parts.append('<p class="source-note">Avisos: ' + html_escape('; '.join(str(w) for w in warnings)) + '</p>')
    parts.append("\n        </section>")
    return "".join(parts)


def generate_html(
    history_data,
    all_dates,
    filter_type,
    filter_value,
    strike_range,
    *,
    method=None,
    collected_at=None,
    reference_date=None,
    range_key=None,
    term_panel=None,
):
    """Gera HTML responsivo com gráficos, calendário recolhido e fallback textual."""
    sessions = _normalize_history_input(history_data, method=method, range_key=range_key)

    # Indexa também pelo formato legado dia/mês para chamadas antigas.
    legacy_lookup = {}
    if isinstance(history_data, dict):
        for key, value in history_data.items():
            if isinstance(value, dict) and 'expiries' not in value:
                legacy_lookup[str(key).strip().lower()] = value

    date_items = []
    for item in (all_dates or []):
        iso_date = None
        fallback_label = None
        if isinstance(item, dict):
            iso_date = _to_iso_date(item.get('date') or item.get('iso') or item.get('date_key'), reference_date)
            fallback_label = item.get('label')
        elif isinstance(item, (tuple, list)):
            if len(item) >= 3:
                dia, mes, label = item[0], item[1], item[2]
                fallback_label = label
                iso_date = _to_iso_date(f"{int(dia)}{str(mes).lower()}", reference_date)
                if iso_date is None:
                    iso_date = _to_iso_date(f"{dia}/{mes}", reference_date)
            elif len(item) == 2:
                first, second = item
                iso_date = _to_iso_date(first, reference_date)
                fallback_label = second
            elif len(item) == 1:
                iso_date = _to_iso_date(item[0], reference_date)
        elif isinstance(item, str):
            iso_date = _to_iso_date(item, reference_date)
            fallback_label = item
        if not iso_date:
            continue
        try:
            dt = date.fromisoformat(iso_date)
        except ValueError:
            continue
        date_items.append((iso_date, dt, fallback_label))

    if not date_items:
        for iso_date in sessions:
            try:
                dt = date.fromisoformat(iso_date)
            except ValueError:
                continue
            date_items.append((iso_date, dt, None))

    # Deduplica por data ISO e ordena cronologicamente.
    unique_dates = {}
    for iso_date, dt, label in date_items:
        unique_dates[iso_date] = (dt, label)
    ordered_dates = sorted(unique_dates.items(), key=lambda item: item[0])

    dates_data = []
    latest_collected = None
    for iso_date, (dt, _label) in ordered_dates:
        expiries = sessions.get(iso_date)
        if expiries is None:
            legacy_key_padded = f"{dt.day:02d}/{_mes_abbr(dt.month)}"
            legacy_key_short = f"{dt.day}/{_mes_abbr(dt.month)}"
            expiries = legacy_lookup.get(legacy_key_padded) or legacy_lookup.get(legacy_key_short) or {}

        day_call, day_put, day_skew = [], [], []
        coverages = []
        available_expiries = 0
        for expiry, stats in (expiries or {}).items():
            if not isinstance(stats, dict):
                continue
            if filter_type == 'weekly' and 'W' not in str(expiry):
                continue
            if filter_type == 'monthly' and 'Mensal' not in str(expiry):
                continue
            if filter_type == 'specific' and expiry != filter_value:
                continue
            if stats.get('call_iv_mean') is not None:
                day_call.append(float(stats['call_iv_mean']))
            if stats.get('put_iv_mean') is not None:
                day_put.append(float(stats['put_iv_mean']))
            if stats.get('skew') is not None:
                day_skew.append(float(stats['skew']))
                available_expiries += 1
            if stats.get('coverage') is not None:
                coverages.append(float(stats['coverage']))
            ts = stats.get('timestamp') or stats.get('collected_at')
            if ts and (latest_collected is None or str(ts) > str(latest_collected)):
                latest_collected = str(ts)

        call_mean = round(sum(day_call) / len(day_call), 2) if day_call else None
        put_mean = round(sum(day_put) / len(day_put), 2) if day_put else None
        skew_mean = round(sum(day_skew) / len(day_skew), 2) if day_skew else None
        dates_data.append({
            'date': iso_date,
            'label': dt.strftime('%d/%m/%Y'),
            'short_label': dt.strftime('%d/%m'),
            'call_iv': call_mean,
            'put_iv': put_mean,
            'skew': skew_mean,
            'available': skew_mean is not None,
            'available_expiries': available_expiries,
            'coverage': round(sum(coverages) / len(coverages), 4) if coverages else None,
        })

    if collected_at is None:
        collected_at = latest_collected

    if filter_type == 'all':
        filter_title = "Todos os Vencimentos"
    elif filter_type == 'weekly':
        filter_title = "Vencimentos Semanais"
    elif filter_type == 'monthly':
        filter_title = "Vencimentos Mensais"
    else:
        filter_title = f"Vencimento: {filter_value}"

    method_label = method or METHOD
    title = f"BOVA11 Skew History — {filter_title}"
    data_json = json.dumps(dates_data, ensure_ascii=False).replace('</', '<\\/')
    total = len(dates_data)
    collected_text = html_escape(str(collected_at)) if collected_at else "não registrada"
    filter_title_html = html_escape(str(filter_title))
    method_html = html_escape(str(method_label))
    range_min, range_max = strike_range
    quality_text = (
        "IV pareada (call e put no mesmo strike) com limite de spread relativo "
        f"de {int(MAX_RELATIVE_SPREAD * 100)}% e idade máxima de "
        f"{MAX_QUOTE_AGE_DAYS} dia(s); sem par confiável, o sinal fica indisponível."
    )

    template = '''<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>__TITLE__</title>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js" onerror="window.__chartJsFailed=true"></script>
    <script src="shared.js"></script>
    <style>
        :root {
            --bg: #ffffff;
            --bg2: #f6f8fa;
            --bg3: #eaeef2;
            --text: #1f2328;
            --text2: #57606a;
            --border: #d0d7de;
            --red: #cf222e;
            --grn: #1a7f37;
            --blu: #0969da;
            --yel: #9a6700;
            --pur: #8250df;
        }
        [data-theme="dark"] {
            --bg: #0d1117;
            --bg2: #161b22;
            --bg3: #21262d;
            --text: #c9d1d9;
            --text2: #8b949e;
            --border: #30363d;
            --red: #f85149;
            --grn: #3fb950;
            --blu: #58a6ff;
            --yel: #d29922;
            --pur: #bc8cff;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        html, body {
            max-width: 100%;
            overflow-x: hidden;
        }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: var(--bg);
            color: var(--text);
            padding: 12px;
            line-height: 1.4;
        }
        body > * { max-width: 100%; min-width: 0; }
        button, summary { touch-action: manipulation; }
        .page-header {
            background: linear-gradient(135deg, var(--bg2), var(--bg3));
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 16px 64px 16px 16px;
            margin-bottom: 12px;
            min-width: 0;
        }
        .page-header h1 { font-size: clamp(1.25rem, 4vw, 1.8rem); margin-bottom: 8px; }
        .page-header .meta {
            color: var(--text2);
            font-size: 0.9rem;
            margin-top: 4px;
            overflow-wrap: anywhere;
        }
        .page-header .filter { color: var(--blu); font-weight: 700; }
        .page-header .range { color: var(--grn); font-weight: 600; }
        #theme-toggle {
            position: fixed;
            top: 8px;
            right: 8px;
            width: 44px;
            height: 44px;
            z-index: 9999;
            background: var(--bg2);
            border: 1px solid var(--border);
            color: var(--text);
            border-radius: 10px;
            cursor: pointer;
            font-size: 1.1rem;
            line-height: 1;
            display: inline-flex;
            align-items: center;
            justify-content: center;
        }
        .quick-controls {
            background: var(--bg2);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 12px;
            margin-bottom: 12px;
        }
        .quick-row {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 8px;
        }
        .quick-label { color: var(--text2); font-size: 0.85rem; font-weight: 600; }
        .btn {
            min-height: 44px;
            min-width: 44px;
            background: var(--blu);
            color: #ffffff;
            border: 1px solid var(--blu);
            border-radius: 8px;
            padding: 10px 14px;
            font-weight: 600;
            cursor: pointer;
            font-size: 0.88rem;
            line-height: 1.2;
        }
        [data-theme="dark"] .btn { color: #0d1117; }
        .btn:hover { opacity: 0.9; }
        .btn.secondary { background: var(--bg3); color: var(--text); border-color: var(--border); }
        .btn.danger { background: transparent; color: var(--red); border-color: var(--border); }
        .btn:focus-visible, .cal-day:focus-visible, summary:focus-visible, #theme-toggle:focus-visible {
            outline: 3px solid var(--blu);
            outline-offset: 2px;
        }
        .chart-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(min(100%, 420px), 1fr));
            gap: 12px;
            margin-bottom: 12px;
        }
        .chart-card {
            background: var(--bg2);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 12px;
            min-width: 0;
        }
        .chart-title {
            font-size: 0.98rem;
            margin-bottom: 10px;
            color: var(--text2);
            overflow-wrap: anywhere;
        }
        .chart-box {
            position: relative;
            width: 100%;
            min-width: 0;
            height: 300px;
        }
        .chart-box canvas {
            display: block;
            width: 100% !important;
            height: 100% !important;
            max-width: 100%;
        }
        .chart-fallback {
            width: 100%;
            height: 100%;
            overflow: auto;
            padding: 12px;
            background: var(--bg);
            border: 1px dashed var(--border);
            border-radius: 8px;
            color: var(--text2);
            font-size: 0.88rem;
            white-space: pre-line;
        }
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 10px;
            margin-bottom: 12px;
        }
        .stat-card {
            background: var(--bg2);
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 12px;
            text-align: center;
            min-width: 0;
        }
        .stat-card .label { color: var(--text2); font-size: 0.8rem; margin-bottom: 6px; }
        .stat-card .value { font-size: 1.35rem; font-weight: 700; overflow-wrap: anywhere; }
        .stat-card .sub { font-size: 0.78rem; color: var(--text2); margin-top: 4px; }
        .positive { color: var(--grn); }
        .negative { color: var(--red); }
        .calendar-panel,
        .data-table {
            background: var(--bg2);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 12px;
            margin-bottom: 12px;
            min-width: 0;
        }
        .calendar-panel summary {
            min-height: 44px;
            display: flex;
            align-items: center;
            gap: 8px;
            cursor: pointer;
            font-weight: 700;
            color: var(--text);
            list-style: none;
        }
        .calendar-panel summary::-webkit-details-marker { display: none; }
        .summary-hint { color: var(--text2); font-weight: 400; font-size: 0.82rem; }
        .calendar-body { padding-top: 10px; }
        .cal-wrap {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr));
            gap: 12px;
            max-width: 100%;
        }
        .cal-month { min-width: 0; width: 100%; }
        .cal-month-title {
            text-align: center;
            font-weight: 700;
            font-size: 0.85rem;
            color: var(--blu);
            letter-spacing: 0.05em;
            text-transform: uppercase;
            margin-bottom: 6px;
            padding: 6px;
            background: rgba(88,166,255,0.08);
            border-radius: 6px;
        }
        .cal-grid {
            display: grid;
            grid-template-columns: repeat(7, minmax(0, 1fr));
            gap: 2px;
        }
        .cal-dow {
            text-align: center;
            font-size: 0.68rem;
            color: var(--text2);
            padding: 2px 0;
            font-weight: 600;
        }
        .cal-day {
            min-height: 44px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 0.82rem;
            border-radius: 6px;
            border: 1px solid transparent;
            background: transparent;
            color: var(--text);
        }
        button.cal-day { cursor: pointer; }
        .cal-day.has-data {
            background: var(--bg3);
            border-color: var(--border);
        }
        .cal-day.has-data:hover { border-color: var(--blu); }
        .cal-day.selected {
            background: var(--blu) !important;
            color: #ffffff !important;
            border-color: var(--blu) !important;
            font-weight: 700;
        }
        [data-theme="dark"] .cal-day.selected { color: #0d1117 !important; }
        .cal-day.empty { cursor: default; opacity: 0.25; }
        .range-hint { font-size: 0.78rem; color: var(--text2); margin: 8px 0; }
        .cal-actions { display: flex; flex-wrap: wrap; gap: 8px; }
        .empty-state {
            background: var(--bg2);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 16px;
            margin-bottom: 12px;
            color: var(--text2);
        }
        .table-wrap { width: 100%; overflow-x: auto; }
        table {
            width: 100%;
            min-width: 560px;
            border-collapse: collapse;
            font-size: 0.88rem;
        }
        th, td {
            padding: 8px;
            text-align: center;
            border-bottom: 1px solid var(--border);
            white-space: nowrap;
        }
        th { color: var(--text2); font-weight: 600; }
        .table-actions { text-align: center; margin-top: 10px; }
        .source-note { font-size: 0.78rem; color: var(--text2); margin-top: 6px; overflow-wrap: anywhere; }
        @media (min-width: 720px) {
            .stats-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); }
        }
        @media (max-width: 480px) {
            body { padding: 8px; }
            .page-header { padding: 12px 56px 12px 12px; }
            .chart-box { height: 240px; }
            .cal-day { min-height: 44px; }
            .stat-card .value { font-size: 1.12rem; }
        }
    </style>
</head>
<body>
    <button id="theme-toggle" type="button" onclick="toggleTheme()" title="Alternar tema" aria-label="Alternar tema claro/escuro">◐</button>
    <header class="page-header">
        <h1>📊 BOVA11 Skew History</h1>
        <p class="meta">
            Filtro: <span class="filter">__FILTER__</span> |
            Strikes: <span class="range">__RANGE_MIN__ - __RANGE_MAX__</span> |
            Método: <span class="filter">__METHOD__</span>
        </p>
        <p class="meta">
            Pregões selecionados: <strong id="selected-count">__TOTAL__</strong>
            de <strong id="total-dates">__TOTAL__</strong>
        </p>
        <p class="source-note">__QUALITY__</p>
        <p class="source-note">Última coleta registrada: __COLLECTED__</p>
    </header>

    <section class="quick-controls" aria-label="Filtros rápidos">
        <div class="quick-row">
            <span class="quick-label">Janela:</span>
            <button class="btn" type="button" onclick="selectLast(5)">Últimos 5 pregões</button>
            <button class="btn" type="button" onclick="selectLast(20)">Últimos 20 pregões</button>
            <button class="btn" type="button" onclick="selectLast(60)">Últimos 60 pregões</button>
            <button class="btn secondary" type="button" onclick="selectAll()">Selecionar todas</button>
            <button class="btn danger" type="button" onclick="deselectAll()">Limpar seleção</button>
            <button class="btn secondary" type="button" onclick="applyFilter()">▶ Aplicar</button>
        </div>
    </section>

    <div id="emptyState" class="empty-state" hidden>Nenhum pregão selecionado. Escolha uma janela acima ou abra o calendário para selecionar datas.</div>

    <main id="main-content">
        <section aria-label="Gráficos de volatilidade implícita">
            <div class="chart-grid">
                <article class="chart-card">
                    <h2 class="chart-title">📈 CALL — Evolução da Volatilidade Implícita</h2>
                    <div class="chart-box">
                        <canvas id="callChart" role="img" aria-label="Gráfico da IV média de calls"></canvas>
                        <div id="fallbackCall" class="chart-fallback" hidden></div>
                    </div>
                </article>
                <article class="chart-card">
                    <h2 class="chart-title">📉 PUT — Evolução da Volatilidade Implícita</h2>
                    <div class="chart-box">
                        <canvas id="putChart" role="img" aria-label="Gráfico da IV média de puts"></canvas>
                        <div id="fallbackPut" class="chart-fallback" hidden></div>
                    </div>
                </article>
            </div>
            <div class="chart-card" style="margin-bottom:12px;">
                <h2 class="chart-title">📊 SKEW — Diferença Put vs Call</h2>
                <div class="chart-box" style="height:260px;">
                    <canvas id="skewChart" role="img" aria-label="Gráfico do skew entre puts e calls"></canvas>
                    <div id="fallbackSkew" class="chart-fallback" hidden></div>
                </div>
            </div>
        </section>

        __TERM_SECTION__

        <section class="stats-grid" aria-label="Resumo do último pregão selecionado">
            <div class="stat-card">
                <div class="label">IV Média Calls (último)</div>
                <div class="value" id="statCallIv" style="color: var(--grn)">-</div>
                <div class="sub" id="statCallChange"></div>
            </div>
            <div class="stat-card">
                <div class="label">IV Média Puts (último)</div>
                <div class="value" id="statPutIv" style="color: var(--red)">-</div>
                <div class="sub" id="statPutChange"></div>
            </div>
            <div class="stat-card">
                <div class="label">Skew (Put - Call)</div>
                <div class="value" id="statSkew" style="color: var(--yel)">-</div>
                <div class="sub" id="statSkewChange"></div>
            </div>
            <div class="stat-card">
                <div class="label">Variação Skew (1 pregão)</div>
                <div class="value" id="statSkewDelta">-</div>
                <div class="sub" id="statNote"></div>
            </div>
        </section>

        <details class="calendar-panel">
            <summary>📅 Calendário de pregões <span class="summary-hint">recolhido — toque para abrir</span></summary>
            <div class="calendar-body">
                <div class="cal-wrap" id="calWrap"></div>
                <div class="range-hint">Clique em uma data para alternar · Shift + clique seleciona um intervalo.</div>
                <div class="cal-actions">
                    <button class="btn" type="button" onclick="applyFilter()">▶ Aplicar seleção</button>
                </div>
            </div>
        </details>

        <section class="data-table" aria-label="Dados detalhados">
            <h2 class="chart-title">📋 Dados Detalhados</h2>
            <div class="table-wrap">
                <table id="dataTable">
                    <thead>
                        <tr>
                            <th>Data</th>
                            <th>IV Call (%)</th>
                            <th>IV Put (%)</th>
                            <th>Skew (%)</th>
                            <th>Δ Call</th>
                            <th>Δ Put</th>
                            <th>Δ Skew</th>
                        </tr>
                    </thead>
                    <tbody id="tableBody"></tbody>
                </table>
            </div>
            <div class="table-actions">
                <button id="btnExpandTable" class="btn secondary" type="button" onclick="toggleTableExpand()" style="display:none;"></button>
            </div>
        </section>
    </main>

    <script>
        (function () {
            'use strict';

            const allData = __DATA_JSON__;
            const MONTHS_NAME = ['Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez'];
            const DOW = ['D','S','T','Q','Q','S','S'];
            const TABLE_DEFAULT_ROWS = 7;

            let selectedDates = new Set(allData.map(d => d.date));
            let lastAnchor = null;
            let tableShowAll = false;
            let lastTableData = [];
            let charts = {};
            let isDragging = false;
            let dragMode = null;

            // Fallback mínimo de tema quando shared.js não estiver disponível.
            if (typeof window.toggleTheme !== 'function') {
                try {
                    if (localStorage.getItem('bova11-theme') === 'dark') {
                        document.documentElement.setAttribute('data-theme', 'dark');
                    } else {
                        document.documentElement.removeAttribute('data-theme');
                    }
                } catch (e) {}
                window.toggleTheme = function () {
                    const root = document.documentElement;
                    const isDark = root.getAttribute('data-theme') === 'dark';
                    if (isDark) {
                        root.removeAttribute('data-theme');
                        try { localStorage.setItem('bova11-theme', 'light'); } catch (e) {}
                    } else {
                        root.setAttribute('data-theme', 'dark');
                        try { localStorage.setItem('bova11-theme', 'dark'); } catch (e) {}
                    }
                    window.dispatchEvent(new CustomEvent('bova11:themechange', { detail: { dark: !isDark } }));
                };
            }

            function parseIso(iso) {
                const parts = String(iso).split('-').map(Number);
                return new Date(parts[0], parts[1] - 1, parts[2]);
            }

            function fmtPct(value) {
                if (value === null || value === undefined || Number.isNaN(Number(value))) {
                    return 'Indisponível';
                }
                return Number(value).toLocaleString('pt-BR', {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2
                }) + '%';
            }

            function fmtDelta(value) {
                if (value === null || value === undefined || Number.isNaN(Number(value))) {
                    return '—';
                }
                const n = Number(value);
                const text = Math.abs(n).toLocaleString('pt-BR', {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2
                }) + '%';
                if (n > 0) return '+' + text;
                if (n < 0) return '-' + text;
                return text;
            }

            function updateCount() {
                const selected = document.getElementById('selected-count');
                const total = document.getElementById('total-dates');
                if (selected) selected.textContent = String(selectedDates.size);
                if (total) total.textContent = String(allData.length);
            }

            function toggleDate(iso) {
                if (selectedDates.has(iso)) selectedDates.delete(iso);
                else selectedDates.add(iso);
            }

            function rangeSelect(fromIso, toIso) {
                const from = parseIso(fromIso);
                const to = parseIso(toIso);
                const [lo, hi] = from <= to ? [from, to] : [to, from];
                allData.forEach(d => {
                    const dt = parseIso(d.date);
                    if (dt >= lo && dt <= hi) selectedDates.add(d.date);
                });
            }

            function renderCalendar() {
                const wrap = document.getElementById('calWrap');
                if (!wrap) return;
                wrap.innerHTML = '';
                const months = new Map();
                allData.forEach(d => {
                    const dt = parseIso(d.date);
                    const key = dt.getFullYear() + '-' + dt.getMonth();
                    if (!months.has(key)) {
                        months.set(key, { year: dt.getFullYear(), month: dt.getMonth(), days: new Map() });
                    }
                    months.get(key).days.set(dt.getDate(), d);
                });

                Array.from(months.values())
                    .sort((a, b) => a.year - b.year || a.month - b.month)
                    .forEach(m => {
                        const col = document.createElement('div');
                        col.className = 'cal-month';
                        const title = document.createElement('div');
                        title.className = 'cal-month-title';
                        title.textContent = MONTHS_NAME[m.month] + ' ' + m.year;
                        col.appendChild(title);

                        const grid = document.createElement('div');
                        grid.className = 'cal-grid';
                        DOW.forEach(h => {
                            const dh = document.createElement('div');
                            dh.className = 'cal-dow';
                            dh.textContent = h;
                            grid.appendChild(dh);
                        });

                        const firstDow = new Date(m.year, m.month, 1).getDay();
                        for (let i = 0; i < firstDow; i++) {
                            const empty = document.createElement('div');
                            empty.className = 'cal-day empty';
                            grid.appendChild(empty);
                        }
                        const daysInMonth = new Date(m.year, m.month + 1, 0).getDate();
                        for (let day = 1; day <= daysInMonth; day++) {
                            const info = m.days.get(day);
                            if (!info) {
                                const empty = document.createElement('div');
                                empty.className = 'cal-day empty';
                                empty.textContent = String(day);
                                grid.appendChild(empty);
                                continue;
                            }
                            const cell = document.createElement('button');
                            cell.type = 'button';
                            cell.className = 'cal-day has-data' + (selectedDates.has(info.date) ? ' selected' : '');
                            cell.textContent = String(day);
                            cell.dataset.date = info.date;
                            cell.setAttribute('aria-label', 'Pregão ' + info.label);
                            cell.setAttribute('aria-pressed', selectedDates.has(info.date) ? 'true' : 'false');
                            cell.addEventListener('click', function (event) {
                                if (event.shiftKey && lastAnchor) {
                                    rangeSelect(lastAnchor, info.date);
                                } else {
                                    toggleDate(info.date);
                                    lastAnchor = info.date;
                                }
                                updateCount();
                                renderCalendar();
                                updateDashboard();
                            });
                            cell.addEventListener('mousedown', function (event) {
                                if (event.shiftKey) return;
                                isDragging = true;
                                dragMode = !selectedDates.has(info.date);
                                lastAnchor = info.date;
                            });
                            cell.addEventListener('mouseenter', function () {
                                if (!isDragging) return;
                                if (dragMode) selectedDates.add(info.date);
                                else selectedDates.delete(info.date);
                                cell.classList.toggle('selected', selectedDates.has(info.date));
                                updateCount();
                            });
                            grid.appendChild(cell);
                        }
                        col.appendChild(grid);
                        wrap.appendChild(col);
                    });
            }

            document.addEventListener('mouseup', function () {
                if (isDragging) {
                    isDragging = false;
                    updateCount();
                    renderCalendar();
                    updateDashboard();
                }
            });

            function selectAll() {
                selectedDates = new Set(allData.map(d => d.date));
                lastAnchor = null;
                renderCalendar();
                updateCount();
                updateDashboard();
            }

            function deselectAll() {
                selectedDates = new Set();
                lastAnchor = null;
                renderCalendar();
                updateCount();
                updateDashboard();
            }

            function selectLast(n) {
                const sorted = allData.slice().sort((a, b) => a.date.localeCompare(b.date));
                selectedDates = new Set(sorted.slice(Math.max(0, sorted.length - n)).map(d => d.date));
                lastAnchor = null;
                renderCalendar();
                updateCount();
                updateDashboard();
            }

            function applyFilter() {
                renderCalendar();
                updateCount();
                updateDashboard();
            }

            function getFilteredData() {
                return allData
                    .filter(d => selectedDates.has(d.date))
                    .slice()
                    .sort((a, b) => a.date.localeCompare(b.date));
            }

            function themeColors() {
                const styles = getComputedStyle(document.documentElement);
                return {
                    text: (styles.getPropertyValue('--text2') || '').trim() || '#57606a',
                    grid: (styles.getPropertyValue('--border') || '').trim() || '#d0d7de'
                };
            }

            function destroyCharts() {
                Object.values(charts).forEach(chart => {
                    try { chart.destroy(); } catch (e) {}
                });
                charts = {};
            }

            function fallbackSummary(data, key, label) {
                const valid = data.filter(d => d[key] !== null && d[key] !== undefined);
                if (!valid.length) {
                    return label + ': indisponível no período selecionado (sem par confiável).';
                }
                const values = valid.map(d => Number(d[key]));
                const latest = valid[valid.length - 1];
                const min = Math.min.apply(null, values);
                const max = Math.max.apply(null, values);
                return label + ': último ' + fmtPct(latest[key]) + ' em ' + latest.label +
                    ' · mínimo ' + fmtPct(min) + ' · máximo ' + fmtPct(max) +
                    ' · ' + valid.length + ' de ' + data.length + ' pregões com dado.';
            }

            function renderTextFallbacks(data) {
                const config = [
                    ['callChart', 'fallbackCall', 'call_iv', 'IV Call'],
                    ['putChart', 'fallbackPut', 'put_iv', 'IV Put'],
                    ['skewChart', 'fallbackSkew', 'skew', 'Skew']
                ];
                config.forEach(([canvasId, fallbackId, key, label]) => {
                    const canvas = document.getElementById(canvasId);
                    const fallback = document.getElementById(fallbackId);
                    if (canvas) canvas.hidden = true;
                    if (fallback) {
                        fallback.hidden = false;
                        fallback.textContent = fallbackSummary(data, key, label);
                    }
                });
            }

            function hideFallbacks() {
                ['fallbackCall', 'fallbackPut', 'fallbackSkew'].forEach(id => {
                    const el = document.getElementById(id);
                    if (el) el.hidden = true;
                });
                ['callChart', 'putChart', 'skewChart'].forEach(id => {
                    const el = document.getElementById(id);
                    if (el) el.hidden = false;
                });
            }

            function updateCharts(data) {
                if (typeof window.Chart === 'undefined' || window.__chartJsFailed) {
                    destroyCharts();
                    renderTextFallbacks(data);
                    return;
                }
                hideFallbacks();
                const labels = data.map(d => d.short_label);
                const callData = data.map(d => d.call_iv);
                const putData = data.map(d => d.put_iv);
                const skewData = data.map(d => d.skew);
                const colors = themeColors();
                destroyCharts();
                try {
                    charts.call = new Chart(document.getElementById('callChart'), {
                        type: 'line',
                        data: {
                            labels: labels,
                            datasets: [{
                                label: 'IV Call (%)',
                                data: callData,
                                borderColor: '#3fb950',
                                backgroundColor: 'rgba(63, 185, 80, 0.12)',
                                tension: 0.3,
                                fill: true,
                                pointRadius: 3,
                                spanGaps: false
                            }]
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            animation: false,
                            plugins: { legend: { display: false } },
                            scales: {
                                x: { ticks: { color: colors.text, maxRotation: 45 }, grid: { color: colors.grid } },
                                y: { ticks: { color: colors.text }, grid: { color: colors.grid }, title: { display: true, text: 'IV (%)', color: colors.text } }
                            }
                        }
                    });
                    charts.put = new Chart(document.getElementById('putChart'), {
                        type: 'line',
                        data: {
                            labels: labels,
                            datasets: [{
                                label: 'IV Put (%)',
                                data: putData,
                                borderColor: '#f85149',
                                backgroundColor: 'rgba(248, 81, 73, 0.12)',
                                tension: 0.3,
                                fill: true,
                                pointRadius: 3,
                                spanGaps: false
                            }]
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            animation: false,
                            plugins: { legend: { display: false } },
                            scales: {
                                x: { ticks: { color: colors.text, maxRotation: 45 }, grid: { color: colors.grid } },
                                y: { ticks: { color: colors.text }, grid: { color: colors.grid }, title: { display: true, text: 'IV (%)', color: colors.text } }
                            }
                        }
                    });
                    charts.skew = new Chart(document.getElementById('skewChart'), {
                        type: 'line',
                        data: {
                            labels: labels,
                            datasets: [{
                                label: 'Skew (Put - Call) %',
                                data: skewData,
                                borderColor: '#d29922',
                                backgroundColor: 'rgba(210, 153, 34, 0.16)',
                                tension: 0.3,
                                fill: true,
                                pointRadius: 3,
                                spanGaps: false
                            }]
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            animation: false,
                            plugins: { legend: { display: false } },
                            scales: {
                                x: { ticks: { color: colors.text, maxRotation: 45 }, grid: { color: colors.grid } },
                                y: { ticks: { color: colors.text }, grid: { color: colors.grid }, title: { display: true, text: 'Skew (%)', color: colors.text } }
                            }
                        }
                    });
                } catch (error) {
                    destroyCharts();
                    renderTextFallbacks(data);
                }
            }

            function setText(id, text) {
                const el = document.getElementById(id);
                if (el) el.textContent = text;
            }

            function clearDashboard() {
                setText('statCallIv', '—');
                setText('statPutIv', '—');
                setText('statSkew', '—');
                setText('statSkewDelta', '—');
                ['statCallChange', 'statPutChange', 'statSkewChange'].forEach(id => {
                    const el = document.getElementById(id);
                    if (el) { el.textContent = ''; el.className = 'sub'; }
                });
                const delta = document.getElementById('statSkewDelta');
                if (delta) { delta.textContent = '—'; delta.style.color = ''; }
                const body = document.getElementById('tableBody');
                if (body) body.innerHTML = '';
                const expand = document.getElementById('btnExpandTable');
                if (expand) expand.style.display = 'none';
                destroyCharts();
                renderTextFallbacks([]);
                const empty = document.getElementById('emptyState');
                if (empty) empty.hidden = false;
            }

            function updateDashboard() {
                const data = getFilteredData();
                const empty = document.getElementById('emptyState');
                if (!data.length) {
                    clearDashboard();
                    return;
                }
                if (empty) empty.hidden = true;

                const last = data[data.length - 1];
                const prev = data.length > 1 ? data[data.length - 2] : null;
                setText('statCallIv', fmtPct(last.call_iv));
                setText('statPutIv', fmtPct(last.put_iv));
                setText('statSkew', fmtPct(last.skew));
                setText('statNote', last.date + (last.coverage !== null && last.coverage !== undefined
                    ? ' · cobertura de pares confiáveis: ' + (last.coverage * 100).toLocaleString('pt-BR', { maximumFractionDigits: 1 }) + '%'
                    : ''));

                function setChange(id, current, previous, colorBySign) {
                    const el = document.getElementById(id);
                    if (!el) return;
                    if (previous === null || previous === undefined || current === null || current === undefined) {
                        el.textContent = previous === null || previous === undefined ? 'Sem pregão anterior' : 'Sem dado';
                        return;
                    }
                    const change = Number(current) - Number(previous);
                    el.textContent = fmtDelta(change);
                    el.className = 'sub ' + (change >= 0 ? 'positive' : 'negative');
                }
                setChange('statCallChange', last.call_iv, prev ? prev.call_iv : null);
                setChange('statPutChange', last.put_iv, prev ? prev.put_iv : null);
                setChange('statSkewChange', last.skew, prev ? prev.skew : null);

                const deltaEl = document.getElementById('statSkewDelta');
                if (deltaEl) {
                    if (prev && last.skew !== null && prev.skew !== null) {
                        const delta = Number(last.skew) - Number(prev.skew);
                        deltaEl.textContent = fmtDelta(delta);
                        deltaEl.className = 'value ' + (delta >= 0 ? 'positive' : 'negative');
                        deltaEl.style.color = '';
                    } else {
                        deltaEl.textContent = last.skew === null ? 'Indisponível' : '—';
                        deltaEl.className = 'value';
                        deltaEl.style.color = 'var(--text2)';
                    }
                }
                updateCharts(data);
                updateTable(data);
            }

            function renderTable(data) {
                lastTableData = data;
                const tbody = document.getElementById('tableBody');
                if (!tbody) return;
                tbody.innerHTML = '';
                const reversed = data.slice().reverse();
                const visible = tableShowAll ? reversed : reversed.slice(0, TABLE_DEFAULT_ROWS);
                visible.forEach(row => {
                    const origIdx = data.findIndex(item => item.date === row.date);
                    const prev = origIdx > 0 ? data[origIdx - 1] : null;
                    const tr = document.createElement('tr');
                    function cell(text, cls) {
                        const td = document.createElement('td');
                        td.textContent = text;
                        if (cls) td.className = cls;
                        return td;
                    }
                    function deltaCell(key) {
                        if (!prev || row[key] === null || row[key] === undefined || prev[key] === null || prev[key] === undefined) {
                            return cell('—');
                        }
                        const delta = Number(row[key]) - Number(prev[key]);
                        return cell(fmtDelta(delta), delta >= 0 ? 'positive' : 'negative');
                    }
                    const dateTd = document.createElement('td');
                    const strong = document.createElement('strong');
                    strong.textContent = row.label;
                    dateTd.appendChild(strong);
                    tr.appendChild(dateTd);
                    tr.appendChild(cell(fmtPct(row.call_iv)));
                    tr.appendChild(cell(fmtPct(row.put_iv)));
                    tr.appendChild(cell(fmtPct(row.skew)));
                    tr.appendChild(deltaCell('call_iv'));
                    tr.appendChild(deltaCell('put_iv'));
                    tr.appendChild(deltaCell('skew'));
                    tbody.appendChild(tr);
                });

                const btn = document.getElementById('btnExpandTable');
                if (!btn) return;
                if (data.length <= TABLE_DEFAULT_ROWS) {
                    btn.style.display = 'none';
                } else {
                    btn.style.display = 'inline-block';
                    btn.textContent = tableShowAll
                        ? '▲ Mostrar menos'
                        : '▼ Ver todos os ' + data.length + ' pregões';
                }
            }

            function updateTable(data) {
                tableShowAll = false;
                renderTable(data);
            }

            function toggleTableExpand() {
                tableShowAll = !tableShowAll;
                renderTable(lastTableData);
            }

            window.selectAll = selectAll;
            window.deselectAll = deselectAll;
            window.selectLast = selectLast;
            window.applyFilter = applyFilter;
            window.toggleTableExpand = toggleTableExpand;

            window.addEventListener('bova11:themechange', function () {
                renderCalendar();
                updateDashboard();
            });
            window.addEventListener('resize', function () {
                updateCount();
            });

            renderCalendar();
            updateCount();
            updateDashboard();
        })();
    </script>
</body>
</html>'''

    replacements = {
        '__TITLE__': html_escape(title),
        '__FILTER__': filter_title_html,
        '__RANGE_MIN__': html_escape(str(range_min)),
        '__RANGE_MAX__': html_escape(str(range_max)),
        '__METHOD__': method_html,
        '__TOTAL__': str(total),
        '__QUALITY__': html_escape(quality_text),
        '__COLLECTED__': collected_text,
        '__DATA_JSON__': data_json,
        '__TERM_SECTION__': _render_term_panel_html(term_panel),
    }
    html = template
    for key, value in replacements.items():
        html = html.replace(key, value)
    return html


def _mes_abbr(month):
    return {
        1: 'jan', 2: 'fev', 3: 'mar', 4: 'abr', 5: 'mai', 6: 'jun',
        7: 'jul', 8: 'ago', 9: 'set', 10: 'out', 11: 'nov', 12: 'dez'
    }[int(month)]


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════════════════

def _parse_args(argv=None):
    import argparse
    parser = argparse.ArgumentParser(
        description="BOVA11 Skew History — IV pareada com histórico versionado"
    )
    parser.add_argument("--data-dir", default=None, help="Diretório dos CSVs de fechamento")
    parser.add_argument("--output", default=None, help="Arquivo HTML de saída")
    parser.add_argument("--ref-date", default=None, help="Data de referência ISO (YYYY-MM-DD)")
    parser.add_argument("--history-file", default=None, help="Histórico legado (JSON)")
    parser.add_argument("--history-v2-file", default=None, help="Histórico versionado ISO (JSON)")
    args, _unknown = parser.parse_known_args(argv)
    if args.ref_date:
        try:
            date.fromisoformat(args.ref_date)
        except ValueError:
            parser.error("--ref-date deve estar no formato ISO YYYY-MM-DD")
    return args


def _discover_files(data_dir, reference_date=None):
    """Descobre CSVs e resolve a data ISO sem ano fixo."""
    entries = []
    if not os.path.isdir(data_dir):
        return entries
    for fname in sorted(os.listdir(data_dir)):
        if not is_primary_fechamento_file(fname):
            continue
        dia, mes, label = extract_date_from_filename(fname)
        if not dia or not mes:
            continue
        path = os.path.join(data_dir, fname)
        iso_date = _resolve_session_iso(dia, mes, path, reference_date)
        if not iso_date:
            continue
        if reference_date is not None and iso_date > reference_date.isoformat():
            continue
        entries.append({
            'filename': fname,
            'path': path,
            'dia': dia,
            'mes': mes,
            'legacy_label': label,
            'iso': iso_date,
        })
    return entries


def main(argv=None):
    print("=" * 65)
    print("  BOVA11 Skew History — Evolução da Volatilidade")
    print("=" * 65)

    args = _parse_args(argv)
    data_dir = args.data_dir if args.data_dir else CSV_DIR
    reference_date = date.fromisoformat(args.ref_date) if args.ref_date else None

    legacy_path = _legacy_path(args.history_file)
    versioned_path = _versioned_path(legacy_path, args.history_v2_file)
    output_file = args.output if args.output else os.path.join(OUTPUT_DIR, 'bova11_skew_history.html')

    history = load_history(legacy_path)
    store = load_versioned_history(versioned_path, legacy_path)
    print(f"\n  📁 Histórico legado carregado: {len(history)} datas")
    print(f"  🗂️ Histórico versionado: {versioned_path}")

    migrated = migrate_legacy_copy(history, store, reference_date)
    if migrated:
        print(f"  📦 Registros legados copiados para a versão ISO: {migrated}")

    # Descobrir todos os arquivos de fechamento disponíveis
    print("\n  🔍 Escaneando arquivos CSV...")
    entries = _discover_files(data_dir, reference_date)
    if not entries:
        if not history and not store.get('series'):
            print("  ❌ Nenhum arquivo de fechamento encontrado")
            return

    print(f"  ✓ {len(entries)} arquivos encontrados")

    by_iso = {}
    for entry in entries:
        by_iso.setdefault(entry['iso'], []).append(entry)
    ordered_isos = sorted(by_iso)
    if ordered_isos:
        first_dt = date.fromisoformat(ordered_isos[0])
        last_dt = date.fromisoformat(ordered_isos[-1])
        print("\n  📅 Período disponível:")
        print(f"     De: {first_dt.strftime('%d/%m/%Y')}")
        print(f"     Até: {last_dt.strftime('%d/%m/%Y')}")
        print(f"     Total: {len(ordered_isos)} pregões")

    # Configurações (sempre todos os vencimentos)
    filter_type, filter_value = 'all', None
    strike_min, strike_max = ask_strike_range()
    range_key = f"{strike_min}-{strike_max}"

    print("\n" + "=" * 65)
    print("  PROCESSANDO TODOS OS DADOS")
    print("=" * 65)

    vencimentos_processados = set()
    raw_sessions = {}
    historical_spots = build_manual_spot_map(SPOT_HISTORY_FILE)
    for iso_date in ordered_isos:
        dt = date.fromisoformat(iso_date)
        print(f"\n  📅 {dt.strftime('%d/%m/%Y')}")
        for entry in by_iso[iso_date]:
            fname = entry['filename']
            vencimento = extract_expiry_label(fname) or fname
            records = read_fechamento_iv(entry['path'], session_date=iso_date)
            stats = calc_iv_stats(records, strike_min, strike_max)
            if stats is None:
                continue

            # Guarda a cadeia convertida para o painel de termo e prêmios.
            if reference_date is None or iso_date <= reference_date.isoformat():
                term_records = _quality_records_for_term(records)
                t_term = _expiry_t_years(vencimento, iso_date)
                exp_iso_term = expiry_label_to_iso_nearest(vencimento, dt)
                if term_records and t_term:
                    term_metrics = volatility_term.compute_expiry_metrics(
                        term_records, forward=None, t_years=t_term,
                        spot=historical_spots.get(iso_date),
                    )
                    atm_iv = term_metrics.get('atm_iv')
                    stats['atm_iv_decimal'] = atm_iv
                    raw_sessions.setdefault(iso_date, []).append({
                        'label': vencimento,
                        'expiry_date': exp_iso_term,
                        't_years': t_term,
                        'records': term_records,
                        'atm_iv': atm_iv,
                    })

            update_versioned_history(
                store,
                iso_date,
                range_key,
                METHOD,
                vencimento,
                stats,
                strike_range=(strike_min, strike_max),
            )
            # Compatibilidade com o layout legado (chaves dia/mês); só persiste
            # em arquivo legado customizado, nunca sobrescrevendo a origem padrão.
            update_history(history, entry['legacy_label'], vencimento, stats)
            vencimentos_processados.add(vencimento)
            call_str = f"{stats['call_iv_mean']:.2f}" if stats['call_iv_mean'] is not None else "N/A"
            put_str = f"{stats['put_iv_mean']:.2f}" if stats['put_iv_mean'] is not None else "N/A"
            skew_str = f"{stats['skew']:.2f}" if stats['skew'] is not None else "N/A"
            coverage_str = f"{stats.get('coverage_pct', 0):.1f}%"
            print(
                f"     ✓ {vencimento}: Call={call_str}%, Put={put_str}%, "
                f"Skew={skew_str}%, Pares={stats['paired_count']}/{stats['count']} ({coverage_str})"
            )

    save_versioned_history(store, versioned_path, legacy_path)
    print(f"\n  💾 Histórico versionado salvo: {versioned_path}")
    # O arquivo legado padrão do repositório é preservado como cópia auditável.
    try:
        is_default_legacy = os.path.abspath(legacy_path) == os.path.abspath(DEFAULT_HISTORY_FILE)
    except Exception:
        is_default_legacy = False
    if not is_default_legacy:
        save_history(history, legacy_path)
        print(f"  💾 Histórico legado compatível salvo: {legacy_path}")
    else:
        print("  🔒 Histórico legado padrão preservado sem alterações")
    print(f"  📊 Vencimentos processados nesta execução: {len(vencimentos_processados)}")

    # A série exibida é a da faixa/método selecionados, apenas em datas <= ref.
    series = (
        store.get('series', {})
        .get(METHOD, {})
        .get(range_key, {})
        .get('sessions', {})
    )
    all_history_dates = []
    for iso_date in sorted(series):
        if reference_date is not None and iso_date > reference_date.isoformat():
            continue
        all_history_dates.append({'date': iso_date})

    latest_collected = None
    for iso_date in sorted(series):
        if reference_date is not None and iso_date > reference_date.isoformat():
            continue
        collected = series[iso_date].get('collected_at')
        if collected and (latest_collected is None or str(collected) > str(latest_collected)):
            latest_collected = str(collected)

    print("\n  📝 Gerando HTML interativo...")
    print(f"     📊 Gerando visualização com {len(all_history_dates)} pregões da faixa {range_key}")

    term_panel = build_volatility_term_panel(
        raw_sessions,
        series,
        SPOT_HISTORY_FILE,
        reference_date=reference_date,
    )

    html = generate_html(
        store,
        all_history_dates,
        filter_type,
        filter_value,
        (strike_min, strike_max),
        method=METHOD,
        collected_at=latest_collected,
        reference_date=reference_date,
        range_key=range_key,
        term_panel=term_panel,
    )

    output_dir = os.path.dirname(os.path.abspath(output_file))
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(html)

    print(f"  ✅ HTML gerado: {output_file}")
    print("\n" + "=" * 65)
    print("  CONCLUÍDO ✅")
    print("=" * 65)


if __name__ == '__main__':
    main()
