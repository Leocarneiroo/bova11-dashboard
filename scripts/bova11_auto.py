#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 Options Dashboard PRO — Versão Automatizada
===================================================
Auto-descobre as datas a partir dos arquivos CSV no diretório.
Solicita apenas o spot price via input no terminal.

Uso:
  python3 bova11_auto.py
  
O script irá:
  1. Detectar automaticamente os arquivos CSV no diretório
  2. Identificar as datas (D-1 e D) baseado na data de modificação
  3. Solicitar o spot price do dia
  4. Gerar os HTMLs de análise
"""

import os, json, math, re, glob, sys
from html import escape
from datetime import datetime
from bova11_expiry_family import matches_expiry_label, expiration_inventory
from bova11_shared import (
    calc_gex_components, find_profile_roots, parse_br_number,
    expiry_label_to_iso_nearest, parse_b3_close_csv, tag_to_iso_nearest,
    discover_date_tags, normalize_tag, build_manual_spot_map,
)
from bova11_tex_dex_vex import DEFAULT_RATE, gamma_profile_summary, aggregate_spot_profiles, build_spot_grid, _resolve_session_and_expiry_t
from bova11_comparable import (
    aggregate_comparable_summaries, build_comparable_summary, build_session_iv_estimates,
    contract_series_from_rows, contract_series_from_session, load_session_for_scripts,
    summarize_call_iv_origins,
)

# ═══════════════════════════════════════
# CONFIG — Apenas ajustes finos
# ═══════════════════════════════════════
_BASEDIR       = os.path.dirname(os.path.abspath(__file__))
CSV_DIR        = os.path.join(_BASEDIR, '..', 'data')
ANO            = str(datetime.now().year)
GEX_STRIKE_MIN = 160
GEX_STRIKE_MAX = 200
OUTPUT_DIR     = os.path.join(_BASEDIR, '..', 'output')

# ═══════════════════════════════════════
# AUTO-DISCOVERY DE DATAS
# ═══════════════════════════════════════
def extract_date_from_filename(filename):
    """Extrai a tag de data do nome do arquivo."""
    # Padrão: venc_<label>_fechamento__<tag>_.csv
    m = re.search(r'fechamento__([a-zA-Z0-9]+)_\.csv$', filename)
    if m:
        return m.group(1)
    # Padrão: venc <label> fechamento (<tag>).csv
    m = re.search(r'fechamento \(([a-zA-Z0-9]+)\)\.csv$', filename)
    if m:
        return m.group(1)
    return None

def parse_date_tag(tag, year=None):
    """Converte tag como '12fev' ou '13fev' para data, com ano explícito opcional."""
    meses = {
        'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
        'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12
    }
    normalized = normalize_tag(tag)
    m = re.match(r'(\d{1,2})([a-z]{3})$', normalized)
    if m:
        dia = int(m.group(1))
        mes = meses.get(m.group(2))
        if mes is None:
            return None
        try:
            return datetime(int(year or ANO), mes, dia)
        except ValueError:
            return None
    return None

def format_date_label(tag):
    """Formata tag como '12fev' ou '5posout' para label '12/Fev'."""
    meses = {
        'jan': 'Jan', 'fev': 'Fev', 'mar': 'Mar', 'abr': 'Abr', 'mai': 'Mai', 'jun': 'Jun',
        'jul': 'Jul', 'ago': 'Ago', 'set': 'Set', 'out': 'Out', 'nov': 'Nov', 'dez': 'Dez'
    }
    normalized = normalize_tag(tag)
    m = re.match(r'(\d{1,2})([a-z]{3})$', normalized)
    if m:
        dia = m.group(1)
        mes = meses.get(m.group(2), m.group(2).capitalize())
        return f"{dia}/{mes}"
    return tag

def tag_sort_key(tag):
    meses = {
        'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
        'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12
    }
    normalized = re.sub(r'(pos|pre)([a-z]{3})$', r'\2', tag.lower())
    m = re.match(r'(\d{1,2})([a-z]{3})$', normalized)
    if not m:
        return (99, 99, tag.lower())
    return (meses.get(m.group(2), 99), int(m.group(1)), normalized)

def is_primary_fechamento_file(filename):
    lower = filename.lower()
    return (
        lower.endswith('.csv')
        and 'fechamento' in lower
        and 'volume' not in lower
        and ' copy' not in lower
    )

def discover_dates():
    """Descobre D-1 e D em ordem cronológica real, inclusive na virada do ano."""
    tag_d, tag_d1 = discover_date_tags(CSV_DIR)
    if not tag_d:
        print("❌ Nenhum arquivo de fechamento encontrado no diretório.")
        print("   Esperado: venc_*_fechamento__<tag>_.csv ou 'venc * fechamento (<tag>).csv'")
        sys.exit(1)
    if not tag_d1:
        print(f"⚠️  Apenas uma data encontrada: {tag_d}")
        print("   Será usado modo snapshot (apenas D, sem comparação D-1)")
    return tag_d, tag_d1


def resolve_session_iso(tag, data_dir=None):
    """Data ISO da sessão inferindo o ano pelo mtime dos arquivos da tag."""
    base = data_dir or CSV_DIR
    normalized = normalize_tag(tag)
    best_mtime = None
    for pattern in (
        os.path.join(base, "venc_*_fechamento__*_.csv"),
        os.path.join(base, "venc * fechamento (*).csv"),
    ):
        for path in glob.glob(pattern):
            candidate = extract_date_from_filename(os.path.basename(path))
            if candidate and normalize_tag(candidate) == normalized:
                mtime = os.path.getmtime(path)
                best_mtime = mtime if best_mtime is None else max(best_mtime, mtime)
    reference = datetime.fromtimestamp(best_mtime).date() if best_mtime is not None else datetime.now().date()
    return tag_to_iso_nearest(tag, reference)


def expiry_iso(label, reference_iso=None):
    return expiry_label_to_iso_nearest(label, reference_iso or datetime.now().date().isoformat())


def expiry_sort_key(label, reference_iso=None):
    iso = expiry_iso(label, reference_iso)
    return (iso or "9999-99-99", str(label).lower())


def expiry_dte(label, reference_iso):
    iso = expiry_iso(label, reference_iso)
    if not iso or not reference_iso:
        return None
    try:
        return (datetime.fromisoformat(iso) - datetime.fromisoformat(reference_iso)).days
    except ValueError:
        return None


def compute_concentration(values, net_total=None):
    """Separa participação bruta (módulo) de contribuição líquida (sinal)."""
    keys = list(values)
    gross_total = sum(abs(values[key]) for key in keys if values[key] is not None)
    if net_total is None:
        net_total = sum(values[key] for key in keys) if values and all(values[key] is not None for key in keys) else None
    items = {}
    for key in keys:
        value = values[key]
        gross_pct = abs(value) / gross_total * 100 if value is not None and gross_total > 0 else None
        net_pct = value / net_total * 100 if value is not None and net_total not in (None, 0) else None
        items[key] = {
            'gross_share_pct': round(gross_pct, 6) if gross_pct is not None else None,
            'net_contribution_pct': round(net_pct, 6) if net_pct is not None else None,
        }
    return {
        'gross_total': gross_total,
        'net_total': net_total,
        'items': items,
    }


def format_pct_br(value, signed=False):
    if value is None:
        return 'N/A'
    text = f"{value:+.2f}" if signed else f"{value:.2f}"
    return text.replace('.', ',') + '%'

def ask_spot():
    """Solicita o spot price ao usuário."""
    while True:
        spot_input = input("  Digite o spot price do BOVA11 (ex: 182.98): ").strip().replace(',', '.')
        try:
            spot = float(spot_input)
            if spot > 0:
                return spot
            else:
                print("  ❌ O spot deve ser maior que zero.")
        except ValueError:
            print("  ❌ Valor inválido. Use formato: 182.98")

# ═══════════════════════════════════════
# PARSERS (idênticos ao original)
# ═══════════════════════════════════════
def parse_num(s):
    """Converte string BR (1.234,56 / 12,34k / 1,2M / 26,74%) → float."""
    s = str(s).strip().replace('%', '')
    if s in ('-', '', '0', 'None', '--'):
        return 0.0
    mult = 1
    if s.endswith('M'):
        s = s[:-1]; mult = 1_000_000
    elif s.endswith('k'):
        s = s[:-1]; mult = 1_000
    s = s.replace('.', '').replace(',', '.')
    try:
        return float(s) * mult
    except ValueError:
        return 0.0


def parse_fech_csv(filepath):
    import os, re
    if not filepath or not os.path.exists(filepath):
        return []
        
    filename = os.path.basename(filepath)
    label = ""
    m = re.match(r'venc_(.+?)_fechamento__', filename)
    if m: label = m.group(1).replace('_', ' ')
    else:
        m = re.match(r'venc (.+?) fechamento', filename)
        if m: label = m.group(1)

    results = []
    seen_contracts = set()
    for parsed in parse_b3_close_csv(filepath):
        if not matches_expiry_label(parsed['call_ticker'], parsed['put_ticker'], label):
            continue
        strike = parsed['strike']
        identity = (strike, parsed['call_ticker'], parsed['put_ticker'])
        if identity in seen_contracts:
            continue
        seen_contracts.add(identity)
        results.append({
            'strike': strike, 'c_ticker': parsed['call_ticker'], 'p_ticker': parsed['put_ticker'],
            **{f'c_{key}': parsed[f'call_{key}'] for key in ('last','oi','delta','gamma','theta','vega','iv','bid','ask')},
            **{f'p_{key}': parsed[f'put_{key}'] for key in ('last','oi','delta','gamma','theta','vega','iv','bid','ask')},
        })
    return results

def parse_vol_csv(filepath):
    """Parse volume CSV. Col 1=VolCall, Col 5=Strike, Col 9=VolPut."""
    if not filepath or not os.path.exists(filepath):
        return {}
    with open(filepath, 'r', encoding='latin-1') as f:
        lines = f.readlines()
    header = lines[0].strip().replace('\r', '').split(';')
    filename = os.path.basename(filepath)
    match = re.match(r'venc_(.+?)_fechamento__', filename) or re.match(r'venc (.+?) fechamento', filename)
    label = match.group(1).replace('_', ' ') if match else ""
    strike_col = 5
    for i, h in enumerate(header):
        if 'strike' in h.lower():
            strike_col = i; break
    results = {}
    for line in lines[1:]:
        line = line.strip().replace('\r', '')
        if not line:
            continue
        p = line.split(';')
        if len(p) < 10:
            continue
        if not matches_expiry_label(p[0], p[10] if len(p) > 10 else "", label):
            continue
        strike = parse_num(p[strike_col])
        values = {
            'cv': parse_br_number(p[1], none_on_blank=True),
            'coi': parse_br_number(p[2], none_on_blank=True),
            'poi': parse_br_number(p[8], none_on_blank=True),
            'pv': parse_br_number(p[9], none_on_blank=True),
        }
        prior = results.setdefault(strike, {key: 0.0 for key in values})
        for key, value in values.items():
            prior[key] = prior[key] + value if prior[key] is not None and value is not None else None
    return results

# ═══════════════════════════════════════
# HELPERS (idênticos ao original)
# ═══════════════════════════════════════
def infer_spot(fech_rows):
    best_diff, best_strike = None, None
    for row in fech_rows:
        c = row.get('c_last', 0) or 0
        p = row.get('p_last', 0) or 0
        if c <= 0 or p <= 0:
            continue
        diff = abs(c - p)
        if best_diff is None or diff < best_diff:
            best_diff = diff; best_strike = row['strike']
    return float(best_strike) if best_strike is not None else None

def calc_max_pain(strikes_data):
    if not strikes_data or any(s.get(k) is None for s in strikes_data for k in ('co2', 'po2')):
        return None
    best_s, best_pain = 0, float('inf')
    for test in strikes_data:
        pain = sum(s['co2'] * max(test['s'] - s['s'], 0) + s['po2'] * max(s['s'] - test['s'], 0)
                   for s in strikes_data)
        if pain < best_pain:
            best_pain = pain; best_s = test['s']
    return best_s

def calc_gex(spot, fech_rows):
    r = {}
    for row in fech_rows:
        sk = row['strike']
        contributions = {}
        for side in ('c', 'p'):
            oi, gamma = row.get(f'{side}_oi'), row.get(f'{side}_gamma')
            contributions[side] = (0.0 if oi == 0 else
                (gamma * oi * spot ** 2 / 100 * (-1 if side == 'p' else 1)
                 if oi is not None and gamma is not None else None))
        record = r.setdefault(sk, {'c': 0.0, 'p': 0.0, 'oi_total': 0.0,
                                   'oi_with_gamma': 0.0, 'oi_complete': True})
        for side in ('c', 'p'):
            record[side] = nullable_sum([record[side], contributions[side]])
            oi, gamma = row.get(f'{side}_oi'), row.get(f'{side}_gamma')
            if oi is None:
                record['oi_complete'] = False
            else:
                record['oi_total'] += oi
                if gamma is not None:
                    record['oi_with_gamma'] += oi
    for record in r.values():
        record['n'] = nullable_sum([record['c'], record['p']])
        if not record['oi_complete']:
            record['gamma_coverage'] = 0.0
        elif record['oi_total']:
            record['gamma_coverage'] = record['oi_with_gamma'] / record['oi_total']
        else:
            record['gamma_coverage'] = 1.0
        record['partial'] = not record['oi_complete'] or record['gamma_coverage'] < 1.0
    return r

def aggregate_model_summary(models, spot, missing_expiries=()):
    active = [model['profile'] for model in models.values() if model['regime'] != 'Expirado']
    profile = aggregate_spot_profiles(active)
    current = min(profile, key=lambda row: abs(row['spot']-spot)) if profile else {}
    complete = current.get('iv_coverage', 0) >= 1 and not missing_expiries
    roots = find_profile_roots(profile) if complete else []
    value = current.get('gex_net') if complete else None
    regime = ('Long Gamma' if value > 0 else 'Short Gamma' if value < 0 else 'Neutro') if value is not None else 'Indisponível'
    return {'profile': profile, 'flips': roots, 'flip': min(roots, key=lambda x: abs(x-spot)) if roots else None,
            'regime': regime, 'iv_coverage': current.get('iv_coverage', 0)}

def gf(n):
    if n is None: return 'N/A'
    return f"+{n/1e6:.1f}M" if n >= 0 else f"−{abs(n)/1e6:.1f}M"

def safe_diff(v2, v1):
    if v2 is None or v1 is None: return None
    return round(v2 - v1, 6)

def safe_pct(v2, v1):
    if v1 is None or v2 is None: return None
    if v1 == 0: return 0.0 if v2 == 0 else 100.0
    return round(((v2 - v1) / abs(v1)) * 100, 2)

def nullable_sum(values):
    values = list(values)
    return sum(values) if all(value is not None for value in values) else None

def safe_ratio(numerator, denominator):
    if numerator is None or denominator is None:
        return None
    return round(numerator / max(denominator, 1), 2)


# ═══════════════════════════════════════
# DISCOVERY DE VENCIMENTOS
# ═══════════════════════════════════════
def discover_expirations(TAG_D, TAG_D1):
    exps = []
    # Padrão underscores: venc_<label>_fechamento__<tag>_.csv
    for fpath in sorted(glob.glob(os.path.join(CSV_DIR, f"venc_*_fechamento__{TAG_D}_.csv"))):
        fn = os.path.basename(fpath)
        m = re.match(r'venc_(.+?)_fechamento__' + re.escape(TAG_D) + r'_\.csv$', fn)
        if not m: continue
        label = m.group(1).strip()
        exps.append({
            "label": label.replace('_', ' '),
            "fech_d": fn,
            "vol_d":   f"venc_{label}_fechamento__{TAG_D}_Volume_.csv",
            "fech_d1": f"venc_{label}_fechamento__{TAG_D1}_.csv" if TAG_D1 else None,
            "vol_d1":  f"venc_{label}_fechamento__{TAG_D1}_Volume_.csv" if TAG_D1 else None,
        })
    # Padrão espaços: venc <label> fechamento (<tag>).csv
    for fpath in sorted(glob.glob(os.path.join(CSV_DIR, f"venc * fechamento ({TAG_D}).csv"))):
        fn = os.path.basename(fpath)
        m = re.match(r'venc (.+) fechamento \(' + re.escape(TAG_D) + r'\)\.csv$', fn)
        if not m: continue
        label = m.group(1).strip()
        if any(e['label'] == label for e in exps): continue
        exps.append({
            "label": label,
            "fech_d": fn,
            "vol_d":   f"venc {label} fechamento ({TAG_D} Volume).csv",
            "fech_d1": f"venc {label} fechamento ({TAG_D1}).csv" if TAG_D1 else None,
            "vol_d1":  f"venc {label} fechamento ({TAG_D1} Volume).csv" if TAG_D1 else None,
        })
    # Verificar existência dos opcionais
    for e in exps:
        for k in ('vol_d', 'fech_d1', 'vol_d1'):
            if e[k] and not os.path.exists(os.path.join(CSV_DIR, e[k])):
                e[k] = None
    return exps

# ═══════════════════════════════════════
# BUILD DATA POR VENCIMENTO
# ═══════════════════════════════════════
def consolidate_dashboard_strikes(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row['strike'], []).append(row)
    output = []
    for strike, contracts in sorted(groups.items()):
        result = {'strike': strike}
        for side in ('c', 'p'):
            result[f'{side}_oi'] = nullable_sum(row.get(f'{side}_oi') for row in contracts)
            for field in ('last', 'iv', 'delta', 'gamma', 'theta', 'vega'):
                key = f'{side}_{field}'
                active = [row for row in contracts if row.get(f'{side}_oi') is not None and row[f'{side}_oi'] > 0]
                if not active:
                    result[key] = contracts[0].get(key) if result[f'{side}_oi'] == 0 else None
                elif result[f'{side}_oi'] is None or any(row.get(key) is None for row in active):
                    result[key] = None
                else:
                    result[key] = sum(row[key] * row[f'{side}_oi'] for row in active) / result[f'{side}_oi']
        output.append(result)
    return output


def build_exp_data(vinfo, rows_d, rows_d1, volmap_d, volmap_d1, spot,
                   contract_series_d=None, contract_series_d1=None, iv_estimates=None):
    if contract_series_d is None:
        series_d = contract_series_from_rows(rows_d, volmap_d, vinfo['name'])
    else:
        series_d = contract_series_d
    if contract_series_d1 is None:
        series_d1 = contract_series_from_rows(rows_d1, volmap_d1, vinfo['name']) if rows_d1 else {}
    else:
        series_d1 = contract_series_d1
    comparable = build_comparable_summary(series_d, series_d1)
    identity = lambda row: (row['strike'], row.get('c_ticker', ''), row.get('p_ticker', ''))
    contracts_d1 = {identity(row): row for row in rows_d1}
    snapshots = {row['strike'] for row in rows_d if identity(row) not in contracts_d1}
    rows_d = consolidate_dashboard_strikes(rows_d)
    d1_map = {row['strike']: row for row in consolidate_dashboard_strikes(list(contracts_d1.values()))}
    strikes_out = []
    tc_oi = tp_oi = tc_vol = tp_vol = 0
    tc_oi1 = tp_oi1 = tc_vol1 = tp_vol1 = 0

    for r in rows_d:
        s = r['strike']
        r1 = d1_map.get(s)
        v_d = volmap_d.get(s, {})
        v_1 = (volmap_d1 or {}).get(s, {})
        snap = s in snapshots
        r1 = r1 or {}
        cp_pct = safe_pct(r.get('c_last'), r1.get('c_last'))
        pp_pct = safe_pct(r.get('p_last'), r1.get('p_last'))
        co2, po2 = r.get('c_oi'), r.get('p_oi')
        co1 = r1.get('c_oi') if r1.get('c_oi') is not None else v_1.get('coi')
        po1 = r1.get('p_oi') if r1.get('p_oi') is not None else v_1.get('poi')
        cv, pv, cv1, pv1 = (v_d.get('cv'), v_d.get('pv'), v_1.get('cv'), v_1.get('pv'))

        tc_oi = nullable_sum([tc_oi, co2]); tp_oi = nullable_sum([tp_oi, po2])
        tc_oi1 = nullable_sum([tc_oi1, co1]); tp_oi1 = nullable_sum([tp_oi1, po1])
        tc_vol = nullable_sum([tc_vol, cv]); tp_vol = nullable_sum([tp_vol, pv])
        tc_vol1 = nullable_sum([tc_vol1, cv1]); tp_vol1 = nullable_sum([tp_vol1, pv1])

        strikes_out.append({
            's': s, 'snap': snap,
            'c_last1': r1.get('c_last'), 'c_last2': r.get('c_last'), 'cp_pct': cp_pct,
            'p_last1': r1.get('p_last'), 'p_last2': r.get('p_last'), 'pp_pct': pp_pct,
            'co1': co1, 'co2': co2, 'dco': safe_diff(co2, co1),
            'po1': po1, 'po2': po2, 'dpo': safe_diff(po2, po1),
            'c_iv1': r1.get('c_iv'), 'c_iv2': r.get('c_iv'), 'c_ivd': safe_diff(r.get('c_iv'), r1.get('c_iv')),
            'p_iv1': r1.get('p_iv'), 'p_iv2': r.get('p_iv'), 'p_ivd': safe_diff(r.get('p_iv'), r1.get('p_iv')),
            'c_delta1': r1.get('c_delta'), 'c_delta2': r.get('c_delta'), 'dc_delta': safe_diff(r.get('c_delta'), r1.get('c_delta')),
            'c_gamma1': r1.get('c_gamma'), 'c_gamma2': r.get('c_gamma'), 'dc_gamma': safe_diff(r.get('c_gamma'), r1.get('c_gamma')),
            'c_theta1': r1.get('c_theta'), 'c_theta2': r.get('c_theta'), 'dc_theta': safe_diff(r.get('c_theta'), r1.get('c_theta')),
            'c_vega1':  r1.get('c_vega'),  'c_vega2':  r.get('c_vega'),  'dc_vega':  safe_diff(r.get('c_vega'), r1.get('c_vega')),
            'p_delta1': r1.get('p_delta'), 'p_delta2': r.get('p_delta'), 'dp_delta': safe_diff(r.get('p_delta'), r1.get('p_delta')),
            'p_gamma1': r1.get('p_gamma'), 'p_gamma2': r.get('p_gamma'), 'dp_gamma': safe_diff(r.get('p_gamma'), r1.get('p_gamma')),
            'p_theta1': r1.get('p_theta'), 'p_theta2': r.get('p_theta'), 'dp_theta': safe_diff(r.get('p_theta'), r1.get('p_theta')),
            'p_vega1':  r1.get('p_vega'),  'p_vega2':  r.get('p_vega'),  'dp_vega':  safe_diff(r.get('p_vega'), r1.get('p_vega')),
            'cv1': cv1, 'pv1': pv1, 'cv': cv, 'pv': pv,
            'dcv': safe_diff(cv, cv1), 'dpv': safe_diff(pv, pv1),
            'tv1': nullable_sum([cv1, pv1]), 'tv': nullable_sum([cv, pv]),
            'dtv': safe_diff(nullable_sum([cv, pv]), nullable_sum([cv1, pv1])),
        })

    mp = calc_max_pain(strikes_out) if strikes_out else None
    def avg_iv(key, radius=2):
        vals = [x[key] for x in strikes_out if x[key] is not None and abs(x['s'] - spot) <= radius]
        return round(sum(vals)/len(vals), 2) if vals else None
    iv_c = avg_iv('c_iv2'); iv_c1 = avg_iv('c_iv1')
    iv_p = avg_iv('p_iv2'); iv_p1 = avg_iv('p_iv1')
    pcr_oi  = safe_ratio(tp_oi, tc_oi)
    pcr_oi1 = safe_ratio(tp_oi1, tc_oi1)
    pcr_vol = safe_ratio(tp_vol, tc_vol)
    pcr_vol1 = safe_ratio(tp_vol1, tc_vol1)
    if not strikes_out:
        tc_oi = tp_oi = tc_vol = tp_vol = tc_oi1 = tp_oi1 = tc_vol1 = tp_vol1 = None
        pcr_oi = pcr_oi1 = pcr_vol = pcr_vol1 = None

    current_estimates = (iv_estimates or {}).get('current', {}).get(vinfo['name']) or {}
    previous_estimates = (iv_estimates or {}).get('previous', {}).get(vinfo['name']) or {}
    iv_c_estimated = current_estimates.get('value') if iv_c is None else None
    iv_c_estimated1 = previous_estimates.get('value') if iv_c1 is None else None
    if iv_c is not None:
        iv_c_origin = 'observed'
    elif iv_c_estimated is not None:
        iv_c_origin = 'estimated'
    else:
        iv_c_origin = 'unavailable'
    if iv_c1 is not None:
        iv_c1_origin = 'observed'
    elif iv_c_estimated1 is not None:
        iv_c1_origin = 'estimated'
    else:
        iv_c1_origin = 'unavailable'
    iv_c_label = {'observed': 'Observado', 'estimated': 'Estimado', 'unavailable': 'Indisponível'}[iv_c_origin]
    iv_c1_label = {'observed': 'Observado', 'estimated': 'Estimado', 'unavailable': 'Indisponível'}[iv_c1_origin]
    estimate_reason = current_estimates.get('reason') or ((iv_estimates or {}).get('reason') if iv_c_origin == 'unavailable' else None)
    div_c_estimated = (
        safe_diff(iv_c_estimated, iv_c_estimated1)
        if iv_c is None and iv_c_estimated is not None and iv_c_estimated1 is not None else None
    )

    return {
        'name': vinfo['name'], 'color': vinfo['color'], 'strikes': strikes_out, 'mp': mp,
        'iv_c_atm': iv_c, 'iv_c_atm1': iv_c1, 'div_c_atm': safe_diff(iv_c, iv_c1),
        'iv_c_atm_origin': iv_c_origin, 'iv_c_atm_label': iv_c_label,
        'iv_c_atm1_origin': iv_c1_origin, 'iv_c_atm1_label': iv_c1_label,
        'iv_c_atm_estimated': iv_c_estimated, 'iv_c_atm_estimated1': iv_c_estimated1,
        'div_c_atm_estimated': div_c_estimated,
        'iv_c_atm_method': current_estimates.get('method'),
        'iv_c_atm_methods': current_estimates.get('methods'),
        'iv_c_atm_origins': current_estimates.get('origins'),
        'iv_c_atm_points': current_estimates.get('points'),
        'iv_c_atm_strikes': current_estimates.get('strikes'),
        'iv_c_atm_radius': current_estimates.get('radius', 2.0),
        'iv_c_atm_source': current_estimates.get('source') if iv_c_estimated is not None else None,
        'iv_c_atm_reason': estimate_reason,
        'iv_p_atm': iv_p, 'iv_p_atm1': iv_p1, 'div_p_atm': safe_diff(iv_p, iv_p1),
        'pcr_oi': pcr_oi, 'pcr_oi1': pcr_oi1, 'dpcr_oi': safe_diff(pcr_oi, pcr_oi1),
        'pcr_vol': pcr_vol, 'pcr_vol1': pcr_vol1, 'dpcr_vol': safe_diff(pcr_vol, pcr_vol1),
        'coi': tc_oi, 'poi': tp_oi, 'coi1': tc_oi1, 'poi1': tp_oi1,
        'dcoi': safe_diff(tc_oi, tc_oi1), 'dpoi': safe_diff(tp_oi, tp_oi1),
        'cvol': tc_vol, 'pvol': tp_vol, 'cvol1': tc_vol1, 'pvol1': tp_vol1,
        'd_cvol': safe_diff(tc_vol, tc_vol1), 'd_pvol': safe_diff(tp_vol, tp_vol1),
        'd_tvol': safe_diff(nullable_sum([tc_vol, tp_vol]), nullable_sum([tc_vol1, tp_vol1])),
        'comparable': comparable,
    }

# ═══════════════════════════════════════
# RANKINGS AGREGADOS (cross-expiration)
# ═══════════════════════════════════════
def _partial_sum(values):
    """Sum observed values only; returns None when nothing was observed."""
    observed = [value for value in values if value is not None]
    return sum(observed) if observed else None


def build_agg_ranks(all_data, vencimentos):
    strike_agg = {}
    d1_fields = ('cv1', 'pv1', 'co1', 'po1')
    delta_fields = ('dcv', 'dpv', 'dtv', 'dco', 'dpo')
    for v in vencimentos:
        k = v['key']
        exp_name = all_data[k].get('name') or v.get('name') or k
        for st in all_data[k]['strikes']:
            s = st['s']
            if s not in strike_agg:
                strike_agg[s] = {
                    's': s,
                    'parts': {fld: [] for fld in ('cv', 'pv', 'co2', 'po2') + d1_fields + delta_fields + ('tv1',)},
                    'd1_missing': set(), 'delta_missing': set(),
                    'c_ivs': [], 'c_ivs1': [], 'p_ivs': [], 'p_ivs1': [],
                    'dc_gamma': 0.0, 'dp_gamma': 0.0,
                    'dc_delta': 0.0, 'dp_delta': 0.0,
                    'dc_vega': 0.0,  'dp_vega': 0.0,
                    'dc_theta': 0.0, 'dp_theta': 0.0,
                    'n_venc': 0,
                }
            a = strike_agg[s]
            parts = a['parts']
            for fld in ('cv', 'pv', 'co2', 'po2'):
                parts[fld].append(st.get(fld))
            for fld in d1_fields + delta_fields + ('tv1',):
                parts[fld].append(st.get(fld))
            if any(st.get(fld) is None for fld in d1_fields):
                a['d1_missing'].add(exp_name)
            if any(st.get(fld) is None for fld in delta_fields):
                a['delta_missing'].add(exp_name)
            for fld in ('dc_gamma','dp_gamma','dc_delta','dp_delta','dc_vega','dp_vega','dc_theta','dp_theta'):
                value = st.get(fld)
                a[fld] = a[fld] + value if a[fld] is not None and value is not None else None
            if st['c_iv2'] is not None: a['c_ivs'].append(st['c_iv2'])
            if st['c_iv1'] is not None: a['c_ivs1'].append(st['c_iv1'])
            if st['p_iv2'] is not None: a['p_ivs'].append(st['p_iv2'])
            if st['p_iv1'] is not None: a['p_ivs1'].append(st['p_iv1'])
            a['n_venc'] += 1

    rows = []
    for a in strike_agg.values():
        parts = a['parts']
        row = {'s': a['s']}
        for fld in ('cv', 'pv', 'co2', 'po2'):
            row[fld] = nullable_sum(parts[fld])
        for fld in d1_fields + delta_fields:
            row[fld] = _partial_sum(parts[fld])
        row['c_iv_avg']  = round(sum(a['c_ivs'])/len(a['c_ivs']), 2) if a['c_ivs'] else None
        row['c_iv_avg1'] = round(sum(a['c_ivs1'])/len(a['c_ivs1']), 2) if a['c_ivs1'] else None
        row['p_iv_avg']  = round(sum(a['p_ivs'])/len(a['p_ivs']), 2) if a['p_ivs'] else None
        row['p_iv_avg1'] = round(sum(a['p_ivs1'])/len(a['p_ivs1']), 2) if a['p_ivs1'] else None
        row['div_c'] = round(row['c_iv_avg'] - row['c_iv_avg1'], 2) if (row['c_iv_avg'] is not None and row['c_iv_avg1'] is not None) else None
        row['div_p'] = round(row['p_iv_avg'] - row['p_iv_avg1'], 2) if (row['p_iv_avg'] is not None and row['p_iv_avg1'] is not None) else None
        row['tv'] = nullable_sum([row['cv'], row['pv']])
        row['tv1'] = _partial_sum(parts['tv1'])
        row['d1_partial'] = bool(a['d1_missing'])
        row['delta_partial'] = bool(a['delta_missing'])
        row['partial'] = row['d1_partial'] or row['delta_partial']
        row['d1_missing'] = sorted(a['d1_missing'])
        row['delta_missing'] = sorted(a['delta_missing'])
        for fld in ('dc_gamma','dp_gamma','dc_delta','dp_delta','dc_vega','dp_vega','dc_theta','dp_theta'):
            row[fld] = a[fld]
        row['n_venc'] = a['n_venc']
        rows.append(row)

    return sorted(rows, key=lambda x: x['s'])

# ═══════════════════════════════════════
# MAIN
# ═══════════════════════════════════════
def main():
    print("=" * 65)
    print("  BOVA11 Dashboard PRO — Versão Automatizada")
    print("=" * 65)
    print()
    
    # Auto-descobre as datas
    print("  🔍 Detectando datas nos arquivos CSV...")
    TAG_D, TAG_D1 = discover_dates()
    reference_iso = resolve_session_iso(TAG_D)
    reference_year = reference_iso[:4] if reference_iso else ANO
    
    DATA_D = format_date_label(TAG_D)
    DATA_D1 = format_date_label(TAG_D1) if TAG_D1 else DATA_D
    
    print(f"  📅 D-1 detectado: {DATA_D1} (tag: {TAG_D1 or 'N/A'})")
    print(f"  📅 D detectado:   {DATA_D} (tag: {TAG_D})")
    print()
    
    # Solicita o spot
    SPOT = ask_spot()
    
    print()
    print("=" * 65)
    print("  PROCESSANDO DADOS")
    print("=" * 65)
    print(f"  D-1 : {DATA_D1}/{reference_year}")
    print(f"  D   : {DATA_D}/{reference_year}")
    print(f"  Dir : {os.path.abspath(CSV_DIR)}")
    print(f"  Spot: {SPOT:.2f}")
    print()

    exp_files = discover_expirations(TAG_D, TAG_D1)
    exp_files = [
        entry for entry in exp_files
        if (expiry_dte(entry['label'], reference_iso) or 0) > 0
    ]
    if not exp_files:
        print(f"⚠ Nenhum vencimento encontrado para TAG_D='{TAG_D}' em '{CSV_DIR}'.")
        sys.exit(1)
    exp_files.sort(key=lambda e: expiry_sort_key(e["label"], reference_iso))

    PALETTE = ["red", "blu", "grn", "yel", "pur", "org", "cyn"]
    VENCIMENTOS = []
    for i, e in enumerate(exp_files):
        key = f"V{i+1}"
        VENCIMENTOS.append({
            "key": key, "name": e["label"],
            "fech_csv":    os.path.join(CSV_DIR, e["fech_d"]),
            "vol_csv":     os.path.join(CSV_DIR, e["vol_d"]) if e["vol_d"] else None,
            "fech_csv_d1": os.path.join(CSV_DIR, e["fech_d1"]) if e["fech_d1"] else None,
            "vol_csv_d1":  os.path.join(CSV_DIR, e["vol_d1"]) if e["vol_d1"] else None,
            "color": PALETTE[i % len(PALETTE)],
        })

    fech_d, vol_d, fech_d1, vol_d1 = {}, {}, {}, {}
    valid_vencimentos = []
    for v in VENCIMENTOS:
        k = v["key"]
        fech_d[k]  = parse_fech_csv(v["fech_csv"])
        vol_d[k]   = parse_vol_csv(v["vol_csv"]) if v.get("vol_csv") else {}
        fech_d1[k] = parse_fech_csv(v["fech_csv_d1"]) if v.get("fech_csv_d1") else []
        vol_d1[k]  = parse_vol_csv(v["vol_csv_d1"]) if v.get("vol_csv_d1") else {}
        s1 = f"OK ({len(fech_d1[k])} strikes)" if fech_d1[k] else "N/A (snapshot)"
        if fech_d[k]:
            valid_vencimentos.append(v)
            print(f"  ✓ {k}: {v['name']:20s} | D: {len(fech_d[k]):3d} | D-1: {s1}")
        else:
            print(f"  ⚠ {k}: {v['name']:20s} | D: {len(fech_d[k]):3d} | D-1: {s1} — removido")

    if not valid_vencimentos:
        print("\n  ERRO: nenhum vencimento com fechamento válido.")
        sys.exit(1)
    VENCIMENTOS = valid_vencimentos

    print(f"\n  Spot (fornecido): {SPOT:.2f}")

    previous_iso = tag_to_iso_nearest(TAG_D1, reference_iso) if TAG_D1 else None
    spot_map = build_manual_spot_map(os.path.join(_BASEDIR, '..', 'history', 'bova11_spot_history.json'))
    spot_d1 = spot_map.get(previous_iso) if previous_iso else None
    current_session = load_session_for_scripts(reference_iso, CSV_DIR)
    previous_session = load_session_for_scripts(previous_iso, CSV_DIR) if previous_iso else None
    series_d_by_expiry = contract_series_from_session(current_session) if current_session else {}
    series_d1_by_expiry = contract_series_from_session(previous_session) if previous_session else {}
    iv_estimates = build_session_iv_estimates(
        current_session, previous_session, reference_iso, previous_iso, SPOT, spot_d1,
    )

    rankings = {}
    for v in VENCIMENTOS:
        k = v['key']
        rankings[k] = build_exp_data(
            v, fech_d[k], fech_d1[k], vol_d[k], vol_d1[k], SPOT,
            contract_series_d=(series_d_by_expiry.get(v['name'], {}) if current_session is not None else None),
            contract_series_d1=(series_d1_by_expiry.get(v['name'], {}) if previous_session is not None else None),
            iv_estimates=iv_estimates,
        )
    aggregate_comparable = aggregate_comparable_summaries(
        [rankings[v['key']].get('comparable') for v in VENCIMENTOS]
    )
    iv_origin_summary = summarize_call_iv_origins(rankings)
    print(f"  Contratos comparáveis: {aggregate_comparable.get('label')} | "
          f"ΔOI {aggregate_comparable.get('delta_oi')} | ΔVolume {aggregate_comparable.get('delta_volume')} | "
          f"entradas {aggregate_comparable.get('entered_series')} / saídas {aggregate_comparable.get('exited_series')}")
    for detail in iv_origin_summary['details']:
        if detail['origin'] == 'estimated':
            print(f"  IV Call ATM {detail['name']}: {detail['value']:.2f}% (Estimado via superfície; "
                  f"método {detail.get('method')})")

    # GEX
    gex_by_exp = {v['key']: calc_gex(SPOT, fech_d[v['key']]) for v in VENCIMENTOS}
    all_sk = sorted(set(sk for g in gex_by_exp.values() for sk in g))
    all_rows = [row for rows in fech_d.values() for row in rows]
    grid = build_spot_grid(all_rows, SPOT)
    models = {v['key']: gamma_profile_summary(fech_d[v['key']], v['name'], TAG_D, SPOT, spot_range=grid) for v in VENCIMENTOS}
    valid_names = {v['name'] for v in VENCIMENTOS}
    inventory = expiration_inventory(CSV_DIR, TAG_D, reference_iso)
    if inventory:
        missing_expiries = sorted(
            entry['label'] for entry in inventory
            if entry.get('exp_date') and entry['exp_date'] > reference_iso
            and entry['label'] not in valid_names
        )
    else:
        previous_labels = {e['label'] for e in discover_expirations(TAG_D1, None)} if TAG_D1 else set()
        missing_expiries = sorted(
            label for label in previous_labels - valid_names
            if (expiry_iso(label, reference_iso) or reference_iso) > reference_iso
        )
    aggregate_model = aggregate_model_summary(models, SPOT, missing_expiries)
    profile, roots = aggregate_model['profile'], aggregate_model['flips']
    agg_gex = []
    for sk in all_sk:
        contributions = [gex[sk] for gex in gex_by_exp.values() if sk in gex]
        if any(row['partial'] for row in contributions):
            agg_gex.append({'s': sk, 'c': None, 'p': None, 'n': None})
            continue
        c = sum(row['c'] for row in contributions)
        p = sum(row['p'] for row in contributions)
        agg_gex.append({'s': sk, 'c': round(c), 'p': round(p), 'n': round(c+p)})
    flip = min(roots, key=lambda x: abs(x-SPOT)) if roots else None
    known_strikes = [row for row in agg_gex if row['n'] is not None]
    dominant = max(known_strikes, key=lambda x: abs(x['n'])) if known_strikes else {'s': 0, 'n': None}
    gt = {k: round(sum(vv['n'] for vv in gex_by_exp[k].values())) if gex_by_exp[k] and all(not vv['partial'] for vv in gex_by_exp[k].values()) else None for k in gex_by_exp}
    gt_all = sum(gt.values()) if not missing_expiries and all(value is not None for value in gt.values()) else None
    concentration = compute_concentration({v['key']: gt[v['key']] for v in VENCIMENTOS}, gt_all)
    print(f"  GEX: {gf(gt_all)} | Flip: {flip} | Dom: K{dominant['s']}")

    from bova11_exposure_scenarios import static_gex_scenario, removal_scenarios
    chains = {v['name']: fech_d[v['key']] for v in VENCIMENTOS}
    static_scenario = static_gex_scenario(chains, SPOT, session_iso=reference_iso)
    removal = removal_scenarios(chains, SPOT, session_iso=reference_iso, tag=TAG_D)
    from bova11_exposure_scenarios import estimated_static_removals
    estimated = []
    if not missing_expiries and iv_estimates.get('surface') and all(chains.values()):
        estimated = estimated_static_removals(iv_estimates['surface'], SPOT, reference_iso, DEFAULT_RATE)
    gex_scenarios_json = json.dumps(
        {'static': static_scenario, 'removal': removal, 'estimated': estimated},
        ensure_ascii=False, allow_nan=False,
    )

    agg_ranks = build_agg_ranks(rankings, VENCIMENTOS)

    # ═══════════════════════════════════
    # JSON PREP
    # ═══════════════════════════════════
    rankings_json = json.dumps(rankings, ensure_ascii=False)
    keys_js = json.dumps([v['key'] for v in VENCIMENTOS])
    names_js = json.dumps([v['name'] for v in VENCIMENTOS])
    agg_ranks_json = json.dumps(agg_ranks, ensure_ascii=False)

    exp_list = []
    for v in VENCIMENTOS:
        k = v['key']
        r = rankings[k]
        metrics = concentration['items'].get(k, {})
        exp_list.append({
            'key': k, 'name': v['name'], 'color': v['color'], 'gex': gt[k],
            'exp_date': expiry_iso(v['name'], reference_iso),
            'dte': expiry_dte(v['name'], reference_iso),
            'gross_share_pct': metrics.get('gross_share_pct'),
            'net_contribution_pct': metrics.get('net_contribution_pct'),
            'iv_c_atm': r['iv_c_atm'], 'div_c_atm': r['div_c_atm'],
            'iv_c_atm_origin': r.get('iv_c_atm_origin'), 'iv_c_atm_label': r.get('iv_c_atm_label'),
            'iv_c_atm1_origin': r.get('iv_c_atm1_origin'), 'iv_c_atm1_label': r.get('iv_c_atm1_label'),
            'iv_c_atm_estimated': r.get('iv_c_atm_estimated'),
            'iv_c_atm_estimated1': r.get('iv_c_atm_estimated1'),
            'div_c_atm_estimated': r.get('div_c_atm_estimated'),
            'iv_c_atm_method': r.get('iv_c_atm_method'),
            'iv_c_atm_methods': r.get('iv_c_atm_methods'),
            'iv_c_atm_origins': r.get('iv_c_atm_origins'),
            'iv_c_atm_points': r.get('iv_c_atm_points'),
            'iv_c_atm_strikes': r.get('iv_c_atm_strikes'),
            'iv_c_atm_radius': r.get('iv_c_atm_radius'),
            'iv_c_atm_source': r.get('iv_c_atm_source'),
            'iv_c_atm_reason': r.get('iv_c_atm_reason'),
            'iv_p_atm': r['iv_p_atm'], 'div_p_atm': r['div_p_atm'],
            'mp': r['mp'],
            'pcr_oi': r['pcr_oi'], 'dpcr_oi': r['dpcr_oi'],
            'pcr_vol': r['pcr_vol'], 'dpcr_vol': r['dpcr_vol'],
            'coi': r['coi'], 'poi': r['poi'], 'dcoi': r['dcoi'], 'dpoi': r['dpoi'],
            'cvol': r['cvol'], 'pvol': r['pvol'],
            'd_cvol': r['d_cvol'], 'd_pvol': r['d_pvol'], 'd_tvol': r['d_tvol'],
            'comparable': r.get('comparable'),
        })
    exp_json = json.dumps(exp_list, ensure_ascii=False)
    agg_gex_json = json.dumps(agg_gex, ensure_ascii=False)

    # GEX por strike POR VENCIMENTO (para tabs individuais)
    gex_per_exp = {}
    for v in VENCIMENTOS:
        k = v['key']
        gex_map = gex_by_exp[k]
        strikes_sorted = sorted(gex_map)
        gex_strikes = [{'s': s, **{key: round(gex_map[s][key]) if not gex_map[s]['partial'] else None for key in ('c','p','n')}} for s in strikes_sorted]
        exp_flip = models[k]['flip']
        known = [row for row in gex_strikes if row['n'] is not None]
        exp_dom = max(known, key=lambda x: abs(x['n'])) if known else {'s': 0, 'n': None}
        oi_total = sum(row['oi_total'] for row in gex_map.values())
        gamma_coverage = sum(row['oi_with_gamma'] for row in gex_map.values()) / oi_total if oi_total else 0
        metrics = concentration['items'].get(k, {})
        gex_per_exp[k] = {
            'strikes': gex_strikes,
            'net': gt[k],
            'exp_date': expiry_iso(v['name'], reference_iso),
            'dte': expiry_dte(v['name'], reference_iso),
            'gross_share_pct': metrics.get('gross_share_pct'),
            'net_contribution_pct': metrics.get('net_contribution_pct'),
            'flip': exp_flip,
            'dom_s': exp_dom['s'],
            'dom_n': exp_dom['n'],
            'regime': models[k]['regime'], 'iv_coverage': models[k]['iv_coverage'],
            'gamma_coverage': gamma_coverage, 'oi_total': oi_total,
            'comparable': rankings[k].get('comparable'),
            'iv_c_atm_origin': rankings[k].get('iv_c_atm_origin'),
            'iv_c_atm_label': rankings[k].get('iv_c_atm_label'),
            'iv_c_atm_estimated': rankings[k].get('iv_c_atm_estimated'),
            'iv_c_atm_reason': rankings[k].get('iv_c_atm_reason'),
        }
    total_oi = sum(row['oi_total'] for row in gex_per_exp.values())
    gamma_coverage_total = sum(row['oi_total'] * row['gamma_coverage'] for row in gex_per_exp.values()) / total_oi if total_oi else 0
    gex_per_exp['AGG'] = {'iv_coverage': aggregate_model['iv_coverage'],
        'gamma_coverage': gamma_coverage_total,
        'regime': aggregate_model['regime'],
        'missing_expiries': missing_expiries, 'flips': roots,
        'gross_total': concentration['gross_total'],
        'net_total': concentration['net_total'],
        'comparable': aggregate_comparable,
        'iv_call_atm_origins': iv_origin_summary}
    gex_per_exp_json = json.dumps(gex_per_exp, ensure_ascii=False)
    coverage = {
        'missing_expiries': missing_expiries,
        'iv_coverage': aggregate_model['iv_coverage'],
        'gamma_coverage': gamma_coverage_total,
        'expiries_present': len(VENCIMENTOS),
        'comparable': aggregate_comparable,
        'iv_call_atm_origins': iv_origin_summary,
    }
    coverage_json = json.dumps(coverage, ensure_ascii=False)

    # ═══════════════════════════════════════════════════
    # GENERATE HTMLs
    # ═══════════════════════════════════════════════════
    generate_html1(rankings_json, keys_js, names_js, agg_ranks_json, SPOT, TAG_D1 or TAG_D, TAG_D, DATA_D1, DATA_D,
                   reference_year=reference_year, coverage_json=coverage_json)
    generate_html2(exp_json, agg_gex_json, gex_per_exp_json, keys_js, names_js, gt, gt_all, flip, dominant, SPOT, TAG_D1 or TAG_D, TAG_D, DATA_D1, DATA_D,
                   reference_year=reference_year, coverage_json=coverage_json,
                   gex_scenarios_json=gex_scenarios_json)
    print("\n  CONCLUÍDO ✅")


# ═══════════════════════════════════════
# HTML GENERATION
# ═══════════════════════════════════════
def _safe_coverage_dict(coverage_json):
    try:
        data = json.loads(coverage_json or '{}')
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def format_comparable_note(coverage_json):
    coverage = _safe_coverage_dict(coverage_json)
    comp = coverage.get('comparable') or {}
    if not comp:
        return ''
    attrs = []
    for field in ('delta_oi', 'delta_volume', 'comparable_series', 'd_series',
                  'entered_series', 'exited_series', 'coverage'):
        value = comp.get(field)
        if value is not None:
            attrs.append(f'data-comparable-{field}="{value}"')
    text = (
        f'Contratos comparáveis: {escape(str(comp.get("label") or ""))} · '
        f'ΔOI comparável {comp.get("delta_oi") if comp.get("delta_oi") is not None else "N/A"} · '
        f'ΔVolume comparável {comp.get("delta_volume") if comp.get("delta_volume") is not None else "N/A"} · '
        f'entradas {comp.get("entered_series") if comp.get("entered_series") is not None else "N/A"} / '
        f'saídas {comp.get("exited_series") if comp.get("exited_series") is not None else "N/A"} '
        '(entradas e saídas não são fluxo; totais observados intactos; '
        f'{"parcial" if comp.get("partial") else "completo"}).'
    )
    origins = coverage.get('iv_call_atm_origins') or {}
    details = [d for d in (origins.get('details') or []) if isinstance(d, dict)]
    if details:
        parts = []
        for d in details:
            if d.get('origin') == 'estimated' and d.get('value') is not None:
                parts.append(f'{d.get("name")}: {d["value"]:.2f}% (Estimado via superfície)')
            elif d.get('origin') == 'observed' and d.get('value') is not None:
                parts.append(f'{d.get("name")}: {d["value"]:.2f}% (Observado)')
            else:
                parts.append(f'{d.get("name")}: Indisponível')
        text += ' IV Call ATM — ' + '; '.join(parts) + '.'
    return f'<p class="method-note comparable-note" {" ".join(attrs)}>{text}</p>'


def generate_html1(rankings_json, keys_js, names_js, agg_ranks_json, SPOT, TAG_D1, TAG_D, DATA_D1, DATA_D,
                   reference_year=None, coverage_json=None):
    """HTML 1: Rankings + Tabela + Gregas + Agregado."""
    html = HTML1_TEMPLATE
    for k, v in {
        '__DATA_D1__': DATA_D1, '__DATA_D__': DATA_D, '__ANO__': reference_year or ANO,
        '__SPOT__': f"{SPOT:.2f}", '__SPOT_NUM__': f"{SPOT:.2f}",
        '__RANKINGS_JSON__': rankings_json, '__KEYS_JS__': keys_js,
        '__NAMES_JS__': names_js, '__AGG_RANKS_JSON__': agg_ranks_json,
        '__COVERAGE_JSON__': coverage_json or '{}',
        '__COMPARABLE_NOTE__': format_comparable_note(coverage_json),
    }.items():
        html = html.replace(k, str(v))
    out = os.path.join(OUTPUT_DIR, f"bova11_rankings_pro_{TAG_D1}_vs_{TAG_D}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"\n  ✅ HTML 1 (Rankings PRO): {out}")


def generate_html2(exp_json, agg_gex_json, gex_per_exp_json, keys_js, names_js, gt, gt_all, flip, dominant, SPOT, TAG_D1, TAG_D, DATA_D1, DATA_D,
                   reference_year=None, coverage_json=None, gex_scenarios_json=None):
    """HTML 2: GEX por vencimento + agregado."""
    metadata = json.loads(gex_per_exp_json).get('AGG', {})
    exp_entries = json.loads(exp_json)
    gross_entries = [entry for entry in exp_entries if entry.get('gross_share_pct') is not None]
    net_entries = [entry for entry in exp_entries if entry.get('net_contribution_pct') is not None]
    concentration_note = 'Concentração bruta indisponível.'
    if gross_entries:
        leader = max(gross_entries, key=lambda entry: entry['gross_share_pct'])
        contribution = max(net_entries, key=lambda entry: abs(entry['net_contribution_pct'])) if net_entries else None
        note = (
            f'Concentração bruta: {leader["name"]} · '
            f'<span data-share="{leader["gross_share_pct"]:.2f}">{format_pct_br(leader["gross_share_pct"])}</span> '
            f'da soma dos módulos por vencimento'
        )
        if contribution:
            relation = 'mesmo sinal do agregado' if contribution['net_contribution_pct'] >= 0 else 'sinal oposto ao agregado'
            note += (
                f'; contribuição líquida: {contribution["name"]} · '
                f'<span data-contribution="{contribution["net_contribution_pct"]:.2f}">'
                f'{format_pct_br(contribution["net_contribution_pct"], signed=True)}</span> '
                f'do GEX líquido ({relation})'
            )
        concentration_note = note + '.'
    gex_color = "neut" if gt_all is None else "pos" if gt_all >= 0 else "neg"
    reg = metadata.get('regime', 'Indisponível')
    reg_color = 'pos' if reg == 'Long Gamma' else 'neg' if reg == 'Short Gamma' else 'neut'
    html = HTML2_TEMPLATE
    for k, v in {
        '__DATA_D__': DATA_D, '__DATA_D1__': DATA_D1, '__ANO__': reference_year or ANO,
        '__SPOT__': f"{SPOT:.2f}",
        '__FLIP__': str(flip if flip is not None else "–"),
        '__GEX_COLOR__': gex_color,
        '__GEX_ALL__': gf(gt_all),
        '__DOM_K__': str(int(dominant['s'])),
        '__DOM_GEX__': gf(dominant['n']),
        '__REG__': reg, '__REG_COLOR__': reg_color,
        '__RMIN__': 'Todos os strikes', '__RMAX__': 'sem corte',
        '__EXP_JSON__': exp_json, '__AGG_JSON__': agg_gex_json,
        '__GEX_PER_EXP_JSON__': gex_per_exp_json,
        '__KEYS_JS__': keys_js, '__NAMES_JS__': names_js,
        '__COVERAGE_JSON__': coverage_json or '{}',
        '__CONCENTRATION_NOTE__': concentration_note,
        '__COMPARABLE_NOTE__': format_comparable_note(coverage_json),
        '__GEX_SCENARIOS_JSON__': gex_scenarios_json or '{}',
    }.items():
        html = html.replace(k, str(v))
    out = os.path.join(OUTPUT_DIR, f"bova11_gex_pro_{TAG_D1}_vs_{TAG_D}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  ✅ HTML 2 (GEX): {out}")


# ═══════════════════════════════════════════════════════════
# HTML TEMPLATES  (raw strings to avoid JS ${} conflicts)
# ═══════════════════════════════════════════════════════════

HTML1_TEMPLATE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>BOVA11 PRO — Rankings __DATA_D1__→__DATA_D__/__ANO__</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<script src="shared.js"></script>
<style>
:root{
  --bg:#f3f5f7; --surface:#ffffff; --surface-2:#f7f9fb; --surface-3:#eef3f8;
  --border:#dce2e8; --border-strong:#c9d3dd; --text:#111827; --muted:#5f6b7a;
  --soft:#7a8696; --accent:#2563eb; --accent-soft:rgba(37,99,235,.08);
  --positive:#15803d; --negative:#c2413b; --warning:#b7791f; --cyan:#0f7b9b;
  --font:'Instrument Sans',system-ui,sans-serif; --mono:'JetBrains Mono',monospace;
  --shadow:0 18px 45px rgba(17,24,39,.06);
}
[data-theme="dark"]{
  --bg:#0f141b; --surface:#141b23; --surface-2:#19212b; --surface-3:#1f2933;
  --border:#273240; --border-strong:#334155; --text:#e5ebf3; --muted:#a3afbf;
  --soft:#7d8a9b; --accent:#6ea8ff; --accent-soft:rgba(110,168,255,.12);
  --positive:#4ade80; --negative:#f87171; --warning:#f6c768; --cyan:#67e8f9;
  --shadow:0 22px 50px rgba(0,0,0,.28);
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{max-width:100%;overflow-x:hidden}
body{background:var(--bg);color:var(--text);font-family:var(--font);font-size:14px;-webkit-font-smoothing:antialiased}
button{font:inherit}
button:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.page{max-width:1480px;width:100%;margin:0 auto;padding:28px 24px 44px;min-width:0}
.page-header{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;margin-bottom:18px;flex-wrap:wrap}
.page-copy{max-width:68ch;min-width:0}
.page-kicker{font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--soft);margin-bottom:10px}
.page-header h1{font-size:1.7rem;letter-spacing:-.05em;line-height:1.05}
.page-desc{margin-top:8px;color:var(--muted);line-height:1.45}
.page-tools{display:flex;align-items:flex-start;gap:10px}
.theme-toggle{border:1px solid var(--border);background:var(--surface);color:var(--text);border-radius:999px;padding:9px 14px;min-height:44px;cursor:pointer;transition:border-color .2s,color .2s}
.theme-toggle:hover{border-color:var(--accent);color:var(--accent)}
.theme-toggle.hidden{display:none}
.scope{background:var(--surface);border:1px solid var(--border);border-radius:22px;padding:18px 20px;box-shadow:var(--shadow);display:flex;justify-content:space-between;gap:16px;align-items:flex-start;flex-wrap:wrap}
.scope-copy{max-width:70ch;min-width:0}
.scope-label{font:.72rem var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--soft);margin-bottom:8px}
.scope h2{font-size:1.2rem;letter-spacing:-.03em;margin-bottom:6px}
.scope p{color:var(--muted);line-height:1.45}
.view-switch{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-start}
.exp-tabs,.view-switch{margin-top:14px}
.exp-tabs{display:flex;gap:8px;flex-wrap:wrap}
.tab,.view-btn{border:1px solid var(--border);background:var(--surface);color:var(--muted);border-radius:999px;padding:10px 14px;min-height:44px;cursor:pointer;transition:border-color .2s,background .2s,color .2s}
.tab:hover,.view-btn:hover{border-color:var(--accent);color:var(--text)}
.tab.active,.view-btn.active{background:var(--accent-soft);border-color:rgba(37,99,235,.2);color:var(--accent)}
.summary-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:16px 0}
.kpi{background:var(--surface);border:1px solid var(--border);border-radius:18px;padding:14px 16px;box-shadow:var(--shadow);min-width:0}
.kpi .label{font:.68rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.kpi .value{margin-top:8px;font-size:1.5rem;font-weight:700;letter-spacing:-.04em;overflow-wrap:anywhere}
.kpi .detail{margin-top:6px;color:var(--muted);font-size:.8rem;line-height:1.4}
.view-panel{display:none;min-width:0}
.view-panel.active{display:block}
.summary-layout{display:grid;grid-template-columns:1.1fr .9fr;gap:14px;margin-bottom:14px}
.panel{background:var(--surface);border:1px solid var(--border);border-radius:22px;padding:18px;box-shadow:var(--shadow);min-width:0}
.panel + .panel{margin-top:14px}
.panel-head{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;margin-bottom:12px;flex-wrap:wrap}
.panel-head > *{min-width:0}
.panel-head h3{font-size:1.02rem;letter-spacing:-.03em}
.panel-kicker{font:.72rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.panel-sub{color:var(--muted);font-size:.82rem;line-height:1.4}
.signal-list{display:grid;gap:10px}
.signal-row{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-top:1px solid var(--border);flex-wrap:wrap}
.signal-row > div{min-width:0}
.signal-row:first-child{padding-top:0;border-top:none}
.signal-row strong{display:block;font-size:.9rem;letter-spacing:-.01em}
.signal-row span{display:block;margin-top:3px;color:var(--muted);font-size:.78rem;line-height:1.4}
.signal-value{text-align:right;white-space:nowrap;font:700 .98rem var(--mono);margin-left:auto}
.pos{color:var(--positive)} .neg{color:var(--negative)} .neut{color:var(--muted)} .warn{color:var(--warning)} .cyn{color:var(--cyan)}
.strike-list{display:grid;gap:10px}
.strike-item{padding:12px 14px;border:1px solid var(--border);border-radius:16px;background:var(--surface-2);min-width:0}
.strike-top{display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap}
.strike-top strong{font-size:.95rem}
.strike-top span{font:700 .95rem var(--mono)}
.strike-meta{margin-top:4px;color:var(--muted);font-size:.78rem;line-height:1.4;overflow-wrap:anywhere}
.section-title{font:.8rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft);margin:18px 0 10px}
.table-wrap{width:100%;max-width:100%;overflow:auto;max-height:560px;border-top:1px solid var(--border)}
table{width:100%;border-collapse:collapse}
th,td{padding:11px 10px;border-bottom:1px solid var(--border);text-align:right;white-space:nowrap;font-size:.83rem}
th{position:sticky;top:0;background:var(--surface);z-index:2;color:var(--soft);font:500 .68rem var(--mono);letter-spacing:.08em;text-transform:uppercase}
th:first-child,td:first-child{text-align:left}
tr.focus{background:var(--accent-soft)}
.grid-2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px}
.grid-2 > *{min-width:0}
@media(max-width:1180px){.summary-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:960px){.summary-layout,.grid-2{grid-template-columns:minmax(0,1fr)}}
@media(max-width:720px){
  .page{padding:20px 14px 32px}
  .page-header,.scope{flex-direction:column}
  .summary-grid{grid-template-columns:1fr 1fr}
  .summary-layout{grid-template-columns:minmax(0,1fr)}
}
@media(max-width:360px){
  .page{padding:16px 10px 28px}
  .summary-grid{grid-template-columns:1fr}
  .panel{padding:14px}
  .tab,.view-btn,.theme-toggle{padding:10px 12px}
}
</style>
</head>
<body>
<div class="page">
  <header class="page-header">
    <div class="page-copy">
      <div class="page-kicker">Hoje / Rankings</div>
      <h1>Rankings & Overview</h1>
      <p class="page-desc">__DATA_D1__ → __DATA_D__/__ANO__ · Spot __SPOT__ · resumo primeiro, detalhe sob demanda.</p>
      __COMPARABLE_NOTE__
    </div>
    <div class="page-tools">
      <button id="theme-toggle" class="theme-toggle" aria-label="Alternar tema claro e escuro" onclick="toggleTheme()">Tema</button>
    </div>
  </header>

  <section class="scope">
    <div class="scope-copy">
      <div class="scope-label" id="scopeLabel">Agregado do dia</div>
      <h2 id="scopeTitle">Leitura consolidada dos vencimentos</h2>
      <p id="scopeDesc">Dados, mudança e cobertura antes do detalhe por strike.</p>
    </div>
    <div class="view-switch" id="viewSel"></div>
  </section>

  <div class="exp-tabs" id="expTabs"></div>
  <div class="summary-grid" id="kpis"></div>

  <div id="vSummary" class="view-panel"></div>
  <div id="vTable" class="view-panel"></div>
  <div id="vGreeks" class="view-panel"></div>
</div>

<script>
const D = __RANKINGS_JSON__;
const KEYS = __KEYS_JS__;
const NAMES = __NAMES_JS__;
const AGG = __AGG_RANKS_JSON__;
const COVERAGE = __COVERAGE_JSON__;
const SPOT = __SPOT_NUM__;
const REPORT_YEAR = '__ANO__';
let cur = 'AGG';
let view = 'summary';

const cc = c => ({red:'var(--negative)', blu:'var(--accent)', grn:'var(--positive)', yel:'var(--warning)', pur:'var(--accent)', org:'var(--warning)', cyn:'var(--cyan)'}[c] || 'var(--accent)');
const fI = n => { if(n == null) return '–'; const a = Math.abs(n); return a >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : a >= 1e3 ? (n / 1e3).toFixed(0) + 'k' : String(Math.round(n)); };
const fP = n => n == null ? '–' : `${n >= 0 ? '+' : ''}${n.toFixed(2)}pp`;
const fPct = n => n == null ? '–' : `${n >= 0 ? '+' : ''}${n.toFixed(1)}%`;
const fNum = (n, d = 2) => n == null ? '–' : n.toFixed(d);
const pc = n => n == null ? 'neut' : n >= 0 ? 'pos' : 'neg';
const nullableSum = values => values.every(value => value != null) ? values.reduce((a, b) => a + b, 0) : null;
const ivOrigin = e => e.iv_c_atm_origin || (e.iv_c_atm != null ? 'observed' : 'unavailable');
const ivOriginLabel = o => o === 'observed' ? 'Observado' : o === 'estimated' ? 'Estimado' : 'Indisponível';
const ivCallValue = e => {
  const o = ivOrigin(e);
  if (o === 'observed') return `${e.iv_c_atm}% <span class="badge-sm">Observado</span>`;
  if (o === 'estimated' && e.iv_c_atm_estimated != null) return `${e.iv_c_atm_estimated}% <span class="badge-sm">Estimado</span>`;
  return `N/A <span class="badge-sm">Indisponível</span>`;
};
const comparableLine = e => {
  const c = e.comparable || {};
  return `${c.label || 'Séries comparáveis indisponíveis'} · ΔOI comparável ${c.delta_oi == null ? 'N/A' : c.delta_oi} · ΔVolume comparável ${c.delta_volume == null ? 'N/A' : c.delta_volume} · entradas ${c.entered_series == null ? 'N/A' : c.entered_series} / saídas ${c.exited_series == null ? 'N/A' : c.exited_series} (não são fluxo)`;
};
const signedDelta = n => n == null ? 'N/A' : (n > 0 ? '+' : '') + n.toLocaleString('pt-BR', {maximumFractionDigits:2});
const rowsForScope = () => cur === 'AGG' ? AGG : D[cur].strikes;
const getCurrent = () => cur === 'AGG' ? null : D[cur];

function pickTop(rows, key, mode = 'abs') {
  const valid = rows.filter(row => row[key] != null);
  if (!valid.length) return null;
  const sorted = [...valid].sort((a, b) => {
    const av = mode === 'abs' ? Math.abs(a[key]) : a[key];
    const bv = mode === 'abs' ? Math.abs(b[key]) : b[key];
    return bv - av;
  });
  return sorted[0];
}

function renderTabs() {
  const el = document.getElementById('expTabs');
  const tabs = [`<button class="tab ${cur === 'AGG' ? 'active' : ''}" data-k="AGG">Agregado</button>`];
  KEYS.forEach((key, index) => {
    tabs.push(`<button class="tab ${cur === key ? 'active' : ''}" data-k="${key}" style="${cur === key ? `border-color:${cc(D[key].color)};color:${cc(D[key].color)}` : ''}">${NAMES[index]}</button>`);
  });
  el.innerHTML = tabs.join('');
  el.querySelectorAll('.tab').forEach(tab => {
    tab.onclick = () => {
      cur = tab.dataset.k;
      if (cur === 'AGG' && view === 'greeks') view = 'summary';
      renderAll();
    };
  });
}

function renderViewSwitch() {
  const el = document.getElementById('viewSel');
  const views = [{id:'summary', label:'Resumo'}, {id:'table', label:'Tabela'}];
  if (cur !== 'AGG') views.push({id:'greeks', label:'Gregas'});
  if (!views.find(item => item.id === view)) view = 'summary';
  el.innerHTML = views.map(item => `<button class="view-btn ${view === item.id ? 'active' : ''}" data-view="${item.id}">${item.label}</button>`).join('');
  el.querySelectorAll('.view-btn').forEach(btn => {
    btn.onclick = () => {
      view = btn.dataset.view;
      renderAll();
    };
  });
}

function renderScope() {
  const label = document.getElementById('scopeLabel');
  const title = document.getElementById('scopeTitle');
  const desc = document.getElementById('scopeDesc');
  if (cur === 'AGG') {
    label.textContent = 'Agregado do dia';
    title.textContent = 'Leitura consolidada dos vencimentos';
    const cov = COVERAGE || {};
    const missing = (cov.missing_expiries || []).length ? ` · Ausentes: ${cov.missing_expiries.join(', ')}` : ' · Vencimentos completos';
    desc.textContent = `${KEYS.length} vencimentos · IV ${cov.iv_coverage == null ? 'N/A' : (cov.iv_coverage * 100).toFixed(1) + '%'} · Gamma ${cov.gamma_coverage == null ? 'N/A' : (cov.gamma_coverage * 100).toFixed(1) + '%'}${missing}`;
    return;
  }
  const e = D[cur];
  label.textContent = e.name;
  title.textContent = `Resumo técnico de ${e.name}`;
  desc.textContent = `Max pain em K${e.mp}, IV ATM e principais deslocamentos de volume/OI reunidos em uma única superfície.`;
}

function renderKPIs() {
  const el = document.getElementById('kpis');
  if (cur === 'AGG') {
    const sum = field => nullableSum(KEYS.map(key => D[key][field]));
    const tco = sum('coi'), tpo = sum('poi'), tcv = sum('cvol'), tpv = sum('pvol');
    const doi = COVERAGE.comparable?.delta_oi;
    const dvol = COVERAGE.comparable?.delta_volume;
    const pcr = tpo == null || tco == null ? 'N/A' : (tpo / Math.max(tco, 1)).toFixed(2);
    const cov = COVERAGE || {};
    el.innerHTML = [
      ['Vencimentos', KEYS.length, `IV ${cov.iv_coverage == null ? 'N/A' : (cov.iv_coverage * 100).toFixed(1) + '%'} · Gamma ${cov.gamma_coverage == null ? 'N/A' : (cov.gamma_coverage * 100).toFixed(1) + '%'}`, 'cyn'],
      ['OI Total', fI(nullableSum([tco, tpo])), `Call ${fI(tco)} · Put ${fI(tpo)}`, ''],
      ['ΔOI comparável', fI(doi), COVERAGE.comparable?.label || 'Sem base comparável', pc(doi)],
      ['Volume D', fI(nullableSum([tcv, tpv])), `Call ${fI(tcv)} · Put ${fI(tpv)}`, ''],
      ['PCR OI', pcr, `ΔVolume comparável ${dvol == null ? 'N/A' : (dvol >= 0 ? '+' : '') + fI(dvol)}`, pc(dvol)],
    ].map(([label, value, detail, tone]) => `<div class="kpi"><div class="label">${label}</div><div class="value ${tone}">${value}</div><div class="detail">${detail}</div></div>`).join('');
    return;
  }
  const e = D[cur];
  el.innerHTML = [
    ['Max Pain', e.mp == null ? 'N/A' : `K${e.mp}`, 'Ponto de equilíbrio do vencimento', ''],
    ['IV Call ATM · ' + ivOriginLabel(ivOrigin(e)), ivCallValue(e), e.iv_c_atm_origin === 'estimated' ? `Estimado via superfície · ${e.iv_c_atm_points || 0} strikes a até R$2 do spot` : `Δ ${fP(e.div_c_atm)}`, pc(e.div_c_atm)],
    ['IV Put ATM', e.iv_p_atm == null ? 'N/A' : `${e.iv_p_atm}%`, `Δ ${fP(e.div_p_atm)}`, pc(e.div_p_atm)],
    ['PCR OI', e.pcr_oi == null ? 'N/A' : e.pcr_oi, `Δ ${e.dpcr_oi == null ? 'N/A' : (e.dpcr_oi >= 0 ? '+' : '') + e.dpcr_oi.toFixed(2)}`, pc(e.dpcr_oi)],
    ['Volume D', fI(nullableSum([e.cvol, e.pvol])), `Δ comparável ${signedDelta(e.comparable?.delta_volume)}`, pc(e.comparable?.delta_volume)],
  ].map(([label, value, detail, tone]) => `<div class="kpi"><div class="label">${label}</div><div class="value ${tone}">${value}</div><div class="detail">${detail}</div></div>`).join('');
}

function signalRow(label, value, detail, tone = '') {
  return `<div class="signal-row"><div><strong>${label}</strong><span>${detail}</span></div><div class="signal-value ${tone}">${value}</div></div>`;
}

function strikeCard(title, value, meta, tone = '') {
  return `<div class="strike-item"><div class="strike-top"><strong>${title}</strong><span class="${tone}">${value}</span></div><div class="strike-meta">${meta}</div></div>`;
}

function renderSummary() {
  const rows = rowsForScope();
  const topVolume = pickTop(rows, 'tv', 'value');
  const topDeltaVol = pickTop(rows, 'dtv');
  const topDeltaCall = pickTop(rows, 'dco');
  const topDeltaPut = pickTop(rows, 'dpo');
  const topIvCall = pickTop(rows, cur === 'AGG' ? 'div_c' : 'c_ivd');
  const topIvPut = pickTop(rows, cur === 'AGG' ? 'div_p' : 'p_ivd');

  const topStrikeRows = [...rows].sort((a, b) => (b.tv || 0) - (a.tv || 0)).slice(0, 6);
  const strikeCards = topStrikeRows.map(row => {
    const ivCall = cur === 'AGG' ? row.div_c : row.c_ivd;
    return strikeCard(`K${row.s}`, fI(row.tv), `ΔVol ${row.dtv >= 0 ? '+' : ''}${fI(row.dtv)} · ΔIV Call ${ivCall == null ? '–' : fP(ivCall)}`, pc(row.dtv));
  }).join('');

  let summaryHtml = `
    <div class="summary-layout">
      <section class="panel">
        <div class="panel-head">
          <div><div class="panel-kicker">Resumo</div><h3>Top movimentos</h3></div>
          <div class="panel-sub">Destaques do período; detalhe por strike abaixo.</div>
        </div>
        <div class="signal-list">
          ${topVolume ? signalRow('Maior volume total', `K${topVolume.s} · ${fI(topVolume.tv)}`, `Call ${fI(topVolume.cv)} · Put ${fI(topVolume.pv)}`) : ''}
          ${topDeltaVol ? signalRow('Maior delta de volume', `K${topDeltaVol.s} · ${topDeltaVol.dtv >= 0 ? '+' : ''}${fI(topDeltaVol.dtv)}`, `ΔCall ${topDeltaVol.dcv >= 0 ? '+' : ''}${fI(topDeltaVol.dcv)} · ΔPut ${topDeltaVol.dpv >= 0 ? '+' : ''}${fI(topDeltaVol.dpv)}${cur === 'AGG' && topDeltaVol.partial ? ' · parcial' : ''}`, pc(topDeltaVol.dtv)) : ''}
          ${topDeltaCall ? signalRow('Maior delta de OI call', `K${topDeltaCall.s} · ${topDeltaCall.dco >= 0 ? '+' : ''}${fI(topDeltaCall.dco)}`, `OI D ${fI(topDeltaCall.co2)} · OI D-1 ${fI(topDeltaCall.co1)}${cur === 'AGG' && topDeltaCall.partial ? ' · parcial' : ''}`, pc(topDeltaCall.dco)) : ''}
          ${topDeltaPut ? signalRow('Maior delta de OI put', `K${topDeltaPut.s} · ${topDeltaPut.dpo >= 0 ? '+' : ''}${fI(topDeltaPut.dpo)}`, `OI D ${fI(topDeltaPut.po2)} · OI D-1 ${fI(topDeltaPut.po1)}${cur === 'AGG' && topDeltaPut.partial ? ' · parcial' : ''}`, pc(topDeltaPut.dpo)) : ''}
          ${topIvCall ? signalRow('Maior variação de IV call', `K${topIvCall.s} · ${fP(cur === 'AGG' ? topIvCall.div_c : topIvCall.c_ivd)}`, `Leitura de compressão ou expansão implícita`, pc(cur === 'AGG' ? topIvCall.div_c : topIvCall.c_ivd)) : ''}
          ${topIvPut ? signalRow('Maior variação de IV put', `K${topIvPut.s} · ${fP(cur === 'AGG' ? topIvPut.div_p : topIvPut.p_ivd)}`, `Útil para localizar assimetria de hedge`, pc(cur === 'AGG' ? topIvPut.div_p : topIvPut.p_ivd)) : ''}
        </div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <div><div class="panel-kicker">Foco</div><h3>Strikes de atenção</h3></div>
          <div class="panel-sub">Maior volume e deslocamento.</div>
        </div>
        <div class="strike-list">${strikeCards}</div>
      </section>
    </div>`;

  if (cur === 'AGG') {
    const rowsByExp = KEYS.map(key => D[key]).map(exp => `
      <tr>
        <td style="color:${cc(exp.color)}">${exp.name}</td>
        <td>${exp.mp == null ? 'N/A' : `K${exp.mp}`}</td>
        <td>${fI(nullableSum([exp.coi, exp.poi]))}</td>
        <td class="${pc(exp.comparable?.delta_oi)}">${signedDelta(exp.comparable?.delta_oi)}</td>
        <td>${fI(nullableSum([exp.cvol, exp.pvol]))}</td>
        <td class="${pc(exp.comparable?.delta_volume)}">${signedDelta(exp.comparable?.delta_volume)}</td>
        <td>${exp.pcr_oi == null ? 'N/A' : exp.pcr_oi}</td>
        <td>${ivCallValue(exp)}</td>
      </tr>`).join('');
    const comparableRows = KEYS.map(key => D[key]).map(exp => `<div class="method-note">${exp.name}: ${comparableLine(exp)}</div>`).join('');
    summaryHtml += `
      <section class="panel">
        <div class="panel-head">
          <div><div class="panel-kicker">Cobertura</div><h3>Resumo por vencimento</h3></div>
          <div class="panel-sub">Comparação entre vencimentos ativos.</div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Vencimento</th><th>Max Pain</th><th>OI Total</th><th>ΔOI comparável</th><th>Volume</th><th>ΔVolume comparável</th><th>PCR OI</th><th>IV C ATM</th></tr></thead>
            <tbody>${rowsByExp}</tbody>
          </table>
        </div>
        ${comparableRows}
      </section>`;
  } else {
    const exp = D[cur];
    const topPriceCall = pickTop(rows, 'cp_pct');
    const topPricePut = pickTop(rows, 'pp_pct');
    summaryHtml += `
      <section class="panel">
        <div class="panel-head">
          <div><div class="panel-kicker">Contexto</div><h3>Leitura do vencimento</h3></div>
          <div class="panel-sub">Síntese do vencimento; tabela completa sob demanda.</div>
        </div>
        <div class="signal-list">
          ${signalRow('OI total', fI(nullableSum([exp.coi, exp.poi])), `Call ${fI(exp.coi)} · Put ${fI(exp.poi)}`)}
          ${signalRow('ΔOI comparável', signedDelta(exp.comparable?.delta_oi), exp.comparable?.label || 'N/A', pc(exp.comparable?.delta_oi))}
          ${signalRow('Contratos comparáveis', (exp.comparable && exp.comparable.comparable_series != null ? `${exp.comparable.comparable_series} de ${exp.comparable.d_series}` : 'N/A'), comparableLine(exp), '')}
          ${signalRow('IV Call ATM', ivCallValue(exp), exp.iv_c_atm_origin === 'estimated' ? `Estimado via superfície · Δ observado indisponível` : `Δ ${fP(exp.div_c_atm)}`, pc(exp.div_c_atm))}
          ${signalRow('PCR volume', exp.pcr_vol, `Δ ${exp.dpcr_vol == null ? 'N/A' : exp.dpcr_vol.toFixed(2)} vs D-1`, pc(exp.dpcr_vol))}
          ${topPriceCall ? signalRow('Maior alta de call', `K${topPriceCall.s} · ${fPct(topPriceCall.cp_pct)}`, `Preço ${topPriceCall.c_last1.toFixed(2)} → ${topPriceCall.c_last2.toFixed(2)}`, pc(topPriceCall.cp_pct)) : ''}
          ${topPricePut ? signalRow('Maior alta de put', `K${topPricePut.s} · ${fPct(topPricePut.pp_pct)}`, `Preço ${topPricePut.p_last1.toFixed(2)} → ${topPricePut.p_last2.toFixed(2)}`, pc(topPricePut.pp_pct)) : ''}
        </div>
      </section>`;
  }

  document.getElementById('vSummary').innerHTML = summaryHtml;
}

function renderTable() {
  const rows = [...rowsForScope()].sort((a, b) => a.s - b.s);
  let head = '';
  let body = '';
  let note = '';
  if (cur === 'AGG') {
    head = '<tr><th>Strike</th><th>OI Call D-1</th><th>OI Call D</th><th>ΔOI Call</th><th>OI Put D-1</th><th>OI Put D</th><th>ΔOI Put</th><th>Vol Call</th><th>Vol Put</th><th>ΔVol Total</th><th>ΔIV Call</th><th>ΔIV Put</th></tr>';
    body = rows.map(row => `
      <tr class="${Math.abs(row.s - SPOT) < 1.5 ? 'focus' : ''}">
        <td>K${row.s}</td>
        <td>${fI(row.co1)}</td><td>${fI(row.co2)}</td><td class="${pc(row.dco)}">${row.dco == null ? '–' : (row.dco >= 0 ? '+' : '') + fI(row.dco)}</td>
        <td>${fI(row.po1)}</td><td>${fI(row.po2)}</td><td class="${pc(row.dpo)}">${row.dpo == null ? '–' : (row.dpo >= 0 ? '+' : '') + fI(row.dpo)}</td>
        <td>${fI(row.cv)}</td><td>${fI(row.pv)}</td><td class="${pc(row.dtv)}">${row.dtv == null ? '–' : (row.dtv >= 0 ? '+' : '') + fI(row.dtv)}</td>
        <td class="${pc(row.div_c)}">${row.div_c == null ? '–' : fP(row.div_c)}</td>
        <td class="${pc(row.div_p)}">${row.div_p == null ? '–' : fP(row.div_p)}</td>
      </tr>`).join('');
    const partialRows = rows.filter(row => row.d1_partial || row.delta_partial);
    const partialNames = [...new Set(partialRows.flatMap(row => [...(row.d1_missing || []), ...(row.delta_missing || [])]))];
    if (partialRows.length) {
      note = `<div class="method-note">Base D-1 / Δ parcial em ${partialRows.length} de ${rows.length} strikes${partialNames.length ? `: sem base D-1 em ${partialNames.join(', ')}` : ''}. D-1 e variações somam apenas os vencimentos com dado observado; ausência não é zero.</div>`;
    }
  } else {
    head = '<tr><th>Strike</th><th>Call D-1</th><th>Call D</th><th>ΔPreço Call</th><th>Put D-1</th><th>Put D</th><th>ΔPreço Put</th><th>ΔOI Call</th><th>ΔOI Put</th><th>ΔVol Total</th><th>ΔIV Call</th><th>ΔIV Put</th></tr>';
    body = rows.map(row => `
      <tr class="${Math.abs(row.s - SPOT) < 1.5 ? 'focus' : ''}">
        <td>K${row.s}</td>
        <td>${fNum(row.c_last1)}</td><td>${fNum(row.c_last2)}</td><td class="${pc(row.cp_pct)}">${fPct(row.cp_pct)}</td>
        <td>${fNum(row.p_last1)}</td><td>${fNum(row.p_last2)}</td><td class="${pc(row.pp_pct)}">${fPct(row.pp_pct)}</td>
        <td class="${pc(row.dco)}">${row.dco == null ? '–' : (row.dco >= 0 ? '+' : '') + fI(row.dco)}</td>
        <td class="${pc(row.dpo)}">${row.dpo == null ? '–' : (row.dpo >= 0 ? '+' : '') + fI(row.dpo)}</td>
        <td class="${pc(row.dtv)}">${row.dtv == null ? '–' : (row.dtv >= 0 ? '+' : '') + fI(row.dtv)}</td>
        <td class="${pc(row.c_ivd)}">${row.c_ivd == null ? '–' : fP(row.c_ivd)}</td>
        <td class="${pc(row.p_ivd)}">${row.p_ivd == null ? '–' : fP(row.p_ivd)}</td>
      </tr>`).join('');
  }

  document.getElementById('vTable').innerHTML = `
    <section class="panel">
      <div class="panel-head">
        <div><div class="panel-kicker">Detalhe</div><h3>${cur === 'AGG' ? 'Tabela agregada por strike' : `Tabela por strike — ${getCurrent().name}`}</h3></div>
        <div class="panel-sub">Abre o detalhe completo sem poluir a primeira dobra.</div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>${head}</thead>
          <tbody>${body}</tbody>
        </table>
      </div>
      ${note}
    </section>`;
}

function greekPanel(title, fields) {
  const rows = D[cur].strikes.filter(row => row.s >= 145 && row.s <= 180).sort((a, b) => a.s - b.s);
  const head = fields.map(field => `<th>${field.h}</th>`).join('');
  const body = rows.map(row => `
    <tr class="${Math.abs(row.s - SPOT) < 1.5 ? 'focus' : ''}">
      <td>K${row.s}</td>
      ${fields.map(field => {
        const value = row[field.k];
        const formatted = value == null ? '–' : value.toFixed(field.p || 4);
        return `<td class="${field.d ? pc(value) : ''}">${field.d && value != null && value > 0 ? '+' : ''}${formatted}</td>`;
      }).join('')}
    </tr>`).join('');
  return `
    <section class="panel">
      <div class="panel-head">
        <div><div class="panel-kicker">Gregas</div><h3>${title}</h3></div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Strike</th>${head}</tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
    </section>`;
}

function renderGreeks() {
  if (cur === 'AGG') {
    document.getElementById('vGreeks').innerHTML = '';
    return;
  }
  document.getElementById('vGreeks').innerHTML = `
    <div class="grid-2">
      ${greekPanel('Delta Call / Put', [{h:'ΔCall', k:'dc_delta', d:1, p:4}, {h:'Call D-1', k:'c_delta1', p:4}, {h:'Call D', k:'c_delta2', p:4}, {h:'ΔPut', k:'dp_delta', d:1, p:4}, {h:'Put D-1', k:'p_delta1', p:4}, {h:'Put D', k:'p_delta2', p:4}])}
      ${greekPanel('Gamma Call / Put', [{h:'ΔCall', k:'dc_gamma', d:1, p:6}, {h:'Call D-1', k:'c_gamma1', p:6}, {h:'Call D', k:'c_gamma2', p:6}, {h:'ΔPut', k:'dp_gamma', d:1, p:6}, {h:'Put D-1', k:'p_gamma1', p:6}, {h:'Put D', k:'p_gamma2', p:6}])}
      ${greekPanel('Theta Call / Put', [{h:'ΔCall', k:'dc_theta', d:1, p:4}, {h:'Call D-1', k:'c_theta1', p:4}, {h:'Call D', k:'c_theta2', p:4}, {h:'ΔPut', k:'dp_theta', d:1, p:4}, {h:'Put D-1', k:'p_theta1', p:4}, {h:'Put D', k:'p_theta2', p:4}])}
      ${greekPanel('Vega Call / Put', [{h:'ΔCall', k:'dc_vega', d:1, p:4}, {h:'Call D-1', k:'c_vega1', p:4}, {h:'Call D', k:'c_vega2', p:4}, {h:'ΔPut', k:'dp_vega', d:1, p:4}, {h:'Put D-1', k:'p_vega1', p:4}, {h:'Put D', k:'p_vega2', p:4}])}
    </div>`;
}

function showView() {
  document.querySelectorAll('.view-panel').forEach(panel => panel.classList.remove('active'));
  document.getElementById(view === 'summary' ? 'vSummary' : view === 'table' ? 'vTable' : 'vGreeks').classList.add('active');
}

function renderAll() {
  renderScope();
  renderTabs();
  renderViewSwitch();
  renderKPIs();
  renderSummary();
  renderTable();
  renderGreeks();
  showView();
}

renderAll();
</script>
</body>
</html>"""

