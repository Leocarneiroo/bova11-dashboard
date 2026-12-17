#!/usr/bin/env python3
"""
BOVA11 Trade Score heurístico (com Auto-Detect de Data)

Usa dados públicos de OI, volume financeiro, IV e gregas dos CSVs para uma
pontuação heurística de atividade/liquidez. Não identifica participantes,
dealers, origem dos negócios ou direção validada. OI (contratos) e volume
financeiro (R$) são mantidos separados; giro quantidade/OI só é calculado
quando a quantidade negociada existe.

Detecta automaticamente as datas D-1 e D a partir dos arquivos CSV no diretório.
Solicita os spots de D-1 e D via input interativo.
"""
import os, glob, json, math, re, sys
from datetime import datetime
from html import escape

from bova11_shared import (
    calc_convexity_decomposition,
    discover_date_tags,
    expiry_label_to_iso_nearest,
    tag_to_iso_nearest,
    parse_b3_close_csv,
)
from bova11_expiry_family import matches_expiry_label

DIR        = os.path.dirname(os.path.abspath(__file__)) or "."
DATA_DIR   = os.path.join(DIR, '..', 'data')
OUTPUT_DIR = os.path.join(DIR, '..', 'output')

BIAS_LABELS = {
    'SELL_VOL': 'IV caindo',
    'BUY_VOL': 'IV subindo',
    'DIRECTIONAL': 'ΔOI + Gamma',
    'NEUTRAL': 'Neutro',
    'AVOID': 'Evitar',
    'INDISPONIVEL': 'Indisponível',
}
CONVICTION_LABELS = {'STRONG': 'Alta', 'MODERATE': 'Média', 'WEAK': 'Baixa'}

# ═══════════════════════════════════════
# AUTO-DISCOVERY DE DATAS
# ═══════════════════════════════════════
def extract_tag_from_filename(filename):
    """Extrai a tag de data do nome do arquivo (ex: '26fev')."""
    m = re.search(r'fechamento__([a-zA-Z0-9]+)_\.csv$', filename)
    if m:
        return m.group(1)
    m = re.search(r'fechamento \(([a-zA-Z0-9]+)\)\.csv$', filename)
    if m:
        return m.group(1)
    return None

def format_date_label(tag):
    """Formata tag como '26fev' para label '26/Fev'."""
    meses = {
        'jan': 'Jan', 'fev': 'Fev', 'mar': 'Mar', 'abr': 'Abr',
        'mai': 'Mai', 'jun': 'Jun', 'jul': 'Jul', 'ago': 'Ago',
        'set': 'Set', 'out': 'Out', 'nov': 'Nov', 'dez': 'Dez'
    }
    m = re.match(r'(\d{1,2})([a-z]{3})$', tag.lower())
    if m:
        dia = m.group(1)
        mes = meses.get(m.group(2), m.group(2).capitalize())
        return f"{dia}/{mes}"
    return tag

def discover_dates():
    dates = discover_date_tags(DATA_DIR)
    if not dates[0]:
        print("❌ Nenhum arquivo de fechamento encontrado no diretório.")
        sys.exit(1)
    return dates

def ask_spot(label):
    """Solicita o spot price ao usuário para um determinado dia."""
    while True:
        raw = input(f"  Digite o spot price do BOVA11 para {label} (ex: 188.50): ").strip().replace(',', '.')
        try:
            val = float(raw)
            if val > 0:
                return val
            print("  ❌ O spot deve ser maior que zero.")
        except ValueError:
            print("  ❌ Valor inválido. Use formato: 188.50")

# ═══════════════════════════════════════
# PARSERS
# ═══════════════════════════════════════
def parse_num(s):
    s = str(s).strip().replace('\r', '')
    if s in ('-', '--', ''):
        return None
    mult = 1
    if s.upper().endswith('M'):
        mult = 1e6; s = s[:-1]
    elif s.upper().endswith('K'):
        mult = 1e3; s = s[:-1]
    s = s.replace('%', '')
    if ',' in s and '.' in s:
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        parts = s.split(',')
        if len(parts) == 2 and len(parts[1]) <= 2:
            s = s.replace(',', '.')
        else:
            s = s.replace(',', '')
    try:
        return float(s) * mult
    except Exception:
        return None


