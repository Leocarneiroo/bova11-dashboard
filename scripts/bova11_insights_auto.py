#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 Insights Generator — Versão Automatizada
================================================
Auto-descobre as datas a partir dos arquivos CSV no diretório.
Solicita apenas o spot price via input no terminal.

Uso:
  python3 bova11_insights_auto.py
  
O script irá:
  1. Detectar automaticamente os arquivos CSV no diretório
  2. Identificar as datas (D-1 e D) baseado na data de modificação
  3. Solicitar o spot price do dia
  4. Gerar o HTML de insights
"""

import os, json, math, re, glob, sys
from html import escape
from datetime import datetime, timedelta
from bova11_expiry_family import deduplicate_option_records, collapse_option_records_by_strike, matches_expiry_label, finite_number, expiration_inventory
from bova11_shared import (
    find_profile_roots, expiry_label_to_iso_nearest, tag_to_iso,
    tag_to_iso_nearest, parse_br_number, parse_b3_close_csv,
    discover_date_tags, normalize_tag, build_manual_spot_map,
)
from bova11_tex_dex_vex import DEFAULT_RATE, gamma_profile_summary, build_spot_grid, aggregate_spot_profiles
from bova11_attribution import attribute_daily as compute_daily_attribution
from bova11_attribution import records_from_b3_rows as attribution_records_from_b3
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
OUTPUT_DIR     = os.path.join(_BASEDIR, '..', 'output')

# Mapeamento de vencimentos → data real para cálculo de DTE
# Atualize conforme necessário
VENC_DATES = {
    "13 fev W2":     "2025-02-13",
    "20 fev Mensal": "2025-02-20",
    "27 fev W4":     "2025-02-27",
    "6 mar W2":      "2025-03-06",
    "20 mar Mensal": "2025-03-20",
}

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


def gamma_coverage(rows):
    """Fração do OI com gamma conhecido; ausência de OI invalida cobertura."""
    oi_total = oi_with_gamma = 0.0
    oi_known = True
    for row in rows:
        for side in ('c', 'p'):
            oi = finite_number(row.get(side + '_oi'))
            gamma = finite_number(row.get(side + '_gamma'))
            if oi is None or oi < 0:
                oi_known = False
                continue
            oi_total += oi
            if oi == 0 or (gamma is not None and gamma >= 0):
                oi_with_gamma += oi
    if not oi_known:
        return 0.0
    return oi_with_gamma / oi_total if oi_total else 1.0

def ask_spot():
    """Solicita o spot price ao usuário."""
    print()
    print("=" * 65)
    print("  CONFIGURAÇÃO DO SPOT")
    print("=" * 65)
    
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
    for parsed in parse_b3_close_csv(filepath):
        if not matches_expiry_label(parsed['call_ticker'], parsed['put_ticker'], label):
            continue
        results.append({
            'strike': parsed['strike'], 'c_ticker': parsed['call_ticker'], 'p_ticker': parsed['put_ticker'],
            **{f'c_{key}': parsed[f'call_{key}'] for key in ('last','oi','delta','gamma','theta','vega','iv','bid','ask')},
            **{f'p_{key}': parsed[f'put_{key}'] for key in ('last','oi','delta','gamma','theta','vega','iv','bid','ask')},
        })
    return deduplicate_option_records(results, ticker_keys=("c_ticker", "p_ticker"))

def parse_vol_csv(filepath):
    if not filepath or not os.path.exists(filepath):
        return {}
    filename = os.path.basename(filepath)
    label = ""
    m = re.match(r'venc_(.+?)_fechamento__', filename)
    if m:
        label = m.group(1).replace('_', ' ')
    else:
        m = re.match(r'venc (.+?) fechamento', filename)
        if m:
            label = m.group(1)
    with open(filepath, 'r', encoding='latin-1') as f:
        lines = f.readlines()
    if not lines:
        return {}
    header = lines[0].strip().replace('\r', '').split(';')
    strike_col = 5
    for i, h in enumerate(header):
        if 'strike' in h.lower():
            strike_col = i; break
    rows = []
    for line in lines[1:]:
        line = line.strip().replace('\r', '')
        if not line:
            continue
        p = line.split(';')
        if len(p) < 10:
            continue
        # Mesmo filtro de ticker do fechamento para evitar mistura de vencimentos.
        if not matches_expiry_label(p[0], p[10] if len(p) > 10 else "", label):
            continue
        strike = parse_num(p[strike_col])
        if strike <= 0:
            continue
        rows.append({'strike':strike, 'c_ticker':p[0].strip(), 'p_ticker':p[10].strip() if len(p) > 10 else "",
                     'c_oi':parse_br_number(p[2], none_on_blank=True), 'p_oi':parse_br_number(p[8], none_on_blank=True),
                     'cv':parse_br_number(p[1], none_on_blank=True), 'pv':parse_br_number(p[9], none_on_blank=True)})
    return {row['strike']:{'coi':row.get('c_oi'), 'poi':row.get('p_oi'), 'cv':row.get('cv'), 'pv':row.get('pv')}
            for row in collapse_option_records_by_strike(rows)}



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
    return float(best_strike) if best_strike is not None else 180.0

def calc_max_pain(strikes_data):
    if not strikes_data or any(finite_number(s.get(k)) is None for s in strikes_data for k in ('co2', 'po2')):
        return None
    best_s, best_pain = 0, float('inf')
    for test in strikes_data:
        pain = sum(s['co2'] * max(test['s'] - s['s'], 0) + s['po2'] * max(s['s'] - test['s'], 0)
                   for s in strikes_data)
        if pain < best_pain:
            best_pain = pain; best_s = test['s']
    return best_s

def nullable_sum(values):
    values = list(values)
    return sum(values) if all(finite_number(v) is not None for v in values) else None


def calc_gex(spot, fech_rows):
    result = {}
    for row in fech_rows:
        parts = []
        for side, sign in (('c', 1), ('p', -1)):
            oi, gamma = finite_number(row.get(side + '_oi')), finite_number(row.get(side + '_gamma'))
            parts.append(0.0 if oi == 0 else sign * spot ** 2 * gamma * oi / 100
                         if oi is not None and oi > 0 and gamma is not None and gamma >= 0 else None)
        previous = result.get(row['strike'], {'c': 0, 'p': 0})
        call, put = nullable_sum([previous['c'], parts[0]]), nullable_sum([previous['p'], parts[1]])
        result[row['strike']] = {'c': call, 'p': put, 'n': nullable_sum([call, put])}
    return result


def gamma_regime(value):
    if value is None:
        return 'Indisponível'
    return 'Long Gamma' if value > 0 else 'Short Gamma' if value < 0 else 'Neutro'


def build_gex_data(rows, label, tag, spot, spot_range=None):
    static = calc_gex(spot, rows)
    values = [item['n'] for item in static.values()]
    net = sum(values) if values and all(v is not None for v in values) else None
    model = gamma_profile_summary(rows, label, tag, spot, spot_range=spot_range)
    valid = [(strike, item['n']) for strike, item in static.items() if item['n'] is not None]
    dominant = max(valid, key=lambda item: abs(item[1])) if valid else (None, None)
    oi_total = sum(finite_number(row.get(side + '_oi')) or 0 for row in rows for side in ('c', 'p')
                   if finite_number(row.get(side + '_oi')) is not None)
    return {'net': net, 'static_regime': gamma_regime(net),
            'model_regime': model['regime'], 'flip': model['flip'], 'flips': model['flips'],
            'profile': model['profile'], 'iv_coverage': model['iv_coverage'],
            'gamma_coverage': gamma_coverage(rows), 'oi_total': oi_total,
            'dom_s': dominant[0], 'dom_n': dominant[1]}


def safe_diff(v2, v1):
    if v2 is None or v1 is None: return None
    return round(v2 - v1, 6)

def safe_pct(v2, v1):
    if v1 is None or v2 is None: return None
    if v1 == 0: return 0.0 if v2 == 0 else 100.0
    return round(((v2 - v1) / abs(v1)) * 100, 2)



def fI(n):
    """Formata inteiro grande → 1.2M / 345k / 123"""
    if n is None: return '–'
    a = abs(n)
    s = '' if n >= 0 else '−'
    if a >= 1_000_000:
        return f"{s}{a/1e6:.1f}M"
    elif a >= 1_000:
        return f"{s}{a/1e3:.0f}k"
    else:
        return f"{s}{round(a)}"

def fP(n):
    """Formata com sinal +/-"""
    if n is None: return '–'
    sign = '+' if n >= 0 else ''
    return f"{sign}{fI(n)}"

def fPct(n):
    if n is None: return '–'
    sign = '+' if n >= 0 else ''
    return f"{sign}{n:.1f}%"

def css_class(n):
    if n is None: return 'neut'
    return 'pos' if n >= 0 else 'neg'

def get_dte(label, DATA_D, year=None, reference_date=None):
    """DTE calendário com referência de ano explícita; passados continuam passados."""
    if reference_date:
        reference = reference_date if isinstance(reference_date, str) else reference_date.isoformat()
    else:
        reference = tag_to_iso(DATA_D.replace('/', ''), int(year or ANO))
    expiry = expiry_label_to_iso_nearest(label, reference)
    return (datetime.fromisoformat(expiry) - datetime.fromisoformat(reference)).days if expiry and reference else None

# ═══════════════════════════════════════
# DISCOVERY DE VENCIMENTOS
# ═══════════════════════════════════════
def discover_expirations(TAG_D, TAG_D1):
    exps = []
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
    for e in exps:
        for k in ('vol_d', 'fech_d1', 'vol_d1'):
            if e[k] and not os.path.exists(os.path.join(CSV_DIR, e[k])):
                e[k] = None
    return exps

# ═══════════════════════════════════════
# BUILD DATA POR VENCIMENTO
# ═══════════════════════════════════════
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
    rows_d = collapse_option_records_by_strike(rows_d)
    rows_d1 = collapse_option_records_by_strike(rows_d1)
    d1_map = {r['strike']: r for r in rows_d1} if rows_d1 else {}
    strikes_out = []
    tc_oi = tp_oi = tc_vol = tp_vol = 0
    tc_oi1 = tp_oi1 = tc_vol1 = tp_vol1 = 0

    for r in rows_d:
        s = r['strike']
        r1 = d1_map.get(s)
        v_d = volmap_d.get(s, {'cv': None, 'pv': None})
        v_1 = (volmap_d1 or {}).get(s, {'cv': None, 'pv': None})
        cv, pv = finite_number(v_d.get('cv')), finite_number(v_d.get('pv'))
        cv1, pv1 = finite_number(v_1.get('cv')), finite_number(v_1.get('pv'))
        snap = r1 is None
        r1 = r1 or {}
        cp_pct = safe_pct(r.get('c_last'), r1.get('c_last'))
        pp_pct = safe_pct(r.get('p_last'), r1.get('p_last'))
        co1 = finite_number(r1.get('c_oi')) if r1.get('c_oi') is not None else finite_number(v_1.get('coi'))
        po1 = finite_number(r1.get('p_oi')) if r1.get('p_oi') is not None else finite_number(v_1.get('poi'))
        co2, po2 = finite_number(r.get('c_oi')), finite_number(r.get('p_oi'))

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
            'c_iv1': r1.get('c_iv') if not snap else None, 'c_iv2': r.get('c_iv'), 'c_ivd': safe_diff(r.get('c_iv'), r1.get('c_iv')) if not snap else None,
            'p_iv1': r1.get('p_iv') if not snap else None, 'p_iv2': r.get('p_iv'), 'p_ivd': safe_diff(r.get('p_iv'), r1.get('p_iv')) if not snap else None,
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
            'tv1': nullable_sum([cv1, pv1]), 'tv': nullable_sum([cv, pv]), 'dtv': safe_diff(nullable_sum([cv, pv]), nullable_sum([cv1, pv1])),
        })

    mp = calc_max_pain(strikes_out) if strikes_out else None
    def avg_iv(key, radius=2):
        vals = [x[key] for x in strikes_out if x[key] is not None and abs(x['s'] - spot) <= radius]
        return round(sum(vals)/len(vals), 2) if vals else None
    iv_c = avg_iv('c_iv2'); iv_c1 = avg_iv('c_iv1')
    iv_p = avg_iv('p_iv2'); iv_p1 = avg_iv('p_iv1')
    pcr_oi  = round(tp_oi / tc_oi, 2) if tc_oi is not None and tc_oi > 0 and tp_oi is not None else None
    pcr_oi1 = round(tp_oi1 / tc_oi1, 2) if tc_oi1 is not None and tc_oi1 > 0 and tp_oi1 is not None else None
    pcr_vol = round(tp_vol / tc_vol, 2) if tc_vol is not None and tc_vol > 0 and tp_vol is not None else None
    pcr_vol1 = round(tp_vol1 / tc_vol1, 2) if tc_vol1 is not None and tc_vol1 > 0 and tp_vol1 is not None else None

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
# GERAÇÃO DE INSIGHTS POR VENCIMENTO
# ═══════════════════════════════════════
def generate_insights(rankings, gex_data, spot, DATA_D, reference_date=None, agg_gex_total=None):
    """
    Gera lista de dicts com insights textuais e métricas para cada vencimento.
    """
    insights = []
    for key, r in rankings.items():
        g = gex_data[key]
        st = r['strikes']
        dte = get_dte(r['name'], DATA_D, reference_date=reference_date)

        # Top strikes
        top_vol = sorted([x for x in st if x['tv'] is not None], key=lambda x: x['tv'], reverse=True)[:5]
        top_doi_c = sorted([x for x in st if x['dco'] is not None], key=lambda x: abs(x['dco']), reverse=True)[:3]
        top_doi_p = sorted([x for x in st if x['dpo'] is not None], key=lambda x: abs(x['dpo']), reverse=True)[:3]
        top_div_c = sorted([s for s in st if s['c_ivd'] is not None], key=lambda x: abs(x['c_ivd']), reverse=True)[:3]
        top_cp = sorted([x for x in st if x['cp_pct'] is not None], key=lambda x: abs(x['cp_pct']), reverse=True)[:3]
        top_pp = sorted([x for x in st if x['pp_pct'] is not None], key=lambda x: abs(x['pp_pct']), reverse=True)[:3]

        # Top OI entry combined
        oi_combined = sorted([x for x in st if x['dco'] is not None and x['dpo'] is not None], key=lambda x: (x['dco'] + x['dpo']), reverse=True)[:5]

        # Call com maior alta / baixa
        calls_up = sorted([s for s in st if s['cp_pct'] is not None and s['cp_pct'] > 0], key=lambda x: x['cp_pct'], reverse=True)
        calls_down = sorted([s for s in st if s['cp_pct'] is not None and s['cp_pct'] < 0], key=lambda x: x['cp_pct'])
        puts_up = sorted([s for s in st if s['pp_pct'] is not None and s['pp_pct'] > 0], key=lambda x: x['pp_pct'], reverse=True)
        puts_down = sorted([s for s in st if s['pp_pct'] is not None and s['pp_pct'] < 0], key=lambda x: x['pp_pct'])

        # Skew ATM
        skew_atm = round(r['iv_p_atm'] - r['iv_c_atm'], 2) if r['iv_p_atm'] is not None and r['iv_c_atm'] is not None else None

        # Volume D total e variação %
        vol_total = nullable_sum([r['cvol'], r['pvol']])
        vol_total1 = nullable_sum([r['cvol1'], r['pvol1']])
        vol_pct = round(((vol_total - vol_total1) / max(vol_total1, 1)) * 100, 1) if vol_total is not None and vol_total1 is not None and vol_total1 > 0 else None

        # Regime
        flip = g['flip']
        regime = g.get('static_regime', gamma_regime(g['net']))

        # Narrative generation
        narrative = build_narrative(r, g, spot, dte, top_vol, top_doi_c, top_doi_p, 
                                     calls_up, calls_down, puts_up, puts_down,
                                     skew_atm, vol_pct, regime, flip)

        insights.append({
            'key': key, 'name': r['name'], 'color': r['color'],
            'dte': dte,
            'exp_date': expiry_iso(r['name'], reference_date),
            'gamma_coverage': g.get('gamma_coverage'),
            'iv_c_atm': r['iv_c_atm'], 'div_c_atm': r['div_c_atm'],
            'iv_c_atm_origin': r.get('iv_c_atm_origin'),
            'iv_c_atm_label': r.get('iv_c_atm_label'),
            'iv_c_atm1_origin': r.get('iv_c_atm1_origin'),
            'iv_c_atm1_label': r.get('iv_c_atm1_label'),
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
            'pcr_vol': r['pcr_vol'],
            'gex_net': g['net'], 'flip': flip, 'regime': regime,
            'model_regime': g.get('model_regime', 'Indisponível'),
            'flips': g.get('flips', []), 'iv_coverage': g.get('iv_coverage', 0),
            'dom_s': g['dom_s'], 'dom_n': g['dom_n'],
            'coi': r['coi'], 'poi': r['poi'],
            'dcoi': r['dcoi'], 'dpoi': r['dpoi'],
            'cvol': r['cvol'], 'pvol': r['pvol'],
            'd_cvol': r['d_cvol'], 'd_pvol': r['d_pvol'], 'd_tvol': r['d_tvol'],
            'vol_total': vol_total, 'vol_pct': vol_pct,
            'skew_atm': skew_atm,
            'top_vol': top_vol,
            'top_doi_c': top_doi_c, 'top_doi_p': top_doi_p,
            'top_div_c': top_div_c,
            'calls_up': calls_up[:2] if calls_up else [],
            'calls_down': calls_down[:2] if calls_down else [],
            'puts_up': puts_up[:2] if puts_up else [],
            'puts_down': puts_down[:2] if puts_down else [],
            'oi_combined': oi_combined,
            'comparable': r.get('comparable'),
            'narrative': narrative,
        })
    concentration = compute_concentration({ins['key']: ins['gex_net'] for ins in insights}, agg_gex_total)
    for ins in insights:
        metrics = concentration['items'].get(ins['key'], {})
        ins['gross_share_pct'] = metrics.get('gross_share_pct')
        ins['net_contribution_pct'] = metrics.get('net_contribution_pct')
    return insights


def build_narrative(r, g, spot, dte, top_vol, top_doi_c, top_doi_p,
                    calls_up, calls_down, puts_up, puts_down,
                    skew_atm, vol_pct, regime, flip):
    """Narrativa curta e descritiva: observação, número e limite de leitura."""
    parts = []

    if dte is not None:
        bucket = 'curto' if dte <= 5 else 'intermediário' if dte <= 15 else 'longo'
        parts.append(f'Vencimento <span class="highlight">{bucket} ({dte} DTE)</span>')

    div = r['div_c_atm']
    put_change = r['div_p_atm']
    if div is None:
        if r.get('iv_c_atm_origin') == 'estimated' and r.get('iv_c_atm_estimated') is not None:
            parts.append(
                f'com <span class="highlight">IV call ATM estimada {r["iv_c_atm_estimated"]:.2f}%</span> '
                '(superfície de IV; não observada nem misturada ao observado)'
            )
        else:
            parts.append('com <span class="highlight">variação de IV call indisponível</span>')
    else:
        direction = 'aumento' if div > 0 else 'queda' if div < 0 else 'estabilidade'
        parts.append(f'<span class="highlight">{direction} de IV call ({div:+.2f}pp)</span>')
    parts.append(f'IV put {put_change:+.2f}pp' if put_change is not None else 'IV put indisponível')

    if top_doi_c:
        best = top_doi_c[0]
        if abs(best['dco']) >= 1_000_000:
            direction = "aumento de OI call" if best['dco'] > 0 else "redução de OI call"
            parts.append(f'<span class="highlight">K{best["s"]:.0f}: {direction}</span> ({fP(best["dco"])})')
    if top_doi_p:
        best = top_doi_p[0]
        if abs(best['dpo']) >= 1_000_000:
            direction = "aumento de OI put" if best['dpo'] > 0 else "redução de OI put"
            parts.append(f'<span class="highlight">K{best["s"]:.0f}: {direction}</span> ({fP(best["dpo"])})')

    dpcr = r['dpcr_oi']
    if dpcr is not None and abs(dpcr) >= 0.1:
        if dpcr < 0:
            parts.append(f'<span class="highlight">PCR OI {r["pcr_oi1"]:.2f} → {r["pcr_oi"]:.2f}</span> (razão put/call, sem direção)')
        else:
            parts.append(f'<span class="highlight">PCR OI {r["pcr_oi1"]:.2f} → {r["pcr_oi"]:.2f}</span> (razão put/call, sem direção)')

    if vol_pct is not None and abs(vol_pct) >= 15:
        verb = 'subiu' if vol_pct > 0 else 'caiu'
        parts.append(f'<span class="highlight">Volume {verb} {abs(vol_pct):.0f}%</span> vs D-1 ({fP(r["d_tvol"])})')

    if top_vol:
        parts.append(f'<span class="highlight">K{top_vol[0]["s"]:.0f} mais negociado ({fI(top_vol[0]["tv"])})</span>')

    mp_dist = abs(spot - r['mp']) if r['mp'] is not None else None
    if mp_dist is None:
        parts.append('Max Pain indisponível')
    elif mp_dist >= 5:
        parts.append(f'<span class="highlight">Max Pain K{r["mp"]:.0f}</span>, {mp_dist:.0f} pts do spot')
    else:
        parts.append(f'<span class="highlight">Max Pain K{r["mp"]:.0f}</span>, próximo do spot')

    parts.append(f'GEX estático {fP(g["net"])} · regime {regime} (hipótese; não observa dealers)')
    modeled = g.get('model_regime', 'Indisponível')
    flip_text = str(flip) if flip is not None else ('Sem cruzamento' if modeled not in ('Indisponível', 'Expirado') else 'Indisponível')
    parts.append(f'Modelado: {modeled} · flip {flip_text}')
    if g.get('flips'):
        parts.append('Raízes: ' + ', '.join(number_format(v) for v in g['flips']))

    if skew_atm is not None and abs(skew_atm) >= 1.0:
        parts.append(f'<span class="highlight org">Skew put-call ATM {skew_atm:+.2f}pp</span> (diferença de IV, não previsão)')

    return '. '.join(parts) + '.'


# ═══════════════════════════════════════
# HTML TEMPLATE
# ═══════════════════════════════════════
def number_format(value):
    return f'{value:.2f}' if value is not None else 'N/A'


def iv_format(value):
    return f'{value:.2f}%' if value is not None else 'N/A'


def change_format(value):
    return f'{value:+.2f}pp' if value is not None else 'N/A'


def _fmt_attr_value(value, unit=""):
    if value is None:
        return "N/D"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "N/D"
    if not math.isfinite(number):
        return "N/D"
    text = f"{number:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{text} {unit}".strip()


def render_attribution_html(attribution):
    """Renderiza a atribuição diária calculada em Python; N/D sem inventar zero."""
    if not attribution:
        return ""
    if not attribution.get("complete"):
        reason = str(attribution.get("reason") or "dados insuficientes")
        return (
            '<section class="selector-wrap attribution-box" id="attribution-daily">'
            '<div class="selector-head"><div><h3>Atribuição diária</h3>'
            '<p>Variação da exposição entre D-1 e D decomposta por spot, OI, IV e tempo.</p></div></div>'
            f'<p class="narrative">Atribuição completa indisponível: {escape(reason)} '
            'Os totais parciais não substituem a atribuição fechada.</p></section>'
        )
    unit = attribution.get("unit") or ""
    common = attribution.get("common") or {}
    contrib = common.get("contributions") or {}
    rec = attribution.get("reconciliation") or {}
    bridge = attribution.get("bridge") or {}
    residuals = attribution.get("residuals") or {}
    entries = attribution.get("entries") or {}
    exits = attribution.get("exits") or {}
    labels = [("spot", "Spot"), ("oi", "OI"), ("iv", "IV"), ("time", "Tempo")]
    cards = "".join(
        f'<div class="brief-card"><div class="brief-label">{label}</div>'
        f'<div class="brief-value">{_fmt_attr_value(contrib.get(key), unit)}</div>'
        f'<div class="brief-detail">Contribuição Shapley · 24 ordens</div></div>'
        for key, label in labels
    )
    cards += "".join([
        f'<div class="brief-card"><div class="brief-label">Entradas confirmadas</div>'
        f'<div class="brief-value">{entries.get("count", "N/D")}</div>'
        f'<div class="brief-detail">{_fmt_attr_value(entries.get("value"), unit)}</div></div>',
        f'<div class="brief-card"><div class="brief-label">Saídas confirmadas</div>'
        f'<div class="brief-value">{exits.get("count", "N/D")}</div>'
        f'<div class="brief-detail">{_fmt_attr_value(exits.get("value"), unit)}</div></div>',
        f'<div class="brief-card"><div class="brief-label">Resíduo de modelo</div>'
        f'<div class="brief-value">{_fmt_attr_value(residuals.get("model"), unit)}</div>'
        f'<div class="brief-detail">Grega observada versus precificada</div></div>',
        f'<div class="brief-card"><div class="brief-label">Resíduo de fonte</div>'
        f'<div class="brief-value">{_fmt_attr_value(residuals.get("source"), unit)}</div>'
        f'<div class="brief-detail">Duplicatas ou registros fora do pareamento</div></div>',
    ])
    bridge_txt = _fmt_attr_value(bridge.get("total"), unit)
    if bridge and abs(float(bridge.get("total") or 0)) > 1e-12:
        bridge_txt += (
            f" (pesos {_fmt_attr_value(bridge.get('weights'), unit)} · "
            f"carregamento {_fmt_attr_value(bridge.get('loading'), unit)})"
        )
    reconciled = "sim" if rec.get("reconciled") else "não"
    detail = (
        '<div class="detail-card detail-wide"><h4>Reconciliação antes do arredondamento</h4>'
        f'<div class="detail-row"><span>Variação total observada</span><strong>{_fmt_attr_value(rec.get("total_observed_change"), unit)}</strong></div>'
        f'<div class="detail-row"><span>Soma das contribuições, universo, ponte e resíduos</span><strong>{_fmt_attr_value(rec.get("sum_components"), unit)}</strong></div>'
        f'<div class="detail-row"><span>Diferença de reconciliação</span><strong>{_fmt_attr_value(rec.get("difference"), unit)}</strong></div>'
        f'<div class="detail-row"><span>Ponte de pesos e carregamento</span><strong>{bridge_txt}</strong></div>'
        f'<div class="detail-row"><span>Reconciliado</span><strong>{reconciled}</strong></div>'
        f'<div class="detail-row"><span>Carteira comum</span><strong>{common.get("count", "N/D")} contratos</strong></div>'
        '</div>'
    )
    return (
        '<section class="selector-wrap attribution-box" id="attribution-daily">'
        '<div class="selector-head"><div><h3>Atribuição diária</h3>'
        '<p>Variação da exposição em carteira comum decomposta por spot, OI, IV e tempo '
        '(Shapley em 16 estados e 24 ordens); entrada e saída separadas; dados incompletos ficam indisponíveis.</p>'
        '</div></div>'
        f'<div class="brief-grid">{cards}</div>{detail}'
        '</section>'
    )


def generate_html(insights, spot, agg_gex_total, agg_flip, agg_regime, total_oi, total_vol, DATA_D1, DATA_D,
                  missing_expiries=None, aggregate_flips=None, aggregate_model_regime="Indisponível",
                  reference_date=None, aggregate_iv_coverage=None, aggregate_gamma_coverage=None, data_year=None, technical_html="",
                  attribution=None, aggregate_comparable=None):
    """Gera HTML completo de insights."""
    COLORS = {
        'red': ('var(--red)', 'rgba(207,34,46,.08)'),
        'blu': ('var(--blu)', 'rgba(9,105,218,.08)'),
        'grn': ('var(--grn)', 'rgba(26,127,55,.08)'),
        'yel': ('var(--yel)', 'rgba(154,103,0,.08)'),
        'pur': ('var(--pur)', 'rgba(130,80,223,.08)'),
        'org': ('var(--org)', 'rgba(188,76,0,.08)'),
        'cyn': ('var(--cyn)', 'rgba(9,105,218,.08)'),
    }

    def gf(n):
        if n is None: return "N/A"
        return f"+{n/1e6:.1f}M" if n >= 0 else f"−{abs(n)/1e6:.1f}M"

    iv_values = [i['iv_c_atm'] for i in insights if i['iv_c_atm'] is not None]
    avg_iv = sum(iv_values) / len(iv_values) if iv_values else None
    regime_color = "var(--grn)" if agg_regime == "Long Gamma" else "var(--red)"
    regime_class = "pos" if agg_regime == "Long Gamma" else "neg"

    report_year = str(data_year or (reference_date[:4] if reference_date else ANO))
    concentration = compute_concentration({ins['key']: ins['gex_net'] for ins in insights}, agg_gex_total)
    for ins in insights:
        metrics = concentration['items'].get(ins['key'], {})
        ins['gross_share_pct'] = metrics.get('gross_share_pct')
        ins['net_contribution_pct'] = metrics.get('net_contribution_pct')
        ins['exp_date'] = ins.get('exp_date') or expiry_iso(ins['name'], reference_date)

    def display_name(ins):
        exp_date = ins.get('exp_date')
        year = str(exp_date)[:4] if exp_date else None
        return f"{ins['name']} ({year})" if year and year != report_year else ins['name']

    def pct_cell(value, signed=False, attr=None):
        if value is None:
            return 'N/A'
        attr_name = attr or ('data-contribution' if signed else 'data-share')
        return f'<span {attr_name}="{value:.2f}">{format_pct_br(value, signed)}</span>'

    def coverage_pct(value):
        return f'{value * 100:.1f}%' if value is not None else 'N/A'

    if aggregate_comparable is None:
        aggregate_comparable = aggregate_comparable_summaries([ins.get('comparable') for ins in insights])
    aggregate_comparable = aggregate_comparable or {}
    comparable_delta_oi = aggregate_comparable.get('delta_oi')
    comparable_delta_vol = aggregate_comparable.get('delta_volume')

    def comparable_attrs(comp):
        if not comp:
            return ''
        parts = []
        for field in ('delta_oi', 'delta_volume', 'comparable_series', 'd_series',
                      'entered_series', 'exited_series', 'coverage'):
            value = comp.get(field)
            if value is not None:
                parts.append(f'data-comparable-{field}="{value}"')
        return ' '.join(parts)

    def iv_call_html(ins):
        origin = ins.get('iv_c_atm_origin') or ('observed' if ins.get('iv_c_atm') is not None else 'unavailable')
        label = {'observed': 'Observado', 'estimated': 'Estimado', 'unavailable': 'Indisponível'}.get(origin, 'Indisponível')
        if origin == 'observed':
            value = iv_format(ins.get('iv_c_atm'))
            detail = f'Δ {change_format(ins.get("div_c_atm"))}'
        elif origin == 'estimated' and ins.get('iv_c_atm_estimated') is not None:
            value = iv_format(ins.get('iv_c_atm_estimated'))
            detail = f'Estimado via superfície · {ins.get("iv_c_atm_points") or 0} strikes a até R$2 do spot'
            if ins.get('div_c_atm_estimated') is not None:
                detail += f' · Δ estimada {change_format(ins.get("div_c_atm_estimated"))}'
        else:
            value = 'N/A'
            detail = ins.get('iv_c_atm_reason') or 'IV call ATM indisponível nos dados observados'
        return value, detail, label, origin

    def comparable_detail_html(comp):
        if not comp:
            return '<p class="method-note">Séries comparáveis indisponíveis.</p>'
        label = comp.get('label') or f"{comp.get('comparable_series', 0)} de {comp.get('d_series', 0)} séries comparáveis"
        delta_oi = comp.get('delta_oi')
        delta_vol = comp.get('delta_volume')
        delta_oi_text = f'{delta_oi:+.0f}' if delta_oi is not None else 'N/A'
        delta_vol_text = f'{delta_vol:+.1f}' if delta_vol is not None else 'N/A'
        entries = comp.get('entered_series')
        exits = comp.get('exited_series')
        partial_txt = 'Parcial' if comp.get('partial') else 'Completo'
        reason = comp.get('reason')
        status = f'{partial_txt}' + (f' · {escape(str(reason))}' if reason else '')
        return (
            f'<div class="detail-row"><span>Séries comparáveis</span><strong>{escape(label)}</strong></div>'
            f'<div class="detail-row"><span>ΔOI comparável</span><strong>{delta_oi_text}</strong></div>'
            f'<div class="detail-row"><span>ΔVolume comparável</span><strong>{delta_vol_text}</strong></div>'
            f'<div class="detail-row"><span>Entradas / saídas da amostra</span><strong>'
            f'{entries if entries is not None else "N/A"} / {exits if exits is not None else "N/A"}</strong></div>'
            f'<div class="detail-row"><span>Cobertura comparável</span><strong>{coverage_pct(comp.get("coverage"))}</strong></div>'
            f'<div class="detail-row"><span>Dado</span><strong>{escape(status)}</strong></div>'
            '<p class="method-note">Entradas e saídas da amostra não são fluxo; ausência não vira zero. '
            'Totais observados permanecem intactos e separados.</p>'
        )

    if aggregate_iv_coverage is None:
        iv_covs = [ins.get('iv_coverage') for ins in insights if ins.get('iv_coverage') is not None]
        aggregate_iv_coverage = sum(iv_covs) / len(iv_covs) if iv_covs else None
    if aggregate_gamma_coverage is None:
        gamma_covs = [ins.get('gamma_coverage') for ins in insights if ins.get('gamma_coverage') is not None]
        aggregate_gamma_coverage = sum(gamma_covs) / len(gamma_covs) if gamma_covs else None

    def metric_card(label, value, detail, tone=""):
        return (
            f'<div class="summary-card"><div class="sc-label">{label}</div>'
            f'<div class="sc-value {tone}">{value}</div><div class="sc-detail">{detail}</div></div>'
        )

    missing_expiries = missing_expiries or []
    summary_cards_html = metric_card("Cobertura de vencimentos", "Incompleta" if missing_expiries else "Completa",
        "Ausentes: " + ", ".join(missing_expiries) if missing_expiries else "Fechamentos ativos presentes")
    summary_cards_html += metric_card("Cobertura IV / Gamma", f"{coverage_pct(aggregate_iv_coverage)} · {coverage_pct(aggregate_gamma_coverage)}",
        "Percentual do OI com IV e gamma observados")
    aggregate_flip_status = "Indisponível" if aggregate_model_regime in ("Indisponível", "Expirado") else "Sem cruzamento"
    summary_cards_html += metric_card("Gamma flips modelados", ", ".join(number_format(v) for v in (aggregate_flips or [])) or aggregate_flip_status, "Raízes da curva agregada por spot")
    summary_cards_html += metric_card("Regime modelado agregado", aggregate_model_regime, "Sinal de GEX(S) no spot atual")
    summary_cards_html += "".join([
        metric_card("Regime estático agregado", agg_regime, f"GEX fornecido · Spot {spot:.2f}", regime_class),
        metric_card("GEX agregado", gf(agg_gex_total), "Exposição líquida consolidada", css_class(agg_gex_total)),
        metric_card("OI total", fI(total_oi), f"Call {fI(nullable_sum(i['coi'] for i in insights))} · Put {fI(nullable_sum(i['poi'] for i in insights))}"),
        metric_card("ΔOI comparável", fP(comparable_delta_oi), escape(aggregate_comparable.get('label') or 'N/A'), css_class(comparable_delta_oi)),
        metric_card("ΔVolume comparável", fP(comparable_delta_vol), f"Volume D {fI(total_vol)} · IV média {iv_format(avg_iv)}", css_class(comparable_delta_vol)),
    ])
    comparable_label = aggregate_comparable.get('label') or 'Séries comparáveis indisponíveis'
    comparable_partial = 'Parcial' if aggregate_comparable.get('partial') else 'Completo'
    summary_cards_html += metric_card(
        "Contratos comparáveis",
        f"{aggregate_comparable.get('comparable_series', 0)} de {aggregate_comparable.get('d_series', 0)}",
        f"{escape(comparable_label)} · {comparable_partial} · "
        f"ΔOI {comparable_delta_oi if comparable_delta_oi is not None else 'N/A'} · "
        f"ΔVolume {comparable_delta_vol if comparable_delta_vol is not None else 'N/A'} · "
        f"entradas {aggregate_comparable.get('entered_series') if aggregate_comparable.get('entered_series') is not None else 'N/A'} / "
        f"saídas {aggregate_comparable.get('exited_series') if aggregate_comparable.get('exited_series') is not None else 'N/A'} "
        "(não são fluxo)",
    )
    iv_estimated_count = sum(1 for ins in insights if ins.get('iv_c_atm_origin') == 'estimated')
    iv_observed_count = sum(1 for ins in insights if (ins.get('iv_c_atm_origin') or ('observed' if ins.get('iv_c_atm') is not None else 'unavailable')) == 'observed')
    summary_cards_html += (
        f'<div class="summary-card" {comparable_attrs(aggregate_comparable)}>'
        f'<div class="sc-label">Origem da IV Call ATM</div>'
        f'<div class="sc-value">Observado {iv_observed_count} · Estimado {iv_estimated_count}</div>'
        f'<div class="sc-detail">Observado, estimado e indisponível ficam separados; estimativa usa a superfície de IV '
        f'(média a até R$2 do spot) e não altera totais observados.</div></div>'
    )

    selector_items = []
    exp_sections = []
    summary_table_rows = []
    for idx, ins in enumerate(insights):
        color_main, color_bg = COLORS.get(ins['color'], ('var(--blu)', 'rgba(9,105,218,.08)'))
        dte_str = f"{ins['dte']} DTE" if ins['dte'] is not None else "DTE n/d"
        exp_head_name = display_name(ins)
        mp_gap = abs(spot - ins['mp']) if ins['mp'] is not None else None
        gap_note = "Max Pain indisponível" if mp_gap is None else "Max Pain próximo do spot" if mp_gap <= 3 else f"Max Pain a {mp_gap:.0f} pts do spot"
        dominant_text = f"K{ins['dom_s']:g}" if ins['dom_s'] is not None else 'N/A'
        headline = f"Regime estático {ins['regime']} · dominante {dominant_text} · {gap_note}."

        selector_items.append(
            f'<button class="exp-chip{" active" if idx == 0 else ""}" data-target="exp-{idx}">'
            f'<strong>{exp_head_name}</strong><span>{dte_str}</span></button>'
        )
        comp = ins.get('comparable') or {}
        iv_value, iv_detail, iv_label, iv_origin = iv_call_html(ins)
        summary_table_rows.append(
            f'<tr><td>{exp_head_name}</td><td>{dte_str}</td>'
            f'<td class="{css_class(ins["gex_net"])}">{gf(ins["gex_net"])}</td>'
            f'<td>{pct_cell(ins.get("gross_share_pct"))}</td>'
            f'<td class="{css_class(ins.get("net_contribution_pct"))}">{pct_cell(ins.get("net_contribution_pct"), signed=True)}</td>'
            f'<td>{coverage_pct(ins.get("iv_coverage"))}</td>'
            f'<td>{fP(comp.get("delta_oi"))}</td><td>{fP(comp.get("delta_volume"))}</td>'
            f'<td>{iv_value} · {iv_label}</td></tr>'
        )

        oi_rows = [
            f'<div class="detail-row"><span>OI Call</span><strong>{fI(ins["coi"])} <em class="{css_class(ins["dcoi"])}">{fP(ins["dcoi"])}</em></strong></div>',
            f'<div class="detail-row"><span>OI Put</span><strong>{fI(ins["poi"])} <em class="{css_class(ins["dpoi"])}">{fP(ins["dpoi"])}</em></strong></div>',
            f'<div class="detail-row"><span>ΔOI comparável (séries pareadas)</span><strong>{comp.get("delta_oi") if comp.get("delta_oi") is not None else "N/A"}</strong></div>',
            f'<div class="detail-row"><span>Séries comparáveis</span><strong>{escape(comp.get("label") or "N/A")}</strong></div>',
        ]
        if ins['top_doi_c']:
            base = ins['top_doi_c'][0]
            oi_rows.append(
                f'<div class="detail-row"><span>{"Aumento OI Call" if base["dco"] >= 0 else "Redução OI Call"}</span>'
                f'<strong class="{css_class(base["dco"])}">K{base["s"]:.0f} · {fP(base["dco"])}</strong></div>'
            )
        if ins['top_doi_p']:
            base = ins['top_doi_p'][0]
            oi_rows.append(
                f'<div class="detail-row"><span>{"Aumento OI Put" if base["dpo"] >= 0 else "Redução OI Put"}</span>'
                f'<strong class="{css_class(base["dpo"])}">K{base["s"]:.0f} · {fP(base["dpo"])}</strong></div>'
            )

        vol_rows = [
            f'<div class="detail-row"><span>Volume total</span><strong>{fI(ins["vol_total"])} <em class="{css_class(ins["d_tvol"])}">{fP(ins["d_tvol"])}</em></strong></div>',
            f'<div class="detail-row"><span>Volume call</span><strong>{fI(ins["cvol"])} <em class="{css_class(ins["d_cvol"])}">{fP(ins["d_cvol"])}</em></strong></div>',
            f'<div class="detail-row"><span>Volume put</span><strong>{fI(ins["pvol"])} <em class="{css_class(ins["d_pvol"])}">{fP(ins["d_pvol"])}</em></strong></div>',
            f'<div class="detail-row"><span>ΔVolume comparável (séries pareadas)</span><strong>{comp.get("delta_volume") if comp.get("delta_volume") is not None else "N/A"}</strong></div>',
        ]
        if ins['top_vol']:
            vol_rows.append(
                f'<div class="detail-row"><span>Strike mais negociado</span><strong>K{ins["top_vol"][0]["s"]:.0f} · {fI(ins["top_vol"][0]["tv"])}</strong></div>'
            )

        iv_rows = [
            f'<div class="detail-row" data-iv-call-origin="{iv_origin}" data-iv-call-value="{ins.get("iv_c_atm") if iv_origin == "observed" else (ins.get("iv_c_atm_estimated") if iv_origin == "estimated" else "")}"><span>IV Call ATM <em class="iv-origin">{iv_label}</em></span><strong>{iv_value} <em class="{css_class(ins["div_c_atm"])}">{change_format(ins["div_c_atm"])}</em></strong></div>',
            f'<div class="detail-row"><span>Detalhe IV Call ATM</span><strong>{escape(iv_detail)}</strong></div>',
            f'<div class="detail-row"><span>IV Put ATM</span><strong>{iv_format(ins["iv_p_atm"])} <em class="{css_class(ins["div_p_atm"])}">{change_format(ins["div_p_atm"])}</em></strong></div>',
        ]
        if ins['skew_atm'] is not None:
            iv_rows.append(
                f'<div class="detail-row"><span>Skew ATM</span><strong class="{css_class(ins["skew_atm"])}">{ins["skew_atm"]:+.2f}pp</strong></div>'
            )
        if ins['top_div_c']:
            base = ins['top_div_c'][0]
            if base['c_ivd'] is not None:
                iv_rows.append(
                    f'<div class="detail-row"><span>Maior variação IV Call</span><strong class="{css_class(base["c_ivd"])}">K{base["s"]:.0f} · {base["c_ivd"]:+.2f}pp</strong></div>'
                )

        price_rows = []
        if ins['calls_up']:
            base = ins['calls_up'][0]
            price_rows.append(f'<div class="detail-row"><span>Call em alta</span><strong class="pos">K{base["s"]:.0f} · {fPct(base["cp_pct"])}</strong></div>')
        if ins['calls_down']:
            base = ins['calls_down'][0]
            price_rows.append(f'<div class="detail-row"><span>Call em baixa</span><strong class="neg">K{base["s"]:.0f} · {fPct(base["cp_pct"])}</strong></div>')
        if ins['puts_up']:
            base = ins['puts_up'][0]
            price_rows.append(f'<div class="detail-row"><span>Put em alta</span><strong class="pos">K{base["s"]:.0f} · {fPct(base["pp_pct"])}</strong></div>')
        if ins['puts_down']:
            base = ins['puts_down'][0]
            price_rows.append(f'<div class="detail-row"><span>Put em baixa</span><strong class="neg">K{base["s"]:.0f} · {fPct(base["pp_pct"])}</strong></div>')
        if not price_rows:
            price_rows.append('<div class="detail-row"><span>Preço</span><strong>Sem destaque relevante</strong></div>')

        volume_focus_html = ""
        if ins['top_vol']:
            max_tv = max(ins['top_vol'][0]['tv'], 1)
            bars = []
            for tv in ins['top_vol'][:5]:
                width = round(tv['tv'] / max_tv * 100)
                bars.append(
                    f'<div class="bar-row"><span>K{tv["s"]:.0f}</span><div class="bar-track">'
                    f'<div class="bar-fill" style="width:{width}%;background:{color_main}"></div></div>'
                    f'<strong>{fI(tv["tv"])}</strong></div>'
                )
            volume_focus_html = (
                '<div class="detail-card detail-wide"><h4>Top volume por strike</h4>'
                f'<div class="bar-list">{"".join(bars)}</div></div>'
            )

        exp_sections.append(
            f'''
  <article class="exp-panel{" active" if idx == 0 else ""}" id="exp-{idx}">
    <div class="exp-head">
      <div>
        <div class="exp-eyebrow" style="color:{color_main}">{dte_str} · {ins.get("exp_date") or "data n/d"}</div>
        <h3>{exp_head_name}</h3>
        <p class="exp-headline">{headline}</p>
      </div>
      <div class="exp-meta">
        <div class="mini-stat"><span>GEX</span><strong class="{css_class(ins["gex_net"])}">{gf(ins["gex_net"])}</strong></div>
        <div class="mini-stat"><span>Gamma flip (modelo)</span><strong>{ins["flip"] if ins["flip"] is not None else ("Sem cruzamento" if ins["model_regime"] not in ("Indisponível", "Expirado") else "Indisponível")}</strong></div>
        <div class="mini-stat"><span>Max Pain</span><strong>K{number_format(ins["mp"])}</strong></div>
        <div class="mini-stat"><span>PCR OI</span><strong>{ins["pcr_oi"]}</strong></div>
      </div>
    </div>

    <div class="brief-grid">
      <div class="brief-card">
        <div class="brief-label">Concentração bruta</div>
        <div class="brief-value">{pct_cell(ins.get("gross_share_pct"))}</div>
        <div class="brief-detail">Módulo / soma dos módulos</div>
      </div>
      <div class="brief-card">
        <div class="brief-label">Contribuição líquida</div>
        <div class="brief-value {css_class(ins.get("net_contribution_pct"))}">{pct_cell(ins.get("net_contribution_pct"), signed=True)}</div>
        <div class="brief-detail">Sinal em relação ao GEX agregado</div>
      </div>
      <div class="brief-card">
        <div class="brief-label">Regime</div>
        <div class="brief-value {css_class(ins["gex_net"])}">Estático: {ins["regime"]}</div>
        <div class="brief-detail">Modelado: {ins["model_regime"]} · IV {coverage_pct(ins["iv_coverage"])}</div>
        <div class="brief-detail">Dominante em K{number_format(ins["dom_s"])}</div>
      </div>
      <div class="brief-card">
        <div class="brief-label">IV Call ATM · {iv_label}</div>
        <div class="brief-value {css_class(ins["div_c_atm"])}">{iv_value}</div>
        <div class="brief-detail">{escape(iv_detail)}</div>
      </div>
      <div class="brief-card">
        <div class="brief-label">Contratos comparáveis</div>
        <div class="brief-value">{comp.get("comparable_series", 0)} de {comp.get("d_series", 0)}</div>
        <div class="brief-detail">{escape(comp.get("label") or "N/A")} · entradas {comp.get("entered_series") if comp.get("entered_series") is not None else "N/A"} / saídas {comp.get("exited_series") if comp.get("exited_series") is not None else "N/A"} (não são fluxo)</div>
      </div>
      <div class="brief-card">
        <div class="brief-label">ΔOI comparável</div>
        <div class="brief-value {css_class(comp.get("delta_oi"))}">{fP(comp.get("delta_oi"))}</div>
        <div class="brief-detail">{escape(comp.get("label") or "N/A")}</div>
      </div>
      <div class="brief-card">
        <div class="brief-label">Volume</div>
        <div class="brief-value {css_class(comp.get("delta_volume"))}">{fI(ins["vol_total"])}</div>
        <div class="brief-detail">Δ comparável {fP(comp.get("delta_volume"))}</div>
      </div>
    </div>

    <details class="exp-details">
      <summary>Ver leitura completa</summary>
      <div class="details-grid">
        <div class="detail-card" {comparable_attrs(comp)}><h4>Séries comparáveis</h4>{comparable_detail_html(comp)}</div>
        <div class="detail-card"><h4>Open interest</h4>{"".join(oi_rows)}</div>
        <div class="detail-card"><h4>Volume</h4>{"".join(vol_rows)}</div>
        <div class="detail-card"><h4>Volatilidade implícita</h4>{"".join(iv_rows)}</div>
        <div class="detail-card"><h4>Preço</h4>{"".join(price_rows)}</div>
        {volume_focus_html}
        <div class="detail-card detail-wide">
          <h4>Leitura do vencimento</h4>
          <p class="narrative">{ins["narrative"]}</p>
        </div>
      </div>
    </details>
  </article>'''
        )

    valid_gex = [i for i in insights if i.get('gex_net') is not None]
    dom_exp = max(valid_gex, key=lambda x: abs(x['gex_net'])) if valid_gex else None
    gross_leader = max([i for i in insights if i.get('gross_share_pct') is not None],
                       key=lambda x: x['gross_share_pct']) if any(i.get('gross_share_pct') is not None for i in insights) else None
    net_leader = max([i for i in insights if i.get('net_contribution_pct') is not None],
                     key=lambda x: abs(x['net_contribution_pct'])) if any(i.get('net_contribution_pct') is not None for i in insights) else None
    key_levels = sorted({level for ins in insights for level in (ins['mp'], ins['dom_s']) if level is not None})
    levels_str = ", ".join(f"K{level:.0f}" for level in key_levels)

    changes = [i for i in insights if i['div_c_atm'] is not None]
    avg_div = sum(i['div_c_atm'] for i in changes) / len(changes) if changes else None
    max_name = display_name(max(changes, key=lambda x: abs(x['div_c_atm']))) if changes else 'N/A'
    building = [i for i in insights if i['dcoi'] is not None and i['dpoi'] is not None and i['dcoi'] > 0 and i['dpoi'] > 0 and (dom_exp is None or i['key'] != dom_exp['key'])]

    concentration_text = 'Concentração indisponível.'
    if gross_leader is not None:
        concentration_text = (
            f'Concentração bruta: <b>{display_name(gross_leader)}</b> com {pct_cell(gross_leader.get("gross_share_pct"))} '
            f'da soma dos módulos por vencimento.'
        )
    contribution_text = 'Contribuição líquida indisponível.'
    if net_leader is not None:
        relation = 'mesmo sinal do agregado' if net_leader['net_contribution_pct'] >= 0 else 'sinal oposto ao agregado'
        contribution_text = (
            f'Contribuição líquida: <b>{display_name(net_leader)}</b> com '
            f'{pct_cell(net_leader.get("net_contribution_pct"), signed=True)} do GEX líquido agregado ({relation}).'
        )

    conclusion_points = [
        f'Regime estático agregado em <b class="{regime_class}">{agg_regime}</b> (hipótese de inventário; não observa dealers); regime modelado {aggregate_model_regime}; flip {agg_flip if agg_flip is not None else aggregate_flip_status}.',
        f'IV call ATM média em {iv_format(avg_iv)} · variação média {change_format(avg_div)} · maior variação em <b>{max_name}</b>.',
        concentration_text,
        contribution_text,
        f'Níveis de referência (Max Pain e strike dominante): <b>{levels_str}</b>.',
    ]
    if building:
        conclusion_points.insert(3, f'Variação simultânea de OI em calls e puts em <b>{", ".join(display_name(i) for i in building)}</b>; a fotografia não distingue abertura, encerramento ou rolagem.')

    conclusion_html = "".join(f"<li>{item}</li>" for item in conclusion_points)
    exp_html = "\n".join(exp_sections)
    selector_html = "".join(selector_items)
    summary_table_html = (
        '<section class="selector-wrap"><div class="selector-head">'
        '<div><h3>Resumo por vencimento</h3><p>Cobertura e participação em ordem cronológica.</p></div></div>'
        '<div class="table-wrap"><table><thead><tr><th>Vencimento</th><th>DTE</th><th>GEX</th>'
        '<th>Part. bruta</th><th>Contrib. líquida</th><th>Cobertura IV observada</th><th>ΔOI comparável</th><th>ΔVolume comparável</th><th>IV Call ATM</th></tr></thead>'
        f'<tbody>{"".join(summary_table_rows)}</tbody></table></div></section>'
    )

    html = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>BOVA11 — Insights __DATA_D1__ → __DATA_D__ __ANO__</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<script src="shared.js"></script>
<style>
:root{
  --bg:#f3f5f7; --surface:#ffffff; --surface-2:#f7f9fb; --surface-3:#eef3f8;
  --border:#dce2e8; --text:#111827; --muted:#5f6b7a; --soft:#7a8696;
  --blu:#2563eb; --grn:#15803d; --red:#c2413b; --yel:#b7791f; --pur:#8250df; --org:#bc4c00; --cyn:#0f7b9b;
  --font:'Instrument Sans',system-ui,sans-serif; --mono:'JetBrains Mono',monospace;
  --shadow:0 18px 45px rgba(17,24,39,.06);
}
[data-theme="dark"]{
  --bg:#0f141b; --surface:#141b23; --surface-2:#19212b; --surface-3:#1f2933;
  --border:#273240; --text:#e5ebf3; --muted:#a3afbf; --soft:#7d8a9b;
  --blu:#6ea8ff; --grn:#4ade80; --red:#f87171; --yel:#f6c768; --pur:#b388ff; --org:#ff8a65; --cyn:#67e8f9;
  --shadow:0 22px 50px rgba(0,0,0,.28);
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{max-width:100%;overflow-x:hidden}
body{background:var(--bg);color:var(--text);font-family:var(--font);-webkit-font-smoothing:antialiased}
button{font:inherit}
button:focus-visible,summary:focus-visible{outline:2px solid var(--blu);outline-offset:2px}
.page{max-width:1320px;width:100%;margin:0 auto;padding:28px 24px 44px;min-width:0}
.page-header{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;margin-bottom:18px;flex-wrap:wrap}
.page-copy{max-width:72ch;min-width:0}
.page-kicker{font:.72rem var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--soft);margin-bottom:10px}
.page-header h1{font-size:1.72rem;letter-spacing:-.05em;line-height:1.05}
.page-desc{margin-top:8px;color:var(--muted);line-height:1.45}
.theme-toggle{border:1px solid var(--border);background:var(--surface);color:var(--text);border-radius:999px;padding:9px 14px;min-height:44px;cursor:pointer;transition:border-color .2s,color .2s}
.theme-toggle:hover{border-color:var(--blu);color:var(--blu)}
.theme-toggle.hidden{display:none}
.summary-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin-bottom:14px}
.summary-card,.conclusion-box,.selector-wrap,.exp-panel{background:var(--surface);border:1px solid var(--border);border-radius:22px;box-shadow:var(--shadow);min-width:0}
.summary-card{padding:14px 16px}
.sc-label{font:.68rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.sc-value{margin-top:8px;font-size:1.45rem;font-weight:700;letter-spacing:-.04em;overflow-wrap:anywhere}
.sc-detail{margin-top:6px;font-size:.8rem;color:var(--muted);line-height:1.4}
.conclusion-box{padding:18px 20px;margin-bottom:14px}
.conclusion-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-end;margin-bottom:12px;flex-wrap:wrap}
.conclusion-head h2{font-size:1.06rem;letter-spacing:-.03em}
.conclusion-head span{font:.72rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.conclusion-list{display:grid;gap:8px;padding-left:18px}
.conclusion-list li{color:var(--muted);line-height:1.45;overflow-wrap:anywhere}
.selector-wrap{padding:16px 18px;margin-bottom:14px}
.selector-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-end;margin-bottom:12px;flex-wrap:wrap}
.selector-head h3{font-size:1.02rem;letter-spacing:-.03em}
.selector-head p{font-size:.82rem;color:var(--muted)}
.exp-selector{display:flex;gap:8px;flex-wrap:wrap}
.exp-chip{border:1px solid var(--border);background:var(--surface);color:var(--muted);border-radius:999px;padding:10px 14px;min-height:44px;cursor:pointer;display:flex;flex-direction:column;gap:3px;transition:border-color .2s,background .2s,color .2s}
.exp-chip strong{font-size:.9rem;color:var(--text);font-weight:600}
.exp-chip span{font:.72rem var(--mono);color:var(--soft)}
.exp-chip.active{background:rgba(37,99,235,.08);border-color:rgba(37,99,235,.2)}
.exp-panel{display:none;padding:18px 20px}
.exp-panel.active{display:block}
.exp-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;padding-bottom:16px;border-bottom:1px solid var(--border);flex-wrap:wrap}
.exp-head > div{min-width:0}
.exp-eyebrow{font:.72rem var(--mono);letter-spacing:.08em;text-transform:uppercase;margin-bottom:8px}
.exp-head h3{font-size:1.2rem;letter-spacing:-.04em}
.exp-headline{margin-top:6px;color:var(--muted);line-height:1.45;max-width:62ch}
.exp-meta{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;min-width:0;width:100%;max-width:520px}
.mini-stat{padding:10px 12px;border:1px solid var(--border);border-radius:16px;background:var(--surface-2);min-width:0}
.mini-stat span{display:block;font:.68rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.mini-stat strong{display:block;margin-top:6px;font-size:.95rem;overflow-wrap:anywhere}
.brief-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:16px 0}
.brief-card{padding:14px;border:1px solid var(--border);border-radius:18px;background:var(--surface-2);min-width:0}
.brief-label{font:.68rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft)}
.brief-value{margin-top:8px;font-size:1.25rem;font-weight:700;letter-spacing:-.03em;overflow-wrap:anywhere}
.brief-detail{margin-top:6px;font-size:.8rem;color:var(--muted);line-height:1.4}
.exp-details{border-top:1px solid var(--border);padding-top:14px}
.exp-details summary{cursor:pointer;list-style:none;font-weight:600;color:var(--text);min-height:44px;display:flex;align-items:center}
.exp-details summary::before{content:'▸';margin-right:8px;color:var(--soft)}
.exp-details[open] summary::before{content:'▾'}
.exp-details summary::-webkit-details-marker{display:none}
.details-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;margin-top:14px}
.details-grid > *{min-width:0}
.detail-card{padding:16px;border:1px solid var(--border);border-radius:18px;background:var(--surface-2);min-width:0}
.detail-card.detail-wide{grid-column:1 / -1}
.detail-card h4{font:.78rem var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--soft);margin-bottom:10px}
.detail-row{display:flex;justify-content:space-between;gap:10px;padding:8px 0;border-top:1px solid var(--border);flex-wrap:wrap}
.detail-row:first-child{padding-top:0;border-top:none}
.detail-row span{color:var(--muted);font-size:.82rem;min-width:0}
.detail-row strong{font:600 .85rem var(--mono);overflow-wrap:anywhere}
.detail-row em{font-style:normal;margin-left:6px}
.table-wrap{width:100%;max-width:100%;overflow:auto;max-height:420px;border-top:1px solid var(--border);margin-top:10px}
table{width:100%;border-collapse:collapse}
th,td{padding:10px 8px;border-bottom:1px solid var(--border);text-align:right;white-space:nowrap;font-size:.82rem}
th{position:sticky;top:0;background:var(--surface);z-index:2;color:var(--soft);font:500 .68rem var(--mono);letter-spacing:.08em;text-transform:uppercase}
th:first-child,td:first-child{text-align:left}
.bar-list{display:grid;gap:8px}
.bar-row{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center}
.bar-row span,.bar-row strong{font:.8rem var(--mono)}
.bar-track{height:10px;border-radius:999px;background:var(--surface-3);overflow:hidden}
.bar-fill{height:100%;border-radius:999px}
.narrative{color:var(--muted);line-height:1.55;font-size:.88rem;overflow-wrap:anywhere}
.pos{color:var(--grn)} .neg{color:var(--red)} .neut{color:var(--muted)}
.disclaimer{text-align:center;color:var(--soft);font:.72rem var(--mono);margin-top:26px}
@media(max-width:1180px){.summary-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:980px){.exp-meta,.brief-grid,.details-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}
@media(max-width:760px){
  .page{padding:20px 14px 32px}
  .page-header,.exp-head{flex-direction:column}
  .summary-grid,.exp-meta,.brief-grid,.details-grid{grid-template-columns:minmax(0,1fr)}
}
@media(max-width:360px){
  .page{padding:16px 10px 28px}
  .summary-grid{grid-template-columns:1fr}
  .exp-panel,.selector-wrap,.conclusion-box{padding:14px}
  .exp-chip,.theme-toggle{padding:10px 12px}
}
</style>
</head>
<body>
<div class="page">
  <header class="page-header">
    <div class="page-copy">
      <div class="page-kicker">Hoje / Insights</div>
      <h1>Insights analíticos</h1>
      <p class="page-desc">__DATA_D1__ → __DATA_D__/__ANO__ · Spot __SPOT__ · análise técnica e estrutura de opções.</p>
    </div>
    <div><button id="theme-toggle" class="theme-toggle" aria-label="Alternar tema claro e escuro" onclick="toggleTheme()">Tema</button></div>
  </header>


  <section class="conclusion-box">
    <div class="conclusion-head">
      <div><span>Conclusão global</span><h2>O que merece atenção hoje</h2></div>
      <div class="page-kicker">Spot __SPOT__</div>
    </div>
    <ul class="conclusion-list">__CONCLUSION_LIST__</ul>
  </section>

  __TECHNICAL__
  <section class="summary-grid">__SUMMARY_CARDS__</section>
  __SUMMARY_TABLE__
  __ATTRIBUTION_HTML__

  <section class="selector-wrap">
    <div class="selector-head">
      <div><h3>Por vencimento</h3><p>Detalhe sob demanda.</p></div>
    </div>
    <div class="exp-selector">__SELECTOR_HTML__</div>
  </section>

  __EXP_PANELS__

  <div class="disclaimer">Dados de fechamento B3 · Geração automática · Não constitui recomendação de investimento</div>
</div>

<script>
document.querySelectorAll('.exp-chip').forEach(chip => {
  chip.addEventListener('click', () => {
    const target = chip.dataset.target;
    document.querySelectorAll('.exp-chip').forEach(item => item.classList.remove('active'));
    document.querySelectorAll('.exp-panel').forEach(panel => panel.classList.remove('active'));
    chip.classList.add('active');
    const panel = document.getElementById(target);
    if (panel) panel.classList.add('active');
  });
});

</script>
</body>
</html>"""

    replacements = {
        "__DATA_D1__": DATA_D1,
        "__DATA_D__": DATA_D,
        "__ANO__": report_year,
        "__SPOT__": f"{spot:.2f}",
        "__SUMMARY_CARDS__": summary_cards_html,
        "__CONCLUSION_LIST__": conclusion_html,
        "__TECHNICAL__": technical_html,
        "__SUMMARY_TABLE__": summary_table_html,
        "__ATTRIBUTION_HTML__": render_attribution_html(attribution),
        "__SELECTOR_HTML__": selector_html,
        "__EXP_PANELS__": exp_html,
    }
    for key, value in replacements.items():
        html = html.replace(key, str(value))

    out = os.path.join(OUTPUT_DIR, f"bova11_insights_{DATA_D1.replace('/', '')}_vs_{DATA_D.replace('/', '')}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"\n  ✅ HTML (Insights): {out}")


# ═══════════════════════════════════════
# MAIN
# ═══════════════════════════════════════
def main():
    print("=" * 65)
    print("  BOVA11 Insights — Versão Automatizada")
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
    if not exp_files:
        print(f"⚠ Nenhum vencimento encontrado para TAG_D='{TAG_D}' em '{CSV_DIR}'.")
        sys.exit(1)
    exp_files.sort(key=lambda e: expiry_sort_key(e["label"], reference_iso))
    exp_files = [e for e in exp_files if (expiry_dte(e["label"], reference_iso) or 0) > 0]
    if not exp_files:
        print(f"⚠ Nenhum vencimento ativo encontrado para TAG_D='{TAG_D}' em '{CSV_DIR}'.")
        sys.exit(1)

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

    def has_valid_volume(vol_map):
        if not vol_map:
            return False
        return any((v.get('cv', 0) + v.get('pv', 0)) > 0 for v in vol_map.values())

    fech_d, vol_d, fech_d1, vol_d1 = {}, {}, {}, {}
    valid_vencimentos = []
    for v in VENCIMENTOS:
        k = v["key"]
        fech_d[k]  = parse_fech_csv(v["fech_csv"])
        vol_d[k]   = parse_vol_csv(v["vol_csv"]) if v.get("vol_csv") else {}
        fech_d1[k] = parse_fech_csv(v["fech_csv_d1"]) if v.get("fech_csv_d1") else []
        vol_d1[k]  = parse_vol_csv(v["vol_csv_d1"]) if v.get("vol_csv_d1") else {}
        s1 = f"OK ({len(fech_d1[k])} strikes)" if fech_d1[k] else "N/A (snapshot)"
        vol_state = "OK" if has_valid_volume(vol_d[k]) else "sem volume válido"
        if fech_d[k]:
            valid_vencimentos.append(v)
            print(f"  ✓ {k}: {v['name']:20s} | D: {len(fech_d[k]):3d} | D-1: {s1} | Vol: {vol_state}")
        else:
            print(f"  ⚠ {k}: {v['name']:20s} | D: {len(fech_d[k]):3d} | D-1: {s1} | Vol: {vol_state} — removido")

    if not valid_vencimentos:
        print("\n  ERRO: nenhum vencimento com fechamento válido.")
        sys.exit(1)

    inventory = expiration_inventory(CSV_DIR, TAG_D, reference_iso)
    valid_names = {v['name'] for v in valid_vencimentos}
    missing_expiries = [e['label'] for e in inventory if e['exp_date'] and e['exp_date'] > reference_iso and e['label'] not in valid_names]
    VENCIMENTOS = list(valid_vencimentos)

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

    # Todos os vencimentos usam a mesma grade de spot, sem corte de strikes.
    common_grid = build_spot_grid([row for v in VENCIMENTOS for row in fech_d[v['key']]], SPOT)
    gex_data = {v['key']: build_gex_data(fech_d[v['key']], v['name'], TAG_D, SPOT, common_grid)
                for v in VENCIMENTOS}
    totals = [g['net'] for g in gex_data.values()]
    gt_all = sum(totals) if not missing_expiries and all(value is not None for value in totals) else None
    agg_regime = gamma_regime(gt_all)
    agg_profile = aggregate_spot_profiles([g['profile'] for g in gex_data.values()])
    current_profile = min(agg_profile, key=lambda row: abs(row['spot'] - SPOT)) if agg_profile else {}
    model_complete = not missing_expiries and current_profile.get('iv_coverage', 0) >= 1
    aggregate_model_regime = gamma_regime(current_profile.get('gex_net')) if model_complete else 'Indisponível'
    roots = find_profile_roots(agg_profile) if model_complete else []
    agg_flip = min(roots, key=lambda value: abs(value - SPOT)) if roots else None
    total_gamma_oi = sum(g.get('oi_total', 0) or 0 for g in gex_data.values())
    aggregate_gamma_coverage = (
        sum((g.get('gamma_coverage', 0) or 0) * (g.get('oi_total', 0) or 0) for g in gex_data.values()) / total_gamma_oi
        if total_gamma_oi else None
    )
    aggregate_iv_coverage = current_profile.get('iv_coverage') if current_profile else None
    print(f"  GEX estático agregado: {fP(gt_all)} | Flip modelado: {agg_flip} | Regime estático: {agg_regime}")

    # Generate insights
    insights = generate_insights(rankings, gex_data, SPOT, DATA_D,
                                 reference_date=reference_iso, agg_gex_total=gt_all)

    # Atribuição diária: mesma base de contratos dos rankings, com spot D-1 do histórico.
    previous_complete = bool(TAG_D1 and previous_iso and any(fech_d1.get(v['key']) for v in VENCIMENTOS))
    attribution = None
    try:
        def build_attr_records(fech_map, vol_map, session_iso):
            out = []
            for v in VENCIMENTOS:
                rows_v = fech_map.get(v['key']) or []
                vol_v = vol_map.get(v['key']) or {}
                def override(_ticker, side, strike, vm=vol_v):
                    entry = vm.get(strike) or {}
                    return entry.get('coi' if side == 'call' else 'poi')
                out.extend(attribution_records_from_b3(rows_v, v['name'], session_iso, override))
            return out
        prev_records = build_attr_records(fech_d1, vol_d1, previous_iso)
        curr_records = build_attr_records(fech_d, vol_d, reference_iso)
        attribution = compute_daily_attribution(
            prev_records, curr_records,
            spot_d1=spot_d1, spot_d=SPOT,
            session_d1=previous_iso, session_d=reference_iso,
            metric="gex_brl_per_1pct",
            iv_unit="decimal",
            r=DEFAULT_RATE,
            previous_complete=previous_complete,
            current_complete=bool(curr_records),
            failed_expiries=missing_expiries,
        )
    except Exception as exc:
        attribution = {
            "complete": False,
            "reason": f"Falha ao calcular atribuição: {exc}",
            "reconciliation": {"reconciled": False},
        }

    # Totals
    total_oi = nullable_sum(nullable_sum([r['coi'], r['poi']]) for r in rankings.values())
    total_vol = nullable_sum(nullable_sum([r['cvol'], r['pvol']]) for r in rankings.values())

    if missing_expiries:
        total_oi = total_vol = None
    # Generate HTML
    from bova11_technical import daily_chart
    generate_html(insights, SPOT, gt_all, agg_flip, agg_regime, total_oi, total_vol, DATA_D1, DATA_D,
                  missing_expiries=missing_expiries, aggregate_flips=roots, aggregate_model_regime=aggregate_model_regime,
                  reference_date=reference_iso, aggregate_iv_coverage=aggregate_iv_coverage,
                  aggregate_gamma_coverage=aggregate_gamma_coverage, data_year=reference_year,
                  technical_html=daily_chart(reference_iso, SPOT), attribution=attribution,
                  aggregate_comparable=aggregate_comparable)
    print("\n  CONCLUÍDO ✅")


if __name__ == "__main__":
    main()
