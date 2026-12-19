#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BOVA11 GEX / DEX / VEX / TEX / CEX — Perfis por Spot
=====================================================
Calcula e visualiza perfis agregados por spot simulado para
Gamma, Delta, Vanna, Theta e Charm a partir dos dados de OI
e IV dos CSVs B3, agora com modelo de Merton (r, q) por vencimento
via forward implícito de put-call parity, mantendo a página clássica
de GEX separada.

GEX = OI × Gamma × Spot² / 100 (R$ por movimento de 1% do spot)
DEX = perfil BS por spot (retail e FM; cotas; delta financeiro = cotas × spot)
VEX = OI × Vanna (cotas por 1,00 de volatilidade; NÃO é Vega)
Vega = OI × Vega BS (R$ por 1,00 de volatilidade; separado de Vanna)
TEX = OI × Theta diário (R$/dia, perspectiva do vendedor)
CEX = OI × Charm de calendário / 365 (cotas por dia)

Uso:
  python3 bova11_tex_dex_vex.py
  (solicita spot D e spot D-1 via stdin)
"""

import os, re, glob, sys, json, math
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from bova11_shared import (
    bs_charm_delta,
    bs_delta,
    bs_gamma,
    bs_theta_per_day,
    bs_vanna,
    discover_date_tags,
    parse_b3_close_csv,
    expiry_label_to_iso_nearest,
    tag_to_iso_nearest,
)
from bova11_expiry_family import matches_expiry_label, finite_number, deduplicate_option_rows, deduplicate_option_records, expiration_inventory
from bova11_shared import calc_gex_components, find_profile_roots

_BASEDIR   = os.path.dirname(os.path.abspath(__file__))
DATA_DIR   = os.path.join(_BASEDIR, '..', 'data')
OUTPUT_DIR = os.path.join(_BASEDIR, '..', 'output')

# Nota de revisão futura:
# - taxa default do modelo fica parametrizável por env var para facilitar replay
# - o módulo foi validado com:
#     python3 -m unittest tests/test_bova11_tex_dex_vex.py
#     printf '182\n181\n' | python3 scripts/bova11_tex_dex_vex.py
DEFAULT_RATE = float(os.environ.get("BOVA11_RISK_FREE_RATE", "0.1375"))

# Nota de revisão futura:
# - forward implícito usa filtro mínimo de 10k no OI total do strike
# - objetivo: evitar contaminar F com linhas ilíquidas / bid-ask ruim
FORWARD_MIN_TOTAL_OI = 10_000.0

# ═══════════════════════════════════════
# AUTO-DISCOVERY DE DATAS
# ═══════════════════════════════════════

def parse_vencimento_for_sort(venc_str, reference_date=None):
    """Extrai chave cronológica de um vencimento.

    Com ``reference_date`` resolve o ano pelo mesmo critério de
    ``expiry_label_to_iso_nearest`` (ex.: sessão em dez/2026 -> jan/2027);
    sem referência mantém a chave legada (mês, dia) para compatibilidade.
    """
    if reference_date is not None:
        iso = expiry_label_to_iso_nearest(venc_str, reference_date)
        if iso:
            try:
                return tuple(int(part) for part in iso.split('-'))
            except ValueError:
                pass
    m = re.match(r'(\d{1,2})\s+([a-z]{3})', venc_str.lower())
    if m:
        meses = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
                'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}
        day = int(m.group(1))
        month = meses.get(m.group(2), 1)
        return (month, day)
    return (99, 99)


def expiry_sort_key(label, reference_date=None):
    """Chave de ordenação estável: vencimentos resolvidos por data ISO primeiro."""
    if reference_date is not None:
        iso = expiry_label_to_iso_nearest(label, reference_date)
        if iso:
            return (0, iso, str(label))
    return (1, parse_vencimento_for_sort(label), str(label))


def session_date_for_tag(tag, data_dir=None):
    """Data de referência de uma tag de sessão, inferida pela mtime dos CSVs."""
    directory = data_dir if data_dir is not None else DATA_DIR
    mtimes = []
    for pattern in (
        os.path.join(directory, f"venc_*_fechamento__{tag}_.csv"),
        os.path.join(directory, f"venc * fechamento ({tag}).csv"),
    ):
        for fp in glob.glob(pattern):
            try:
                mtimes.append(datetime.fromtimestamp(os.path.getmtime(fp)))
            except OSError:
                continue
    return max(mtimes).date() if mtimes else datetime.now().date()


def tag_session_iso(tag, data_dir=None, reference_date=None):
    reference = reference_date if reference_date is not None else session_date_for_tag(tag, data_dir)
    return tag_to_iso_nearest(tag, reference)

def extract_tag_from_filename(filename):
    """Extrai a tag de data do nome do arquivo (ex: '26fev')."""
    m = re.search(r'fechamento__([a-zA-Z0-9]+)_\.csv$', filename)
    if m:
        return m.group(1)
    m = re.search(r'fechamento \(([a-zA-Z0-9]+)\)\.csv$', filename)
    if m:
        return m.group(1)
    return None

def format_date_label(tag, reference_date=None, include_year=True):
    """Formata tag como '26fev' para '26/Fev/2026' (ano resolvido por referência)."""
    meses = {
        1: 'Jan', 2: 'Fev', 3: 'Mar', 4: 'Abr', 5: 'Mai', 6: 'Jun',
        7: 'Jul', 8: 'Ago', 9: 'Set', 10: 'Out', 11: 'Nov', 12: 'Dez',
    }
    iso = tag_to_iso_nearest(tag, reference_date)
    if iso:
        try:
            dt = datetime.strptime(iso, "%Y-%m-%d")
            base = f"{dt.day}/{meses[dt.month]}"
            return f"{base}/{dt.year}" if include_year else base
        except ValueError:
            pass
    m = re.match(r'(\d{1,2})([a-z]{3})$', str(tag).lower())
    if m:
        dia = m.group(1)
        mes = {'jan': 'Jan', 'fev': 'Fev', 'mar': 'Mar', 'abr': 'Abr',
               'mai': 'Mai', 'jun': 'Jun', 'jul': 'Jul', 'ago': 'Ago',
               'set': 'Set', 'out': 'Out', 'nov': 'Nov', 'dez': 'Dez'}.get(m.group(2), m.group(2).capitalize())
        return f"{dia}/{mes}"
    return str(tag)

def discover_dates():
    dates = discover_date_tags(DATA_DIR)
    if not dates[0]:
        print("  ❌ Nenhum arquivo de fechamento encontrado.")
        sys.exit(1)
    return dates

def ask_spot(label):
    """Solicita o spot price ao usuário."""
    while True:
        raw = input(f"  Spot {label}: ").strip().replace(',', '.')
        try:
            val = float(raw)
            if val > 0:
                return val
            print("  ❌ Deve ser positivo.")
        except ValueError:
            print("  ❌ Valor inválido. Ex: 188.50")

def discover_expirations(tag, reference_date=None):
    """Retorna dict {nome_vencimento: filepath} para uma tag de data, em ordem cronológica."""
    if reference_date is None:
        reference_date = tag_session_iso(tag)
    found = {}
    for fp in sorted(glob.glob(os.path.join(DATA_DIR, f"venc_*_fechamento__{tag}_.csv"))):
        m = re.match(r'venc_(.+?)_fechamento__', os.path.basename(fp))
        if m and m.group(1).replace('_', ' ') not in found:
            found[m.group(1).replace('_', ' ')] = fp
    for fp in sorted(glob.glob(os.path.join(DATA_DIR, f"venc * fechamento ({tag}).csv"))):
        m = re.match(r'venc (.+) fechamento \(', os.path.basename(fp))
        if m and m.group(1) not in found:
            found[m.group(1)] = fp
    ordered = sorted(found.items(), key=lambda item: expiry_sort_key(item[0], reference_date))
    return dict(ordered)

# ═══════════════════════════════════════
# PARSERS
# ═══════════════════════════════════════

def parse_num(s):
    """Parser robusto para números em locale BR (k, M, %, vírgula, ponto)."""
    s = str(s).strip().replace('\r', '')
    if s in ('-', '--', ''):
        return None
    mult = 1
    if s.upper().endswith('M'):
        mult = 1e6
        s = s[:-1]
    elif s.upper().endswith('K'):
        mult = 1e3
        s = s[:-1]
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
        return finite_number(float(s) * mult)
    except:
        return None

def parse_csv(fp, *, ref_date=None):
    """Lê CSV B3 23-colunas (fechamento com Greeks)."""
    filename = os.path.basename(fp)
    match = re.match(r'venc_(.+?)_fechamento__', filename) or re.match(r'venc (.+?) fechamento', filename)
    label = match.group(1).replace('_', ' ') if match else ""
    results = []
    for parsed in parse_b3_close_csv(fp, ref_date=ref_date):
        if not matches_expiry_label(parsed['call_ticker'], parsed['put_ticker'], label):
            continue
        strike = parsed['strike']
        if strike is None:
            continue
        results.append({
            'strike': strike,
            'c_ticker': parsed['call_ticker'], 'p_ticker': parsed['put_ticker'],
            **{f'c_{key}': parsed[f'call_{key}'] for key in ('oi','delta','gamma','theta','vega','iv','bid','ask')},
            **{f'p_{key}': parsed[f'put_{key}'] for key in ('oi','delta','gamma','theta','vega','iv','bid','ask')},
        })
    return deduplicate_option_records(results, ticker_keys=("c_ticker", "p_ticker"))

# ═══════════════════════════════════════
# TEX / DEX / VEX CALCULATION
# ═══════════════════════════════════════

def _resolve_session_and_expiry_t(venc_name, tag_d, reference_date=None, time_offset_days=0):
    """Tempo restante em dias corridos/365; contratos expirados têm T=0.

    ``time_offset_days`` avança (positivo) ou recua (negativo) a sessão de
    referência em dias corridos, permitindo cenários de passagem de tempo sem
    alterar os CSVs.
    """
    session_iso = tag_to_iso_nearest(tag_d, reference_date)
    expiry_iso = expiry_label_to_iso_nearest(venc_name, session_iso)
    if not session_iso or not expiry_iso:
        return None
    try:
        session_date = datetime.strptime(session_iso, "%Y-%m-%d").date()
        expiry_date = datetime.strptime(expiry_iso, "%Y-%m-%d").date()
        days = (expiry_date - session_date).days - float(time_offset_days or 0.0)
        return max(days / 365.0, 0.0)
    except Exception:
        return None


PROFILE_VALUE_KEYS = [
    'gex_call', 'gex_put', 'gex_net', 'gex_gross',
    'dex_retail_call', 'dex_retail_put', 'dex_retail_net',
    'dex_fm_call', 'dex_fm_put', 'dex_fm_net',
    'vex_call', 'vex_put', 'vex_net',
    'vega_call', 'vega_put', 'vega_net',
    'tex_call', 'tex_put', 'tex_net',
    'cex_call', 'cex_put', 'cex_net',
]

# Metadados explícitos de unidade, origem e cobertura. Não alteram as
# fórmulas existentes; documentam a leitura para painel e API.
EXPOSURE_SPECS = {
    'gex': {
        'greek': 'Gamma',
        'label': 'GEX — Gamma Exposure',
        'unit': 'R$ por movimento de 1% do spot (hipótese call+/put−)',
        'formula': 'OI × gamma × spot² × 0,01',
        'origin': 'Modelado (Merton/Black-Scholes) a partir de IV e OI observados; não representa posição observada de dealers',
    },
    'dex_retail': {
        'greek': 'Delta (comprador)',
        'label': 'DEX comprador',
        'unit': 'cotas do ativo (delta × OI); delta financeiro = cotas × spot em R$',
        'formula': 'OI × delta',
        'origin': 'Modelado (Merton/Black-Scholes) a partir de IV e OI observados',
    },
    'dex_fm': {
        'greek': 'Delta (formador)',
        'label': 'DEX formador de mercado',
        'unit': 'cotas do ativo (delta × OI, sinal invertido); delta financeiro = cotas × spot em R$',
        'formula': '−OI × delta',
        'origin': 'Hipótese de hedge contrário ao comprador; não representa posição observada de dealers',
    },
    'vex': {
        'greek': 'Vanna',
        'label': 'VEX — Vanna Exposure',
        'unit': 'cotas por 1,00 de volatilidade implícita (100 p.p.); para 1 p.p. multiplicar por 0,01',
        'formula': 'OI × vanna (∂Δ/∂σ)',
        'origin': 'Modelado (Merton/Black-Scholes) a partir de IV e OI observados',
        'warning': 'VEX aqui é Vanna × OI, não Vega × OI',
    },
    'vega': {
        'greek': 'Vega',
        'label': 'Exposição de Vega',
        'unit': 'R$ por 1,00 de volatilidade implícita (100 p.p.); para 1 p.p. multiplicar por 0,01',
        'formula': 'OI × vega (spot·φ(d1)·√T)',
        'origin': 'Modelado (Merton/Black-Scholes) a partir de IV e OI observados',
        'warning': 'Escala do vega do fornecedor (por 1,00 ou 1 p.p.) precisa ser confirmada; não confundir com Vanna',
    },
    'tex': {
        'greek': 'Theta',
        'label': 'TEX — Theta Exposure',
        'unit': 'R$ por dia corrido (theta diário × OI, perspectiva do vendedor); confirmar base diária do arquivo B3',
        'formula': '−OI × theta_diário',
        'origin': 'Modelado (Merton/Black-Scholes) a partir de IV e OI observados',
    },
    'cex': {
        'greek': 'Charm',
        'label': 'CEX — Charm Exposure',
        'unit': 'cotas por dia (charm de calendário / 365 × OI)',
        'formula': 'OI × (charm_tau / 365)',
        'origin': 'Modelado (Merton/Black-Scholes) a partir de IV e OI observados',
    },
}


def exposure_metadata():
    """Retorna cópia dos metadados de unidade, origem e cobertura."""
    return {
        'units': {key: dict(value) for key, value in EXPOSURE_SPECS.items()},
        'coverage_policy': (
            'OI e IV observados vêm dos CSVs B3; gregas são modeladas em Merton/Black-Scholes. '
            'IV ausente nunca vira zero: reduz a cobertura e torna o agregado indisponível. '
            'Perfil com IV interpolada é separado e só interpola entre strikes do mesmo lado '
            'e vencimento distantes até R$ 5; o perfil estático de GEX por strike usa o gamma do CSV e não preenche o modelado.'
        ),
    }


def _sigma_from_iv(iv):
    if iv is None:
        return None
    try:
        iv_val = float(iv)
    except Exception:
        return None
    return (iv_val / 100.0) if math.isfinite(iv_val) and iv_val > 0 else None


def _mid_from_bid_ask(bid, ask):
    if bid is None or ask is None:
        return None
    try:
        bid_val = float(bid)
        ask_val = float(ask)
    except Exception:
        return None
    if not math.isfinite(bid_val + ask_val) or bid_val <= 0 or ask_val < bid_val:
        return None
    return (bid_val + ask_val) / 2.0


def derive_forward_from_rows(rows, t_years, rate=DEFAULT_RATE, min_total_oi=FORWARD_MIN_TOTAL_OI):
    """Deriva forward implícito via put-call parity, ponderado por OI."""
    if t_years is None or t_years <= 0:
        return None

    forwards = []
    weights = []
    carry = math.exp(float(rate) * float(t_years))

    for row in rows:
        strike = row.get('strike')
        call_mid = _mid_from_bid_ask(row.get('c_bid'), row.get('c_ask'))
        put_mid = _mid_from_bid_ask(row.get('p_bid'), row.get('p_ask'))
        total_oi = float(row.get('c_oi') or 0.0) + float(row.get('p_oi') or 0.0)

        # Revisitar se precisarmos abrir mais o universo:
        # hoje só usamos strikes com liquidez mínima razoável.
        if strike is None or call_mid is None or put_mid is None or total_oi < float(min_total_oi):
            continue

        try:
            forward = float(strike) + ((call_mid - put_mid) * carry)
        except Exception:
            continue

        if not math.isfinite(forward) or forward <= 0:
            continue

        forwards.append(forward)
        weights.append(total_oi)

    if not forwards or not weights or sum(weights) <= 0:
        return None

    return sum(fwd * wt for fwd, wt in zip(forwards, weights)) / sum(weights)


def resolve_pricing_context(rows, venc_name, tag_d, spot_ref, rate=DEFAULT_RATE, session_iso=None, time_offset_days=0):
    """Resolve T, forward implícito e q contínuo por vencimento."""
    t_years = _resolve_session_and_expiry_t(venc_name, tag_d, session_iso, time_offset_days=time_offset_days)
    try:
        spot_base = float(spot_ref)
    except Exception:
        spot_base = 0.0

    forward = derive_forward_from_rows(rows, t_years, rate=rate)
    q = 0.0
    if (
        spot_base > 0
        and forward is not None
        and forward > 0
        and t_years is not None and t_years > 0
    ):
        try:
            q = float(rate) - (math.log(float(forward) / spot_base) / float(t_years))
        except Exception:
            q = 0.0

    # Revisitar se o curto prazo ficar muito ruidoso:
    # - se bid/ask não ajudar, forward cai no fallback
    # - q=0 preserva estabilidade operacional quando PCP falha
    # - vencimentos muito curtos podem produzir q anualizado estranho por ruído
    #   de microestrutura, então este continua sendo o ponto mais sensível
    #   do modelo.

    return {
        't_years': t_years,
        'forward': forward,
        'q': q,
        'rate': float(rate),
        'spot_ref': spot_base,
    }


def build_spot_grid(rows, spot_ref):
    """Monta eixo de spot simulado com passo de 0.5 usando strikes atuais."""
    strikes = [float(r['strike']) for r in rows if r.get('strike') is not None]
    spot_ref = float(spot_ref)
    if strikes:
        lower = min(min(strikes), spot_ref)
        upper = max(max(strikes), spot_ref)
    else:
        lower = spot_ref * 0.85
        upper = spot_ref * 1.15

    padding = max((upper - lower) * 0.10, 5.0)
    start = max(1.0, math.floor((lower - padding) * 2.0) / 2.0)
    end = math.ceil((upper + padding) * 2.0) / 2.0
    steps = max(int(round((end - start) / 0.5)), 1)
    return sorted(set([round(start + (i * 0.5), 1) for i in range(steps + 1)] + [spot_ref]))


def _empty_spot_row(spot):
    row = {'spot': float(spot)}
    for key in PROFILE_VALUE_KEYS:
        row[key] = 0.0
    return row


def _bs_vega(spot, strike, sigma, t, r=0.0, q=0.0):
    """Vega de Black-Scholes/Merton em R$ por 1,00 de volatilidade decimal."""
    if spot <= 0 or strike <= 0 or sigma <= 0 or t <= 0:
        return None
    root_t = math.sqrt(t)
    try:
        d1 = (math.log(spot / strike) + ((r - q) + 0.5 * sigma * sigma) * t) / (sigma * root_t)
        pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
        return spot * math.exp(-q * t) * pdf * root_t
    except Exception:
        return None


def build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE, gamma_only=False, session_iso=None, time_offset_days=0):
    """Calcula GEX/DEX/VEX (Vanna)/Vega/TEX/CEX por spot simulado para um vencimento."""
    rows = deduplicate_option_records(rows, ticker_keys=("c_ticker", "p_ticker"))
    spot_ref = float(spot_ref) if spot_ref is not None else float(spot_range[0] if spot_range else 0.0)
    pricing_ctx = resolve_pricing_context(rows, venc_name, tag_d, spot_ref, rate=rate, session_iso=session_iso, time_offset_days=time_offset_days)
    t_years = pricing_ctx['t_years']
    q = pricing_ctx['q']
    oi_known = all(finite_number(r.get(f'{side}_oi')) is not None and r[f'{side}_oi'] >= 0 for r in rows for side in ('c', 'p'))
    oi_total = sum(float(r[f'{side}_oi']) for r in rows for side in ('c', 'p')) if oi_known else None
    oi_with_iv = sum(float(r.get(f'{side}_oi') or 0) for r in rows for side in ('c', 'p') if finite_number(r.get(f'{side}_oi')) is not None and r[f'{side}_oi'] >= 0 and _sigma_from_iv(r.get(f'{side}_iv')))
    covered_sides = {side for side in ('call', 'put') if any(
        (r.get(side[0] + '_oi') or 0) > 0 and _sigma_from_iv(r.get(side[0] + '_iv')) for r in rows)}
    if not t_years or t_years <= 0:
        oi_with_iv = 0.0
    profile = []

    for spot_sim in spot_range:
        spot_sim = float(spot_sim)
        row = _empty_spot_row(spot_sim)
        row.update(oi_total=oi_total, oi_with_iv=oi_with_iv, iv_coverage=oi_with_iv / oi_total if oi_total else float(oi_known and bool(rows) and bool(t_years)))
        if not t_years or t_years <= 0 or not rows:
            for key in PROFILE_VALUE_KEYS:
                row[key] = None
            profile.append(row)
            continue

        for r in rows:
            strike = float(r['strike'])
            c_oi = float(r.get('c_oi') or 0.0)
            p_oi = float(r.get('p_oi') or 0.0)
            c_sigma = _sigma_from_iv(r.get('c_iv'))
            p_sigma = _sigma_from_iv(r.get('p_iv'))

            if c_sigma:
                c_gamma = bs_gamma(spot=spot_sim, strike=strike, sigma=c_sigma, t=t_years, r=rate, q=q) or 0.0
                row['gex_call'] += calc_gex_components(c_gamma, 0, c_oi, 0, spot_sim)[0]
                if not gamma_only:
                    c_delta = bs_delta(spot=spot_sim, strike=strike, sigma=c_sigma, t=t_years, option_type='call', r=rate, q=q) or 0.0
                    c_vanna = bs_vanna(spot=spot_sim, strike=strike, sigma=c_sigma, t=t_years, r=rate, q=q) or 0.0
                    c_vega = _bs_vega(spot=spot_sim, strike=strike, sigma=c_sigma, t=t_years, r=rate, q=q) or 0.0
                    c_theta = bs_theta_per_day(spot=spot_sim, strike=strike, sigma=c_sigma, t=t_years, option_type='call', r=rate, q=q) or 0.0
                    c_charm = bs_charm_delta(spot=spot_sim, strike=strike, sigma=c_sigma, t=t_years, r=rate, q=q, option_type='call') or 0.0

                    row['dex_retail_call'] += c_delta * c_oi
                    row['dex_fm_call'] += -c_delta * c_oi
                    row['vex_call'] += c_vanna * c_oi
                    row['vega_call'] += c_vega * c_oi
                    row['tex_call'] += (-c_theta) * c_oi
                    row['cex_call'] += (c_charm / 365.0) * c_oi

            if p_sigma:
                p_gamma = bs_gamma(spot=spot_sim, strike=strike, sigma=p_sigma, t=t_years, r=rate, q=q) or 0.0
                row['gex_put'] += calc_gex_components(0, p_gamma, 0, p_oi, spot_sim)[1]
                if not gamma_only:
                    p_delta = bs_delta(spot=spot_sim, strike=strike, sigma=p_sigma, t=t_years, option_type='put', r=rate, q=q) or 0.0
                    p_vanna = bs_vanna(spot=spot_sim, strike=strike, sigma=p_sigma, t=t_years, r=rate, q=q) or 0.0
                    p_vega = _bs_vega(spot=spot_sim, strike=strike, sigma=p_sigma, t=t_years, r=rate, q=q) or 0.0
                    p_theta = bs_theta_per_day(spot=spot_sim, strike=strike, sigma=p_sigma, t=t_years, option_type='put', r=rate, q=q) or 0.0
                    p_charm = bs_charm_delta(spot=spot_sim, strike=strike, sigma=p_sigma, t=t_years, r=rate, q=q, option_type='put') or 0.0

                    row['dex_retail_put'] += p_delta * p_oi
                    row['dex_fm_put'] += -p_delta * p_oi
                    row['vex_put'] += p_vanna * p_oi
                    row['vega_put'] += p_vega * p_oi
                    row['tex_put'] += (-p_theta) * p_oi
                    row['cex_put'] += (p_charm / 365.0) * p_oi

        for prefix in ('gex', 'dex_retail', 'dex_fm', 'vex', 'vega', 'tex', 'cex'):
            for side in ('call', 'put'):
                row[f'partial_{prefix}_{side}'] = row[f'{prefix}_{side}'] if side in covered_sides else None
            row[f'partial_{prefix}_net'] = row[f'{prefix}_call'] + row[f'{prefix}_put']
        for short, side in (('c', 'call'), ('p', 'put')):
            if any(finite_number(r.get(f'{short}_oi')) is None or r[f'{short}_oi'] < 0 or (r[f'{short}_oi'] > 0 and not _sigma_from_iv(r.get(f'{short}_iv'))) for r in rows):
                for prefix in ('gex', 'dex_retail', 'dex_fm', 'vex', 'vega', 'tex', 'cex'):
                    row[f'{prefix}_{side}'] = None

        for prefix in ('gex', 'dex_retail', 'dex_fm', 'vex', 'vega', 'tex', 'cex'):
            call, put = row[f'{prefix}_call'], row[f'{prefix}_put']
            row[f'{prefix}_net'] = call + put if call is not None and put is not None else None
        call_gex, put_gex = row.get('gex_call'), row.get('gex_put')
        row['gex_gross'] = (abs(call_gex) + abs(put_gex)
                            if call_gex is not None and put_gex is not None else None)
        profile.append(row)

    return profile


def gamma_profile_summary(rows, venc_name, tag_d, spot_ref, rate=DEFAULT_RATE, spot_range=None, session_iso=None, time_offset_days=0):
    profile = build_unified_spot_profile(rows, venc_name, tag_d,
        spot_range if spot_range is not None else build_spot_grid(rows, spot_ref), spot_ref=spot_ref, rate=rate, gamma_only=True, session_iso=session_iso, time_offset_days=time_offset_days)
    current = min(profile, key=lambda r: abs(r['spot'] - spot_ref)) if profile else {}
    coverage = current.get('iv_coverage', 0.0)
    roots = find_profile_roots(profile) if coverage >= 1.0 else []
    value = current.get('gex_net')
    regime = 'Indisponível'
    if _resolve_session_and_expiry_t(venc_name, tag_d, session_iso, time_offset_days=time_offset_days) == 0:
        regime = 'Expirado'
    elif coverage >= 1.0 and value is not None:
        regime = 'Long Gamma' if value > 0 else 'Short Gamma' if value < 0 else 'Neutro'
    return {'profile': profile, 'flip': min(roots, key=lambda x: abs(x-spot_ref)) if roots else None,
        'flips': roots, 'regime': regime, 'iv_coverage': coverage,
        'oi_total': current.get('oi_total', 0), 'oi_with_iv': current.get('oi_with_iv', 0)}


def _metric_profile(profile, prefix):
    return [
        {
            'spot': row['spot'],
            f'{prefix}_call': row[f'{prefix}_call'],
            f'{prefix}_put': row[f'{prefix}_put'],
            f'{prefix}_net': row[f'{prefix}_net'],
        }
        for row in profile
    ]


def build_gex_profile(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE):
    return _metric_profile(build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=spot_ref, rate=rate), 'gex')


def build_dex_profiles(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE):
    profile = build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=spot_ref, rate=rate)
    retail = [
        {'spot': row['spot'], 'dex_call': row['dex_retail_call'], 'dex_put': row['dex_retail_put'], 'dex_net': row['dex_retail_net']}
        for row in profile
    ]
    fm = [
        {'spot': row['spot'], 'dex_call': row['dex_fm_call'], 'dex_put': row['dex_fm_put'], 'dex_net': row['dex_fm_net']}
        for row in profile
    ]
    return retail, fm


def build_vex_profile(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE):
    return _metric_profile(build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=spot_ref, rate=rate), 'vex')


def build_tex_profile(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE):
    return _metric_profile(build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=spot_ref, rate=rate), 'tex')


def build_cex_profile(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE):
    return _metric_profile(build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=spot_ref, rate=rate), 'cex')


def build_vega_profile(rows, venc_name, tag_d, spot_range, spot_ref=None, rate=DEFAULT_RATE):
    return _metric_profile(build_unified_spot_profile(rows, venc_name, tag_d, spot_range, spot_ref=spot_ref, rate=rate), 'vega')


def reconstruct_chart_rows(data_dir, day, spot, previous_day, previous_spot, chains):
    """Recupera somente IV para exibição de vencimentos sem curva observada."""
    from bova11_ingest import discover_session_files, ingest_session
    from bova11_iv_surface import build_iv_surface

    def load(date):
        return ingest_session(date, discover_session_files(date, data_dir), data_dir)

    prior = None
    if previous_day and previous_day < day and previous_spot:
        prior = build_iv_surface(load(previous_day), session_date=previous_day,
                                 spot=previous_spot, rate=DEFAULT_RATE, allow_approximate=True)
    surface = build_iv_surface(load(day), session_date=day, spot=spot, rate=DEFAULT_RATE,
                               previous_records=prior, previous_session_date=previous_day,
                               previous_spot=previous_spot, allow_approximate=True)
    lookup = {(r["expiry"], r["strike"], r["side"][0], r["ticker"]): r["iv_percent"]
              for r in surface["records"] if r["iv_percent"] is not None}
    result = {}
    for label, rows in chains.items():
        if any(r.get(side + "_oi") and _sigma_from_iv(r.get(side + "_iv"))
               for r in rows for side in ("c", "p")):
            continue
        copies = [r.copy() for r in rows]
        for row in copies:
            for side in ("c", "p"):
                key = (label, row["strike"], side, row.get(side + "_ticker"))
                if key in lookup:
                    row[side + "_iv"] = lookup[key]
        if any(r.get(side + "_oi") and _sigma_from_iv(r.get(side + "_iv"))
               for r in copies for side in ("c", "p")):
            result[label] = copies
    return result


def aggregate_spot_profiles(per_exp_profiles):
    """Agrega perfis por spot entre múltiplos vencimentos."""
    agg = {}
    for profile in per_exp_profiles:
        for row in profile:
            spot = float(row['spot'])
            if spot not in agg:
                agg[spot] = _empty_spot_row(spot)
                agg[spot].update(oi_total=0.0, oi_with_iv=0.0, collection_complete=True)
            agg[spot]['collection_complete'] &= row.get('oi_total') is not None and bool(row.get('oi_total') or row.get('iv_coverage') == 1)
            for key in row:
                if key.startswith('partial_'):
                    if row[key] is not None:
                        agg[spot][key] = agg[spot].get(key, 0.0) + row[key]
            for key in PROFILE_VALUE_KEYS:
                value = row.get(key)
                agg[spot][key] = agg[spot][key] + float(value) if agg[spot][key] is not None and value is not None else None
            for key in ('oi_total', 'oi_with_iv'):
                value = row.get(key)
                agg[spot][key] = agg[spot][key] + value if agg[spot][key] is not None and value is not None else None
    for row in agg.values():
        row['iv_coverage'] = (row['oi_with_iv'] / row['oi_total'] if row['oi_total'] else 1.0) if row['collection_complete'] else 0.0
    return [agg[s] for s in sorted(agg.keys())]


def interpolate_profile_iv(rows):
    """Estimate missing IV only between observed strikes at most R$5 apart."""
    result = [dict(row) for row in rows]
    for side in ('c', 'p'):
        points = sorted((float(r['strike']), float(r[f'{side}_iv'])) for r in rows
                        if finite_number(r.get('strike')) is not None and _sigma_from_iv(r.get(f'{side}_iv')))
        for row in result:
            row[f'{side}_iv_interpolated'] = False
            strike = finite_number(row.get('strike'))
            if strike is None or _sigma_from_iv(row.get(f'{side}_iv')):
                continue
            lower = [p for p in points if p[0] < strike]
            upper = [p for p in points if p[0] > strike]
            if lower and upper:
                a, b = lower[-1], upper[0]
                if b[0] - a[0] <= 5:
                    row[f'{side}_iv'] = a[1] + (b[1] - a[1]) * (strike - a[0]) / (b[0] - a[0])
                    row[f'{side}_iv_interpolated'] = True
    return result


def evaluate_aggregate_profile(per_exp_rows, tag, spots, *, spot_ref=None, rate=DEFAULT_RATE,
                               session_iso=None, time_offset_days=0):
    """Avalia o perfil agregado em um conjunto arbitrário de spots (refino de raízes)."""
    profiles = [
        build_unified_spot_profile(
            rows, label, tag, spots, spot_ref=spot_ref if spot_ref is not None else spots[0],
            rate=rate, session_iso=session_iso, time_offset_days=time_offset_days,
        )
        for label, rows in per_exp_rows.items()
    ]
    return aggregate_spot_profiles(profiles)


def _stability_for_rows(rows, label, tag, spot, grid, profile, complete, session_iso=None, rate=DEFAULT_RATE):
    from bova11_exposure_scenarios import flip_stability
    if not complete:
        return flip_stability(profile, spot)
    def evaluator(fine_spots):
        return build_unified_spot_profile(
            rows, label, tag, fine_spots, spot_ref=spot, rate=rate,
            gamma_only=True, session_iso=session_iso,
        )
    current = min(profile, key=lambda row: abs(row['spot'] - float(spot))) if profile else {}
    return flip_stability(profile, spot, gross=current.get('gex_gross'),
                          evaluator=evaluator, refine=True)


def estimated_profile_bundle(per_exp_rows, tag, spot, grid, missing_expiries, session_iso=None):
    """Build independent estimated profiles and IV sensitivity at current spot."""
    from bova11_exposure_scenarios import flip_stability
    entries = {}
    for label, original in per_exp_rows.items():
        rows = interpolate_profile_iv(original)
        known = bool(rows) and all(finite_number(r.get(f'{s}_oi')) is not None and r[f'{s}_oi'] >= 0
                                   for r in rows for s in ('c', 'p'))
        total = sum(r[f'{s}_oi'] for r in rows for s in ('c', 'p')) if known else None
        observed = sum(r[f'{s}_oi'] for r in rows for s in ('c', 'p')
                       if known and _sigma_from_iv(r.get(f'{s}_iv')) and not r[f'{s}_iv_interpolated'])
        interpolated = sum(r[f'{s}_oi'] for r in rows for s in ('c', 'p')
                           if known and r[f'{s}_iv_interpolated'])
        valid_time = bool(_resolve_session_and_expiry_t(label, tag, session_iso))
        complete = bool(known and valid_time and (total == 0 or observed + interpolated >= total))
        coverage = {k: (v / total if total else (0.0 if known and total == 0 else None))
                    for k, v in (('observed', observed), ('interpolated', interpolated),
                                 ('missing', total - observed - interpolated if known else 0))}
        profile = build_unified_spot_profile(rows, label, tag, grid, spot_ref=spot, session_iso=session_iso)
        sensitivity = {}
        for name, factor in (('low', .8), ('high', 1.2)):
            varied = [dict(r) for r in rows]
            for r in varied:
                for s in ('c', 'p'):
                    if r[f'{s}_iv_interpolated']:
                        r[f'{s}_iv'] *= factor
            sensitivity[name] = build_unified_spot_profile(varied, label, tag, [spot], spot_ref=spot, session_iso=session_iso)[0]
        stability = _stability_for_rows(rows, label, tag, spot, grid, profile, complete,
                                        session_iso=session_iso)
        roots = stability.get('flips', []) if complete else []
        entries[label] = dict(profile=profile, complete=complete, coverage=coverage,
                              oi_total=total, oi_observed=observed, oi_interpolated=interpolated,
                              sensitivity=sensitivity,
                              flip=min(roots, key=lambda x: (abs(x - spot), x)) if roots else None,
                              roots=roots, stability=stability)
    profiles = [e['profile'] for e in entries.values()]
    if missing_expiries:
        profiles.extend(build_unified_spot_profile([], label, tag, grid, spot_ref=spot, session_iso=session_iso) for label in missing_expiries)
    aggregate = aggregate_spot_profiles(profiles)
    known = bool(entries) and not missing_expiries and all(e['oi_total'] is not None for e in entries.values())
    total = sum(e['oi_total'] for e in entries.values()) if known else None
    obs = sum(e['oi_observed'] for e in entries.values()) if known else 0
    interp = sum(e['oi_interpolated'] for e in entries.values()) if known else 0
    coverage = {k: (v / total if total else (0.0 if known and total == 0 else None))
                for k, v in (('observed', obs), ('interpolated', interp), ('missing', total - obs - interp if known else 0))}
    complete = bool(known and all(e['complete'] for e in entries.values()))
    sensitivity = {}
    for name in ('low', 'high'):
        parts = [[e['sensitivity'][name]] for e in entries.values()]
        parts += [build_unified_spot_profile([], label, tag, [spot], spot_ref=spot, session_iso=session_iso) for label in missing_expiries]
        sensitivity[name] = aggregate_spot_profiles(parts)[0] if parts else {}
    current_agg = min(aggregate, key=lambda row: abs(row['spot'] - float(spot))) if aggregate else {}
    if complete and entries:
        from bova11_exposure_scenarios import refine_profile_roots, flip_stability
        def aggregate_evaluator(fine_spots):
            return evaluate_aggregate_profile(
                {label: interpolate_profile_iv(rows) for label, rows in per_exp_rows.items()},
                tag, fine_spots, spot_ref=spot, session_iso=session_iso,
            )
        agg_stability = flip_stability(
            aggregate, spot, gross=current_agg.get('gex_gross'),
            evaluator=aggregate_evaluator, refine=True,
        )
        roots = agg_stability.get('flips', [])
    else:
        from bova11_exposure_scenarios import flip_stability
        agg_stability = flip_stability(aggregate, spot, gross=current_agg.get('gex_gross'))
        roots = []
    entries['AGG'] = dict(profile=aggregate, complete=complete, coverage=coverage,
                          sensitivity=sensitivity,
                          flip=min(roots, key=lambda x: (abs(x - spot), x)) if roots else None,
                          roots=roots, stability=agg_stability)
    return entries

def calc_iv_context(rows_d, rows_d1):
    """Compara IV média entre D e D-1, retorna direção e delta por strike."""
    def mean_iv(rows):
        vals = []
        for r in rows:
            if r.get('c_iv') is not None:
                vals.append(r['c_iv'])
            if r.get('p_iv') is not None:
                vals.append(r['p_iv'])
        return sum(vals) / len(vals) if vals else None

    avg_d = mean_iv(rows_d)
    avg_d1 = mean_iv(rows_d1) if rows_d1 else None

    direction = None
    if avg_d is not None and avg_d1 is not None:
        diff = avg_d - avg_d1
        if diff > 0.5:
            direction = 'rising'
        elif diff < -0.5:
            direction = 'falling'
        else:
            direction = 'stable'

    d1_map = {r['strike']: r for r in rows_d1} if rows_d1 else {}
    per_strike = {}
    for r in rows_d:
        s = r['strike']
        r1 = d1_map.get(s)
        call_d = r.get('c_iv')
        call_d1 = r1.get('c_iv') if r1 else None
        put_d = r.get('p_iv')
        put_d1 = r1.get('p_iv') if r1 else None

        delta_c = (call_d - call_d1) if (call_d is not None and call_d1 is not None) else None
        delta_p = (put_d - put_d1) if (put_d is not None and put_d1 is not None) else None

        if delta_c is not None or delta_p is not None:
            vals = [v for v in [delta_c, delta_p] if v is not None]
            per_strike[s] = sum(vals) / len(vals)

    return {
        'avg_iv_d': avg_d,
        'avg_iv_d1': avg_d1,
        'iv_direction': direction,
        'per_strike_delta_iv': per_strike,
    }

# ═══════════════════════════════════════
# HTML GENERATION
# ═══════════════════════════════════════

def fmt_num(v):
    """Formata número com k/M/B suffix, cortando zeros."""
    if v is None:
        return 'N/A'
    if v == 0:
        return '0'
    sign = '-' if v < 0 else ''
    abs_v = abs(v)

    if abs_v >= 1e9:
        return f"{sign}{abs_v/1e9:.1f}B"
    if abs_v >= 1e6:
        return f"{sign}{abs_v/1e6:.1f}M"
    if abs_v >= 1e3:
        return f"{sign}{abs_v/1e3:.0f}k"
    return f"{sign}{abs_v:.0f}"

def generate_html(agg, iv_ctx, tag_d1, tag_d, label_d1, label_d, spot_d1, spot_d, per_exp_data, exp_keys, missing_expiries=(), estimated=None, *, output_file=None, hedge=None, chart_estimates=None):
    # Gera o HTML e, com output_file, grava um script de dados por vencimento.
    PALETTE = ["#f85149", "#58a6ff", "#3fb950", "#d29922", "#bc8cff", "#ffa657", "#79c0ff"]

    def serialize_row(r):
        return {
            'spot': float(r.get('spot', 0.0)),
            'iv_coverage': r.get('iv_coverage', 0),
            'oi_total': r.get('oi_total'),
            'oi_with_iv': r.get('oi_with_iv'),
            **{k: v for k, v in r.items() if k.startswith('partial_')},
            **{k: round(float(r[k]), 6) if r.get(k) is not None else None for k in PROFILE_VALUE_KEYS},
        }

    def serialize_profile_data(data_dict):
        return {name: [serialize_row(r) for r in rows] for name, rows in data_dict.items()}

    session_iso = tag_session_iso(tag_d)
    ordered_exp_keys = sorted(
        list(exp_keys),
        key=lambda label: expiry_sort_key(label, session_iso) if session_iso else parse_vencimento_for_sort(label),
    )
    expiry_dates = {
        name: expiry_label_to_iso_nearest(name, session_iso) for name in ordered_exp_keys
    }

    agg_serialized = [serialize_row(r) for r in agg]
    estimated = estimated or {}
    per_exp_serialized = serialize_profile_data(per_exp_data)
    expiry_profiles = {
        name: {'observed': per_exp_serialized.get(name, []), 'estimated': estimated.get(name),
               'reconstructed': (chart_estimates or {}).get(name)}
        for name in ordered_exp_keys
    }
    expiry_files = {}
    if output_file is not None:
        for index, (name, profile) in enumerate(expiry_profiles.items(), start=1):
            payload = json.dumps(profile, separators=(',', ':'), allow_nan=False)
            script = f'document.currentScript.profileData = {payload};\n'
            digest = sha256(script.encode('utf-8')).hexdigest()[:12]
            filename = f'{output_file.stem}.expiry-{index}-{digest}.js'
            output_file.with_name(filename).write_text(script, encoding='utf-8')
            expiry_files[name] = filename
        inline_profiles = {}
    else:
        inline_profiles = expiry_profiles

    agg_profile = {
        'observed': agg_serialized,
        'estimated': estimated.get('AGG'),
    }
    metadata = exposure_metadata()
    metadata['expiry_dates'] = expiry_dates
    metadata['observado_vs_estimado'] = {
        'modeled_observed_iv': 'Perfil modelado principal: usa somente IV observada nos CSVs; IV ausente fica nula e reduz a cobertura.',
        'modeled_estimated_iv': 'Perfil estimado separado: interpola IV ausente apenas entre strikes do mesmo lado e vencimento, distância <= R$ 5; cenário de sensibilidade, não observação.',
        'static_gex': 'A página de Market Gamma mantém o perfil estático por strike com gamma do CSV; não preenche este perfil modelado.',
    }

    missing_text = ', '.join(missing_expiries) if missing_expiries else 'nenhum detectado'
    template = r'''<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>GEX DEX VEX TEX CEX — __TITLE_DATES__</title>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
    <script src="shared.js"></script>
    <style>
        :root {
            --bg:#ffffff; --bg2:#f6f8fa; --bg3:#eaeef2; --text:#1f2328; --text2:#57606a;
            --border:#d0d7de; --grn:#1a7f37; --red:#cf222e; --blu:#0969da; --yel:#9a6700; --pur:#8250df;
        }
        [data-theme="dark"] {
            --bg:#0d1117; --bg2:#161b22; --bg3:#21262d; --text:#c9d1d9; --text2:#8b949e;
            --border:#30363d; --grn:#3fb950; --red:#f85149; --blu:#58a6ff; --yel:#d29922; --pur:#bc8cff;
        }
        * { margin:0; padding:0; box-sizing:border-box; }
        html, body { max-width:100%; overflow-x:hidden; }
        body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); padding:clamp(10px,3vw,30px); line-height:1.5; }
        button, select { font:inherit; }
        button:focus-visible, select:focus-visible, [tabindex]:focus-visible { outline:3px solid var(--blu); outline-offset:2px; }
        #theme-toggle { position:fixed; top:10px; right:10px; z-index:100; background:var(--bg2); border:1px solid var(--border); color:var(--text); border-radius:10px; min-height:44px; min-width:44px; padding:8px 12px; cursor:pointer; font-size:.95rem; }
        header { margin-bottom:20px; border-bottom:1px solid var(--border); padding-bottom:14px; padding-right:64px; }
        h1 { font-size:clamp(1.35rem,5vw,2rem); margin-bottom:6px; line-height:1.2; }
        h2 { font-size:clamp(1.05rem,3.6vw,1.3rem); margin-bottom:6px; }
        h3 { font-size:1rem; margin:12px 0 6px; }
        .header-meta, .muted { font-size:.9rem; color:var(--text2); }
        .meta-block { display:grid; gap:4px; margin-bottom:10px; }
        .exp-tabs, .greek-tabs { display:flex; gap:8px; flex-wrap:wrap; margin:10px 0; padding:10px; background:var(--bg2); border:1px solid var(--border); border-radius:10px; min-width:0; }
        .exp-tab, .greek-tab { min-height:44px; padding:8px 12px; border:1px solid var(--border); background:var(--bg); color:var(--text); border-radius:8px; cursor:pointer; font-weight:600; font-size:.85rem; text-align:left; max-width:100%; }
        .exp-tab[aria-selected="true"], .greek-tab[aria-selected="true"] { background:var(--blu); color:#fff; border-color:var(--blu); }
        .greek-tab span { display:block; font-weight:400; font-size:.72rem; opacity:.9; }
        .greek-panel[hidden] { display:none !important; }
        .chart-section { background:var(--bg2); border:1px solid var(--border); border-radius:10px; padding:clamp(10px,2.6vw,20px); margin-bottom:16px; min-width:0; }
        .method-box { background:var(--bg3); border:1px solid var(--border); border-left:4px solid var(--blu); border-radius:8px; padding:10px 12px; margin:8px 0 12px; font-size:.88rem; color:var(--text2); }
        .method-box strong { color:var(--text); }
        .cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin:10px 0 14px; }
        .card { background:var(--bg); border:1px solid var(--border); border-radius:10px; padding:10px; text-align:center; min-width:0; }
        .card-label { font-size:.75rem; color:var(--text2); text-transform:uppercase; letter-spacing:.03em; margin-bottom:4px; overflow-wrap:anywhere; }
        .card-value { font-size:clamp(1rem,3vw,1.35rem); font-weight:700; overflow-wrap:anywhere; }
        .card-sign { font-size:.78rem; color:var(--text2); margin-top:2px; }
        .chart-box { position:relative; width:100%; height:clamp(240px,58vw,320px); min-width:0; }
        canvas { display:block; width:100% !important; height:100% !important; max-width:100%; }
        .chart-fallback { display:none; background:var(--bg3); border:1px solid var(--border); border-radius:8px; padding:10px; font-size:.88rem; color:var(--text); white-space:pre-line; overflow-x:auto; }
        .no-chart .chart-box { display:none; }
        .no-chart .chart-fallback { display:block; }
        .pos { color:var(--grn); } .neg { color:var(--red); } .neutral { color:var(--text2); }
        .table-scroll { overflow-x:auto; max-width:100%; margin:8px 0; }
        table { border-collapse:collapse; width:100%; min-width:420px; font-size:.85rem; }
        th, td { border-bottom:1px solid var(--border); padding:6px 8px; text-align:left; }
        td.num, th.num { text-align:right; }
        .context-box { background:var(--bg2); border:1px solid var(--border); border-left:4px solid var(--yel); border-radius:10px; padding:14px; margin-top:18px; }
        .iv-summary { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; margin:10px 0; }
        .iv-item { background:var(--bg3); border:1px solid var(--border); border-radius:8px; padding:10px; text-align:center; min-width:0; }
        .iv-item-label { font-size:.78rem; color:var(--text2); }
        .iv-item-value { font-size:1.1rem; font-weight:700; }
        .chips { display:flex; gap:8px; flex-wrap:wrap; margin-top:8px; }
        .chip { padding:6px 10px; border-radius:999px; font-size:.8rem; border:1px solid var(--border); background:var(--bg); color:var(--text); }
        details { margin-top:8px; }
        summary { min-height:44px; display:flex; align-items:center; cursor:pointer; color:var(--text); font-weight:600; }
        ul { margin:8px 0 8px 20px; color:var(--text2); }
        @media (max-width:520px) {
            body { padding:10px; }
            header { padding-right:56px; }
            .cards { grid-template-columns:repeat(2,minmax(0,1fr)); }
            .card:last-child:nth-child(odd) { grid-column:1 / -1; }
            .exp-tab, .greek-tab { flex:1 1 100%; }
        }
    </style>
</head>
<body>
<button id="theme-toggle" type="button" onclick="toggleTheme()" aria-label="Alternar tema claro e escuro" title="Alternar tema">◐ Tema</button>
<main>
    <header>
        <h1>GEX | DEX | VEX (Vanna) | TEX | CEX — Perfis por Spot</h1>
        <div class="meta-block">
            <div class="header-meta">📅 __TITLE_DATES__ • Spot: __SPOT_D1__ → __SPOT_D__</div>
            <div class="header-meta">Modelo Merton/Black-Scholes com forward implícito via put-call parity (r fixo configurável). Perfis são modelados, não posições observadas de dealers.</div>
            <div class="header-meta" id="profileCoverage">Cobertura de IV: N/A. Dados ausentes: N/A.</div>
            <div class="header-meta">Vencimentos ativos ausentes: __MISSING__ — agregado exige coleta completa.</div>
            <div class="header-meta">Unidades explícitas por grega no seletor e na nota técnica. VEX é Vanna (∂Δ/∂σ), não Vega (∂V/∂σ). Perfil com IV observada e perfil estimado com IV interpolada ficam separados; Market Gamma mantém o GEX estático por strike.</div>
        </div>
    </header>

    <div class="exp-tabs" id="expTabs" role="tablist" aria-label="Vencimentos"></div>
    <p class="header-meta" id="expStatus" role="status" aria-live="polite"></p>

    <div class="greek-tabs" id="greekTabs" role="tablist" aria-label="Selecionar grega">
        <button type="button" class="greek-tab" role="tab" data-greek="gex" aria-selected="true" aria-controls="panel-gex">GEX<span>Gamma · R$/1%</span></button>
        <button type="button" class="greek-tab" role="tab" data-greek="dex" aria-selected="false" aria-controls="panel-dex" tabindex="-1">DEX<span>Delta · cotas</span></button>
        <button type="button" class="greek-tab" role="tab" data-greek="vex" aria-selected="false" aria-controls="panel-vex" tabindex="-1">VEX (Vanna)<span>cotas / 1,00 σ</span></button>
        <button type="button" class="greek-tab" role="tab" data-greek="vega" aria-selected="false" aria-controls="panel-vega" tabindex="-1">Vega<span>R$ / 1,00 σ</span></button>
        <button type="button" class="greek-tab" role="tab" data-greek="tex" aria-selected="false" aria-controls="panel-tex" tabindex="-1">TEX<span>Theta · R$/dia</span></button>
        <button type="button" class="greek-tab" role="tab" data-greek="cex" aria-selected="false" aria-controls="panel-cex" tabindex="-1">CEX<span>Charm · cotas/dia</span></button>
    </div>

    <section class="chart-section greek-panel" id="panel-gex" role="tabpanel" data-greek="gex">
        <h2>GEX — Gamma Exposure</h2>
        <div class="method-box"><strong>Unidade:</strong> R$ por movimento de 1% do spot; <strong>origem:</strong> modelado (Merton/BS) com IV e OI observados; <strong>fórmula:</strong> OI × gamma × spot² × 0,01; hipótese call+/put−. Cobertura de IV reduzida torna o agregado indisponível.</div>
        <div class="cards" id="cards-gex"></div>
        <h3>GEX líquido por spot simulado</h3>
        <div class="chart-box"><canvas id="chartGEX" role="img" aria-label="GEX líquido por spot simulado"></canvas></div>
        <div class="chart-fallback" id="fallback-gex"></div>
    </section>

    <section class="chart-section greek-panel" id="panel-dex" role="tabpanel" data-greek="dex" hidden>
        <h2>DEX — Delta Exposure</h2>
        <div class="method-box"><strong>Unidade:</strong> cotas do ativo (delta × OI); delta financeiro = cotas × spot (R$). O comprador usa delta direto; o formador de mercado (FM) usa sinal oposto como hipótese de hedge, não posição observada. Modelado com IV e OI observados.</div>
        <div class="cards" id="cards-dex"></div>
        <h3>DEX comprador por spot</h3>
        <div class="chart-box"><canvas id="chartDEXRetail" role="img" aria-label="DEX do comprador por spot simulado"></canvas></div>
        <h3>DEX formador de mercado por spot</h3>
        <div class="chart-box"><canvas id="chartDEXFM" role="img" aria-label="DEX do formador de mercado por spot simulado"></canvas></div>
        <div class="chart-fallback" id="fallback-dex"></div>
    </section>

    <section class="chart-section greek-panel" id="panel-vex" role="tabpanel" data-greek="vex" hidden>
        <h2>VEX — Vanna Exposure</h2>
        <div class="method-box"><strong>Unidade:</strong> cotas por 1,00 de volatilidade implícita (100 p.p.); para 1 p.p. multiplicar por 0,01. <strong>Fórmula:</strong> OI × vanna (∂Δ/∂σ). <strong>VEX aqui é Vanna, não Vega</strong>; não somar com exposição de vega. Modelado com IV e OI observados.</div>
        <div class="cards" id="cards-vex"></div>
        <h3>Vanna (VEX) líquido por spot simulado</h3>
        <div class="chart-box"><canvas id="chartVEX" role="img" aria-label="VEX Vanna líquido por spot simulado"></canvas></div>
        <div class="chart-fallback" id="fallback-vex"></div>
    </section>

    <section class="chart-section greek-panel" id="panel-vega" role="tabpanel" data-greek="vega" hidden>
        <h2>Vega — Exposição a Volatilidade</h2>
        <div class="method-box"><strong>Unidade:</strong> R$ por 1,00 de volatilidade implícita (100 p.p.); para 1 p.p. multiplicar por 0,01. <strong>Fórmula:</strong> OI × vega (spot·φ(d1)·√T). Distinta de Vanna; escala do vega do fornecedor B3 pendente de confirmação. Modelado com IV e OI observados.</div>
        <div class="cards" id="cards-vega"></div>
        <h3>Vega líquido por spot simulado</h3>
        <div class="chart-box"><canvas id="chartVega" role="img" aria-label="Vega líquido por spot simulado"></canvas></div>
        <div class="chart-fallback" id="fallback-vega"></div>
    </section>

    <section class="chart-section greek-panel" id="panel-tex" role="tabpanel" data-greek="tex" hidden>
        <h2>TEX — Theta Exposure</h2>
        <div class="method-box"><strong>Unidade:</strong> R$ por dia corrido (theta diário × OI, perspectiva do vendedor); confirmar base diária do arquivo B3. <strong>Fórmula:</strong> −OI × theta_diário. Modelado com IV e OI observados; sinal positivo/negativo descreve o carregamento condicional, não recomendação.</div>
        <div class="cards" id="cards-tex"></div>
        <h3>TEX líquido por spot simulado</h3>
        <div class="chart-box"><canvas id="chartTEX" role="img" aria-label="TEX líquido por spot simulado"></canvas></div>
        <div class="chart-fallback" id="fallback-tex"></div>
    </section>

    <section class="chart-section greek-panel" id="panel-cex" role="tabpanel" data-greek="cex" hidden>
        <h2>CEX — Charm Exposure</h2>
        <div class="method-box"><strong>Unidade:</strong> cotas por dia (charm de calendário / 365 × OI). <strong>Fórmula:</strong> OI × (charm_tau / 365). Modelado com IV e OI observados; divergente quando T → 0.</div>
        <div class="cards" id="cards-cex"></div>
        <h3>CEX líquido por spot simulado</h3>
        <div class="chart-box"><canvas id="chartCEX" role="img" aria-label="CEX charm líquido por spot simulado"></canvas></div>
        <div class="chart-fallback" id="fallback-cex"></div>
    </section>

    <section class="chart-section" id="estimatedSection" hidden>
        <h2>Perfil estimado com IV interpolada — cenário separado</h2>
        <p class="muted">Interpolação linear entre strikes do mesmo vencimento e lado, distantes até R$ 5; sem extrapolação. Este bloco é uma estimativa separada do perfil principal com IV observada; dados ausentes não são zero e resultados parciais não representam a cadeia inteira nem posições observadas de dealers.</p>
        <p id="estimatedCoverage"></p>
        <p id="estimatedFlip"></p>
        <div class="table-scroll"><table><thead><tr><th>Exposição</th><th>Unidade</th><th class="num">Estimativa no spot</th><th class="num">IV interpolada −20%</th><th class="num">IV interpolada +20%</th></tr></thead><tbody id="estimatedSensitivity"></tbody></table></div>
        <p class="muted">Os cenários variam somente as IVs interpoladas; são sensibilidade condicional, não limites garantidos.</p>
        <div id="estimatedCharts"></div>
    </section>

    <section class="chart-section" id="hedgeSection" hidden>
        <h2>Simulador de hedge incremental</h2>
        <p class="muted">Inventário congelado em D; reprecificação por spot (−3% a +3%), IV (−2/0/+2 p.p.) e horizontes D a D+3 pregões. Exercício antecipado e rolagem não são simulados. Hedge em cotas = −(DEX final − DEX inicial); em R$ = cotas × spot simulado; Gamma, Vanna e Charm não são somados novamente. Células incompletas ficam N/A.</p>
        <div id="hedgeControls" style="display:flex;gap:10px;flex-wrap:wrap;margin:8px 0">
            <label>Horizonte <select id="hedgeHorizon" style="min-height:44px;border:1px solid var(--border);background:var(--bg);color:var(--text);border-radius:8px;padding:6px 10px"></select></label>
            <label>Choque de IV <select id="hedgeIv" style="min-height:44px;border:1px solid var(--border);background:var(--bg);color:var(--text);border-radius:8px;padding:6px 10px"></select></label>
        </div>
        <p class="muted" id="hedgeNote"></p>
        <div class="table-scroll"><table><thead><tr><th>Choque spot</th><th class="num">Spot simulado</th><th class="num">DEX final (cotas)</th><th class="num">Hedge (cotas)</th><th class="num">Hedge (R$)</th><th>Status</th></tr></thead><tbody id="hedgeBody"></tbody></table></div>
    </section>

    <div class="context-box">
        <h3>Contexto de IV média (descritivo)</h3>
        <div class="iv-summary">
            <div class="iv-item"><div class="iv-item-label">IV D-1 (média simples)</div><div class="iv-item-value">__AVG_IV_D1__</div></div>
            <div class="iv-item"><div class="iv-item-label">IV D (média simples)</div><div class="iv-item-value">__AVG_IV_D__</div></div>
            <div class="iv-item"><div class="iv-item-label">Variação</div><div class="iv-item-value">__IV_DELTA__</div></div>
        </div>
        <p class="muted">__IV_TEXT__</p>
        <p class="muted">Leitura apenas do histórico de IV média entre as duas sessões; não é sinal de compra/venda nem previsão de direção.</p>
    </div>

    <section class="context-box">
        <h3>Notas técnicas, unidades e cobertura</h3>
        <div class="table-scroll"><table id="metadataTable"><thead><tr><th>Exposição</th><th>Grega</th><th>Unidade</th><th>Fórmula</th><th>Origem</th></tr></thead><tbody></tbody></table></div>
        <details>
            <summary>Assunções do modelo e limites</summary>
            <ul>
                <li>Forward implícito usa filtro mínimo de <code>__FORWARD_MIN__</code> contratos no OI total do strike; sem bid/ask confiável ou forward, o vencimento usa <code>q = 0</code> como fallback operacional.</li>
                <li>Vencimentos curtos são sensíveis a ruído de bid/ask no <code>q</code> anualizado.</li>
                <li>GEX: <code>gamma × OI × spot² × 0,01</code>, em R$ por 1%, multiplicador 1 dos CSVs atuais. VEX: vanna × OI (cotas por 1,00 de σ). Vega: vega × OI (R$ por 1,00 de σ). TEX: −theta diário × OI (R$/dia). CEX: charm_tau/365 × OI (cotas/dia). Para 1 p.p. de vol, multiplicar Vanna ou Vega por 0,01.</li>
                <li>Valores desconhecidos ficam N/A e bloqueiam o agregado; lacunas de IV não são preenchidas com zero. O perfil estático de GEX por strike não é usado para preencher o modelado.</li>
                <li>Hipótese de convenção call+/put− descreve sensibilidade condicional; posições reais de dealers não são observadas e não há previsão causal de direção do spot.</li>
            </ul>
        </details>
        <noscript><p>Resumo textual: N/A — JavaScript desativado; dados numéricos disponíveis apenas nos arquivos de dados.</p></noscript>
    </section>
</main>

<script>
const EXPIRY_FILES = __EXPIRY_FILES__;
const EXP_KEYS = __EXP_KEYS__;
const EXPIRY_DATES = __EXPIRY_DATES__;
const INLINE_PROFILES = __INLINE_PROFILES__;
const EXPOSURE_METADATA = __EXPOSURE_METADATA__;
const PALETTE = __PALETTE__;
const AGG_PROFILE = __AGG_PROFILE__;
const SPOT_CURRENT = __SPOT_CURRENT__;
const HEDGE = __HEDGE_JSON__;

let curExp = 'AGG';
let requestedExp = 'AGG';
let currentProfile = AGG_PROFILE;
let activeGreek = 'gex';
const charts = {};
const chartsEstimated = [];
const profileLoads = new Map(Object.entries(INLINE_PROFILES).map(([name, profile]) => [name, Promise.resolve(profile)]));
profileLoads.set('AGG', Promise.resolve(AGG_PROFILE));

if (typeof Chart === 'undefined') {
    document.body.classList.add('no-chart');
}

function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
}
function cssVar(name) { return (getComputedStyle(document.documentElement).getPropertyValue(name) || '').trim() || '#57606a'; }
function nf(v, digits=2) {
    if (v === null || v === undefined || !Number.isFinite(v)) return 'N/A';
    return v.toLocaleString('pt-BR', {minimumFractionDigits:digits, maximumFractionDigits:digits});
}
function nfShort(v) {
    if (v === null || v === undefined || !Number.isFinite(v)) return 'N/A';
    if (v === 0) return '0';
    const sign = v > 0 ? '+' : v < 0 ? '−' : '';
    const a = Math.abs(v);
    if (a >= 1e9) return sign + (a/1e9).toLocaleString('pt-BR', {maximumFractionDigits:2}) + 'B';
    if (a >= 1e6) return sign + (a/1e6).toLocaleString('pt-BR', {maximumFractionDigits:2}) + 'M';
    if (a >= 1e3) return sign + (a/1e3).toLocaleString('pt-BR', {maximumFractionDigits:1}) + 'k';
    return sign + a.toLocaleString('pt-BR', {maximumFractionDigits:2});
}
function signText(v) { return v === null || v === undefined || !Number.isFinite(v) ? 'Indisponível' : v > 0 ? 'Positivo' : v < 0 ? 'Negativo' : 'Neutro'; }
function signClass(v) { return v === null || v === undefined || !Number.isFinite(v) ? 'neutral' : v > 0 ? 'pos' : v < 0 ? 'neg' : 'neutral'; }
function expiryLabel(k) {
    if (k === 'AGG') return 'Agregado (todos)';
    const iso = EXPIRY_DATES[k];
    if (!iso) return k;
    const [y, m, d] = iso.split('-');
    return `${k} · ${d}/${m}/${y}`;
}
function displayRows(profile) {
    return (profile.reconstructed || profile.observed || []).map(row => {
        if (row.gex_net != null || !(row.oi_with_iv > 0)) return row;
        const displayed = {...row};
        for (const [key, value] of Object.entries(row)) {
            if (key.startsWith('partial_') && row[key.slice(8)] == null) displayed[key.slice(8)] = value;
        }
        return displayed;
    });
}
function unpack(data) {
    const rows = Array.isArray(data) ? data : [];
    const val = (r, key, scale=1) => r[key] == null ? null : r[key] / scale;
    return {
        spots: rows.map(r => Number(r.spot).toFixed(1)),
        gexCall: rows.map(r => val(r,'gex_call',1e6)), gexPut: rows.map(r => val(r,'gex_put',1e6)), gexNet: rows.map(r => val(r,'gex_net',1e6)),
        dexRetailCall: rows.map(r => val(r,'dex_retail_call',1e6)), dexRetailPut: rows.map(r => val(r,'dex_retail_put',1e6)), dexRetailNet: rows.map(r => val(r,'dex_retail_net',1e6)),
        dexFmCall: rows.map(r => val(r,'dex_fm_call',1e6)), dexFmPut: rows.map(r => val(r,'dex_fm_put',1e6)), dexFmNet: rows.map(r => val(r,'dex_fm_net',1e6)),
        vexCall: rows.map(r => val(r,'vex_call',1e6)), vexPut: rows.map(r => val(r,'vex_put',1e6)), vexNet: rows.map(r => val(r,'vex_net',1e6)),
        vegaCall: rows.map(r => val(r,'vega_call',1e6)), vegaPut: rows.map(r => val(r,'vega_put',1e6)), vegaNet: rows.map(r => val(r,'vega_net',1e6)),
        texCall: rows.map(r => val(r,'tex_call',1e6)), texPut: rows.map(r => val(r,'tex_put',1e6)), texNet: rows.map(r => val(r,'tex_net',1e6)),
        cexCall: rows.map(r => val(r,'cex_call',1e6)), cexPut: rows.map(r => val(r,'cex_put',1e6)), cexNet: rows.map(r => val(r,'cex_net',1e6)),
    };
}
function makeOpts(yTitle) {
    const text = cssVar('--text'), muted = cssVar('--text2'), border = cssVar('--border');
    return {
        responsive: true,
        maintainAspectRatio: false,
        interaction: {mode:'index', intersect:false},
        plugins: {
            legend: {labels: {color: text, boxWidth: 14, padding: 12}},
            tooltip: {callbacks: {label: ctx => ` ${ctx.dataset.label}: ${nfShort(ctx.parsed.y)}`}}
        },
        scales: {
            x: {grid: {color: border}, ticks: {color: muted, maxRotation: 45, autoSkip: true}},
            y: {grid: {color: border}, ticks: {color: muted, callback: v => nfShort(v)}, title: {display: true, text: yTitle, color: muted, font: {size: 11}}}
        }
    };
}
function makeAreaDatasets(callData, putData, netData, callLabel='Call', putLabel='Put', netLabel='Net') {
    return [
        {type:'line', label:callLabel, data:callData, borderColor:'#3fb950', backgroundColor:'rgba(63,185,80,.18)', borderWidth:1.8, pointRadius:0, tension:.25, fill:'origin'},
        {type:'line', label:putLabel, data:putData, borderColor:'#f85149', backgroundColor:'rgba(248,81,73,.18)', borderWidth:1.8, pointRadius:0, tension:.25, fill:'origin'},
        {type:'line', label:netLabel, data:netData, borderColor:'#d29922', backgroundColor:'rgba(210,153,34,.10)', borderWidth:2.5, pointRadius:0, tension:.25, fill:false},
    ];
}
const CHART_DEFS = {
    gex: {canvas:'chartGEX', yTitle:'Milhões · R$/1% do spot', datasets:['gexCall','gexPut','gexNet'], labels:['Call Gamma','Put Gamma','GEX líquido']},
    dexRetail: {canvas:'chartDEXRetail', yTitle:'Milhões · cotas', datasets:['dexRetailCall','dexRetailPut','dexRetailNet'], labels:['Delta comprador Call','Delta comprador Put','DEX comprador']},
    dexFM: {canvas:'chartDEXFM', yTitle:'Milhões · cotas', datasets:['dexFmCall','dexFmPut','dexFmNet'], labels:['Delta FM Call','Delta FM Put','DEX FM']},
    vex: {canvas:'chartVEX', yTitle:'Milhões · cotas por 1,00 σ', datasets:['vexCall','vexPut','vexNet'], labels:['Vanna Call','Vanna Put','VEX (Vanna) líquido']},
    vega: {canvas:'chartVega', yTitle:'Milhões · R$ por 1,00 σ', datasets:['vegaCall','vegaPut','vegaNet'], labels:['Vega Call','Vega Put','Vega líquido']},
    tex: {canvas:'chartTEX', yTitle:'Milhões · R$/dia', datasets:['texCall','texPut','texNet'], labels:['Theta Call','Theta Put','TEX líquido']},
    cex: {canvas:'chartCEX', yTitle:'Milhões · cotas/dia', datasets:['cexCall','cexPut','cexNet'], labels:['Charm Call','Charm Put','CEX líquido']},
};
const GREEK_CHARTS = {gex:['gex'], dex:['dexRetail','dexFM'], vex:['vex'], vega:['vega'], tex:['tex'], cex:['cex']};
function createChart(id, profile) {
    if (typeof Chart === 'undefined') { enableFallback('Chart.js 4.4.0 indisponível'); return null; }
    const def = CHART_DEFS[id];
    const canvas = document.getElementById(def.canvas);
    if (!canvas) return null;
    const p = unpack(displayRows(profile));
    const baseSets = makeAreaDatasets(p[def.datasets[0]], p[def.datasets[1]], p[def.datasets[2]], ...def.labels);
    const datasets = def.datasets.map((key, i) => {
        const item = baseSets[i];
        item.data = p[key];
        return item;
    });
    return new Chart(canvas.getContext('2d'), {
        type: 'line',
        data: {labels: p.spots, datasets},
        options: makeOpts(def.yTitle)
    });
}
function updateChartInstance(chart, id, profile) {
    const def = CHART_DEFS[id];
    const p = unpack(displayRows(profile));
    chart.data.labels = p.spots;
    def.datasets.forEach((key, i) => { chart.data.datasets[i].data = p[key]; });
    chart.update();
}
function ensureGreekCharts(greek, profile) {
    if (typeof Chart === 'undefined') { enableFallback('Chart.js 4.4.0 indisponível'); return; }
    for (const id of GREEK_CHARTS[greek]) {
        try {
            if (!charts[id]) charts[id] = createChart(id, profile);
            else updateChartInstance(charts[id], id, profile);
        } catch (error) {
            enableFallback('Falha ao desenhar gráfico: ' + error.message);
        }
    }
}
function enableFallback(message) {
    document.body.classList.add('no-chart');
    const el = document.getElementById('fallback-' + activeGreek);
    if (el) el.textContent = message + '\n' + fallbackText(currentProfile, activeGreek);
}
function metricPrefix(greek) { return greek === 'dex' ? {prefix:'dex_fm', title:'DEX formador'} : greek === 'vega' ? {prefix:'vega', title:'Vega'} : {prefix:greek, title:greek.toUpperCase()}; }
function fallbackText(profile, greek) {
    const rows = displayRows(profile);
    const p = metricPrefix(greek);
    const closest = rows.reduce((a,b) => Math.abs(a.spot - SPOT_CURRENT) <= Math.abs(b.spot - SPOT_CURRENT) ? a : b, rows[0] || {});
    const val = closest ? closest[p.prefix + '_net'] : null;
    const unit = (EXPOSURE_METADATA.units[p.prefix] || {}).unit || '';
    return `${greek.toUpperCase()}: valor no spot ${nfShort(val)} (${unit}). Cobertura de IV: ${closest && closest.iv_coverage != null ? (100*closest.iv_coverage).toFixed(1)+'%' : 'N/A'}.`;
}
function renderCards(greek, profile) {
    const rows = displayRows(profile);
    const el = document.getElementById('cards-' + greek);
    if (!el) return;
    const spec = {
        gex: {key:'gex_net', label:'GEX líquido'},
        dex: {key:'dex_fm_net', label:'DEX FM líquido', altKey:'dex_retail_net', altLabel:'DEX comprador'},
        vex: {key:'vex_net', label:'VEX (Vanna) líquido'},
        vega: {key:'vega_net', label:'Vega líquido'},
        tex: {key:'tex_net', label:'TEX líquido'},
        cex: {key:'cex_net', label:'CEX líquido'},
    }[greek];
    const partial = (profile.reconstructed || profile.observed || []).some(r => r[spec.key] == null);
    const scope = (profile.reconstructed ? 'Estimativa com IV reconstruída' : 'IV observada') + (partial ? ' · parcial' : '');
    const valid = rows.filter(r => r[spec.key] !== null && r[spec.key] !== undefined && Number.isFinite(r[spec.key]));
    const closest = rows.reduce((best, row) => Math.abs(row.spot - SPOT_CURRENT) < Math.abs(best.spot - SPOT_CURRENT) ? row : best, rows[0] || {});
    const maxRow = valid.length ? valid.reduce((a,b) => a[spec.key] > b[spec.key] ? a : b) : null;
    const minRow = valid.length ? valid.reduce((a,b) => a[spec.key] < b[spec.key] ? a : b) : null;
    const current = closest ? closest[spec.key] : null;
    const card = (label, value, sign) => `<div class="card"><div class="card-label">${escapeHtml(label)}</div><div class="card-value ${signClass(value)}">${nfShort(value)}</div><div class="card-sign">${sign === undefined ? signText(value) : escapeHtml(sign)}</div></div>`;
    let html = '';
    html += card(`${spec.label} no spot · ${scope}`, current);
    html += card('Spot máximo (+)', maxRow ? maxRow.spot : null, maxRow ? `R$ ${nf(maxRow.spot,1)}` : undefined);
    html += card('Spot mínimo (−)', minRow ? minRow.spot : null, minRow ? `R$ ${nf(minRow.spot,1)}` : undefined);
    if (spec.altKey) html += card(`${spec.altLabel} no spot`, closest ? closest[spec.altKey] : null);
    const coverage = closest && closest.oi_total > 0 && closest.iv_coverage != null ? (100 * closest.iv_coverage).toLocaleString('pt-BR', {maximumFractionDigits:1}) + '%' : 'N/A';
    html += `<div class="card"><div class="card-label">Cobertura de IV do selecionado</div><div class="card-value neutral">${escapeHtml(coverage)}</div><div class="card-sign">${scope}</div></div>`;
    el.innerHTML = html;
    const crit = document.getElementById('profileCoverage');
    if (crit) crit.textContent = valid.length
        ? `${scope} · cobertura de IV por OI ${coverage}. Curvas e cartões incluem apenas as séries disponíveis.`
        : 'Sem OI com IV utilizável neste vencimento. Curvas indisponíveis.';
    const fb = document.getElementById('fallback-' + greek);
    if (fb) fb.textContent = fallbackText(profile, greek);
}
function updateEstimated(entry) {
    const section = document.getElementById('estimatedSection');
    if (!entry || !Array.isArray(entry.profile) || !entry.profile.length) { section.hidden = true; return; }
    section.hidden = false;
    const cov = entry.coverage || {};
    const pct = value => value == null ? 'indisponível' : (100 * value).toLocaleString('pt-BR', {maximumFractionDigits:1}) + '%';
    const status = entry.complete ? 'Completo estimado' : 'Parcial estimado';
    document.getElementById('estimatedCoverage').textContent = `${status} — IV observada: ${pct(cov.observed)}; interpolada: ${pct(cov.interpolated)}; indisponível: ${pct(cov.missing)} do OI. Percentuais indisponíveis quando OI ou vencimentos são desconhecidos.`;
    const st = entry.stability || {};
    let flipText = entry.complete && entry.flip != null ? 'Flip estimado: R$ ' + nf(entry.flip) : 'Flip estimado: indisponível (cobertura incompleta ou sem mudança de sinal).';
    if (st.flips && st.flips.length > 1) flipText += ' · Todas as raízes: ' + st.flips.map(x => 'R$ ' + nf(x)).join(', ');
    if (st.roots_detail && st.roots_detail.length) {
        const nr = st.roots_detail.find(r => r.is_nearest) || st.roots_detail[0];
        if (nr && nr.distance_brl != null) flipText += ` · Distância ${nfShort(nr.distance_brl)} R$ (${nf(nr.distance_pct)}%)`;
    }
    if (st.elasticity != null) flipText += ` · Elasticidade ${nf(st.elasticity)}`;
    else if (st.elasticity_suppressed && st.elasticity_suppression_reason) flipText += ` · Elasticidade suprimida: ${st.elasticity_suppression_reason}`;
    if (st.status === 'fora_da_faixa') flipText += ' · Spot fora da faixa de dados';
    if (st.status === 'sem_raiz') flipText += ' · Sem raiz na faixa';
    document.getElementById('estimatedFlip').textContent = flipText;
    const metrics = [
        ['GEX','gex','R$/1%'], ['DEX FM','dex_fm','cotas'], ['VEX (Vanna)','vex','cotas/1,00 σ'],
        ['Vega','vega','R$/1,00 σ'], ['TEX','tex','R$/dia'], ['CEX','cex','cotas/dia'],
    ];
    const closest = entry.profile.reduce((a,b) => Math.abs(a.spot - SPOT_CURRENT) <= Math.abs(b.spot - SPOT_CURRENT) ? a : b, entry.profile[0]);
    const hasData = row => row && row.oi_with_iv > 0;
    const value = (row, key) => !row || !hasData(row) ? null : (entry.complete ? row[key + '_net'] : (row['partial_' + key + '_net'] ?? null));
    const fmt = n => n == null || !Number.isFinite(n) ? 'N/A' : nfShort(n);
    document.getElementById('estimatedSensitivity').innerHTML = metrics.map(([label,key,unit]) =>
        `<tr><td>${escapeHtml(label)}</td><td>${escapeHtml(unit)}</td><td class="num">${fmt(value(closest,key))}</td><td class="num">${fmt(value(entry.sensitivity?.low,key))}</td><td class="num">${fmt(value(entry.sensitivity?.high,key))}</td></tr>`
    ).join('');
    chartsEstimated.forEach(chart => { try { chart.destroy(); } catch (e) {} });
    chartsEstimated.length = 0;
    const container = document.getElementById('estimatedCharts');
    if (typeof Chart === 'undefined') { container.innerHTML = '<p class="muted">Gráficos estimados indisponíveis: Chart.js não carregou. Use a tabela acima.</p>'; return; }
    container.innerHTML = metrics.map((_, i) => `<div class="chart-box" style="margin-top:12px"><canvas id="estimatedChart${i}" role="img" aria-label="Série estimada ${escapeHtml(metrics[i][0])}"></canvas></div>`).join('');
    metrics.forEach(([label,key], i) => {
        try {
            chartsEstimated.push(new Chart(document.getElementById('estimatedChart' + i).getContext('2d'), {
                type:'line',
                data:{labels:entry.profile.map(r => nf(r.spot,1)), datasets:[{label:label + ' — ' + status, data:entry.profile.map(r => { const v = value(r,key); return v == null ? null : v / 1e6; }), borderColor:PALETTE[i % PALETTE.length], pointRadius:0, tension:.25, fill:false}]},
                options: makeOpts('Milhões · ' + metrics[i][2])
            }));
        } catch (error) { /* tabela textual permanece disponível */ }
    });
}
function renderExpTabs() {
    const el = document.getElementById('expTabs');
    el.innerHTML = EXP_KEYS.map((k) =>
        `<button type="button" class="exp-tab" role="tab" aria-selected="${k === curExp}" tabindex="${k === curExp ? '0' : '-1'}" data-k="${escapeHtml(k)}">${escapeHtml(expiryLabel(k))}</button>`
    ).join('') + `<button type="button" class="exp-tab" role="tab" aria-selected="${curExp === 'AGG'}" tabindex="${curExp === 'AGG' ? '0' : '-1'}" data-k="AGG">Agregado (todos)</button>`;
    el.querySelectorAll('.exp-tab').forEach(btn => {
        btn.addEventListener('click', () => selectExpiry(btn.dataset.k));
        btn.addEventListener('keydown', e => {
            if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
            const tabs = Array.from(el.querySelectorAll('.exp-tab'));
            const idx = tabs.indexOf(btn);
            const next = tabs[(idx + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
            next.focus(); selectExpiry(next.dataset.k);
        });
    });
}
function loadExpiryProfile(exp) {
    if (!profileLoads.has(exp)) {
        if (!EXPIRY_FILES[exp]) {
            return Promise.reject(new Error('Dados do vencimento indisponíveis'));
        }
        const loading = new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.src = EXPIRY_FILES[exp];
            script.onload = () => {
                const data = script.profileData;
                script.remove();
                if (data) resolve(data); else reject(new Error('Dados do vencimento indisponíveis'));
            };
            script.onerror = () => { script.remove(); reject(new Error('Falha ao carregar ' + exp)); };
            document.head.appendChild(script);
        }).catch(error => { profileLoads.delete(exp); throw error; });
        profileLoads.set(exp, loading);
    }
    return profileLoads.get(exp);
}
async function selectExpiry(exp) {
    requestedExp = exp;
    const status = document.getElementById('expStatus');
    status.textContent = exp === curExp ? '' : `Carregando ${exp}…`;
    document.getElementById('expTabs').setAttribute('aria-busy', 'true');
    let profile;
    try {
        profile = await loadExpiryProfile(exp);
    } catch (error) {
        if (requestedExp === exp) status.textContent = `Falha ao carregar ${exp}. Selecione o vencimento para tentar novamente.`;
        document.getElementById('expTabs').removeAttribute('aria-busy');
        return;
    }
    if (requestedExp !== exp) return;
    document.getElementById('expTabs').removeAttribute('aria-busy');
    status.textContent = '';
    if (curExp === exp) return;
    curExp = exp;
    renderExpTabs();
    updateCharts(profile);
}
function renderMetadataTable() {
    const body = document.querySelector('#metadataTable tbody');
    if (!body) return;
    body.innerHTML = Object.entries(EXPOSURE_METADATA.units || {}).map(([key, spec]) =>
        `<tr><td>${escapeHtml(spec.label || key)}</td><td>${escapeHtml(spec.greek || '')}</td><td>${escapeHtml(spec.unit || '')}</td><td><code>${escapeHtml(spec.formula || '')}</code></td><td>${escapeHtml(spec.origin || '')}</td></tr>`
    ).join('');
}
function setGreek(greek) {
    activeGreek = greek;
    document.querySelectorAll('.greek-tab').forEach(btn => {
        const on = btn.dataset.greek === greek;
        btn.setAttribute('aria-selected', String(on));
        btn.tabIndex = on ? 0 : -1;
    });
    document.querySelectorAll('.greek-panel').forEach(panel => { panel.hidden = panel.dataset.greek !== greek; });
    ensureGreekCharts(greek, currentProfile);
    renderCards(greek, currentProfile);
}
function updateCharts(profile) {
    currentProfile = profile;
    Object.entries(charts).forEach(([id, chart]) => {
        try { updateChartInstance(chart, id, profile); } catch (error) { /* mantém resumo */ }
    });
    ensureGreekCharts(activeGreek, profile);
    renderCards(activeGreek, profile);
    updateEstimated(profile.estimated);
}
document.querySelectorAll('.greek-tab').forEach(btn => {
    btn.addEventListener('click', () => setGreek(btn.dataset.greek));
    btn.addEventListener('keydown', e => {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        const tabs = Array.from(document.querySelectorAll('.greek-tab'));
        const idx = tabs.indexOf(btn);
        const next = tabs[(idx + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
        next.focus(); setGreek(next.dataset.greek);
    });
});
function renderHedge() {
    const section = document.getElementById('hedgeSection');
    if (!section) return;
    if (!HEDGE || !HEDGE.available) { section.hidden = true; return; }
    section.hidden = false;
    const horizonSel = document.getElementById('hedgeHorizon');
    const ivSel = document.getElementById('hedgeIv');
    if (!horizonSel.options.length) {
        HEDGE.horizons_days.forEach(h => {
            const o = document.createElement('option');
            o.value = String(h);
            o.textContent = `D+${h} (${HEDGE.horizon_dates[String(h)] || HEDGE.horizon_dates[h] || ''})`;
            horizonSel.appendChild(o);
        });
        HEDGE.iv_shifts_pp.forEach(v => {
            const o = document.createElement('option');
            o.value = String(v);
            o.textContent = `${v > 0 ? '+' : ''}${v} p.p.`;
            if (Number(v) === 0) o.selected = true;
            ivSel.appendChild(o);
        });
        horizonSel.addEventListener('change', drawHedgeTable);
        ivSel.addEventListener('change', drawHedgeTable);
    }
    drawHedgeTable();
}
function drawHedgeTable() {
    if (!HEDGE || !HEDGE.available) return;
    const horizon = Number(document.getElementById('hedgeHorizon').value);
    const iv = Number(document.getElementById('hedgeIv').value);
    const rows = HEDGE.cells.filter(c => Number(c.horizon_days) === horizon && Number(c.iv_shift_pp) === iv)
        .sort((a, b) => Number(a.spot_shift_pct) - Number(b.spot_shift_pct));
    document.getElementById('hedgeNote').textContent =
        `Pesos call ${HEDGE.weights.call} / put ${HEDGE.weights.put} · DEX inicial ${nfShort(HEDGE.initial?.dex_cotas)} cotas · ${(HEDGE.notes || []).slice(0, 2).join(' ')}`;
    document.getElementById('hedgeBody').innerHTML = rows.map(c => {
        const status = c.complete ? 'Completo' : 'Incompleto: ' + ((c.reasons && c.reasons[0]) || 'dados ausentes');
        return `<tr><td>${c.spot_shift_pct > 0 ? '+' : ''}${nf(c.spot_shift_pct, 0)}%</td><td class="num">${nf(c.spot_sim)}</td><td class="num">${nfShort(c.dex_final_cotas)}</td><td class="num">${nfShort(c.hedge_cotas)}</td><td class="num">${nfShort(c.hedge_brl)}</td><td>${escapeHtml(status)}</td></tr>`;
    }).join('');
}
renderMetadataTable();
renderExpTabs();
updateCharts(AGG_PROFILE);
renderHedge();
setGreek('gex');
window.addEventListener('bova11:themechange', () => {
    if (typeof Chart === 'undefined') return;
    Object.keys(charts).forEach(id => { try { charts[id].destroy(); } catch (e) {} delete charts[id]; });
    ensureGreekCharts(activeGreek, currentProfile);
    updateEstimated(currentProfile.estimated);
});
</script>
</body>
</html>
'''
    replacements = {
        '__TITLE_DATES__': f"{label_d1} vs {label_d}",
        '__SPOT_D1__': f"{float(spot_d1):.2f}",
        '__SPOT_D__': f"{float(spot_d):.2f}",
        '__MISSING__': missing_text,
        '__AVG_IV_D1__': f"{iv_ctx.get('avg_iv_d1'):.2f}%" if iv_ctx.get('avg_iv_d1') is not None else 'N/A',
        '__AVG_IV_D__': f"{iv_ctx.get('avg_iv_d'):.2f}%" if iv_ctx.get('avg_iv_d') is not None else 'N/A',
        '__IV_DELTA__': (
            f"{iv_ctx.get('avg_iv_d') - iv_ctx.get('avg_iv_d1'):+.2f} p.p."
            if iv_ctx.get('avg_iv_d') is not None and iv_ctx.get('avg_iv_d1') is not None else 'N/A'
        ),
        '__IV_TEXT__': (
            f"IV média passou de {iv_ctx.get('avg_iv_d1'):.2f}% para {iv_ctx.get('avg_iv_d'):.2f}% entre as sessões comparadas."
            if iv_ctx.get('avg_iv_d') is not None and iv_ctx.get('avg_iv_d1') is not None else 'IV média indisponível para comparação histórica.'
        ),
        '__FORWARD_MIN__': f"{int(FORWARD_MIN_TOTAL_OI):,}".replace(',', '.'),
        '__EXPIRY_FILES__': json.dumps(expiry_files, ensure_ascii=False),
        '__EXP_KEYS__': json.dumps(ordered_exp_keys, ensure_ascii=False),
        '__EXPIRY_DATES__': json.dumps(expiry_dates, ensure_ascii=False),
        '__INLINE_PROFILES__': json.dumps(inline_profiles, ensure_ascii=False, allow_nan=False),
        '__EXPOSURE_METADATA__': json.dumps(metadata, ensure_ascii=False),
        '__PALETTE__': json.dumps(PALETTE),
        '__AGG_PROFILE__': json.dumps(agg_profile, ensure_ascii=False, allow_nan=False),
        '__SPOT_CURRENT__': f"{float(spot_d)}",
        '__HEDGE_JSON__': json.dumps(hedge or {'available': False}, ensure_ascii=False, allow_nan=False),
    }
    html = template
    for key, value in replacements.items():
        html = html.replace(key, value)
    return html


# ═══════════════════════════════════════
# MAIN
# ═══════════════════════════════════════

def main():
    print()
    print(f"  GEX / DEX / VEX / TEX / CEX — Perfis por Spot | Merton + PCP | r={DEFAULT_RATE:.2%}")
    print()

    # 1) Discover dates
    tag_d, tag_d1 = discover_dates()
    if not tag_d1:
        print("  ❌ Pelo menos duas datas são necessárias (D-1 e D).")
        sys.exit(1)

    session_iso_d = tag_session_iso(tag_d)
    session_iso_d1 = tag_session_iso(tag_d1)
    label_d = format_date_label(tag_d, session_iso_d)
    label_d1 = format_date_label(tag_d1, session_iso_d1)

    print(f"  📅 D-1: {tag_d1} ({label_d1})")
    print(f"  📅 D:   {tag_d} ({label_d})")
    print()

    # 2) Ask for spot prices (D first, then D-1)
    spot_d = ask_spot(f"D ({label_d})")
    spot_d1 = ask_spot(f"D-1 ({label_d1})")
    print()

    # 3) Discover expirations
    exps_d = discover_expirations(tag_d, session_iso_d)
    exps_d1 = discover_expirations(tag_d1, session_iso_d1)

    if not exps_d:
        print("  ❌ Nenhum arquivo de fechamento encontrado para D.")
        sys.exit(1)

    print(f"  📊 Encontrados {len(exps_d)} vencimentos em D")

    # 4) Process each expiration
    all_rows_d = []
    all_iv_contexts = []
    per_exp_rows_d = {}
    per_exp_data = {}
    exp_keys = []

    for venc_name, fp_d in sorted(exps_d.items(), key=lambda item: expiry_sort_key(item[0], session_iso_d)):
        fp_d1 = exps_d1.get(venc_name)

        rows_d = parse_csv(fp_d, ref_date=session_iso_d)
        rows_d1 = parse_csv(fp_d1, ref_date=session_iso_d1) if fp_d1 else []

        if _resolve_session_and_expiry_t(venc_name, tag_d, session_iso_d) == 0:
            continue
        per_exp_rows_d[venc_name] = rows_d
        exp_keys.append(venc_name)
        if rows_d:
            all_rows_d.extend(rows_d)

            iv_ctx = calc_iv_context(rows_d, rows_d1)
            all_iv_contexts.append(iv_ctx)

    if not all_rows_d:
        print("  ❌ Nenhum dado válido encontrado.")
        sys.exit(1)

    # 4b) Sort exp_keys chronologically by resolved ISO date (cross-year safe)
    exp_keys.sort(key=lambda label: expiry_sort_key(label, session_iso_d))

    # 5) Build unified spot profiles
    spot_grid = build_spot_grid(all_rows_d, spot_d)
    for venc_name in exp_keys:
        per_exp_data[venc_name] = build_unified_spot_profile(
            per_exp_rows_d[venc_name],
            venc_name,
            tag_d,
            spot_grid,
            spot_ref=spot_d,
            rate=DEFAULT_RATE,
            session_iso=session_iso_d,
        )
    reference = session_iso_d or tag_to_iso_nearest(tag_d, datetime.now().date().isoformat())
    expected = {entry['label'] for entry in expiration_inventory(DATA_DIR, tag_d, reference)}
    missing_expiries = sorted(
        (label for label in expected - set(exp_keys)
         if (_resolve_session_and_expiry_t(label, tag_d, session_iso_d) or 0) > 0),
        key=lambda label: expiry_sort_key(label, session_iso_d),
    )
    unknown_profiles = [build_unified_spot_profile([], label, tag_d, spot_grid, spot_ref=spot_d, session_iso=session_iso_d) for label in missing_expiries]
    agg = aggregate_spot_profiles([per_exp_data[venc_name] for venc_name in exp_keys] + unknown_profiles)

    # 6) Average IV context
    if all_iv_contexts:
        count_iv_d = sum(1 for c in all_iv_contexts if c['avg_iv_d'] is not None)
        count_iv_d1 = sum(1 for c in all_iv_contexts if c['avg_iv_d1'] is not None)
        avg_iv_d = (sum(c['avg_iv_d'] or 0 for c in all_iv_contexts) / count_iv_d) if count_iv_d else None
        avg_iv_d1 = (sum(c['avg_iv_d1'] or 0 for c in all_iv_contexts) / count_iv_d1) if count_iv_d1 else None

        if avg_iv_d is not None and avg_iv_d1 is not None:
            diff = avg_iv_d - avg_iv_d1
            if diff > 0.5:
                direction = 'rising'
            elif diff < -0.5:
                direction = 'falling'
            else:
                direction = 'stable'
        else:
            direction = None

        iv_ctx_final = {
            'avg_iv_d': avg_iv_d,
            'avg_iv_d1': avg_iv_d1,
            'iv_direction': direction,
            'per_strike_delta_iv': {},
        }
    else:
        iv_ctx_final = {
            'avg_iv_d': None,
            'avg_iv_d1': None,
            'iv_direction': None,
            'per_strike_delta_iv': {},
        }

    # 7) Grava os scripts de dados antes de apontar o HTML para eles.
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    output_file = Path(OUTPUT_DIR) / f"bova11_tex_dex_vex_{tag_d1}_vs_{tag_d}.html"
    estimated = estimated_profile_bundle(per_exp_rows_d, tag_d, spot_d, spot_grid, missing_expiries, session_iso=session_iso_d)
    from bova11_exposure_scenarios import build_hedge_simulator
    hedge_payload = build_hedge_simulator(
        {**per_exp_rows_d, **dict.fromkeys(missing_expiries)}, tag_d, spot_d, session_iso=session_iso_d, rate=DEFAULT_RATE,
        expiry_dates={name: expiry_label_to_iso_nearest(name, session_iso_d) for name in exp_keys},
    )
    chart_estimates = {}
    if session_iso_d and any(not profile or not profile[0]['oi_with_iv'] for profile in per_exp_data.values()):
        reconstructed = reconstruct_chart_rows(DATA_DIR, session_iso_d, spot_d, session_iso_d1,
                                               spot_d1, per_exp_rows_d)
        for label, rows in reconstructed.items():
            chart_estimates[label] = build_unified_spot_profile(
                rows, label, tag_d, spot_grid, spot_ref=spot_d, session_iso=session_iso_d)
    with TemporaryDirectory(dir=OUTPUT_DIR) as directory:
        staged_report = Path(directory) / output_file.name
        html_content = generate_html(
            agg, iv_ctx_final, tag_d1, tag_d, label_d1, label_d, spot_d1, spot_d,
            per_exp_data, exp_keys, missing_expiries=missing_expiries,
            estimated=estimated, output_file=staged_report, hedge=hedge_payload, chart_estimates=chart_estimates,
        )
        staged_report.write_text(html_content, encoding='utf-8')
        for script in staged_report.parent.glob('*.js'):
            script.replace(output_file.with_name(script.name))
        staged_report.replace(output_file)

    print(f"  ✅ Arquivo gerado: {output_file}")
    print()

if __name__ == '__main__':
    main()
