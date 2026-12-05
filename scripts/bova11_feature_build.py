#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Monta a tabela de features por sessão (uma linha por pregão) a partir de:

  - data/  (cadeias de opções B3: IV, gregas, OI, volume, bid/ask)
  - history/bova11_skew_history.json  (skew da faixa, para conferência)
  - fechamentos do BOVA11 (yfinance, cache em CSV)

Saída: history/bova11_features_2026.csv

Uso:
  python3 scripts/bova11_feature_build.py --rebuild
  python3 scripts/bova11_feature_build.py            # usa o cache, se existir
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
from statistics import median

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_shared import (  # noqa: E402
    parse_b3_close_csv, parse_br_number, calc_gex_components,
    calc_dex_components, calc_vex_components, calc_tex_components,
)
from bova11_skew_history import is_primary_fechamento_file, extract_date_from_filename  # noqa: E402

DATA_DIR = os.path.join(_ROOT, 'data')
OUT = os.path.join(_ROOT, 'history', 'bova11_features_2026.csv')
PRICES = '/tmp/bova11_daily.csv'

MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}
MESES_NOME = {1: 'jan', 2: 'fev', 3: 'mar', 4: 'abr', 5: 'mai', 6: 'jun',
              7: 'jul', 8: 'ago', 9: 'set', 10: 'out', 11: 'nov', 12: 'dez'}


# ─────────────────────────────────────────────────────────────────────────────
# PREÇOS
# ─────────────────────────────────────────────────────────────────────────────

def load_prices(path):
    import pandas as pd

    df = pd.read_csv(path, header=[0, 1], index_col=0, parse_dates=True)
    df.columns = [c[0] for c in df.columns]
    return df.dropna(subset=['Close'])


def price_features(df, i):
    """Features de preço do dia na posição i (sem olhar o futuro)."""
    close = df['Close']
    ret = close.pct_change()
    out = {'spot': float(close.iloc[i])}
    out['ret_1d'] = float(ret.iloc[i]) if i > 0 else 0.0
    for n in (5, 20):
        if i >= n:
            out['ret_%dd' % n] = float(close.iloc[i] / close.iloc[i - n] - 1)
            out['rv_%dd' % n] = float(ret.iloc[i - n + 1:i + 1].std() * (252 ** 0.5))
            out['dist_ma%d' % n] = float(close.iloc[i] / close.iloc[i - n + 1:i + 1].mean() - 1)
        else:
            out['ret_%dd' % n] = None
            out['rv_%dd' % n] = None
            out['dist_ma%d' % n] = None

    if i >= 14:
        chg = close.diff()
        up = chg.clip(lower=0).rolling(14).mean().iloc[i]
        dn = (-chg.clip(upper=0)).rolling(14).mean().iloc[i]
        out['rsi_14'] = float(100 - 100 / (1 + up / dn)) if dn else 50.0
    else:
        out['rsi_14'] = None

    out['gap'] = float(df['Open'].iloc[i] / close.iloc[i - 1] - 1) if i > 0 else 0.0
    out['range_intraday'] = float((df['High'].iloc[i] - df['Low'].iloc[i]) / close.iloc[i - 1]) if i > 0 else 0.0
    out['vol_ratio'] = None
    if i >= 20:
        v = df['Volume']
        base = v.iloc[i - 20:i].mean()
        out['vol_ratio'] = float(v.iloc[i] / base) if base else None
    return out


# ─────────────────────────────────────────────────────────────────────────────
# CADEIA DE OPÇÕES
# ─────────────────────────────────────────────────────────────────────────────

def expiry_date(label, session):
    m = re.match(r'(\d{1,2})\s+([a-z]{3})', label.strip().lower())
    if not m or m.group(2) not in MESES:
        return None
    d = dt.date(session.year, MESES[m.group(2)], int(m.group(1)))
    if d < session:
        d = dt.date(session.year + 1, d.month, d.day)
    return d


def read_volume(path):
    """{strike: (call_vol, put_vol)} do arquivo Volume."""
    out = {}
    try:
        with open(path, encoding='latin-1') as f:
            lines = f.readlines()
    except OSError:
        return out
    for line in lines[1:]:
        cols = line.strip().replace('\r', '').split(';')
        if len(cols) < 10:
            continue
        strike = parse_br_number(cols[5], none_on_blank=True)
        if strike is None:
            continue
        out[strike] = (parse_br_number(cols[1], none_on_blank=True),
                       parse_br_number(cols[9], none_on_blank=True))
    return out


