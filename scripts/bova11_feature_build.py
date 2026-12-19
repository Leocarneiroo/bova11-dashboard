#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Monta a tabela de features por sessão (uma linha por pregão) a partir de:

  - data/  (cadeias de opções B3: IV, gregas, OI, volume, bid/ask)
  - fechamentos do BOVA11 (yfinance, cache em CSV)

A leitura da cadeia passa pelo leitor unificado em bova11_ingest.py:
família/identidade/duplicatas/volume/liquidez/cobertura são resolvidos por
contrato; ausências permanecem None e não viram zero.

Saída: arquivo versionado (por padrão history/bova11_features_<ano>_v2.csv),
nunca sobrescrevendo o cache legado history/bova11_features_2026.csv.

Uso:
  python3 scripts/bova11_feature_build.py
  python3 scripts/bova11_feature_build.py --output /caminho/base.csv
"""

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import sys

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_shared import (  # noqa: E402
    bs_charm_delta,
    bs_theta_per_day,
    bs_vanna,
    bs_vega,
    calc_gex_components,
    calc_dex_components,
    calc_vex_components,
    calc_tex_components,
    expiry_label_to_iso_nearest,
    tag_to_iso_nearest,
)
from bova11_exposures import (  # noqa: E402
    DEFAULT_RISK_FREE_RATE,
    EXPOSURE_VERSION as EXPOSURE_UNITS_VERSION,
    LEGACY_EXPOSURE_VERSION,
)
from bova11_expiry_family import finite_number  # noqa: E402
from bova11_ingest import (  # noqa: E402
    MAX_REL_SPREAD,
    ingest_session,
)
from bova11_skew_history import (  # noqa: E402
    extract_date_from_filename,
    is_primary_fechamento_file,
)

DATA_DIR = os.path.join(_ROOT, 'data')
OUT = os.path.join(_ROOT, 'history', 'bova11_features_2026.csv')
PRICES = '/tmp/bova11_daily.csv'
FEATURE_VERSION = 'frente01_v2'

MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}
MESES_NOME = {1: 'jan', 2: 'fev', 3: 'mar', 4: 'abr', 5: 'mai', 6: 'jun',
              7: 'jul', 8: 'ago', 9: 'set', 10: 'out', 11: 'nov', 12: 'dez'}


def _finite(value):
    return finite_number(value)


def _known_nonneg(value):
    number = finite_number(value)
    if number is None or number < 0:
        return None
    return number


# ─────────────────────────────────────────────────────────────────────────────
# PREÇOS
# ─────────────────────────────────────────────────────────────────────────────

def load_prices(path):
    import pandas as pd

    df = pd.read_csv(path, header=[0, 1], index_col=0, parse_dates=True)
    df.columns = [c[0] for c in df.columns]
    return df.dropna(subset=['Close'])


def _rsi_14(close, i):
    """RSI simples de 14 variações: alta pura 100, queda pura 0, flat 50."""
    if i < 14:
        return None
    window = close.iloc[i - 14:i + 1]
    changes = window.diff().dropna()
    if len(changes) < 14:
        return None
    up = float(changes.clip(lower=0).mean())
    dn = float((-changes.clip(upper=0)).mean())
    if up == 0.0 and dn == 0.0:
        return 50.0
    if dn == 0.0:
        return 100.0
    if up == 0.0:
        return 0.0
    return float(100.0 - 100.0 / (1.0 + up / dn))


def price_features(df, i):
    """Features de preço do dia na posição i (sem olhar o futuro)."""
    close = df['Close']
    ret = close.pct_change()
    out = {'spot': float(close.iloc[i])}
    if i > 0:
        prev = _finite(close.iloc[i - 1])
        cur_ret = _finite(ret.iloc[i])
        out['ret_1d'] = cur_ret if prev else None
    else:
        out['ret_1d'] = None
    for n in (5, 20):
        if i >= n:
            now = _finite(close.iloc[i])
            before = _finite(close.iloc[i - n])
            window_close = close.iloc[i - n + 1:i + 1]
            window_ret = ret.iloc[i - n + 1:i + 1]
            if now is not None and before:
                out['ret_%dd' % n] = float(now / before - 1)
            else:
                out['ret_%dd' % n] = None
            std = _finite(window_ret.std())
            out['rv_%dd' % n] = (
                float(std * (252 ** 0.5)) if std is not None else None
            )
            ma = _finite(window_close.mean())
            out['dist_ma%d' % n] = (
                float(now / ma - 1) if now is not None and ma else None
            )
        else:
            out['ret_%dd' % n] = None
            out['rv_%dd' % n] = None
            out['dist_ma%d' % n] = None

    out['rsi_14'] = _rsi_14(close, i)

    if i > 0:
        prev = _finite(close.iloc[i - 1])
        open_val = _finite(df['Open'].iloc[i])
        high = _finite(df['High'].iloc[i])
        low = _finite(df['Low'].iloc[i])
        out['gap'] = (
            float(open_val / prev - 1) if prev and open_val is not None else None
        )
        out['range_intraday'] = (
            float((high - low) / prev)
            if prev and high is not None and low is not None
            else None
        )
    else:
        out['gap'] = None
        out['range_intraday'] = None
    out['vol_ratio'] = None
    if i >= 20:
        v = df['Volume']
        base = _finite(v.iloc[i - 20:i].mean())
        current = _finite(v.iloc[i])
        out['vol_ratio'] = (
            float(current / base) if base and current is not None else None
        )
    return out


# ─────────────────────────────────────────────────────────────────────────────
# CADEIA DE OPÇÕES
# ─────────────────────────────────────────────────────────────────────────────

def expiry_date(label, session):
    iso = expiry_label_to_iso_nearest(label, session)
    return dt.date.fromisoformat(iso) if iso else None


def reliable_iv_value(record, side):
    """IV observada com liquidez/qualidade; imputada/estimada nunca entra."""
    if record.get(f'{side}_iv_imputed') or record.get(f'{side}_iv_observed') is False:
        return None
    origin = str(record.get(f'{side}_iv_origin') or '').lower()
    if origin in ('imputed', 'interpolated', 'estimated', 'previous_surface'):
        return None
    source = str(record.get(f'{side}_iv_source') or '').upper()
    if source in ('IMPUTED', 'INTERPOLATED', 'PREVIOUS_SURFACE', 'ESTIMATED'):
        return None
    flag_key = f'{side}_iv_reliable'
    if flag_key in record:
        if not record.get(flag_key):
            return None
        iv = _finite(record.get(f'{side}_iv'))
        return iv if iv is not None and iv > 0 else None
    # Registros legados sem flags explícitas: não inventar filtro.
    iv = _finite(record.get(f'{side}_iv'))
    return iv if iv is not None and iv > 0 else None


def max_pain(records):
    """Strike que minimiza dor total; OI desconhecido torna o cálculo indisponível."""
    pts = []
    for r in records:
        coi = _known_nonneg(r.get('call_oi'))
        poi = _known_nonneg(r.get('put_oi'))
        if coi is None or poi is None:
            return None
        strike = _finite(r.get('strike'))
        if strike is None or strike <= 0:
            return None
        pts.append((strike, coi, poi))
    pts = [p for p in pts if p[1] or p[2]]
    if not pts:
        return None
    strikes = sorted({p[0] for p in pts})
    best, best_val = None, None
    for k in strikes:
        val = 0.0
        for s, coi, poi in pts:
            if s < k:
                val += coi * (k - s)
            elif s > k:
                val += poi * (s - k)
        if best_val is None or val < best_val:
            best, best_val = k, val
    return best


def atm_iv(records, spot):
    """(call_atm, put_atm) por interpolação linear usando só IVs confiáveis."""
    def interp(side):
        pts = sorted(
            (r['strike'], value)
            for r in records
            if (value := reliable_iv_value(r, side)) is not None
            and _finite(r.get('strike')) is not None
        )
        if not pts:
            return None
        for k, v in pts:
            if abs(k - spot) < 1e-9:
                return v
        lo = [p for p in pts if p[0] < spot]
        hi = [p for p in pts if p[0] > spot]
        if lo and hi:
            (k0, v0), (k1, v1) = lo[-1], hi[0]
            return v0 + (v1 - v0) * (spot - k0) / (k1 - k0) if k1 > k0 else v0
        # Sem strikes confiáveis dos dois lados do spot não há IV pareada.
        return None

    return interp('call'), interp('put')


def range_iv(records, lo, hi):
    calls = [
        value for r in records
        if lo <= (_finite(r.get('strike')) or -1) <= hi
        and (value := reliable_iv_value(r, 'call')) is not None
    ]
    puts = [
        value for r in records
        if lo <= (_finite(r.get('strike')) or -1) <= hi
        and (value := reliable_iv_value(r, 'put')) is not None
    ]
    c = sum(calls) / len(calls) if calls else None
    p = sum(puts) / len(puts) if puts else None
    return c, p


RANGES = [
    ('140_180', lambda s: (140, 180)),
    ('148_188', lambda s: (148, 188)),
    ('pm5pct', lambda s: (s * 0.95, s * 1.05)),
    ('pm10pct', lambda s: (s * 0.90, s * 1.10)),
    ('atm_2', None),  # tratado à parte: 2 strikes de cada lado
]


def _leg_totals(records, call_key, put_key):
    call_values = [_known_nonneg(r.get(call_key)) for r in records]
    put_values = [_known_nonneg(r.get(put_key)) for r in records]
    call_complete = bool(records) and all(v is not None for v in call_values)
    put_complete = bool(records) and all(v is not None for v in put_values)
    call_vals = [v for v in call_values if v is not None]
    put_vals = [v for v in put_values if v is not None]
    call_partial = sum(call_vals) if call_vals else None
    put_partial = sum(put_vals) if put_vals else None
    partials = [v for v in (call_partial, put_partial) if v is not None]
    total_partial = sum(partials) if partials else None
    return {
        'call': call_partial if call_complete else None,
        'put': put_partial if put_complete else None,
        'call_partial': call_partial,
        'put_partial': put_partial,
        'total': (
            call_partial + put_partial
            if call_complete and put_complete else None
        ),
        'total_partial': total_partial,
        'complete': call_complete and put_complete,
    }


def _side_contribution(record, side, metric, spot):
    oi = _known_nonneg(record.get(f'{side}_oi'))
    if oi is None:
        return None
    if oi == 0:
        return 0.0
    if metric == 'gex':
        gamma = _finite(record.get(f'{side}_gamma'))
        if gamma is None or gamma < 0:
            return None
        if side == 'call':
            return calc_gex_components(gamma, None, oi, 0, spot)[0]
        return calc_gex_components(None, gamma, 0, oi, spot)[1]
    if metric == 'dex':
        delta = _finite(record.get(f'{side}_delta'))
        if delta is None:
            return None
        if side == 'call':
            return calc_dex_components(delta, None, oi, 0, spot)[0]
        return calc_dex_components(None, delta, 0, oi, spot)[1]
    if metric == 'vex':
        vega = _finite(record.get(f'{side}_vega'))
        if vega is None:
            return None
        if side == 'call':
            return calc_vex_components(vega, None, oi, 0)[0]
        return calc_vex_components(None, vega, 0, oi)[1]
    if metric == 'tex':
        theta = _finite(record.get(f'{side}_theta'))
        if theta is None:
            return None
        if side == 'call':
            return calc_tex_components(theta, None, oi, 0)[0]
        return calc_tex_components(None, theta, 0, oi)[1]
    raise ValueError(f'métrica desconhecida: {metric}')


def exposure_metrics(records, spot, metric):
    """Retorna net completo (ou None), parcial rotulado e cobertura por OI."""
    if not records:
        return {'net': None, 'partial': None, 'coverage': None}
    oi_known_all = True
    complete = True
    observed_oi = 0.0
    covered_oi = 0.0
    partial = 0.0
    has_contribution = False
    for record in records:
        for side in ('call', 'put'):
            raw_oi = record.get(f'{side}_oi')
            oi = _known_nonneg(raw_oi)
            if oi is None:
                oi_known_all = False
                complete = False
                continue
            observed_oi += oi
            contribution = _side_contribution(record, side, metric, spot)
            if contribution is None:
                complete = False
            else:
                covered_oi += oi
                partial += contribution
                has_contribution = True
    if not oi_known_all:
        coverage = 0.0
    elif observed_oi > 0:
        coverage = covered_oi / observed_oi
    else:
        coverage = 1.0 if complete else 0.0
    partial_value = partial if has_contribution else None
    return {
        'net': partial_value if complete else None,
        'partial': partial_value,
        'coverage': coverage,
    }


def _leg_coverage(records, predicate):
    legs = 0
    hits = 0
    for record in records:
        for side in ('call', 'put'):
            legs += 1
            if predicate(record, side):
                hits += 1
    return hits / legs if legs else None


def _iv_coverage(records):
    if not records:
        return None
    all_oi_known = True
    observed_oi = 0.0
    covered_oi = 0.0
    legs = 0
    valid_legs = 0
    for record in records:
        for side in ('call', 'put'):
            legs += 1
            oi = _known_nonneg(record.get(f'{side}_oi'))
            if oi is None:
                all_oi_known = False
                continue
            observed_oi += oi
            if reliable_iv_value(record, side) is not None:
                covered_oi += oi
                valid_legs += 1
    if not all_oi_known:
        return 0.0
    if observed_oi > 0:
        return covered_oi / observed_oi
    return valid_legs / legs if legs else None


def _spread_median(records):
    from statistics import median as _median

    values = []
    for record in records:
        for side in ('call', 'put'):
            if not record.get(f'{side}_quote_valid'):
                continue
            value = _finite(record.get(f'{side}_spread_rel'))
            if value is not None:
                values.append(value)
    return float(_median(values)) if values else None


CANONICAL_EXPOSURE_METRICS = (
    'gex_brl_per_pct', 'dex_shares', 'dex_brl', 'vanna_per_pp',
    'vega_brl_per_pp', 'tex_brl_per_day', 'cex_shares_per_day',
)


def _canonical_contrib(record, side, metric, spot, t_years, rate=0.0, q=0.0):
    oi = _known_nonneg(record.get(f'{side}_oi'))
    if oi is None:
        return None
    if oi == 0:
        return 0.0
    strike = _finite(record.get('strike'))
    iv = reliable_iv_value(record, side)
    sigma = iv / 100.0 if iv is not None and iv > 0 else None
    if metric == 'gex_brl_per_pct':
        gamma = _finite(record.get(f'{side}_gamma'))
        return oi * gamma * spot * spot * 0.01 if gamma is not None and gamma >= 0 else None
    if metric == 'dex_shares':
        delta = _finite(record.get(f'{side}_delta'))
        return oi * delta if delta is not None else None
    if metric == 'dex_brl':
        delta = _finite(record.get(f'{side}_delta'))
        return oi * delta * spot if delta is not None else None
    if not strike or strike <= 0 or sigma is None or not t_years or t_years <= 0:
        return None
    if metric == 'tex_brl_per_day':
        theta = bs_theta_per_day(spot, strike, sigma, t_years, side, rate, q)
        return oi * theta if theta is not None else None
    if metric == 'vanna_per_pp':
        value = bs_vanna(spot, strike, sigma, t_years, rate, q)
        return oi * value * 0.01 if value is not None else None
    if metric == 'vega_brl_per_pp':
        value = bs_vega(spot, strike, sigma, t_years, rate, q)
        return oi * value * 0.01 if value is not None else None
    if metric == 'cex_shares_per_day':
        value = bs_charm_delta(spot, strike, sigma, t_years, rate, q, option_type=side)
        return oi * value / 365.0 if value is not None else None
    return None


def canonical_exposure_metrics(records, spot, t_years, rate=0.0, q=0.0):
    """Carteira call +1 / put −1. O legado (gex/dex/vex/tex) permanece."""
    result = {}
    for metric in CANONICAL_EXPOSURE_METRICS:
        observed_oi = 0.0
        covered_oi = 0.0
        partial = 0.0
        has_valid = False
        complete = True
        oi_known_all = True
        for record in records:
            for side in ('call', 'put'):
                oi = _known_nonneg(record.get(f'{side}_oi'))
                if oi is None:
                    oi_known_all = False
                    complete = False
                    continue
                observed_oi += oi
                value = _canonical_contrib(record, side, metric, spot, t_years, rate, q)
                if value is None:
                    complete = False
                else:
                    covered_oi += oi
                    partial += value if side == "call" else -value
                    has_valid = True
        if not oi_known_all:
            coverage = None
        elif observed_oi > 0:
            coverage = covered_oi / observed_oi
        else:
            coverage = 1.0 if complete else 0.0
        result[metric] = {
            'net': partial if complete else None,
            'partial': partial if has_valid else None,
            'coverage': coverage,
            'covered_oi': covered_oi,
            'observed_oi': observed_oi if oi_known_all else None,
            'complete': bool(complete and oi_known_all),
            'oi_known_all': oi_known_all,
        }
    return result


def build_session(session, fnames, spot, data_dir=None, max_rel_spread=None):
    session_date = session.date() if isinstance(session, dt.datetime) else session
    spot = float(spot)
    use_data_dir = data_dir or DATA_DIR
    ingested = ingest_session(
        session_date,
        fnames,
        data_dir=use_data_dir,
        max_rel_spread=MAX_REL_SPREAD if max_rel_spread is None else max_rel_spread,
    )
    diagnostics = ingested['diagnostics']
    per_expiry = []
    iv_calls = []
    iv_puts = []

    for entry in ingested['expiries']:
        records = entry['records']
        if not records:
            continue
        oi_totals = _leg_totals(records, 'call_oi', 'put_oi')
        vol_totals = _leg_totals(records, 'call_volume', 'put_volume')
        exposures = {
            metric: exposure_metrics(records, spot, metric)
            for metric in ('gex', 'dex', 'vex', 'tex')
        }
        mp = max_pain(records)
        ca, pa = atm_iv(records, spot)
        canonical = canonical_exposure_metrics(records, spot, entry['T'], rate=DEFAULT_RISK_FREE_RATE)
        per_expiry.append({
            'label': entry['label'],
            'exp_date': entry['exp_date'],
            'exp_type': entry['exp_type'],
            'T': entry['T'],
            'canonical_exposures': canonical,
            'mp': mp,
            'call_atm': ca,
            'put_atm': pa,
            'spot_gex': exposures['gex']['net'],
            'records': records,
            'oi_total': oi_totals['total'],
            'oi_total_partial': oi_totals['total_partial'],
            'oi_call': oi_totals['call'],
            'oi_put': oi_totals['put'],
            'gex': exposures['gex']['net'],
            'dex': exposures['dex']['net'],
            'vex': exposures['vex']['net'],
            'tex': exposures['tex']['net'],
            'exposures': exposures,
            'vol_total': vol_totals['total'],
            'vol_total_partial': vol_totals['total_partial'],
        })
        for record in records:
            for side, target in (('call', iv_calls), ('put', iv_puts)):
                value = reliable_iv_value(record, side)
                if value is not None:
                    target.append(value)

    if not per_expiry:
        return None

    all_rows = [r for e in per_expiry for r in e['records']]
    oi_totals = _leg_totals(all_rows, 'call_oi', 'put_oi')
    vol_totals = _leg_totals(all_rows, 'call_volume', 'put_volume')
    exposures = {
        metric: exposure_metrics(all_rows, spot, metric)
        for metric in ('gex', 'dex', 'vex', 'tex')
    }
    canonical_metrics = {}
    for metric in CANONICAL_EXPOSURE_METRICS:
        net_sum = 0.0
        partial_sum = 0.0
        has_partial = False
        complete = True
        oi_known_all = True
        observed_oi = 0.0
        covered_oi = 0.0
        for expiry in per_expiry:
            value = expiry.get('canonical_exposures', {}).get(metric)
            if not value:
                complete = False
                oi_known_all = False
                continue
            if not value.get('oi_known_all'):
                oi_known_all = False
                complete = False
            if value.get('observed_oi') is not None:
                observed_oi += value['observed_oi']
                covered_oi += value.get('covered_oi') or 0.0
            if value.get('net') is None:
                complete = False
            else:
                net_sum += value['net']
            if value.get('partial') is not None:
                partial_sum += value['partial']
                has_partial = True
        if not oi_known_all:
            coverage = None
        elif observed_oi > 0:
            coverage = covered_oi / observed_oi
        else:
            coverage = 1.0 if complete else 0.0
        canonical_metrics[metric] = {
            'net': net_sum if complete else None,
            'partial': partial_sum if has_partial else None,
            'coverage': coverage,
        }

    legs = len(all_rows) * 2
    known_oi_legs = sum(
        1 for r in all_rows for side in ('call', 'put')
        if _known_nonneg(r.get(f'{side}_oi')) is not None
    )
    known_vol_legs = sum(
        1 for r in all_rows for side in ('call', 'put')
        if _known_nonneg(r.get(f'{side}_volume')) is not None
    )

    f = {'date': session_date.isoformat()}
    for metric in ('gex', 'dex', 'vex', 'tex'):
        f[metric] = exposures[metric]['net']
        f[f'{metric}_partial'] = exposures[metric]['partial']
        f[f'{metric}_coverage'] = exposures[metric]['coverage']
    for metric in CANONICAL_EXPOSURE_METRICS:
        f[metric] = canonical_metrics[metric]['net']
        f[f'{metric}_partial'] = canonical_metrics[metric]['partial']
        f[f'{metric}_coverage'] = canonical_metrics[metric]['coverage']
    f['exposure_units_version'] = EXPOSURE_UNITS_VERSION
    f['legacy_exposure_version'] = LEGACY_EXPOSURE_VERSION
    f['legacy_exposure_columns'] = 'gex_dex_vex_tex_legacy_v1'
    f['oi_call'] = oi_totals['call']
    f['oi_put'] = oi_totals['put']
    f['oi_total'] = oi_totals['total']
    f['oi_total_partial'] = oi_totals['total_partial']
    f['oi_known_value'] = oi_totals['total_partial']
    f['oi_coverage'] = known_oi_legs / legs if legs else None
    f['oi_count_coverage'] = known_oi_legs / legs if legs else None
    f['oi_known_legs'] = known_oi_legs
    f['oi_legs'] = legs
    f['oi_unknown_legs'] = legs - known_oi_legs
    f['oi_complete'] = bool(oi_totals['complete'])
    f['pcr_oi'] = (
        oi_totals['put'] / oi_totals['call']
        if oi_totals['complete'] and oi_totals['call'] else None
    )
    f['vol_call'] = vol_totals['call']
    f['vol_put'] = vol_totals['put']
    f['vol_total'] = vol_totals['total']
    f['vol_total_partial'] = vol_totals['total_partial']
    f['vol_coverage'] = known_vol_legs / legs if legs else None
    f['vol_complete'] = bool(vol_totals['complete'])
    f['pcr_vol'] = (
        vol_totals['put'] / vol_totals['call']
        if vol_totals['complete'] and vol_totals['call'] else None
    )
    iv_all = iv_calls + iv_puts
    f['iv_mean'] = sum(iv_all) / len(iv_all) if iv_all else None
    f['n_exp'] = len(per_expiry)
    f['n_rows'] = len(all_rows)
    f['n_legs'] = legs
    f['duplicates_removed'] = diagnostics.get('duplicates_removed', 0)
    f['duplicate_conflicts'] = diagnostics.get('duplicate_conflicts', 0)
    f['records_rejected'] = diagnostics.get('rows_rejected', 0)
    f['files_rejected'] = diagnostics.get('files_rejected', 0)

    # frente
    front = min(per_expiry, key=lambda e: e['T'])
    f['front_T'] = front['T']
    f['front_gex'] = front['gex']
    f['front_gex_coverage'] = front['exposures']['gex']['coverage']
    f['front_oi'] = front['oi_total']
    f['front_call_atm'] = front['call_atm']
    f['front_put_atm'] = front['put_atm']
    f['front_skew'] = (
        front['put_atm'] - front['call_atm']
        if front['call_atm'] is not None and front['put_atm'] is not None else None
    )
    f['front_iv'] = (
        (front['call_atm'] + front['put_atm']) / 2
        if front['call_atm'] is not None and front['put_atm'] is not None else None
    )
    f['front_mp'] = front['mp']
    f['front_dist_mp'] = (
        (spot - front['mp']) / spot
        if front['mp'] is not None and spot else None
    )

    # term structure: frente vs vencimento mais longo
    longs = [
        e for e in per_expiry
        if e['call_atm'] is not None and e['put_atm'] is not None
    ]
    if len(longs) >= 2:
        a = min(longs, key=lambda e: e['T'])
        b = max(longs, key=lambda e: e['T'])
        f['term_slope'] = (
            (a['call_atm'] + a['put_atm']) / 2
            - (b['call_atm'] + b['put_atm']) / 2
        )
    else:
        f['term_slope'] = None

    # max pain agregado (todos os vencimentos)
    mp = max_pain(all_rows)
    f['max_pain'] = mp
    f['dist_mp'] = (spot - mp) / spot if mp is not None and spot else None

    # strike com maior OI (só quando todo o OI é conhecido)
    all_oi_known = bool(all_rows) and all(
        _known_nonneg(r.get(f'{side}_oi')) is not None
        for r in all_rows for side in ('call', 'put')
    )
    if all_oi_known:
        tot = {}
        for r in all_rows:
            strike = r.get('strike')
            tot[strike] = tot.get(strike, 0.0) + (
                _known_nonneg(r.get('call_oi')) or 0.0
            ) + (_known_nonneg(r.get('put_oi')) or 0.0)
        total = sum(tot.values())
        if total > 0:
            top = max(tot, key=tot.get)
            f['top_oi_strike'] = top
            f['dist_top_oi'] = (spot - top) / spot
            f['oi_concentration'] = tot[top] / total
        else:
            f['top_oi_strike'] = f['dist_top_oi'] = f['oi_concentration'] = None
    else:
        f['top_oi_strike'] = f['dist_top_oi'] = f['oi_concentration'] = None

    # IV por range (só pontos confiáveis)
    for name, fn in RANGES:
        if fn is None:
            continue
        lo, hi = fn(spot)
        calls, puts = [], []
        for e in per_expiry:
            c, p = range_iv(e['records'], lo, hi)
            if c is not None:
                calls.append(c)
            if p is not None:
                puts.append(p)
        cm = sum(calls) / len(calls) if calls else None
        pm = sum(puts) / len(puts) if puts else None
        f['iv_%s' % name] = (cm + pm) / 2 if cm is not None and pm is not None else None
        f['skew_%s' % name] = (pm - cm) if cm is not None and pm is not None else None

    # ATM simples (média entre vencimentos)
    atms = [
        (e['call_atm'], e['put_atm']) for e in per_expiry
        if e['call_atm'] is not None and e['put_atm'] is not None
    ]
    if atms:
        f['iv_atm'] = sum(c + p for c, p in atms) / (2 * len(atms))
        f['skew_atm'] = sum(p - c for c, p in atms) / len(atms)
    else:
        f['iv_atm'] = f['skew_atm'] = None

    # skew ±2 strikes ao redor do spot
    skews2 = []
    for e in per_expiry:
        recs = sorted(e['records'], key=lambda r: r['strike'])
        if not recs:
            continue
        pos = min(range(len(recs)), key=lambda i: abs(recs[i]['strike'] - spot))
        win = recs[max(0, pos - 2):pos + 3]
        cs = [
            value for r in win
            if (value := reliable_iv_value(r, 'call')) is not None
        ]
        ps = [
            value for r in win
            if (value := reliable_iv_value(r, 'put')) is not None
        ]
        if cs and ps:
            skews2.append(sum(ps) / len(ps) - sum(cs) / len(cs))
    f['skew_atm_2'] = sum(skews2) / len(skews2) if skews2 else None

    # liquidez / spread e cobertura
    spreads = []
    spreads_rel = []
    for e in per_expiry:
        recs = sorted(e['records'], key=lambda r: r['strike'])
        if not recs:
            continue
        r = min(recs, key=lambda x: abs(x['strike'] - spot))
        for side in ('call', 'put'):
            if not r.get(f'{side}_quote_valid'):
                continue
            bid = _finite(r.get(f'{side}_bid'))
            over_ask = _finite(r.get(f'{side}_spread_over_ask'))
            rel = _finite(r.get(f'{side}_spread_rel'))
            if bid is not None and bid > 0 and over_ask is not None:
                spreads.append(over_ask)
            if rel is not None:
                spreads_rel.append(rel)
    f['spread_atm'] = sum(spreads) / len(spreads) if spreads else None
    f['spread_atm_rel'] = (
        sum(spreads_rel) / len(spreads_rel) if spreads_rel else None
    )
    f['spread_median'] = _spread_median(all_rows)
    f['quote_coverage'] = _leg_coverage(
        all_rows, lambda r, s: bool(r.get(f'{s}_quote_valid'))
    )
    f['liquidity_coverage'] = _leg_coverage(
        all_rows, lambda r, s: bool(r.get(f'{s}_liquid'))
    )
    f['iv_coverage'] = _iv_coverage(all_rows)
    f['price_age_coverage'] = _leg_coverage(
        all_rows, lambda r, s: _finite(r.get(f'{s}_price_age_days')) is not None
    )
    f['xlsx_origin_coverage'] = _leg_coverage(
        all_rows, lambda r, s: r.get(f'{s}_price_origin') == 'XLSX'
    )
    ages = [
        _finite(r.get(f'{side}_price_age_days'))
        for r in all_rows for side in ('call', 'put')
        if _finite(r.get(f'{side}_price_age_days')) is not None
    ]
    f['price_age_max_days'] = max(ages) if ages else None

    return f


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def _file_sha256(path):
    digest = hashlib.sha256()
    try:
        with open(path, 'rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def resolve_output_path(out_path=None, year=None, legacy_cache=OUT, overwrite=False):
    """Resolve saída versionada; recusa o cache legado e evita sobrescrita."""
    if out_path:
        target = os.path.abspath(os.fspath(out_path))
    else:
        use_year = year or dt.date.today().year
        target = os.path.abspath(os.path.join(
            _ROOT, 'history', f'bova11_features_{use_year}_v2.csv'
        ))
    legacy = os.path.abspath(os.fspath(legacy_cache))
    if target == legacy:
        raise ValueError(
            'recusa sobrescrever o cache legado; informe uma saída versionada'
        )
    if os.path.exists(target) and not overwrite:
        stem, ext = os.path.splitext(target)
        stamp = dt.datetime.now().strftime('%Y%m%dT%H%M%S')
        candidate = f'{stem}_{stamp}{ext}'
        counter = 1
        while os.path.exists(candidate):
            candidate = f'{stem}_{stamp}_{counter}{ext}'
            counter += 1
        target = candidate
    return target


def build(data_dir=None, prices_path=None, out_path=None, overwrite=False,
          max_rel_spread=None):
    use_data_dir = data_dir or DATA_DIR
    use_prices = prices_path or PRICES
    prices = load_prices(use_prices)

    files_by_date = {}
    for fname in os.listdir(use_data_dir):
        if not is_primary_fechamento_file(fname):
            continue
        dia, mes, _ = extract_date_from_filename(fname)
        if not dia or mes not in MESES:
            continue
        path = os.path.join(use_data_dir, fname)
        reference = dt.datetime.fromtimestamp(os.path.getmtime(path)).date()
        iso = tag_to_iso_nearest(f'{int(dia)}{mes}', reference)
        if not iso:
            continue
        d = dt.date.fromisoformat(iso)
        files_by_date.setdefault(d, []).append(fname)

    rows = []
    idx = prices.index
    pos = {ts.date(): i for i, ts in enumerate(idx)}
    for d in sorted(files_by_date):
        if d not in pos:
            continue
        i = pos[d]
        spot = float(prices['Close'].iloc[i])
        feats = build_session(
            d,
            files_by_date[d],
            spot,
            data_dir=use_data_dir,
            max_rel_spread=max_rel_spread,
        )
        if not feats:
            continue
        pf = price_features(prices, i)
        if pf:
            feats.update(pf)

        # alvo: retorno do pregão seguinte
        if i + 1 < len(idx):
            nxt = float(prices['Close'].iloc[i + 1])
            feats['next_ret'] = nxt / spot - 1
            feats['next_up'] = int(nxt > spot)
        else:
            feats['next_ret'] = None
            feats['next_up'] = None
        feats['feature_version'] = FEATURE_VERSION
        rows.append(feats)

    # variações dia a dia
    for key in ('oi_total', 'gex', 'dex', 'skew_atm', 'iv_atm', 'iv_mean'):
        prev = None
        for r in rows:
            cur = r.get(key)
            r['d_' + key] = (
                (cur - prev) if (cur is not None and prev is not None) else None
            )
            prev = cur if cur is not None else prev

    cols = ['date']
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)

    years = [int(str(r.get('date'))[:4]) for r in rows if r.get('date')]
    target = resolve_output_path(
        out_path=out_path,
        year=max(years) if years else None,
        overwrite=overwrite,
    )
    os.makedirs(os.path.dirname(target) or '.', exist_ok=True)
    with open(target, 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in cols})

    selected_files = sorted(
        fname for files in files_by_date.values() for fname in files
    )
    manifest = {
        'schema_version': FEATURE_VERSION,
        'exposure_units_version': EXPOSURE_UNITS_VERSION,
        'legacy_exposure_version': LEGACY_EXPOSURE_VERSION,
        'legacy_columns': ['gex', 'dex', 'vex', 'tex'],
        'canonical_columns': list(CANONICAL_EXPOSURE_METRICS),
        'vex_legacy_note': 'coluna histórica: VEX legado usa vega do CSV no feature_build; não é vanna',
        'generated_at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
        'output': os.path.basename(target),
        'rows': len(rows),
        'columns': cols,
        'sessions': [r.get('date') for r in rows],
        'max_rel_spread': (
            MAX_REL_SPREAD if max_rel_spread is None else float(max_rel_spread)
        ),
        'data_dir': os.path.abspath(use_data_dir),
        'prices_path': os.path.abspath(use_prices),
        'inputs': {
            fname: _file_sha256(os.path.join(use_data_dir, fname))
            for fname in selected_files
        },
    }
    with open(target + '.manifest.json', 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print('%d sessões -> %s (%d colunas)' % (len(rows), target, len(cols)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        '--rebuild', action='store_true',
        help='compatibilidade; sempre gera uma base versionada nova',
    )
    ap.add_argument('--output', default=None, help='caminho da base versionada')
    ap.add_argument('--data-dir', default=None, help='diretório dos CSVs B3')
    ap.add_argument('--prices', default=None, help='CSV de fechamentos do ETF')
    ap.add_argument(
        '--overwrite', action='store_true',
        help='permite sobrescrever a saída informada (nunca o cache legado)',
    )
    args = ap.parse_args()
    try:
        build(
            data_dir=args.data_dir,
            prices_path=args.prices,
            out_path=args.output,
            overwrite=args.overwrite,
        )
    except (OSError, ValueError) as exc:
        print(f'erro: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
