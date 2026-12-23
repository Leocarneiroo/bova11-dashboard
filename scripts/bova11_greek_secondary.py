#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Relatório de gregas secundárias (charm, vanna, vega, vomma, color, speed).

Lê as cadeias de opções de data/ para as duas sessões mais recentes com CSV,
calcula as gregas que não vêm prontas da B3 via Black-Scholes (r = q = 0) e
grava docs/relatorio_grex_secundarias_<sessão>.md.

As datas de sessão são resolvidas a partir do nome do arquivo e da mtime,
sem fixar o ano; vencimentos usam o mesmo resolvedor de calendário do painel.

Uso:
  python3 scripts/bova11_greek_secondary.py
"""

import datetime as dt
import math
import os
import re
import sys
from collections import defaultdict

_BASEDIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.join(_BASEDIR, '..')
sys.path.insert(0, _BASEDIR)

from bova11_shared import (  # noqa: E402
    bs_charm_delta,
    bs_delta,
    bs_gamma,
    bs_theta_per_day,
    bs_vanna,
    bs_vega,
    expiry_label_to_iso_nearest,
    parse_b3_close_csv,
    tag_to_iso_nearest,
)
from bova11_skew_history import is_primary_fechamento_file, extract_date_from_filename  # noqa: E402
from bova11_expiry_family import matches_expiry_label  # noqa: E402

DATA = os.path.join(_ROOT, 'data')
DOCS = os.path.join(_ROOT, 'docs')
SPOT_HISTORY = os.path.join(_ROOT, 'history', 'bova11_spot_history.json')
MESES = {'jan': 1, 'fev': 2, 'mar': 3, 'abr': 4, 'mai': 5, 'jun': 6,
         'jul': 7, 'ago': 8, 'set': 9, 'out': 10, 'nov': 11, 'dez': 12}


def _session_date_from_file(path):
    """Resolve a data da sessão pelo nome do arquivo e mtime (sem ano fixo)."""
    filename = os.path.basename(path)
    if not is_primary_fechamento_file(filename):
        return None
    d, m, _ = extract_date_from_filename(filename)
    if not d or not m or m not in MESES:
        return None
    try:
        reference = dt.datetime.fromtimestamp(os.path.getmtime(path)).date()
    except OSError:
        reference = dt.date.today()
    tag = f"{int(d)}{m}"
    iso = tag_to_iso_nearest(tag, reference)
    if not iso:
        return None
    try:
        return dt.date.fromisoformat(iso)
    except ValueError:
        return None


def _session_files(session, data_dir=None):
    directory = data_dir or DATA
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for f in names:
        path = os.path.join(directory, f)
        if _session_date_from_file(path) == session:
            yield path


def _session_has_greeks(session, data_dir=None):
    """Só serve sessão cujo fechamento traz delta/gamma/IV (não a tabela de volume)."""
    return any(parse_b3_close_csv(path, ref_date=session.isoformat())
               for path in _session_files(session, data_dir))


def discover_sessions(data_dir=None, history_file=None):
    """As duas sessões mais recentes com fechamento completo (com gregas) e seus spots."""
    import json

    directory = data_dir or DATA
    history_path = history_file or SPOT_HISTORY
    found = set()
    try:
        names = os.listdir(directory)
    except OSError:
        names = []
    for f in names:
        path = os.path.join(directory, f)
        session = _session_date_from_file(path)
        if session:
            found.add(session)
    found = sorted(found)
    if len(found) < 2:
        raise SystemExit('preciso de pelo menos duas sessões com CSV em data/')
    complete = [d for d in reversed(found) if _session_has_greeks(d, directory)][:2]
    if len(complete) < 2:
        raise SystemExit('preciso de pelo menos duas sessões com gregas em data/')
    d1, d2 = complete[1], complete[0]
    with open(history_path, encoding='utf-8') as f:
        hist = json.load(f)
    spots = {d: hist.get(d.isoformat(), {}).get('spot') for d in (d1, d2)}
    return d1, d2, spots


def expiry_date(label, session):
    """Data de vencimento ISO mais próxima da sessão, compatível com o painel."""
    iso = expiry_label_to_iso_nearest(label, session)
    if not iso:
        return None
    try:
        return dt.date.fromisoformat(iso)
    except ValueError:
        return None


def expiry_display(label, session):
    date_value = expiry_date(label, session)
    if not date_value:
        return str(label)
    return f"{label} ({date_value.strftime('%d/%m/%Y')})"


def bs_secondary(S, K, sigma, t, option_type=None, r=0.0, q=0.0):
    """Gregas secundárias por contrato via Black-Scholes/Merton.

    ``sigma`` é decimal (ex.: 0,20 para 20%). Vanna está em delta por 1,00 de
    volatilidade (100 p.p.) e vega em R$ por 1,00 de volatilidade (100 p.p.);
    para 1 p.p., multiplicar ambos por 0,01. Valores válidos iguais a zero são
    preservados (não viram ausência).
    """
    sigma_f = float(sigma) if sigma is not None else None
    if sigma_f is None or sigma_f <= 0 or t <= 0 or S <= 0 or K <= 0:
        return None
    st = sigma_f * math.sqrt(t)
    d1 = (math.log(S / K) + ((r - q) + 0.5 * sigma_f * sigma_f) * t) / st
    d2 = d1 - st
    pdf = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi)
    eq = math.exp(-q * t)
    gamma = bs_gamma(S, K, sigma_f, t, r, q)
    vega = bs_vega(S, K, sigma_f, t, r, q)
    vanna = bs_vanna(S, K, sigma_f, t, r, q)
    charm = bs_charm_delta(S, K, sigma_f, t, r, q, option_type=option_type)

    # color = dGamma/dT, aproximado por 1 dia
    h = 1 / 365.0
    t2 = t + h
    st2 = sigma_f * math.sqrt(t2)
    d12 = (math.log(S / K) + ((r - q) + 0.5 * sigma_f * sigma_f) * t2) / st2
    pdf2 = math.exp(-0.5 * d12 * d12) / math.sqrt(2 * math.pi)
    color_per_day = math.exp(-q * t2) * pdf2 / (S * st2) - gamma

    delta = bs_delta(S, K, sigma_f, t, option_type or 'call', r, q)
    theta = bs_theta_per_day(S, K, sigma_f, t, option_type or 'call', r, q)
    return {
        # charm na convenção do projeto (bova11_shared.bs_charm_delta): delta
        # decaindo com o passar do tempo; CEX diário = charm / 365
        'delta': delta,
        'gamma': gamma,
        'theta': theta,
        'charm': charm,
        'charm_daily': charm / 365.0 if charm is not None else None,
        'vanna': vanna,
        'vega': vega,
        'vomma': vega * d1 * d2 / sigma_f if vega is not None else None,
        'speed': -gamma / S * (d1 / st + 1) if gamma is not None else None,
        'color': color_per_day,
        'units': {
            'delta': 'cotas por 1 opção',
            'gamma': 'delta por R$ 1 do ativo',
            'theta': 'R$ por opção por dia corrido',
            'vega': 'R$ por 1,00 de IV (multiplicar 0,01 por p.p.)',
            'vanna': 'delta por 1,00 de IV (multiplicar 0,01 por p.p.)',
            'charm': 'delta por ano (CEX diário = charm/365)',
        },
    }


def load(session, data_dir=None):
    rows = []
    for path in _session_files(session, data_dir):
        filename = os.path.basename(path)
        label = filename.split('venc ', 1)[-1].split(' fechamento', 1)[0].strip()
        for r in parse_b3_close_csv(path, ref_date=session.isoformat()):
            if not matches_expiry_label(r['call_ticker'], r['put_ticker'], label):
                continue
            exp_date = expiry_date(label, session)
            T = (exp_date - session).days if exp_date else None
            if T is not None and T > 0:
                rows.append({'label': label, 'T': T, **r})
    return rows


def analyse(rows, spot):
    """Agrega as gregas modeladas por vencimento e por strike, ponderando por OI."""
    oi_all = oi_iv = 0.0
    by_exp = defaultdict(lambda: defaultdict(float))
    by_strike = defaultdict(lambda: defaultdict(float))
    total = defaultdict(float)
    n_legs = n_noiv = n_noiv_all = 0

    n_nooi = 0
    for r in rows:
        for side in ('call', 'put'):
            n_legs += 1
            oi = r.get(side + '_oi')
            iv = r.get(side + '_iv')
            if oi is None:
                n_nooi += 1
                continue
            oi_all += oi
            if iv is None:
                n_noiv_all += 1
            if oi == 0:
                continue
            if iv is None or iv <= 0:
                n_noiv += 1
                continue
            oi_iv += oi
            g = bs_secondary(spot, r['strike'], iv / 100.0, r['T'] / 365.0, option_type=side)
            if not g:
                continue
            for k, v in g.items():
                if k == 'units' or v is None:
                    continue
                by_exp[r['label']][k] += v * oi
                by_strike[r['strike']][k] += v * oi
                total[k] += v * oi

    total_day = dict(total)
    total_day['cex'] = total_day.get('charm', 0.0) / 365.0
    for lab in by_exp:
        by_exp[lab]['cex'] = by_exp[lab]['charm'] / 365.0
    for k in by_strike:
        by_strike[k]['cex'] = by_strike[k]['charm'] / 365.0

    return {'oi_all': oi_all, 'oi_iv': oi_iv, 'by_exp': by_exp, 'by_strike': by_strike,
            'total': total_day, 'n_legs': n_legs, 'n_noiv': n_noiv,
            'n_noiv_all': n_noiv_all, 'n_nooi': n_nooi,
            'units_version': 'greeks_v2',
            'T': {r['label']: r['T'] for r in rows}}


def sci(v):
    if v == 0:
        return '0'
    return '%+.2e' % v


def mil(v):
    return '%+.3fM' % (v / 1e6)


def _fmt_big(v):
    if v == 0:
        return '0'
    if abs(v) >= 1e9:
        return '%+.2fB' % (v / 1e9)
    if abs(v) >= 1e6:
        return '%+.1fM' % (v / 1e6)
    return '%+.2e' % v


def _fmt_money(v):
    if v == 0:
        return '0'
    if abs(v) >= 1e9:
        return '%+.2fB' % (v / 1e9)
    if abs(v) >= 1e6:
        return '%+.2fM' % (v / 1e6)
    return '%+.2f' % v


def build_report(a1, a2, path, d1=None, d2=None, spots=None):
    d1 = d1 or D1
    d2 = d2 or D2
    spots = spots or SPOTS
    lines = []
    w = lines.append

    w('# Relatório de gregas secundárias')
    w('')
    w('Sessões: **%s** (spot %.2f) e **%s** (spot %.2f). Gerado em %s.' % (
        d1.strftime('%d/%m/%Y'), spots[d1], d2.strftime('%d/%m/%Y'), spots[d2],
        dt.datetime.now().strftime('%d/%m/%Y %H:%M')))
    w('')
    w('Reproduzir: `.venv/bin/python scripts/bova11_greek_secondary.py`')
    w('')
    w('## 1. O que existe nos dados e unidades')
    w('')
    w('| Grega | Origem | Unidade desta versão | Precisa de |')
    w('|---|---|---|---|')
    w('| Delta, gamma, theta, vega, rho | CSV da B3 | escala do arquivo; vega do fornecedor pendente de confirmação | — |')
    w('| Open interest, volume | arquivo ` Volume).csv` | contratos / contratos | — |')
    w('| Volatilidade implícita | CSV de fechamento | % ao ano | — |')
    w('| **Charm** (dΔ/dT) | modelado BS europeu | cotas por dia (charm_tau/365) | IV, T, spot |')
    w('| **Vanna** (∂Δ/∂σ) | modelado BS europeu | cotas por 1,00 de σ (100 p.p.); ×0,01 para 1 p.p. | IV, T, spot |')
    w('| **Vega** (∂V/∂σ) | modelado BS europeu | R$ por 1,00 de σ (100 p.p.); ×0,01 para 1 p.p. | IV, T, spot |')
    w('| **Vomma** (∂²V/∂σ²) | modelado BS europeu | R$ por (1,00 de σ)² | IV, T, spot |')
    w('| **Color** (dΓ/dT) | diferença finita de 1 dia | gamma por dia | IV, T, spot |')
    w('| **Speed** (dΓ/dS) | modelado BS europeu | gamma por R$ de spot | IV, T, spot |')
    w('')
    w('Fórmulas em Black-Scholes europeu com `r = q = 0` (mesma convenção do CEX do painel). '
      'Vanna e Vega são gregas distintas: Vanna mede ∂Δ/∂σ (em cotas) e Vega mede ∂V/∂σ (em R$). '
      'Não somar Vanna com Vega nem tratá-las como a mesma exposição.')
    w('')
    w('## 2. Cobertura')
    w('')
    w('| Sessão | Pernas | Sem IV (com OI) | OI com IV |')
    w('|---|---:|---:|---:|')
    for d, a in ((d1, a1), (d2, a2)):
        w('| %s | %d | %.0f%% | %.0f%% (%.0fM de %.0fM) |' % (
            d.strftime('%d/%m/%Y'), a['n_legs'], 100 * a['n_noiv'] / a['n_legs'],
            100 * a['oi_iv'] / a['oi_all'] if a['oi_all'] else 0,
            a['oi_iv'] / 1e6, a['oi_all'] / 1e6))
    w('')
    w('As gregas secundárias só existem para contratos com IV. As pernas sem IV (com ou sem OI) '
      'são %.0f%% em %s e %.0f%% em %s; a cobertura de OI da tabela mostra o peso que isso tem '
      'no agregado — valores ausentes não são preenchidos com zero.' % (
          100 * a1['n_noiv_all'] / a1['n_legs'], d1.strftime('%d/%m/%Y'),
          100 * a2['n_noiv_all'] / a2['n_legs'], d2.strftime('%d/%m/%Y')))
    w('')
    a1_ok = bool(a1['by_exp']) and a1['oi_iv'] != 0
    a2_ok = bool(a2['by_exp']) and a2['oi_iv'] != 0
    if not a2_ok:
        w('## 3. Disponibilidade das gregas secundárias em %s' % d2.strftime('%d/%m/%Y'))
        w('')
        w('Em **%s** nenhum contrato com OI tem IV observada (cobertura %.0f%%; %.0fM de %.0fM). '
          'Sem IV, as gregas secundárias não podem ser calculadas: os valores ficam '
          '**indisponíveis** e não são preenchidos com zero.' % (
              d2.strftime('%d/%m/%Y'),
              100 * a2['oi_iv'] / a2['oi_all'] if a2['oi_all'] else 0,
              a2['oi_iv'] / 1e6, a2['oi_all'] / 1e6))
        w('')
        w('Referência histórica de **%s** (não é %s):' % (
            d1.strftime('%d/%m/%Y'), d2.strftime('%d/%m/%Y')))
        w('')
        w('| Grega (unidade) | %s |' % d1.strftime('%d/%m'))
        w('|---|---:|')
        for key, name, fmt in (
            ('cex', 'CEX — charm/dia × OI (cotas/dia)', mil),
            ('vanna', 'Vanna × OI (cotas por 1,00 de σ)', _fmt_big),
            ('vega', 'Vega × OI (R$ por 1,00 de σ)', _fmt_money),
            ('vomma', 'Vomma × OI (R$ por 1,00 de σ²)', sci),
            ('color', 'Color × OI (gamma/dia)', sci),
            ('speed', 'Speed × OI (gamma/R$)', sci),
        ):
            v1 = a1['total'].get(key, 0.0)
            w('| %s | %s |' % (name, fmt(v1) if a1_ok and key in a1['total'] else 'N/D'))
        w('')
        w('## 4. Limitações e pendências')
        w('')
        w('- Sem IV observada em %s, não há gregas secundárias de %s para reportar.' % (
            d2.strftime('%d/%m/%Y'), d2.strftime('%d/%m/%Y')))
        w('- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.')
        w('- `r = q = 0`; juros e dividendos do período são ignorados.')
        w('- Valores ausentes não são preenchidos com zero.')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        return
    if not a1_ok:
        w('Em **%s** nenhum contrato com OI tem IV observada (cobertura %.0f%%; %.0fM de %.0fM). '
          'Sem IV, as gregas secundárias dessa sessão ficam **indisponíveis** e não são '
          'preenchidas com zero; o resumo abaixo usa apenas %s e não calcula variação.' % (
              d1.strftime('%d/%m/%Y'),
              100 * a1['oi_iv'] / a1['oi_all'] if a1['oi_all'] else 0,
              a1['oi_iv'] / 1e6, a1['oi_all'] / 1e6, d2.strftime('%d/%m/%Y')))
        w('')
    w('## 3. Resumo por sessão (agregado modelado ponderado por OI)')
    w('')
    w('| Grega (unidade) | %s | %s | Variação |' % (d1.strftime('%d/%m'), d2.strftime('%d/%m')))
    w('|---|---:|---:|---:|')
    labels = [
        ('cex', 'CEX — charm/dia × OI (cotas/dia)', mil),
        ('vanna', 'Vanna × OI (cotas por 1,00 de σ)', _fmt_big),
        ('vega', 'Vega × OI (R$ por 1,00 de σ)', _fmt_money),
        ('vomma', 'Vomma × OI (R$ por 1,00 de σ²)', sci),
        ('color', 'Color × OI (gamma/dia)', sci),
        ('speed', 'Speed × OI (gamma/R$)', sci),
    ]
    for key, name, fmt in labels:
        v1, v2 = a1['total'].get(key, 0.0), a2['total'].get(key, 0.0)
        cell1 = fmt(v1) if a1_ok and key in a1['total'] else 'N/D'
        var = ('%+.0f%%' % (100 * (v2 / v1 - 1))) if a1_ok and v1 else '—'
        w('| %s | %s | %s | %s |' % (name, cell1, fmt(v2), var))
    w('')
    w('Vega modelado em R$ por 1,00 de volatilidade (100 p.p.); para 1 p.p. multiplicar por 0,01. '
      'Vanna não é Vega. Como ler o sinal, condicionado ao modelo e mantidos os demais parâmetros: '
      'vanna positiva indica delta crescendo quando a vol sobe (∂Δ/∂σ > 0); vomma positiva indica '
      'vega crescendo com a vol; color é dΓ/dT por dia (negativo = gamma aumenta com a aproximação '
      'do vencimento, positivo = diminui); speed é dΓ/dS. Isso não identifica posição de dealer nem '
      'prevê direção do spot.')
    w('')
    w('## 4. Charm por vencimento (CEX, %s)' % d2.strftime('%d/%m/%Y'))
    w('')
    w('| Vencimento | T (dias) | CEX (cotas/dia) |')
    w('|---|---:|---:|')
    by_exp_sorted = sorted(a2['by_exp'], key=lambda x: (expiry_date(x, d2) or dt.date.max, x))
    for lab in by_exp_sorted:
        w('| %s | %d | %s |' % (expiry_display(lab, d2), a2['T'][lab], mil(a2['by_exp'][lab]['cex'])))
    w('')
    if by_exp_sorted:
        front_exp = max(by_exp_sorted, key=lambda lab: abs(a2['by_exp'][lab].get('cex', 0.0)))
        cex_gross = sum(abs(a2['by_exp'][lab].get('cex', 0.0)) for lab in by_exp_sorted)
        front_share_exp = (100 * abs(a2['by_exp'][front_exp].get('cex', 0.0)) / cex_gross) if cex_gross else 0.0
        w('O maior |CEX| está em **%s** (T = %d dias), com %.0f%% da soma dos módulos por '
          'vencimento. A magnitude depende do OI com IV de cada série — não só de T — e no '
          'próprio dia do vencimento (T = 0) o charm diverge e deixa de ser confiável.' % (
              expiry_display(front_exp, d2), a2['T'][front_exp], front_share_exp))
    w('')
    w('## 5. Top strikes por grega (%s)' % d2.strftime('%d/%m/%Y'))
    w('')
    w('| Grega | Strikes dominantes |')
    w('|---|---|')
    for key, name in (('cex', 'Charm (CEX, cotas/dia)'), ('vanna', 'Vanna (cotas/1,00 σ)'),
                      ('vega', 'Vega (R$/1,00 σ)'), ('vomma', 'Vomma (R$/1,00 σ²)'),
                      ('color', 'Color (gamma/dia)'), ('speed', 'Speed (gamma/R$)')):
        top = sorted(((k, v[key]) for k, v in a2['by_strike'].items() if v.get(key)),
                     key=lambda x: -abs(x[1]))[:6]
        if key == 'cex':
            cell = ', '.join('K%g %s' % (k, mil(v)) for k, v in top)
        elif key == 'vega':
            cell = ', '.join('K%g %s' % (k, _fmt_money(v)) for k, v in top)
        elif key == 'vanna':
            cell = ', '.join('K%g %s' % (k, _fmt_big(v)) for k, v in top)
        else:
            cell = ', '.join('K%g %s' % (k, sci(v)) for k, v in top)
        w('| %s | %s |' % (name, cell))
    w('')
    spot_ref = int(round(spots[d2]))
    w('## 6. Região em torno do spot (%d–%d, %s)' % (
        spot_ref - 8, spot_ref + 8, d2.strftime('%d/%m/%Y')))
    w('')
    w('| Strike | CEX (cotas/dia) | Vanna (cotas/1,00 σ) | Vega (R$/1,00 σ) | Vomma (R$/1,00 σ²) | Color (gamma/dia) | Speed (gamma/R$) |')
    w('|---:|---:|---:|---:|---:|---:|---:|')
    for k in range(spot_ref - 8, spot_ref + 9):
        v = a2['by_strike'].get(float(k))
        if not v:
            continue
        w('| %d | %s | %s | %s | %s | %s | %s |' % (
            k, mil(v['cex']), _fmt_big(v['vanna']), _fmt_money(v['vega']),
            sci(v['vomma']), sci(v['color']), sci(v['speed'])))
    w('')
    w('## 7. Leitura condicionada ao modelo')
    w('')
    cex1, cex2 = a1['total'].get('cex', 0.0), a2['total'].get('cex', 0.0)
    if not a1_ok:
        cex_change = 'estava indisponível em %s (sem IV observada) e é %s em %s' % (
            d1.strftime('%d/%m/%Y'), mil(cex2), d2.strftime('%d/%m/%Y'))
    elif cex1 and cex2 and cex1 * cex2 > 0:
        if abs(cex2) > abs(cex1):
            cex_change = 'ficou %.1f× maior em módulo' % (abs(cex2 / cex1))
        else:
            cex_change = 'recuou para %.0f%% do valor anterior em módulo' % (100 * abs(cex2 / cex1))
    else:
        cex_change = 'passou de %s para %s' % (mil(cex1), mil(cex2))
    if by_exp_sorted:
        front = max(by_exp_sorted, key=lambda lab: abs(a2['by_exp'][lab].get('cex', 0.0)))
        front_share = (100 * abs(a2['by_exp'][front].get('cex', 0.0)) / cex_gross) if cex_gross else 0.0
    else:
        front, front_share = '—', 0.0

    top_color = sorted(((k, v.get('color', 0.0)) for k, v in a2['by_strike'].items()),
                       key=lambda x: -abs(x[1]))[:3]
    top_charm = sorted(((k, v.get('cex', 0.0)) for k, v in a2['by_strike'].items()),
                       key=lambda x: -abs(x[1]))[:3]
    w('- No modelo, color (dΓ/dT) concentra-se em %s; charm (CEX) em %s — o miolo em volta do spot %.2f. '
      'São sensibilidades condicionais, não fluxo observado.' % (
          ', '.join('K%g (%s)' % (k, sci(v)) for k, v in top_color),
          ', '.join('K%g (%s)' % (k, mil(v)) for k, v in top_charm),
          spots[d2]))
    w('- O CEX %s; o maior módulo por vencimento é **%s** '
      '(%.0f%% da soma dos módulos). Charm é o decaimento de delta do livro por dia no modelo e '
      'é ponderado pelo OI com IV, não apenas pelo prazo.' % (
          cex_change, expiry_display(front, d2) if front != '—' else '—', front_share))
    color2 = a2['total'].get('color', 0.0)
    if color2 < 0:
        w('- Color agregado negativo: sob o modelo, o gamma cresceria com a aproximação do '
          'vencimento mantidos spot e IV. Não é previsão de movimento nem garantia de realização.')
    else:
        w('- Color agregado positivo: sob o modelo, o gamma diminuiria com a aproximação do '
          'vencimento mantidos spot e IV. Não é previsão de movimento nem garantia de realização.')
    sp1, sp2 = a1['total'].get('speed', 0.0), a2['total'].get('speed', 0.0)
    if sp1:
        w('- Speed %s (de %s para %s): sob o modelo, o perfil de gamma ao redor do spot ficou %s. '
          'A medida depende de IV, OI e T e não identifica posição de participantes.' % (
              'mais que dobrou em módulo' if abs(sp2) > 2 * abs(sp1) else 'variou',
              sci(sp1), sci(sp2),
              'mais pontudo' if abs(sp2) > abs(sp1) else 'menos pontudo'))
    vom2 = a2['total'].get('vomma', 0.0)
    w('- Vomma agregado %s (%s) no miolo: no modelo, um choque de IV %s a sensibilidade de vega '
      'onde está o OI com IV, condicionado aos demais parâmetros.' % (
          'positivo' if vom2 > 0 else 'negativo' if vom2 < 0 else 'nulo',
          sci(vom2),
          'aumentaria' if vom2 > 0 else 'reduziria' if vom2 < 0 else 'não alteraria'))
    w('')
    w('## 8. Limitações e pendências')
    w('')
    w('- Modelo **europeu**; opções da B3 são americanas e podem carregar prêmio de exercício antecipado.')
    w('- `r = q = 0`; juros e dividendos do período são ignorados.')
    w('- Unidades explícitas: Vanna em cotas por 1,00 de σ (100 p.p.); Vega em R$ por 1,00 de σ '
      '(100 p.p.); Charm/CEX em cotas por dia; Theta diário em R$/dia quando usado no painel. '
      'Para 1 p.p., multiplicar Vanna ou Vega por 0,01. A escala do vega do CSV B3 precisa ser '
      'confirmada com o fornecedor antes de rotular ou alterar cortes.')
    w('- Vomma, color e speed não são R$ somáveis a GEX/DEX/TEX; servem para concentração e sinal no modelo.')
    w('- Color calculado por diferença finita de 1 dia, não por fórmula fechada.')
    w('- Charm e color divergem quando T → 0; não usar no próprio dia do vencimento.')
    w('- IV ausente em parte dos contratos (seção 2) e IV ruidosa em séries finas (ex.: 30 dez W5). '
      'Sem IV, a grega secundária fica indisponível e não entra no agregado.')
    w('- Nenhuma posição de dealer, intenção ou relação causal é observada nos CSVs.')

    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def main():
    d1, d2, spots = D1, D2, SPOTS
    a1 = analyse(load(d1), spots[d1])
    a2 = analyse(load(d2), spots[d2])
    path = os.path.join(DOCS, 'relatorio_grex_secundarias_%s.md' % d2.isoformat())
    build_report(a1, a2, path, d1=d1, d2=d2, spots=spots)
    def total_text(a, key, fmt):
        if not a['oi_iv'] or key not in a['total']:
            return 'N/D'
        return fmt(a['total'][key])

    print('CEX %s: %s -> %s' % (
        'charm/dia', total_text(a1, 'cex', mil), total_text(a2, 'cex', mil)))
    print('vomma: %s -> %s | color: %s -> %s | speed: %s -> %s' % (
        total_text(a1, 'vomma', sci), total_text(a2, 'vomma', sci),
        total_text(a1, 'color', sci), total_text(a2, 'color', sci),
        total_text(a1, 'speed', sci), total_text(a2, 'speed', sci)))
    print('Relatório: %s' % path)
    return 0


D1, D2, SPOTS = discover_sessions()


if __name__ == '__main__':
    sys.exit(main())