def _finite(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class VolumeMap(dict):
    """Strike-keyed legacy mapping with an additional ticker-keyed index."""

    def __init__(self, *args, by_ticker=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.by_ticker = by_ticker if by_ticker is not None else {}


def _file_label(filename):
    match = re.match(r'venc_(.+?)_fechamento__', filename) or re.match(r'venc (.+?) fechamento', filename)
    return match.group(1).replace('_', ' ') if match else ""


def parse_csv(fp, ref_date=None):
    filename = os.path.basename(fp)
    label = _file_label(filename)
    expiry_date = expiry_label_to_iso_nearest(label, ref_date) if ref_date else None
    results = []
    for row in parse_b3_close_csv(fp):
        if not matches_expiry_label(row['call_ticker'], row['put_ticker'], label):
            continue
        item = {
            'strike': row['strike'],
            'call_ticker': (row.get('call_ticker') or '').strip(),
            'put_ticker': (row.get('put_ticker') or '').strip(),
            'c_ticker': (row.get('call_ticker') or '').strip(),
            'p_ticker': (row.get('put_ticker') or '').strip(),
            'expiry': label,
        }
        if expiry_date:
            item['expiry_date'] = expiry_date
        for side, full in (('c', 'call'), ('p', 'put')):
            for key in ('oi', 'delta', 'gamma', 'theta', 'vega', 'rho', 'iv', 'bid', 'ask', 'last', 'trades'):
                item[f'{side}_{key}'] = row.get(f'{full}_{key}')
            item[f'{side}_iv_source'] = row.get(f'{full}_iv_source')
            quote = row.get(f'{full}_xlsx_quote')
            if quote is not None and getattr(quote, 'trade_date', None):
                item[f'{side}_last_trade_date'] = quote.trade_date
        results.append(item)
    return results


def parse_vol(fp):
    if not fp or not os.path.exists(fp):
        return VolumeMap(by_ticker={})

    filename = os.path.basename(fp)
    label = _file_label(filename)

    with open(fp, 'r', encoding='latin-1') as f:
        lines = f.readlines()

    if not lines:
        return VolumeMap(by_ticker={})

    header = lines[0].strip().replace('\r', '').split(';')
    strike_col = 5
    for i, h in enumerate(header):
        if 'strike' in h.lower():
            strike_col = i
            break

    r = {}
    by_ticker = {}
    for line in lines[1:]:
        p = line.strip().replace('\r', '').split(';')
        if len(p) < 11:
            continue

        if not matches_expiry_label(p[0], p[10], label):
            continue

        strike = parse_num(p[strike_col])
        if strike is None or strike <= 0:
            continue

        if strike not in r:
            r[strike] = {'c_vol': 0.0, 'p_vol': 0.0, 'c_oi': 0.0, 'p_oi': 0.0}
        values = (
            ('c_vol', parse_num(p[1])), ('p_vol', parse_num(p[9])),
            ('c_oi', parse_num(p[2])), ('p_oi', parse_num(p[8])),
        )
        for key, value in values:
            r[strike][key] = r[strike][key] + value if r[strike][key] is not None and value is not None else None

        for side, ticker_col, vol_col, oi_col in (('c', 0, 1, 2), ('p', 10, 9, 8)):
            ticker = (p[ticker_col] or '').strip().upper()
            if not ticker:
                continue
            volume = parse_num(p[vol_col])
            oi = parse_num(p[oi_col])
            if ticker in by_ticker:
                prior = by_ticker[ticker]
                prior['volume'] = prior['volume'] + volume if prior['volume'] is not None and volume is not None else None
                prior['oi'] = prior['oi'] + oi if prior['oi'] is not None and oi is not None else None
            else:
                by_ticker[ticker] = {'side': side, 'strike': strike, 'volume': volume, 'oi': oi}
    return VolumeMap(r, by_ticker=by_ticker)

# ═══════════════════════════════════════
# DISCOVERY DE VENCIMENTOS
# ═══════════════════════════════════════
def discover_expirations(tag):
    """Retorna dict {nome_vencimento: filepath} para uma tag de data."""
    found = {}
    for fp in sorted(glob.glob(os.path.join(DATA_DIR, f"venc_*_fechamento__{tag}_.csv"))):
        m = re.match(r'venc_(.+?)_fechamento__', os.path.basename(fp))
        if m:
            found[m.group(1).replace('_', ' ')] = fp
    for fp in sorted(glob.glob(os.path.join(DATA_DIR, f"venc * fechamento ({tag}).csv"))):
        m = re.match(r'venc (.+) fechamento \(', os.path.basename(fp))
        if m and m.group(1) not in found:
            found[m.group(1)] = fp
    return found


def find_volume_file(close_path):
    if not close_path:
        return None
    filename = os.path.basename(close_path)
    tag = extract_tag_from_filename(filename)
    if not tag:
        return None
    if 'fechamento (' in filename:
        volume_name = filename.replace(f'({tag}).csv', f'({tag} Volume).csv')
    else:
        volume_name = filename.replace(f'__{tag}_.csv', f'__{tag}_Volume_.csv')
    candidate = os.path.join(os.path.dirname(close_path), volume_name)
    return candidate if os.path.exists(candidate) else None


def find_volume_for_expiry(label, tag):
    candidates = [
        os.path.join(DATA_DIR, f"venc {label} fechamento ({tag} Volume).csv"),
        os.path.join(DATA_DIR, f"venc_{label.replace(' ', '_')}_fechamento__{tag}_Volume_.csv"),
    ]
    return next((path for path in candidates if os.path.exists(path)), None)

# ═══════════════════════════════════════
# IDENTIDADE, VOLUME E QUALIDADE
# ═══════════════════════════════════════
def _side_code(side):
    return 'c' if str(side).strip().lower() in ('c', 'call') else 'p'


def _row_ticker(row, side):
    code = _side_code(side)
    full = 'call' if code == 'c' else 'put'
    ticker = row.get(f'{code}_ticker') or row.get(f'{full}_ticker') or ''
    return str(ticker).strip().upper()


def _contract_key(row, side, venc_name=None):
    code = _side_code(side)
    ticker = _row_ticker(row, side)
    expiry = row.get('expiry_date') or row.get('expiry') or venc_name or ''
    strike = _finite(row.get('strike'))
    if strike is None:
        return None
    return (ticker, code, str(expiry), round(strike, 6))


def _volume_values(vol, row, side):
    """Return (financial_volume_BRL, oi) for the exact contract when possible."""
    if vol is None:
        return None, None
    code = _side_code(side)
    ticker = _row_ticker(row, side)
    strike = _finite(row.get('strike'))
    by_ticker = getattr(vol, 'by_ticker', None)
    if by_ticker is not None:
        if not ticker:
            entry = vol.get(strike) if isinstance(vol, dict) else None
            if isinstance(entry, dict):
                return entry.get(f'{code}_vol'), entry.get(f'{code}_oi')
            return None, None
        record = by_ticker.get(ticker)
        if not isinstance(record, dict):
            return None, None
        if record.get('side') not in (None, code):
            return None, None
        record_strike = _finite(record.get('strike'))
        if record_strike is not None and strike is not None and abs(record_strike - strike) > 1e-6:
            return None, None
        return record.get('volume'), record.get('oi')
    if ticker and isinstance(vol, dict) and ticker in vol:
        record = vol[ticker]
        if isinstance(record, dict):
            return record.get(f'{code}_vol', record.get('volume')), record.get(f'{code}_oi', record.get('oi'))
    entry = vol.get(strike) if isinstance(vol, dict) else None
    if isinstance(entry, dict):
        return entry.get(f'{code}_vol'), entry.get(f'{code}_oi')
    return None, None


def _quantity_value(row, vol, side):
    code = _side_code(side)
    for key in (f'{code}_quantity', f'{code}_qty', f'{code}_traded_quantity'):
        value = _finite(row.get(key))
        if value is not None:
            return value
    ticker = _row_ticker(row, side)
    by_ticker = getattr(vol, 'by_ticker', None)
    if by_ticker and ticker and isinstance(by_ticker.get(ticker), dict):
        for key in ('quantity', 'qty'):
            value = _finite(by_ticker[ticker].get(key))
            if value is not None:
                return value
    return None


def _quote_metrics(bid, ask, last_trade_date=None, ref_date=None):
    bid_v, ask_v = _finite(bid), _finite(ask)
    mid = spread_pct = None
    if bid_v is not None and ask_v is not None and bid_v > 0 and ask_v > 0 and ask_v >= bid_v:
        mid = (bid_v + ask_v) / 2.0
        if mid > 0:
            spread_pct = (ask_v - bid_v) / mid * 100.0
    if bid_v is None and ask_v is None:
        quality = 'sem cotação'
    elif bid_v is None or ask_v is None:
        quality = 'unilateral'
    elif bid_v <= 0 and ask_v <= 0:
        quality = 'sem cotação'
    elif bid_v <= 0 or ask_v <= 0:
        quality = 'unilateral'
    elif ask_v < bid_v:
        quality = 'inconsistente'
    elif spread_pct is None:
        quality = 'sem cotação'
    elif spread_pct <= 5.0:
        quality = 'boa'
    elif spread_pct <= 15.0:
        quality = 'aceitável'
    else:
        quality = 'ampla'
    age = None
    if last_trade_date and ref_date:
        try:
            age = (datetime.strptime(str(ref_date), '%Y-%m-%d').date()
                   - datetime.strptime(str(last_trade_date), '%Y-%m-%d').date()).days
        except (TypeError, ValueError):
            age = None
        if age is not None and age < 0:
            age = None
    return mid, spread_pct, quality, age


def _iv_quality(iv, price_quality, spread_pct):
    iv_v = _finite(iv)
    if iv_v is None or iv_v <= 0:
        return 'ausente'
    if price_quality in ('sem cotação', 'unilateral', 'inconsistente'):
        return 'sem cotação confiável'
    if spread_pct is not None and spread_pct > 15.0:
        return 'spread amplo'
    return 'ok'

# ═══════════════════════════════════════
# CÁLCULO DO TRADE SCORE (heurística)
# ═══════════════════════════════════════
def calc_trade_scores(d1_rows, d_rows, d1_vol, d_vol, spot_d1, spot_d, venc_name, tag_d1, tag_d):
    session_date_d = tag_to_iso_nearest(tag_d)
    session_date_d1 = tag_to_iso_nearest(tag_d1, session_date_d)
    d1_map = {}
    for row in d1_rows:
        for side in ('c', 'p'):
            key = _contract_key(row, side, venc_name)
            if key is not None:
                d1_map.setdefault(key, row)

    known_oi = [
        r['c_oi'] + r['p_oi'] for r in d_rows
        if r.get('c_oi') is not None and r.get('p_oi') is not None
    ]
    max_oi = max(known_oi, default=0) or 1
    known_vol = []
    for r in d_rows:
        c_vol = _finite(_volume_values(d_vol, r, 'c')[0])
        p_vol = _finite(_volume_values(d_vol, r, 'p')[0])
        if c_vol is not None and p_vol is not None:
            known_vol.append(c_vol + p_vol)
    max_vol_d = max(known_vol, default=0) or 1

    results = []
    for r_d in d_rows:
        strike = r_d['strike']
        for side in ['c', 'p']:
            key = _contract_key(r_d, side, venc_name)
            r_d1 = d1_map.get(key) if key is not None else None
            if r_d1 is None:
                continue

            oi_d = _finite(r_d.get(f'{side}_oi'))
            oi_d1 = _finite(r_d1.get(f'{side}_oi'))
            if oi_d1 is None:
                oi_d1 = _finite(_volume_values(d1_vol, r_d1, side)[1])
            vol_d = _finite(_volume_values(d_vol, r_d, side)[0])
            vol_d1 = _finite(_volume_values(d1_vol, r_d1, side)[0])
            if oi_d is None or oi_d1 is None or vol_d is None or vol_d1 is None:
                continue

            d_oi = oi_d - oi_d1
            d_vol_v = vol_d - vol_d1

            iv_d = _finite(r_d.get(f'{side}_iv'))
            iv_d1 = _finite(r_d1.get(f'{side}_iv'))
            d_iv = (iv_d - iv_d1) if (iv_d is not None and iv_d1 is not None) else None

            delta_d = _finite(r_d.get(f'{side}_delta'))
            delta_d1 = _finite(r_d1.get(f'{side}_delta'))
            gamma_d = _finite(r_d.get(f'{side}_gamma'))
            gamma_d1 = _finite(r_d1.get(f'{side}_gamma'))
            vega_d = _finite(r_d.get(f'{side}_vega'))

            quantity_d = _quantity_value(r_d, d_vol, side)
            turnover = quantity_d / oi_d if (quantity_d is not None and oi_d > 0) else None

            missing = []
            if quantity_d is None:
                missing.append('quantity')
            if delta_d is None:
                missing.append('delta_d')
            if delta_d1 is None:
                missing.append('delta_d1')
            if gamma_d is None:
                missing.append('gamma_d')
            if iv_d is None:
                missing.append('iv_d')
            if iv_d1 is None:
                missing.append('iv_d1')

            # === ATIVIDADE / OI (0-50) — leitura heurística, não institucional ===
            oi_size_sc = 15 * (oi_d / max_oi) if max_oi > 0 else 0
            if oi_d1 > 0:
                oi_chg_pct = abs(d_oi) / oi_d1
                oi_chg_sc = min(20, 20 * oi_chg_pct / 0.3)
            else:
                oi_chg_sc = 10 if abs(d_oi) > 1000 else 0

            if turnover is not None:
                if d_oi > 0 and turnover > 0.1:
                    oi_dir_sc = 10
                elif d_oi < 0 and quantity_d is not None and quantity_d > abs(d_oi) * 0.5:
                    oi_dir_sc = 8
                else:
                    oi_dir_sc = 3
            elif oi_d1 > 0:
                rel_change = abs(d_oi) / oi_d1
                if d_oi > 0 and rel_change >= 0.1:
                    oi_dir_sc = 8
                elif d_oi < 0 and rel_change >= 0.1:
                    oi_dir_sc = 6
                else:
                    oi_dir_sc = 3
            else:
                oi_dir_sc = 3

            dist = abs(strike - spot_d)
            prox_sc = max(0, 5 * (1 - dist / 8))
            activity_score = oi_size_sc + oi_chg_sc + oi_dir_sc + prox_sc

            # === FLUXO (0-30) — volume financeiro em R$ separado de OI ===
            vol_rel_sc = 15 * (vol_d / max_vol_d) if max_vol_d > 0 else 0
            if turnover is not None:
                if 0.1 < turnover < 0.5:
                    turnover_sc = 10
                elif 0.05 < turnover <= 0.1 or 0.5 <= turnover < 2:
                    turnover_sc = 6
                else:
                    turnover_sc = 2
            else:
                turnover_sc = 0.0
            if vol_d1 > 0:
                vol_chg_sc = min(5, 5 * abs(d_vol_v) / max(vol_d1, 1) / 2)
            else:
                vol_chg_sc = 3 if vol_d > 1000 else 0
            flow_score = vol_rel_sc + turnover_sc + vol_chg_sc

            # === CONVEXIDADE (0-20) ===
            if d_iv is not None and abs(d_iv) > 0.1:
                iv_sc = min(10, 10 * abs(d_iv) / 3)
            else:
                iv_sc = 0
            if gamma_d is not None:
                gamma_sc = min(5, 5 * abs(gamma_d) / 0.05) if gamma_d != 0 else 0
            else:
                gamma_sc = None
            bid = _finite(r_d.get(f'{side}_bid'))
            ask = _finite(r_d.get(f'{side}_ask'))
            last_trade_date = r_d.get(f'{side}_last_trade_date')
            mid, spread_pct, quote_quality_label, quote_age_days = _quote_metrics(
                bid, ask, last_trade_date, session_date_d
            )
            ba_sc = 0.0
            if spread_pct is not None:
                ba_sc = max(0, 5 * (1 - spread_pct / 15))
            conv_score = iv_sc + (gamma_sc if gamma_sc is not None else 0.0) + ba_sc
            total_score = activity_score + flow_score + conv_score

            # === DECOMPOSIÇÃO E LEITURA HEURÍSTICA ===
            decomp = None
            driver = 'INDISPONIVEL'
            if delta_d is not None and delta_d1 is not None:
                decomp = calc_convexity_decomposition(
                    strike=strike,
                    option_type='CALL' if side == 'c' else 'PUT',
                    spot_d=spot_d,
                    spot_d1=spot_d1,
                    delta_d=delta_d,
                    delta_d1=delta_d1,
                    gamma_d=gamma_d,
                    gamma_d1=gamma_d1,
                    iv_d=iv_d,
                    iv_d1=iv_d1,
                    expiry_label=venc_name,
                    session_date_d=session_date_d,
                    session_date_d1=session_date_d1,
                    r=0.0,
                )
                values = [
                    ('GAMMA', decomp['abs_gamma']),
                    ('VANNA', decomp['abs_vanna']),
                    ('CHARM', decomp['abs_charm']),
                    ('RESIDUAL', decomp['abs_residual']),
                ]
                values.sort(key=lambda x: x[1], reverse=True)
                if values[0][1] > 1e-12:
                    driver = values[0][0]
                    if values[1][1] >= values[0][1] * 0.85:
                        driver = 'MIXED'

            is_atm = dist < 3
            iv_falling = d_iv is not None and d_iv < -0.5
            iv_rising = d_iv is not None and d_iv > 0.5
            oi_rising = d_oi > 0
            oi_falling = d_oi < 0
            is_put = side == 'p'
            is_call = side == 'c'

            if driver == 'INDISPONIVEL' or delta_d is None:
                bias = 'INDISPONIVEL'
            elif driver in ('CHARM', 'RESIDUAL') and not is_atm:
                bias = 'AVOID'
            elif driver == 'RESIDUAL':
                bias = 'AVOID'
            elif iv_falling and oi_rising and driver in ('VANNA', 'MIXED'):
                bias = 'SELL_VOL'
            elif iv_rising and oi_rising and driver in ('VANNA', 'MIXED'):
                bias = 'BUY_VOL'
            elif iv_falling and oi_falling:
                bias = 'SELL_VOL'
            elif driver == 'GAMMA' and oi_rising:
                bias = 'DIRECTIONAL' if (is_call or is_put) else 'NEUTRAL'
            elif oi_rising and is_atm:
                bias = 'NEUTRAL'
            elif total_score > 40:
                if iv_falling:
                    bias = 'SELL_VOL'
                elif iv_rising:
                    bias = 'BUY_VOL'
                else:
                    bias = 'NEUTRAL'
            else:
                bias = 'AVOID'

            activity_agrees = activity_score > 25
            flow_agrees = flow_score > 15
            if activity_agrees and flow_agrees:
                conviction = 'STRONG'
            elif activity_agrees or flow_agrees:
                conviction = 'MODERATE'
            else:
                conviction = 'WEAK'

            results.append({
                'k': strike, 'strike': strike, 'side': 'CALL' if is_call else 'PUT',
                'ticker': _row_ticker(r_d, side) or _row_ticker(r_d1, side),
                'venc': venc_name, 'expiry': r_d.get('expiry') or venc_name,
                'score': round(total_score, 1),
                'score_kind': 'heuristica',
                'inst_sc': round(activity_score, 1),
                'activity_sc': round(activity_score, 1),
                'flow_sc': round(flow_score, 1),
                'conv_sc': round(conv_score, 1),
                'iv_sc': round(iv_sc, 1),
                'gamma_sc': round(gamma_sc, 1) if gamma_sc is not None else None,
                'ba_sc': round(ba_sc, 1),
                'turnover_sc': round(turnover_sc, 1),
                'bias': bias,
                'bias_text': BIAS_LABELS.get(bias, bias),
                'conviction': conviction,
                'conviction_text': CONVICTION_LABELS.get(conviction, conviction),
                'driver': driver,
                'd_oi': d_oi, 'd_vol': d_vol_v, 'vol_d': vol_d, 'vol_d1': vol_d1,
                'd_iv': round(d_iv, 2) if d_iv is not None else None,
                'oi_d': oi_d, 'oi_d1': oi_d1,
                'quantity_d': quantity_d,
                'turnover': round(turnover, 4) if turnover is not None else None,
                'spread_pct': round(spread_pct, 1) if spread_pct is not None else None,
                'mid': round(mid, 4) if mid is not None else None,
                'quote_quality': quote_quality_label,
                'quote_age_days': quote_age_days,
                'iv_quality': _iv_quality(iv_d, quote_quality_label, spread_pct),
                'bid': bid, 'ask': ask,
                'last_trade_date': last_trade_date,
                'delta': round(delta_d, 4) if delta_d is not None else None,
                'gamma': round(gamma_d, 6) if gamma_d is not None else None,
                'vega': round(vega_d, 4) if vega_d is not None else None,
                'gamma_contrib': round(decomp['gamma_contrib'], 6) if decomp else None,
                'vanna_contrib': round(decomp['vanna_contrib'], 6) if decomp else None,
                'charm_contrib': round(decomp['charm_contrib'], 6) if decomp else None,
                'residual': round(decomp['residual'], 6) if decomp else None,
                'missing': missing,
                'signal_status': 'indisponivel' if bias == 'INDISPONIVEL' else ('parcial' if missing else 'completo'),
            })

    return results

# ═══════════════════════════════════════
# GERAÇÃO DO HTML
# ═══════════════════════════════════════
def gen_html(all_results, filename, data_d1, data_d, spot_d1, spot_d):
    all_r = [r for v in all_results.values() for r in v]
    all_r.sort(key=lambda x: x.get('score', 0) or 0, reverse=True)

    total = len(all_r)
    bias_counts = {}
    for r in all_r:
        bias = r.get('bias', 'INDISPONIVEL')
        bias_counts[bias] = bias_counts.get(bias, 0) + 1
    conv_counts = {}
    for r in all_r:
        conv = r.get('conviction', 'WEAK')
        conv_counts[conv] = conv_counts.get(conv, 0) + 1

    top60 = [r for r in all_r if (r.get('score') or 0) >= 50][:12]

    note_html = ''
    if total == 0:
        note_html = (
            '<div class="sec" style="border-color:#cf222e">'
            '<h2>⚠️ Trade Score indisponível nesta sessão</h2>'
            f'<p>O fechamento de D-1 ({escape(str(data_d1))}) não traz delta, gamma e IV '
            '(arquivo no schema de volume, 11 colunas). Sem esses campos, as variações '
            'necessárias ao score, ao driver e à leitura heurística não podem ser '
            'calculadas. Nenhum valor foi estimado ou preenchido.</p>'
            '</div>'
        )

    def bias_badge(b, row=None):
        cls = {
            'SELL_VOL': 'bias-sell-vol', 'BUY_VOL': 'bias-buy-vol',
            'DIRECTIONAL': 'bias-directional', 'NEUTRAL': 'bias-neutral',
            'AVOID': 'bias-avoid', 'INDISPONIVEL': 'bias-neutral',
        }.get(b, 'bias-neutral')
        label = (row or {}).get('bias_text') or BIAS_LABELS.get(b, str(b))
        return f'<span class="{cls}" title="{escape(str(b))}">{escape(str(label))}</span>'

    def conv_badge(c, row=None):
        cls = {'STRONG': 'conv-strong', 'MODERATE': 'conv-moderate', 'WEAK': 'conv-weak'}.get(c, 'conv-weak')
        label = (row or {}).get('conviction_text') or CONVICTION_LABELS.get(c, str(c))
        return f'<span class="{cls}" title="{escape(str(c))}">{escape(str(label))}</span>'

    def driver_badge(d):
        key = str(d or 'INDISPONIVEL').split('/')[0]
        mapping = {
            'GAMMA': ('#4ade80', 'GAMMA/SPOT'),
            'VANNA': ('#38bdf8', 'VANNA/IV'),
            'CHARM': ('#f472b6', 'CHARM/TEMPO'),
            'MIXED': ('#fbbf24', 'MIXED'),
            'INDISPONIVEL': ('var(--text2)', 'INDISPONÍVEL'),
        }
        color, label = mapping.get(key, ('var(--text2)', str(d or '?')))
        return f'<span style="color:{color};font-weight:700;font-size:.85em">{escape(label)}</span>'

    def score_color(s):
        if s >= 60: return '#4ade80'
        if s >= 40: return '#fbbf24'
        if s >= 25: return '#ffab70'
        return '#f85149'

    def fmt_oi(v):
        if v is None:
            return '—'
        if abs(v) >= 1e6: return f'{v/1e6:+.1f}M'
        if abs(v) >= 1e3: return f'{v/1e3:+.0f}k'
        return f'{v:+.0f}'

    def oi_direction(v):
        if v is None: return 'sem dado'
        return 'aumento' if v > 0 else 'queda' if v < 0 else 'sem variação'

    opp_html = ''
    if top60:
        for r in top60:
            sc = score_color(r.get('score') or 0)
            d_iv = r.get('d_iv')
            div_str = f"{d_iv:+.2f}pp" if d_iv is not None else "N/A"
            k = r.get('k', 0) or 0
            opp_html += f'''<div class="opp" style="background:var(--bg2);border:1px solid var(--brd);border-radius:8px;padding:16px;border-top:3px solid {sc};min-width:0">
<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px">
<span style="font-size:1.3em;font-weight:700">K{k:.0f}</span>
<span style="background:{sc};color:#000;padding:4px 12px;border-radius:20px;font-weight:700">{r.get('score', 0):.0f}</span>
</div>
<div style="margin-bottom:6px;display:flex;gap:6px;flex-wrap:wrap">{bias_badge(r.get('bias', 'INDISPONIVEL'), r)} {conv_badge(r.get('conviction', 'WEAK'), r)}</div>
<div style="font-size:.85em;color:var(--text2)">
<div>{escape(str(r.get('side', '')))} · {escape(str(r.get('venc', '')))} · {driver_badge(r.get('driver'))}</div>
<div>ΔOI: <span>{fmt_oi(r.get('d_oi'))} ({oi_direction(r.get('d_oi'))})</span> · ΔIV: <span>{div_str}</span></div>
<div>Atividade OI:{r.get('inst_sc', 0):.0f} · Fluxo:{r.get('flow_sc', 0):.0f} · Convexidade:{r.get('conv_sc', 0):.0f}</div>
<div>Qualidade da cotação: {escape(str(r.get('quote_quality') or '—'))}</div>
</div></div>'''
    else:
        opp_html = '<p style="color:var(--text2)">Nenhuma pontuação heurística ≥ 50 nesta sessão.</p>'

    def table_cells(r):
        d_iv = r.get('d_iv')
        div_str = f"{d_iv:+.2f}" if d_iv is not None else "—"
        spread = f"{r['spread_pct']:.1f}%" if r.get('spread_pct') is not None else "—"
        quality = str(r.get('quote_quality') or '—')
        missing = r.get('missing') or []
        return [
            str(r.get('side', '')), escape(str(r.get('venc', ''))), driver_badge(r.get('driver')),
            f"{r.get('score', 0):.1f}", bias_badge(r.get('bias', 'INDISPONIVEL'), r),
            conv_badge(r.get('conviction', 'WEAK'), r),
            f"{r.get('inst_sc', 0):.0f}", f"{r.get('flow_sc', 0):.0f}", f"{r.get('conv_sc', 0):.0f}",
            f"{fmt_oi(r.get('d_oi'))} ({oi_direction(r.get('d_oi'))})",
            f"{r.get('vol_d', 0):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.'),
            div_str, escape(spread), escape(quality), escape(', '.join(missing) if missing else '—'),
        ]

    tbl = ''
    for i, r in enumerate(all_r[:120], 1):
        sc = score_color(r.get('score') or 0)
        cells = table_cells(r)
        tbl += (
            f'<tr><td>{i}</td><td><strong>K{(r.get("k", 0) or 0):.0f}</strong></td>'
            f'<td>{cells[0]}</td><td>{cells[1]}</td><td>{cells[2]}</td>'
            f'<td style="color:{sc};font-weight:700;font-size:1.1em">{cells[3]}</td>'
            f'<td>{cells[4]}</td><td>{cells[5]}</td>'
            f'<td>{cells[6]}</td><td>{cells[7]}</td><td>{cells[8]}</td>'
            f'<td>{cells[9]}</td><td>{cells[10]}</td><td>{cells[11]}</td>'
            f'<td>{cells[12]}</td><td>{cells[13]}</td><td>{cells[14]}</td></tr>'
        )

    css = """
:root{--bg:#ffffff;--bg2:#f6f8fa;--bg3:#eaeef2;--text:#1f2328;--text2:#636c76;--brd:#d0d7de}
[data-theme="dark"]{--bg:#0d1117;--bg2:#161b22;--bg3:#21262d;--text:#c9d1d9;--text2:#8b949e;--brd:#30363d}
*{margin:0;padding:0;box-sizing:border-box}
html,body{max-width:100%;overflow-x:hidden}
body{font-family:-apple-system,system-ui,sans-serif;background:var(--bg);color:var(--text);padding:20px;line-height:1.6}
[data-theme="dark"] .bias-sell-vol{color:#3fb950!important;background:#0d2818!important;border-color:#3fb950!important}
[data-theme="dark"] .bias-buy-vol{color:#38bdf8!important;background:#0c2d48!important;border-color:#38bdf8!important}
[data-theme="dark"] .bias-directional{color:#fbbf24!important;background:#3d3310!important;border-color:#fbbf24!important}
[data-theme="dark"] .bias-neutral{color:#8b949e!important;background:#21262d!important;border-color:#8b949e!important}
[data-theme="dark"] .bias-avoid{color:#f85149!important;background:#3d1418!important;border-color:#f85149!important}
[data-theme="dark"] .conv-strong{color:#4ade80!important;background:#0d2818!important;border-color:#4ade80!important}
[data-theme="dark"] .conv-moderate{color:#38bdf8!important;background:#0c2d48!important;border-color:#38bdf8!important}
[data-theme="dark"] .conv-weak{color:#6b7280!important;background:#1f2937!important;border-color:#6b7280!important}
.bias-sell-vol{color:#1a7f37;background:#d1f7dd;padding:3px 8px;border-radius:4px;border:1px solid #1a7f37;font-size:.8em;font-weight:600}
.bias-buy-vol{color:#0969da;background:#cce5ff;padding:3px 8px;border-radius:4px;border:1px solid #0969da;font-size:.8em;font-weight:600}
.bias-directional{color:#9a6700;background:#fff3cd;padding:3px 8px;border-radius:4px;border:1px solid #9a6700;font-size:.8em;font-weight:600}
.bias-neutral{color:#636c76;background:#eaeef2;padding:3px 8px;border-radius:4px;border:1px solid #636c76;font-size:.8em;font-weight:600}
.bias-avoid{color:#cf222e;background:#ffdce0;padding:3px 8px;border-radius:4px;border:1px solid #cf222e;font-size:.8em;font-weight:600}
.conv-strong{color:#1a7f37;background:#d1f7dd;padding:2px 6px;border-radius:4px;border:1px solid #1a7f37;font-size:.75em}
.conv-moderate{color:#0969da;background:#cce5ff;padding:2px 6px;border-radius:4px;border:1px solid #0969da;font-size:.75em}
.conv-weak{color:#636c76;background:#eaeef2;padding:2px 6px;border-radius:4px;border:1px solid #636c76;font-size:.75em}
.hdr{background:var(--bg2);border:1px solid var(--brd);border-radius:12px;padding:24px;margin-bottom:24px;display:flex;justify-content:space-between;align-items:flex-start;gap:14px;flex-wrap:wrap;min-width:0}
.hdr>div{min-width:0}.hdr h1{font-size:1.8em;margin-bottom:8px;overflow-wrap:anywhere}.hdr .meta{color:var(--text2);overflow-wrap:anywhere}
.sg{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(130px,100%),1fr));gap:12px;margin-bottom:24px;min-width:0}
.sc{background:var(--bg2);border:1px solid var(--brd);border-radius:8px;padding:14px;text-align:center;min-width:0}
.sc .l{color:var(--text2);font-size:.82em;margin-bottom:3px}.sc .v{font-size:1.5em;font-weight:700}
.sec{background:var(--bg2);border:1px solid var(--brd);border-radius:12px;padding:20px;margin-bottom:24px;min-width:0}
.sec h2{font-size:1.3em;margin-bottom:16px;padding-bottom:12px;border-bottom:1px solid var(--brd)}
.og{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(220px,100%),1fr));gap:16px;margin-bottom:24px;min-width:0}
.controls{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px;min-width:0}
.controls>*{min-width:0;max-width:100%}
input,select,button{background:var(--bg2);color:var(--text);border:1px solid var(--brd);border-radius:6px;padding:10px 12px;min-height:44px;font-size:14px}
button{cursor:pointer}button:hover{border-color:var(--text2)}
button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid #38bdf8;outline-offset:2px}
.controls input[type=search]{flex:1 1 200px}
.table-wrap{width:100%;max-width:100%;overflow:auto;max-height:70vh;border:1px solid var(--brd);border-radius:8px;-webkit-overflow-scrolling:touch}
table{width:100%;min-width:980px;border-collapse:collapse;font-size:.85em}
th,td{padding:10px 8px;text-align:center;border-bottom:1px solid var(--brd)}
th{background:var(--bg3);font-weight:600;color:var(--text2);position:sticky;top:0;font-size:.75em;text-transform:uppercase;z-index:1}
tr:hover{background:var(--bg3)}
.meth{background:var(--bg3);border:1px solid var(--brd);padding:16px;border-radius:8px;margin-top:24px}
.meth h3{margin-bottom:12px;color:#38bdf8}.meth ul{margin-left:20px;color:var(--text2)}.meth li{margin:8px 0}
.disclaimer{border-left:4px solid #38bdf8;padding:12px 14px;background:var(--bg2);border-radius:6px;margin-bottom:18px;color:var(--text2)}
@media(max-width:700px){body{padding:12px}.hdr{padding:16px}.hdr h1{font-size:1.35em}.sec{padding:14px}.controls>*{flex:1 1 100%}input,select,button{width:100%}.table-wrap{max-height:65dvh}}
"""

    rows_json = json.dumps(all_r, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    cols = ['k', 'side', 'venc', 'driver', 'score', 'bias', 'conviction', 'inst_sc', 'flow_sc', 'conv_sc', 'd_oi', 'vol_d', 'd_iv', 'spread_pct', 'quote_quality', 'missing']
    cols_json = json.dumps(cols)

    js = """
(() => {
const rows=__ROWS__, cols=__COLS__;
const body=document.getElementById('tbody'), search=document.getElementById('search'), side=document.getElementById('side'), sortSel=document.getElementById('sort'), count=document.getElementById('count');
const fmt=v=>v===null||v===undefined?'—':typeof v==='number'?new Intl.NumberFormat('pt-BR',{maximumFractionDigits:4}).format(v):String(v);
const fmtSigned=v=>v===null||v===undefined?'—':(typeof v==='number'&&v>0?'+':'')+fmt(v);
const fmtMoney=v=>v===null||v===undefined?'—':new Intl.NumberFormat('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2}).format(v);
const biasText=r=>r.bias_text||r.bias||'Indisponível';
const convText=r=>r.conviction_text||r.conviction||'—';
const dir=v=>v===null||v===undefined?'sem dado':v>0?'aumento':v<0?'queda':'sem variação';
function filtered(){const q=search.value.toLowerCase().trim();let list=rows.filter(r=>(!side.value||String(r.side||'').toLowerCase()===side.value)&&(!q||[r.k,r.ticker,r.venc,r.bias,r.driver,r.quote_quality,r.side].some(v=>String(v??'').toLowerCase().includes(q))));
const key=sortSel.value;list.sort((a,b)=>{if(key==='quality'){const rank=x=>({'boa':0,'aceitável':1,'ampla':2,'unilateral':3,'sem cotação':4,'inconsistente':5}[x.quote_quality]??9);return rank(a)-rank(b)||((b.score||0)-(a.score||0))}if(key==='liquidity'){return (b.vol_d||0)-(a.vol_d||0)}if(key==='d_oi'){return Math.abs(b.d_oi||0)-Math.abs(a.d_oi||0)}return (b.score||0)-(a.score||0)});return list}
function draw(){const list=filtered();body.replaceChildren(...list.slice(0,120).map((r,i)=>{const tr=document.createElement('tr');const cells=[i+1,'K'+fmt(r.k),r.side,r.venc,r.driver||'INDISPONÍVEL',fmt(r.score),biasText(r),convText(r),fmt(r.inst_sc),fmt(r.flow_sc),fmt(r.conv_sc),fmtSigned(r.d_oi)+' ('+dir(r.d_oi)+')',fmtMoney(r.vol_d),r.d_iv==null?'—':fmtSigned(r.d_iv),r.spread_pct==null?'—':fmt(r.spread_pct)+'%',r.quote_quality||'—',(r.missing||[]).join(', ')||'—'];for(const value of cells){const td=document.createElement('td');td.textContent=value;tr.append(td)}return tr}));count.textContent=list.length+' contratos (exibindo até 120)'}
[search,side,sortSel].forEach(x=>x.addEventListener('input',draw));draw();
document.getElementById('download').onclick=()=>{const list=filtered(),q=v=>'"'+String(v??'').replaceAll('"','""')+'"';const csv=[__CSV_HEADER__, ...list.map(r=>cols.map(k=>q(k==='missing'?(r[k]||[]).join('; '):r[k])).join(';'))].join('\\r\\n');const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\\ufeff'+csv],{type:'text/csv;charset=utf-8'}));a.download='bova11_trade_score_heuristica.csv';a.click();URL.revokeObjectURL(a.href)};
})();
"""
    csv_header = json.dumps(['#', 'strike', 'side', 'venc', 'driver', 'score_heuristica', 'bias', 'conviction', 'atividade_oi', 'fluxo', 'convexidade', 'd_oi', 'volume_financeiro_d', 'd_iv_pp', 'spread_pct', 'quote_quality', 'missing'], ensure_ascii=False)
    js = js.replace('__ROWS__', rows_json).replace('__COLS__', cols_json).replace('__CSV_HEADER__', csv_header)

    html = f'''<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BOVA11 Trade Score Heurístico — {escape(str(data_d1))} vs {escape(str(data_d))}</title>
<script src="shared.js"></script>
<style>{css}</style></head><body>
<div class="hdr"><div><h1>BOVA11 Trade Score Heurístico</h1>
<div class="meta">{escape(str(data_d1))} vs {escape(str(data_d))} | Spot: <strong style="color:#38bdf8">{spot_d1:.2f} → {spot_d:.2f}</strong> (Δ{spot_d-spot_d1:+.2f})</div></div>
<button id="theme-toggle" onclick="toggleTheme()" title="Alternar tema" aria-label="Alternar tema claro e escuro" style="background:var(--bg2);border:1px solid var(--brd);color:var(--text);border-radius:8px;padding:10px 14px;min-height:44px;cursor:pointer;font-size:1rem;line-height:1;transition:all 0.2s;">◐ Tema</button></div>

{note_html}
<div class="disclaimer"><strong>Leitura heurística.</strong> Pontuação construída a partir de OI, volume financeiro (R$), IV, gregas e spread. OI (contratos) e volume financeiro (R$) ficam separados; a razão volume financeiro/OI não é tratada como giro. Quando a quantidade negociada não existe, o componente de giro fica indisponível. Não identifica participantes, dealers, origem dos negócios nem direção validada.</div>

<div class="sg">
<div class="sc"><div class="l">Total</div><div class="v" style="color:#7dd3fc">{total}</div></div>
<div class="sc"><div class="l">IV caindo</div><div class="v" style="color:#3fb950">{bias_counts.get('SELL_VOL', 0)}</div></div>
<div class="sc"><div class="l">IV subindo</div><div class="v" style="color:#38bdf8">{bias_counts.get('BUY_VOL', 0)}</div></div>
<div class="sc"><div class="l">ΔOI + Gamma</div><div class="v" style="color:#fbbf24">{bias_counts.get('DIRECTIONAL', 0)}</div></div>
<div class="sc"><div class="l">Neutro</div><div class="v" style="color:#8b949e">{bias_counts.get('NEUTRAL', 0)}</div></div>
<div class="sc"><div class="l">Evitar</div><div class="v" style="color:#f85149">{bias_counts.get('AVOID', 0)}</div></div>
<div class="sc"><div class="l">Indisponível</div><div class="v" style="color:#8b949e">{bias_counts.get('INDISPONIVEL', 0)}</div></div>
</div>
<div class="sg">
<div class="sc"><div class="l">Força alta</div><div class="v" style="color:#4ade80">{conv_counts.get('STRONG', 0)}</div></div>
<div class="sc"><div class="l">Força média</div><div class="v" style="color:#38bdf8">{conv_counts.get('MODERATE', 0)}</div></div>
<div class="sc"><div class="l">Força baixa</div><div class="v" style="color:#6b7280">{conv_counts.get('WEAK', 0)}</div></div>
</div>

<div class="sec"><h2>Maiores pontuações heurísticas (Score ≥ 50)</h2><div class="og">{opp_html}</div></div>

<div class="sec"><h2>Ranking completo (até 120)</h2>
<div class="controls">
<label for="search" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Buscar</label>
<input id="search" type="search" placeholder="Buscar strike, vencimento, leitura ou qualidade" aria-label="Buscar contrato">
<label for="side" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Tipo</label>
<select id="side" aria-label="Filtrar por tipo"><option value="">Calls e puts</option><option value="call">Call</option><option value="put">Put</option></select>
<label for="sort" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">Ordenar</label>
<select id="sort" aria-label="Ordenar tabela"><option value="score">Score heurístico</option><option value="liquidity">Liquidez (volume financeiro R$)</option><option value="d_oi">Variação de OI</option><option value="quality">Qualidade da cotação</option></select>
<button id="download" type="button">Baixar CSV filtrado</button>
</div>
<div class="summary" id="count" aria-live="polite"></div>
<div class="table-wrap" role="region" aria-label="Tabela de pontuações" tabindex="0"><table><thead><tr>
<th scope="col">#</th><th scope="col">Strike</th><th scope="col">Tipo</th><th scope="col">Venc.</th><th scope="col">Driver</th>
<th scope="col">Score heurístico</th><th scope="col">Leitura</th><th scope="col">Força</th>
<th scope="col">Atividade OI</th><th scope="col">Fluxo</th><th scope="col">Convexidade</th>
<th scope="col">ΔOI (contratos)</th><th scope="col">Vol. fin. D (R$)</th><th scope="col">ΔIV (pp)</th>
<th scope="col">Spread (%)</th><th scope="col">Qualidade da cotação</th><th scope="col">Faltantes</th>
</tr></thead><tbody id="tbody">{tbl}</tbody></table></div></div>

<div class="meth"><h3>Metodologia (heurística)</h3><ul>
<li><strong>Score (0–100):</strong> Atividade/OI (0–50) + Fluxo (0–30) + Convexidade (0–20). É uma pontuação heurística, não uma recomendação nem inferência sobre participantes.</li>
<li><strong>Atividade/OI:</strong> tamanho do OI (15) + variação absoluta do OI (20) + clareza da variação (10) + proximidade do spot (5). Sem quantidade negociada, a clareza não usa volume financeiro como se fosse quantidade.</li>
<li><strong>Fluxo:</strong> volume financeiro relativo (15) + giro quantidade/OI (10, somente quando a quantidade negociada existe) + variação do volume financeiro (5). Volume financeiro em R$ fica separado do OI em contratos.</li>
<li><strong>Convexidade:</strong> variação de IV (10) + gamma (5, se disponível) + qualidade do spread bid/ask (5). Grega ausente fica nula e é listada em “Faltantes”; não é preenchida como zero.</li>
<li><strong>Leitura:</strong> rótulos heurísticos (IV caindo, IV subindo, ΔOI + Gamma, Neutro, Evitar, Indisponível). Não representam ordem, estratégia executável ou direção validada.</li>
<li><strong>Força:</strong> Alta (Atividade &gt; 25 e Fluxo &gt; 15), Média (um dos dois), Baixa (nenhum).</li>
<li><strong>Qualidade da cotação:</strong> spread relativo ao mid; livros unilaterais, ausentes ou invertidos não geram spread nem pontos. Idade e origem ficam explícitas quando disponíveis.</li>
</ul></div>
<script>{js}</script>
</body></html>'''

    out_path = os.path.join(OUTPUT_DIR, filename)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f"  ✅ HTML gerado: ./{filename}")

# ═══════════════════════════════════════
# MAIN
# ═══════════════════════════════════════
if __name__ == '__main__':
    print("=" * 65)
    print("  BOVA11 Trade Score Heurístico — Auto-Detect")
    print("=" * 65)

    TAG_D, TAG_D1 = discover_dates()
    DATA_D  = format_date_label(TAG_D)
    DATA_D1 = format_date_label(TAG_D1) if TAG_D1 else "N/A"

    print(f"\n  📅 Datas detectadas:")
    print(f"     D-1 : {TAG_D1 or 'não encontrado'} ({DATA_D1})")
    print(f"     D   : {TAG_D} ({DATA_D})")

    if not TAG_D1:
        print("\n  ⚠️  Apenas uma data encontrada. Não é possível calcular deltas.")
        sys.exit(1)

    print()
    SPOT_D1 = ask_spot(f"D-1 ({DATA_D1})")
    SPOT_D  = ask_spot(f"D   ({DATA_D})")

    exps_d1 = discover_expirations(TAG_D1)
    exps_d  = discover_expirations(TAG_D)

    all_results = {}
    session_d = tag_to_iso_nearest(TAG_D)

    for name, fp_d in sorted(exps_d.items()):
        fp_d1 = exps_d1.get(name)
        if not fp_d1:
            print(f"  ⚠️  Vencimento '{name}' sem fechamento D-1; variações indisponíveis.")

        rows_d1 = parse_csv(fp_d1, session_d) if fp_d1 else []
        rows_d  = parse_csv(fp_d, session_d)

        vol_fp_d1 = find_volume_file(fp_d1) if fp_d1 else find_volume_for_expiry(name, TAG_D1)
        vol_fp_d  = find_volume_file(fp_d)
        vol_d1 = parse_vol(vol_fp_d1) if vol_fp_d1 else VolumeMap(by_ticker={})
        vol_d  = parse_vol(vol_fp_d)  if vol_fp_d  else VolumeMap(by_ticker={})

        if fp_d1 and not rows_d1:
            print(f"  ⚠️  Vencimento '{name}': fechamento D-1 sem gregas (schema de volume); Trade Score indisponível.")
        results = calc_trade_scores(rows_d1, rows_d, vol_d1, vol_d, SPOT_D1, SPOT_D, name, TAG_D1, TAG_D)
        all_results[name] = results

        biases = {r['bias'] for r in results}
        print(f"  ✓ {name:24s} | {len(results)} entries | Leituras: {', '.join(sorted(biases))}")

    if not all_results:
        print("\n  ❌ Nenhum vencimento processado.")
        sys.exit(1)

    fname = f"bova11_trade_score_{TAG_D1}_vs_{TAG_D}.html"
    gen_html(all_results, fname, DATA_D1, DATA_D, SPOT_D1, SPOT_D)
    print("\n  CONCLUÍDO ✅")