def max_pain(records):
    """Strike que minimiza a dor total dos compradores (call+put, por OI)."""
    pts = [(r['strike'], r.get('call_oi') or 0.0, r.get('put_oi') or 0.0) for r in records]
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
    """(call_atm, put_atm) por interpolação linear no strike do spot."""
    def interp(side):
        pts = sorted((r['strike'], r[side]) for r in records if r.get(side) is not None)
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
        k, v = min(pts, key=lambda p: abs(p[0] - spot))
        return v if abs(k - spot) / spot <= 0.06 else None

    return interp('call_iv'), interp('put_iv')


def range_iv(records, lo, hi):
    calls = [r['call_iv'] for r in records if r.get('call_iv') is not None and lo <= r['strike'] <= hi]
    puts = [r['put_iv'] for r in records if r.get('put_iv') is not None and lo <= r['strike'] <= hi]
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


def build_session(session, fnames, spot):
    f = {'date': session.isoformat()}
    agg = {'gex': 0.0, 'dex': 0.0, 'vex': 0.0, 'tex': 0.0,
           'oi_call': 0.0, 'oi_put': 0.0, 'vol_call': 0.0, 'vol_put': 0.0,
           'iv_c': [], 'iv_p': [], 'trades': 0.0}
    front = None
    front_T = None
    per_expiry = []

    for fname in sorted(fnames):
        label = fname.split('venc ', 1)[-1].split(' fechamento', 1)[0].strip()
        exp = expiry_date(label, session)
        if exp is None:
            continue
        T = (exp - session).days / 365.0
        if T <= 0:
            continue

        path = os.path.join(DATA_DIR, fname)
        records = parse_b3_close_csv(path, ref_date=session.isoformat())
        if len(records) < 2:
            continue
        vol_path = path.replace(').csv', ' Volume).csv')
        vols = read_volume(vol_path) if os.path.exists(vol_path) else {}

        sp = {'gex': 0.0, 'dex': 0.0, 'vex': 0.0, 'tex': 0.0,
              'oi_call': 0.0, 'oi_put': 0.0, 'vol_call': 0.0, 'vol_put': 0.0}
        for r in records:
            coi = r.get('call_oi') or 0.0
            poi = r.get('put_oi') or 0.0
            cv, pv = vols.get(r['strike'], (0.0, 0.0))
            sp['oi_call'] += coi
            sp['oi_put'] += poi
            sp['vol_call'] += cv or 0.0
            sp['vol_put'] += pv or 0.0
            g = calc_gex_components(r.get('call_gamma'), r.get('put_gamma'), coi, poi, spot)
            d = calc_dex_components(r.get('call_delta'), r.get('put_delta'), coi, poi, spot)
            v = calc_vex_components(r.get('call_vega'), r.get('put_vega'), coi, poi)
            t = calc_tex_components(r.get('call_theta'), r.get('put_theta'), coi, poi)
            sp['gex'] += g[2]
            sp['dex'] += d[2]
            sp['vex'] += v[2]
            sp['tex'] += t[2]

        mp = max_pain(records)
        ca, pa = atm_iv(records, spot)
        per_expiry.append({'label': label, 'T': T, 'mp': mp, 'call_atm': ca,
                           'put_atm': pa, 'spot_gex': sp['gex'], 'records': records,
                           'oi': sp['oi_call'] + sp['oi_put']})

        for k in agg:
            if k in sp:
                agg[k] += sp[k]
        if front is None or T < front_T:
            front, front_T = {'label': label, 'T': T, 'mp': mp, 'call_atm': ca,
                              'put_atm': pa, 'gex': sp['gex'],
                              'oi': sp['oi_call'] + sp['oi_put']}, T
        for r in records:
            if r.get('call_iv') is not None:
                agg['iv_c'].append(r['call_iv'])
            if r.get('put_iv') is not None:
                agg['iv_p'].append(r['put_iv'])

    if not per_expiry:
        return None

    f['gex'] = agg['gex']
    f['dex'] = agg['dex']
    f['vex'] = agg['vex']
    f['tex'] = agg['tex']
    f['oi_total'] = agg['oi_call'] + agg['oi_put']
    f['pcr_oi'] = agg['oi_put'] / agg['oi_call'] if agg['oi_call'] else None
    f['vol_total'] = agg['vol_call'] + agg['vol_put']
    f['pcr_vol'] = agg['vol_put'] / agg['vol_call'] if agg['vol_call'] else None
    f['iv_mean'] = sum(agg['iv_c'] + agg['iv_p']) / len(agg['iv_c'] + agg['iv_p']) if agg['iv_c'] or agg['iv_p'] else None
    f['n_exp'] = len(per_expiry)

    # frente
    f['front_T'] = front['T']
    f['front_gex'] = front['gex']
    f['front_oi'] = front['oi']
    f['front_call_atm'] = front['call_atm']
    f['front_put_atm'] = front['put_atm']
    f['front_skew'] = (front['put_atm'] - front['call_atm']
                       if front['call_atm'] is not None and front['put_atm'] is not None else None)
    f['front_iv'] = ((front['call_atm'] + front['put_atm']) / 2
                     if front['call_atm'] is not None and front['put_atm'] is not None else None)
    f['front_mp'] = front['mp']
    f['front_dist_mp'] = (spot - front['mp']) / spot if front['mp'] else None

    # term structure: frente vs vencimento mais longo
    longs = [e for e in per_expiry if e['call_atm'] is not None and e['put_atm'] is not None]
    if len(longs) >= 2:
        a = min(longs, key=lambda e: e['T'])
        b = max(longs, key=lambda e: e['T'])
        f['term_slope'] = ((a['call_atm'] + a['put_atm']) / 2 - (b['call_atm'] + b['put_atm']) / 2)
    else:
        f['term_slope'] = None

    # max pain agregado (todos os vencimentos)
    all_rows = [r for e in per_expiry for r in e['records']]
    mp = max_pain(all_rows)
    f['max_pain'] = mp
    f['dist_mp'] = (spot - mp) / spot if mp else None

    # strike com maior OI
    tot = {}
    for r in all_rows:
        tot[r['strike']] = tot.get(r['strike'], 0.0) + (r.get('call_oi') or 0.0) + (r.get('put_oi') or 0.0)
    if tot:
        top = max(tot, key=tot.get)
        f['top_oi_strike'] = top
        f['dist_top_oi'] = (spot - top) / spot
        total = sum(tot.values())
        f['oi_concentration'] = tot[top] / total if total else None
    else:
        f['top_oi_strike'] = f['dist_top_oi'] = f['oi_concentration'] = None

    # IV por range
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
    atms = [(e['call_atm'], e['put_atm']) for e in per_expiry
            if e['call_atm'] is not None and e['put_atm'] is not None]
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
        cs = [r['call_iv'] for r in win if r.get('call_iv') is not None]
        ps = [r['put_iv'] for r in win if r.get('put_iv') is not None]
        if cs and ps:
            skews2.append(sum(ps) / len(ps) - sum(cs) / len(cs))
    f['skew_atm_2'] = sum(skews2) / len(skews2) if skews2 else None

    # spread médio no ATM (call+put)
    spreads = []
    for e in per_expiry:
        recs = sorted(e['records'], key=lambda r: r['strike'])
        if not recs:
            continue
        r = min(recs, key=lambda x: abs(x['strike'] - spot))
        for side in ('call', 'put'):
            bid, ask = r.get(side + '_bid'), r.get(side + '_ask')
            if bid and ask and ask > 0:
                spreads.append((ask - bid) / ask)
    f['spread_atm'] = sum(spreads) / len(spreads) if spreads else None

    return f


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def build():
    import csv

    prices = load_prices(PRICES)

    files_by_date = {}
    for fname in os.listdir(DATA_DIR):
        if not is_primary_fechamento_file(fname):
            continue
        dia, mes, _ = extract_date_from_filename(fname)
        if not dia or mes not in MESES:
            continue
        d = dt.date(2026, MESES[mes], int(dia))
        files_by_date.setdefault(d, []).append(fname)

    rows = []
    idx = prices.index
    pos = {ts.date(): i for i, ts in enumerate(idx)}
    for d in sorted(files_by_date):
        if d not in pos:
            continue
        i = pos[d]
        spot = float(prices['Close'].iloc[i])
        feats = build_session(d, files_by_date[d], spot)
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
        rows.append(feats)

    # variações dia a dia
    for key in ('oi_total', 'gex', 'dex', 'skew_atm', 'iv_atm', 'iv_mean'):
        prev = None
        for r in rows:
            cur = r.get(key)
            r['d_' + key] = (cur - prev) if (cur is not None and prev is not None) else None
            prev = cur if cur is not None else prev

    cols = ['date']
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    with open(OUT, 'w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in cols})

    print('%d sessões -> %s (%d colunas)' % (len(rows), OUT, len(cols)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rebuild', action='store_true')
    args = ap.parse_args()
    if os.path.exists(OUT) and not args.rebuild:
        print('cache existente: %s (use --rebuild para refazer)' % OUT)
        return 0
    build()
    return 0


if __name__ == '__main__':
    sys.exit(main())