HTML2_TEMPLATE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>BOVA11 — GEX __DATA_D__/__ANO__</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<script src="shared.js"></script>
<style>
:root{
  --bg:#f3f5f7; --surface:#ffffff; --surface-2:#f7f9fb; --surface-3:#eef3f8;
  --border:#dce2e8; --border-strong:#c9d3dd; --text:#111827; --muted:#5f6b7a;
  --soft:#7a8696; --accent:#2563eb; --accent-soft:rgba(37,99,235,.08);
  --positive:#15803d; --negative:#c2413b; --warning:#b7791f; --cyan:#0f7b9b;
  --font:'Instrument Sans',system-ui,sans-serif; --mono:'JetBrains Mono',monospace;
  --shadow:0 18px 45px rgba(17,24,39,.06);
}
[data-theme="dark"]{
  --bg:#0f141b; --surface:#141b23; --surface-2:#19212b; --surface-3:#1f2933;
  --border:#273240; --border-strong:#334155; --text:#e5ebf3; --muted:#a3afbf;
  --soft:#7d8a9b; --accent:#6ea8ff; --accent-soft:rgba(110,168,255,.12);
  --positive:#4ade80; --negative:#f87171; --warning:#f6c768; --cyan:#67e8f9;
  --shadow:0 22px 50px rgba(0,0,0,.28);
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{max-width:100%;overflow-x:hidden}
body{background:var(--bg);color:var(--text);font-family:var(--font);font-size:14px;-webkit-font-smoothing:antialiased}
button{font:inherit}
button:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.page{max-width:1440px;width:100%;margin:0 auto;padding:28px 24px 44px;min-width:0}
.page-header{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;margin-bottom:18px;flex-wrap:wrap}
.page-header > div{min-width:0}
.page-kicker{font:.72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--soft);margin-bottom:10px}
.page-header h1{font-size:1.7rem;letter-spacing:-.05em;line-height:1.05}
.page-desc{margin-top:8px;color:var(--muted);line-height:1.45;max-width:70ch}
.theme-toggle{border:1px solid var(--border);background:var(--surface);color:var(--text);border-radius:999px;padding:9px 14px;min-height:44px;cursor:pointer;transition:border-color .2s,color .2s}
.theme-toggle:hover{border-color:var(--accent);color:var(--accent)}
.theme-toggle.hidden{display:none}
.scope{background:var(--surface);border:1px solid var(--border);border-radius:22px;padding:18px 20px;box-shadow:var(--shadow);display:flex;justify-content:space-between;gap:16px;align-items:flex-start;flex-wrap:wrap}
.scope-copy{max-width:70ch;min-width:0}
.scope-label{font:.72rem var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--soft);margin-bottom:8px}
.scope h2{font-size:1.2rem;letter-spacing:-.03em;margin-bottom:6px}
.scope p{color:var(--muted);line-height:1.45}
.view-switch,.tabs{margin-top:14px;display:flex;gap:8px;flex-wrap:wrap}
.tab,.view-btn{border:1px solid var(--border);background:var(--surface);color:var(--muted);border-radius:999px;padding:10px 14px;min-height:44px;cursor:pointer;transition:border-color .2s,background .2s,color .2s}
.tab:hover,.view-btn:hover{border-color:var(--accent);color:var(--text)}
.tab.active,.view-btn.active{background:var(--accent-soft);border-color:rgba(37,99,235,.2);color:var(--accent)}
.summary-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin:16px 0}
.kpi{background:var(--surface);border:1px solid var(--border);border-radius:18px;padding:14px 16px;box-shadow:var(--shadow);min-width:0}
.kpi .label{font:.68rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.kpi .value{margin-top:8px;font-size:1.5rem;font-weight:700;letter-spacing:-.04em;overflow-wrap:anywhere}
.kpi .detail{margin-top:6px;color:var(--muted);font-size:.8rem;line-height:1.4}
.view-panel{display:none;min-width:0}
.view-panel.active{display:block}
.layout{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,.95fr);gap:14px;margin-bottom:14px}
.layout > *{min-width:0}
.panel{background:var(--surface);border:1px solid var(--border);border-radius:22px;padding:18px;box-shadow:var(--shadow);min-width:0}
.panel + .panel{margin-top:14px}
.panel-head{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;margin-bottom:12px;flex-wrap:wrap}
.panel-head > *{min-width:0}
.panel-head h3{font-size:1.02rem;letter-spacing:-.03em}
.panel-kicker{font:.72rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.panel-sub{color:var(--muted);font-size:.82rem;line-height:1.4}
.signal-list{display:grid;gap:10px}
.signal-row{display:flex;justify-content:space-between;gap:12px;padding:10px 0;border-top:1px solid var(--border);flex-wrap:wrap}
.signal-row > div{min-width:0}
.signal-row:first-child{padding-top:0;border-top:none}
.signal-row strong{display:block;font-size:.9rem;letter-spacing:-.01em}
.signal-row span{display:block;margin-top:3px;color:var(--muted);font-size:.78rem;line-height:1.4}
.signal-value{text-align:right;white-space:nowrap;font:700 .98rem var(--mono);margin-left:auto}
.pos{color:var(--positive)} .neg{color:var(--negative)} .neut{color:var(--muted)} .warn{color:var(--warning)} .cyn{color:var(--cyan)}
.bar-list{display:grid;gap:10px}
.bar-item{display:grid;gap:6px;padding:12px 14px;border:1px solid var(--border);border-radius:16px;background:var(--surface-2);min-width:0}
.bar-top{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.bar-top span{font:700 .95rem var(--mono)}
.bar-meta{font-size:.78rem;color:var(--muted);line-height:1.4;overflow-wrap:anywhere}
.bar-track{height:10px;border-radius:999px;background:var(--surface-3);overflow:hidden}
.bar-fill{height:100%;border-radius:999px}
.table-wrap{width:100%;max-width:100%;overflow:auto;max-height:600px;border-top:1px solid var(--border)}
table{width:100%;border-collapse:collapse}
th,td{padding:11px 10px;border-bottom:1px solid var(--border);text-align:right;white-space:nowrap;font-size:.83rem}
th{position:sticky;top:0;background:var(--surface);z-index:2;color:var(--soft);font:500 .68rem var(--mono);letter-spacing:.08em;text-transform:uppercase}
th:first-child,td:first-child{text-align:left}
tr.focus{background:var(--accent-soft)}
@media(max-width:1180px){.summary-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:960px){.layout{grid-template-columns:minmax(0,1fr)}}
@media(max-width:720px){
  .page{padding:20px 14px 32px}
  .page-header,.scope{flex-direction:column}
  .summary-grid{grid-template-columns:1fr 1fr}
}
@media(max-width:360px){
  .page{padding:16px 10px 28px}
  .summary-grid{grid-template-columns:1fr}
  .panel{padding:14px}
  .tab,.view-btn,.theme-toggle{padding:10px 12px}
}
</style>
</head>
<body>
<div class="page">
  <header class="page-header">
    <div>
      <div class="page-kicker">Hoje / GEX</div>
      <h1>GEX & MaxPain</h1>
      <p class="page-desc">__DATA_D1__ → __DATA_D__/__ANO__ · Spot __SPOT__ · agregado primeiro; participação bruta e contribuição líquida separadas.</p>
      __COMPARABLE_NOTE__
    </div>
    <div>
      <button id="theme-toggle" class="theme-toggle" aria-label="Alternar tema claro e escuro" onclick="toggleTheme()">Tema</button>
    </div>
  </header>

  <section class="scope">
    <div class="scope-copy">
      <div class="scope-label" id="scopeLabel">Agregado do dia</div>
      <h2 id="scopeTitle">Regime gamma consolidado</h2>
      <p id="scopeDesc">__CONCENTRATION_NOTE__</p>
    </div>
    <div class="view-switch" id="viewSel"></div>
  </section>

  <div class="tabs" id="gexTabs"></div>
  <div class="summary-grid" id="gexKpis"></div>

  <div id="gexSummary" class="view-panel"></div>
  <div id="gexDetail" class="view-panel"></div>
</div>

<script>
const EXP = __EXP_JSON__;
const AGG = __AGG_JSON__;
const GEX_EXP = __GEX_PER_EXP_JSON__;
const KEYS = __KEYS_JS__;
const NAMES = __NAMES_JS__;
const SPOT = parseFloat('__SPOT__');
const COVERAGE = __COVERAGE_JSON__;
const GEX_SCENARIOS = __GEX_SCENARIOS_JSON__;
const REPORT_YEAR = '__ANO__';
let gexCur = 'AGG';
let gexView = 'summary';

const cc = c => ({red:'var(--negative)', blu:'var(--accent)', grn:'var(--positive)', yel:'var(--warning)', pur:'var(--accent)', org:'var(--warning)', cyn:'var(--cyan)'}[c] || 'var(--accent)');
const pc = n => n == null ? 'neut' : n >= 0 ? 'pos' : 'neg';
const nullableSum = values => values.every(value => value != null) ? values.reduce((a, b) => a + b, 0) : null;
const fI = n => { if(n == null) return '–'; const a = Math.abs(n); return a >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : a >= 1e3 ? (n / 1e3).toFixed(0) + 'k' : String(Math.round(n)); };
const fG = n => n == null ? '–' : `${n >= 0 ? '+' : '−'}${fI(Math.abs(n))}`;
const ivOrigin = e => e.iv_c_atm_origin || (e.iv_c_atm != null ? 'observed' : 'unavailable');
const ivOriginLabel = o => o === 'observed' ? 'Observado' : o === 'estimated' ? 'Estimado' : 'Indisponível';
const ivCallValue = e => {
  const o = ivOrigin(e);
  if (o === 'observed') return `${e.iv_c_atm}% <span class="badge-sm">Observado</span>`;
  if (o === 'estimated' && e.iv_c_atm_estimated != null) return `${e.iv_c_atm_estimated}% <span class="badge-sm">Estimado</span>`;
  return `N/A <span class="badge-sm">Indisponível</span>`;
};
const comparableLine = e => {
  const c = e.comparable || {};
  return `${c.label || 'Séries comparáveis indisponíveis'} · ΔOI comparável ${c.delta_oi == null ? 'N/A' : c.delta_oi} · ΔVolume comparável ${c.delta_volume == null ? 'N/A' : c.delta_volume} · entradas ${c.entered_series == null ? 'N/A' : c.entered_series} / saídas ${c.exited_series == null ? 'N/A' : c.exited_series} (não são fluxo)`;
};
const fShare = (n, signed=false) => n == null ? 'N/A' : `${signed && n >= 0 ? '+' : ''}${n.toFixed(2).replace('.', ',')}%`;
const expLabel = exp => exp.exp_date && String(exp.exp_date).slice(0, 4) !== REPORT_YEAR ? `${exp.name} (${String(exp.exp_date).slice(0, 4)})` : exp.name;
const signalRow = (label, value, detail, tone = '') => `<div class="signal-row"><div><strong>${label}</strong><span>${detail}</span></div><div class="signal-value ${tone}">${value}</div></div>`;
const currentMeta = () => GEX_EXP[gexCur];
const currentRows = () => gexCur === 'AGG' ? AGG : GEX_EXP[gexCur].strikes;

function renderTabs() {
  const el = document.getElementById('gexTabs');
  const tabs = [`<button class="tab ${gexCur === 'AGG' ? 'active' : ''}" data-k="AGG">Agregado</button>`];
  KEYS.forEach((key, index) => {
    const exp = EXP.find(item => item.key === key);
    tabs.push(`<button class="tab ${gexCur === key ? 'active' : ''}" data-k="${key}" style="${gexCur === key ? `border-color:${cc(exp.color)};color:${cc(exp.color)}` : ''}">${expLabel(exp)}</button>`);
  });
  el.innerHTML = tabs.join('');
  el.querySelectorAll('.tab').forEach(tab => {
    tab.onclick = () => {
      gexCur = tab.dataset.k;
      renderAll();
    };
  });
}

function renderViewSel() {
  const el = document.getElementById('viewSel');
  const views = [{id:'summary', label:'Resumo'}, {id:'detail', label:'Detalhe por strike'}];
  el.innerHTML = views.map(view => `<button class="view-btn ${gexView === view.id ? 'active' : ''}" data-view="${view.id}">${view.label}</button>`).join('');
  el.querySelectorAll('.view-btn').forEach(btn => {
    btn.onclick = () => {
      gexView = btn.dataset.view;
      renderAll();
    };
  });
}

function renderScope() {
  const label = document.getElementById('scopeLabel');
  const title = document.getElementById('scopeTitle');
  const desc = document.getElementById('scopeDesc');
  if (gexCur === 'AGG') {
    label.textContent = 'Agregado do dia';
    title.textContent = 'Regime gamma consolidado';
    const cov = COVERAGE || {};
    desc.textContent = `Flip ${'__FLIP__'} · ${KEYS.length} vencimentos · IV ${cov.iv_coverage == null ? 'N/A' : (cov.iv_coverage * 100).toFixed(1) + '%'} · Gamma ${cov.gamma_coverage == null ? 'N/A' : (cov.gamma_coverage * 100).toFixed(1) + '%'}${(cov.missing_expiries || []).length ? ' · Ausentes: ' + cov.missing_expiries.join(', ') : ''}`;
    return;
  }
  const exp = EXP.find(item => item.key === gexCur);
  const g = GEX_EXP[gexCur];
  const regime = g.regime || 'Indisponível';
  label.textContent = expLabel(exp);
  title.textContent = `Leitura de ${expLabel(exp)}`;
  desc.textContent = `${regime} com dominante em K${g.dom_s} e exposição líquida ${fG(g.net)}.`;
}

function renderKpis() {
  const el = document.getElementById('gexKpis');
  if (gexCur === 'AGG') {
    el.innerHTML = [
      ['GEX agregado', '__GEX_ALL__', 'Exposição líquida consolidada', '__GEX_COLOR__', ''],
      ['Regime', '__REG__', 'Leitura do flip agregado', '__REG_COLOR__', ''],
      ['Flip agregado', '__FLIP__', 'Referência versus spot __SPOT__', 'warn', ''],
      ['Dominante', 'K__DOM_K__', 'Net __DOM_GEX__ no strike dominante', '', ''],
      ['Vencimentos', KEYS.length, `IV ${COVERAGE.iv_coverage == null ? 'N/A' : (COVERAGE.iv_coverage * 100).toFixed(1) + '%'} · Gamma ${COVERAGE.gamma_coverage == null ? 'N/A' : (COVERAGE.gamma_coverage * 100).toFixed(1) + '%'}`, 'cyn', ''],
    ].map(([label, value, detail, tone, style]) => `<div class="kpi"><div class="label">${label}</div><div class="value ${tone}" style="${style}">${value}</div><div class="detail">${detail}</div></div>`).join('');
    return;
  }
  const exp = EXP.find(item => item.key === gexCur);
  const g = GEX_EXP[gexCur];
  const regime = g.regime || 'Indisponível';
  const regClass = regime === 'Long Gamma' ? 'pos' : regime === 'Short Gamma' ? 'neg' : 'neut';
  el.innerHTML = [
    ['Vencimento', expLabel(exp), `Max pain K${exp.mp == null ? 'N/A' : exp.mp}`, '', `color:${cc(exp.color)}`],
    ['Net GEX', fG(g.net), `Dominante K${g.dom_s} (${fG(g.dom_n)})`, pc(g.net), ''],
    ['Flip', g.flip == null ? '–' : g.flip, regime, 'warn', ''],
    ['Regime', regime, `Spot ${SPOT.toFixed(2)}`, regClass, ''],
    ['IV Call ATM · ' + ivOriginLabel(ivOrigin(exp)), ivCallValue(exp), exp.iv_c_atm_origin === 'estimated' ? `Estimado via superfície · Δ observado indisponível` : `Δ ${exp.div_c_atm == null ? 'N/A' : (exp.div_c_atm >= 0 ? '+' : '') + exp.div_c_atm.toFixed(2) + 'pp'}`, pc(exp.div_c_atm), ''],
  ].map(([label, value, detail, tone, style]) => `<div class="kpi"><div class="label">${label}</div><div class="value ${tone}" style="${style}">${value}</div><div class="detail">${detail}</div></div>`).join('');
}

function renderBarList(rows) {
  const maxAbs = Math.max(...rows.map(row => Math.abs(row.n)), 1);
  return rows.map(row => {
    const width = Math.max(4, Math.round(Math.abs(row.n) / maxAbs * 100));
    const tone = row.n >= 0 ? 'pos' : 'neg';
    return `
      <div class="bar-item">
        <div class="bar-top"><strong>K${row.s}</strong><span class="${tone}">${fG(row.n)}</span></div>
        <div class="bar-track"><div class="bar-fill" style="width:${width}%;background:${row.n >= 0 ? 'var(--positive)' : 'var(--negative)'}"></div></div>
        <div class="bar-meta">Call ${fG(row.c)} · Put ${fG(row.p)}</div>
      </div>`;
  }).join('');
}

function renderSummary() {
  const rows = currentRows().filter(row => row.n != null);
  const topAbs = [...rows].sort((a, b) => Math.abs(b.n) - Math.abs(a.n)).slice(0, 6);
  const topPositive = [...rows].sort((a, b) => b.n - a.n)[0];
  const topNegative = [...rows].sort((a, b) => a.n - b.n)[0];
  const summaryRows = EXP.map(exp => {
    const g = GEX_EXP[exp.key];
    return `
      <tr>
        <td style="color:${cc(exp.color)}">${expLabel(exp)}</td>
        <td class="${pc(g.net)}">${fG(g.net)}</td>
        <td>${exp.gross_share_pct == null ? 'N/A' : `<span data-share="${exp.gross_share_pct.toFixed(2)}">${fShare(exp.gross_share_pct)}</span>`}</td>
        <td class="${pc(exp.net_contribution_pct)}">${exp.net_contribution_pct == null ? 'N/A' : `<span data-contribution="${exp.net_contribution_pct.toFixed(2)}">${fShare(exp.net_contribution_pct, true)}</span>`}</td>
        <td>${g.flip == null ? '–' : g.flip}</td>
        <td>K${g.dom_s}</td>
        <td>${ivCallValue(exp)}</td>
        <td class="${pc(exp.div_c_atm)}">${exp.div_c_atm == null ? 'N/A' : (exp.div_c_atm >= 0 ? '+' : '') + exp.div_c_atm.toFixed(2) + 'pp'}</td>
        <td>${exp.pcr_oi == null ? 'N/A' : exp.pcr_oi}</td>
      </tr>`;
  }).join('');
  const grossRows = EXP.filter(exp => exp.gross_share_pct != null);
  const netRows = EXP.filter(exp => exp.net_contribution_pct != null);
  const grossLeader = grossRows.length ? [...grossRows].sort((a,b) => b.gross_share_pct - a.gross_share_pct)[0] : null;
  const netLeader = netRows.length ? [...netRows].sort((a,b) => Math.abs(b.net_contribution_pct) - Math.abs(a.net_contribution_pct))[0] : null;

  let html = `
    <div class="layout">
      <section class="panel">
        <div class="panel-head">
          <div><div class="panel-kicker">Resumo</div><h3>Leitura do regime</h3></div>
          <div class="panel-sub">Número, mudança e cobertura antes do detalhe.</div>
        </div>
        <div class="signal-list">
          ${gexCur === 'AGG' ? signalRow('Regime agregado', '__REG__', `Flip __FLIP__ · Spot __SPOT__`, '__REG_COLOR__') : signalRow('Regime do vencimento', GEX_EXP[gexCur].regime || 'Indisponível', `Flip ${GEX_EXP[gexCur].flip == null ? '–' : GEX_EXP[gexCur].flip}`, GEX_EXP[gexCur].regime === 'Long Gamma' ? 'pos' : GEX_EXP[gexCur].regime === 'Short Gamma' ? 'neg' : 'neut')}
          ${grossLeader ? signalRow('Concentração bruta', `${expLabel(grossLeader)} · ${fShare(grossLeader.gross_share_pct)}`, 'Módulo do vencimento / soma dos módulos; soma 100% quando há exposição.', '') : ''}
          ${netLeader ? signalRow('Contribuição líquida', `${expLabel(netLeader)} · ${fShare(netLeader.net_contribution_pct, true)}`, 'Sinal explícito em relação ao GEX líquido agregado.', pc(netLeader.net_contribution_pct)) : ''}
          ${topPositive ? signalRow('Maior GEX positivo', `K${topPositive.s} · ${fG(topPositive.n)}`, `Call ${fG(topPositive.c)} · Put ${fG(topPositive.p)}`, pc(topPositive.n)) : ''}
          ${topNegative ? signalRow('Maior GEX negativo', `K${topNegative.s} · ${fG(topNegative.n)}`, `Call ${fG(topNegative.c)} · Put ${fG(topNegative.p)}`, pc(topNegative.n)) : ''}
          ${signalRow('Cobertura das gregas', (100 * (currentMeta().gamma_coverage || 0)).toFixed(1) + '% gamma · ' + (100 * (currentMeta().iv_coverage || 0)).toFixed(1) + '% IV', 'Percentual do OI com dado observado; parcial não define regime.', '')}
          ${gexCur === 'AGG' ? '' : signalRow('Contratos comparáveis', (EXP.find(item => item.key === gexCur).comparable && EXP.find(item => item.key === gexCur).comparable.comparable_series != null ? `${EXP.find(item => item.key === gexCur).comparable.comparable_series} de ${EXP.find(item => item.key === gexCur).comparable.d_series}` : 'N/A'), comparableLine(EXP.find(item => item.key === gexCur)), '')}
          ${gexCur === 'AGG' ? '' : signalRow('IV Call ATM · ' + ivOriginLabel(ivOrigin(EXP.find(item => item.key === gexCur))), ivCallValue(EXP.find(item => item.key === gexCur)), EXP.find(item => item.key === gexCur).iv_c_atm_origin === 'estimated' ? 'Estimado via superfície · não observado' : `Δ ${EXP.find(item => item.key === gexCur).div_c_atm == null ? 'N/A' : EXP.find(item => item.key === gexCur).div_c_atm.toFixed(2) + 'pp'}`, pc(EXP.find(item => item.key === gexCur).div_c_atm))}
          ${signalRow('Hipótese de inventário', 'Call + / Put −', 'GEX estimado por 1% de movimento; posições de dealers não são observadas.', '')}
          ${gexCur === 'AGG' && (currentMeta().missing_expiries || []).length ? signalRow('Vencimentos ausentes versus D-1', currentMeta().missing_expiries.join(', '), 'Cobertura diária diferente; totais ficam indisponíveis.', 'warn') : ''}
          ${signalRow('Spot monitorado', SPOT.toFixed(2), 'Referência usada no regime', 'cyn')}
        </div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <div><div class="panel-kicker">Mapa</div><h3>Strikes dominantes</h3></div>
          <div class="panel-sub">Maior impacto líquido no GEX.</div>
        </div>
        <div class="bar-list">${renderBarList(topAbs)}</div>
      </section>
    </div>
    <section class="panel">
      <div class="panel-head">
        <div><div class="panel-kicker">Cobertura</div><h3>Resumo por vencimento</h3></div>
        <div class="panel-sub">Ordem cronológica; participação bruta e contribuição líquida em campos separados.</div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Vencimento</th><th>Net GEX</th><th>Part. bruta</th><th>Contrib. líquida</th><th>Flip</th><th>Dominante</th><th>IV C ATM</th><th>ΔIV C</th><th>PCR OI</th></tr></thead>
          <tbody>${summaryRows}</tbody>
        </table>
      </div>
    </section>
    ${renderGexScenarios()}`;

  document.getElementById('gexSummary').innerHTML = html;
}

function renderGexScenarios() {
  const data = GEX_SCENARIOS || {};
  return [data, ...(data.estimated || [])].map(renderRemovalPanel).join('');
}
function renderRemovalPanel(sc) {
  if (!sc.static) return '';
  const base = sc.static;
  const money = v => v == null ? 'N/A' : (Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(2).replace('.', ',') + ' mi' : Math.abs(v) >= 1e3 ? (v / 1e3).toFixed(1).replace('.', ',') + ' mil' : fI(v));
  const removal = (sc.removal && sc.removal.individual) || [];
  const seq = (sc.removal && sc.removal.sequential) || [];
  const buckets = base.dte_buckets || [];
  const coverage = row => !sc.title ? '' : row.coverage == null
    ? (row.status === 'carteira_vazia' ? ' · sem posições' : ' · cobertura desconhecida')
    : ' · ' + (100 * row.coverage).toLocaleString('pt-BR', {maximumFractionDigits:2}) + '% do OI';
  const removalRows = removal.map(item => `<tr><td>${item.removed}</td><td class="${pc(item.net)}">${money(item.net)}${coverage(item)}</td><td>${money(item.gross)}</td><td>${item.compensation == null ? 'N/A' : (100 * item.compensation).toFixed(2).replace('.', ',') + '%'}</td><td>${item.regime}</td><td>${item.regime_inverted == null ? 'Indeterminada' : item.regime_inverted ? 'Sim' : 'Não'}</td></tr>`).join('');
  const seqRows = seq.map(item => `<tr><td>${item.removed_sequence.join(' → ')}</td><td class="${pc(item.net)}">${money(item.net)}${coverage(item)}</td><td>${money(item.gross)}</td><td>${item.regime}${item.regime_inverted ? ' (invertido)' : ''}</td></tr>`).join('');
  const bucketRows = buckets.map(b => `<tr><td>${b.bucket}</td><td>${(b.expiries || []).join(', ')}</td><td class="${pc(b.net)}">${money(b.net)}${coverage(b)}</td><td>${money(b.gross)}</td><td>${b.gross_gex_per_day == null ? 'N/A (prazo não positivo)' : money(b.gross_gex_per_day)}</td></tr>`).join('');
  return `
    <section class="panel">
      <div class="panel-head">
        <div><div class="panel-kicker">Compensação · ${sc.title ? 'Estimado' + (base.partial ? ' parcial' : '') : 'Observado'}</div><h3>${sc.title || 'Bruto antes do strike e retirada de vencimentos'}${coverage(base)}</h3></div>
        <div class="panel-sub">Hipótese estática no spot; passagem de tempo e rolagem são cenários separados no Market Gamma.</div>
      </div>
      <div class="signal-list">
        ${signalRow('GEX líquido', money(base.net), 'Soma das pernas call+ / put−', pc(base.net))}
        ${signalRow('GEX bruto', money(base.gross), 'Soma dos módulos antes de agregar por strike', '')}
        ${signalRow('Compensação', base.compensation == null ? 'N/A' : (100 * base.compensation).toFixed(2).replace('.', ',') + '%', '1 − |líquido| / bruto', '')}
        ${signalRow('Parede call / put', `${base.walls && base.walls.call ? 'K' + base.walls.call.strike : 'N/A'} / ${base.walls && base.walls.put ? 'K' + base.walls.put.strike : 'N/A'}`, 'Maior módulo por lado', '')}
      </div>
      <div class="table-wrap"><table><thead><tr><th>Retirada isolada</th><th>Net remanescente</th><th>Bruto</th><th>Compensação</th><th>Regime</th><th>Inverteu?</th></tr></thead><tbody>${removalRows}</tbody></table></div>
      <div class="table-wrap"><table><thead><tr><th>Sequência de retirada</th><th>Net</th><th>Bruto</th><th>Regime</th></tr></thead><tbody>${seqRows}</tbody></table></div>
      <div class="table-wrap"><table><thead><tr><th>Faixa DTE</th><th>Vencimentos</th><th>Net</th><th>Bruto</th><th>GEX bruto/dia</th></tr></thead><tbody>${bucketRows}</tbody></table></div>
    </section>`;
}
function renderDetail() {
  const rows = [...currentRows()].sort((a, b) => a.s - b.s);
  const title = gexCur === 'AGG' ? 'Mapa agregado por strike' : `Mapa por strike — ${EXP.find(item => item.key === gexCur).name}`;
  const body = rows.map(row => `
    <tr class="${Math.abs(row.s - SPOT) < 1.5 ? 'focus' : ''}">
      <td>K${row.s}</td>
      <td class="${pc(row.c)}">${fG(row.c)}</td>
      <td class="${pc(row.p)}">${fG(row.p)}</td>
      <td class="${pc(row.n)}">${fG(row.n)}</td>
      <td>${Math.abs(row.s - SPOT).toFixed(1)}</td>
    </tr>`).join('');
  document.getElementById('gexDetail').innerHTML = `
    <section class="panel">
      <div class="panel-head">
        <div><div class="panel-kicker">Detalhe</div><h3>${title}</h3></div>
        <div class="panel-sub">Detalhe por strike.</div>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Strike</th><th>Call GEX</th><th>Put GEX</th><th>Net</th><th>Distância do spot</th></tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>
    </section>`;
}

function showView() {
  document.querySelectorAll('.view-panel').forEach(panel => panel.classList.remove('active'));
  document.getElementById(gexView === 'summary' ? 'gexSummary' : 'gexDetail').classList.add('active');
}

function renderAll() {
  renderScope();
  renderTabs();
  renderViewSel();
  renderKpis();
  renderSummary();
  renderDetail();
  showView();
}

renderAll();
</script>
</body>
</html>"""

if __name__ == "__main__":
    main()
